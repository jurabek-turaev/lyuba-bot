"""
Employees hired without the bot (a walk-in at a shop, an acquaintance): an invite link.

Admin: "👥 Xodimlar" -> "➕ Yangi xodim qo'shish" -> types the person's full name ->
chooses the department -> position (when it has any) -> work place (when there are
several; one is taken automatically) -> gets a one-time link t.me/<bot>?start=j<token> (valid for INVITE_DAYS) with a share
button, and sends it to the person. "🔗 Taklif havolalari" lists the links that still
work; any of them can be cancelled.

The person: opens the link -> Start -> becomes an active employee with the admin's
name, department, position and work place, and is asked for the video at once (no
questions). If the admin's choice no longer exists by then (deactivated), the person
is asked what is missing, like every new employee. The admin is told who has joined. Candidates see nothing new:
without the link /start works exactly as before.

Edge cases:
    the link is used, cancelled or expired   -> "this link does not work", nothing changes
    the person is already an active employee -> told so, the link stays unused
    the person is blocked                    -> no answer (as always), the admin is told
    the person has an open application       -> it counts as hired (the card is updated)
    a former employee                        -> active again, at the place the admin chose

This router must be included BEFORE handlers/resume.py and handlers/start.py: they
take every /start.
"""
import logging
import re
from datetime import datetime, timedelta
from html import escape
from urllib.parse import quote

from aiogram import Bot, F, Router, types
from aiogram.dispatcher.event.bases import SkipHandler
from aiogram.exceptions import TelegramAPIError, TelegramBadRequest
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup, ReplyKeyboardRemove

import database as db
from config import OWNER_ID
from services import bot_switch, placement

from . import start as employee_start
from .application import notify_admin, refresh_card
from .attendance import show_attendance_choice
from .states import InviteState

logger = logging.getLogger(__name__)

router = Router()
router.message.filter(F.chat.type == "private")

INVITE_DAYS = 3
NAME_LIMIT = 80
PREFIX = "j"  # "/start j<token>"; vacancy links use "v<id>"
_TOKEN = re.compile(r"j([A-Za-z0-9_-]{6,20})")
NOT_WORKING = ("⚠️ Bu taklif havolasi ishlamaydi: muddati o'tgan, bekor qilingan yoki allaqachon "
               "ishlatilgan.\nAdmindan yangi havola so'rang.")


def _button(text: str, data: str) -> InlineKeyboardButton:
    return InlineKeyboardButton(text=text, callback_data=data)


def invite_link(invite: dict) -> str:
    base = bot_switch.new_bot_link or "https://t.me/<bot>"
    return f"{base}?start={PREFIX}{invite['token']}"


def _until(invite: dict) -> str:
    return datetime.strptime(invite["expires_at"], "%Y-%m-%d %H:%M:%S").strftime("%d.%m.%Y %H:%M")


async def invite_rows() -> list:
    """The buttons under the "👥 Xodimlar" list (handlers/admin.py)."""
    rows = [[_button("➕ Yangi xodim qo'shish", "jn:new")]]
    open_invites = await db.list_open_invites()
    if open_invites:
        rows.append([_button(f"🔗 Taklif havolalari ({len(open_invites)})", "jn:list")])
    return rows


# ===========================
# Admin: a new invite
# ===========================
NAME_PROMPT = (
    "➕ <b>Yangi xodim qo'shish</b>\n\n"
    "Botdan ariza topshirmasdan ishga olingan odam uchun (filialga o'zi kelgan, tanish va h.k.).\n\n"
    "Xodimning ism-familiyasini yozing. Masalan: <i>Turayev Safarali</i>"
)
CANCEL = InlineKeyboardMarkup(inline_keyboard=[[_button("❌ Bekor qilish", "jn:c")]])


@router.callback_query(F.data == "jn:new", F.from_user.id == OWNER_ID)
async def ask_name(callback: types.CallbackQuery, state: FSMContext):
    await state.set_state(InviteState.entering_name)
    sent = await callback.message.answer(NAME_PROMPT, reply_markup=CANCEL, parse_mode="HTML")
    await state.update_data(prompt_id=sent.message_id)
    await callback.answer()


@router.callback_query(F.data == "jn:c", F.from_user.id == OWNER_ID)
async def cancel_new(callback: types.CallbackQuery, state: FSMContext):
    await state.clear()
    try:
        await callback.message.edit_text("Bekor qilindi.")
    except TelegramBadRequest:
        pass
    await callback.answer()


