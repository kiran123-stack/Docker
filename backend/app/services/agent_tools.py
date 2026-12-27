from __future__ import annotations

import io
import json
import re
from collections import Counter
from dataclasses import dataclass
from datetime import date, datetime
from typing import Any

import httpx
import pymupdf
from docx import Document as DocxDocument

from app.core.config import Settings
from app.core.errors import AppError
from app.schemas.extract import ColumnDef
from app.services.file_gatekeeper import FileKind, parse_page_range

# --- Deterministic Regex Patterns (Tool 2 — $0 cost) ---
_EMAIL_RE = re.compile(r"[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}")
_PHONE_RE = re.compile(r"(?:\+?\d{1,3}[\s\-]?)?(?:\(?\d{3,5}\)?[\s\-]?)\d{3,5}[\s\-]?\d{3,5}")
_URL_RE = re.compile(r"https?://[^\s,;)\]>]+")
_GST_RE = re.compile(r"\b\d{2}[A-Z]{5}\d{4}[A-Z]{1}[1-9A-Z]{1}Z[0-9A-Z]{1}\b")
_PAN_RE = re.compile(r"\b[A-Z]{5}\d{4}[A-Z]\b")
_CURR_STRIP_RE = re.compile(r"[^\d.\-]")

_DATE_PATTERNS = [
    "%Y-%m-%d",
    "%d/%m/%Y",
    "%d-%m-%Y",
    "%m/%d/%Y",
    "%m-%d-%Y",
    "%d %b %Y",
    "%d %B %Y",
    "%b %d, %Y",
    "%B %d, %Y",
]


@dataclass
class PageText:
    page: int
    text: str


# =====================================================================
# Tool 1: inspect_document_structure() — Pure Python, RAM-only ($0)
# =====================================================================
def inspect_document_structure(
    data: bytes,
    file_kind: FileKind,
    password: str | None,
    page_range: str | None,
    max_pages: int,
) -> list[PageText]:
    pages: list[PageText] = []

    if file_kind == "pdf":
        try:
            doc = pymupdf.open(stream=data, filetype="pdf")
        except Exception:
            raise AppError(400, "CORRUPT_FILE", "The PDF file could not be read or is corrupted.")
        try:
            if doc.is_encrypted:
                if not password:
                    raise AppError(
                        401,
                        "PASSWORD_REQUIRED",
                        "This PDF is password-protected. Please enter the password to unlock it in memory.",
                    )
                if doc.authenticate(password) == 0:
                    raise AppError(
                        401,
                        "INVALID_PASSWORD",
                        "The password entered for this PDF is incorrect. Please try again.",
                    )

            total_pages = doc.page_count
            if total_pages == 0:
                raise AppError(400, "CORRUPT_FILE", "The PDF contains no pages.")

            if page_range:
                selected = parse_page_range(page_range, total_pages, max_pages)
            else:
                if total_pages > max_pages:
                    raise AppError(
                        422,
                        "PAGE_LIMIT_EXCEEDED",
                        f"This document has {total_pages} pages (max {max_pages} per run). Please select a page range.",
                        {"total_pages": total_pages, "max_pages": max_pages},
                    )
                selected = list(range(1, total_pages + 1))

            raw_pages: list[tuple[int, list[str]]] = []
            for p_num in selected:
                text = (doc[p_num - 1].get_text("text") or "").strip()
                lines = [re.sub(r"\s+", " ", ln).strip() for ln in text.splitlines() if ln.strip()]
                raw_pages.append((p_num, lines))

            # Drop duplicate header/footer lines repeated across pages 2+
            repeated_headers: set[str] = set()
            if len(raw_pages) >= 2:
                first_line_counts = Counter(lines[0] for _, lines in raw_pages if lines)
                repeated_headers = {ln for ln, cnt in first_line_counts.items() if cnt >= 2}

            for idx, (p_num, lines) in enumerate(raw_pages):
                cleaned_lines = [
                    ln for i, ln in enumerate(lines) if not (idx > 0 and i == 0 and ln in repeated_headers)
                ]
                pages.append(PageText(page=p_num, text="\n".join(cleaned_lines)))
        finally:
            doc.close()

    elif file_kind == "docx":
        try:
            doc = DocxDocument(io.BytesIO(data))
        except Exception:
            raise AppError(400, "CORRUPT_FILE", "The DOCX file could not be read or is corrupted.")
        chunks: list[str] = []
        for para in doc.paragraphs:
            t = para.text.strip()
            if t:
                chunks.append(re.sub(r"\s+", " ", t))
        for table in doc.tables:
            for row in table.rows:
                vals = [c.text.strip() for c in row.cells if c.text.strip()]
                if vals:
                    chunks.append(" | ".join(vals))
        pages.append(PageText(page=1, text="\n".join(chunks)))

    else:  # txt
        text = data.decode("utf-8-sig")
        lines = [re.sub(r"\s+", " ", ln).strip() for ln in text.splitlines() if ln.strip()]
        # Chunk large TXT into virtual ~60-line pages
        chunk_size = 60
        virtual_pages = [lines[i : i + chunk_size] for i in range(0, len(lines), chunk_size)] or [[]]
        total_pages = len(virtual_pages)
        if page_range:
            selected = parse_page_range(page_range, total_pages, max_pages)
        else:
            if total_pages > max_pages:
                raise AppError(
                    422,
                    "PAGE_LIMIT_EXCEEDED",
                    f"This document has {total_pages} pages (max {max_pages} per run). Please select a page range.",
                    {"total_pages": total_pages, "max_pages": max_pages},
                )
            selected = list(range(1, total_pages + 1))
        for p_num in selected:
            pages.append(PageText(page=p_num, text="\n".join(virtual_pages[p_num - 1])))

    combined = "".join(p.text for p in pages).strip()
    if not combined:
        raise AppError(
            422,
            "NO_EXTRACTABLE_TEXT",
            "No selectable text was found. Only digital text-based PDF, DOCX, and TXT files are supported.",
        )

    return pages


