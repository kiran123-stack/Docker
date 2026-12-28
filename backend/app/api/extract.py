from __future__ import annotations

import asyncio
import json
import time
import uuid
from typing import Literal

from fastapi import APIRouter, File, Form, Request, UploadFile
from pydantic import ValidationError

from app.core.config import Settings, get_settings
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
    build_table_rows,
    extract_semantic_fields,
    extract_tables_from_document,
    extract_with_regex,
    infer_auto_columns,
    inspect_document_structure,
    map_table_columns_ai,
    map_table_columns_python,
    validate_and_reconcile,
    verify_bank_balances,
)
from app.services.file_gatekeeper import detect_supported_file_kind, enforce_file_size

router = APIRouter(tags=["extract"])

_limiter: DailyRateLimiter | None = None
_semaphore: asyncio.Semaphore | None = None
_semaphore_limit: int = 0

_READ_CHUNK_BYTES = 1024 * 1024  # 1 MB chunks


def _get_limiter() -> DailyRateLimiter:
    global _limiter
    if _limiter is None:
        settings = get_settings()
        _limiter = DailyRateLimiter(
            per_ip_limit=settings.rate_limit_per_ip_per_day,
            per_ip_per_minute=settings.rate_limit_per_ip_per_minute,
            global_daily_extraction_limit=settings.global_daily_extraction_cap,
            ai_per_ip_limit=settings.ai_limit_per_ip_per_day,
            global_ai_limit=settings.global_ai_daily_cap,
            global_ai_rpm_limit=settings.global_ai_rpm_cap,
            global_ai_token_limit=settings.global_ai_daily_token_cap,
        )
    return _limiter


def _get_semaphore() -> asyncio.Semaphore:
    global _semaphore, _semaphore_limit
    settings = get_settings()
    if _semaphore is None or _semaphore_limit != settings.max_concurrent_extractions:
        _semaphore_limit = max(1, settings.max_concurrent_extractions)
        _semaphore = asyncio.Semaphore(_semaphore_limit)
    return _semaphore


def _get_client_ip(request: Request, settings: Settings) -> str:
    # Behind Render/Railway/Nginx, request.client.host is the proxy IP, not the user's IP.
    # Enable TRUST_PROXY_HEADERS=true in production so each user gets their own rate limit.
    if settings.trust_proxy_headers:
        xff = request.headers.get("x-forwarded-for", "").strip()
        if xff:
            first_ip = xff.split(",")[0].strip()
            if first_ip:
                return first_ip
    return request.client.host if request.client else "unknown"


async def _read_upload_limited(file: UploadFile, max_mb: int) -> bytes:
    """Read upload strictly into RAM in 1 MB chunks.

    Aborts immediately once total bytes exceed max_mb so a huge upload
    cannot fill up container RAM before validation runs.
    """
    max_bytes = max_mb * 1024 * 1024
    buf = bytearray()
    while True:
        chunk = await file.read(_READ_CHUNK_BYTES)
        if not chunk:
            break
        if len(buf) + len(chunk) > max_bytes:
            raise AppError(
                413,
                "FILE_TOO_LARGE",
                f"File exceeds the maximum allowed size of {max_mb} MB.",
                {"max_file_size_mb": max_mb},
            )
        buf.extend(chunk)
    return bytes(buf)


def _is_ai_available(settings: Settings) -> bool:
    return (
        (settings.ai_provider == "gemini" and bool(settings.gemini_api_key))
        or (settings.ai_provider == "groq" and bool(settings.groq_api_key))
    )


def _is_auto_table_schema(schema: ExtractionSchema) -> bool:
    if schema.document_type == "auto_table":
        return True
    return len(schema.columns) == 1 and schema.columns[0].key.lower() == "auto"


