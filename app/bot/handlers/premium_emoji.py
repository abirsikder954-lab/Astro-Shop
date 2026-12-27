"""Admin tools for premium emoji: forward a message, /emoji, or /pack."""
from __future__ import annotations

import html
import logging

from aiogram import F, Router
from aiogram.filters import Command, StateFilter
from aiogram.types import CallbackQuery, Message

from app.bot.keyboards import back_to_menu_keyboard
from app.services.container import ServiceContainer
from app.services.emojis import clean_emoji

router = Router(name="premium_emoji")
logger = logging.getLogger(__name__)


def _is_admin(message: Message, services: ServiceContainer) -> bool:
    return bool(message.from_user) and message.from_user.id in services.settings.admin_ids


def _custom(message: Message) -> tuple[str, list]:
    text = message.text or message.caption or ""
    entities = message.entities or message.caption_entities or []
    return text, [e for e in entities if e.type == "custom_emoji"]


async def _save_all(services: ServiceContainer, pairs: list[tuple[str, str]]) -> str:
    saved = {}
    for normal, emoji_id in pairs:
        try:
            await services.emojis.save(normal, emoji_id)
        except ValueError:
            continue
        saved[normal] = emoji_id
    if not saved:
        return "Nothing was saved."
    return f"Saved {len(saved)}: " + " ".join(f"<code>{emoji}</code>" for emoji in saved)


@router.message(Command("emoji"))
async def save_premium_emoji(message: Message, services: ServiceContainer) -> None:
    if not _is_admin(message, services):
        return
    text, found = _custom(message)
    if not found:
        await message.answer("Send <code>/emoji</code> and then premium emoji in the same message.")
        return
    pairs = [(e.extract_from(text), e.custom_emoji_id) for e in found]
    if len(found) == 1:
        # "/emoji X <premium>" shows the premium emoji wherever the bot uses X.
        before = text.encode("utf-16-le")[: found[0].offset * 2].decode("utf-16-le")
        target = before.partition(" ")[2].strip()
        if target:
            pairs = [(target, found[0].custom_emoji_id)]
    await message.answer(await _save_all(services, pairs))


@router.message(Command("pack"))
async def save_emoji_pack(message: Message, services: ServiceContainer) -> None:
    """Fill every emoji that has no premium version yet from one emoji pack."""
    if not _is_admin(message, services):
        return
    _, found = _custom(message)
    if not found:
        await message.answer("Send <code>/pack</code> and one premium emoji from the pack you like.")
        return
    try:
        stickers = await message.bot.get_custom_emoji_stickers(custom_emoji_ids=[found[0].custom_emoji_id])
        pack = await message.bot.get_sticker_set(stickers[0].set_name)
    except Exception as exc:
        logger.warning("PREMIUM_PACK_FAILED error=%s", type(exc).__name__)
        await message.answer("Could not read that pack.")
        return
    existing = {item["emoji"] for item in await services.emojis.all()}
    new: dict[str, str] = {}
    for sticker in pack.stickers:
        try:
            key = clean_emoji(sticker.emoji or "")
        except ValueError:
            continue
        if key not in existing and sticker.custom_emoji_id:
            new.setdefault(key, sticker.custom_emoji_id)
    await message.answer(await _save_all(services, list(new.items())))


@router.message(StateFilter(None), F.forward_origin)
async def copy_from_forwarded(message: Message, services: ServiceContainer) -> None:
    text, found = _custom(message)
    if not _is_admin(message, services) or not found:
        return
    await message.answer(await _save_all(services, [(e.extract_from(text), e.custom_emoji_id) for e in found]))


@router.callback_query(F.data.startswith("cm:"))
async def custom_menu_button(callback: CallbackQuery, services: ServiceContainer) -> None:
    design = await services.menu.get()
    item = next((c for c in design.get("custom", []) if f"cm:{c['id']}" == callback.data), None)
    await callback.answer(None if item else "This button was removed.")
    if item and callback.message:
        await callback.message.answer(html.escape(item["value"]), reply_markup=back_to_menu_keyboard())
