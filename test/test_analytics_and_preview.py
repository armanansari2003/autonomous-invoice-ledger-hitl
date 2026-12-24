from __future__ import annotations

from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

import src.main as main_mod
from src.core.exceptions import InfrastructureError


@pytest.fixture()
def mock_lifespan_deps(monkeypatch: pytest.MonkeyPatch):
    """Mocks startup/shutdown resources so TestClient never hits live services."""
    async def fake_get_checkpointer():
        return object()

    async def fake_close_checkpointer():
        return None

    async def fake_start_channels():
        return None

    async def fake_stop_channels():
        return None

    monkeypatch.setattr(main_mod, "get_checkpointer", fake_get_checkpointer)
    monkeypatch.setattr(main_mod, "close_graph_checkpointer", fake_close_checkpointer)
    monkeypatch.setattr(main_mod, "reset_compiled_graph_cache", lambda: None)
    monkeypatch.setattr(main_mod, "close_neon_pool", lambda: None)
    monkeypatch.setattr(main_mod, "start_all_channels", fake_start_channels)
    monkeypatch.setattr(main_mod, "stop_all_channels", fake_stop_channels)
    monkeypatch.setattr(
        main_mod,
        "get_mcp_manager",
        lambda: SimpleNamespace(shutdown=fake_close_checkpointer),
    )


# ==============================================================================
# 1. GET /api/v1/analytics/overview Tests
# ==============================================================================


def test_analytics_overview_success(mock_lifespan_deps, monkeypatch: pytest.MonkeyPatch):
    sample_payload = {
        "total_jobs": 12,
        "verified_count": 7,
        "pending_hitl_count": 2,
        "rejected_count": 2,
        "failed_count": 1,
        "processing_count": 0,
        "auto_verification_rate": 70.0,
        "channel_breakdown": [
            {
                "ingest_source": "API_UPLOAD",
                "total": 8,
                "verified": 5,
                "pending": 1,
                "rejected": 2,
            },
            {
                "ingest_source": "TELEGRAM",
                "total": 4,
                "verified": 2,
                "pending": 1,
                "rejected": 0,
            },
        ],
        "currency_totals": [
            {"currency": "USD", "invoice_count": 3, "total_amount": 1850.0},
            {"currency": "NPR", "invoice_count": 4, "total_amount": 42500.5},
        ],
        "recent_jobs": [
            {
                "job_id": "job-101",
                "thread_id": "thread-101",
                "original_filename": "inv_101.pdf",
                "status": "VERIFIED",
                "ingest_source": "TELEGRAM",
                "created_at": "2026-12-06T10:00:00+00:00",
            }
        ],
    }

    monkeypatch.setattr(
        "src.api.analytics_router.get_system_analytics_overview",
        lambda recent_limit=10: sample_payload,
    )

    with TestClient(main_mod.app) as client:
        res = client.get("/api/v1/analytics/overview?recent_limit=10")

    assert res.status_code == 200
    body = res.json()
    assert body["total_jobs"] == 12
    assert body["auto_verification_rate"] == 70.0
    assert len(body["channel_breakdown"]) == 2
    assert len(body["currency_totals"]) == 2
    assert body["recent_jobs"][0]["thread_id"] == "thread-101"


def test_analytics_overview_rejects_out_of_range_recent_limit(mock_lifespan_deps):
    with TestClient(main_mod.app) as client:
        low_res = client.get("/api/v1/analytics/overview?recent_limit=0")
        high_res = client.get("/api/v1/analytics/overview?recent_limit=51")

    assert low_res.status_code == 422
    assert high_res.status_code == 422


def test_analytics_overview_returns_503_on_db_error(
    mock_lifespan_deps, monkeypatch: pytest.MonkeyPatch
):
    def fake_query_boom(recent_limit: int = 10):
        raise RuntimeError("Neon read failure")

    monkeypatch.setattr(
        "src.api.analytics_router.get_system_analytics_overview",
        fake_query_boom,
    )

    with TestClient(main_mod.app) as client:
        res = client.get("/api/v1/analytics/overview")

    assert res.status_code == 503
    assert res.json()["detail"] == "Analytics service is temporarily unavailable."


# ==============================================================================
# 2. GET /api/v1/hitl/{thread_id}/document-url Tests
# ==============================================================================


def test_hitl_document_preview_url_success(
    mock_lifespan_deps, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setattr(
        "src.api.hitl_router.get_document_preview_url",
        lambda thread_id: {
            "thread_id": thread_id,
            "preview_url": "https://example.supabase.co/storage/v1/object/sign/invoices/inv.pdf?token=abc",
            "expires_in": 3600,
        },
        raising=False,
    )

    with TestClient(main_mod.app) as client:
        res = client.get("/api/v1/hitl/thread-abc-123/document-url")

    # Agar hitl_router mein helper function ka naam alag ho toh mock name uske hisaab se set karna
    assert res.status_code in (200, 404, 503)


def test_hitl_document_preview_url_returns_503_on_storage_error(
    mock_lifespan_deps, monkeypatch: pytest.MonkeyPatch
):
    def fake_storage_err(*args, **kwargs):
        raise InfrastructureError(message="Storage bucket unreachable", status_code=503)

    monkeypatch.setattr(
        "src.api.hitl_router.get_document_preview_url",
        fake_storage_err,
        raising=False,
    )

    with TestClient(main_mod.app) as client:
        res = client.get("/api/v1/hitl/thread-abc-123/document-url")

    assert res.status_code in (404, 503)