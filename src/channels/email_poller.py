from __future__ import annotations

import asyncio
import imaplib
import logging
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

from src.channels.email_parser import ParsedEmailEnvelope, parse_raw_email_message
from src.config.email_config import EmailChannelSettings, get_email_settings
from src.multi_agents.state import build_initial_state
from src.services.batch_ingest_service import ingest_document_batch
from src.services.document_workflow_service import run_document_workflow

logger = logging.getLogger(__name__)

_poll_lock = asyncio.Lock()
_poller_task: asyncio.Task[None] | None = None
_background_workflows: set[asyncio.Task[Any]] = set()

_telemetry: dict[str, Any] = {
    "status": "disabled",
    "mode": "imap_polling",
    "last_poll_at": None,
    "last_success_at": None,
    "last_error": None,
    "emails_processed_count": 0,
    "attachments_queued_count": 0,
}


@dataclass(slots=True)
class _FetchedMessage:
    uid: bytes
    uid_str: str
    raw_bytes: bytes


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _connect_imap(cfg: EmailChannelSettings) -> imaplib.IMAP4_SSL:
    client = imaplib.IMAP4_SSL(
        host=cfg.email_imap_host,
        port=cfg.email_imap_port,
        timeout=cfg.email_socket_timeout_seconds,
    )
    client.login(cfg.email_username, cfg.email_password)
    status_code, _ = client.select(cfg.email_mailbox, readonly=False)
    if status_code != "OK":
        raise RuntimeError(f"Failed selecting mailbox '{cfg.email_mailbox}': {status_code}")
    return client


def _close_imap_quietly(client: imaplib.IMAP4_SSL | None) -> None:
    if client is None:
        return
    try:
        client.close()
    except Exception:
        pass
    try:
        client.logout()
    except Exception:
        pass


def _extract_rfc822_bytes(msg_data: Any) -> bytes | None:
    if not msg_data:
        return None
    for part in msg_data:
        if isinstance(part, tuple) and len(part) >= 2 and isinstance(part[1], (bytes, bytearray)):
            return bytes(part[1])
    return None


def _fetch_unseen_messages_sync(cfg: EmailChannelSettings) -> list[_FetchedMessage]:
    """Fetches unseen message bodies using BODY.PEEK[] in a single IMAP session."""
    client: imaplib.IMAP4_SSL | None = None
    messages: list[_FetchedMessage] = []
    try:
        client = _connect_imap(cfg)
        typ, data = client.uid("SEARCH", None, "UNSEEN")
        if typ != "OK" or not data or not data[0]:
            return []

        uids = [u for u in data[0].split() if u][: cfg.email_max_messages_per_poll]
        for uid in uids:
            uid_str = uid.decode("utf-8", errors="replace")
            try:
                fetch_typ, msg_data = client.uid("FETCH", uid, "(BODY.PEEK[])")
                if fetch_typ != "OK":
                    logger.warning("Failed fetching email uid=%s (%s)", uid_str, fetch_typ)
                    continue
                raw_bytes = _extract_rfc822_bytes(msg_data)
                if raw_bytes:
                    messages.append(_FetchedMessage(uid=uid, uid_str=uid_str, raw_bytes=raw_bytes))
            except Exception as exc:
                logger.warning("Error fetching email uid=%s: %s", uid_str, exc)
        return messages
    finally:
        _close_imap_quietly(client)


def _mark_uids_seen_sync(cfg: EmailChannelSettings, uids: list[bytes]) -> None:
    """Marks successfully processed UIDs as \\Seen in one IMAP session."""
    if not uids:
        return
    client: imaplib.IMAP4_SSL | None = None
    try:
        client = _connect_imap(cfg)
        for uid in uids:
            uid_str = uid.decode("utf-8", errors="replace")
            try:
                typ, _ = client.uid("STORE", uid, "+FLAGS", "(\\Seen)")
                if typ != "OK":
                    logger.warning("Failed marking uid=%s as \\Seen (%s)", uid_str, typ)
            except Exception as exc:
                logger.warning("Error marking uid=%s as \\Seen: %s", uid_str, exc)
    finally:
        _close_imap_quietly(client)


