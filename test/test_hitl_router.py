from __future__ import annotations

from typing import Any

import pytest
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient

from src.api import hitl_router as router_mod
from src.core.exceptions import (
    DatabaseConnectionError,
    DuplicateDocumentError,
    InfrastructureError,
)


def _create_test_app() -> FastAPI:
    """Builds an isolated FastAPI test app with the same InfrastructureError handler as main.py."""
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
# 1. GET /api/v1/hitl/pending Tests
# ==============================================================================


def test_list_pending_hitl_returns_queue(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
):
    async def fake_fetch_pending(limit: int = 50) -> list[dict[str, Any]]:
        assert limit == 25
        return [
            {
                "job_id": "job-101",
                "thread_id": "thr_abc123",
                "status": "PENDING_HITL",
                "original_filename": "invoice_101.pdf",
            }
        ]

    monkeypatch.setattr(router_mod, "fetch_pending_hitl_queue", fake_fetch_pending)

    res = client.get("/api/v1/hitl/pending?limit=25")
    assert res.status_code == 200
    data = res.json()
    assert len(data) == 1
    assert data[0]["thread_id"] == "thr_abc123"


def test_list_pending_hitl_returns_503_on_db_error(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
):
    async def fake_fetch_fail(limit: int = 50):
        raise DatabaseConnectionError(message="Neon DB unreachable")

    monkeypatch.setattr(router_mod, "fetch_pending_hitl_queue", fake_fetch_fail)

    res = client.get("/api/v1/hitl/pending")
    assert res.status_code == 503
    assert "Database unavailable" in res.json()["detail"]


# ==============================================================================
# 2. GET /api/v1/hitl/{thread_id} Tests
# ==============================================================================


def test_get_workflow_status_rejects_invalid_thread_id(client: TestClient):
    res = client.get("/api/v1/hitl/bad$thread!id")
    assert res.status_code == 400
    assert "invalid characters" in res.json()["detail"]


def test_get_workflow_status_returns_404_when_missing(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
):
    async def fake_snapshot_none(thread_id: str):
        assert thread_id == "thr_missing_999"
        return None

    monkeypatch.setattr(router_mod, "get_workflow_state_snapshot", fake_snapshot_none)

    res = client.get("/api/v1/hitl/thr_missing_999")
    assert res.status_code == 404
    assert "thr_missing_999" in res.json()["detail"]


def test_get_workflow_status_returns_snapshot(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
):
    async def fake_snapshot(thread_id: str) -> dict[str, Any]:
        return {
            "thread_id": thread_id,
            "job_id": "job-555",
            "job_status": "PENDING_HITL",
            "hitl_status": "AWAITING_REVIEW",
            "is_interrupted": True,
            "next_nodes": ["hitl_ledger_worker"],
            "pending_hitl_prompt": {"reason": "Arithmetic discrepancy"},
            "extracted_invoice": {"invoice_number": "INV-555", "total_amount": 1200.0},
            "validation_report": {"is_valid": False, "requires_hitl": True},
            "ledger_result": None,
            "final_audit_report": None,
            "route_history": ["supervisor", "parser_worker", "validator_worker"],
            "last_error": None,
        }

    monkeypatch.setattr(router_mod, "get_workflow_state_snapshot", fake_snapshot)

    res = client.get("/api/v1/hitl/thr_valid_555")
    assert res.status_code == 200
    body = res.json()
    assert body["thread_id"] == "thr_valid_555"
    assert body["job_status"] == "PENDING_HITL"
    assert body["hitl_status"] == "AWAITING_REVIEW"
    assert body["is_interrupted"] is True


# ==============================================================================
# 3. POST /api/v1/hitl/{thread_id}/resume Tests
# ==============================================================================


def test_resume_hitl_workflow_success(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
):
    captured_call: dict[str, Any] = {}

    async def fake_resume(thread_id: str, resume_payload: dict[str, Any]) -> dict[str, Any]:
        captured_call["thread_id"] = thread_id
        captured_call["resume_payload"] = resume_payload
        return {
            "thread_id": thread_id,
            "status": "VERIFIED",
            "final_audit_report": {"final_status": "VERIFIED"},
        }

    monkeypatch.setattr(router_mod, "resume_document_workflow", fake_resume)

    res = client.post(
        "/api/v1/hitl/thr_resume_01/resume",
        json={
            "action": "approve",
            "reviewed_by": "  accountant@biratnagar.com  ",
            "reason": "Verified against physical bill",
        },
    )

    assert res.status_code == 200
    assert res.json()["status"] == "VERIFIED"
    assert captured_call["thread_id"] == "thr_resume_01"
    assert captured_call["resume_payload"]["action"] == "APPROVE"
    assert captured_call["resume_payload"]["reviewed_by"] == "accountant@biratnagar.com"


