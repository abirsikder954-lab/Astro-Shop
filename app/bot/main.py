from __future__ import annotations

import asyncio

from aiogram import Bot
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode

from app.bot.premium_emoji import PremiumEmojiMiddleware
from app.bot.dispatcher import build_dispatcher
from app.core.config import get_settings
from app.core.logging import configure_logging
from app.db.pool import Database
from app.services.cache import RedisCache
from app.services.container import build_services, warm_cache


async def main() -> None:
    settings = get_settings()
    configure_logging(settings.debug)
    db = Database(settings)
    cache = RedisCache(settings)
    await db.connect()
    await cache.connect()
    services = build_services(settings, db, cache)
    await warm_cache(services)
    bot = Bot(settings.bot_token, default=DefaultBotProperties(parse_mode=ParseMode.HTML))
    bot.session.middleware(PremiumEmojiMiddleware(services.emojis, services.menu))
    dispatcher = build_dispatcher(services)
    try:
        await bot.delete_webhook(drop_pending_updates=False)
        await dispatcher.start_polling(bot)
    finally:
        await dispatcher.storage.close()
        await bot.session.close()
        await cache.close()
        await db.close()


if __name__ == "__main__":
    asyncio.run(main())
