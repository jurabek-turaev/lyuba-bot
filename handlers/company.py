"""
"Kompaniya haqida": information the admin writes for candidates.

Sections:
    about    - "ℹ️ Biz haqimizda": a photo + a text, sent as ONE message (the text is the
               photo's caption; a text longer than 1024 characters goes as a second message)
    contacts - "☎️ Kontaktlar": a text + link buttons under it (Instagram, Telegram, map...)
    hr       - "📞 Suhbat uchun kontakt": one short text (name + phone, maybe @username),
               NOT a candidate button: it is a line of the interview invitation, the reminder
               and the other interview messages (services/hr_messages.py)

Candidates: a filled section (it has a text or a photo) becomes a reply keyboard button,
next to "💼 Bo'sh ish o'rinlari" (open vacancies, handlers/resume.py). The keyboard comes
with /start; an empty section has no button.
Admin: "🏛 Kompaniya haqida" menu button -> a section -> edit text / photo / link buttons,
preview, clear. The text keeps the admin's formatting (bold, italic, links): it is stored as HTML.

This router must be included BEFORE handlers/resume.py: during the form every message
is taken as an answer, so the section buttons must be caught first.
"""
import logging
import re
from html import escape
from urllib.parse import urlparse

from aiogram import Bot, F, Router, types
from aiogram.dispatcher.event.bases import SkipHandler
from aiogram.exceptions import TelegramAPIError, TelegramBadRequest
from aiogram.fsm.context import FSMContext
from aiogram.types import (
    BufferedInputFile,
    InlineKeyboardButton, InlineKeyboardMarkup,
    KeyboardButton, LinkPreviewOptions,
    ReplyKeyboardMarkup, ReplyKeyboardRemove,
)

import database as db
from config import OWNER_ID
from services import bot_switch, hr_messages
from services import vacancy as vacancies

from .states import CompanyState

logger = logging.getLogger(__name__)

router = Router()
router.message.filter(F.chat.type == "private")
router.callback_query.filter(F.from_user.id == OWNER_ID)  # every inline button here is the admin's

ABOUT, CONTACTS, HR = "about", "contacts", hr_messages.HR_SECTION
CANDIDATE_SECTIONS = {ABOUT: "ℹ️ Biz haqimizda", CONTACTS: "☎️ Kontaktlar"}
SECTIONS = {**CANDIDATE_SECTIONS, HR: "📞 Suhbat uchun kontakt"}
BUTTON_SECTIONS = {label: key for key, label in CANDIDATE_SECTIONS.items()}
HR_LIMIT = 300
BTN_VACANCIES = "💼 Bo'sh ish o'rinlari"  # handled in handlers/resume.py
WITH_PHOTO = {ABOUT}
WITH_LINKS = {CONTACTS}
CAPTION_LIMIT = 1024
MAX_LINKS = 8
MAX_LINK_LABEL = 40
NO_PREVIEW = LinkPreviewOptions(is_disabled=True)
PROMPTS = {
    "t": "✏️ <b>{label}</b>\n\nYangi matnni bitta xabar qilib yuboring.\n"
         "Qalin, kursiv va havolalar saqlanadi.",
    "p": "🖼 <b>{label}</b>\n\nYangi rasmni yuboring (fayl emas, oddiy rasm).\n"
         "Rasmga izoh yozsangiz, u bo'lim matni sifatida ham saqlanadi.",
}
HR_PROMPT = (
    "📞 <b>Suhbat uchun kontakt</b>\n\n"
    "Kadr suhbatga kelganda kimga murojaat qilishini bitta qatorda yozing. Masalan:\n"
    "<code>Maftuna (HR) — +998 90 123 45 67</code>\n"
    "<code>Maftuna (HR) — +998 90 123 45 67, @maftuna_hr</code>\n\n"
    "• Kadrga shunday chiqadi: «📞 Kelganingizda bog'laning: …»\n"
    "• @username yozsangiz, xat tagida «✉️ HR'ga yozish» tugmasi ham chiqadi.\n"
    "• HR almashsa, shu yerda yangisini yozasiz — keyingi xatlarda yangisi chiqadi."
)


