/** HR portal tour definitions — Full coverage including all HR sub-pages.
 * Phase D Hardening: replaced all `body` targets with stable data-testid anchors.
 */

// ─── HR Home ──────────────────────────────────────────────────
const hrHomeTour = {
  name: "HR Home",
  description: "Overview HR: employees, advance, service charge, dan leaves.",
  steps: [
    {
      target: "[data-testid='hr-home-page']",
      title: "HR Portal",
      content: "Kelola **SDM FnB Group**: payroll, kasbon, service charge, cuti, dan rekrutmen.",
      placement: "center",
      disableBeacon: true,
      variant: "hero",
    },
    {
      target: "[data-testid='hr-home-kpi-strip']",
      title: "KPI HR Overview",
      content: "• **Active Employees** — jumlah karyawan aktif\n• **Open Advances** — kasbon yang belum lunas\n• **Voucher Liability** — total kewajiban voucher\n• **LB Fund** — saldo loss & breakage fund",
      placement: "bottom",
    },
    {
      target: "[data-testid='hr-home-header']",
      title: "Tip HR Manager",
      content: "Proses **payroll** dan **service charge** di awal bulan (periode bulan sebelumnya). Koordinasi dengan Finance untuk closing jurnal.",
      placement: "bottom",
      variant: "tip",
    },
  ],
};

// ─── Payroll ──────────────────────────────────────────────────
const hrPayrollTour = {
  name: "HR Payroll — Gaji Karyawan",
  description: "Cara kelola payroll bulanan karyawan.",
  steps: [
    {
      target: "[data-testid='hr-payroll-page']",
      title: "Payroll Management",
      content: "Kelola **penggajian bulanan** karyawan: master data gaji, adjustment, deduction, dan payment batch.",
      placement: "center",
      disableBeacon: true,
      variant: "hero",
    },
    {
      target: "[data-testid='hr-payroll-create']",
      title: "Generate Payroll",
      content: "Klik **Generate Payroll**, pilih **bulan** dan outlet. Sistem menghitung gaji karyawan aktif di periode tersebut.",
      placement: "bottom",
    },
    {
      target: "[data-testid='payroll-cycles-table']",
      title: "Siklus Payroll",
      content: "Setiap baris = satu siklus payroll per outlet & periode:\n\n\u2022 **Gross** — gaji + tunjangan\n\u2022 **BPJS / PPh21** — potongan\n\u2022 **Take Home** — net gaji\n\nKlik baris untuk rincian per karyawan.",
      placement: "top",
    },
    {
      target: "[data-testid='payroll-cycles-table']",
      title: "Setujui & Posting",
      content: "Siklus **Draft** disetujui lewat tombol ikon centang, siklus **Disetujui** diposting ke jurnal lewat tombol ikon panah di ujung baris.",
      placement: "top",
      variant: "tip",
    },
  ],
};

// ─── Advances ──────────────────────────────────────────────────
const hrAdvancesTour = {
  name: "HR Advances — Kasbon Karyawan",
  description: "Cara kelola kasbon (advance) karyawan.",
  steps: [
    {
      target: "[data-testid='hr-advances-page']",
      title: "Employee Advances",
      content: "Kelola **kasbon karyawan**: HR membuat dan menyetujui, lalu **keuangan mencairkan uangnya** di menu **Keuangan › Uang Karyawan**. Jurnal dan jadwal potongan baru dibuat saat uangnya dibayar.",
      placement: "center",
      disableBeacon: true,
      variant: "hero",
    },
    {
      target: "[data-testid='hr-adv-create']",
      title: "Buat Advance Baru",
      content: "Isi form:\n\n\u2022 **Karyawan** — pilih dari daftar\n\u2022 **Jumlah** — nominal kasbon\n\u2022 **Alasan** — keperluan mendesak\n\u2022 **Tenor** — berapa bulan dipotong dari gaji\n\nKasbon baru ditambah sisa kasbon yang belum lunas tidak boleh melebihi batas di **Business Rules › Control limits** (bawaan 1 kali gaji pokok).",
      placement: "bottom",
    },
    {
      target: "[data-testid='hr-adv-table-card']",
      title: "Status & Tracking",
      content: "**Menunggu Dicairkan** — sudah disetujui HR, uangnya belum keluar.\n**Cicilan Berjalan** — sudah dibayar, dipotong otomatis di payroll tiap bulan. Buka baris untuk melihat jadwalnya.",
      placement: "top",
      variant: "tip",
    },
  ],
};

