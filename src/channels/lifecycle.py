from __future__ import annotations

import logging
from typing import Any

from src.channels.base_bridge import cancel_active_channel_tasks
from src.channels.email_poller import (
    get_email_channel_status,
    start_email_poller,
    stop_email_poller,
)
from src.channels.telegram_adapter import start_telegram_bot, stop_telegram_bot
from src.config.telegram import get_telegram_settings

logger = logging.getLogger(__name__)

_LAST_TELEGRAM_STARTUP_ERROR: str | None = None
_LAST_EMAIL_STARTUP_ERROR: str | None = None


async def start_all_channels() -> None:
    """
    Starts all enabled omnichannel ingestion workers during FastAPI startup.
    Isolated per channel so an error in one channel never crashes the core API.
    """
    global _LAST_TELEGRAM_STARTUP_ERROR, _LAST_EMAIL_STARTUP_ERROR
    _LAST_TELEGRAM_STARTUP_ERROR = None
    _LAST_EMAIL_STARTUP_ERROR = None

    try:
        await start_telegram_bot()
    except Exception as exc:
        _LAST_TELEGRAM_STARTUP_ERROR = str(exc) or type(exc).__name__
        logger.exception("Failed to start Telegram ingestion channel: %s", exc)

    try:
        start_email_poller()
    except Exception as exc:
        _LAST_EMAIL_STARTUP_ERROR = str(exc) or type(exc).__name__
        logger.exception("Failed to start Email ingestion channel: %s", exc)


async def stop_all_channels() -> None:
    """
    Gracefully stops all active ingestion channels and drains in-flight background tasks
    before database pools and MCP servers are closed in main.py.
    """
    try:
        await stop_telegram_bot()
    except Exception as exc:
        logger.warning("Error stopping Telegram ingestion channel: %s", exc)

    try:
        await stop_email_poller()
    except Exception as exc:
        logger.warning("Error stopping Email ingestion channel: %s", exc)

    try:
        await cancel_active_channel_tasks()
    except Exception as exc:
        logger.warning("Error cancelling active channel background tasks: %s", exc)


def get_channels_health_summary() -> dict[str, Any]:
    """Returns live configuration and readiness summary for `/api/v1/channels/status`."""
    try:
        tg_settings = get_telegram_settings()
        is_enabled = bool(tg_settings.telegram_enabled)
        status = (
            "startup_error"
            if (is_enabled and _LAST_TELEGRAM_STARTUP_ERROR)
            else ("active" if is_enabled else "disabled")
        )
        telegram_info: dict[str, Any] = {
            "enabled": is_enabled,
            "status": status,
            "mode": tg_settings.telegram_mode,
            "allowed_users_count": len(tg_settings.telegram_allowed_user_ids),
        }
        if _LAST_TELEGRAM_STARTUP_ERROR:
            telegram_info["last_error"] = _LAST_TELEGRAM_STARTUP_ERROR
    except Exception as exc:
        logger.warning("Failed to read Telegram settings for health summary: %s", exc)
        telegram_info = {
            "enabled": False,
            "status": "config_error",
        }

    try:
        email_info = dict(get_email_channel_status())
        email_enabled = bool(email_info.get("enabled"))
        if email_enabled and _LAST_EMAIL_STARTUP_ERROR:
            email_info["status"] = "startup_error"
            email_info["last_error"] = _LAST_EMAIL_STARTUP_ERROR
    except Exception as exc:
        logger.warning("Failed to read Email channel status for health summary: %s", exc)
        email_info = {
            "enabled": False,
            "status": "config_error",
        }

    return {
        "telegram": telegram_info,
        "whatsapp": {
            "enabled": False,
            "status": "not_configured",
        },
        "email": email_info,
    }