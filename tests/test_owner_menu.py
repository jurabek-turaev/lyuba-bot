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

    async def test_owner_who_works_gets_the_menu_back_after_check_in(self):
        await self.make_employee(OWNER, "Ega", "Ishlab chiqarish")
        await self.send(OWNER, **self.VIDEO)
        sent = await self.send(OWNER, text="📍 Keldim")
        self.assertTrue(self.has_menu(self.sent_to(sent, OWNER)[-1]))
        sent = await self.send(OWNER, **self.live(ZAVOD_POINT))
        self.assertTrue(self.has_menu(self.sent_to(sent, OWNER)[-1]))

        # the employee keyboard of a flow is not replaced
        await self.send(OWNER, **self.VIDEO)
        self.assertIn("📍 Ketdim", self.sent_to(self.log, OWNER)[-1]["buttons"])
