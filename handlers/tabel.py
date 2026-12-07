"""
Admin: "📊 Tabel" / /tabel — the attendance tabel for a chosen period.

    📅 Joriy oy       the current month (every date of the month is a column, as before)
    ⏮ O'tgan oy       the whole previous month
    🗓 Oxirgi 3 oy    the current month and the two before it, one sheet per month + "Umumiy"
    📆 Sana tanlash   an inline calendar: the first day, then the last day (12 months at most)

The calendar keeps no state: every button carries the dates it needs, so it still
works after a restart. Days with no possible data (before the first attendance record,
in the future, past the 12-month limit) are shown as "·" and do nothing.
"""
import calendar
import logging
from datetime import date, datetime

from aiogram import F, Router, types
from aiogram.exceptions import TelegramBadRequest
from aiogram.filters import Command
from aiogram.types import FSInputFile, InlineKeyboardButton, InlineKeyboardMarkup

import database as db
from config import OWNER_ID
from services import excel

logger = logging.getLogger(__name__)

router = Router()
router.message.filter(F.chat.type == "private", F.from_user.id == OWNER_ID)
router.callback_query.filter(F.from_user.id == OWNER_ID)

MONTHS = ["Yanvar", "Fevral", "Mart", "Aprel", "May", "Iyun",
          "Iyul", "Avgust", "Sentabr", "Oktabr", "Noyabr", "Dekabr"]
WEEKDAYS = ["Du", "Se", "Ch", "Pa", "Ju", "Sh", "Ya"]
MAX_MONTHS = 12
PAY_NOTE = "ℹ️ Grafik va maosh — hozirgi sozlamalar bo'yicha hisoblangan."
STALE = "Bu tugma eskirgan. /tabel ni qayta bosing."


def _button(text: str, data: str) -> InlineKeyboardButton:
    return InlineKeyboardButton(text=text, callback_data=data)


