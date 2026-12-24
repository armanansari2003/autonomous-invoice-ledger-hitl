from __future__ import annotations

import csv
import io
import uuid
from datetime import date, datetime, timezone
from typing import Any, Literal
from xml.sax.saxutils import escape as _sax_escape

from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

from src.config.export_config import get_ledger_export_settings

ExportFormat = Literal["csv", "xlsx", "tally_xml"]

_FORMULA_PREFIXES = ("=", "+", "-", "@", "\t", "\r")
_XML_ENTITIES = {'"': "&quot;", "'": "&apos;"}


def generate_export_batch_id() -> str:
    """Generates a unique, traceable export batch identifier (e.g., EXP-20261212-A1B2C3)."""
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d")
    suffix = uuid.uuid4().hex[:6].upper()
    return f"EXP-{stamp}-{suffix}"


def _xml_escape(value: Any) -> str:
    """Strictly escapes XML special characters (&, <, >, ", ') for Tally Prime XML."""
    if value is None:
        return ""
    return _sax_escape(str(value), _XML_ENTITIES)


def _safe_float(value: Any, default: float = 0.0) -> float:
    if value is None or isinstance(value, bool):
        return default
    try:
        parsed = float(value)
        return round(parsed, 2) if parsed == parsed else default
    except (TypeError, ValueError):
        return default


def _sanitize_spreadsheet_cell(value: Any) -> Any:
    """Prevents CSV/Excel formula injection (=, +, -, @) while preserving numeric types."""
    if value is None or isinstance(value, (int, float)):
        return value
    text = str(value)
    leading_trimmed = text.lstrip(" ")
    if leading_trimmed and leading_trimmed[0] in _FORMULA_PREFIXES:
        return f"'{text}"
    return text


def _format_tally_date(iso_date: str | None) -> str:
    """Converts YYYY-MM-DD (or ISO timestamp) into Tally YYYYMMDD format."""
    if iso_date:
        raw = str(iso_date).strip()
        try:
            parsed_dt = datetime.fromisoformat(raw.replace("Z", "+00:00"))
            return parsed_dt.strftime("%Y%m%d")
        except ValueError:
            pass
        digits = "".join(ch for ch in raw[:10] if ch.isdigit())
        if len(digits) == 8:
            return digits
    return datetime.now(timezone.utc).strftime("%Y%m%d")


def build_csv_export(
    records: list[dict[str, Any]],
    export_batch_id: str,
) -> tuple[bytes, str, str]:
    """Builds UTF-8 BOM CSV bytes with formula-injection protection."""
    output = io.StringIO()
    writer = csv.writer(output, quoting=csv.QUOTE_MINIMAL)

    headers = [
        "Export Batch ID",
        "Ledger ID",
        "Document Type",
        "Invoice Number",
        "Vendor Name",
        "Vendor Tax/PAN ID",
        "Invoice Date",
        "Due Date",
        "Currency",
        "Subtotal",
        "Discount",
        "Tax / VAT",
        "Grand Total",
        "Ingest Source",
        "Approved By",
        "Verified At",
        "Previous Export Batch",
        "Original Filename",
    ]
    writer.writerow(headers)

    for rec in records:
        prev_batch = rec.get("export_batch_id") or "NEW"
        row = [
            export_batch_id,
            rec.get("ledger_id", ""),
            rec.get("document_type", "INVOICE"),
            rec.get("invoice_number", ""),
            rec.get("vendor_name", ""),
            rec.get("vendor_tax_id") or "",
            rec.get("invoice_date") or "",
            rec.get("due_date") or "",
            rec.get("currency", ""),
            f"{_safe_float(rec.get('subtotal')):.2f}",
            f"{_safe_float(rec.get('discount_amount')):.2f}",
            f"{_safe_float(rec.get('tax_amount')):.2f}",
            f"{_safe_float(rec.get('total_amount')):.2f}",
            rec.get("ingest_source", ""),
            rec.get("approved_by", ""),
            rec.get("verified_at") or "",
            prev_batch,
            rec.get("original_filename", ""),
        ]
        writer.writerow([_sanitize_spreadsheet_cell(cell) for cell in row])

    payload = output.getvalue().encode("utf-8-sig")
    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    filename = f"verified_ledger_{today}_{export_batch_id}.csv"
    return payload, "text/csv; charset=utf-8", filename


