import logging
from datetime import datetime
from html import escape

from aiogram import F, Router, types
from aiogram.enums import ButtonStyle
from aiogram.fsm.context import FSMContext
from aiogram.types import KeyboardButton, ReplyKeyboardMarkup

import database as db
from services import telegram_group, worktime
from services.placement import Location

from .states import reset_keep_branch

logger = logging.getLogger(__name__)

router = Router()
router.message.filter(F.chat.type == "private")


# The phone sends its current location when the button is pressed: no map, no live location
CHECKIN_TEXT = "✅ Keldim"
CHECKOUT_TEXT = "🚪 Ketdim"
# Text buttons of the version before 2026-12-16, still on some phones after the update
OLD_CHECKIN_TEXT = "📍 Keldim"
OLD_CHECKOUT_TEXT = "📍 Ketdim"


def _location_keyboard(text: str, style: ButtonStyle) -> ReplyKeyboardMarkup:
    # is_persistent: the button stays on the screen, the employee does not have to look for it
    return ReplyKeyboardMarkup(
        keyboard=[[KeyboardButton(text=text, request_location=True, style=style)]],
        resize_keyboard=True,
        is_persistent=True,
    )


def get_checkin_keyboard() -> ReplyKeyboardMarkup:
    return _location_keyboard(CHECKIN_TEXT, ButtonStyle.SUCCESS)  # green


def get_checkout_keyboard() -> ReplyKeyboardMarkup:
    return _location_keyboard(CHECKOUT_TEXT, ButtonStyle.DANGER)  # red


CHECKIN_HINT = f"Ishga kelganingizda pastdagi yashil <b>«{CHECKIN_TEXT}»</b> tugmasini bosing."
CHECKOUT_HINT = f"Ishdan ketayotganingizda pastdagi qizil <b>«{CHECKOUT_TEXT}»</b> tugmasini bosing."
TOMORROW_HINT = f"Ertaga kelganingizda pastdagi yashil <b>«{CHECKIN_TEXT}»</b> tugmasini bosing."


async def show_attendance_choice(message: types.Message, state: FSMContext, user_id: int, prefix: str = ""):
    """
    The one button of the moment: Ketdim during the shift, Keldim otherwise. After the
    shift of today Keldim stays on the screen for tomorrow; pressed today it records nothing.
    """
    prefix = escape(prefix, quote=False)  # plain text (names of places), the hints are HTML
    if await db.get_open_attendance_id(user_id):
        await message.answer(prefix + CHECKOUT_HINT, reply_markup=get_checkout_keyboard(), parse_mode="HTML")
        return

    if await db.has_closed_attendance_today(user_id, db.today_str()):
        await message.answer(
            prefix + "✅ Siz bugun ish faoliyatingizni allaqachon yakunlagansiz.\n\n" + TOMORROW_HINT,
            reply_markup=get_checkin_keyboard(),
            parse_mode="HTML",
        )
        await reset_keep_branch(state)
        return

    await message.answer(prefix + CHECKIN_HINT, reply_markup=get_checkin_keyboard(), parse_mode="HTML")


# ===========================
# Old text buttons: answered with the new location button
# ===========================
@router.message(F.text.in_({OLD_CHECKIN_TEXT, OLD_CHECKOUT_TEXT}))
async def old_text_button(message: types.Message, state: FSMContext):
    await show_attendance_choice(message, state, message.from_user.id)


# ===========================
# Yakunlash funksiyalari — handlers/location.py chaqiradi, video kelgach
# (masofa allaqachon tekshirilgan va ruxsat etilgan chegarada)
# ===========================
async def _job_names(user_id: int) -> tuple[str | None, str | None]:
    """(department, position) of the employee for the group message, None when not set."""
    job = await db.get_employee_job(user_id)  # (full_name, dept_id, department, position_id, position, is_active)
    return (job[2], job[4]) if job else (None, None)


async def finalize_check_in(message: types.Message, state: FSMContext, distance: int, location: Location):
    data = await state.get_data()
    name = data.get("name")
    branch = location.name

    user_id = message.from_user.id
    work_date = db.today_str()

    if await db.get_open_attendance_id(user_id):
        await message.answer(
            "⚠️ Siz allaqachon 'Keldim' deb belgilagansiz.",
            reply_markup=get_checkout_keyboard(),
        )
        await reset_keep_branch(state)
        return

    await db.create_check_in(user_id, name, branch, distance, work_date, location.id)

    # Mahalliy (server TZ) vaqti — bazaga yoziladigan datetime.now() bilan izchil.
    # message.date ishlatilmaydi, chunki u Telegram bergan UTC vaqti bo'ladi.
    time_str = datetime.now().strftime("%d.%m.%Y %H:%M:%S")
    # Guruhga xabar yuborish timeout'da yiqilsa ham, baza allaqachon yozilgan —
    # xodimga tasdiq berish va FSM'ni tozalash BLOKLANMASLIGI kerak. Aks holda
    # xodim tasdiq olmay qayta video yuboradi va holatlar chalkashadi.
    try:
        department, position = await _job_names(user_id)
        await telegram_group.send_check_in(message.bot, location.group_id, name, branch, distance, time_str,
                                           department, position, reply_to=data.get("group_video_id"))
    except Exception as error:
        telegram_group.log_send_error("Guruhga 'Keldi'", branch, error)

    await message.answer(
        f"✅ {branch} hududida tasdiqlandi. Kelganingiz qayd etildi.\n\n" + CHECKOUT_HINT,
        reply_markup=get_checkout_keyboard(),
        parse_mode="HTML",
    )
    await reset_keep_branch(state)


async def finalize_check_out(message: types.Message, state: FSMContext, distance: int, location: Location):
    data = await state.get_data()
    name = data.get("name")
    branch = location.name
    open_id = data.get("open_attendance_id")

    check_out_time = await db.create_check_out(open_id, distance) if open_id else None
    if check_out_time is None:
        # Auto-close already closed this shift while the employee was sending the video
        await message.answer(
            "⚠️ Bu smena allaqachon yopilgan (tizim tomonidan avtomatik yopilgan bo'lishi mumkin).",
            reply_markup=get_checkin_keyboard(),
        )
        await reset_keep_branch(state)
        return

    check_in_time, _ = await db.get_attendance_times(open_id)
    hours = worktime.calculate_hours(check_in_time, check_out_time)
    await db.save_work_hours(open_id, hours)

    # Mahalliy (server TZ) vaqti — bazadagi datetime.now() bilan izchil.
    time_str = datetime.now().strftime("%d.%m.%Y %H:%M:%S")
    # Guruhga xabar timeout'da yiqilsa ham, chiqish allaqachon bazaga yozilgan —
    # xodimga tasdiq berish va FSM'ni tozalash BLOKLANMASLIGI kerak.
    try:
        department, position = await _job_names(message.from_user.id)
        await telegram_group.send_check_out(message.bot, location.group_id, name, branch, distance, time_str,
                                            hours, department, position, reply_to=data.get("group_video_id"))
    except Exception as error:
        telegram_group.log_send_error("Guruhga 'Ketdi'", branch, error)

    await message.answer(
        f"✅ {branch} hududida tasdiqlandi. Ketganingiz qayd etildi. Rahmat!\n\n" + TOMORROW_HINT,
        reply_markup=get_checkin_keyboard(),
        parse_mode="HTML",
    )
    await reset_keep_branch(state)