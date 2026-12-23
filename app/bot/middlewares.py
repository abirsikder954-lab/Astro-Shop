from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Awaitable, Callable
from typing import Any

from aiogram import BaseMiddleware
from aiogram.exceptions import TelegramAPIError
from aiogram.types import CallbackQuery, Message, TelegramObject

from app.core.perf import CallbackProfile, add_perf_time, current_callback_profile, perf_counter
from app.bot.session_cleanup import cancel_unfinished_payment_session_if_any
from app.bot.telegram import safe_edit_or_answer
from app.bot.verification import send_verification_required
from app.services.container import ServiceContainer

logger = logging.getLogger(__name__)
MAINTENANCE_TEXT = (
    "<b>🚧 Maintenance Mode</b>\n\n"
    "The service is temporarily unavailable.\n"
    "Please try again later."
)


class ServiceMiddleware(BaseMiddleware):
    def __init__(self, services: ServiceContainer):
        self.services = services

    async def __call__(
        self,
        handler: Callable[[TelegramObject, dict[str, Any]], Awaitable[Any]],
        event: TelegramObject,
        data: dict[str, Any],
    ) -> Any:
        data["services"] = self.services
        data["settings"] = self.services.settings
        return await handler(event, data)


class UserMiddleware(BaseMiddleware):
    async def __call__(
        self,
        handler: Callable[[TelegramObject, dict[str, Any]], Awaitable[Any]],
        event: TelegramObject,
        data: dict[str, Any],
    ) -> Any:
        start = perf_counter()
        services: ServiceContainer = data["services"]
        telegram_user = None
        referral_code = None
        if isinstance(event, Message):
            telegram_user = event.from_user
            if event.text and event.text.startswith("/start "):
                referral_code = event.text.split(maxsplit=1)[1].strip().upper()
        elif isinstance(event, CallbackQuery):
            telegram_user = event.from_user
        if telegram_user is None:
            return await handler(event, data)
        if isinstance(event, CallbackQuery) and referral_code is None:
            user = await services.users.get_by_telegram_id(telegram_user.id)
            if user is None:
                user = await services.users.upsert_from_telegram(telegram_user, referral_code=None)
        else:
            user = await services.users.upsert_from_telegram(telegram_user, referral_code=referral_code)
        if user.get("is_banned"):
            add_perf_time("user_ms", start)
            text = "Your account is banned. Contact support if you believe this is a mistake."
            if isinstance(event, CallbackQuery):
                await event.answer(text, show_alert=True)
            else:
                await event.answer(text)
            return None
        data["db_user"] = user
        add_perf_time("user_ms", start)
        return await handler(event, data)


class PhoneVerificationMiddleware(BaseMiddleware):
    SUPPORT_TEXTS = {
        "🎫 Support",
        "🎫 Support Center",
        "🎧 Support Center",
        "📞 Support",
        "🎧 Support",
    }

    @staticmethod
    async def _support_is_allowed(event: TelegramObject, data: dict[str, Any]) -> bool:
        if isinstance(event, CallbackQuery):
            callback_data = event.data or ""
            return callback_data == "menu:support" or callback_data.startswith("tkt:")
        if not isinstance(event, Message):
            return True
        text = (event.text or "").strip()
        if text.casefold() in {"/help", "/support"} or text in PhoneVerificationMiddleware.SUPPORT_TEXTS:
            return True
        state = data.get("state")
        if state is not None:
            try:
                current_state = await state.get_state()
            except Exception:
                current_state = None
            return bool(current_state and current_state.startswith("TicketStates:"))
        return False

    @staticmethod
    async def _send_callback_prompt(event: CallbackQuery, services: ServiceContainer) -> None:
        if event.message is None or event.from_user is None:
            return
        should_send = True
        if services.cache.client is not None:
            key = services.cache.key("phone", "verification_prompt", event.from_user.id)
            try:
                should_send = bool(await services.cache.client.set(key, "1", nx=True, ex=5))
            except Exception:
                should_send = True
        if should_send:
            try:
                await send_verification_required(event.message)
            except TelegramAPIError:
                logger.warning("PHONE_VERIFICATION_PROMPT_SEND_FAILED user_id=%s", event.from_user.id)

    async def __call__(
        self,
        handler: Callable[[TelegramObject, dict[str, Any]], Awaitable[Any]],
        event: TelegramObject,
        data: dict[str, Any],
    ) -> Any:
        services: ServiceContainer = data["services"]
        if not services.settings.phone_verification_required:
            return await handler(event, data)
        telegram_user = getattr(event, "from_user", None)
        db_user = data.get("db_user") or {}
        if isinstance(event, Message):
            text = (event.text or "").strip().casefold()
            if text.startswith("/start") or text == "/menu":
                await cancel_unfinished_payment_session_if_any(
                    data.get("state"),
                    db_user,
                    services,
                    trigger=text,
                )
                state = data.get("state")
                if state is not None:
                    await state.clear()
        if telegram_user is None or telegram_user.id in services.settings.admin_ids:
            return await handler(event, data)
        if bool(db_user.get("phone_verified")):
            return await handler(event, data)
        if isinstance(event, Message) and (event.contact is not None or event.successful_payment is not None):
            return await handler(event, data)
        if isinstance(event, Message) and (event.text or "").strip().casefold() == "/cancel":
            return await handler(event, data)
        if await self._support_is_allowed(event, data):
            return await handler(event, data)

        if isinstance(event, CallbackQuery):
            await event.answer("🔐 Please verify your phone number first.", show_alert=True)
            await self._send_callback_prompt(event, services)
        elif isinstance(event, Message):
            await send_verification_required(event)
        return None


