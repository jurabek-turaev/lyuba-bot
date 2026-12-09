"""
"Kompaniya haqida": sections for candidates (handlers/company.py).

Run:  python -m unittest discover -s tests -t . -v
"""
import unittest

import database as db
from handlers import company
from tests.flow_harness import FlowTestCase


class LinkParsingTests(unittest.TestCase):
    def test_lines_become_buttons(self):
        links = company.parse_links(
            "📸 Instagram - instagram.com/sahifa\n\n"
            "✈️ Telegram - @kanal_nomi"
        )
        self.assertEqual(links[:2], [
            ["📸 Instagram", "https://instagram.com/sahifa"],
            ["✈️ Telegram", "https://t.me/kanal_nomi"],
        ])

    def test_wrong_lines_are_refused(self):
        for text in ("Instagram", "Qo'ng'iroq - +998 78 113 04 40", "Sayt - not a link",
                     "", "a - @ab"):
            with self.subTest(text=text), self.assertRaises(company.LinkError):
                company.parse_links(text)
        with self.assertRaises(company.LinkError):
            company.parse_links("\n".join(f"T{i} - t.me/kanal{i}" for i in range(company.MAX_LINKS + 1)))

    def test_markup_rows(self):
        short = company.links_markup([["A", "https://a.uz"], ["B", "https://b.uz"], ["C", "https://c.uz"]])
        self.assertEqual([len(row) for row in short.inline_keyboard], [2, 1])
        long = company.links_markup([["Juda uzun tugma nomi bu yerda", "https://a.uz"], ["B", "https://b.uz"]])
        self.assertEqual([len(row) for row in long.inline_keyboard], [1, 1])
        self.assertIsNone(company.links_markup([]))


class CompanyDatabaseTests(FlowTestCase):
    async def test_fields_are_kept_apart(self):
        self.assertIsNone(await db.get_company_section(company.CONTACTS))
        self.assertFalse(company._filled(None))

        await db.set_company_buttons(company.CONTACTS, [["Instagram", "https://instagram.com/x"]])
        row = await db.get_company_section(company.CONTACTS)
        self.assertEqual(row, (None, None, [["Instagram", "https://instagram.com/x"]]))
        self.assertFalse(company._filled(row))  # buttons alone do not show the section

        await db.set_company_field(company.CONTACTS, "text", "<b>Tel</b>: +998")
        row = await db.get_company_section(company.CONTACTS)
        self.assertEqual(row[0], "<b>Tel</b>: +998")
        self.assertEqual(row[2], [["Instagram", "https://instagram.com/x"]])
        self.assertTrue(company._filled(row))

        await db.set_company_buttons(company.CONTACTS, [])
        self.assertEqual((await db.get_company_section(company.CONTACTS))[2], [])

        await db.clear_company_section(company.CONTACTS)
        self.assertIsNone(await db.get_company_section(company.CONTACTS))

    async def test_candidate_keyboard_shows_filled_sections_only(self):
        self.assertIsInstance(await company.candidate_menu(), company.ReplyKeyboardRemove)
        await db.set_company_field(company.CONTACTS, "text", "Tel")
        menu = await company.candidate_menu()
        self.assertEqual([b.text for b in menu.keyboard[0]], [company.SECTIONS[company.CONTACTS]])
        await db.set_company_field(company.ABOUT, "photo_file_id", "photo-id")
        menu = await company.candidate_menu()
        self.assertEqual([b.text for b in menu.keyboard[0]], list(company.CANDIDATE_SECTIONS.values()))
        await db.set_company_field(company.HR, "text", "Maftuna +998901234567")  # never a candidate button
        menu = await company.candidate_menu()
        self.assertEqual([b.text for b in menu.keyboard[0]], list(company.CANDIDATE_SECTIONS.values()))


class ForeignPhotoTests(FlowTestCase):
    """A photo file_id of another bot (the old bot, or a database copied from another bot)."""

    CANDIDATE = 9301

    async def asyncSetUp(self):
        await super().asyncSetUp()
        await db.set_company_field(company.ABOUT, "text", "Biz <b>Lyuba</b>")
        await db.set_company_field(company.ABOUT, "photo_file_id", "foreign-photo")

    async def test_uploaded_again_when_it_can_be_downloaded(self):
        from unittest import mock

        from services import bot_switch

        with mock.patch.object(bot_switch, "download", mock.AsyncMock(return_value=b"jpeg")):
            sent = await self.send(self.CANDIDATE, text=company.SECTIONS[company.ABOUT])
        photos = self.sent_to(sent, self.CANDIDATE, "photo")
        self.assertEqual(len(photos), 1)
        self.assertTrue(photos[0]["uploaded"])
        self.assertEqual(photos[0]["caption"], "Biz <b>Lyuba</b>")
        # the new file_id is saved: next time no download
        self.assertEqual((await db.get_company_section(company.ABOUT))[1], "uploaded-photo.jpg")

    async def test_the_text_alone_when_the_photo_is_lost(self):
        from unittest import mock

        from aiogram.exceptions import TelegramBadRequest
        from aiogram.methods import GetFile

        from services import bot_switch

        lost = TelegramBadRequest(method=GetFile(file_id="x"), message="Bad Request: wrong file identifier")
        with mock.patch.object(bot_switch, "download", mock.AsyncMock(side_effect=lost)):
            sent = await self.send(self.CANDIDATE, text=company.SECTIONS[company.ABOUT])
        self.assertEqual(self.sent_to(sent, self.CANDIDATE, "photo"), [])
        self.assertSent(self.sent_to(sent, self.CANDIDATE), "Biz <b>Lyuba</b>")

        # a section with only a photo that is lost: "empty" and the keyboard is refreshed
        await db.set_company_field(company.ABOUT, "text", None)
        with mock.patch.object(bot_switch, "download", mock.AsyncMock(side_effect=lost)):
            sent = await self.send(self.CANDIDATE, text=company.SECTIONS[company.ABOUT])
        self.assertSent(sent, "hozircha bo'sh")
