from __future__ import annotations

import time
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Any


@dataclass
class CallbackProfile:
    data: str = ""
    user_ms: float = 0.0
    cache_ms: float = 0.0
    db_ms: float = 0.0
    handler_ms: float = 0.0
    tg_answer_ms: float = 0.0
    tg_edit_ms: float = 0.0
    tg_send_ms: float = 0.0
    total_ms: float = 0.0


current_callback_profile: ContextVar[CallbackProfile | None] = ContextVar("current_callback_profile", default=None)


def perf_counter() -> float:
    return time.perf_counter()


def add_perf_time(field: str, start: float) -> float:
    elapsed_ms = (time.perf_counter() - start) * 1000
    profile = current_callback_profile.get()
    if profile is not None and hasattr(profile, field):
        setattr(profile, field, float(getattr(profile, field)) + elapsed_ms)
    return elapsed_ms


def add_perf_value(field: str, elapsed_ms: float) -> None:
    profile = current_callback_profile.get()
    if profile is not None and hasattr(profile, field):
        setattr(profile, field, float(getattr(profile, field)) + elapsed_ms)


async def run_background(coro: Any, logger: Any, label: str) -> None:
    try:
        await coro
    except Exception:
        logger.exception("BACKGROUND_TASK_FAILED label=%s", label)
