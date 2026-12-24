from __future__ import annotations

import logging
from pathlib import PurePosixPath
from typing import Any

from telegram import Update
from telegram.constants import ChatAction
from telegram.ext import (
    Application,
    CommandHandler,
    ContextTypes,
    MessageHandler,
    filters,
)

from src.channels.base_bridge import cancel_active_channel_tasks, ingest_and_dispatch_channel_document
from src.config.telegram import TelegramSettings, get_telegram_settings
from src.core.exceptions import DuplicateDocumentError, InfrastructureError, InvalidDocumentError

logger = logging.getLogger(__name__)

_EXTENSION_TO_MIME: dict[str, str] = {
    ".pdf": "application/pdf",
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
    ".mp4": "video/mp4",
}

_telegram_app: Application | None = None


def _escape_md(value: Any) -> str:
    """Escapes characters that can break Telegram legacy Markdown parsing."""
    text = str(value if value is not None else "")
    for ch in ("\\", "*", "_", "`", "["):
        text = text.replace(ch, f"\\{ch}")
    return text


def _code_span(value: Any, fallback: str = "N/A") -> str:
    """Formats inline code text without backticks or newlines breaking Markdown."""
    raw = str(value if value is not None else "").strip() or fallback
    return raw.replace("`", "'").replace("\n", " ")


def _resolve_mime_type(raw_mime: str | None, filename: str) -> str:
    """Resolves generic mobile MIME types using file extension fallback."""
    cleaned = (raw_mime or "").strip().lower()
    if cleaned and cleaned != "application/octet-stream":
        return cleaned
    ext = PurePosixPath(filename.lower()).suffix
    return _EXTENSION_TO_MIME.get(ext, cleaned or "application/octet-stream")


def _is_user_authorized(user_id: int | None, settings: TelegramSettings) -> bool:
    """Strict whitelist check: returns True only if user_id is explicitly allowed."""
    if user_id is None:
        return False
    allowed = settings.telegram_allowed_user_ids
    return bool(allowed) and user_id in allowed


def _build_source_metadata(update: Update) -> dict[str, Any]:
    """Extracts structured audit trail metadata from Telegram update."""
    user = update.effective_user
    chat = update.effective_chat
    msg = update.effective_message
    return {
        "telegram_user_id": user.id if user else None,
        "telegram_username": user.username if user else None,
        "telegram_full_name": user.full_name if user else None,
        "telegram_chat_id": chat.id if chat else None,
        "telegram_message_id": msg.message_id if msg else None,
    }


def _format_completion_message(outcome: dict[str, Any], filename: str) -> str:
    """Formats clean human-readable chat summary once LangGraph workflow finishes/pauses."""
    status = str(outcome.get("status") or "UNKNOWN").upper()
    thread_code = _code_span(outcome.get("thread_id"), "N/A")
    file_code = _code_span(filename, "document")
    extracted = outcome.get("extracted_invoice") or {}
    inv_code = _code_span(extracted.get("invoice_number"), "N/A")
    vendor = _escape_md(extracted.get("vendor_name") or "Unknown Vendor")
    currency = _escape_md(extracted.get("currency") or "")
    total = extracted.get("total_amount")
    amount_str = _escape_md(f"{currency} {total}".strip()) if total is not None else "N/A"

    if status == "VERIFIED":
        return (
            f"✅ *Invoice Verified & Posted to Ledger*\n"
            f"• File: `{file_code}`\n"
            f"• Vendor: {vendor}\n"
            f"• Invoice #: `{inv_code}`\n"
            f"• Total: *{amount_str}*\n"
            f"• Tracking ID: `{thread_code}`"
        )

    if status == "PENDING_HITL":
        val_report = outcome.get("validation_report") or {}
        summary = _escape_md(val_report.get("summary") or "Flagged for accountant review.")
        return (
            f"⏳ *Sent for Accountant Review (HITL)*\n"
            f"• File: `{file_code}`\n"
            f"• Vendor: {vendor} | Invoice #: `{inv_code}`\n"
            f"• Reason: {summary}\n"
            f"• Tracking ID: `{thread_code}`"
        )

    last_err = _escape_md(outcome.get("last_error") or "Processing failed.")
    return (
        f"❌ *Document Processing Failed*\n"
        f"• File: `{file_code}`\n"
        f"• Reason: {last_err}\n"
        f"• Tracking ID: `{thread_code}`"
    )


