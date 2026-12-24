from __future__ import annotations

import csv
import io
import xml.etree.ElementTree as ET
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock

import pytest
from openpyxl import load_workbook

from src.services import ledger_export_service as svc


@pytest.fixture
def mock_export_settings(monkeypatch: pytest.MonkeyPatch) -> SimpleNamespace:
    settings = SimpleNamespace(
        tally_purchase_ledger="Local Purchase @ 13%",
        tally_tax_ledger="Input VAT @ 13%",
        tally_discount_ledger="Discount Received",
        tally_company_name="Himalayan Ledger Pvt. Ltd.",
    )
    monkeypatch.setattr(
        svc,
        "get_ledger_export_settings",
        MagicMock(return_value=settings),
    )
    return settings


@pytest.fixture
def sample_records() -> list[dict[str, Any]]:
    return [
        {
            "ledger_id": "led-001",
            "job_id": "job-001",
            "thread_id": "thr_001",
            "document_type": "INVOICE",
            "invoice_number": "INV-2026-001",
            "vendor_name": '=SUM(1,1) A & B "Traders" <Kathmandu>',
            "vendor_tax_id": "301234567",
            "invoice_date": "2026-12-12",
            "due_date": "2026-12-26",
            "currency": "NPR",
            "subtotal": 1000.00,
            "discount_amount": 0.00,
            "tax_amount": 130.00,
            "total_amount": 1130.00,
            "approved_by": "accountant@example.com",
            "original_filename": "vat_bill_001.pdf",
            "ingest_source": "API_UPLOAD",
            "line_items": [
                {
                    "description": "+CMD|'/C calc'!A0 Accounting Software",
                    "quantity": 2.0,
                    "unit_price": 500.00,
                    "amount": 1000.00,
                }
            ],
            "verified_at": "2026-12-12T10:30:00+00:00",
            "export_batch_id": None,
        }
    ]


def test_batch_id_format() -> None:
    batch_id = svc.generate_export_batch_id()
    parts = batch_id.split("-")
    assert len(parts) == 3
    assert parts[0] == "EXP"
    assert len(parts[1]) == 8 and parts[1].isdigit()
    assert len(parts[2]) == 6


def test_csv_export_utf8_bom_and_formula_injection_guard(
    sample_records: list[dict[str, Any]],
) -> None:
    payload, content_type, filename = svc.generate_ledger_export(
        records=sample_records,
        export_format="csv",
        export_batch_id="EXP-20261212-TEST01",
    )

    assert payload.startswith(b"\xef\xbb\xbf")
    assert content_type.startswith("text/csv")
    assert filename.endswith(".csv")

    decoded = payload.decode("utf-8-sig")
    rows = list(csv.reader(io.StringIO(decoded)))
    assert len(rows) == 2

    headers = rows[0]
    data_row = rows[1]
    vendor_idx = headers.index("Vendor Name")
    prev_batch_idx = headers.index("Previous Export Batch")

    # Formula prefix '=' must be prefixed with a single quote
    assert data_row[vendor_idx].startswith("'=SUM(1,1)")
    assert data_row[prev_batch_idx] == "NEW"


def test_xlsx_export_two_sheets_and_line_items(
    sample_records: list[dict[str, Any]],
) -> None:
    payload, content_type, filename = svc.generate_ledger_export(
        records=sample_records,
        export_format="xlsx",
        export_batch_id="EXP-20261212-TEST02",
    )

    assert "spreadsheetml.sheet" in content_type
    assert filename.endswith(".xlsx")

    wb = load_workbook(io.BytesIO(payload))
    assert wb.sheetnames == ["Verified_Ledger", "Line_Items_Detail"]

    ws_ledger = wb["Verified_Ledger"]
    assert ws_ledger["A2"].value == "EXP-20261212-TEST02"
    assert str(ws_ledger["E2"].value).startswith("'=SUM(1,1)")
    assert ws_ledger["M2"].value == 1130.00
    assert ws_ledger["M2"].number_format == "#,##0.00"

    ws_items = wb["Line_Items_Detail"]
    assert str(ws_items["E2"].value).startswith("'+CMD|")
    assert ws_items["H2"].value == 1000.00


def test_tally_xml_valid_structure_escaping_and_double_entry_balance(
    mock_export_settings: SimpleNamespace,
    sample_records: list[dict[str, Any]],
) -> None:
    payload, content_type, filename = svc.generate_ledger_export(
        records=sample_records,
        export_format="tally_xml",
        export_batch_id="EXP-20261212-TEST03",
    )

    assert "xml" in content_type
    assert filename.endswith(".xml")

    # Must parse cleanly as valid XML despite &, <, >, and quotes in vendor name
    root = ET.fromstring(payload)
    assert root.tag == "ENVELOPE"

    vouchers = root.findall(".//VOUCHER")
    assert len(vouchers) == 1
    voucher = vouchers[0]
    assert voucher.attrib.get("VCHTYPE") == "Purchase"
    assert voucher.findtext("DATE") == "20261212"
    assert voucher.findtext("VOUCHERNUMBER") == "INV-2026-001"
    assert voucher.findtext("PARTYLEDGERNAME") == '=SUM(1,1) A & B "Traders" <Kathmandu>'

    entries = voucher.findall("./ALLLEDGERENTRIES.LIST")
    assert len(entries) == 3  # Party (Cr), Purchase (Dr), Input VAT 13% (Dr)

    amounts = [float(e.findtext("AMOUNT") or "0") for e in entries]
    # Tally convention: sum of signed amounts across Dr (-ve) and Cr (+ve) is 0.00
    assert round(sum(amounts), 2) == 0.00
    assert 1130.00 in amounts
    assert -1000.00 in amounts
    assert -130.00 in amounts

    ledger_names = [e.findtext("LEDGERNAME") for e in entries]
    assert mock_export_settings.tally_purchase_ledger in ledger_names
    assert mock_export_settings.tally_tax_ledger in ledger_names


def test_unsupported_format_raises_value_error(
    sample_records: list[dict[str, Any]],
) -> None:
    with pytest.raises(ValueError, match="Unsupported export format"):
        svc.generate_ledger_export(
            records=sample_records,
            export_format="invalid_fmt",  # type: ignore[arg-type]
            export_batch_id="EXP-20261212-ERR",
        )