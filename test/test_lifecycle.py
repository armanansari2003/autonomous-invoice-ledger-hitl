from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any

import pytest

# Replace `src.channels.channel_lifecycle` with your actual lifecycle module path if different
from src.channels import lifecycle as channel_lifecycle


def _reset_lifecycle_globals(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(channel_lifecycle, "_LAST_TELEGRAM_STARTUP_ERROR", None)
    monkeypatch.setattr(channel_lifecycle, "_LAST_EMAIL_STARTUP_ERROR", None)


def test_start_and_stop_channels_isolates_errors_and_drains_tasks(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def _run() -> None:
        _reset_lifecycle_globals(monkeypatch)
        events: list[str] = []

        async def _boom_telegram() -> None:
            events.append("tg_start_attempt")
            raise RuntimeError("Telegram token invalid")

        def _start_email_ok() -> bool:
            events.append("email_start")
            return True

        async def _stop_telegram_ok() -> None:
            events.append("tg_stop")

        async def _stop_email_ok() -> None:
            events.append("email_stop")

        async def _cancel_tasks_ok() -> None:
            events.append("cancel_tasks")

        monkeypatch.setattr(channel_lifecycle, "start_telegram_bot", _boom_telegram)
        monkeypatch.setattr(channel_lifecycle, "start_email_poller", _start_email_ok)
        monkeypatch.setattr(channel_lifecycle, "stop_telegram_bot", _stop_telegram_ok)
        monkeypatch.setattr(channel_lifecycle, "stop_email_poller", _stop_email_ok)
        monkeypatch.setattr(channel_lifecycle, "cancel_active_channel_tasks", _cancel_tasks_ok)

        await channel_lifecycle.start_all_channels()
        assert channel_lifecycle._LAST_TELEGRAM_STARTUP_ERROR == "Telegram token invalid"
        assert channel_lifecycle._LAST_EMAIL_STARTUP_ERROR is None

        await channel_lifecycle.stop_all_channels()
        assert events == [
            "tg_start_attempt",
            "email_start",
            "tg_stop",
            "email_stop",
            "cancel_tasks",
        ]

    asyncio.run(_run())


def test_health_summary_does_not_override_disabled_email_with_stale_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _reset_lifecycle_globals(monkeypatch)
    monkeypatch.setattr(
        channel_lifecycle,
        "get_telegram_settings",
        lambda: SimpleNamespace(
            telegram_enabled=False,
            telegram_mode="polling",
            telegram_allowed_user_ids=[],
        ),
    )
    monkeypatch.setattr(
        channel_lifecycle,
        "get_email_channel_status",
        lambda: {
            "enabled": False,
            "status": "disabled",
            "mode": "imap_polling",
            "allowed_users_count": 0,
            "last_error": None,
        },
    )
    monkeypatch.setattr(channel_lifecycle, "_LAST_EMAIL_STARTUP_ERROR", "Old startup failure")

    summary: dict[str, Any] = channel_lifecycle.get_channels_health_summary()

    assert summary["email"]["enabled"] is False
    assert summary["email"]["status"] == "disabled"
    assert "last_error" not in summary["email"] or summary["email"]["last_error"] is None
    assert summary["whatsapp"] == {"enabled": False, "status": "not_configured"}