# =====================================================================
# Tool 2: extract_with_regex() — Pure Python ($0, skips AI when found)
# =====================================================================
def _match_label_kv(full_text: str, col: ColumnDef) -> tuple[str | None, int | None]:
    label_esc = re.escape(col.label.strip())
    key_esc = re.escape(col.key.replace("_", " ").strip())
    pat = re.compile(
        rf"(?:^|\n)\s*(?:{label_esc}|{key_esc})\s*(?:#|no\.?)?\s*[:\-]\s*([^\n]+)",
        re.IGNORECASE,
    )
    m = pat.search(full_text)
    if m:
        return m.group(1).strip(), None
    return None, None


def extract_with_regex(
    pages: list[PageText], columns: list[ColumnDef]
) -> tuple[dict[str, Any], list[ColumnDef]]:
    """Extract predictable fields locally without spending AI tokens.

    Returns (found_values_dict, remaining_missing_columns).
    """
    full_text = "\n\n".join(p.text for p in pages)
    found: dict[str, Any] = {}
    missing: list[ColumnDef] = []

    for col in columns:
        name_low = f"{col.key} {col.label}".lower()
        val: str | None = None

        if "email" in name_low:
            m = _EMAIL_RE.search(full_text)
            if m:
                val = m.group(0)
        elif "phone" in name_low or "mobile" in name_low or "contact" in name_low:
            for m in _PHONE_RE.finditer(full_text):
                digits = re.sub(r"\D", "", m.group(0))
                if len(digits) >= 10:
                    val = m.group(0).strip()
                    break
        elif "url" in name_low or "website" in name_low or "github" in name_low or "linkedin" in name_low:
            m = _URL_RE.search(full_text)
            if m:
                val = m.group(0)
        elif "gst" in name_low:
            m = _GST_RE.search(full_text)
            if m:
                val = m.group(0)
        elif "pan" in name_low:
            m = _PAN_RE.search(full_text)
            if m:
                val = m.group(0)
        else:
            # Try exact label: value match from document text
            kv_val, _ = _match_label_kv(full_text, col)
            if kv_val:
                val = kv_val

        if val is not None:
            found[col.key] = val
        else:
            missing.append(col)

    return found, missing