def build_xlsx_export(
    records: list[dict[str, Any]],
    export_batch_id: str,
) -> tuple[bytes, str, str]:
    """Builds a 2-sheet styled Excel workbook (Verified_Ledger + Line_Items_Detail)."""
    wb = Workbook()

    # Sheet 1: Verified Ledger Summary
    ws_ledger = wb.active
    ws_ledger.title = "Verified_Ledger"

    header_fill = PatternFill(start_color="1E293B", end_color="1E293B", fill_type="solid")
    header_font = Font(color="FFFFFF", bold=True, size=10)
    money_format = "#,##0.00"

    ledger_headers = [
        "Export Batch ID",
        "Ledger ID",
        "Type",
        "Invoice Number",
        "Vendor Name",
        "Vendor Tax/PAN ID",
        "Invoice Date",
        "Due Date",
        "Currency",
        "Subtotal",
        "Discount",
        "Tax / VAT",
        "Grand Total",
        "Source",
        "Approved By",
        "Verified At",
        "Previous Export Batch",
        "Original Filename",
    ]
    ws_ledger.append(ledger_headers)
    for col_idx in range(1, len(ledger_headers) + 1):
        cell = ws_ledger.cell(row=1, column=col_idx)
        cell.fill = header_fill
        cell.font = header_font
        cell.alignment = Alignment(horizontal="center", vertical="center")

    for rec in records:
        prev_batch = rec.get("export_batch_id") or "NEW"
        row_values = [
            _sanitize_spreadsheet_cell(export_batch_id),
            _sanitize_spreadsheet_cell(rec.get("ledger_id", "")),
            _sanitize_spreadsheet_cell(rec.get("document_type", "INVOICE")),
            _sanitize_spreadsheet_cell(rec.get("invoice_number", "")),
            _sanitize_spreadsheet_cell(rec.get("vendor_name", "")),
            _sanitize_spreadsheet_cell(rec.get("vendor_tax_id") or ""),
            _sanitize_spreadsheet_cell(rec.get("invoice_date") or ""),
            _sanitize_spreadsheet_cell(rec.get("due_date") or ""),
            _sanitize_spreadsheet_cell(rec.get("currency", "")),
            _safe_float(rec.get("subtotal")),
            _safe_float(rec.get("discount_amount")),
            _safe_float(rec.get("tax_amount")),
            _safe_float(rec.get("total_amount")),
            _sanitize_spreadsheet_cell(rec.get("ingest_source", "")),
            _sanitize_spreadsheet_cell(rec.get("approved_by", "")),
            _sanitize_spreadsheet_cell(rec.get("verified_at") or ""),
            _sanitize_spreadsheet_cell(prev_batch),
            _sanitize_spreadsheet_cell(rec.get("original_filename", "")),
        ]
        ws_ledger.append(row_values)
        current_row = ws_ledger.max_row
        for money_col in (10, 11, 12, 13):
            ws_ledger.cell(row=current_row, column=money_col).number_format = money_format

    # Sheet 2: Line Items Detail
    ws_items = wb.create_sheet(title="Line_Items_Detail")
    item_headers = [
        "Invoice Number",
        "Vendor Name",
        "Invoice Date",
        "Currency",
        "Item Description",
        "Quantity",
        "Unit Price",
        "Line Amount",
    ]
    ws_items.append(item_headers)
    for col_idx in range(1, len(item_headers) + 1):
        cell = ws_items.cell(row=1, column=col_idx)
        cell.fill = header_fill
        cell.font = header_font
        cell.alignment = Alignment(horizontal="center", vertical="center")

    for rec in records:
        inv_num = rec.get("invoice_number", "")
        vendor = rec.get("vendor_name", "")
        inv_date = rec.get("invoice_date") or ""
        curr = rec.get("currency", "")
        for item in rec.get("line_items") or []:
            if not isinstance(item, dict):
                continue
            ws_items.append(
                [
                    _sanitize_spreadsheet_cell(inv_num),
                    _sanitize_spreadsheet_cell(vendor),
                    _sanitize_spreadsheet_cell(inv_date),
                    _sanitize_spreadsheet_cell(curr),
                    _sanitize_spreadsheet_cell(item.get("description", "")),
                    _safe_float(item.get("quantity")),
                    _safe_float(item.get("unit_price")),
                    _safe_float(item.get("amount")),
                ]
            )
            r = ws_items.max_row
            ws_items.cell(row=r, column=6).number_format = "#,##0.00"
            ws_items.cell(row=r, column=7).number_format = money_format
            ws_items.cell(row=r, column=8).number_format = money_format

    # Auto-fit column widths across both sheets
    for ws in (ws_ledger, ws_items):
        ws.freeze_panes = "A2"
        for col in ws.columns:
            max_len = 0
            col_letter = get_column_letter(col[0].column)
            for cell in col:
                val_len = len(str(cell.value or ""))
                if val_len > max_len:
                    max_len = val_len
            ws.column_dimensions[col_letter].width = min(max(max_len + 4, 12), 42)

    buffer = io.BytesIO()
    wb.save(buffer)
    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    filename = f"verified_ledger_{today}_{export_batch_id}.xlsx"
    return (
        buffer.getvalue(),
        "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        filename,
    )


