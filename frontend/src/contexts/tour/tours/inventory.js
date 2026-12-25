/** Inventory portal tour definitions — Full specific coverage. */

// ─── Inventory Home ───────────────────────────────────────────────
const inventoryHomeTour = {
  name: "Inventory Home",
  description: "Overview stok, low stock alert, transfer, dan opname.",
  steps: [
    {
      target: "[data-testid='inventory-welcome']",
      title: "Inventory Overview",
      content: "Pantau **stok semua outlet**, lakukan transfer, adjustment, atau jalankan opname dari sini.",
      placement: "bottom",
      disableBeacon: true,
      variant: "hero",
    },
    {
      target: "[data-testid='inventory-outlet-picker']",
      title: "Pilih Outlet",
      content: "Filter inventory berdasarkan outlet. Jika user punya akses penuh, bisa lihat seluruh outlet sekaligus.",
      placement: "bottom",
    },
    {
      target: "[data-testid='inventory-kpi-strip']",
      title: "KPI Inventory",
      content: "**Total Inventory Value** (moving average), **Item Count**, **Low Stock count**, dan **Opname session aktif**.",
      placement: "bottom",
    },
    {
      target: "[data-testid='inventory-quick-actions']",
      title: "Quick Actions",
      content: "Akses cepat ke:\n\n• **Cek Stock** — balance matrix\n• **Low Stock** — items below par\n• **Transfer** — pindah stok antar outlet\n• **Adjustment** — koreksi qty\n• **Opname** — stock count fisik",
      placement: "top",
    },
    {
      target: "[data-testid='low-stock-widget']",
      title: "Low Stock Alert",
      content: "Items di bawah par level. **Aksi cepat**: klik tombol untuk raise PR ke procurement.",
      placement: "top",
      variant: "tip",
    },
  ],
};

// ─── Stock Balance ────────────────────────────────────────────────
const inventoryBalanceTour = {
  name: "Stock Balance — Matrix Stok",
  description: "Lihat stok per item per outlet dalam format list atau matrix.",
  steps: [
    {
      target: "[data-testid='stock-balance-page']",
      title: "Stock Balance",
      content: "Lihat posisi **stok real-time** per item per outlet. Tersedia dua tampilan: **List** (per item) dan **Matrix** (item × outlet).",
      placement: "center",
      disableBeacon: true,
      variant: "hero",
    },
    {
      target: "[data-testid='bal-view-toggle']",
      title: "Toggle View: List vs Matrix",
      content: "**List** — lebih mudah untuk cari satu item spesifik.\n**Matrix** — lihat semua outlet sekaligus, ideal untuk perbandingan cepat.",
      placement: "bottom",
    },
    {
      target: "[data-testid='bal-filters']",
      title: "Filter Stok",
      content: "Filter berdasarkan **outlet** dan **nama item**. Centang **Tampilkan Low Stock Only** untuk focus ke items yang perlu replenishment.",
      placement: "bottom",
    },
    {
      target: "[data-testid='bal-table-card']",
      title: "Nilai Moving Average",
      content: "Kolom **Value** = qty × harga moving average. Klik baris untuk lihat **history movement** item tersebut.",
      placement: "top",
    },
    {
      target: "[data-testid='bal-table-card']",
      title: "Stok Negatif",
      content: "Qty negatif ditandai **merah**. Ini bisa terjadi jika sales dicatat sebelum GR masuk. Segera lakukan adjustment untuk koreksi.",
      placement: "top",
      variant: "tip",
    },
  ],
};

