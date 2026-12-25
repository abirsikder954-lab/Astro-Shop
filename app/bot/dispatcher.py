from __future__ import annotations

from aiogram import Dispatcher
from aiogram.fsm.storage.redis import DefaultKeyBuilder, RedisStorage

from app.bot.handlers import premium_emoji
from app.bot.handlers import account, admin, coupons, deposits, orders, products, reseller, spin, stars, start, tickets, verification
from app.bot.middlewares import (
    CallbackDebounceMiddleware,
    InstantCallbackAnswerMiddleware,
    MaintenanceModeMiddleware,
    PaymentSessionCleanupMiddleware,
    PhoneVerificationMiddleware,
    RateLimitMiddleware,
    ServiceMiddleware,
    UserMiddleware,
)
from app.services.container import ServiceContainer


def build_dispatcher(services: ServiceContainer) -> Dispatcher:
    storage = RedisStorage.from_url(
        services.settings.redis_dsn,
        key_builder=DefaultKeyBuilder(prefix=f"{services.settings.redis_key_prefix}:fsm", with_destiny=True),
    )
    dp = Dispatcher(storage=storage)
    dp.update.middleware(ServiceMiddleware(services))
    dp.message.middleware(UserMiddleware())
    dp.message.middleware(PaymentSessionCleanupMiddleware())
    dp.message.middleware(MaintenanceModeMiddleware())
    dp.message.middleware(PhoneVerificationMiddleware())
    dp.callback_query.middleware(InstantCallbackAnswerMiddleware())
    dp.callback_query.middleware(CallbackDebounceMiddleware())
    dp.callback_query.middleware(UserMiddleware())
    dp.callback_query.middleware(PaymentSessionCleanupMiddleware())
    dp.callback_query.middleware(MaintenanceModeMiddleware())
    dp.callback_query.middleware(PhoneVerificationMiddleware())
    dp.message.middleware(RateLimitMiddleware("message", services.settings.rate_limit_messages_per_minute))
    dp.callback_query.middleware(RateLimitMiddleware("callback", services.settings.rate_limit_callbacks_per_minute))
    dp.include_router(verification.router)
    dp.include_router(premium_emoji.router)
    dp.include_router(admin.router)
    dp.include_router(start.router)
    dp.include_router(account.router)
    dp.include_router(products.router)
    dp.include_router(reseller.router)
    dp.include_router(stars.router)
    dp.include_router(deposits.router)
    dp.include_router(coupons.router)
    dp.include_router(orders.router)
    dp.include_router(tickets.router)
    dp.include_router(spin.router)
    return dp
