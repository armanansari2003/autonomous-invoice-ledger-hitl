from __future__ import annotations

import email
import hashlib
import mimetypes
from dataclasses import dataclass, field
from email import policy
from email.message import EmailMessage
from email.utils import parseaddr
from pathlib import Path

from src.services.batch_ingest_service import BatchFileItem

ALLOWED_DOC_MIMES: set[str] = {
    "application/pdf",
    "image/png",
    "image/jpeg",
    "image/webp",
}

_EXT_TO_MIME: dict[str, str] = {
    ".pdf": "application/pdf",
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
}


@dataclass(slots=True)
class ParsedEmailEnvelope:
    """Normalized headers and valid invoice attachments extracted from a raw RFC-822 email."""

    sender_email: str
    sender_name: str
    subject: str
    message_id: str
    date_header: str
    attachments: list[BatchFileItem] = field(default_factory=list)
    skipped_attachments: list[str] = field(default_factory=list)


def _sanitize_filename(raw_name: str, fallback: str) -> str:
    cleaned = Path(raw_name.replace("\\", "/")).name.strip()
    return cleaned or fallback


def _sniff_document_mime(data: bytes) -> str | None:
    if len(data) < 12:
        return None
    if data.startswith(b"%PDF-"):
        return "application/pdf"
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if data.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if data.startswith(b"RIFF") and data[8:12] == b"WEBP":
        return "image/webp"
    return None


def _resolve_part_mime_and_name(
    part: EmailMessage,
    payload: bytes,
    index: int,
) -> tuple[str | None, str]:
    raw_name = (
        part.get_filename()
        or part.get_param("name", header="content-type")
        or ""
    ).strip()

    declared_mime = (part.get_content_type() or "").strip().lower()
    if declared_mime == "image/jpg":
        declared_mime = "image/jpeg"

    resolved_mime: str | None = None
    if declared_mime in ALLOWED_DOC_MIMES:
        resolved_mime = declared_mime
    else:
        ext = "." + raw_name.rsplit(".", 1)[-1].lower() if "." in raw_name else ""
        if ext in _EXT_TO_MIME:
            resolved_mime = _EXT_TO_MIME[ext]
        else:
            resolved_mime = _sniff_document_mime(payload)

    if not resolved_mime:
        fallback_name = _sanitize_filename(raw_name, f"attachment_{index}")
        return None, fallback_name

    ext = mimetypes.guess_extension(resolved_mime) or ".bin"
    if ext == ".jpe":
        ext = ".jpg"
    safe_name = _sanitize_filename(raw_name, f"email_attachment_{index}{ext}")

    return resolved_mime, safe_name


def parse_raw_email_message(
    raw_email_bytes: bytes,
    *,
    min_inline_image_bytes: int = 10240,
) -> ParsedEmailEnvelope:
    """
    Parses raw RFC-822 bytes into sender metadata + `BatchFileItem` attachments.
    Skips tiny inline signature/logo images (< `min_inline_image_bytes`) while
    preserving all valid PDFs and full-size invoice images.
    """
    msg = email.message_from_bytes(raw_email_bytes, policy=policy.default)

    raw_from = str(msg.get("From") or "").strip()
    sender_name, sender_addr = parseaddr(raw_from)
    clean_sender_email = (sender_addr or "").strip().lower()
    clean_sender_name = (sender_name or "").strip()

    subject = str(msg.get("Subject") or "(No Subject)").strip()
    date_header = str(msg.get("Date") or "").strip()

    raw_msg_id = str(msg.get("Message-ID") or "").strip()
    if not raw_msg_id:
        digest = hashlib.sha256(raw_email_bytes[:4096]).hexdigest()[:24]
        raw_msg_id = f"<generated-{digest}@local.ingest>"

    attachments: list[BatchFileItem] = []
    skipped: list[str] = []
    part_idx = 0

    for part in msg.walk():
        if part.is_multipart() or part.get_content_maintype() == "message":
            continue

        content_maintype = part.get_content_maintype()
        disposition = (part.get_content_disposition() or "").strip().lower()
        has_filename = bool(
            part.get_filename() or part.get_param("name", header="content-type")
        )

        # Skip plain/html email body parts that have no filename
        if content_maintype == "text" and not has_filename and disposition != "attachment":
            continue

        payload = part.get_payload(decode=True)
        if not isinstance(payload, (bytes, bytearray)) or len(payload) == 0:
            continue

        raw_bytes = bytes(payload)
        part_idx += 1

        resolved_mime, filename = _resolve_part_mime_and_name(part, raw_bytes, part_idx)
        if not resolved_mime:
            skipped.append(f"{filename} (unsupported type: {part.get_content_type()})")
            continue

        # Skip small inline signature icons / social logos (PDFs are never skipped)
        is_inline = disposition == "inline" or bool(part.get("Content-ID"))
        if (
            resolved_mime.startswith("image/")
            and is_inline
            and len(raw_bytes) < min_inline_image_bytes
        ):
            skipped.append(
                f"{filename} (inline image {len(raw_bytes)}B < {min_inline_image_bytes}B)"
            )
            continue

        attachments.append(
            BatchFileItem(
                filename=filename,
                file_bytes=raw_bytes,
                mime_type=resolved_mime,
                item_metadata={
                    "attachment_index": len(attachments),
                    "email_message_id": raw_msg_id,
                },
            )
        )

    total_valid = len(attachments)
    for item in attachments:
        item.item_metadata["total_attachments_in_email"] = total_valid

    return ParsedEmailEnvelope(
        sender_email=clean_sender_email,
        sender_name=clean_sender_name,
        subject=subject,
        message_id=raw_msg_id,
        date_header=date_header,
        attachments=attachments,
        skipped_attachments=skipped,
    )