/** Procurement portal tour definitions — Full coverage including all pages. */

// ─── Procurement Home ────────────────────────────────────────────
const procurementHomeTour = {
  name: "Procurement Home",
  description: "Overview pembelian: PR → PO → GR.",
  steps: [
    {
      target: "[data-testid='procurement-welcome']",
      title: "Procurement Overview",
      content: "Pusat pengelolaan **pembelian** dari outlet ke vendor. Alur utama: **PR → PO → GR**.",
      placement: "bottom",
      disableBeacon: true,
      variant: "hero",
    },
    {
      target: "[data-testid='qa-kanban']",
      title: "Workboard Kanban",
      content: "**Drag & drop** untuk pindahkan PR/PO antar status. Cocok untuk view operational sehari-hari.",
      placement: "bottom",
    },
    {
      target: "[data-testid='qa-vc']",
      title: "Bandingkan Vendor",
      content: "Pilih item, bandingkan vendor berdasarkan **harga, lead time, on-time delivery, defect rate**. Rekomendasi vendor terbaik otomatis.",
      placement: "bottom",
    },
    {
      target: "[data-testid='procurement-kpi-strip']",
      title: "KPI Procurement",
      content: "Ringkasan: **PR Pending**, **PO Open**, **GR Posted**. Quick Action di kanan untuk buat PR baru.",
      placement: "bottom",
    },
  ],
};

// ─── Kanban ───────────────────────────────────────────────────────
const procurementKanbanTour = {
  name: "Workboard Kanban",
  description: "Drag & drop PR/PO antar status dengan visual pipeline.",
  steps: [
    {
      target: "[data-testid='wb-board']",
      title: "Kanban Workboard",
      content: "7 kolom pipeline dari **PR Draft → PR Approved → PO Sent → PO Received**. Drag card antar kolom untuk approve/send/post GR.",
      placement: "center",
      disableBeacon: true,
      variant: "hero",
    },
    {
      target: "[data-testid='wb-filter-outlet']",
      title: "Filter Outlet & Vendor",
      content: "Fokus ke outlet atau vendor tertentu. Cocok untuk manager outlet yang punya scope terbatas.",
      placement: "bottom",
    },
    {
      target: "[data-testid='wb-filter-days']",
      title: "Filter Periode",
      content: "Default 60 hari terakhir. Kurangi range untuk performa lebih cepat di koneksi lambat.",
      placement: "bottom",
    },
    {
      target: "[data-testid='wb-board']",
      title: "Cara Drag & Drop",
      content: "• **Drag** card dari kolom status satu ke berikutnya\n• Sistem otomatis update status dan buat JE jika diperlukan\n• Card berwarna = prioritas (merah = overdue)",
      placement: "top",
      variant: "tip",
    },
  ],
};

// ─── PR List ────────────────────────────────────────────────────────
const procurementPRListTour = {
  name: "Purchase Requests — Daftar PR",
  description: "Kelola permintaan pembelian: buat, review, approve.",
  steps: [
    {
      target: "[data-testid='pr-list-page']",
      title: "Purchase Requests",
      content: "Daftar semua **Purchase Request (PR)** dari outlet, inventory alert, dan manual procurement. PR harus di-approve sebelum bisa dibuatkan PO.",
      placement: "center",
      disableBeacon: true,
      variant: "hero",
    },
    {
      target: "[data-testid='pr-filters-card']",
      title: "Filter PR",
      content: "Filter berdasarkan **outlet** dan **sumber** (outlet request, auto-inventory, manual). Lihat PR dari outlet tertentu saja.",
      placement: "bottom",
    },
    {
      target: "[data-testid='pr-status-tabs']",
      title: "Status PR",
      content: "Status PR:\n\n• **Draft** — belum disubmit\n• **Menunggu** — menunggu approval\n• **Disetujui** — siap dibuatkan PO\n• **Ditolak** — ditolak",
      placement: "bottom",
    },
    {
      target: "[data-testid='pr-new']",
      title: "Buat PR Manual",
      content: "Klik **+ PR** untuk buat permintaan pembelian baru. Isi item, qty, dan outlet yang membutuhkan.",
      placement: "left",
    },
    {
      target: "[data-testid='pr-table-card']",
      title: "Approve & Convert ke PO",
      content: "Klik baris PR untuk detail. Dari detail: **Setujui** PR lalu klik **Buat PO dari PR** untuk buat PO ke vendor yang dipilih.",
      placement: "top",
      variant: "tip",
    },
  ],
};

