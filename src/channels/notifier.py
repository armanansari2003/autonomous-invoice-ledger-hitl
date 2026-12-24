from __future__ import annotations

import asyncio
import json
import logging
from typing import Any

from src.channels.email_notifier import send_email_hitl_decision_notification
from src.channels.telegram_adapter import send_telegram_hitl_decision_notification
from src.database.hitl_queries import get_job_channel_metadata

logger = logging.getLogger(__name__)

_APPROVED_STATUSES: set[str] = {"VERIFIED", "APPROVED", "POSTED"}
_REJECTED_STATUSES: set[str] = {"REJECTED"}


def _normalize_source_metadata(raw_meta: Any) -> dict[str, Any]:
    """Ensures source_metadata is a dictionary even if stored/returned as a JSON string."""
    if isinstance(raw_meta, dict):
        return raw_meta
    if isinstance(raw_meta, str) and raw_meta.strip():
        try:
            parsed = json.loads(raw_meta)
            if isinstance(parsed, dict):
                return parsed
        except Exception:
            logger.warning(
                "Failed to parse source_metadata JSON string; falling back to empty dict."
            )
    return {}


def _normalize_decision_status(final_status: str) -> str | None:
    """Normalizes approval variants to 'VERIFIED' and keeps 'REJECTED'; returns None if unsupported."""
    status_upper = (final_status or "").strip().upper()
    if status_upper in _APPROVED_STATUSES:
        return "VERIFIED"
    if status_upper in _REJECTED_STATUSES:
        return "REJECTED"
    return None


async def notify_channel_hitl_decision(
    *,
    thread_id: str,
    final_status: str,
    reviewed_by: str,
    reason: str = "",
    extracted_invoice: dict[str, Any] | None = None,
) -> bool:
    """
    Universal Post-HITL Channel Notifier:
    Looks up `ingest_source` & `source_metadata` from `document_jobs` and routes
    the accountant's APPROVE/REJECT decision back to the originating channel.
    """
    clean_status = _normalize_decision_status(final_status)
    if clean_status is None:
        logger.debug(
            "Skipping post-HITL notification for unsupported status '%s' (thread_id=%s).",
            (final_status or "").strip(),
            thread_id,
        )
        return False

    try:
        job_meta = await asyncio.to_thread(get_job_channel_metadata, thread_id)
    except Exception as exc:
        logger.warning(
            "Could not fetch channel metadata for post-HITL notification (thread_id=%s): %s",
            thread_id,
            exc,
        )
        return False

    if not job_meta:
        logger.debug("No channel metadata found for thread_id=%s; skipping notification.", thread_id)
        return False

    source = str(job_meta.get("ingest_source") or "API_UPLOAD").strip().upper()
    source_metadata = _normalize_source_metadata(job_meta.get("source_metadata"))
    original_filename = job_meta.get("original_filename")

    if source == "TELEGRAM":
        try:
            return bool(
                await send_telegram_hitl_decision_notification(
                    thread_id=thread_id,
                    final_status=clean_status,
                    reviewed_by=reviewed_by,
                    reason=reason,
                    original_filename=original_filename,
                    source_metadata=source_metadata,
                    extracted_invoice=extracted_invoice,
                )
            )
        except Exception as exc:
            logger.warning(
                "Failed sending Telegram HITL decision notification (thread_id=%s): %s",
                thread_id,
                exc,
            )
            return False

    if source == "EMAIL":
        try:
            return bool(
                await send_email_hitl_decision_notification(
                    thread_id=thread_id,
                    final_status=clean_status,
                    reviewed_by=reviewed_by,
                    reason=reason,
                    original_filename=original_filename,
                    source_metadata=source_metadata,
                    extracted_invoice=extracted_invoice,
                )
            )
        except Exception as exc:
            logger.warning(
                "Failed sending Email HITL decision notification (thread_id=%s): %s",
                thread_id,
                exc,
            )
            return False

    # Future channels plug in cleanly right here:
    # if source == "WHATSAPP": ...

    return False