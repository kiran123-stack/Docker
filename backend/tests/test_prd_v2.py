"""Comprehensive verification test suite against PRD v2.0 contract & error codes."""

from __future__ import annotations

import io
import json

import pymupdf
from docx import Document as DocxDocument
from fastapi.testclient import TestClient

import app.api.extract as extract_mod
from app.core.rate_limit import DailyRateLimiter
from app.main import app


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


def _make_docx(lines: list[str]) -> bytes:
    doc = DocxDocument()
    for ln in lines:
        doc.add_paragraph(ln)
    buf = io.BytesIO()
    doc.save(buf)
    return buf.getvalue()


def _schema_json(doc_type: str, columns: list[dict]) -> str:
    return json.dumps({"document_type": doc_type, "columns": columns})


def run_all() -> None:
    # Fresh limiter with high cap for functional tests
    extract_mod._limiter = DailyRateLimiter(per_ip_limit=50, global_ai_limit=100)

    with TestClient(app) as client:
        # 1. GET /v1/health
        r = client.get("/v1/health")
        assert r.status_code == 200, r.text
        h = r.json()
        assert h == {
            "status": "ok",
            "service": "doc-extractor-api",
            "max_file_size_mb": 10,
            "max_pages": 15,
        }, h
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
        assert r.status_code == 200, r.text
        assert r.json()["rows"][0]["invoice_number"] == "TXT-99"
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

        # 9. >15 pages -> 422 PAGE_LIMIT_EXCEEDED with total_pages, bad range -> 400, valid -> 200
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
            data={"schema": inv_schema, "page_range": "1-3"},
        )
        assert r.status_code == 200 and r.json()["meta"]["pages_processed"] == 3, r.text
        print("9. PAGE LIMIT & RANGE (422 -> 400 -> 200) OK")

        # 10. Per-IP daily cap -> 429 RATE_LIMIT_EXCEEDED
        extract_mod._limiter = DailyRateLimiter(per_ip_limit=1, global_ai_limit=100)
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
        print("10. RATE LIMIT (429) OK")

    print("ALL 10 PRD v2.0 BACKEND CHECKS PASSED.")


if __name__ == "__main__":
    run_all()