class MaintenanceModeMiddleware(BaseMiddleware):
    SUPPORT_TEXTS = PhoneVerificationMiddleware.SUPPORT_TEXTS

    @staticmethod
    def _is_admin_callback(event: TelegramObject) -> bool:
        return isinstance(event, CallbackQuery) and bool((event.data or "").startswith("adm:"))

    @staticmethod
    async def _support_is_allowed(event: TelegramObject, data: dict[str, Any]) -> bool:
        return await PhoneVerificationMiddleware._support_is_allowed(event, data)

    @staticmethod
    async def _show_maintenance(event: TelegramObject) -> None:
        if isinstance(event, CallbackQuery):
            await event.answer("🚧 Maintenance Mode", show_alert=True)
            if event.message is not None:
                await safe_edit_or_answer(event.message, MAINTENANCE_TEXT)
            return
        if isinstance(event, Message):
            await event.answer(MAINTENANCE_TEXT)

    async def __call__(
        self,
        handler: Callable[[TelegramObject, dict[str, Any]], Awaitable[Any]],
        event: TelegramObject,
        data: dict[str, Any],
    ) -> Any:
        services: ServiceContainer = data["services"]
        telegram_user = getattr(event, "from_user", None)
        if telegram_user is None:
            return await handler(event, data)
        if telegram_user.id in services.settings.admin_ids:
            return await handler(event, data)
        if self._is_admin_callback(event):
            return await handler(event, data)
        if isinstance(event, Message) and event.successful_payment is not None:
            return await handler(event, data)
        if await self._support_is_allowed(event, data):
            return await handler(event, data)
        if not await services.app_settings.maintenance_enabled():
            return await handler(event, data)
        await self._show_maintenance(event)
        return None


