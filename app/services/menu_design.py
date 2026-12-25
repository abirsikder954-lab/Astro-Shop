"""Main menu designer: button rows, colours, premium icons and buttons inside the bubble."""
from __future__ import annotations

import json
import time
from html.parser import HTMLParser
from typing import Any

# action, name, default row, default colour
BUTTONS = (("shop", "Shop Now", 1, "success"), ("orders", "My Orders", 2, "primary"),
           ("profile", "Profile", 2, "none"), ("add_balance", "Add Balance", 3, "success"),
           ("referral", "Referral", 3, "primary"), ("spin", "Lucky Spin", 4, "primary"),
           ("support", "Support Center", 5, "primary"), ("about", "About", 6, "none"),
           ("dashboard", "Reseller Dashboard", 7, "primary"))
COLORS = ("primary", "success", "danger", "none")
_TAGS = {"b": "bold", "strong": "bold", "i": "italic", "em": "italic", "u": "underline",
         "s": "strikethrough", "code": "code", "pre": "code", "tg-emoji": "custom_emoji"}


class _Rich(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.stack: list[tuple[str, dict, list]] = [("", {}, [])]

    def handle_starttag(self, tag: str, attrs: list) -> None:
        self.stack.append((tag, dict(attrs), []))

    def handle_data(self, data: str) -> None:
        self.stack[-1][2].append(data)

    def handle_endtag(self, tag: str) -> None:
        if len(self.stack) < 2:
            return
        name, attrs, parts = self.stack.pop()
        node: Any = parts
        if name == "tg-emoji":
            node = {"type": "custom_emoji", "custom_emoji_id": attrs.get("emoji-id"),
                    "alternative_text": "".join(parts)}
        elif name == "a":
            node = {"type": "url", "text": parts, "url": attrs.get("href")}
        elif name in _TAGS:
            node = {"type": _TAGS[name], "text": parts}
        self.stack[-1][2].append(node)


def rich_text(html_text: str) -> list:
    parser = _Rich()
    parser.feed(html_text)
    parser.close()
    return parser.stack[0][2]


class MenuDesignService:
    def __init__(self, db: Any):
        self.db = db
        self._cache: dict | None = None
        self._loaded = 0.0

    async def get(self) -> dict:
        if self._cache is None or time.monotonic() - self._loaded > 30:
            raw = await self.db.fetchval("SELECT data FROM menu_design WHERE id=1")
            self._cache = json.loads(raw) if raw else {}
            self._loaded = time.monotonic()
        return self._cache

    async def save(self, data: dict) -> None:
        await self.db.execute(
            "INSERT INTO menu_design (id, data) VALUES (1,$1) ON CONFLICT (id) DO UPDATE SET data=$1",
            json.dumps(data),
        )
        self._cache = None
