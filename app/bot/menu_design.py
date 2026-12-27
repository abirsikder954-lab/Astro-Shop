"""Applies the saved design to the main menu."""
from __future__ import annotations

from typing import Any

import httpx
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup, Message

from app.bot.keyboards import MenuCallback, ResellerCallback
from app.services.menu_design import rich_text


def _action(data: str | None) -> str | None:
    parts = (data or "").split(":")
    if len(parts) > 1 and parts[0] in (MenuCallback.__prefix__, ResellerCallback.__prefix__):
        return parts[1]
    return None


def redesign(method: Any, design: dict) -> Any:
    markup = getattr(method, "reply_markup", None)
    buttons = design.get("buttons") or {}
    custom, hidden = design.get("custom") or [], set(design.get("hidden") or [])
    if not (buttons or custom or hidden) or not isinstance(markup, InlineKeyboardMarkup):
        return method
    flat = [b for row in markup.inline_keyboard for b in row]
    if not {"shop", "profile"} <= {_action(b.callback_data) for b in flat}:
        return method  # only the main menu is redesigned
    rows: dict[int, list] = {}
    for button in flat:
        if _action(button.callback_data) in hidden:
            continue
        conf = buttons.get(_action(button.callback_data), {})
        changes: dict[str, Any] = {}
        if conf.get("label"):
            changes["text"] = conf["label"]
        if conf.get("icon"):
            changes["icon_custom_emoji_id"] = conf["icon"]
            # the premium icon replaces the leading normal emoji
            head, _, rest = (conf.get("label") or button.text).partition(" ")
            if rest and not any(c.isascii() and c.isalnum() for c in head):
                changes["text"] = rest
        if conf.get("color"):
            changes["style"] = None if conf["color"] == "none" else conf["color"]
        rows.setdefault(conf.get("row") or 99, []).append(button.model_copy(update=changes))
    for extra in custom:
        fields: dict[str, Any] = {"text": extra["label"]}
        if extra["kind"] == "url":
            fields["url"] = extra["value"]
        else:
            fields["callback_data"] = f"cm:{extra['id']}"
        if extra.get("icon"):
            fields["icon_custom_emoji_id"] = extra["icon"]
        if extra.get("color") != "none":
            fields["style"] = extra.get("color")
        rows.setdefault(extra.get("row") or 99, []).append(InlineKeyboardButton(**fields))
    keyboard = [rows[number] for number in sorted(rows)]
    return method.model_copy(update={"reply_markup": InlineKeyboardMarkup(inline_keyboard=keyboard)})


async def send_in_bubble(bot: Any, method: Any) -> Any:
    """Bot API rich message with button rows. Returns None so the caller can send normally."""
    name = type(method).__name__
    markup = getattr(method, "reply_markup", None)
    text = getattr(method, "text", None)
    if name not in ("SendMessage", "EditMessageText") or not text or not isinstance(markup, InlineKeyboardMarkup):
        return None
    if not isinstance(method.chat_id, int) or method.chat_id <= 0:
        return None  # private chats only
    parse_mode = getattr(method, "parse_mode", None)
    if getattr(method, "entities", None) or parse_mode is None:
        return None
    if isinstance(parse_mode, str) and parse_mode.upper() != "HTML":
        return None
    blocks: list[dict] = [{"type": "paragraph", "text": rich_text(text)}]
    for row in markup.inline_keyboard:
        items = []
        for button in row:
            item: dict[str, Any] = {"text": button.text}
            icon = getattr(button, "icon_custom_emoji_id", None)
            if icon:
                item["text"] = [{"type": "custom_emoji", "custom_emoji_id": icon, "alternative_text": "⭐"},
                                " " + button.text]
            if getattr(button, "style", None):
                item["style"] = button.style
            for field in ("callback_data", "url", "web_app", "copy_text", "switch_inline_query",
                          "switch_inline_query_current_chat"):
                value = getattr(button, field, None)
                if value is not None:
                    item[field] = value.model_dump(exclude_none=True) if hasattr(value, "model_dump") else value
                    break
            else:
                return None  # a button type rich messages cannot show
            items.append(item)
        for start in range(0, len(items), 8):
            blocks.append({"type": "buttons", "buttons": items[start:start + 8]})
    payload: dict[str, Any] = {"chat_id": method.chat_id, "rich_message": {"blocks": blocks}}
    api = "sendRichMessage"
    if name == "SendMessage":
        for field in ("message_thread_id", "disable_notification", "protect_content", "reply_parameters"):
            value = getattr(method, field, None)
            if hasattr(value, "model_dump"):
                value = value.model_dump(exclude_none=True)
            if isinstance(value, (bool, int, dict)):
                payload[field] = value
    if name == "EditMessageText":
        api, payload["message_id"] = "editMessageText", method.message_id
    async with httpx.AsyncClient(timeout=15) as client:
        data = (await client.post(f"https://api.telegram.org/bot{bot.token}/{api}", json=payload)).json()
    if not data.get("ok"):
        raise ValueError(str(data.get("description")))
    try:
        return Message.model_validate(data["result"], context={"bot": bot})
    except Exception:
        return True  # already delivered: never send it a second time
