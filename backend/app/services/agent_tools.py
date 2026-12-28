from __future__ import annotations

import csv
import io
import json
import math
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

_CURRENCY_SYMBOL_RE = re.compile(r"[₹$€£¥·]")
# Currency words use lookarounds instead of \b so "Rs." (with a trailing dot)
# is stripped cleanly instead of leaving a stray leading "." before the digits.
_CURRENCY_CODE_RE = re.compile(
    r"(?<!\w)(?:rs\.?|inr|usd|eur|gbp|cad|aud|sgd|aed)(?!\w)", re.IGNORECASE
)
_DR_RE = re.compile(r"(?:^|[\s\d])(?:dr\.?|debit)(?!\w)|(?<!\w)(?:dr\.?|debit)[\s\d]", re.IGNORECASE)
_CR_RE = re.compile(r"(?:^|[\s\d])(?:cr\.?|credit)(?!\w)|(?<!\w)(?:cr\.?|credit)[\s\d]", re.IGNORECASE)
_STRICT_NUM_RE = re.compile(r"^[+\-]?\d+(?:\.\d+)?$")
_UNICODE_MINUS_RE = re.compile(r"[\u2212\u2013\u2014]")

_PAGE_FOOTER_RE = re.compile(
    r"^(?:page\s+\d+(?:\s+of\s+\d+)?|continued\s+on\s+next\s+page|end\s+of\s+statement)$",
    re.IGNORECASE,
)

_HEADER_KEYWORDS = {
    "date",
    "txn",
    "transaction",
    "value",
    "posting",
    "description",
    "narration",
    "particulars",
    "details",
    "remarks",
    "memo",
    "debit",
    "credit",
    "withdrawal",
    "withdrawals",
    "deposit",
    "deposits",
    "balance",
    "amount",
    "ref",
    "reference",
    "chq",
    "cheque",
    "utr",
    "item",
    "qty",
    "quantity",
    "rate",
    "price",
    "tax",
    "total",
    "student",
    "city",
    "score",
    "name",
    "account",
    "category",
    "vendor",
    "invoice",
}

_COLUMN_SYNONYMS: dict[str, list[str]] = {
    "date": [
        "txn date",
        "transaction date",
        "value date",
        "val date",
        "posting date",
        "invoice date",
        "statement date",
        "date",
        "dt",
    ],
    "description": [
        "transaction details",
        "description",
        "narration",
        "particulars",
        "details",
        "remarks",
        "memo",
        "payee",
        "merchant",
        "item",
    ],
    "debit": [
        "withdrawal amt",
        "withdrawal amount",
        "withdrawals",
        "withdrawal",
        "debit amt",
        "debit amount",
        "dr amt",
        "paid out",
        "debit",
        "dr",
    ],
    "credit": [
        "deposit amt",
        "deposit amount",
        "deposits",
        "deposit",
        "credit amt",
        "credit amount",
        "cr amt",
        "paid in",
        "credit",
        "cr",
    ],
    "balance": [
        "closing balance",
        "running balance",
        "available balance",
        "balance",
        "bal",
    ],
    "amount": [
        "net amount",
        "total amount",
        "amount",
        "amt",
        "value",
        "total",
    ],
    "reference": [
        "chq ref no",
        "ref no",
        "reference no",
        "reference",
        "txn id",
        "transaction id",
        "cheque",
        "chq",
        "utr",
        "ref",
    ],
}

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
    "%d-%b-%Y",
    "%d-%b-%y",
    "%d/%m/%y",
    "%d-%m-%y",
    "%d.%m.%Y",
    "%Y/%m/%d",
    "%d %b, %Y",
    "%d %B, %Y",
]

_AI_TEXT_LIMIT = 28_000


@dataclass
class PageText:
    page: int
    text: str


@dataclass
class RawTableResult:
    header: list[str]
    rows: list[tuple[int, list[str]]]
    method: str
    pages_processed: int
    truncated: bool
    has_any_text: bool