// ─── PO List ────────────────────────────────────────────────────────
const procurementPOListTour = {
  name: "Purchase Orders — Daftar PO",
  description: "Buat, kirim, dan pantau purchase orders ke vendor.",
  steps: [
    {
      target: "[data-testid='po-list-page']",
      title: "Purchase Orders",
      content: "Daftar semua **Purchase Order (PO)**. PO bisa dibuat dari PR yang sudah approved, atau langsung tanpa PR.",
      placement: "center",
      disableBeacon: true,
      variant: "hero",
    },
    {
      target: "[data-testid='po-filters-card']",
      title: "Filter PO",
      content: "Filter berdasarkan **outlet** dan **vendor**. Berguna untuk cek semua PO ke satu vendor atau dari satu outlet.",
      placement: "bottom",
    },
    {
      target: "[data-testid='po-status-tabs']",
      title: "Status PO",
      content: "Status PO:\n\n• **Draft** — belum dikirim\n• **Terkirim** — sudah dikirim ke vendor\n• **Sebagian** — GR sebagian item\n• **Diterima** — semua item sudah diterima",
      placement: "bottom",
    },
    {
      target: "[data-testid='po-new']",
      title: "Buat PO Baru",
      content: "Klik **+ PO** untuk buat purchase order baru. Pilih vendor, isi item dan harga. Setelah sent, vendor menerima notifikasi.",
      placement: "left",
    },
    {
      target: "[data-testid='po-table-card']",
      title: "Kirim & GR",
      content: "Dari detail PO: klik **Kirim ke Vendor** untuk update status. Saat barang tiba, gudang atau manajer toko mencatatnya di menu **Barang Datang**; bagian pembelian juga bisa membuat **GR (Goods Receipt)** dari sini.",
      placement: "top",
      variant: "tip",
    },
  ],
};

// ─── GR List ────────────────────────────────────────────────────────
const procurementGRTour = {
  name: "Goods Receipt — Penerimaan Barang",
  description: "Posting penerimaan barang dari PO dan auto-journal AP.",
  steps: [
    {
      target: "[data-testid='gr-list-page']",
      title: "Goods Receipt (GR)",
      content: "Konfirmasi **penerimaan barang** dari vendor. GR ter-link ke PO dan otomatis buat journal AP dan update stok inventory.",
      placement: "center",
      disableBeacon: true,
      variant: "hero",
    },
    {
      target: "[data-testid='gr-list-header']",
      title: "Posting GR Baru",
      content: "Gudang & manajer toko mencatat kiriman lokasinya lewat menu **Barang Datang**. Bagian pembelian membuka PO-nya lalu membuat GR; **Posting GR** di sini untuk barang tanpa PO. Isi qty yang benar-benar diterima.",
      placement: "bottom",
    },
    {
      target: "[data-testid='gr-table-card']",
      title: "Barang Ditolak",
      content: "Di form GR, kolom **Kondisi** mencatat barang yang ditolak saat diterima: qty, alasan (busuk, rusak, tidak sesuai spesifikasi, …), dan foto bukti.\n\n• Barang ditolak tidak masuk stok & tagihan\n• Sisa PO tetap terbuka untuk kiriman ulang\n• Datanya menjadi **skor kualitas** supplier di Sourcing",
      placement: "top",
      variant: "tip",
    },
    {
      target: "[data-testid='gr-table-card']",
      title: "Auto-Journal dari GR",
      content: "Setelah GR di-post:\n\n• **Stok** di inventory otomatis bertambah\n• **AP** ke vendor otomatis tercatat\n• **Journal entry** Dr: Persediaan/Beban | Cr: AP",
      placement: "top",
    },
    {
      target: "[data-testid='gr-table-card']",
      title: "Link ke JE",
      content: "Ikon jurnal di kolom kanan menunjukkan GR sudah ter-journalkan. Klik untuk lihat detail JE yang dibuat otomatis.",
      placement: "top",
      variant: "tip",
    },
  ],
};

