import { useEffect, useRef, useState } from "react";
import {
  AlertTriangle,
  ArrowRight,
  Building2,
  Calendar,
  CircleDollarSign,
  Download,
  FileBadge2,
  FileSignature,
  FileText,
  GripVertical,
  Landmark,
  Loader2,
  Lock,
  Plus,
  ReceiptText,
  RefreshCw,
  ShieldCheck,
  Tag,
  Trash2,
  UploadCloud,
  UserCircle,
  Zap,
} from "lucide-react";
import {
  ApiError,
  type ColumnDef,
  type ColumnType,
  type ExtractedRow,
  type ExtractMeta,
  extractDocument,
} from "./api";
import { buildCsvString, buildJsonString, downloadCsv, downloadJson, downloadXlsx } from "./utils/export";
import { DocFileIcon, ExcelFileIcon, GridFoldLogo } from "./components/HeroIcons";
import PageRangeCard from "./components/PageRangeCard";

const SESSION_KEY = "docextract_v2_review_state";

const PRESETS: Record<string, ColumnDef[]> = {
  invoice: [
    { key: "invoice_number", label: "Invoice Number", type: "text", hint: "Invoice # or ID" },
    { key: "invoice_date", label: "Invoice Date", type: "date", hint: "Issue date" },
    { key: "vendor_name", label: "Vendor Name", type: "text", hint: "Seller or issuer name" },
    { key: "gst_number", label: "GST Number", type: "text", hint: "15-char GSTIN if present" },
    { key: "total_amount", label: "Total Amount", type: "number", hint: "Grand total or amount due" },
  ],
  resume: [
    { key: "full_name", label: "Full Name", type: "text", hint: "Candidate name" },
    { key: "email", label: "Email", type: "text", hint: "Contact email" },
    { key: "phone", label: "Phone", type: "text", hint: "Mobile number" },
    { key: "github_url", label: "GitHub Link", type: "text", hint: "GitHub profile URL" },
    { key: "notice_period", label: "Notice Period", type: "text", hint: "e.g., Immediate, 30 days" },
  ],
  bank_statement: [
    { key: "account_holder", label: "Account Holder", type: "text", hint: "Name on the account" },
    { key: "account_number", label: "Account Number", type: "text", hint: "Masked or full account number" },
    { key: "statement_date", label: "Statement Date", type: "date", hint: "Period end or issue date" },
    { key: "opening_balance", label: "Opening Balance", type: "number", hint: "Starting balance" },
    { key: "closing_balance", label: "Closing Balance", type: "number", hint: "Ending balance" },
  ],
  receipt: [
    { key: "merchant_name", label: "Merchant Name", type: "text", hint: "Store or restaurant name" },
    { key: "receipt_date", label: "Receipt Date", type: "date", hint: "Purchase date" },
    { key: "payment_method", label: "Payment Method", type: "text", hint: "Card, UPI, Cash, etc." },
    { key: "tax_amount", label: "Tax", type: "number", hint: "GST/VAT/Sales tax" },
    { key: "total_amount", label: "Total Amount", type: "number", hint: "Final amount paid" },
  ],
  contract: [
    { key: "party_a", label: "Party A", type: "text", hint: "First party / client name" },
    { key: "party_b", label: "Party B", type: "text", hint: "Second party / vendor name" },
    { key: "effective_date", label: "Effective Date", type: "date", hint: "Start date of agreement" },
    { key: "contract_value", label: "Contract Value", type: "number", hint: "Total agreed amount" },
    { key: "termination_notice", label: "Termination Notice", type: "text", hint: "Notice period to cancel" },
  ],
};

type PresetKey = "invoice" | "resume" | "bank_statement" | "receipt" | "contract";

function toMachineKey(label: string): string {
  return (
    label
      .trim()
      .toLowerCase()
      .replace(/[^a-z0-9]+/g, "_")
      .replace(/^_+|_+$/g, "") || `col_${Date.now()}`
  );
}

function flipDateString(value: string, targetFormat: "DD/MM/YYYY" | "MM/DD/YYYY"): string {
  const m = /^(\d{2})\/(\d{2})\/(\d{4})$/.exec(value.trim());
  if (!m) return value;
  const [, a, b, y] = m;
  return targetFormat === "MM/DD/YYYY" ? `${b}/${a}/${y}` : `${b}/${a}/${y}`;
}

