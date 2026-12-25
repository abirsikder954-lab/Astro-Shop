"""Admin command: /emoji followed by premium emoji saves their IDs."""
from __future__ import annotations

from aiogram import Router
from aiogram.filters import Command
from aiogram.types import Message

from app.services.container import ServiceContainer

router = Router(name="premium_emoji")


@router.message(Command("emoji"))
async def save_premium_emoji(message: Message, services: ServiceContainer) -> None:
    if not message.from_user or message.from_user.id not in services.settings.admin_ids:
        return
    text = message.text or ""
    found = [e for e in message.entities or [] if e.type == "custom_emoji"]
    if not found:
        await message.answer("Send <code>/emoji</code> and then one or more premium emoji in the same message.")
        return
    lines = []
    for entity in found:
        normal = entity.extract_from(text)
        try:
            await services.emojis.save(normal, entity.custom_emoji_id)
        except ValueError:
            continue
        lines.append(f"Saved: <code>{normal}</code> → <code>{entity.custom_emoji_id}</code>")
    await message.answer("\n".join(lines) or "Nothing was saved.")
