import * as XLSX from "xlsx";
import type { ColumnDef, ExtractedRow } from "../api";

/**
 * Prevent CSV / Excel formula injection by prefixing values starting with
 * =, +, -, or @ with a single quote.
 */
export function sanitizeFormulaCell(value: string | number | null | undefined): string | number {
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

// Converts 0-based column index to Excel letter (0 -> "A", 25 -> "Z", 26 -> "AA").
function colIndexToLetter(index: number): string {
  let n = index;
  let result = "";
  while (n >= 0) {
    result = String.fromCharCode((n % 26) + 65) + result;
    n = Math.floor(n / 26) - 1;
  }
  return result;
}

export function buildJsonString(columns: ColumnDef[], rows: ExtractedRow[]): string {
  const cleaned = rows.map((r) => {
    const obj: Record<string, string | number | null> = {};
    for (const c of columns) {
      obj[c.key] = (r[c.key] as string | number | null | undefined) ?? null;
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
  const hasBalanceCheck = rows.some((r) => r._balance_check === "ok" || r._balance_check === "mismatch");
  const headerRow = hasBalanceCheck ? [...columns.map((c) => c.label), "Math Check"] : columns.map((c) => c.label);
  const aoa: (string | number)[][] = [headerRow];

  for (const r of rows) {
    const line: (string | number)[] = columns.map((c) => {
      const raw = r[c.key] ?? null;
      if (raw === null || raw === "") return "";
      if (c.type === "number" && typeof raw === "number") return raw;
      return sanitizeFormulaCell(raw);
    });
    if (hasBalanceCheck) {
      line.push(r._balance_check === "mismatch" ? "MISMATCH" : r._balance_check === "ok" ? "OK" : "");
    }
    aoa.push(line);
  }

  const sheetName = rows.length > 1 ? "Transactions" : "Extracted";
  const ws = XLSX.utils.aoa_to_sheet(aoa);
  ws["!cols"] = headerRow.map((h) => ({ wch: Math.max(14, String(h).length + 4) }));
  if (rows.length > 0 && headerRow.length > 0) {
    const lastCol = colIndexToLetter(headerRow.length - 1);
    ws["!autofilter"] = { ref: `A1:${lastCol}${rows.length + 1}` };
  }

  const wb = XLSX.utils.book_new();
  XLSX.utils.book_append_sheet(wb, ws, sheetName);

  // Add live formula Summary sheet for multi-row outputs with numeric columns
  const numericCols = columns
    .map((c, idx) => ({ col: c, idx }))
    .filter(({ col }) => col.type === "number");

  if (rows.length > 1 && numericCols.length > 0) {
    const lastRow = rows.length + 1;
    const summaryRows: XLSX.CellObject[][] = [];
    // Store BOTH the cached numeric value (`v`) AND the Excel formula (`f`).
    // Why: Excel recalculates `f` live when edited, while Quick Look / pandas / readers
    // that don't evaluate formulas immediately display the exact `v` total instead of blank.
    const pushRow = (label: string, val: number, formula?: string) => {
      const labelCell: XLSX.CellObject = { t: "s", v: label };
      const valCell: XLSX.CellObject = formula
        ? { t: "n", v: Number(val.toFixed(2)), f: formula }
        : { t: "n", v: val };
      summaryRows.push([labelCell, valCell]);
    };

    const sumCol = (key: string): number =>
      rows.reduce((acc, r) => (typeof r[key] === "number" ? acc + (r[key] as number) : acc), 0);

    summaryRows.push([{ t: "s", v: "Metric" }, { t: "s", v: "Value" }]);
    pushRow("Total Rows", rows.length, `COUNTA(${sheetName}!A2:A${lastRow})`);

    let debitLetter: string | null = null;
    let creditLetter: string | null = null;
    let debitSum = 0;
    let creditSum = 0;
    for (const { col, idx } of numericCols) {
      const letter = colIndexToLetter(idx);
      const low = `${col.key} ${col.label}`.toLowerCase();
      const total = sumCol(col.key);
      if (low.includes("debit") || low.includes("withdrawal")) {
        debitLetter = letter;
        debitSum = total;
      }
      if (low.includes("credit") || low.includes("deposit")) {
        creditLetter = letter;
        creditSum = total;
      }
      if (!low.includes("balance")) {
        pushRow(`Total ${col.label}`, total, `SUM(${sheetName}!${letter}2:${letter}${lastRow})`);
      }
    }
    if (debitLetter && creditLetter) {
      pushRow(
        "Net Cash Flow (Credit - Debit)",
        creditSum - debitSum,
        `SUM(${sheetName}!${creditLetter}2:${creditLetter}${lastRow})-SUM(${sheetName}!${debitLetter}2:${debitLetter}${lastRow})`
      );
    }
    if (hasBalanceCheck) {
      const mismatches = rows.filter((r) => r._balance_check === "mismatch").length;
      pushRow("Balance Math Mismatches", mismatches);
    }

    const wsSum: XLSX.WorkSheet = {};
    summaryRows.forEach((cells, rIdx) => {
      cells.forEach((cell, cIdx) => {
        wsSum[XLSX.utils.encode_cell({ r: rIdx, c: cIdx })] = cell;
      });
    });
    wsSum["!ref"] = XLSX.utils.encode_range({
      s: { r: 0, c: 0 },
      e: { r: summaryRows.length - 1, c: 1 },
    });
    wsSum["!cols"] = [{ wch: 32 }, { wch: 18 }];
    XLSX.utils.book_append_sheet(wb, wsSum, "Summary");
  }

  const out = XLSX.write(wb, { bookType: "xlsx", type: "array" });
  const blob = new Blob([out], {
    type: "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
  });
  triggerDownload(blob, `${baseName(fileName)}.xlsx`);
}
