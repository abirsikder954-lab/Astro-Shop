"""One-page emoji and text editor, plus a bulk product price editor."""
from __future__ import annotations

import re
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any
from urllib.parse import quote

from fastapi import APIRouter, Request, status
from fastapi.responses import RedirectResponse

from app.admin.routes import _ctx, _is_admin_session, _log_admin, _redirect_login, _require_admin, _services, templates
from app.services.emojis import clean_id

router = APIRouter(prefix="/admin", tags=["studio"])
_EMOJI = re.compile("[\U0001F300-\U0001FAFF\u2300-\u23FF\u2600-\u27BF\u2B00-\u2BFF\u2139]")
_APP = Path(__file__).resolve().parents[1]


def bot_emojis() -> list[str]:
    """Every emoji written anywhere in the bot's source code."""
    found: dict[str, None] = {}
    for folder in ("bot", "services"):
        for path in sorted((_APP / folder).rglob("*.py")):
            found.update(dict.fromkeys(_EMOJI.findall(path.read_text(encoding="utf-8"))))
    return list(found)


def _go(path: str, message: str) -> RedirectResponse:
    return RedirectResponse(f"/admin/{path}?message={quote(message)}", status_code=status.HTTP_303_SEE_OTHER)


@router.get("/studio", response_model=None)
async def studio(request: Request, message: str = "") -> Any:
    if not _is_admin_session(request):
        return _redirect_login()
    services = _services(request)
    saved = {i["emoji"]: i["custom_emoji_id"] for i in await services.emojis.all()}
    design = await services.menu.get()
    return templates.TemplateResponse(request, "studio.html", _ctx(
        request, emojis=list(dict.fromkeys([*saved, *bot_emojis()])), saved=saved,
        replacements=design.get("replace", []), removed=design.get("removed", []), message=message))


@router.post("/studio", response_model=None)
async def studio_save(request: Request) -> Any:
    await _require_admin(request)
    services = _services(request)
    form = await request.form()
    saved = {i["emoji"]: i["custom_emoji_id"] for i in await services.emojis.all()}
    bad = 0
    for key, value in form.items():
        if not key.startswith("e_"):
            continue
        emoji, value = key[2:], str(value).strip()
        if value == saved.get(emoji, ""):
            continue
        try:
            if value:
                await services.emojis.save(emoji, clean_id(value))
            else:
                await services.emojis.delete(emoji)
        except ValueError:
            bad += 1
    pairs = []
    for line in str(form.get("replace", "")).splitlines():
        old, arrow, new = line.partition("=>")
        if arrow and old.strip():
            pairs.append([old.strip(), new.strip()])
    await services.menu.save(dict(await services.menu.get()) | {
        "replace": pairs, "removed": [k[2:] for k in form if k.startswith("x_")]})
    new_emoji, new_id = str(form.get("new_emoji") or "").strip(), str(form.get("new_id") or "").strip()
    if new_emoji or new_id:
        try:
            await services.emojis.save(new_emoji, clean_id(new_id))
        except ValueError:
            bad += 1
    await _log_admin(request, "studio_save", "studio", None)
    return _go("studio", f"Saved. {bad} invalid ID(s) skipped." if bad else "Saved.")


@router.get("/prices", response_model=None)
async def prices(request: Request, message: str = "") -> Any:
    if not _is_admin_session(request):
        return _redirect_login()
    rows = await _services(request).db.fetch(
        "SELECT id, name, variant_name, duration_days, price FROM products WHERE is_active "
        "ORDER BY lower(name), duration_days, id")
    return templates.TemplateResponse(request, "prices.html", _ctx(request, rows=rows, message=message))


@router.post("/prices", response_model=None)
async def prices_save(request: Request) -> Any:
    await _require_admin(request)
    services = _services(request)
    form = await request.form()
    changed = 0
    try:
        factor = Decimal(str(form.get("factor") or "1").strip())
        if not factor.is_finite() or factor <= 0 or (factor != 1 and form.get("confirm") != "yes"):
            return _go("prices", "Nothing changed: enter a positive multiplier and tick the box.")
        async with services.db.transaction() as conn:
            for row in await conn.fetch("SELECT id, price FROM products WHERE is_active FOR UPDATE"):
                raw = str(form.get(f"p_{row['id']}") or "").strip()
                if not raw:
                    continue
                price = (Decimal(raw) * factor).quantize(Decimal("0.01"))
                if not price.is_finite() or price <= 0:
                    raise InvalidOperation
                if price != row["price"]:
                    await conn.execute("UPDATE products SET price=$2, updated_at=now() WHERE id=$1", row["id"], price)
                    changed += 1
    except InvalidOperation:
        return _go("prices", "Nothing changed: every price must be a number above 0.")
    await services.products._invalidate_products()
    await _log_admin(request, "bulk_price_update", "product", None, {"changed": changed, "factor": str(factor)})
    return _go("prices", f"{changed} price(s) updated.")
