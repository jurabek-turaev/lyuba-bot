"""
Moving to a new bot (services/bot_switch.py): messages and files the new bot
cannot handle alone go through the old bot.

Run:  python -m unittest discover -s tests -t . -v
"""
import unittest
from unittest import mock

from aiogram.exceptions import TelegramBadRequest, TelegramForbiddenError
from aiogram.methods import GetFile, SendDocument, SendMessage

import database as db
from handlers.application import send_application_card
from services import bot_switch
from tests.flow_harness import OWNER, FlowTestCase

SEND = SendMessage(chat_id=1, text="x")


def _error(cls, text):
    return cls(method=SEND, message=text)


class _Buffer:
    def __init__(self, content: bytes):
        self.content = content

    def read(self):
        return self.content


class SendFallbackTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.new = mock.AsyncMock()
        self.old = mock.AsyncMock()
        patcher = mock.patch.object(bot_switch, "old_bot", self.old)
        patcher.start()
        self.addCleanup(patcher.stop)

    async def _sent_through_old_bot(self, error):
        self.new.send_message.side_effect = error
        await bot_switch.send_text(self.new, 7, "Salom", parse_mode="HTML", reply_markup="new-bot-buttons")
        self.old.send_message.assert_awaited_once()
        args, kwargs = self.old.send_message.call_args
        self.assertEqual(args[0], 7)
        self.assertIn("eski botdan keldi", args[1])
        self.assertEqual(kwargs["parse_mode"], "HTML")
        self.assertEqual(kwargs["reply_markup"].inline_keyboard[0][0].text, "👉 Yangi botni ochish")

    async def test_user_who_never_started_the_new_bot(self):
        # what Telegram says for a user the new bot has never seen
        await self._sent_through_old_bot(_error(TelegramBadRequest, "Bad Request: chat not found"))

    async def test_user_the_new_bot_cannot_write_to(self):
        await self._sent_through_old_bot(
            _error(TelegramForbiddenError, "Forbidden: bot can't initiate conversation with a user"))

    async def test_other_errors_are_not_hidden(self):
        self.new.send_message.side_effect = _error(TelegramBadRequest, "Bad Request: message is too long")
        with self.assertRaises(TelegramBadRequest):
            await bot_switch.send_text(self.new, 7, "Salom")
        self.old.send_message.assert_not_awaited()

    async def test_without_the_old_bot_the_error_is_raised(self):
        self.new.send_message.side_effect = _error(TelegramBadRequest, "Bad Request: chat not found")
        with mock.patch.object(bot_switch, "old_bot", None):
            with self.assertRaises(TelegramBadRequest):
                await bot_switch.send_text(self.new, 7, "Salom")

    async def test_location(self):
        self.new.send_location.side_effect = _error(TelegramBadRequest, "Bad Request: chat not found")
        await bot_switch.send_location(self.new, 7, 41.0, 69.0)
        self.old.send_location.assert_awaited_once_with(7, 41.0, 69.0)

    async def test_file_of_the_old_bot_is_downloaded_there(self):
        self.new.download.side_effect = TelegramBadRequest(
            method=GetFile(file_id="old"), message="Bad Request: wrong file_id or the file is temporarily unavailable")
        self.old.download.return_value = _Buffer(b"photo")
        self.assertEqual(await bot_switch.download(self.new, "old"), b"photo")
        self.old.download.assert_awaited_once_with("old")

    async def test_file_of_the_new_bot(self):
        self.new.download.return_value = _Buffer(b"photo")
        self.assertEqual(await bot_switch.download(self.new, "new"), b"photo")
        self.old.download.assert_not_awaited()


class OldResumeTests(FlowTestCase):
    async def test_resume_uploaded_to_the_old_bot_reaches_the_admin(self):
        app_id = await db.submit_application(
            5101, None, kind=db.KIND_UPLOAD, full_name="Karimov Bek", phone="+998911112233",
            department_id=await self.department_id("Savdo"), expected_salary=3_000_000,
            resume_file_id="old-bot-file", resume_file_name="cv.pdf", resume_file_type="document")

        real_send = self.bot.send_document

        async def send_document(chat_id, document, **kwargs):
            if document == "old-bot-file":  # a file_id the new bot does not know
                raise TelegramBadRequest(method=SendDocument(chat_id=chat_id, document=document),
                                         message="Bad Request: wrong file identifier/HTTP URL specified")
            return await real_send(chat_id, document, **kwargs)

        old = mock.AsyncMock()
        old.download.return_value = _Buffer(b"%PDF")
        with mock.patch.object(self.bot, "send_document", side_effect=send_document), \
                mock.patch.object(self.bot, "download",
                                  side_effect=TelegramBadRequest(method=GetFile(file_id="old-bot-file"),
                                                                 message="Bad Request: invalid file_id")), \
                mock.patch.object(bot_switch, "old_bot", old):
            await send_application_card(self.bot, app_id)

        docs = [e for e in self.log if e["type"] == "doc"]
        self.assertEqual(len(docs), 1)
        self.assertEqual(docs[0]["chat"], OWNER)
        self.assertTrue(docs[0]["uploaded"])
        self.assertIn("Karimov Bek", docs[0]["caption"])
        # the new bot's own file_id is kept: next time no download is needed
        self.assertEqual(await self.query("SELECT resume_file_id FROM applications WHERE id = ?", app_id),
                         [("uploaded-cv.pdf",)])


if __name__ == "__main__":
    unittest.main()
