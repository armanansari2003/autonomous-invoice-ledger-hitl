from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from src.channels import telegram_adapter
from src.core.exceptions import DuplicateDocumentError, InvalidDocumentError


def _fake_settings(*, allowed_ids: list[int] | None = None, max_mb: int = 15, enabled: bool = True, mode: str = "polling") -> SimpleNamespace:
    return SimpleNamespace(
        telegram_allowed_user_ids=allowed_ids if allowed_ids is not None else [1001],
        telegram_max_file_size_mb=max_mb,
        telegram_enabled=enabled,
        telegram_mode=mode,
        telegram_bot_token=SimpleNamespace(get_secret_value=lambda: "123456:ABC-DEF"),
    )


def _fake_update(
    *,
    user_id: int = 1001,
    chat_id: int = 1001,
    chat_type: str = "private",
    message_id: int = 55,
    text: str | None = None,
    document: Any = None,
    photo: list[Any] | None = None,
) -> tuple[SimpleNamespace, SimpleNamespace]:
    reply_text = AsyncMock()
    send_chat_action = AsyncMock()
    send_message = AsyncMock()

    tg_file = SimpleNamespace(
        download_as_bytearray=AsyncMock(return_value=bytearray(b"%PDF-1.4 invoice bytes")),
    )
    get_file = AsyncMock(return_value=tg_file)

    msg = SimpleNamespace(
        message_id=message_id,
        text=text,
        document=document,
        photo=photo,
        reply_text=reply_text,
    )
    user = SimpleNamespace(
        id=user_id,
        username="armaan_dev",
        full_name="Armaan Ansari",
    )
    chat = SimpleNamespace(
        id=chat_id,
        type=chat_type,
    )
    update = SimpleNamespace(
        effective_message=msg,
        effective_user=user,
        effective_chat=chat,
    )
    context = SimpleNamespace(
        bot=SimpleNamespace(
            send_chat_action=send_chat_action,
            get_file=get_file,
            send_message=send_message,
        )
    )
    return update, context


def test_unauthorized_user_is_rejected_on_media_and_start() -> None:
    async def _run() -> None:
        update, context = _fake_update(user_id=9999)
        with patch.object(telegram_adapter, "get_telegram_settings", return_value=_fake_settings(allowed_ids=[1001])):
            await telegram_adapter.handle_start_command(update, context)
            await telegram_adapter.handle_inbound_media(update, context)

        assert update.effective_message.reply_text.await_count == 2
        first_msg = update.effective_message.reply_text.await_args_list[0].args[0]
        assert "Unauthorized" in first_msg
        assert "9999" in first_msg

    asyncio.run(_run())


def test_unsupported_message_prompts_for_invoice_file_or_photo() -> None:
    async def _run() -> None:
        update, context = _fake_update(user_id=1001, text="hello")
        with patch.object(telegram_adapter, "get_telegram_settings", return_value=_fake_settings(allowed_ids=[1001])):
            await telegram_adapter.handle_unsupported_message(update, context)

        update.effective_message.reply_text.assert_awaited_once()
        reply = update.effective_message.reply_text.await_args.args[0]
        assert "Photo" in reply and "PDF" in reply

    asyncio.run(_run())


def test_video_as_document_resolves_video_mime_and_triggers_invalid_document_reply() -> None:
    async def _run() -> None:
        doc = SimpleNamespace(
            file_id="file_mp4_1",
            file_unique_id="u_mp4_1",
            file_name="invoice.mp4",
            mime_type=None,
            file_size=1024,
        )
        update, context = _fake_update(user_id=1001, document=doc)

        async def _fake_dispatch(**kwargs: Any) -> dict[str, Any]:
            assert kwargs["mime_type"] == "video/mp4"
            raise InvalidDocumentError("Only PDF, PNG, JPEG, and WEBP are allowed.")

        with (
            patch.object(telegram_adapter, "get_telegram_settings", return_value=_fake_settings(allowed_ids=[1001])),
            patch.object(telegram_adapter, "ingest_and_dispatch_channel_document", side_effect=_fake_dispatch),
        ):
            await telegram_adapter.handle_inbound_media(update, context)

        reply = update.effective_message.reply_text.await_args.args[0]
        assert "Invalid Document" in reply

    asyncio.run(_run())