async def _run_pipeline(
    *,
    data: bytes,
    filename: str,
    schema: ExtractionSchema,
    password: str | None,
    page_range: str | None,
    date_format: str,
    mode: Literal["auto", "summary", "table"],
    client_ip: str,
    request_id: str,
) -> tuple[ExtractSuccessResponse, list[str], int, int]:
    settings = get_settings()
    limiter = _get_limiter()
    tool_calls: list[str] = []
    tokens_used = 0
    retry_count = 0
    ai_used = False
    ai_skipped_reason: str | None = None
    ai_available = _is_ai_available(settings)
    active_provider = settings.ai_provider if ai_available else None

    # Gatekeeper checks in RAM
    enforce_file_size(data, settings.max_file_size_mb)
    file_kind = detect_supported_file_kind(data, filename)

    auto_table_requested = _is_auto_table_schema(schema)
    try_table = mode == "table" or (
        mode == "auto" and (schema.document_type in ("bank_statement", "auto_table") or auto_table_requested)
    )

    # ------------------------------------------------------------------
    # TABLE MODE: Python extracts ALL rows verbatim (30/50/100+ rows).
    # AI is ONLY called as a tiny 3-row header mapper if Python fails.
    # ------------------------------------------------------------------
    if try_table:
        tool_calls.append("extract_tables_from_document")
        table_res = await asyncio.to_thread(
            extract_tables_from_document,
            data,
            file_kind,
            password,
            page_range,
            settings.max_pages,
            settings.max_table_rows,
            schema.columns,
        )

        if table_res.rows and table_res.header:
            tool_calls.append(f"table_method:{table_res.method}")
            if auto_table_requested:
                effective_cols = await asyncio.to_thread(
                    infer_auto_columns, table_res.header, table_res.rows
                )
                mapping = {c.key: idx for idx, c in enumerate(effective_cols)}
                split_amount_idx = None
                ai_skipped_reason = "python_table_solved"
            else:
                effective_cols = schema.columns
                mapping, unmapped, split_amount_idx = map_table_columns_python(
                    table_res.header, effective_cols
                )
                if not unmapped:
                    ai_skipped_reason = "python_table_solved"
                elif not ai_available:
                    ai_skipped_reason = "ai_not_configured"
                else:
                    allowed_ai, cap_reason = limiter.can_use_ai(client_ip)
                    if not allowed_ai:
                        ai_skipped_reason = cap_reason
                    else:
                        tool_calls.append("map_table_columns_ai")
                        limiter.record_ai_call(client_ip)
                        ai_map, t_used = await map_table_columns_ai(
                            table_res.header,
                            table_res.rows[:3],
                            unmapped,
                            settings,
                        )
                        limiter.record_ai_tokens(t_used)
                        tokens_used += t_used
                        ai_used = True
                        mapping.update(ai_map)

            rows = await asyncio.to_thread(
                build_table_rows,
                table_res.rows,
                effective_cols,
                mapping,
                split_amount_idx,
                date_format,
            )
            if rows:
                tool_calls.append("verify_bank_balances")
                balance_mismatches = verify_bank_balances(rows, effective_cols)
                missing_count = sum(
                    1 for r in rows for c in effective_cols if r.get(c.key) is None
                )
                response = ExtractSuccessResponse(
                    meta=ExtractMeta(
                        request_id=request_id,
                        file_name=filename or "document",
                        pages_processed=table_res.pages_processed,
                        missing_fields_count=missing_count,
                        ai_used=ai_used,
                        ai_provider=active_provider if ai_used else None,
                        ai_skipped_reason=ai_skipped_reason if not ai_used else None,
                        mode="table",
                        total_rows=len(rows),
                        rows_truncated=table_res.truncated,
                        balance_mismatches=balance_mismatches,
                        storage_note="File processed in RAM only and discarded.",
                    ),
                    columns=[ColumnOut(key=c.key, label=c.label, type=c.type) for c in effective_cols],
                    rows=rows,
                )
                return response, tool_calls, tokens_used, retry_count

        if mode == "table":
            raise AppError(
                422,
                "NO_TABLE_FOUND",
                "No structured table rows were detected on the selected pages. Try Summary mode instead.",
            )

    # ------------------------------------------------------------------
    # SUMMARY MODE: Tool 1 -> (optional multi-record shortcut) -> Tool 2
    #               -> conditional Tool 3 (AI) -> Tool 4 (+ max 1 retry)
    # ------------------------------------------------------------------
    tool_calls.append("inspect_document_structure")
    pages = await asyncio.to_thread(
        inspect_document_structure,
        data,
        file_kind,
        password,
        page_range,
        settings.max_pages,
    )

    rows: list[dict] = []
    allow_multi_record_shortcut = schema.document_type != "bank_statement"

    if allow_multi_record_shortcut and len(pages) > 1:
        per_page_results: list[tuple[int, dict, list]] = []
        for p in pages:
            p_found, p_missing = extract_with_regex([p], schema.columns)
            per_page_results.append((p.page, p_found, p_missing))

        matched_pages = sum(1 for _, pf, _ in per_page_results if pf)
        if matched_pages >= 2:
            tool_calls.append("extract_with_regex")
            tool_calls.append("validate_and_reconcile")
            ai_skipped_reason = "multi_record_shortcut"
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

    if not rows:
        tool_calls.append("extract_with_regex")
        found_values, missing_columns = extract_with_regex(pages, schema.columns)

        if not missing_columns:
            ai_skipped_reason = "regex_solved"
        elif not ai_available:
            ai_skipped_reason = "ai_not_configured"
        else:
            allowed_ai, cap_reason = limiter.can_use_ai(client_ip)
            if not allowed_ai:
                ai_skipped_reason = cap_reason
            else:
                tool_calls.append("extract_semantic_fields")
                limiter.record_ai_call(client_ip)
                ai_values, t_used = await extract_semantic_fields(pages, missing_columns, settings)
                limiter.record_ai_tokens(t_used)
                tokens_used += t_used
                ai_used = True
                for col in missing_columns:
                    if col.key in ai_values:
                        found_values[col.key] = ai_values[col.key]

        tool_calls.append("validate_and_reconcile")
        row, issues = validate_and_reconcile(
            found_values, schema.columns, pages, date_format=date_format
        )

        if issues and ai_used:
            allowed_retry, _ = limiter.can_use_ai(client_ip)
            if allowed_retry:
                bad_cols = [c for c in schema.columns if any(i.startswith(f"{c.key}:") for i in issues)]
                if bad_cols:
                    retry_count = 1
                    tool_calls.append("extract_semantic_fields_retry")
                    limiter.record_ai_call(client_ip)
                    retry_values, t_used = await extract_semantic_fields(
                        pages,
                        bad_cols,
                        settings,
                        error_feedback="; ".join(issues),
                    )
                    limiter.record_ai_tokens(t_used)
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
            ai_provider=active_provider if ai_used else None,
            ai_skipped_reason=ai_skipped_reason if not ai_used else None,
            mode="summary",
            total_rows=len(rows),
            rows_truncated=False,
            balance_mismatches=0,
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
    mode: str = Form(default="auto"),
) -> ExtractSuccessResponse:
    settings = get_settings()
    request_id = f"req_{uuid.uuid4().hex[:8]}"
    start = time.perf_counter()
    tool_calls: list[str] = []
    tokens_used = 0
    retry_count = 0
    pages_processed = 0
    error_code: str | None = None
    error_type: str | None = None
    data: bytes | None = None

    try:
        # Enforce global daily, per-IP daily, and per-IP/minute caps BEFORE reading file bytes
        client_ip = _get_client_ip(request, settings)
        allowed, limit_msg = _get_limiter().check_and_increment_extraction(client_ip)
        if not allowed:
            raise AppError(
                429,
                "RATE_LIMIT_EXCEEDED",
                limit_msg or "Rate limit exceeded. Please try again later.",
            )

        # Validate mode parameter
        normalized_mode: Literal["auto", "summary", "table"]
        if mode in ("auto", "summary", "table"):
            normalized_mode = mode  # type: ignore[assignment]
        else:
            raise AppError(
                400,
                "INVALID_MODE",
                "Mode must be one of: 'auto', 'summary', or 'table'.",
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

        # Acquire concurrency slot to protect container RAM under simultaneous uploads
        sem = _get_semaphore()
        try:
            await asyncio.wait_for(sem.acquire(), timeout=2.0)
        except asyncio.TimeoutError:
            raise AppError(
                429,
                "SERVER_BUSY",
                "Server is currently processing other documents. Please retry in a few seconds.",
            )

        try:
            # Read file bytes strictly into RAM with hard chunked ceiling (prevents OOM)
            data = await _read_upload_limited(file, settings.max_file_size_mb)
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
                        mode=normalized_mode,
                        client_ip=client_ip,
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
                    f"Request took longer than {settings.request_timeout_seconds} seconds. Try selecting a smaller page range or fewer columns.",
                )
        finally:
            sem.release()
            if data is not None:
                del data

    except AppError as exc:
        error_code = exc.code
        raise
    except Exception as exc:
        # Record only the exception class name (never message/content) for safe debugging.
        error_code = "EXTRACTION_FAILED"
        error_type = type(exc).__name__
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
            error_type=error_type,
        )