function columnTypeShort(type: ColumnType): string {
  if (type === "number") return "NUM";
  if (type === "date") return "DATE";
  return "TXT";
}

function renderColumnIcon(col: ColumnDef) {
  const key = `${col.key} ${col.label}`.toLowerCase();
  if (col.type === "date") return <Calendar size={14} className="col-icon col-icon-date" />;
  if (col.type === "number") return <CircleDollarSign size={14} className="col-icon col-icon-num" />;
  if (key.includes("vendor") || key.includes("company") || key.includes("party")) {
    return <Building2 size={14} className="col-icon col-icon-txt" />;
  }
  if (key.includes("gst") || key.includes("tax") || key.includes("pan")) {
    return <FileBadge2 size={14} className="col-icon col-icon-txt" />;
  }
  return <GripVertical size={14} className="col-icon col-icon-muted" />;
}

interface ReviewState {
  meta: ExtractMeta;
  columns: ColumnDef[];
  rows: ExtractedRow[];
  dateFormat: "DD/MM/YYYY" | "MM/DD/YYYY";
  fileSizeBytes?: number;
  elapsedSec?: number;
}

export default function App() {
  const fileInputRef = useRef<HTMLInputElement | null>(null);

  // Upload & Schema builder state
  const [file, setFile] = useState<File | null>(null);
  const [dragging, setDragging] = useState(false);
  const [docType, setDocType] = useState<PresetKey | "custom">("invoice");
  const [columns, setColumns] = useState<ColumnDef[]>(PRESETS.invoice);
  const [newLabel, setNewLabel] = useState("");
  const [newType, setNewType] = useState<ColumnType>("text");
  const [newHint, setNewHint] = useState("");

  // Conditional inline prompts (keep file & columns intact)
  const [passwordNeeded, setPasswordNeeded] = useState(false);
  const [password, setPassword] = useState("");
  const [pageRangeNeeded, setPageRangeNeeded] = useState<number | null>(null);
  const [pageRange, setPageRange] = useState("");

  const [dateFormat, setDateFormat] = useState<"DD/MM/YYYY" | "MM/DD/YYYY">("DD/MM/YYYY");
  const [outputFormat, setOutputFormat] = useState<"xlsx" | "csv" | "json">("xlsx");
  const [busy, setBusy] = useState(false);
  const [errorMsg, setErrorMsg] = useState<string | null>(null);

  // Review Table state (persisted in sessionStorage ONLY — never localStorage)
  const [review, setReview] = useState<ReviewState | null>(() => {
    try {
      const saved = sessionStorage.getItem(SESSION_KEY);
      return saved ? (JSON.parse(saved) as ReviewState) : null;
    } catch {
      return null;
    }
  });

  // Save active review edits to sessionStorage
  useEffect(() => {
    if (review) {
      sessionStorage.setItem(SESSION_KEY, JSON.stringify(review));
    } else {
      sessionStorage.removeItem(SESSION_KEY);
    }
  }, [review]);

  // Warn user before closing tab if review data hasn't been downloaded/cleared
  useEffect(() => {
    if (!review) return;
    const handler = (e: BeforeUnloadEvent) => {
      e.preventDefault();
      e.returnValue = "";
    };
    window.addEventListener("beforeunload", handler);
    return () => window.removeEventListener("beforeunload", handler);
  }, [review]);

  function applyPreset(preset: PresetKey) {
    setDocType(preset);
    setColumns(PRESETS[preset].map((c) => ({ ...c })));
    setErrorMsg(null);
  }

  function clearToCustom() {
    setDocType("custom");
    setColumns([]);
    setErrorMsg(null);
  }

  function addCustomColumn() {
    const label = newLabel.trim();
    if (!label) return;
    const key = toMachineKey(label);
    if (columns.some((c) => c.key === key)) {
      setErrorMsg(`Column "${label}" already exists.`);
      return;
    }
    setDocType("custom");
    setColumns((prev) => [...prev, { key, label, type: newType, hint: newHint.trim() || undefined }]);
    setNewLabel("");
    setNewHint("");
    setNewType("text");
    setErrorMsg(null);
  }

  function removeColumn(key: string) {
    setColumns((prev) => prev.filter((c) => c.key !== key));
  }

  function handleFilePick(selected: File | null) {
    if (!selected) return;
    setFile(selected);
    setPasswordNeeded(false);
    setPassword("");
    setPageRangeNeeded(null);
    setPageRange("");
    setErrorMsg(null);
  }

  async function runExtraction(overridePageRange?: string) {
    if (!file) {
      setErrorMsg("Please select a PDF, DOCX, or TXT file first.");
      return;
    }
    if (columns.length === 0) {
      setErrorMsg("Please add at least one column to extract.");
      return;
    }

    setBusy(true);
    setErrorMsg(null);

    try {
      const startedAt = performance.now();
      const effectiveRange = (overridePageRange ?? pageRange).trim();
      const result = await extractDocument({
        file,
        documentType: docType,
        columns,
        password: passwordNeeded ? password : undefined,
        pageRange: effectiveRange || undefined,
        dateFormat,
      });
      const elapsedSec = Math.max(0.1, Number(((performance.now() - startedAt) / 1000).toFixed(1)));

      setReview({
        meta: result.meta,
        columns: result.columns,
        rows: result.rows,
        dateFormat,
        fileSizeBytes: file.size,
        elapsedSec,
      });
      setPasswordNeeded(false);
      setPassword("");
      setPageRangeNeeded(null);
      setPageRange("");
    } catch (err) {
      if (err instanceof ApiError) {
        if (err.code === "PASSWORD_REQUIRED") {
          setPasswordNeeded(true);
          setErrorMsg(err.message);
        } else if (err.code === "INVALID_PASSWORD") {
          setPasswordNeeded(true);
          setPassword("");
          setErrorMsg(err.message);
        } else if (err.code === "PAGE_LIMIT_EXCEEDED") {
          const total = Number(err.details.total_pages ?? 0);
          if (total > 0) setPageRangeNeeded(total);
          setErrorMsg(err.message);
        } else {
          setErrorMsg(`${err.message} (${err.code})`);
        }
      } else {
        setErrorMsg("Network error while contacting the backend API.");
      }
    } finally {
      setBusy(false);
    }
  }

  function updateCell(rowIdx: number, col: ColumnDef, rawVal: string) {
    if (!review) return;
    setReview({
      ...review,
      rows: review.rows.map((r, i) => {
        if (i !== rowIdx) return r;
        let nextVal: string | number | null = rawVal === "" ? null : rawVal;
        if (col.type === "number" && rawVal !== "") {
          const parsed = Number(rawVal);
          nextVal = Number.isNaN(parsed) ? rawVal : parsed;
        }
        return { ...r, [col.key]: nextVal };
      }),
    });
  }

  function deleteRow(rowIdx: number) {
    if (!review) return;
    setReview({ ...review, rows: review.rows.filter((_, i) => i !== rowIdx) });
  }

  function toggleDateFormat() {
    if (!review) return;
    const nextFmt = review.dateFormat === "DD/MM/YYYY" ? "MM/DD/YYYY" : "DD/MM/YYYY";
    const dateKeys = review.columns.filter((c) => c.type === "date").map((c) => c.key);
    const nextRows = review.rows.map((r) => {
      const copy = { ...r };
      for (const k of dateKeys) {
        if (typeof copy[k] === "string") {
          copy[k] = flipDateString(copy[k] as string, nextFmt);
        }
      }
      return copy;
    });
    setDateFormat(nextFmt);
    setReview({ ...review, dateFormat: nextFmt, rows: nextRows });
  }

  function wipeAll() {
    sessionStorage.removeItem(SESSION_KEY);
    setReview(null);
    setFile(null);
    setPassword("");
    setPasswordNeeded(false);
    setPageRange("");
    setPageRangeNeeded(null);
    setErrorMsg(null);
  }

  function handleDownload(kind: "xlsx" | "csv" | "json") {
    if (!review) return;
    if (kind === "xlsx") downloadXlsx(review.columns, review.rows, review.meta.file_name);
    if (kind === "csv") downloadCsv(review.columns, review.rows, review.meta.file_name);
    if (kind === "json") downloadJson(review.columns, review.rows, review.meta.file_name);
    // Instant Client Wipe after download completes (PRD Step 6)
    wipeAll();
  }

  return (
    <div className="app-shell">
      <header className="topbar">
        <div className="brand" onClick={wipeAll}>
          <GridFoldLogo />
          <span>GridFold</span>
        </div>
        <div className="topbar-trust">
          <div className="pill-secure">
            <svg width="13" height="13" viewBox="0 0 16 16" fill="none" aria-hidden="true">
              <path
                d="M5 7V5C5 3.34315 6.34315 2 8 2C9.65685 2 11 3.34315 11 5V7"
                stroke="#16A34A"
                strokeWidth="1.8"
                strokeLinecap="round"
              />
              <rect x="3" y="7" width="10" height="7" rx="1.8" fill="#16A34A" />
            </svg>
            <span>Bank-grade Privacy · In-Memory (RAM Only) · No Data Stored</span>
          </div>
          <span className="tls-tag">Session TLS 1.3 • AES-256</span>
        </div>
      </header>

      {!review ? (
        <main className="landing-main">
          {/* Hero section matching mockup with real Doc & Excel icons */}
          <section className="hero-stage">
            <div className="hero-inner">
              <DocFileIcon />
              <div className="hero-copy">
                <h1>
                  Document to Excel,
                  <br />
                  CSV &amp; JSON
                </h1>
                <p className="hero-subtitle">Extract custom columns cleanly. Zero data stored.</p>
              </div>
              <ExcelFileIcon />
            </div>
          </section>

          {/* Flowing curved lavender wave upload band */}
          <div className="wave-wrapper">
            <svg
              className="wave-edge wave-top"
              viewBox="0 0 1440 72"
              preserveAspectRatio="none"
              aria-hidden="true"
            >
              <path
                d="M0,48 C280,0 560,72 900,36 C1160,10 1320,24 1440,32 L1440,72 L0,72 Z"
                fill="#f2f1fd"
              />
            </svg>

            <section
              className={`upload-wave ${dragging ? "dragging" : ""}`}
              onDragOver={(e) => {
                e.preventDefault();
                setDragging(true);
              }}
              onDragLeave={() => setDragging(false)}
              onDrop={(e) => {
                e.preventDefault();
                setDragging(false);
                handleFilePick(e.dataTransfer.files?.[0] ?? null);
              }}
            >
              <input
                ref={fileInputRef}
                type="file"
                accept=".pdf,.docx,.txt"
                hidden
                onChange={(e) => handleFilePick(e.target.files?.[0] ?? null)}
              />
              <button
                className="hero-upload-btn"
                onClick={() => fileInputRef.current?.click()}
              >
                <UploadCloud size={18} />
                <span>Upload Document</span>
                <span className="hero-upload-ext">(.pdf · .docx · .txt)</span>
              </button>

              {file && (
                <div className="hero-selected-pill">
                  <FileText size={15} />
                  <strong>{file.name}</strong>
                  <span className="muted">({(file.size / 1024).toFixed(1)} KB)</span>
                </div>
              )}

              <div className="hero-meta">
                Max 10 MB · Max 15 pages · Processed in <strong>memory only</strong> and{" "}
                <strong>wiped instantly</strong>.
              </div>
            </section>

            <svg
              className="wave-edge wave-bottom"
              viewBox="0 0 1440 72"
              preserveAspectRatio="none"
              aria-hidden="true"
            >
              <path
                d="M0,24 C320,72 680,4 1020,42 C1220,64 1360,34 1440,18 L1440,0 L0,0 Z"
                fill="#f2f1fd"
              />
            </svg>
          </div>

          <div className="container builder-container">
            {/* Clean frameless preset & column builder matching mockup */}
            <section className="builder-clean">
              <div className="micro-label">QUICK PRESETS</div>
              <div className="preset-row">
                <button
                  className={`preset-btn ${docType === "invoice" ? "active" : ""}`}
                  onClick={() => applyPreset("invoice")}
                >
                  <ReceiptText size={15} /> Invoice
                </button>
                <button
                  className={`preset-btn ${docType === "resume" ? "active" : ""}`}
                  onClick={() => applyPreset("resume")}
                >
                  <UserCircle size={15} /> Resume
                </button>
                <button
                  className={`preset-btn ${docType === "bank_statement" ? "active" : ""}`}
                  onClick={() => applyPreset("bank_statement")}
                >
                  <Landmark size={15} /> Bank Statement
                </button>
                <button
                  className={`preset-btn ${docType === "receipt" ? "active" : ""}`}
                  onClick={() => applyPreset("receipt")}
                >
                  <Tag size={15} /> Receipt
                </button>
                <button
                  className={`preset-btn ${docType === "contract" ? "active" : ""}`}
                  onClick={() => applyPreset("contract")}
                >
                  <FileSignature size={15} /> Contract
                </button>
                <button
                  className={`preset-btn ${docType === "custom" ? "active" : ""}`}
                  onClick={clearToCustom}
                >
                  <RefreshCw size={15} /> Clear / Custom
                </button>
              </div>

              <div className="micro-label" style={{ marginTop: 22 }}>
                ACTIVE COLUMNS ({columns.length} SELECTED)
              </div>
              <div className="column-list">
                {columns.map((c) => (
                  <div className={`col-pill col-pill-${c.type}`} key={c.key}>
                    {renderColumnIcon(c)}
                    <span className="col-pill-label">{c.label}</span>
                    <span className={`col-badge col-badge-${c.type}`}>
                      {columnTypeShort(c.type)}
                    </span>
                    <button
                      className="col-remove"
                      title="Remove column"
                      onClick={() => removeColumn(c.key)}
                    >
                      ×
                    </button>
                  </div>
                ))}
              </div>

              <div className="add-col-row-clean">
                <input
                  placeholder="e.g., Notice Period, Tax ID, Subtotal..."
                  value={newLabel}
                  onChange={(e) => setNewLabel(e.target.value)}
                  onKeyDown={(e) => e.key === "Enter" && addCustomColumn()}
                />
                <select
                  value={newType}
                  onChange={(e) => setNewType(e.target.value as ColumnType)}
                >
                  <option value="text">Type: Text</option>
                  <option value="number">Type: Number</option>
                  <option value="date">Type: Date</option>
                </select>
                <input
                  placeholder="Add context hint (e.g., Bottom total, footer...)"
                  value={newHint}
                  onChange={(e) => setNewHint(e.target.value)}
                />
                <button className="btn-add-dark" onClick={addCustomColumn}>
                  <Plus size={15} /> Add Column
                </button>
              </div>
            </section>

          {/* Conditional inline Password prompt */}
          {passwordNeeded && (
            <section className="card warn-card">
              <div className="section-label">
                <Lock size={14} /> Password-Protected PDF
              </div>
              <input
                type="password"
                placeholder="Enter PDF password (unlocked in RAM only)"
                value={password}
                onChange={(e) => setPassword(e.target.value)}
              />
            </section>
          )}

          {/* Conditional inline Page Range Picker (matches mockup & GridFold style) */}
          {pageRangeNeeded !== null && (
            <PageRangeCard
              totalPages={pageRangeNeeded}
              maxPages={15}
              value={pageRange}
              onChange={(next) => setPageRange(next)}
              onExtract={(range) => {
                setPageRange(range);
                void runExtraction(range);
              }}
              busy={busy}
            />
          )}

          {errorMsg && pageRangeNeeded === null && (
            <div className="error-banner">
              <AlertTriangle size={16} /> <span>{errorMsg}</span>
            </div>
          )}

          {pageRangeNeeded === null && (
            <div className="cta-row">
              <button
                className="btn-extract-cta"
                disabled={busy || !file || columns.length === 0}
                onClick={() => void runExtraction()}
              >
                {busy ? (
                  <>
                    <Loader2 size={16} className="spin" /> Extracting in RAM...
                  </>
                ) : (
                  <>
                    <Zap size={16} /> Extract Document Data <ArrowRight size={16} />
                  </>
                )}
              </button>
            </div>
          )}
          </div>
        </main>
      ) : (
        <main className="container review-container">
          {/* Document Summary Card matching Image 1 pixel-for-pixel */}
          <section className="rv-summary-card">
            <div className="rv-summary-left">
              <div className="rv-doc-icon" aria-hidden="true">
                <svg width="24" height="24" viewBox="0 0 24 24" fill="none">
                  <path
                    d="M6.25 2.25H13.75L18.75 7.25V20.5C18.75 21.1904 18.1904 21.75 17.5 21.75H6.25C5.55964 21.75 5 21.1904 5 20.5V3.5C5 2.80964 5.55964 2.25 6.25 2.25Z"
                    stroke="#334155"
                    strokeWidth="1.5"
                    strokeLinejoin="round"
                  />
                  <path
                    d="M13.5 2.25V7.5H18.75"
                    stroke="#334155"
                    strokeWidth="1.5"
                    strokeLinejoin="round"
                  />
                  {/* Classic clean PDF ribbon loop */}
                  <path
                    d="M11.6 10.6C11.3 10.1 10.9 10.2 10.9 10.8C10.9 12 11.7 13.7 12.8 14.9C13.7 15.8 14.9 16.4 15.4 16C15.9 15.6 15.3 14.9 14.2 14.9C12.7 14.9 10.6 15.6 9.3 16.5C8.5 17.1 8.1 17.7 8.5 18C8.9 18.3 9.7 17.6 10.5 16.2C11.4 14.5 11.9 12.3 11.6 10.6Z"
                    stroke="#334155"
                    strokeWidth="1.25"
                    strokeLinecap="round"
                    strokeLinejoin="round"
                  />
                </svg>
              </div>
              <div className="rv-summary-copy">
                <h2 className="rv-filename">{review.meta.file_name}</h2>
                <div className="rv-meta-line">
                  {review.fileSizeBytes ? (
                    <>
                      <span>Size: {(review.fileSizeBytes / 1024).toFixed(1)} KB</span>
                      <span className="rv-dot">•</span>
                    </>
                  ) : null}
                  <span>Pages: {review.meta.pages_processed}</span>
                  {review.elapsedSec ? (
                    <>
                      <span className="rv-dot">•</span>
                      <span>Parsed in {review.elapsedSec}s</span>
                    </>
                  ) : null}
                  <span className="rv-dot">•</span>
                  <span>
                    {review.meta.ai_used
                      ? "Hybrid Agent Verification (Regex + Gemini AI)"
                      : "Hybrid Agent Verification (Regex + Schema Match)"}
                  </span>
                </div>
                <div className="rv-verified-pill">
                  <span className="rv-check-solid" aria-hidden="true">
                    <svg width="9" height="9" viewBox="0 0 12 12" fill="none">
                      <path
                        d="M2.5 6.2L5 8.7L9.7 3.5"
                        stroke="#FFFFFF"
                        strokeWidth="2.1"
                        strokeLinecap="round"
                        strokeLinejoin="round"
                      />
                    </svg>
                  </span>
                  {review.meta.missing_fields_count === 0
                    ? "Extraction Verified · 100% Schema Match"
                    : `Extraction Verified · ${review.meta.missing_fields_count} missing field(s)`}
                </div>
              </div>
            </div>
            <div className="rv-summary-right">
              Processed strictly in volatile RAM.
              <br />
              No database, no disk caching,
              <br />
              zero persistent storage.
            </div>
          </section>

          {/* Controls Bar matching Image 1 */}
          <div className="rv-controls">
            <div className="rv-control-stack">
              <div className="rv-control-line">
                <span className="rv-control-label">Date format:</span>
                <div className="rv-seg">
                  <button
                    className={review.dateFormat === "DD/MM/YYYY" ? "active" : ""}
                    onClick={() => review.dateFormat !== "DD/MM/YYYY" && toggleDateFormat()}
                  >
                    DD/MM/YYYY
                  </button>
                  <button
                    className={review.dateFormat === "MM/DD/YYYY" ? "active" : ""}
                    onClick={() => review.dateFormat !== "MM/DD/YYYY" && toggleDateFormat()}
                  >
                    MM/DD/YYYY
                  </button>
                </div>
              </div>

              <div className="rv-control-line">
                <span className="rv-control-label">Export format:</span>
                <div className="rv-seg">
                  <button
                    className={outputFormat === "xlsx" ? "active" : ""}
                    onClick={() => setOutputFormat("xlsx")}
                  >
                    Excel (.xlsx)
                  </button>
                  <button
                    className={outputFormat === "csv" ? "active" : ""}
                    onClick={() => setOutputFormat("csv")}
                  >
                    CSV (.csv)
                  </button>
                  <button
                    className={outputFormat === "json" ? "active" : ""}
                    onClick={() => setOutputFormat("json")}
                  >
                    JSON (.json)
                  </button>
                </div>
              </div>
            </div>

            <div className="rv-action-btns">
              <button className="rv-btn-download" onClick={() => handleDownload(outputFormat)}>
                <Download size={15} /> Download{" "}
                {outputFormat === "xlsx"
                  ? "Spreadsheet (.xlsx)"
                  : outputFormat === "csv"
                    ? "CSV (.csv)"
                    : "JSON (.json)"}
              </button>
              <button className="rv-btn-reset" onClick={wipeAll}>
                <Trash2 size={15} /> Clear Session &amp; Reset
              </button>
            </div>
          </div>

          {outputFormat === "csv" ? (
            <section className="card preview-card">
              <div className="section-label" style={{ marginBottom: 8 }}>
                CSV Preview (formula-injection sanitized)
              </div>
              <pre className="code-preview">{buildCsvString(review.columns, review.rows)}</pre>
            </section>
          ) : outputFormat === "json" ? (
            <section className="card preview-card">
              <div className="section-label" style={{ marginBottom: 8 }}>
                JSON Preview
              </div>
              <pre className="code-preview">{buildJsonString(review.columns, review.rows)}</pre>
            </section>
          ) : (() => {
            const totalFields = review.rows.length * review.columns.length;
            const missingFields = review.rows.reduce(
              (acc, r) =>
                acc +
                review.columns.filter((c) => {
                  const v = r[c.key];
                  return v === null || v === undefined || v === "";
                }).length,
              0
            );
            const foundFields = totalFields - missingFields;
            const pageLabel = `${review.meta.pages_processed} ${
              review.meta.pages_processed === 1 ? "page" : "pages"
            }`;
            const methodLabel = review.meta.ai_used ? "Regex + AI" : "Regex only";
            return (
              <>
                <div className="rv-stats-line" aria-live="polite">
                  <span>{pageLabel}</span>
                  <span className="rv-dot">·</span>
                  <span>
                    {foundFields}/{totalFields} fields found
                  </span>
                  <span className="rv-dot">·</span>
                  <span>{missingFields} missing</span>
                  {review.elapsedSec ? (
                    <>
                      <span className="rv-dot">·</span>
                      <span>Parsed in {review.elapsedSec}s</span>
                    </>
                  ) : null}
                  <span className="rv-dot">·</span>
                  <span>Method: {methodLabel}</span>
                </div>

                <section className="rv-table-card">
                  <div className="table-scroll">
                    <table className="rv-table">
                      <thead>
                        <tr>
                          <th style={{ width: 72 }}>Page</th>
                          {review.columns.map((c) => (
                            <th key={c.key}>
                              {c.label}{" "}
                              <span className="rv-type-pill">
                                {c.type === "number" ? "numeric" : c.type}
                              </span>
                            </th>
                          ))}
                          <th style={{ width: 76, textAlign: "center" }}>Actions</th>
                        </tr>
                      </thead>
                      <tbody>
                        {review.rows.map((row, rIdx) => (
                          <tr key={row._row_id ?? rIdx}>
                            <td>
                              <span className="rv-page-pill">p. {row._page}</span>
                            </td>
                            {review.columns.map((c) => {
                              const val = row[c.key];
                              const isMissing = val === null || val === undefined || val === "";
                              return (
                                <td key={c.key}>
                                  <div className={`rv-cell-wrap ${isMissing ? "missing" : ""}`}>
                                    <input
                                      className={`rv-cell-input ${isMissing ? "missing" : ""}`}
                                      placeholder="— Not found"
                                      value={isMissing ? "" : String(val)}
                                      onChange={(e) => updateCell(rIdx, c, e.target.value)}
                                    />
                                    {isMissing && <span className="rv-missing-dot" />}
                                  </div>
                                </td>
                              );
                            })}
                            <td style={{ textAlign: "center" }}>
                              <button
                                className="rv-trash-btn"
                                title="Delete row"
                                onClick={() => deleteRow(rIdx)}
                              >
                                <Trash2 size={15} />
                              </button>
                            </td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </div>
                </section>
              </>
            );
          })()}

          <div className="rv-footnote">
            <ShieldCheck size={13} /> Session Privacy: Extracted data is retained temporarily in
            browser <strong>sessionStorage</strong> only. Downloading or closing this tab completely
            purges all transient data.
          </div>
        </main>
      )}
    </div>
  );
}
