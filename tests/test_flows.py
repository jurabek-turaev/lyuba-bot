"""
End-to-end tests of the whole bot: real handlers, real SQLite database (a temporary
copy per test), fake Telegram connection. No network, no real .env.

Run:  python -m unittest discover -s tests -t . -v
"""
import logging
import os
import sqlite3
import unittest
from datetime import datetime, timedelta
from unittest import mock

import config
import database as db
from services import auto_close, excel
from tests.flow_harness import (
    OWNER,
    SAVDO_GROUP,
    SHOP_POINTS,
    ZAVOD_GROUP,
    ZAVOD_POINT,
    FlowTestCase,
)

FAR_AWAY = (41.311081, 69.240562)  # Tashkent, hundreds of km from every location
YANDEX_LINK = "https://yandex.uz/maps/org/lyuba/72333058136/?ll=65.793878%2C38.829001&z=16.89"


# =====================================================================
# 1. Migration of an existing (old) database
# =====================================================================
class MigrationTests(FlowTestCase):
    seed_legacy = False  # each test builds its own database

    def _old_database(self):
        """The schema and data as they were before departments/locations moved to the DB."""
        conn = sqlite3.connect(db.DB_PATH)
        conn.executescript("""
            CREATE TABLE employees (user_id INTEGER PRIMARY KEY, full_name TEXT, username TEXT,
                                    department TEXT, is_active INTEGER NOT NULL DEFAULT 1);
            CREATE TABLE attendance (id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER NOT NULL,
                full_name TEXT NOT NULL, branch TEXT NOT NULL, work_date TEXT NOT NULL, check_in_time TEXT,
                check_in_distance INTEGER, check_out_time TEXT, check_out_distance INTEGER, work_hours REAL,
                auto_closed INTEGER DEFAULT 0, checkout_requested_at TEXT, archived INTEGER NOT NULL DEFAULT 0);
            INSERT INTO employees VALUES (1, 'Savdo Xodim', NULL, 'Savdo', 1);
            INSERT INTO employees VALUES (2, 'Haydovchi Xodim', NULL, 'Haydovchi', 1);
            INSERT INTO employees VALUES (3, 'Yangi Xodim', NULL, NULL, 1);
            INSERT INTO attendance (user_id, full_name, branch, work_date, check_in_time, check_out_time, work_hours)
                VALUES (1, 'Savdo Xodim', 'Eski bozor', '2026-11-01', '2026-11-01 09:00:00', '2026-11-01 18:00:00', 9);
            INSERT INTO attendance (user_id, full_name, branch, work_date, check_in_time)
                VALUES (2, 'Haydovchi Xodim', 'Haydovchi', '2026-11-02', '2026-11-02 08:00:00');
            INSERT INTO attendance (user_id, full_name, branch, work_date, check_in_time, check_out_time)
                VALUES (1, 'Savdo Xodim', 'Yopilgan joy', '2026-10-01', '2026-10-01 09:00:00', '2026-10-01 10:00:00');
        """)
        conn.commit()
        conn.close()

    async def test_old_database_is_migrated_once_without_touching_old_data(self):
        self._old_database()
        await db.init_db()
        first = await self.query("SELECT id, name, lat, lon, group_id FROM locations ORDER BY id")
        await db.init_db()  # every restart runs the migration again: nothing may change
        self.assertEqual(first, await self.query("SELECT id, name, lat, lon, group_id FROM locations ORDER BY id"))

        self.assertEqual([row[1] for row in first], ["Lyuba Orzu bozor", "Eski bozor", "Koson Lyuba", "Zavod"])
        self.assertEqual(first[3][2:], (*ZAVOD_POINT, ZAVOD_GROUP))
        self.assertTrue(all(row[4] == SAVDO_GROUP for row in first[:3]))
        self.assertEqual(len(await db.list_departments()), 4)

        employees = dict(await self.query("SELECT user_id, department_id FROM employees"))
        self.assertEqual(employees, {1: await self.department_id("Savdo"),
                                     2: await self.department_id("Haydovchi"), 3: None})
        # old text columns are untouched; rows are linked by name
        rows = await self.query("SELECT branch, location_id FROM attendance ORDER BY id")
        self.assertEqual(rows, [("Eski bozor", await self.location_id("Eski bozor")),
                                ("Haydovchi", await self.location_id("Zavod")),
                                ("Yopilgan joy", None)])

    async def test_open_shift_from_old_version_is_auto_closed_to_the_right_group(self):
        self._old_database()
        await db.init_db()
        await db.mark_checkout_requested(2)
        await self.query("UPDATE attendance SET checkout_requested_at = '2026-11-02 17:00:00' WHERE id = 2")
        await auto_close._check_and_close(self.bot)
        self.assertSent(self.sent_to(self.log, ZAVOD_GROUP), "Avtomatik yopildi", "Haydovchi Xodim")

    async def test_new_install_without_old_settings_starts_with_an_empty_catalog(self):
        with mock.patch.multiple(config, LEGACY_GROUP_ID=None, LEGACY_PRODUCTION_LAT=None,
                                 LEGACY_PRODUCTION_LON=None, LEGACY_PRODUCTION_GROUP_ID=None):
            await db.init_db()
        self.assertEqual(await db.list_locations(), [])
        self.assertEqual(await db.list_departments(), [])

        await self.make_employee(5, "Birinchi Xodim", None)
        sent = await self.send(5, text="/start")
        self.assertSent(sent, "bo'limlar sozlanmagan")

    async def test_failed_migration_changes_nothing(self):
        self._old_database()
        with mock.patch.object(db, "_link_rows_by_name", side_effect=RuntimeError("boom")):
            with self.assertRaises(RuntimeError):
                await db.init_db()
        tables = {row[0] for row in await self.query("SELECT name FROM sqlite_master WHERE type = 'table'")}
        self.assertNotIn("departments", tables)
        await db.init_db()  # the next start succeeds
        self.assertEqual(len(await db.list_departments()), 4)


