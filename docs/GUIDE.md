# DocExtract v2 (GridFold) — Complete Architecture, AI Flow, Decisions & Usage Guide

> **Note on naming:** The UI displays the brand name **GridFold**, while the API, tests, and repository docs refer to **DocExtract v2** (`doc-extractor-api`). They are the same application.

This guide explains:
1. **What the AI is actually doing and how it works** under the hood
2. **Why this design is strong** (privacy, cost, reliability, security)
3. **Why every technical decision was made** (ADRs + code-level trade-offs + honest quirks)
4. **How to run, configure, use, test, and deploy it**

Related documents: [PRD.md](../PRD.md) · [README.md](../README.md) · [ADR 001](adr/001-ram-only-zero-storage.md) · [ADR 002](adr/002-hybrid-regex-ai-routing.md) · [ADR 003](adr/003-inline-worker-over-celery.md)

---

## 1. What the AI Is Doing and How It Works

### The short version

- **AI is NOT a chatbot here** and **does NOT summarize or rewrite your document**.
- **AI is OFF by default** (`AI_PROVIDER=none` in [config.py](../backend/app/core/config.py)). Without an API key, the app still runs cleanly using deterministic Python parsing and regex.
- **Even when AI is enabled (Gemini or Groq), it is NOT called on every document or every column.** Python extracts everything predictable first; the AI is only called as a targeted fallback for **remaining missing or custom/messy columns**.
- **All AI outputs are untrusted until validated.** Python coerces numbers and dates, keeps missing values as `null`, and allows **at most 1 self-correction retry** for fields that fail type parsing.

### End-to-end extraction pipeline

Implemented in [extract.py](../backend/app/api/extract.py) and [agent_tools.py](../backend/app/services/agent_tools.py):

```mermaid
flowchart TD
    A["POST /v1/extract (multipart/form-data)"] --> B["Per-IP daily limit check (default 5/day UTC)"]
    B --> C["Validate schema JSON (Pydantic: 1-40 columns)"]
    C --> D["Read file bytes into RAM only (never disk)"]
    D --> E["Gatekeeper: size <= 10 MB & magic-byte header check"]
    E --> F["Tool 1: inspect_document_structure() (Pure Python, RAM)"]
    F --> G{"Multi-page PDF/TXT with >=2 pages matching regex independently?"}
    G -- "Yes (Multi-record shortcut)" --> H["Emit 1 row per matching page; run Tool 4; SKIP AI"]
    G -- "No (Single combined document)" --> I["Tool 2: extract_with_regex() (Pure Python, $0)"]
    I --> J{"Missing cols AND AI configured AND under global daily AI cap?"}
    J -- "Yes" --> K["Tool 3: extract_semantic_fields() (Gemini/Groq JSON mode, 15s timeout)"]
    J -- "No" --> L["Tool 4: validate_and_reconcile()"]
    K --> L
    L --> M{"Type errors AND AI was used AND under global daily AI cap?"}
    M -- "Yes (max 1 retry)" --> N["Tool 3 Retry: only failing columns + error feedback"]
    N --> O["Tool 4: validate_and_reconcile() again"]
    M -- "No" --> P["Return JSON response (unparsed fields stay null)"]
    O --> P
    H --> P
    P --> Q["finally: del data + emit PII-safe JSON audit log"]
```

### Step-by-step: what each tool actually does

#### Gatekeeper (Pure Python, RAM-only) — [file_gatekeeper.py](../backend/app/services/file_gatekeeper.py)
1. Rejects files larger than `MAX_FILE_SIZE_MB` (default **10 MB**) → `413 FILE_TOO_LARGE`.
2. Inspects real **file bytes / magic headers** instead of trusting file extensions:
   - `%PDF-` → `pdf`
   - PNG (`\x89PNG\r\n\x1a\n`), JPEG (`\xff\xd8\xff`), WebP (`RIFF...WEBP`) → rejected with `415 UNSUPPORTED_FILE_TYPE`
   - ZIP (`PK\x03\x04`) containing `word/document.xml` → `docx` (corrupt ZIP → `400 CORRUPT_FILE`; other ZIPs → `415`)
   - `.txt` extension with no null bytes in the first 4 KB and valid `utf-8-sig` → `txt`
   - Empty file → `400 CORRUPT_FILE`

