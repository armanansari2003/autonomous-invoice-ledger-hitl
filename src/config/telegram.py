from __future__ import annotations

from functools import lru_cache
from typing import Any, Literal

from pydantic import Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class TelegramSettings(BaseSettings):
    # 1. Core Bot Credentials & Mode
    telegram_enabled: bool = Field(
        default=False,
        description="Enable or disable Telegram ingestion bot",
    )
    telegram_bot_token: SecretStr | None = Field(
        default=None,
        description="BotFather API token for Telegram bot",
    )
    telegram_mode: Literal["polling", "webhook"] = Field(
        default="polling",
        description="Bot update delivery mode (polling for local dev, webhook for production)",
    )

    # 2. Security & Access Control
    telegram_webhook_secret: SecretStr | None = Field(
        default=None,
        description="Secret token to verify incoming Telegram webhook requests",
    )
    telegram_allowed_user_ids: list[int] = Field(
        default_factory=list,
        description="Whitelist of authorized Telegram user IDs allowed to submit documents",
    )

    # 3. File & Runtime Controls
    telegram_max_file_size_mb: int = Field(
        default=15,
        ge=1,
        le=20,
        description="Max allowed document size in MB (aligned with 15MB Stage 1 limit)",
    )
    telegram_request_timeout_seconds: int = Field(default=30, ge=5, le=120)

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
    )

    @field_validator("telegram_allowed_user_ids", mode="before")
    @classmethod
    def _parse_allowed_user_ids(cls, value: Any) -> list[int]:
        if value is None or value == "":
            return []
        if isinstance(value, int):
            return [value]
        if isinstance(value, str):
            raw = value.strip().strip("[]")
            if not raw:
                return []
            return [int(item.strip()) for item in raw.split(",") if item.strip()]
        if isinstance(value, (list, tuple, set)):
            return [int(item) for item in value]
        return value

    @model_validator(mode="after")
    def _validate_enabled_token(self) -> TelegramSettings:
        if self.telegram_enabled:
            token = self.telegram_bot_token.get_secret_value().strip() if self.telegram_bot_token else ""
            if not token:
                raise ValueError("TELEGRAM_BOT_TOKEN is required when TELEGRAM_ENABLED=true.")
        return self


@lru_cache
def get_telegram_settings() -> TelegramSettings:
    """Singleton Telegram ingestion bot settings."""
    return TelegramSettings()
