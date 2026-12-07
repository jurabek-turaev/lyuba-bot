"""
Admin: the tabel for a chosen period (handlers/tabel.py, services/excel.py).

Run:  python -m unittest discover -s tests -t . -v
"""
import os
import unittest
from datetime import date, timedelta
from unittest import mock

from openpyxl import load_workbook

import database as db
from handlers import tabel
from services import excel
from tests.flow_harness import OWNER, FlowTestCase

WORKER = 8001


class PeriodHelperTests(unittest.TestCase):
    def test_month_parts(self):
        parts = excel.month_parts(date(2026, 10, 30), date(2026, 12, 2))
        self.assertEqual([(p[0], p[-1]) for p in parts], [
            (date(2026, 10, 30), date(2026, 10, 31)),
            (date(2026, 11, 1), date(2026, 11, 30)),
            (date(2026, 12, 1), date(2026, 12, 2)),
        ])
        self.assertEqual(excel._sheet_title(parts[1]), "11.2026")
        self.assertEqual(excel._sheet_title(parts[2]), "12.2026 (01–02)")

    def test_twelve_months_at_most(self):
        today = date(2026, 12, 7)
        self.assertEqual(tabel.latest_end(date(2026, 1, 15), today), date(2026, 12, 7))
        self.assertEqual(tabel.latest_end(date(2025, 3, 10), today), date(2026, 2, 28))
        self.assertEqual(tabel.latest_end(date(2025, 12, 31), today), date(2026, 11, 30))

    def test_menu_buttons_in_order(self):
        text, markup = tabel.menu_screen(date(2026, 12, 7))
        labels = [row[0].text for row in markup.inline_keyboard]
        self.assertEqual(labels[:4], ["📅 Joriy oy (01.12 – 07.12)", "⏮ O'tgan oy (Noyabr)",
                                      "🗓 Oxirgi 3 oy (01.10 – 07.12)", "📆 Sana tanlash"])
        # January: the previous month is December of the year before
        _, markup = tabel.menu_screen(date(2027, 1, 3))
        self.assertEqual(markup.inline_keyboard[1][0].text, "⏮ O'tgan oy (Dekabr)")
        self.assertEqual(markup.inline_keyboard[2][0].text, "🗓 Oxirgi 3 oy (01.11 – 03.01)")


