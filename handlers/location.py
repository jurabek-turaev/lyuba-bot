"""
Keldim / Ketdim: the green or red button sends the phone's current location, the bot
checks the distance to the work place, then asks for the round video (the face).
The shift is recorded when the video comes.
"""
import asyncio
import logging
import time
from collections import defaultdict
from datetime import datetime, timedelta

from aiogram import F, Router, types
from aiogram.filters import StateFilter
from aiogram.fsm.context import FSMContext
from aiogram.types import ContentType, ReplyKeyboardRemove

import database as db
from config import DEVELOPER_ID, MAX_DISTANCE
from services import gps, placement, telegram_group

from .attendance import (
    finalize_check_in,
    finalize_check_out,
    get_checkin_keyboard,
    get_checkout_keyboard,
    show_attendance_choice,
)
from .states import AttendanceState, reset_keep_branch

logger = logging.getLogger(__name__)

router = Router()
router.message.filter(F.chat.type == "private")

MIN_NAME_LEN = 3
MAX_NAME_LEN = 100

# The video must come soon after the location: a location accepted at the shop
# does not make a video recorded at home an arrival
VIDEO_WITHIN = timedelta(minutes=10)
# A video this soon after "Keldim" is a late copy of the arrival video (slow internet)
LATE_COPY_WITHIN = timedelta(hours=3)
# Seconds the employee waits for the video to reach the group before the "Keldi" card
GROUP_VIDEO_WAIT = 10
# The phone sends the location of the green/red button as a reply to the bot's message that
# carries the keyboard (seen on a real phone 2026-12-17). A copy ("Hide sender name"
# forward) or a point from the map is not such a reply. False turns the check off if some
# phone turns out to send the button's location without the reply.
# Not closed by it (tested 2026-12-17, the messages are the same): a point picked on the
# map in the 📎 menu, sent by hand as a reply to a bot message.
REQUIRE_BUTTON_REPLY = True


def _from_button(message: types.Message) -> bool:
    reply = message.reply_to_message
    return reply is not None and reply.from_user is not None and reply.from_user.id == message.bot.id

# Har bir foydalanuvchi uchun alohida qulf (lock). Xodim internet sekinligi
# sababli 2-3 ta videoni ketma-ket yuborsa, ular Telegram tomonda navbatga
# yig'ilib, tarmoq tiklangach BIRDANIGA botga yetib keladi. Qulf har bir
# xodim uchun oqimni ketma-ket (bittalab) bajarilishini kafolatlaydi.
_user_video_locks: dict[int, asyncio.Lock] = defaultdict(asyncio.Lock)


async def _work_place(user_id: int, action: str, data: dict) -> tuple[placement.Location | None, int | None]:
    """(where the shift is recorded, the open shift for "checkout")."""
    if action == "checkout":
        # An open shift is finished where it started (even if that location was
        # deactivated or unlinked since the check-in)
        open_id = await db.get_open_attendance_id(user_id)
        if open_id is None:
            return None, None
        location = await placement.open_shift_location(open_id)
        if location is None:
            location = await placement.current_location(user_id, data.get("location_id"))
        return location, open_id
    # FSM data lives in memory: after a bot restart the location comes from the database
    return await placement.current_location(user_id, data.get("location_id")), None


# ===========================
# Lokatsiya — yashil/qizil tugma bosilganda keladi
# ===========================
@router.message(
    StateFilter(None, AttendanceState.waiting_for_video),
    F.content_type == ContentType.LOCATION,
)
async def handle_location(message: types.Message, state: FSMContext):
    user_id = message.from_user.id
    # Since Bot API 7.0 Telegram marks a forward with forward_origin only (forward_date and
    # forward_from are no longer sent); a forward with the sender hidden has it too
    if message.forward_origin is not None:
        logger.info("Lokatsiya rad etildi (forward): user_id=%s", user_id)
        await message.answer(
            "⚠️ Lokatsiyani boshqa joydan forward (uzatish) qilish taqiqlanadi!\n"
            "Iltimos, pastdagi tugmani bosing.",
        )
        return
    if REQUIRE_BUTTON_REPLY and not _from_button(message):
        logger.info("Lokatsiya rad etildi (tugmadan emas): user_id=%s", user_id)
        await show_attendance_choice(
            message, state, user_id,
            "⚠️ Bu lokatsiya qabul qilinmadi: uni pastdagi tugma orqali yuboring.\n\n",
        )
        return

    # The database says which button it is, so it works after a restart too
    if await db.get_open_attendance_id(user_id):
        action = "checkout"
    elif await db.has_closed_attendance_today(user_id, db.today_str()):
        await show_attendance_choice(message, state, user_id)
        return
    else:
        action = "checkin"

    data = await state.get_data()
    location, open_id = await _work_place(user_id, action, data)
    if location is None:
        await message.answer(
            "⚠️ Avval /start orqali qaytadan boshlang.",
            reply_markup=ReplyKeyboardRemove(),
        )
        await reset_keep_branch(state)
        return

    user_loc = (message.location.latitude, message.location.longitude)
    dist = gps.distance_to_branch(user_loc, {"lat": location.lat, "lon": location.lon})

    if dist > MAX_DISTANCE and user_id != DEVELOPER_ID:
        logger.info("Lokatsiya rad etildi (uzoq, %d m, %s): user_id=%s", dist, location.name, user_id)
        await message.answer(
            f"❌ Siz {location.name} hududida emassiz.\n\n"
            f"📏 Masofa: {int(dist)} metr.\n\n"
            "Iltimos, ishxona hududiga yaqinlashib tugmani qayta bosing.",
            reply_markup=get_checkin_keyboard() if action == "checkin" else get_checkout_keyboard(),
        )
        return

    logger.info("Lokatsiya qabul qilindi (%s, %s, %d m): user_id=%s",
                "Keldim" if action == "checkin" else "Ketdim", location.name, dist, user_id)
    if open_id is not None:
        await db.mark_checkout_requested(open_id)  # for information: the leaving was started
    await state.update_data(
        pending_action=action,
        pending_distance=int(dist),
        pending_at=time.time(),
        location_id=location.id if action == "checkin" else data.get("location_id"),
        open_attendance_id=open_id,
    )
    await state.set_state(AttendanceState.waiting_for_video)
    await message.answer(
        f"📍 Joylashuv tasdiqlandi: {location.name}.\n\n"
        "🎥 Endi esa <b>dumaloq video</b> yuboring.",
        reply_markup=ReplyKeyboardRemove(),
        parse_mode="HTML",
    )