# =====================================================================
# 2. Registration: application -> approval -> department -> location
# =====================================================================
class RegistrationTests(FlowTestCase):
    async def test_application_approval_and_department_choice(self):
        user = 2001
        vacancy = await self.open_vacancy("Haydovchi", "Haydovchi")
        self.assertSent(await self.send(user, text="/start"), f"vc:o:{vacancy}")
        self.assertSent(await self.press(user, f"vc:a:{vacancy}"), "rf:consent:y")
        await self.press(user, "rf:consent:y")
        self.assertSent(await self.press(user, "rf:choose:upload"), "Rezyume faylingizni")
        await self.send(user, document={"file_id": "cv", "file_unique_id": "cv", "file_name": "cv.pdf"})
        await self.send(user, text="Valiyev Ali")
        await self.send(user, contact={"phone_number": "998901234567", "first_name": "Ali", "user_id": user})
        await self.send(user, text="4 000 000")
        self.assertSent(await self.press(user, "rf:start_availability:0"), "rf:preview:send")

        card = self.sent_to(await self.press(user, "rf:preview:send"), OWNER, "doc")
        self.assertTrue(card, "the admin gets the application card with the resume file")
        app_id = (await db.get_pending_applications())[0][0]

        self.assertSent(await self.press(OWNER, f"hr:hire:{app_id}"), f"hr:hire_ok:{app_id}")  # confirmation
        self.assertSent(self.sent_to(await self.press(OWNER, f"hr:hire_ok:{app_id}"), user), "Tabriklaymiz")

        # the department is the position from the application: no question, Zavod chosen automatically
        sent = await self.send(user, text="/start")
        self.assertNotSent(sent, "Qaysi bo'limda ishlaysiz")
        self.assertSent(sent, "✅ Keldim |location |success")

    async def test_old_style_employee_without_department_still_chooses_it(self):
        user = 2004
        app_id = await db.create_application(user, "Ali Valiyev", "+998901234567", None)
        # a card sent by the old version: its "approve" button now asks for a confirmation
        self.assertSent(await self.press(OWNER, f"review:ok:{app_id}"), f"hr:hire_ok:{app_id}")
        self.assertSent(self.sent_to(await self.press(OWNER, f"hr:hire_ok:{app_id}"), user), "Tabriklaymiz")

        sent = await self.send(user, text="/start")
        self.assertSent(sent, "Qaysi bo'limda ishlaysiz", f"dept:{await self.department_id('Haydovchi')}")
        sent = await self.press(user, f"dept:{await self.department_id('Haydovchi')}")
        self.assertSent(sent, "Bo'lim saqlandi: Haydovchi", "✅ Keldim |location")  # Zavod chosen automatically

        sent = await self.check_in(user, ZAVOD_POINT)
        self.assertEqual(len(self.sent_to(sent, ZAVOD_GROUP, "video")), 1)

    async def test_savdo_employee_chooses_a_shop(self):
        await self.make_employee(2002, "Savdo Xodim", "Savdo")
        sent = await self.send(2002, text="/start")
        for name in SHOP_POINTS:
            self.assertSent(sent, f"loc:{await self.location_id(name)}")
        self.assertNotSent(sent, f"loc:{await self.location_id('Zavod')}")

    async def test_department_is_not_changed_from_an_old_keyboard(self):
        await self.make_employee(2003, "Xodim", "Haydovchi")
        sent = await self.press(2003, f"dept:{await self.department_id('Savdo')}")
        self.assertSent(sent, "allaqachon tanlangan: Haydovchi")

    async def test_buttons_from_the_old_version_and_forged_buttons(self):
        await self.make_employee(2004, "Xodim", "Haydovchi")
        self.assertSent(await self.press(2004, "branch_Eski bozor"), "eskirgan")
        self.assertSent(await self.press(2004, "dept_Savdo"), "eskirgan")
        # a shop of another department cannot be chosen
        self.assertSent(await self.press(2004, f"loc:{await self.location_id('Eski bozor')}"), "mavjud emas")
        self.assertSent(await self.press(2004, "loc:abc"), "mavjud emas")

    async def test_owner_who_is_not_an_employee_gets_the_admin_menu(self):
        self.assertSent(await self.send(OWNER, text="/start"), "Salom, xo'jayin", "🗂 Bo'lim va filiallar")