// ─── Leaves ────────────────────────────────────────────────────
const hrLeavesTour = {
  name: "Cuti Karyawan — Kelola Cuti",
  description: "Kelola cuti dan absensi karyawan dengan saldo otomatis.",
  steps: [
    {
      target: "[data-testid='leave-requests']",
      title: "Leave Requests",
      content: "Kelola **cuti tahunan, sakit, dan khusus** semua karyawan. Saldo cuti otomatis dihitung dari tanggal bergabung.",
      placement: "top",
      disableBeacon: true,
      variant: "hero",
    },
    {
      target: "[data-testid='tab-all-leaves']",
      title: "Riwayat Cuti",
      content: "Semua cuti karyawan:\n\u2022 **Tahunan** — 12 hari/tahun (pro-rata)\n\u2022 **Sakit** — surat dokter >2 hari\n\u2022 **Khusus** — pernikahan, duka, dll\n\nCuti Anda sendiri diajukan dari **Pengajuan Saya**.",
      placement: "bottom",
    },
    {
      target: "[data-testid='tab-approval-queue']",
      title: "Alur Approve",
      content: "Karyawan mengajukan → HR Manager approve → Notifikasi ke karyawan.\n\nCuti yang di-reject otomatis mengembalikan saldo.",
      placement: "bottom",
      variant: "tip",
    },
  ],
};

// ─── Job Applications ───────────────────────────────────────────────
const hrJobApplicationsTour = {
  name: "Job Applications",
  description: "Review lamaran kerja yang masuk dari website public.",
  steps: [
    {
      target: "[data-testid='job-applications-page']",
      title: "Job Applications",
      content: "Review **lamaran kerja** yang masuk dari halaman Careers website FnB Group. Lamaran langsung terekam ke sistem HR.",
      placement: "top",
      disableBeacon: true,
      variant: "hero",
    },
    {
      target: "[data-testid='status-filter']",
      title: "Pipeline Rekrutmen",
      content: "Filter status lamaran:\n\n\u2022 **New** — baru masuk\n\u2022 **Reviewed** — sudah dibaca HR\n\u2022 **Interview** — dijadwalkan interview\n\u2022 **Hired** — diterima\n\u2022 **Ditolak** — ditolak",
      placement: "bottom",
    },
    {
      target: "[data-testid='dept-filter']",
      title: "Tips Screening",
      content: "Filter berdasarkan **posisi** dan **outlet** untuk focus ke kebutuhan spesifik. Download CV langsung dari detail lamaran.",
      placement: "bottom",
      variant: "tip",
    },
  ],
};

// ─── Job Listings ───────────────────────────────────────────────────
const hrJobListingsTour = {
  name: "Job Listings",
  description: "Buat dan kelola lowongan kerja yang tampil di website public.",
  steps: [
    {
      target: "[data-testid='job-listings-page']",
      title: "Job Listings",
      content: "Kelola **lowongan kerja** yang dipublikasikan di halaman Careers website FnB Group. Pelamar bisa apply langsung dari website.",
      placement: "top",
      disableBeacon: true,
      variant: "hero",
    },
    {
      target: "[data-testid='create-job-btn']",
      title: "Buat Lowongan Baru",
      content: "Klik **+ Lowongan** untuk buat posting baru. Isi:\n\n\u2022 **Judul posisi** — jelas dan spesifik\n\u2022 **Brand/Outlet** — lokasi penempatan\n\u2022 **Deskripsi** — tugas dan tanggung jawab\n\u2022 **Kualifikasi** — syarat pelamar\n\u2022 **Deadline** — batas waktu lamaran",
      placement: "bottom",
    },
    {
      target: "[data-testid='view-applications-btn']",
      title: "Publikasi & Monitoring",
      content: "Toggle **Aktif/Nonaktif** untuk kontrol kapan lowongan tampil di website. Klik lowongan untuk lihat berapa pelamar yang sudah masuk.",
      placement: "bottom",
      variant: "tip",
    },
  ],
};

// ─── Service Charge ───────────────────────────────────────────────
const hrServiceChargeTour = {
  name: "Service Charge Distribution",
  description: "Service charge toko dibagi ke karyawan menurut hari kerjanya.",
  steps: [
    {
      target: "[data-testid='hr-service-charge-page']",
      title: "Service Charge Distribution",
      content: "**Service charge** dari penjualan toko dibagi ke karyawan toko itu menurut **hari kerja** yang diisi manajer tokonya.",
      placement: "top",
      disableBeacon: true,
      variant: "hero",
    },
    {
      target: "[data-testid='hr-sc-calc-btn']",
      title: "Cara menghitung",
      content: "\u2022 Periksa dulu **Hari Kerja** kiriman toko; yang belum lengkap menahan hitungan\n\u2022 Potongan L&B dan L&D mengikuti aturan admin\n\u2022 Sisanya dibagi menurut hari kerja tiap orang",
      placement: "bottom",
    },
    {
      target: "[data-testid='hr-sc-period-filter']",
      title: "Sesudah dihitung",
      content: "Manajer keuangan menyetujui dan memposting di **Keuangan › Uang Karyawan**. Selesaikan sebelum membuat payroll bulan itu supaya ikut terbayar.",
      placement: "bottom",
      variant: "tip",
    },
  ],
};

