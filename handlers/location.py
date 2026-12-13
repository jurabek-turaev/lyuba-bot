import asyncio
import logging
from collections import defaultdict
from datetime import datetime, timedelta

from aiogram import F, Router, types
from aiogram.fsm.context import FSMContext
from aiogram.types import (
    ContentType,
    KeyboardButton,
    ReplyKeyboardMarkup,
    ReplyKeyboardRemove,
)

import database as db
from config import DEVELOPER_ID, MAX_DISTANCE
from services import gps, placement, telegram_group

from .attendance import finalize_check_in, finalize_check_out
from .states import AttendanceState, reset_keep_branch

logger = logging.getLogger(__name__)

router = Router()
router.message.filter(F.chat.type == "private")

MIN_NAME_LEN = 3
MAX_NAME_LEN = 100

# Har bir foydalanuvchi uchun alohida qulf (lock). Xodim internet sekinligi
# sababli 2-3 ta videoni ketma-ket yuborsa, ular Telegram tomonda navbatga
# yig'ilib, tarmoq tiklangach BIRDANIGA botga yetib keladi. Qulfsiz holda ular
# parallel ishlanib, biri "Keldim", boshqasi "Ketdim" oqimiga tushib holatlarni
# aralashtirib yuboradi (kelish/ketish bir kunda chalkashadi). Qulf har bir
# xodim uchun oqimni ketma-ket (bittalab) bajarilishini kafolatlaydi.
# A video this soon after "Keldim" is a late copy of the arrival video, not leaving
LEAVE_NOT_BEFORE = timedelta(hours=3)
_user_video_locks: dict[int, asyncio.Lock] = defaultdict(asyncio.Lock)


# ===========================
# Tugmalar
# ===========================
def get_checkin_keyboard():
    return ReplyKeyboardMarkup(
        keyboard=[[KeyboardButton(text="📍 Keldim")]],
        resize_keyboard=True,
        one_time_keyboard=True,
    )


def get_checkout_keyboard():
    return ReplyKeyboardMarkup(
        keyboard=[[KeyboardButton(text="📍 Ketdim")]],
        resize_keyboard=True,
        one_time_keyboard=True,
    )


def get_location_request_keyboard():
    return ReplyKeyboardMarkup(
        keyboard=[[KeyboardButton(text="📍 Joylashuvni yuborish", request_location=True)]],
        resize_keyboard=True,
        one_time_keyboard=True,
    )


async def show_attendance_choice(message: types.Message, state: FSMContext, user_id: int):
    """Xodimning bugungi holatiga qarab faqat Keldim yoki faqat Ketdim tugmasini ko'rsatadi."""
    open_id = await db.get_open_attendance_id(user_id)

    if open_id:
        await state.update_data(open_attendance_id=open_id)
        await db.mark_checkout_requested(open_id)
        await message.answer(
            "Ishni yakunlash uchun tugmani bosing.",
            reply_markup=get_checkout_keyboard(),
        )
        return

    if await db.has_closed_attendance_today(user_id, db.today_str()):
        await message.answer(
            "✅ Siz bugun ish faoliyatingizni allaqachon yakunlagansiz.",
            reply_markup=ReplyKeyboardRemove(),
        )
        await reset_keep_branch(state)
        return

    await message.answer(
        "Ishni boshlash uchun tugmani bosing.",
        reply_markup=get_checkin_keyboard(),
    )


# ===========================
# Video
# ===========================
@router.message(F.content_type == ContentType.VIDEO_NOTE)
async def handle_video(message: types.Message, state: FSMContext):
    user_id = message.from_user.id
    lock = _user_video_locks[user_id]

    # Agar oldingi video hali ishlanayotgan bo'lsa (masalan xodim internet
    # sekinligi sababli 2-3 tasini birdan yuborgan), yangisini rad etamiz.
    # Aks holda bir video "Keldim", boshqasi "Ketdim" oqimiga tushib holatni
    # aralashtirib yuboradi. Xodim javobni kutib, keyin qayta yuboradi.
    if lock.locked():
        logger.info("Video e'tiborsiz qoldirildi — oldingisi hali ishlanmoqda (user_id=%s)", user_id)
        await message.answer(
            "⏳ Oldingi videongiz hali qayta ishlanmoqda. "
            "Iltimos, bir oz kuting va javobni oling."
        )
        return

    async with lock:
        await _process_video(message, state)


