import * as XLSX from "xlsx";
import type { ColumnDef, ExtractedRow } from "../api";

/**
 * Prevent CSV / Excel formula injection by prefixing values starting with
 * =, +, -, or @ with a single quote.
 */
export function sanitizeFormulaCell(value: string | number | null): string | number {
  if (value === null || value === undefined) return "";
  if (typeof value === "number") return value;
  const s = String(value);
  if (s.length > 0 && ["=", "+", "-", "@"].includes(s[0])) {
    return `'${s}`;
  }
  return s;
}

function triggerDownload(blob: Blob, filename: string): void {
  const url = URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = url;
  a.download = filename;
  document.body.appendChild(a);
  a.click();
  a.remove();
  // Immediately revoke temporary Blob URL after triggering download
  URL.revokeObjectURL(url);
}

function baseName(fileName: string): string {
  return (fileName || "extracted").replace(/\.[^.]+$/, "") + "_extracted";
}

export function buildJsonString(columns: ColumnDef[], rows: ExtractedRow[]): string {
  const cleaned = rows.map((r) => {
    const obj: Record<string, string | number | null> = {};
    for (const c of columns) {
      obj[c.key] = r[c.key] ?? null;
    }
    return obj;
  });
  return JSON.stringify(cleaned, null, 2);
}

export function downloadJson(columns: ColumnDef[], rows: ExtractedRow[], fileName: string): void {
  const blob = new Blob([buildJsonString(columns, rows)], { type: "application/json" });
  triggerDownload(blob, `${baseName(fileName)}.json`);
}

function escapeCsvCell(val: string | number): string {
  const s = String(val);
  if (s.includes(",") || s.includes('"') || s.includes("\n") || s.includes("\r")) {
    return `"${s.replace(/"/g, '""')}"`;
  }
  return s;
}

export function buildCsvString(columns: ColumnDef[], rows: ExtractedRow[]): string {
  const header = columns.map((c) => escapeCsvCell(c.label)).join(",");
  const lines = rows.map((r) =>
    columns
      .map((c) => {
        const raw = r[c.key] ?? null;
        if (raw === null) return "";
        return escapeCsvCell(sanitizeFormulaCell(raw));
      })
      .join(",")
  );
  return [header, ...lines].join("\r\n");
}

export function downloadCsv(columns: ColumnDef[], rows: ExtractedRow[], fileName: string): void {
  const content = "\uFEFF" + buildCsvString(columns, rows);
  const blob = new Blob([content], { type: "text/csv;charset=utf-8" });
  triggerDownload(blob, `${baseName(fileName)}.csv`);
}

export function downloadXlsx(columns: ColumnDef[], rows: ExtractedRow[], fileName: string): void {
  const aoa: (string | number)[][] = [columns.map((c) => c.label)];
  for (const r of rows) {
    aoa.push(
      columns.map((c) => {
        const raw = r[c.key] ?? null;
        if (raw === null || raw === "") return "";
        if (c.type === "number" && typeof raw === "number") return raw;
        return sanitizeFormulaCell(raw);
      })
    );
  }
  const ws = XLSX.utils.aoa_to_sheet(aoa);
  ws["!cols"] = columns.map((c) => ({ wch: Math.max(14, c.label.length + 4) }));
  const wb = XLSX.utils.book_new();
  XLSX.utils.book_append_sheet(wb, ws, "Extracted");
  const out = XLSX.write(wb, { bookType: "xlsx", type: "array" });
  const blob = new Blob([out], {
    type: "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
  });
  triggerDownload(blob, `${baseName(fileName)}.xlsx`);
}