def _norm_text(s: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", (s or "").lower()).strip()


def _clean_cell(val: Any) -> str:
    if val is None:
        return ""
    return re.sub(r"\s+", " ", str(val)).strip()


def _trim_text_for_ai(joined_text: str, limit: int = _AI_TEXT_LIMIT) -> str:
    """Keep both head (Opening Balance / Header) and tail (Closing Balance / Total)."""
    if len(joined_text) <= limit:
        return joined_text
    marker = "\n\n[...middle pages omitted to fit token budget...]\n\n"
    remaining = max(0, limit - len(marker))
    head_len = int(remaining * 0.65)
    tail_len = remaining - head_len
    return joined_text[:head_len] + marker + joined_text[-tail_len:]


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

            # Drop duplicate first-line headers repeated across pages 2+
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
        try:
            text = data.decode("utf-8-sig")
        except UnicodeDecodeError:
            raise AppError(400, "CORRUPT_FILE", "TXT file must be valid UTF-8 encoded text.")
        lines = [re.sub(r"\s+", " ", ln).strip() for ln in text.splitlines() if ln.strip()]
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
# Tool 1b: extract_tables_from_document() — Pure Python, $0, multi-row
# =====================================================================
def _is_likely_footer_or_banner(cells: list[str]) -> bool:
    non_empty = [c for c in cells if c]
    if not non_empty:
        return True
    if len(non_empty) == 1 and _PAGE_FOOTER_RE.match(non_empty[0]):
        return True
    joined = " ".join(non_empty).strip()
    if _PAGE_FOOTER_RE.match(joined):
        return True
    return False


def _header_score(cells: list[str], hint_tokens: set[str]) -> int:
    non_empty = [c for c in cells if c]
    if len(non_empty) < 2:
        return -10
    score = len(non_empty)
    numeric_cells = 0
    for c in non_empty:
        norm = _norm_text(c)
        words = set(norm.split())
        if words & _HEADER_KEYWORDS:
            score += 3
        if hint_tokens and (words & hint_tokens):
            score += 4
        if _coerce_number(c)[0] is not None or _coerce_date(c, "DD/MM/YYYY")[0] is not None:
            numeric_cells += 1
    if numeric_cells > 0:
        score -= numeric_cells * 5
    return score


def _extract_pdf_page_by_word_coords(page: pymupdf.Page, hint_tokens: set[str]) -> list[list[str]]:
    """Fallback table extractor for borderless PDFs using word (x, y) coordinates."""
    words = page.get_text("words") or []
    if not words:
        return []

    # Group words into visual lines by vertical midpoint.
    # Debug tip: if tilted/tight PDF rows merge together, lower 4.5 to ~2.5-3.0 pt.
    sorted_words = sorted(words, key=lambda w: ((w[1] + w[3]) / 2.0, w[0]))
    lines: list[list[tuple]] = []
    current_line: list[tuple] = []
    current_y: float | None = None
    for w in sorted_words:
        ymid = (w[1] + w[3]) / 2.0
        if current_y is None or abs(ymid - current_y) <= 4.5:
            current_line.append(w)
            current_y = ymid if current_y is None else (current_y * 0.7 + ymid * 0.3)
        else:
            lines.append(sorted(current_line, key=lambda t: t[0]))
            current_line = [w]
            current_y = ymid
    if current_line:
        lines.append(sorted(current_line, key=lambda t: t[0]))

    # Merge nearby words into cells based on horizontal gap
    cell_lines: list[list[tuple[float, float, str]]] = []
    for ln in lines:
        gaps = [ln[i + 1][0] - ln[i][2] for i in range(len(ln) - 1) if ln[i + 1][0] > ln[i][2]]
        # Typical intra-phrase word space is ~2-5 pt; column gap is usually >= 12 pt
        gap_threshold = 12.0
        if gaps:
            small_gaps = [g for g in gaps if g < 10.0]
            if small_gaps:
                med_space = sorted(small_gaps)[len(small_gaps) // 2]
                gap_threshold = min(20.0, max(10.0, med_space * 2.5))
        cells: list[tuple[float, float, str]] = []
        sx0, sx1, stext = ln[0][0], ln[0][2], ln[0][4]
        for w in ln[1:]:
            if (w[0] - sx1) < gap_threshold:
                sx1 = max(sx1, w[2])
                stext = f"{stext} {w[4]}"
            else:
                cells.append((sx0, sx1, stext.strip()))
                sx0, sx1, stext = w[0], w[2], w[4]
        cells.append((sx0, sx1, stext.strip()))
        cell_lines.append(cells)

    # Pick anchor row: best header-like row among multi-cell lines
    multi_lines = [(i, cl) for i, cl in enumerate(cell_lines) if len(cl) >= 2]
    if not multi_lines:
        return []

    best_idx = max(
        multi_lines,
        key=lambda pair: (_header_score([c[2] for c in pair[1]], hint_tokens), len(pair[1])),
    )[0]
    anchor_cells = cell_lines[best_idx]
    if len(anchor_cells) < 2:
        return []

    # Build column spans using midpoints between anchor cells so right-aligned numbers align cleanly
    anchors = [(c[0], c[1]) for c in anchor_cells]
    # Also widen anchor column count if a data row cleanly has more columns (e.g. blank header col)
    widest_line = max(cell_lines[best_idx:], key=len)
    if len(widest_line) > len(anchors) and len(widest_line) <= 12:
        anchors = [(c[0], c[1]) for c in widest_line]

    boundaries: list[float] = []
    for i in range(len(anchors) - 1):
        boundaries.append((anchors[i][1] + anchors[i + 1][0]) / 2.0)

    def assign_col(x0: float, x1: float) -> int:
        # Prefer overlap against anchor span; otherwise use cell center against split boundaries
        mid = (x0 + x1) / 2.0
        for idx, bound in enumerate(boundaries):
            if mid < bound:
                return idx
        return len(anchors) - 1

    grid: list[list[str]] = []
    for cl in cell_lines[best_idx:]:
        row = [""] * len(anchors)
        for x0, x1, txt in cl:
            ci = assign_col(x0, x1)
            row[ci] = f"{row[ci]} {txt}".strip() if row[ci] else txt
        if any(row):
            grid.append(row)
    return grid


def _clean_and_merge_table_rows(
    raw_page_rows: list[tuple[int, list[str]]],
    hint_tokens: set[str],
    max_rows: int,
) -> tuple[list[str], list[tuple[int, list[str]]], bool]:
    """Detect header, deduplicate page-2+ headers, merge wrapped descriptions, enforce row cap."""
    filtered: list[tuple[int, list[str]]] = []
    for p_num, cells in raw_page_rows:
        cleaned = [_clean_cell(c) for c in cells]
        if _is_likely_footer_or_banner(cleaned):
            continue
        filtered.append((p_num, cleaned))

    if not filtered:
        return [], [], False

    # Find canonical header row near the top of the document
    scan_limit = min(15, len(filtered))
    best_pos = 0
    best_score = -999
    for idx in range(scan_limit):
        sc = _header_score(filtered[idx][1], hint_tokens)
        if sc > best_score:
            best_score = sc
            best_pos = idx

    if best_score >= 2:
        header = filtered[best_pos][1]
        body_candidates = filtered[best_pos + 1 :]
    else:
        # No clear header row — synthesize generic headers matching widest row
        width = max(len(r) for _, r in filtered)
        header = [f"Column {i + 1}" for i in range(width)]
        body_candidates = filtered

    num_cols = max(len(header), max((len(r) for _, r in body_candidates), default=0))
    if len(header) < num_cols:
        header = header + [f"Column {i + 1}" for i in range(len(header), num_cols)]

    norm_header = [_norm_text(h) for h in header]
    header_set = {h for h in norm_header if h}

    merged: list[tuple[int, list[str]]] = []
    for p_num, cells in body_candidates:
        row = cells + [""] * max(0, num_cols - len(cells))
        row = row[:num_cols]
        non_empty_indices = [i for i, v in enumerate(row) if v]
        if not non_empty_indices:
            continue

        # Drop repeated header rows from pages 2+
        norm_row = [_norm_text(c) for c in row]
        if norm_row == norm_header:
            continue
        if header_set:
            non_empty_norm = [v for v in norm_row if v]
            overlap = sum(1 for v in non_empty_norm if v in header_set)
            if len(non_empty_norm) >= 2 and overlap / len(non_empty_norm) >= 0.75:
                continue

        # Drop single-cell metadata banners that aren't wrapped descriptions
        has_num_or_date = any(
            _coerce_number(row[i])[0] is not None or _coerce_date(row[i], "DD/MM/YYYY")[0] is not None
            for i in non_empty_indices
        )

        # Merge wrapped multi-line description rows (col 0 empty, no numeric/date cells, prior row exists)
        if (
            merged
            and num_cols >= 3
            and not row[0]
            and not has_num_or_date
            and len(non_empty_indices) <= 2
        ):
            prev_page, prev_row = merged[-1]
            for ci in non_empty_indices:
                if prev_row[ci]:
                    prev_row[ci] = f"{prev_row[ci]} {row[ci]}"
                else:
                    prev_row[ci] = row[ci]
            merged[-1] = (prev_page, prev_row)
            continue

        # Skip lone single-cell banners (e.g. "Account Statement" repeated on page breaks)
        if len(non_empty_indices) == 1 and num_cols >= 3:
            continue

        merged.append((p_num, row))

    truncated = len(merged) > max_rows
    if truncated:
        merged = merged[:max_rows]
    return header, merged, truncated


def extract_tables_from_document(
    data: bytes,
    file_kind: FileKind,
    password: str | None,
    page_range: str | None,
    max_pages: int,
    max_rows: int,
    columns: list[ColumnDef],
) -> RawTableResult:
    """Extract multi-row tables strictly in RAM using Python only ($0, no 28k cutoff)."""
    hint_tokens: set[str] = set()
    for c in columns:
        if c.key.lower() == "auto":
            continue
        hint_tokens.update(_norm_text(c.label).split())
        hint_tokens.update(_norm_text(c.key).split())

    raw_rows: list[tuple[int, list[str]]] = []
    used_methods: set[str] = set()
    has_any_text = False
    pages_processed = 0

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

            pages_processed = len(selected)
            for p_num in selected:
                page = doc[p_num - 1]
                page_txt = (page.get_text("text") or "").strip()
                if page_txt:
                    has_any_text = True

                # Pass 1 (Fast path): word (x, y) coordinate table extraction.
                # 30x-120x faster than find_tables() — keeps 10-15 page statements well
                # under Render Free's 0.1 CPU / 25s timeout for both bordered & borderless PDFs.
                coord_rows = _extract_pdf_page_by_word_coords(page, hint_tokens)
                if len(coord_rows) >= 2:
                    used_methods.add("word_coordinates")
                    for r in coord_rows:
                        raw_rows.append((p_num, r))
                else:
                    # Pass 2 (Fallback): PyMuPDF built-in table detection for complex/ruled grids.
                    page_table_rows: list[list[str]] = []
                    try:
                        found_tabs = page.find_tables()
                        for tab in found_tabs.tables:
                            extracted = tab.extract()
                            if extracted and len(extracted) >= 1:
                                for r in extracted:
                                    page_table_rows.append([_clean_cell(c) for c in r])
                    except Exception:
                        page_table_rows = []
                    if len(page_table_rows) >= 2:
                        used_methods.add("pymupdf_tables")
                        for r in page_table_rows:
                            raw_rows.append((p_num, r))
        finally:
            doc.close()

    elif file_kind == "docx":
        try:
            doc = DocxDocument(io.BytesIO(data))
        except Exception:
            raise AppError(400, "CORRUPT_FILE", "The DOCX file could not be read or is corrupted.")
        pages_processed = 1
        if any(p.text.strip() for p in doc.paragraphs):
            has_any_text = True
        for table in doc.tables:
            for row in table.rows:
                vals = [_clean_cell(c.text) for c in row.cells]
                if any(vals):
                    has_any_text = True
                    raw_rows.append((1, vals))
        if raw_rows:
            used_methods.add("docx_tables")

    else:  # txt
        try:
            text = data.decode("utf-8-sig")
        except UnicodeDecodeError:
            raise AppError(400, "CORRUPT_FILE", "TXT file must be valid UTF-8 encoded text.")
        lines = [ln.rstrip() for ln in text.splitlines() if ln.strip()]
        has_any_text = bool(lines)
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
        pages_processed = len(selected)

        sample_block = "\n".join(lines[:20])
        delim: str | None = None
        for cand in ("\t", "|", ","):
            if sample_block.count(cand) >= 2:
                delim = cand
                break

        for p_num in selected:
            for ln in virtual_pages[p_num - 1]:
                if delim:
                    parsed = next(csv.reader([ln], delimiter=delim))
                    cells = [_clean_cell(c) for c in parsed]
                else:
                    cells = [_clean_cell(c) for c in re.split(r"\s{2,}", ln.strip())]
                if len([c for c in cells if c]) >= 2:
                    raw_rows.append((p_num, cells))
        if raw_rows:
            used_methods.add("txt_delimited")

    if not has_any_text:
        raise AppError(
            422,
            "NO_EXTRACTABLE_TEXT",
            "No selectable text was found. Only digital text-based PDF, DOCX, and TXT files are supported.",
        )

    if not raw_rows:
        return RawTableResult(
            header=[],
            rows=[],
            method="none",
            pages_processed=pages_processed,
            truncated=False,
            has_any_text=True,
        )

    header, cleaned_rows, truncated = _clean_and_merge_table_rows(raw_rows, hint_tokens, max_rows)
    method = "+".join(sorted(used_methods)) if used_methods else "none"
    return RawTableResult(
        header=header,
        rows=cleaned_rows,
        method=method,
        pages_processed=pages_processed,
        truncated=truncated,
        has_any_text=True,
    )


def infer_auto_columns(header: list[str], data_rows: list[tuple[int, list[str]]]) -> list[ColumnDef]:
    """Build ColumnDefs directly from detected table headers and sample values ($0)."""
    cols: list[ColumnDef] = []
    seen_keys: set[str] = set()
    sample = [r for _, r in data_rows[:25]]

    for idx, h in enumerate(header):
        label = h.strip() or f"Column {idx + 1}"
        base_key = re.sub(r"[^a-z0-9]+", "_", label.lower()).strip("_") or f"col_{idx + 1}"
        key = base_key
        n = 2
        while key in seen_keys:
            key = f"{base_key}_{n}"
            n += 1
        seen_keys.add(key)

        vals = [r[idx] for r in sample if idx < len(r) and r[idx].strip()]
        col_type = "text"
        if vals:
            date_hits = sum(1 for v in vals if _coerce_date(v, "DD/MM/YYYY")[0] is not None)
            num_hits = sum(1 for v in vals if _coerce_number(v)[0] is not None)
            if date_hits / len(vals) >= 0.7:
                col_type = "date"
            elif num_hits / len(vals) >= 0.7:
                col_type = "number"
        cols.append(ColumnDef(key=key, label=label, type=col_type))
    return cols


def map_table_columns_python(
    header: list[str], columns: list[ColumnDef]
) -> tuple[dict[str, int], list[ColumnDef], int | None]:
    """Map requested columns onto extracted raw table column indices using Python only ($0)."""
    norm_headers = [_norm_text(h) for h in header]
    mapping: dict[str, int] = {}
    used_indices: set[int] = set()
    unmapped: list[ColumnDef] = []

    for col in columns:
        col_label_n = _norm_text(col.label)
        col_key_n = _norm_text(col.key)
        matched_idx: int | None = None

        # 1. Exact match on label or key
        for i, nh in enumerate(norm_headers):
            if i in used_indices or not nh:
                continue
            if nh == col_label_n or nh == col_key_n:
                matched_idx = i
                break

        # 2. Synonym dictionary match
        if matched_idx is None:
            col_words = set(f"{col_key_n} {col_label_n}".split())
            for canon, aliases in _COLUMN_SYNONYMS.items():
                if canon in col_words or any(col_label_n == a for a in aliases):
                    for alias in aliases:
                        for i, nh in enumerate(norm_headers):
                            if i in used_indices or not nh:
                                continue
                            if nh == alias or f" {alias} " in f" {nh} ":
                                matched_idx = i
                                break
                        if matched_idx is not None:
                            break
                if matched_idx is not None:
                    break

        # 3. Token overlap match
        if matched_idx is None:
            req_tokens = set(col_label_n.split()) | set(col_key_n.split())
            req_tokens = {t for t in req_tokens if len(t) >= 2}
            best_overlap = 0.0
            best_i: int | None = None
            for i, nh in enumerate(norm_headers):
                if i in used_indices or not nh:
                    continue
                htoks = set(nh.split())
                if not htoks:
                    continue
                overlap = len(req_tokens & htoks) / max(len(req_tokens), len(htoks))
                if overlap >= 0.5 and overlap > best_overlap:
                    best_overlap = overlap
                    best_i = i
            matched_idx = best_i

        if matched_idx is not None:
            mapping[col.key] = matched_idx
            used_indices.add(matched_idx)
        else:
            unmapped.append(col)

    # Bonus: if debit & credit are unmapped (or partially unmapped) but table has a single amount column
    split_amount_idx: int | None = None
    debit_cols = [c for c in columns if "debit" in _norm_text(f"{c.key} {c.label}") or "withdrawal" in _norm_text(f"{c.key} {c.label}")]
    credit_cols = [c for c in columns if "credit" in _norm_text(f"{c.key} {c.label}") or "deposit" in _norm_text(f"{c.key} {c.label}")]
    if debit_cols and credit_cols:
        d_missing = debit_cols[0].key not in mapping
        c_missing = credit_cols[0].key not in mapping
        if d_missing and c_missing:
            for i, nh in enumerate(norm_headers):
                if i not in used_indices and any(k in nh for k in ("amount", "amt")):
                    split_amount_idx = i
                    unmapped = [u for u in unmapped if u.key not in (debit_cols[0].key, credit_cols[0].key)]
                    break

    return mapping, unmapped, split_amount_idx


def _parse_signed_amount_for_split(raw: str) -> tuple[float | None, float | None]:
    """Split a single signed or Dr/Cr amount cell into (debit, credit) positive magnitudes."""
    val, err = _coerce_number(raw)
    if err or val is None:
        return None, None
    if val < 0:
        return round(abs(val), 2), None
    if val > 0:
        return None, round(val, 2)
    return None, None


def build_table_rows(
    raw_rows: list[tuple[int, list[str]]],
    columns: list[ColumnDef],
    mapping: dict[str, int],
    split_amount_idx: int | None,
    date_format: str = "DD/MM/YYYY",
) -> list[dict[str, Any]]:
    """Map every extracted table row verbatim in pure Python ($0, zero AI per row)."""
    debit_key = next(
        (c.key for c in columns if "debit" in _norm_text(f"{c.key} {c.label}") or "withdrawal" in _norm_text(f"{c.key} {c.label}")),
        None,
    )
    credit_key = next(
        (c.key for c in columns if "credit" in _norm_text(f"{c.key} {c.label}") or "deposit" in _norm_text(f"{c.key} {c.label}")),
        None,
    )

    out_rows: list[dict[str, Any]] = []
    next_id = 1
    for p_num, raw in raw_rows:
        row: dict[str, Any] = {"_row_id": next_id, "_page": p_num}
        has_value = False

        split_d: float | None = None
        split_c: float | None = None
        if split_amount_idx is not None and split_amount_idx < len(raw):
            split_d, split_c = _parse_signed_amount_for_split(raw[split_amount_idx])

        for col in columns:
            if split_amount_idx is not None and col.key == debit_key:
                row[col.key] = split_d
            elif split_amount_idx is not None and col.key == credit_key:
                row[col.key] = split_c
            elif col.key in mapping and mapping[col.key] < len(raw):
                cell = raw[mapping[col.key]]
                if col.type == "number":
                    num, _ = _coerce_number(cell)
                    row[col.key] = num
                elif col.type == "date":
                    dt_str, _ = _coerce_date(cell, date_format)
                    row[col.key] = dt_str
                else:
                    row[col.key] = cell.strip() if cell.strip() else None
            else:
                row[col.key] = None

            if row[col.key] is not None:
                has_value = True

        if has_value:
            out_rows.append(row)
            next_id += 1
    return out_rows


def verify_bank_balances(rows: list[dict[str, Any]], columns: list[ColumnDef]) -> int:
    """Verify running bank statement math in pure Python ($0).

    Checks prev_balance - abs(debit) + abs(credit) == curr_balance (or + amount).
    Handles both chronological (oldest first) and reverse (newest first) statements.
    """
    if len(rows) < 2:
        return 0

    def find_key(terms: tuple[str, ...]) -> str | None:
        for c in columns:
            if c.type != "number":
                continue
            words = set(_norm_text(f"{c.key} {c.label}").split())
            if words & set(terms):
                return c.key
        return None

    bal_key = find_key(("balance", "bal"))
    if not bal_key:
        return 0
    debit_key = find_key(("debit", "withdrawal", "withdrawals", "dr"))
    credit_key = find_key(("credit", "deposit", "deposits", "cr"))
    amt_key = find_key(("amount", "amt")) if not (debit_key or credit_key) else None

    if not (debit_key or credit_key or amt_key):
        return 0

    def evaluate(seq: list[dict[str, Any]]) -> list[tuple[dict[str, Any], bool]]:
        results: list[tuple[dict[str, Any], bool]] = []
        for prev_r, curr_r in zip(seq, seq[1:]):
            pb = prev_r.get(bal_key)
            cb = curr_r.get(bal_key)
            if not isinstance(pb, (int, float)) or not isinstance(cb, (int, float)):
                continue
            if amt_key:
                amt = curr_r.get(amt_key)
                if not isinstance(amt, (int, float)):
                    continue
                expected = pb + amt
            else:
                d_raw = curr_r.get(debit_key) if debit_key else 0.0
                c_raw = curr_r.get(credit_key) if credit_key else 0.0
                d_val = abs(d_raw) if isinstance(d_raw, (int, float)) else 0.0
                c_val = abs(c_raw) if isinstance(c_raw, (int, float)) else 0.0
                if d_val == 0.0 and c_val == 0.0:
                    continue
                expected = pb - d_val + c_val
            results.append((curr_r, abs(expected - cb) <= 0.05))
        # Ignore tiny floating-point rounding drift (up to 5 paise / cents).
        # Debug tip: raise 0.05 only if a bank rounds balances to whole units.
        return results

    fwd = evaluate(rows)
    rev = evaluate(list(reversed(rows)))
    fwd_bad = sum(1 for _, ok in fwd if not ok)
    rev_bad = sum(1 for _, ok in rev if not ok)

    chosen = rev if (rev and rev_bad < fwd_bad) else fwd
    mismatches = 0
    for r, ok in chosen:
        if ok:
            r["_balance_check"] = "ok"
        else:
            r["_balance_check"] = "mismatch"
            mismatches += 1
    return mismatches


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
    """Extract predictable fields locally without spending AI tokens."""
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
            kv_val, _ = _match_label_kv(full_text, col)
            if kv_val:
                val = kv_val

        if val is not None:
            found[col.key] = val
        else:
            missing.append(col)

    return found, missing


# =====================================================================
# Shared LLM JSON Caller (strict timeout, token cap, clean error codes)
# =====================================================================
async def _call_llm_json(
    system_prompt: str,
    user_prompt: str,
    settings: Settings,
    max_output_tokens: int | None = None,
) -> tuple[dict[str, Any], int]:
    max_toks = max_output_tokens or settings.ai_max_output_tokens
    try:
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
                        "maxOutputTokens": max_toks,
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
                parsed = json.loads(text_out)
                return (parsed if isinstance(parsed, dict) else {}), tokens

            if settings.ai_provider == "groq" and settings.groq_api_key:
                resp = await client.post(
                    "https://api.groq.com/openai/v1/chat/completions",
                    headers={"Authorization": f"Bearer {settings.groq_api_key}"},
                    json={
                        "model": settings.groq_model,
                        "temperature": 0.0,
                        "max_tokens": max_toks,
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
                parsed = json.loads(text_out)
                return (parsed if isinstance(parsed, dict) else {}), tokens
    except httpx.TimeoutException:
        raise AppError(
            504,
            "PROCESSING_TIMEOUT",
            "The AI provider timed out. Try a smaller page range or retry shortly.",
        )
    except httpx.HTTPStatusError as exc:
        status = exc.response.status_code
        if status == 429:
            raise AppError(
                429,
                "AI_RATE_LIMIT_EXCEEDED",
                "Upstream AI rate limit reached. Please wait a minute and try again.",
            )
        if status in (401, 403):
            raise AppError(
                502,
                "AI_PROVIDER_ERROR",
                "AI provider authentication failed. Please check server API key configuration.",
            )
        if status == 404:
            raise AppError(
                502,
                "AI_PROVIDER_ERROR",
                "Configured AI model was not found. Please check GEMINI_MODEL or GROQ_MODEL.",
            )
        raise AppError(
            502,
            "AI_PROVIDER_ERROR",
            "AI provider returned an unexpected error. Please try again later.",
        )
    except (json.JSONDecodeError, KeyError, IndexError, TypeError):
        return {}, 0

    return {}, 0


# =====================================================================
# Tool 3: extract_semantic_fields() — Lightweight AI (missing fields only)
# =====================================================================
async def extract_semantic_fields(
    pages: list[PageText],
    missing_columns: list[ColumnDef],
    settings: Settings,
    error_feedback: str | None = None,
) -> tuple[dict[str, Any], int]:
    """Call Gemini or Groq ONLY for columns Python regex could not find."""
    if not missing_columns:
        return {}, 0

    col_spec = [
        {"key": c.key, "label": c.label, "type": c.type, "hint": c.hint or ""}
        for c in missing_columns
    ]
    joined_text = "\n\n".join(f"--- PAGE {p.page} ---\n{p.text}" for p in pages)
    trimmed = _trim_text_for_ai(joined_text, _AI_TEXT_LIMIT)

    system_prompt = (
        "You are a precise document field extraction agent. "
        "Extract ONLY the requested columns from the provided document text. "
        "Return a single JSON object whose keys match every requested column 'key'. "
        "If a value is not clearly present in the text, return null. Never invent values. "
        "For type='number', return a plain number without currency symbols. "
        "For type='date', return YYYY-MM-DD when possible."
    )
    user_prompt = f"Columns to extract:\n{json.dumps(col_spec)}\n\nDocument text:\n{trimmed}"
    if error_feedback:
        user_prompt += f"\n\nPrevious output failed validation: {error_feedback}. Fix those fields and return valid JSON."

    return await _call_llm_json(system_prompt, user_prompt, settings)


# =====================================================================
# Tool 3b: map_table_columns_ai() — Tiny header-mapper (~300 tokens max!)
# =====================================================================
async def map_table_columns_ai(
    header: list[str],
    sample_rows: list[tuple[int, list[str]]],
    unmapped_columns: list[ColumnDef],
    settings: Settings,
) -> tuple[dict[str, int], int]:
    """Send ONLY the table header + max 3 sample rows to map unmapped column keys."""
    if not unmapped_columns or not header:
        return {}, 0

    sample_slice = [r for _, r in sample_rows[:3]]
    col_spec = [
        {"key": c.key, "label": c.label, "type": c.type, "hint": c.hint or ""}
        for c in unmapped_columns
    ]
    system_prompt = (
        "You map spreadsheet column headers to requested field keys. "
        "Return ONLY a JSON object where each key is a requested column 'key' "
        "and each value is the 0-based integer index of the matching header column, or null if absent. "
        "Do NOT return row data or invent indices."
    )
    user_prompt = (
        f"Headers (0-indexed):\n{json.dumps(header)}\n\n"
        f"Sample rows (first 3):\n{json.dumps(sample_slice)}\n\n"
        f"Requested columns to map:\n{json.dumps(col_spec)}"
    )
    raw_map, tokens = await _call_llm_json(
        system_prompt, user_prompt, settings, max_output_tokens=256
    )
    validated: dict[str, int] = {}
    for col in unmapped_columns:
        idx = raw_map.get(col.key)
        if isinstance(idx, int) and not isinstance(idx, bool) and 0 <= idx < len(header):
            validated[col.key] = idx
    return validated, tokens


# =====================================================================
# Tool 4: validate_and_reconcile() — Strict typing, Dr/Cr & coercion
# =====================================================================
def _coerce_number(val: Any) -> tuple[float | None, str | None]:
    if val is None or val == "":
        return None, None
    if isinstance(val, bool):
        return None, f"Could not parse number from '{val}'"
    if isinstance(val, (int, float)):
        fval = float(val)
        return (fval, None) if math.isfinite(fval) else (None, f"Non-finite number '{val}'")

    raw = str(val).strip()
    if not raw:
        return None, None

    s = _UNICODE_MINUS_RE.sub("-", raw).strip()
    negative = False

    # Accounting parentheses: (1,200.50) -> -1200.50
    if len(s) >= 2 and s[0] == "(" and s[-1] == ")":
        negative = True
        s = s[1:-1].strip()

    # Dr / Debit -> negative; Cr / Credit -> positive (check before stripping letters)
    if _DR_RE.search(s):
        negative = True
        s = re.sub(r"(?<!\w)(?:dr\.?|debit)(?!\w)", "", s, flags=re.IGNORECASE).strip()
    elif _CR_RE.search(s):
        s = re.sub(r"(?<!\w)(?:cr\.?|credit)(?!\w)", "", s, flags=re.IGNORECASE).strip()

    # Strip currency symbols & known currency words (avoids "Rs. 14500" -> ".14500"!)
    s = _CURRENCY_SYMBOL_RE.sub("", s)
    s = _CURRENCY_CODE_RE.sub("", s)
    s = re.sub(r"\s+", "", s)

    # Handle European decimal format: 14.500,50 -> 14500.50
    if "." in s and "," in s and s.rfind(",") > s.rfind("."):
        tail = s.split(",")[-1]
        if len(tail) in (1, 2) and tail.isdigit():
            s = s.replace(".", "").replace(",", ".")
        else:
            s = s.replace(",", "")
    else:
        s = s.replace(",", "")

    if not _STRICT_NUM_RE.match(s):
        return None, f"Could not parse number from '{raw}'"

    try:
        num = float(s)
    except ValueError:
        return None, f"Could not parse number from '{raw}'"

    if not math.isfinite(num):
        return None, f"Could not parse number from '{raw}'"
    if negative and num > 0:
        num = -num
    return num, None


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
    """Build strict row dict keeping every key present (missing -> None)."""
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
