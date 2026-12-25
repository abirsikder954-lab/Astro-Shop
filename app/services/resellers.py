from __future__ import annotations

import asyncio
import json
from decimal import Decimal, InvalidOperation
from typing import Any

from app.db.pool import Database
from app.db.records import row_to_dict, rows_to_dicts
from app.services.cache import RedisCache


class ResellerService:
    def __init__(self, db: Database, cache: RedisCache):
        self.db = db
        self.cache = cache

    @staticmethod
    def _as_bool(value: Any) -> bool:
        if isinstance(value, bool):
            return value
        if isinstance(value, str):
            try:
                value = json.loads(value)
            except json.JSONDecodeError:
                pass
        return str(value).strip().casefold() in {"1", "true", "yes", "on"}

    async def enabled(self) -> bool:
        key = self.cache.key("reseller", "enabled")
        cached = await self.cache.get_json(key)
        if cached is not None:
            return bool(cached)
        value = await self.db.fetchval("SELECT value FROM settings WHERE key = 'reseller.enabled'")
        enabled = self._as_bool(value)
        await self.cache.set_json(key, enabled, ttl=15)
        return enabled

    async def set_enabled(self, enabled: bool) -> None:
        await self.db.execute(
            """
            INSERT INTO settings (key, value)
            VALUES ('reseller.enabled', to_jsonb($1::boolean))
            ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value, updated_at = now()
            """,
            bool(enabled),
        )
        await self.cache.delete(self.cache.key("reseller", "enabled"))
        await self.cache.delete_pattern(self.cache.key("reseller", "access", "*"))

    async def can_access_reseller_dashboard(self, user_id: int) -> bool:
        key = self.cache.key("reseller", "access", user_id)
        cached = await self.cache.get_json(key)
        if cached is not None:
            return bool(cached)
        global_enabled, access = await asyncio.gather(
            self.enabled(),
            self.db.fetchrow(
                """
                SELECT u.is_banned AS user_is_banned,
                       COALESCE(ru.is_active, false) AS reseller_is_active,
                       COALESCE(ru.is_banned, false) AS reseller_is_banned
                FROM users u
                LEFT JOIN reseller_users ru ON ru.user_id = u.id
                WHERE u.id = $1
                """,
                user_id,
            ),
        )
        allowed = bool(
            access
            and not access["user_is_banned"]
            and not access["reseller_is_banned"]
            and (access["reseller_is_active"] or global_enabled)
        )
        await self.cache.set_json(key, allowed, ttl=15)
        return allowed

    async def has_access(self, user_id: int) -> bool:
        return await self.can_access_reseller_dashboard(user_id)

    async def should_show_reseller_button(self, user_id: int) -> bool:
        return await self.can_access_reseller_dashboard(user_id)

    async def grant_user(self, user_id: int, note: str = "") -> dict[str, Any]:
        row = await self.db.fetchrow(
            """
            INSERT INTO reseller_users (user_id, is_active, note)
            VALUES ($1, true, $2)
            ON CONFLICT (user_id) DO UPDATE
            SET is_active = true, note = EXCLUDED.note, removed_at = NULL, updated_at = now()
            RETURNING *
            """,
            user_id,
            note.strip() or None,
        )
        await self.invalidate_user(user_id)
        await self.cache.delete_pattern(self.cache.key("reseller", "admin", "users", "*"))
        return dict(row)

    async def set_user_active(self, reseller_user_id: int, is_active: bool) -> dict[str, Any]:
        row = await self.db.fetchrow(
            """
            UPDATE reseller_users
            SET is_active = $2,
                removed_at = CASE WHEN $2 THEN NULL ELSE removed_at END,
                updated_at = now()
            WHERE id = $1
            RETURNING *
            """,
            reseller_user_id,
            bool(is_active),
        )
        if not row:
            raise ValueError("Reseller user not found")
        await self.invalidate_user(int(row["user_id"]))
        await self.cache.delete_pattern(self.cache.key("reseller", "admin", "users", "*"))
        return dict(row)

    async def toggle_user(self, reseller_user_id: int) -> dict[str, Any]:
        row = await self.db.fetchrow("SELECT is_active FROM reseller_users WHERE id = $1", reseller_user_id)
        if not row:
            raise ValueError("Reseller user not found")
        return await self.set_user_active(reseller_user_id, not row["is_active"])

    async def set_user_ban(self, reseller_user_id: int, is_banned: bool, reason: str = "") -> dict[str, Any]:
        row = await self.db.fetchrow(
            """
            UPDATE reseller_users
            SET is_banned = $2,
                banned_at = CASE WHEN $2 THEN now() ELSE NULL END,
                ban_reason = CASE WHEN $2 THEN NULLIF($3, '') ELSE NULL END,
                updated_at = now()
            WHERE id = $1
            RETURNING *
            """,
            reseller_user_id,
            bool(is_banned),
            reason.strip(),
        )
        if not row:
            raise ValueError("Reseller user not found")
        await self.invalidate_user(int(row["user_id"]))
        await self.cache.delete_pattern(self.cache.key("reseller", "admin", "users", "*"))
        return dict(row)

    async def remove_user_access(self, reseller_user_id: int) -> dict[str, Any]:
        async with self.db.transaction() as conn:
            row = await conn.fetchrow(
                """
                UPDATE reseller_users
                SET is_active = false, removed_at = now(), updated_at = now()
                WHERE id = $1
                RETURNING *
                """,
                reseller_user_id,
            )
            if not row:
                raise ValueError("Reseller user not found")
            await conn.execute(
                """
                UPDATE reseller_custom_prices
                SET is_active = false, updated_at = now()
                WHERE reseller_user_id = $1 AND is_active
                """,
                row["user_id"],
            )
        await self.invalidate_user(int(row["user_id"]))
        await self.cache.delete_pattern(self.cache.key("reseller", "admin", "users", "*"))
        await self.cache.delete_pattern(self.cache.key("reseller", "admin", "custom_prices", "*"))
        return dict(row)

    @staticmethod
    def _normalized_price(value: Decimal, label: str = "Custom reseller price") -> Decimal:
        try:
            price = Decimal(str(value)).quantize(Decimal("0.01"))
        except (InvalidOperation, ValueError):
            raise ValueError(f"Invalid {label.lower()}") from None
        if not price.is_finite() or price < 0:
            raise ValueError(f"{label} must be a non-negative amount")
        return price

    async def save_custom_price(
        self,
        *,
        user_id: int,
        product_id: int,
        price: Decimal,
        expires_at: Any = None,
        admin_note: str | None = None,
        is_active: bool = True,
    ) -> dict[str, Any]:
        normalized_price = self._normalized_price(price)
        target = await self.db.fetchrow(
            """
            SELECT EXISTS(SELECT 1 FROM reseller_users WHERE user_id = $1) AS has_reseller,
                   EXISTS(SELECT 1 FROM products WHERE id = $2) AS has_product
            """,
            user_id,
            product_id,
        )
        if not target or not target["has_reseller"]:
            raise ValueError("Reseller user not found")
        if not target["has_product"]:
            raise ValueError("Product not found")
        row = await self.db.fetchrow(
            """
            INSERT INTO reseller_custom_prices (
                reseller_user_id, product_id, custom_price, expires_at, admin_note, is_active
            )
            VALUES ($1, $2, $3, $4, $5, $6)
            ON CONFLICT (reseller_user_id, product_id) DO UPDATE
            SET custom_price = EXCLUDED.custom_price,
                expires_at = EXCLUDED.expires_at,
                admin_note = EXCLUDED.admin_note,
                is_active = EXCLUDED.is_active,
                updated_at = now()
            RETURNING *
            """,
            user_id,
            product_id,
            normalized_price,
            expires_at,
            (admin_note or "").strip() or None,
            bool(is_active),
        )
        await self._invalidate_custom_price(user_id)
        return dict(row)

    async def update_custom_price(
        self,
        custom_price_id: int,
        *,
        price: Decimal,
        expires_at: Any = None,
        admin_note: str | None = None,
        is_active: bool = True,
    ) -> dict[str, Any]:
        normalized_price = self._normalized_price(price)
        row = await self.db.fetchrow(
            """
            UPDATE reseller_custom_prices
            SET custom_price = $2,
                expires_at = $3,
                admin_note = $4,
                is_active = $5,
                updated_at = now()
            WHERE id = $1
            RETURNING *
            """,
            custom_price_id,
            normalized_price,
            expires_at,
            (admin_note or "").strip() or None,
            bool(is_active),
        )
        if not row:
            raise ValueError("Reseller custom price not found")
        await self._invalidate_custom_price(int(row["reseller_user_id"]))
        return dict(row)

    async def custom_price(self, custom_price_id: int) -> dict[str, Any] | None:
        row = await self.db.fetchrow(
            """
            SELECT rcp.*, u.telegram_id, u.username, p.name AS product_name,
                   p.variant_name, p.duration_days, p.price AS normal_price,
                   rp.reseller_price AS default_reseller_price
            FROM reseller_custom_prices rcp
            JOIN users u ON u.id = rcp.reseller_user_id
            JOIN products p ON p.id = rcp.product_id
            LEFT JOIN reseller_prices rp ON rp.product_id = p.id AND rp.is_active
            WHERE rcp.id = $1
            """,
            custom_price_id,
        )
        return row_to_dict(row)

    async def custom_prices_page(self, page: int = 1, page_size: int = 20) -> dict[str, Any]:
        page = max(1, int(page))
        page_size = max(10, min(int(page_size), 100))
        cache_key = self.cache.key("reseller", "admin", "custom_prices", page, page_size)
        cached = await self.cache.get_json(cache_key)
        if cached is not None:
            return cached
        total_value, rows = await asyncio.gather(
            self.db.fetchval("SELECT COUNT(*)::int FROM reseller_custom_prices"),
            self.db.fetch(
                """
                SELECT rcp.*, u.telegram_id, u.username, u.first_name,
                       p.name AS product_name, p.variant_name, p.duration_days,
                       p.price AS normal_price, rp.reseller_price AS default_reseller_price
                FROM reseller_custom_prices rcp
                JOIN users u ON u.id = rcp.reseller_user_id
                JOIN products p ON p.id = rcp.product_id
                LEFT JOIN reseller_prices rp ON rp.product_id = p.id AND rp.is_active
                ORDER BY rcp.created_at DESC, rcp.id DESC
                LIMIT $1 OFFSET $2
                """,
                page_size,
                (page - 1) * page_size,
            ),
        )
        total = int(total_value or 0)
        result = {
            "items": rows_to_dicts(rows),
            "total": total,
            "page": page,
            "pages": max(1, (total + page_size - 1) // page_size),
        }
        await self.cache.set_json(cache_key, result, ttl=10)
        return result

    async def toggle_custom_price(self, custom_price_id: int) -> dict[str, Any]:
        row = await self.db.fetchrow(
            """
            UPDATE reseller_custom_prices
            SET is_active = NOT is_active, updated_at = now()
            WHERE id = $1
            RETURNING *
            """,
            custom_price_id,
        )
        if not row:
            raise ValueError("Reseller custom price not found")
        await self._invalidate_custom_price(int(row["reseller_user_id"]))
        return dict(row)

    async def delete_custom_price(self, custom_price_id: int) -> dict[str, Any]:
        row = await self.db.fetchrow(
            "DELETE FROM reseller_custom_prices WHERE id = $1 RETURNING *",
            custom_price_id,
        )
        if not row:
            raise ValueError("Reseller custom price not found")
        await self._invalidate_custom_price(int(row["reseller_user_id"]))
        return dict(row)

    async def _invalidate_custom_price(self, user_id: int) -> None:
        await self.cache.delete_pattern(self.cache.key("reseller", "plans", user_id, "*"))
        await self.cache.delete_pattern(self.cache.key("reseller", "product", user_id, "*"))
        await self.cache.delete(self.cache.key("reseller", "dashboard", user_id))
        await self.cache.delete_pattern(self.cache.key("reseller", "admin", "custom_prices", "*"))

    async def users_page(
        self,
        page: int = 1,
        page_size: int = 20,
        banned: bool | None = None,
    ) -> dict[str, Any]:
        page = max(1, int(page))
        page_size = max(10, min(int(page_size), 100))
        cache_key = self.cache.key("reseller", "admin", "users", page, page_size, banned)
        cached = await self.cache.get_json(cache_key)
        if cached is not None:
            return cached
        total_value, rows = await asyncio.gather(
            self.db.fetchval(
                "SELECT COUNT(*)::int FROM reseller_users WHERE $1::boolean IS NULL OR is_banned = $1",
                banned,
            ),
            self.db.fetch(
                """
                SELECT ru.*, u.telegram_id, u.username, u.first_name
                FROM reseller_users ru
                JOIN users u ON u.id = ru.user_id
                WHERE $1::boolean IS NULL OR ru.is_banned = $1
                ORDER BY ru.created_at DESC
                LIMIT $2 OFFSET $3
                """,
                banned,
                page_size,
                (page - 1) * page_size,
            ),
        )
        total = int(total_value or 0)
        result = {
            "items": rows_to_dicts(rows),
            "total": total,
            "page": page,
            "pages": max(1, (total + page_size - 1) // page_size),
        }
        await self.cache.set_json(cache_key, result, ttl=10)
        return result

    async def save_price(self, product_id: int, price: Decimal, is_active: bool = True) -> dict[str, Any]:
        normalized_price = self._normalized_price(price, "Reseller price")
        if not await self.db.fetchval("SELECT EXISTS(SELECT 1 FROM products WHERE id = $1)", product_id):
            raise ValueError("Product not found")
        row = await self.db.fetchrow(
            """
            INSERT INTO reseller_prices (product_id, reseller_price, is_active)
            VALUES ($1, $2, $3)
            ON CONFLICT (product_id) DO UPDATE
            SET reseller_price = EXCLUDED.reseller_price,
                is_active = EXCLUDED.is_active,
                updated_at = now()
            RETURNING *
            """,
            product_id,
            normalized_price,
            bool(is_active),
        )
        await self.invalidate_products()
        await self.cache.delete_pattern(self.cache.key("reseller", "admin", "prices", "*"))
        await self.cache.delete_pattern(self.cache.key("reseller", "admin", "custom_prices", "*"))
        return dict(row)

    async def toggle_price(self, reseller_price_id: int) -> dict[str, Any]:
        row = await self.db.fetchrow(
            """
            UPDATE reseller_prices
            SET is_active = NOT is_active, updated_at = now()
            WHERE id = $1
            RETURNING *
            """,
            reseller_price_id,
        )
        if not row:
            raise ValueError("Reseller price not found")
        await self.invalidate_products()
        await self.cache.delete_pattern(self.cache.key("reseller", "admin", "prices", "*"))
        await self.cache.delete_pattern(self.cache.key("reseller", "admin", "custom_prices", "*"))
        return dict(row)

    async def prices_page(self, page: int = 1, page_size: int = 30) -> dict[str, Any]:
        page = max(1, int(page))
        page_size = max(10, min(int(page_size), 100))
        cache_key = self.cache.key("reseller", "admin", "prices", page, page_size)
        cached = await self.cache.get_json(cache_key)
        if cached is not None:
            return cached
        total_value, rows = await asyncio.gather(
            self.db.fetchval("SELECT COUNT(*)::int FROM reseller_prices"),
            self.db.fetch(
                """
                SELECT rp.*, p.name AS product_name, p.variant_name, p.duration_days,
                       p.price AS normal_price, p.is_active AS product_active
                FROM reseller_prices rp
                JOIN products p ON p.id = rp.product_id
                ORDER BY p.name, p.sort_order, p.duration_days, p.id
                LIMIT $1 OFFSET $2
                """,
                page_size,
                (page - 1) * page_size,
            ),
        )
        total = int(total_value or 0)
        result = {
            "items": rows_to_dicts(rows),
            "total": total,
            "page": page,
            "pages": max(1, (total + page_size - 1) // page_size),
        }
        await self.cache.set_json(cache_key, result, ttl=10)
        return result

    async def product_page(self, user_id: int, page: int = 1, page_size: int = 30) -> dict[str, Any]:
        if not await self.can_access_reseller_dashboard(user_id):
            raise PermissionError("Reseller dashboard is unavailable")
        page = max(1, int(page))
        page_size = max(4, min(int(page_size), 30))
        key = self.cache.key("reseller", "products", page, page_size)
        cached = await self.cache.get_json(key)
        if cached is not None:
            return cached
        rows = await self.db.fetch(
            """
            WITH grouped AS (
                SELECT DISTINCT ON (lower(btrim(p.name)))
                       p.id, p.name, p.image_url, p.description
                FROM products p
                WHERE p.is_active
                ORDER BY lower(btrim(p.name)), p.sort_order, p.duration_days, p.price, p.id
            )
            SELECT grouped.*, COUNT(*) OVER()::int AS total_count
            FROM grouped
            ORDER BY lower(btrim(name)), id
            LIMIT $1 OFFSET $2
            """,
            page_size,
            (page - 1) * page_size,
        )
        total = int(rows[0]["total_count"]) if rows else 0
        items = rows_to_dicts(rows)
        for item in items:
            item.pop("total_count", None)
        result = {
            "items": items,
            "total": total,
            "page": page,
            "pages": max(1, (total + page_size - 1) // page_size),
        }
        await self.cache.set_json(key, result, ttl=15)
        return result

    async def plans_for_product(self, user_id: int, product_id: int) -> list[dict[str, Any]]:
        if not await self.can_access_reseller_dashboard(user_id):
            raise PermissionError("Reseller dashboard is unavailable")
        key = self.cache.key("reseller", "plans", user_id, product_id)
        cached = await self.cache.get_json(key)
        if cached is not None:
            return cached
        rows = await self.db.fetch(
            """
            WITH selected AS (
                SELECT lower(btrim(name)) AS group_name
                FROM products
                WHERE id = $1 AND is_active
            )
            SELECT p.*, COALESCE(rcp.custom_price, rp.reseller_price, p.price) AS price,
                   (rcp.custom_price IS NOT NULL) AS has_custom_reseller_price,
                   (rp.reseller_price IS NOT NULL) AS has_reseller_price,
                   CASE WHEN p.ranger_plan_id IS NOT NULL THEN ranger_available(p.ranger_plan_id)
                        ELSE COUNT(s.id) FILTER (WHERE s.status = 'available')::int END AS stock_count
            FROM products p
            JOIN selected selected_product ON selected_product.group_name = lower(btrim(p.name))
            LEFT JOIN reseller_prices rp
              ON rp.product_id = p.id AND rp.is_active
            LEFT JOIN reseller_custom_prices rcp
              ON rcp.reseller_user_id = $2
             AND rcp.product_id = p.id
             AND rcp.is_active
             AND (rcp.expires_at IS NULL OR rcp.expires_at > now())
             AND EXISTS (
               SELECT 1 FROM reseller_users custom_ru
               WHERE custom_ru.user_id = $2
                 AND custom_ru.is_active
                 AND NOT custom_ru.is_banned
             )
            LEFT JOIN stock_items s ON s.product_id = p.id
            WHERE p.is_active
            GROUP BY p.id, rp.reseller_price, rcp.custom_price
            ORDER BY p.sort_order, p.duration_days, p.price, p.id
            """,
            product_id,
            user_id,
        )
        result = rows_to_dicts(rows)
        aliases: dict[str, Any] = {key: result}
        for item in result:
            aliases[self.cache.key("reseller", "plans", user_id, item["id"])] = result
            aliases[self.cache.key("reseller", "product", user_id, item["id"])] = item
        await self.cache.set_json_many(aliases, ttl=15)
        return result

    async def product(self, user_id: int, product_id: int) -> dict[str, Any] | None:
        if not await self.can_access_reseller_dashboard(user_id):
            raise PermissionError("Reseller dashboard is unavailable")
        cache_key = self.cache.key("reseller", "product", user_id, product_id)
        cached = await self.cache.get_json(cache_key)
        if cached is not None:
            return cached
        row = await self.db.fetchrow(
            """
            SELECT p.*, COALESCE(rcp.custom_price, rp.reseller_price, p.price) AS price,
                   (rcp.custom_price IS NOT NULL) AS has_custom_reseller_price,
                   (rp.reseller_price IS NOT NULL) AS has_reseller_price,
                   CASE WHEN p.ranger_plan_id IS NOT NULL THEN ranger_available(p.ranger_plan_id)
                        ELSE COUNT(s.id) FILTER (WHERE s.status = 'available')::int END AS stock_count
            FROM products p
            LEFT JOIN reseller_prices rp
              ON rp.product_id = p.id AND rp.is_active
            LEFT JOIN reseller_custom_prices rcp
              ON rcp.reseller_user_id = $2
             AND rcp.product_id = p.id
             AND rcp.is_active
             AND (rcp.expires_at IS NULL OR rcp.expires_at > now())
             AND EXISTS (
               SELECT 1 FROM reseller_users custom_ru
               WHERE custom_ru.user_id = $2
                 AND custom_ru.is_active
                 AND NOT custom_ru.is_banned
             )
            LEFT JOIN stock_items s ON s.product_id = p.id
            WHERE p.id = $1 AND p.is_active
            GROUP BY p.id, rp.reseller_price, rcp.custom_price
            """,
            product_id,
            user_id,
        )
        product = row_to_dict(row)
        if product:
            await self.cache.set_json(cache_key, product, ttl=15)
        return product

    async def validate_price(self, conn: Any, user_id: int, product_id: int) -> Decimal:
        row = await conn.fetchrow(
            """
            SELECT u.is_banned AS user_is_banned,
                   COALESCE(ru.is_active, false) AS reseller_is_active,
                   COALESCE(ru.is_banned, false) AS reseller_is_banned,
                   COALESCE(
                     (SELECT lower(trim(both '"' from value::text)) IN ('true','1','yes','on')
                      FROM settings WHERE key = 'reseller.enabled'),
                     false
                   ) AS global_enabled,
                   (
                     SELECT COALESCE(rcp.custom_price, rp.reseller_price, p.price)
                     FROM products p
                     LEFT JOIN reseller_prices rp
                       ON rp.product_id = p.id AND rp.is_active
                     LEFT JOIN reseller_custom_prices rcp
                       ON rcp.reseller_user_id = $1
                      AND rcp.product_id = p.id
                      AND rcp.is_active
                      AND (rcp.expires_at IS NULL OR rcp.expires_at > now())
                      AND COALESCE(ru.is_active, false)
                     WHERE p.id = $2 AND p.is_active
                   ) AS effective_price
            FROM users u
            LEFT JOIN reseller_users ru ON ru.user_id = u.id
            WHERE u.id = $1
            """,
            user_id,
            product_id,
        )
        if not row or row["user_is_banned"] or row["reseller_is_banned"]:
            raise ValueError("RESELLER_ACCESS_DENIED")
        if not row["reseller_is_active"] and not row["global_enabled"]:
            raise ValueError("RESELLER_DISABLED")
        if row["effective_price"] is None:
            raise ValueError("RESELLER_PRICE_UNAVAILABLE")
        return Decimal(str(row["effective_price"])).quantize(Decimal("0.01"))

    async def dashboard_summary(self, user_id: int) -> dict[str, Any]:
        if not await self.can_access_reseller_dashboard(user_id):
            raise PermissionError("Reseller dashboard is unavailable")
        key = self.cache.key("reseller", "dashboard", user_id)
        cached = await self.cache.get_json(key)
        if cached is not None:
            return cached
        row = await self.db.fetchrow(
            """
            SELECT u.id AS user_id, u.telegram_id, u.username, u.first_name, u.balance,
                   COUNT(o.id)::int AS all_time_order_count,
                   COALESCE(SUM(o.total_amount) FILTER (
                     WHERE o.status IN ('completed', 'approved')
                   ), 0)::numeric AS all_time_purchase_total,
                   COUNT(o.id) FILTER (
                     WHERE o.created_at >= date_trunc('month', now())
                   )::int AS monthly_order_count,
                   COALESCE(SUM(o.total_amount) FILTER (
                     WHERE o.status IN ('completed', 'approved')
                       AND o.created_at >= date_trunc('month', now())
                   ), 0)::numeric AS monthly_purchase_total,
                   (
                     SELECT COUNT(*)::int
                     FROM products p
                     WHERE p.is_active
                       AND (
                         EXISTS (
                           SELECT 1 FROM reseller_custom_prices rcp
                           WHERE rcp.reseller_user_id = $1
                             AND rcp.product_id = p.id
                             AND rcp.is_active
                             AND (rcp.expires_at IS NULL OR rcp.expires_at > now())
                             AND EXISTS (
                               SELECT 1 FROM reseller_users custom_ru
                               WHERE custom_ru.user_id = $1
                                 AND custom_ru.is_active
                                 AND NOT custom_ru.is_banned
                             )
                         )
                         OR EXISTS (
                           SELECT 1 FROM reseller_prices rp
                           WHERE rp.product_id = p.id AND rp.is_active
                         )
                       )
                   ) AS active_reseller_price_count
            FROM users u
            LEFT JOIN orders o ON o.user_id = u.id
              AND o.order_source = 'reseller'
              AND o.deleted_at IS NULL
            WHERE u.id = $1
            GROUP BY u.id
            """,
            user_id,
        )
        if not row:
            raise PermissionError("Reseller dashboard is unavailable")
        result = dict(row)
        await self.cache.set_json(key, result, ttl=15)
        return result

    async def orders_page(self, user_id: int, page: int = 1, page_size: int = 5) -> dict[str, Any]:
        if not await self.can_access_reseller_dashboard(user_id):
            raise PermissionError("Reseller dashboard is unavailable")
        page = max(1, int(page))
        page_size = max(3, min(int(page_size), 10))
        total_value, rows = await asyncio.gather(
            self.db.fetchval(
                """
                SELECT COUNT(*)::int FROM orders
                WHERE user_id = $1 AND order_source = 'reseller' AND deleted_at IS NULL
                """,
                user_id,
            ),
            self.db.fetch(
                """
                SELECT o.id, o.total_amount, o.status, o.quantity, o.created_at,
                       o.delivered_payload, p.name AS product_name,
                       p.variant_name, p.duration_days
                FROM orders o
                JOIN products p ON p.id = o.product_id
                WHERE o.user_id = $1
                  AND o.order_source = 'reseller'
                  AND o.deleted_at IS NULL
                ORDER BY o.created_at DESC
                LIMIT $2 OFFSET $3
                """,
                user_id,
                page_size,
                (page - 1) * page_size,
            ),
        )
        total = int(total_value or 0)
        return {
            "items": rows_to_dicts(rows),
            "total": total,
            "page": page,
            "pages": max(1, (total + page_size - 1) // page_size),
        }

    async def invalidate_products(self) -> None:
        await self.cache.delete_pattern(self.cache.key("reseller", "products", "*"))
        await self.cache.delete_pattern(self.cache.key("reseller", "plans", "*"))
        await self.cache.delete_pattern(self.cache.key("reseller", "product", "*"))
        await self.cache.delete_pattern(self.cache.key("reseller", "dashboard", "*"))

    async def invalidate_user(self, user_id: int) -> None:
        await self.cache.delete(
            self.cache.key("reseller", "access", user_id),
            self.cache.key("reseller", "dashboard", user_id),
        )
        await self.cache.delete_pattern(self.cache.key("reseller", "plans", user_id, "*"))
        await self.cache.delete_pattern(self.cache.key("reseller", "product", user_id, "*"))
