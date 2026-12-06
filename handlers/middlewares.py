import logging
from typing import Any, Awaitable, Callable, Dict

from aiogram import BaseMiddleware
from aiogram.exceptions import TelegramAPIError
from aiogram.types import TelegramObject, Update

import database as db
from config import OWNER_ID
from services import bot_switch

logger = logging.getLogger(__name__)


class AccessMiddleware(BaseMiddleware):
    """
    Puts the access level of the sender into the handler data as data["access"]:

    - "owner":      OWNER_ID, never restricted
    - "approved":   active employee who completed registration
    - "unapproved": everybody else (strangers, pending applicants, removed employees)

    Nothing is dropped here. The application router reacts to "unapproved" users and
    swallows everything it does not handle, so the employee handlers never see them.
    """

    async def __call__(
        self,
        handler: Callable[[TelegramObject, Dict[str, Any]], Awaitable[Any]],
        event: TelegramObject,
        data: Dict[str, Any],
    ) -> Any:
        user = data.get("event_from_user")
        chat = data.get("event_chat")

        # Private chats only: groups are not touched
        if user is not None and (chat is None or chat.type == "private"):
            if user.id == OWNER_ID:
                data["access"] = "owner"
            elif await db.is_employee_approved(user.id):
                data["access"] = "approved"
            else:
                data["access"] = "unapproved"

        return await handler(event, data)


class OldBotMiddleware(BaseMiddleware):
    """
    Registered on the Dispatcher's update observer (bot.py), so it sees every update first.

    - Updates of the OLD bot never reach the handlers: a private message or a button
    gets a link to the new bot, everything else (groups) is ignored.
    - Updates of the NEW bot pass through; private senders are remembered as moved.
    """

    async def __call__(
        self,
        handler: Callable[[TelegramObject, Dict[str, Any]], Awaitable[Any]],
        event: Update,
        data: Dict[str, Any],
    ) -> Any:
        bot = data["bot"]
        user = data.get("event_from_user")
        chat = data.get("event_chat")
        private = user is not None and chat is not None and chat.type == "private"

        old_bot = bot_switch.old_bot
        if old_bot is None or bot.id != old_bot.id:
            if private:
                await bot_switch.remember(user.id)
            return await handler(event, data)
        try:
            if event.callback_query:
                await bot.answer_callback_query(
                    event.callback_query.id, "Bot yangilandi - yangi botga o'ting.", show_alert=True
                )
            if private:
                await bot.send_message(
                    chat.id,
                    bot_switch.MOVE_TEXT,
                    parse_mode='HTML',
                    reply_markup=bot_switch.move_keyboard()
                )
        except TelegramAPIError as error:
            logger.warning("[bot_switch] old bot could not answer (user_id=%s): %s", user.id if user else None, error)
        return None