def _filled(row) -> bool:
    """A section is shown to candidates when it has a text or a photo (buttons alone are not enough)."""
    return row is not None and bool(row[0] or row[1])


# ========================
# Link buttons
# ========================
class LinkError(ValueError):
    """A wrong line of the admin's button list: the message is shown to the admin."""


_PHONE = re.compile(r"(tel:)?\+?[\d\s()-]{7,}")
_TG_USERNAME = re.compile(r"@([A-Za-z0-9_]{4,32})")


def normalize_url(link: str) -> str:
    """"@name" -> t.me link, "instagram.com/x" -> https://instagram.com/x. LinkError when invalid."""
    if _PHONE.fullmatch(link):
        raise LinkError("telefon raqamni tugma qilib bo'lmaydi (Telegram ruxsat bermaydi) — "
                        "uni bo'lim matniga yozing")
    username = _TG_USERNAME.fullmatch(link)
    if username:
        return f"https://t.me/{username.group(1)}"
    if not re.match(r"[a-z]+://", link, re.IGNORECASE):
        link = "https://" + link
    parsed = urlparse(link)
    if parsed.scheme.lower() == "tg" and parsed.netloc:
        return link
    if parsed.scheme.lower() not in ("http", "https") or "." not in parsed.netloc or " " in link:
        raise LinkError(f"havola noto'g'ri: {link}")
    return link


def parse_links(text: str) -> list[list[str]]:
    """"Label - link" per line -> [[label, url], ...]."""
    links = []
    for number, line in enumerate(text.splitlines(), 1):
        line = line.strip()
        if not line:
            continue
        label, separator, link = line.rpartition(" - ")
        label, link = label.strip(), link.strip()
        if not separator or not label or not link:
            raise LinkError(f"{number}-qator: «Nomi - havola» ko'rinishida yozing")
        if len(label) > MAX_LINK_LABEL:
            raise LinkError(f"{number}-qator: tugma nomi {MAX_LINK_LABEL} belgidan oshmasin")
        try:
            links.append([label, normalize_url(link)])
        except LinkError as error:
            raise LinkError(f"{number}-qator: {error}") from None
    if not links:
        raise LinkError("hech bo'lmasa bitta tugma yozing")
    if len(links) > MAX_LINKS:
        raise LinkError(f"ko'pi bilan {MAX_LINKS} ta tugma bo'lsin")
    return links


def links_markup(links: list) -> InlineKeyboardMarkup | None:
    if not links:
        return None
    per_row = 2 if all(len(label) <= 18 for label, _ in links) else 1
    rows = [
        [InlineKeyboardButton(text=label, url=url) for label, url in links[i: i + per_row]]
        for i in range(0, len(links), per_row)
    ]
    return InlineKeyboardMarkup(inline_keyboard=rows)


# ========================
# Candidate side
# ========================
async def candidate_menu() -> ReplyKeyboardMarkup | ReplyKeyboardRemove:
    """
    "💼 Bo'sh ish o'rinlari" while some vacancy is open, then the filled sections;
    no keyboard at all while there is nothing to show.
    """
    rows = []
    if await vacancies.list_open():
        rows.append([KeyboardButton(text=BTN_VACANCIES)])
    sections = []
    for key, label in CANDIDATE_SECTIONS.items():
        if _filled(await db.get_company_section(key)):
            sections.append(KeyboardButton(text=label))
    if sections:
        rows.append(sections)
    if not rows:
        return ReplyKeyboardRemove()
    return ReplyKeyboardMarkup(keyboard=rows, resize_keyboard=True, is_persistent=True)


