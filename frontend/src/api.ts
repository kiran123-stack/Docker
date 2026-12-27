export type ColumnType = "text" | "number" | "date";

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
  storage_note: string;
}

export type ExtractedRow = {
  _row_id: number;
  _page: number;
  [key: string]: string | number | null;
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

export async function extractDocument(params: {
  file: File;
  documentType: string;
  columns: ColumnDef[];
  password?: string;
  pageRange?: string;
  dateFormat: "DD/MM/YYYY" | "MM/DD/YYYY";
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

  const res = await fetch("/v1/extract", {
    method: "POST",
    body: form,
  });

  const body = (await res.json()) as ExtractSuccessResponse | ApiErrorPayload;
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
