/**
 * csv.js — ekspor CSV di browser yang aman dibuka di Excel/LibreOffice.
 *
 * Kebijakan sama dengan backend `core/export_safe.py` (OWASP "CSV Injection", CWE-1236): teks berawalan
 * `= + - @ TAB CR` diberi prefiks `'` agar tidak menjadi formula aktif; angka murni ("-1500") dibiarkan.
 *
 *   downloadCsv("redemptions_2026-12-22.csv", ["ID", "Customer"], rows.map((r) => [r.id, r.customer_name]));
 */
const FORMULA_PREFIXES = ["=", "+", "-", "@", "\t", "\r"];
const PLAIN_NUMBER = /^[+-]?(\d+([.,]\d+)*|\d*[.,]\d+)([eE][+-]?\d+)?$/;

/** Nilai sel aman: teks mirip formula → diawali `'`; null/undefined → "". */
export function safeCell(value) {
  if (value === null || value === undefined) return "";
  const s = String(value);
  if (typeof value === "string" && FORMULA_PREFIXES.some((p) => s.startsWith(p)) && !PLAIN_NUMBER.test(s.trim())) {
    return `'${s}`;
  }
  return s;
}

/** Baris → teks CSV (setiap sel dikutip, kutip ganda di-escape). */
export function toCsv(headers, rows) {
  const line = (cells) => cells.map((c) => `"${safeCell(c).replace(/"/g, '""')}"`).join(",");
  return [line(headers), ...rows.map(line)].join("\n");
}

/** Unduh CSV (BOM UTF-8 agar Excel membaca huruf non-ASCII dengan benar). */
export function downloadCsv(filename, headers, rows) {
  const blob = new Blob(["\ufeff", toCsv(headers, rows)], { type: "text/csv;charset=utf-8" });
  const url = URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = url;
  a.download = filename;
  a.click();
  URL.revokeObjectURL(url);
}