async def handle_start_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    msg = update.effective_message
    user = update.effective_user
    if not msg or not user:
        return

    settings = get_telegram_settings()
    if not _is_user_authorized(user.id, settings):
        await msg.reply_text(
            f"⛔ Unauthorized access.\nYour Telegram User ID is `{_code_span(user.id, 'unknown')}`.\n"
            "Ask your system administrator to whitelist this ID.",
            parse_mode="Markdown",
        )
        return

    await msg.reply_text(
        "👋 *Welcome to the Autonomous Invoice & Receipt Engine!*\n\n"
        "Send any invoice or receipt as a *Photo* or *Document* (`PDF`, `PNG`, `JPEG`, `WEBP`, max 15MB).\n"
        "• Duplicate bills are blocked instantly.\n"
        "• Valid bills are audited & posted to the ledger automatically.",
        parse_mode="Markdown",
    )


async def handle_unsupported_message(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    msg = update.effective_message
    user = update.effective_user
    if not msg or not user:
        return

    settings = get_telegram_settings()
    if not _is_user_authorized(user.id, settings):
        await msg.reply_text(
            f"⛔ Unauthorized user (`{_code_span(user.id, 'unknown')}`). Please contact admin for access.",
            parse_mode="Markdown",
        )
        return

    await msg.reply_text(
        "📄 Please send an invoice or receipt as a *Photo* or *File* (`PDF`, `PNG`, `JPEG`, `WEBP`).",
        parse_mode="Markdown",
    )


async def handle_inbound_media(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Handles incoming Telegram photos and PDF/image documents."""
    msg = update.effective_message
    user = update.effective_user
    chat = update.effective_chat
    if not msg or not user or not chat:
        return

    settings = get_telegram_settings()

    # 1. Security: Strict whitelist + private chat guard
    if chat.type != "private":
        return

    if not _is_user_authorized(user.id, settings):
        logger.warning("Rejected unauthorized Telegram upload from user_id=%s", user.id)
        await msg.reply_text(
            f"⛔ Unauthorized user (`{_code_span(user.id, 'unknown')}`). Ask your admin to whitelist your ID.",
            parse_mode="Markdown",
        )
        return

    # 2. Extract file object, filename & MIME type (Photo vs Document)
    max_bytes = settings.telegram_max_file_size_mb * 1024 * 1024
    if msg.document:
        tg_file_meta = msg.document
        filename = (tg_file_meta.file_name or f"tg_doc_{tg_file_meta.file_unique_id}.bin").strip()
        mime_type = _resolve_mime_type(tg_file_meta.mime_type, filename)
        file_size = tg_file_meta.file_size or 0
    elif msg.photo:
        tg_file_meta = msg.photo[-1]  # Highest resolution variant
        filename = f"tg_photo_{tg_file_meta.file_unique_id}.jpg"
        mime_type = "image/jpeg"
        file_size = tg_file_meta.file_size or 0
    else:
        return

    # 3. Pre-download size check (prevents downloading oversized files from Telegram servers)
    if file_size > max_bytes:
        await msg.reply_text(
            f"⚠️ File is too large ({file_size / (1024 * 1024):.1f} MB). "
            f"Maximum allowed size is {settings.telegram_max_file_size_mb} MB."
        )
        return

    await context.bot.send_chat_action(chat_id=chat.id, action=ChatAction.UPLOAD_DOCUMENT)

    # 4. Download binary bytes from Telegram
    try:
        tg_file = await context.bot.get_file(tg_file_meta.file_id)
        raw_bytearray = await tg_file.download_as_bytearray()
        file_bytes = bytes(raw_bytearray)
    except Exception:
        logger.exception("Failed to download Telegram file_id=%s", tg_file_meta.file_id)
        await msg.reply_text("⚠️ Could not download file from Telegram. Please try again.")
        return

    if len(file_bytes) > max_bytes:
        await msg.reply_text(
            f"⚠️ File exceeds the {settings.telegram_max_file_size_mb} MB size limit."
        )
        return

    source_meta = _build_source_metadata(update)
    file_code = _code_span(filename, "document")

    async def _notify_completion(outcome: dict[str, Any]) -> None:
        summary_text = _format_completion_message(outcome, filename)
        await context.bot.send_message(
            chat_id=chat.id,
            text=summary_text,
            parse_mode="Markdown",
            reply_to_message_id=msg.message_id,
        )

    async def _notify_error(exc: Exception, job_ctx: dict[str, Any]) -> None:
        thread_code = _code_span(job_ctx.get("thread_id"), "N/A")
        await context.bot.send_message(
            chat_id=chat.id,
            text=(
                f"❌ *Unexpected Processing Error*\n"
                f"• File: `{file_code}`\n"
                f"• Tracking ID: `{thread_code}`\n"
                "• Please check system logs or retry."
            ),
            parse_mode="Markdown",
            reply_to_message_id=msg.message_id,
        )

    # 5. Run Stage 1 Gate (SHA-256 + Visual pHash) & Dispatch Background LangGraph Workflow
    try:
        result = await ingest_and_dispatch_channel_document(
            file_bytes=file_bytes,
            original_filename=filename,
            mime_type=mime_type,
            ingest_source="TELEGRAM",
            source_metadata=source_meta,
            on_complete=_notify_completion,
            on_error=_notify_error,
        )
    except DuplicateDocumentError as dup_exc:
        existing = dup_exc.existing_record or {}
        match_type = _code_span(existing.get("match_type"), "HASH_MATCH")
        existing_status = _code_span(existing.get("source"), "EXISTING")
        await msg.reply_text(
            f"🛑 *Duplicate Invoice Blocked!*\n"
            f"• File: `{file_code}`\n"
            f"• Detection: `{match_type}`\n"
            f"• Existing Status: `{existing_status}`\n"
            "No storage or AI tokens were used.",
            parse_mode="Markdown",
        )
        return
    except InvalidDocumentError as inv_exc:
        await msg.reply_text(
            f"⚠️ *Invalid Document:* {_escape_md(inv_exc.message)}",
            parse_mode="Markdown",
        )
        return
    except InfrastructureError as infra_exc:
        logger.error("Infrastructure error during Telegram ingestion: %s", infra_exc.message)
        await msg.reply_text(
            "⚠️ System temporarily unavailable (storage/database error). Please try again shortly."
        )
        return
    except Exception:
        logger.exception("Unhandled error during Telegram ingestion for file '%s'", filename)
        await msg.reply_text("⚠️ Unexpected error while processing your file. Please try again.")
        return

    thread_code = _code_span(result.get("thread_id"), "N/A")
    await msg.reply_text(
        f"📥 *Document Received & Queued*\n"
        f"• File: `{file_code}`\n"
        f"• Tracking ID: `{thread_code}`\n"
        "AI extraction & audit in progress...",
        parse_mode="Markdown",
    )


def build_telegram_application(settings: TelegramSettings) -> Application:
    """Constructs and registers handlers on the python-telegram-bot Application."""
    token = settings.telegram_bot_token.get_secret_value().strip() if settings.telegram_bot_token else ""
    if not token:
        raise ValueError("TELEGRAM_BOT_TOKEN is missing.")
    app = Application.builder().token(token).build()
    app.add_handler(CommandHandler(["start", "help"], handle_start_command))
    app.add_handler(
        MessageHandler(
            filters.ChatType.PRIVATE & (filters.PHOTO | filters.Document.ALL),
            handle_inbound_media,
        )
    )
    app.add_handler(
        MessageHandler(
            filters.ChatType.PRIVATE & ~filters.COMMAND & ~filters.PHOTO & ~filters.Document.ALL,
            handle_unsupported_message,
        )
    )
    return app


async def start_telegram_bot() -> None:
    """Initializes and starts Telegram bot polling inside FastAPI lifespan."""
    global _telegram_app
    settings = get_telegram_settings()
    if not settings.telegram_enabled:
        logger.info("Telegram ingestion channel is disabled (TELEGRAM_ENABLED=false).")
        return
    if settings.telegram_mode != "polling":
        logger.info("Telegram bot configured in '%s' mode; skipping polling startup.", settings.telegram_mode)
        return
    if _telegram_app is not None:
        return

    app = build_telegram_application(settings)
    try:
        await app.initialize()
        await app.start()
        if app.updater is not None:
            await app.updater.start_polling(drop_pending_updates=True)
    except Exception:
        logger.exception("Failed to start Telegram bot polling; cleaning up partial bot state.")
        try:
            if app.updater is not None and app.updater.running:
                await app.updater.stop()
            if app.running:
                await app.stop()
            await app.shutdown()
        except Exception as cleanup_exc:
            logger.warning("Error cleaning up failed Telegram bot start: %s", cleanup_exc)
        raise

    _telegram_app = app
    logger.info(
        "Telegram ingestion bot started in polling mode (allowed_users=%d).",
        len(settings.telegram_allowed_user_ids),
    )


async def stop_telegram_bot() -> None:
    """Gracefully stops Telegram polling, cancels active channel tasks, and shuts down bot."""
    global _telegram_app
    app = _telegram_app
    _telegram_app = None
    try:
        await cancel_active_channel_tasks()
    except Exception as exc:
        logger.warning("Error cancelling active channel tasks on Telegram shutdown: %s", exc)
    if app is None:
        return
    try:
        if app.updater is not None and app.updater.running:
            await app.updater.stop()
        if app.running:
            await app.stop()
        await app.shutdown()
        logger.info("Telegram ingestion bot stopped cleanly.")
    except Exception as exc:
        logger.warning("Error while stopping Telegram bot: %s", exc)


async def send_telegram_hitl_decision_notification(
    *,
    thread_id: str,
    final_status: str,
    reviewed_by: str,
    reason: str = "",
    original_filename: str | None = None,
    source_metadata: dict[str, Any] | None = None,
    extracted_invoice: dict[str, Any] | None = None,
) -> bool:
    """Sends post-HITL accountant decision (VERIFIED / REJECTED) back to Telegram."""
    meta = source_metadata or {}
    chat_id = meta.get("telegram_chat_id")
    if chat_id is None:
        logger.warning("Missing telegram_chat_id in source_metadata for thread_id=%s", thread_id)
        return False

    reply_to_id = meta.get("telegram_message_id")
    clean_status = (final_status or "").strip().upper()
    inv = extracted_invoice or {}

    thread_code = _code_span(thread_id, "N/A")
    file_code = _code_span(original_filename or "document", "document")
    inv_code = _code_span(inv.get("invoice_number"), "N/A")
    vendor = _escape_md(inv.get("vendor_name") or "Unknown Vendor")
    reviewer = _escape_md(reviewed_by or "accountant")
    clean_reason = _escape_md(reason.strip()) if reason and reason.strip() else ""

    if clean_status == "VERIFIED":
        text = (
            f"✅ *HITL Approved & Verified*\n"
            f"• File: `{file_code}`\n"
            f"• Vendor: {vendor} | Invoice #: `{inv_code}`\n"
            f"• Reviewed by: {reviewer}\n"
            f"• Tracking ID: `{thread_code}`"
        )
    elif clean_status == "REJECTED":
        reason_line = f"\n• Reason: {clean_reason}" if clean_reason else ""
        text = (
            f"🚫 *HITL Rejected*\n"
            f"• File: `{file_code}`\n"
            f"• Vendor: {vendor} | Invoice #: `{inv_code}`\n"
            f"• Reviewed by: {reviewer}{reason_line}\n"
            f"• Tracking ID: `{thread_code}`"
        )
    else:
        return False

    try:
        if _telegram_app is not None:
            await _telegram_app.bot.send_message(
                chat_id=chat_id,
                text=text,
                parse_mode="Markdown",
                reply_to_message_id=reply_to_id,
            )
            return True

        settings = get_telegram_settings()
        if not settings.telegram_enabled:
            logger.info("Telegram disabled; skipping HITL notification for thread_id=%s", thread_id)
            return False

        temp_app = build_telegram_application(settings)
        async with temp_app:
            await temp_app.bot.send_message(
                chat_id=chat_id,
                text=text,
                parse_mode="Markdown",
                reply_to_message_id=reply_to_id,
            )
        return True
    except Exception as exc:
        logger.warning(
            "Failed to send Telegram HITL notification for thread_id=%s: %s",
            thread_id,
            exc,
        )
        return False