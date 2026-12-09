"""
The HR contact in interview messages, "✅ Suhbatga keldim", and the answer to an
invited candidate's messages (handlers/interview.py, handlers/company.py, services/hr_messages.py).

Run:  python -m unittest discover -s tests -t . -v
"""
from datetime import date, datetime, timedelta

import database as db
from handlers import company
from services import hr_messages, hr_tasks
from tests.flow_harness import OWNER
from tests.test_interview_flow import USER, HiringTestCase

CONTACT = "Maftuna (HR) — +998 90 123 45 67, @maftuna_hr"


class HelperTests(HiringTestCase):
    async def test_username(self):
        self.assertEqual(hr_messages.contact_username(CONTACT), "maftuna_hr")
        self.assertIsNone(hr_messages.contact_username("Maftuna +998901234567"))
        self.assertIsNone(hr_messages.contact_username("mail: hr@lyuba.uz"))
        self.assertIsNone(hr_messages.contact_username(None))
        from handlers.interview import candidate_keyboard
        self.assertEqual(candidate_keyboard(7, CONTACT).inline_keyboard[-1][0].url, "https://t.me/maftuna_hr")
        self.assertEqual(len(candidate_keyboard(7, "Maftuna +998901234567").inline_keyboard), 2)


class InterviewContactTests(HiringTestCase):
    async def set_contact(self, text: str = CONTACT):
        await self.press(OWNER, f"co:t:{company.HR}")
        return await self.send(OWNER, text=text)

    def buttons(self, entries) -> str:
        return self._dump([e.get("buttons") for e in entries])

    async def test_admin_enters_the_contact(self):
        home = await self.send(OWNER, text="🏛 Kompaniya haqida")
        self.assertSent(home, "📞 Suhbat uchun kontakt", f"co:s:{company.HR}")
        self.assertSent(await self.press(OWNER, f"co:s:{company.HR}"), "yo'q", f"co:t:{company.HR}")
        self.assertSent(await self.press(OWNER, f"co:t:{company.HR}"), "Maftuna (HR)")
        self.assertSent(await self.send(OWNER, text="x" * 301), "Juda uzun")
        sent = await self.send(OWNER, text=CONTACT)
        self.assertSent(sent, "Kelganingizda bog'laning: Maftuna (HR)", "HR'ga yozish")
        self.assertEqual(await hr_messages.load_contact(), CONTACT)

        # not a candidate button
        self.assertNotIn("Suhbat uchun kontakt", self._dump([{"b": str(await company.candidate_menu())}]))

        await self.press(OWNER, f"co:dy:{company.HR}")
        self.assertIsNone(await hr_messages.load_contact())

    async def test_invitation_and_reminder_carry_the_contact(self):
        a = self.app_id
        await self.press(OWNER, f"hr:inv:{a}")
        day = date.today() + timedelta(days=3)
        await self.press(OWNER, "iv:day:other")
        await self.send(OWNER, text=f"{day:%d.%m.%Y}")
        await self.press(OWNER, "iv:hour:10")
        await self.press(OWNER, "iv:min:00")
        await self.press(OWNER, f"iv:loc:{await self.location_id('Eski bozor')}")
        self.assertSent(await self.press(OWNER, "iv:note:none"), "kontakt kiritilmagan")

        await self.set_contact()
        await self.press(OWNER, f"hr:inv:{a}")  # the wizard again, now with the contact
        await self.press(OWNER, "iv:day:other")
        await self.send(OWNER, text=f"{day:%d.%m.%Y}")
        await self.press(OWNER, "iv:hour:10")
        await self.press(OWNER, "iv:min:00")
        await self.press(OWNER, f"iv:loc:{await self.location_id('Eski bozor')}")
        preview = await self.press(OWNER, "iv:note:none")
        self.assertSent(preview, "Kelganingizda bog'laning: Maftuna")
        self.assertNotSent(preview, "kontakt kiritilmagan")

        sent = self.sent_to(await self.press(OWNER, "iv:send"), USER)
        self.assertSent(sent, "Kelganingizda bog'laning: Maftuna (HR) — +998 90 123 45 67",
                        f"ar:{a}", f"rq:{a}", "HR'ga yozish")

        # the reminder: the contact and the same buttons
        await self.query("UPDATE applications SET invited_at = ? WHERE id = ?",
                         (datetime.now() - timedelta(days=5)).strftime("%Y-%m-%d %H:%M:%S"), a)
        self.log.clear()
        await hr_tasks.send_reminders(self.bot, datetime.combine(day - timedelta(days=1), datetime.min.time())
                                      .replace(hour=18))
        reminder = self.sent_to(self.log, USER)
        self.assertSent(reminder, "ertaga suhbatingiz bor", "Kelganingizda bog'laning", f"ar:{a}")

    async def test_arrived_on_the_interview_day(self):
        await self.set_contact()
        a = self.app_id
        await self.invite_directly(datetime.now() + timedelta(days=2))
        self.assertSent(await self.press(USER, f"ar:{a}"), "o'sha kuni")
        self.assertIsNone((await db.get_application_details(a))["arrived_at"])

        await self.invite_directly(datetime.now().replace(hour=23, minute=59))
        sent = await self.press(USER, f"ar:{a}")
        self.assertSent(self.sent_to(sent, USER), "adminga bildirdik", "Kelganingizda bog'laning")
        self.assertSent(self.sent_to(sent, OWNER), "Valiyev Ali", "suhbatga keldi")
        self.assertSent(sent, "Kadr keldi")  # the card
        self.assertIsNotNone((await db.get_application_details(a))["arrived_at"])

        again = await self.press(USER, f"ar:{a}")
        self.assertSent(again, "allaqachon")
        self.assertEqual(self.sent_to(again, OWNER), [])

        # someone else's button, a closed application
        self.assertSent(await self.press(USER + 1, f"ar:{a}"), "eskirgan")
        await db.reject_application(a, None)
        self.assertSent(await self.press(USER, f"ar:{a}"), "eskirgan")

    async def test_moving_the_interview_resets_the_arrival(self):
        a = self.app_id
        await self.invite_directly(datetime.now().replace(hour=23, minute=59))
        await self.press(USER, f"ar:{a}")
        await self.invite_directly(datetime.now() + timedelta(days=2))
        self.assertIsNone((await db.get_application_details(a))["arrived_at"])

    async def test_invited_candidate_writing_gets_the_interview(self):
        await self.set_contact()
        a = self.app_id
        await self.invite_directly(datetime.now().replace(hour=23, minute=59))
        sent = self.sent_to(await self.send(USER, text="Suhbatga keldim"), USER)
        self.assertSent(sent, "Bugun suhbatingiz bor", "23:59", "Eski bozor",
                        "Kelganingizda bog'laning", "Suhbatga keldim", f"ar:{a}")
        self.assertNotSent(sent, "ko'rib chiqilmoqda")

        await self.invite_directly(datetime.now() + timedelta(days=3))
        sent = self.sent_to(await self.send(USER, text="salom"), USER)
        self.assertSent(sent, "suhbatga taklif qilingansiz", f"rq:{a}")

        # the day has passed, no result yet
        await self.invite_directly(datetime.now() - timedelta(days=1))
        sent = self.sent_to(await self.send(USER, text="javob qachon?"), USER)
        self.assertSent(sent, "Suhbat natijasi ko'rib chiqilmoqda", "Kelganingizda bog'laning")
        self.assertNotSent(sent, f"ar:{a}")

    async def test_pending_candidate_still_hears_under_review(self):
        self.assertSent(await self.send(USER, text="salom"), "Arizangiz ko'rib chiqilmoqda")