// ─── Vendor Compare ──────────────────────────────────────────────
const procurementVendorCompareTour = {
  name: "Bandingkan Vendor",
  description: "Satu tempat perbandingan harga: per item lintas vendor atau per PO.",
  steps: [
    {
      target: "[data-testid='vendor-comparison-page']",
      title: "Vendor Comparison",
      content: "Satu tempat perbandingan harga:\n\n• **Per item** — pilih maksimal 10 item, lihat matrix harga per vendor & skor komposit (harga 60% + recency 40%)\n• **Per PO** — bandingkan hingga 4 PO berdampingan",
      placement: "center",
      disableBeacon: true,
      variant: "hero",
    },
    {
      target: "[data-testid='vc-search-section']",
      title: "Pilih Item",
      content: "1. Cari item yang ingin dibandingkan\n2. Atur periode pembelian di kanan atas\n3. Review matrix harga per vendor (klik ikon riwayat untuk histori harga)",
      placement: "bottom",
    },
    {
      target: "[data-testid='vc-scorecard-link']",
      title: "Performa Vendor",
      content: "Lead time, on-time delivery, defect, dan skor vendor ada di **Vendor Scorecard** — satu sumber untuk performa vendor.",
      placement: "top",
      variant: "tip",
    },
  ],
};

// ─── All Vendors ──────────────────────────────────────────────────
const procurementVendorsTour = {
  name: "All Vendors — Daftar Vendor",
  description: "Lihat dan kelola semua vendor terdaftar.",
  steps: [
    {
      target: "[data-testid='procurement-vendors-page']",
      title: "All Vendors",
      content: "Daftar semua **vendor terdaftar** di sistem. Lihat profil vendor, riwayat transaksi, dan quick links ke tools analitik.",
      placement: "center",
      disableBeacon: true,
      variant: "hero",
    },
    {
      target: "[data-testid='vendor-search-bar']",
      title: "Cari Vendor",
      content: "Cari vendor berdasarkan nama, kode, atau kategori. Hasil pencarian real-time.",
      placement: "bottom",
    },
    {
      target: "[data-testid='vendor-quicklinks']",
      title: "Quick Links",
      content: "Akses cepat ke tool analitik vendor:\n\n• **Comparison** — bandingkan harga antar vendor\n• **Scorecard** — performa vendor berdasarkan historis\n• **AI Recommend** — rekomendasi vendor terbaik AI\n• **Catalog** — katalog item per vendor",
      placement: "bottom",
    },
    {
      target: "[data-testid='vendor-add-btn']",
      title: "Tambah Vendor Baru",
      content: "Klik **+ Vendor** untuk registrasi vendor baru. Isi nama, kontak, alamat, dan rekening bank. Vendor aktif langsung bisa dipilih di PO.",
      placement: "bottom",
      variant: "tip",
    },
  ],
};

// ─── Vendor Scorecard ─────────────────────────────────────────────
const procurementVendorScorecardTour = {
  name: "Vendor Scorecard",
  description: "Peringkat performa vendor berdasarkan historis transaksi.",
  steps: [
    {
      target: "[data-testid='vendor-scorecard-page']",
      title: "Vendor Scorecard",
      content: "**Peringkat performa** semua vendor berdasarkan historis: nilai transaksi, ketepatan waktu, kualitas barang, dan harga kompetitif.",
      placement: "center",
      disableBeacon: true,
      variant: "hero",
    },
    {
      target: "[data-testid='scorecard-period']",
      title: "Pilih Periode",
      content: "Pilih periode analisis (3 bulan / 6 bulan / 1 tahun). Periode lebih panjang memberikan gambaran lebih akurat.",
      placement: "bottom",
    },
    {
      target: "[data-testid='scorecard-table-card']",
      title: "Baca Scorecard",
      content: "• **Rank** — peringkat keseluruhan\n• **PO Count** — jumlah PO\n• **Total Value** — nilai transaksi\n• **On-Time %** — persentase pengiriman tepat waktu\n• **Score** — skor komposit (0–100)",
      placement: "top",
      variant: "tip",
    },
  ],
};