# =====================================================================
# 3. Attendance
# =====================================================================
class AttendanceTests(FlowTestCase):
    async def _savdo_at(self, user_id: int, shop: str):
        await self.make_employee(user_id, "Savdo Xodim", "Savdo")
        await self.send(user_id, text="/start")
        await self.press(user_id, f"loc:{await self.location_id(shop)}")

    async def test_check_in_and_out_survive_a_restart(self):
        await self.make_employee(3001, "Savdo Xodim", "Savdo")
        await self.send(3001, text="/start")
        # the green button is on the screen right after the shop: its press sends the location
        sent = await self.press(3001, f"loc:{await self.location_id('Eski bozor')}")
        self.assertSent(sent, "Eski bozor filialini tanladingiz", "✅ Keldim |location |success")
        sent = await self.send(3001, **self.here(SHOP_POINTS["Eski bozor"]))
        self.assertSent(sent, "Joylashuv tasdiqlandi", "dumaloq video")
        self.assertEqual(await self.query("SELECT COUNT(*) FROM attendance"), [(0,)])  # not before the video
        sent = await self.send(3001, **self.VIDEO)
        self.assertSent(sent, "Kelganingiz qayd etildi", "🚪 Ketdim |location |danger")  # the red one is next
        self.assertSent(self.sent_to(sent, SAVDO_GROUP, "video"), "video")
        self.assertSent(self.sent_to(sent, SAVDO_GROUP), "Keldi", "Eski bozor")
        self.assertEqual(await self.query("SELECT branch, location_id FROM attendance"),
                         [("Eski bozor", await self.location_id("Eski bozor"))])

        self.restart()  # FSM memory is lost; the shift and the shop come from the database
        sent = await self.check_out(3001, SHOP_POINTS["Eski bozor"])
        self.assertSent(sent, "Ketganingiz qayd etildi")
        self.assertSent(self.sent_to(sent, SAVDO_GROUP), "Ketdi", "Ishlagan vaqti")

    async def test_restart_between_the_button_and_the_video(self):
        await self._savdo_at(3007, "Eski bozor")
        await self.check_in(3007, SHOP_POINTS["Eski bozor"])
        await self.send(3007, **self.here(SHOP_POINTS["Eski bozor"]))  # "Ketdim" pressed

        self.restart()  # the accepted location is lost: the video alone does not close the shift
        sent = await self.send(3007, **self.VIDEO)
        self.assertSent(sent, "🚪 Ketdim |location")
        self.assertEqual(self.sent_to(sent, SAVDO_GROUP, "video"), [])
        sent = await self.check_out(3007, SHOP_POINTS["Eski bozor"])
        self.assertSent(sent, "Ketganingiz qayd etildi")
        self.assertEqual(await self.query("SELECT COUNT(*) FROM attendance WHERE check_out_time IS NULL"), [(0,)])

    async def test_group_card_names_the_department_of_a_shared_location(self):
        # Ishlab chiqarish, Haydovchi and I.T.R all work at Zavod: the card must say who it is
        await self.make_employee(3010, "Zavod Xodim", "Haydovchi")
        await self.send(3010, text="/start")
        sent = await self.check_in(3010, ZAVOD_POINT)
        self.assertSent(self.sent_to(sent, ZAVOD_GROUP), "Bo'lim: Haydovchi", "Filial: Zavod", "Keldi")
        sent = await self.check_out(3010, ZAVOD_POINT)
        self.assertSent(self.sent_to(sent, ZAVOD_GROUP), "Bo'lim: Haydovchi", "Filial: Zavod", "Ketdi")

        await self.query("UPDATE attendance SET check_out_time = NULL, check_in_time = '2026-01-01 08:00:00'")
        start = len(self.log)
        await auto_close._check_and_close(self.bot)
        self.assertSent(self.sent_to(self.log[start:], ZAVOD_GROUP), "Avtomatik yopildi", "Bo'lim: Haydovchi")

    async def test_the_group_card_replies_to_its_video(self):
        await self.make_employee(3013, "Zavod Xodim", "Haydovchi")
        await self.send(3013, text="/start")
        for sent in (await self.check_in(3013, ZAVOD_POINT), await self.check_out(3013, ZAVOD_POINT)):
            video = self.sent_to(sent, ZAVOD_GROUP, "video")[0]
            card = self.sent_to(sent, ZAVOD_GROUP)[0]
            self.assertEqual(card.get("reply_to"), video["id"])

        # the video did not reach the group: the card goes alone
        await self.query("DELETE FROM attendance")
        with mock.patch("services.telegram_group.send_video", side_effect=RuntimeError("network")):
            sent = await self.check_in(3013, ZAVOD_POINT)
        self.assertNotIn("reply_to", self.sent_to(sent, ZAVOD_GROUP)[0])

    async def test_a_missing_group_is_one_log_line(self):
        from aiogram.exceptions import TelegramBadRequest
        from aiogram.methods import SendMessage
        error = TelegramBadRequest(method=SendMessage(chat_id=1, text="x"), message="Bad Request: chat not found")
        await self.make_employee(3012, "Zavod Xodim", "Haydovchi")
        await self.send(3012, text="/start")
        logging.disable(logging.NOTSET)  # the tests switch logging off
        self.addCleanup(logging.disable, logging.CRITICAL)
        with mock.patch("services.telegram_group.send_video", side_effect=error), \
                mock.patch("services.telegram_group.send_check_in", side_effect=error), \
                self.assertLogs("services.telegram_group", "WARNING") as logs:
            sent = await self.check_in(3012, ZAVOD_POINT)
        self.assertSent(sent, "Kelganingiz qayd etildi")  # the employee does not feel it
        self.assertEqual([r.exc_info for r in logs.records], [None, None], "no traceback")
        self.assertIn("chat not found", logs.output[0])

    async def test_location_rules(self):
        await self._savdo_at(3002, "Eski bozor")
        # a video before the button is not an arrival
        sent = await self.send(3002, **self.VIDEO)
        self.assertSent(sent, "Avval pastdagi tugmani bosing", "✅ Keldim |location")
        self.assertEqual(self.sent_to(sent, SAVDO_GROUP, "video"), [])

        sent = await self.send(3002, **self.here(FAR_AWAY))
        self.assertSent(sent, "hududida emassiz", "✅ Keldim |location")  # the button again, to retry
        self.assertNotSent(sent, "dumaloq video")
        # a forward is marked with forward_origin only (Bot API 7.0), also with the sender hidden
        now = int(datetime.now().timestamp())
        for origin in ({"type": "user", "date": now, "sender_user": {"id": 3002, "is_bot": False, "first_name": "X"}},
                       {"type": "hidden_user", "date": now, "sender_user_name": "X"}):
            forwarded = {**self.here(SHOP_POINTS["Eski bozor"]), "forward_origin": origin}
            sent = await self.send(3002, **forwarded)
            self.assertSent(sent, "forward")
            self.assertNotSent(sent, "Joylashuv tasdiqlandi")
        # a copy ("Hide sender name" forward), a point from the map or a live location from
        # the 📎 menu is not a reply to the bot's message: not the button
        point = SHOP_POINTS["Eski bozor"]
        for location in ({"location": {"latitude": point[0], "longitude": point[1]}}, self.live(point)):
            sent = await self.send(3002, **location)
            self.assertSent(sent, "tugma orqali yuboring", "✅ Keldim |location")
            self.assertNotSent(sent, "Joylashuv tasdiqlandi")
        # a reply to a message of somebody else is not the button either
        not_bot = {**self.here(point)["reply_to_message"], "from": {"id": 3002, "is_bot": False, "first_name": "X"}}
        self.assertSent(await self.send(3002, location=self.here(point)["location"], reply_to_message=not_bot),
                        "tugma orqali yuboring")
        self.assertNotSent(await self.send(3002, **self.VIDEO), "qayd etildi")
        self.assertEqual(await self.query("SELECT COUNT(*) FROM attendance"), [(0,)])

        # the current (not live) location from the button is enough
        self.assertSent(await self.check_in(3002, SHOP_POINTS["Eski bozor"]), "Kelganingiz qayd etildi")

    async def test_video_long_after_the_location_is_refused(self):
        await self._savdo_at(3011, "Eski bozor")
        await self.send(3011, **self.here(SHOP_POINTS["Eski bozor"]))
        with mock.patch("handlers.location.time.time", return_value=datetime.now().timestamp() + 11 * 60):
            sent = await self.send(3011, **self.VIDEO)
        self.assertSent(sent, "ko'p vaqt o'tdi", "✅ Keldim |location")
        self.assertEqual(await self.query("SELECT COUNT(*) FROM attendance"), [(0,)])

    async def test_old_text_buttons_get_the_new_location_button(self):
        # keyboards of the previous version stay on the phones after the update
        await self._savdo_at(3009, "Eski bozor")
        self.assertSent(await self.send(3009, text="📍 Keldim"), "✅ Keldim |location |success")
        await self.check_in(3009, SHOP_POINTS["Eski bozor"])
        self.assertSent(await self.send(3009, text="📍 Ketdim"), "🚪 Ketdim |location |danger")

    async def test_second_shift_on_the_same_day_is_refused(self):
        await self._savdo_at(3003, "Koson Lyuba")
        await self.check_in(3003, SHOP_POINTS["Koson Lyuba"])
        sent = await self.check_out(3003, SHOP_POINTS["Koson Lyuba"])
        # the green button stays for tomorrow, the employee does not need /start
        self.assertSent(sent, "Ketganingiz qayd etildi", "Ertaga", "✅ Keldim |location |success")
        self.assertSent(await self.send(3003, **self.VIDEO), "allaqachon yakunlagansiz")

        # pressed the same day it records nothing and asks no video
        sent = await self.send(3003, **self.here(SHOP_POINTS["Koson Lyuba"]))
        self.assertSent(sent, "allaqachon yakunlagansiz", "✅ Keldim |location")
        self.assertNotSent(sent, "dumaloq video")
        self.assertEqual(await self.query("SELECT COUNT(*) FROM attendance"), [(1,)])

        # the next day the same button is the arrival
        await self.query("UPDATE attendance SET work_date = '2026-01-01'")
        self.assertSent(await self.check_in(3003, SHOP_POINTS["Koson Lyuba"]), "Kelganingiz qayd etildi")

    async def test_auto_close_only_at_night_by_the_schedule(self):
        await self.make_employee(3004, "Zavod Xodim", "Haydovchi")
        await self.query("UPDATE employees SET shift_start = '08:30', shift_end = '18:00' WHERE user_id = 3004")
        await self.send(3004, text="/start")
        await self.check_in(3004, ZAVOD_POINT)
        await self.send(3004, **self.here(ZAVOD_POINT))  # "Ketdim" pressed, the video never sent
        await self.query("UPDATE attendance SET check_in_time = '2026-12-11 08:42:12', "
                         "checkout_requested_at = '2026-12-11 08:43:00'")

        # the same day, even long after the video: nothing is closed
        start = len(self.log)
        await auto_close._check_and_close(self.bot, datetime(2026, 12, 11, 23, 59))
        await auto_close._check_and_close(self.bot, datetime(2026, 12, 12, 0, 59))
        self.assertEqual(self.log[start:], [])
        self.assertEqual(await self.query("SELECT auto_closed FROM attendance"), [(0,)])

        # 01:00 at night: closed at the planned end of the shift
        await auto_close._check_and_close(self.bot, datetime(2026, 12, 12, 1, 0))
        sent = self.log[start:]
        self.assertSent(self.sent_to(sent, ZAVOD_GROUP), "Avtomatik yopildi", "Zavod", "2026-12-11 18:00:00")
        self.assertSent(self.sent_to(sent, 3004), "grafik bo'yicha yakunlandi", "2026-12-11 18:00:00",
                        "✅ Keldim |location |success")  # the green button replaces the red one
        self.assertEqual(await self.query("SELECT auto_closed, check_out_time, work_hours FROM attendance"),
                         [(1, "2026-12-11 18:00:00", 9.30)])

    async def test_auto_close_without_a_schedule_and_after_the_close(self):
        await self.make_employee(3007, "Zavod Xodim", "Haydovchi")
        await self.send(3007, text="/start")
        await self.check_in(3007, ZAVOD_POINT)
        # checked in after 01:00: it waits for the next night
        await self.query("UPDATE attendance SET check_in_time = '2026-12-12 07:56:06'")
        await auto_close._check_and_close(self.bot, datetime(2026, 12, 12, 1, 30))
        await auto_close._check_and_close(self.bot, datetime(2026, 12, 12, 20, 0))
        self.assertEqual(await self.query("SELECT check_out_time FROM attendance"), [(None,)])
        await auto_close._check_and_close(self.bot, datetime(2026, 12, 13, 3, 0))  # a restart after 01:00
        self.assertEqual(await self.query("SELECT check_out_time FROM attendance"), [("2026-12-12 18:00:00",)])

    def test_planned_end(self):
        close = datetime(2026, 12, 12, 1, 0)
        self.assertEqual(auto_close.planned_end(datetime(2026, 12, 11, 22, 0), "06:00", close), close)
        self.assertEqual(auto_close.planned_end(datetime(2026, 12, 11, 19, 0), None, close), close)
        self.assertEqual(auto_close.planned_end(datetime(2026, 12, 11, 8, 0), "17:30", close),
                         datetime(2026, 12, 11, 17, 30))

    async def test_second_video_soon_after_check_in_is_not_leaving(self):
        await self.make_employee(3008, "Zavod Xodim", "Haydovchi")
        await self.send(3008, text="/start")
        await self.check_in(3008, ZAVOD_POINT)
        sent = await self.send(3008, **self.VIDEO)  # the late copy of the arrival video
        self.assertSent(sent, "kelganingiz qayd etilgan", "🚪 Ketdim |location")
        self.assertEqual(self.sent_to(sent, ZAVOD_GROUP), [], "no second video in the group")
        self.assertEqual(await self.query("SELECT checkout_requested_at, check_out_time FROM attendance"),
                         [(None, None)])

    async def test_auto_close_group_failure_does_not_stop_the_rest(self):
        await self.make_employee(3005, "Zavod Xodim", "Haydovchi")
        await self.send(3005, text="/start")
        await self.check_in(3005, ZAVOD_POINT)
        await self.query("UPDATE attendance SET check_in_time = '2026-01-01 08:00:00'")
        with mock.patch("services.telegram_group.send_auto_close", side_effect=RuntimeError("network")):
            start = len(self.log)
            await auto_close._check_and_close(self.bot)
        self.assertSent(self.sent_to(self.log[start:], 3005), "grafik bo'yicha yakunlandi")

    async def test_check_out_after_auto_close_does_not_overwrite_the_record(self):
        await self.make_employee(3006, "Zavod Xodim", "Haydovchi")
        await self.send(3006, text="/start")
        await self.check_in(3006, ZAVOD_POINT)
        await self.send(3006, **self.here(ZAVOD_POINT))
        await self.query("UPDATE attendance SET check_out_time = '2026-01-01 10:00:00', auto_closed = 1")
        sent = await self.send(3006, **self.VIDEO)
        self.assertSent(sent, "allaqachon yopilgan")
        self.assertEqual(await self.query("SELECT check_out_time FROM attendance"), [("2026-01-01 10:00:00",)])


