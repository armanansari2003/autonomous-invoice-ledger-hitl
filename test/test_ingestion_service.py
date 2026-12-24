from __future__ import annotations

import io
from types import SimpleNamespace
from typing import Any

import pytest
from PIL import Image, ImageDraw

import src.services.ingestion_service as svc_mod
from src.core.exceptions import DuplicateDocumentError, InvalidDocumentError


def _make_valid_png_bytes() -> bytes:
    """Creates a minimal valid PNG image in memory."""
    img = Image.new("RGB", (200, 300), "white")
    draw = ImageDraw.Draw(img)
    draw.rectangle([20, 20, 180, 80], fill="black")
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


# ==============================================================================
# 1. File Size, MIME & Magic-Bytes Validation Tests
# ==============================================================================


def test_ingest_rejects_empty_file():
    with pytest.raises(InvalidDocumentError, match="empty"):
        svc_mod.ingest_inbound_document(b"", "invoice.png", "image/png")


def test_ingest_rejects_oversized_file(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(svc_mod, "MAX_FILE_SIZE_BYTES", 100)
    with pytest.raises(InvalidDocumentError, match="15 MB"):
        svc_mod.ingest_inbound_document(b"x" * 101, "big.pdf", "application/pdf")


def test_ingest_rejects_unsupported_mime_type():
    with pytest.raises(InvalidDocumentError, match="Unsupported file type"):
        svc_mod.ingest_inbound_document(b"123456789012345", "malware.exe", "application/x-msdownload")


def test_ingest_rejects_spoofed_magic_bytes():
    fake_pdf_bytes = b"NOT_A_REAL_PDF_HEADER_12345"
    with pytest.raises(InvalidDocumentError, match="valid PDF"):
        svc_mod.ingest_inbound_document(fake_pdf_bytes, "fake.pdf", "application/pdf")


# ==============================================================================
# 2. Pre-Upload Duplicate Gate Tests (Zero Supabase & Zero LLM Cost)
# ==============================================================================


def test_ingest_blocks_exact_or_visual_duplicate_before_supabase(monkeypatch: pytest.MonkeyPatch):
    png_bytes = _make_valid_png_bytes()
    upload_called = False

    def fake_check_duplicate(file_sha256: str, visual_phash_bits: str | None = None, max_distance: int = 16):
        assert len(file_sha256) == 64
        assert visual_phash_bits is not None and len(visual_phash_bits) == 64
        assert max_distance == 16
        return {
            "record_id": "job-existing-999",
            "source": "VERIFIED",
            "document_ref": "old_invoice.png",
            "vendor_name": "ABC Company",
            "match_type": "VISUAL_PHASH",
            "distance": 4,
        }

    def fake_upload(**kwargs):
        nonlocal upload_called
        upload_called = True
        return {}

    monkeypatch.setattr(svc_mod, "check_file_hash_exists", fake_check_duplicate)
    monkeypatch.setattr(svc_mod, "upload_original_document", fake_upload)

    with pytest.raises(DuplicateDocumentError, match="VISUAL_PHASH") as exc_info:
        svc_mod.ingest_inbound_document(png_bytes, "cropped_invoice.png", "image/png")

    # Critical assertion: Supabase upload must NEVER run on duplicate
    assert upload_called is False
    assert exc_info.value.existing_record["record_id"] == "job-existing-999"


# ==============================================================================
# 3. Happy Path & Rollback Safety Tests
# ==============================================================================


def test_ingest_happy_path_uploads_and_creates_job_with_phash(monkeypatch: pytest.MonkeyPatch):
    png_bytes = _make_valid_png_bytes()
    captured_job_args: dict[str, Any] = {}

    monkeypatch.setattr(svc_mod, "check_file_hash_exists", lambda **kwargs: None)

    def fake_upload(storage_path: str, file_data: bytes, content_type: str) -> dict[str, Any]:
        assert storage_path.endswith("_my_invoice.png")
        assert file_data == png_bytes
        assert content_type == "image/png"
        return {
            "bucket": "verified-invoices-prod",
            "storage_path": storage_path,
            "signed_url": "https://supabase.local",
        }

    def fake_create_job(**kwargs) -> str:
        captured_job_args.update(kwargs)
        return "job-new-123"

    monkeypatch.setattr(svc_mod, "upload_original_document", fake_upload)
    monkeypatch.setattr(svc_mod, "create_document_job", fake_create_job)

    # Test path traversal sanitization in filename as well
    res = svc_mod.ingest_inbound_document(png_bytes, r"..\..\fakepath\my invoice.png", "image/png")

    assert res["job_id"] == "job-new-123"
    assert res["status"] == "PROCESSING"
    assert res["thread_id"].startswith("thr_")
    assert len(res["file_sha256"]) == 64
    assert len(res["visual_phash"]) == 64
    assert captured_job_args["original_filename"] == "my_invoice.png"
    assert captured_job_args["visual_phash_bits"] == res["visual_phash"]


def test_ingest_rolls_back_supabase_file_when_db_insert_fails(monkeypatch: pytest.MonkeyPatch):
    png_bytes = _make_valid_png_bytes()
    deleted_paths: list[str] = []

    monkeypatch.setattr(svc_mod, "check_file_hash_exists", lambda **kwargs: None)
    monkeypatch.setattr(
        svc_mod,
        "upload_original_document",
        lambda storage_path, file_data, content_type: {
            "bucket": "verified-invoices-prod",
            "storage_path": storage_path,
            "signed_url": "https://supabase.local",
        },
    )
    monkeypatch.setattr(
        svc_mod,
        "create_document_job",
        lambda **kwargs: (_ for _ in ()).throw(ValueError("Concurrent duplicate upload")),
    )
    monkeypatch.setattr(svc_mod, "delete_document", lambda path: deleted_paths.append(path))

    with pytest.raises(DuplicateDocumentError, match="Concurrent duplicate upload") as exc_info:
        svc_mod.ingest_inbound_document(png_bytes, "race_invoice.png", "image/png")

    assert len(deleted_paths) == 1
    assert deleted_paths[0].endswith("_race_invoice.png")
    assert exc_info.value.existing_record["match_type"] == "CONCURRENT_SHA256"
