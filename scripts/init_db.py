from __future__ import annotations

import asyncio
from pathlib import Path

import asyncpg

from app.core.config import get_settings


async def main() -> None:
    settings = get_settings()
    migrations_dir = Path(__file__).resolve().parents[1] / "migrations"
    sql_paths = sorted(migrations_dir.glob("*.sql"))
    if not sql_paths:
        raise RuntimeError(f"No SQL migrations found in {migrations_dir}")
    conn = await asyncpg.connect(settings.database_dsn)
    try:
        for sql_path in sql_paths:
            sql = sql_path.read_text(encoding="utf-8")
            await conn.execute(sql)
            print(f"Applied {sql_path.name}")
    finally:
        await conn.close()
    print("Database migrations applied.")


if __name__ == "__main__":
    asyncio.run(main())