# ===========================
# Video — joylashuv tasdiqlangandan KEYIN keladi
# ===========================
@router.message(F.content_type == ContentType.VIDEO_NOTE)
async def handle_video(message: types.Message, state: FSMContext):
    user_id = message.from_user.id
    lock = _user_video_locks[user_id]

    # Agar oldingi video hali ishlanayotgan bo'lsa (masalan xodim internet
    # sekinligi sababli 2-3 tasini birdan yuborgan), yangisini rad etamiz.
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
    user_id = message.from_user.id
    data = await state.get_data()

    if await state.get_state() != AttendanceState.waiting_for_video.state or not data.get("pending_action"):
        await _video_without_location(message, state)
        return

    if time.time() - data.get("pending_at", 0) > VIDEO_WITHIN.total_seconds():
        await state.update_data(pending_action=None)
        await state.set_state(None)
        await show_attendance_choice(
            message, state, user_id, "⌛ Joylashuv tasdiqlanganiga ko'p vaqt o'tdi.\n\n",
        )
        return

    action = data["pending_action"]
    location, open_id = await _work_place(user_id, action, data)
    if location is None or (action == "checkout" and open_id is None):
        # The shift was closed (auto-close) or the work place removed since the location
        closed = action == "checkout" and open_id is None
        await message.answer(
            "⚠️ Bu smena allaqachon yopilgan (tizim tomonidan avtomatik yopilgan bo'lishi mumkin)."
            if closed else "⚠️ Avval /start orqali qaytadan boshlang.",
            reply_markup=get_checkin_keyboard() if closed else ReplyKeyboardRemove(),
        )
        await reset_keep_branch(state)
        return

    # The video reaches the group before the "Keldi"/"Ketdi" card; a slow Telegram
    # does not hold the employee longer than GROUP_VIDEO_WAIT (the task goes on)
    sending = asyncio.create_task(_send_video_to_group(message.bot, location, message.video_note.file_id))
    await asyncio.wait({sending}, timeout=GROUP_VIDEO_WAIT)
    # The card replies to the video when it is already in the group
    await state.update_data(group_video_id=sending.result() if sending.done() else None)

    name = await db.get_employee_name(user_id)
    if name is None:
        await message.answer(
            "Siz yangi xodimsiz.\n"
            "Iltimos Ism va Familiyangizni yuboring."
        )
        await state.set_state(AttendanceState.waiting_for_name)
        return

    await db.update_username(user_id, message.from_user.username)
    await state.update_data(name=name)
    await _finish(message, state)


async def _video_without_location(message: types.Message, state: FSMContext):
    """A video before the button: a late copy of the arrival video, or the button was not pressed."""
    open_record = await db.get_open_attendance(message.from_user.id)
    if open_record is not None:
        checked_in = datetime.strptime(open_record[1], "%Y-%m-%d %H:%M:%S")
        if datetime.now() - checked_in < LATE_COPY_WITHIN:
            # Slow internet: the employee sent the video twice; the group gets no second video
            await show_attendance_choice(
                message, state, message.from_user.id,
                f"✅ Siz {checked_in:%H:%M} da kelganingiz qayd etilgan.\n\n",
            )
            return
    await show_attendance_choice(message, state, message.from_user.id, "⚠️ Avval pastdagi tugmani bosing.\n\n")


async def _finish(message: types.Message, state: FSMContext):
    """The location and the video are both in: the shift is recorded."""
    data = await state.get_data()
    action = data["pending_action"]
    location, open_id = await _work_place(message.from_user.id, action, data)
    if location is None:
        await message.answer("⚠️ Avval /start orqali qaytadan boshlang.", reply_markup=ReplyKeyboardRemove())
        await reset_keep_branch(state)
        return
    await state.update_data(open_attendance_id=open_id)
    if action == "checkin":
        await finalize_check_in(message, state, data["pending_distance"], location)
    else:
        await finalize_check_out(message, state, data["pending_distance"], location)


async def _send_video_to_group(bot, location: placement.Location, video_id: str) -> int | None:
    """The id of the video in the group, None when it was not sent."""
    try:
        return await telegram_group.send_video(bot, location.group_id, location.name, video_id)
    except Exception as error:
        telegram_group.log_send_error("Guruhga video", location.name, error)
        return None


# ===========================
# Ism (faqat yangi xodim uchun) — video kelgach so'raladi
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
    if (await state.get_data()).get("pending_action"):
        await _finish(message, state)
    else:
        await show_attendance_choice(message, state, message.from_user.id)
