/** Grafik tren penjualan (M-059/M-060): hari tanpa laporan = kosong, garis berhenti di hari lengkap terakhir, dan kalimat
 * pembanding menyebut jendela yang benar-benar dihitung. */
import { render, screen } from "@testing-library/react";
import SalesTrendChart, { trendModel } from "../SalesTrendChart";

const day = (date, total, extra = {}) => ({
  date, total, trx: total ? 5 : 0, reported_outlets: 7, expected_outlets: 7, complete: true, ...extra,
});
const NOT_YET = { reported_outlets: 0, complete: false };
const SERIES = [
  day("2026-12-20", 100), day("2026-12-21", 200), day("2026-12-22", 300),
  day("2026-12-23", 90, { reported_outlets: 3, complete: false }), day("2026-12-24", null, NOT_YET),
];
const COMPARISON = { start: "2026-11-23", end: "2026-12-19", total: 1000, delta_pct: 2.9, reported_days: 3 };

test("garis berhenti di hari lengkap terakhir; hari yang belum lengkap tidak ikut rata-rata", () => {
  const m = trendModel(SERIES, COMPARISON, 3);
  expect(m.rows.map((r) => r.total)).toEqual([100, 200, 300, null, null]);
  expect(m.rows[3].pending).toBe(90);       // tetap tampak sebagai titik, bukan bagian garis
  expect(m.rows[4].pending).toBeNull();
  expect(m.mean).toBe(200);
  expect(m.last).toMatchObject({ date: "2026-12-22", total: 300 });
});

test("lencana memakai pembanding dari server dan menyebut rentangnya", () => {
  render(<SalesTrendChart series={SERIES} comparison={COMPARISON} days={3} />);
  const badge = screen.getByTestId("sales-trend-growth");
  expect(badge).toHaveTextContent("+2,9%");
  expect(badge).toHaveTextContent("vs 3 hari sebelumnya");
  expect(badge).not.toHaveTextContent("previous period");
  expect(screen.getByTestId("sales-trend-pending")).toHaveTextContent("3 dari 7 toko");
  expect(screen.getByTestId("sales-trend-pending")).toHaveTextContent("belum ada laporan");
});

test("pembanding tanpa data yang cukup → kalimat, bukan persen", () => {
  render(<SalesTrendChart series={SERIES} comparison={{ ...COMPARISON, delta_pct: null }} days={3} />);
  expect(screen.queryByTestId("sales-trend-growth")).toBeNull();
  expect(screen.getByText(/belum cukup laporan/i)).toBeInTheDocument();
});

test("deret lama (hanya {date,total}, hari kosong = 0): nol dianggap belum ada laporan, paruh yang dibandingkan disebut", () => {
  const old = [0, 100, 100, 100, 110, 110, 110, 0].map((total, i) => ({ date: `2026-12-${17 + i}`, total }));
  const m = trendModel(old);
  expect(m.rows[7].total).toBeNull();
  expect(m.rows[0].total).toBeNull();
  render(<SalesTrendChart series={old} />);
  // s.d. 23 Des (hari ini kosong): 3 hari terakhir 330 vs 3 hari sebelumnya 300 — dulu 24 Des = 0 ikut dihitung
  expect(screen.getByTestId("sales-trend-growth")).toHaveTextContent("+10,0% 3 hari terakhir vs 3 hari sebelumnya");
});

test("semua hari kosong → pernyataan belum ada laporan", () => {
  render(<SalesTrendChart series={[day("2026-12-24", null, NOT_YET)]} />);
  expect(screen.getByText(/Belum ada laporan penjualan/)).toBeInTheDocument();
});

test("deret tanpa hitungan toko yang sudah memakai null: Rp 0 adalah laporan sungguhan", () => {
  const m = trendModel([{ date: "2026-12-21", total: 100 }, { date: "2026-12-22", total: null }, { date: "2026-12-23", total: 0 }]);
  expect(m.rows.map((r) => r.total)).toEqual([100, null, 0]);
});

test("null dari drilldown (hari kosong) tidak masuk rata-rata maupun persen", () => {
  const total = [100, null, 100, 110, null, 110];
  const m = trendModel(total.map((t, i) => ({ date: `2026-12-${18 + i}`, total: t })));
  expect(m.mean).toBe(105);                       // bukan 70 (420 / 6 hari)
  expect(m.rows[2].movingAvg).toBe(100);          // bukan 67
  expect(m.growth.pct).toBeCloseTo(10);
  // jumlah hari terlapor tidak sebanding (3 vs 1) → tidak ada persen sama sekali
  expect(trendModel([null, null, 100, 110, 110, 110].map((t, i) => ({ date: `2026-12-${18 + i}`, total: t }))).growth).toBeNull();
});
