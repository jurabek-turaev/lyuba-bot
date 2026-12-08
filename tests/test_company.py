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
