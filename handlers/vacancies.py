"""
Admin: "📢 Ochiq vakansiyalar" — which positions the company is hiring for, and where.

    list of vacancies (🟢 open, ⚪ closed, ⚠️ open but not shown)
    ➕ Yangi vakansiya -> department -> its positions -> work place
       (a Savdo shop; one place or Zavod is taken automatically) -> description -> opened
    vacancy card: preview, edit the description, open / close, delete, share link

Candidates see the open vacancies at /start (handlers/resume.py). A vacancy cannot be
opened without a description. Every button carries the ids it needs; only the typed
description uses FSM state.
"""
from html import escape

from aiogram import Bot, F, Router, types
from aiogram.dispatcher.event.bases import SkipHandler
from aiogram.exceptions import TelegramAPIError, TelegramBadRequest
from aiogram.fsm.context import FSMContext
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup, LinkPreviewOptions

import database as db
from config import OWNER_ID
from services import placement
from services import vacancy as vacancies

from .states import VacancyState

router = Router()
router.message.filter(F.chat.type == "private", F.from_user.id == OWNER_ID)
router.callback_query.filter(F.from_user.id == OWNER_ID)

NO_PREVIEW = LinkPreviewOptions(is_disabled=True)
STALE = "Bu tugma eskirgan."


def _button(text: str, data: str) -> InlineKeyboardButton:
    return InlineKeyboardButton(text=text, callback_data=data)


def _ids(callback_data: str) -> list[int] | None:
    """"va:nl:3:5" -> [3, 5]; None for malformed data."""
    try:
        return [int(part) for part in callback_data.split(":")[2:]]
    except ValueError:
        return None


async def _mark(vacancy: vacancies.Vacancy) -> str:
    if not vacancy.is_open:
        return "⚪"
    return "🟢" if await vacancies.is_visible(vacancy) else "⚠️"


# ===========================
# Screens
# ===========================
async def home_screen() -> tuple[str, InlineKeyboardMarkup]:
    rows = []
    shown = closed = hidden = 0
    for vacancy in await vacancies.list_all():
        mark = await _mark(vacancy)
        shown += mark == "🟢"
        closed += mark == "⚪"
        hidden += mark == "⚠️"
        rows.append([_button(f"{mark} {vacancy.label}", f"va:v:{vacancy.id}")])
    rows.append([_button("➕ Yangi vakansiya", "va:new")])
    rows.append([_button("✖️ Yopish", "va:close")])

    text = "📢 <b>Vakansiyalar</b>\n\n"
    if shown + closed + hidden == 0:
        text += "Hozircha vakansiya yo'q. «➕ Yangi vakansiya» bilan qo'shing."
    else:
        text += f"🟢 Ochiq: {shown} ta · ⚪ Yopiq: {closed} ta"
        if hidden:
            text += f"\n⚠️ Ochiq, lekin nomzodlarga ko'rinmaydi: {hidden} ta (kartochkasini oching)"
        text += "\n\nOchiq vakansiyalar nomzodlarga /start bosganda chiqadi."
    return text, InlineKeyboardMarkup(inline_keyboard=rows)


async def departments_screen() -> tuple[str, InlineKeyboardMarkup]:
    """First step of a new vacancy: the departments that have positions."""
    rows, without = [], []
    for department in await placement.list_departments():
        count = len(await placement.department_positions(department.id))
        if count:
            rows.append([_button(f"🏢 {department.name} ({count})", f"va:nd:{department.id}")])
        else:
            without.append(department.name)
    rows.append([_button("◀️ Orqaga", "va:home")])

    if len(rows) > 1:
        text = "➕ <b>Yangi vakansiya</b>\n\nQaysi bo'limga odam kerak?"
    else:
        text = "➕ <b>Yangi vakansiya</b>\n\nHali birorta lavozim kiritilmagan."
    if without:
        text += (f"\n\n<i>Lavozimi yo'q bo'limlar: {escape(', '.join(without))}. "
                 "Lavozimlar «🗂 Bo'lim va filiallar» bo'limida qo'shiladi.</i>")
    return text, InlineKeyboardMarkup(inline_keyboard=rows)


