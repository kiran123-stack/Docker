export type ColumnType = "text" | "number" | "date";
export type ExtractMode = "auto" | "summary" | "table";

export interface ColumnDef {
  key: string;
  label: string;
  type: ColumnType;
  hint?: string;
}

export interface ExtractMeta {
  request_id: string;
  file_name: string;
  pages_processed: number;
  missing_fields_count: number;
  ai_used: boolean;
  ai_provider?: string | null;
  ai_skipped_reason?: string | null;
  mode?: "summary" | "table";
  total_rows?: number;
  rows_truncated?: boolean;
  balance_mismatches?: number;
  storage_note: string;
}

export type ExtractedRow = {
  _row_id: number;
  _page: number;
  _balance_check?: "ok" | "mismatch";
  [key: string]: string | number | null | undefined;
};

export interface ExtractSuccessResponse {
  status: "success";
  meta: ExtractMeta;
  columns: ColumnDef[];
  rows: ExtractedRow[];
}

export interface ApiErrorPayload {
  status: "error";
  error: {
    code: string;
    message: string;
    details: Record<string, unknown>;
  };
}

export class ApiError extends Error {
  httpStatus: number;
  code: string;
  details: Record<string, unknown>;

  constructor(httpStatus: number, code: string, message: string, details: Record<string, unknown> = {}) {
    super(message);
    this.httpStatus = httpStatus;
    this.code = code;
    this.details = details;
  }
}

const API_BASE = (import.meta.env.VITE_API_BASE_URL || "").replace(/\/+$/, "");

export async function extractDocument(params: {
  file: File;
  documentType: string;
  columns: ColumnDef[];
  password?: string;
  pageRange?: string;
  dateFormat: "DD/MM/YYYY" | "MM/DD/YYYY";
  mode?: ExtractMode;
}): Promise<ExtractSuccessResponse> {
  const form = new FormData();
  form.append("file", params.file);
  form.append(
    "schema",
    JSON.stringify({
      document_type: params.documentType,
      columns: params.columns,
    })
  );
  if (params.password) form.append("password", params.password);
  if (params.pageRange) form.append("page_range", params.pageRange);
  form.append("date_format", params.dateFormat);
  form.append("mode", params.mode || "auto");

  const res = await fetch(`${API_BASE}/v1/extract`, {
    method: "POST",
    body: form,
  });

  // Safely parse JSON: if a hosting proxy returns an HTML 502/504 error page,
  // throw a clear ApiError with the HTTP status instead of a confusing JSON SyntaxError.
  let body: ExtractSuccessResponse | ApiErrorPayload;
  try {
    body = (await res.json()) as ExtractSuccessResponse | ApiErrorPayload;
  } catch {
    throw new ApiError(
      res.status,
      res.status === 504 ? "PROCESSING_TIMEOUT" : "BAD_SERVER_RESPONSE",
      `Server returned an unreadable response (HTTP ${res.status}). If the backend is waking up, please retry in a few seconds.`
    );
  }

  if (!res.ok || body.status === "error") {
    const err = (body as ApiErrorPayload).error;
    throw new ApiError(
      res.status,
      err?.code || "EXTRACTION_FAILED",
      err?.message || "Extraction failed.",
      err?.details || {}
    );
  }
  return body as ExtractSuccessResponse;
}
