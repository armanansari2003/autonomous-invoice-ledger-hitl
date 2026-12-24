from __future__ import annotations

import logging
import mimetypes
from typing import Any, BinaryIO

from storage3.utils import StorageException
from supabase import Client, create_client

from src.config import get_db_settings
from src.core.exceptions import StorageVaultError

logger = logging.getLogger(__name__)
settings = get_db_settings()

_vault_client: Client | None = None


def _normalize_path(storage_path: str) -> str:
    clean_path = (storage_path or "").strip().lstrip("/")
    if not clean_path:
        raise StorageVaultError(message="Storage path cannot be empty.")
    return clean_path


def _extract_signed_url(response: Any, storage_path: str) -> str:
    if isinstance(response, dict):
        signed_url = response.get("signedURL") or response.get("signedUrl")
        if isinstance(signed_url, str) and signed_url.strip():
            return signed_url
    raise StorageVaultError(
        message=f"Signed URL missing from storage response for '{storage_path}'."
    )


def _read_bytes(file_data: bytes | BinaryIO, storage_path: str) -> bytes:
    if isinstance(file_data, (bytes, bytearray)):
        raw_bytes = bytes(file_data)
    else:
        if hasattr(file_data, "seek") and callable(file_data.seek):
            try:
                file_data.seek(0)
            except Exception:
                pass
        data = file_data.read()
        raw_bytes = data if isinstance(data, bytes) else bytes(data)

    if not raw_bytes:
        raise StorageVaultError(
            message=f"Cannot upload empty document (0 bytes) to '{storage_path}'."
        )
    return raw_bytes


def get_supabase_bucket() -> Client:
    """Fail-safe singleton Supabase Storage client with bucket verification."""
    global _vault_client
    if _vault_client is not None:
        return _vault_client

    try:
        client = create_client(
            supabase_url=str(settings.supabase_url),
            supabase_key=settings.supabase_service_role_key.get_secret_value(),
        )
        client.storage.get_bucket(settings.supabase_storage_bucket)

        _vault_client = client
        logger.info("Supabase Storage vault '%s' verified.", settings.supabase_storage_bucket)
        return _vault_client

    except StorageException as exc:
        logger.critical(
            "Supabase Storage bucket check failed: %s",
            getattr(exc, "message", exc),
        )
        raise StorageVaultError(
            message=f"Storage bucket '{settings.supabase_storage_bucket}' is inaccessible.",
            original_error=exc,
        ) from exc
    except Exception as exc:
        logger.critical("Unexpected Supabase Storage error: %s", type(exc).__name__)
        raise StorageVaultError(
            message="Document storage vault is currently unavailable.",
            original_error=exc,
        ) from exc


def reset_vault_client() -> None:
    """Resets cached Supabase client singleton (useful in tests or config reloads)."""
    global _vault_client
    _vault_client = None


def upload_original_document(
    storage_path: str,
    file_data: bytes | BinaryIO,
    content_type: str | None = None,
) -> dict[str, str]:
    """
    Uploads binary invoice/receipt to the private Supabase bucket.
    Returns permanent storage_path (for DB) and temporary signed_url (for preview/LLM).
    """
    clean_path = _normalize_path(storage_path)
    raw_bytes = _read_bytes(file_data, clean_path)

    client = get_supabase_bucket()
    bucket = settings.supabase_storage_bucket

    resolved_type = (content_type or "").strip()
    if not resolved_type:
        guessed_type, _ = mimetypes.guess_type(clean_path)
        resolved_type = guessed_type or "application/octet-stream"

    try:
        logger.info(
            "Uploading '%s' (Type: %s) to private bucket '%s'...",
            clean_path,
            resolved_type,
            bucket,
        )

        client.storage.from_(bucket).upload(
            path=clean_path,
            file=raw_bytes,
            file_options={"content-type": resolved_type, "upsert": False},
        )

        signed_res = client.storage.from_(bucket).create_signed_url(
            path=clean_path,
            expires_in=settings.supabase_signed_url_ttl,
        )
        signed_url = _extract_signed_url(signed_res, clean_path)

        logger.info("Document stored securely at path: %s", clean_path)
        return {
            "bucket": bucket,
            "storage_path": clean_path,
            "signed_url": signed_url,
        }

    except StorageVaultError:
        raise
    except StorageException as exc:
        logger.error(
            "Storage API failed while uploading '%s': %s",
            clean_path,
            getattr(exc, "message", exc),
        )
        raise StorageVaultError(
            message=f"Failed to save document '{clean_path}' to storage vault.",
            original_error=exc,
        ) from exc
    except Exception as exc:
        logger.error("Unexpected error while saving '%s': %s", clean_path, type(exc).__name__)
        raise StorageVaultError(
            message=f"Unexpected error occurred while uploading '{clean_path}'.",
            original_error=exc,
        ) from exc


