from __future__ import annotations

import asyncio
import json
import time
import uuid

from fastapi import APIRouter, File, Form, Request, UploadFile
from pydantic import ValidationError

from app.core.config import get_settings
from app.core.errors import AppError
from app.core.logging_utils import log_extraction_event
from app.core.rate_limit import DailyRateLimiter
from app.schemas.extract import (
    ColumnOut,
    ExtractionSchema,
    ExtractMeta,
    ExtractSuccessResponse,
)
from app.services.agent_tools import (
    extract_semantic_fields,
    extract_with_regex,
    inspect_document_structure,
    validate_and_reconcile,
)
from app.services.file_gatekeeper import detect_supported_file_kind, enforce_file_size

router = APIRouter(tags=["extract"])

_limiter: DailyRateLimiter | None = None


def _get_limiter() -> DailyRateLimiter:
    global _limiter
    if _limiter is None:
        settings = get_settings()
        _limiter = DailyRateLimiter(
            per_ip_limit=settings.rate_limit_per_ip_per_day,
            global_ai_limit=settings.global_ai_daily_cap,
        )
    return _limiter


async def _run_pipeline(
    *,
    data: bytes,
    filename: str,
    schema: ExtractionSchema,
    password: str | None,
    page_range: str | None,
    date_format: str,
    request_id: str,
) -> tuple[ExtractSuccessResponse, list[str], int, int]:
    settings = get_settings()
    limiter = _get_limiter()
    tool_calls: list[str] = []
    tokens_used = 0
    retry_count = 0

    # Gatekeeper checks in RAM
    enforce_file_size(data, settings.max_file_size_mb)
    file_kind = detect_supported_file_kind(data, filename)

    # Tool 1: inspect_document_structure()
    tool_calls.append("inspect_document_structure")
    pages = inspect_document_structure(
        data=data,
        file_kind=file_kind,
        password=password,
        page_range=page_range,
        max_pages=settings.max_pages,
    )

    # Tool 2 + Tool 4 per page when multiple pages each look like their own record
    rows: list[dict] = []
    ai_used = False
    ai_available = (
        (settings.ai_provider == "gemini" and bool(settings.gemini_api_key))
        or (settings.ai_provider == "groq" and bool(settings.groq_api_key))
    )

    if len(pages) > 1:
        per_page_results: list[tuple[int, dict, list]] = []
        for p in pages:
            p_found, p_missing = extract_with_regex([p], schema.columns)
            per_page_results.append((p.page, p_found, p_missing))

        # Multi-record PDF heuristic: if >= 2 pages independently match at least 1 field,
        # emit one clean row per matching page (each with its exact _page badge).
        matched_pages = sum(1 for _, pf, _ in per_page_results if pf)
        if matched_pages >= 2:
            tool_calls.append("extract_with_regex")
            tool_calls.append("validate_and_reconcile")
            next_id = 1
            for p_obj, (_, p_found, _) in zip(pages, per_page_results):
                if not p_found:
                    continue
                p_row, _ = validate_and_reconcile(
                    p_found, schema.columns, [p_obj], date_format=date_format
                )
                p_row["_row_id"] = next_id
                p_row["_page"] = p_obj.page
                rows.append(p_row)
                next_id += 1

    # Fallback: single combined document (1 page, or multi-page single resume/invoice)
    if not rows:
        tool_calls.append("extract_with_regex")
        found_values, missing_columns = extract_with_regex(pages, schema.columns)

        # Tool 3: extract_semantic_fields() (AI only when needed & configured & under daily cap)
        if missing_columns and ai_available and limiter.can_use_ai():
            tool_calls.append("extract_semantic_fields")
            limiter.record_ai_call()
            ai_values, t_used = await extract_semantic_fields(pages, missing_columns, settings)
            tokens_used += t_used
            ai_used = True
            for col in missing_columns:
                if col.key in ai_values:
                    found_values[col.key] = ai_values[col.key]

        # Tool 4: validate_and_reconcile() (+ max 1 bounded retry if AI returned invalid types)
        tool_calls.append("validate_and_reconcile")
        row, issues = validate_and_reconcile(
            found_values, schema.columns, pages, date_format=date_format
        )

        if issues and ai_used and limiter.can_use_ai():
            retry_count = 1
            tool_calls.append("extract_semantic_fields_retry")
            limiter.record_ai_call()
            bad_cols = [c for c in schema.columns if any(i.startswith(f"{c.key}:") for i in issues)]
            if bad_cols:
                retry_values, t_used = await extract_semantic_fields(
                    pages,
                    bad_cols,
                    settings,
                    error_feedback="; ".join(issues),
                )
                tokens_used += t_used
                for col in bad_cols:
                    if col.key in retry_values:
                        found_values[col.key] = retry_values[col.key]
                row, _ = validate_and_reconcile(
                    found_values, schema.columns, pages, date_format=date_format
                )
        rows = [row]

    missing_count = sum(
        1 for r in rows for c in schema.columns if r.get(c.key) is None
    )
    response = ExtractSuccessResponse(
        meta=ExtractMeta(
            request_id=request_id,
            file_name=filename or "document",
            pages_processed=len(pages),
            missing_fields_count=missing_count,
            ai_used=ai_used,
            storage_note="File processed in RAM only and discarded.",
        ),
        columns=[ColumnOut(key=c.key, label=c.label, type=c.type) for c in schema.columns],
        rows=rows,
    )
    return response, tool_calls, tokens_used, retry_count