async def positions_screen(department) -> tuple[str, InlineKeyboardMarkup]:
    """Second step: the positions of one department."""
    positions = await placement.department_positions(department.id)
    rows = []
    per_row = 2 if all(len(p.name) <= 18 for p in positions) else 1
    for i in range(0, len(positions), per_row):
        rows.append([_button(p.name, f"va:np:{p.id}") for p in positions[i: i + per_row]])
    rows.append([_button("◀️ Orqaga", "va:new")])
    text = f"➕ <b>Yangi vakansiya</b> · 🏢 {escape(department.name)}\n\nQaysi lavozimga odam kerak?"
    if not positions:
        text = f"➕ <b>Yangi vakansiya</b> · 🏢 {escape(department.name)}\n\nBu bo'limda faol lavozim yo'q."
    return text, InlineKeyboardMarkup(inline_keyboard=rows)


async def card_screen(vacancy: vacancies.Vacancy) -> tuple[str, InlineKeyboardMarkup]:
    mark = await _mark(vacancy)
    if mark == "🟢":
        status = "🟢 Ochiq — nomzodlarga ko'rinadi"
    elif mark == "⚪":
        status = "⚪ Yopiq — nomzodlarga ko'rinmaydi"
    elif not vacancy.description:
        status = "⚠️ Ochiq, lekin tavsifi yo'q — nomzodlarga ko'rinmaydi"
    else:
        status = ("⚠️ Ochiq, lekin nomzodlarga ko'rinmaydi: lavozim, bo'lim yoki ish joyi "
                  "faolsizlantirilgan yoki ish joyi bo'limdan uzilgan")

    lines = [
        f"💼 <b>{escape(vacancy.label)}</b>",
        f"🏢 Bo'lim: {escape(vacancy.department)}",
        "",
        f"Holati: {status}",
        f"📝 Tavsif: ✅ bor ({len(vacancy.description)} belgi)" if vacancy.description else "📝 Tavsif: — yo'q",
    ]
    link = vacancies.share_link(vacancy.id)
    if link:
        lines += ["", f"🔗 Ulashish havolasi (Instagram, kanal uchun):\n{link}"]

    rows = []
    first = [_button("✏️ Tavsifni o'zgartirish" if vacancy.description else "✏️ Tavsif yozish",
                     f"va:t:{vacancy.id}")]
    if vacancy.description:
        first.insert(0, _button("👁 Ko'rinishi", f"va:pv:{vacancy.id}"))
    rows.append(first)
    rows.append([_button("🔴 Yopish" if vacancy.is_open else "🟢 Ochish", f"va:o:{vacancy.id}"),
                 _button("🗑 O'chirish", f"va:d:{vacancy.id}")])
    rows.append([_button("◀️ Orqaga", "va:home")])
    return "\n".join(lines), InlineKeyboardMarkup(inline_keyboard=rows)


def description_prompt(vacancy: vacancies.Vacancy) -> tuple[str, InlineKeyboardMarkup]:
    text = (
        f"📝 <b>{escape(vacancy.label)}</b> — tavsif\n\n"
        "Vakansiya tavsifini bitta xabar qilib yuboring: vazifalar, talablar, shartlar "
        "(maosh, ish grafigi, ish vaqti...).\n"
        f"Qalin, kursiv va havolalar saqlanadi. {vacancies.DESCRIPTION_LIMIT} belgigacha.\n\n"
        "<i>Bo'lim, lavozim va ish joyi nomzodga tepada avtomatik chiqadi — ularni yozish shart emas.</i>"
    )
    cancel = InlineKeyboardMarkup(inline_keyboard=[[_button("◀️ Bekor qilish", f"va:v:{vacancy.id}")]])
    return text, cancel


async def open_vacancies(message: types.Message, state: FSMContext):
    await state.clear()
    text, markup = await home_screen()
    await message.answer(text, reply_markup=markup, parse_mode="HTML")


async def _edit(message: types.Message, text: str, markup: InlineKeyboardMarkup | None):
    try:
        await message.edit_text(text, reply_markup=markup, parse_mode="HTML", link_preview_options=NO_PREVIEW)
    except TelegramBadRequest:
        pass  # "message is not modified"


async def _card_below(bot: Bot, chat_id: int, old_message_id: int | None, vacancy_id: int, notice: str = ""):
    """The vacancy card moves under the newest message: the old one is deleted, a new one sent."""
    if old_message_id:
        try:
            await bot.delete_message(chat_id, old_message_id)
        except TelegramAPIError:
            pass  # already deleted, or older than 48 hours
    vacancy = await vacancies.get(vacancy_id)
    if vacancy is None:
        text, markup = await home_screen()
    else:
        text, markup = await card_screen(vacancy)
    await bot.send_message(chat_id, notice + text, reply_markup=markup, parse_mode="HTML",
                           link_preview_options=NO_PREVIEW)


