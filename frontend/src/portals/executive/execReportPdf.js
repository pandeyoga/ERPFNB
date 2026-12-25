/**
 * PDF laporan Sales Analytics sebagai DOKUMEN teks (M-065) — dulu foto layar (html2canvas): angka kartu ikut terpotong
 * ("Rp 1.860.582" untuk Rp 1.860.582.700), tombol ikut tercetak, dan berkas 3 halaman 41 MB.
 *
 * Modul ini dimuat saat tombol Ekspor ditekan (`await import("./execReportPdf")`) supaya jspdf tidak ikut bundle halaman.
 * Data = hasil query yang sedang tampil di layar; bagian yang tidak dimuat (preset dashboard) dilewati.
 */
import { jsPDF } from "jspdf";
import { fmtDate, fmtNumber, fmtRp } from "@/lib/format";
import { NOT_REPORTED, todaySales, weekSales } from "./salesReport";

const M = 14;                 // margin (mm)
const INK = [30, 32, 44];
const MUTED = [105, 108, 122];
const RULE = [215, 217, 226];
const ACCENT = [91, 95, 227];
const AGING = [["current", "Belum jatuh tempo"], ["d_30", "1-30 hari"], ["d_60", "31-60 hari"], ["d_90", "61-90 hari"], ["d_90p", "Lebih dari 90 hari"]];

/** Huruf bawaan PDF hanya mengenal Latin-1: samakan tanda baca, ganti huruf lain agar tidak menjadi simbol acak. */
const plain = (v) => String(v ?? "-")
  .replace(/[\u00a0\u202f]/g, " ").replace(/[\u2010-\u2015\u2212]/g, "-")
  .replace(/[\u2018\u2019]/g, "'").replace(/[\u201c\u201d]/g, '"').replace(/\u2026/g, "...")
  .replace(/[^\u0020-\u00ff]/g, "?");
const pct = (v) => `${v >= 0 ? "+" : ""}${Number(v).toFixed(1).replace(".", ",")}%`;
const share = (part, total) => (total > 0 ? `${((part / total) * 100).toFixed(1).replace(".", ",")}%` : "-");

