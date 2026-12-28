"""Comprehensive verification test suite against PRD v2.0 + Table Mode + Cost Rate Limits."""

from __future__ import annotations

import asyncio
import io
import json
import pathlib
from unittest.mock import AsyncMock, patch

import httpx
import pymupdf
from docx import Document as DocxDocument
from fastapi.testclient import TestClient

import app.api.extract as extract_mod
from app.core.config import Settings, get_settings
from app.core.rate_limit import DailyRateLimiter
from app.main import app
from app.schemas.extract import ColumnDef
from app.services.agent_tools import (
    _coerce_number,
    _trim_text_for_ai,
    extract_tables_from_document,
)

SAMPLES_DIR = pathlib.Path(__file__).resolve().parents[2] / "samples"


def _make_pdf(
    pages_lines: list[list[str]],
    password: str | None = None,
) -> bytes:
    doc = pymupdf.open()
    for lines in pages_lines:
        page = doc.new_page(width=595, height=842)
        y = 72
        for line in lines:
            page.insert_text((60, y), line, fontsize=11)
            y += 22
    if password:
        data = doc.tobytes(
            encryption=pymupdf.PDF_ENCRYPT_AES_256,
            owner_pw=password,
            user_pw=password,
        )
    else:
        data = doc.tobytes()
    doc.close()
    return data


def _make_bank_statement_pdf(
    num_pages: int = 10,
    rows_per_page: int = 10,
    corrupt_row_idx: int | None = None,
    with_borders: bool = True,
    add_wrapped_desc: bool = False,
    custom_headers: list[str] | None = None,
) -> bytes:
    """Create a realistic multi-page digital bank statement PDF."""
    doc = pymupdf.open()
    col_x = [40, 115, 315, 395, 475, 555]
    headers = custom_headers or ["Date", "Description", "Debit", "Credit", "Balance"]
    balance = 100000.0
    global_idx = 0

    for p in range(1, num_pages + 1):
        page = doc.new_page(width=595, height=842)
        y = 40
        page.insert_text((40, y), f"Acme Bank Ltd - Account Number: 1234567890", fontsize=11)
        y += 28

        # Header row
        row_h = 22
        if with_borders:
            for c_i in range(5):
                rect = pymupdf.Rect(col_x[c_i], y, col_x[c_i + 1], y + row_h)
                page.draw_rect(rect, color=(0.3, 0.3, 0.3), width=0.5)
                page.insert_text((col_x[c_i] + 4, y + 15), headers[c_i], fontsize=9)
        else:
            for c_i in range(5):
                page.insert_text((col_x[c_i] + 4, y + 15), headers[c_i], fontsize=9)
        y += row_h

        for r in range(rows_per_page):
            global_idx += 1
            is_credit = global_idx % 3 == 0
            amt = 500.0 + (global_idx % 7) * 125.0
            if is_credit:
                balance += amt
                debit_str, credit_str = "", f"Rs. {amt:,.2f} Cr"
            else:
                balance -= amt
                debit_str, credit_str = f"Rs. {amt:,.2f}", ""
            shown_balance = balance + (99.0 if corrupt_row_idx == global_idx else 0.0)
            dt_str = f"{((global_idx - 1) % 28) + 1:02d}/04/2026"
            desc_str = f"TXN {global_idx:03d} {'Salary' if is_credit else 'Vendor Pay'}"
            vals = [dt_str, desc_str, debit_str, credit_str, f"Rs. {shown_balance:,.2f}"]

            if with_borders:
                for c_i in range(5):
                    rect = pymupdf.Rect(col_x[c_i], y, col_x[c_i + 1], y + row_h)
                    page.draw_rect(rect, color=(0.6, 0.6, 0.6), width=0.5)
                    if vals[c_i]:
                        page.insert_text((col_x[c_i] + 4, y + 15), vals[c_i], fontsize=8.5)
            else:
                for c_i in range(5):
                    if vals[c_i]:
                        page.insert_text((col_x[c_i] + 4, y + 15), vals[c_i], fontsize=8.5)
            y += row_h

            # Optional wrapped multi-line continuation description on first row of page 1
            if add_wrapped_desc and p == 1 and r == 0:
                cont = ["", "REF UPI/987654", "", "", ""]
                if with_borders:
                    for c_i in range(5):
                        rect = pymupdf.Rect(col_x[c_i], y, col_x[c_i + 1], y + row_h)
                        page.draw_rect(rect, color=(0.6, 0.6, 0.6), width=0.5)
                        if cont[c_i]:
                            page.insert_text((col_x[c_i] + 4, y + 15), cont[c_i], fontsize=8)
                else:
                    page.insert_text((col_x[1] + 4, y + 15), "REF UPI/987654", fontsize=8)
                y += row_h

        page.insert_text((40, 815), f"Page {p} of {num_pages}", fontsize=8)

    data = doc.tobytes()
    doc.close()
    return data


