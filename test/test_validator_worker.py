from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from src.multi_agents.schemas import ExtractedInvoice, LineItem
from src.multi_agents.state import build_initial_state
from src.multi_agents.validator_worker import validator_worker


def _make_state(job_id: str, thread_id: str, filename: str, sha: str) -> dict:
    return build_initial_state(
        job_id=job_id,
        thread_id=thread_id,
        storage_bucket="b",
        storage_path=f"2026/11/{filename}",
        original_filename=filename,
        mime_type="application/pdf",
        file_sha256=sha,
    )


def _clear_mcp_mock() -> MagicMock:
    mock_mgr = MagicMock()
    mock_mgr.execute_tool = AsyncMock(
        return_value={"status": "CLEAR", "is_duplicate": False, "existing_record": None}
    )
    return mock_mgr


@pytest.mark.asyncio
async def test_validator_nepali_vat_line_tax_clean_pass() -> None:
    st_pass = _make_state("j1", "t1", "a.pdf", "h1")
    inv_ok = ExtractedInvoice(
        invoice_number="VAT-101",
        vendor_name="Biratnagar Hardware",
        currency="NPR",
        subtotal=1130.0,
        tax_amount=0.0,
        total_amount=1130.0,
        line_items=[
            LineItem(
                description="Pipe",
                quantity=10,
                unit_price=100.0,
                line_total=1130.0,
                tax_rate=13.0,
            )
        ],
        extraction_confidence=0.96,
    )
    st_pass["extracted_invoice"] = inv_ok.model_dump(mode="json")

    with patch("src.multi_agents.validator_worker.get_mcp_manager", return_value=_clear_mcp_mock()):
        res_ok = await validator_worker(st_pass)

    rep_ok = res_ok["validation_report"]
    assert rep_ok["is_valid"] is True
    assert rep_ok["requires_hitl"] is False


@pytest.mark.asyncio
async def test_validator_zero_total_and_unknown_fields() -> None:
    st_zero = _make_state("j2", "t2", "b.pdf", "h2")
    inv_zero = ExtractedInvoice(
        invoice_number="UNKNOWN",
        vendor_name="UNKNOWN",
        currency="NPR",
        subtotal=0.0,
        total_amount=0.0,
        extraction_confidence=0.40,
    )
    st_zero["extracted_invoice"] = inv_zero.model_dump(mode="json")

    res_zero = await validator_worker(st_zero)
    codes = [i["code"] for i in res_zero["validation_report"]["issues"]]
    assert "ZERO_OR_NEGATIVE_TOTAL" in codes
    assert "UNREADABLE_VENDOR_NAME" in codes
    assert "UNREADABLE_INVOICE_NUMBER" in codes


@pytest.mark.asyncio
async def test_validator_mcp_retryable_error() -> None:
    st_retry = _make_state("j3", "t3", "c.pdf", "h3")
    inv_ok = ExtractedInvoice(
        invoice_number="VAT-102",
        vendor_name="Biratnagar Hardware",
        currency="NPR",
        subtotal=1130.0,
        tax_amount=0.0,
        total_amount=1130.0,
        line_items=[
            LineItem(
                description="Pipe",
                quantity=10,
                unit_price=100.0,
                line_total=1130.0,
                tax_rate=13.0,
            )
        ],
        extraction_confidence=0.96,
    )
    st_retry["extracted_invoice"] = inv_ok.model_dump(mode="json")

    mock_mgr_retry = MagicMock()
    mock_mgr_retry.execute_tool = AsyncMock(
        return_value={"status": "RETRYABLE_ERROR", "message": "Pool timeout"}
    )
    with patch("src.multi_agents.validator_worker.get_mcp_manager", return_value=mock_mgr_retry):
        res_retry = await validator_worker(st_retry)

    assert res_retry["last_error_node"] == "validator_worker"
    assert "Pool timeout" in res_retry["last_error"]


@pytest.mark.asyncio
async def test_validator_discount_and_tax_inclusive_sum_pass() -> None:
    st_disc = _make_state("j4", "t4", "d.pdf", "h4")
    inv_disc = ExtractedInvoice(
        invoice_number="VAT-204",
        vendor_name="Koshi Electronics",
        currency="NPR",
        subtotal=1000.0,
        discount_amount=100.0,
        tax_amount=117.0,
        total_amount=1017.0,
        line_items=[
            LineItem(
                description="Mixer",
                quantity=1,
                unit_price=1000.0,
                line_total=1017.0,
                tax_rate=13.0,
            )
        ],
        extraction_confidence=0.95,
    )
    st_disc["extracted_invoice"] = inv_disc.model_dump(mode="json")

    with patch("src.multi_agents.validator_worker.get_mcp_manager", return_value=_clear_mcp_mock()):
        res_disc = await validator_worker(st_disc)

    codes = [i["code"] for i in res_disc["validation_report"]["issues"]]
    assert "LINE_ITEMS_SUM_MISMATCH" not in codes
    assert "MATH_MISMATCH" not in codes


async def run() -> None:
    await test_validator_nepali_vat_line_tax_clean_pass()
    await test_validator_zero_total_and_unknown_fields()
    await test_validator_mcp_retryable_error()
    await test_validator_discount_and_tax_inclusive_sum_pass()
    print("VALIDATOR_WORKER_ALL_4_TESTS_OK")


if __name__ == "__main__":
    asyncio.run(run())
