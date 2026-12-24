from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime, timezone
from decimal import Decimal
from typing import Any

import pytest

import src.database.analytics_queries as aq_mod


class _FakeCursor:
    def __init__(self, script: list[dict[str, Any]]):
        self._script = script
        self._idx = -1
        self.executed: list[tuple[str, Any]] = []

    def execute(self, query: str, params: Any = None) -> None:
        self._idx += 1
        self.executed.append((query, params))
        if self._idx < len(self._script) and "raise" in self._script[self._idx]:
            raise self._script[self._idx]["raise"]

    def fetchone(self):
        return self._script[self._idx].get("fetchone")

    def fetchall(self):
        return self._script[self._idx].get("fetchall", [])

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return False


class _FakeConn:
    def __init__(self, cursor: _FakeCursor):
        self._cursor = cursor
        self.rollback_count = 0

    def cursor(self):
        return self._cursor

    def rollback(self) -> None:
        self.rollback_count += 1


def test_get_system_analytics_overview_aggregates_kpis_and_clamps_limit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ts = datetime(2026, 12, 6, 10, 30, 0, tzinfo=timezone.utc)
    script = [
        # 1. Pipeline Status Counts: total=10, verified=6, pending=2, rejected=1, failed=1, processing=0
        # terminal = 6 + 1 + 1 = 8 -> auto_verification_rate = (6 / 8) * 100 = 75.0
        {"fetchone": (10, 6, 2, 1, 1, 0)},
        # 2. Channel Breakdown
        {
            "fetchall": [
                ("TELEGRAM", 6, 4, 1, 1),
                ("API_UPLOAD", 4, 2, 1, 0),
            ]
        },
        # 3. Currency Totals
        {
            "fetchall": [
                ("USD", 4, Decimal("1340.16")),
                ("NPR", 2, Decimal("25000.00")),
            ]
        },
        # 4. Recent Jobs
        {
            "fetchall": [
                ("job-1", "thr_1", "bill_a.jpg", "VERIFIED", "TELEGRAM", ts),
                ("job-2", "thr_2", "bill_b.pdf", "PENDING_HITL", "API_UPLOAD", None),
            ]
        },
    ]

    fake_cur = _FakeCursor(script)
    fake_conn = _FakeConn(fake_cur)

    @contextmanager
    def fake_neon_session():
        yield fake_conn

    monkeypatch.setattr(aq_mod, "neon_session", fake_neon_session)

    # Pass out-of-range limit=999 -> should clamp to 50
    overview = aq_mod.get_system_analytics_overview(recent_limit=999)

    assert overview["total_jobs"] == 10
    assert overview["verified_count"] == 6
    assert overview["pending_hitl_count"] == 2
    assert overview["rejected_count"] == 1
    assert overview["failed_count"] == 1
    assert overview["processing_count"] == 0
    assert overview["auto_verification_rate"] == 75.0

    assert overview["channel_breakdown"] == [
        {"ingest_source": "TELEGRAM", "total": 6, "verified": 4, "pending": 1, "rejected": 1},
        {"ingest_source": "API_UPLOAD", "total": 4, "verified": 2, "pending": 1, "rejected": 0},
    ]
    assert overview["currency_totals"] == [
        {"currency": "USD", "invoice_count": 4, "total_amount": 1340.16},
        {"currency": "NPR", "invoice_count": 2, "total_amount": 25000.0},
    ]
    assert overview["recent_jobs"] == [
        {
            "job_id": "job-1",
            "thread_id": "thr_1",
            "original_filename": "bill_a.jpg",
            "status": "VERIFIED",
            "ingest_source": "TELEGRAM",
            "created_at": ts.isoformat(),
        },
        {
            "job_id": "job-2",
            "thread_id": "thr_2",
            "original_filename": "bill_b.pdf",
            "status": "PENDING_HITL",
            "ingest_source": "API_UPLOAD",
            "created_at": None,
        },
    ]
    assert fake_cur.executed[3][1] == (50,)
    assert fake_conn.rollback_count == 0


def test_get_system_analytics_overview_rolls_back_and_continues_if_verified_invoices_fails(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    script = [
        {"fetchone": (0, 0, 0, 0, 0, 0)},
        {"fetchall": []},
        {"raise": RuntimeError("relation verified_invoices does not exist")},
        {"fetchall": []},
    ]

    fake_cur = _FakeCursor(script)
    fake_conn = _FakeConn(fake_cur)

    @contextmanager
    def fake_neon_session():
        yield fake_conn

    monkeypatch.setattr(aq_mod, "neon_session", fake_neon_session)

    overview = aq_mod.get_system_analytics_overview(recent_limit=5)

    assert overview["total_jobs"] == 0
    assert overview["auto_verification_rate"] == 0.0
    assert overview["currency_totals"] == []
    assert overview["recent_jobs"] == []
    assert fake_conn.rollback_count == 1
