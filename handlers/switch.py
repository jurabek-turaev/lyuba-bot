"""
/move - the admin follows the move to the new bot (services/bot_switch.py).

Shows who has already used the new bot and let the OLD bot send everybody
else a message witha button to the new one. Works while OLD_BOT_TOKEN is set.
"""
import asyncio
from html import escape

from aiogram import F, Router, types
from aiogram.exceptions import TelegramAPIError
from aiogram.filters import Command
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

import database as db
from config import OWNER_ID
from services import bot_switch

router = Router()
router.message.filter(F.chat.type == "private", F.from_user.id == OWNER_ID)
router.callback_query.filter(F.from_user.id == OWNER_ID)

SEND_DELAY = 0.05
MAX_NAMES = 50
_sending = False


async def _status() -> tuple[str, list]:
    audience = await db.get_switch_audience()
    waiting = [row for row in audience if not bot_switch.has_moved(row[0])]

    lines = ["🔄 <b>Yangi botga o'tish</b>", "", f"✅ O'tdi: {len(audience) - len(waiting)} / {len(audience)}"]

    if waiting:
        lines += ["", f"⏳ Hali o'tmaganlar ({len(waiting)}):"]
        for user_id, name, kind in waiting[:MAX_NAMES]:
            lines.append(f"• {escape(name or str(user_id))}" + (" (kadr)" if kind == "kadr" else ""))
        if len(waiting) > MAX_NAMES:
            lines.append(f"… va yana {len(waiting) - MAX_NAMES} kishi")
    else:
        lines += ["", "🎉 Hamma o'tdi! Endi .env dan OLD_BOT_TOKEN ni o'chirib, botni qayta ishga tushuring."]
    return "\n".join(lines), waiting


def _keyboard(waiting: list) -> InlineKeyboardMarkup:
    rows = []
    if waiting:
        rows.append([InlineKeyboardButton(text=f"📢 O'tmaganlarga xabar ({len(waiting)})", callback_data="mv:send")])
    rows.append([InlineKeyboardButton(text="🔄 Yangilash", callback_data="mv:refresh")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


@router.message(Command("move"))
async def show_status(message: types.Message):
    if bot_switch.old_bot is None:
        await message.answer("Eski bot ulanmagan (.env da OLD_BOT_TOKEN yo'q).")
        return
    text, waiting = await _status()
    await message.answer(text, parse_mode="HTML", reply_markup=_keyboard(waiting))


@router.callback_query(F.data == "mv:refresh")
async def refresh(callback: types.CallbackQuery):
    text, waiting = await _status()
    try:
        await callback.message.edit_text(text, parse_mode="HTML", reply_markup=_keyboard(waiting))
    except TelegramAPIError:
        pass
    await callback.answer("Yangilandi")


@router.callback_query(F.data == "mv:send")
async def send_to_waiting(callback: types.CallbackQuery):
    global _sending
    if bot_switch.old_bot is None or _sending:
        await callback.answer()
        return

    _sending = True
    try:
        _, waiting = await _status()
        await callback.answer(f"Yuborilmoqda: {len(waiting)} ta…")
        sent = failed = 0
        for user_id, _name, _kind in waiting:
            try:
                await bot_switch.old_bot.send_message(
                    user_id,
                    bot_switch.MOVE_TEXT,
                    parse_mode="HTML",
                    reply_markup=bot_switch.move_keyboard()
                )
                sent += 1
            except TelegramAPIError:
                failed += 1
            await asyncio.sleep(SEND_DELAY)
    finally:
        _sending = False

    text, waiting = await _status()
    report = f"\n\n📢 Yuborildi: {sent}" + (f", yetib bormadi: {failed}" if failed else "")
    await callback.message.edit_text(text + report, parse_mode="HTML", reply_markup=_keyboard(waiting))
