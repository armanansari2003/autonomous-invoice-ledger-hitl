from __future__ import annotations

from typing import Any
from unittest.mock import AsyncMock, patch

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient

from src.api import ingest_router as ir_mod
from src.core.exceptions import DuplicateDocumentError, InvalidDocumentError
from src.services import batch_ingest_service as bis_mod


def _create_test_client() -> TestClient:
    app = FastAPI()

    @app.exception_handler(InvalidDocumentError)
    async def handle_invalid_doc(_request: Request, exc: InvalidDocumentError):
        return JSONResponse(status_code=400, content={"detail": str(exc)})

    app.include_router(ir_mod.router)
    return TestClient(app)


def test_batch_ingest_handles_mixed_queued_duplicate_and_invalid_files() -> None:
    def fake_ingest_inbound(
        *,
        file_bytes: bytes,
        original_filename: str,
        mime_type: str,
        ingest_source: str = "API_UPLOAD",
        source_metadata: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        if "dup" in original_filename:
            raise DuplicateDocumentError(
                message="Duplicate file detected via EXACT_SHA256",
                existing_record={"source": "verified_invoices", "file_sha256": "abc123"},
            )
        if "bad" in original_filename:
            raise InvalidDocumentError("File header does not match a valid PDF document.")

        return {
            "job_id": "job-101",
            "thread_id": "thr_101",
            "status": "PROCESSING",
            "ingest_source": ingest_source,
            "file_sha256": "sha_valid_101",
            "storage_bucket": "invoices-private",
            "storage_path": f"2026/12/thr_101_{original_filename}",
            "signed_url": "https://supabase.co",
        }

    mock_workflow = AsyncMock(return_value={"status": "COMPLETED"})

    with (
        patch.object(bis_mod, "ingest_inbound_document", side_effect=fake_ingest_inbound),
        patch.object(ir_mod, "run_document_workflow", mock_workflow),
    ):
        client = _create_test_client()
        files = [
            ("files", ("valid_inv.pdf", b"%PDF-1.4 valid content", "application/pdf")),
            ("files", ("dup_inv.pdf", b"%PDF-1.4 dup content", "application/pdf")),
            ("files", ("bad_video.mp4", b"not-a-pdf", "video/mp4")),
        ]
        resp = client.post("/api/v1/ingest/batch", files=files)

    assert resp.status_code == 202
    body = resp.json()
    assert body["batch_id"].startswith("BATCH-")
    assert body["ingest_source"] == "API_UPLOAD"
    assert body["total_received"] == 3
    assert body["queued_count"] == 1
    assert body["duplicate_count"] == 1
    assert body["invalid_count"] == 1
    assert body["failed_count"] == 0

    by_name = {item["filename"]: item for item in body["results"]}
    assert by_name["valid_inv.pdf"]["status"] == "QUEUED"
    assert by_name["valid_inv.pdf"]["thread_id"] == "thr_101"
    assert by_name["dup_inv.pdf"]["status"] == "DUPLICATE_BLOCKED"
    assert by_name["bad_video.mp4"]["status"] == "INVALID_FILE"

    # Background LangGraph workflow triggered ONLY for the 1 QUEUED file
    assert mock_workflow.await_count == 1


def test_batch_ingest_rejects_more_than_50_files() -> None:
    client = _create_test_client()
    files = [
        ("files", (f"inv_{i}.pdf", b"%PDF-1.4 test", "application/pdf"))
        for i in range(51)
    ]
    resp = client.post("/api/v1/ingest/batch", files=files)

    assert resp.status_code == 400
    assert "50" in resp.json()["detail"]
