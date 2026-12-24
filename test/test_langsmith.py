from __future__ import annotations

import os
from unittest.mock import patch

import pytest

from src.config import langsmith_config as ls_mod
from src.services import document_workflow_service as wf_mod


@pytest.fixture(autouse=True)
def _clean_langsmith_env_and_cache(monkeypatch: pytest.MonkeyPatch):
    """Isolates os.environ and clears @lru_cache before/after each test."""
    keys = [
        "LANGSMITH_TRACING",
        "LANGSMITH_API_KEY",
        "LANGSMITH_PROJECT",
        "LANGSMITH_ENDPOINT",
        "LANGCHAIN_TRACING_V2",
        "LANGCHAIN_API_KEY",
        "LANGCHAIN_PROJECT",
        "LANGCHAIN_ENDPOINT",
    ]
    for k in keys:
        monkeypatch.delenv(k, raising=False)
    ls_mod.get_langsmith_settings.cache_clear()
    yield
    ls_mod.get_langsmith_settings.cache_clear()


def test_disables_tracing_when_api_key_missing(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("LANGSMITH_TRACING", "true")
    monkeypatch.setenv("LANGSMITH_API_KEY", "")

    active = ls_mod.configure_langsmith_tracing()

    assert active is False
    assert os.environ.get("LANGSMITH_TRACING") == "false"
    assert os.environ.get("LANGCHAIN_TRACING_V2") == "false"


def test_exports_validated_langsmith_and_langchain_env_vars(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("LANGSMITH_TRACING", "true")
    monkeypatch.setenv("LANGSMITH_API_KEY", "lsv2_pt_test_secret_123")
    monkeypatch.setenv("LANGSMITH_PROJECT", "invoice-prod-trace")
    monkeypatch.setenv("LANGSMITH_ENDPOINT", "https://langchain.com")

    active = ls_mod.configure_langsmith_tracing()

    assert active is True
    assert os.environ["LANGSMITH_TRACING"] == "true"
    assert os.environ["LANGSMITH_API_KEY"] == "lsv2_pt_test_secret_123"
    assert os.environ["LANGSMITH_PROJECT"] == "invoice-prod-trace"
    assert os.environ["LANGSMITH_ENDPOINT"] == "https://langchain.com"

    # Legacy aliases also synced
    assert os.environ["LANGCHAIN_TRACING_V2"] == "true"
    assert os.environ["LANGCHAIN_API_KEY"] == "lsv2_pt_test_secret_123"
    assert os.environ["LANGCHAIN_PROJECT"] == "invoice-prod-trace"
    assert os.environ["LANGCHAIN_ENDPOINT"] == "https://langchain.com"


def test_build_langgraph_run_config_standardizes_tags_and_metadata() -> None:
    class FakeDbSettings:
        app_env = "staging"

    with patch.object(wf_mod, "get_db_settings", return_value=FakeDbSettings()):
        cfg = wf_mod._build_langgraph_run_config(
            thread_id="thr_trace_99",
            recursion_limit=25,
            run_type="hitl-resume",
            extra_tags=["action:approve", "hitl-resume"],  # duplicate tag should deduplicate
            extra_metadata={
                "reviewed_by": "owner@company.com",
                "optional_none": None,
            },
        )

    assert cfg["configurable"] == {"thread_id": "thr_trace_99"}
    assert cfg["recursion_limit"] == 25
    assert cfg["run_name"] == "invoice-hitl-resume:thr_trace_99"
    assert cfg["tags"] == [
        "autonomous-invoice-engine",
        "env:staging",
        "hitl-resume",
        "action:approve",
    ]
    assert cfg["metadata"] == {
        "thread_id": "thr_trace_99",
        "environment": "staging",
        "run_type": "hitl-resume",
        "reviewed_by": "owner@company.com",
    }
