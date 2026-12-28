import json
import logging
from datetime import datetime, timezone
from typing import Any

_logger = logging.getLogger("doc_extractor.audit")


def log_extraction_event(
    *,
    request_id: str,
    latency_ms: int,
    pages_processed: int = 0,
    tool_calls_used: list[str] | None = None,
    tokens_used: int = 0,
    retry_count: int = 0,
    error_code: str | None = None,
    error_type: str | None = None,
) -> None:
    """Emit PII-safe JSON structured log.

    NEVER logs file contents, filenames, passwords, emails, or extracted values.
    Only `error_type` (the Python exception class name, e.g. 'ValueError') is
    recorded on unexpected 500s so you can spot the bug class quickly without
    leaking any user data.
    """
    record: dict[str, Any] = {
        "ts": datetime.now(timezone.utc).isoformat(),
        "request_id": request_id,
        "latency_ms": latency_ms,
        "pages_processed": pages_processed,
        "tool_calls_used": tool_calls_used or [],
        "tokens_used": tokens_used,
        "retry_count": retry_count,
        "error_code": error_code,
        "error_type": error_type,
    }
    _logger.info(json.dumps(record))