def build_tally_xml_export(
    records: list[dict[str, Any]],
    export_batch_id: str,
    *,
    purchase_ledger: str | None = None,
    tax_ledger: str | None = None,
    discount_ledger: str | None = None,
    company_name: str | None = None,
) -> tuple[bytes, str, str]:
    """
    Generates Tally Prime / Tally.ERP 9 compliant Purchase Voucher Import XML
    with double-entry Debit/Credit balancing and strict XML entity escaping.
    """
    cfg = get_ledger_export_settings()
    resolved_purchase = (purchase_ledger or cfg.tally_purchase_ledger).strip() or "Purchase Account"
    resolved_tax = (tax_ledger or cfg.tally_tax_ledger).strip() or "Input VAT @ 13%"
    resolved_discount = (discount_ledger or cfg.tally_discount_ledger).strip() or "Discount Received"
    resolved_company = (
        company_name if company_name is not None else cfg.tally_company_name
    ).strip()

    company_tag = (
        f"\n        <SVCURRENTCOMPANY>{_xml_escape(resolved_company)}</SVCURRENTCOMPANY>"
        if resolved_company
        else ""
    )

    escaped_purchase = _xml_escape(resolved_purchase)
    escaped_tax = _xml_escape(resolved_tax)
    escaped_discount = _xml_escape(resolved_discount)

    voucher_blocks: list[str] = []
    for rec in records:
        tally_date = _format_tally_date(rec.get("invoice_date"))
        raw_inv_num = str(rec.get("invoice_number") or "N/A").strip()
        raw_vendor = str(rec.get("vendor_name") or "Sundry Creditor").strip()
        raw_currency = str(rec.get("currency") or "NPR").strip().upper()
        raw_doc_type = str(rec.get("document_type") or "INVOICE").strip().upper()
        raw_approved_by = str(rec.get("approved_by") or "").strip()
        raw_tax_id = str(rec.get("vendor_tax_id") or "").strip()

        inv_num = _xml_escape(raw_inv_num)
        vendor = _xml_escape(raw_vendor)

        pan_suffix = f" | Tax/PAN: {raw_tax_id}" if raw_tax_id else ""
        narration = _xml_escape(
            f"Auto-Verified {raw_doc_type} #{raw_inv_num} ({raw_currency}) | "
            f"Batch: {export_batch_id} | Approved by: {raw_approved_by}{pan_suffix}"
        )

        subtotal = _safe_float(rec.get("subtotal"))
        tax_amt = _safe_float(rec.get("tax_amount"))
        discount_amt = _safe_float(rec.get("discount_amount"))
        total_amt = _safe_float(rec.get("total_amount"))

        # Ensure exact double-entry balance (Dr == Cr)
        debit_sum = round(subtotal + tax_amt, 2)
        credit_sum = round(total_amt + discount_amt, 2)
        rounding_diff = round(credit_sum - debit_sum, 2)
        adjusted_subtotal = round(subtotal + rounding_diff, 2)

        ledger_entries: list[str] = [
            # Party Credit Entry (Tally convention: Credit is positive, Debit is negative)
            f"""          <ALLLEDGERENTRIES.LIST>
            <LEDGERNAME>{vendor}</LEDGERNAME>
            <ISDEEMEDPOSITIVE>No</ISDEEMEDPOSITIVE>
            <ISPARTYLEDGER>Yes</ISPARTYLEDGER>
            <AMOUNT>{total_amt:.2f}</AMOUNT>
          </ALLLEDGERENTRIES.LIST>""",
            # Purchase Debit Entry
            f"""          <ALLLEDGERENTRIES.LIST>
            <LEDGERNAME>{escaped_purchase}</LEDGERNAME>
            <ISDEEMEDPOSITIVE>Yes</ISDEEMEDPOSITIVE>
            <ISPARTYLEDGER>No</ISPARTYLEDGER>
            <AMOUNT>{-adjusted_subtotal:.2f}</AMOUNT>
          </ALLLEDGERENTRIES.LIST>""",
        ]

        if tax_amt > 0:
            ledger_entries.append(
                f"""          <ALLLEDGERENTRIES.LIST>
            <LEDGERNAME>{escaped_tax}</LEDGERNAME>
            <ISDEEMEDPOSITIVE>Yes</ISDEEMEDPOSITIVE>
            <ISPARTYLEDGER>No</ISPARTYLEDGER>
            <AMOUNT>{-tax_amt:.2f}</AMOUNT>
          </ALLLEDGERENTRIES.LIST>"""
            )

        if discount_amt > 0:
            ledger_entries.append(
                f"""          <ALLLEDGERENTRIES.LIST>
            <LEDGERNAME>{escaped_discount}</LEDGERNAME>
            <ISDEEMEDPOSITIVE>No</ISDEEMEDPOSITIVE>
            <ISPARTYLEDGER>No</ISPARTYLEDGER>
            <AMOUNT>{discount_amt:.2f}</AMOUNT>
          </ALLLEDGERENTRIES.LIST>"""
            )

        voucher_blocks.append(
            f"""      <TALLYMESSAGE xmlns:UDF="TallyUDF">
        <VOUCHER VCHTYPE="Purchase" ACTION="Create" OBJVIEW="Accounting Voucher View">
          <DATE>{tally_date}</DATE>
          <EFFECTIVEDATE>{tally_date}</EFFECTIVEDATE>
          <VOUCHERTYPENAME>Purchase</VOUCHERTYPENAME>
          <VOUCHERNUMBER>{inv_num}</VOUCHERNUMBER>
          <REFERENCE>{inv_num}</REFERENCE>
          <PARTYLEDGERNAME>{vendor}</PARTYLEDGERNAME>
          <PARTYNAME>{vendor}</PARTYNAME>
          <PERSISTEDVIEW>Accounting Voucher View</PERSISTEDVIEW>
          <NARRATION>{narration}</NARRATION>
{chr(10).join(ledger_entries)}
        </VOUCHER>
      </TALLYMESSAGE>"""
        )

    xml_body = f"""<?xml version="1.0" encoding="UTF-8"?>
<ENVELOPE>
  <HEADER>
    <TALLYREQUEST>Import Data</TALLYREQUEST>
  </HEADER>
  <BODY>
    <IMPORTDATA>
      <REQUESTDESC>
        <REPORTNAME>Vouchers</REPORTNAME>
        <STATICVARIABLES>{company_tag}
        </STATICVARIABLES>
      </REQUESTDESC>
      <REQUESTDATA>
{chr(10).join(voucher_blocks)}
      </REQUESTDATA>
    </IMPORTDATA>
  </BODY>
</ENVELOPE>
"""
    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    filename = f"tally_purchase_vouchers_{today}_{export_batch_id}.xml"
    return xml_body.encode("utf-8"), "application/xml; charset=utf-8", filename


def generate_ledger_export(
    *,
    records: list[dict[str, Any]],
    export_format: ExportFormat,
    export_batch_id: str,
    purchase_ledger: str | None = None,
    tax_ledger: str | None = None,
    discount_ledger: str | None = None,
    company_name: str | None = None,
) -> tuple[bytes, str, str]:
    """Dispatches export generation to CSV, XLSX, or Tally Prime XML builder."""
    if export_format == "csv":
        return build_csv_export(records, export_batch_id)
    if export_format == "xlsx":
        return build_xlsx_export(records, export_batch_id)
    if export_format == "tally_xml":
        return build_tally_xml_export(
            records,
            export_batch_id,
            purchase_ledger=purchase_ledger,
            tax_ledger=tax_ledger,
            discount_ledger=discount_ledger,
            company_name=company_name,
        )
    raise ValueError(f"Unsupported export format: {export_format}")