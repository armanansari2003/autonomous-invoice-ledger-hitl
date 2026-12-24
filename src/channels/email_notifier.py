from __future__ import annotations

import asyncio
import logging
import smtplib
import ssl
from email.message import EmailMessage
from email.utils import parseaddr
from typing import Any

from src.config.email_config import EmailChannelSettings, get_email_settings

logger = logging.getLogger(__name__)

_APPROVED_STATUSES: set[str] = {"VERIFIED", "APPROVED", "POSTED"}


def _clean_header_value(value: Any) -> str:
    return str(value or "").replace("\r", " ").replace("\n", " ").strip()


def _extract_recipient_email(raw_sender: Any) -> str:
    _, parsed_addr = parseaddr(_clean_header_value(raw_sender))
    candidate = (parsed_addr or _clean_header_value(raw_sender)).strip().lower()
    if "@" not in candidate:
        return ""
    return candidate


def _send_smtp_message_sync(cfg: EmailChannelSettings, msg: EmailMessage) -> None:
    context = ssl.create_default_context()
    if cfg.email_smtp_port == 465:
        with smtplib.SMTP_SSL(
            host=cfg.email_smtp_host,
            port=cfg.email_smtp_port,
            timeout=cfg.email_smtp_timeout_seconds,
            context=context,
        ) as server:
            server.login(cfg.email_username, cfg.email_password)
            server.send_message(msg)
    else:
        with smtplib.SMTP(
            host=cfg.email_smtp_host,
            port=cfg.email_smtp_port,
            timeout=cfg.email_smtp_timeout_seconds,
        ) as server:
            server.ehlo()
            server.starttls(context=context)
            server.ehlo()
            server.login(cfg.email_username, cfg.email_password)
            server.send_message(msg)


async def send_email_hitl_decision_notification(
    *,
    thread_id: str,
    final_status: str,
    reviewed_by: str,
    reason: str = "",
    original_filename: str | None = None,
    source_metadata: dict[str, Any] | None = None,
    extracted_invoice: dict[str, Any] | None = None,
) -> bool:
    """
    Sends a threaded SMTP email reply (`In-Reply-To` & `References`) back to the
    originating vendor/staff sender when an EMAIL-ingested invoice is Approved or Rejected.
    """
    cfg = get_email_settings()
    if not cfg.is_smtp_configured:
        logger.debug("SMTP reply disabled or unconfigured; skipping email notification.")
        return False

    meta = source_metadata or {}
    recipient = _extract_recipient_email(meta.get("sender_email"))
    if not recipient:
        logger.warning(
            "Missing valid `sender_email` in source_metadata for thread_id=%s; skipping email reply.",
            thread_id,
        )
        return False

    orig_subject = _clean_header_value(meta.get("subject")) or "Invoice Submission"
    reply_subject = (
        orig_subject if orig_subject.lower().startswith("re:") else f"Re: {orig_subject}"
    )
    orig_message_id = _clean_header_value(meta.get("message_id"))

    inv = extracted_invoice or {}
    vendor = _clean_header_value(inv.get("vendor_name"))
    inv_num = _clean_header_value(inv.get("invoice_number"))
    currency = _clean_header_value(inv.get("currency")).upper()
    total_amt = inv.get("total_amount")

    status_upper = (final_status or "").strip().upper()
    is_approved = status_upper in _APPROVED_STATUSES
    decision_label = (
        "APPROVED & POSTED TO LEDGER"
        if is_approved
        else "REJECTED (ACTION REQUIRED)"
    )

    sender_display = _clean_header_value(meta.get("sender_name")) or "Sender"
    clean_filename = _clean_header_value(original_filename) or "Invoice Document"
    clean_reviewer = _clean_header_value(reviewed_by) or "Accountant"
    clean_thread_id = _clean_header_value(thread_id)

    lines: list[str] = [
        f"Hello {sender_display},",
        "",
        "Your submitted document has been reviewed by our Accounting Team.",
        "",
        f"Decision Status : {decision_label}",
        f"File Name       : {clean_filename}",
    ]
    if vendor:
        lines.append(f"Vendor          : {vendor}")
    if inv_num:
        lines.append(f"Invoice Number  : {inv_num}")
    if total_amt is not None:
        lines.append(f"Total Amount    : {currency} {total_amt}".strip())
    lines.append(f"Reviewed By     : {clean_reviewer}")
    lines.append(f"Audit Reference : {clean_thread_id}")

    clean_reason = _clean_header_value(reason)
    if clean_reason:
        lines.extend(["", f"Reviewer Note / Reason: {clean_reason}"])

    if not is_approved:
        lines.extend(
            [
                "",
                "Please review the reason above and reply with a corrected invoice.",
            ]
        )

    lines.extend(["", "— Autonomous Ledger & Invoice Engine"])

    msg = EmailMessage()
    msg["From"] = _clean_header_value(cfg.email_username)
    msg["To"] = recipient
    msg["Subject"] = reply_subject
    if orig_message_id and not orig_message_id.endswith("@local.ingest>"):
        msg["In-Reply-To"] = orig_message_id
        msg["References"] = orig_message_id
    msg.set_content("\n".join(lines))

    try:
        await asyncio.to_thread(_send_smtp_message_sync, cfg, msg)
        logger.info(
            "Sent HITL %s email reply to '%s' (thread_id=%s).",
            status_upper,
            recipient,
            clean_thread_id,
        )
        return True
    except Exception as exc:
        logger.warning(
            "Failed sending SMTP HITL reply to '%s' (thread_id=%s): %s",
            recipient,
            clean_thread_id,
            exc,
        )
        return False