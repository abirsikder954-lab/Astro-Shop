from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import time
from typing import Any

from aiogram.exceptions import TelegramAPIError, TelegramBadRequest
from aiogram.types import CallbackQuery, Message

logger = logging.getLogger(__name__)
_RENDER_CACHE_TTL_SECONDS = 5.0
_RENDER_CACHE_MAX_ITEMS = 2048
_render_cache: dict[tuple[int, int], tuple[float, str]] = {}


def _is_not_modified(exc: BaseException) -> bool:
    return "message is not modified" in str(exc).casefold()


def _same_markup(current: Any, requested: Any) -> bool:
    if current is requested:
        return True
    if current is None or requested is None:
        return current is requested
    try:
        return current.model_dump(exclude_none=True) == requested.model_dump(exclude_none=True)
    except (AttributeError, TypeError, ValueError):
        return current == requested


def _message_key(message: Message) -> tuple[int, int] | None:
    chat = getattr(message, "chat", None)
    chat_id = getattr(chat, "id", None)
    message_id = getattr(message, "message_id", None)
    if chat_id is None or message_id is None:
        return None
    return int(chat_id), int(message_id)


def _render_fingerprint(text: str, reply_markup: Any, parse_mode: str | None) -> str:
    try:
        markup = reply_markup.model_dump(exclude_none=True) if reply_markup is not None else None
    except (AttributeError, TypeError, ValueError):
        markup = repr(reply_markup)
    payload = json.dumps(
        {"text": text, "markup": markup, "parse_mode": parse_mode},
        ensure_ascii=False,
        sort_keys=True,
        default=str,
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _recent_render_matches(key: tuple[int, int] | None, fingerprint: str) -> bool:
    if key is None:
        return False
    cached = _render_cache.get(key)
    if cached is None:
        return False
    created_at, cached_fingerprint = cached
    if time.monotonic() - created_at > _RENDER_CACHE_TTL_SECONDS:
        _render_cache.pop(key, None)
        return False
    return cached_fingerprint == fingerprint


def _remember_render(key: tuple[int, int] | None, fingerprint: str) -> None:
    if key is None:
        return
    if len(_render_cache) >= _RENDER_CACHE_MAX_ITEMS:
        oldest = min(_render_cache, key=lambda item: _render_cache[item][0])
        _render_cache.pop(oldest, None)
    _render_cache[key] = (time.monotonic(), fingerprint)


async def safe_edit_or_answer(message: Message, text: str, *, reply_markup: Any = None, parse_mode: str | None = None) -> None:
    current_text = getattr(message, "text", None)
    try:
        current_html = getattr(message, "html_text", None)
    except (AttributeError, TypeError, ValueError):
        current_html = None
    if (current_text == text or current_html == text) and _same_markup(
        getattr(message, "reply_markup", None), reply_markup
    ):
        return
    message_key = _message_key(message)
    fingerprint = _render_fingerprint(text, reply_markup, parse_mode)
    if _recent_render_matches(message_key, fingerprint):
        return
    kwargs: dict[str, Any] = {"reply_markup": reply_markup}
    if parse_mode is not None:
        kwargs["parse_mode"] = parse_mode
    try:
        await message.edit_text(text, **kwargs)
        _remember_render(message_key, fingerprint)
    except TelegramBadRequest as exc:
        if _is_not_modified(exc):
            _remember_render(message_key, fingerprint)
            return
        fallback_kwargs = {"reply_markup": reply_markup}
        if parse_mode is not None:
            fallback_kwargs["parse_mode"] = parse_mode
        try:
            await message.answer(text, **fallback_kwargs)
        except TelegramAPIError:
            logger.exception("TELEGRAM_SAFE_EDIT_FALLBACK_FAILED")
    except TelegramAPIError:
        fallback_kwargs = {"reply_markup": reply_markup}
        if parse_mode is not None:
            fallback_kwargs["parse_mode"] = parse_mode
        try:
            await message.answer(text, **fallback_kwargs)
        except TelegramAPIError:
            logger.exception("TELEGRAM_SAFE_EDIT_FAILED")


async def fast_callback_edit(
    callback: CallbackQuery,
    text: str,
    *,
    reply_markup: Any = None,
    parse_mode: str | None = "HTML",
    answer_text: str | None = None,
    show_alert: bool = False,
) -> None:
    answer_task = asyncio.create_task(callback.answer(answer_text, show_alert=show_alert))
    if callback.message is None:
        await asyncio.gather(answer_task, return_exceptions=True)
        return
    edit_task = asyncio.create_task(
        safe_edit_or_answer(callback.message, text, reply_markup=reply_markup, parse_mode=parse_mode)
    )
    results = await asyncio.gather(answer_task, edit_task, return_exceptions=True)
    for result in results:
        if isinstance(result, Exception):
            logger.debug("FAST_CALLBACK_EDIT_IGNORED error=%r", result)