async def created_screen(invite: dict) -> tuple[str, InlineKeyboardMarkup]:
    link = invite_link(invite)
    place = await place_text(invite)
    text = (
        f"✅ <b>{escape(invite['full_name'])}</b> uchun taklif havolasi:\n"
        + (f"🏢 {escape(place)}\n" if place else "")
        + f"\n{link}\n\n"
        "Havolani xodimga yuboring. U havolani bosib Start bossa, xodimlar qatoriga qo'shiladi va "
        "darhol video yuborib ishni boshlaydi.\n"
        f"⏳ Bir marta ishlaydi, {_until(invite)} gacha amal qiladi."
    )
    share = ("https://t.me/share/url?url=" + quote(link, safe="")
             + "&text=" + quote("Lyuba botiga xodim sifatida kirish uchun havola", safe=""))
    rows = []
    if bot_switch.new_bot_link:
        rows.append([InlineKeyboardButton(text="📤 Ulashish", url=share)])
    rows.append([_button("❌ Havolani bekor qilish", f"jn:x:{invite['id']}")])
    return text, InlineKeyboardMarkup(inline_keyboard=rows)


@router.message(InviteState.entering_name, F.from_user.id == OWNER_ID)
async def name_entered(message: types.Message, state: FSMContext, bot: Bot):
    if message.text and message.text.startswith("/"):
        await state.clear()
        raise SkipHandler()  # a command cancels it and runs as usual
    name = " ".join((message.text or "").split())
    if not 3 <= len(name) <= NAME_LIMIT or not any(ch.isalpha() for ch in name):
        await message.answer(f"⚠️ Ism-familiyani matn bilan yozing (3–{NAME_LIMIT} belgi).", reply_markup=CANCEL)
        return
    data = await state.get_data()
    await state.clear()
    if data.get("prompt_id"):
        try:
            await bot.delete_message(message.chat.id, data["prompt_id"])
        except TelegramAPIError:
            pass
    await state.set_state(InviteState.choosing_place)
    await state.update_data(name=name)
    text, markup = await department_screen(name)
    await message.answer(text, reply_markup=markup, parse_mode="HTML")


# ===========================
# Admin: where the person works (department -> position -> work place)
# ===========================
STALE = "Bu tugma eskirgan. «➕ Yangi xodim qo'shish» ni qayta bosing."


def _header(name: str) -> str:
    return f"➕ <b>{escape(name)}</b>\n\n"


