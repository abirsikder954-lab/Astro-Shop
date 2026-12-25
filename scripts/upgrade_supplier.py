"""Apply only the supplier migrations (032, 033) to an existing database. Safe to rerun."""
from __future__ import annotations

import asyncio
from pathlib import Path

import asyncpg

from app.core.config import get_settings

FILES = ("032_ranger_selected_products.sql", "033_supplier_catalog.sql", "034_custom_emojis.sql", "035_menu_design.sql")


async def main() -> None:
    folder = Path(__file__).resolve().parents[1] / "migrations"
    conn = await asyncpg.connect(get_settings().database_dsn)
    try:
        async with conn.transaction():
            for name in FILES:
                await conn.execute((folder / name).read_text(encoding="utf-8"))
                print(f"Applied {name}")
    finally:
        await conn.close()


if __name__ == "__main__":
    asyncio.run(main())
