from __future__ import annotations

from typing import Any
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient

from src.api import analytics_router as ar_mod


def _create_test_client() -> TestClient:
    app = FastAPI()
    app.include_router(ar_mod.router)
    return TestClient(app)


def _sample_export_records() -> list[dict[str, Any]]:
    return [
        {
            "ledger_id": "led-101",
            "job_id": "job-101",
            "thread_id": "thr_101",
            "document_type": "INVOICE",
            "invoice_number": "INV-101",
            "vendor_name": 'A & B "Traders"',
            "vendor_tax_id": "301234567",
            "invoice_date": "2026-12-12",
            "due_date": "2026-12-26",
            "currency": "NPR",
            "subtotal": 1000.0,
            "discount_amount": 0.0,
            "tax_amount": 130.0,
            "total_amount": 1130.0,
            "approved_by": "accountant@example.com",
            "original_filename": "inv_101.pdf",
            "ingest_source": "API_UPLOAD",
            "line_items": [
                {
                    "description": "Accounting Service",
                    "quantity": 1.0,
                    "unit_price": 1000.0,
                    "amount": 1000.0,
                }
            ],
            "verified_at": "2026-12-12T10:00:00+00:00",
            "exported_at": None,
            "export_batch_id": None,
        }
    ]


# --- /api/v1/analytics/overview tests ---


def test_analytics_overview_returns_200_with_valid_payload() -> None:
    sample_payload: dict[str, Any] = {
        "total_jobs": 12,
        "verified_count": 8,
        "pending_hitl_count": 2,
        "rejected_count": 1,
        "failed_count": 1,
        "processing_count": 0,
        "auto_verification_rate": 80.0,
        "channel_breakdown": [
            {"ingest_source": "TELEGRAM", "total": 7, "verified": 5, "pending": 1, "rejected": 1},
            {"ingest_source": "API_UPLOAD", "total": 5, "verified": 3, "pending": 1, "rejected": 0},
        ],
        "currency_totals": [
            {"currency": "NPR", "invoice_count": 5, "total_amount": 45200.50},
            {"currency": "USD", "invoice_count": 3, "total_amount": 1340.16},
        ],
        "recent_jobs": [
            {
                "job_id": "job-101",
                "thread_id": "thr_101",
                "original_filename": "invoice_101.pdf",
                "status": "VERIFIED",
                "ingest_source": "TELEGRAM",
                "created_at": "2026-12-06T12:00:00+00:00",
            }
        ],
    }

    with patch.object(ar_mod, "get_system_analytics_overview", return_value=sample_payload) as mock_fn:
        client = _create_test_client()
        resp = client.get("/api/v1/analytics/overview?recent_limit=15")

    assert resp.status_code == 200
    body = resp.json()
    assert body["total_jobs"] == 12
    assert body["auto_verification_rate"] == 80.0
    assert len(body["channel_breakdown"]) == 2
    assert body["currency_totals"][0]["currency"] == "NPR"
    mock_fn.assert_called_once_with(15)


def test_analytics_overview_validates_recent_limit_bounds() -> None:
    client = _create_test_client()

    resp_too_low = client.get("/api/v1/analytics/overview?recent_limit=0")
    assert resp_too_low.status_code == 422

    resp_too_high = client.get("/api/v1/analytics/overview?recent_limit=51")
    assert resp_too_high.status_code == 422


def test_analytics_overview_returns_503_when_db_query_fails() -> None:
    with patch.object(
        ar_mod,
        "get_system_analytics_overview",
        side_effect=RuntimeError("Neon connection lost"),
    ):
        client = _create_test_client()
        resp = client.get("/api/v1/analytics/overview")

    assert resp.status_code == 503
    assert resp.json()["detail"] == "Analytics service is temporarily unavailable."


def test_analytics_overview_returns_500_when_payload_fails_schema_validation() -> None:
    malformed_payload: dict[str, Any] = {
        "total_jobs": 1,
        "channel_breakdown": [
            {"ingest_source": "TELEGRAM", "total": -5, "verified": 0, "pending": 0, "rejected": 0}
        ],
    }

    with patch.object(ar_mod, "get_system_analytics_overview", return_value=malformed_payload):
        client = _create_test_client()
        resp = client.get("/api/v1/analytics/overview")

    assert resp.status_code == 500
    assert resp.json()["detail"] == "Analytics data formatting error."


# --- /api/v1/analytics/export tests ---


def test_analytics_export_csv_and_stamps_batch() -> None:
    with (
        patch.object(
            ar_mod,
            "fetch_verified_invoices_for_export",
            return_value=_sample_export_records(),
        ) as mock_fetch,
        patch.object(
            ar_mod,
            "mark_invoices_exported",
            return_value=1,
        ) as mock_stamp,
    ):
        client = _create_test_client()
        resp = client.get(
            "/api/v1/analytics/export?format=csv&currency=npr&only_unexported=true"
        )

    assert resp.status_code == 200
    assert resp.content.startswith(b"\xef\xbb\xbf")
    assert "attachment; filename=" in resp.headers.get("content-disposition", "")
    assert resp.headers.get("x-export-batch-id", "").startswith("EXP-")
    assert resp.headers.get("x-export-record-count") == "1"
    assert resp.headers.get("x-export-stamped-count") == "1"

    mock_fetch.assert_called_once_with(
        currency="NPR",
        date_from=None,
        date_to=None,
        only_unexported=True,
    )
    mock_stamp.assert_called_once()


def test_analytics_export_xlsx_and_tally_xml_without_stamping() -> None:
    with (
        patch.object(
            ar_mod,
            "fetch_verified_invoices_for_export",
            return_value=_sample_export_records(),
        ),
        patch.object(ar_mod, "mark_invoices_exported") as mock_stamp,
    ):
        client = _create_test_client()

        xlsx_resp = client.get("/api/v1/analytics/export?format=xlsx&mark_as_exported=false")
        assert xlsx_resp.status_code == 200
        assert "spreadsheetml.sheet" in xlsx_resp.headers.get("content-type", "")
        assert xlsx_resp.headers.get("x-export-stamped-count") == "0"

        xml_resp = client.get(
            "/api/v1/analytics/export?format=tally_xml&mark_as_exported=false&tax_ledger=Input+VAT+%40+13%25"
        )
        assert xml_resp.status_code == 200
        assert "xml" in xml_resp.headers.get("content-type", "")
        assert b"<ENVELOPE>" in xml_resp.content
        assert b"Input VAT @ 13%" in xml_resp.content

    mock_stamp.assert_not_called()


def test_analytics_export_returns_404_when_no_records() -> None:
    with patch.object(ar_mod, "fetch_verified_invoices_for_export", return_value=[]):
        client = _create_test_client()
        resp = client.get("/api/v1/analytics/export?format=csv")

    assert resp.status_code == 404
    assert "No verified invoices found" in resp.json()["detail"]


def test_analytics_export_returns_503_when_db_fails() -> None:
    with patch.object(
        ar_mod,
        "fetch_verified_invoices_for_export",
        side_effect=RuntimeError("DB timeout"),
    ):
        client = _create_test_client()
        resp = client.get("/api/v1/analytics/export?format=csv")

    assert resp.status_code == 503
    assert resp.json()["detail"] == "Ledger export database query is temporarily unavailable."


def test_analytics_export_rejects_invalid_date_range() -> None:
    client = _create_test_client()
    resp = client.get("/api/v1/analytics/export?date_from=2026-12-20&date_to=2026-12-01")
    assert resp.status_code == 422