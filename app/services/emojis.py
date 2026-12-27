"""Premium (custom) emoji: admin maps a normal emoji to a custom emoji ID."""
from __future__ import annotations

import re
import time
from typing import Any

_VS = "\ufe0f"
# Never touch license keys (<code>/<pre>), existing custom emoji or HTML tags.
_PROTECTED = re.compile(r"(<code\b.*?</code>|<pre\b.*?</pre>|<tg-emoji\b.*?</tg-emoji>|<[^>]+>)", re.S | re.I)


def clean_emoji(value: str) -> str:
    emoji = (value or "").strip().replace(_VS, "")
    if not emoji or len(emoji) > 16 or any((c.isalnum() and c != "\u2139") or c.isspace() or c in "<>&\"'" for c in emoji):
        raise ValueError("Enter exactly one normal emoji")
    return emoji


def clean_id(value: str) -> str:
    emoji_id = (value or "").strip()
    if not re.fullmatch(r"\d{5,25}", emoji_id):
        raise ValueError("Custom emoji ID must be digits only")
    return emoji_id


def _pattern(mapping: dict[str, str]) -> re.Pattern[str]:
    keys = sorted(mapping, key=len, reverse=True)
    body = "|".join((_VS + "?").join(map(re.escape, key)) for key in keys)
    # Do not split joined emoji such as family or profession sequences.
    return re.compile(f"(?<!\u200d)(?:{body}){_VS}?(?!\u200d)")


def apply_html(text: str, mapping: dict[str, str], limit: int = 90) -> str:
    """Wrap mapped emoji in <tg-emoji> tags."""
    if not mapping or not text:
        return text
    pattern, used = _pattern(mapping), 0

    def wrap(match: re.Match[str]) -> str:
        nonlocal used
        emoji_id = mapping.get(match.group(0).replace(_VS, ""))
        if not emoji_id or used >= limit:
            return match.group(0)
        used += 1
        return f'<tg-emoji emoji-id="{emoji_id}">{match.group(0)}</tg-emoji>'

    parts = _PROTECTED.split(text)
    return "".join(part if index % 2 else pattern.sub(wrap, part) for index, part in enumerate(parts))


def replace_text(text: str, pairs: list) -> str:
    """Admin text changes; license keys, links and HTML tags are never altered."""
    parts = _PROTECTED.split(text)
    for index in range(0, len(parts), 2):
        for old, new in pairs:
            parts[index] = parts[index].replace(old, new.replace("<", "&lt;").replace(">", "&gt;"))
    return "".join(parts)


def split_button(text: str, mapping: dict[str, str]) -> tuple[str, str | None]:
    """A button that starts with a mapped emoji shows it as the button icon."""
    if mapping and text:
        match = _pattern(mapping).match(text)
        if match:
            rest = text[match.end():].strip()
            emoji_id = mapping.get(match.group(0).replace(_VS, ""))
            if rest and emoji_id:
                return rest, emoji_id
    return text, None


def button_style(label: str) -> str | None:
    """Button colour: green = buy/pay, red = cancel, plain = navigation info, blue = the rest."""
    words = set(re.findall(r"[a-z]+", (label or "").lower()))
    if words & {"cancel", "delete", "reject", "remove"}:
        return "danger"
    if words & {"profile", "about", "back", "menu"}:
        return None
    if words & {"buy", "confirm", "pay"} or {"shop", "now"} <= words or {"add", "balance"} <= words:
        return "success"
    return "primary"


class EmojiService:
    def __init__(self, db: Any):
        self.db = db
        self._cache: dict[str, str] = {}
        self._loaded = 0.0

    async def mapping(self) -> dict[str, str]:
        if time.monotonic() - self._loaded > 30:
            rows = await self.db.fetch("SELECT emoji, custom_emoji_id FROM custom_emojis WHERE is_active")
            self._cache = {r["emoji"]: r["custom_emoji_id"] for r in rows}
            self._loaded = time.monotonic()
        return self._cache

    async def all(self) -> list[dict[str, Any]]:
        return [dict(r) for r in await self.db.fetch("SELECT * FROM custom_emojis ORDER BY updated_at DESC")]

    async def save(self, emoji: str, emoji_id: str) -> None:
        await self.db.execute(
            """INSERT INTO custom_emojis (emoji, custom_emoji_id) VALUES ($1,$2)
               ON CONFLICT (emoji) DO UPDATE SET custom_emoji_id=$2, is_active=true, updated_at=now()""",
            clean_emoji(emoji), clean_id(emoji_id),
        )
        self._loaded = 0.0

    async def delete(self, emoji: str) -> None:
        await self.db.execute("DELETE FROM custom_emojis WHERE emoji=$1", emoji)
        self._loaded = 0.0

    async def set_all_active(self, active: bool) -> None:
        await self.db.execute("UPDATE custom_emojis SET is_active=$1", active)
        self._loaded = 0.0
