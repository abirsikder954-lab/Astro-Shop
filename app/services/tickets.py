from __future__ import annotations

from typing import Any

from app.db.pool import Database
from app.db.records import rows_to_dicts
from app.services.cache import RedisCache


class TicketService:
    def __init__(self, db: Database, cache: RedisCache):
        self.db = db
        self.cache = cache

    async def create(
        self,
        user_id: int,
        subject: str,
        category: str,
        message: str,
        *,
        order_id: int | None = None,
        topup_id: int | None = None,
    ) -> dict[str, Any]:
        async with self.db.transaction() as conn:
            ticket = await conn.fetchrow(
                """
                INSERT INTO support_tickets (user_id, subject, category, status, order_id, topup_id)
                VALUES ($1, $2, $3, 'open', $4, $5)
                RETURNING *
                """,
                user_id,
                subject.strip(),
                category.strip(),
                order_id,
                topup_id,
            )
            await conn.execute(
                """
                INSERT INTO support_ticket_messages (ticket_id, sender_type, sender_id, message)
                VALUES ($1, 'user', $2, $3)
                """,
                ticket["id"],
                user_id,
                message.strip(),
            )
        return dict(ticket)

    async def user_tickets(self, user_id: int, limit: int = 10) -> list[dict[str, Any]]:
        rows = await self.db.fetch(
            """
            SELECT *
            FROM support_tickets
            WHERE user_id = $1
            ORDER BY last_message_at DESC
            LIMIT $2
            """,
            user_id,
            limit,
        )
        return rows_to_dicts(rows)

    async def admin_list(self, status: str | None = None, limit: int = 100) -> list[dict[str, Any]]:
        rows = await self.db.fetch(
            """
            SELECT t.*, u.telegram_id, u.username,
                   o.id AS linked_order_id,
                   tp.id AS linked_topup_id,
                   p.name AS linked_product_name
            FROM support_tickets t
            JOIN users u ON u.id = t.user_id
            LEFT JOIN orders o ON o.id = t.order_id
            LEFT JOIN products p ON p.id = o.product_id
            LEFT JOIN topups tp ON tp.id = t.topup_id
            WHERE ($1::text IS NULL OR t.status = $1)
            ORDER BY t.last_message_at DESC
            LIMIT $2
            """,
            status,
            limit,
        )
        return rows_to_dicts(rows)

    async def messages(self, ticket_id: int) -> list[dict[str, Any]]:
        rows = await self.db.fetch(
            """
            SELECT *
            FROM support_ticket_messages
            WHERE ticket_id = $1
            ORDER BY created_at
            """,
            ticket_id,
        )
        return rows_to_dicts(rows)

    async def get(self, ticket_id: int) -> dict[str, Any] | None:
        row = await self.db.fetchrow(
            """
            SELECT t.*, u.telegram_id, u.username,
                   o.id AS linked_order_id,
                   tp.id AS linked_topup_id,
                   p.name AS linked_product_name
            FROM support_tickets t
            JOIN users u ON u.id = t.user_id
            LEFT JOIN orders o ON o.id = t.order_id
            LEFT JOIN products p ON p.id = o.product_id
            LEFT JOIN topups tp ON tp.id = t.topup_id
            WHERE t.id = $1
            """,
            ticket_id,
        )
        return dict(row) if row else None

    async def admin_reply(self, ticket_id: int, admin_id: int, message: str) -> dict[str, Any]:
        async with self.db.transaction() as conn:
            ticket = await conn.fetchrow("SELECT * FROM support_tickets WHERE id = $1 FOR UPDATE", ticket_id)
            if not ticket:
                raise ValueError("Ticket not found")
            await conn.execute(
                """
                INSERT INTO support_ticket_messages (ticket_id, sender_type, sender_id, message)
                VALUES ($1, 'admin', $2, $3)
                """,
                ticket_id,
                admin_id,
                message.strip(),
            )
            updated = await conn.fetchrow(
                """
                UPDATE support_tickets
                SET status = 'answered', last_message_at = now(), updated_at = now()
                WHERE id = $1
                RETURNING *
                """,
                ticket_id,
            )
        return dict(updated)

    async def user_reply(self, ticket_id: int, user_id: int, message: str) -> dict[str, Any]:
        async with self.db.transaction() as conn:
            ticket = await conn.fetchrow(
                "SELECT * FROM support_tickets WHERE id = $1 AND user_id = $2 FOR UPDATE",
                ticket_id,
                user_id,
            )
            if not ticket:
                raise ValueError("Ticket not found")
            if ticket["status"] == "closed":
                raise ValueError("Ticket is already closed")
            await conn.execute(
                """
                INSERT INTO support_ticket_messages (ticket_id, sender_type, sender_id, message)
                VALUES ($1, 'user', $2, $3)
                """,
                ticket_id,
                user_id,
                message.strip(),
            )
            updated = await conn.fetchrow(
                """
                UPDATE support_tickets
                SET status = 'open', last_message_at = now(), updated_at = now()
                WHERE id = $1
                RETURNING *
                """,
                ticket_id,
            )
        return dict(updated)

    async def close(self, ticket_id: int) -> dict[str, Any]:
        row = await self.db.fetchrow(
            """
            UPDATE support_tickets
            SET status = 'closed', closed_at = now(), updated_at = now()
            WHERE id = $1
            RETURNING *
            """,
            ticket_id,
        )
        if not row:
            raise ValueError("Ticket not found")
        return dict(row)

    async def dashboard_counts(self) -> dict[str, Any]:
        row = await self.db.fetchrow(
            """
            SELECT
                COUNT(*)::int AS total_tickets,
                COUNT(*) FILTER (WHERE status <> 'closed')::int AS pending_tickets
            FROM support_tickets
            """
        )
        return dict(row) if row else {"total_tickets": 0, "pending_tickets": 0}
