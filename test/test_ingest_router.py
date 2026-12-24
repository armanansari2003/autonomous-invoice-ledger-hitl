from __future__ import annotations

import io
from typing import Any

import pytest
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient

import src.api.ingest_router as router_mod
from src.core.exceptions import (
    DatabaseConnectionError,
    DuplicateDocumentError,
    InfrastructureError,
    InvalidDocumentError,
)


def _create_test_app() -> FastAPI:
    """Builds an isolated FastAPI test app with the same exception handler as main.py."""
    app = FastAPI()

    @app.exception_handler(InfrastructureError)
    async def infrastructure_exception_handler(
        request: Request, exc: InfrastructureError
    ) -> JSONResponse:
        payload: dict[str, Any] = {"detail": exc.message}
        if isinstance(exc, DuplicateDocumentError) and exc.existing_record:
            payload["existing_record"] = exc.existing_record
        return JSONResponse(status_code=exc.status_code, content=payload)

    app.include_router(router_mod.router)
    return app


@pytest.fixture()
def client() -> TestClient:
    return TestClient(_create_test_app())


# ==============================================================================
# 1. Happy Path (202 Accepted + Background Task Dispatch)
# ==============================================================================


def test_ingest_endpoint_returns_202_and_schedules_workflow(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
):
    dispatched_states: list[dict[str, Any]] = []

    def fake_ingest_inbound_document(
        file_bytes: bytes, original_filename: str, mime_type: str
    ) -> dict[str, Any]:
        assert file_bytes == b"%PDF-1.7 fake pdf content"
        assert original_filename == "invoice_oct.pdf"
        assert mime_type == "application/pdf"
        return {
            "job_id": "job-1111",
            "thread_id": "thr_2222",
            "status": "PROCESSING",
            "file_sha256": "a" * 64,
            "visual_phash": "10" * 32,
            "storage_bucket": "verified-invoices-prod",
            "storage_path": "2026/12/thr_2222_invoice_oct.pdf",
            "signed_url": "https://supabase.local",
        }

    async def fake_run_document_workflow(initial_state: dict[str, Any]) -> None:
        dispatched_states.append(initial_state)

    monkeypatch.setattr(router_mod, "ingest_inbound_document", fake_ingest_inbound_document)
    monkeypatch.setattr(router_mod, "run_document_workflow", fake_run_document_workflow)

    response = client.post(
        "/api/v1/ingest",
        files={"file": ("invoice_oct.pdf", io.BytesIO(b"%PDF-1.7 fake pdf content"), "application/pdf")},
    )

    assert response.status_code == 202
    body = response.json()
    assert body["job_id"] == "job-1111"
    assert body["thread_id"] == "thr_2222"
    assert body["status"] == "PROCESSING"

    # Background task must execute with clean initial_state (without visual_phash)
    assert len(dispatched_states) == 1
    assert dispatched_states[0]["thread_id"] == "thr_2222"
    assert "visual_phash" not in dispatched_states[0]


# ==============================================================================
# 2. Pre-Ingestion Duplicate Gate (409 Conflict + Zero Background Dispatch)
# ==============================================================================


def test_ingest_endpoint_returns_409_on_visual_duplicate_and_skips_workflow(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
):
    workflow_called = False

    def fake_ingest_duplicate(**kwargs):
        raise DuplicateDocumentError(
            message="Duplicate file detected via VISUAL_PHASH (already in VERIFIED).",
            existing_record={
                "record_id": "job-existing-01",
                "source": "VERIFIED",
                "match_type": "VISUAL_PHASH",
                "distance": 5,
            },
        )

    async def fake_run_workflow(initial_state: dict[str, Any]) -> None:
        nonlocal workflow_called
        workflow_called = True

    monkeypatch.setattr(router_mod, "ingest_inbound_document", fake_ingest_duplicate)
    monkeypatch.setattr(router_mod, "run_document_workflow", fake_run_workflow)

    response = client.post(
        "/api/v1/ingest",
        files={"file": ("cropped_inv.png", io.BytesIO(b"\x89PNG\r\n\x1a\nfake"), "image/png")},
    )

    assert response.status_code == 409
    body = response.json()
    assert "VISUAL_PHASH" in body["detail"]
    assert body["existing_record"]["record_id"] == "job-existing-01"
    assert workflow_called is False


# ==============================================================================
# 3. Validation & Infrastructure Error Mapping (400, 502, 503)
# ==============================================================================


def test_ingest_endpoint_returns_400_on_invalid_document(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
):
    def fake_ingest_invalid(**kwargs):
        raise InvalidDocumentError("File header does not match a valid PNG image.")

    monkeypatch.setattr(router_mod, "ingest_inbound_document", fake_ingest_invalid)

    response = client.post(
        "/api/v1/ingest",
        files={"file": ("bad.png", io.BytesIO(b"not-a-png"), "image/png")},
    )

    assert response.status_code == 400
    assert "valid PNG" in response.json()["detail"]



# 2. 502 test ko aise update karein:
def test_ingest_endpoint_returns_502_on_supabase_failure(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
):
    def fake_ingest_storage_error(**kwargs):
        raise InfrastructureError(
            message="Supabase bucket upload timed out.",
            status_code=502,
        )

    monkeypatch.setattr(router_mod, "ingest_inbound_document", fake_ingest_storage_error)

    response = client.post(
        "/api/v1/ingest",
        files={"file": ("inv.png", io.BytesIO(b"\x89PNG\r\n\x1a\n12345"), "image/png")},
    )

    assert response.status_code == 502
    assert "Supabase" in response.json()["detail"]



def test_ingest_endpoint_returns_503_on_neon_db_failure(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
):
    def fake_ingest_db_error(**kwargs):
        raise DatabaseConnectionError("Neon DB pool unavailable.")

    monkeypatch.setattr(router_mod, "ingest_inbound_document", fake_ingest_db_error)

    response = client.post(
        "/api/v1/ingest",
        files={"file": ("inv.png", io.BytesIO(b"\x89PNG\r\n\x1a\n12345"), "image/png")},
    )

    assert response.status_code == 503
    assert "Neon DB" in response.json()["detail"]