async def _ask_description(callback: types.CallbackQuery, state: FSMContext, vacancy, new: bool = False):
    await state.set_state(VacancyState.entering_description)
    await state.update_data(vacancy_id=vacancy.id, prompt_id=callback.message.message_id, new=new)
    await _edit(callback.message, *description_prompt(vacancy))


# ===========================
# Buttons
# ===========================
@router.callback_query(F.data == "va:x")
async def header_button(callback: types.CallbackQuery):
    await callback.answer()  # department titles and the preview's sample button do nothing


@router.callback_query(F.data == "va:home")
async def go_home(callback: types.CallbackQuery, state: FSMContext):
    await state.clear()
    await _edit(callback.message, *await home_screen())
    await callback.answer()


@router.callback_query(F.data == "va:close")
async def close(callback: types.CallbackQuery, state: FSMContext):
    await state.clear()
    try:
        await callback.message.delete()
    except TelegramAPIError:
        pass
    await callback.answer()


@router.callback_query(F.data == "va:new")
async def new_vacancy(callback: types.CallbackQuery, state: FSMContext):
    await state.clear()
    await _edit(callback.message, *await departments_screen())
    await callback.answer()


@router.callback_query(F.data.startswith("va:nd:"))
async def department_chosen(callback: types.CallbackQuery, state: FSMContext):
    await state.clear()
    ids = _ids(callback.data)
    department = await placement.get_department(ids[0]) if ids else None
    if department is None:
        await callback.answer("Bu bo'lim endi mavjud emas.", show_alert=True)
        await _edit(callback.message, *await departments_screen())
        return
    await _edit(callback.message, *await positions_screen(department))
    await callback.answer()


@router.callback_query(F.data.startswith("va:np:"))
async def position_chosen(callback: types.CallbackQuery, state: FSMContext):
    ids = _ids(callback.data)
    position = await placement.get_position(ids[0]) if ids else None
    if position is None:
        await callback.answer("Bu lavozim endi mavjud emas.", show_alert=True)
        return
    locations = await placement.department_locations(position.department_id)
    if not locations:
        await callback.answer("Bu bo'limga ish joyi biriktirilmagan. «🗂 Bo'lim va filiallar» da biriktiring.",
                              show_alert=True)
        return
    if len(locations) == 1:
        await _create(callback, state, position.id, locations[0].id)
        return

    rows = []
    for location in locations:
        exists = await db.find_vacancy(position.id, location.id) is not None
        rows.append([_button(("✅ " if exists else "📍 ") + location.name, f"va:nl:{position.id}:{location.id}")])
    rows.append([_button("◀️ Orqaga", f"va:nd:{position.department_id}")])
    department = await placement.get_department(position.department_id)
    await _edit(
        callback.message,
        f"➕ <b>{escape(position.name)}</b> ({escape(department.name)})\n\nQaysi ish joyiga?\n"
        "<i>✅ — bu ish joyiga vakansiya allaqachon bor.</i>",
        InlineKeyboardMarkup(inline_keyboard=rows),
    )
    await callback.answer()


@router.callback_query(F.data.startswith("va:nl:"))
async def location_chosen(callback: types.CallbackQuery, state: FSMContext):
    ids = _ids(callback.data)
    if not ids or len(ids) != 2:
        await callback.answer(STALE, show_alert=True)
        return
    position = await placement.get_position(ids[0])
    locations = await placement.department_locations(position.department_id) if position else []
    if ids[1] not in {location.id for location in locations}:
        await callback.answer("Bu lavozim yoki ish joyi endi mavjud emas.", show_alert=True)
        return
    await _create(callback, state, ids[0], ids[1])


async def _create(callback: types.CallbackQuery, state: FSMContext, position_id: int, location_id: int):
    vacancy_id, created = await db.create_vacancy(position_id, location_id)
    vacancy = await vacancies.get(vacancy_id)
    if not created:
        await state.clear()
        await _edit(callback.message, *await card_screen(vacancy))
        await callback.answer("Bu vakansiya allaqachon bor.")
        return
    await _ask_description(callback, state, vacancy, new=True)
    await callback.answer("Vakansiya qo'shildi, endi tavsifini yozing")


