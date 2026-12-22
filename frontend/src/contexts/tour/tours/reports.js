/** Laporan (Manajemen › Laporan): Report Center (/reports) + pola halaman laporan Excel (/reports/*). */

// ─── Report Center (/reports) ────────────────────────────────────────
const reportsCatalogTour = {
  name: "Report Center",
  description: "Satu tempat semua laporan: ekspor Excel lintas modul dan laporan keuangan di layar.",
  steps: [
    { target: "[data-testid='reports-catalog']", title: "Report Center", content: "**Satu pintu laporan**: ekspor Excel penjualan, persediaan, pembelian & keuangan, plus pintasan laporan keuangan di layar. Hanya laporan yang boleh Anda buka yang tampil.", placement: "center", disableBeacon: true, variant: "hero" },
    { target: "[data-testid='report-category-sales']", title: "Pilih laporan", content: "Laporan dikelompokkan per area. Klik kartu → atur filter → **Ekspor Excel**.", placement: "bottom" },
    { target: "[data-testid='report-category-finance-screen']", title: "Laporan keuangan di layar", content: "Trial Balance, P&L, Neraca, Cashflow, analisis periode, pivot & custom report — sama dengan menu **Laporan › Laporan Keuangan**.", placement: "top", variant: "tip" },
  ],
};

// ─── Halaman laporan Excel (/reports/<laporan>) — satu tour untuk semua (layout ReportPage di reportKit.jsx) ──
const reportPageTour = {
  name: "Ekspor Laporan Excel",
  description: "Atur filter, ekspor ke Excel, dan buka data yang sama di layar.",
  steps: [
    { target: "[data-testid='report-filter-fields']", title: "Atur filter", content: "Isi periode, toko, brand, atau filter lain. **Filter kosong = semua data**; konteks brand/toko di TopNav ikut dipakai.", placement: "bottom", disableBeacon: true },
    { target: "[data-testid='report-export-bar']", title: "Ekspor Excel", content: "Unduh laporan sebagai **.xlsx** — nama file membawa konteks (Group / brand / toko).", placement: "top" },
    { target: "[data-testid='report-view-onscreen']", title: "Lihat di layar", content: "Buka data yang sama langsung di modulnya (tampil bila Anda punya izinnya).", placement: "bottom" },
    { target: "[data-testid='report-back-to-catalog']", title: "Laporan lain", content: "Kembali ke **Report Center** untuk memilih laporan lain.", placement: "bottom", variant: "tip" },
  ],
};

export { reportsCatalogTour, reportPageTour };