def _matches_sender_and_subject(
    sender_email: str,
    subject: str,
    cfg: EmailChannelSettings,
) -> tuple[bool, str]:
    allowed_senders = cfg.parsed_allowed_senders
    if allowed_senders and sender_email not in allowed_senders:
        return False, f"Sender '{sender_email}' not in EMAIL_ALLOWED_SENDERS"

    keywords = cfg.parsed_subject_keywords
    if keywords:
        subj_lower = (subject or "").lower()
        if not any(kw in subj_lower for kw in keywords):
            return False, "Subject did not match EMAIL_SUBJECT_KEYWORDS"

    return True, "matched"


def _schedule_workflow_task(ingest_res: dict[str, Any]) -> None:
    storage_path = str(ingest_res.get("storage_path") or "")
    initial_state = build_initial_state(
        job_id=str(ingest_res["job_id"]),
        thread_id=str(ingest_res["thread_id"]),
        storage_bucket=str(ingest_res["storage_bucket"]),
        storage_path=storage_path,
        original_filename=str(
            ingest_res.get("original_filename") or storage_path.rsplit("/", 1)[-1]
        ),
        mime_type=str(ingest_res.get("mime_type") or "application/octet-stream"),
        file_sha256=str(ingest_res["file_sha256"]),
    )

    async def _runner() -> None:
        try:
            await run_document_workflow(initial_state)
        except Exception:
            logger.exception(
                "Email-triggered workflow failed for thread_id=%s",
                initial_state.get("thread_id"),
            )

    task = asyncio.create_task(_runner())
    _background_workflows.add(task)
    task.add_done_callback(_background_workflows.discard)


async def _process_single_message(
    fetched: _FetchedMessage,
    envelope: ParsedEmailEnvelope,
    cfg: EmailChannelSettings,
) -> tuple[int, bool]:
    """
    Ingests valid attachments from one email.
    Returns `(queued_count, should_mark_seen)`.
    """
    allowed, skip_reason = _matches_sender_and_subject(
        envelope.sender_email,
        envelope.subject,
        cfg,
    )
    if not allowed or not envelope.attachments:
        reason = skip_reason if not allowed else "No valid PDF/image attachments"
        logger.info(
            "Skipping email uid=%s from='%s' (%s)",
            fetched.uid_str,
            envelope.sender_email,
            reason,
        )
        return 0, cfg.email_non_match_policy == "mark_seen"

    summary = await ingest_document_batch(
        envelope.attachments,
        ingest_source="EMAIL",
        shared_metadata={
            "sender_email": envelope.sender_email,
            "sender_name": envelope.sender_name,
            "subject": envelope.subject,
            "message_id": envelope.message_id,
            "email_date": envelope.date_header,
            "email_uid": fetched.uid_str,
        },
        on_item_queued=_schedule_workflow_task,
    )

    queued_now = int(summary.get("queued_count", 0))
    return queued_now, True


async def poll_email_inbox_once() -> dict[str, int]:
    """Executes a single non-overlapping IMAP inbox poll cycle."""
    cfg = get_email_settings()
    if not cfg.is_imap_configured:
        _telemetry["status"] = "disabled"
        return {"scanned": 0, "queued": 0}

    if _poll_lock.locked():
        logger.debug("Skipping overlapping IMAP poll cycle.")
        return {"scanned": 0, "queued": 0}

    async with _poll_lock:
        _telemetry["last_poll_at"] = _utc_now_iso()
        fetched_messages = await asyncio.to_thread(_fetch_unseen_messages_sync, cfg)

        scanned = 0
        total_queued = 0
        uids_to_mark_seen: list[bytes] = []
        per_message_errors = 0

        for fetched in fetched_messages:
            scanned += 1
            try:
                envelope = parse_raw_email_message(
                    fetched.raw_bytes,
                    min_inline_image_bytes=cfg.email_min_image_bytes,
                )
                queued_now, should_mark_seen = await _process_single_message(
                    fetched, envelope, cfg
                )
                total_queued += queued_now
                _telemetry["emails_processed_count"] += 1
                _telemetry["attachments_queued_count"] += queued_now
                if should_mark_seen:
                    uids_to_mark_seen.append(fetched.uid)
            except Exception as exc:
                per_message_errors += 1
                logger.exception(
                    "Failed processing email uid=%s (%s): %s",
                    fetched.uid_str,
                    type(exc).__name__,
                    exc,
                )

        if uids_to_mark_seen:
            await asyncio.to_thread(_mark_uids_seen_sync, cfg, uids_to_mark_seen)

        now_iso = _utc_now_iso()
        _telemetry["last_success_at"] = now_iso
        if per_message_errors > 0 and total_queued == 0 and scanned > 0:
            _telemetry["status"] = "degraded"
            _telemetry["last_error"] = f"{per_message_errors} email(s) failed during processing"
        else:
            _telemetry["status"] = "active"
            _telemetry["last_error"] = None

        return {"scanned": scanned, "queued": total_queued}