def _first_of_month(day: date, months_back: int = 0) -> date:
    index = day.year * 12 + day.month - 1 - months_back
    return date(index // 12, index % 12 + 1, 1)


def _last_of_month(day: date) -> date:
    return day.replace(day=calendar.monthrange(day.year, day.month)[1])


def _span(start: date, end: date) -> str:
    return f"{start:%d.%m.%Y} – {end:%d.%m.%Y}"


def latest_end(start: date, today: date) -> date:
    """The last day a period starting on `start` may reach: 12 calendar months, never past today."""
    return min(today, _last_of_month(_first_of_month(start, -(MAX_MONTHS - 1))))


# ===========================
# The period menu
# ===========================
def menu_screen(today: date) -> tuple[str, InlineKeyboardMarkup]:
    previous = _first_of_month(today, 1)
    three = _first_of_month(today, 2)
    rows = [
        [_button(f"📅 Joriy oy ({today.replace(day=1):%d.%m} – {today:%d.%m})", "tb:cur")],
        [_button(f"⏮ O'tgan oy ({MONTHS[previous.month - 1]})", "tb:prev")],
        [_button(f"🗓 Oxirgi 3 oy ({three:%d.%m} – {today:%d.%m})", "tb:3m")],
        [_button("📆 Sana tanlash", "tb:pick")],
        [_button("✖️ Yopish", "tb:close")],
    ]
    return "📊 <b>Tabel</b> — qaysi davr uchun?", InlineKeyboardMarkup(inline_keyboard=rows)


@router.message(Command("tabel"))
async def show_menu(message: types.Message):
    text, markup = menu_screen(date.today())
    await message.answer(text, reply_markup=markup, parse_mode="HTML")


# ===========================
# The calendar
# ===========================
def calendar_markup(month: date, low: date, high: date, nav: str, pick: str,
                    marked: date | None = None, extra: list | None = None) -> InlineKeyboardMarkup:
    """
    One month of buttons. Days low..high can be picked (callback pick + YYYYMMDD), the
    arrows move between the months of low..high (callback nav + YYYYMM).
    """
    noop = "tb:x"
    previous = _first_of_month(month, 1)
    following = _first_of_month(month, -1)
    rows = [[
        _button("◀️", f"{nav}{previous:%Y%m}") if previous >= low.replace(day=1) else _button(" ", noop),
        _button(f"{MONTHS[month.month - 1]} {month.year}", noop),
        _button("▶️", f"{nav}{following:%Y%m}") if following <= high else _button(" ", noop),
    ], [_button(name, noop) for name in WEEKDAYS]]

    for week in calendar.monthcalendar(month.year, month.month):
        row = []
        for number in week:
            if number == 0:
                row.append(_button(" ", noop))
                continue
            day = month.replace(day=number)
            if not low <= day <= high:
                row.append(_button("·", noop))
            else:
                row.append(_button(f"•{number}•" if day == marked else str(number), f"{pick}{day:%Y%m%d}"))
        rows.append(row)

    rows += extra or []
    rows.append([_button("◀️ Davrlar", "tb:menu"), _button("✖️ Yopish", "tb:close")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def start_screen(month: date, first: date, today: date) -> tuple[str, InlineKeyboardMarkup]:
    text = "📆 <b>Sana tanlash</b>\n\nBoshlanish sanasini tanlang:"
    return text, calendar_markup(month, first, today, "tb:s:", "tb:sd:")


def end_screen(month: date, start: date, today: date) -> tuple[str, InlineKeyboardMarkup]:
    high = latest_end(start, today)
    text = (f"📆 Boshlanish: <b>{start:%d.%m.%Y}</b>\n\n"
            f"Tugash sanasini tanlang (eng uzun davr — {MAX_MONTHS} oy, {high:%d.%m.%Y} gacha):")
    again = [[_button("🔄 Boshlanishni o'zgartirish", f"tb:s:{start:%Y%m}")]]
    return text, calendar_markup(month, start, high, f"tb:e:{start:%Y%m%d}:", f"tb:ed:{start:%Y%m%d}:",
                                 marked=start, extra=again)


def _parse(value: str, fmt: str) -> date | None:
    try:
        return datetime.strptime(value, fmt).date()
    except ValueError:
        return None


async def _edit(callback: types.CallbackQuery, text: str, markup: InlineKeyboardMarkup | None):
    try:
        await callback.message.edit_text(text, reply_markup=markup, parse_mode="HTML")
    except TelegramBadRequest:
        pass  # "message is not modified"


# ===========================
# Buttons
# ===========================
@router.callback_query(F.data == "tb:x")
async def noop(callback: types.CallbackQuery):
    await callback.answer()


@router.callback_query(F.data == "tb:menu")
async def back_to_menu(callback: types.CallbackQuery):
    await _edit(callback, *menu_screen(date.today()))
    await callback.answer()


@router.callback_query(F.data == "tb:close")
async def close(callback: types.CallbackQuery):
    try:
        await callback.message.delete()
    except TelegramBadRequest:
        pass
    await callback.answer()


@router.callback_query(F.data.in_({"tb:cur", "tb:prev", "tb:3m"}))
async def quick_period(callback: types.CallbackQuery):
    today = date.today()
    if callback.data == "tb:cur":
        month = today.replace(day=1)
        await _send(callback, month, today, monthly=month)
    elif callback.data == "tb:prev":
        month = _first_of_month(today, 1)
        await _send(callback, month, _last_of_month(month), monthly=month)
    else:
        await _send(callback, _first_of_month(today, 2), today)


@router.callback_query(F.data == "tb:pick")
async def pick(callback: types.CallbackQuery):
    first, today = await db.get_first_work_date(), date.today()
    if first is None or first > today:
        await callback.answer("Hali davomat yozuvi yo'q.", show_alert=True)
        return
    await _edit(callback, *start_screen(today.replace(day=1), first, today))
    await callback.answer()


@router.callback_query(F.data.startswith("tb:s:"))
async def start_month(callback: types.CallbackQuery):
    first, today = await db.get_first_work_date(), date.today()
    month = _parse(callback.data[5:], "%Y%m")
    if first is None or month is None or not first.replace(day=1) <= month <= today:
        await callback.answer(STALE, show_alert=True)
        return
    await _edit(callback, *start_screen(month, first, today))
    await callback.answer()


@router.callback_query(F.data.startswith("tb:sd:"))
async def start_chosen(callback: types.CallbackQuery):
    first, today = await db.get_first_work_date(), date.today()
    start = _parse(callback.data[6:], "%Y%m%d")
    if first is None or start is None or not first <= start <= today:
        await callback.answer(STALE, show_alert=True)
        return
    await _edit(callback, *end_screen(start.replace(day=1), start, today))
    await callback.answer()


def _start_and(callback_data: str, prefix: str, fmt: str) -> tuple[date | None, date | None]:
    """"tb:e:20261105:202612" -> (05.11.2026, 01.12.2026)."""
    parts = callback_data[len(prefix):].split(":")
    if len(parts) != 2:
        return None, None
    return _parse(parts[0], "%Y%m%d"), _parse(parts[1], fmt)


@router.callback_query(F.data.startswith("tb:e:"))
async def end_month(callback: types.CallbackQuery):
    today = date.today()
    start, month = _start_and(callback.data, "tb:e:", "%Y%m")
    if start is None or month is None or not start.replace(day=1) <= month <= latest_end(start, today):
        await callback.answer(STALE, show_alert=True)
        return
    await _edit(callback, *end_screen(month, start, today))
    await callback.answer()


@router.callback_query(F.data.startswith("tb:ed:"))
async def end_chosen(callback: types.CallbackQuery):
    today = date.today()
    start, end = _start_and(callback.data, "tb:ed:", "%Y%m%d")
    if start is None or end is None or not start <= end <= latest_end(start, today):
        await callback.answer(STALE, show_alert=True)
        return
    await _send(callback, start, end)


# ===========================
# Making and sending the file
# ===========================
async def _send(callback: types.CallbackQuery, start: date, end: date, monthly: date | None = None):
    """
    monthly: a whole-month tabel of that month (its columns are every date of the month,
    as the tabel always was); otherwise one sheet per month part of start..end.
    """
    await callback.answer()
    await _edit(callback, f"⏳ Tabel tayyorlanmoqda: {_span(start, end)}…", None)

    if not await db.get_attendance_between(start, end):
        await _edit(callback, f"📊 {_span(start, end)}\n\nBu davrda davomat yozuvi yo'q.",
                    InlineKeyboardMarkup(inline_keyboard=[[_button("◀️ Davrlar", "tb:menu")]]))
        return

    try:
        if monthly is not None:
            path = await excel.generate_monthly_tabel(monthly.year, monthly.month)
            caption = f"📊 {monthly:%m.%Y} oyi uchun tabel"
        else:
            path = await excel.generate_period_tabel(start, end)
            caption = f"📊 Tabel: {_span(start, end)}"
            if start.month != end.month or start.year != end.year:
                caption += "\nBirinchi varaq «Umumiy» — har bir xodimning oylar bo'yicha jami."
        if start < date.today().replace(day=1):
            caption += "\n" + PAY_NOTE
        await callback.message.answer_document(FSInputFile(path), caption=caption)
    except Exception:
        logger.exception("[tabel] %s tabelini yaratib bo'lmadi", _span(start, end))
        await _edit(callback, "⚠️ Tabelni tayyorlashda xatolik yuz berdi. Qaytadan urinib ko'ring.",
                    InlineKeyboardMarkup(inline_keyboard=[[_button("◀️ Davrlar", "tb:menu")]]))
        return
    await _edit(callback, f"✅ Tabel yuborildi: {_span(start, end)}", None)
