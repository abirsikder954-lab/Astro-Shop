from __future__ import annotations

import asyncio
import hashlib
import hmac
import html
import io
import json
import logging
from datetime import datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any
from urllib.parse import quote, urlencode
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from fastapi import APIRouter, Form, HTTPException, Request, status
from fastapi.responses import HTMLResponse, RedirectResponse, StreamingResponse
from fastapi.templating import Jinja2Templates

from app.admin.notifications import schedule_balance_adjustment_notification
from app.bot.keyboards import admin_rejection_keyboard, purchase_success_keyboard, reseller_purchase_success_keyboard
from app.bot.messages import PAYMENT_MESSAGE_DEFAULTS, admin_rejection_text, purchase_success_text, reseller_order_success_text
from app.bot.stock_alerts import schedule_stock_out_admin_notification
from app.core.phone import mask_phone_number
from app.core.security import constant_time_equal, create_session_cookie, verify_session_cookie
from app.services.container import ServiceContainer

router = APIRouter(prefix="/admin", tags=["admin"])
templates = Jinja2Templates(directory=str(Path(__file__).parent / "templates"))
logger = logging.getLogger(__name__)


def _services(request: Request) -> ServiceContainer:
    return request.app.state.services


def _is_admin_session(request: Request) -> bool:
    settings = request.app.state.settings
    return verify_session_cookie(
        request.cookies.get(settings.admin_cookie_name),
        settings.secret_key,
        settings.admin_session_ttl_seconds,
    )


def _csrf_token(request: Request) -> str:
    settings = request.app.state.settings
    session_value = request.cookies.get(settings.admin_cookie_name, "")
    payload = f"admin:{session_value}".encode()
    return hmac.new(settings.secret_key.encode(), payload, hashlib.sha256).hexdigest()


def _ctx(request: Request, **extra: Any) -> dict[str, Any]:
    context = {
        "request": request,
        "settings": getattr(request.app.state, "settings", None),
        "csrf_token": _csrf_token(request),
    }
    context.update(extra)
    return context


def _redirect_login() -> RedirectResponse:
    return RedirectResponse("/admin/login", status_code=status.HTTP_303_SEE_OTHER)


async def _require_admin(request: Request) -> None:
    if not _is_admin_session(request):
        raise HTTPException(
            status_code=status.HTTP_303_SEE_OTHER,
            headers={"Location": "/admin/login"},
            detail="Login required",
        )
    if request.method in {"POST", "PUT", "PATCH", "DELETE"}:
        form = await request.form()
        token = str(form.get("csrf_token", ""))
        if not hmac.compare_digest(token, _csrf_token(request)):
            raise HTTPException(status_code=403, detail="Invalid CSRF token")


async def _plan_field(request: Request) -> dict[str, str]:
    """Blank field removes the supplier plan; a form without the field leaves it alone."""
    form = await request.form()
    return {"ranger_plan_id": str(form["ranger_plan_id"])} if "ranger_plan_id" in form else {}


def _decimal(value: str) -> Decimal:
    try:
        number = Decimal(value.strip()).quantize(Decimal("0.01"))
    except (InvalidOperation, AttributeError):
        raise HTTPException(status_code=400, detail="Invalid decimal amount") from None
    if number < 0:
        raise HTTPException(status_code=400, detail="Amount cannot be negative")
    return number


def _optional_decimal(value: str, default: str = "0") -> Decimal:
    return _decimal(value if value and value.strip() else default)


def _rate_decimal(value: str) -> Decimal:
    try:
        number = Decimal(value.strip()).quantize(Decimal("0.00000001"))
    except (InvalidOperation, AttributeError):
        raise HTTPException(status_code=400, detail="Invalid exchange rate") from None
    if number <= 0:
        raise HTTPException(status_code=400, detail="Exchange rate must be greater than zero")
    return number


def _optional_id(value: str | int | None) -> int | None:
    if value is None:
        return None
    cleaned = str(value).strip()
    return int(cleaned) if cleaned.isdigit() and int(cleaned) > 0 else None


def _optional_datetime(value: str | None, timezone_name: str = "UTC") -> datetime | None:
    cleaned = (value or "").strip()
    if not cleaned:
        return None
    try:
        parsed = datetime.fromisoformat(cleaned)
    except ValueError:
        raise HTTPException(status_code=400, detail="Invalid expiry date") from None
    if parsed.tzinfo:
        return parsed
    try:
        zone = ZoneInfo(timezone_name)
    except ZoneInfoNotFoundError:
        zone = ZoneInfo("UTC")
    return parsed.replace(tzinfo=zone)


def _product_redirect(product_id: int, *, message: str = "", error: str = "") -> RedirectResponse:
    params = []
    if message:
        params.append(f"message={quote(message)}")
    if error:
        params.append(f"error={quote(error)}")
    suffix = f"?{'&'.join(params)}" if params else ""
    return RedirectResponse(f"/admin/products/{product_id}{suffix}", status_code=status.HTTP_303_SEE_OTHER)


def _json_value(value: str) -> Any:
    try:
        return json.loads(value)
    except json.JSONDecodeError:
        return value


SAFE_TOPUP_CLEANUP_STATUSES = {"rejected", "cancelled", "failed", "abandoned", "pending_payment"}
SAFE_ORDER_CLEANUP_STATUSES = {"rejected", "cancelled", "failed", "abandoned", "pending", "unpaid", "awaiting_payment"}


def _cleanup_statuses(raw: str, allowed: set[str]) -> list[str]:
    status_value = (raw or "").strip()
    if status_value:
        return [status_value] if status_value in allowed else []
    return sorted(allowed)


def _cleanup_days(value: str | int) -> int:
    try:
        days = int(value)
    except (TypeError, ValueError):
        days = 7
    return max(1, min(days, 3650))


async def _cleanup_preview(
    services: ServiceContainer,
    *,
    status_filter: str = "",
    method: str = "",
    transaction_id: str = "",
    user_id: str = "",
    purpose: str = "",
    older_than_days: int = 7,
) -> dict[str, Any]:
    topup_statuses = _cleanup_statuses(status_filter, SAFE_TOPUP_CLEANUP_STATUSES)
    order_statuses = _cleanup_statuses(status_filter, SAFE_ORDER_CLEANUP_STATUSES)
    telegram_id = _optional_id(user_id)
    topups = await services.db.fetch(
        """
        SELECT t.status, COUNT(*)::int AS count
        FROM topups t
        JOIN users u ON u.id = t.user_id
        WHERE t.deleted_at IS NULL
          AND t.status = ANY($1::text[])
          AND t.status NOT IN ('approved', 'completed', 'pending', 'waiting_review', 'awaiting_payment')
          AND t.created_at < now() - ($2::int * interval '1 day')
          AND ($3::text = '' OR lower(t.method) = lower($3))
          AND ($4::text = '' OR t.transaction_id = $4)
          AND ($5::bigint IS NULL OR u.telegram_id = $5)
          AND ($6::text = '' OR t.purpose = $6)
        GROUP BY t.status
        ORDER BY t.status
        """,
        topup_statuses,
        older_than_days,
        method.strip(),
        transaction_id.strip(),
        telegram_id,
        purpose.strip(),
    )
    orders = await services.db.fetch(
        """
        SELECT o.status, COUNT(*)::int AS count
        FROM orders o
        JOIN users u ON u.id = o.user_id
        WHERE o.deleted_at IS NULL
          AND o.status = ANY($1::text[])
          AND o.status NOT IN ('completed', 'refunded')
          AND o.created_at < now() - ($2::int * interval '1 day')
          AND ($3::bigint IS NULL OR u.telegram_id = $3)
          AND ($4::text = '' OR o.payment_source = $4)
        GROUP BY o.status
        ORDER BY o.status
        """,
        order_statuses,
        older_than_days,
        telegram_id,
        "direct" if purpose == "order" else "",
    )
    return {
        "topups": [dict(row) for row in topups],
        "orders": [dict(row) for row in orders],
        "topup_total": sum(int(row["count"]) for row in topups),
        "order_total": sum(int(row["count"]) for row in orders),
    }


async def _log_admin(
    request: Request,
    action: str,
    target_type: str | None = None,
    target_id: int | None = None,
    metadata: dict[str, Any] | None = None,
) -> None:
    await request.app.state.db.execute(
        """
        INSERT INTO admin_logs (admin_id, action, target_type, target_id, metadata, ip_address)
        VALUES (0, $1, $2, $3, $4::jsonb, $5)
        """,
        action,
        target_type,
        target_id,
        json.dumps(metadata or {}),
        request.client.host if request.client else None,
    )


@router.get("/login", response_class=HTMLResponse, response_model=None)
async def login_page(request: Request) -> Any:
    if _is_admin_session(request):
        return RedirectResponse("/admin", status_code=status.HTTP_303_SEE_OTHER)
    return templates.TemplateResponse(request, "login.html", _ctx(request, error=None))


@router.post("/login", response_model=None)
async def login_submit(request: Request, token: str = Form(...)) -> Any:
    settings = request.app.state.settings
    if not constant_time_equal(token, settings.admin_panel_token):
        return templates.TemplateResponse(request, "login.html", _ctx(request, error="Invalid admin token"))
    response = RedirectResponse("/admin", status_code=status.HTTP_303_SEE_OTHER)
    response.set_cookie(
        settings.admin_cookie_name,
        create_session_cookie("admin", settings.secret_key),
        max_age=settings.admin_session_ttl_seconds,
        httponly=True,
        secure=settings.environment == "production",
        samesite="strict",
    )
    return response


@router.post("/logout", response_model=None)
async def logout(request: Request) -> Any:
    await _require_admin(request)
    settings = request.app.state.settings
    response = RedirectResponse("/admin/login", status_code=status.HTTP_303_SEE_OTHER)
    response.delete_cookie(settings.admin_cookie_name)
    return response


@router.get("", response_class=HTMLResponse, response_model=None)
async def dashboard(request: Request) -> Any:
    if not _is_admin_session(request):
        return _redirect_login()
    services = _services(request)
    user_counts = await services.users.dashboard_counts()
    order_counts = await services.orders.dashboard_counts()
    deposit_counts = await services.deposits.dashboard_counts()
    product_counts = await services.products.dashboard_counts()
    ticket_counts = await services.tickets.dashboard_counts()
    spin_counts = await services.spin.dashboard_counts()
    coupon_counts = dict(
        await services.db.fetchrow(
            """
            SELECT
                COUNT(*)::int AS total_coupons,
                COUNT(*) FILTER (WHERE is_active)::int AS active_coupons
            FROM coupons
            """
        )
    )
    referral_counts = dict(
        await services.db.fetchrow(
            """
            SELECT
                COUNT(*)::int AS total_referrals,
                COUNT(*) FILTER (WHERE status = 'rewarded')::int AS valid_referrals,
                COALESCE(SUM(bonus_amount) FILTER (WHERE status = 'rewarded'), 0)::numeric AS referral_payouts
            FROM referrals
            """
        )
    )
    low_stock = await services.products.low_stock()
    daily_rows = await services.db.fetch(
        """
        SELECT date_trunc('day', created_at)::date AS day,
               COUNT(*)::int AS orders,
               COALESCE(SUM(total_amount) FILTER (WHERE status = 'completed'), 0)::numeric AS revenue
        FROM orders
        WHERE created_at >= now() - interval '14 days'
        GROUP BY day
        ORDER BY day DESC
        """
    )
    return templates.TemplateResponse(
        request,
        "dashboard.html",
        _ctx(
            request,
            user_counts=user_counts,
            order_counts=order_counts,
            deposit_counts=deposit_counts,
            product_counts=product_counts,
            ticket_counts=ticket_counts,
            spin_counts=spin_counts,
            coupon_counts=coupon_counts,
            referral_counts=referral_counts,
            low_stock=low_stock,
            daily_rows=[dict(row) for row in daily_rows],
        ),
    )


