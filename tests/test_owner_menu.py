"""
The admin menu stays on the owner's screen (handlers/menu.py, OwnerMenuMiddleware).

Run:  python -m unittest discover -s tests -t . -v
"""
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup, ReplyKeyboardRemove

from handlers import menu
from tests.flow_harness import OWNER, ZAVOD_POINT, FlowTestCase

WORKER = 8101
INLINE = InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="x", callback_data="x")]])


class OwnerMenuTests(FlowTestCase):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.bot.session.middleware(menu.OwnerMenuMiddleware())

    def has_menu(self, entry) -> bool:
        return menu.BTN_TABEL in entry["buttons"]

    async def test_plain_messages_to_the_owner_carry_the_menu(self):
        await self.bot.send_message(OWNER, "Yangi ariza keldi")
        await self.bot.send_message(OWNER, "Tugadi", reply_markup=ReplyKeyboardRemove())
        await self.bot.send_message(WORKER, "Salom")
        owner_msgs = self.sent_to(self.log, OWNER)
        self.assertTrue(all(self.has_menu(e) for e in owner_msgs))
        self.assertEqual(self.sent_to(self.log, WORKER)[0]["buttons"], [])

    async def test_a_carrier_after_many_inline_messages(self):
        for _ in range(menu.CARRIER_AFTER):
            await self.bot.send_message(OWNER, "kartochka", reply_markup=INLINE)
        self.assertNotSent(self.log, menu.CARRIER_TEXT)
        await self.bot.send_message(OWNER, "kartochka", reply_markup=INLINE)
        carriers = [e for e in self.log if e.get("text") == menu.CARRIER_TEXT]
        self.assertEqual(len(carriers), 1)
        self.assertTrue(self.has_menu(carriers[0]))
        self.assertEqual(self.log[-1]["text"], "kartochka")  # the card stays the newest message

        # a plain message carries the menu itself: the count starts again
        await self.bot.send_message(OWNER, "matn")
        for _ in range(menu.CARRIER_AFTER):
            await self.bot.send_message(OWNER, "kartochka", reply_markup=INLINE)
        self.assertEqual(len([e for e in self.log if e.get("text") == menu.CARRIER_TEXT]), 1)

    async def test_owner_buttons_keep_the_menu(self):
        sent = await self.send(OWNER, text=menu.BTN_UNBLOCK)  # "nobody is blocked": plain text
        self.assertTrue(self.has_menu(self.sent_to(sent, OWNER)[0]))

    async def test_owner_who_works_has_keldim_and_ketdim_inside_the_menu(self):
        await self.make_employee(OWNER, "Ega", "Ishlab chiqarish")
        sent = self.sent_to(await self.send(OWNER, text="/start"), OWNER)[-1]
        self.assertTrue(self.has_menu(sent))
        self.assertEqual(sent["buttons"][0], "✅ Keldim |location |success")  # on top of the admin buttons

        sent = await self.send(OWNER, **self.here(ZAVOD_POINT))
        self.assertTrue(self.has_menu(self.sent_to(sent, OWNER)[-1]))  # "send the video"
        sent = self.sent_to(await self.send(OWNER, **self.VIDEO), OWNER)[-1]
        self.assertTrue(self.has_menu(sent))
        self.assertEqual(sent["buttons"][0], "🚪 Ketdim |location |danger")

        # /menu during the shift does not hide the red button
        sent = self.sent_to(await self.send(OWNER, text="/menu"), OWNER)[-1]
        self.assertTrue(self.has_menu(sent))
        self.assertEqual(sent["buttons"][0], "🚪 Ketdim |location |danger")

        # after the shift: the green button waits for tomorrow, also after /start
        sent = self.sent_to(await self.check_out(OWNER, ZAVOD_POINT), OWNER)[-1]
        self.assertTrue(self.has_menu(sent))
        self.assertEqual(sent["buttons"][0], "✅ Keldim |location |success")
        sent = self.sent_to(await self.send(OWNER, text="/start"), OWNER)[-1]
        self.assertEqual(sent["buttons"][0], "✅ Keldim |location |success")

    async def test_pure_admin_menu_has_no_attendance_button(self):
        sent = self.sent_to(await self.send(OWNER, text="/menu"), OWNER)[-1]
        self.assertEqual(sent["buttons"][0], menu.BTN_TABEL)
