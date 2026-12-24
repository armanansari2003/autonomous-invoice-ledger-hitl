from __future__ import annotations

from email.message import EmailMessage

from src.channels.email_parser import parse_raw_email_message


def _build_raw_email(
    *,
    sender: str = "Billing <billing@vendor.com>",
    subject: str = "Invoice #1042",
    message_id: str | None = "<msg-1042@vendor.com>",
    parts: list[tuple[bytes, str, str | None, str | None, str | None]] | None = None,
) -> bytes:
    """
    Helper to construct RFC-822 raw bytes.
    Each part tuple: (payload_bytes, mime_maintype_subtype, filename, disposition, content_id)
    """
    msg = EmailMessage()
    msg["From"] = sender
    msg["Subject"] = subject
    if message_id:
        msg["Message-ID"] = message_id
    msg["Date"] = "Mon, 14 Dec 2026 10:00:00 +0545"

    if not parts:
        msg.set_content("Please find attached invoice.")
        return msg.as_bytes()

    maintype0, subtype0 = parts[0][1].split("/", 1)
    msg.set_content(parts[0][0], maintype=maintype0, subtype=subtype0)
    if parts[0][2]:
        msg.add_header("Content-Disposition", parts[0][3] or "attachment", filename=parts[0][2])
    elif parts[0][3]:
        msg.add_header("Content-Disposition", parts[0][3])
    if parts[0][4]:
        msg.add_header("Content-ID", parts[0][4])

    for payload, mime, fname, disp, cid in parts[1:]:
        m_type, s_type = mime.split("/", 1)
        kwargs: dict[str, object] = {"maintype": m_type, "subtype": s_type}
        if fname:
            kwargs["filename"] = fname
        if disp:
            kwargs["disposition"] = disp
        if cid:
            kwargs["cid"] = cid
        msg.add_attachment(payload, **kwargs)

    return msg.as_bytes()


def test_parses_pdf_and_skips_small_inline_signature_icon() -> None:
    pdf_bytes = b"%PDF-1.4\n1 0 obj\n<< /Type /Catalog >>\nendobj\n%%EOF\n"
    tiny_logo_bytes = b"\x89PNG\r\n\x1a\n" + (b"\x00" * 500)  # < 10 KB inline icon
    big_scan_bytes = b"\xff\xd8\xff\xe0" + (b"\x01" * 20_000)  # > 10 KB image

    raw = _build_raw_email(
        parts=[
            (b"Hello team, attached is our bill.", "text/plain", None, None, None),
            (pdf_bytes, "application/pdf", "invoice_1042.pdf", "attachment", None),
            (tiny_logo_bytes, "image/png", "fb_icon.png", "inline", "<fb@sig>"),
            (big_scan_bytes, "image/jpeg", "receipt_scan.jpg", "attachment", None),
        ]
    )

    envelope = parse_raw_email_message(raw, min_inline_image_bytes=10240)

    assert envelope.sender_email == "billing@vendor.com"
    assert envelope.sender_name == "Billing"
    assert envelope.subject == "Invoice #1042"
    assert envelope.message_id == "<msg-1042@vendor.com>"
    assert [item.filename for item in envelope.attachments] == [
        "invoice_1042.pdf",
        "receipt_scan.jpg",
    ]
    assert [item.item_metadata["attachment_index"] for item in envelope.attachments] == [0, 1]
    assert all(
        item.item_metadata["total_attachments_in_email"] == 2
        for item in envelope.attachments
    )
    assert len(envelope.skipped_attachments) == 1
    assert "fb_icon.png" in envelope.skipped_attachments[0]


def test_sanitizes_path_traversal_and_generates_fallback_message_id() -> None:
    pdf_bytes = b"%PDF-1.4\nsample content\n%%EOF\n"
    raw = _build_raw_email(
        message_id=None,
        parts=[
            (b"Body text", "text/plain", None, None, None),
            (pdf_bytes, "application/pdf", "../../etc/evil_bill.pdf", "attachment", None),
        ],
    )

    envelope = parse_raw_email_message(raw)

    assert envelope.message_id.startswith("<generated-")
    assert len(envelope.attachments) == 1
    assert envelope.attachments[0].filename == "evil_bill.pdf"


def test_skips_unsupported_files_and_keeps_small_pdf() -> None:
    tiny_pdf = b"%PDF-1.4\n%%EOF\n"  # < 10 KB, but PDF must never be dropped by image rule
    raw = _build_raw_email(
        parts=[
            (tiny_pdf, "application/pdf", "tiny_doc.pdf", "inline", None),
            (b"console.log('hi')", "text/javascript", "script.js", "attachment", None),
        ]
    )

    envelope = parse_raw_email_message(raw, min_inline_image_bytes=10240)

    assert [item.filename for item in envelope.attachments] == ["tiny_doc.pdf"]
    assert any("script.js" in entry for entry in envelope.skipped_attachments)