@router.callback_query(F.data.startswith("va:"))
async def vacancy_action(callback: types.CallbackQuery, state: FSMContext, bot: Bot):
    """
    va:<action>:<vacancy id>: v = card (also "cancel"), t = description, pv = preview,
    o = open / close, d / dy = delete.
    """
    parts = callback.data.split(":")
    vacancy = await vacancies.get(int(parts[2])) if len(parts) == 3 and parts[2].isdigit() else None
    if vacancy is None:
        await callback.answer("Bu vakansiya endi mavjud emas.", show_alert=True)
        return
    action = parts[1]

    if action == "v":
        await state.clear()
        await _edit(callback.message, *await card_screen(vacancy))
    elif action == "t":
        await _ask_description(callback, state, vacancy)
    elif action == "pv":
        sample = InlineKeyboardMarkup(inline_keyboard=[[_button("📝 Ariza topshirish", "va:x")]])
        await bot.send_message(callback.message.chat.id, vacancies.candidate_card(vacancy), reply_markup=sample,
                               parse_mode="HTML", link_preview_options=NO_PREVIEW)
        await _card_below(bot, callback.message.chat.id, callback.message.message_id, vacancy.id)
    elif action == "o":
        if not vacancy.is_open:
            if not vacancy.description:
                await callback.answer("Avval tavsif yozing: tavsifsiz vakansiya ochilmaydi.", show_alert=True)
                return
            if not await vacancies.works_there(vacancy):
                await callback.answer("Lavozim, bo'lim yoki ish joyi faol emas — vakansiyani ochib bo'lmaydi.",
                                      show_alert=True)
                return
        await db.set_vacancy_open(vacancy.id, not vacancy.is_open)
        await _edit(callback.message, *await card_screen(await vacancies.get(vacancy.id)))
        await callback.answer("Yopildi" if vacancy.is_open else "Ochildi — nomzodlarga ko'rinadi")
        return
    elif action == "d":
        await callback.message.edit_reply_markup(reply_markup=InlineKeyboardMarkup(inline_keyboard=[[
            _button("🗑 Ha, o'chirilsin", f"va:dy:{vacancy.id}"), _button("⬅️ Yo'q", f"va:v:{vacancy.id}"),
        ]]))
        await callback.answer("Vakansiya o'chirilsinmi? Tavsifi ham o'chadi. Vaqtincha bo'lsa, «Yopish» yetarli.",
                              show_alert=True)
        return
    elif action == "dy":
        await state.clear()
        await db.delete_vacancy(vacancy.id)
        await _edit(callback.message, *await home_screen())
        await callback.answer("O'chirildi")
        return
    else:
        await callback.answer(STALE, show_alert=True)
        return
    await callback.answer()


# ===========================
# The typed description
# ===========================
@router.message(VacancyState.entering_description)
async def description_entered(message: types.Message, state: FSMContext, bot: Bot):
    if message.text and message.text.startswith("/"):
        await state.clear()
        raise SkipHandler()  # a command cancels the edit and runs as usual
    if not message.text:
        await message.answer("Tavsifni oddiy matn xabari qilib yuboring.")
        return
    if len(message.text) > vacancies.DESCRIPTION_LIMIT:
        await message.answer(f"⚠️ Tavsif juda uzun ({len(message.text)} belgi). "
                             f"{vacancies.DESCRIPTION_LIMIT} belgigacha qisqartirib, qaytadan yuboring.")
        return
    data = await state.get_data()
    await state.clear()
    vacancy = await vacancies.get(data["vacancy_id"])
    if vacancy is None:
        await message.answer("Bu vakansiya o'chirilgan.")
        return

    await db.set_vacancy_description(vacancy.id, message.html_text)
    notice = "✅ Tavsif saqlandi.\n"
    if data.get("new") and not vacancy.is_open and await vacancies.works_there(vacancy):
        await db.set_vacancy_open(vacancy.id, True)  # a new vacancy is opened with its first description
        notice = "✅ Tavsif saqlandi, vakansiya ochildi — nomzodlarga ko'rinadi.\n"
    await _card_below(bot, message.chat.id, data.get("prompt_id"), vacancy.id, notice + "\n")
