/** M-065: PDF laporan = dokumen teks (angka utuh, bisa dicari, kecil), bukan foto layar. */
import { TextDecoder, TextEncoder } from "util";

Object.assign(global, { TextEncoder, TextDecoder });          // dibutuhkan jspdf, tidak ada di jsdom lama
const { buildExecReport } = require("../execReportPdf");

const DATA = {
  scopeLabel: "Semua brand",
  period: "2026-12",
  printedAt: "24 Des 2026 10:00",
  filters: ["Toko: CFS, LNG"],
  kpis: {
    period: "2026-12", week_start: "2026-12-21", sales_today: null, today_reported_outlets: 0, outlets_expected: 7,
    sales_yesterday: 78902200, yesterday_reported_outlets: 7, sales_wtd: 211874100, wtd_reported_days: 3,
    sales_mtd: 1860582700, inventory_value: 97701050, inventory_item_count: 120, ap_exposure: 339719221,
    pending_validations: 2, opname_pending: 1,
    top_outlets: [{ outlet_id: "o1", outlet_name: "Coffeeshop Senopati — “Baru”", total: 234854700, trx: 1200, days: 23 }],
  },
  trend: {
    days: 30, start: "2026-11-24", end: "2026-12-23", total: 2438871600, avg_daily: 81295720,
    comparison: { start: "2026-10-25", end: "2026-11-23", total: 2369803800, delta_pct: 2.91 },
    series: Array.from({ length: 31 }, (_, i) => ({
      date: new Date(Date.UTC(2026, 10, 24 + i)).toISOString().slice(0, 10), total: i === 30 ? null : 80000000 + i, trx: 10,
      reported_outlets: i === 30 ? 0 : 7, expected_outlets: 7, complete: i !== 30,
    })),
  },
  brandMix: { rows: [{ brand_id: "b", brand_name: "The Coffeeshop", total: 723886500, trx: 5000, share_pct: 38.9 }] },
  apAging: { grand_total: 339719221, buckets: { current: 300000000, d_30: 39719221 }, top_vendors: [{ vendor_name: "PT Sayur", total: 100500000 }] },
};
// Teks PDF tanpa kompresi: `(…) Tj`
const textOf = (doc) => [...doc.output().matchAll(/\(((?:\\.|[^\\)])*)\) Tj/g)].map((m) => m[1].replace(/\\([()\\])/g, "$1")).join("\n");

test("angka utuh, teks bisa dicari, tanpa tombol, di bawah 1 MB", () => {
  const doc = buildExecReport(DATA, { compress: false });
  const text = textOf(doc);
  for (const s of ["Rp 1.860.582.700", "Rp 211.874.100", "Rp 97.701.050", "Rp 339.719.221", "Belum ada laporan",
    "Rp 78.902.200", "Rp 2.438.871.600", "+2,9%", "The Coffeeshop", "Rp 723.886.500", "PT Sayur", "Toko: CFS, LNG",
    "Semua brand", "Rp 234.854.700"]) expect(text).toContain(s);
  expect(text).not.toMatch(/Ekspor PDF|Live mati|Tanya/);
  expect(doc.output()).not.toContain("/Subtype /Image");
  expect(doc.output("arraybuffer").byteLength).toBeLessThan(1_000_000);
});

test("bagian tanpa data dilewati (preset yang tidak memuat tren/AP)", () => {
  const text = textOf(buildExecReport({ ...DATA, trend: null, brandMix: undefined, apAging: null, kpis: [] }, { compress: false }));
  expect(text).toContain("Sales Analytics");
  expect(text).not.toContain("AP Aging");
});
