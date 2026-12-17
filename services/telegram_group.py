import logging

from aiogram import Bot
from aiogram.exceptions import TelegramAPIError
from aiogram.types import ReplyParameters

from services.tg_retry import with_retry

logger = logging.getLogger(__name__)

# Guruhga yuborishda Telegram API ba'zan tarmoq muammosi sababli uzoq osilib
# qoladi. Aniq (qisqa) timeout berib, uzun osilishlarning oldini olamiz —
# timeout bo'lsa with_retry qayta urinadi.
_REQUEST_TIMEOUT = 15

# Every function takes the group of the location (locations.group_id).
# A location without a group (None) is skipped with a warning instead of failing.


def log_send_error(what: str, branch: str, error: Exception):
    """
    Called from an except block when a message to the group failed. An answer of Telegram
    (chat not found, the bot removed from the group, the network) is one line; anything
    else is a bug and keeps its traceback.
    """
    if isinstance(error, TelegramAPIError):
        logger.warning("%s yuborilmadi (branch=%s): %s", what, branch, error.message)
    else:
        logger.exception("%s yuborilmadi (branch=%s)", what, branch)


async def send_video(bot: Bot, group_id: int | None, branch: str, video_id: str) -> int | None:
    """
    Dumaloq video kelgan zahoti, shu filialga tegishli guruhga yuboriladi.
    Returns the id of the video in the group: the "Keldi"/"Ketdi" card replies to it.
    """
    if group_id is None:
        logger.warning("Filialga guruh biriktirilmagan, video yuborilmadi (branch=%s)", branch)
        return None
    sent = await with_retry(
        lambda: bot.send_video_note(
            chat_id=group_id, video_note=video_id, request_timeout=_REQUEST_TIMEOUT
        ),
        what="Guruhga video",
    )
    return sent.message_id


async def _send_text(bot: Bot, group_id: int | None, branch: str, text: str, what: str,
                     reply_to: int | None = None):
    if group_id is None:
        logger.warning("Filialga guruh biriktirilmagan, xabar yuborilmadi (%s, branch=%s)", what, branch)
        return
    # The card under its video; sent alone if the video was deleted or did not reach the group
    reply = ReplyParameters(message_id=reply_to, allow_sending_without_reply=True) if reply_to else None
    await with_retry(
        lambda: bot.send_message(
            chat_id=group_id, text=text, reply_parameters=reply, request_timeout=_REQUEST_TIMEOUT
        ),
        what=what,
    )


def _who(name: str, department: str | None, branch: str, position: str | None = None) -> str:
    """
    Employee, department, position and location lines. Several departments can share
    one location (Ishlab chiqarish and Rahbariyat both work at Zavod), so the
    location alone does not tell who the employee is. An employee without a
    position gets no position line.
    """
    lines = f"👤 Xodim: {name}\n"
    if department and department != branch:
        lines += f"👥 Bo'lim: {department}\n"
    if position:
        lines += f"💼 Lavozim: {position}\n"
    return lines + f"🏢 Filial: {branch}\n"


async def send_check_in(bot: Bot, group_id: int | None, name: str, branch: str, distance: int, time_str: str,
                        department: str | None = None, position: str | None = None,
                        reply_to: int | None = None):
    text = (
        _who(name, department, branch, position) +
        f"📍 Holat: Keldi\n"
        f"📏 Masofa: {distance} metr\n"
        f"🕒 Vaqt: {time_str}"
    )
    await _send_text(bot, group_id, branch, text, "Guruhga 'Keldi'", reply_to)


async def send_check_out(bot: Bot, group_id: int | None, name: str, branch: str, distance: int,
                         time_str: str, hours: float, department: str | None = None,
                         position: str | None = None, reply_to: int | None = None):
    text = (
        _who(name, department, branch, position) +
        f"📍 Holat: Ketdi\n"
        f"📏 Masofa: {distance} metr\n"
        f"🕒 Vaqt: {time_str}\n"
        f"⏱ Ishlagan vaqti: {hours:g} soat"
    )
    await _send_text(bot, group_id, branch, text, "Guruhga 'Ketdi'", reply_to)


async def send_auto_close(bot: Bot, group_id: int | None, name: str, branch: str, time_str: str, hours: float,
                          department: str | None = None, position: str | None = None):
    text = (
        f"⚠️ Avtomatik yopildi\n"
        + _who(name, department, branch, position) +
        f"📍 Holat: Ketdim bosilmadi — tunda tizim tomonidan ish grafigi bo'yicha yopildi\n"
        f"🕒 Ketgan vaqt (grafik): {time_str}\n"
        f"⏱ Hisoblangan vaqt: {hours:g} soat"
    )
    await _send_text(bot, group_id, branch, text, "Guruhga 'Avtomatik yopildi'")