def test_duplicate_document_blocks_without_queued_message() -> None:
    async def _run() -> None:
        doc = SimpleNamespace(
            file_id="file_dup_1",
            file_unique_id="u_dup_1",
            file_name="dup_inv.pdf",
            mime_type="application/pdf",
            file_size=2048,
        )
        update, context = _fake_update(user_id=1001, document=doc)
        dup_exc = DuplicateDocumentError(
            message="Duplicate detected",
            existing_record={"match_type": "VISUAL_PHASH", "source": "VERIFIED_LEDGER"},
        )

        with (
            patch.object(telegram_adapter, "get_telegram_settings", return_value=_fake_settings(allowed_ids=[1001])),
            patch.object(telegram_adapter, "ingest_and_dispatch_channel_document", side_effect=dup_exc),
        ):
            await telegram_adapter.handle_inbound_media(update, context)

        reply = update.effective_message.reply_text.await_args.args[0]
        assert "Duplicate Invoice Blocked" in reply
        assert "VISUAL_PHASH" in reply

    asyncio.run(_run())


def test_valid_photo_dispatches_queues_reply_and_sends_completion_summary() -> None:
    async def _run() -> None:
        photos = [
            SimpleNamespace(file_id="p_small", file_unique_id="u_p1", file_size=500),
            SimpleNamespace(file_id="p_large", file_unique_id="u_p2", file_size=4096),
        ]
        update, context = _fake_update(user_id=1001, photo=photos)
        captured_callbacks: dict[str, Any] = {}

        async def _fake_dispatch(**kwargs: Any) -> dict[str, Any]:
            assert kwargs["original_filename"] == "tg_photo_u_p2.jpg"
            assert kwargs["mime_type"] == "image/jpeg"
            assert kwargs["ingest_source"] == "TELEGRAM"
            captured_callbacks["on_complete"] = kwargs["on_complete"]
            return {"job_id": "job_tg_1", "thread_id": "thr_tg_1"}

        with (
            patch.object(telegram_adapter, "get_telegram_settings", return_value=_fake_settings(allowed_ids=[1001])),
            patch.object(telegram_adapter, "ingest_and_dispatch_channel_document", side_effect=_fake_dispatch),
        ):
            await telegram_adapter.handle_inbound_media(update, context)

            queued_text = update.effective_message.reply_text.await_args.args[0]
            assert "Document Received & Queued" in queued_text
            assert "thr_tg_1" in queued_text

            await captured_callbacks["on_complete"](
                {
                    "status": "VERIFIED",
                    "thread_id": "thr_tg_1",
                    "extracted_invoice": {
                        "vendor_name": "Acme_Supplies",
                        "invoice_number": "INV-88",
                        "currency": "USD",
                        "total_amount": 120.5,
                    },
                }
            )

        context.bot.send_message.assert_awaited_once()
        sent_kwargs = context.bot.send_message.await_args.kwargs
        assert sent_kwargs["chat_id"] == 1001
        assert sent_kwargs["reply_to_message_id"] == 55
        assert "Invoice Verified & Posted to Ledger" in sent_kwargs["text"]

    asyncio.run(_run())


def test_stop_telegram_bot_cancels_active_tasks_and_stops_app() -> None:
    async def _run() -> None:
        mock_updater = SimpleNamespace(running=True, stop=AsyncMock())
        mock_app = SimpleNamespace(
            updater=mock_updater,
            running=True,
            stop=AsyncMock(),
            shutdown=AsyncMock(),
        )
        telegram_adapter._telegram_app = mock_app
        cancel_mock = AsyncMock()

        with patch.object(telegram_adapter, "cancel_active_channel_tasks", cancel_mock):
            await telegram_adapter.stop_telegram_bot()

        cancel_mock.assert_awaited_once()
        mock_updater.stop.assert_awaited_once()
        mock_app.stop.assert_awaited_once()
        mock_app.shutdown.assert_awaited_once()
        assert telegram_adapter._telegram_app is None

    asyncio.run(_run())