import asyncio
from unittest.mock import patch
from src.multi_agents.schemas import ExtractedInvoice
from src.multi_agents.state import build_initial_state
from src.multi_agents.parser_worker import parser_worker


async def run():
    # 1. Missing storage_path error check
    st_err = build_initial_state(
        job_id="j1",
        thread_id="t1",
        storage_bucket="b1",
        storage_path="",
        original_filename="x.pdf",
        mime_type="application/pdf",
        file_sha256="h1",
    )
    out_err = await parser_worker(st_err)
    assert out_err["last_error_node"] == "parser_worker"
    assert out_err["parser_attempts"] == 1

    # 2. Retry self-correction + extraction check
    st_ok = build_initial_state(
        job_id="j2",
        thread_id="t2",
        storage_bucket="b1",
        storage_path="2026/11/inv.pdf",
        original_filename="inv.pdf",
        mime_type="application/pdf",
        file_sha256="h2",
    )
    st_ok["parser_attempts"] = 1
    st_ok["validation_report"] = {
        "summary": "Math mismatch",
        "math_discrepancy": 32.0,
        "expected_total": 118.0,
        "actual_total": 150.0,
        "issues": [{"code": "MATH_MISMATCH", "message": "Total mismatch"}],
    }
    st_ok["supervisor_decision"] = {"reason": "Retry extraction with math fix"}

    fake_inv = ExtractedInvoice(
        invoice_number="INV-102",
        vendor_name="Koshi Traders",
        currency="₹",
        subtotal=100.0,
        discount_amount=0.0,
        tax_amount=18.0,
        total_amount=118.0,
        extraction_confidence=0.95,
    )
    captured = {}

    class FakeLLM:
        async def ainvoke(self, msgs):
            # msgs[0] = SystemMessage, msgs[1] = HumanMessage
            human_content = msgs[1].content
            captured["prompt"] = human_content[0]["text"]
            return fake_inv

    with (
        patch("src.multi_agents.parser_worker.download_document_bytes", return_value=b"%PDF-1.4 fake"),
        patch("src.multi_agents.parser_worker.get_robust_llm_cluster", return_value=FakeLLM()),
    ):
        out_ok = await parser_worker(st_ok)
        assert "extracted_invoice" in out_ok, f"Unexpected error: {out_ok.get('last_error')}"
        assert out_ok["parser_attempts"] == 2
        assert out_ok["extracted_invoice"]["currency"] == "INR"
        assert "retry attempt #2" in captured["prompt"].lower()
        assert "MATH_MISMATCH" in captured["prompt"]
        print(
            "PARSER_WORKER_OK:",
            out_ok["parser_attempts"],
            out_ok["extracted_invoice"]["invoice_number"],
            out_ok["extracted_invoice"]["currency"],
        )


if __name__ == "__main__":
    asyncio.run(run())