// ─── Incentive Management ──────────────────────────────────────────────
const hrIncentiveTour = {
  name: "Incentive Management",
  description: "Kelola bonus dan insentif kinerja karyawan.",
  steps: [
    {
      target: "[data-testid='hr-incentive-page']",
      title: "Incentive Management",
      content: "Kelola **insentif** karyawan. Nilainya dihitung dari penjualan menurut skema di tab Schemes.",
      placement: "top",
      disableBeacon: true,
      variant: "hero",
    },
    {
      target: "[data-testid='hr-inc-tab-schemes']",
      title: "Skema insentif",
      content: "\u2022 **% of sales** — persen dari penjualan\n\u2022 **Flat per target** — nominal tetap bila target tercapai\n\nTiap skema wajib punya penerima. Persen di atas batas yang diatur pemilik ditolak.",
      placement: "bottom",
    },
    {
      target: "[data-testid='hr-inc-calc-btn']",
      title: "Workflow Insentif",
      content: "HR menghitung per bulan → manajer keuangan menyetujui dan memposting di **Keuangan › Uang Karyawan** → ikut payroll bulan itu. Rumusnya diatur di tab **Schemes** di halaman ini.",
      placement: "bottom",
      variant: "tip",
    },
  ],
};

// ─── Compensation Hub ──────────────────────────────────────────────
const hrCompensationHubTour = {
  name: "Compensation Hub — Remunerasi",
  description: "Payroll, insentif, kasbon, dan service charge karyawan dalam satu workspace.",
  steps: [
    {
      target: "[data-testid='compensation-hub']",
      title: "Compensation Hub",
      content: "Modul **remunerasi karyawan** dalam satu tempat:\n\n\u2022 Payroll, Incentive, Advances (kasbon)\n\u2022 Service Charge\n\n**Voucher & FOC** ada di menu **Outlet**, **LB Fund** di menu **Keuangan**.",
      placement: "center",
      disableBeacon: true,
      variant: "hero",
    },
    {
      target: "[data-testid='comp-tabs']",
      title: "Tab Kompensasi",
      content: "**Penggajian** (Payroll, Incentive, Advances) dan **Service charge**. Klik untuk beralih tanpa kehilangan konteks; data dimuat ulang setiap ganti tab.",
      placement: "bottom",
    },
    {
      target: "[data-testid='comp-content-payroll']",
      title: "Alur Payroll Bulan Ini",
      content: "Urutan bulanan yang direkomendasikan:\n\n1. **Service Charge** dan **Incentive** — hitung, lalu disetujui dan diposting manajer keuangan\n2. **Payroll** — buat setelah keduanya diposting, supaya ikut terbayar\n3. Periksa peringatan dan potongan di detail payroll\n4. Setujui, lalu posting",
      placement: "top",
      variant: "tip",
    },
  ],
};

// ─── HR Voucher ───────────────────────────────────────────────────────
const hrVoucherTour = {
  name: "HR Voucher",
  description: "Terbitkan & kelola voucher perusahaan; berlaku di semua toko, sekali pakai.",
  steps: [
    { target: "[data-testid='hr-voucher-page']", title: "HR Voucher", content: "Kelola **voucher terbitan perusahaan**: penerbitan, pemakaian, dan jurnalnya. Semua toko menerimanya di layar **Voucher Redemption**, sekali pakai.", placement: "center", disableBeacon: true, variant: "hero" },
    { target: "[data-testid='hr-voucher-filter-status']", title: "Filter & Cari", content: "Saring per status dan cari voucher tertentu dengan cepat.", placement: "bottom" },
    { target: "[data-testid='hr-voucher-issue-btn']", title: "Terbitkan Voucher", content: "Buat voucher baru: tentukan jumlah, nilai, tujuan, dan opsi posting jurnal.", placement: "left", variant: "tip" },
  ],
};

// ─── HR FOC (Free of Charge) ──────────────────────────────────────────
const hrFOCTour = {
  name: "FOC — Free of Charge",
  description: "Catat & kontrol transaksi gratis (FOC) per outlet/tipe.",
  steps: [
    { target: "[data-testid='hr-foc-page']", title: "FOC Management", content: "Catat **transaksi gratis (FOC)** — entertainment, training, atau kompensasi — agar tetap terkontrol & teraudit.", placement: "center", disableBeacon: true, variant: "hero" },
    { target: "[data-testid='hr-foc-filters']", title: "Filter", content: "Saring per tipe FOC dan outlet untuk analisis & kontrol budget.", placement: "bottom" },
    { target: "[data-testid='hr-foc-create']", title: "Catat FOC", content: "Tambah entri FOC baru dengan tanggal, tipe, outlet, dan detail terkait.", placement: "left", variant: "tip" },
  ],
};