export function buildExecReport(data, { compress = true } = {}) {
  const { scopeLabel, period, printedAt, filters = [], kpis, trend, brandMix, apAging } = data;
  const k = kpis || {};
  const doc = new jsPDF({ orientation: "p", unit: "mm", format: "a4", compress });
  const W = doc.internal.pageSize.getWidth();
  const H = doc.internal.pageSize.getHeight();
  const right = W - M;
  let y = M + 4;

  const room = (h) => { if (y + h > H - M - 6) { doc.addPage(); y = M + 4; } };
  const text = (s, x, { size = 9, bold = false, color = INK, align = "left" } = {}) => {
    doc.setFont("helvetica", bold ? "bold" : "normal").setFontSize(size).setTextColor(...color);
    doc.text(plain(s), x, y, { align });
  };
  const fit = (s, width) => {                              // hanya NAMA yang boleh dipotong; angka selalu utuh
    let t = plain(s);
    if (doc.getTextWidth(t) <= width) return t;
    while (t && doc.getTextWidth(`${t}...`) > width) t = t.slice(0, -1);
    return `${t}...`;
  };
  const rule = (color = RULE) => { doc.setDrawColor(...color).setLineWidth(0.2).line(M, y, right, y); };
  const section = (title, note, rows = 1) => {
    room(20 + 5 * Math.min(rows, 12));
    y += 4;
    text(title, M, { size: 11, bold: true });
    if (note) text(note, right, { size: 8, color: MUTED, align: "right" });
    y += 2; rule(); y += 5;
  };
  /** cols = [{ label, x, align }]; kolom pertama = nama (boleh dipotong), sisanya rata kanan. Tabel pendek tidak dibelah halaman. */
  const table = (cols, rows) => {
    const head = () => { cols.forEach((c) => text(c.label, c.x, { size: 8, color: MUTED, align: c.align })); y += 5; };
    head();
    rows.forEach((row) => {
      if (y + 6 > H - M - 6) { doc.addPage(); y = M + 4; head(); }
      row.forEach((cell, i) => {
        doc.setFont("helvetica", "normal").setFontSize(9);
        text(i === 0 ? fit(cell, cols[0].width) : cell, cols[i].x, { align: cols[i].align });
      });
      y += 5;
    });
  };

  // Kop
  text("Sales Analytics", M, { size: 16, bold: true });
  text(`Dicetak ${printedAt}`, right, { size: 8, color: MUTED, align: "right" });
  y += 6;
  text(`${scopeLabel || "Semua brand"} - periode ${fmtDate(`${period}-01`, "MMMM YYYY")}`, M, { size: 10, color: MUTED });
  filters.forEach((f) => { y += 4.5; text(fit(f, right - M), M, { size: 8, color: MUTED }); });
  y += 3; rule(ACCENT); y += 3;

  // Ringkasan
  const today = todaySales(k);
  const week = weekSales(k);
  section("Ringkasan");
  [
    ["Revenue Hari Ini", today.value, today.sub],
    ["Revenue Minggu Ini", week.value, week.sub],
    ["Revenue periode", fmtRp(k.sales_mtd), k.opname?.final === false ? k.opname.badge : `Periode ${k.period || period}`],
    ["Nilai Inventory", fmtRp(k.inventory_value), k.inventory_item_count == null ? "" : `${fmtNumber(k.inventory_item_count)} item`],
    ["AP Exposure", fmtRp(k.ap_exposure), "Hutang belum dibayar"],
    ["Menunggu Validasi", fmtNumber(k.pending_validations), "Daily sales menunggu validasi"],
    ["Opname Aktif", fmtNumber(k.opname_pending), "Sedang berjalan"],
  ].forEach(([label, value, note]) => {
    room(7);
    text(label, M);
    text(value, M + 88, { bold: true, align: "right" });
    if (note) text(note, M + 94, { size: 8, color: MUTED });
    y += 5.5;
  });

  // Tren
  if (trend?.series?.length) {
    section("Tren Revenue", `${fmtDate(trend.start, "DD MMM YYYY")} - ${fmtDate(trend.end, "DD MMM YYYY")}`);
    const c = trend.comparison;
    text(`Total ${trend.days} hari: ${fmtRp(trend.total)}`, M, { bold: true });
    text(`Rata-rata per hari ${fmtRp(trend.avg_daily)}`, right, { align: "right" });
    y += 5;
    if (c) {
      const range = `${fmtDate(c.start, "DD MMM")} - ${fmtDate(c.end, "DD MMM")}`;
      text(c.delta_pct == null ? `Belum cukup laporan pada ${range} untuk dibandingkan.`
        : `${pct(c.delta_pct)} vs ${trend.days} hari sebelumnya (${range}: ${fmtRp(c.total)})`, M, { size: 8, color: MUTED });
      y += 4;
    }
    trendLine(trend.series, trend.end);
    dayTable(trend.series, trend.end);
  }

  /** Garis tren (vektor); terputus pada hari tanpa laporan. */
  function trendLine(series, end) {
    const h = 30;
    room(h + 6);
    const w = right - M;
    const base = y + h;
    const values = series.map((s) => (s.date <= end ? s.total : null));
    const max = Math.max(...values.filter((v) => v != null), 1);
    const at = (i) => [M + (series.length > 1 ? (i / (series.length - 1)) * w : 0), base - (values[i] / max) * (h - 2)];
    doc.setDrawColor(...RULE).setLineWidth(0.2).line(M, base, right, base);
    doc.setDrawColor(...ACCENT).setLineWidth(0.5);
    for (let i = 1; i < values.length; i += 1) {
      if (values[i] != null && values[i - 1] != null) doc.line(...at(i - 1), ...at(i));
    }
    y = base + 6;
  }

  function dayTable(series, end) {
    const COLS = 3;
    const w = (right - M) / COLS;
    const perCol = Math.ceil(series.length / COLS);
    for (let r = 0; r < perCol; r += 1) {
      room(5);
      for (let c = 0; c < COLS; c += 1) {
        const s = series[c * perCol + r];
        if (s) {
          const x = M + c * w;
          const partial = s.date > end && s.total != null;
          text(fmtDate(s.date, "DD MMM YYYY"), x, { size: 8, color: MUTED });
          text(s.total == null ? NOT_REPORTED : `${fmtRp(s.total)}${partial ? " *" : ""}`, x + w - 5,
            { size: 8, align: "right", color: s.total == null ? MUTED : INK });
        }
      }
      y += 4.2;
    }
    if (series.some((s) => s.date > end && s.total != null)) {
      room(5); text("* belum semua toko melapor; tidak ikut total dan rata-rata", M, { size: 8, color: MUTED }); y += 4.5;
    }
  }

  const brands = brandMix?.rows || [];
  if (brands.length) {
    section("Brand Mix", null, brands.length);
    table([{ label: "Brand", x: M, width: 80 }, { label: "Revenue", x: M + 120, align: "right" },
      { label: "Transaksi", x: M + 150, align: "right" }, { label: "Share", x: right, align: "right" }],
    brands.map((b) => [b.brand_name, fmtRp(b.total), fmtNumber(b.trx), share(b.share_pct, 100)]));
  }

  const outlets = k.top_outlets || [];
  if (outlets.length) {
    section("Top Outlets", `Periode ${k.period || period}`, outlets.length);
    table([{ label: "Outlet", x: M, width: 64 }, { label: "Revenue", x: M + 104, align: "right" },
      { label: "Transaksi", x: M + 126, align: "right" }, { label: "Avg Ticket", x: M + 158, align: "right" },
      { label: "Share", x: right, align: "right" }],
    outlets.map((o) => [o.outlet_name, fmtRp(o.total), fmtNumber(o.trx), fmtRp(o.trx > 0 ? o.total / o.trx : 0),
      share(o.total, k.sales_mtd)]));
  }

  if (apAging?.buckets) {
    section("AP Aging", "Hutang tingkat Group (tidak mengikuti pilihan brand/toko)", AGING.length + 1);
    table([{ label: "Umur", x: M, width: 80 }, { label: "Nominal", x: M + 120, align: "right" }, { label: "Share", x: right, align: "right" }],
      [...AGING.map(([key, label]) => [label, fmtRp(apAging.buckets[key] || 0), share(apAging.buckets[key] || 0, apAging.grand_total)]),
        ["Total", fmtRp(apAging.grand_total), ""]]);
    const vendors = apAging.top_vendors || [];
    if (vendors.length) {
      y += 2; room(15);
      table([{ label: "Vendor dengan hutang terbesar", x: M, width: 90 }, { label: "Nominal", x: M + 120, align: "right" }],
        vendors.map((v) => [v.vendor_name, fmtRp(v.total)]));
    }
  }

  const pages = doc.getNumberOfPages();
  for (let p = 1; p <= pages; p += 1) {
    doc.setPage(p);
    y = H - 8;
    text(`Halaman ${p} dari ${pages}`, right, { size: 8, color: MUTED, align: "right" });
  }
  return doc;
}

export function saveExecReport(data) {
  buildExecReport(data).save(`sales-analytics-${data.period}.pdf`);
}