@router.post("/extract", response_model=ExtractSuccessResponse)
async def extract_document(
    request: Request,
    file: UploadFile = File(...),
    schema: str = Form(...),
    password: str | None = Form(default=None),
    page_range: str | None = Form(default=None),
    date_format: str = Form(default="DD/MM/YYYY"),
) -> ExtractSuccessResponse:
    settings = get_settings()
    request_id = f"req_{uuid.uuid4().hex[:8]}"
    start = time.perf_counter()
    tool_calls: list[str] = []
    tokens_used = 0
    retry_count = 0
    pages_processed = 0
    error_code: str | None = None

    try:
        # Per-IP daily cap
        client_ip = request.client.host if request.client else "unknown"
        if not _get_limiter().check_and_increment_ip(client_ip):
            raise AppError(
                429,
                "RATE_LIMIT_EXCEEDED",
                "Daily free extraction limit reached for your IP. Please try again tomorrow.",
            )

        # Parse & validate incoming schema JSON
        try:
            parsed_json = json.loads(schema)
            validated_schema = ExtractionSchema.model_validate(parsed_json)
        except (json.JSONDecodeError, ValidationError):
            raise AppError(
                400,
                "INVALID_SCHEMA",
                "Schema must be valid JSON with at least one column (key, label, type).",
            )

        normalized_date_fmt = "MM/DD/YYYY" if date_format == "MM/DD/YYYY" else "DD/MM/YYYY"

        # Read file bytes strictly into RAM (never write to disk!)
        data = await file.read()
        filename = file.filename or "document"

        try:
            resp, tool_calls, tokens_used, retry_count = await asyncio.wait_for(
                _run_pipeline(
                    data=data,
                    filename=filename,
                    schema=validated_schema,
                    password=password or None,
                    page_range=page_range or None,
                    date_format=normalized_date_fmt,
                    request_id=request_id,
                ),
                timeout=float(settings.request_timeout_seconds),
            )
            pages_processed = resp.meta.pages_processed
            return resp
        except asyncio.TimeoutError:
            raise AppError(
                504,
                "PROCESSING_TIMEOUT",
                "Request took longer than 25 seconds. Try selecting a smaller page range or fewer columns.",
            )
        finally:
            # Explicitly drop references so RAM is eligible for immediate collection
            del data

    except AppError as exc:
        error_code = exc.code
        raise
    except Exception:
        error_code = "EXTRACTION_FAILED"
        raise AppError(
            500,
            "EXTRACTION_FAILED",
            "An unexpected error occurred while processing the document. Please try again.",
        )
    finally:
        latency_ms = int((time.perf_counter() - start) * 1000)
        log_extraction_event(
            request_id=request_id,
            latency_ms=latency_ms,
            pages_processed=pages_processed,
            tool_calls_used=tool_calls,
            tokens_used=tokens_used,
            retry_count=retry_count,
            error_code=error_code,
        )