async def send_welcome(message: types.Message) -> None:
    """The greeting of /start, with the candidate's keyboard."""
    markup = await candidate_menu()
    text = "Assalomu alaykum! <b>Lyuba</b> kompaniyasining ishga qabul qilish botiga xush kelibsiz."
    if isinstance(markup, ReplyKeyboardMarkup):
        text += "\n\nPastdagi tugmalar orqali bo'sh ish o'rinlari va kompaniyamiz haqida bilib olishingiz mumkin 👇"
    await message.answer(text, reply_markup=markup, parse_mode="HTML")


async def _send_photo(bot: Bot, chat_id: int, section: str, photo: str, **kwargs) -> bool:
    """
    Sends the section's photo. A file_id works only in the bot it was uploaded to: a photo
    of another bot (the old bot, or a database copied from another bot) is downloaded and
    uploaded again, and the new file_id is saved. False when that is impossible too.
    """
    try:
        await bot.send_photo(chat_id, photo=photo, **kwargs)
        return True
    except TelegramBadRequest as error:
        if not bot_switch.foreign_file(error):
            raise
    try:
        content = await bot_switch.download(bot, photo)
    except TelegramAPIError as error:
        logger.warning("[company] the photo of %r belongs to another bot and cannot be fetched (%s): "
                       "upload it again in «Kompaniya haqida»", section, error)
        return False
    sent = await bot.send_photo(chat_id, photo=BufferedInputFile(content, "photo.jpg"), **kwargs)
    await db.set_company_field(section, "photo_file_id", sent.photo[-1].file_id)
    return True


async def send_section(bot: Bot, chat_id: int, section: str) -> bool:
    """Sends a section as candidates see it (link buttons under the last message). False when empty."""
    row = await db.get_company_section(section)
    if not _filled(row):
        return False
    text, photo, links = row
    markup = links_markup(links)
    if photo and text:
        try:
            if await _send_photo(bot, chat_id, section, photo, caption=text, parse_mode="HTML", reply_markup=markup):
                return True
            photo = None  # the photo cannot be sent: the text alone
        except TelegramBadRequest as error:
            if "caption" not in str(error).lower():
                raise
            # caption longer than 1024 characters: the photo and the text go apart
    if photo:
        sent = await _send_photo(bot, chat_id, section, photo, reply_markup=None if text else markup)
        if not sent and not text:
            return False
    if text:
        await bot.send_message(chat_id, text, parse_mode="HTML", link_preview_options=NO_PREVIEW,
                               reply_markup=markup)
    return True


@router.message(F.text.in_(list(BUTTON_SECTIONS)))
async def section_button(message: types.Message, bot: Bot):
    latest = await db.get_latest_application(message.from_user.id)
    if latest is not None and latest[1] == db.STATUS_BLOCKED:
        return  # blocked users get no answer at all
    if not await send_section(bot, message.chat.id, BUTTON_SECTIONS[message.text]):
        # the admin has cleared it since: the keyboard is refreshed
        await message.answer("Bu bo'lim hozircha bo'sh.", reply_markup=await candidate_menu())


# ========================
# Admin side: screens
# ========================
def _button(text: str, data: str) -> InlineKeyboardButton:
    return InlineKeyboardButton(text=text, callback_data=data)


def _have(value) -> str:
    return "✅ bor" if value else "— yo'q"


async def home_screen() -> tuple[str, InlineKeyboardMarkup]:
    rows = []
    for key, label in SECTIONS.items():
        mark = "✅" if _filled(await db.get_company_section(key)) else "▫️"
        rows.append([_button(f"{mark} {label}", f"co:s:{key}")])
    rows.append([_button("✖️ Yopish", "co:close")])
    text = (
        "🏛 <b>Kompaniya haqida</b>\n\n"
        "«Biz haqimizda» va «Kontaktlar» nomzodlarga /start bosganda tugma bo'lib chiqadi.\n"
        "«Suhbat uchun kontakt» — suhbat taklifi va eslatmasidagi telefon qatori.\n"
        "✅ — to'ldirilgan, ▫️ — bo'sh (nomzodga ko'rinmaydi).\n\n"
        "Tahrirlash uchun tanlang:"
    )
    return text, InlineKeyboardMarkup(inline_keyboard=rows)