# =====================================================================
# 4. Admin: departments, locations, groups
# =====================================================================
class CatalogTests(FlowTestCase):
    async def test_new_location_from_a_map_link_reaches_employees(self):
        self.assertSent(await self.send(OWNER, text="🗂 Bo'lim va filiallar"), "4 faol / 4")
        await self.press(OWNER, "ct:newloc")
        self.assertSent(await self.send(OWNER, text="eski BOZOR"), "Bu nom band")
        self.assertSent(await self.send(OWNER, text="Qarshi  do'koni"), "joylashuvini yuboring")
        self.assertSent(await self.send(OWNER, text="salom"), "aniqlab bo'lmadi")
        self.assertSent(await self.send(OWNER, text="https://example.com/?q=38.8,65.7"), "Faqat Google yoki Yandex")
        sent = await self.send(OWNER, text=YANDEX_LINK)
        self.assertIn({"type": "pin", "lat": 38.829001, "lon": 65.793878}, sent)
        self.assertSent(sent, "https://yandex.uz/maps/?pt=65.793878,38.829001")  # link to check the point

        await self.bot_added_to_group(-100333, "Qarshi guruhi")
        sent = await self.press(OWNER, "ct:ptok")
        self.assertSent(sent, "Savdo guruhi", "Zavod guruhi", "Qarshi guruhi", "Guruhsiz")
        await self.press(OWNER, "ct:g:-100333")
        await self.press(OWNER, f"ct:chk:{await self.department_id('Savdo')}")
        sent = await self.press(OWNER, "ct:chkok")
        self.assertSent(sent, "Filial yaratildi", "Qarshi guruhi", "Bo'limlar: Savdo", "yandex.uz/maps/?pt=")
        self.assertSent(await self.press(OWNER, "ct:chkok"), "eskirgan")  # double tap

        shop = await self.location_id("Qarshi do'koni")
        self.assertEqual((await db.get_location(shop))[2:5], (38.829001, 65.793878, -100333))

        await self.make_employee(4001, "Savdo Xodim", "Savdo")
        self.assertSent(await self.send(4001, text="/start"), f"loc:{shop}")
        await self.press(4001, f"loc:{shop}")
        sent = await self.check_in(4001, (38.829001, 65.793878))
        self.assertSent(self.sent_to(sent, -100333), "Keldi", "Qarshi do'koni")

    async def test_rename_and_move_keep_history(self):
        await self.make_employee(4002, "Savdo Xodim", "Savdo")
        shop = await self.location_id("Eski bozor")
        await self.send(4002, text="/start")
        await self.press(4002, f"loc:{shop}")
        await self.check_in(4002, SHOP_POINTS["Eski bozor"])

        await self.press(OWNER, f"ct:lname:{shop}")
        self.assertSent(await self.send(OWNER, text="Eski bozor markaz"), "Eski bozor markaz")
        self.assertEqual(await self.query("SELECT branch FROM attendance"), [("Eski bozor",)])  # history
        self.assertEqual(await self.query("SELECT last_branch FROM employees WHERE user_id = 4002"),
                         [("Eski bozor markaz",)])

        await self.press(OWNER, f"ct:lpoint:{shop}")
        lat, lon = SHOP_POINTS["Eski bozor"]
        sent = await self.send(OWNER, text=f"{lat + 0.001}, {lon}")
        self.assertSent(sent, "Eski joydan 111 metr")
        await self.press(OWNER, "ct:ptok")
        self.assertAlmostEqual((await db.get_location(shop))[2], lat + 0.001, places=6)

        sent = await self.check_out(4002, (lat + 0.001, lon))
        self.assertSent(sent, "Eski bozor markaz hududida tasdiqlandi")

        await self.press(OWNER, f"ct:dname:{await self.department_id('Savdo')}")
        await self.send(OWNER, text="Savdo bo'limi")
        self.assertEqual(await self.query("SELECT department FROM employees WHERE user_id = 4002"),
                         [("Savdo bo'limi",)])

    async def test_changes_that_would_strand_employees_are_refused(self):
        await self.make_employee(4003, "Zavod Xodim", "Haydovchi")
        zavod, haydovchi, savdo = (await self.location_id("Zavod"), await self.department_id("Haydovchi"),
                                   await self.department_id("Savdo"))

        # Zavod is the base work place: it cannot be deactivated, deleted or relinked
        self.assertNotSent(await self.press(OWNER, f"ct:loc:{zavod}"), f"ct:loff:{zavod}", f"ct:ldel:{zavod}")
        self.assertSent(await self.press(OWNER, f"ct:loffok:{zavod}"), "faolsizlantirib bo'lmaydi")
        self.assertSent(await self.press(OWNER, f"ct:ldelok:{zavod}"), "O'chirib bo'lmaydi")
        self.assertSent(await self.press(OWNER, f"ct:ldeps:{zavod}"), "faqat joylashuvi va guruhi")
        self.assertIsNotNone(await db.get_base_location())
        self.assertSent(await self.press(OWNER, f"ct:doff:{haydovchi}"), "1 ta faol xodim")

        # the only shop of a department with active employees cannot lose it
        shop = await self.location_id("Eski bozor")
        await db.set_department_locations(haydovchi, [shop])
        self.assertSent(await self.press(OWNER, f"ct:loff:{shop}"), "yagona filiali", "Haydovchi")
        await self.press(OWNER, f"ct:ldeps:{shop}")
        await self.press(OWNER, f"ct:chk:{haydovchi}")
        self.assertSent(await self.press(OWNER, "ct:chkok"), "Saqlab bo'lmaydi")
        await self.press(OWNER, "ct:cancel")

        await self.make_employee(4004, "Savdo Xodim", "Savdo")
        await self.press(OWNER, f"ct:dlocs:{savdo}")
        for row in await db.get_department_locations(savdo):
            await self.press(OWNER, f"ct:chk:{row[0]}")
        self.assertSent(await self.press(OWNER, "ct:chkok"), "Kamida bitta faol filial")
        self.assertEqual(len(await db.get_department_locations(savdo)), 3)

    async def test_open_shift_finishes_at_a_deactivated_location(self):
        await self.make_employee(4005, "Savdo Xodim", "Savdo")
        shop = await self.location_id("Lyuba Orzu bozor")
        await self.send(4005, text="/start")
        await self.press(4005, f"loc:{shop}")
        await self.check_in(4005, SHOP_POINTS["Lyuba Orzu bozor"])

        await self.press(OWNER, f"ct:loff:{shop}")
        self.assertSent(await self.press(OWNER, f"ct:loffok:{shop}"), "faol emas")

        self.restart()
        sent = await self.check_out(4005, SHOP_POINTS["Lyuba Orzu bozor"])
        self.assertSent(sent, "Lyuba Orzu bozor hududida tasdiqlandi")
        self.assertSent(self.sent_to(sent, SAVDO_GROUP), "Ketdi")

        sent = await self.send(4005, text="/start")
        self.assertNotSent(sent, f"loc:{shop}")  # no longer offered
        await self.press(OWNER, f"ct:lon:{shop}")
        self.assertSent(await self.send(4005, text="/start"), f"loc:{shop}")

    async def test_delete_only_what_was_never_used(self):
        used = await self.location_id("Eski bozor")
        await self.make_employee(4006, "Savdo Xodim", "Savdo")
        await self.send(4006, text="/start")
        await self.press(4006, f"loc:{used}")
        self.assertNotSent(await self.press(OWNER, f"ct:loc:{used}"), f"ct:ldel:{used}")
        self.assertSent(await self.press(OWNER, f"ct:ldelok:{used}"), "O'chirib bo'lmaydi")
        self.assertSent(await self.press(OWNER, f"ct:ddelok:{await self.department_id('Savdo')}"), "O'chirib bo'lmaydi")

        await self.press(OWNER, "ct:newdep")
        sent = await self.send(OWNER, text="Qorovul")
        self.assertSent(sent, f"ct:chk:{await self.location_id('Eski bozor')}")
        self.assertNotSent(sent, f"ct:chk:{await self.location_id('Zavod')}")  # Zavod is not a branch
        # no shop ticked: a department without branches, it works at Zavod
        self.assertSent(await self.press(OWNER, "ct:chkok"), "Bo'lim yaratildi", "Ish joyi: Zavod")
        guard = await self.department_id("Qorovul")
        await self.press(OWNER, f"ct:ddel:{guard}")
        await self.press(OWNER, f"ct:ddelok:{guard}")
        self.assertIsNone(await db.get_department_by_name("Qorovul"))
        self.assertEqual(await self.query("SELECT COUNT(*) FROM department_locations WHERE department_id = ?", guard),
                         [(0,)])

    async def test_groups_are_remembered_automatically(self):
        await self.bot_added_to_group(-100444, "Yangi guruh")
        self.assertEqual(await db.get_group(-100444), (-100444, "Yangi guruh", 1))
        await self.group_event(-100444, new_chat_title="Qayta nomlangan")
        self.assertEqual((await db.get_group(-100444))[1], "Qayta nomlangan")

        shop = await self.location_id("Koson Lyuba")
        await db.update_location_group(shop, -100444)
        await self.group_event(-100444, migrate_to_chat_id=-100555)  # became a supergroup
        self.assertEqual((await db.get_location(shop))[4], -100555)
        self.assertEqual((await db.get_group(-100444))[2], 0)

    async def test_location_without_a_group_still_works(self):
        shop = await self.location_id("Koson Lyuba")
        await self.press(OWNER, f"ct:lgroup:{shop}")
        self.assertSent(await self.press(OWNER, "ct:g:0"), "biriktirilmagan")
        await self.make_employee(4007, "Savdo Xodim", "Savdo")
        await self.send(4007, text="/start")
        await self.press(4007, f"loc:{shop}")
        sent = await self.check_in(4007, SHOP_POINTS["Koson Lyuba"])
        self.assertSent(sent, "Kelganingiz qayd etildi")
        self.assertFalse([e for e in sent if e.get("type") in ("msg", "video") and e.get("chat") != 4007])

    async def test_map_preview_is_deleted_once_the_admin_answers(self):
        deleted = lambda entries: [e for e in entries if e["type"] == "delete"]
        zavod = await self.location_id("Zavod")

        # "Qayta yuborish": the old preview goes away, the new point gets a new one
        await self.press(OWNER, f"ct:lpoint:{zavod}")
        await self.send(OWNER, text="38.81, 65.71")
        self.assertEqual(deleted(await self.press(OWNER, "ct:ptredo")), [{"type": "delete", "chat": OWNER, "message_id": 1001}])
        await self.send(OWNER, text="38.82, 65.72")
        # "To'g'ri"
        self.assertEqual(deleted(await self.press(OWNER, "ct:ptok")), [{"type": "delete", "chat": OWNER, "message_id": 1002}])

        # "Bekor qilish"
        await self.press(OWNER, f"ct:lpoint:{zavod}")
        await self.send(OWNER, text="38.83, 65.73")
        self.assertEqual(deleted(await self.press(OWNER, "ct:cancel")), [{"type": "delete", "chat": OWNER, "message_id": 1003}])
        self.assertEqual((await db.get_location(zavod))[2:4], (38.82, 65.72))  # the cancelled point is not saved

        # cancel with no preview on screen deletes nothing
        await self.press(OWNER, f"ct:lpoint:{zavod}")
        self.assertEqual(deleted(await self.press(OWNER, "ct:cancel")), [])

    async def test_wizard_buttons_are_stale_after_a_restart(self):
        await self.press(OWNER, f"ct:lpoint:{await self.location_id('Zavod')}")
        self.restart()
        self.assertSent(await self.press(OWNER, "ct:ptok"), "eskirgan")
        # browsing screens need no memory and keep working
        self.assertSent(await self.press(OWNER, "ct:locs"), "Savdo filiallari")

    async def test_employees_cannot_use_the_admin_catalog(self):
        await self.make_employee(4008, "Xodim", "Savdo")
        for data in ("ct:locs", f"ct:ldelok:{await self.location_id('Zavod')}", "ct:newloc"):
            self.assertFalse([e for e in await self.press(4008, data) if e["type"] == "edit"])
        self.assertNotSent(await self.send(4008, text="/filiallar"), "Bo'lim va filiallar")


