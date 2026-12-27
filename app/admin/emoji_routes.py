"""Admin page for premium emoji."""
from __future__ import annotations

import logging
from typing import Any
from urllib.parse import quote

from fastapi import APIRouter, Form, Request, status
from fastapi.responses import RedirectResponse

from app.admin.routes import _ctx, _is_admin_session, _log_admin, _redirect_login, _require_admin, _services, templates

from app.services.menu_design import BUTTONS, COLORS

router = APIRouter(prefix="/admin/emoji", tags=["emoji"])
logger = logging.getLogger(__name__)


def _back(*, message: str = "", error: str = "") -> RedirectResponse:
    query = f"?message={quote(message)}" if message else f"?error={quote(error)}" if error else ""
    return RedirectResponse(f"/admin/emoji{query}", status_code=status.HTTP_303_SEE_OTHER)


@router.get("", response_model=None)
async def page(request: Request, message: str = "", error: str = "") -> Any:
    if not _is_admin_session(request):
        return _redirect_login()
    items = await _services(request).emojis.all()
    return templates.TemplateResponse(
        request, "emoji.html", _ctx(request, items=items, message=message, error=error)
    )


@router.post("/save", response_model=None)
async def save(request: Request, custom_emoji_id: str = Form(""), emoji: str = Form("")) -> Any:
    await _require_admin(request)
    emoji_id = custom_emoji_id.strip()
    try:
        if not emoji.strip():
            # Ask Telegram which normal emoji this ID belongs to.
            try:
                stickers = await request.app.state.bot.get_custom_emoji_stickers(custom_emoji_ids=[emoji_id])
            except Exception as exc:
                logger.warning("PREMIUM_EMOJI_LOOKUP_FAILED error=%s", type(exc).__name__)
                stickers = []
            if not stickers or not stickers[0].emoji:
                raise ValueError("Telegram did not recognise this ID")
            emoji = stickers[0].emoji
        await _services(request).emojis.save(emoji, emoji_id)
    except ValueError as exc:
        return _back(error=str(exc))
    await _log_admin(request, "premium_emoji_save", "emoji", None, {"emoji": emoji})
    return _back(message=f"Saved for {emoji}")


@router.post("/delete", response_model=None)
async def delete(request: Request, emoji: str = Form(...)) -> Any:
    await _require_admin(request)
    await _services(request).emojis.delete(emoji)
    return _back(message="Removed.")


@router.post("/toggle", response_model=None)
async def toggle(request: Request, active: str = Form(...)) -> Any:
    await _require_admin(request)
    await _services(request).emojis.set_all_active(active == "1")
    return _back(message="Premium emoji turned on." if active == "1" else "Premium emoji turned off.")


@router.post("/test", response_model=None)
async def test(request: Request) -> Any:
    await _require_admin(request)
    items = [i for i in await _services(request).emojis.all() if i["is_active"]]
    admins = _services(request).settings.admin_ids
    if not items or not admins:
        return _back(error="Add an emoji and set ADMIN_IDS first")
    try:
        for admin_id in admins:
            await request.app.state.bot.send_message(admin_id, " ".join(i["emoji"] for i in items[:40]))
    except Exception as exc:
        logger.warning("PREMIUM_EMOJI_TEST_FAILED error=%s", type(exc).__name__)
        return _back(error="Could not send. Open your bot and press /start first.")
    return _back(message="Test message sent to your Telegram.")


@router.get("/menu", response_model=None)
async def menu_page(request: Request, message: str = "") -> Any:
    if not _is_admin_session(request):
        return _redirect_login()
    design = await _services(request).menu.get()
    return templates.TemplateResponse(request, "menu_design.html", _ctx(
        request, design=design, saved=design.get("buttons", {}), items=BUTTONS, colors=COLORS, message=message))


@router.post("/menu", response_model=None)
async def menu_save(request: Request) -> Any:
    await _require_admin(request)
    form = await request.form()
    buttons = {}
    for action, _, default_row, default_color in BUTTONS:
        row = str(form.get(f"row_{action}", ""))
        color = str(form.get(f"color_{action}", ""))
        icon = str(form.get(f"icon_{action}", "")).strip()
        buttons[action] = {
            "label": str(form.get(f"label_{action}", "")).strip()[:40],
            "row": int(row) if row.isdigit() and 0 < int(row) < 20 else default_row,
            "color": color if color in COLORS else default_color,
            "icon": icon if icon.isdigit() else "",
        }
    await _services(request).menu.save(dict(await _services(request).menu.get()) | {"buttons": buttons, "bubble": form.get("bubble") == "yes",
                                                          "hidden": [a for a, *_ in BUTTONS if form.get(f"hide_{a}") == "yes"]})
    await _log_admin(request, "menu_design_save", "menu", None)
    return RedirectResponse("/admin/emoji/menu?message=Saved.%20Send%20/start%20in%20the%20bot.",
                            status_code=status.HTTP_303_SEE_OTHER)


@router.post("/menu/add", response_model=None)
async def menu_add(request: Request, label: str = Form(""), kind: str = Form("text"), value: str = Form(""),
                   color: str = Form("primary"), row: int = Form(8), icon: str = Form("")) -> Any:
    await _require_admin(request)
    label, value, icon = label.strip()[:40], value.strip()[:3000], icon.strip()
    menu = _services(request).menu
    design = dict(await menu.get())
    custom = list(design.get("custom", []))
    if not label or not value or (kind == "url" and not value.startswith(("https://", "http://", "tg://"))):
        note = "Not added: fill in the name and a valid link or text."
    elif len(custom) >= 20:
        note = "Not added: 20 new buttons is the limit."
    else:
        custom.append({"id": max((c["id"] for c in custom), default=0) + 1, "label": label,
                       "kind": "url" if kind == "url" else "text", "value": value,
                       "color": color if color in COLORS else "primary", "row": min(max(row, 1), 19),
                       "icon": icon if icon.isdigit() else ""})
        await menu.save(design | {"custom": custom})
        note = "Button added."
    return RedirectResponse(f"/admin/emoji/menu?message={quote(note)}", status_code=status.HTTP_303_SEE_OTHER)


@router.post("/menu/remove", response_model=None)
async def menu_remove(request: Request, button_id: int = Form(...)) -> Any:
    await _require_admin(request)
    menu = _services(request).menu
    design = dict(await menu.get())
    await menu.save(design | {"custom": [c for c in design.get("custom", []) if c["id"] != button_id]})
    return RedirectResponse("/admin/emoji/menu?message=Button%20removed.", status_code=status.HTTP_303_SEE_OTHER)
