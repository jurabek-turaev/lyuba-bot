"""
One-time announcements to every employee after an update.

At startup (bot.py) the current announcement goes to each active employee who has not
got it yet. Who got it is kept in the database (announcements_sent), so a restart or a
second deploy sends nothing twice, and a network failure is tried again at the next start.

A new announcement: change KEY (a new key means "not sent to anybody yet") and TEXT.
"""
import asyncio
import logging

from aiogram import Bot
from aiogram.exceptions import TelegramAPIError, TelegramNetworkError, TelegramRetryAfter

import database as db
from services import bot_switch

logger = logging.getLogger(__name__)

KEY = "checkin-button-2026-12"
TEXT = (
    "📢 <b>Bot yangilandi: ishga kelish va ketish endi osonroq!</b>\n\n"
    "1️⃣ Pastdagi yashil <b>«✅ Keldim»</b> tugmasini bosing "
    "(ketayotganda qizil <b>«🚪 Ketdim»</b> tugmasini).\n"
    "2️⃣ Telefon joylashuvni so'rasa, <b>OK</b> ni bosing.\n"
    "3️⃣ Yuzingiz ko'rinadigan <b>dumaloq video</b> yuboring.\n\n"
    "Endi avval tugma, keyin video. Jonli lokatsiya kerak emas."
)
SEND_INTERVAL = 0.1  # seconds between two employees: far below Telegram's limits


async def send_pending(bot: Bot):
    """Sends the announcement to everybody who has not got it; one log line at the end."""
    from handlers.attendance import get_checkin_keyboard, get_checkout_keyboard  # handlers import services

    recipients = await db.get_announcement_recipients(KEY)
    if not recipients:
        return
    sent = failed = unreachable = 0
    for user_id in recipients:
        # The button of the moment comes with the text: the employee can press it at once
        keyboard = get_checkout_keyboard() if await db.get_open_attendance_id(user_id) else get_checkin_keyboard()
        try:
            await bot_switch.send_text(bot, user_id, TEXT, parse_mode="HTML", reply_markup=keyboard)
        except TelegramRetryAfter as error:
            await asyncio.sleep(error.retry_after)
            failed += 1  # tried again at the next start
            continue
        except TelegramNetworkError:
            failed += 1  # tried again at the next start
            continue
        except TelegramAPIError:
            unreachable += 1  # blocked the bot, deleted the account: not tried again
        else:
            sent += 1
        await db.mark_announcement_sent(KEY, user_id)
        await asyncio.sleep(SEND_INTERVAL)
    logger.info("E'lon '%s': %d ta xodimga yuborildi, %d tasiga yetib bormaydi, "
                "%d tasi keyingi ishga tushishda qayta yuboriladi", KEY, sent, unreachable, failed)


async def announce(bot: Bot):
    """The background task of bot.py: a failure here never stops the bot."""
    try:
        await send_pending(bot)
    except Exception:
        logger.exception("E'lonni yuborib bo'lmadi")
