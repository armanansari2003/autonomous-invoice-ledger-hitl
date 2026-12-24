from __future__ import annotations

from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

import src.main as main_mod
from src.core.exceptions import DuplicateDocumentError, InfrastructureError


class FakeMcpManager:
    def __init__(self) -> None:
        self.shutdown_called = False

    async def shutdown(self) -> None:
        self.shutdown_called = True


@pytest.fixture()
def mock_lifespan_deps(monkeypatch: pytest.MonkeyPatch):
    """Mocks startup/shutdown resources so TestClient never hits live Neon DB or channels."""
    events: list[str] = []
    fake_mcp = FakeMcpManager()
    fake_settings = SimpleNamespace(app_env="test", cors_origins=["*"])

    async def fake_get_checkpointer():
        events.append("get_checkpointer")
        return object()

    async def fake_close_checkpointer():
        events.append("close_graph_checkpointer")

    async def fake_start_all_channels():
        events.append("start_all_channels")

    async def fake_stop_all_channels():
        events.append("stop_all_channels")

    def fake_reset_graph():
        events.append("reset_compiled_graph_cache")

    def fake_close_neon():
        events.append("close_neon_pool")

    monkeypatch.setattr(main_mod, "get_db_settings", lambda: fake_settings)
    monkeypatch.setattr(main_mod, "settings", fake_settings)
    monkeypatch.setattr(main_mod, "get_checkpointer", fake_get_checkpointer)
    monkeypatch.setattr(main_mod, "get_mcp_manager", lambda: fake_mcp)
    monkeypatch.setattr(main_mod, "start_all_channels", fake_start_all_channels)
    monkeypatch.setattr(main_mod, "stop_all_channels", fake_stop_all_channels)
    monkeypatch.setattr(main_mod, "reset_compiled_graph_cache", fake_reset_graph)
    monkeypatch.setattr(main_mod, "close_graph_checkpointer", fake_close_checkpointer)
    monkeypatch.setattr(main_mod, "close_neon_pool", fake_close_neon)

    return events, fake_mcp


# ==============================================================================
# 1. /health Endpoint & Router Registration Tests
# ==============================================================================


def test_health_returns_healthy_when_checkpointer_ok(
    mock_lifespan_deps, monkeypatch: pytest.MonkeyPatch
):
    async def fake_health_ok() -> bool:
        return True

    monkeypatch.setattr(main_mod, "checkpointer_health_check", fake_health_ok)

    with TestClient(main_mod.app) as client:
        res = client.get("/health")

    assert res.status_code == 200
    assert res.json() == {
        "status": "healthy",
        "environment": "test",
        "checkpointer_healthy": True,
    }


def test_health_returns_degraded_when_checkpointer_fails_or_raises(
    mock_lifespan_deps, monkeypatch: pytest.MonkeyPatch
):
    async def fake_health_boom() -> bool:
        raise RuntimeError("Neon timeout")

    monkeypatch.setattr(main_mod, "checkpointer_health_check", fake_health_boom)

    with TestClient(main_mod.app) as client:
        res = client.get("/health")

    assert res.status_code == 200
    assert res.json() == {
        "status": "degraded",
        "environment": "test",
        "checkpointer_healthy": False,
    }


def test_analytics_route_is_registered_on_app(mock_lifespan_deps):
   with TestClient(main_mod.app) as client:
        paths = list(client.app.openapi()["paths"].keys())
        assert "/api/v1/analytics/overview" in paths

# ==============================================================================
# 2. Lifespan Startup & Shutdown Cleanup Tests
# ==============================================================================


def test_lifespan_runs_startup_and_full_shutdown_cleanup(mock_lifespan_deps):
    events, fake_mcp = mock_lifespan_deps

    with TestClient(main_mod.app):
        assert events == ["get_checkpointer", "start_all_channels"]

    assert fake_mcp.shutdown_called is True
    assert events == [
        "get_checkpointer",
        "start_all_channels",
        "stop_all_channels",
        "reset_compiled_graph_cache",
        "close_graph_checkpointer",
        "close_neon_pool",
    ]


def test_lifespan_cleans_up_resources_even_when_startup_fails(
    mock_lifespan_deps, monkeypatch: pytest.MonkeyPatch
):
    events, fake_mcp = mock_lifespan_deps

    async def failing_checkpointer():
        raise RuntimeError("Startup DB failure")

    monkeypatch.setattr(main_mod, "get_checkpointer", failing_checkpointer)

    with pytest.raises(RuntimeError, match="Startup DB failure"):
        with TestClient(main_mod.app):
            pass

    assert fake_mcp.shutdown_called is True
    assert "stop_all_channels" in events
    assert "reset_compiled_graph_cache" in events
    assert "close_graph_checkpointer" in events
    assert "close_neon_pool" in events


# ==============================================================================
# 3. Global InfrastructureError Exception Handler Tests
# ==============================================================================


def test_duplicate_document_error_returns_409_with_existing_record(
    mock_lifespan_deps, monkeypatch: pytest.MonkeyPatch
):
    def fake_ingest_dup(**kwargs):
        raise DuplicateDocumentError(
            message="Duplicate invoice detected via VISUAL_PHASH.",
            existing_record={"record_id": "job-999", "match_type": "VISUAL_PHASH"},
        )

    monkeypatch.setattr("src.api.ingest_router.ingest_inbound_document", fake_ingest_dup)

    with TestClient(main_mod.app) as client:
        res = client.post(
            "/api/v1/ingest",
            files={"file": ("dup.png", b"\x89PNG\r\n\x1a\n12345", "image/png")},
        )

    assert res.status_code == 409
    assert res.json() == {
        "detail": "Duplicate invoice detected via VISUAL_PHASH.",
        "existing_record": {"record_id": "job-999", "match_type": "VISUAL_PHASH"},
    }


def test_infrastructure_error_sanitizes_invalid_status_code_to_503(
    mock_lifespan_deps, monkeypatch: pytest.MonkeyPatch
):
    def fake_ingest_weird_err(**kwargs):
        err = InfrastructureError(message="Upstream outage")
        err.status_code = 999  # Out-of-range status code should fallback safely to 503
        raise err

    monkeypatch.setattr("src.api.ingest_router.ingest_inbound_document", fake_ingest_weird_err)

    with TestClient(main_mod.app) as client:
        res = client.post(
            "/api/v1/ingest",
            files={"file": ("err.png", b"\x89PNG\r\n\x1a\n12345", "image/png")},
        )

    assert res.status_code == 503
    assert res.json() == {"detail": "Upstream outage"}