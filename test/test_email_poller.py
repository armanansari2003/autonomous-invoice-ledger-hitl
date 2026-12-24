from __future__ import annotations

import asyncio
from email.message import EmailMessage
from typing import Any

import pytest

from src.channels import email_poller
from src.config.email_config import EmailChannelSettings


def _make_raw_email(
    *,
    sender: str = "vendor@billing.com",
    subject: str = "Invoice #900",
    pdf_bytes: bytes = b"%PDF-1.4\n1 0 obj\n<<>>\nendobj\n%%EOF\n",
) -> bytes:
    msg = EmailMessage()
    msg["From"] = sender
    msg["Subject"] = subject
    msg["Message-ID"] = "<inv-900@billing.com>"
    msg["Date"] = "Mon, 14 Dec 2026 11:00:00 +0545"
    msg.set_content("Attached invoice.")
    msg.add_attachment(
        pdf_bytes,
        maintype="application",
        subtype="pdf",
        filename="inv_900.pdf",
    )
    return msg.as_bytes()


def _make_settings(**overrides: Any) -> EmailChannelSettings:
    defaults: dict[str, Any] = {
        "email_enabled": True,
        "email_imap_host": "imap.example.com",
        "email_imap_port": 993,
        "email_username": "ledger@company.com",
        "email_password": "app-password-123",
        "email_mailbox": "INBOX",
        "email_poll_interval_seconds": 30,
        "email_socket_timeout_seconds": 15,
        "email_max_messages_per_poll": 20,
        "email_allowed_senders": "",
        "email_subject_keywords": "",
        "email_non_match_policy": "leave_unread",
        "email_min_image_bytes": 10240,
    }
    defaults.update(overrides)
    return EmailChannelSettings(**defaults)


def _reset_telemetry(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        email_poller,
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
    )


def test_poll_ingests_attachment_triggers_workflow_and_marks_seen(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def _run() -> None:
        _reset_telemetry(monkeypatch)
        cfg = _make_settings()
        raw_email = _make_raw_email()
        seen_calls: list[list[bytes]] = []
        batch_calls: list[dict[str, Any]] = []
        workflow_threads: list[str] = []

        monkeypatch.setattr(email_poller, "get_email_settings", lambda: cfg)
        monkeypatch.setattr(
            email_poller,
            "_fetch_unseen_messages_sync",
            lambda _cfg: [
                email_poller._FetchedMessage(uid=b"101", uid_str="101", raw_bytes=raw_email)
            ],
        )
        monkeypatch.setattr(
            email_poller,
            "_mark_uids_seen_sync",
            lambda _cfg, uids: seen_calls.append(list(uids)),
        )
        monkeypatch.setattr(
            email_poller,
            "build_initial_state",
            lambda **kwargs: {"thread_id": kwargs["thread_id"], "job_id": kwargs["job_id"]},
        )

        async def _fake_ingest_batch(
            items: Any,
            *,
            ingest_source: str,
            shared_metadata: dict[str, Any],
            on_item_queued: Any,
        ) -> dict[str, Any]:
            batch_calls.append(
                {
                    "count": len(items),
                    "ingest_source": ingest_source,
                    "shared_metadata": shared_metadata,
                }
            )
            queued_item = {
                "job_id": "job-1",
                "thread_id": "thread-1",
                "storage_bucket": "invoices",
                "storage_path": "email/inv_900.pdf",
                "original_filename": "inv_900.pdf",
                "mime_type": "application/pdf",
                "file_sha256": "abc123",
            }
            if on_item_queued:
                on_item_queued(queued_item)
            return {"queued_count": 1}

        async def _fake_run_workflow(state: dict[str, Any]) -> None:
            workflow_threads.append(str(state["thread_id"]))

        monkeypatch.setattr(email_poller, "ingest_document_batch", _fake_ingest_batch)
        monkeypatch.setattr(email_poller, "run_document_workflow", _fake_run_workflow)

        result = await email_poller.poll_email_inbox_once()
        if email_poller._background_workflows:
            await asyncio.gather(*list(email_poller._background_workflows))

        assert result == {"scanned": 1, "queued": 1}
        assert len(batch_calls) == 1
        assert batch_calls[0]["ingest_source"] == "EMAIL"
        assert batch_calls[0]["shared_metadata"]["sender_email"] == "vendor@billing.com"
        assert seen_calls == [[b"101"]]
        assert workflow_threads == ["thread-1"]
        assert email_poller.get_email_channel_status()["status"] == "active"

    asyncio.run(_run())


def test_non_matching_email_respects_leave_unread_policy(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def _run() -> None:
        _reset_telemetry(monkeypatch)
        cfg = _make_settings(
            email_allowed_senders="approved@vendor.com",
            email_non_match_policy="leave_unread",
        )
        raw_email = _make_raw_email(sender="stranger@other.com")
        seen_calls: list[list[bytes]] = []

        monkeypatch.setattr(email_poller, "get_email_settings", lambda: cfg)
        monkeypatch.setattr(
            email_poller,
            "_fetch_unseen_messages_sync",
            lambda _cfg: [
                email_poller._FetchedMessage(uid=b"202", uid_str="202", raw_bytes=raw_email)
            ],
        )
        monkeypatch.setattr(
            email_poller,
            "_mark_uids_seen_sync",
            lambda _cfg, uids: seen_calls.append(list(uids)),
        )

        result = await email_poller.poll_email_inbox_once()

        assert result == {"scanned": 1, "queued": 0}
        assert seen_calls == []

    asyncio.run(_run())


def test_skips_when_poll_lock_is_already_held(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def _run() -> None:
        _reset_telemetry(monkeypatch)
        cfg = _make_settings()
        monkeypatch.setattr(email_poller, "get_email_settings", lambda: cfg)

        async with email_poller._poll_lock:
            result = await email_poller.poll_email_inbox_once()

        assert result == {"scanned": 0, "queued": 0}

    asyncio.run(_run())