from __future__ import annotations

import re
from decimal import Decimal
from typing import Any

from app.db.pool import Database
from app.db.records import row_to_dict, rows_to_dicts
from app.services.cache import RedisCache


class ProductService:
    def __init__(self, db: Database, cache: RedisCache):
        self.db = db
        self.cache = cache

    async def _invalidate_products(self) -> None:
        await self.cache.delete(self.cache.key("categories"))
        await self.cache.delete_pattern(self.cache.key("products", "*"))
        await self.cache.delete_pattern(self.cache.key("reseller", "products", "*"))
        await self.cache.delete_pattern(self.cache.key("reseller", "plans", "*"))
        await self.cache.delete_pattern(self.cache.key("reseller", "product", "*"))
        await self.cache.delete_pattern(self.cache.key("reseller", "dashboard", "*"))
        await self.cache.delete_pattern(self.cache.key("reseller", "admin", "prices", "*"))
        await self.cache.delete_pattern(self.cache.key("reseller", "admin", "custom_prices", "*"))
        await self.cache.delete(self.cache.key("admin", "overview"))

    @staticmethod
    def _slug(value: str, fallback: str) -> str:
        source = (value or fallback).strip().lower()
        slug = re.sub(r"[^a-z0-9]+", "-", source).strip("-")
        return slug or "item"

    async def _unique_slug(self, table: str, slug: str, exclude_id: int | None = None) -> str:
        if table not in {"categories", "products"}:
            raise ValueError("Invalid slug table")
        base = slug
        candidate = base
        counter = 2
        while True:
            if exclude_id is None:
                exists = await self.db.fetchval(f"SELECT 1 FROM {table} WHERE slug = $1", candidate)
            else:
                exists = await self.db.fetchval(f"SELECT 1 FROM {table} WHERE slug = $1 AND id <> $2", candidate, exclude_id)
            if not exists:
                return candidate
            candidate = f"{base}-{counter}"
            counter += 1

    async def categories(self) -> list[dict[str, Any]]:
        cache_key = self.cache.key("categories")
        cached = await self.cache.get_json(cache_key)
        if cached is not None:
            return cached
        rows = await self.db.fetch(
            """
            SELECT c.*,
                   COUNT(p.id) FILTER (WHERE p.is_active)::int AS product_count
            FROM categories c
            LEFT JOIN products p ON p.category_id = c.id
            WHERE c.is_active
            GROUP BY c.id
            ORDER BY c.sort_order, c.name
            """
        )
        items = rows_to_dicts(rows)
        await self.cache.set_json(cache_key, items, ttl=300)
        return items

    async def list_products(self, category_id: int | None = None, include_inactive: bool = False) -> list[dict[str, Any]]:
        cache_key = None
        if not include_inactive:
            cache_key = self.cache.key("products", "category", category_id if category_id is not None else "all")
            cached = await self.cache.get_json(cache_key)
            if cached is not None:
                return cached
        conditions: list[str] = []
        args: list[Any] = []
        if category_id is not None:
            args.append(category_id)
            conditions.append(f"p.category_id = ${len(args)}")
        if not include_inactive:
            conditions.append("p.is_active")
        where_clause = f"WHERE {' AND '.join(conditions)}" if conditions else ""
        rows = await self.db.fetch(
            f"""
            SELECT p.*, c.name AS category_name,
                   CASE WHEN p.ranger_plan_id IS NOT NULL THEN ranger_available(p.ranger_plan_id) ELSE COALESCE(stock.stock_count, 0)::int END AS stock_count
            FROM products p
            LEFT JOIN categories c ON c.id = p.category_id
            LEFT JOIN LATERAL (
                SELECT COUNT(*)::int AS stock_count
                FROM stock_items s
                WHERE s.product_id = p.id AND s.status = 'available'
            ) stock ON true
            {where_clause}
            ORDER BY p.created_at DESC
            """,
            *args,
        )
        items = rows_to_dicts(rows)
        if cache_key:
            await self.cache.set_json(cache_key, items, ttl=20)
        return items

    async def search(self, query: str, limit: int = 20) -> list[dict[str, Any]]:
        q = query.strip()
        cache_key = self.cache.key("products", "search", q.lower(), limit)
        cached = await self.cache.get_json(cache_key)
        if cached is not None:
            return cached
        rows = await self.db.fetch(
            """
            SELECT p.*, c.name AS category_name,
                   CASE WHEN p.ranger_plan_id IS NOT NULL THEN ranger_available(p.ranger_plan_id) ELSE COALESCE(stock.stock_count, 0)::int END AS stock_count
            FROM products p
            LEFT JOIN categories c ON c.id = p.category_id
            LEFT JOIN LATERAL (
                SELECT COUNT(*)::int AS stock_count
                FROM stock_items s
                WHERE s.product_id = p.id AND s.status = 'available'
            ) stock ON true
            WHERE p.is_active
              AND (p.name ILIKE $1 OR p.description ILIKE $1 OR p.slug ILIKE $1)
            ORDER BY p.name
            LIMIT $2
            """,
            f"%{q}%",
            limit,
        )
        items = rows_to_dicts(rows)
        await self.cache.set_json(cache_key, items, ttl=20)
        return items

    async def detail(self, product_id: int, user_id: int | None = None) -> dict[str, Any] | None:
        cache_key = self.cache.key("products", "detail", product_id)
        cached = await self.cache.get_json(cache_key)
        product = cached
        if product is None:
            row = await self.db.fetchrow(
                """
                SELECT p.*, c.name AS category_name,
                       CASE WHEN p.ranger_plan_id IS NOT NULL THEN ranger_available(p.ranger_plan_id) ELSE COALESCE(stock.stock_count, 0)::int END AS stock_count,
                       COALESCE(reviews.rating_avg, 0)::numeric(3,2) AS rating_avg,
                       COALESCE(reviews.review_count, 0)::int AS review_count
                FROM products p
                LEFT JOIN categories c ON c.id = p.category_id
                LEFT JOIN LATERAL (
                    SELECT COUNT(*)::int AS stock_count
                    FROM stock_items s
                    WHERE s.product_id = p.id AND s.status = 'available'
                ) stock ON true
                LEFT JOIN LATERAL (
                    SELECT AVG(r.rating)::numeric(3,2) AS rating_avg,
                           COUNT(*)::int AS review_count
                    FROM product_reviews r
                    WHERE r.product_id = p.id AND r.is_visible
                ) reviews ON true
                WHERE p.id = $1 AND p.is_active
                """,
                product_id,
            )
            product = row_to_dict(row)
            if product:
                await self.cache.set_json(cache_key, product, ttl=60)
        if product and user_id is not None:
            custom_key = self.cache.key("custom_price", user_id, product_id)
            custom_price = await self.cache.get_json(custom_key)
            if custom_price is None:
                value = await self.db.fetchval(
                    """
                    SELECT price
                    FROM custom_prices
                    WHERE user_id = $1
                      AND product_id = $2
                      AND is_active
                      AND (expires_at IS NULL OR expires_at > now())
                    LIMIT 1
                    """,
                    user_id,
                    product_id,
                )
                custom_price = {"price": str(value)} if value is not None else {"price": None}
                await self.cache.set_json(custom_key, custom_price, ttl=10)
            product = dict(product)
            product["base_price"] = product["price"]
            if custom_price.get("price") is not None:
                product["price"] = custom_price["price"]
        return product

    async def plans_for_product(self, product_id: int, user_id: int | None = None) -> list[dict[str, Any]]:
        scope = "public" if user_id is None else f"user-{user_id}"
        cache_key = self.cache.key(
            "products",
            "plans",
            product_id,
            scope,
        )
        cached = await self.cache.get_json(cache_key)
        if cached is not None:
            return cached
        rows = await self.db.fetch(
            """
            WITH selected AS (
                SELECT name
                FROM products
                WHERE id = $1 AND is_active
            )
            SELECT p.*, c.name AS category_name,
                   p.price AS base_price,
                   COALESCE(custom_price.price, p.price) AS effective_price,
                   CASE WHEN p.ranger_plan_id IS NOT NULL THEN ranger_available(p.ranger_plan_id) ELSE COALESCE(stock.stock_count, 0)::int END AS stock_count
            FROM products p
            JOIN selected selected_product ON lower(btrim(selected_product.name)) = lower(btrim(p.name))
            LEFT JOIN categories c ON c.id = p.category_id
            LEFT JOIN LATERAL (
                SELECT COUNT(*)::int AS stock_count
                FROM stock_items s
                WHERE s.product_id = p.id AND s.status = 'available'
            ) stock ON true
            LEFT JOIN LATERAL (
                SELECT cp.price
                FROM custom_prices cp
                WHERE cp.product_id = p.id
                  AND cp.user_id = $2
                  AND cp.is_active
                  AND (cp.expires_at IS NULL OR cp.expires_at > now())
                LIMIT 1
            ) custom_price ON true
            WHERE p.is_active
            ORDER BY p.sort_order, p.duration_days, p.price, p.id
            """,
            product_id,
            user_id,
        )
        items = rows_to_dicts(rows)
        for item in items:
            item["price"] = item.pop("effective_price")
        ttl = 10 if user_id is not None else 20
        aliases = {
            self.cache.key("products", "plans", item["id"], scope): items
            for item in items
        }
        aliases[cache_key] = items
        await self.cache.set_json_many(aliases, ttl=ttl)
        return items

    async def reviews(self, product_id: int, limit: int = 5) -> list[dict[str, Any]]:
        rows = await self.db.fetch(
            """
            SELECT r.*, u.username, u.first_name
            FROM product_reviews r
            JOIN users u ON u.id = r.user_id
            WHERE r.product_id = $1 AND r.is_visible
            ORDER BY r.created_at DESC
            LIMIT $2
            """,
            product_id,
            limit,
        )
        return rows_to_dicts(rows)

    async def create_category(self, name: str, slug: str, description: str | None = None) -> dict[str, Any]:
        clean_slug = await self._unique_slug("categories", self._slug(slug, name))
        row = await self.db.fetchrow(
            """
            INSERT INTO categories (name, slug, description)
            VALUES ($1, $2, $3)
            RETURNING *
            """,
            name,
            clean_slug,
            description,
        )
        await self._invalidate_products()
        return dict(row)

    async def create_product(
        self,
        category_id: int | None,
        name: str,
        slug: str,
        image_url: str | None,
        description: str,
        price: Decimal,
        duration_days: int = 30,
        low_stock_threshold: int = 3,
    ) -> dict[str, Any]:
        clean_slug = await self._unique_slug("products", self._slug(slug, name))
        duration_days = max(1, int(duration_days))
        low_stock_threshold = max(0, int(low_stock_threshold))
        row = await self.db.fetchrow(
            """
            INSERT INTO products (category_id, name, slug, image_url, description, price, duration_days, low_stock_threshold)
            VALUES ($1, $2, $3, $4, $5, $6, $7, $8)
            RETURNING *
            """,
            category_id,
            name,
            clean_slug,
            (image_url or "").strip() or None,
            description,
            price,
            duration_days,
            low_stock_threshold,
        )
        await self._invalidate_products()
        return dict(row)

    async def create_variant(
        self,
        base_product_id: int,
        price: Decimal,
        duration_days: int,
        is_active: bool = True,
        low_stock_threshold: int | None = None,
        variant_name: str | None = None,
        old_price: Decimal | None = None,
        sort_order: int = 100,
    ) -> dict[str, Any]:
        base = await self.db.fetchrow("SELECT * FROM products WHERE id = $1", base_product_id)
        if not base:
            raise ValueError("Product not found")
        duration_days = max(1, int(duration_days))
        threshold = int(low_stock_threshold if low_stock_threshold is not None else base["low_stock_threshold"])
        threshold = max(0, threshold)
        slug_base = f"{base['slug']}-{duration_days}d"
        clean_slug = await self._unique_slug("products", self._slug(slug_base, f"{base['name']}-{duration_days}d"))
        row = await self.db.fetchrow(
            """
            INSERT INTO products (
                category_id, name, slug, image_url, description, price, duration_days,
                is_active, low_stock_threshold, metadata, variant_name, old_price, sort_order
            )
            VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, COALESCE($10, '{}'::jsonb), $11, $12, $13)
            RETURNING *
            """,
            base["category_id"],
            base["name"],
            clean_slug,
            base["image_url"],
            base["description"],
            price,
            duration_days,
            bool(is_active),
            threshold,
            base["metadata"],
            (variant_name or "").strip() or None,
            old_price,
            int(sort_order),
        )
        await self._invalidate_products()
        return dict(row)

    async def update_product(self, product_id: int, **fields: Any) -> dict[str, Any]:
        allowed = {
            "category_id",
            "name",
            "slug",
            "image_url",
            "description",
            "price",
            "duration_days",
            "is_active",
            "low_stock_threshold",
            "variant_name",
            "old_price",
            "sort_order",
            "ranger_plan_id",
        }
        nullable_fields = {"category_id", "old_price", "ranger_plan_id"}
        updates = {
            key: value
            for key, value in fields.items()
            if key in allowed and (value is not None or key in nullable_fields)
        }
        if "slug" in updates:
            fallback_name = str(updates.get("name") or "")
            updates["slug"] = await self._unique_slug("products", self._slug(str(updates["slug"]), fallback_name), product_id)
        if "image_url" in updates:
            updates["image_url"] = str(updates["image_url"]).strip() or None
        if "duration_days" in updates:
            updates["duration_days"] = max(1, int(updates["duration_days"]))
        if "low_stock_threshold" in updates:
            updates["low_stock_threshold"] = max(0, int(updates["low_stock_threshold"]))
        if "variant_name" in updates:
            updates["variant_name"] = str(updates["variant_name"]).strip() or None
        if "sort_order" in updates:
            updates["sort_order"] = int(updates["sort_order"])
        if "ranger_plan_id" in updates:
            raw_plan = str(updates["ranger_plan_id"] or "").strip()
            plan_id = int(raw_plan) if raw_plan else None
            if plan_id is not None and plan_id <= 0:
                raise ValueError("Ranger Plan ID must be a positive integer")
            current = await self.db.fetchrow("SELECT ranger_plan_id FROM products WHERE id=$1", product_id)
            if not current or current["ranger_plan_id"] == plan_id:
                updates.pop("ranger_plan_id")  # unchanged
            elif plan_id is None:
                updates["ranger_plan_id"] = None
            else:
                supplier_product = await self.db.fetchval(
                    "SELECT supplier_product_id FROM supplier_plans WHERE plan_id=$1 AND is_listed", plan_id
                )
                if supplier_product is None:
                    raise ValueError("Unknown Plan ID. Open Supplier API, load the catalog, then connect.")
                if await self.db.fetchval(
                    "SELECT 1 FROM products WHERE ranger_plan_id=$1 AND is_active AND id<>$2", plan_id, product_id
                ):
                    raise ValueError("This Plan ID is already connected to another package")
                updates["ranger_plan_id"] = plan_id
                updates["ranger_product_id"] = supplier_product
        if updates.get("is_active") and "ranger_plan_id" not in updates and await self.db.fetchval(
            """SELECT 1 FROM products a JOIN products b ON b.ranger_plan_id = a.ranger_plan_id
               AND b.id <> a.id AND b.is_active WHERE a.id = $1 AND NOT a.is_active""", product_id
        ):
            raise ValueError("Its supplier Plan ID is now used by another package. Clear the Plan ID first.")
        if not updates:
            existing = await self.db.fetchrow("SELECT * FROM products WHERE id = $1", product_id)
            if not existing:
                raise ValueError("Product not found")
            return dict(existing)
        assignments = ", ".join(f"{key} = ${idx}" for idx, key in enumerate(updates, start=2))
        values = list(updates.values())
        row = await self.db.fetchrow(
            f"UPDATE products SET {assignments}, updated_at = now() WHERE id = $1 RETURNING *",
            product_id,
            *values,
        )
        if not row:
            raise ValueError("Product not found")
        await self._invalidate_products()
        return dict(row)

    async def delete_product(self, product_id: int) -> None:
        await self.db.execute("UPDATE products SET is_active = false, updated_at = now() WHERE id = $1", product_id)
        await self._invalidate_products()

    async def add_stock(self, product_id: int, payloads: list[str]) -> int:
        result = await self.add_stock_report(product_id, payloads)
        return int(result["added"])

    async def add_stock_report(self, product_id: int, payloads: list[str]) -> dict[str, int]:
        unique_payloads: list[str] = []
        seen: set[str] = set()
        skipped = 0
        for raw in payloads:
            payload = raw.strip()
            if not payload:
                continue
            if payload in seen:
                skipped += 1
                continue
            seen.add(payload)
            unique_payloads.append(payload)
        if not unique_payloads:
            available = await self.db.fetchval(
                "SELECT COUNT(*)::int FROM stock_items WHERE product_id = $1 AND status = 'available'",
                product_id,
            )
            return {"added": 0, "skipped": skipped, "available": int(available or 0)}

        async with self.db.transaction() as conn:
            product_exists = await conn.fetchval(
                "SELECT id FROM products WHERE id = $1 FOR UPDATE",
                product_id,
            )
            if not product_exists:
                raise ValueError("Product not found")
            await conn.execute("SELECT pg_advisory_xact_lock($1::bigint)", product_id)
            existing_rows = await conn.fetch(
                "SELECT payload FROM stock_items WHERE product_id = $1 AND payload = ANY($2::text[])",
                product_id,
                unique_payloads,
            )
            existing = {str(row["payload"]) for row in existing_rows}
            new_payloads = [payload for payload in unique_payloads if payload not in existing]
            skipped += len(existing)
            added = 0
            if new_payloads:
                added = int(
                    await conn.fetchval(
                        """
                        WITH inserted AS (
                            INSERT INTO stock_items (product_id, payload)
                            SELECT $1, payload
                            FROM unnest($2::text[]) AS payload
                            RETURNING 1
                        )
                        SELECT COUNT(*)::int FROM inserted
                        """,
                        product_id,
                        new_payloads,
                    )
                    or 0
                )
            if added:
                await conn.execute(
                    """
                    UPDATE stock_out_notifications
                    SET is_notified = false,
                        reset_at = now(),
                        updated_at = now()
                    WHERE product_id = $1 AND is_notified
                    """,
                    product_id,
                )
            available = await conn.fetchval(
                "SELECT COUNT(*)::int FROM stock_items WHERE product_id = $1 AND status = 'available'",
                product_id,
            )
        if added:
            await self._invalidate_products()
        return {"added": added, "skipped": skipped, "available": int(available or 0)}

    async def claim_stock_out_notification(
        self,
        conn: Any,
        product_id: int,
        order_id: int,
    ) -> dict[str, Any] | None:
        row = await conn.fetchrow(
            """
            INSERT INTO stock_out_notifications (
                product_id, is_notified, notified_at, reset_at, last_order_id
            )
            SELECT $1, true, now(), NULL, $2
            WHERE NOT EXISTS (
                SELECT 1
                FROM stock_items
                WHERE product_id = $1 AND status = 'available'
            )
            ON CONFLICT (product_id) DO UPDATE
            SET is_notified = true,
                notified_at = now(),
                reset_at = NULL,
                last_order_id = EXCLUDED.last_order_id,
                updated_at = now()
            WHERE NOT stock_out_notifications.is_notified
            RETURNING product_id, notified_at, last_order_id
            """,
            product_id,
            order_id,
        )
        return dict(row) if row else None

    async def stock_counts(self, product_id: int) -> dict[str, Any]:
        row = await self.db.fetchrow(
            """
            SELECT
                COUNT(*) FILTER (WHERE status = 'available')::int AS available,
                COUNT(*) FILTER (WHERE status = 'reserved')::int AS reserved,
                COUNT(*) FILTER (WHERE status = 'sold')::int AS sold,
                COUNT(*)::int AS total,
                COALESCE((
                    SELECT notification.is_notified
                    FROM stock_out_notifications notification
                    WHERE notification.product_id = $1
                ), false) AS stock_out_notified,
                (
                    SELECT notification.notified_at
                    FROM stock_out_notifications notification
                    WHERE notification.product_id = $1
                ) AS stock_out_notified_at
            FROM stock_items
            WHERE product_id = $1
            """,
            product_id,
        )
        return dict(row) if row else {
            "available": 0,
            "reserved": 0,
            "sold": 0,
            "total": 0,
            "stock_out_notified": False,
            "stock_out_notified_at": None,
        }

    async def stock_page(
        self,
        product_id: int,
        *,
        status: str | None = None,
        query: str = "",
        page: int = 1,
        page_size: int = 25,
    ) -> dict[str, Any]:
        if status not in {None, "available", "reserved", "sold"}:
            raise ValueError("Invalid stock status")
        page = max(1, int(page))
        page_size = max(10, min(int(page_size), 100))
        offset = (page - 1) * page_size
        search = query.strip()
        total = int(
            await self.db.fetchval(
                """
                SELECT COUNT(*)::int
                FROM stock_items
                WHERE product_id = $1
                  AND ($2::text IS NULL OR status = $2)
                  AND ($3::text = '' OR payload ILIKE '%' || $3 || '%')
                """,
                product_id,
                status,
                search,
            )
            or 0
        )
        rows = await self.db.fetch(
            """
            SELECT s.*, o.id AS order_number, o.status AS order_status
            FROM stock_items s
            LEFT JOIN orders o ON o.id = s.order_id
            WHERE s.product_id = $1
              AND ($2::text IS NULL OR s.status = $2)
              AND ($3::text = '' OR s.payload ILIKE '%' || $3 || '%')
            ORDER BY
              CASE s.status WHEN 'available' THEN 0 WHEN 'reserved' THEN 1 ELSE 2 END,
              s.id DESC
            LIMIT $4 OFFSET $5
            """,
            product_id,
            status,
            search,
            page_size,
            offset,
        )
        return {
            "items": rows_to_dicts(rows),
            "total": total,
            "page": page,
            "page_size": page_size,
            "pages": max(1, (total + page_size - 1) // page_size),
        }

    async def stock_items(self, product_id: int, status: str | None = None, limit: int = 200) -> list[dict[str, Any]]:
        if status not in {None, "available", "reserved", "sold"}:
            raise ValueError("Invalid stock status")
        rows = await self.db.fetch(
            """
            SELECT s.*, o.id AS order_number, o.status AS order_status
            FROM stock_items s
            LEFT JOIN orders o ON o.id = s.order_id
            WHERE s.product_id = $1
              AND ($2::text IS NULL OR s.status = $2)
            ORDER BY
              CASE s.status WHEN 'available' THEN 0 WHEN 'reserved' THEN 1 ELSE 2 END,
              s.id DESC
            LIMIT $3
            """,
            product_id,
            status,
            max(1, min(int(limit), 500)),
        )
        return rows_to_dicts(rows)

    async def delete_unused_stock_item(self, stock_id: int) -> None:
        item = await self.db.fetchrow(
            "SELECT product_id FROM stock_items WHERE id = $1 AND status = 'available'",
            stock_id,
        )
        if not item:
            raise ValueError("Only unused available keys can be deleted")
        async with self.db.transaction() as conn:
            await conn.fetchval(
                "SELECT id FROM products WHERE id = $1 FOR UPDATE",
                item["product_id"],
            )
            row = await conn.fetchrow(
                "DELETE FROM stock_items WHERE id = $1 AND status = 'available' RETURNING product_id",
                stock_id,
            )
            if not row:
                raise ValueError("Only unused available keys can be deleted")
        await self._invalidate_products()

    async def variants_for_product(self, product_id: int) -> list[dict[str, Any]]:
        rows = await self.db.fetch(
            """
            WITH selected AS (
                SELECT name FROM products WHERE id = $1
            )
            SELECT p.*,
                   COUNT(s.id) FILTER (WHERE s.status = 'available')::int AS available_stock,
                   COUNT(s.id) FILTER (WHERE s.status = 'reserved')::int AS reserved_stock,
                   COUNT(s.id) FILTER (WHERE s.status = 'sold')::int AS sold_stock
            FROM products p
            JOIN selected selected_product ON lower(selected_product.name) = lower(p.name)
            LEFT JOIN stock_items s ON s.product_id = p.id
            GROUP BY p.id
            ORDER BY p.sort_order, p.duration_days, p.id
            """,
            product_id,
        )
        return rows_to_dicts(rows)

    async def custom_prices_for_products(
        self,
        product_ids: list[int],
        *,
        page: int = 1,
        page_size: int = 20,
    ) -> dict[str, Any]:
        if not product_ids:
            return {"items": [], "total": 0, "page": 1, "pages": 1}
        page = max(1, int(page))
        page_size = max(10, min(int(page_size), 100))
        offset = (page - 1) * page_size
        total = int(
            await self.db.fetchval(
                "SELECT COUNT(*)::int FROM custom_prices WHERE product_id = ANY($1::bigint[])",
                product_ids,
            )
            or 0
        )
        rows = await self.db.fetch(
            """
            SELECT cp.*, u.telegram_id, u.username, p.name AS product_name,
                   p.variant_name, p.duration_days, p.price AS regular_price
            FROM custom_prices cp
            JOIN users u ON u.id = cp.user_id
            JOIN products p ON p.id = cp.product_id
            WHERE cp.product_id = ANY($1::bigint[])
            ORDER BY cp.created_at DESC, cp.id DESC
            LIMIT $2 OFFSET $3
            """,
            product_ids,
            page_size,
            offset,
        )
        return {
            "items": rows_to_dicts(rows),
            "total": total,
            "page": page,
            "page_size": page_size,
            "pages": max(1, (total + page_size - 1) // page_size),
        }

    async def _invalidate_custom_price(self, user_id: int, product_id: int) -> None:
        await self.cache.delete(self.cache.key("custom_price", user_id, product_id))
        await self.cache.delete_pattern(self.cache.key("products", "plans", "*", f"user-{user_id}"))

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
        row = await self.db.fetchrow(
            """
            INSERT INTO custom_prices (user_id, product_id, price, expires_at, admin_note, is_active)
            VALUES ($1, $2, $3, $4, $5, $6)
            ON CONFLICT (user_id, product_id) DO UPDATE
            SET price = EXCLUDED.price,
                expires_at = EXCLUDED.expires_at,
                admin_note = EXCLUDED.admin_note,
                is_active = EXCLUDED.is_active,
                updated_at = now()
            RETURNING *
            """,
            user_id,
            product_id,
            price,
            expires_at,
            (admin_note or "").strip() or None,
            bool(is_active),
        )
        await self._invalidate_custom_price(user_id, product_id)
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
        row = await self.db.fetchrow(
            """
            UPDATE custom_prices
            SET price = $2,
                expires_at = $3,
                admin_note = $4,
                is_active = $5,
                updated_at = now()
            WHERE id = $1
            RETURNING *
            """,
            custom_price_id,
            price,
            expires_at,
            (admin_note or "").strip() or None,
            bool(is_active),
        )
        if not row:
            raise ValueError("Custom price not found")
        await self._invalidate_custom_price(int(row["user_id"]), int(row["product_id"]))
        return dict(row)

    async def toggle_custom_price(self, custom_price_id: int) -> dict[str, Any]:
        row = await self.db.fetchrow(
            """
            UPDATE custom_prices
            SET is_active = NOT is_active, updated_at = now()
            WHERE id = $1
            RETURNING *
            """,
            custom_price_id,
        )
        if not row:
            raise ValueError("Custom price not found")
        await self._invalidate_custom_price(int(row["user_id"]), int(row["product_id"]))
        return dict(row)

    async def low_stock(self) -> list[dict[str, Any]]:
        rows = await self.db.fetch(
            """
            SELECT p.id, p.name, p.low_stock_threshold,
                   COUNT(s.id) FILTER (WHERE s.status = 'available')::int AS stock_count
            FROM products p
            LEFT JOIN stock_items s ON s.product_id = p.id
            WHERE p.is_active AND p.ranger_plan_id IS NULL
            GROUP BY p.id
            HAVING COUNT(s.id) FILTER (WHERE s.status = 'available') <= p.low_stock_threshold
            ORDER BY stock_count ASC, p.name
            """
        )
        return rows_to_dicts(rows)

    async def dashboard_counts(self) -> dict[str, Any]:
        row = await self.db.fetchrow(
            """
            SELECT
                COUNT(*) FILTER (WHERE is_active)::int AS active_products,
                COUNT(*)::int AS total_products,
                COALESCE(SUM(stock_count), 0)::int AS available_stock
            FROM (
                SELECT p.id, p.is_active,
                       COUNT(s.id) FILTER (WHERE s.status = 'available') AS stock_count
                FROM products p
                LEFT JOIN stock_items s ON s.product_id = p.id
                GROUP BY p.id
            ) product_stock
            """
        )
        return dict(row) if row else {"active_products": 0, "total_products": 0, "available_stock": 0}