# =====================================================================
# Tool 3: extract_semantic_fields() — Lightweight AI (Gemini / Groq)
# =====================================================================
async def extract_semantic_fields(
    pages: list[PageText],
    missing_columns: list[ColumnDef],
    settings: Settings,
    error_feedback: str | None = None,
) -> tuple[dict[str, Any], int]:
    """Call Gemini Flash or Groq ONLY for columns Python regex could not find."""
    if not missing_columns:
        return {}, 0

    col_spec = [
        {"key": c.key, "label": c.label, "type": c.type, "hint": c.hint or ""}
        for c in missing_columns
    ]
    joined_text = "\n\n".join(f"--- PAGE {p.page} ---\n{p.text}" for p in pages)
    system_prompt = (
        "You are a precise document field extraction agent. "
        "Extract ONLY the requested columns from the provided document text. "
        "Return a single JSON object whose keys match every requested column 'key'. "
        "If a value is not clearly present in the text, return null. Never invent values. "
        "For type='number', return a plain number without currency symbols. "
        "For type='date', return YYYY-MM-DD when possible."
    )
    user_prompt = f"Columns to extract:\n{json.dumps(col_spec)}\n\nDocument text:\n{joined_text[:28000]}"
    if error_feedback:
        user_prompt += f"\n\nPrevious output failed validation: {error_feedback}. Fix those fields and return valid JSON."

    async with httpx.AsyncClient(timeout=15.0) as client:
        if settings.ai_provider == "gemini" and settings.gemini_api_key:
            url = (
                f"https://generativelanguage.googleapis.com/v1beta/models/"
                f"{settings.gemini_model}:generateContent"
            )
            payload = {
                "contents": [{"parts": [{"text": f"{system_prompt}\n\n{user_prompt}"}]}],
                "generationConfig": {
                    "responseMimeType": "application/json",
                    "temperature": 0.0,
                },
            }
            resp = await client.post(
                url,
                headers={"x-goog-api-key": settings.gemini_api_key},
                json=payload,
            )
            resp.raise_for_status()
            body = resp.json()
            text_out = body["candidates"][0]["content"]["parts"][0]["text"]
            tokens = int(body.get("usageMetadata", {}).get("totalTokenCount", 0))
            return json.loads(text_out), tokens

        if settings.ai_provider == "groq" and settings.groq_api_key:
            resp = await client.post(
                "https://api.groq.com/openai/v1/chat/completions",
                headers={"Authorization": f"Bearer {settings.groq_api_key}"},
                json={
                    "model": settings.groq_model,
                    "temperature": 0.0,
                    "response_format": {"type": "json_object"},
                    "messages": [
                        {"role": "system", "content": system_prompt},
                        {"role": "user", "content": user_prompt},
                    ],
                },
            )
            resp.raise_for_status()
            body = resp.json()
            text_out = body["choices"][0]["message"]["content"]
            tokens = int(body.get("usage", {}).get("total_tokens", 0))
            return json.loads(text_out), tokens

    return {}, 0


# =====================================================================
# Tool 4: validate_and_reconcile() — Strict typing, coercion & hygiene
# =====================================================================
def _coerce_number(val: Any) -> tuple[float | None, str | None]:
    if val is None or val == "":
        return None, None
    if isinstance(val, (int, float)):
        return float(val), None
    raw = str(val).strip()
    cleaned = _CURR_STRIP_RE.sub("", raw.replace(",", ""))
    if not cleaned:
        return None, f"Could not parse number from '{raw}'"
    try:
        return float(cleaned), None
    except ValueError:
        return None, f"Could not parse number from '{raw}'"


def _coerce_date(val: Any, date_format: str) -> tuple[str | None, str | None]:
    if val is None or val == "":
        return None, None
    raw = str(val).strip()
    parsed: date | None = None
    for fmt in _DATE_PATTERNS:
        try:
            parsed = datetime.strptime(raw, fmt).date()
            break
        except ValueError:
            continue
    if parsed is None:
        return None, f"Could not parse date from '{raw}'"
    target_fmt = "%m/%d/%Y" if date_format == "MM/DD/YYYY" else "%d/%m/%Y"
    return parsed.strftime(target_fmt), None


def _detect_source_page(pages: list[PageText], value: Any) -> int:
    if value is None or value == "":
        return pages[0].page if pages else 1
    needle = str(value).lower().strip()
    if len(needle) < 2:
        return pages[0].page if pages else 1
    for p in pages:
        if needle in p.text.lower():
            return p.page
    return pages[0].page if pages else 1


def validate_and_reconcile(
    raw_values: dict[str, Any],
    columns: list[ColumnDef],
    pages: list[PageText],
    date_format: str = "DD/MM/YYYY",
) -> tuple[dict[str, Any], list[str]]:
    """Build strict row dict keeping every key present (missing -> None).

    Strips currency symbols from numbers and normalizes date format.
    """
    row: dict[str, Any] = {"_row_id": 1}
    issues: list[str] = []
    source_page = pages[0].page if pages else 1

    for col in columns:
        raw = raw_values.get(col.key)
        if col.type == "number":
            coerced, err = _coerce_number(raw)
            row[col.key] = coerced
            if err:
                issues.append(f"{col.key}: {err}")
        elif col.type == "date":
            coerced, err = _coerce_date(raw, date_format)
            row[col.key] = coerced
            if err:
                issues.append(f"{col.key}: {err}")
        else:
            row[col.key] = str(raw).strip() if raw not in (None, "") else None

        if row[col.key] is not None and source_page == (pages[0].page if pages else 1):
            source_page = _detect_source_page(pages, raw)

    row["_page"] = source_page
    return row, issues