async def _process_video(message: types.Message, state: FSMContext):
    data = await state.get_data()

    # An open shift is finished where it started (even if that location was
    # deactivated or unlinked since the check-in)
    open_record = await db.get_open_attendance(message.from_user.id)
    open_id = open_record[0] if open_record else None

    if open_record is not None:
        checked_in = datetime.strptime(open_record[1], "%Y-%m-%d %H:%M:%S")
        if datetime.now() - checked_in < LEAVE_NOT_BEFORE:
            # A late copy of the arrival video (slow internet: the employee sent it twice),
            # not the intention to leave: nothing changes, the group gets no second video
            await message.answer(
                f"✅ Siz {checked_in:%H:%M} da kelganingiz qayd etilgan.\n"
                "Ishdan ketayotganingizda video yuboring."
            )
            return
    location = await placement.open_shift_location(open_id) if open_id else None

    if location is None:
        # FSM data lives in memory: after a bot restart the location comes from the database
        location = await placement.current_location(message.from_user.id, data.get("location_id"))
        if location is None:
            await message.answer("⚠️ Avval /start orqali filialni tanlang.")
            return
        await state.update_data(location_id=location.id)

    await state.update_data(video_id=message.video_note.file_id)

    # Video guruhga fon vazifasi sifatida yuboriladi — Telegram API timeout'da
    # 30+ soniya osilib qolsa ham xodimning oqimi (keldi/ketdi) BLOKLANMAYDI.
    # Guruhga yuborib bo'lmasa (bot guruhdan chiqarilgan, tarmoq timeout va h.k.),
    # xatoni ushlab loglaymiz.
    asyncio.create_task(
        _send_video_to_group(message.bot, location, message.video_note.file_id)
    )

    existing_name = await db.get_employee_name(message.from_user.id)

    if existing_name is None:
        await message.answer(
            "Siz yangi xodimsiz.\n"
            "Iltimos Ism va Familiyangizni yuboring."
        )
        await state.set_state(AttendanceState.waiting_for_name)
    else:
        await db.update_username(message.from_user.id, message.from_user.username)
        await state.update_data(name=existing_name)
        await message.answer(f"✅ Video qabul qilindi, {existing_name}.")
        await show_attendance_choice(message, state, message.from_user.id)


async def _send_video_to_group(bot, location: placement.Location, video_id: str):
    try:
        await telegram_group.send_video(bot, location.group_id, location.name, video_id)
    except Exception:
        logger.exception("Guruhga video yuborib bo'lmadi (branch=%s)", location.name)


# ===========================
# Ism (faqat yangi xodim uchun)
# ===========================
@router.message(AttendanceState.waiting_for_name)
async def get_name(message: types.Message, state: FSMContext):
    # Xodim matn o'rniga rasm/stiker/video yuborishi mumkin — bunda message.text = None
    if not message.text:
        await message.answer("⚠️ Iltimos, Ism va Familiyangizni MATN ko'rinishida yuboring.")
        return

    full_name = message.text.strip()

    if len(full_name) < MIN_NAME_LEN:
        await message.answer("⚠️ Ism juda qisqa. Ism va Familiyangizni to'liq yozing.")
        return

    if len(full_name) > MAX_NAME_LEN:
        await message.answer("⚠️ Ism juda uzun. Iltimos, faqat Ism va Familiyangizni yozing.")
        return

    await db.save_employee_name(message.from_user.id, full_name, message.from_user.username)
    await state.update_data(name=full_name)
    await state.set_state(None)

    await message.answer(f"Rahmat, {full_name}!")
    await show_attendance_choice(message, state, message.from_user.id)


# ===========================
# Lokatsiya — Keldim/Ketdim tugmasi bosilgandan KEYIN keladi
# ===========================
@router.message(
    AttendanceState.waiting_for_location,
    F.content_type == ContentType.LOCATION,
)
async def handle_location(message: types.Message, state: FSMContext):
    if message.forward_date or message.forward_from:
        await message.answer(
            "⚠️ Lokatsiyani boshqa joydan forward (uzatish) qilish taqiqlanadi!\n"
            "Iltimos, o'ziningizning <b>Joriy lokatsiyangizni</b> yuboring.",
            reply_markup=ReplyKeyboardRemove(),
            parse_mode="HTML",
        )
        return
    if not message.location.live_period:
        await message.answer(
            "⚠️ Iltimos, statik lokatsiya yubormang!\n"
            "Tugmani bosgach, <b>'Jonli lokatsiyani ulashish' (Share My Live Location)</b> opsiyasini tanlab yuboring.",
            reply_markup=ReplyKeyboardRemove(),
            parse_mode="HTML",
        )
        return

    
    user_loc = (message.location.latitude, message.location.longitude)
    data = await state.get_data()

    action = data.get("pending_action")
    location = None
    if action == "checkout" and data.get("open_attendance_id"):
        location = await placement.open_shift_location(data["open_attendance_id"])
    if location is None:
        location = await placement.current_location(message.from_user.id, data.get("location_id"))

    if location is None or not action:
        await message.answer(
            "⚠️ Avval /start orqali qaytadan boshlang.",
            reply_markup=ReplyKeyboardRemove(),
        )
        await reset_keep_branch(state)
        return

    branch_name = location.name
    dist = gps.distance_to_branch(user_loc, {"lat": location.lat, "lon": location.lon})

    if dist > MAX_DISTANCE and message.from_user.id != DEVELOPER_ID:
        await message.answer(
            f"❌ Siz {branch_name} hududida emassiz.\n\n"
            f"📏 Masofa: {int(dist)} metr.\n\n"
            "Iltimos, ishxona hududiga yaqinlashib qayta urinib ko'ring.",
            reply_markup=get_location_request_keyboard(),
        )
        return

    if action == "checkin":
        await finalize_check_in(message, state, int(dist), location)
    else:
        await finalize_check_out(message, state, int(dist), location)