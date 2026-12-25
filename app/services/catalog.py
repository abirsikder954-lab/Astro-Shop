"""Supplier catalog sync and local package <-> supplier plan mapping."""
from __future__ import annotations

import re
from decimal import Decimal, InvalidOperation
from typing import Any

from app.db.records import rows_to_dicts
from app.services.ranger import RangerError


def _int(value: Any) -> int | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _money(value: Any) -> Decimal | None:
    if value is None:
        return None
    try:
        number = Decimal(str(value)).quantize(Decimal("0.01"))
    except (InvalidOperation, ValueError):
        return None
    return number if number >= 0 else None


def parse_catalog(payload: dict[str, Any]) -> tuple[list[dict], list[dict]]:
    """Turn a GET /catalog response into product and plan rows. Raises if unusable."""
    data = payload.get("data") if isinstance(payload, dict) else None
    if payload.get("ok") is False or not isinstance(data, list) or not data:
        raise RangerError("Supplier returned an empty or unrecognised catalog; nothing was changed")
    currency = str(payload.get("currency") or "INR")
    products: dict[int, dict] = {}
    plans: dict[int, dict] = {}
    for item in data:
        product_id = _int(item.get("product_id")) if isinstance(item, dict) else None
        if product_id is None:
            continue
        products[product_id] = {
            "product_id": product_id,
            "code": str(item.get("code") or ""),
            "name": str(item.get("name") or f"Product {product_id}"),
            "category": str(item.get("category") or ""),
            "description": str(item.get("description") or ""),
        }
        for variant in item.get("variants") or []:
            plan_id = _int(variant.get("plan_id"))
            if plan_id is None:
                continue
            price = variant.get("your_price")
            plans[plan_id] = {
                "plan_id": plan_id,
                "supplier_product_id": product_id,
                "variant_id": str(variant.get("variant_id") or ""),
                "duration": str(variant.get("duration") or ""),
                "price": _money(price if price is not None else variant.get("price")),
                "currency": currency,
                "stock": _int(variant.get("stock")),
                "maintenance": bool(variant.get("maintenance")),
            }
    if not plans:
        raise RangerError("Supplier catalog contains no plans; nothing was changed")
    return list(products.values()), list(plans.values())


def check_mapping(
    supplier_product_id: int,
    assignments: dict[int, int | None],
    group_ids: set[int],
    plan_owner_product: dict[int, int],
    used_elsewhere: set[int],
) -> None:
    """Pure validation of one product's mapping form."""
    chosen: set[int] = set()
    for local_id, plan_id in assignments.items():
        if local_id not in group_ids:
            raise ValueError("That package does not belong to the selected local product")
        if plan_id is None:
            continue
        if plan_owner_product.get(plan_id) != supplier_product_id:
            raise ValueError(f"Plan ID {plan_id} does not belong to the selected supplier product")
        if plan_id in chosen:
            raise ValueError(f"Plan ID {plan_id} is selected for two local packages")
        if plan_id in used_elsewhere:
            raise ValueError(f"Plan ID {plan_id} is already connected to another local product")
        chosen.add(plan_id)


_UNIT_HOURS = {"H": 1, "HR": 1, "HOUR": 1, "D": 24, "DAY": 24, "MONTH": 720, "YEAR": 8760}


def duration_hours(label: str | None) -> int | None:
    match = re.fullmatch(r"\s*(\d+)\s*([A-Za-z]+?)S?\s*", label or "")
    if not match or match.group(2).upper() not in _UNIT_HOURS:
        return None
    return int(match.group(1)) * _UNIT_HOURS[match.group(2).upper()]


def _name_key(name: str) -> str:
    return " ".join(name.split()).lower()


def plan_import(supplier: list[dict], local: list[dict]) -> list[dict]:
    """Decide, for every listed supplier plan, whether to connect, create or skip."""
    taken = {row["ranger_plan_id"] for row in local if row["ranger_plan_id"]}
    groups: dict[str, list[dict]] = {}
    for row in local:
        if row["is_active"]:
            groups.setdefault(_name_key(row["name"]), []).append(row)
    actions = []
    for product in supplier:
        rows = groups.get(_name_key(product["name"]), [])
        used: set[int] = set()
        for plan in product["plans"]:
            if not plan["is_listed"] or plan["plan_id"] in taken or plan["price"] is None:
                continue
            hours = duration_hours(plan["duration"])
            match = next((r for r in rows if r["id"] not in used and hours is not None and hours == (
                duration_hours(r["variant_name"]) or r["duration_days"] * 24)), None)
            base = {"plan": plan, "product": product}
            if match:
                used.add(match["id"])
                # Never switch a package away from keys you already own.
                skip = match["ranger_plan_id"] or match["stock"]
                actions.append(base | {"action": "skip" if skip else "connect", "row": match})
            else:
                whole_days = hours is not None and hours % 24 == 0
                actions.append(base | {
                    "action": "create",
                    "row": rows[0] if rows else None,
                    "days": hours // 24 if whole_days else 1,
                    "variant_name": None if whole_days else plan["duration"].title(),
                })
    return actions