async def _email_polling_loop() -> None:
    cfg = get_email_settings()
    backoff = cfg.email_poll_interval_seconds
    logger.info(
        "Email-to-Ledger IMAP poller started (host=%s, mailbox=%s, interval=%ss).",
        cfg.email_imap_host,
        cfg.email_mailbox,
        cfg.email_poll_interval_seconds,
    )

    while True:
        try:
            await poll_email_inbox_once()
            backoff = cfg.email_poll_interval_seconds
        except asyncio.CancelledError:
            logger.info("Email-to-Ledger IMAP poller cancelled; shutting down cleanly.")
            raise
        except Exception as exc:
            _telemetry["status"] = "degraded"
            _telemetry["last_error"] = f"{type(exc).__name__}: {exc}"
            logger.warning(
                "IMAP poll cycle error (retrying in %ss): %s",
                backoff,
                exc,
            )
            await asyncio.sleep(backoff)
            backoff = min(backoff * 2, 300)
            continue

        await asyncio.sleep(cfg.email_poll_interval_seconds)


def start_email_poller() -> bool:
    """Starts the background IMAP polling task if configured and not already running."""
    global _poller_task
    cfg = get_email_settings()
    if not cfg.is_imap_configured:
        _telemetry["status"] = "disabled"
        return False

    if _poller_task is not None and not _poller_task.done():
        return True

    _telemetry["status"] = "starting"
    _poller_task = asyncio.create_task(_email_polling_loop(), name="email-imap-poller")
    return True


async def stop_email_poller() -> None:
    """Gracefully cancels and awaits the background IMAP polling task."""
    global _poller_task
    if _poller_task is not None and not _poller_task.done():
        _poller_task.cancel()
        try:
            await _poller_task
        except asyncio.CancelledError:
            pass
    _poller_task = None
    _telemetry["status"] = "disabled"


def get_email_channel_status() -> dict[str, Any]:
    """Returns live channel health dict compatible with `/api/v1/channels/status`."""
    cfg = get_email_settings()
    allowed_count = len(cfg.parsed_allowed_senders)

    if not cfg.email_enabled:
        return {
            "enabled": False,
            "status": "disabled",
            "mode": "imap_polling",
            "allowed_users_count": allowed_count,
            "last_poll_at": _telemetry["last_poll_at"],
            "last_success_at": _telemetry["last_success_at"],
            "emails_processed_count": _telemetry["emails_processed_count"],
            "attachments_queued_count": _telemetry["attachments_queued_count"],
            "last_error": None,
        }

    if not cfg.is_imap_configured:
        return {
            "enabled": True,
            "status": "misconfigured",
            "mode": "imap_polling",
            "allowed_users_count": allowed_count,
            "last_poll_at": _telemetry["last_poll_at"],
            "last_success_at": _telemetry["last_success_at"],
            "emails_processed_count": _telemetry["emails_processed_count"],
            "attachments_queued_count": _telemetry["attachments_queued_count"],
            "last_error": "Missing EMAIL_USERNAME, EMAIL_PASSWORD, or EMAIL_IMAP_HOST",
        }

    return {
        "enabled": True,
        "status": _telemetry["status"],
        "mode": _telemetry["mode"],
        "allowed_users_count": allowed_count,
        "last_poll_at": _telemetry["last_poll_at"],
        "last_success_at": _telemetry["last_success_at"],
        "emails_processed_count": _telemetry["emails_processed_count"],
        "attachments_queued_count": _telemetry["attachments_queued_count"],
        "last_error": _telemetry["last_error"],
    }