async def hr_screen() -> tuple[str, InlineKeyboardMarkup]:
    contact = await hr_messages.load_contact()
    lines = [f"<b>{SECTIONS[HR]}</b>", ""]
    if contact:
        lines += ["Kadrga suhbat taklifi, eslatma va «Suhbatga keldim» javobida chiqadi:", "",
                  *hr_messages.contact_line(contact)]
        if hr_messages.contact_username(contact):
            lines.append("+ «✉️ HR'ga yozish» tugmasi")
    else:
        lines.append("— yo'q. Kadr suhbatga kelganda kimga murojaat qilishni bilmaydi.")
    rows = [[_button("✏️ O'zgartirish" if contact else "✏️ Kiritish", f"co:t:{HR}")]]
    if contact:
        rows.append([_button("🗑 Tozalash", f"co:d:{HR}")])
    rows.append([_button("◀️ Orqaga", "co:home")])
    return "\n".join(lines), InlineKeyboardMarkup(inline_keyboard=rows)


async def section_screen(section: str) -> tuple[str, InlineKeyboardMarkup]:
    if section == HR:
        return await hr_screen()
    row = await db.get_company_section(section)
    text, photo, links = row or (None, None, [])

    lines = [f"<b>{SECTIONS[section]}</b>", "", f"📝 Matn: {_have(text)}"]
    if section in WITH_PHOTO:
        lines.append(f"🖼 Rasm: {_have(photo)}")
    if section in WITH_LINKS:
        lines.append(f"🔗 Tugmalar: {len(links)} ta" if links else "🔗 Tugmalar: — yo'q")
    if not _filled(row):
        lines += ["", "Bo'sh: nomzodlarga bu tugma ko'rinmaydi."]

    rows = [[_button("✏️ Matnni o'zgartirish", f"co:t:{section}")]]
    if section in WITH_PHOTO:
        rows.append([_button("🖼 Rasmni o'zgartirish", f"co:p:{section}")])
    if section in WITH_LINKS:
        rows.append([_button("🔗 Havola tugmalari", f"co:b:{section}")])
    actions = []
    if _filled(row):
        actions.append(_button("👁 Ko'rish", f"co:v:{section}"))
    if row is not None:
        actions.append(_button("🗑 Tozalash", f"co:d:{section}"))
    if actions:
        rows.append(actions)
    rows.append([_button("◀️ Orqaga", "co:home")])
    return "\n".join(lines), InlineKeyboardMarkup(inline_keyboard=rows)


def links_prompt(section: str, links: list) -> tuple[str, InlineKeyboardMarkup]:
    text = (
        f"🔗 <b>{SECTIONS[section]}</b> — havola tugmalari\n\n"
        "Har bir tugmani alohida qatorga yozing: <code>Nomi - havola</code>\n"
        "Masalan:\n"
        "<code>📸 Instagram - https://instagram.com/sahifa\n"
        "✈️ Telegram - @kanal_nomi\n"
        "🗺 Manzil - https://maps.app.goo.gl/...</code>\n\n"
        "• @username Telegram havolasiga aylanadi.\n"
        "• 📞 Telefon raqamni tugma qilib bo'lmaydi (Telegram ruxsat bermaydi) — uni matnga yozing.\n"
        "• Yangi ro'yxat eskisining o'rniga yoziladi."
    )
    if links:
        current = "\n".join(f"• {escape(label)} — {escape(url)}" for label, url in links)
        text += f"\n\n<b>Hozirgi tugmalar:</b>\n{current}"
    rows = []
    if links:
        rows.append([_button("🗑 Tugmalarni olib tashlash", f"co:bx:{section}")])
    rows.append([_button("◀️ Bekor qilish", f"co:s:{section}")])
    return text, InlineKeyboardMarkup(inline_keyboard=rows)