class CatalogService:
    def __init__(self, db: Any, ranger: Any, products: Any):
        self.db = db
        self.ranger = ranger
        self.products = products

    async def sync(self) -> dict[str, int]:
        products, plans = parse_catalog(await self.ranger.catalog_raw())
        async with self.db.transaction() as conn:
            await conn.execute("SELECT pg_advisory_xact_lock(hashtext('supplier_catalog'))")
            old = {r["plan_id"]: r["price"] for r in await conn.fetch("SELECT plan_id, price FROM supplier_plans")}
            await conn.execute("UPDATE supplier_products SET is_listed = false")
            await conn.execute("UPDATE supplier_plans SET is_listed = false")
            for p in products:
                await conn.execute(
                    """INSERT INTO supplier_products (product_id, code, name, category, description)
                       VALUES ($1,$2,$3,$4,$5)
                       ON CONFLICT (product_id) DO UPDATE SET code=$2, name=$3, category=$4,
                       description=$5, is_listed=true, synced_at=now()""",
                    p["product_id"], p["code"], p["name"], p["category"], p["description"],
                )
            for p in plans:
                await conn.execute(
                    """INSERT INTO supplier_plans (plan_id, supplier_product_id, variant_id, duration,
                       price, currency, stock, maintenance) VALUES ($1,$2,$3,$4,$5,$6,$7,$8)
                       ON CONFLICT (plan_id) DO UPDATE SET supplier_product_id=$2, variant_id=$3,
                       duration=$4, price=$5, currency=$6, stock=$7, maintenance=$8,
                       is_listed=true, synced_at=now()""",
                    p["plan_id"], p["supplier_product_id"], p["variant_id"], p["duration"],
                    p["price"], p["currency"], p["stock"], p["maintenance"],
                )
            # Fill in the supplier product ID for plan IDs that were typed in before this upgrade.
            await conn.execute(
                """UPDATE products p SET ranger_product_id = s.supplier_product_id
                   FROM supplier_plans s WHERE p.ranger_plan_id = s.plan_id
                   AND p.ranger_product_id IS DISTINCT FROM s.supplier_product_id"""
            )
        await self.products._invalidate_products()
        return {
            "products": len(products),
            "plans": len(plans),
            "new": sum(1 for p in plans if p["plan_id"] not in old),
            "price_changes": sum(1 for p in plans if p["plan_id"] in old and old[p["plan_id"]] != p["price"]),
            "removed": len(set(old) - {p["plan_id"] for p in plans}),
        }

    async def import_all(self, multiplier: Decimal) -> dict[str, int]:
        """Add every supplier plan to the shop and connect it. Existing prices are not changed."""
        if not multiplier.is_finite() or multiplier <= 0:
            raise ValueError("Enter a number greater than 0")
        await self.sync()
        counts = {"create": 0, "connect": 0, "skip": 0}
        async with self.db.transaction() as conn:
            await conn.execute("SELECT pg_advisory_xact_lock(hashtext('supplier_catalog'))")
            local = rows_to_dicts(await conn.fetch(
                """SELECT p.*, (SELECT COUNT(*)::int FROM stock_items s
                          WHERE s.product_id=p.id AND s.status='available') AS stock FROM products p"""
            ))
            for item in plan_import(await self.supplier_catalog(), local):
                plan, product, row = item["plan"], item["product"], item["row"]
                if item["action"] == "connect":
                    await conn.execute(
                        "UPDATE products SET ranger_plan_id=$2, ranger_product_id=$3, updated_at=now() WHERE id=$1",
                        row["id"], plan["plan_id"], product["product_id"],
                    )
                elif item["action"] == "create":
                    price = max((plan["price"] * multiplier).quantize(Decimal("0.01")), Decimal("0.01"))
                    name = row["name"] if row else " ".join(product["name"].split())
                    slug = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-") or "item"
                    inserted = await conn.fetchval(
                        """INSERT INTO products (category_id, name, slug, image_url, description, price,
                               duration_days, variant_name, ranger_plan_id, ranger_product_id)
                           VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9,$10)
                           ON CONFLICT (slug) DO NOTHING RETURNING id""",
                        row["category_id"] if row else None, name, f"{slug}-p{plan['plan_id']}",
                        row["image_url"] if row else None, row["description"] if row else name, price,
                        item["days"], item["variant_name"], plan["plan_id"], product["product_id"],
                    )
                    if not inserted:
                        counts["skip"] += 1
                        continue
                counts[item["action"]] += 1
        await self.products._invalidate_products()
        return counts

    async def supplier_catalog(self) -> list[dict]:
        products = rows_to_dicts(await self.db.fetch("SELECT * FROM supplier_products ORDER BY is_listed DESC, name"))
        plans = rows_to_dicts(await self.db.fetch("SELECT * FROM supplier_plans ORDER BY price, plan_id"))
        for product in products:
            product["plans"] = [p for p in plans if p["supplier_product_id"] == product["product_id"]]
        return products

    async def local_groups(self) -> list[dict]:
        """Local 'products' are package rows that share a name."""
        rows = rows_to_dicts(await self.db.fetch(
            """SELECT p.id, p.name, p.variant_name, p.duration_days, p.price, p.ranger_plan_id,
                      p.ranger_product_id, s.price AS supplier_price, s.duration AS supplier_duration,
                      s.is_listed AS plan_listed, s.maintenance
               FROM products p LEFT JOIN supplier_plans s ON s.plan_id = p.ranger_plan_id
               WHERE p.is_active ORDER BY lower(btrim(p.name)), p.sort_order, p.duration_days, p.id"""
        ))
        groups: dict[str, dict] = {}
        for row in rows:
            group = groups.setdefault(row["name"].strip().lower(), {
                "id": row["id"], "name": row["name"], "supplier_product_id": None, "packages": [], "connected": 0,
            })
            group["packages"].append(row)
            group["supplier_product_id"] = group["supplier_product_id"] or row["ranger_product_id"]
            group["connected"] += 1 if row["ranger_plan_id"] else 0
        return list(groups.values())

    async def group_for(self, product_id: int) -> dict:
        for group in await self.local_groups():
            if any(p["id"] == product_id for p in group["packages"]):
                return group
        raise ValueError("Local product not found or inactive")

    async def save_mapping(self, product_id: int, supplier_product_id: int, assignments: dict[int, int | None]) -> None:
        group = await self.group_for(product_id)
        group_ids = {p["id"] for p in group["packages"]}
        async with self.db.transaction() as conn:
            await conn.execute("SELECT pg_advisory_xact_lock(hashtext('supplier_catalog'))")
            if not await conn.fetchval(
                "SELECT 1 FROM supplier_products WHERE product_id=$1 AND is_listed", supplier_product_id
            ):
                raise ValueError("Supplier product not found. Refresh the catalog.")
            owners = {r["plan_id"]: r["supplier_product_id"] for r in await conn.fetch(
                "SELECT plan_id, supplier_product_id FROM supplier_plans WHERE is_listed")}
            used = {r["ranger_plan_id"] for r in await conn.fetch(
                """SELECT ranger_plan_id FROM products WHERE is_active AND ranger_plan_id IS NOT NULL
                   AND NOT (id = ANY($1::bigint[]))""", list(group_ids))}
            check_mapping(supplier_product_id, assignments, group_ids, owners, used)
            # Clear first so two packages can swap plans without tripping the unique index.
            await conn.execute(
                "UPDATE products SET ranger_plan_id=NULL, ranger_product_id=$2, updated_at=now() WHERE id=ANY($1::bigint[])",
                list(group_ids), supplier_product_id,
            )
            for local_id, plan_id in assignments.items():
                if plan_id is not None:
                    await conn.execute("UPDATE products SET ranger_plan_id=$2 WHERE id=$1", local_id, plan_id)
        await self.products._invalidate_products()

    async def delete_mapping(self, product_id: int) -> None:
        group = await self.group_for(product_id)
        await self.db.execute(
            "UPDATE products SET ranger_plan_id=NULL, ranger_product_id=NULL, updated_at=now() WHERE id=ANY($1::bigint[])",
            [p["id"] for p in group["packages"]],
        )
        await self.products._invalidate_products()
