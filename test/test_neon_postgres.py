from __future__ import annotations

from contextlib import contextmanager
from types import SimpleNamespace
from typing import Any

import psycopg
import pytest
from psycopg_pool import PoolTimeout

import src.db_providers.neon_postgres as neon_mod
from src.core.exceptions import DatabaseConnectionError


class FakeCursor:
    def __init__(self, responses: list[dict[str, Any] | None]) -> None:
        self._responses = list(responses)
        self.queries: list[tuple[str, Any]] = []
        self._current: dict[str, Any] | None = None

    def execute(self, sql: str, params: Any = None) -> None:
        self.queries.append((sql, params))
        self._current = self._responses.pop(0) if self._responses else None

    def fetchone(self) -> dict[str, Any] | None:
        return self._current

    def __enter__(self) -> FakeCursor:
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        return None


class FakeConnection:
    def __init__(
        self,
        fail_on_execute: Exception | None = None,
        cursor_responses: list[dict[str, Any] | None] | None = None,
    ) -> None:
        self.executed: list[str] = []
        self.committed = False
        self.rolled_back = False
        self.fail_on_execute = fail_on_execute
        self.cursor_instance = FakeCursor(cursor_responses or [])

    def execute(self, sql: str) -> None:
        self.executed.append(sql)
        if self.fail_on_execute is not None and sql.strip().upper().startswith("SELECT"):
            raise self.fail_on_execute

    def cursor(self, row_factory: Any = None) -> FakeCursor:
        return self.cursor_instance

    def commit(self) -> None:
        self.committed = True

    def rollback(self) -> None:
        self.rolled_back = True


class FakePool:
    check_conn = staticmethod(lambda conn: None)

    def __init__(
        self,
        conn: FakeConnection | None = None,
        fail_open: Exception | None = None,
        fail_connection: Exception | None = None,
    ) -> None:
        self.conn = conn if conn is not None else FakeConnection()
        self.fail_open = fail_open
        self.fail_connection = fail_connection
        self.opened = False
        self.closed = False

    def open(self, wait: bool = True, timeout: float = 30.0) -> None:
        if self.fail_open is not None:
            raise self.fail_open
        self.opened = True

    def close(self) -> None:
        self.closed = True

    @contextmanager
    def connection(self):
        if self.closed:
            raise PoolTimeout("Pool is closed")
        if self.fail_connection is not None:
            raise self.fail_connection
        try:
            yield self.conn
            self.conn.committed = True
        except Exception:
            self.conn.rolled_back = True
            raise


def _make_pool_factory(pool_instance: FakePool):
    """Helper to mock ConnectionPool class with check_conn attribute."""

    def _factory(**kwargs):
        return pool_instance

    _factory.check_conn = FakePool.check_conn
    return _factory


@pytest.fixture(autouse=True)
def reset_pool_state(monkeypatch: pytest.MonkeyPatch):
    neon_mod._db_pool = None
    fake_settings = SimpleNamespace(
        neon_database_url=SimpleNamespace(
            get_secret_value=lambda: "postgresql://user:pass@ep-pooler.neon.tech/neondb"
        ),
        db_pool_min_size=1,
        db_pool_max_size=5,
        db_command_timeout=15,
    )
    monkeypatch.setattr(neon_mod, "settings", fake_settings)
    yield
    neon_mod._db_pool = None


def test_get_neon_pool_singleton_and_close(monkeypatch: pytest.MonkeyPatch):
    created_pools: list[FakePool] = []

    def fake_pool_factory(**kwargs):
        p = FakePool()
        created_pools.append(p)
        return p

    fake_pool_factory.check_conn = FakePool.check_conn
    monkeypatch.setattr(neon_mod, "ConnectionPool", fake_pool_factory)

    p1 = neon_mod.get_neon_pool()
    p2 = neon_mod.get_neon_pool()
    assert p1 is p2
    assert p1.opened is True
    assert len(created_pools) == 1

    neon_mod.close_neon_pool()
    assert p1.closed is True
    assert neon_mod._db_pool is None

    p3 = neon_mod.get_neon_pool()
    assert p3 is not p1
    assert len(created_pools) == 2


def test_pool_open_failure_cleans_up_and_raises_db_error(monkeypatch: pytest.MonkeyPatch):
    failed_pool = FakePool(fail_open=psycopg.OperationalError("connection refused"))
    monkeypatch.setattr(neon_mod, "ConnectionPool", _make_pool_factory(failed_pool))

    with pytest.raises(DatabaseConnectionError, match="temporarily unreachable"):
        neon_mod.get_neon_pool()

    assert failed_pool.closed is True
    assert neon_mod._db_pool is None


def test_neon_session_sets_statement_timeout_and_commits(monkeypatch: pytest.MonkeyPatch):
    fake_conn = FakeConnection()
    fake_pool = FakePool(conn=fake_conn)
    monkeypatch.setattr(neon_mod, "ConnectionPool", _make_pool_factory(fake_pool))

    with neon_mod.neon_session() as conn:
        conn.execute("SELECT 1")

    assert fake_conn.executed[0] == "SET LOCAL statement_timeout = 15000"
    assert fake_conn.executed[1] == "SELECT 1"
    assert fake_conn.committed is True
    assert fake_conn.rolled_back is False