#### Tool 1 — `inspect_document_structure()` (Pure Python, $0, 0 AI)
- **PDF:** Opened in memory with `pymupdf.open(stream=data, filetype="pdf")`.
  - Encrypted without password → `401 PASSWORD_REQUIRED`.
  - Wrong password → `401 INVALID_PASSWORD`.
  - Page count > `MAX_PAGES` (default **15**) with no `page_range` → `422 PAGE_LIMIT_EXCEEDED` (includes `details.total_pages`).
  - Validates `page_range` (e.g., `"1-5"` or `"1,3,4"`).
  - Collapses repeated whitespace per line.
  - Detects first lines repeated on 2+ pages (via `Counter`) and strips them from pages 2+ to cut header clutter and token waste.
  - Always calls `doc.close()` in a `finally` block.
- **DOCX:** Opened in memory via `DocxDocument(io.BytesIO(data))`. Extracts non-empty paragraphs and table rows (joining cells with ` | `) as page `1`.
- **TXT:** Decodes `utf-8-sig`, cleans whitespace, and chunks lines into virtual **60-line pages** so `max_pages` and `page_range` work consistently.
- **No text check:** If the combined extracted text is empty (e.g., a scanned photo wrapped inside a PDF) → `422 NO_EXTRACTABLE_TEXT`.

#### Tool 2 — `extract_with_regex()` (Pure Python, $0, 0 AI)
Checks each requested column by matching lowercase `"{col.key} {col.label}"`:

| If column name/key contains... | Deterministic rule used |
| --- | --- |
| `email` | `_EMAIL_RE` (`name@domain.tld`) |
| `phone`, `mobile`, or `contact` | `_PHONE_RE` (requires at least 10 digits) |
| `url`, `website`, `github`, or `linkedin` | `_URL_RE` (`http://` or `https://...`) |
| `gst` | `_GST_RE` (15-character Indian GSTIN format) |
| `pan` | `_PAN_RE` (10-character Indian PAN format) |
| Anything else | `_match_label_kv()`: line-start match for `<label or key> (# / no.)? : or - <value>` |

