import { useMemo } from "react";
import { AlertTriangle, ArrowRight, Loader2, Search, Sparkles } from "lucide-react";

interface PageRangeCardProps {
  totalPages: number;
  maxPages?: number;
  value: string;
  onChange: (next: string) => void;
  onExtract: (range: string) => void;
  busy: boolean;
}

function countSelectedPages(
  raw: string,
  total: number,
  maxPages: number
): { valid: boolean; count: number; overLimit: boolean } {
  const cleaned = raw.trim();
  if (!cleaned) return { valid: false, count: 0, overLimit: false };

  const pages = new Set<number>();
  for (const part of cleaned.split(",")) {
    const token = part.trim();
    if (!token) return { valid: false, count: 0, overLimit: false };
    if (token.includes("-")) {
      const bounds = token.split("-");
      if (bounds.length !== 2 || !/^\d+$/.test(bounds[0].trim()) || !/^\d+$/.test(bounds[1].trim())) {
        return { valid: false, count: 0, overLimit: false };
      }
      const a = Number(bounds[0].trim());
      const b = Number(bounds[1].trim());
      if (a < 1 || b < 1 || a > b || b > total) {
        return { valid: false, count: 0, overLimit: false };
      }
      for (let i = a; i <= b; i++) pages.add(i);
    } else if (/^\d+$/.test(token)) {
      const n = Number(token);
      if (n < 1 || n > total) return { valid: false, count: 0, overLimit: false };
      pages.add(n);
    } else {
      return { valid: false, count: 0, overLimit: false };
    }
  }

  return {
    valid: pages.size > 0,
    count: pages.size,
    overLimit: pages.size > maxPages,
  };
}

export default function PageRangeCard({
  totalPages,
  maxPages = 15,
  value,
  onChange,
  onExtract,
  busy,
}: PageRangeCardProps) {
  const effectiveValue = value.trim() || `1-${Math.min(maxPages, totalPages)}`;
  const parsed = useMemo(
    () => countSelectedPages(effectiveValue, totalPages, maxPages),
    [effectiveValue, totalPages, maxPages]
  );

  const recMax = Math.min(maxPages, totalPages);
  const presets = [
    { label: `Pages 1–${recMax} (Recommended max)`, range: `1-${recMax}` },
    ...(totalPages > 10 ? [{ label: "Pages 1–10", range: "1-10" }] : []),
    ...(totalPages > 5 ? [{ label: "First 5 pages", range: "1-5" }] : []),
  ];

  return (
    <section className="pr2-outer" aria-label="Page limit notice and page range selector">
      {/* Top warm amber notice banner matching Image 2 */}
      <div className="pr2-notice">
        <div className="pr2-notice-kicker">
          <AlertTriangle size={14} /> PAGE LIMIT NOTICE
        </div>
        <h3 className="pr2-notice-title">
          Document has {totalPages} pages (max {maxPages} per run)
        </h3>
        <p className="pr2-notice-sub">
          Please select a page range of {maxPages} pages or fewer to extract data.
        </p>
      </div>

      {/* Inner white input card matching Image 2 */}
      <div className="pr2-inner">
        <div className="pr2-label-row">
          <span className="pr2-label">Pages to extract</span>
          <span className="pr2-req">Required</span>
        </div>

        <div className={`pr2-input-wrap ${!parsed.valid || parsed.overLimit ? "invalid" : ""}`}>
          <Search size={15} className="pr2-search-icon" />
          <input
            className="pr2-input"
            value={value}
            placeholder={`Enter range (e.g., 1-${recMax}, 1-10, or 1, 3, 5)`}
            onChange={(e) => onChange(e.target.value)}
            onKeyDown={(e) => {
              if (e.key === "Enter" && parsed.valid && !parsed.overLimit && !busy) {
                onExtract(effectiveValue);
              }
            }}
          />
          <span
            className={`pr2-right-pill ${
              !parsed.valid || parsed.overLimit ? "bad" : ""
            }`}
          >
            {!parsed.valid
              ? "Invalid range"
              : parsed.overLimit
                ? `Over limit (${parsed.count}/${maxPages})`
                : `Max ${maxPages} pages`}
          </span>
        </div>

        <div className="pr2-chips">
          {presets.map((p) => {
            const active = effectiveValue === p.range;
            return (
              <button
                key={p.range}
                type="button"
                className={`pr2-chip ${active ? "active" : ""}`}
                onClick={() => onChange(p.range)}
              >
                {p.label}
              </button>
            );
          })}
        </div>

        <div className="pr2-examples">
          Examples: 1-{recMax} ({recMax} pages) · 1, 3, 5 (specific pages) · 10 (only page 10)
        </div>
      </div>

      <div className="pr2-cta-wrap">
        <button
          type="button"
          className="pr2-cta"
          disabled={busy || !parsed.valid || parsed.overLimit}
          onClick={() => onExtract(effectiveValue)}
        >
          {busy ? (
            <>
              <Loader2 size={15} className="spin" /> Extracting...
            </>
          ) : (
            <>
              <Sparkles size={15} /> Extract Data <ArrowRight size={15} />
            </>
          )}
        </button>
      </div>
    </section>
  );
}
