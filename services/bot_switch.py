"""
Moving from the old bot (random username) to the new one.

While OLD_BOT_TOKEN is set, both bots run in this one process (bot.py):
    - the NEW bot does everything;
    - the OLD bot only sends people to the new one (handlers/middlewares.py, OldBotMiddleware).

A user who has not pressed Start in the new bot cannot receive its messages
(Telegram forbids a bot to write first). Messages the bot sends on its own
(auto-close, interview reminders, decisions on applications) therefore go through
send_text / send_location: when the new bot cannot reach the user, the old bot 
delivers the message, with a button to the new bot.

When everybody has moved: delete OLD_BOT_TOKEN from .env and restart.
"""
import logging

from aiogram import Bot
from aiogram.exceptions import TelegramAPIError, TelegramBadRequest, TelegramForbiddenError
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

import database as db

logger = logging.getLogger(__name__)

old_bot: Bot | None = None
new_bot_link = ""

MOVE_TEXT = (
    "🔄 <b>Botimiz yangilandi!</b>\n\n"
    "Endi barcha ishlar yangi botda bajariladi: davomat, arizalar va xabarlar.\n\n"
    "Pastdagi tugmani bosing va yangi botda <b>Start</b> ni bosing. "
    "Ma'lumotlaringiz saqlangan — qayta ro'yxatdan o'tish shart emas."
)
FROM_OLD_BOT_NOTE = "\n\n⚠ Bu xabar eski botdan keldi. Javob berish uchun yangi botga o'ting."

_moved: set[int] = set()


def move_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text="👉 Yangi botni ochish", url=new_bot_link)
    ]])


async def load_moved() -> None:
    _moved.update(await db.get_moved_user_ids())

async def remember(user_id: int) -> None:
    if user_id in _moved:
        return
    _moved.add(user_id)
    await db.mark_user_moved(user_id)

def has_moved(user_id: int) -> bool:
    return user_id in _moved


def _not_started(error: TelegramAPIError) -> bool:
    """
    The new bot cannot write to this user because the user never pressed Start in it.
    Telegram answers 403 (Forbidden) or, for a user the bot has never seen, 400 'chat not found'.
    """
    if isinstance(error, TelegramForbiddenError):
        return True
    return isinstance(error, TelegramBadRequest) and "chat not found" in str(error).lower()


def _foreign_file(error: TelegramAPIError) -> bool:
    """A file_id that belongs to another bot (a file uploaded to the old bot)."""
    text = str(error).lower()
    return isinstance(error, TelegramBadRequest) and ("file identifier" in text or "file_id" in text)


async def send_text(bot: Bot, user_id: int, text: str, **kwargs):
    """bot.send_message to a user; the old bot delivers it while the user has not moved."""
    try:
        return await bot.send_message(user_id, text, **kwargs)
    except TelegramAPIError as error:
        if old_bot is None or not _not_started(error):
            raise
        logger.info("[bot_switch] new bot cannot reach user_id=%s (%s), using the old bot", user_id, error)
    kwargs.pop("reply_markup", None)  # buttons of the new bot do not work in the old one
    return await old_bot.send_message(
        user_id,
        text + FROM_OLD_BOT_NOTE,
        reply_markup=move_keyboard(),
        **kwargs
    )


async def send_location(bot: Bot, user_id: int, lat: float, lon: float):
    """bot.send_location to a user, with the same fallback to the old bot."""
    try:
        return await bot.send_location(user_id, lat, lon)
    except TelegramAPIError as error:
        if old_bot is None or not _not_started(error):
            raise
    return await old_bot.send_location(user_id, lat, lon)


async def download(bot: Bot, file_id: str) -> bytes:
    """
    The content of a file the users sent to the bot. A file sent to the OLD bot has a
    file_id only the old bot knows (resumes, photos from before the move): it is
    downloaded through the old bot.
    """
    try:
        buffer = await bot.download(file_id)
    except TelegramAPIError as error:
        if old_bot is None or not _foreign_file(error):
            raise
        logger.info("[bot_switch] file from the old bot, downloading it there (%s)", error)
        buffer = await old_bot.download(file_id)
    return buffer.read()