- Every column matched here is **removed from `missing_columns`** and **never sent to the AI**.
- **Multi-record shortcut ([extract.py](../backend/app/api/extract.py#L83-L106)):** When `len(pages) > 1`, Tool 2 runs on each page individually. If **2 or more pages** independently match at least one column, the backend emits **one row per matching page** (each tagged with its exact `_page`) and **skips Tool 3 (AI)** completely.

#### Tool 3 — `extract_semantic_fields()` (Optional AI — Gemini or Groq)
Tool 3 only executes when **all four** conditions are true:
1. It did not take the multi-record PDF shortcut.
2. `missing_columns` is non-empty (Tool 2 left at least one column unfilled).
3. `AI_PROVIDER` is `"gemini"` with `GEMINI_API_KEY` set, or `"groq"` with `GROQ_API_KEY` set.
4. `limiter.can_use_ai()` is true (`_ai_count < GLOBAL_AI_DAILY_CAP`, default **100 calls/day UTC**).

What it sends (using `httpx.AsyncClient(timeout=15.0)`):
- **Only the missing column definitions** (`key`, `label`, `type`, `hint`) — not columns already solved by regex.
- **Cleaned document text** prefixed with `--- PAGE N ---` markers, capped at **28,000 characters** (`joined_text[:28000]`).
- **System instructions:**
  - Extract **only** the requested columns from the provided document text.
  - Return a single JSON object whose keys match every requested column `key`.
  - If a value is not clearly present in the text, return `null`. **Never invent values.**
  - For `type="number"`, return a plain number without currency symbols.
  - For `type="date"`, return `YYYY-MM-DD` when possible.
- **Determinism & structured output:**
  - `temperature: 0.0`
  - **Gemini:** `POST https://generativelanguage.googleapis.com/v1beta/models/{GEMINI_MODEL}:generateContent` with `responseMimeType: "application/json"` and `x-goog-api-key` header.
  - **Groq:** `POST https://api.groq.com/openai/v1/chat/completions` with `response_format: {"type": "json_object"}` and `Authorization: Bearer ...` header.
- **Accounting:** Calls `limiter.record_ai_call()` before sending the request and reads `totalTokenCount` (Gemini) or `total_tokens` (Groq) strictly for the PII-safe audit log.

#### Tool 4 — `validate_and_reconcile()` (Pure Python + max 1 bounded AI retry)
- Builds a strict row dictionary containing `_row_id`, `_page`, and **every requested column key** (missing values become `None` / `null` so spreadsheet columns never shift).
- **Number coercion (`_coerce_number`):** Strips commas and anything outside `[\d.\-]` (such as `₹` or `$`), then parses to `float`. Failure records an issue string.
- **Date coercion (`_coerce_date`):** Attempts 9 date patterns (`%Y-%m-%d`, `%d/%m/%Y`, `%d-%m-%Y`, `%m/%d/%Y`, `%m-%d-%Y`, `%d %b %Y`, `%d %B %Y`, `%b %d, %Y`, `%B %d, %Y`) and outputs either `DD/MM/YYYY` (default) or `MM/DD/YYYY`. Failure records an issue string.
- **Text fields:** Trimmed string, or `null` if empty.
- **Source page badge (`_detect_source_page`):** Case-insensitive substring lookup across extracted pages to find the first page containing the matched value (defaults to the first selected page).
- **Bounded self-correction retry (max 1):**
  - If `issues` is non-empty **and** `ai_used` is true **and** `limiter.can_use_ai()` is true:
  - Filters down to **only the failing columns (`bad_cols`)**.
  - Calls `extract_semantic_fields()` **once** with `error_feedback` listing the exact validation errors.
  - Increments `retry_count = 1` and counts as **1 additional call** against `GLOBAL_AI_DAILY_CAP`.
  - Runs `validate_and_reconcile()` again. Anything still invalid becomes `null` for the user to fix in the Review Table.

### Concrete example: hybrid routing in action

Suppose you upload an invoice PDF and request 5 columns:

| Column | Type | Likely handled by | AI tokens spent? |
| --- | --- | --- | --- |
| `email` | `text` | Tool 2 (`_EMAIL_RE`) | No ($0) |
| `gst_number` | `text` | Tool 2 (`_GST_RE`) | No ($0) |
| `invoice_number` | `text` | Tool 2 (`Invoice Number: ...`) | No ($0) |
| `vendor_name` | `text` | Tool 2 if labeled, else Tool 3 (AI) | Only if unlabeled |
| `total_amount` | `number` | Tool 2 if labeled, else Tool 3 (AI), then Tool 4 strips `₹`/`,` → `14500.5` | Only if unlabeled |

### What happens when AI is disabled or capped?
- If `AI_PROVIDER=none`, the API key is missing, or `GLOBAL_AI_DAILY_CAP` is reached:
  - Tools 1, 2, and 4 still execute normally.
  - Unmatched fields are returned as `null` (shown as `— Not found` in the UI).
  - `meta.ai_used` is `false`.
  - No external LLM request is made.

---

## 2. Why This Project Is Good

### Privacy & security by construction
- **Zero persistent storage:** No database, no S3, no login, no server-side temp files (`io.BytesIO` / `pymupdf` byte streams only). `del data` releases the buffer reference immediately in `finally`.
- **Real file verification:** Magic-byte validation prevents disguised files (e.g., an executable or image renamed to `.pdf`).
- **Spreadsheet formula-injection protection:** Before exporting `.csv` or `.xlsx`, [export.ts](../frontend/src/utils/export.ts) prefixes any string cell starting with `=`, `+`, `-`, or `@` with a single quote (`'`), blocking Excel macro/formula injection attacks.
- **PII-safe observability:** [logging_utils.py](../backend/app/core/logging_utils.py) writes structured JSON containing only `ts`, `request_id`, `latency_ms`, `pages_processed`, `tool_calls_used`, `tokens_used`, `retry_count`, and `error_code` — **never** filenames, document text, passwords, emails, or extracted values.
- **Safe error boundary:** Unexpected exceptions return a generic `500 EXTRACTION_FAILED` JSON envelope with zero stack traces leaked to users.
- **Transient browser state only:** Active review edits live in `sessionStorage` (never `localStorage`), warn before tab close, and wipe automatically on download, reset, or tab close.

### Built for $0 launch cost
- Regex-first extraction avoids paying tokens for emails, phones, URLs, GST/PAN, and clean key-value lines.
- Multi-record PDF shortcut avoids AI completely when multiple pages already match regex.
- Hard guardrails protect free-tier quotas: `10 MB` max file, `15 pages` max per run, `5 docs/IP/day`, `100 AI calls/day UTC`, `25s` total timeout, `15s` AI HTTP timeout, `28,000` char AI input cap.
- Runs as a single lightweight Docker container (`backend/Dockerfile`) plus static frontend assets — fits free-tier hosts (e.g., Vercel + Render/Railway).

### Practical, spreadsheet-ready outputs
- **No shifted columns:** Every requested column key is always present (`null` when missing).
- **Real numeric values in `.xlsx`:** Currency symbols and commas are stripped server-side so Excel formulas (`SUM`, `AVERAGE`) work immediately.
- **Excel-safe `.csv`:** Includes a UTF-8 BOM (`\uFEFF`) and proper RFC-style quoting/escaping.
- **Human-in-the-loop Review Table:** Every cell is click-to-edit, rows can be deleted, missing cells are highlighted with `— Not found`, each row carries a page badge (`p. N`), and CSV/JSON can be previewed before downloading.

### Clean, maintainable codebase
- Strict PRD v2 contract shared by frontend (`api.ts`), backend (`schemas/extract.py`), and tests (`test_prd_v2.py`).
- No Redis, Celery, ORM, or auth boilerplate to maintain for MVP scale.
- Short, explicit ADRs documenting core architectural trade-offs.

---

## 3. Why Every Decision Was Made

| Decision | Where | Why it was made | Main trade-off |
| --- | --- | --- | --- |
| **RAM-only, zero storage** | [ADR 001](adr/001-ram-only-zero-storage.md), `extract.py` | Sensitive docs (invoices, resumes, statements) create breach liability, retention overhead, and DB cost. | No accounts, history, or cross-device recovery. |
| **Hybrid Regex + AI routing** | [ADR 002](adr/002-hybrid-regex-ai-routing.md), `agent_tools.py` | Calling an LLM for everything wastes free quota, slows responses, and risks hallucinating predictable IDs. | Regex rules rely on column names/keywords (`email`, `gst`, etc.) and clean `label: value` syntax. |
| **Inline async worker over Celery/Redis** | [ADR 003](adr/003-inline-worker-over-celery.md), `extract.py` | Single-document runs (<15 pages, <25s timeout) don't need Redis or worker fleets; keeps hosting at $0. | Not suited for giant multi-document batch queues without adding a worker later. |
| **No OCR / reject scanned images** | `file_gatekeeper.py`, `agent_tools.py` | OCR adds heavy dependencies, CPU/RAM pressure, slow runtimes, and lower accuracy on free tiers. | Users with image-only PDFs/photos receive `415` or `422 NO_EXTRACTABLE_TEXT`. |
| **Magic-byte file validation** | `file_gatekeeper.py` | Extensions are trivially spoofed; checking `%PDF-`, image signatures, and `word/document.xml` rejects junk early. | Only genuine digital PDF, DOCX, and UTF-8 TXT files pass. |
| **PyMuPDF (`pymupdf`) + `python-docx` in RAM** | `agent_tools.py`, `requirements.txt` | Fast, reliable in-memory stream parsing (`stream=data`, `io.BytesIO`) without writing temp files to disk. | Slightly larger wheel than pure-Python parsers, worth it for speed and encrypted-PDF handling. |
| **Two-step inline PDF password unlock** | `agent_tools.py`, `App.tsx` | Returns `401 PASSWORD_REQUIRED` / `INVALID_PASSWORD` so the UI keeps the selected file and columns intact and retries purely in RAM. | Password is sent over the request each attempt (safe over HTTPS in prod; never stored or logged). |
| **Page limit + `PageRangeCard` picker** | `file_gatekeeper.py`, `PageRangeCard.tsx` | Returns `422 PAGE_LIMIT_EXCEEDED` with `details.total_pages` so users can choose up to 15 pages instead of crashing or blowing token limits. | Large PDFs must be extracted in chunks. |
| **Virtual 60-line pages for `.txt`** | `agent_tools.py` | Prevents massive `.txt` files from bypassing `max_pages` and lets `page_range` work uniformly. | Page numbers on `.txt` files are virtual chunks, not physical printed pages. |
| **Repeated first-line header removal** | `agent_tools.py` | Multi-page PDFs repeat headers on pages 2+, wasting AI tokens and adding noise. | Only deduplicates exact repeated first lines (`lines[0]`). |
| **Multi-record PDF regex shortcut** | `extract.py` | Allows PDFs where each page is its own record (e.g., bundled invoices/statements) to return 1 row per page with exact `_page` badges at $0 AI cost. | Skips AI on those pages even if some requested columns are missing (see Known Quirks). |
| **JSON-mode LLM + `temperature=0.0` + 28k char cap** | `agent_tools.py` | Minimizes hallucination, guarantees parseable JSON, and caps prompt cost/latency. | Text beyond 28,000 characters is truncated when sent to the AI. |
| **Bounded retry (`max = 1`) with error feedback** | `extract.py`, `agent_tools.py` | Fixes occasional malformed AI outputs (e.g., `"₹14k"` in a number field) without risking infinite loops or runaway token spend. | Retry counts as a second AI call toward `GLOBAL_AI_DAILY_CAP`. |
| **Keep every column key (`null` if missing)** | `agent_tools.py`, `export.ts` | Guarantees columns never shift left/right in CSV or Excel exports. | Users see `— Not found` placeholders to fill manually if missing. |
| **Strip currency & coerce dates in Tool 4** | `agent_tools.py` | Raw strings like `"₹14,500.50"` break Excel math; converting to `float` and standardizing dates makes exports immediately usable. | Only the 9 configured date formats are parsed automatically. |
| **In-memory UTC `DailyRateLimiter`** | `rate_limit.py` | Enforces `5/IP/day` and `100 AI/day` with zero DB/Redis infrastructure. | State resets on restart and is per worker process. |
| **Timeouts: 25s total / 15s AI HTTP** | `extract.py`, `agent_tools.py` | Prevents hung requests from tying up free-tier single-container RAM and gives a clear `504 PROCESSING_TIMEOUT`. | Very slow upstream AI responses time out cleanly instead of hanging. |
| **Strict CORS (`allow_credentials=False`)** | `main.py`, `config.py` | No cookies/auth exist; locking `allow_origins` prevents arbitrary third-party websites from calling your free-tier API quota. | Must update `CORS_ORIGINS` to your exact frontend URL in production. |
| **PII-safe JSON audit logs** | `logging_utils.py` | Enables debugging latency, retries, and token spend while honoring zero-data-retention privacy. | You cannot inspect original document content from server logs. |
| **`sessionStorage` + `beforeunload` + instant wipe** | `App.tsx` | Protects edits against accidental refresh while ensuring closing the tab or downloading clears data completely (never `localStorage`). | If you close the tab before downloading, unsaved edits are gone by design. |
| **Client-side exports (SheetJS + Blob API)** | `export.ts` | Offloads `.xlsx`/`.csv`/`.json` generation to the browser (less server CPU/RAM, zero server export files) and revokes Blob URLs immediately. | Very large tables rely on browser memory (acceptable at <=15 pages). |
| **Formula-injection sanitization (`'`)** | `export.ts` | Neutralizes CSV/Excel cells starting with `=`, `+`, `-`, or `@` before generating files. | Legitimate text strings starting with `-` or `+` (e.g., `+91 987...`) receive a leading `'` in CSV/XLSX (Excel hides the leading apostrophe when displayed as text). |
| **Vite `/v1` proxy in dev** | `vite.config.ts`, `api.ts` | Lets the frontend call relative `/v1/extract` cleanly in local dev without hardcoding hosts. | In production, route `/v1` via reverse proxy/rewrites or update the API base URL. |
| **Single `python:3.12-slim` Dockerfile** | `backend/Dockerfile` | Copies only `requirements.txt` and `app/` (no `.env`, tests, or samples) for a small, reproducible container. | Frontend builds/deploys separately (e.g., Vercel). |
| **Ignore `.env`, commit `.env.example`** | `.gitignore`, `backend/.env.example` | Prevents leaking Gemini/Groq API keys into Git while documenting every supported setting. | Operators must create `.env` (or platform env vars) manually. |

### Known quirks & honest trade-offs (verified in code)

Keep these in mind when extending or deploying the project:

1. **AI method label in UI:** When `meta.ai_used` is `true`, [App.tsx](../frontend/src/App.tsx#L648) currently displays `"Hybrid Agent Verification (Regex + Gemini AI)"` even if `AI_PROVIDER=groq`.
2. **`flipDateString` in UI:** In [App.tsx](../frontend/src/App.tsx#L90-L95), toggling date format swaps the first two `XX/XX/YYYY` segments unconditionally — so it expects dates to already be in the currently selected format (`DD/MM/YYYY` ↔ `MM/DD/YYYY`).
3. **Header TLS badge:** The top-bar tag `Session TLS 1.3 • AES-256` describes production HTTPS hosting; local dev runs over plain `http://localhost:3000`.
4. **DOCX pagination:** All paragraphs and tables in a `.docx` are combined into page `1`, so `page_range` only splits PDFs and virtual 60-line `.txt` pages.
5. **Multi-record shortcut vs AI:** If a multi-page PDF has ≥2 pages that each match at least one regex column, AI is skipped for all pages — any non-regex column missing on those pages stays `null`.
6. **`CORS_ORIGINS` format:** The comment in `config.py` mentions comma-separated values, but `pydantic-settings` parses `list[str]` as a **JSON array** in `.env` (use `CORS_ORIGINS=["https://your-app.vercel.app"]`, matching `.env.example`).
7. **Rate limiter behind proxies:** `request.client.host` is read directly; in production behind Render/Railway/Nginx proxies, configure trusted proxy headers (`--proxy-headers`) or all users may share one proxy IP bucket.
8. **Default Gemini model ID:** `config.py` and `.env.example` default to `gemini-3.5-flash-lite` — verify your API key has access to that model ID, or override `GEMINI_MODEL` in `.env`.
9. **Test suite scope:** [test_prd_v2.py](../backend/tests/test_prd_v2.py) covers 10 core backend checks using synthetic in-memory files, but does not yet test `413 FILE_TOO_LARGE`, `504 PROCESSING_TIMEOUT`, `500 EXTRACTION_FAILED`, or mocked AI (`Tool 3` + retry).
10. **Harmless startup warning:** Uvicorn logs a Pydantic `UserWarning` about the form parameter name `schema` shadowing `BaseModel.schema`; endpoint binding works as specified.

---

## 4. How to Use It

### Prerequisites
- **Python 3.12+** (with virtual environment at `backend/.venv`)
- **Node.js 18+** & **npm**
- **Optional:** A free-tier Google Gemini API key or Groq API key (not required to run!)

### 1. Configure environment variables (optional)

Copy `backend/.env.example` to `backend/.env` (never commit `.env`!):

```powershell
Copy-Item backend\.env.example backend\.env
```

All supported variables from [config.py](../backend/app/core/config.py):

| Variable | Type / Values | Default | Purpose |
| --- | --- | --- | --- |
| `SERVICE_NAME` | `string` | `doc-extractor-api` | Returned by `/v1/health` and OpenAPI title |
| `APP_ENV` | `dev` \| `staging` \| `prod` | `dev` | Environment label |
| `API_PREFIX` | `string` | `/v1` | URL prefix for routes |
| `MAX_FILE_SIZE_MB` | `int` | `10` | Upload size cap in MB |
| `MAX_PAGES` | `int` | `15` | Max pages extracted per request |
| `REQUEST_TIMEOUT_SECONDS` | `int` | `25` | Overall `asyncio.wait_for` timeout |
| `RATE_LIMIT_PER_IP_PER_DAY` | `int` | `5` | Daily requests allowed per client IP (UTC) |
| `GLOBAL_AI_DAILY_CAP` | `int` | `100` | Daily LLM calls allowed server-wide (UTC, retries count) |
| `CORS_ORIGINS` | JSON `list[str]` | `["http://localhost:3000","http://127.0.0.1:3000"]` | Exact allowed frontend origins |
| `AI_PROVIDER` | `none` \| `gemini` \| `groq` | `none` | Enables optional Tool 3 AI fallback |
| `GEMINI_API_KEY` | `string \| None` | `None` | Required when `AI_PROVIDER=gemini` |
| `GEMINI_MODEL` | `string` | `gemini-3.5-flash-lite` | Gemini model ID |
| `GROQ_API_KEY` | `string \| None` | `None` | Required when `AI_PROVIDER=groq` |
| `GROQ_MODEL` | `string` | `llama-3.1-8b-instant` | Groq model ID |

To enable Gemini or Groq in `backend/.env`:

```env
# Gemini example
AI_PROVIDER=gemini
GEMINI_API_KEY=your_gemini_key_here
GEMINI_MODEL=gemini-3.5-flash-lite

# OR Groq example
# AI_PROVIDER=groq
# GROQ_API_KEY=your_groq_key_here
# GROQ_MODEL=llama-3.1-8b-instant
```

### 2. Run locally (two terminals)

**Terminal 1 — Backend API (`http://127.0.0.1:8000`):**
```powershell
cd backend
.\.venv\Scripts\uvicorn.exe app.main:app --host 127.0.0.1 --port 8000 --reload
```

**Terminal 2 — Frontend UI (`http://localhost:3000`):**
```powershell
cd frontend
npm run dev
```

Open **http://localhost:3000/** in your browser. Interactive FastAPI docs are at **http://127.0.0.1:8000/docs**.

### 3. Using the web UI step by step

1. **Upload a file:** Click **Upload Document** or drag-and-drop a digital `.pdf`, `.docx`, or `.txt` (max 10 MB, max 15 pages per run). Sample files live in `samples/` (including `sample_invoice.pdf`, `test_20_pages.pdf`, and `test_locked.pdf`).
2. **Choose columns:**
   - Pick one of the 5 quick presets: **Invoice**, **Resume**, **Bank Statement**, **Receipt**, or **Contract** (or **Clear / Custom** to start blank).
   - Remove unwanted pills with `×`.
   - Add custom columns by typing a name, choosing **Type: Text / Number / Date**, optionally adding a **context hint**, and clicking **Add Column**.
3. **Click `Extract Document Data`.**
   - **If the PDF is encrypted:** An inline **Password-Protected PDF** field appears without losing your file or columns. Enter the password and click **Extract Document Data** again.
   - **If the document has >15 pages:** The **Page Limit Notice** (`PageRangeCard`) appears with quick preset chips (e.g., `Pages 1–15`, `Pages 1–10`, `First 5 pages`) or custom syntax (`1-5`, `1, 3, 5`, `10`). Click **Extract Data**.
4. **Review & edit:**
   - Inspect summary metadata (size, pages, parse time, method: `Regex only` vs `Regex + AI`, missing field count).
   - Click any cell to edit values directly; missing fields display `— Not found`.
   - Delete unwanted rows with the trash icon.
   - Switch **Date format** between `DD/MM/YYYY` and `MM/DD/YYYY`.
   - Switch **Export format** between `Excel (.xlsx)` (editable table view), `CSV (.csv)` (sanitized preview), and `JSON (.json)` (preview).
   - Refreshing the browser preserves edits via `sessionStorage`; closing the tab warns you before losing unexported edits.
5. **Download & auto-wipe:**
   - Click **Download Spreadsheet (.xlsx)**, **CSV (.csv)**, or **JSON (.json)**.
   - Immediately after download triggers, the app wipes `sessionStorage` and resets back to the upload screen. You can also wipe anytime with **Clear Session & Reset**.

### 4. Using the REST API directly

#### Health check
```powershell
Invoke-RestMethod http://127.0.0.1:8000/v1/health
```

```json
{
  "status": "ok",
  "service": "doc-extractor-api",
  "max_file_size_mb": 10,
  "max_pages": 15
}
```

#### Extract fields (`POST /v1/extract`)
```bash
curl -X POST http://127.0.0.1:8000/v1/extract \
  -F "file=@samples/sample_invoice.pdf" \
  -F 'schema={"document_type":"invoice","columns":[{"key":"invoice_number","label":"Invoice Number","type":"text"},{"key":"total_amount","label":"Total Amount","type":"number","hint":"Grand total"}]}' \
  -F "date_format=DD/MM/YYYY"
```

Optional form fields: `password`, `page_range` (e.g., `1-5` or `1,3,4`), `date_format` (`DD/MM/YYYY` default or `MM/DD/YYYY`).

#### Success response (`200 OK`)
```json
{
  "status": "success",
  "meta": {
    "request_id": "req_8f92a1b2",
    "file_name": "sample_invoice.pdf",
    "pages_processed": 1,
    "missing_fields_count": 0,
    "ai_used": false,
    "storage_note": "File processed in RAM only and discarded."
  },
  "columns": [
    { "key": "invoice_number", "label": "Invoice Number", "type": "text" },
    { "key": "total_amount", "label": "Total Amount", "type": "number" }
  ],
  "rows": [
    { "_row_id": 1, "_page": 1, "invoice_number": "INV-2026-041", "total_amount": 14500.5 }
  ]
}
```

#### Error envelope & all 12 error codes

Every error returns:
```json
{
  "status": "error",
  "error": { "code": "...", "message": "...", "details": {} }
}
```

| HTTP | Code | Cause |
| --- | --- | --- |
| `400` | `INVALID_SCHEMA` | Broken JSON or missing/invalid `columns` (`1–40` allowed) |
| `400` | `INVALID_PAGE_RANGE` | Bad format, reversed bounds (`5-2`), or out-of-range page |
| `400` | `CORRUPT_FILE` | Empty file, invalid UTF-8 `.txt`, corrupt ZIP/DOCX, or unreadable PDF |
| `401` | `PASSWORD_REQUIRED` | Encrypted PDF submitted without `password` |
| `401` | `INVALID_PASSWORD` | Wrong password for encrypted PDF |
| `413` | `FILE_TOO_LARGE` | File > `MAX_FILE_SIZE_MB` (default 10 MB) |
| `415` | `UNSUPPORTED_FILE_TYPE` | Fake extension or unsupported format (including PNG/JPG/WebP) |
| `422` | `PAGE_LIMIT_EXCEEDED` | Document or selected range > `MAX_PAGES` (includes `details.total_pages`) |
| `422` | `NO_EXTRACTABLE_TEXT` | Scanned image PDF or empty text content |
| `429` | `RATE_LIMIT_EXCEEDED` | Client IP hit `RATE_LIMIT_PER_IP_PER_DAY` (default 5/day UTC) |
| `500` | `EXTRACTION_FAILED` | Unexpected server/AI exception (no stack trace leaked) |
| `504` | `PROCESSING_TIMEOUT` | Pipeline exceeded `REQUEST_TIMEOUT_SECONDS` (default 25s) |

### 5. Running automated tests

Runs 10 checks against the PRD v2 contract (health, digital invoice PDF with zero AI, DOCX resume, TXT, image `415`, invalid schema `400`, empty PDF `422`, encrypted PDF `401 → 401 → 200`, page limit/range `422 → 400 → 200`, and rate limit `429`):

```powershell
cd backend
.\.venv\Scripts\python.exe -m tests.test_prd_v2
```

### 6. Running backend with Docker

```powershell
cd backend
docker build -t docextract-api .
docker run --rm -p 8000:8000 --env-file .env docextract-api
```

### 7. Production deployment notes
- **Backend (Render / Railway / Docker host):** Set `APP_ENV=prod`, `CORS_ORIGINS=["https://your-frontend.vercel.app"]`, and optional AI keys as environment variables (do not bake `.env` into the image). If behind a reverse proxy, pass Uvicorn proxy flags so `RATE_LIMIT_PER_IP_PER_DAY` sees real client IPs instead of the proxy IP.
- **Frontend (Vercel):** Run `npm run build` (`tsc -b && vite build`) in `frontend/`. Note that [api.ts](../frontend/src/api.ts) calls relative `/v1/extract`, so configure a Vercel rewrite from `/v1/:path*` to your backend URL (e.g., `https://api.yourdomain.com/v1/:path*`) or update `api.ts` to use a `VITE_API_BASE_URL` env var.

### 8. Quick troubleshooting

| Problem | Fix |
| --- | --- |
| `RATE_LIMIT_EXCEEDED (429)` during local testing | Restart the backend (resets in-memory counter) or raise `RATE_LIMIT_PER_IP_PER_DAY` in `backend/.env`. |
| Missing fields stay `— Not found` | Expected when `AI_PROVIDER=none`, when a field isn't labeled as `Label: value`, or when `GLOBAL_AI_DAILY_CAP` is reached. Add a Gemini/Groq key or edit cells in the Review Table. |
| `NO_EXTRACTABLE_TEXT (422)` | File is likely a scanned image PDF; only selectable digital text is supported. |
| `CORS` error in browser | Verify `CORS_ORIGINS` in `.env` is a valid **JSON array** matching the exact scheme/host/port of the frontend. |
| `Network error while contacting the backend API.` | Confirm the backend is running on `http://127.0.0.1:8000` (Vite proxies `/v1` there in dev). |
| Leading `'` appears on phone numbers in CSV/Excel | Intentional formula-injection protection for values starting with `+`, `-`, `=`, or `@`. |

---

## 5. Project File Map

| Path | Role |
| --- | --- |
| [PRD.md](../PRD.md) | Product requirements, limits, API contract, acceptance checklist |
| [backend/app/main.py](../backend/app/main.py) | FastAPI app, strict CORS, global `AppError` & generic `500` handlers |
| [backend/app/api/health.py](../backend/app/api/health.py) | `GET /v1/health` |
| [backend/app/api/extract.py](../backend/app/api/extract.py) | `POST /v1/extract`, pipeline orchestration, timeout, RAM cleanup, audit log |
| [backend/app/services/file_gatekeeper.py](../backend/app/services/file_gatekeeper.py) | Magic-byte type detection, size enforcement, `page_range` parser |
| [backend/app/services/agent_tools.py](../backend/app/services/agent_tools.py) | Tools 1–4: parser, regex extractor, Gemini/Groq caller, coercion & retry validator |
| [backend/app/schemas/extract.py](../backend/app/schemas/extract.py) | Pydantic request/response contracts |
| [backend/app/core/config.py](../backend/app/core/config.py) | `pydantic-settings` configuration & defaults |
| [backend/app/core/rate_limit.py](../backend/app/core/rate_limit.py) | In-memory UTC daily IP & global AI call limiter |
| [backend/app/core/logging_utils.py](../backend/app/core/logging_utils.py) | PII-safe structured JSON audit logger |
| [backend/app/core/errors.py](../backend/app/core/errors.py) | Standard `AppError` envelope |
| [backend/tests/test_prd_v2.py](../backend/tests/test_prd_v2.py) | 10-check automated backend verification suite |
| [backend/Dockerfile](../backend/Dockerfile) | Single-container `python:3.12-slim` image |
| [frontend/src/App.tsx](../frontend/src/App.tsx) | Presets, custom column builder, inline password/range flows, Review Table, `sessionStorage` wipe |
| [frontend/src/components/PageRangeCard.tsx](../frontend/src/components/PageRangeCard.tsx) | >15-page selector UI with live range validation |
| [frontend/src/api.ts](../frontend/src/api.ts) | Typed multipart client & `ApiError` wrapper |
| [frontend/src/utils/export.ts](../frontend/src/utils/export.ts) | Formula-injection sanitization & client-side `.xlsx`/`.csv`/`.json` downloads |
| [frontend/vite.config.ts](../frontend/vite.config.ts) | Dev server (`:3000`) and `/v1` proxy to `:8000` |
| [docs/adr/](adr/) | Formal Architecture Decision Records (001–003) |
