from __future__ import annotations

import asyncio
import logging
from contextlib import asynccontextmanager

from aiogram import Bot
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from aiogram.types import BotCommand, Update
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse

from app.bot.premium_emoji import PremiumEmojiMiddleware
from app.admin.emoji_routes import router as emoji_router
from app.admin.routes import router as admin_router
from app.admin.studio_routes import router as studio_router
from app.admin.supplier_routes import router as supplier_router
from app.bot.dispatcher import build_dispatcher
from app.core.config import get_settings
from app.core.logging import configure_logging
from app.core.security import constant_time_equal
from app.db.pool import Database
from app.db.upgrade import apply_supplier_migrations
from app.services.cache import RedisCache
from app.services.container import build_services, warm_cache

settings = get_settings()
logger = logging.getLogger(__name__)


async def _set_webhook_with_retry(bot: Bot, dispatcher) -> None:
    last_error: Exception | None = None
    for attempt in range(1, 4):
        try:
            await bot.set_webhook(
                settings.webhook_url,
                secret_token=settings.webhook_secret,
                allowed_updates=dispatcher.resolve_used_update_types(),
                drop_pending_updates=False,
            )
            logger.info("Telegram webhook configured: %s", settings.webhook_url)
            return
        except Exception as exc:
            last_error = exc
            logger.warning("Webhook setup attempt %s failed: %s", attempt, exc)
            await asyncio.sleep(attempt * 2)
    logger.error("Telegram webhook setup failed after retries; app will keep running", exc_info=last_error)


@asynccontextmanager
async def lifespan(app: FastAPI):
    configure_logging(settings.debug)
    db = Database(settings)
    cache = RedisCache(settings)
    await db.connect()
    await cache.connect()
    await apply_supplier_migrations(db)
    services = build_services(settings, db, cache)
    await warm_cache(services)
    bot = Bot(settings.bot_token, default=DefaultBotProperties(parse_mode=ParseMode.HTML))
    bot.session.middleware(PremiumEmojiMiddleware(services.emojis, services.menu))
    dispatcher = build_dispatcher(services)
    await _set_webhook_with_retry(bot, dispatcher)
    try:  # shows the blue "Menu" button next to the message box
        await bot.set_my_commands([
            BotCommand(command="menu", description="Main menu"),
            BotCommand(command="cancel", description="Cancel current action"),
        ])
    except Exception as exc:
        logger.warning("SET_COMMANDS_FAILED error=%s", type(exc).__name__)
    app.state.settings = settings
    app.state.db = db
    app.state.cache = cache
    app.state.services = services
    app.state.bot = bot
    app.state.dispatcher = dispatcher
    try:
        yield
    finally:
        await dispatcher.storage.close()
        await bot.session.close()
        await cache.close()
        await db.close()


app = FastAPI(title=settings.app_name, debug=settings.debug, lifespan=lifespan)
app.state.settings = settings
app.include_router(admin_router)
app.include_router(supplier_router)
app.include_router(emoji_router)
app.include_router(studio_router)


@app.get("/health")
async def health(request: Request) -> dict[str, str]:
    await request.app.state.db.fetchval("SELECT 1")
    if request.app.state.cache.client is not None:
        await request.app.state.cache.client.ping()
    return {"status": "ok"}


@app.post(settings.webhook_path, response_model=None)
async def telegram_webhook(request: Request) -> JSONResponse:
    secret = request.headers.get("X-Telegram-Bot-Api-Secret-Token", "")
    if not constant_time_equal(secret, settings.webhook_secret):
        raise HTTPException(status_code=403, detail="Invalid webhook secret")
    payload = await request.json()
    update = Update.model_validate(payload, context={"bot": request.app.state.bot})
    try:
        await request.app.state.dispatcher.feed_update(request.app.state.bot, update)
    except Exception:
        logger.exception("Telegram update processing failed")
    return JSONResponse({"ok": True})
