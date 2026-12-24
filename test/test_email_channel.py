from __future__ import annotations

import asyncio
from email.message import EmailMessage
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

from src.channels import email_notifier as en_mod
from src.channels import email_poller as ep_mod
from src.channels.email_parser import parse_raw_email_message
from src.config.email_config import EmailChannelSettings


def _build_sample_email_bytes(
    *,
    sender: str = "Vendor Billing <billing@vendor.com>",
    subject: str = "Invoice #INV-900",
    include_small_inline_logo: bool = True,
    pdf_count: int = 2,
) -> bytes:
    msg = EmailMessage()
    msg["From"] = sender
    msg["To"] = "ledger@company.com"
    msg["Subject"] = subject
    msg["Message-ID"] = "<msg-900@vendor.com>"
    msg.set_content("Please find attached invoices.")

    if include_small_inline_logo:
        # 500-byte inline PNG signature icon (< 10 KB threshold -> should be skipped)
        msg.add_attachment(
            b"\x89PNG\r\n\x1a\n" + (b"\x00" * 492),
            maintype="image",
            subtype="png",
            filename="logo.png",
            cid="<logo123>",
            disposition="inline",
        )

    for idx in range(pdf_count):
        msg.add_attachment(
            b"%PDF-1.4 sample invoice bytes",
            maintype="application",
            subtype="pdf",
            filename=f"invoice_{idx + 1}.pdf",
        )

    return msg.as_bytes()


def test_parse_raw_email_extracts_pdfs_and_skips_inline_signature_logo() -> None:
    raw = _build_sample_email_bytes(include_small_inline_logo=True, pdf_count=2)
    envelope = parse_raw_email_message(raw, min_inline_image_bytes=10240)

    assert envelope.sender_email == "billing@vendor.com"
    assert envelope.sender_name == "Vendor Billing"
    assert envelope.subject == "Invoice #INV-900"
    assert envelope.message_id == "<msg-900@vendor.com>"
    assert len(envelope.attachments) == 2
    assert envelope.attachments[0].filename == "invoice_1.pdf"
    assert envelope.attachments[1].filename == "invoice_2.pdf"
    assert any("logo.png" in s for s in envelope.skipped_attachments)


def test_poll_email_inbox_once_ingests_batch_and_marks_seen() -> None:
    async def _run() -> None:
        cfg = EmailChannelSettings(
            email_enabled=True,
            email_imap_host="imap.gmail.com",
            email_username="ledger@company.com",
            email_password="secretpassword",
            email_allowed_senders="billing@vendor.com",
        )
        raw_email = _build_sample_email_bytes(pdf_count=2)
        fetched = [ep_mod._FetchedMessage(uid=b"42", uid_str="42", raw_bytes=raw_email)]

        mock_batch = AsyncMock(
            return_value={
                "batch_id": "BATCH-TEST-01",
                "queued_count": 2,
                "duplicate_count": 0,
                "invalid_count": 0,
                "failed_count": 0,
                "results": [],
            }
        )
        mock_mark_seen = MagicMock()

        with (
            patch.object(ep_mod, "get_email_settings", return_value=cfg),
            patch.object(ep_mod, "_fetch_unseen_messages_sync", return_value=fetched),
            patch.object(ep_mod, "_mark_uids_seen_sync", mock_mark_seen),
            patch.object(ep_mod, "ingest_document_batch", mock_batch),
            patch.object(
                ep_mod,
                "_telemetry",
                {
                    "status": "disabled",
                    "mode": "imap_polling",
                    "last_poll_at": None,
                    "last_success_at": None,
                    "last_error": None,
                    "emails_processed_count": 0,
                    "attachments_queued_count": 0,
                },
            ),
        ):
            stats: dict[str, Any] = await ep_mod.poll_email_inbox_once()

        assert stats == {"scanned": 1, "queued": 2}
        mock_batch.assert_awaited_once()
        assert mock_batch.await_args.kwargs["ingest_source"] == "EMAIL"
        mock_mark_seen.assert_called_once_with(cfg, [b"42"])

    asyncio.run(_run())


def test_send_email_hitl_reply_sets_thread_headers() -> None:
    async def _run() -> None:
        cfg = EmailChannelSettings(
            email_smtp_reply_enabled=True,
            email_smtp_host="smtp.gmail.com",
            email_username="ledger@company.com",
            email_password="secretpassword",
        )
        sent_messages: list[EmailMessage] = []

        def fake_smtp_send(_cfg: EmailChannelSettings, msg: EmailMessage) -> None:
            sent_messages.append(msg)

        with (
            patch.object(en_mod, "get_email_settings", return_value=cfg),
            patch.object(en_mod, "_send_smtp_message_sync", side_effect=fake_smtp_send),
        ):
            ok = await en_mod.send_email_hitl_decision_notification(
                thread_id="thr_email_1",
                final_status="REJECTED",
                reviewed_by="Senior Accountant",
                reason="Missing Vendor PAN/VAT number",
                original_filename="invoice_1.pdf",
                source_metadata={
                    "sender_email": "billing@vendor.com",
                    "sender_name": "Vendor Billing",
                    "subject": "Invoice #INV-900",
                    "message_id": "<msg-900@vendor.com>",
                },
            )

        assert ok is True
        assert len(sent_messages) == 1
        sent = sent_messages[0]
        assert sent["To"] == "billing@vendor.com"
        assert sent["Subject"] == "Re: Invoice #INV-900"
        assert sent["In-Reply-To"] == "<msg-900@vendor.com>"
        assert "Missing Vendor PAN/VAT number" in sent.get_content()

    asyncio.run(_run())