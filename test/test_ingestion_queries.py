from __future__ import annotations

from contextlib import contextmanager
from typing import Any

import pytest
from psycopg.errors import UniqueViolation

import src.database.ingestion_queries as iq_mod
from src.core.exceptions import DatabaseConnectionError


class FakeCursor:
    def __init__(self, responses: list[Any] | None = None, fail_exc: Exception | None = None) -> None:
        self._responses = list(responses or [])
        self.fail_exc = fail_exc
        self.queries: list[tuple[str, Any]] = []
        self._current: Any = None

    def execute(self, sql: str, params: Any = None) -> None:
        self.queries.append((sql, params))
        if self.fail_exc is not None:
            raise self.fail_exc
        self._current = self._responses.pop(0) if self._responses else None

    def fetchone(self) -> Any:
        return self._current

    def __enter__(self) -> FakeCursor:
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        return None


class FakeConnection:
    def __init__(self, cursor: FakeCursor) -> None:
        self._cursor = cursor

    def cursor(self, row_factory: Any = None) -> FakeCursor:
        return self._cursor


def _patch_neon_session(monkeypatch: pytest.MonkeyPatch, cursor: FakeCursor) -> None:
    @contextmanager
    def _fake_session():
        yield FakeConnection(cursor)

    monkeypatch.setattr(iq_mod, "neon_session", _fake_session)


# ==============================================================================
# 1. check_file_hash_exists Tests
# ==============================================================================


def test_check_file_hash_exists_returns_exact_match_and_skips_phash(monkeypatch: pytest.MonkeyPatch):
    exact_row = {
        "record_id": "11111111-1111-1111-1111-111111111111",
        "source": "VERIFIED_LEDGER",
        "document_ref": "INV-001",
        "vendor_name": "ABC Company",
        "match_type": "EXACT_SHA256",
        "distance": 0,
    }
    cur = FakeCursor(responses=[exact_row])
    _patch_neon_session(monkeypatch, cur)

    res = iq_mod.check_file_hash_exists(
        file_sha256="  " + ("A" * 64) + "  ",
        visual_phash_bits="10" * 32,
    )

    assert res == exact_row
    assert len(cur.queries) == 1
    assert cur.queries[0][1][0] == "a" * 64


def test_check_file_hash_exists_falls_back_to_visual_phash(monkeypatch: pytest.MonkeyPatch):
    visual_row = {
        "record_id": "22222222-2222-2222-2222-222222222222",
        "source": "PENDING_HITL",
        "document_ref": "cropped_inv.png",
        "vendor_name": None,
        "match_type": "VISUAL_PHASH",
        "distance": 8,
    }
    cur = FakeCursor(responses=[None, visual_row])
    _patch_neon_session(monkeypatch, cur)

    bits = "1100" * 16
    res = iq_mod.check_file_hash_exists(
        file_sha256="b" * 64,
        visual_phash_bits=bits,
        max_distance=16,
    )

    assert res == visual_row
    assert len(cur.queries) == 2
    assert "bit_count" in cur.queries[1][0]
    assert cur.queries[1][1] == (
        bits,
        ["PROCESSING", "PENDING_HITL", "VERIFIED"],
        bits,
        16,
    )


def test_check_file_hash_exists_returns_none_when_unique(monkeypatch: pytest.MonkeyPatch):
    cur = FakeCursor(responses=[None, None])
    _patch_neon_session(monkeypatch, cur)

    res = iq_mod.check_file_hash_exists(
        file_sha256="c" * 64,
        visual_phash_bits="01" * 32,
    )

    assert res is None
    assert len(cur.queries) == 2


def test_check_file_hash_exists_handles_empty_sha_and_invalid_phash(monkeypatch: pytest.MonkeyPatch):
    cur = FakeCursor(responses=[None])
    _patch_neon_session(monkeypatch, cur)

    # Empty SHA short-circuits before opening session
    assert iq_mod.check_file_hash_exists("   ", "10" * 32) is None
    assert len(cur.queries) == 0

    # Invalid pHash skips second visual query safely
    assert iq_mod.check_file_hash_exists("d" * 64, "not_64_bits") is None
    assert len(cur.queries) == 1


# ==============================================================================
# 2. create_document_job Tests
# ==============================================================================


def test_create_document_job_inserts_with_valid_phash(monkeypatch: pytest.MonkeyPatch):
    cur = FakeCursor(responses=[("job-uuid-123",)])
    _patch_neon_session(monkeypatch, cur)

    bits = "1010" * 16
    job_id = iq_mod.create_document_job(
        thread_id="thr_abc",
        storage_bucket="verified-invoices-prod",
        storage_path="2026/12/thr_abc_inv.png",
        original_filename="inv.png",
        mime_type="image/png",
        file_sha256="E" * 64,
        visual_phash_bits=bits,
    )

    assert job_id == "job-uuid-123"
    assert len(cur.queries) == 1
    params = cur.queries[0][1]
    assert params[5] == "e" * 64
    assert params[6] == bits


def test_create_document_job_sanitizes_invalid_phash_to_none(monkeypatch: pytest.MonkeyPatch):
    cur = FakeCursor(responses=[("job-uuid-456",)])
    _patch_neon_session(monkeypatch, cur)

    job_id = iq_mod.create_document_job(
        thread_id="thr_def",
        storage_bucket="verified-invoices-prod",
        storage_path="2026/12/thr_def_doc.pdf",
        original_filename="doc.pdf",
        mime_type="application/pdf",
        file_sha256="f" * 64,
        visual_phash_bits="bad_bits",
    )

    assert job_id == "job-uuid-456"
    assert cur.queries[0][1][6] is None


def test_create_document_job_rejects_empty_sha():
    with pytest.raises(ValueError, match="valid file_sha256"):
        iq_mod.create_document_job(
            thread_id="thr_empty",
            storage_bucket="bucket",
            storage_path="path",
            original_filename="file.png",
            mime_type="image/png",
            file_sha256="   ",
        )


def test_create_document_job_maps_unique_violation_to_value_error(monkeypatch: pytest.MonkeyPatch):
    db_err = DatabaseConnectionError(
        message="duplicate key",
        original_error=UniqueViolation("duplicate key value violates unique constraint"),
    )
    cur = FakeCursor(fail_exc=db_err)
    _patch_neon_session(monkeypatch, cur)

    with pytest.raises(ValueError, match="already being processed or has been verified"):
        iq_mod.create_document_job(
            thread_id="thr_dup",
            storage_bucket="bucket",
            storage_path="path",
            original_filename="dup.png",
            mime_type="image/png",
            file_sha256="1" * 64,
            visual_phash_bits="11" * 32,
        )