// ─── Movements ────────────────────────────────────────────────────
const inventoryMovementsTour = {
  name: "Movement Journal — Riwayat Pergerakan",
  description: "Timeline keluar-masuk barang per item dan outlet.",
  steps: [
    {
      target: "[data-testid='inventory-movements-page']",
      title: "Movement Journal",
      content: "Seluruh **pergerakan stok** tercatat di sini: masuk (GR, transfer in) dan keluar (DS usage, transfer out, adjustment).",
      placement: "center",
      disableBeacon: true,
      variant: "hero",
    },
    {
      target: "[data-testid='movements-filters']",
      title: "Filter Movement",
      content: "Filter berdasarkan:\n\n• **Outlet** — lokasi pergerakan\n• **Tipe** — IN/OUT/TRANSFER/ADJUSTMENT\n• **Tanggal** — rentang waktu",
      placement: "bottom",
    },
    {
      target: "[data-testid='movements-table-card']",
      title: "Baca Movement Journal",
      content: "Setiap baris menunjukkan:\n\n• **Tipe** pergerakan (masuk/keluar)\n• **Qty** dan **unit**\n• **Harga** saat pergerakan\n• **Referensi** (GR no / DS no)",
      placement: "top",
      variant: "tip",
    },
  ],
};

// ─── Opname ───────────────────────────────────────────────────────
const inventoryOpnameTour = {
  name: "Stock Opname — Hitung Stok Fisik",
  description: "Jalankan sesi opname dan rekonsiliasi variance.",
  steps: [
    {
      target: "[data-testid='opname-list-page']",
      title: "Stock Opname",
      content: "**Stock count fisik** untuk verifikasi stok sistem vs aktual. Selisih kecil langsung dibukukan; selisih di atas batas menunggu disahkan manajer gudang atau keuangan.",
      placement: "center",
      disableBeacon: true,
      variant: "hero",
    },
    {
      target: "[data-testid='opn-header-card']",
      title: "Buat Sesi Opname Baru",
      content: "Klik **Mulai Opname**, lalu pilih toko dan periodenya: bulan ini, atau bulan lalu selama bukunya belum ditutup. Selisih bulan lalu dicatat per hari terakhir bulan itu. Tim toko dan tim gudang sama-sama bisa menghitung.",
      placement: "bottom",
    },
    {
      target: "[data-testid='opn-table-card']",
      title: "Daftar Sesi Opname",
      content: "Status sesi:\n\n• **Dalam Proses** — hasil hitung masih bisa diisi\n• **Menunggu Approval** — selisih di atas batas, stok belum berubah sampai manajer gudang atau keuangan mengesahkan\n• **Posted** — stok sudah disesuaikan",
      placement: "top",
    },
    {
      target: "[data-testid='opn-table-card']",
      title: "AI Variance Explainer",
      content: "Setelah input qty fisik, klik **Analisis AI** untuk penjelasan otomatis penyebab variance. Berguna untuk laporan ke manajemen.",
      placement: "top",
      variant: "tip",
    },
  ],
};

// ─── Transfers ───────────────────────────────────────────────────
const inventoryTransfersTour = {
  name: "Transfer Stok Antar Outlet",
  description: "Pindahkan stok dari outlet A ke B dengan traceability.",
  steps: [
    {
      target: "[data-testid='transfer-list-page']",
      title: "Transfer Stok",
      content: "Pindahkan stok antar outlet. Setiap transfer tercatat di movement journal kedua outlet (keluar di asal, masuk di tujuan).",
      placement: "center",
      disableBeacon: true,
      variant: "hero",
    },
    {
      target: "[data-testid='trf-header-card']",
      title: "Buat Transfer Baru",
      content: "Klik **+ Transfer**. Isi toko asal, toko tujuan, barang, dan jumlah, lalu klik **Kirim**. Stok toko asal berkurang dan toko tujuan diberi tahu.",
      placement: "bottom",
    },
    {
      target: "[data-testid='trf-table-card']",
      title: "Status Transfer",
      content: "**Dalam Perjalanan** → stok sedang dalam perjalanan.\n**Diterima** → outlet tujuan sudah konfirmasi penerimaan.\n\nOrang di toko tujuan menghitung lalu menerima; yang mengirim tidak bisa menerimanya sendiri. Bila kurang, alasannya wajib diisi.",
      placement: "top",
      variant: "tip",
    },
  ],
};

