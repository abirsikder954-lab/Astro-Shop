from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Awaitable, Callable
from typing import TYPE_CHECKING

from aiogram import Bot
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from aiogram.exceptions import TelegramAPIError, TelegramBadRequest, TelegramForbiddenError, TelegramRetryAfter

from app.bot.premium_emoji import PremiumEmojiMiddleware
from app.core.config import get_settings
from app.core.logging import configure_logging
from app.db.pool import Database
from app.db.upgrade import apply_supplier_migrations
from app.services.cache import RedisCache
from app.services.container import build_services

if TYPE_CHECKING:
    from app.services.container import ServiceContainer

logger = logging.getLogger(__name__)


async def _send_broadcast_message(bot: Bot, user: dict, log: dict) -> None:
    payload = log.get("payload") or {}
    if log.get("source_chat_id") and log.get("source_message_id"):
        await bot.copy_message(
            chat_id=user["telegram_id"],
            from_chat_id=log["source_chat_id"],
            message_id=log["source_message_id"],
        )
        return
    await bot.send_message(user["telegram_id"], str(payload.get("text") or ""))


async def _notify_admin_finished(bot: Bot, log: dict, duration_seconds: float) -> None:
    admin_id = log.get("admin_id")
    if not admin_id:
        return
    try:
        await bot.send_message(
            admin_id,
            "<b>✅ Broadcast Completed</b>\n\n"
            f"<b>Total:</b> {log.get('total', 0)}\n"
            f"<b>Delivered:</b> {log.get('sent', 0)}\n"
            f"<b>Failed:</b> {log.get('failed', 0)}\n"
            f"<b>Blocked:</b> {log.get('blocked', 0)}\n"
            f"<b>Duration:</b> {duration_seconds:.1f}s",
        )
    except TelegramAPIError:
        logger.warning("BROADCAST_ADMIN_COMPLETION_NOTIFY_FAILED broadcast_id=%s", log.get("id"))


async def process_broadcasts(services: ServiceContainer, bot: Bot) -> None:
    while True:
        job = await services.broadcasts.next_job()
        if not job:
            await asyncio.sleep(1)
            continue
        broadcast_id = int(job["broadcast_id"])
        started_at = time.perf_counter()
        try:
            await services.broadcasts.mark_running(broadcast_id)
            log = await services.broadcasts.get_log(broadcast_id)
            if not log:
                continue
            if log.get("status") not in {"queued", "running"}:
                continue
            last_user_id = 0
            while True:
                users = await services.broadcasts.target_page(
                    broadcast_id,
                    last_user_id=last_user_id,
                    limit=max(1, services.settings.broadcast_batch_size),
                )
                if not users:
                    break
                for user in users:
                    last_user_id = max(last_user_id, int(user["id"]))
                    claimed = await services.broadcasts.claim_delivery(broadcast_id, user)
                    if not claimed:
                        continue
                    try:
                        await _send_broadcast_message(bot, user, log)
                        await services.broadcasts.mark_delivery(broadcast_id, user, status="delivered")
                        await services.broadcasts.increment(broadcast_id, sent=1)
                    except TelegramRetryAfter as exc:
                        await asyncio.sleep(exc.retry_after)
                        try:
                            await _send_broadcast_message(bot, user, log)
                            await services.broadcasts.mark_delivery(broadcast_id, user, status="delivered")
                            await services.broadcasts.increment(broadcast_id, sent=1)
                        except TelegramForbiddenError as retry_exc:
                            await services.broadcasts.mark_delivery(
                                broadcast_id,
                                user,
                                status="blocked",
                                error=str(retry_exc),
                            )
                            await services.broadcasts.increment(
                                broadcast_id,
                                failed=1,
                                blocked=1,
                                failed_user={"user_id": user["id"], "error": type(retry_exc).__name__},
                            )
                        except TelegramAPIError as retry_exc:
                            await services.broadcasts.mark_delivery(
                                broadcast_id,
                                user,
                                status="failed",
                                error=str(retry_exc),
                            )
                            await services.broadcasts.increment(
                                broadcast_id,
                                failed=1,
                                failed_user={"user_id": user["id"], "error": type(retry_exc).__name__},
                            )
                    except TelegramForbiddenError as exc:
                        await services.broadcasts.mark_delivery(broadcast_id, user, status="blocked", error=str(exc))
                        await services.broadcasts.increment(
                            broadcast_id,
                            failed=1,
                            blocked=1,
                            failed_user={"user_id": user["id"], "error": type(exc).__name__},
                        )
                    except TelegramBadRequest as exc:
                        await services.broadcasts.mark_delivery(broadcast_id, user, status="failed", error=str(exc))
                        await services.broadcasts.increment(
                            broadcast_id,
                            failed=1,
                            failed_user={"user_id": user["id"], "error": type(exc).__name__},
                        )
                    except TelegramAPIError as exc:
                        await services.broadcasts.mark_delivery(broadcast_id, user, status="failed", error=str(exc))
                        await services.broadcasts.increment(
                            broadcast_id,
                            failed=1,
                            failed_user={"user_id": user["id"], "error": type(exc).__name__},
                        )
                    await asyncio.sleep(services.settings.broadcast_sleep_seconds)
            await services.broadcasts.finish(broadcast_id)
            completed_log = await services.broadcasts.get_log(broadcast_id)
            if completed_log:
                await _notify_admin_finished(bot, completed_log, time.perf_counter() - started_at)
        except Exception:
            logger.exception("Broadcast %s failed", broadcast_id)
            await services.broadcasts.mark_failed(broadcast_id)
            await asyncio.sleep(2)


async def _run_worker_task(label: str, task_factory: Callable[[], Awaitable[None]]) -> None:
    while True:
        try:
            await task_factory()
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("WORKER_TASK_FAILED label=%s", label)
            await asyncio.sleep(2)


async def worker_main() -> None:
    settings = get_settings()
    configure_logging(settings.debug)
    db = Database(settings)
    cache = RedisCache(settings)
    await db.connect()
    await cache.connect()
    await apply_supplier_migrations(db)
    services = build_services(settings, db, cache)
    bot = Bot(settings.bot_token, default=DefaultBotProperties(parse_mode=ParseMode.HTML))
    bot.session.middleware(PremiumEmojiMiddleware(services.emojis, services.menu))
    tasks: list[asyncio.Task[None]] = []
    try:
        tasks = [
            asyncio.create_task(_run_worker_task("broadcasts", lambda: process_broadcasts(services, bot))),
        ]
        await asyncio.gather(*tasks)
    finally:
        for task in tasks:
            if not task.done():
                task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        await bot.session.close()
        await cache.close()
        await db.close()


if __name__ == "__main__":
    asyncio.run(worker_main())