async def open_company(message: types.Message, state: FSMContext):
    await state.clear()
    text, markup = await home_screen()
    await message.answer(text, reply_markup=markup, parse_mode="HTML")


async def _edit(message: types.Message, text: str, markup: InlineKeyboardMarkup):
    try:
        await message.edit_text(text, reply_markup=markup, parse_mode="HTML", link_preview_options=NO_PREVIEW)
    except TelegramBadRequest:
        pass  # "message is not modified"


async def _card_below(bot: Bot, chat_id: int, old_message_id: int, section: str, notice: str = ""):
    """The section card moves under the newest message: the old one is deleted, a new one sent."""
    try:
        await bot.delete_message(chat_id, old_message_id)
    except TelegramAPIError:
        pass  # already deleted, or older than 48 hours
    text, markup = await section_screen(section)
    await bot.send_message(chat_id, notice + text, reply_markup=markup, parse_mode="HTML")


# ========================
# Admin side: buttons
# ========================
@router.callback_query(F.data == "co:home")
async def go_home(callback: types.CallbackQuery, state: FSMContext):
    await state.clear()
    await _edit(callback.message, *await home_screen())
    await callback.answer()


@router.callback_query(F.data == "co:close")
async def close(callback: types.CallbackQuery, state: FSMContext):
    await state.clear()
    try:
        await callback.message.delete()
    except TelegramAPIError:
        pass
    await callback.answer()


@router.callback_query(F.data.startswith("co:"))
async def section_action(callback: types.CallbackQuery, state: FSMContext, bot: Bot):
    """
    co:<action>:<section>: s = card, t / p / b = new text / photo / link buttons,
    bx = remove the link buttons, v = preview, d / dy = clear.
    """
    parts = callback.data.split(":")
    if len(parts) != 3 or parts[2] not in SECTIONS:
        await callback.answer("Bu tugma eskirgan.", show_alert=True)
        return
    action, section = parts[1], parts[2]

    if action == "s":  # the card; also "cancel" while text / photo / buttons are awaited
        await state.clear()
        await _edit(callback.message, *await section_screen(section))
    elif action == "p" and section not in WITH_PHOTO:
        await callback.answer("Bu tugma eskirgan.", show_alert=True)
        return
    elif action in ("t", "p"):
        await state.set_state(CompanyState.entering_text if action == "t" else CompanyState.entering_photo)
        await state.update_data(section=section, prompt_id=callback.message.message_id)
        cancel = InlineKeyboardMarkup(inline_keyboard=[[_button("◀️ Bekor qilish", f"co:s:{section}")]])
        prompt = HR_PROMPT if section == HR else PROMPTS[action].format(label=SECTIONS[section])
        await _edit(callback.message, prompt, cancel)
    elif action == "b" and section in WITH_LINKS:
        row = await db.get_company_section(section)
        await state.set_state(CompanyState.entering_buttons)
        await state.update_data(section=section, prompt_id=callback.message.message_id)
        await _edit(callback.message, *links_prompt(section, row[2] if row else []))
    elif action == "bx" and section in WITH_LINKS:
        await state.clear()
        await db.set_company_buttons(section, [])
        await _edit(callback.message, *await section_screen(section))
        await callback.answer("Tugmalar olib tashlandi")
        return
    elif action == "v":
        await send_section(bot, callback.message.chat.id, section)
        await _card_below(bot, callback.message.chat.id, callback.message.message_id, section)
    elif action == "d":
        await callback.message.edit_reply_markup(
            reply_markup=InlineKeyboardMarkup(inline_keyboard=[[
                _button("🗑 Ha, tozalansin", f"co:dy:{section}"),
                _button("⬅️ Yo'q", f"co:s:{section}"),
            ]])
        )
        await callback.answer("Bo'lim tozalansinmi? Nomzodlarga tugmasi ko'rinmay qoladi.")
        return
    elif action == "dy":
        await state.clear()
        await db.clear_company_section(section)
        await _edit(callback.message, *await section_screen(section))
        await callback.answer("Tozalandi")
        return
    await callback.answer()