def get_fresh_signed_url(storage_path: str) -> str:
    """Generates a fresh temporary Signed URL for an already stored private document."""
    clean_path = _normalize_path(storage_path)
    client = get_supabase_bucket()
    bucket = settings.supabase_storage_bucket

    try:
        res = client.storage.from_(bucket).create_signed_url(
            path=clean_path,
            expires_in=settings.supabase_signed_url_ttl,
        )
        return _extract_signed_url(res, clean_path)
    except StorageVaultError:
        raise
    except StorageException as exc:
        logger.error(
            "Storage API failed creating signed URL for '%s': %s",
            clean_path,
            getattr(exc, "message", exc),
        )
        raise StorageVaultError(
            message=f"Could not generate signed URL for '{clean_path}'.",
            original_error=exc,
        ) from exc
    except Exception as exc:
        logger.error("Unexpected error creating signed URL for '%s': %s", clean_path, type(exc).__name__)
        raise StorageVaultError(
            message=f"Could not generate signed URL for '{clean_path}'.",
            original_error=exc,
        ) from exc


def delete_document(storage_path: str) -> None:
    """Compensation helper: Removes an uploaded file if downstream DB registration fails."""
    clean_path = _normalize_path(storage_path)
    client = get_supabase_bucket()
    bucket = settings.supabase_storage_bucket

    try:
        client.storage.from_(bucket).remove([clean_path])
        logger.warning("Rolled back orphaned file from Supabase: %s", clean_path)
    except StorageException as exc:
        logger.error(
            "Storage API failed deleting orphaned file '%s': %s",
            clean_path,
            getattr(exc, "message", exc),
        )
    except Exception as exc:
        logger.error("Failed to delete orphaned file '%s': %s", clean_path, type(exc).__name__)


def download_document_bytes(storage_path: str) -> bytes:
    """
    Downloads raw file bytes into memory from the private Supabase bucket.
    Intended to be called inside `parser_worker` and released immediately after parsing.
    """
    clean_path = _normalize_path(storage_path)
    client = get_supabase_bucket()
    bucket = settings.supabase_storage_bucket

    try:
        logger.info("Downloading '%s' from bucket '%s' into memory...", clean_path, bucket)
        file_bytes = client.storage.from_(bucket).download(clean_path)

        if not file_bytes:
            raise StorageVaultError(
                message=f"Downloaded document '{clean_path}' is empty (0 bytes)."
            )

        logger.info("Successfully downloaded '%s' (%d bytes).", clean_path, len(file_bytes))
        return file_bytes

    except StorageVaultError:
        raise
    except StorageException as exc:
        logger.error(
            "Storage API failed while downloading '%s': %s",
            clean_path,
            getattr(exc, "message", exc),
        )
        raise StorageVaultError(
            message=f"Failed to retrieve document '{clean_path}' from storage vault.",
            original_error=exc,
        ) from exc
    except Exception as exc:
        logger.error("Unexpected error while downloading '%s': %s", clean_path, type(exc).__name__)
        raise StorageVaultError(
            message=f"Unexpected error occurred while downloading '{clean_path}'.",
            original_error=exc,
        ) from exc