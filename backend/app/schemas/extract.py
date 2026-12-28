from typing import Any, Literal

from pydantic import BaseModel, Field


class ColumnDef(BaseModel):
    key: str = Field(min_length=1, max_length=64)
    label: str = Field(min_length=1, max_length=80)
    type: Literal["text", "number", "date"] = "text"
    hint: str | None = Field(default=None, max_length=200)


class ExtractionSchema(BaseModel):
    document_type: str = Field(default="custom", min_length=1, max_length=64)
    columns: list[ColumnDef] = Field(min_length=1, max_length=40)


class ExtractMeta(BaseModel):
    request_id: str
    file_name: str
    pages_processed: int
    missing_fields_count: int
    ai_used: bool
    ai_provider: str | None = None
    ai_skipped_reason: str | None = None
    mode: Literal["summary", "table"] = "summary"
    total_rows: int = 0
    rows_truncated: bool = False
    balance_mismatches: int = 0
    storage_note: str = "File processed in RAM only and discarded."


class ColumnOut(BaseModel):
    key: str
    label: str
    type: Literal["text", "number", "date"]


class ExtractSuccessResponse(BaseModel):
    status: Literal["success"] = "success"
    meta: ExtractMeta
    columns: list[ColumnOut]
    rows: list[dict[str, Any]]