class InstantCallbackAnswerMiddleware(BaseMiddleware):
    async def __call__(
        self,
        handler: Callable[[TelegramObject, dict[str, Any]], Awaitable[Any]],
        event: TelegramObject,
        data: dict[str, Any],
    ) -> Any:
        if isinstance(event, CallbackQuery):
            start = time.perf_counter()
            profile = CallbackProfile(data=event.data or "")
            token = current_callback_profile.set(profile)
            logger.debug(
                "CALLBACK_START user_id=%s data=%s",
                event.from_user.id if event.from_user else None,
                event.data,
            )
            original_answer = event.answer
            answered = False
            visible_answer = False
            answer_tasks: list[asyncio.Task[Any]] = []

            async def send_answer(args: tuple[Any, ...], kwargs: dict[str, Any]) -> Any:
                tg_start = perf_counter()
                try:
                    return await original_answer(*args, **kwargs)
                except asyncio.CancelledError:
                    return None
                except TelegramAPIError:
                    return None
                finally:
                    add_perf_time("tg_answer_ms", tg_start)

            def schedule_answer(args: tuple[Any, ...], kwargs: dict[str, Any]) -> None:
                answer_tasks.append(asyncio.create_task(send_answer(args, kwargs)))

            async def safe_answer(*args: Any, **kwargs: Any) -> Any:
                nonlocal answered, visible_answer
                text = args[0] if args else kwargs.get("text")
                show_alert = bool(kwargs.get("show_alert", False))
                wants_visible = bool(text or show_alert)
                if answered:
                    if wants_visible and not visible_answer:
                        for task in answer_tasks:
                            if not task.done():
                                task.cancel()
                        visible_answer = True
                        schedule_answer(args, dict(kwargs))
                    return None
                answered = True
                visible_answer = wants_visible
                schedule_answer(args, dict(kwargs))
                return None

            self._wrap_telegram_methods(event)
            try:
                object.__setattr__(event, "answer", safe_answer)
            except Exception:
                pass
            try:
                return await handler(event, data)
            finally:
                if not answered:
                    await safe_answer()
                if answer_tasks:
                    await asyncio.gather(*answer_tasks, return_exceptions=True)
                elapsed_ms = (time.perf_counter() - start) * 1000
                profile.total_ms = elapsed_ms
                profile.handler_ms = max(
                    0.0,
                    elapsed_ms
                    - profile.user_ms
                    - profile.cache_ms
                    - profile.db_ms
                    - profile.tg_answer_ms
                    - profile.tg_edit_ms
                    - profile.tg_send_ms,
                )
                logger.warning(
                    "CALLBACK_PROFILE data=%s USER_MS=%.1f CACHE_MS=%.1f DB_MS=%.1f HANDLER_MS=%.1f "
                    "TG_ANSWER_MS=%.1f TG_EDIT_MS=%.1f TG_SEND_MS=%.1f TOTAL_MS=%.1f",
                    profile.data,
                    profile.user_ms,
                    profile.cache_ms,
                    profile.db_ms,
                    profile.handler_ms,
                    profile.tg_answer_ms,
                    profile.tg_edit_ms,
                    profile.tg_send_ms,
                    profile.total_ms,
                )
                callback_data = event.data or ""
                slow_threshold_ms = (
                    900
                    if callback_data.startswith(("chk:", "dpa:", "dep:", "chm:", "atop:"))
                    else 1200
                    if callback_data.startswith("adm:")
                    else 600
                )
                if elapsed_ms >= slow_threshold_ms:
                    logger.warning(
                        "CALLBACK_TOTAL_SLOW user_id=%s data=%s ms=%.1f threshold_ms=%s",
                        event.from_user.id if event.from_user else None,
                        event.data,
                        elapsed_ms,
                        slow_threshold_ms,
                    )
                else:
                    logger.debug(
                        "CALLBACK_TOTAL user_id=%s data=%s ms=%.1f",
                        event.from_user.id if event.from_user else None,
                        event.data,
                        elapsed_ms,
                    )
                current_callback_profile.reset(token)
        return await handler(event, data)

    @staticmethod
    def _wrap_telegram_methods(event: CallbackQuery) -> None:
        message = event.message
        if message is not None:
            for name, field in {
                "edit_text": "tg_edit_ms",
                "edit_reply_markup": "tg_edit_ms",
                "answer": "tg_send_ms",
                "answer_document": "tg_send_ms",
                "answer_photo": "tg_send_ms",
            }.items():
                original = getattr(message, name, None)
                if original is not None and not getattr(original, "_astro_timed", False):
                    try:
                        object.__setattr__(message, name, InstantCallbackAnswerMiddleware._timed_method(original, field))
                    except Exception:
                        pass
        bot = getattr(event, "bot", None)
        if bot is not None:
            for name, field in {
                "send_message": "tg_send_ms",
                "send_photo": "tg_send_ms",
                "send_document": "tg_send_ms",
                "send_invoice": "tg_send_ms",
            }.items():
                original = getattr(bot, name, None)
                if original is not None and not getattr(original, "_astro_timed", False):
                    try:
                        object.__setattr__(bot, name, InstantCallbackAnswerMiddleware._timed_method(original, field))
                    except Exception:
                        pass

    @staticmethod
    def _timed_method(original: Any, field: str) -> Any:
        async def wrapped(*args: Any, **kwargs: Any) -> Any:
            start = perf_counter()
            try:
                return await original(*args, **kwargs)
            finally:
                add_perf_time(field, start)

        setattr(wrapped, "_astro_timed", True)
        return wrapped


