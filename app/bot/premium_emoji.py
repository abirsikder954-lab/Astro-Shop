"""Adds premium emoji to every message the bot sends; falls back to the original on rejection."""
from __future__ import annotations

import logging
from typing import Any

from aiogram.client.session.middlewares.base import BaseRequestMiddleware
from aiogram.exceptions import TelegramBadRequest, TelegramForbiddenError
from aiogram.types import InlineKeyboardMarkup

from app.bot.menu_design import redesign, send_in_bubble
from app.services.emojis import apply_html, button_style, replace_text, split_button

logger = logging.getLogger(__name__)


def rewrite(method: Any, pairs: list) -> Any:
    """Apply the admin's "old => new" text changes."""
    if not pairs:
        return method
    updates: dict[str, Any] = {}
    for field in ("text", "caption"):
        value = getattr(method, field, None)
        if isinstance(value, str) and not getattr(method, "entities", None):
            updates[field] = replace_text(value, pairs)
    markup = getattr(method, "reply_markup", None)
    if isinstance(markup, InlineKeyboardMarkup):
        updates["reply_markup"] = InlineKeyboardMarkup(inline_keyboard=[
            [b.model_copy(update={"text": replace_text(b.text, pairs).strip() or b.text}) for b in row]
            for row in markup.inline_keyboard])
    return method.model_copy(update=updates) if updates else method


def decorate(method: Any, mapping: dict[str, str]) -> Any:
    """Return a copy of a Bot API method with premium emoji, or the method itself."""
    updates: dict[str, Any] = {}
    parse_mode = getattr(method, "parse_mode", None)
    # A non-string value is aiogram's "use the bot default" marker (HTML here).
    is_html = parse_mode is not None and (not isinstance(parse_mode, str) or parse_mode.upper() == "HTML")
    for field, entities in (("text", "entities"), ("caption", "caption_entities")):
        value = getattr(method, field, None)
        # answerCallbackQuery has "text" but no parse_mode, so it is skipped.
        if is_html and isinstance(value, str) and not getattr(method, entities, None):
            changed = apply_html(value, mapping)
            if changed != value:
                updates[field] = changed
    markup = getattr(method, "reply_markup", None)
    if isinstance(markup, InlineKeyboardMarkup):
        rows, touched = [], False
        for row in markup.inline_keyboard:
            buttons = []
            for button in row:
                text, emoji_id = split_button(button.text, mapping)
                changes: dict[str, Any] = {}
                if emoji_id:
                    changes = {"text": text, "icon_custom_emoji_id": emoji_id}
                style = button_style(text)
                if style and not getattr(button, "style", None) and not (button.callback_data or "").startswith("cm:"):
                    changes["style"] = style
                if changes:
                    button = button.model_copy(update=changes)
                    touched = True
                buttons.append(button)
            rows.append(buttons)
        if touched:
            updates["reply_markup"] = InlineKeyboardMarkup(inline_keyboard=rows)
    return method.model_copy(update=updates) if updates else method


class PremiumEmojiMiddleware(BaseRequestMiddleware):
    def __init__(self, emojis: Any, menu: Any):
        self.emojis = emojis
        self.menu = menu

    async def __call__(self, make_request: Any, bot: Any, method: Any) -> Any:
        try:
            design = await self.menu.get()
            decorated = decorate(rewrite(redesign(method, design), design.get("replace", []) + [[v, ""] for e in design.get("removed", []) for v in (e + "\ufe0f", e)]), await self.emojis.mapping())
        except Exception as exc:  # emoji must never stop a message
            logger.warning("PREMIUM_EMOJI_SKIPPED error=%s", type(exc).__name__ if not isinstance(exc, ValueError) else exc)
            decorated, design = method, {}
        if design.get("bubble"):
            try:
                sent = await send_in_bubble(bot, decorated)
                if sent is not None:
                    return sent
            except Exception as exc:  # keep colours and emoji in the normal fallback
                logger.warning("BUBBLE_FAILED method=%s reason=%s", type(method).__name__,
                               exc if isinstance(exc, ValueError) else type(exc).__name__)
        if decorated is method:
            return await make_request(bot, method)
        try:
            return await make_request(bot, decorated)
        except TelegramForbiddenError:
            raise
        except TelegramBadRequest as exc:
            if "message is not modified" in str(exc):
                raise
            logger.warning("PREMIUM_EMOJI_REJECTED method=%s reason=%s", type(method).__name__, exc.message)
            return await make_request(bot, method)
