"""
The one-time announcement to the employees after an update (services/announcements.py).

Run:  python -m unittest discover -s tests -t . -v
"""
from unittest import mock

from aiogram.exceptions import TelegramForbiddenError, TelegramNetworkError
from aiogram.methods import SendMessage

import database as db
from services import announcements, bot_switch
from tests.flow_harness import ZAVOD_POINT, FlowTestCase


class AnnouncementTests(FlowTestCase):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.addCleanup(setattr, announcements, "SEND_INTERVAL", announcements.SEND_INTERVAL)
        announcements.SEND_INTERVAL = 0

    def got_it(self, user_id: int) -> list:
        return [e for e in self.sent_to(self.log, user_id) if e["text"] == announcements.TEXT]

    async def test_every_employee_gets_it_once_with_the_button_of_the_moment(self):
        await self.make_employee(9001, "Keladigan Xodim", "Haydovchi")
        await self.make_employee(9002, "Ishdagi Xodim", "Haydovchi")
        await self.send(9002, text="/start")
        await self.check_in(9002, ZAVOD_POINT)
        await self.make_employee(9003, "Ketgan Xodim", "Haydovchi")
        await self.query("UPDATE employees SET is_active = 0 WHERE user_id = 9003")
        await db.set_employee_job(9004, (await db.get_department_by_name("Haydovchi"))[0], None)  # no name yet

        await announcements.send_pending(self.bot)
        self.assertEqual(self.got_it(9001)[0]["buttons"], ["✅ Keldim |location |success"])
        self.assertEqual(self.got_it(9002)[0]["buttons"], ["🚪 Ketdim |location |danger"])
        self.assertEqual(self.got_it(9003), [], "not an active employee")
        self.assertEqual(self.got_it(9004), [], "registration not finished")

        start = len(self.log)
        await announcements.send_pending(self.bot)  # a restart, a second deploy
        self.assertEqual(self.log[start:], [])

    async def test_a_network_failure_is_tried_again_a_blocked_bot_is_not(self):
        await self.make_employee(9011, "Tarmoqsiz Xodim", "Haydovchi")
        await self.make_employee(9012, "Bloklagan Xodim", "Haydovchi")
        method = SendMessage(chat_id=1, text="x")
        errors = {9011: TelegramNetworkError(method=method, message="timeout"),
                  9012: TelegramForbiddenError(method=method, message="Forbidden: bot was blocked by the user")}

        async def failing(bot, user_id, text, **kwargs):
            raise errors[user_id]

        with mock.patch.object(bot_switch, "send_text", side_effect=failing):
            await announcements.send_pending(self.bot)
        self.assertEqual(await db.get_announcement_recipients(announcements.KEY), [9011])

        await announcements.send_pending(self.bot)  # the next start
        self.assertEqual(len(self.got_it(9011)), 1)
        self.assertEqual(self.got_it(9012), [])
        self.assertEqual(await db.get_announcement_recipients(announcements.KEY), [])