// ─── HR LB Fund (Layanan Bersama / dana kolektif) ─────────────────────
const hrLBFundTour = {
  name: "LB Fund Ledger",
  description: "Buku besar dana bersama karyawan (masuk, keluar, saldo).",
  steps: [
    { target: "[data-testid='hr-lb-fund-page']", title: "LB Fund", content: "Buku besar **dana bersama** karyawan — transparansi penerimaan, pengeluaran, dan saldo.", placement: "center", disableBeacon: true, variant: "hero" },
    { target: "[data-testid='lb-fund-kpi-strip']", title: "Saldo & Arus", content: "KPI saldo, total masuk, dan total keluar dana untuk periode berjalan.", placement: "bottom" },
    { target: "[data-testid='lb-fund-table-card']", title: "Riwayat Transaksi", content: "Daftar mutasi dana — sumber dan peruntukan tiap transaksi tercatat untuk audit.", placement: "top", variant: "tip" },
  ],
};

// Audit 30 Nov F2: hal pribadi → Kerja Saya › Pengajuan Saya (/me); HR meninjau reimburse & lembur di /hr/requests.
const myRequestsTour = {
  name: "Pengajuan Saya",
  description: "Ajukan cuti, kasbon, reimburse & lembur, dan unduh slip gaji Anda.",
  steps: [
    { target: "[data-testid='my-requests']", title: "Pengajuan Saya", content: "Semua pengajuan **pribadi** Anda di satu tempat. Keputusannya diproses atasan/HR lewat **Pusat Persetujuan**.", placement: "center", disableBeacon: true, variant: "hero" },
    { target: "[data-testid='my-requests-tabs']", title: "Jenis pengajuan", content: "\u2022 **Cuti** — kuota & riwayat\n\u2022 **Kasbon** — dipotong dari gaji\n\u2022 **Reimburse** — lampirkan struk\n\u2022 **Lembur** — masuk payroll bila disetujui\n\u2022 **Slip Gaji** — unduh PDF", placement: "bottom" },
  ],
};

const hrEmployeeRequestsTour = {
  name: "Reimburse & Lembur Karyawan",
  description: "Tinjau reimburse & lembur yang diajukan karyawan dari Pengajuan Saya.",
  steps: [
    { target: "[data-testid='employee-requests']", title: "Pengajuan Karyawan", content: "Reimburse & lembur dari **Pengajuan Saya** karyawan. Keputusan di sini sama dengan di **Pusat Persetujuan**.", placement: "center", disableBeacon: true, variant: "hero" },
    { target: "[data-testid='employee-requests-tabs']", title: "Reimburse | Lembur", content: "Filter **Menunggu** untuk antrean. Reimburse yang disetujui dibayar Finance; tab Lembur memuat **rekap jam per periode** untuk payroll.", placement: "bottom" },
  ],
};


// ─── Karyawan (/hr/employees) ────────────────────────────────────────
const hrEmployeesTour = {
  name: "Karyawan",
  description: "Data karyawan, jabatan, toko & gaji pokok — dipakai payroll, cuti & Pengajuan Saya.",
  steps: [
    { target: "[data-testid='master-data-page']", title: "Data Karyawan", content: "Kelola data **karyawan**: jabatan, toko, kontak, dan gaji pokok. Data ini dipakai payroll, cuti, dan Pengajuan Saya.", placement: "center", disableBeacon: true, variant: "hero" },
    { target: "[data-testid='master-search']", title: "Cari", content: "Cari karyawan menurut nama atau kode.", placement: "bottom" },
    { target: "[data-testid='master-table-card']", title: "Daftar karyawan", content: "Klik baris untuk melihat detail; ubah lewat tombol di baris (butuh izin tulis HR).", placement: "top" },
    { target: "[data-testid='master-new']", title: "Tambah karyawan", content: "Tambah karyawan baru. **Salary Master** diisi di SDM › Compensation › Payroll agar payroll bisa dibuat.", placement: "left", variant: "tip" },
  ],
};

export {
  hrHomeTour,
  hrPayrollTour,
  hrAdvancesTour,
  hrLeavesTour,
  hrJobApplicationsTour,
  hrJobListingsTour,
  hrServiceChargeTour,
  hrIncentiveTour,
  hrCompensationHubTour,
  hrVoucherTour,
  hrFOCTour,
  hrLBFundTour,
  myRequestsTour,
  hrEmployeeRequestsTour,
  hrEmployeesTour,
};
