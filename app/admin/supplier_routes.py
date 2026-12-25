"""Admin pages for the supplier catalog, plan mapping and unresolved supplier orders."""
from __future__ import annotations

import logging
from decimal import Decimal, InvalidOperation
from typing import Any
from urllib.parse import quote

from fastapi import APIRouter, Form, Request, status
from fastapi.responses import RedirectResponse

from app.admin.routes import _ctx, _is_admin_session, _log_admin, _redirect_login, _require_admin, _services, templates
from app.bot.keyboards import purchase_success_keyboard, reseller_purchase_success_keyboard
from app.bot.messages import purchase_success_text, reseller_order_success_text
from app.services.ranger import RangerError

router = APIRouter(prefix="/admin/supplier", tags=["supplier"])
logger = logging.getLogger(__name__)

# Only these history fields are displayed, so keys or secrets can never appear on screen.
HISTORY_FIELDS = ("id", "order_id", "status", "plan_id", "product_name", "name", "quantity",
                  "allocated_quantity", "total_cost", "price", "amount", "created_at")
SECRET_WORDS = ("key", "token", "secret", "password")


def _back(path: str = "", *, message: str = "", error: str = "") -> RedirectResponse:
    query = f"?message={quote(message)}" if message else f"?error={quote(error)}" if error else ""
    return RedirectResponse(f"/admin/supplier{path}{query}", status_code=status.HTTP_303_SEE_OTHER)


async def _page(request: Request, **extra: Any) -> Any:
    return templates.TemplateResponse(request, "supplier.html", _ctx(request, **extra))


@router.get("", response_model=None)
async def home(request: Request, message: str = "", error: str = "") -> Any:
    if not _is_admin_session(request):
        return _redirect_login()
    services = _services(request)
    supplier = await services.catalog.supplier_catalog()
    groups = await services.catalog.local_groups()
    plan_ids = [p["ranger_plan_id"] for g in groups for p in g["packages"] if p["ranger_plan_id"]]
    return await _page(
        request, view="home", message=message, error=error, supplier=supplier,
        connected=[g for g in groups if g["connected"]],
        unconnected=[g for g in groups if not g["connected"]],
        duplicates=sorted({p for p in plan_ids if plan_ids.count(p) > 1}),
        pending_count=len(await services.orders.pending_supplier_orders()),
    )


@router.post("/sync", response_model=None)
async def sync(request: Request) -> Any:
    await _require_admin(request)
    try:
        r = await _services(request).catalog.sync()
    except RangerError as exc:
        return _back(error=str(exc))
    await _log_admin(request, "supplier_catalog_sync", "supplier", None, r)
    return _back(message=f"Catalog synced: {r['products']} products, {r['plans']} plans. New: {r['new']}, "
                         f"price changes: {r['price_changes']}, removed: {r['removed']}.")


@router.post("/import", response_model=None)
async def import_all(request: Request, multiplier: str = Form(""), confirm: str = Form("")) -> Any:
    await _require_admin(request)
    try:
        if confirm != "yes":
            raise ValueError("Tick the confirmation box first")
        r = await _services(request).catalog.import_all(Decimal(multiplier.strip()))
    except InvalidOperation:
        return _back(error="Enter the price multiplier as a number, for example 1.3")
    except (ValueError, RangerError) as exc:
        return _back(error=str(exc))
    await _log_admin(request, "supplier_import_all", "supplier", None, r | {"multiplier": multiplier})
    return _back(message=f"Added {r['create']} packages, connected {r['connect']} existing, skipped {r['skip']}.")


@router.post("/test", response_model=None)
async def test_connection(request: Request) -> Any:
    await _require_admin(request)
    try:
        await _services(request).ranger.balance()
    except RangerError as exc:
        return _back(error=f"Connection failed: {exc}")
    return _back(message="Connection OK. The supplier accepted your API token.")


@router.post("/balance", response_model=None)
async def balance(request: Request) -> Any:
    await _require_admin(request)
    try:
        payload = await _services(request).ranger.balance()
    except RangerError as exc:
        return _back(error=str(exc))
    data = payload.get("data") if isinstance(payload.get("data"), dict) else payload
    shown = [f"{k}: {v}" for k, v in data.items()
             if isinstance(v, (str, int, float)) and not any(w in k.lower() for w in SECRET_WORDS)]
    return _back(message="Supplier wallet - " + (", ".join(shown) or "no readable fields returned"))


@router.get("/history", response_model=None)
async def history(request: Request) -> Any:
    if not _is_admin_session(request):
        return _redirect_login()
    try:
        payload = await _services(request).ranger.history()
    except RangerError as exc:
        return _back(error=str(exc))
    data = payload.get("data")
    entries = [e for e in data if isinstance(e, dict)] if isinstance(data, list) else []
    columns = [f for f in HISTORY_FIELDS if any(f in e for e in entries)]
    other = sorted({k for e in entries for k in e} - set(HISTORY_FIELDS))
    error = "" if isinstance(data, list) else "History response format is not documented and was not recognised."
    return await _page(request, view="history", entries=entries, columns=columns, other=other, error=error)


