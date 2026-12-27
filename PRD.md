# Updated Product Requirements Document (PRD)

**Project:** Lightweight, Zero-Storage Document-to-Structured-Data AI Agent & Web App

**Version:** 2.0 (Final MVP — Production & Zero-Cost Ready)

**Written For:** Junior / Full-Stack Engineer (Step-by-Step Build Guide)

---

## 1. What We Are Building (In Simple Words)

A free, lightweight web tool that takes clean, digital text-based documents (PDF, DOCX, TXT—like invoices, resumes, or bank statements), lets the user **pick or create custom columns**, extracts **only** those fields using a **hybrid Python + AI Agent pipeline**, shows an **editable Review Table** so the user can fix mistakes, and lets them download a clean, safe **Excel (`.xlsx`), CSV (`.csv`), or JSON (`.json`)** file in one click.

**Three Non-Negotiable Rules:**

1. **Zero Storage:** No database, no login, no history, and **never** save uploaded files to the server's hard drive. Process everything in RAM and wipe it immediately after responding.
2. **Zero Cost at Launch ($0):** Use free hosting tiers and free-tier LLM APIs with strict daily caps so you never get charged.
3. **Production & AI-Agent Grade:** This is **not** a chatbot and **not** a blind single-prompt wrapper. It uses Python first, tool-calling AI only when needed, strict Pydantic validation, one bounded self-correction retry, and proper security guardrails.

---

## 2. Recommended Tech Stack ($0 Starting Setup)

| Layer | Technology | Why We Chose It |
| --- | --- | --- |
| **Frontend (UI & Export)** | **Next.js / React** (hosted on **Vercel** free tier) | Fast, modern, easy to deploy with automatic HTTPS. Generates `.csv`, `.xlsx`, and `.json` directly in the browser so the server does less work. |
| **Backend (API & Agent)** | **Python + FastAPI** (hosted on **Render** or **Railway** free tier) | Lightweight, fast, built-in Pydantic validation, automatic HTTPS on deployment, and acts as the inline worker (no Redis/Celery needed). |
| **Document Parsing (RAM)** | **`pypdf` / `pdfplumber`** (PDFs), **`python-docx`** (DOCX) | Reads selectable text and tables directly from an in-memory byte stream (`io.BytesIO`) without writing temp files to disk. |
| **AI Layer (Free Tier)** | **Google Gemini API (Flash)** or **Groq API** | Fast, low-token structured JSON extraction for custom columns and messy labels. Only called when Python regex can't find a field. |
| **Validation & Observability** | **Pydantic** + Python `logging` (JSON format) | Strictly validates incoming schemas and AI outputs; logs safe metadata (`request_id`, latency, token count) with zero PII. |
| **Client-Side Export** | **`xlsx` (SheetJS)** or native JS Blob API | Builds `.xlsx`, `.csv`, and `.json` downloads in the browser and sanitizes formula injection characters. |
| **Database / File Storage** | **NONE** | Zero storage, zero DB breach risk, $0 storage cost. |

---

## 3. Scope & Usage Limits (To Stay at $0)

### What to Build (In-Scope)

* Upload digital, text-based **`.pdf`**, **`.docx`**, and **`.txt`** files only.
* Preset document templates (*Invoice*, *Resume*) + **Custom Column Builder** (add/remove columns, tag type as `text`, `number`, or `date`, add optional short hint).
* **Hybrid 3-Layer Extraction Agent** (Python rules → Lightweight AI → Pydantic validation & max 1 retry).
* **Editable Review Table** with missing-field highlighting, page badge, date-format toggle, and `sessionStorage` refresh protection.
* One-click client-side download to `.csv`, `.xlsx`, or `.json` with formula-injection protection.
* Instant wipe of both server RAM and browser `sessionStorage`.
* **Cost & Abuse Limits:**
  * Max file size: **10 MB**
  * Max pages per extraction run: **15 pages** (if larger, user picks a smaller range via the Page Range Picker)
  * Per-user limit (by IP): **~5 documents/day**
  * Global safety cap: **~50–100 AI-assisted extractions/day** (protects free-tier API quotas; roughly 20–50 active users/day at $0)

