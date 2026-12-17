"""
Shifts nobody finished: every night at CLOSE_AT (01:00) every record still open from
before that moment is closed by the system. Nothing else closes a shift.

The check-out time written is the employee's planned shift end (employees.shift_end;
DEFAULT_SHIFT_END when no schedule is set), so the hours are what the schedule says.
A shift end that falls after the night close (a night shift) is cut at CLOSE_AT.
"""
import asyncio
import logging
from datetime import datetime, time, timedelta

from aiogram import Bot

import database as db
from services import bot_switch, telegram_group, worktime

logger = logging.getLogger(__name__)

CHECK_INTERVAL_SECONDS = 60  # har daqiqada tekshiradi
CLOSE_AT = time(1, 0)  # tunda soat 01:00
DEFAULT_SHIFT_END = "18:00"  # ish grafigi kiritilmagan xodimlar uchun
FORMAT = "%Y-%m-%d %H:%M:%S"


async def auto_close_loop(bot: Bot):
    """bot.py da fon vazifasi (background task) sifatida ishga tushiriladi."""
    while True:
        try:
            await _check_and_close(bot)
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("[auto_close] tekshiruvda kutilmagan xatolik")

        await asyncio.sleep(CHECK_INTERVAL_SECONDS)


def last_close(now: datetime) -> datetime:
    """The latest night close that has already come: today 01:00, or yesterday's before it."""
    today = datetime.combine(now.date(), CLOSE_AT)
    return today if now >= today else today - timedelta(days=1)


def planned_end(check_in: datetime, shift_end: str | None, close: datetime) -> datetime:
    """The first planned shift end after the check-in, but not later than the night close."""
    end_time = datetime.strptime(shift_end or DEFAULT_SHIFT_END, "%H:%M")
    end = check_in.replace(hour=end_time.hour, minute=end_time.minute, second=0, microsecond=0)
    if end <= check_in:
        end += timedelta(days=1)
    return min(end, close)


async def _check_and_close(bot: Bot, now: datetime | None = None):
    close = last_close(now or datetime.now())
    for record in await db.get_all_open_attendance():
        (attendance_id, user_id, full_name, branch, _work_date,
         check_in_time_str, _requested, group_id, department, position, shift_end) = record

        check_in = datetime.strptime(check_in_time_str, FORMAT)
        if check_in >= close:
            continue  # checked in after the last night close: it waits for the next one

        check_out_time_str = planned_end(check_in, shift_end, close).strftime(FORMAT)
        await db.auto_close_attendance(attendance_id, check_out_time_str)

        hours = worktime.calculate_hours(check_in_time_str, check_out_time_str)
        await db.save_work_hours(attendance_id, hours)

        # The record is already closed: a failed group message must not stop the
        # employee notification or the remaining records of this check
        try:
            await telegram_group.send_auto_close(bot, group_id, full_name, branch, check_out_time_str, hours,
                                                 department, position)
        except Exception as error:
            telegram_group.log_send_error("[auto_close] Guruhga xabar", branch, error)

        try:
            # handlers import services, not the other way round
            from handlers.attendance import CHECKIN_TEXT, get_checkin_keyboard
            # the green button replaces the red one: pressed in the morning it is an arrival
            await bot_switch.send_text(
                bot,
                user_id,
                text=(
                    "⚠️ Siz 'Ketdim' qilmagansiz.\n"
                    f"Ish kuningiz grafik bo'yicha yakunlandi ({check_out_time_str}).\n\n"
                    f"Keyingi kelishingizda yashil «{CHECKIN_TEXT}» tugmasini bosing."
                ),
                reply_markup=get_checkin_keyboard(),
            )
        except Exception as error:
            # Foydalanuvchi botni bloklagan yoki xabar yubora olmasligi mumkin — davom etamiz
            logger.warning("[auto_close] %s (user_id=%s) ga xabar yuborib bo'lmadi: %s", full_name, user_id, error)