// ─── AI Vendor Recommend ─────────────────────────────────────────
const procurementVendorRecommendTour = {
  name: "AI Vendor Recommendation",
  description: "AI merekomendasikan vendor terbaik untuk item tertentu.",
  steps: [
    {
      target: "[data-testid='vrec-page']",
      title: "AI Vendor Recommendation",
      content: "AI **merekomendasikan vendor terbaik** untuk item yang Anda cari, berdasarkan historis harga, ketepatan waktu, dan kualitas.",
      placement: "center",
      disableBeacon: true,
      variant: "hero",
    },
    {
      target: "[data-testid='vrec-search-card']",
      title: "Cari Item",
      content: "Ketik nama item yang ingin diorder. AI akan mencari vendor yang pernah supply item tersebut dan menghitung skor terbaik.",
      placement: "bottom",
    },
    {
      target: "[data-testid='vrec-page-candidates']",
      title: "Kandidat Vendor",
      content: "Vendor diurutkan berdasarkan **skor AI**: kombinasi harga historis, on-time delivery, dan recency order terakhir. Klik untuk buat PO langsung.",
      placement: "top",
      variant: "tip",
    },
  ],
};

// ─── RFQ List ──────────────────────────────────────────────────────
const procurementRFQTour = {
  name: "RFQ — Request for Quotation",
  description: "Kirim permintaan penawaran harga ke vendor dan bandingkan respons.",
  steps: [
    {
      target: "[data-testid='rfq-list-page']",
      title: "Request for Quotation (RFQ)",
      content: "Kirim **RFQ** ke beberapa vendor sekaligus untuk item yang sama, lalu bandingkan penawaran harga yang masuk.",
      placement: "center",
      disableBeacon: true,
      variant: "hero",
    },
    {
      target: "[data-testid='rfq-filters']",
      title: "Filter RFQ",
      content: "Filter berdasarkan status (Draft/Sent/Closed) dan cari berdasarkan nomor atau item. Lihat RFQ aktif yang menunggu respons vendor.",
      placement: "bottom",
    },
    {
      target: "[data-testid='create-rfq-btn']",
      title: "Buat RFQ Baru",
      content: "Klik **+ Buat RFQ**. Isi item yang dibutuhkan, qty, dan pilih vendor-vendor yang ingin di-invite. RFQ otomatis dikirim via email.",
      placement: "bottom",
    },
    {
      target: "[data-testid='rfq-table-card']",
      title: "Bandingkan Penawaran",
      content: "Setelah vendor merespons, buka RFQ dan lihat tabel perbandingan harga. Pilih vendor terbaik dan konvert ke PO dengan satu klik.",
      placement: "top",
      variant: "tip",
    },
  ],
};

// ─── PR Consolidation ─────────────────────────────────────────────────
const procurementConsolidationTour = {
  name: "PR Consolidation",
  description: "Gabungkan banyak Purchase Request jadi PO efisien per vendor.",
  steps: [
    {
      target: "[data-testid='pr-consolidation-page']",
      title: "PR Consolidation",
      content: "Gabungkan beberapa **Purchase Request** menjadi PO yang efisien — kurangi PO kecil-kecil ke vendor sama.",
      placement: "center",
      disableBeacon: true,
      variant: "hero",
    },
    {
      target: "[data-testid='cons-pr-list-card']",
      title: "Pilih PR",
      content: "Centang PR yang ingin digabung. **Toggle All** untuk pilih semua dalam filter aktif.",
      placement: "top",
    },
    {
      target: "[data-testid='cons-preview-card']",
      title: "Preview & Generate",
      content: "Panel kanan menunjukkan **item ter-konsolidasi** & total. Klik **Generate PO** untuk membuat PO.",
      placement: "top",
      variant: "tip",
    },
  ],
};

// ─── PO Comparison ────────────────────────────────────────────────────
const procurementPOComparisonTour = {
  name: "PO Comparison",
  description: "Bandingkan beberapa PO berdampingan (tab Per PO di Vendor Comparison).",
  steps: [
    {
      target: "[data-testid='po-comparison-page']",
      title: "Perbandingan per PO",
      content: "Pilih hingga **4 Purchase Order** untuk item serupa dan bandingkan harga & total berdampingan.",
      placement: "center",
      disableBeacon: true,
      variant: "hero",
    },
    {
      target: "[data-testid='po-cmp-list-card']",
      title: "Pilih PO",
      content: "Filter vendor/status, lalu klik **Bandingkan** pada PO yang ingin dibandingkan. Tabel perbandingan muncul di bawah — sel hijau = harga terbaik per item.",
      placement: "top",
      variant: "tip",
    },
  ],
};

