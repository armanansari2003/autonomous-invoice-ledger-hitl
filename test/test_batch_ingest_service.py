from __future__ import annotations

import asyncio
from unittest.mock import patch

import pytest

from src.core.exceptions import DuplicateDocumentError, InvalidDocumentError
from src.services.batch_ingest_service import (
    MAX_BATCH_ITEMS,
    BatchFileItem,
    ingest_document_batch,
)


def test_empty_batch_raises_invalid_document_error() -> None:
    with pytest.raises(InvalidDocumentError):
        asyncio.run(ingest_document_batch([]))


def test_over_max_batch_raises_invalid_document_error() -> None:
    items = [
        BatchFileItem(filename=f"doc_{i}.pdf", file_bytes=b"%PDF-1.4")
        for i in range(MAX_BATCH_ITEMS + 1)
    ]
    with pytest.raises(InvalidDocumentError):
        asyncio.run(ingest_document_batch(items))


def test_mixed_batch_isolates_failures_and_preserves_order() -> None:
    seen_calls: list[dict] = []
    hook_calls: list[str] = []

    def fake_ingest(**kwargs):
        seen_calls.append(kwargs)
        fname = kwargs["original_filename"]
        if fname == "dup.pdf":
            raise DuplicateDocumentError(
                message="Duplicate SHA-256 detected",
                existing_record={"job_id": "job-existing", "file_sha256": "abc123"},
            )
        if fname == "bad.txt":
            raise InvalidDocumentError("Unsupported file format")
        if fname == "boom.pdf":
            raise RuntimeError("DB timeout")
        return {
            "job_id": f"job-{fname}",
            "thread_id": f"thread-{fname}",
            "file_sha256": f"sha-{fname}",
        }

    async def on_queued(res: dict) -> None:
        hook_calls.append(res["job_id"])

    items = [
        BatchFileItem(
            filename="inv1.pdf",
            file_bytes=b"pdf-1",
            mime_type="application/pdf",
            item_metadata={"attachment_index": 0},
        ),
        BatchFileItem(filename="dup.pdf", file_bytes=b"pdf-dup"),
        BatchFileItem(filename="bad.txt", file_bytes=b"bad"),
        BatchFileItem(filename="boom.pdf", file_bytes=b"pdf-boom"),
        BatchFileItem(filename="inv2.png", file_bytes=b"png-2"),
    ]

    with patch(
        "src.services.batch_ingest_service.ingest_inbound_document",
        side_effect=fake_ingest,
    ):
        report = asyncio.run(
            ingest_document_batch(
                items,
                ingest_source="EMAIL",
                shared_metadata={"sender_email": "vendor@example.com", "batch_id": "OVERRIDE_ME"},
                max_concurrency=2,
                on_item_queued=on_queued,
            )
        )

    assert report["batch_id"].startswith("BATCH-")
    assert report["batch_id"] != "OVERRIDE_ME"
    assert report["ingest_source"] == "EMAIL"
    assert report["total_received"] == 5
    assert report["queued_count"] == 2
    assert report["duplicate_count"] == 1
    assert report["invalid_count"] == 1
    assert report["failed_count"] == 1

    statuses = [r["status"] for r in report["results"]]
    assert statuses == [
        "QUEUED",
        "DUPLICATE_BLOCKED",
        "INVALID_FILE",
        "FAILED",
        "QUEUED",
    ]
    assert [r["index"] for r in report["results"]] == [0, 1, 2, 3, 4]
    assert hook_calls == ["job-inv1.pdf", "job-inv2.png"]

    first_meta = seen_calls[0]["source_metadata"]
    assert first_meta["sender_email"] == "vendor@example.com"
    assert first_meta["attachment_index"] == 0
    assert first_meta["batch_id"] == report["batch_id"]
    assert first_meta["batch_index"] == 0
    assert first_meta["batch_total"] == 5


def test_concurrency_is_bounded_by_semaphore() -> None:
    active = 0
    max_observed = 0

    def slow_ingest(**kwargs):
        nonlocal active, max_observed
        import time

        active += 1
        max_observed = max(max_observed, active)
        try:
            time.sleep(0.03)
            return {
                "job_id": f"job-{kwargs['original_filename']}",
                "thread_id": "t-1",
                "file_sha256": "sha-x",
            }
        finally:
            active -= 1

    items = [
        BatchFileItem(filename=f"f_{i}.pdf", file_bytes=b"x") for i in range(8)
    ]

    with patch(
        "src.services.batch_ingest_service.ingest_inbound_document",
        side_effect=slow_ingest,
    ):
        report = asyncio.run(ingest_document_batch(items, max_concurrency=3))

    assert report["queued_count"] == 8
    assert max_observed <= 3