@router.get("/users", response_class=HTMLResponse, response_model=None)
async def users_page(
    request: Request,
    q: str = "",
    view: str = "all",
    page: int = 1,
    message: str = "",
    error: str = "",
) -> Any:
    if not _is_admin_session(request):
        return _redirect_login()
    balance_only = view == "balance"
    data = await _services(request).users.admin_users_page(
        q,
        balance_only=balance_only,
        page=page,
        page_size=25,
    )
    if data["page"] > data["pages"]:
        data = await _services(request).users.admin_users_page(
            q,
            balance_only=balance_only,
            page=data["pages"],
            page_size=25,
        )
    query_params = {"q": q, "view": "balance" if balance_only else "all", "page": data["page"]}
    return templates.TemplateResponse(
        request,
        "users.html",
        _ctx(
            request,
            users=data["items"],
            q=q,
            view=query_params["view"],
            total_users=data["total"],
            page=data["page"],
            pages=data["pages"],
            users_return_url=f"/admin/users?{urlencode(query_params)}",
            message=message,
            error=error,
        ),
    )


@router.get("/users/{user_id}", response_class=HTMLResponse, response_model=None)
async def user_detail_page(request: Request, user_id: int, message: str = "", error: str = "") -> Any:
    if not _is_admin_session(request):
        return _redirect_login()
    services = _services(request)
    user, transactions = await asyncio.gather(
        services.users.get_by_id(user_id),
        services.users.transactions(user_id, limit=25),
    )
    if not user:
        raise HTTPException(status_code=404, detail="User not found")
    full_phone = str(user.get("phone_number") or "").strip() if user.get("phone_verified") else ""
    return templates.TemplateResponse(
        request,
        "user_detail.html",
        _ctx(
            request,
            user=user,
            full_phone=full_phone,
            masked_phone=mask_phone_number(user.get("phone_number")),
            transactions=transactions,
            message=message,
            error=error,
        ),
    )


def _users_redirect(return_to: str, *, message: str = "", error: str = "") -> RedirectResponse:
    destination = return_to if return_to.startswith("/admin/users") else "/admin/users"
    params = {key: value for key, value in {"message": message, "error": error}.items() if value}
    if params:
        destination += ("&" if "?" in destination else "?") + urlencode(params)
    return RedirectResponse(destination, status_code=status.HTTP_303_SEE_OTHER)


@router.post("/users/{user_id}/balance", response_model=None)
async def user_balance(
    request: Request,
    user_id: int,
    amount: str = Form(...),
    description: str = Form("Admin adjustment"),
    operation: str = Form(""),
    return_to: str = Form(""),
) -> Any:
    await _require_admin(request)
    raw_amount = amount.strip()
    try:
        value = Decimal(raw_amount).quantize(Decimal("0.01"))
    except (InvalidOperation, AttributeError):
        return _users_redirect(return_to, error="Invalid balance amount.")
    if operation == "add":
        value = abs(value)
    elif operation == "deduct":
        value = -abs(value)
    if not value.is_finite() or value == 0:
        return _users_redirect(return_to, error="Balance adjustment must be a non-zero finite amount.")
    action_label = "Admin balance added" if value > 0 else "Admin balance deducted"
    note = description.strip()
    ledger_description = action_label if not note or note == "Admin adjustment" else f"{action_label}: {note}"
    services = _services(request)
    try:
        updated = await services.users.admin_adjust_balance(user_id, value, 0, ledger_description)
    except ValueError as exc:
        return _users_redirect(return_to, error=str(exc))
    schedule_balance_adjustment_notification(
        request.app.state.bot,
        updated,
        value,
        services.settings.currency,
    )
    await _log_admin(
        request,
        "balance_adjust",
        "user",
        user_id,
        {"amount": str(value), "new_balance": str(updated["balance"]), "description": ledger_description},
    )
    success = "Balance added successfully." if value > 0 else "Balance deducted successfully."
    return _users_redirect(return_to, message=success)


@router.post("/users/{user_id}/ban", response_model=None)
async def user_ban(request: Request, user_id: int, reason: str = Form("Banned by admin")) -> Any:
    await _require_admin(request)
    await _services(request).users.set_ban(user_id, True, reason)
    await _log_admin(request, "ban_user", "user", user_id, {"reason": reason})
    return RedirectResponse(f"/admin/users?q={user_id}", status_code=status.HTTP_303_SEE_OTHER)


@router.post("/users/{user_id}/unban", response_model=None)
async def user_unban(request: Request, user_id: int) -> Any:
    await _require_admin(request)
    await _services(request).users.set_ban(user_id, False, None)
    await _log_admin(request, "unban_user", "user", user_id)
    return RedirectResponse(f"/admin/users?q={user_id}", status_code=status.HTTP_303_SEE_OTHER)


@router.post("/users/{user_id}/message", response_model=None)
async def user_message(request: Request, user_id: int, text: str = Form(...)) -> Any:
    await _require_admin(request)
    services = _services(request)
    user = await services.users.get_by_id(user_id)
    if user and text.strip():
        await request.app.state.bot.send_message(user["telegram_id"], text.strip())
        await _log_admin(request, "send_direct_message", "user", user_id)
    return RedirectResponse(f"/admin/users?q={user_id}", status_code=status.HTTP_303_SEE_OTHER)