class RateLimitMiddleware(BaseMiddleware):
    _INCREMENT_SCRIPT = """
        local current = redis.call('INCR', KEYS[1])
        if current == 1 then
            redis.call('EXPIRE', KEYS[1], ARGV[1])
        end
        return current
    """

    def __init__(self, scope: str, limit_per_minute: int):
        self.scope = scope
        self.limit_per_minute = limit_per_minute

    async def __call__(
        self,
        handler: Callable[[TelegramObject, dict[str, Any]], Awaitable[Any]],
        event: TelegramObject,
        data: dict[str, Any],
    ) -> Any:
        if isinstance(event, Message):
            text = (event.text or "").strip().casefold()
            if text.startswith("/start") or text in {"/menu", "/cancel"}:
                return await handler(event, data)
        services: ServiceContainer = data["services"]
        telegram_user = getattr(event, "from_user", None)
        if telegram_user is None or services.cache.client is None:
            return await handler(event, data)
        key = services.cache.key("rate", self.scope, telegram_user.id)
        cache_start = perf_counter()
        try:
            count = int(await services.cache.client.eval(self._INCREMENT_SCRIPT, 1, key, 60))
        finally:
            add_perf_time("cache_ms", cache_start)
        if count > self.limit_per_minute:
            if isinstance(event, CallbackQuery):
                await event.answer("Please slow down and try again in a moment.", show_alert=True)
            elif isinstance(event, Message):
                await event.answer("Please slow down and try again in a moment.")
            return None
        return await handler(event, data)


class CallbackDebounceMiddleware(BaseMiddleware):
    CRITICAL_ACTIONS = {
        "chk:confirm_balance",
        "chk:skip_screenshot",
        "dpa:skip_screenshot",
        "atop:approve",
        "atop:reject",
        "ord:refund",
    }

    def __init__(self, ttl_ms: int = 600):
        self.ttl_ms = ttl_ms

    async def __call__(
        self,
        handler: Callable[[TelegramObject, dict[str, Any]], Awaitable[Any]],
        event: TelegramObject,
        data: dict[str, Any],
    ) -> Any:
        if not isinstance(event, CallbackQuery):
            return await handler(event, data)
        callback_data = event.data or ""
        if any(callback_data.startswith(action) for action in self.CRITICAL_ACTIONS):
            return await handler(event, data)
        services: ServiceContainer = data["services"]
        if services.cache.client is None or event.from_user is None:
            return await handler(event, data)
        message_id = event.message.message_id if event.message is not None else 0
        key = services.cache.key(
            "debounce",
            "callback",
            event.from_user.id,
            message_id,
            callback_data,
        )
        cache_start = perf_counter()
        try:
            acquired = await services.cache.client.set(key, "1", nx=True, px=self.ttl_ms)
        finally:
            add_perf_time("cache_ms", cache_start)
        if not acquired:
            await event.answer()
            return None
        return await handler(event, data)


class PaymentSessionCleanupMiddleware(BaseMiddleware):
    MAIN_TEXTS = {
        "🛍 Shop Now",
        "🛍 Products",
        "📦 Products",
        "📦 My Orders",
        "📦 Orders",
        "👤 Profile",
        "👤 My Account",
        "💰 Add Balance",
        "💳 Deposit",
        "💰 Deposit",
        "🎁 Referral",
        "🤝 Referral",
        "🎰 Lucky Spin",
        "🎡 Lucky Spin",
        "🎫 Support Center",
        "📞 Support",
        "ℹ️ About",
    }

    @staticmethod
    def _is_navigation(event: TelegramObject) -> bool:
        if isinstance(event, CallbackQuery):
            return bool((event.data or "").startswith("menu:"))
        if isinstance(event, Message):
            text = (event.text or "").strip()
            return text.startswith("/start") or text == "/menu" or text in PaymentSessionCleanupMiddleware.MAIN_TEXTS
        return False

    async def __call__(
        self,
        handler: Callable[[TelegramObject, dict[str, Any]], Awaitable[Any]],
        event: TelegramObject,
        data: dict[str, Any],
    ) -> Any:
        if self._is_navigation(event):
            services: ServiceContainer = data["services"]
            await cancel_unfinished_payment_session_if_any(
                data.get("state"),
                data.get("db_user"),
                services,
                trigger=(event.data if isinstance(event, CallbackQuery) else getattr(event, "text", "")) or "",
            )
        return await handler(event, data)
