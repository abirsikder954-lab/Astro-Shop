from __future__ import annotations

from decimal import Decimal
from functools import lru_cache
from pathlib import Path
import re

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    app_name: str = "ASTRO SHOP"
    environment: str = "production"
    debug: bool = False
    timezone: str = "Asia/Dhaka"
    currency: str = "USD"

    bot_token: str = Field(..., alias="BOT_TOKEN")
    ranger_token: str = Field("", alias="RANGER_TOKEN")
    bot_username: str = Field("your_bot", alias="BOT_USERNAME")
    admin_ids_raw: str = Field("", alias="ADMIN_IDS")
    support_username: str = Field("YOUR_SUPPORT_USERNAME", alias="SUPPORT_USERNAME")
    phone_verification_required: bool = Field(False, alias="PHONE_VERIFICATION_REQUIRED")

    base_url: str = Field(..., alias="BASE_URL")
    webhook_path: str = Field("/telegram/webhook", alias="WEBHOOK_PATH")
    webhook_secret: str = Field(..., alias="WEBHOOK_SECRET")

    database_dsn: str = Field(..., alias="DATABASE_DSN")
    db_min_pool_size: int = Field(5, alias="DB_MIN_POOL_SIZE")
    db_max_pool_size: int = Field(30, alias="DB_MAX_POOL_SIZE")
    db_command_timeout: int = Field(30, alias="DB_COMMAND_TIMEOUT")

    redis_dsn: str = Field("redis://localhost:6379/0", alias="REDIS_DSN")
    redis_key_prefix: str = Field("selling_bot", alias="REDIS_KEY_PREFIX")

    admin_panel_token: str = Field(..., alias="ADMIN_PANEL_TOKEN")
    secret_key: str = Field(..., alias="SECRET_KEY")
    admin_cookie_name: str = "selling_bot_admin"
    admin_session_ttl_seconds: int = 60 * 60 * 12

    rate_limit_messages_per_minute: int = Field(24, alias="RATE_LIMIT_MESSAGES_PER_MINUTE")
    rate_limit_callbacks_per_minute: int = Field(36, alias="RATE_LIMIT_CALLBACKS_PER_MINUTE")
    referral_bonus: Decimal = Field(Decimal("10.00"), alias="REFERRAL_BONUS")
    minimum_deposit_amount: Decimal = Field(Decimal("50.00"), alias="MINIMUM_DEPOSIT_AMOUNT")
    broadcast_batch_size: int = Field(40, alias="BROADCAST_BATCH_SIZE")
    broadcast_sleep_seconds: float = Field(0.08, alias="BROADCAST_SLEEP_SECONDS")

    uploads_dir: Path = Field(Path("uploads"), alias="UPLOADS_DIR")

    @field_validator("base_url")
    @classmethod
    def normalize_base_url(cls, value: str) -> str:
        return value.rstrip("/")

    @field_validator("webhook_path")
    @classmethod
    def normalize_webhook_path(cls, value: str) -> str:
        return value if value.startswith("/") else f"/{value}"

    @field_validator("webhook_secret")
    @classmethod
    def validate_webhook_secret(cls, value: str) -> str:
        if not re.fullmatch(r"[A-Za-z0-9_-]{1,256}", value):
            raise ValueError("WEBHOOK_SECRET may contain only letters, numbers, underscore, and hyphen")
        return value

    @property
    def webhook_url(self) -> str:
        return f"{self.base_url}{self.webhook_path}"

    @property
    def admin_ids(self) -> set[int]:
        ids: set[int] = set()
        for chunk in self.admin_ids_raw.replace(";", ",").split(","):
            item = chunk.strip()
            if item:
                ids.add(int(item))
        return ids


@lru_cache
def get_settings() -> Settings:
    return Settings()
