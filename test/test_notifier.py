from __future__ import annotations

import asyncio
import json
from typing import Any
from unittest.mock import AsyncMock, patch

from src.channels import notifier
from src.channels import telegram_adapter as tg_mod


def test_skips_unsupported_status_and_api_upload_source() -> None:
    async def _run() -> None:
        send_tg_mock = AsyncMock(return_value=True)
        get_meta_mock = lambda _tid: {
            "ingest_source": "API_UPLOAD",
            "source_metadata": {},
            "original_filename": "inv.pdf",
        }

        with (
            patch.object(notifier, "send_telegram_hitl_decision_notification", send_tg_mock),
            patch.object(notifier, "get_job_channel_metadata", side_effect=get_meta_mock),
        ):
            # Unsupported final_status should return False immediately
            res_invalid_status = await notifier.notify_channel_hitl_decision(
                thread_id="thr_1",
                final_status="PENDING_HITL",
                reviewed_by="accountant_1",
            )
            assert res_invalid_status is False

            # API_UPLOAD source should skip channel notification and return False
            res_api = await notifier.notify_channel_hitl_decision(
                thread_id="thr_1",
                final_status="VERIFIED",
                reviewed_by="accountant_1",
            )
            assert res_api is False

        send_tg_mock.assert_not_awaited()

    asyncio.run(_run())


def test_routes_telegram_notification_and_parses_json_string_metadata() -> None:
    async def _run() -> None:
        send_tg_mock = AsyncMock(return_value=True)
        meta_json = json.dumps({"telegram_chat_id": 1001, "telegram_message_id": 77})
        get_meta_mock = lambda _tid: {
            "ingest_source": "telegram",
            "source_metadata": meta_json,
            "original_filename": "supplier_bill.pdf",
        }
        invoice_data: dict[str, Any] = {
            "vendor_name": "Apex Traders",
            "invoice_number": "INV-2026-09",
            "currency": "USD",
            "total_amount": 450.0,
        }

        with (
            patch.object(notifier, "send_telegram_hitl_decision_notification", send_tg_mock),
            patch.object(notifier, "get_job_channel_metadata", side_effect=get_meta_mock),
        ):
            ok = await notifier.notify_channel_hitl_decision(
                thread_id="thr_tg_99",
                final_status="rejected",
                reviewed_by="finance_lead",
                reason="Duplicate PO number",
                extracted_invoice=invoice_data,
            )

        assert ok is True
        send_tg_mock.assert_awaited_once_with(
            thread_id="thr_tg_99",
            final_status="REJECTED",
            reviewed_by="finance_lead",
            reason="Duplicate PO number",
            original_filename="supplier_bill.pdf",
            source_metadata={"telegram_chat_id": 1001, "telegram_message_id": 77},
            extracted_invoice=invoice_data,
        )

    asyncio.run(_run())


def test_handles_metadata_lookup_and_notifier_errors_gracefully() -> None:
    async def _run() -> None:
        # 1. DB metadata lookup error -> returns False without raising
        with (
            patch.object(notifier, "get_job_channel_metadata", side_effect=RuntimeError("DB timeout")),
            patch.object(notifier, "send_telegram_hitl_decision_notification", AsyncMock()) as tg_mock,
        ):
            assert (
                await notifier.notify_channel_hitl_decision(
                    thread_id="thr_err_1",
                    final_status="VERIFIED",
                    reviewed_by="reviewer",
                )
                is False
            )
            tg_mock.assert_not_awaited()

        # 2. Telegram notifier raises exception -> returns False without raising
        with (
            patch.object(
                notifier,
                "get_job_channel_metadata",
                return_value={"ingest_source": "TELEGRAM", "source_metadata": {}},
            ),
            patch.object(
                notifier,
                "send_telegram_hitl_decision_notification",
                AsyncMock(side_effect=RuntimeError("Telegram API 502")),
            ),
        ):
            assert (
                await notifier.notify_channel_hitl_decision(
                    thread_id="thr_err_2",
                    final_status="VERIFIED",
                    reviewed_by="reviewer",
                )
                is False
            )

    asyncio.run(_run())


def test_telegram_adapter_decision_message_formatting_and_reply_threading() -> None:
    async def _run() -> None:
        fake_bot = AsyncMock()

        class FakeApp:
            bot = fake_bot

        with patch.object(tg_mod, "_telegram_app", FakeApp()):
            # 1. REJECT notification with reason and reply_to_message_id
            sent_reject = await tg_mod.send_telegram_hitl_decision_notification(
                thread_id="thr_tg_501",
                final_status="REJECTED",
                reviewed_by="owner@company.com",
                reason="DUPLICATED INVOICES FOUND",
                original_filename="receipt_scan.jpg",
                source_metadata={"telegram_chat_id": 59324001, "telegram_message_id": 112},
                extracted_invoice={"vendor_name": "ABC_Traders", "invoice_number": "INV-501"},
            )
            assert sent_reject is True
            reject_kwargs = fake_bot.send_message.await_args.kwargs
            assert reject_kwargs["chat_id"] == 59324001
            assert reject_kwargs["reply_to_message_id"] == 112
            assert "HITL Rejected" in reject_kwargs["text"]
            assert "DUPLICATED INVOICES FOUND" in reject_kwargs["text"]

            # 2. VERIFIED / APPROVE notification
            sent_approve = await tg_mod.send_telegram_hitl_decision_notification(
                thread_id="thr_tg_502",
                final_status="VERIFIED",
                reviewed_by="HUMAN",
                original_filename="clean_bill.pdf",
                source_metadata={"telegram_chat_id": 59324001},
                extracted_invoice={"vendor_name": "XYZ Pvt Ltd", "invoice_number": "INV-502"},
            )
            assert sent_approve is True
            approve_text = fake_bot.send_message.await_args.kwargs["text"]
            assert "HITL Approved & Verified" in approve_text
            assert "INV-502" in approve_text

    asyncio.run(_run())