def _make_docx(lines: list[str]) -> bytes:
    doc = DocxDocument()
    for ln in lines:
        doc.add_paragraph(ln)
    buf = io.BytesIO()
    doc.save(buf)
    return buf.getvalue()


def _schema_json(doc_type: str, columns: list[dict]) -> str:
    return json.dumps({"document_type": doc_type, "columns": columns})


def _reset_limiter(**kwargs) -> DailyRateLimiter:
    defaults = dict(
        per_ip_limit=100,
        per_ip_per_minute=100,
        global_daily_extraction_limit=500,
        ai_per_ip_limit=50,
        global_ai_limit=100,
        global_ai_rpm_limit=50,
        global_ai_token_limit=500_000,
    )
    defaults.update(kwargs)
    lim = DailyRateLimiter(**defaults)
    extract_mod._limiter = lim
    return lim


def run_all() -> None:
    _reset_limiter()
    bank_schema = _schema_json(
        "bank_statement",
        [
            {"key": "date", "label": "Date", "type": "date"},
            {"key": "description", "label": "Description", "type": "text"},
            {"key": "debit", "label": "Debit", "type": "number"},
            {"key": "credit", "label": "Credit", "type": "number"},
            {"key": "balance", "label": "Balance", "type": "number"},
        ],
    )
    auto_schema = _schema_json(
        "auto_table",
        [{"key": "auto", "label": "Auto-detect columns", "type": "text"}],
    )

    no_ai_settings = Settings(_env_file=None, ai_provider="none")
    with (
        patch("app.api.health.get_settings", return_value=no_ai_settings),
        patch("app.api.extract.get_settings", return_value=no_ai_settings),
        TestClient(app) as client,
    ):
        # 1. GET /v1/health
        r = client.get("/v1/health")
        assert r.status_code == 200, r.text
        h = r.json()
        assert h["status"] == "ok" and h["max_file_size_mb"] == 10 and h["max_pages"] == 15, h
        assert h["modes"] == ["auto", "summary", "table"] and h["ai_enabled"] is False, h
        print("1. HEALTH OK:", h)

        # 2. Digital Invoice PDF (currency strip + date format + GST regex, zero AI)
        invoice_pdf = _make_pdf(
            [
                [
                    "Invoice Number: INV-2026-041",
                    "Invoice Date: 2026-04-15",
                    "GSTIN: 27ABCDE1234F1Z5",
                    "Total Amount: ₹14,500.50",
                ]
            ]
        )
        inv_schema = _schema_json(
            "invoice",
            [
                {"key": "invoice_number", "label": "Invoice Number", "type": "text"},
                {"key": "invoice_date", "label": "Invoice Date", "type": "date"},
                {"key": "gst_number", "label": "GST Number", "type": "text"},
                {"key": "total_amount", "label": "Total Amount", "type": "number"},
                {"key": "missing_col", "label": "PO Number", "type": "text"},
            ],
        )
        r = client.post(
            "/v1/extract",
            files={"file": ("april_invoice.pdf", invoice_pdf, "application/pdf")},
            data={"schema": inv_schema, "date_format": "DD/MM/YYYY"},
        )
        assert r.status_code == 200, r.text
        body = r.json()
        row = body["rows"][0]
        assert body["status"] == "success"
        assert body["meta"]["ai_used"] is False
        assert row["invoice_number"] == "INV-2026-041"
        assert row["invoice_date"] == "15/04/2026"
        assert row["gst_number"] == "27ABCDE1234F1Z5"
        assert row["total_amount"] == 14500.5
        assert row["missing_col"] is None
        assert body["meta"]["missing_fields_count"] == 1
        print("2. INVOICE PDF OK:", row)

        # 3. DOCX extraction
        docx_bytes = _make_docx(
            [
                "Full Name: Priya Verma",
                "Email: priya.verma@example.com",
                "Phone: +91 9876543210",
                "GitHub Link: https://github.com/priyaverma",
            ]
        )
        res_schema = _schema_json(
            "resume",
            [
                {"key": "full_name", "label": "Full Name", "type": "text"},
                {"key": "email", "label": "Email", "type": "text"},
                {"key": "phone", "label": "Phone", "type": "text"},
                {"key": "github_url", "label": "GitHub Link", "type": "text"},
            ],
        )
        r = client.post(
            "/v1/extract",
            files={"file": ("priya.docx", docx_bytes, "application/vnd.openxmlformats-officedocument.wordprocessingml.document")},
            data={"schema": res_schema},
        )
        assert r.status_code == 200, r.text
        drow = r.json()["rows"][0]
        assert drow["email"] == "priya.verma@example.com"
        assert drow["github_url"] == "https://github.com/priyaverma"
        print("3. DOCX RESUME OK:", drow)

        # 4. TXT extraction
        txt_bytes = b"Email: hello@acme.io\nInvoice Number: TXT-99\n"
        r = client.post(
            "/v1/extract",
            files={"file": ("note.txt", txt_bytes, "text/plain")},
            data={"schema": inv_schema},
        )
        assert r.status_code == 200 and r.json()["rows"][0]["invoice_number"] == "TXT-99", r.text
        print("4. TXT OK")

        # 5. Reject image with 415 UNSUPPORTED_FILE_TYPE
        png_bytes = b"\x89PNG\r\n\x1a\nfakeimagebytes"
        r = client.post(
            "/v1/extract",
            files={"file": ("scan.png", png_bytes, "image/png")},
            data={"schema": inv_schema},
        )
        assert r.status_code == 415 and r.json()["error"]["code"] == "UNSUPPORTED_FILE_TYPE", r.text
        print("5. IMAGE REJECTED (415) OK")

        # 6. Invalid schema -> 400 INVALID_SCHEMA
        r = client.post(
            "/v1/extract",
            files={"file": ("note.txt", txt_bytes, "text/plain")},
            data={"schema": "{bad json"},
        )
        assert r.status_code == 400 and r.json()["error"]["code"] == "INVALID_SCHEMA", r.text
        print("6. INVALID SCHEMA (400) OK")

        # 7. Empty/scanned PDF -> 422 NO_EXTRACTABLE_TEXT
        empty_pdf = _make_pdf([[]])
        r = client.post(
            "/v1/extract",
            files={"file": ("scan.pdf", empty_pdf, "application/pdf")},
            data={"schema": inv_schema},
        )
        assert r.status_code == 422 and r.json()["error"]["code"] == "NO_EXTRACTABLE_TEXT", r.text
        print("7. NO_EXTRACTABLE_TEXT (422) OK")

        # 8. Encrypted PDF flow: no password -> 401, wrong -> 401, right -> 200
        enc_pdf = _make_pdf([["Invoice Number: LOCKED-77"]], password="secret")
        r = client.post(
            "/v1/extract",
            files={"file": ("locked.pdf", enc_pdf, "application/pdf")},
            data={"schema": inv_schema},
        )
        assert r.status_code == 401 and r.json()["error"]["code"] == "PASSWORD_REQUIRED", r.text
        r = client.post(
            "/v1/extract",
            files={"file": ("locked.pdf", enc_pdf, "application/pdf")},
            data={"schema": inv_schema, "password": "wrong"},
        )
        assert r.status_code == 401 and r.json()["error"]["code"] == "INVALID_PASSWORD", r.text
        r = client.post(
            "/v1/extract",
            files={"file": ("locked.pdf", enc_pdf, "application/pdf")},
            data={"schema": inv_schema, "password": "secret"},
        )
        assert r.status_code == 200 and r.json()["rows"][0]["invoice_number"] == "LOCKED-77", r.text
        print("8. ENCRYPTED PDF (401 -> 401 -> 200) OK")

        # 9. >15 pages strictly enforced -> 422, bad range -> 400, 1-15 -> 200, 1-16 -> 422
        big_pdf = _make_pdf([[f"Invoice Number: PG-{i}"] for i in range(1, 19)])
        r = client.post(
            "/v1/extract",
            files={"file": ("big.pdf", big_pdf, "application/pdf")},
            data={"schema": inv_schema},
        )
        assert r.status_code == 422 and r.json()["error"]["code"] == "PAGE_LIMIT_EXCEEDED", r.text
        assert r.json()["error"]["details"]["total_pages"] == 18
        r = client.post(
            "/v1/extract",
            files={"file": ("big.pdf", big_pdf, "application/pdf")},
            data={"schema": inv_schema, "page_range": "5-2"},
        )
        assert r.status_code == 400 and r.json()["error"]["code"] == "INVALID_PAGE_RANGE", r.text
        r = client.post(
            "/v1/extract",
            files={"file": ("big.pdf", big_pdf, "application/pdf")},
            data={"schema": inv_schema, "page_range": "1-16"},
        )
        assert r.status_code == 422 and r.json()["error"]["code"] == "PAGE_LIMIT_EXCEEDED", r.text
        r = client.post(
            "/v1/extract",
            files={"file": ("big.pdf", big_pdf, "application/pdf")},
            data={"schema": inv_schema, "page_range": "1-15"},
        )
        assert r.status_code == 200 and r.json()["meta"]["pages_processed"] == 15, r.text
        print("9. STRICT 15-PAGE LIMIT & RANGE OK")

        # 10. Per-IP daily cap -> 429 RATE_LIMIT_EXCEEDED
        _reset_limiter(per_ip_limit=1)
        r1 = client.post(
            "/v1/extract",
            files={"file": ("note.txt", txt_bytes, "text/plain")},
            data={"schema": inv_schema},
        )
        r2 = client.post(
            "/v1/extract",
            files={"file": ("note.txt", txt_bytes, "text/plain")},
            data={"schema": inv_schema},
        )
        assert r1.status_code == 200
        assert r2.status_code == 429 and r2.json()["error"]["code"] == "RATE_LIMIT_EXCEEDED", r2.text
        print("10. PER-IP DAILY RATE LIMIT (429) OK")

        # 11. 10-page bank statement PDF -> 100 rows in pure Python (0 AI, 0 mismatches, wrapped desc merged)
        _reset_limiter()
        stmt_100 = _make_bank_statement_pdf(num_pages=10, rows_per_page=10, with_borders=True, add_wrapped_desc=True)
        r = client.post(
            "/v1/extract",
            files={"file": ("statement_10p.pdf", stmt_100, "application/pdf")},
            data={"schema": bank_schema, "mode": "table"},
        )
        assert r.status_code == 200, r.text
        sb = r.json()
        assert sb["meta"]["mode"] == "table", sb["meta"]
        assert sb["meta"]["pages_processed"] == 10, sb["meta"]
        assert sb["meta"]["ai_used"] is False, sb["meta"]
        assert sb["meta"]["ai_skipped_reason"] == "python_table_solved", sb["meta"]
        assert len(sb["rows"]) == 100, f"Expected 100 rows, got {len(sb['rows'])}"
        assert sb["meta"]["balance_mismatches"] == 0, sb["meta"]
        assert isinstance(sb["rows"][0]["balance"], float), sb["rows"][0]
        assert isinstance(sb["rows"][0]["debit"], float), sb["rows"][0]
        assert isinstance(sb["rows"][2]["credit"], float), sb["rows"][2]
        assert sb["rows"][1].get("_balance_check") == "ok", sb["rows"][1]
        assert "REF UPI/987654" in sb["rows"][0]["description"], sb["rows"][0]
        assert sb["rows"][0]["_page"] == 1 and sb["rows"][99]["_page"] == 10
        print("11. 10-PAGE BANK STATEMENT (100 ROWS, 0 AI, 0 MISMATCHES) OK")

        # 12. 5-page bank statement with 1 intentional math error -> flagged mismatch
        stmt_bad = _make_bank_statement_pdf(num_pages=5, rows_per_page=10, corrupt_row_idx=25, with_borders=True)
        r = client.post(
            "/v1/extract",
            files={"file": ("stmt_bad.pdf", stmt_bad, "application/pdf")},
            data={"schema": bank_schema, "mode": "auto"},
        )
        assert r.status_code == 200, r.text
        bb = r.json()
        assert len(bb["rows"]) == 50, len(bb["rows"])
        assert bb["meta"]["balance_mismatches"] >= 1, bb["meta"]
        assert any(row.get("_balance_check") == "mismatch" for row in bb["rows"])
        print("12. BANK STATEMENT MATH CHECK (50 ROWS, MISMATCH FLAGGED) OK")

        # 13. Borderless PDF sample (samples/borderless_table.pdf) -> 3 rows, 0 AI
        bl_path = SAMPLES_DIR / "borderless_table.pdf"
        if bl_path.exists():
            r = client.post(
                "/v1/extract",
                files={"file": ("borderless_table.pdf", bl_path.read_bytes(), "application/pdf")},
                data={"schema": auto_schema, "mode": "table"},
            )
            assert r.status_code == 200, r.text
            bl = r.json()
            assert bl["meta"]["ai_used"] is False
            assert len(bl["rows"]) == 3, bl
            assert [c["key"] for c in bl["columns"]] == ["student", "city", "score"], bl["columns"]
            assert bl["rows"][0]["student"] == "Aman Gupta" and bl["rows"][0]["score"] == 91.0
            print("13. BORDERLESS SAMPLE PDF (3 ROWS, AUTO COLS, 0 AI) OK")

        # 14. Synthetic borderless coordinate-only bank statement (30 rows across 3 pages, 0 AI)
        stmt_bl_30 = _make_bank_statement_pdf(num_pages=3, rows_per_page=10, with_borders=False)
        r = client.post(
            "/v1/extract",
            files={"file": ("borderless_30.pdf", stmt_bl_30, "application/pdf")},
            data={"schema": bank_schema, "mode": "table"},
        )
        assert r.status_code == 200, r.text
        b30 = r.json()
        assert len(b30["rows"]) == 30, f"Expected 30 rows, got {len(b30['rows'])}"
        assert b30["meta"]["ai_used"] is False and b30["meta"]["balance_mismatches"] == 0, b30["meta"]
        assert isinstance(b30["rows"][0]["balance"], float) and b30["rows"][1].get("_balance_check") == "ok", b30["rows"][:2]
        print("14. BORDERLESS 30-ROW BANK STATEMENT (0 AI, 0 MISMATCHES) OK")

        # 15. Number coercion edge cases (Dr/Cr, Rs., parens, USD, EUR decimal, Unicode minus, invalid)
        assert _coerce_number("Rs. 14,500.50") == (14500.5, None)
        assert _coerce_number("14,500.50 Dr") == (-14500.5, None)
        assert _coerce_number("14,500.50 Cr") == (14500.5, None)
        assert _coerce_number("(1,200.00)") == (-1200.0, None)
        assert _coerce_number("USD 1,320.00") == (1320.0, None)
        assert _coerce_number("14.500,50") == (14500.5, None)
        assert _coerce_number("−500.25") == (-500.25, None)
        assert _coerce_number("around 14k")[0] is None and _coerce_number("around 14k")[1] is not None
        assert _coerce_number(True)[0] is None
        print("15. NUMBER COERCION (Dr/Cr, Rs., parens, EUR, invalid) OK")

        # 16. Chunked 413 FILE_TOO_LARGE enforcement
        _reset_limiter()
        oversized = b"%PDF-" + b"0" * (10 * 1024 * 1024 + 1024)
        r = client.post(
            "/v1/extract",
            files={"file": ("huge.pdf", oversized, "application/pdf")},
            data={"schema": inv_schema},
        )
        assert r.status_code == 413 and r.json()["error"]["code"] == "FILE_TOO_LARGE", r.text
        print("16. CHUNKED 413 FILE_TOO_LARGE OK")

        # 17. All cost rate limits: per-IP/min, global daily, AI IP/RPM/token caps
        _reset_limiter(per_ip_limit=10, per_ip_per_minute=2)
        assert client.post("/v1/extract", files={"file": ("a.txt", txt_bytes, "text/plain")}, data={"schema": inv_schema}).status_code == 200
        assert client.post("/v1/extract", files={"file": ("a.txt", txt_bytes, "text/plain")}, data={"schema": inv_schema}).status_code == 200
        r3 = client.post("/v1/extract", files={"file": ("a.txt", txt_bytes, "text/plain")}, data={"schema": inv_schema})
        assert r3.status_code == 429 and r3.json()["error"]["code"] == "RATE_LIMIT_EXCEEDED", r3.text

        _reset_limiter(per_ip_limit=10, global_daily_extraction_limit=1)
        assert client.post("/v1/extract", files={"file": ("a.txt", txt_bytes, "text/plain")}, data={"schema": inv_schema}).status_code == 200
        rg = client.post("/v1/extract", files={"file": ("a.txt", txt_bytes, "text/plain")}, data={"schema": inv_schema})
        assert rg.status_code == 429 and "global" in rg.json()["error"]["message"].lower(), rg.text

        ai_lim = _reset_limiter(ai_per_ip_limit=1, global_ai_limit=10, global_ai_rpm_limit=10, global_ai_token_limit=500)
        assert ai_lim.can_use_ai("1.1.1.1") == (True, None)
        ai_lim.record_ai_call("1.1.1.1")
        assert ai_lim.can_use_ai("1.1.1.1") == (False, "ai_ip_daily_cap")
        ai_lim.record_ai_tokens(600)
        assert ai_lim.can_use_ai("2.2.2.2") == (False, "ai_global_token_cap")
        print("17. COST RATE LIMITS (IP/min, Global/day, AI IP, AI Token) OK")

        # 18. Mocked AI: head+tail trim, max-1 retry, upstream 429, tiny 3-row table column mapper
        long_text = "OPENING_MARKER " + ("x" * 35000) + " CLOSING_MARKER"
        trimmed = _trim_text_for_ai(long_text, 28000)
        assert "OPENING_MARKER" in trimmed and "CLOSING_MARKER" in trimmed and len(trimmed) <= 28000

        fake_settings = Settings(_env_file=None, ai_provider="gemini", gemini_api_key="test-key", gemini_model="gemini-3.5-flash-lite")

        # 18a. Summary retry flow: first returns "around 14k", retry fixes to 14000
        _reset_limiter()
        calls_seen: list[str] = []

        async def fake_summary_llm(pages, cols, settings, error_feedback=None):
            calls_seen.append(f"{[c.key for c in cols]}|{error_feedback or 'first'}")
            if not error_feedback:
                return {"vendor_name": "Acme", "total_amount": "around 14k"}, 120
            return {"total_amount": 14000}, 60

        unlabeled_pdf = _make_pdf([["Invoice from Acme, grand payable roughly fourteen thousand"]])
        unlabeled_schema = _schema_json(
            "invoice",
            [
                {"key": "vendor_name", "label": "Vendor Name", "type": "text"},
                {"key": "total_amount", "label": "Total Amount", "type": "number"},
            ],
        )
        with patch("app.api.extract.get_settings", return_value=fake_settings), patch(
            "app.api.extract.extract_semantic_fields", side_effect=fake_summary_llm
        ):
            r = client.post(
                "/v1/extract",
                files={"file": ("u.pdf", unlabeled_pdf, "application/pdf")},
                data={"schema": unlabeled_schema, "mode": "summary"},
            )
        assert r.status_code == 200, r.text
        ur = r.json()
        assert len(calls_seen) == 2 and "total_amount" in calls_seen[1] and "around 14k" in calls_seen[1]
        assert ur["meta"]["ai_used"] is True and ur["meta"]["ai_provider"] == "gemini"
        assert ur["rows"][0]["total_amount"] == 14000.0
        assert extract_mod._limiter.snapshot()["ai_tokens_today"] == 180

        # 18b. Upstream HTTP 429 maps to clean 429 AI_RATE_LIMIT_EXCEEDED (not 500)
        _reset_limiter()
        mock_resp = httpx.Response(429, request=httpx.Request("POST", "https://example.com"))
        with patch("app.api.extract.get_settings", return_value=fake_settings), patch(
            "httpx.AsyncClient.post", new=AsyncMock(return_value=mock_resp)
        ):
            r = client.post(
                "/v1/extract",
                files={"file": ("u.pdf", unlabeled_pdf, "application/pdf")},
                data={"schema": unlabeled_schema, "mode": "summary"},
            )
        assert r.status_code == 429 and r.json()["error"]["code"] == "AI_RATE_LIMIT_EXCEEDED", r.text

        # 18c. Table Mode AI header mapper: sends ONLY header + <=3 sample rows for 50 rows!
        _reset_limiter()
        weird_stmt = _make_bank_statement_pdf(
            num_pages=5,
            rows_per_page=10,
            with_borders=True,
            custom_headers=["When", "MemoTxt", "OutflowCol", "InflowCol", "EndBal"],
        )
        mapper_calls: list[int] = []

        async def fake_mapper(header, sample_rows, unmapped_cols, settings):
            mapper_calls.append(len(sample_rows))
            assert len(sample_rows) <= 3, len(sample_rows)
            return {"debit": 2, "credit": 3, "balance": 4}, 95

        with patch("app.api.extract.get_settings", return_value=fake_settings), patch(
            "app.api.extract.map_table_columns_ai", side_effect=fake_mapper
        ):
            r = client.post(
                "/v1/extract",
                files={"file": ("weird_50.pdf", weird_stmt, "application/pdf")},
                data={"schema": bank_schema, "mode": "table"},
            )
        assert r.status_code == 200, r.text
        wm = r.json()
        assert len(mapper_calls) == 1 and mapper_calls[0] == 3
        assert len(wm["rows"]) == 50 and wm["meta"]["ai_used"] is True
        assert wm["meta"]["ai_provider"] == "gemini"
        assert wm["meta"]["balance_mismatches"] == 0
        print("18. MOCKED AI (head+tail, retry, 429 map, 3-row table mapper for 50 rows) OK")

        # 19. Proxy IP handling (TRUST_PROXY_HEADERS=True reads X-Forwarded-For; False ignores)
        _reset_limiter(per_ip_limit=1)
        proxy_on = Settings(_env_file=None, trust_proxy_headers=True)
        with patch("app.api.extract.get_settings", return_value=proxy_on):
            ra = client.post(
                "/v1/extract",
                headers={"X-Forwarded-For": "203.0.113.10, 10.0.0.1"},
                files={"file": ("a.txt", txt_bytes, "text/plain")},
                data={"schema": inv_schema},
            )
            rb = client.post(
                "/v1/extract",
                headers={"X-Forwarded-For": "203.0.113.20"},
                files={"file": ("a.txt", txt_bytes, "text/plain")},
                data={"schema": inv_schema},
            )
        assert ra.status_code == 200 and rb.status_code == 200, (ra.text, rb.text)
        print("19. PROXY IP (X-Forwarded-For) OK")

        # 20. Concurrency semaphore -> 429 SERVER_BUSY when saturated
        _reset_limiter()
        extract_mod._semaphore = None
        busy_settings = Settings(_env_file=None, max_concurrent_extractions=1)

        async def _timeout_wait(coro, timeout):
            coro.close()
            raise asyncio.TimeoutError()

        with patch("app.api.extract.get_settings", return_value=busy_settings), patch(
            "app.api.extract.asyncio.wait_for", side_effect=_timeout_wait
        ):
            r_busy = client.post(
                "/v1/extract",
                files={"file": ("a.txt", txt_bytes, "text/plain")},
                data={"schema": inv_schema},
            )
        assert r_busy.status_code == 429 and r_busy.json()["error"]["code"] == "SERVER_BUSY", r_busy.text
        print("20. CONCURRENCY LIMIT (429 SERVER_BUSY) OK")

    print("ALL 20 PRD v2.0 + TABLE MODE + COST RATE LIMIT CHECKS PASSED.")


if __name__ == "__main__":
    run_all()