### What NOT to Build (Out-of-Scope)

* User accounts, login, signup, or saved history.
* Any database (no PostgreSQL, MongoDB, Firebase, etc.).
* Disk or cloud storage (no S3, no `open("temp.pdf", "wb")`).
* OCR for scanned photos, screenshots, or handwriting (reject `.jpg`, `.png`, etc.).
* Free-form essay/story summarization.
* Automatic background batch splitting, Redis, or Celery queues.

---

## 4. How to Build It (Step-by-Step Features & Implementation)

### Step 1: File Upload & Pre-Validation (Frontend + Backend Gatekeeper)

* **Frontend:** Drag-and-drop box accepting only `.pdf`, `.docx`, `.txt`. Show clear upfront rules (*"Max 10 MB • Max 15 pages • Processed in RAM only"*).
* **Backend Gatekeeper:**
  1. Read uploaded bytes directly into RAM (`io.BytesIO`). Never save to disk.
  2. Check real file header / MIME type (don't trust `.pdf` extension alone). Reject anything fake with `415 UNSUPPORTED_FILE_TYPE`.
  3. Check file size (> 10 MB → `413 FILE_TOO_LARGE`).
  4. Check if PDF is encrypted. If locked and no password was sent → return `401 PASSWORD_REQUIRED`. If wrong password → `401 INVALID_PASSWORD`.
  5. Check page count. If > 15 pages and no `page_range` was provided → return `422 PAGE_LIMIT_EXCEEDED` with `"total_pages"` in `details` so the frontend shows a **Page Range Picker** (e.g., *"Process pages 1–10"*).

### Step 2: Document Type Picker & Custom Column Builder (Frontend)

* Show preset chips (*Invoice*, *Resume*) that auto-populate common columns.
* Let users toggle columns off or click **"+ Add Column"** to type any custom column name (e.g., `GST Number`, `Notice Period`, `GitHub Link`).
* Each column object sent to the backend has 4 fields:
  * `key` (machine name, e.g., `total_amount`)
  * `label` (display name, e.g., `Total Amount`)
  * `type` (`text`, `number`, or `date`)
  * `hint` (optional 1-line tip, e.g., `"Grand total or amount due"`)

### Step 3: Hybrid Python + AI Agent Extraction Engine (Backend)

Instead of sending the whole PDF straight to an LLM, build **one clean Python pipeline** with 4 small internal tools:

1. **Tool 1 — `inspect_document_structure()` (Pure Python, $0)**
   * Reads text and tables page by page from RAM using the requested `page_range`.
   * Tracks page numbers (`_page`).
   * Cleans extra whitespace and drops duplicate table headers repeated on pages 2+.
   * If zero selectable text is found → return `422 NO_EXTRACTABLE_TEXT` (likely a scanned photo PDF).
2. **Tool 2 — `extract_with_regex()` (Pure Python, $0)**
   * Runs fast regex patterns first for predictable fields (`email`, `phone`, `URL`, simple `GST/PAN`).
   * Any field already found reliably here is **not** sent to the AI—saving tokens and money.
3. **Tool 3 — `extract_semantic_fields(text, missing_columns)` (Lightweight AI)**
   * **Only runs if** there are still empty/custom columns left after Tool 2.
   * Sends **only** the cleaned text + the exact missing column blueprint to **Gemini Flash / Groq** with **Structured JSON Output** enabled.
   * Instructs the model: *"Extract ONLY the requested columns. If a value is not clearly present in the text, return `null`. Do not invent values."*
4. **Tool 4 — `validate_and_reconcile(result, schema)` (Pydantic + Self-Correction)**
   * Builds a strict dictionary using every column `key` from the user's blueprint (missing fields stay `null` so columns never shift).
   * Strips currency symbols (`₹`, `$`, `,`) from `number` columns so they are pure numbers (`14500.50`).
   * Formats `date` columns to the user's chosen format (`DD/MM/YYYY` default or `MM/DD/YYYY`).
   * **Bounded Retry (Max 1 Retry):** If Pydantic validation fails (e.g., a `number` column came back as `"₹14k"` text or a required key is missing), run **one** targeted retry telling the AI exactly what failed. If it still fails, set that field to `null` so the user can fix it in the Review Table.
5. **Instant RAM Wipe:** Return the clean JSON response and let the `BytesIO` buffer and text variables go out of scope immediately.

### Step 4: Quick Review Table (Frontend)

* Render every requested column `label` as a table header.
* Make every cell click-to-edit, and allow deleting rows.
* **Missing Field Highlight:** Display `null` values with a subtle gray `"Not found"` placeholder.
* **Page Badge:** Show a small `_page` tag (e.g., `p. 2`) on each row.
* **Date Format Toggle:** One toggle above the table (`DD/MM/YYYY` ↔ `MM/DD/YYYY`) that updates date cells cleanly.
* **Refresh Protection:** Save a copy of the active table state inside browser **`sessionStorage`** (never `localStorage`) so an accidental refresh restores edits. Add a `beforeunload` warning if the user tries to close the tab before downloading.

### Step 5: One-Click Download & Formula-Injection Protection (Frontend)

* Generate the final file directly in the browser using a temporary Blob URL:
  * **`.json`:** Clean formatted JSON array (`null` for missing values).
  * **`.csv`:** Properly escaped commas/quotes (`""` for missing values).
  * **`.xlsx`:** Clean header row with real numeric types so Excel formulas work.
* **Security Sanitization:** Before creating `.csv` or `.xlsx`, prefix any cell value starting with `=`, `+`, `-`, or `@` with a single quote (`'`) so Excel cannot accidentally execute malicious formulas.
* Immediately revoke the temporary Blob URL after triggering the download.

### Step 6: Instant Client Wipe (Frontend)

* Right after **Download** finishes—or if the user clicks **"Clear & Start Over"**—clear `sessionStorage` and reset React state to empty.
* Closing the browser tab automatically wipes `sessionStorage`.

---

## 5. Exact API Contract

**Base URL:** `https://api.yourdomain.com/v1` (prod) | `http://localhost:8000/v1` (local)

**Protocol:** HTTPS in production (encrypted in transit). No auth, no cookies, no sessions.

**Response Format:** Always `application/json`

### `GET /v1/health`

```json
{
  "status": "ok",
  "service": "doc-extractor-api",
  "max_file_size_mb": 10,
  "max_pages": 15
}
```

### `POST /v1/extract`

* **Content-Type:** `multipart/form-data`
* **Fields:**
  * `file` (binary, required): `.pdf`, `.docx`, or `.txt`
  * `schema` (JSON string, required): `{ "document_type": "invoice", "columns": [{ "key": "...", "label": "...", "type": "text|number|date", "hint": "..." }] }`
  * `password` (string, optional): PDF unlock password
  * `page_range` (string, optional): e.g., `"1-5"` or `"1,3,4"`
  * `date_format` (string, optional): `"DD/MM/YYYY"` (default) or `"MM/DD/YYYY"`
* **Success (`200 OK`):**

```json
{
  "status": "success",
  "meta": {
    "request_id": "req_8f92a1",
    "file_name": "april_invoice.pdf",
    "pages_processed": 2,
    "missing_fields_count": 0,
    "ai_used": true,
    "storage_note": "File processed in RAM only and discarded."
  },
  "columns": [
    { "key": "invoice_number", "label": "Invoice Number", "type": "text" },
    { "key": "total_amount", "label": "Total Amount", "type": "number" }
  ],
  "rows": [
    { "_row_id": 1, "_page": 1, "invoice_number": "INV-2026-041", "total_amount": 14500.50 }
  ]
}
```

### Standard Error Response (All Errors Use This Shape)

```json
{
  "status": "error",
  "error": {
    "code": "PASSWORD_REQUIRED",
    "message": "This PDF is password-protected. Please enter the password to unlock it in memory.",
    "details": {}
  }
}
```

### Complete Error Codes List

| HTTP Status | Code | When It Happens | Frontend Action |
| --- | --- | --- | --- |
| `400` | `INVALID_SCHEMA` | Empty or broken column JSON | Ask user to add at least one column |
| `400` | `INVALID_PAGE_RANGE` | Bad range (e.g., `"5-2"`) | Highlight page range input |
| `400` | `CORRUPT_FILE` | Unreadable/broken file | Ask user to upload a valid file |
| `401` | `PASSWORD_REQUIRED` | Encrypted PDF, no password | Open inline password prompt (keep file & columns) |
| `401` | `INVALID_PASSWORD` | Wrong password entered | Clear password input, show retry message |
| `413` | `FILE_TOO_LARGE` | File > 10 MB | Show max size error |
| `415` | `UNSUPPORTED_FILE_TYPE` | Not a real PDF/DOCX/TXT | Show supported formats message |
| `422` | `PAGE_LIMIT_EXCEEDED` | File > 15 pages | Show Page Range Picker using `details.total_pages` |
| `422` | `NO_EXTRACTABLE_TEXT` | Scanned image PDF | Explain only text-based files are supported |
| `429` | `RATE_LIMIT_EXCEEDED` | Hit IP/daily cap | Ask user to try again later |
| `500` | `EXTRACTION_FAILED` | Unexpected Python/AI error | Show friendly generic retry message |
| `504` | `PROCESSING_TIMEOUT` | Request > 25 seconds | Suggest smaller page range or fewer columns |

---

## 6. Production Security & Observability Checklist

1. **HTTPS Everywhere:** Enabled automatically via Vercel/Render.
2. **CORS Lockdown:** Backend allows requests **only** from exact Vercel frontend domain.
3. **Request Timeout:** 25-second timeout per extraction request.
4. **PII-Safe Structured Logs:** Log only `request_id`, `latency_ms`, `pages_processed`, `tool_calls_used`, `tokens_used`, `retry_count`, `error_code`. Never log file text, passwords, emails, or extracted values.
5. **No Stack Traces to Users:** Catch all unexpected exceptions and return standard `500 EXTRACTION_FAILED` JSON.
6. **Repo Essentials:** Include a clean `Dockerfile`, `.env.example`, synthetic test invoices/resumes with automated tests, and 2–3 short **ADRs (Architecture Decision Records)**.

---

## 7. Final Acceptance Checklist

* [ ] Clean digital PDF/DOCX/TXT with custom columns extracts accurately in under ~5 seconds.
* [ ] Regex extracts emails/phones/URLs without spending AI tokens; AI runs only for remaining custom/messy columns.
* [ ] Missing fields stay `null` in JSON, `"Not found"` in the UI, and never shift columns in CSV/Excel.
* [ ] Currency symbols are stripped from `number` columns so Excel math works immediately.
* [ ] Date format toggle switches dates cleanly between `DD/MM/YYYY` and `MM/DD/YYYY`.
* [ ] Password-protected PDFs trigger the inline password prompt and unlock in RAM without saving the password.
* [ ] Files over 15 pages trigger the Page Range Picker instead of crashing.
* [ ] Refreshing during review restores edits from `sessionStorage`; downloading or clicking "Clear & Start Over" wipes it.
* [ ] Values starting with `=`, `+`, `-`, or `@` are safely sanitized in `.csv` and `.xlsx` exports.
* [ ] Confirm zero files are written to the server disk and zero PII appears in server logs.