@router.get("/products", response_class=HTMLResponse, response_model=None)
async def products_page(request: Request, q: str = "", page: int = 1) -> Any:
    if not _is_admin_session(request):
        return _redirect_login()
    services = _services(request)
    page = max(1, page)
    page_size = 50
    offset = (page - 1) * page_size
    search = q.strip()
    total, products, categories, low_stock = await asyncio.gather(
        services.db.fetchval(
            """
            SELECT COUNT(*)::int
            FROM products
            WHERE $1::text = '' OR name ILIKE '%' || $1 || '%' OR slug ILIKE '%' || $1 || '%'
            """,
            search,
        ),
        services.db.fetch(
            """
            SELECT p.*, c.name AS category_name,
                   COUNT(s.id) FILTER (WHERE s.status = 'available')::int AS stock_count
            FROM products p
            LEFT JOIN categories c ON c.id = p.category_id
            LEFT JOIN stock_items s ON s.product_id = p.id
            WHERE $1::text = '' OR p.name ILIKE '%' || $1 || '%' OR p.slug ILIKE '%' || $1 || '%'
            GROUP BY p.id, c.name
            ORDER BY p.created_at DESC
            LIMIT $2 OFFSET $3
            """,
            search,
            page_size,
            offset,
        ),
        services.db.fetch("SELECT * FROM categories ORDER BY sort_order, name"),
        services.products.low_stock(),
    )
    total = int(total or 0)
    return templates.TemplateResponse(
        request,
        "products.html",
        _ctx(
            request,
            products=[dict(row) for row in products],
            categories=[dict(row) for row in categories],
            low_stock=low_stock,
            q=q,
            page=page,
            pages=max(1, (total + page_size - 1) // page_size),
        ),
    )


@router.post("/categories", response_model=None)
async def category_create(
    request: Request,
    name: str = Form(...),
    slug: str = Form(""),
    description: str = Form(""),
) -> Any:
    await _require_admin(request)
    category = await _services(request).products.create_category(name, slug, description or None)
    await _log_admin(request, "create_category", "category", category["id"])
    return RedirectResponse("/admin/products", status_code=status.HTTP_303_SEE_OTHER)


@router.post("/categories/{category_id}/delete", response_model=None)
async def category_delete(request: Request, category_id: int) -> Any:
    await _require_admin(request)
    await _services(request).db.execute(
        "UPDATE categories SET is_active = false, updated_at = now() WHERE id = $1",
        category_id,
    )
    await _services(request).cache.delete(_services(request).cache.key("categories"))
    await _services(request).cache.delete_pattern(_services(request).cache.key("products", "*"))
    await _log_admin(request, "delete_category_soft", "category", category_id)
    return RedirectResponse("/admin/products", status_code=status.HTTP_303_SEE_OTHER)


@router.post("/products", response_model=None)
async def product_create(
    request: Request,
    category_id: str = Form(""),
    name: str = Form(...),
    slug: str = Form(""),
    image_url: str = Form(""),
    description: str = Form(...),
    price: str = Form(...),
    duration_days: int = Form(30),
    low_stock_threshold: int = Form(3),
) -> Any:
    await _require_admin(request)
    product = await _services(request).products.create_product(
        category_id=_optional_id(category_id),
        name=name,
        slug=slug,
        image_url=image_url or None,
        description=description,
        price=_decimal(price),
        duration_days=duration_days,
        low_stock_threshold=low_stock_threshold,
    )
    await _log_admin(request, "create_product", "product", product["id"])
    return RedirectResponse("/admin/products", status_code=status.HTTP_303_SEE_OTHER)


@router.post("/products/{product_id}/edit", response_model=None)
async def product_edit(
    request: Request,
    product_id: int,
    category_id: str = Form(""),
    name: str = Form(...),
    slug: str = Form(""),
    image_url: str = Form(""),
    description: str = Form(...),
    price: str = Form(...),
    duration_days: int = Form(30),
    is_active: bool = Form(False),
    low_stock_threshold: int = Form(3),
    variant_name: str = Form(""),
    old_price: str = Form(""),
    sort_order: int = Form(100),
    return_to: str = Form(""),
) -> Any:
    await _require_admin(request)
    try:
        await _services(request).products.update_product(
            product_id,
            category_id=_optional_id(category_id),
            name=name,
            slug=slug,
            image_url=image_url or "",
            description=description,
            price=_decimal(price),
            duration_days=duration_days,
            is_active=is_active,
            low_stock_threshold=low_stock_threshold,
            variant_name=variant_name,
            old_price=_decimal(old_price) if old_price.strip() else None,
            sort_order=sort_order,
            **await _plan_field(request),
        )
    except (ValueError, HTTPException) as exc:
        if return_to == f"/admin/products/{product_id}":
            detail = exc.detail if isinstance(exc, HTTPException) else str(exc)
            return _product_redirect(product_id, error=detail)
        if isinstance(exc, HTTPException):
            raise
        raise HTTPException(status_code=400, detail=str(exc)) from None
    await _log_admin(request, "edit_product", "product", product_id)
    if return_to == f"/admin/products/{product_id}":
        return _product_redirect(product_id, message="Product saved successfully.")
    return RedirectResponse("/admin/products", status_code=status.HTTP_303_SEE_OTHER)


@router.get("/products/{product_id}", response_class=HTMLResponse, response_model=None)
async def product_detail_page(
    request: Request,
    product_id: int,
    stock_product_id: int = 0,
    stock_status: str = "",
    stock_q: str = "",
    stock_page: int = 1,
    price_page: int = 1,
    message: str = "",
    error: str = "",
) -> Any:
    if not _is_admin_session(request):
        return _redirect_login()
    services = _services(request)
    product = await services.db.fetchrow(
        """
        SELECT p.*, c.name AS category_name
        FROM products p
        LEFT JOIN categories c ON c.id = p.category_id
        WHERE p.id = $1
        """,
        product_id,
    )
    if not product:
        raise HTTPException(status_code=404, detail="Product not found")
    variants = await services.products.variants_for_product(product_id)
    variant_ids = {int(item["id"]) for item in variants}
    selected_stock_product_id = stock_product_id if stock_product_id in variant_ids else product_id
    selected_variant = next(
        (item for item in variants if int(item["id"]) == selected_stock_product_id),
        dict(product),
    )
    selected_status = stock_status if stock_status in {"available", "reserved", "sold"} else None
    stock_data, counts, custom_prices, categories = await asyncio.gather(
        services.products.stock_page(
            selected_stock_product_id,
            status=selected_status,
            query=stock_q,
            page=stock_page,
        ),
        services.products.stock_counts(selected_stock_product_id),
        services.products.custom_prices_for_products(
            [int(item["id"]) for item in variants],
            page=price_page,
        ),
        services.db.fetch("SELECT * FROM categories ORDER BY sort_order, name"),
    )
    return templates.TemplateResponse(
        request,
        "product_detail.html",
        _ctx(
            request,
            product=dict(product),
            variants=variants,
            variant_ids=variant_ids,
            selected_variant=selected_variant,
            selected_stock_product_id=selected_stock_product_id,
            stock_items=stock_data["items"],
            stock_total=stock_data["total"],
            stock_page=stock_data["page"],
            stock_pages=stock_data["pages"],
            stock_status=stock_status,
            stock_q=stock_q,
            counts=counts,
            custom_prices=custom_prices["items"],
            price_page=custom_prices["page"],
            price_pages=custom_prices["pages"],
            categories=[dict(row) for row in categories],
            message=message,
            error=error,
        ),
    )


@router.post("/products/{product_id}/variants", response_model=None)
async def product_variant_create(
    request: Request,
    product_id: int,
    variant_name: str = Form(""),
    duration_days: int = Form(30),
    price: str = Form(...),
    old_price: str = Form(""),
    sort_order: int = Form(100),
    is_active: bool = Form(False),
) -> Any:
    await _require_admin(request)
    try:
        variant = await _services(request).products.create_variant(
            product_id,
            price=_decimal(price),
            duration_days=duration_days,
            is_active=is_active,
            variant_name=variant_name,
            old_price=_decimal(old_price) if old_price.strip() else None,
            sort_order=sort_order,
        )
    except (ValueError, HTTPException) as exc:
        detail = exc.detail if isinstance(exc, HTTPException) else str(exc)
        return _product_redirect(product_id, error=detail)
    await _log_admin(request, "create_product_variant", "product", variant["id"], {"base_product_id": product_id})
    return _product_redirect(product_id, message="Variant saved successfully.")


@router.post("/products/{product_id}/variants/{variant_id}/edit", response_model=None)
async def product_variant_edit(
    request: Request,
    product_id: int,
    variant_id: int,
    variant_name: str = Form(""),
    duration_days: int = Form(30),
    price: str = Form(...),
    old_price: str = Form(""),
    sort_order: int = Form(100),
    is_active: bool = Form(False),
) -> Any:
    await _require_admin(request)
    belongs = await _services(request).db.fetchval(
        """
        SELECT EXISTS(
            SELECT 1
            FROM products variant
            JOIN products base ON base.id = $1
            WHERE variant.id = $2 AND lower(variant.name) = lower(base.name)
        )
        """,
        product_id,
        variant_id,
    )
    if not belongs:
        return _product_redirect(product_id, error="Variant not found for this product.")
    try:
        await _services(request).products.update_product(
            variant_id,
            variant_name=variant_name,
            duration_days=duration_days,
            price=_decimal(price),
            old_price=_decimal(old_price) if old_price.strip() else None,
            sort_order=sort_order,
            is_active=is_active,
            **await _plan_field(request),
        )
    except (ValueError, HTTPException) as exc:
        detail = exc.detail if isinstance(exc, HTTPException) else str(exc)
        return _product_redirect(product_id, error=detail)
    await _log_admin(request, "edit_product_variant", "product", variant_id, {"base_product_id": product_id})
    return _product_redirect(product_id, message="Variant saved successfully.")


@router.post("/products/{product_id}/stock", response_model=None)
async def product_stock(
    request: Request,
    product_id: int,
    stock: str = Form(...),
    return_to: str = Form(""),
) -> Any:
    await _require_admin(request)
    try:
        result = await _services(request).products.add_stock_report(product_id, stock.splitlines())
    except ValueError as exc:
        return _product_redirect(product_id, error=str(exc))
    await _log_admin(request, "add_stock", "product", product_id, result)
    message = (
        f"Stock added successfully. Added: {result['added']}. "
        f"Skipped duplicates: {result['skipped']}. Available stock: {result['available']}."
    )
    if return_to.startswith("/admin/products/") and not return_to.endswith("/stock-items"):
        separator = "&" if "?" in return_to else "?"
        return RedirectResponse(f"{return_to}{separator}message={quote(message)}", status_code=status.HTTP_303_SEE_OTHER)
    if return_to.startswith("/admin/products/") and return_to.endswith("/stock-items"):
        return RedirectResponse(f"{return_to}?message={quote(message)}", status_code=status.HTTP_303_SEE_OTHER)
    return RedirectResponse("/admin/products", status_code=status.HTTP_303_SEE_OTHER)


@router.post("/products/{product_id}/custom-prices", response_model=None)
async def product_custom_price_create(
    request: Request,
    product_id: int,
    user_lookup: str = Form(...),
    price_product_id: int = Form(...),
    custom_price: str = Form(...),
    expires_at: str = Form(""),
    admin_note: str = Form(""),
    is_active: bool = Form(False),
) -> Any:
    await _require_admin(request)
    lookup = _optional_id(user_lookup)
    if lookup is None:
        return _product_redirect(product_id, error="Enter a valid Telegram ID or internal user ID.")
    services = _services(request)
    user = await services.db.fetchrow(
        """
        SELECT id, telegram_id, username
        FROM users
        WHERE telegram_id = $1 OR id = $1
        ORDER BY CASE WHEN telegram_id = $1 THEN 0 ELSE 1 END
        LIMIT 1
        """,
        lookup,
    )
    if not user:
        return _product_redirect(product_id, error="User not found.")
    valid_product = await services.db.fetchval(
        """
        SELECT EXISTS(
            SELECT 1
            FROM products variant
            JOIN products base ON base.id = $1
            WHERE variant.id = $2 AND lower(variant.name) = lower(base.name)
        )
        """,
        product_id,
        price_product_id,
    )
    if not valid_product:
        return _product_redirect(product_id, error="Selected variant is not part of this product.")
    try:
        saved = await services.products.save_custom_price(
            user_id=int(user["id"]),
            product_id=price_product_id,
            price=_decimal(custom_price),
            expires_at=_optional_datetime(expires_at, services.settings.timezone),
            admin_note=admin_note,
            is_active=is_active,
        )
    except (ValueError, HTTPException) as exc:
        detail = exc.detail if isinstance(exc, HTTPException) else str(exc)
        return _product_redirect(product_id, error=detail)
    await _log_admin(
        request,
        "save_custom_price",
        "custom_price",
        saved["id"],
        {"user_id": user["id"], "product_id": price_product_id},
    )
    return _product_redirect(product_id, message="Custom price saved successfully.")


@router.post("/products/{product_id}/custom-prices/{custom_price_id}/edit", response_model=None)
async def product_custom_price_edit(
    request: Request,
    product_id: int,
    custom_price_id: int,
    custom_price: str = Form(...),
    expires_at: str = Form(""),
    admin_note: str = Form(""),
    is_active: bool = Form(False),
) -> Any:
    await _require_admin(request)
    belongs = await _services(request).db.fetchval(
        """
        SELECT EXISTS(
            SELECT 1
            FROM custom_prices cp
            JOIN products variant ON variant.id = cp.product_id
            JOIN products base ON base.id = $1
            WHERE cp.id = $2 AND lower(variant.name) = lower(base.name)
        )
        """,
        product_id,
        custom_price_id,
    )
    if not belongs:
        return _product_redirect(product_id, error="Custom price not found for this product.")
    try:
        services = _services(request)
        saved = await services.products.update_custom_price(
            custom_price_id,
            price=_decimal(custom_price),
            expires_at=_optional_datetime(expires_at, services.settings.timezone),
            admin_note=admin_note,
            is_active=is_active,
        )
    except (ValueError, HTTPException) as exc:
        detail = exc.detail if isinstance(exc, HTTPException) else str(exc)
        return _product_redirect(product_id, error=detail)
    await _log_admin(request, "edit_custom_price", "custom_price", saved["id"], {"product_id": saved["product_id"]})
    return _product_redirect(product_id, message="Custom price saved successfully.")


@router.post("/products/{product_id}/custom-prices/{custom_price_id}/toggle", response_model=None)
async def product_custom_price_toggle(request: Request, product_id: int, custom_price_id: int) -> Any:
    await _require_admin(request)
    belongs = await _services(request).db.fetchval(
        """
        SELECT EXISTS(
            SELECT 1
            FROM custom_prices cp
            JOIN products variant ON variant.id = cp.product_id
            JOIN products base ON base.id = $1
            WHERE cp.id = $2 AND lower(variant.name) = lower(base.name)
        )
        """,
        product_id,
        custom_price_id,
    )
    if not belongs:
        return _product_redirect(product_id, error="Custom price not found for this product.")
    try:
        saved = await _services(request).products.toggle_custom_price(custom_price_id)
    except ValueError as exc:
        return _product_redirect(product_id, error=str(exc))
    await _log_admin(
        request,
        "toggle_custom_price",
        "custom_price",
        custom_price_id,
        {"is_active": saved["is_active"]},
    )
    return _product_redirect(product_id, message="Custom price status updated.")


@router.get("/products/{product_id}/stock-items", response_class=HTMLResponse, response_model=None)
async def product_stock_items_page(
    request: Request,
    product_id: int,
    status_filter: str = "",
    q: str = "",
    page: int = 1,
    message: str = "",
) -> Any:
    if not _is_admin_session(request):
        return _redirect_login()
    services = _services(request)
    product = await services.db.fetchrow(
        """
        SELECT p.*, c.name AS category_name
        FROM products p
        LEFT JOIN categories c ON c.id = p.category_id
        WHERE p.id = $1
        """,
        product_id,
    )
    if not product:
        raise HTTPException(status_code=404, detail="Product not found")
    selected_status = status_filter if status_filter in {"available", "reserved", "sold"} else None
    stock_data, counts = await asyncio.gather(
        services.products.stock_page(product_id, status=selected_status, query=q, page=page),
        services.products.stock_counts(product_id),
    )
    return templates.TemplateResponse(
        request,
        "stock_items.html",
        _ctx(
            request,
            product=dict(product),
            stock_items=stock_data["items"],
            counts=counts,
            status_filter=status_filter,
            q=q,
            page=stock_data["page"],
            pages=stock_data["pages"],
            message=message,
        ),
    )


@router.post("/stock/{stock_id}/delete", response_model=None)
async def stock_item_delete(
    request: Request,
    stock_id: int,
    product_id: int = Form(...),
    return_to: str = Form(""),
) -> Any:
    await _require_admin(request)
    try:
        await _services(request).products.delete_unused_stock_item(stock_id)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from None
    await _log_admin(request, "delete_unused_stock", "stock_item", stock_id, {"product_id": product_id})
    if return_to.startswith("/admin/products/"):
        return RedirectResponse(return_to, status_code=status.HTTP_303_SEE_OTHER)
    return RedirectResponse(f"/admin/products/{product_id}/stock-items", status_code=status.HTTP_303_SEE_OTHER)


@router.post("/stock/{stock_id}/delete-any", response_model=None)
async def stock_item_delete_any(
    request: Request,
    stock_id: int,
    product_id: int = Form(...),
    confirm: str = Form(""),
    return_to: str = Form(""),
) -> Any:
    await _require_admin(request)
    row = await _services(request).db.fetchrow("SELECT product_id, status FROM stock_items WHERE id = $1", stock_id)
    if not row:
        raise HTTPException(status_code=404, detail="Stock key not found")
    if row["status"] != "available" and confirm != "yes":
        raise HTTPException(status_code=400, detail="Deleting delivered or reserved keys requires confirmation")
    if row["status"] == "available":
        await _services(request).products.delete_unused_stock_item(stock_id)
    else:
        await _services(request).db.execute("DELETE FROM stock_items WHERE id = $1", stock_id)
        await _services(request).products._invalidate_products()
    actual_product_id = int(row["product_id"])
    await _log_admin(
        request,
        "delete_stock_key",
        "stock_item",
        stock_id,
        {"product_id": actual_product_id, "status": row["status"]},
    )
    if return_to.startswith("/admin/products/"):
        return RedirectResponse(return_to, status_code=status.HTTP_303_SEE_OTHER)
    return RedirectResponse(f"/admin/products/{actual_product_id}/stock-items", status_code=status.HTTP_303_SEE_OTHER)


@router.post("/products/{product_id}/delete", response_model=None)
async def product_delete(request: Request, product_id: int) -> Any:
    await _require_admin(request)
    await _services(request).products.delete_product(product_id)
    await _log_admin(request, "delete_product", "product", product_id)
    return RedirectResponse("/admin/products", status_code=status.HTTP_303_SEE_OTHER)


@router.get("/payments", response_class=HTMLResponse, response_model=None)
async def payments_page(request: Request) -> Any:
    if not _is_admin_session(request):
        return _redirect_login()
    methods = await _services(request).payments.all()
    return templates.TemplateResponse(request, "payments.html", _ctx(request, methods=methods))


@router.post("/payments", response_model=None)
async def payment_create(
    request: Request,
    name: str = Form(...),
    emoji: str = Form("💳"),
    address: str = Form(...),
    instruction_text: str = Form(...),
    note: str = Form(""),
    currency: str = Form("USD"),
    exchange_rate: str = Form("1"),
    rate_note: str = Form(""),
    is_active: bool = Form(False),
    sort_order: int = Form(100),
) -> Any:
    await _require_admin(request)
    try:
        method = await _services(request).payments.create(
            name=name,
            emoji=emoji,
            address=address,
            instruction_text=instruction_text,
            note=note,
            currency=currency,
            exchange_rate=_rate_decimal(exchange_rate),
            rate_note=rate_note,
            minimum_amount=Decimal("0.00"),
            maximum_amount=Decimal("0.00"),
            is_active=is_active,
            sort_order=sort_order,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from None
    await _log_admin(request, "create_payment_method", "payment_method", method["id"])
    return RedirectResponse("/admin/payments", status_code=status.HTTP_303_SEE_OTHER)


@router.post("/payments/{method_id}/edit", response_model=None)
async def payment_edit(
    request: Request,
    method_id: int,
    name: str = Form(...),
    emoji: str = Form("💳"),
    address: str = Form(...),
    instruction_text: str = Form(...),
    note: str = Form(""),
    currency: str = Form("USD"),
    exchange_rate: str = Form("1"),
    rate_note: str = Form(""),
    is_active: bool = Form(False),
    sort_order: int = Form(100),
) -> Any:
    await _require_admin(request)
    try:
        await _services(request).payments.update(
            method_id=method_id,
            name=name,
            emoji=emoji,
            address=address,
            instruction_text=instruction_text,
            note=note,
            currency=currency,
            exchange_rate=_rate_decimal(exchange_rate),
            rate_note=rate_note,
            minimum_amount=Decimal("0.00"),
            maximum_amount=Decimal("0.00"),
            is_active=is_active,
            sort_order=sort_order,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from None
    await _log_admin(request, "edit_payment_method", "payment_method", method_id)
    return RedirectResponse("/admin/payments", status_code=status.HTTP_303_SEE_OTHER)


@router.post("/payments/{method_id}/delete", response_model=None)
async def payment_delete(request: Request, method_id: int) -> Any:
    await _require_admin(request)
    await _services(request).payments.delete(method_id)
    await _log_admin(request, "delete_payment_method", "payment_method", method_id)
    return RedirectResponse("/admin/payments", status_code=status.HTTP_303_SEE_OTHER)


@router.get("/orders", response_class=HTMLResponse, response_model=None)
async def orders_page(request: Request, status_filter: str | None = None, error: str = "") -> Any:
    if not _is_admin_session(request):
        return _redirect_login()
    orders = await _services(request).orders.list_admin(status_filter)
    return templates.TemplateResponse(
        request,
        "orders.html",
        _ctx(request, orders=orders, status_filter=status_filter or "", error=error),
    )


@router.post("/orders/{order_id}/refund", response_model=None)
async def order_refund(request: Request, order_id: int, reason: str = Form("Refunded by admin")) -> Any:
    await _require_admin(request)
    services = _services(request)
    try:
        source = await services.db.fetchval("SELECT payment_source FROM orders WHERE id = $1", order_id)
        if source == "telegram_stars":
            target = await services.orders.stars_refund_target(order_id)
            refunded = await request.app.state.bot.refund_star_payment(
                user_id=int(target["telegram_id"]),
                telegram_payment_charge_id=str(target["telegram_payment_charge_id"]),
            )
            if not refunded:
                raise ValueError("Telegram declined the Stars refund")
            await services.orders.mark_stars_refunded(order_id, str(target["telegram_payment_charge_id"]))
        else:
            await services.orders.refund(order_id, 0, reason)
    except ValueError as exc:
        logger.warning("ADMIN_REFUND_REJECTED order_id=%s reason=%s", order_id, exc)
        return RedirectResponse(
            f"/admin/orders?error={quote(str(exc))}",
            status_code=status.HTTP_303_SEE_OTHER,
        )
    except Exception as exc:
        logger.exception("ADMIN_REFUND_FAILED order_id=%s", order_id)
        return RedirectResponse(
            f"/admin/orders?error={quote('Refund failed safely: ' + type(exc).__name__)}",
            status_code=status.HTTP_303_SEE_OTHER,
        )
    await _log_admin(request, "refund_order", "order", order_id, {"reason": reason})
    return RedirectResponse("/admin/orders", status_code=status.HTTP_303_SEE_OTHER)


@router.post("/orders/{order_id}/reject", response_model=None)
async def order_reject(
    request: Request,
    order_id: int,
    reason: str = Form("Payment not received"),
    admin_note: str = Form(""),
) -> Any:
    await _require_admin(request)
    services = _services(request)
    try:
        order = await services.orders.reject(order_id, 0, reason, admin_note or None)
    except ValueError as exc:
        logger.warning("ADMIN_REJECT_FAILED order_id=%s reason=%s", order_id, exc)
        return RedirectResponse(
            f"/admin/orders?error={quote(str(exc))}",
            status_code=status.HTTP_303_SEE_OTHER,
        )
    logger.warning(
        "ADMIN_REJECT_ACTION admin_id=%s order_id=%s topup_id=%s reason=%s",
        0,
        order_id,
        None,
        reason,
    )
    try:
        await request.app.state.bot.send_message(
            order["telegram_id"],
            admin_rejection_text(reason),
            reply_markup=admin_rejection_keyboard(),
        )
    except Exception:
        logger.exception("ADMIN_REJECT_NOTIFY_FAILED order_id=%s", order_id)
    await _log_admin(request, "reject_order", "order", order_id, {"reason": reason, "admin_note": admin_note})
    return RedirectResponse("/admin/orders?error=Order%20rejected%20successfully.", status_code=status.HTTP_303_SEE_OTHER)


@router.post("/orders/{order_id}/delete", response_model=None)
async def order_delete(request: Request, order_id: int, confirm: str = Form("")) -> Any:
    await _require_admin(request)
    services = _services(request)
    order = await services.db.fetchrow("SELECT id, user_id, status, ranger_idempotency_key FROM orders WHERE id = $1", order_id)
    if order and order["ranger_idempotency_key"] and order["status"] == "pending":
        raise HTTPException(status_code=400, detail="Resolve this supplier order under Supplier API first")
    if not order:
        raise HTTPException(status_code=404, detail="Order not found")
    if order["status"] == "completed" and confirm != "yes":
        raise HTTPException(status_code=400, detail="Completed order deletion requires confirmation")
    if order["status"] == "pending" and confirm != "yes":
        raise HTTPException(status_code=400, detail="Pending order deletion requires confirmation")
    await services.db.execute("DELETE FROM orders WHERE id = $1", order_id)
    await services.cache.delete(services.cache.key("reseller", "dashboard", order["user_id"]))
    await _log_admin(request, "delete_order", "order", order_id, {"status": order["status"]})
    return RedirectResponse("/admin/orders", status_code=status.HTTP_303_SEE_OTHER)


@router.post("/orders/bulk-delete", response_model=None)
async def orders_bulk_delete(request: Request) -> Any:
    await _require_admin(request)
    form = await request.form()
    ids = [int(value) for value in form.getlist("selected_ids") if str(value).isdigit()]
    confirm_completed = str(form.get("confirm_completed", "")) == "yes"
    if not ids:
        return RedirectResponse("/admin/orders", status_code=status.HTTP_303_SEE_OTHER)
    rows = await _services(request).db.fetch(
        """SELECT id, user_id, status FROM orders WHERE id = ANY($1::bigint[])
           AND NOT (ranger_idempotency_key IS NOT NULL AND status = 'pending')""",
        ids,
    )
    allowed = [
        row["id"]
        for row in rows
        if row["status"] in {"cancelled", "rejected", "failed", "refunded"}
        or (row["status"] == "completed" and confirm_completed)
    ]
    if allowed:
        await _services(request).db.execute("DELETE FROM orders WHERE id = ANY($1::bigint[])", allowed)
        await asyncio.gather(
            *(
                _services(request).cache.delete(
                    _services(request).cache.key("reseller", "dashboard", user_id)
                )
                for user_id in {row["user_id"] for row in rows if row["id"] in allowed}
            )
        )
    await _log_admin(request, "bulk_delete_orders", "order", None, {"requested": ids, "deleted": allowed})
    return RedirectResponse("/admin/orders", status_code=status.HTTP_303_SEE_OTHER)


@router.post("/orders/{order_id}/complete", response_model=None)
async def order_complete(request: Request, order_id: int, delivery_text: str = Form("")) -> Any:
    await _require_admin(request)
    order = await request.app.state.db.fetchrow(
        """
        SELECT o.*, p.name AS product_name, p.duration_days, p.variant_name, u.telegram_id, u.balance
        FROM orders o
        JOIN products p ON p.id = o.product_id
        JOIN users u ON u.id = o.user_id
        WHERE o.id = $1
        """,
        order_id,
    )
    if not order:
        raise HTTPException(status_code=404, detail="Order not found")
    if order["payment_source"] == "telegram_stars":
        return RedirectResponse(
            "/admin/orders?error=Telegram%20Stars%20orders%20complete%20only%20after%20Telegram%20payment.",
            status_code=status.HTTP_303_SEE_OTHER,
        )
    if order["ranger_idempotency_key"]:
        return RedirectResponse(
            "/admin/orders?error=Resolve%20supplier%20orders%20under%20Supplier%20API.",
            status_code=status.HTTP_303_SEE_OTHER,
        )
    updated = await request.app.state.db.fetchrow(
        """
        UPDATE orders
        SET status = 'completed',
            delivered_payload = COALESCE(NULLIF($1, ''), delivered_payload),
            completed_at = COALESCE(completed_at, now()),
            updated_at = now()
        WHERE id = $2
        RETURNING *
        """,
        delivery_text.strip(),
        order_id,
    )
    await _services(request).cache.delete(
        _services(request).cache.key("reseller", "dashboard", order["user_id"]),
    )
    topup = await request.app.state.db.fetchrow(
        """
        SELECT method, transaction_id
        FROM topups
        WHERE order_id = $1 AND status = 'approved'
        ORDER BY processed_at DESC NULLS LAST, created_at DESC
        LIMIT 1
        """,
        order_id,
    )
    payment_source = updated["payment_source"] or "balance"
    is_reseller = str(updated.get("order_source") or "normal") == "reseller"
    text = (
        reseller_order_success_text(
            product_name=order["product_name"],
            duration_days=order["duration_days"],
            variant_name=order["variant_name"],
            quantity=int(updated["quantity"] or 1),
            delivered_payload=updated["delivered_payload"],
        )
        if is_reseller
        else purchase_success_text(
            product_name=order["product_name"],
            duration_days=order["duration_days"],
            quantity=int(updated["quantity"] or 1),
            total_paid=updated["total_amount"],
            delivered_payload=updated["delivered_payload"],
            payment_source="direct" if payment_source == "direct" else "balance",
            new_balance=order["balance"],
            payment_method=topup["method"] if topup else updated["payment_method"],
            transaction_id=topup["transaction_id"] if topup else None,
        )
    )
    await request.app.state.bot.send_message(
        order["telegram_id"],
        text,
        reply_markup=reseller_purchase_success_keyboard() if is_reseller else purchase_success_keyboard(),
    )
    await _log_admin(request, "complete_order", "order", order_id)
    return RedirectResponse("/admin/orders", status_code=status.HTTP_303_SEE_OTHER)


@router.get("/deposits", response_class=HTMLResponse, response_model=None)
async def deposits_page(request: Request, q: str = "", error: str = "") -> Any:
    if not _is_admin_session(request):
        return _redirect_login()
    services = _services(request)
    return templates.TemplateResponse(
        request,
        "deposits.html",
        _ctx(
            request,
            pending=await services.deposits.pending(),
            logs=await services.deposits.logs(q or None),
            q=q,
            error=error,
        ),
    )


@router.get("/deposits/{topup_id}/screenshot", response_model=None)
async def deposit_screenshot(request: Request, topup_id: int) -> Any:
    if not _is_admin_session(request):
        return _redirect_login()
    topup = await request.app.state.db.fetchrow(
        "SELECT screenshot_file_id FROM topups WHERE id = $1",
        topup_id,
    )
    if not topup or not topup["screenshot_file_id"]:
        raise HTTPException(status_code=404, detail="Screenshot not found")
    file = await request.app.state.bot.get_file(topup["screenshot_file_id"])
    buffer = io.BytesIO()
    await request.app.state.bot.download_file(file.file_path, destination=buffer)
    buffer.seek(0)
    return StreamingResponse(buffer, media_type="image/jpeg")


@router.post("/deposits/{topup_id}/approve", response_model=None)
async def deposit_approve(request: Request, topup_id: int, note: str = Form("Approved from admin panel")) -> Any:
    await _require_admin(request)
    services = _services(request)
    try:
        topup = await services.deposits.approve(topup_id, 0, note)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from None
    schedule_stock_out_admin_notification(
        request.app.state.bot,
        services.settings,
        topup.get("stock_out_event"),
    )
    user = await services.users.get_by_id(topup["user_id"])
    if user:
        if topup.get("direct_order") and not topup.get("order_rejected"):
            order = topup["order"]
            is_reseller = str(order.get("order_source") or "normal") == "reseller"
            await request.app.state.bot.send_message(
                user["telegram_id"],
                (
                    reseller_order_success_text(
                        product_name=str(topup["product_name"]),
                        duration_days=topup.get("duration_days"),
                        variant_name=topup.get("variant_name"),
                        quantity=int(order.get("quantity") or 1),
                        delivered_payload=topup.get("delivered_payload"),
                    )
                    if is_reseller
                    else purchase_success_text(
                        product_name=str(topup["product_name"]),
                        duration_days=topup.get("duration_days"),
                        quantity=int(order.get("quantity") or 1),
                        total_paid=order["total_amount"],
                        delivered_payload=topup.get("delivered_payload"),
                        payment_source="direct",
                        payment_method=str(topup.get("method") or "Direct Payment"),
                        transaction_id=str(topup.get("transaction_id") or "-"),
                    )
                ),
                reply_markup=reseller_purchase_success_keyboard() if is_reseller else purchase_success_keyboard(),
            )
        elif topup.get("order_rejected"):
            await request.app.state.bot.send_message(
                user["telegram_id"],
                "<b>❌ Direct Payment Rejected</b>\n\n"
                f"📌 Reason: {html.escape(str(topup.get('rejection_reason') or 'Unable to deliver order'))}",
            )
        else:
            await request.app.state.bot.send_message(
                user["telegram_id"],
                "<b>✅ Add Balance Approved</b>\n\n"
                f"💵 <b>USD Amount:</b> <b>{topup['amount']} {services.settings.currency}</b>\n"
                f"💱 <b>Paid:</b> <b>{topup.get('payment_amount', topup['amount'])} {html.escape(str(topup.get('payment_currency') or services.settings.currency))}</b>\n"
                f"💳 <b>Method:</b> <b>{html.escape(str(topup['method']))}</b>\n"
                f"💰 <b>New Balance:</b> <b>{topup['new_balance']} {services.settings.currency}</b>",
            )
    reward = topup.get("referral_reward")
    if reward:
        await request.app.state.bot.send_message(
            reward["telegram_id"],
            "<b>🎁 Referral Bonus Received</b>\n\n"
            f"💰 Amount Added: <b>{reward['bonus']} {services.settings.currency}</b>",
        )
    await _log_admin(request, "approve_deposit", "topup", topup_id)
    return RedirectResponse("/admin/deposits", status_code=status.HTTP_303_SEE_OTHER)


@router.post("/deposits/{topup_id}/reject", response_model=None)
async def deposit_reject(request: Request, topup_id: int, note: str = Form("Rejected from admin panel")) -> Any:
    await _require_admin(request)
    services = _services(request)
    try:
        topup = await services.deposits.reject(topup_id, 0, note)
    except ValueError as exc:
        logger.warning("ADMIN_DEPOSIT_REJECT_FAILED topup_id=%s reason=%s", topup_id, exc)
        return RedirectResponse(
            f"/admin/deposits?error={quote(str(exc))}",
            status_code=status.HTTP_303_SEE_OTHER,
        )
    user = await services.users.get_by_id(topup["user_id"])
    if user:
        try:
            await request.app.state.bot.send_message(
                user["telegram_id"],
                admin_rejection_text(note),
                reply_markup=admin_rejection_keyboard(),
            )
        except Exception:
            logger.exception("ADMIN_DEPOSIT_REJECT_NOTIFY_FAILED topup_id=%s", topup_id)
    logger.warning(
        "ADMIN_REJECT_ACTION admin_id=%s order_id=%s topup_id=%s reason=%s",
        0,
        topup.get("order_id"),
        topup_id,
        note,
    )
    await _log_admin(request, "reject_deposit", "topup", topup_id, {"note": note})
    return RedirectResponse("/admin/deposits", status_code=status.HTTP_303_SEE_OTHER)


@router.post("/deposits/{topup_id}/delete", response_model=None)
async def deposit_delete(request: Request, topup_id: int, confirm: str = Form("")) -> Any:
    await _require_admin(request)
    services = _services(request)
    topup = await services.db.fetchrow("SELECT id, status, purpose, order_id FROM topups WHERE id = $1", topup_id)
    if not topup:
        raise HTTPException(status_code=404, detail="Payment request not found")
    if topup["status"] in {"pending", "waiting_review"} and confirm != "yes":
        raise HTTPException(status_code=400, detail="Pending request deletion requires confirmation")
    if topup["status"] in {"pending", "waiting_review"} and topup["order_id"]:
        await services.db.execute(
            """
            UPDATE orders
            SET status = 'cancelled', rejected_reason = 'Pending payment request deleted by admin', updated_at = now()
            WHERE id = $1 AND status IN ('pending', 'unpaid', 'awaiting_payment', 'waiting_review')
            """,
            topup["order_id"],
        )
    await services.db.execute("DELETE FROM topups WHERE id = $1", topup_id)
    await _log_admin(request, "delete_deposit", "topup", topup_id, {"status": topup["status"], "purpose": topup["purpose"]})
    return RedirectResponse("/admin/deposits", status_code=status.HTTP_303_SEE_OTHER)


@router.post("/deposits/bulk-delete", response_model=None)
async def deposits_bulk_delete(request: Request) -> Any:
    await _require_admin(request)
    form = await request.form()
    ids = [int(value) for value in form.getlist("selected_ids") if str(value).isdigit()]
    confirm_pending = str(form.get("confirm_pending", "")) == "yes"
    if not ids:
        return RedirectResponse("/admin/deposits", status_code=status.HTTP_303_SEE_OTHER)
    rows = await _services(request).db.fetch(
        "SELECT id, status FROM topups WHERE id = ANY($1::bigint[])",
        ids,
    )
    allowed = [row["id"] for row in rows if row["status"] not in {"pending", "waiting_review"} or confirm_pending]
    if allowed:
        await _services(request).db.execute(
            """
            UPDATE orders
            SET status = 'cancelled', rejected_reason = 'Payment request deleted by admin', updated_at = now()
            WHERE id IN (SELECT order_id FROM topups WHERE id = ANY($1::bigint[]) AND status IN ('pending', 'waiting_review') AND order_id IS NOT NULL)
              AND status IN ('pending', 'unpaid', 'awaiting_payment', 'waiting_review')
            """,
            allowed,
        )
        await _services(request).db.execute("DELETE FROM topups WHERE id = ANY($1::bigint[])", allowed)
    await _log_admin(request, "bulk_delete_deposits", "topup", None, {"requested": ids, "deleted": allowed})
    return RedirectResponse("/admin/deposits", status_code=status.HTTP_303_SEE_OTHER)


@router.get("/resellers", response_class=HTMLResponse, response_model=None)
async def resellers_page(
    request: Request,
    user_page: int = 1,
    price_page: int = 1,
    custom_page: int = 1,
    product_q: str = "",
    message: str = "",
    error: str = "",
) -> Any:
    if not _is_admin_session(request):
        return _redirect_login()
    services = _services(request)
    users, prices, custom_prices, products, enabled = await asyncio.gather(
        services.resellers.users_page(user_page),
        services.resellers.prices_page(price_page),
        services.resellers.custom_prices_page(custom_page),
        services.db.fetch(
            """
            SELECT id, name, variant_name, duration_days, price, is_active
            FROM products
            WHERE $1::text = '' OR name ILIKE '%' || $1 || '%' OR slug ILIKE '%' || $1 || '%'
            ORDER BY name, sort_order, duration_days, id
            LIMIT 100
            """,
            product_q.strip(),
        ),
        services.resellers.enabled(),
    )
    return templates.TemplateResponse(
        request,
        "resellers.html",
        _ctx(
            request,
            reseller_enabled=enabled,
            reseller_users=users["items"],
            user_page=users["page"],
            user_pages=users["pages"],
            reseller_prices=prices["items"],
            price_page=prices["page"],
            price_pages=prices["pages"],
            reseller_custom_prices=custom_prices["items"],
            custom_page=custom_prices["page"],
            custom_pages=custom_prices["pages"],
            products=[dict(row) for row in products],
            product_q=product_q,
            message=message,
            error=error,
        ),
    )


@router.post("/resellers/toggle", response_model=None)
async def reseller_dashboard_toggle(request: Request) -> Any:
    await _require_admin(request)
    services = _services(request)
    await services.resellers.set_enabled(not await services.resellers.enabled())
    await _log_admin(request, "toggle_reseller_dashboard", "settings")
    return RedirectResponse("/admin/resellers?message=Reseller%20dashboard%20status%20updated.", status_code=status.HTTP_303_SEE_OTHER)


@router.post("/resellers/users", response_model=None)
async def reseller_user_add(request: Request, user_lookup: str = Form(...), note: str = Form("")) -> Any:
    await _require_admin(request)
    lookup = _optional_id(user_lookup)
    if lookup is None:
        return RedirectResponse("/admin/resellers?error=Invalid%20user%20ID.", status_code=status.HTTP_303_SEE_OTHER)
    services = _services(request)
    user = await services.db.fetchrow(
        "SELECT id, telegram_id FROM users WHERE telegram_id=$1 OR id=$1 ORDER BY CASE WHEN telegram_id=$1 THEN 0 ELSE 1 END LIMIT 1",
        lookup,
    )
    if not user:
        return RedirectResponse("/admin/resellers?error=User%20not%20found.", status_code=status.HTTP_303_SEE_OTHER)
    reseller = await services.resellers.grant_user(user["id"], note)
    await _log_admin(request, "grant_reseller", "reseller_user", reseller["id"], {"user_id": user["id"]})
    return RedirectResponse("/admin/resellers?message=Reseller%20access%20enabled.", status_code=status.HTTP_303_SEE_OTHER)


@router.post("/resellers/users/{reseller_user_id}/toggle", response_model=None)
async def reseller_user_toggle(request: Request, reseller_user_id: int) -> Any:
    await _require_admin(request)
    try:
        reseller = await _services(request).resellers.toggle_user(reseller_user_id)
    except ValueError as exc:
        return RedirectResponse(f"/admin/resellers?error={quote(str(exc))}", status_code=status.HTTP_303_SEE_OTHER)
    await _log_admin(request, "toggle_reseller_user", "reseller_user", reseller_user_id, {"is_active": reseller["is_active"]})
    return RedirectResponse("/admin/resellers?message=Reseller%20status%20updated.", status_code=status.HTTP_303_SEE_OTHER)


@router.post("/resellers/users/{reseller_user_id}/enable", response_model=None)
async def reseller_user_enable(request: Request, reseller_user_id: int) -> Any:
    await _require_admin(request)
    try:
        reseller = await _services(request).resellers.set_user_active(reseller_user_id, True)
    except ValueError as exc:
        return RedirectResponse(f"/admin/resellers?error={quote(str(exc))}", status_code=status.HTTP_303_SEE_OTHER)
    await _log_admin(request, "enable_reseller_user", "reseller_user", reseller_user_id, {"user_id": reseller["user_id"]})
    return RedirectResponse("/admin/resellers?message=Reseller%20access%20enabled.", status_code=status.HTTP_303_SEE_OTHER)


@router.post("/resellers/users/{reseller_user_id}/disable", response_model=None)
async def reseller_user_disable(request: Request, reseller_user_id: int) -> Any:
    await _require_admin(request)
    try:
        reseller = await _services(request).resellers.set_user_active(reseller_user_id, False)
    except ValueError as exc:
        return RedirectResponse(f"/admin/resellers?error={quote(str(exc))}", status_code=status.HTTP_303_SEE_OTHER)
    await _log_admin(request, "disable_reseller_user", "reseller_user", reseller_user_id, {"user_id": reseller["user_id"]})
    return RedirectResponse("/admin/resellers?message=Reseller%20access%20disabled.", status_code=status.HTTP_303_SEE_OTHER)


@router.post("/resellers/users/{reseller_user_id}/ban", response_model=None)
async def reseller_user_ban(
    request: Request,
    reseller_user_id: int,
    ban_reason: str = Form("Banned by admin"),
) -> Any:
    await _require_admin(request)
    try:
        reseller = await _services(request).resellers.set_user_ban(reseller_user_id, True, ban_reason)
    except ValueError as exc:
        return RedirectResponse(f"/admin/resellers?error={quote(str(exc))}", status_code=status.HTTP_303_SEE_OTHER)
    await _log_admin(
        request,
        "ban_reseller_user",
        "reseller_user",
        reseller_user_id,
        {"user_id": reseller["user_id"], "reason": ban_reason.strip()},
    )
    return RedirectResponse("/admin/resellers?message=Reseller%20banned.", status_code=status.HTTP_303_SEE_OTHER)


@router.post("/resellers/users/{reseller_user_id}/unban", response_model=None)
async def reseller_user_unban(request: Request, reseller_user_id: int) -> Any:
    await _require_admin(request)
    try:
        reseller = await _services(request).resellers.set_user_ban(reseller_user_id, False)
    except ValueError as exc:
        return RedirectResponse(f"/admin/resellers?error={quote(str(exc))}", status_code=status.HTTP_303_SEE_OTHER)
    await _log_admin(request, "unban_reseller_user", "reseller_user", reseller_user_id, {"user_id": reseller["user_id"]})
    return RedirectResponse("/admin/resellers?message=Reseller%20unbanned.", status_code=status.HTTP_303_SEE_OTHER)


@router.post("/resellers/users/{reseller_user_id}/remove", response_model=None)
async def reseller_user_remove(request: Request, reseller_user_id: int, confirm: str = Form("")) -> Any:
    await _require_admin(request)
    if confirm != "yes":
        return RedirectResponse(
            "/admin/resellers?error=Reseller%20removal%20requires%20confirmation.",
            status_code=status.HTTP_303_SEE_OTHER,
        )
    try:
        reseller = await _services(request).resellers.remove_user_access(reseller_user_id)
    except ValueError as exc:
        return RedirectResponse(f"/admin/resellers?error={quote(str(exc))}", status_code=status.HTTP_303_SEE_OTHER)
    await _log_admin(request, "remove_reseller_access", "reseller_user", reseller_user_id, {"user_id": reseller["user_id"]})
    return RedirectResponse("/admin/resellers?message=Reseller%20access%20removed.", status_code=status.HTTP_303_SEE_OTHER)


@router.post("/resellers/prices", response_model=None)
async def reseller_price_save(
    request: Request,
    product_id: int = Form(...),
    reseller_price: str = Form(...),
    is_active: bool = Form(False),
) -> Any:
    await _require_admin(request)
    try:
        saved = await _services(request).resellers.save_price(product_id, _decimal(reseller_price), is_active)
    except (ValueError, HTTPException) as exc:
        detail = exc.detail if isinstance(exc, HTTPException) else str(exc)
        return RedirectResponse(f"/admin/resellers?error={quote(detail)}", status_code=status.HTTP_303_SEE_OTHER)
    await _log_admin(request, "save_reseller_price", "reseller_price", saved["id"], {"product_id": product_id})
    return RedirectResponse("/admin/resellers?message=Reseller%20price%20saved.", status_code=status.HTTP_303_SEE_OTHER)


@router.post("/resellers/prices/{reseller_price_id}/toggle", response_model=None)
async def reseller_price_toggle(request: Request, reseller_price_id: int) -> Any:
    await _require_admin(request)
    try:
        saved = await _services(request).resellers.toggle_price(reseller_price_id)
    except ValueError as exc:
        return RedirectResponse(f"/admin/resellers?error={quote(str(exc))}", status_code=status.HTTP_303_SEE_OTHER)
    await _log_admin(request, "toggle_reseller_price", "reseller_price", reseller_price_id, {"is_active": saved["is_active"]})
    return RedirectResponse("/admin/resellers?message=Reseller%20price%20status%20updated.", status_code=status.HTTP_303_SEE_OTHER)


@router.post("/resellers/custom-prices", response_model=None)
async def reseller_custom_price_save(
    request: Request,
    user_lookup: str = Form(...),
    product_id: int = Form(...),
    custom_price: str = Form(...),
    expires_at: str = Form(""),
    admin_note: str = Form(""),
    is_active: bool = Form(False),
) -> Any:
    await _require_admin(request)
    lookup = _optional_id(user_lookup)
    if lookup is None:
        return RedirectResponse("/admin/resellers?error=Invalid%20reseller%20user%20ID.", status_code=status.HTTP_303_SEE_OTHER)
    services = _services(request)
    user = await services.db.fetchrow(
        """
        SELECT u.id, u.telegram_id
        FROM users u
        JOIN reseller_users ru ON ru.user_id = u.id
        WHERE u.telegram_id = $1 OR u.id = $1
        ORDER BY CASE WHEN u.telegram_id = $1 THEN 0 ELSE 1 END
        LIMIT 1
        """,
        lookup,
    )
    if not user:
        return RedirectResponse("/admin/resellers?error=Reseller%20user%20not%20found.", status_code=status.HTTP_303_SEE_OTHER)
    try:
        saved = await services.resellers.save_custom_price(
            user_id=user["id"],
            product_id=product_id,
            price=_decimal(custom_price),
            expires_at=_optional_datetime(expires_at, services.settings.timezone),
            admin_note=admin_note,
            is_active=is_active,
        )
    except (ValueError, HTTPException) as exc:
        detail = exc.detail if isinstance(exc, HTTPException) else str(exc)
        return RedirectResponse(f"/admin/resellers?error={quote(detail)}", status_code=status.HTTP_303_SEE_OTHER)
    await _log_admin(
        request,
        "save_reseller_custom_price",
        "reseller_custom_price",
        saved["id"],
        {"user_id": user["id"], "product_id": product_id},
    )
    return RedirectResponse("/admin/resellers?message=Reseller%20custom%20price%20saved.", status_code=status.HTTP_303_SEE_OTHER)


@router.post("/resellers/custom-prices/{custom_price_id}/edit", response_model=None)
async def reseller_custom_price_edit(
    request: Request,
    custom_price_id: int,
    custom_price: str = Form(...),
    expires_at: str = Form(""),
    admin_note: str = Form(""),
    is_active: bool = Form(False),
) -> Any:
    await _require_admin(request)
    services = _services(request)
    try:
        saved = await services.resellers.update_custom_price(
            custom_price_id,
            price=_decimal(custom_price),
            expires_at=_optional_datetime(expires_at, services.settings.timezone),
            admin_note=admin_note,
            is_active=is_active,
        )
    except (ValueError, HTTPException) as exc:
        detail = exc.detail if isinstance(exc, HTTPException) else str(exc)
        return RedirectResponse(f"/admin/resellers?error={quote(detail)}", status_code=status.HTTP_303_SEE_OTHER)
    await _log_admin(
        request,
        "edit_reseller_custom_price",
        "reseller_custom_price",
        custom_price_id,
        {"user_id": saved["reseller_user_id"], "product_id": saved["product_id"]},
    )
    return RedirectResponse("/admin/resellers?message=Reseller%20custom%20price%20updated.", status_code=status.HTTP_303_SEE_OTHER)


@router.post("/resellers/custom-prices/{custom_price_id}/toggle", response_model=None)
async def reseller_custom_price_toggle(request: Request, custom_price_id: int) -> Any:
    await _require_admin(request)
    try:
        saved = await _services(request).resellers.toggle_custom_price(custom_price_id)
    except ValueError as exc:
        return RedirectResponse(f"/admin/resellers?error={quote(str(exc))}", status_code=status.HTTP_303_SEE_OTHER)
    await _log_admin(
        request,
        "toggle_reseller_custom_price",
        "reseller_custom_price",
        custom_price_id,
        {"is_active": saved["is_active"]},
    )
    return RedirectResponse("/admin/resellers?message=Reseller%20custom%20price%20status%20updated.", status_code=status.HTTP_303_SEE_OTHER)


@router.post("/resellers/custom-prices/{custom_price_id}/delete", response_model=None)
async def reseller_custom_price_delete(
    request: Request,
    custom_price_id: int,
    confirm: str = Form(""),
) -> Any:
    await _require_admin(request)
    if confirm != "yes":
        return RedirectResponse(
            "/admin/resellers?error=Custom%20price%20deletion%20requires%20confirmation.",
            status_code=status.HTTP_303_SEE_OTHER,
        )
    try:
        deleted = await _services(request).resellers.delete_custom_price(custom_price_id)
    except ValueError as exc:
        return RedirectResponse(f"/admin/resellers?error={quote(str(exc))}", status_code=status.HTTP_303_SEE_OTHER)
    await _log_admin(
        request,
        "delete_reseller_custom_price",
        "reseller_custom_price",
        custom_price_id,
        {"user_id": deleted["reseller_user_id"], "product_id": deleted["product_id"]},
    )
    return RedirectResponse("/admin/resellers?message=Reseller%20custom%20price%20deleted.", status_code=status.HTTP_303_SEE_OTHER)


@router.get("/cleanup", response_class=HTMLResponse, response_model=None)
async def cleanup_page(
    request: Request,
    status_filter: str = "",
    method: str = "",
    transaction_id: str = "",
    user_id: str = "",
    purpose: str = "",
    older_than_days: int = 7,
    message: str = "",
) -> Any:
    if not _is_admin_session(request):
        return _redirect_login()
    services = _services(request)
    days = _cleanup_days(older_than_days)
    preview = await _cleanup_preview(
        services,
        status_filter=status_filter,
        method=method,
        transaction_id=transaction_id,
        user_id=user_id,
        purpose=purpose,
        older_than_days=days,
    )
    return templates.TemplateResponse(
        request,
        "cleanup.html",
        _ctx(
            request,
            preview=preview,
            status_filter=status_filter,
            method=method,
            transaction_id=transaction_id,
            user_id=user_id,
            purpose=purpose,
            older_than_days=days,
            message=message,
        ),
    )


@router.post("/cleanup", response_model=None)
async def cleanup_run(
    request: Request,
    status_filter: str = Form(""),
    method: str = Form(""),
    transaction_id: str = Form(""),
    user_id: str = Form(""),
    purpose: str = Form(""),
    older_than_days: int = Form(7),
    cleanup_reason: str = Form("Admin cleanup"),
    confirm: str = Form(""),
) -> Any:
    await _require_admin(request)
    if confirm != "yes":
        return RedirectResponse("/admin/cleanup?message=Cleanup%20confirmation%20required.", status_code=status.HTTP_303_SEE_OTHER)
    services = _services(request)
    days = _cleanup_days(older_than_days)
    topup_statuses = _cleanup_statuses(status_filter, SAFE_TOPUP_CLEANUP_STATUSES)
    order_statuses = _cleanup_statuses(status_filter, SAFE_ORDER_CLEANUP_STATUSES)
    telegram_id = _optional_id(user_id)
    topup_result = await services.db.fetchrow(
        """
        WITH updated AS (
            UPDATE topups t
            SET deleted_at = now(),
                deleted_by_admin_id = 0,
                cleanup_reason = $7,
                updated_at = now()
            FROM users u
            WHERE u.id = t.user_id
              AND t.deleted_at IS NULL
              AND t.status = ANY($1::text[])
              AND t.status NOT IN ('approved', 'completed', 'pending', 'waiting_review', 'awaiting_payment')
              AND t.created_at < now() - ($2::int * interval '1 day')
              AND ($3::text = '' OR lower(t.method) = lower($3))
              AND ($4::text = '' OR t.transaction_id = $4)
              AND ($5::bigint IS NULL OR u.telegram_id = $5)
              AND ($6::text = '' OR t.purpose = $6)
            RETURNING 1
        )
        SELECT COUNT(*)::int AS count FROM updated
        """,
        topup_statuses,
        days,
        method.strip(),
        transaction_id.strip(),
        telegram_id,
        purpose.strip(),
        cleanup_reason.strip() or "Admin cleanup",
    )
    order_result = await services.db.fetchrow(
        """
        WITH updated AS (
            UPDATE orders o
            SET deleted_at = now(),
                deleted_by_admin_id = 0,
                cleanup_reason = $5,
                updated_at = now()
            FROM users u
            WHERE u.id = o.user_id
              AND o.deleted_at IS NULL
              AND o.status = ANY($1::text[])
              AND o.status NOT IN ('completed', 'refunded')
              AND NOT (o.ranger_idempotency_key IS NOT NULL AND o.status = 'pending')
              AND o.created_at < now() - ($2::int * interval '1 day')
              AND ($3::bigint IS NULL OR u.telegram_id = $3)
              AND ($4::text = '' OR o.payment_source = $4)
            RETURNING 1
        )
        SELECT COUNT(*)::int AS count FROM updated
        """,
        order_statuses,
        days,
        telegram_id,
        "direct" if purpose == "order" else "",
        cleanup_reason.strip() or "Admin cleanup",
    )
    topup_count = int(topup_result["count"]) if topup_result else 0
    order_count = int(order_result["count"]) if order_result else 0
    logger.warning(
        "ADMIN_TXID_CLEANUP admin_id=%s count=%s statuses=%s date_range=older_than_%sd mode=soft_delete",
        0,
        topup_count + order_count,
        {"topups": topup_statuses, "orders": order_statuses},
        days,
    )
    await _log_admin(
        request,
        "txid_cleanup",
        "cleanup",
        None,
        {
            "topups": topup_count,
            "orders": order_count,
            "statuses": {"topups": topup_statuses, "orders": order_statuses},
            "older_than_days": days,
            "mode": "soft_delete",
            "reason": cleanup_reason,
        },
    )
    return RedirectResponse(
        f"/admin/cleanup?message={quote(f'Soft-deleted {topup_count} payment records and {order_count} orders.')}",
        status_code=status.HTTP_303_SEE_OTHER,
    )


@router.get("/coupons", response_class=HTMLResponse, response_model=None)
async def coupons_page(request: Request) -> Any:
    if not _is_admin_session(request):
        return _redirect_login()
    coupons = await _services(request).coupons.list_admin()
    return templates.TemplateResponse(request, "coupons.html", _ctx(request, coupons=coupons))


@router.post("/coupons", response_model=None)
async def coupon_create(
    request: Request,
    code: str = Form(...),
    coupon_type: str = Form(...),
    value: str = Form(...),
    max_uses: str = Form(""),
    per_user_limit: int = Form(1),
    expires_at: str = Form(""),
    min_order_amount: str = Form("0"),
) -> Any:
    await _require_admin(request)
    expiry = datetime.fromisoformat(expires_at) if expires_at else None
    coupon = await _services(request).coupons.create(
        code,
        coupon_type,
        _decimal(value),
        int(max_uses) if max_uses.strip() else None,
        per_user_limit,
        expiry,
        _decimal(min_order_amount),
    )
    await _log_admin(request, "create_coupon", "coupon", coupon["id"])
    return RedirectResponse("/admin/coupons", status_code=status.HTTP_303_SEE_OTHER)


@router.post("/coupons/{coupon_id}/disable", response_model=None)
async def coupon_disable(request: Request, coupon_id: int) -> Any:
    await _require_admin(request)
    await _services(request).coupons.disable(coupon_id)
    await _log_admin(request, "disable_coupon", "coupon", coupon_id)
    return RedirectResponse("/admin/coupons", status_code=status.HTTP_303_SEE_OTHER)


@router.post("/coupons/{coupon_id}/delete", response_model=None)
async def coupon_delete(request: Request, coupon_id: int) -> Any:
    await _require_admin(request)
    await _services(request).db.execute("UPDATE coupons SET is_active = false, updated_at = now() WHERE id = $1", coupon_id)
    await _log_admin(request, "delete_coupon_soft", "coupon", coupon_id)
    return RedirectResponse("/admin/coupons", status_code=status.HTTP_303_SEE_OTHER)


@router.get("/broadcast", response_class=HTMLResponse, response_model=None)
async def broadcast_page(request: Request) -> Any:
    if not _is_admin_session(request):
        return _redirect_login()
    logs = await _services(request).broadcasts.list_logs()
    return templates.TemplateResponse(request, "broadcast.html", _ctx(request, logs=logs))


@router.post("/broadcast", response_model=None)
async def broadcast_create(
    request: Request,
    text: str = Form(...),
    target: str = Form("all"),
    user_ids: str = Form(""),
) -> Any:
    await _require_admin(request)
    ids: list[int] = []
    if target == "selected":
        raw_ids = []
        for item in user_ids.split(","):
            cleaned = item.strip()
            if cleaned.isdigit():
                raw_ids.append(int(cleaned))
        rows = await request.app.state.db.fetch(
            """
            SELECT id FROM users
            WHERE id = ANY($1::bigint[]) OR telegram_id = ANY($1::bigint[])
            """,
            raw_ids,
        )
        ids = [row["id"] for row in rows]
    log_id = await _services(request).broadcasts.create(text=text, target=target, user_ids=ids, admin_id=0)
    await _log_admin(request, "create_broadcast", "broadcast", log_id, {"target": target})
    return RedirectResponse("/admin/broadcast", status_code=status.HTTP_303_SEE_OTHER)


@router.get("/tickets", response_class=HTMLResponse, response_model=None)
async def tickets_page(request: Request, status_filter: str | None = None, ticket_id: int | None = None) -> Any:
    if not _is_admin_session(request):
        return _redirect_login()
    services = _services(request)
    tickets = await services.tickets.admin_list(status_filter or None)
    selected_ticket = await services.tickets.get(ticket_id) if ticket_id else None
    messages = await services.tickets.messages(ticket_id) if ticket_id else []
    return templates.TemplateResponse(
        request,
        "tickets.html",
        _ctx(
            request,
            tickets=tickets,
            selected_ticket=selected_ticket,
            messages=messages,
            status_filter=status_filter or "",
        ),
    )


@router.post("/tickets/{ticket_id}/reply", response_model=None)
async def ticket_reply(request: Request, ticket_id: int, message: str = Form(...)) -> Any:
    await _require_admin(request)
    services = _services(request)
    if not message.strip():
        raise HTTPException(status_code=400, detail="Reply message is required")
    await services.tickets.admin_reply(ticket_id, 0, message)
    ticket = await services.tickets.get(ticket_id)
    if ticket:
        await request.app.state.bot.send_message(
            ticket["telegram_id"],
            "<b>🎧 Support Reply</b>\n\n"
            f"🎧 Ticket ID: <code>{ticket_id}</code>\n\n"
            f"{html.escape(message.strip())}",
        )
    await _log_admin(request, "reply_ticket", "ticket", ticket_id)
    return RedirectResponse(f"/admin/tickets?ticket_id={ticket_id}", status_code=status.HTTP_303_SEE_OTHER)


@router.post("/tickets/{ticket_id}/close", response_model=None)
async def ticket_close(request: Request, ticket_id: int) -> Any:
    await _require_admin(request)
    services = _services(request)
    await services.tickets.close(ticket_id)
    ticket = await services.tickets.get(ticket_id)
    if ticket:
        await request.app.state.bot.send_message(
            ticket["telegram_id"],
            "<b>✅ Support Ticket Closed</b>\n\n"
            f"🎧 Ticket ID: <code>{ticket_id}</code>",
        )
    await _log_admin(request, "close_ticket", "ticket", ticket_id)
    return RedirectResponse(f"/admin/tickets?ticket_id={ticket_id}", status_code=status.HTTP_303_SEE_OTHER)


@router.post("/tickets/{ticket_id}/delete", response_model=None)
async def ticket_delete(request: Request, ticket_id: int, confirm: str = Form("")) -> Any:
    await _require_admin(request)
    ticket = await _services(request).tickets.get(ticket_id)
    if not ticket:
        raise HTTPException(status_code=404, detail="Ticket not found")
    if ticket["status"] != "closed" and confirm != "yes":
        raise HTTPException(status_code=400, detail="Open ticket deletion requires confirmation")
    await _services(request).db.execute("DELETE FROM support_tickets WHERE id = $1", ticket_id)
    await _log_admin(request, "delete_ticket", "ticket", ticket_id, {"status": ticket["status"]})
    return RedirectResponse("/admin/tickets", status_code=status.HTTP_303_SEE_OTHER)


@router.post("/tickets/bulk-delete", response_model=None)
async def tickets_bulk_delete(request: Request) -> Any:
    await _require_admin(request)
    form = await request.form()
    ids = [int(value) for value in form.getlist("selected_ids") if str(value).isdigit()]
    confirm_open = str(form.get("confirm_open", "")) == "yes"
    if not ids:
        return RedirectResponse("/admin/tickets", status_code=status.HTTP_303_SEE_OTHER)
    rows = await _services(request).db.fetch(
        "SELECT id, status FROM support_tickets WHERE id = ANY($1::bigint[])",
        ids,
    )
    allowed = [row["id"] for row in rows if row["status"] == "closed" or confirm_open]
    if allowed:
        await _services(request).db.execute("DELETE FROM support_tickets WHERE id = ANY($1::bigint[])", allowed)
    await _log_admin(request, "bulk_delete_tickets", "ticket", None, {"requested": ids, "deleted": allowed})
    return RedirectResponse("/admin/tickets", status_code=status.HTTP_303_SEE_OTHER)


@router.get("/spin", response_class=HTMLResponse, response_model=None)
async def spin_page(request: Request) -> Any:
    if not _is_admin_session(request):
        return _redirect_login()
    rewards = await _services(request).spin.rewards()
    return templates.TemplateResponse(request, "spin.html", _ctx(request, rewards=rewards))


@router.post("/spin", response_model=None)
async def spin_create(
    request: Request,
    name: str = Form(...),
    reward_type: str = Form(...),
    reward_value: str = Form("0"),
    probability: str = Form("0"),
    daily_limit: int = Form(0),
    cooldown_seconds: int = Form(86400),
    is_active: bool = Form(False),
) -> Any:
    await _require_admin(request)
    reward = await _services(request).spin.create_reward(
        name=name,
        reward_type=reward_type,
        reward_value=reward_value,
        probability=_decimal(probability),
        daily_limit=daily_limit,
        cooldown_seconds=cooldown_seconds,
        is_active=is_active,
    )
    await _log_admin(request, "create_spin_reward", "spin_reward", reward["id"])
    return RedirectResponse("/admin/spin", status_code=status.HTTP_303_SEE_OTHER)


@router.post("/spin/{reward_id}/edit", response_model=None)
async def spin_edit(
    request: Request,
    reward_id: int,
    name: str = Form(...),
    reward_type: str = Form(...),
    reward_value: str = Form("0"),
    probability: str = Form("0"),
    daily_limit: int = Form(0),
    cooldown_seconds: int = Form(86400),
    is_active: bool = Form(False),
) -> Any:
    await _require_admin(request)
    try:
        await _services(request).spin.update_reward(
            reward_id=reward_id,
            name=name,
            reward_type=reward_type,
            reward_value=reward_value,
            probability=_decimal(probability),
            daily_limit=daily_limit,
            cooldown_seconds=cooldown_seconds,
            is_active=is_active,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from None
    await _log_admin(request, "edit_spin_reward", "spin_reward", reward_id)
    return RedirectResponse("/admin/spin", status_code=status.HTTP_303_SEE_OTHER)


@router.post("/spin/{reward_id}/delete", response_model=None)
async def spin_delete(request: Request, reward_id: int) -> Any:
    await _require_admin(request)
    await _services(request).spin.delete_reward(reward_id)
    await _log_admin(request, "delete_spin_reward", "spin_reward", reward_id)
    return RedirectResponse("/admin/spin", status_code=status.HTTP_303_SEE_OTHER)


@router.get("/settings", response_class=HTMLResponse, response_model=None)
async def settings_page(request: Request) -> Any:
    if not _is_admin_session(request):
        return _redirect_login()
    services = _services(request)
    defaults = {
        "store.about_text": (
            "ℹ️ About\n\n"
            "🚀 ASTRO SHOP is a premium digital product delivery platform.\n\n"
            "⚡ Instant Delivery\n"
            "Receive your purchased product automatically after successful order.\n\n"
            "🛡 Secure Payment\n"
            "All manual payment and Add Balance requests are verified by our admin team.\n\n"
            "🎧 24/7 Support\n"
            "Our support team is ready to help with orders and Add Balance requests.\n\n"
            "🔥 Premium Quality\n"
            "We focus on verified digital products and smooth delivery."
        ),
        "store.welcome_text": (
            "<b>🏪 — ASTRO SHOP — 🏪</b>\n"
            "━━━━━━━━━━━━━━━━━━━━\n\n"
            "👋 <b>Welcome, {username}!</b>\n\n"
            "<b>⭐ — SHOP FEATURES — ⭐</b>\n\n"
            "├ 🔑 <b>Premium Digital Products</b>\n"
            "├ ⚡ <b>Instant Delivery 24/7</b>\n"
            "├ 🔒 <b>Secure Payment</b>\n"
            "├ 💸 <b>Best Prices</b>\n"
            "├ 🎁 <b>Referral Rewards</b>\n"
            "└ 🎧 <b>Professional Support</b>\n\n"
            "━━━━━━━━━━━━━━━━━━━━\n\n"
            "🛍 <b>Click Shop Now to Start!</b>"
        ),
        "bot.button.shop": "🛍 Shop Now",
        "bot.button.orders": "📦 My Orders",
        "bot.button.profile": "👤 Profile",
        "bot.button.balance": "💰 Add Balance",
        "bot.button.referral": "🎁 Referral",
        "bot.button.spin": "🎰 Lucky Spin",
        "bot.button.support": "🎫 Support Center",
        "bot.button.about": "ℹ️ About",
        "bot.button.reseller": "🤝 Reseller Dashboard",
        "store.support_text": (
            "📞 Support Center\n\n"
            "Need help with your order or Add Balance request?\n\n"
            "Telegram Support: @YOUR_SUPPORT_USERNAME\n"
            "Live Contact: Available through Telegram\n"
            "Response Time: Usually fast during active hours\n\n"
            "FAQ:\n"
            "• Include your Telegram ID for account issues.\n"
            "• Include your Order ID for product issues.\n"
            "• Include your Payment ID and Transaction ID for payment issues."
        ),
        "referral.bonus": "10.00",
        "referral.rules": "Referral rewards are paid after the referred user completes a qualifying Add Balance request or order. Fake, duplicate, or abusive referrals may be rejected.",
        "bot.payment.screenshot_required": "false",
        **PAYMENT_MESSAGE_DEFAULTS,
    }
    current = {key: await services.app_settings.get(key, default) for key, default in defaults.items()}
    stars_config = await services.stars.config()
    maintenance_enabled = await services.app_settings.maintenance_enabled()
    hidden_keys = {"deposit.minimum_amount", "referral.minimum_deposit"}
    items = [item for item in await services.app_settings.all() if item["key"] not in hidden_keys]
    return templates.TemplateResponse(
        request,
        "settings.html",
        _ctx(request, items=items, current=current, stars=stars_config, maintenance_enabled=maintenance_enabled),
    )


@router.post("/settings/maintenance", response_model=None)
async def maintenance_settings_set(
    request: Request,
    enabled: bool = Form(False),
) -> Any:
    await _require_admin(request)
    services = _services(request)
    await services.app_settings.set_maintenance_enabled(enabled)
    await _log_admin(request, "set_maintenance_mode", "setting", None, {"enabled": enabled})
    return RedirectResponse("/admin/settings", status_code=status.HTTP_303_SEE_OTHER)


@router.post("/settings/telegram-stars", response_model=None)
async def telegram_stars_settings_set(
    request: Request,
    enabled: bool = Form(False),
    per_usd: str = Form(...),
    rounding_mode: str = Form("ceil"),
    min_amount: int = Form(1),
    instruction_text: str = Form(""),
) -> Any:
    await _require_admin(request)
    try:
        config = await _services(request).stars.update_config(
            enabled=enabled,
            per_usd=per_usd,
            rounding_mode=rounding_mode,
            min_amount=min_amount,
            instruction_text=instruction_text,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from None
    await _log_admin(
        request,
        "update_telegram_stars_settings",
        "setting",
        None,
        {
            "enabled": config["enabled"],
            "per_usd": str(config["per_usd"]),
            "rounding_mode": config["rounding_mode"],
            "min_amount": config["min_amount"],
        },
    )
    return RedirectResponse("/admin/settings", status_code=status.HTTP_303_SEE_OTHER)


@router.post("/settings", response_model=None)
async def settings_set(
    request: Request,
    key: str = Form(...),
    value: str = Form(...),
    description: str = Form(""),
) -> Any:
    await _require_admin(request)
    if not key.strip() or len(key) > 120:
        raise HTTPException(status_code=400, detail="Invalid setting key")
    await _services(request).app_settings.set(key.strip(), _json_value(value), description or None)
    await _log_admin(request, "set_setting", "setting", None, {"key": key})
    return RedirectResponse("/admin/settings", status_code=status.HTTP_303_SEE_OTHER)
