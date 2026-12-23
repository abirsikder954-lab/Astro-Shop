from __future__ import annotations

import logging
from collections.abc import Iterable, Mapping
from typing import Any

from aiogram.exceptions import TelegramAPIError

logger = logging.getLogger(__name__)

_MESSAGE_ID_KEYS = (
    "instruction",
    "invoice",
    "cancel",
    "stars_instruction_message_id",
    "stars_invoice_message_id",
    "stars_cancel_message_id",
)


async def cleanup_stars_messages(
    bot: Any,
    chat_id: int,
    records: Mapping[str, Any] | Iterable[Mapping[str, Any]],
    *,
    exclude_message_ids: set[int] | None = None,
) -> None:
    source = [records] if isinstance(records, Mapping) else list(records)
    excluded = exclude_message_ids or set()
    message_ids = {
        int(record[key])
        for record in source
        for key in _MESSAGE_ID_KEYS
        if record.get(key) is not None and int(record[key]) not in excluded
    }
    for message_id in message_ids:
        try:
            await bot.delete_message(chat_id=chat_id, message_id=message_id)
        except TelegramAPIError as exc:
            logger.warning(
                "STARS_MESSAGE_CLEANUP_SKIPPED chat_id=%s message_id=%s error=%s",
                chat_id,
                message_id,
                type(exc).__name__,
            )
