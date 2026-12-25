"""Apply the supplier migrations (032, 033). Additive and safe to run on every start."""
from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

FILES = ("032_ranger_selected_products.sql", "033_supplier_catalog.sql", "034_custom_emojis.sql", "035_menu_design.sql")
MIGRATIONS = Path(__file__).resolve().parents[2] / "migrations"


async def apply_supplier_migrations(db: Any) -> None:
    async with db.transaction() as conn:
        # Only one instance at a time may change the schema.
        await conn.execute("SELECT pg_advisory_xact_lock(hashtext('supplier_migrations'))")
        for name in FILES:
            await conn.execute((MIGRATIONS / name).read_text(encoding="utf-8"))
            logger.info("MIGRATION_APPLIED %s", name)