# ========================
# Admin side: typed text / sent photo / button list
# ========================
def _is_command(message: types.Message) -> bool:
    return bool(message.text and message.text.startswith("/"))


@router.message(CompanyState.entering_text)
async def text_entered(message: types.Message, state: FSMContext, bot: Bot):
    if _is_command(message):
        await state.clear()
        raise SkipHandler()  # a command cancels the edit and runs as usual
    if not message.text:
        await message.answer("Matnni oddiy xabar qilib yuboring.")
        return
    data = await state.get_data()
    await state.clear()
    section = data["section"]

    if section == HR and len(message.text) > HR_LIMIT:
        await state.set_data(data)
        await state.set_state(CompanyState.entering_text)
        await message.answer(f"⚠️ Juda uzun ({len(message.text)} belgi). Ism va telefonni qisqa, "
                             f"{HR_LIMIT} belgigacha yozing.")
        return
    await db.set_company_field(section, "text", message.html_text)
    notice = "✅ Matn saqlandi.\n"
    if section in WITH_PHOTO and len(message.text) > CAPTION_LIMIT:
        notice += (f"ℹ️ Matn {CAPTION_LIMIT} belgidan uzun ({len(message.text)}): "
                   "rasm va matn ikki xabar bo'lib boradi.\n")
    await _card_below(bot, message.chat.id, data["prompt_id"], section, notice + "\n")


@router.message(CompanyState.entering_photo)
async def photo_entered(message: types.Message, state: FSMContext, bot: Bot):
    if _is_command(message):
        await state.clear()
        raise SkipHandler()
    if not message.photo:
        await message.answer("Rasm yuboring (📎 → Rasm), fayl ko'rinishida emas.")
        return
    data = await state.get_data()
    await state.clear()
    section = data["section"]

    await db.set_company_field(section, "photo_file_id", message.photo[-1].file_id)
    notice = "✅ Rasm saqlandi.\n"
    if message.caption:
        await db.set_company_field(section, "text", message.html_text)
        notice = "✅ Rasm va matn saqlandi.\n"
    await _card_below(bot, message.chat.id, data["prompt_id"], section, notice + "\n")


@router.message(CompanyState.entering_buttons)
async def buttons_entered(message: types.Message, state: FSMContext, bot: Bot):
    if _is_command(message):
        await state.clear()
        raise SkipHandler()
    if not message.text:
        await message.answer("Tugmalarni matn qilib yuboring: har qatorda «Nomi - havola».")
        return
    try:
        links = parse_links(message.text)
    except LinkError as error:
        await message.answer(f"⚠️ {error}.\n\nTo'g'rilab, ro'yxatni qaytadan yuboring.")
        return
    # Telegram itself checks the links: a link it refuses is never saved
    try:
        await message.answer("✅ Tugmalar saqlandi, nomzodga shunday ko'rinadi:", reply_markup=links_markup(links))
    except TelegramBadRequest:
        await message.answer("⚠️ Telegram havolalardan birini qabul qilmadi. "
                             "Havolalarni tekshirib, ro'yxatni qaytadan yuboring.")
        return
    data = await state.get_data()
    await state.clear()
    section = data["section"]

    await db.set_company_buttons(section, links)
    note = "" if _filled(await db.get_company_section(section)) else \
        "ℹ️ Bo'lim matni hali yo'q: tugmalar matn kiritilgach ko'rinadi.\n\n"
    await _card_below(bot, message.chat.id, data["prompt_id"], section, note)