// ─── Adjustment ──────────────────────────────────────────────────
const inventoryAdjustmentTour = {
  name: "Inventory Adjustment — Koreksi Stok",
  description: "Cara melakukan koreksi stok karena kerusakan, expired, atau koreksi fisik.",
  steps: [
    {
      target: "[data-testid='inventory-adjustment-page']",
      title: "Stock Adjustment",
      content: "Koreksi **stok manual** untuk:\n\n• **Kerusakan** (damage)\n• **Kedaluwarsa**\n• **Kehilangan** (loss/theft)\n• **Koreksi** (physical count variance)",
      placement: "center",
      disableBeacon: true,
      variant: "hero",
    },
    {
      target: "[data-testid='adj-outlet-filter']",
      title: "Pilih Outlet",
      content: "Pilih **outlet** tempat stok akan di-adjust.",
      placement: "bottom",
    },
    {
      target: "[data-testid='adj-new']",
      title: "Buat Adjustment Baru",
      content: "Pilih **jenis** dulu (Terbuang, Rusak, Kedaluwarsa, Koreksi kurang, atau Koreksi tambah), lalu isi item dan jumlahnya tanpa tanda minus. Layar menulis akibatnya, misalnya \"Stok 12 kg menjadi 9 kg\". Adjustment perlu **approval** sebelum stok berubah.",
      placement: "bottom",
    },
    {
      target: "[data-testid='adj-table']",
      title: "Status Adjustment",
      content: "**Draft** → **Menunggu** → **Disetujui** (stok ter-update) atau **Ditolak**.",
      placement: "top",
      variant: "tip",
    },
  ],
};

// ─── Stock Movements Hub ─────────────────────────────────────────
const inventoryMovementsHubTour = {
  name: "Stock Movements Hub",
  description: "Satu halaman untuk semua pergerakan stok: history, transfers, adjustments.",
  steps: [
    {
      target: "[data-testid='stock-movements-hub']",
      title: "Stock Movements Hub",
      content: "Satu halaman untuk semua **pergerakan stok**:\n\n• **History** — movement journal lengkap\n• **Transfers** — perpindahan antar outlet\n• **Adjustments** — koreksi stok manual",
      placement: "center",
      disableBeacon: true,
      variant: "hero",
    },
    {
      target: "[data-testid='movements-tabs']",
      title: "Navigasi Antar Modul",
      content: "Klik tab untuk beralih antar modul. Semua data ter-refresh saat ganti tab. Filter di tiap tab independen.",
      placement: "bottom",
    },
    {
      target: "[data-testid='movements-tabs']",
      title: "Tips Penggunaan",
      content: "• Gunakan tab **History** untuk audit trail lengkap\n• Tab **Transfers** untuk monitor stok dalam perjalanan\n• Tab **Adjustments** untuk approve koreksi yang pending",
      placement: "bottom",
      variant: "tip",
    },
  ],
};

// ─── Low Stock Alert ─────────────────────────────────────────────
const inventoryLowStockTour = {
  name: "Low Stock Alert",
  description: "Monitor item di bawah par level dan buat PR otomatis.",
  steps: [
    {
      target: "[data-testid='low-table-card']",
      title: "Low Stock Alert",
      content: "Daftar semua **item di bawah par level** di setiap outlet. Diurutkan berdasarkan severity (Critical → High → Medium → Low).",
      placement: "center",
      disableBeacon: true,
      variant: "hero",
    },
    {
      target: "[data-testid='low-toolbar']",
      title: "Filter & Aksi",
      content: "Filter berdasarkan outlet dan severity. Centang items yang ingin di-PR, lalu klik **Buat PR** untuk raise Purchase Request ke procurement otomatis.",
      placement: "bottom",
    },
    {
      target: "[data-testid='low-create-pr']",
      title: "Create PR dari Low Stock",
      content: "Klik **Buat PR** untuk generate PR langsung ke procurement. PR akan mengisi qty berdasarkan selisih stok saat ini vs par level.",
      placement: "bottom",
      variant: "tip",
    },
  ],
};

