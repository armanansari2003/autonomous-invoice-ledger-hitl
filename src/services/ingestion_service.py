from __future__ import annotations

import logging
import re
import uuid
from datetime import datetime, timezone
from pathlib import PurePosixPath, PureWindowsPath
from typing import Any

from src.core.exceptions import DuplicateDocumentError, InvalidDocumentError
from src.core.fingerprint import compute_document_fingerprint
from src.database.ingestion_queries import check_file_hash_exists, create_document_job
from src.db_providers.supabase_bucket import delete_document, upload_original_document

logger = logging.getLogger(__name__)

ALLOWED_MIME_TYPES: set[str] = {
    "application/pdf",
    "image/png",
    "image/jpeg",
    "image/webp",
}
MAX_FILE_SIZE_BYTES: int = 15 * 1024 * 1024  # 15 MB


def _validate_magic_bytes(file_bytes: bytes, mime_type: str) -> None:
    """
    Security check: Verifies actual binary file header (magic bytes) matches
    the declared MIME type to prevent spoofed/malicious file uploads.
    """
    if len(file_bytes) < 12:
        raise InvalidDocumentError("Uploaded file is too small or corrupted.")

    if mime_type == "application/pdf" and not file_bytes.startswith(b"%PDF-"):
        raise InvalidDocumentError("File header does not match a valid PDF document.")
    elif mime_type == "image/png" and not file_bytes.startswith(b"\x89PNG\r\n\x1a\n"):
        raise InvalidDocumentError("File header does not match a valid PNG image.")
    elif mime_type == "image/jpeg" and not file_bytes.startswith(b"\xff\xd8\xff"):
        raise InvalidDocumentError("File header does not match a valid JPEG image.")
    elif mime_type == "image/webp" and not (
        file_bytes.startswith(b"RIFF") and file_bytes[8:12] == b"WEBP"
    ):
        raise InvalidDocumentError("File header does not match a valid WEBP image.")


def _sanitize_filename(filename: str, max_len: int = 100) -> str:
    """Strips path segments, removes unsafe characters, and caps filename length."""
    base_name = PureWindowsPath(PurePosixPath((filename or "").strip()).name).name
    clean_name = base_name.replace(" ", "_")
    safe = re.sub(r"[^a-zA-Z0-9._-]", "", clean_name) or "document.bin"
    return safe[-max_len:]


def ingest_inbound_document(
    file_bytes: bytes,
    original_filename: str,
    mime_type: str,
    ingest_source: str = "API_UPLOAD",
    source_metadata: dict[str, Any] | None = None
) -> dict[str, Any]:
    """
    STAGE 1 INGESTION PIPELINE (Deterministic — No LLM):
    1. Validates file size, MIME type, and binary magic bytes.
    2. Computes SHA-256 + 64-bit Visual Perceptual Hash (pHash).
    3. Gate 1: Checks Neon DB for exact OR visually cropped duplicate BEFORE uploading to Supabase.
    4. Generates unique execution thread_id & clean YYYY/MM storage path.
    5. Uploads binary file to private Supabase bucket.
    6. Registers baseline 'PROCESSING' job in Neon 'document_jobs' (with cleanup on failure).
    """
    if not file_bytes:
        raise InvalidDocumentError("Uploaded file is empty.")

    if len(file_bytes) > MAX_FILE_SIZE_BYTES:
        raise InvalidDocumentError("File size exceeds the 15 MB maximum limit.")

    normalized_mime = (mime_type or "").strip().lower()
    if normalized_mime not in ALLOWED_MIME_TYPES:
        raise InvalidDocumentError(
            f"Unsupported file type '{mime_type}'. Allowed: PDF, PNG, JPEG, WEBP."
        )

    _validate_magic_bytes(file_bytes, normalized_mime)

    fingerprint = compute_document_fingerprint(file_bytes, mime_type=normalized_mime)
    file_sha256 = fingerprint.file_sha256
    visual_phash_bits = fingerprint.visual_phash_bits

    existing = check_file_hash_exists(
        file_sha256=file_sha256,
        visual_phash_bits=visual_phash_bits,
        max_distance=16,
    )
    if existing:
        match_type = existing.get("match_type", "EXACT_SHA256")
        distance = existing.get("distance", 0)
        logger.warning(
            "Rejected duplicate upload '%s' (match=%s, distance=%s, sha256=%s). Existing source: %s",
            original_filename,
            match_type,
            distance,
            file_sha256[:12],
            existing.get("source", "UNKNOWN"),
        )
        raise DuplicateDocumentError(
            message=f"Duplicate file detected via {match_type} (already in {existing.get('source', 'UNKNOWN')}).",
            existing_record=existing,
        )

    thread_id = f"thr_{uuid.uuid4().hex}"
    now_utc = datetime.now(timezone.utc)
    safe_name = _sanitize_filename(original_filename)
    db_original_filename = _sanitize_filename(original_filename, max_len=255)
    storage_path = f"{now_utc.strftime('%Y/%m')}/{thread_id}_{safe_name}"
    clean_source = (ingest_source or "API_UPLOAD").strip().upper()[:30] or "API_UPLOAD"
    clean_meta = source_metadata if isinstance(source_metadata, dict) else {}

    upload_meta = upload_original_document(
        storage_path=storage_path,
        file_data=file_bytes,
        content_type=normalized_mime,
    )

    try:
        job_id = create_document_job(
            thread_id=thread_id,
            storage_bucket=upload_meta["bucket"],
            storage_path=upload_meta["storage_path"],
            original_filename=db_original_filename,
            mime_type=normalized_mime,
            file_sha256=file_sha256,
            visual_phash_bits=visual_phash_bits,
            ingest_source=clean_source,
            source_metadata=clean_meta,
        )
    except Exception as exc:
        logger.error(
            "DB job creation failed after Supabase upload for path '%s': %s",
            upload_meta["storage_path"],
            exc,
        )
        try:
            delete_document(upload_meta["storage_path"])
        except Exception:
            logger.exception("Failed to rollback Supabase file: %s", upload_meta["storage_path"])

        if isinstance(exc, ValueError):
            raise DuplicateDocumentError(
                message=str(exc),
                existing_record={
                    "source": "document_jobs",
                    "match_type": "CONCURRENT_SHA256",
                    "distance": 0,
                    "file_sha256": file_sha256,
                },
            ) from exc
        raise

    
    logger.info(
        "Stage 1 Ingestion complete: job_id=%s | thread_id=%s | source=%s | path=%s",
        job_id,
        thread_id,
        clean_source,
        storage_path,
    )

    return {
        
        "job_id": job_id,
        "thread_id": thread_id,
        "status": "PROCESSING",
        "ingest_source": clean_source,
        "file_sha256": file_sha256,
        "visual_phash": visual_phash_bits,
        "storage_bucket": upload_meta["bucket"],
        "storage_path": upload_meta["storage_path"],
        "signed_url": upload_meta["signed_url"],
        "original_filename": db_original_filename,
        "mime_type": normalized_mime,
        "source_metadata": clean_meta,
        
    }