class TabelFlowTests(FlowTestCase):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        patcher = mock.patch.object(excel, "TABLES_DIR", os.path.dirname(db.DB_PATH))
        patcher.start()
        self.addCleanup(patcher.stop)
        self.today = date.today()
        self.this_month = self.today.replace(day=1)
        self.last_month = tabel._first_of_month(self.today, 1)

    async def worked(self, user_id: int, name: str, day: date, hours: float, check_in: str = "09:00"):
        await self.query(
            """INSERT INTO attendance (user_id, full_name, branch, work_date, check_in_time, check_out_time,
                                       work_hours, location_id) VALUES (?, ?, 'Eski bozor', ?, ?, ?, ?, ?)""",
            user_id, name, day.isoformat(), f"{day} {check_in}:00", f"{day} 18:00:00", hours,
            await self.location_id("Eski bozor"),
        )

    def documents(self, entries) -> list:
        return [e for e in entries if e.get("type") == "doc" and e.get("chat") == OWNER]

    async def test_tabel_command_and_button_show_the_periods(self):
        for text in ("/tabel", "📊 Tabel"):
            sent = await self.send(OWNER, text=text)
            self.assertSent(sent, "qaysi davr uchun", "tb:cur", "tb:prev", "tb:3m", "tb:pick")
            self.assertEqual(self.documents(sent), [])

    async def test_current_and_previous_month(self):
        await self.make_employee(WORKER, "Ali Valiyev", "Savdo")
        await self.worked(WORKER, "Ali Valiyev", self.this_month, 8)
        await self.worked(WORKER, "Ali Valiyev", self.last_month, 6)

        sent = await self.press(OWNER, "tb:cur")
        (doc,) = self.documents(sent)
        self.assertSent([doc], f"{self.this_month:%m.%Y} oyi uchun tabel")
        self.assertNotSent([doc], "hozirgi sozlamalar")
        self.assertSent(sent, "Tabel yuborildi")

        sent = await self.press(OWNER, "tb:prev")
        (doc,) = self.documents(sent)
        self.assertSent([doc], f"{self.last_month:%m.%Y} oyi uchun tabel", "hozirgi sozlamalar")
        sheet = load_workbook(os.path.join(os.path.dirname(db.DB_PATH),
                                           f"Tabel_{self.last_month:%m-%Y}.xlsx")).active
        self.assertEqual(sheet.title, f"{self.last_month:%m.%Y}")
        header = [c.value for c in sheet[1]]
        row = next(r for r in sheet.iter_rows(min_row=2, values_only=True) if r[0] == "Ali Valiyev")
        self.assertEqual(row[header.index("Umumiy soat")], 6)

    async def test_three_months_make_one_sheet_per_month_and_a_summary(self):
        await self.make_employee(WORKER, "Ali Valiyev", "Savdo")
        await db.save_work_schedule(WORKER, "09:00", "18:00", 2_600_000)
        await self.make_employee(WORKER + 1, "Bobur Karimov", "Savdo")
        two_back = tabel._first_of_month(self.today, 2)
        await self.worked(WORKER, "Ali Valiyev", two_back, 10, "10:00")        # 1 h overtime, 1 h late
        await self.worked(WORKER, "Ali Valiyev", two_back + timedelta(days=1), 9)
        await self.worked(WORKER, "Ali Valiyev", self.this_month, 4.5)
        await self.worked(WORKER + 1, "Bobur Karimov", self.last_month, 7)
        await self.worked(WORKER, "Ali Valiyev", two_back - timedelta(days=1), 8)  # before the period

        sent = await self.press(OWNER, "tb:3m")
        (doc,) = self.documents(sent)
        self.assertSent([doc], f"Tabel: {two_back:%d.%m.%Y} – {self.today:%d.%m.%Y}", "Umumiy", "hozirgi sozlamalar")

        path = os.path.join(os.path.dirname(db.DB_PATH),
                            f"Tabel_{two_back:%d.%m.%Y}-{self.today:%d.%m.%Y}.xlsx")
        book = load_workbook(path)
        last_title = excel._sheet_title(excel.month_parts(self.this_month, self.today)[0])
        self.assertEqual(book.sheetnames, ["Umumiy", f"{two_back:%m.%Y}", f"{self.last_month:%m.%Y}", last_title])
        self.assertEqual(book.active.title, "Umumiy")

        summary = book["Umumiy"]
        header = [c.value for c in summary[1]]
        ali = next(r for r in summary.iter_rows(min_row=2, values_only=True) if r[0] == "Ali Valiyev")
        value = lambda title: ali[header.index(title)]
        self.assertEqual(value(f"{two_back:%m.%Y}: ish kuni"), 2)
        self.assertEqual(value(f"{two_back:%m.%Y}: soat"), 19)
        self.assertEqual(value(f"{self.last_month:%m.%Y}: ish kuni"), 0)
        self.assertEqual((value("Jami ish kuni"), value("Jami soat")), (3, 23.5))
        self.assertEqual((value("Jami ortiqcha (soat)"), value("Jami kechikish (soat)")), (1, -1))
        rate = 2_600_000 / 26 / 9
        earned = round(rate * 18) + round(rate * 4.5)  # every month is paid on its own
        self.assertEqual(value("Jami ishlagan oylik (so'm)"), earned)

        bobur = next(r for r in summary.iter_rows(min_row=2, values_only=True) if r[0] == "Bobur Karimov")
        self.assertEqual(bobur[header.index("Jami soat")], 7)
        self.assertIsNone(bobur[header.index("Jami ishlagan oylik (so'm)")])  # no schedule

        # a month sheet keeps the usual layout and only its own days
        month_sheet = book[f"{two_back:%m.%Y}"]
        month_header = [c.value for c in month_sheet[1]]
        self.assertEqual(month_header[5], f"{two_back:%d.%m.%Y}")
        self.assertIn("Ishlagan oylik (so'm)", month_header)
        self.assertEqual(month_sheet.freeze_panes, "B2")

    async def test_calendar_from_and_to(self):
        await self.make_employee(WORKER, "Ali Valiyev", "Savdo")
        await self.worked(WORKER, "Ali Valiyev", self.last_month, 8)
        await self.worked(WORKER, "Ali Valiyev", self.today, 5)

        sent = await self.press(OWNER, "tb:pick")
        self.assertSent(sent, "Boshlanish sanasini", f"tb:sd:{self.today:%Y%m%d}", f"tb:s:{self.last_month:%Y%m}")
        self.assertNotSent(sent, f"tb:s:{self.this_month + timedelta(days=31):%Y%m}")  # no future month
        if self.today.day < 28:
            self.assertNotSent(sent, f"tb:sd:{self.today + timedelta(days=1):%Y%m%d}")  # no future day

        sent = await self.press(OWNER, f"tb:s:{self.last_month:%Y%m}")
        self.assertSent(sent, f"tb:sd:{self.last_month:%Y%m%d}")
        self.assertNotSent(sent, f"tb:s:{tabel._first_of_month(self.today, 2):%Y%m}")  # no data before

        start = self.last_month
        sent = await self.press(OWNER, f"tb:sd:{start:%Y%m%d}")
        self.assertSent(sent, f"Boshlanish: <b>{start:%d.%m.%Y}</b>", f"•{start.day}•",
                        f"tb:ed:{start:%Y%m%d}:{start:%Y%m%d}", f"tb:e:{start:%Y%m%d}:{self.this_month:%Y%m}")

        sent = await self.press(OWNER, f"tb:ed:{start:%Y%m%d}:{self.today:%Y%m%d}")
        (doc,) = self.documents(sent)
        self.assertSent([doc], f"Tabel: {start:%d.%m.%Y} – {self.today:%d.%m.%Y}")

        # one day only
        sent = await self.press(OWNER, f"tb:ed:{self.today:%Y%m%d}:{self.today:%Y%m%d}")
        self.assertEqual(len(self.documents(sent)), 1)

    async def test_wrong_and_forged_dates(self):
        await self.make_employee(WORKER, "Ali Valiyev", "Savdo")
        long_ago = self.today - timedelta(days=500)
        await self.worked(WORKER, "Ali Valiyev", long_ago, 8)

        tomorrow = self.today + timedelta(days=1)
        self.assertSent(await self.press(OWNER, f"tb:sd:{tomorrow:%Y%m%d}"), "eskirgan")
        self.assertSent(await self.press(OWNER, f"tb:ed:{self.today:%Y%m%d}:{self.today - timedelta(days=1):%Y%m%d}"),
                        "eskirgan")  # the end before the start
        self.assertSent(await self.press(OWNER, f"tb:ed:{long_ago:%Y%m%d}:{self.today:%Y%m%d}"),
                        "eskirgan")  # more than 12 months
        self.assertSent(await self.press(OWNER, "tb:ed:2026xx01:20261201"), "eskirgan")
        self.assertEqual(self.documents(self.log), [])

    async def test_empty_period_and_no_data(self):
        self.assertSent(await self.press(OWNER, "tb:pick"), "Hali davomat yozuvi yo'q")
        sent = await self.press(OWNER, "tb:prev")
        self.assertSent(sent, "Bu davrda davomat yozuvi yo'q", "tb:menu")
        self.assertEqual(self.documents(sent), [])

    async def test_employees_cannot_get_the_tabel(self):
        await self.make_employee(WORKER, "Ali Valiyev", "Savdo")
        await self.worked(WORKER, "Ali Valiyev", self.today, 8)
        sent = await self.press(WORKER, "tb:cur")
        self.assertEqual([e for e in sent if e.get("type") == "doc"], [])
        self.assertNotSent(await self.send(WORKER, text="/tabel"), "qaysi davr")