# =====================================================================
# 5. Monthly tabel
# =====================================================================
class TabelTests(FlowTestCase):
    async def test_tabel_lists_every_shop_and_the_current_department_name(self):
        from openpyxl import load_workbook

        await self.make_employee(5001, "Tabel Xodim", "Savdo")
        today = datetime.now()
        for day, shop in ((1, "Eski bozor"), (2, "Koson Lyuba"), (3, "Eski bozor")):
            work_date = today.replace(day=day).strftime("%Y-%m-%d")
            await self.query(
                """INSERT INTO attendance (user_id, full_name, branch, work_date, check_in_time, check_out_time,
                                           work_hours, location_id) VALUES (5001, 'Tabel Xodim', ?, ?, ?, ?, 8, ?)""",
                shop, work_date, f"{work_date} 09:00:00", f"{work_date} 17:00:00", await self.location_id(shop),
            )
        await db.rename_department(await self.department_id("Savdo"), "Savdo bo'limi")

        # a factory worker: a row from before the catalog stored the DEPARTMENT name as the
        # branch, newer rows store the location; both are the same work place
        await self.make_employee(5002, "Zavod Xodim", "Ishlab chiqarish")
        for day, branch in ((1, "Ishlab chiqarish"), (2, "Zavod")):
            work_date = today.replace(day=day).strftime("%Y-%m-%d")
            await self.query(
                """INSERT INTO attendance (user_id, full_name, branch, work_date, check_in_time, check_out_time,
                                           work_hours, location_id) VALUES (5002, 'Zavod Xodim', ?, ?, ?, ?, 8, ?)""",
                branch, work_date, f"{work_date} 09:00:00", f"{work_date} 17:00:00", await self.location_id("Zavod"),
            )

        with mock.patch.object(excel, "TABLES_DIR", os.path.dirname(db.DB_PATH)):
            path = await excel.generate_monthly_tabel(today.year, today.month)
        sheet = load_workbook(path).active
        row = next(r for r in sheet.iter_rows(values_only=True) if r[0] == "Tabel Xodim")
        self.assertEqual(row[2:5], ("Savdo bo'limi", "—", "Eski bozor, Koson Lyuba"))
        factory = next(r for r in sheet.iter_rows(values_only=True) if r[0] == "Zavod Xodim")
        self.assertEqual(factory[2:5], ("Ishlab chiqarish", "—", "Zavod"))  # not "Ishlab chiqarish, Zavod"
        header = [cell.value for cell in sheet[1]]
        self.assertEqual(row[header.index("Umumiy ish kuni")], 3)
        self.assertEqual(row[header.index("Umumiy soat")], 24)

    async def test_lateness_column_is_negative_and_changes_nothing_else(self):
        from openpyxl import load_workbook

        await self.make_employee(5003, "Kech Xodim", "Savdo")
        await db.save_work_schedule(5003, "09:00", "18:00", 2_600_000)
        today = datetime.now()
        # (day, check-in, check-out): 1.5 h late, early, 15 min late; day 3 has a second,
        # later shift that day: only the FIRST check-in of a day counts
        shifts = [(1, "10:30", "18:00"), (2, "08:55", "17:55"), (3, "09:15", "13:00"), (3, "14:00", "18:00")]
        for day, check_in, check_out in shifts:
            work_date = today.replace(day=day).strftime("%Y-%m-%d")
            hours = (datetime.strptime(check_out, "%H:%M") - datetime.strptime(check_in, "%H:%M")).seconds / 3600
            await self.query(
                """INSERT INTO attendance (user_id, full_name, branch, work_date, check_in_time, check_out_time,
                                           work_hours, location_id) VALUES (5003, 'Kech Xodim', 'Eski bozor', ?, ?, ?, ?, ?)""",
                work_date, f"{work_date} {check_in}:00", f"{work_date} {check_out}:00", round(hours, 2),
                await self.location_id("Eski bozor"),
            )

        with mock.patch.object(excel, "TABLES_DIR", os.path.dirname(db.DB_PATH)):
            path = await excel.generate_monthly_tabel(today.year, today.month)
        sheet = load_workbook(path).active
        header = [cell.value for cell in sheet[1]]
        row = next(r for r in sheet.iter_rows(min_row=2) if r[0].value == "Kech Xodim")
        value = lambda title: row[header.index(title)].value

        self.assertEqual(value("Farq: kechikish (soat)"), -1.75)
        self.assertEqual(row[header.index("Farq: kechikish (soat)")].font.color.rgb[-6:], "C00000")
        # the other columns are exactly what they were without the lateness column
        worked = [7.5, 9.0, 7.75]  # day 3 = 3.75 + 4
        self.assertEqual(value("Umumiy soat"), sum(worked))
        self.assertEqual(value("Oylik norma (soat)"), sum(min(h, 9) for h in worked))
        self.assertEqual(value("Farq: ortiqcha (soat)"), 0)
        self.assertEqual(value("Ishlagan oylik (so'm)"), round(2_600_000 / 26 / 9 * sum(min(h, 9) for h in worked)))
        self.assertEqual(header.index("Farq: kechikish (soat)"), header.index("Farq: ortiqcha (soat)") + 1)

        # the header row and the name column are frozen and highlighted
        self.assertEqual(sheet.freeze_panes, "B2")
        self.assertEqual(sheet["A1"].fill.start_color.rgb[-6:], "DDEBF7")
        self.assertEqual(row[0].fill.start_color.rgb[-6:], "F2F2F2")

    async def test_employee_without_a_schedule_has_no_lateness(self):
        from openpyxl import load_workbook

        await self.make_employee(5004, "Grafiksiz Xodim", "Savdo")
        work_date = datetime.now().replace(day=1).strftime("%Y-%m-%d")
        await self.query(
            """INSERT INTO attendance (user_id, full_name, branch, work_date, check_in_time, check_out_time,
                                       work_hours) VALUES (5004, 'Grafiksiz Xodim', 'Eski bozor', ?, ?, ?, 8)""",
            work_date, f"{work_date} 11:00:00", f"{work_date} 19:00:00",
        )
        with mock.patch.object(excel, "TABLES_DIR", os.path.dirname(db.DB_PATH)):
            path = await excel.generate_monthly_tabel(datetime.now().year, datetime.now().month)
        sheet = load_workbook(path).active
        header = [cell.value for cell in sheet[1]]
        row = next(r for r in sheet.iter_rows(min_row=2, values_only=True) if r[0] == "Grafiksiz Xodim")
        self.assertIsNone(row[header.index("Farq: kechikish (soat)")])


class LateHoursTests(unittest.TestCase):
    def test_late_hours(self):
        from services.worktime import late_hours
        at = lambda text: datetime.strptime(text, "%Y-%m-%d %H:%M:%S")
        self.assertEqual(late_hours(at("2026-11-02 10:30:00"), "09:00"), 1.5)
        self.assertEqual(late_hours(at("2026-11-02 08:40:00"), "09:00"), 0.0)   # early
        self.assertEqual(late_hours(at("2026-11-02 09:00:00"), "09:00"), 0.0)   # on time
        self.assertEqual(late_hours(at("2026-11-02 22:30:00"), "22:00"), 0.5)   # night shift
        self.assertEqual(late_hours(at("2026-11-03 00:30:00"), "22:00"), 2.5)   # after midnight
        self.assertEqual(late_hours(at("2026-11-02 21:50:00"), "22:00"), 0.0)