def _choice_markup(rows: list, back: bool) -> InlineKeyboardMarkup:
    if back:
        rows.append([_button("◀️ Bo'limlar", "jn:dl")])
    rows.append([_button("❌ Bekor qilish", "jn:c")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


async def department_screen(name: str) -> tuple[str, InlineKeyboardMarkup]:
    departments = await placement.list_departments()
    if not departments:
        return (_header(name) + "⚠️ Hozircha bo'limlar yo'q. Avval «🗂 Bo'lim va filiallar» da bo'lim qo'shing.",
                _choice_markup([], back=False))
    rows = [[_button(department.name, f"jn:d:{department.id}")] for department in departments]
    return _header(name) + "Qaysi bo'limda ishlaydi?", _choice_markup(rows, back=False)


async def _name(callback: types.CallbackQuery, state: FSMContext) -> str | None:
    """The name typed earlier; None (and an alert) when the wizard is gone (a restart)."""
    data = await state.get_data()
    if await state.get_state() != InviteState.choosing_place.state or not data.get("name"):
        await callback.answer(STALE, show_alert=True)
        return None
    return data["name"]


def _arg(callback: types.CallbackQuery) -> int | None:
    value = callback.data.rsplit(":", 1)[1]
    return int(value) if value.isdigit() else None


@router.callback_query(F.data == "jn:dl", F.from_user.id == OWNER_ID)
async def back_to_departments(callback: types.CallbackQuery, state: FSMContext):
    name = await _name(callback, state)
    if name is None:
        return
    await _edit(callback, *await department_screen(name))
    await callback.answer()


@router.callback_query(F.data.startswith("jn:d:"), F.from_user.id == OWNER_ID)
async def department_chosen(callback: types.CallbackQuery, state: FSMContext):
    name = await _name(callback, state)
    if name is None:
        return
    department_id = _arg(callback)
    department = await placement.get_department(department_id) if department_id else None
    if department is None:
        await callback.answer("Bu bo'lim endi mavjud emas.", show_alert=True)
        await _edit(callback, *await department_screen(name))
        return
    await state.update_data(department_id=department.id, position_id=None)
    positions = await placement.department_positions(department.id)
    if positions:
        rows = [[_button(position.name, f"jn:p:{position.id}")] for position in positions]
        await _edit(callback, _header(name) + f"🏢 Bo'lim: <b>{escape(department.name)}</b>\n\nLavozimini tanlang:",
                    _choice_markup(rows, back=True))
        await callback.answer()
        return
    await _ask_location(callback, state, name)


@router.callback_query(F.data.startswith("jn:p:"), F.from_user.id == OWNER_ID)
async def position_chosen(callback: types.CallbackQuery, state: FSMContext):
    name = await _name(callback, state)
    if name is None:
        return
    data = await state.get_data()
    position_id = _arg(callback)
    position = await placement.get_position(position_id) if position_id else None
    if position is None or position.department_id != data.get("department_id"):
        await callback.answer("Bu lavozim endi mavjud emas.", show_alert=True)
        await _edit(callback, *await department_screen(name))
        return
    await state.update_data(position_id=position.id)
    await _ask_location(callback, state, name)


async def _ask_location(callback: types.CallbackQuery, state: FSMContext, name: str):
    """One work place: it is taken. Several: the admin chooses. None: the admin must add one first."""
    data = await state.get_data()
    department = await placement.get_department(data["department_id"])
    locations = await placement.department_locations(department.id)
    if not locations:
        await callback.answer(f"⚠️ «{department.name}» bo'limiga hali ish joyi biriktirilmagan. "
                              "Avval «🗂 Bo'lim va filiallar» da biriktiring.", show_alert=True)
        return
    if len(locations) == 1:
        await _create(callback, state, name, locations[0].id)
        return
    rows = [[_button(location.name, f"jn:l:{location.id}")] for location in locations]
    await _edit(callback, _header(name) + f"🏢 {await _place_line(data['department_id'], data.get('position_id'))}"
                "\n\nQaysi filialda ishlaydi?", _choice_markup(rows, back=True))
    await callback.answer()


@router.callback_query(F.data.startswith("jn:l:"), F.from_user.id == OWNER_ID)
async def location_chosen(callback: types.CallbackQuery, state: FSMContext):
    name = await _name(callback, state)
    if name is None:
        return
    data = await state.get_data()
    location_id = _arg(callback)
    locations = await placement.department_locations(data["department_id"])
    if location_id not in {location.id for location in locations}:
        await callback.answer("Bu filial endi mavjud emas.", show_alert=True)
        await _edit(callback, *await department_screen(name))
        return
    await _create(callback, state, name, location_id)


async def _create(callback: types.CallbackQuery, state: FSMContext, name: str, location_id: int):
    data = await state.get_data()
    await state.clear()
    invite = await db.create_invite(name, timedelta(days=INVITE_DAYS), data["department_id"],
                                    data.get("position_id"), location_id)
    await _edit(callback, *await created_screen(invite))
    await callback.answer("Havola tayyor")


async def _place_line(department_id, position_id=None, location_id=None) -> str:
    """"Savdo · Sotuvchi · Eski bozor" (deactivated ones too: it is a record)."""
    parts = []
    department = await db.get_department(department_id) if department_id else None
    if department:
        parts.append(department[1])
    position = await db.get_position(position_id) if position_id else None
    if position:
        parts.append(position[2])
    location = await db.get_location(location_id) if location_id else None
    if location:
        parts.append(location[1])
    return " · ".join(parts)


async def place_text(invite: dict) -> str:
    return await _place_line(invite.get("department_id"), invite.get("position_id"), invite.get("location_id"))


# ===========================
# Admin: the links that still work
# ===========================
async def list_screen() -> tuple[str, InlineKeyboardMarkup]:
    invites = await db.list_open_invites()
    rows = [[_button(f"❌ {invite['full_name']} · {_until(invite)[:5]} gacha", f"jn:xl:{invite['id']}")]
            for invite in invites]
    rows.append([_button("◀️ Xodimlar", "emps:home")])
    if not invites:
        return "🔗 Ishlayotgan taklif havolasi yo'q.", InlineKeyboardMarkup(inline_keyboard=rows)
    lines = ["🔗 <b>Taklif havolalari</b> (hali ishlatilmagan)", ""]
    for invite in invites:
        place = await place_text(invite)
        lines.append(f"• {escape(invite['full_name'])} — {_until(invite)} gacha"
                     + (f"\n  🏢 {escape(place)}" if place else "") + f"\n  {invite_link(invite)}")
    lines += ["", "Bekor qilish uchun tugmani bosing."]
    return "\n".join(lines), InlineKeyboardMarkup(inline_keyboard=rows)


async def _edit(callback: types.CallbackQuery, text: str, markup: InlineKeyboardMarkup | None):
    try:
        await callback.message.edit_text(text, reply_markup=markup, parse_mode="HTML",
                                         disable_web_page_preview=True)
    except TelegramBadRequest:
        pass  # "message is not modified"


@router.callback_query(F.data == "jn:list", F.from_user.id == OWNER_ID)
async def show_list(callback: types.CallbackQuery):
    await _edit(callback, *await list_screen())
    await callback.answer()


@router.callback_query(F.data.startswith("jn:x"), F.from_user.id == OWNER_ID)
async def cancel_invite(callback: types.CallbackQuery):
    """jn:x:<id> from the new link's message, jn:xl:<id> from the list."""
    action, _, invite_id = callback.data[3:].partition(":")
    invite = await db.get_invite(int(invite_id)) if invite_id.isdigit() else None
    if invite is None:
        await callback.answer("Havola topilmadi.", show_alert=True)
        return
    cancelled = await db.cancel_invite(invite["id"])
    if action == "xl":
        await _edit(callback, *await list_screen())
    elif cancelled:
        await _edit(callback, f"❌ <b>{escape(invite['full_name'])}</b> uchun taklif havolasi bekor qilindi.", None)
    if cancelled:
        await callback.answer("Havola bekor qilindi")
    else:
        await callback.answer("Bu havola allaqachon ishlatilgan yoki bekor qilingan.", show_alert=True)


# ===========================
# The person: /start j<token>
# ===========================
def _token(args: str | None) -> str | None:
    found = _TOKEN.fullmatch(args or "")
    return found.group(1) if found else None


@router.message(Command("start", magic=F.args.regexp(_TOKEN.pattern)), F.from_user.id != OWNER_ID)
async def join(message: types.Message, state: FSMContext, bot: Bot):
    user = message.from_user
    invite = await db.get_invite_by_token(_token(message.text.split(maxsplit=1)[1]))

    if await db.is_employee_approved(user.id):
        if invite is None or invite["used_by"] != user.id:
            await message.answer("✅ Siz allaqachon xodimlar ro'yxatidasiz.")
        raise SkipHandler()  # the usual employee /start

    latest = await db.get_latest_application(user.id)
    if latest is not None and latest[1] == db.STATUS_BLOCKED:
        if invite is not None and invite["used_at"] is None and invite["cancelled_at"] is None:
            await notify_admin(
                bot,
                f"🚫 <b>{escape(invite['full_name'])}</b> uchun taklif havolasini bloklangan foydalanuvchi "
                f"ochdi ({_telegram_name(user)}). Havola ishlatilmadi.\n"
                "Avval uni «🔓 Blokdan chiqarish» orqali blokdan chiqaring, keyin havolani qayta bostiring.",
            )
        return  # blocked users get no answer at all

    hired = await db.join_by_invite(invite["id"], user.id, user.username) if invite else None
    if hired is None:
        await message.answer(NOT_WORKING)
        return

    await state.clear()
    place = await place_text(invite)
    await message.answer(
        f"👋 {escape(invite['full_name'])}, <b>Lyuba</b> jamoasiga xush kelibsiz!\n"
        "Siz xodim sifatida qo'shildingiz."
        + (f"\n🏢 {escape(place)}" if place else ""),
        parse_mode="HTML", reply_markup=ReplyKeyboardRemove(),
    )
    await _first_step(message, state)

    text = (f"✅ <b>{escape(invite['full_name'])}</b> taklif havolasi orqali botga kirdi va xodim bo'ldi.\n"
            + (f"🏢 {escape(place)}\n" if place else "")
            + f"Telegram: {_telegram_name(user)}")
    if hired:
        text += "\nUning ochiq arizasi «ishga qabul qilindi» deb belgilandi."
    await notify_admin(bot, text)
    for app_id in hired:
        await refresh_card(bot, app_id)


async def _first_step(message: types.Message, state: FSMContext):
    """
    The admin's choice is complete: the Keldim button at once. Whatever was deactivated since
    is asked like at a usual /start (department, or the work place among several).
    """
    department, locations, _ = await placement.employee_placement(message.from_user.id)
    if department is None:
        await employee_start.ask_department(message)
        return
    location = await placement.current_location(message.from_user.id)
    if location is None:
        await employee_start.offer_locations(message, state, message.from_user.id, department, locations, "")
        return
    await state.update_data(location_id=location.id)
    await show_attendance_choice(message, state, message.from_user.id)


def _telegram_name(user: types.User) -> str:
    name = escape(user.full_name or "—")
    return f"{name} (@{escape(user.username)})" if user.username else name