// ─── Sourcing (menggantikan Price Intelligence & Market List) ──────────
const procurementSourcingTour = {
  name: "Sourcing",
  description: "Harga acuan per periode & wilayah, penawaran supplier, dan analisis harga per item.",
  steps: [
    {
      target: "[data-testid='sourcing-hub']",
      title: "Sourcing",
      content: "Satu tempat untuk keputusan beli: **harga acuan pasar**, **penawaran supplier**, dan **harga yang benar-benar dibayar** (GR).",
      placement: "center",
      disableBeacon: true,
      variant: "hero",
    },
    {
      target: "[data-testid='sourcing-kpis']",
      title: "Ringkasan",
      content: "Potensi hemat, item **di atas acuan**, item dengan **1 supplier**, dan item yang **belum punya acuan**. Klik kartu untuk menyaring tabel.",
      placement: "bottom",
    },
    {
      target: "[data-testid='sourcing-table-card']",
      title: "Semua item",
      content: "Satu baris per item: acuan, penawaran terbaik, harga terakhir, jumlah supplier. Klik baris untuk **analisis item** (perbandingan supplier & tren harga).",
      placement: "top",
    },
    {
      target: "[data-testid='sourcing-tabs']",
      title: "Harga acuan, penawaran, pengaturan",
      content: "**Harga acuan**: lembar kerja per periode (mingguan/bulanan/kuartalan) & wilayah. **Penawaran supplier**: harga berlaku, MOQ, lead time — RFQ masuk otomatis. **Pengaturan**: periode & ambang.",
      placement: "bottom",
      variant: "tip",
    },
  ],
};

// ─── Vendor Catalog ───────────────────────────────────────────────────
const procurementVendorCatalogTour = {
  name: "Vendor Catalog",
  description: "Katalog item per vendor + riwayat harga untuk referensi pembelian.",
  steps: [
    { target: "[data-testid='vendor-catalog-page']", title: "Vendor Catalog", content: "Telusuri **item yang ditawarkan tiap vendor** beserta harga terakhir — referensi cepat saat membuat PR/PO.", placement: "center", disableBeacon: true, variant: "hero" },
    { target: "[data-testid='vendor-catalog-vendor-search']", title: "Pilih Vendor", content: "Cari & pilih vendor dari daftar kiri untuk melihat katalog item-nya.", placement: "right" },
    { target: "[data-testid='vendor-catalog-item-search']", title: "Cari Item", content: "Cari item dalam katalog vendor terpilih; bandingkan harga antar vendor sebelum order.", placement: "bottom", variant: "tip" },
  ],
};


// ─── Sourcing — detail item (/procurement/sourcing/items/:id) ────────
const procurementSourcingItemTour = {
  name: "Sourcing — Detail Item",
  description: "Harga acuan, penawaran supplier, dan tren harga satu item.",
  steps: [
    { target: "[data-testid='sourcing-item-page']", title: "Detail item", content: "Semua harga untuk **satu item**: acuan per wilayah, penawaran supplier, dan riwayat pembelian. Harga hanya dibandingkan dalam **satuan yang sama**.", placement: "center", disableBeacon: true, variant: "hero" },
    { target: "[data-testid='sourcing-item-suppliers']", title: "Perbandingan supplier", content: "Supplier untuk item ini beserta harga & skornya.", placement: "top" },
    { target: "[data-testid='sourcing-item-trend']", title: "Tren harga", content: "Pergerakan harga dari waktu ke waktu — bahan untuk negosiasi.", placement: "top" },
    { target: "[data-testid='sourcing-item-offers']", title: "Penawaran", content: "Penawaran supplier yang tercatat. Ubah atau nonaktifkan lewat menu ⋯ di tiap baris.", placement: "top" },
    { target: "[data-testid='sourcing-item-add-offer']", title: "Catat penawaran", content: "Tambah penawaran baru, atau minta harga lewat **RFQ**.", placement: "left", variant: "tip" },
  ],
};

export {
  procurementHomeTour,
  procurementKanbanTour,
  procurementPRListTour,
  procurementPOListTour,
  procurementGRTour,
  procurementVendorCompareTour,
  procurementVendorsTour,
  procurementVendorScorecardTour,
  procurementVendorRecommendTour,
  procurementRFQTour,
  procurementConsolidationTour,
  procurementPOComparisonTour,
  procurementSourcingTour,
  procurementVendorCatalogTour,
  procurementSourcingItemTour,
};