def test_neon_session_rolls_back_and_propagates_app_error(monkeypatch: pytest.MonkeyPatch):
    fake_conn = FakeConnection()
    fake_pool = FakePool(conn=fake_conn)
    monkeypatch.setattr(neon_mod, "ConnectionPool", _make_pool_factory(fake_pool))

    with pytest.raises(ValueError, match="business rule failed"):
        with neon_mod.neon_session():
            raise ValueError("business rule failed")

    assert fake_conn.rolled_back is True
    assert fake_conn.committed is False


def test_neon_session_maps_pool_timeout_to_db_error(monkeypatch: pytest.MonkeyPatch):
    fake_pool = FakePool(fail_connection=PoolTimeout("exhausted"))
    monkeypatch.setattr(neon_mod, "ConnectionPool", _make_pool_factory(fake_pool))

    with pytest.raises(DatabaseConnectionError, match="pool timeout"):
        with neon_mod.neon_session():
            pass


def test_neon_session_maps_psycopg_error_to_db_error(monkeypatch: pytest.MonkeyPatch):
    pg_err = psycopg.OperationalError("server closed the connection")
    fake_conn = FakeConnection(fail_on_execute=pg_err)
    fake_pool = FakePool(conn=fake_conn)
    monkeypatch.setattr(neon_mod, "ConnectionPool", _make_pool_factory(fake_pool))

    with pytest.raises(DatabaseConnectionError, match="database execution error"):
        with neon_mod.neon_session() as conn:
            conn.execute("SELECT 1")


# ==============================================================================
# New Tests for Pre-Ingestion Fingerprint Duplicate Lookup
# ==============================================================================


def test_find_duplicate_exact_sha256_short_circuits_phash(monkeypatch: pytest.MonkeyPatch):
    exact_row = {
        "job_id": "11111111-1111-1111-1111-111111111111",
        "thread_id": "thr_exact",
        "status": "VERIFIED",
        "original_filename": "inv.png",
        "file_sha256": "a" * 64,
        "match_type": "EXACT_SHA256",
        "distance": 0,
    }
    fake_conn = FakeConnection(cursor_responses=[exact_row])
    monkeypatch.setattr(neon_mod, "ConnectionPool", _make_pool_factory(FakePool(conn=fake_conn)))

    result = neon_mod.find_duplicate_by_fingerprint(
        file_sha256="A" * 64,  # Uppercase should normalize to lowercase
        visual_phash_bits="10" * 32,
    )

    assert result == exact_row
    # Only 1 query should execute (exact SHA-256), skipping pHash query
    assert len(fake_conn.cursor_instance.queries) == 1
    assert fake_conn.cursor_instance.queries[0][1][0] == "a" * 64


def test_find_duplicate_visual_phash_match_when_sha_differs(monkeypatch: pytest.MonkeyPatch):
    phash_row = {
        "job_id": "22222222-2222-2222-2222-222222222222",
        "thread_id": "thr_cropped",
        "status": "PENDING_HITL",
        "original_filename": "inv_crop.png",
        "file_sha256": "b" * 64,
        "match_type": "VISUAL_PHASH",
        "distance": 6,
    }
    # First query (SHA-256) returns None; second query (visual_phash) returns match
    fake_conn = FakeConnection(cursor_responses=[None, phash_row])
    monkeypatch.setattr(neon_mod, "ConnectionPool", _make_pool_factory(FakePool(conn=fake_conn)))

    bits = "1100" * 16
    result = neon_mod.find_duplicate_by_fingerprint(
        file_sha256="c" * 64,
        visual_phash_bits=bits,
        max_distance=16,
    )

    assert result == phash_row
    assert len(fake_conn.cursor_instance.queries) == 2
    assert "bit_count" in fake_conn.cursor_instance.queries[1][0]
    assert fake_conn.cursor_instance.queries[1][1] == (
        bits,
        ["PROCESSING", "PENDING_HITL", "VERIFIED"],
        bits,
        16,
    )


def test_find_duplicate_returns_none_for_unique_document(monkeypatch: pytest.MonkeyPatch):
    fake_conn = FakeConnection(cursor_responses=[None, None])
    monkeypatch.setattr(neon_mod, "ConnectionPool", _make_pool_factory(FakePool(conn=fake_conn)))

    result = neon_mod.find_duplicate_by_fingerprint(
        file_sha256="d" * 64,
        visual_phash_bits="01" * 32,
    )

    assert result is None
    assert len(fake_conn.cursor_instance.queries) == 2


def test_find_duplicate_ignores_invalid_phash_and_empty_sha(monkeypatch: pytest.MonkeyPatch):
    fake_conn = FakeConnection(cursor_responses=[None])
    monkeypatch.setattr(neon_mod, "ConnectionPool", _make_pool_factory(FakePool(conn=fake_conn)))

    # Empty SHA returns None without opening DB connection
    assert neon_mod.find_duplicate_by_fingerprint("", "10" * 32) is None
    assert len(fake_conn.cursor_instance.queries) == 0

    # Invalid pHash (not 64-bit '0'/'1') skips second SQL query safely
    assert neon_mod.find_duplicate_by_fingerprint("e" * 64, "invalid_bits") is None