@router.get("/map/{product_id}", response_model=None)
async def map_page(request: Request, product_id: int, supplier_product_id: int = 0,
                   message: str = "", error: str = "") -> Any:
    if not _is_admin_session(request):
        return _redirect_login()
    services = _services(request)
    try:
        group = await services.catalog.group_for(product_id)
    except ValueError as exc:
        return _back(error=str(exc))
    supplier = [p for p in await services.catalog.supplier_catalog() if p["is_listed"]]
    chosen_id = supplier_product_id or group["supplier_product_id"]
    chosen = next((p for p in supplier if p["product_id"] == chosen_id), None)
    return await _page(request, view="map", group=group, supplier=supplier, chosen=chosen,
                       message=message, error=error)


@router.post("/map/{product_id}", response_model=None)
async def map_save(request: Request, product_id: int, supplier_product_id: int = Form(...)) -> Any:
    await _require_admin(request)
    form = await request.form()
    try:
        assignments = {int(k[5:]): int(v) if v else None
                       for k, v in form.items() if k.startswith("plan_")}
        await _services(request).catalog.save_mapping(product_id, supplier_product_id, assignments)
    except ValueError as exc:
        return _back(f"/map/{product_id}", error=str(exc))
    await _log_admin(request, "supplier_mapping_save", "product", product_id,
                     {"supplier_product_id": supplier_product_id, "plans": assignments})
    return _back(f"/map/{product_id}", message="Connections saved.")


@router.post("/map/{product_id}/delete", response_model=None)
async def map_delete(request: Request, product_id: int) -> Any:
    await _require_admin(request)
    try:
        await _services(request).catalog.delete_mapping(product_id)
    except ValueError as exc:
        return _back(error=str(exc))
    await _log_admin(request, "supplier_mapping_delete", "product", product_id)
    return _back(message="Connection removed. Those packages now use Local Stock.")


@router.get("/orders", response_model=None)
async def pending_orders(request: Request, message: str = "", error: str = "") -> Any:
    if not _is_admin_session(request):
        return _redirect_login()
    orders = await _services(request).orders.pending_supplier_orders()
    return await _page(request, view="orders", orders=orders, message=message, error=error)


async def _send_keys(request: Request, order: dict) -> str:
    """Deliver to the customer. Returns a note for the admin."""
    if str(order.get("order_source") or "normal") == "reseller":
        text = reseller_order_success_text(
            product_name=order["product_name"], duration_days=order["duration_days"],
            variant_name=order["variant_name"], quantity=int(order["quantity"] or 1),
            delivered_payload=order["delivered_payload"],
        )
        markup = reseller_purchase_success_keyboard()
    else:
        text = purchase_success_text(
            product_name=order["product_name"], duration_days=order["duration_days"],
            quantity=int(order["quantity"] or 1), total_paid=order["total_amount"],
            variant_name=order["variant_name"],
            delivered_payload=order["delivered_payload"], payment_source="balance",
            new_balance=order["balance"], payment_method=order["payment_method"], transaction_id=None,
        )
        markup = purchase_success_keyboard()
    try:
        await request.app.state.bot.send_message(order["telegram_id"], text, reply_markup=markup)
    except Exception as exc:  # never log the message text: it holds keys
        logger.warning("SUPPLIER_DELIVERY_NOTIFY_FAILED order_id=%s error=%s", order["id"], type(exc).__name__)
        return "Order completed, but the Telegram message failed. The customer can see it in order history."
    return "Order completed and keys sent to the customer."


@router.post("/orders/{order_id}/{action}", response_model=None)
async def resolve_order(request: Request, order_id: int, action: str,
                        delivery_text: str = Form(""), confirm: str = Form("")) -> Any:
    await _require_admin(request)
    orders = _services(request).orders
    try:
        if confirm != "yes":
            raise ValueError("Tick the confirmation box first")
        if action == "retry":
            order = await orders.retry_supplier_order(order_id)
            message = await _send_keys(request, order) if order else "Still not confirmed. The order stays pending."
        elif action == "deliver":
            message = await _send_keys(request, await orders.deliver_supplier_order(order_id, delivery_text))
        elif action == "refund":
            await orders.refund_supplier_order(order_id)
            message = "Customer's wallet balance refunded."
        else:
            raise ValueError("Unknown action")
    except ValueError as exc:
        return _back("/orders", error=str(exc))
    await _log_admin(request, f"supplier_order_{action}", "order", order_id)
    return _back("/orders", message=message)
