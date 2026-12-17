"""
Employees hired without the bot: invite links (handlers/invites.py).

Run:  python -m unittest discover -s tests -t . -v
"""
import re
from datetime import timedelta

import database as db
from handlers.application import send_application_card
from services import bot_switch
from tests.flow_harness import OWNER, FlowTestCase

PERSON = 7701
LINK = re.compile(r"https://t\.me/lyuba_test_bot\?start=(j[A-Za-z0-9_-]+)")


class InviteTests(FlowTestCase):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        old_link = bot_switch.new_bot_link
        bot_switch.new_bot_link = "https://t.me/lyuba_test_bot"
        self.addCleanup(setattr, bot_switch, "new_bot_link", old_link)

    async def make_invite(self, name: str = "Turayev Safarali", department: str = "Ishlab chiqarish") -> str:
        """Ishlab chiqarish: no positions, one work place (Zavod) -> the link at once."""
        await self.press(OWNER, "jn:new")
        await self.send(OWNER, text=name)
        sent = await self.press(OWNER, f"jn:d:{await self.department_id(department)}")
        return LINK.search(self._dump(sent)).group(1)

    async def test_admin_creates_a_link(self):
        sent = await self.send(OWNER, text="👥 Xodimlar")
        self.assertSent(sent, "Hozircha faol xodim yo'q", "jn:new")
        self.assertNotSent(sent, "jn:list")

        self.assertSent(await self.press(OWNER, "jn:new"), "ism-familiyasini yozing", "jn:c")
        self.assertSent(await self.send(OWNER, text="12"), "matn bilan")
        sent = await self.send(OWNER, text="  Turayev   Safarali ")
        self.assertSent(sent, "<b>Turayev Safarali</b>", "Qaysi bo'limda ishlaydi", "Savdo", "jn:c")
        self.assertEqual(await db.list_open_invites(), [], "no link before the place is chosen")
        savdo = await self.department_id("Savdo")
        sent = await self.press(OWNER, f"jn:d:{savdo}")
        self.assertSent(sent, "Qaysi filialda ishlaydi", "Eski bozor", "jn:dl")
        self.assertSent(await self.press(OWNER, "jn:dl"), "Qaysi bo'limda ishlaydi")
        await self.press(OWNER, f"jn:d:{savdo}")
        sent = await self.press(OWNER, f"jn:l:{await self.location_id('Eski bozor')}")
        self.assertSent(sent, "<b>Turayev Safarali</b> uchun taklif havolasi", "Savdo · Eski bozor",
                        "Bir marta ishlaydi", "darhol video", "📤 Ulashish", "jn:x:1")
        self.assertTrue(LINK.search(self._dump(sent)))
        self.assertEqual((await db.get_invite(1))["full_name"], "Turayev Safarali")

        self.assertSent(await self.send(OWNER, text="👥 Xodimlar"), "Taklif havolalari (1)", "jn:list")
        listed = await self.press(OWNER, "jn:list")
        self.assertSent(listed, "Turayev Safarali", "Savdo · Eski bozor", "jn:xl:1", "emps:home")
        self.assertSent(await self.press(OWNER, "emps:home"), "jn:new")

    async def test_the_name_prompt_can_be_cancelled(self):
        await self.press(OWNER, "jn:new")
        self.assertSent(await self.press(OWNER, "jn:c"), "Bekor qilindi")
        self.assertSent(await self.send(OWNER, text="/help"), "yo'riqnomasi")  # not taken as a name
        self.assertEqual(await db.list_open_invites(), [])

    async def test_person_joins_at_the_place_the_admin_chose(self):
        token = await self.make_invite()
        sent = await self.send(PERSON, text=f"/start {token}")
        to_person = self.sent_to(sent, PERSON)
        self.assertSent(to_person, "Turayev Safarali", "jamoasiga xush kelibsiz", "Ishlab chiqarish · Zavod",
                        "✅ Keldim |location")
        self.assertNotSent(to_person, "Bo'sh ish o'rinlari", "ariza", "Qaysi bo'limda", "filialingizni")
        self.assertSent(self.sent_to(sent, OWNER), "Turayev Safarali", "xodim bo'ldi", "Ishlab chiqarish",
                        "Telegram: Test")
        self.assertTrue(await db.is_employee_approved(PERSON))
        self.assertEqual((await db.get_employee_placement(PERSON))[0], await self.department_id("Ishlab chiqarish"))

        # the usual employee flow goes on
        self.assertSent(await self.send(PERSON, text="/start"), "Ishlab chiqarish", "✅ Keldim |location")

        # the link works once
        other = await self.send(PERSON + 1, text=f"/start {token}")
        self.assertSent(other, "havolasi ishlamaydi")
        self.assertFalse(await db.is_employee_approved(PERSON + 1))
        # the same person again: the usual /start, no error
        self.assertNotSent(await self.send(PERSON, text=f"/start {token}"), "ishlamaydi", "allaqachon")

    async def test_cancelled_and_expired_links(self):
        token = await self.make_invite()
        self.assertSent(await self.press(OWNER, "jn:x:1"), "bekor qilindi")
        self.assertSent(await self.send(PERSON, text=f"/start {token}"), "havolasi ishlamaydi")
        self.assertSent(await self.press(OWNER, "jn:x:1"), "allaqachon")

        token = await self.make_invite("Karimov Bek")
        await self.query("UPDATE employee_invites SET expires_at = '2000-01-01 00:00:00' WHERE token = ?", token[1:])
        self.assertSent(await self.send(PERSON, text=f"/start {token}"), "havolasi ishlamaydi")
        self.assertSent(await self.send(PERSON, text="/start j0000000000"), "havolasi ishlamaydi")
        self.assertFalse(await db.is_employee_approved(PERSON))

    async def test_an_employee_already(self):
        await self.make_employee(PERSON, "Ali Valiyev", "Savdo")
        token = await self.make_invite()
        sent = await self.send(PERSON, text=f"/start {token}")
        self.assertSent(sent, "allaqachon xodimlar ro'yxatidasiz")
        self.assertEqual(len(await db.list_open_invites()), 1, "the link stays unused")

    async def test_blocked_person(self):
        app_id = await db.submit_application(PERSON, None, kind=db.KIND_UPLOAD, full_name="X", phone="+998900000000",
                                             department_id=await self.department_id("Savdo"),
                                             expected_salary=1, resume_file_id="f", resume_file_type="photo")
        await db.decide_application(app_id, db.STATUS_BLOCKED)
        token = await self.make_invite()
        sent = await self.send(PERSON, text=f"/start {token}")
        self.assertEqual(self.sent_to(sent, PERSON), [])
        self.assertSent(self.sent_to(sent, OWNER), "bloklangan foydalanuvchi", "Blokdan chiqarish")
        self.assertFalse(await db.is_employee_approved(PERSON))

    async def test_open_application_counts_as_hired(self):
        app_id = await db.submit_application(PERSON, None, kind=db.KIND_UPLOAD, full_name="X", phone="+998900000000",
                                             department_id=await self.department_id("Savdo"),
                                             expected_salary=1, resume_file_id="f", resume_file_type="photo")
        await send_application_card(self.bot, app_id)
        token = await self.make_invite()
        sent = await self.send(PERSON, text=f"/start {token}")
        self.assertSent(self.sent_to(sent, OWNER), "ishga qabul qilindi")
        self.assertSent(sent, "Ishga qabul qilindi")  # the card
        self.assertEqual((await db.get_application_details(app_id))["status"], db.STATUS_APPROVED)

    async def test_former_employee_comes_back(self):
        await self.make_employee(PERSON, "Eski Ism", "Savdo")
        await db.deactivate_employee(PERSON)
        token = await self.make_invite("Yangi Ism")
        sent = await self.send(PERSON, text=f"/start {token}")
        self.assertSent(sent, "Ishlab chiqarish · Zavod", "✅ Keldim |location")  # the admin's choice, not the old one
        self.assertTrue(await db.is_employee_approved(PERSON))
        self.assertEqual((await db.get_employee_short(PERSON))[0], "Yangi Ism")

    async def test_plain_start_and_vacancy_links_are_unchanged(self):
        sent = await self.send(PERSON, text="/start")
        self.assertSent(sent, "Assalomu alaykum! <b>Lyuba</b>")
        self.assertNotSent(sent, "havolasi ishlamaydi")
        self.assertNotSent(await self.send(PERSON, text="/start v99"), "havolasi ishlamaydi")

    async def test_valid_for_three_days(self):
        await self.make_invite()
        invite = await db.get_invite(1)
        from datetime import datetime
        created = datetime.strptime(invite["created_at"], "%Y-%m-%d %H:%M:%S")
        expires = datetime.strptime(invite["expires_at"], "%Y-%m-%d %H:%M:%S")
        self.assertEqual(expires - created, timedelta(days=3))

    async def test_shop_and_position_chosen_by_the_admin(self):
        savdo = await self.department_id("Savdo")
        position_id = (await db.create_positions(savdo, ["Sotuvchi"]))[0]
        shop = await self.location_id("Eski bozor")
        await self.press(OWNER, "jn:new")
        await self.send(OWNER, text="Karimov Bek")
        self.assertSent(await self.press(OWNER, f"jn:d:{savdo}"), "Lavozimini tanlang", f"jn:p:{position_id}")
        self.assertSent(await self.press(OWNER, f"jn:p:{position_id}"), "Savdo · Sotuvchi", "Qaysi filialda")
        sent = await self.press(OWNER, f"jn:l:{shop}")
        token = LINK.search(self._dump(sent)).group(1)
        self.assertSent(sent, "Savdo · Sotuvchi · Eski bozor")

        sent = await self.send(PERSON, text=f"/start {token}")
        self.assertSent(sent, "Savdo · Sotuvchi · Eski bozor", "✅ Keldim |location")
        self.assertNotSent(sent, "filialingizni tanlang")
        job = await db.get_employee_job(PERSON)
        self.assertEqual((job[1], job[3]), (savdo, position_id))
        self.assertEqual((await db.get_employee_placement(PERSON))[1], shop)

    async def test_a_deactivated_shop_is_asked_again(self):
        savdo = await self.department_id("Savdo")
        shop = await self.location_id("Eski bozor")
        await self.press(OWNER, "jn:new")
        await self.send(OWNER, text="Karimov Bek")
        await self.press(OWNER, f"jn:d:{savdo}")
        token = LINK.search(self._dump(await self.press(OWNER, f"jn:l:{shop}"))).group(1)
        await db.set_location_active(shop, False)
        sent = await self.send(PERSON, text=f"/start {token}")
        self.assertSent(sent, "filialingizni tanlang")
        self.assertNotSent(sent, "Qaysi bo'limda")

    async def test_wizard_buttons_after_a_restart(self):
        await self.press(OWNER, "jn:new")
        await self.send(OWNER, text="Karimov Bek")
        self.restart()
        self.assertSent(await self.press(OWNER, f"jn:d:{await self.department_id('Savdo')}"), "eskirgan")
        self.assertEqual(await db.list_open_invites(), [])
