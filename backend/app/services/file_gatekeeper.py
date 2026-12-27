from __future__ import annotations

import io
import re
import zipfile
from typing import Literal

from app.core.errors import AppError

FileKind = Literal["pdf", "docx", "txt"]


def detect_supported_file_kind(data: bytes, filename: str) -> FileKind:
    """Validate real file headers / content in RAM. Never trust extension alone.

    Allowed: digital PDF, DOCX, TXT. Rejects images (JPG/PNG/etc.) and fakes.
    """
    if not data:
        raise AppError(400, "CORRUPT_FILE", "The uploaded file is empty.")

    # PDF magic header
    if data.startswith(b"%PDF-"):
        return "pdf"

    # Reject common binary image/archive formats explicitly
    if (
        data.startswith(b"\x89PNG\r\n\x1a\n")
        or data.startswith(b"\xff\xd8\xff")
        or (len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WEBP")
    ):
        raise AppError(
            415,
            "UNSUPPORTED_FILE_TYPE",
            "Only digital text-based PDF, DOCX, and TXT files are supported. Scanned images are not supported.",
        )

    # DOCX is a ZIP containing word/document.xml
    if data.startswith(b"PK\x03\x04"):
        try:
            with zipfile.ZipFile(io.BytesIO(data)) as zf:
                if "word/document.xml" in zf.namelist():
                    return "docx"
        except zipfile.BadZipFile:
            raise AppError(400, "CORRUPT_FILE", "The uploaded DOCX file appears to be corrupted.")
        raise AppError(
            415,
            "UNSUPPORTED_FILE_TYPE",
            "Only digital text-based PDF, DOCX, and TXT files are supported.",
        )

    # TXT: must end with .txt (or text-like) and decode cleanly as UTF-8 without null bytes
    if b"\x00" not in data[:4096]:
        ext = (filename or "").lower().rsplit(".", 1)[-1] if "." in (filename or "") else ""
        if ext == "txt":
            try:
                data.decode("utf-8-sig")
                return "txt"
            except UnicodeDecodeError:
                raise AppError(400, "CORRUPT_FILE", "TXT file must be valid UTF-8 encoded text.")

    raise AppError(
        415,
        "UNSUPPORTED_FILE_TYPE",
        "Unsupported or invalid file format. Please upload a valid PDF, DOCX, or TXT file.",
    )


def enforce_file_size(data: bytes, max_mb: int) -> None:
    if len(data) > max_mb * 1024 * 1024:
        raise AppError(
            413,
            "FILE_TOO_LARGE",
            f"File exceeds the maximum allowed size of {max_mb} MB.",
            {"max_file_size_mb": max_mb},
        )


def parse_page_range(page_range: str, total_pages: int, max_pages: int) -> list[int]:
    """Parse 1-based page range string like '1-5' or '1,3,4'.

    Returns sorted unique 1-based page numbers.
    """
    cleaned = page_range.strip()
    if not cleaned:
        raise AppError(400, "INVALID_PAGE_RANGE", "Page range cannot be empty.")

    pages: set[int] = set()
    for part in cleaned.split(","):
        token = part.strip()
        if not token:
            raise AppError(400, "INVALID_PAGE_RANGE", f"Invalid page range: '{page_range}'.")

        if "-" in token:
            bounds = token.split("-")
            if len(bounds) != 2 or not bounds[0].strip().isdigit() or not bounds[1].strip().isdigit():
                raise AppError(400, "INVALID_PAGE_RANGE", f"Invalid page range segment: '{token}'.")
            start, end = int(bounds[0].strip()), int(bounds[1].strip())
            if start < 1 or end < 1 or start > end or end > total_pages:
                raise AppError(
                    400,
                    "INVALID_PAGE_RANGE",
                    f"Page range '{token}' is invalid for a {total_pages}-page document.",
                    {"total_pages": total_pages},
                )
            pages.update(range(start, end + 1))
        elif re.fullmatch(r"\d+", token):
            num = int(token)
            if num < 1 or num > total_pages:
                raise AppError(
                    400,
                    "INVALID_PAGE_RANGE",
                    f"Page {num} is out of bounds for a {total_pages}-page document.",
                    {"total_pages": total_pages},
                )
            pages.add(num)
        else:
            raise AppError(400, "INVALID_PAGE_RANGE", f"Invalid page range segment: '{token}'.")

    selected = sorted(pages)
    if len(selected) > max_pages:
        raise AppError(
            422,
            "PAGE_LIMIT_EXCEEDED",
            f"Selected range has {len(selected)} pages, exceeding the limit of {max_pages} pages.",
            {"total_pages": total_pages, "max_pages": max_pages},
        )
    return selected