def test_resume_hitl_workflow_requires_reason_on_reject(client: TestClient):
    res = client.post(
        "/api/v1/hitl/thr_reject_01/resume",
        json={
            "action": "REJECT",
            "reviewed_by": "accountant@biratnagar.com",
            "reason": "   ",
        },
    )
    assert res.status_code == 422


def test_resume_hitl_workflow_returns_409_when_not_paused(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
):
    async def fake_resume_conflict(thread_id: str, resume_payload: dict[str, Any]):
        raise ValueError("Workflow is already completed and not paused for HITL.")

    monkeypatch.setattr(router_mod, "resume_document_workflow", fake_resume_conflict)

    res = client.post(
        "/api/v1/hitl/thr_done_01/resume",
        json={
            "action": "REJECT",
            "reviewed_by": "accountant@biratnagar.com",
            "reason": "Duplicate invoice",
        },
    )

    assert res.status_code == 409
    assert "not paused for HITL" in res.json()["detail"]


def test_resume_hitl_workflow_propagates_duplicate_document_error_as_409(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
):
    async def fake_resume_dup_error(thread_id: str, resume_payload: dict[str, Any]):
        raise DuplicateDocumentError(
            message="Invoice INV-001 already exists in verified_invoices.",
            existing_record={"invoice_id": "inv-existing-777"},
        )

    monkeypatch.setattr(router_mod, "resume_document_workflow", fake_resume_dup_error)

    res = client.post(
        "/api/v1/hitl/thr_dup_01/resume",
        json={
            "action": "APPROVE",
            "reviewed_by": "accountant@biratnagar.com",
            "reason": "Force approve attempt",
        },
    )

    assert res.status_code == 409
    body = res.json()
    assert "INV-001" in body["detail"]
    assert body["existing_record"]["invoice_id"] == "inv-existing-777"

# ==============================================================================
# GET /api/v1/hitl/{thread_id}/document-url Tests
# ==============================================================================


def test_get_document_preview_url_success(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
):
    def fake_get_meta(thread_id: str) -> dict[str, Any]:
        assert thread_id == "thr_doc_101"
        return {
            "job_id": "job-doc-101",
            "thread_id": "thr_doc_101",
            "status": "PENDING_HITL",
            "original_filename": "vat_bill_101.pdf",
            "mime_type": "application/pdf",
            "storage_bucket": "invoices-private",
            "storage_path": "2026/12/vat_bill_101.pdf",
        }

    def fake_get_signed_url(path: str) -> str:
        assert path == "2026/12/vat_bill_101.pdf"
        return "https://example.supabase.co/storage/v1/object/sign/invoices-private/2026/12/vat_bill_101.pdf?token=abc"

    monkeypatch.setattr(router_mod, "get_job_storage_metadata", fake_get_meta)
    monkeypatch.setattr(router_mod, "get_fresh_signed_url", fake_get_signed_url)

    res = client.get("/api/v1/hitl/thr_doc_101/document-url")
    assert res.status_code == 200
    body = res.json()
    assert body["thread_id"] == "thr_doc_101"
    assert body["job_id"] == "job-doc-101"
    assert body["original_filename"] == "vat_bill_101.pdf"
    assert body["mime_type"] == "application/pdf"
    assert body["expires_in_seconds"] == 900
    assert body["signed_url"].startswith("https://example.supabase.co/")


def test_get_document_preview_url_returns_404_when_job_missing(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setattr(router_mod, "get_job_storage_metadata", lambda _tid: None)

    res = client.get("/api/v1/hitl/thr_no_job_404/document-url")
    assert res.status_code == 404
    assert "thr_no_job_404" in res.json()["detail"]


def test_get_document_preview_url_returns_404_when_storage_path_missing(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setattr(
        router_mod,
        "get_job_storage_metadata",
        lambda _tid: {
            "job_id": "job-no-path",
            "thread_id": "thr_no_path",
            "original_filename": "scan.jpg",
            "mime_type": "image/jpeg",
            "storage_path": "",
        },
    )

    res = client.get("/api/v1/hitl/thr_no_path/document-url")
    assert res.status_code == 404
    assert "Storage object path missing" in res.json()["detail"]


def test_get_document_preview_url_returns_503_on_storage_error(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setattr(
        router_mod,
        "get_job_storage_metadata",
        lambda _tid: {
            "job_id": "job-err-503",
            "thread_id": "thr_err_503",
            "original_filename": "scan.jpg",
            "mime_type": "image/jpeg",
            "storage_path": "2026/12/scan.jpg",
        },
    )

    def fake_signed_url_fail(_path: str) -> str:
        raise RuntimeError("Supabase storage timeout")

    monkeypatch.setattr(router_mod, "get_fresh_signed_url", fake_signed_url_fail)

    res = client.get("/api/v1/hitl/thr_err_503/document-url")
    assert res.status_code == 503
    assert "temporarily unavailable" in res.json()["detail"]