// ─── Inventory Valuation ──────────────────────────────────────────────
const inventoryValuationTour = {
  name: "Inventory Valuation",
  description: "Nilai stok (asset value) per outlet pada tanggal tertentu.",
  steps: [
    {
      target: "[data-testid='inventory-valuation-page']",
      title: "Inventory Valuation",
      content: "Lihat **nilai persediaan** (rupiah) seluruh outlet — basis aset lancar di neraca.",
      placement: "center",
      disableBeacon: true,
      variant: "hero",
    },
    {
      target: "[data-testid='val-kpi-strip']",
      title: "Ringkasan Nilai",
      content: "KPI total: **nilai stok**, jumlah item, dan outlet tercakup pada tanggal valuasi.",
      placement: "bottom",
    },
    {
      target: "[data-testid='val-asof']",
      title: "As-of Date",
      content: "Pilih **tanggal valuasi** untuk lihat nilai stok historis (mis. akhir bulan untuk closing).",
      placement: "bottom",
    },
    {
      target: "[data-testid='val-by-outlet-card']",
      title: "Breakdown per Outlet",
      content: "Rincian nilai stok **per outlet** + kontribusi persentase. Klik untuk drill ke detail item.",
      placement: "top",
      variant: "tip",
    },
  ],
};


// ─── Pemakaian & Waste (/inventory/usage) ────────────────────────────
const inventoryUsageTour = {
  name: "Pemakaian & Waste",
  description: "Pemakaian bahan menurut resep vs kenyataan, waste, dan saran transfer antar toko.",
  steps: [
    { target: "[data-testid='inventory-usage-page']", title: "Pemakaian & Waste", content: "Bandingkan pemakaian bahan **menurut resep** (teoretis) dengan **kenyataan**, pantau waste, dan lihat saran transfer antar toko.", placement: "center", disableBeacon: true, variant: "hero" },
    { target: "[data-testid='usage-tabs']", title: "Pilih analisis", content: "**Teoretis vs aktual**, **Waste**, atau **Saran transfer**.", placement: "bottom" },
    { target: "[data-testid='usage-range']", title: "Rentang", content: "Hitung untuk 7, 30, atau 90 hari terakhir. Konteks brand/toko di TopNav ikut dipakai.", placement: "bottom" },
    { target: "[data-testid='usage-kpi']", title: "Baca hasil", content: "**Lebih boros** = selisih aktual vs resep > 5%. Menu tanpa resep membuat hasil belum lengkap — lengkapi di Menu & Resep.", placement: "bottom", variant: "tip" },
  ],
};

// ─── Hampir Kedaluwarsa (/inventory/batches) ─────────────────────────
const inventoryBatchesTour = {
  name: "Hampir Kedaluwarsa",
  description: "Batch item terlacak yang mendekati atau melewati tanggal kedaluwarsa (FEFO).",
  steps: [
    { target: "[data-testid='expiring-batches-page']", title: "Hampir Kedaluwarsa", content: "Batch item terlacak yang kedaluwarsa dalam ambang hari atau sudah lewat — pakai lebih dulu (**FEFO**) atau catat sebagai waste.", placement: "center", disableBeacon: true, variant: "hero" },
    { target: "[data-testid='exp-tile-expiring']", title: "Ringkasan", content: "Jumlah batch yang **hampir** dan **sudah** kedaluwarsa.", placement: "bottom" },
    { target: "[data-testid='exp-days']", title: "Ambang hari", content: "Ubah ambang (7/14/30 hari) untuk melihat batch lebih awal.", placement: "bottom" },
    { target: "[data-testid='exp-table-card']", title: "Daftar batch", content: "Saring per toko, lalu tindak lanjuti batch teratas lebih dulu.", placement: "top", variant: "tip" },
  ],
};

export {
  inventoryHomeTour,
  inventoryBalanceTour,
  inventoryMovementsTour,
  inventoryOpnameTour,
  inventoryTransfersTour,
  inventoryAdjustmentTour,
  inventoryMovementsHubTour,
  inventoryLowStockTour,
  inventoryValuationTour,
  inventoryUsageTour,
  inventoryBatchesTour,
};
