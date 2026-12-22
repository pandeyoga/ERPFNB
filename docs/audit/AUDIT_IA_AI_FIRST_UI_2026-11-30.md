# Audit IA, AI-first & UI — 30 Nov 2026

Pemicu: masukan pemilik setelah deploy pertama di VPS (screenshot Budget Allocation, menu Asisten AI, HR Leave Requests,
Job Applications). Cakupan: arsitektur informasi (menu, sub-menu, tab), seberapa "AI-native" aplikasi, elemen UI
(tombol, font, warna, state kosong), dan gap fungsional Finance. Metode: baca skema navigasi
(`frontend/src/lib/navigationSchema/*`, `lib/unifiedNav.js`), halaman & hub, komponen dasar (`components/ui`,
`components/shared`), CSS global, dan endpoint backend terkait. Belum ada kode yang diubah — dokumen ini usulan.

## Ringkasan

1. **AI masih "fitur tambahan", belum inti.** AI tersebar di 4 tempat menu (Owner › AI Daily Briefing, Executive › AI
   Insights, menu Asisten AI 10 halaman, kartu di beberapa modul) dan **ada dua mesin chat berbeda** (Asisten AI agentic
   vs Executive Q&A lama). Hasil chat (grafik, dashboard, dokumen) dipindah ke halaman lain. Beranda (`/erp`) bukan
   halaman — hanya mengalihkan ke modul terakhir.
2. **IA dibangun per "portal lama", bukan per fungsi kerja.** Konsep yang sama muncul di beberapa modul (budget di 3
   modul, reservasi di 2, laporan di 6 tempat, anomali di 2, persetujuan di 2), hal pribadi tercampur di modul
   manajemen (HR › Cuti saya), dan hub "Payments" berisi 8 tab dari 3 area berbeda (Hutang, Kas & Bank,
   Piutang).
3. **"Font terlalu bold" punya akar masalah yang jelas:** `public/index.html` hanya memuat Inter **weight 600**
   (`family=Inter:wght@600`), sehingga semua teks — termasuk yang seharusnya normal/medium — tampil semibold. Ditambah
   warna teks utama hampir hitam (`--foreground: 222 47% 9%`).
4. **Tombol "transparan"**: varian `Button outline` tidak punya latar (`border border-input shadow-sm` saja) sehingga
   di atas kanvas gradien/kaca terlihat seperti kotak kosong. Dipakai sangat luas.
5. **Finance**: jurnal pembalik & auto-match rekonsiliasi sudah ada, tetapi **belum ada** pemindahan dana antar
   rekening, BKM/BKK/BBM/BBK, refund/credit note/retur, UI pemetaan akun (GL mapping), dan COA/rekening dikelola di
   Admin (bukan di Finance).

---

## 1. AI-first / AI-native

### 1.1 Kondisi sekarang — peta permukaan AI

| Tempat | Isi | Masalah |
|---|---|---|
| Menu **Asisten AI** (10 halaman) | Percakapan, Persetujuan AI, Dashboard AI, Dokumen AI, Impor Cerdas, Kualitas Data, Monitor & Otomasi, WhatsApp, Memori & Pengetahuan, Pemakaian & Pengaturan | Boros menu: banyak yang sebenarnya "hasil" chat atau pengaturan. Hasil chat (pin ke dashboard, laporan) memaksa pindah halaman |
| Executive › AI Insights › **Executive Q&A** | Chat lama `ConversationalQA` → `/api/ai/exec-qa` (juga tertanam di Executive Overview) | **Mesin chat kedua** — kemampuan, riwayat & persetujuan berbeda dari Asisten AI |
| Executive › AI Insights › **Anomaly Detection** | Daftar anomali | Anomali yang sama juga ada di Finance › Period Closing (AnomalyFeed) |
| Owner › **AI Daily Briefing** | Briefing pagi naratif | Seharusnya isi Beranda |
| TopNav (ikon robot) | Panel chat samping | Pintu chat ke-3/ke-4 |
| Kartu di modul | Briefing toko (Outlet), Insight SDM (HR), Asisten tutup buku, Pemakaian & Waste, Rekonsiliasi AI, struk→jurnal, price list, restock | Bagus — AI kontekstual di halaman kerja. Pertahankan |
| `/erp` "Beranda" | Redirect ke modul terakhir | Tidak ada halaman beranda |
| Pusat Persetujuan vs **Persetujuan AI** | Dua kotak persetujuan terpisah | Pengguna harus cek dua tempat |

### 1.2 Usulan — Beranda = ruang kerja AI

```
┌ Beranda ─────────────────────────────────────────────────────────────────────────────┐
│ Selamat pagi, Budi · Senin 30 Nov            [Semua toko ▾]        [⚙ Otomasi] [📚]  │
│ ┌──────────────────────── percakapan / briefing ────────────────┐ ┌─ Panel hasil ──┐ │
│ │ (pertama kali hari ini) Briefing AI sesuai peran:             │ │ Tab: Dashboard │ │
│ │  • Omzet kemarin Rp 48,2 jt (−6%)  • 3 PO menunggu Anda       │ │   · File       │ │
│ │  • Food cost The Bistro 38% (> 35%) • 2 temuan auditor baru   │ │   · Usulan aksi│ │
│ │ [Tanya apa saja / lampirkan file / suara …]           [Kirim] │ │ grafik di-pin, │ │
│ │ Saran: "Tutup buku Nov", "Impor penjualan GoFood", …          │ │ laporan PDF/   │ │
│ └───────────────────────────────────────────────────────────────┘ │ Excel, impor   │ │
│ Perlu tindakan (gabungan): persetujuan workflow + usulan AI (3)  │ └────────────────┘ │
└──────────────────────────────────────────────────────────────────────────────────────┘
```

- **Beranda menjadi halaman AI untuk semua peran** — isi briefing, kartu "Perlu tindakan" dan saran pertanyaan
  menyesuaikan peran (Owner/Executive: kinerja & risiko; Finance: tutup buku & rekonsiliasi; Outlet: briefing toko;
  HR: cuti & labor cost). Menggantikan Owner › AI Daily Briefing dan redirect `/erp`.
- **Satu mesin chat**: Executive Q&A & `ConversationalQA` diganti agen yang sama (persona Analis); `/executive/ai-qa`
  dialihkan ke Beranda. Panel samping TopNav tetap (chat kontekstual di halaman mana pun) — memakai sesi yang sama.
- **Hasil tidak pindah halaman** — panel kanan bertab: *Dashboard* (grafik yang di-pin, langsung dari chat),
  *File* (laporan PDF/Excel buatan AI + file yang diunggah + dokumen pengetahuan), *Usulan aksi*. `/ai/dashboard` dan
  `/ai/documents` menjadi tab panel ini (route lama dialihkan).
- **Unggah = di chat**: lampirkan file di kotak chat → AI mengenali (struk → jurnal, mutasi bank → rekonsiliasi, rekap
  POS/Excel → Impor Cerdas, price list → penawaran, SOP → pengetahuan). Layar Impor Cerdas tetap ada sebagai layar
  detail pratinjau yang dibuka dari chat/halaman terkait — tidak perlu item menu.
- **Satu Pusat Persetujuan**: usulan aksi AI masuk ke Pusat Persetujuan (tab/filter "Usulan AI"); menu Persetujuan AI
  hilang.
- **Satu feed temuan**: Anomaly Detection + AnomalyFeed + AI Auditor → satu daftar "Temuan" (tampil di Beranda untuk
  yang berwenang dan di Finance › Tutup Buku).
- **Pengaturan AI pindah ke Admin**: Pemakaian & Pengaturan, WhatsApp, Kualitas Data (→ Master Data), Memori &
  Pengetahuan (tab "Pengetahuan" di panel Beranda + kelola di Admin), Monitor & Otomasi (tombol ⚙ Otomasi di Beranda).
- Hasil: menu **Asisten AI 10 item → 0** (AI = Beranda + panel di semua halaman + kartu kontekstual).

## 2. IA — menu, sub-menu, tab

### 2.1 Temuan

| # | Temuan | Contoh | Dampak |
|---|---|---|---|
| IA-1 | Hal pribadi (self-service) di modul manajemen | HR › Leave Requests tab "Cuti saya" + kartu kuota cuti admin | Modul HR mestinya untuk mengelola karyawan; pengajuan pribadi tempatnya di Kerja Saya |
| IA-2 | Hub "Payments" berisi 8 tab dari 3 area | AP aging, Payments, Payment runs, Run templates, Bank reconciliation, Cash position, AR invoices, Reservation deposits | Label tidak mewakili isi; Kas & Bank dan Piutang "tersembunyi" |
| IA-3 | Jurnal dipecah dua menu | Journals & Manual Journal (form) | Standar: daftar jurnal + tombol "Buat Jurnal" |
| IA-4 | Rekonsiliasi di dua tempat | Payments › Bank reconciliation dan Period Closing › Rekonsiliasi (AI) | Bingung mana yang dipakai |
| IA-5 | Budget di 3 modul (✅ 22 Des: Manajemen › Anggaran) | Executive › Outlet Budget (4 halaman), Finance › Budget (3 tab), Outlet › Outlet Budget | Satu konsep, tiga pintu |
| IA-6 | Laporan di 6 tempat (✅ 22 Des: Manajemen › Laporan) | Executive Sales/Performance Analytics, Finance Reports (8 tab), Report Center, Dashboard AI, Dokumen AI, tab laporan Procurement | Tidak ada "satu tempat laporan" |
| IA-7 | Reservasi di 2 modul (+ deposit di Finance) (✅ 22 Des: Outlet › CRM & Reservasi) | Executive › Reservations, Outlet › CRM & Reservations | Duplikasi |
| IA-8 | Owner vs Executive tumpang tindih | Overview di keduanya, Cash Position di Owner & Finance | Dua "kokpit" |
| IA-9 | Data master dikelola jauh dari modulnya | Karyawan, item, supplier, COA, rekening bank di Admin › Master Data; Inventory › Item Catalog menunjuk ke `/admin/master/items`; HR tidak punya menu Karyawan | Pengguna modul harus ke Admin |
| IA-10 | Hub dengan tab berlebih | Payments 8, Finance Reports 8, HR Compensation 7 (aturan sendiri: maks 6 per bar; sudah dikelompokkan) | Kelompok tab membantu, tetapi isi hub terlalu lebar |
| IA-11 | Isi Compensation campur aduk (✅ 22 Des: Voucher/FOC → Outlet, LB Fund → Keuangan) | Payroll, Incentive, Advances (kasbon), Service charge, LB Fund, Voucher, FOC | Voucher/FOC = operasional outlet/marketing; LB Fund = keuangan |
| IA-12 | Dua pusat persetujuan, dua chat AI, dua feed anomali | lihat §1.1 | — |

### 2.2 Usulan struktur menu (per fungsi kerja)

```
KERJA SAYA
  Beranda (AI)                 ← briefing + chat + panel hasil + perlu tindakan
  Persetujuan                  ← workflow + usulan AI (satu kotak)
  Pengajuan Saya               ← cuti saya, kasbon saya, reimburse, slip gaji (ESS)
OPERASIONAL
  Outlet        Penjualan harian · Kas kecil · Pembelian mendesak · Tutup hari · Menu & Resep · Stok toko · CRM & Reservasi
  Pembelian     Permintaan (PR) · Pesanan (PO) · Penerimaan (GR) · Supplier · Sourcing
  Persediaan    Saldo stok · Mutasi · Opname · Transfer · Item
  Keuangan      (lihat §3.2)
  SDM           Karyawan · Cuti (kelola & setujui) · Penggajian · Insentif & Kasbon · Rekrutmen
MANAJEMEN
  Eksekutif     Kinerja (gabungan Owner+Executive overview & analytics) · Anggaran (satu tempat) · Temuan
  Laporan       satu pusat laporan: keuangan, penjualan, pembelian, SDM + laporan buatan AI
PENGATURAN
  Admin         Pengguna & Peran · Data master · Aturan bisnis · Integrasi (AI, WhatsApp, email, storage) · Monitoring
  Website       CMS · SEO · Loyalty
```

Aturan yang dipakai: satu konsep satu tempat; menu = fungsi bisnis (bukan portal); pribadi di Kerja Saya; master data
yang dipakai harian (karyawan, item, supplier, COA, rekening) dikelola di modulnya; hub ≤ 6 tab; route lama dialihkan
(tour & bookmark tetap jalan, tourMap diperbarui).

## 3. Finance — gap fungsional

### 3.1 Status per fitur

| Fitur | Sekarang | Usulan |
|---|---|---|
| Chart of Accounts | Finance › COA hanya **browser** (baca); tambah/ubah di Admin › Master Data | Kelola penuh di Finance (tambah/ubah/nonaktif, hierarki, saldo awal, impor) |
| Pengaturan akun (GL mapping) | Hanya di database/seed, **tidak ada UI** | Layar "Pemetaan Akun": akun default per transaksi (kas, bank, hutang, PPN, HPP, persediaan per toko…) dengan validasi |
| Rekening Bank & Kas | Rekening bank di Admin › Master Data; akun kas di Owner › Cash Position | Finance › Kas & Bank › Rekening: semua rekening bank/kas/e-wallet + akun GL + saldo |
| Pemindahan dana antar rekening | **Tidak ada** (hanya lewat jurnal manual) | Transaksi "Pemindahan Dana" (kas→bank, bank→bank, setor tunai, top-up kas kecil) + biaya transfer, jurnal otomatis, persetujuan |
| BKM / BKK / BBM / BBK | **Tidak ada** | Voucher kas/bank masuk & keluar bernomor (BKK-2611-0001), lampiran bukti, persetujuan berjenjang, cetak PDF bertanda tangan, jurnal otomatis |
| Refund penjualan / void | Hanya refund **deposit reservasi**; void POS hanya terbaca saat impor | Refund penjualan (tunai/QRIS/kartu/marketplace) dengan jurnal pembalik pendapatan & PPN |
| Credit note AR / debit note & retur AP | **Tidak ada** | Credit note pelanggan, retur pembelian ke supplier (stok keluar + debit note), refund dari supplier |
| Jurnal pembalik | **Ada**: tombol reverse di detail jurnal; accrual tutup buku membuat jurnal balik | Tambah: jurnal pembalik otomatis tanggal 1 periode berikut (auto-reverse), jurnal berulang (sewa, penyusutan manual) |
| Rekonsiliasi otomatis | **Sebagian**: auto-match saat unggah mutasi + analisis AI + Impor Cerdas mutasi | Aturan pencocokan tersimpan ("transfer dari GOJEK → piutang marketplace"), pencocokan otomatis saat mutasi masuk (email/impor terjadwal), satu layar rekonsiliasi (gabung IA-4) |
| Jurnal & jurnal manual | Dua menu | Satu daftar jurnal + "Buat Jurnal" (manual, berulang, pembalik) |

### 3.2 Usulan struktur Finance

```
Keuangan
  Ringkasan
  Kas & Bank      Rekening · Mutasi & Rekonsiliasi · Pemindahan Dana · Voucher (BKM/BKK/BBM/BBK) · Posisi Kas
  Piutang         Invoice · Penerimaan · Credit Note & Refund · Deposit Reservasi · Aging
  Hutang          Tagihan · Pembayaran & Payment Run · Retur & Debit Note · Aging
  Penjualan       Validasi Penjualan · Refund/Void
  Buku Besar      Jurnal (+ buat/berulang/pembalik) · Chart of Accounts · Pemetaan Akun
  Aset Tetap · Pajak · Tutup Buku (checklist AI, accrual, temuan)
```

## 4. UI/UX & elemen UI

| # | Temuan | Akar masalah | Perbaikan |
|---|---|---|---|
| UI-1 | Semua teks tampak bold | `index.html` memuat Inter **hanya weight 600** | Muat 400/500/600/700 (atau self-host Inter variable); audit pemakaian `font-semibold` (832×) & `font-medium` (932×) — body 400, label 500, judul 600 |
| UI-2 | Teks terlalu hitam | `--foreground: 222 47% 9%` (hampir hitam) dipakai untuk semua teks | Teks isi ±slate-800 (`222 25% 17%`), judul tetap gelap; cek kontras AA tetap terpenuhi |
| UI-3 | Tombol tanpa latar ("transparan") | `Button variant="outline"` tidak punya `bg-*` | Tambah `bg-card` (dan hover) di varian — sekali ubah, berlaku ke semua |
| UI-4 | Budget Allocation: matriks loading tanpa akhir | `loading` awal `true`, data hanya dimuat bila ada toko → database baru (0 toko) = skeleton selamanya | Empty state "Belum ada toko" + tombol Tambah toko; cek pola serupa di halaman lain |
| UI-5 | Budget Allocation: aksi terpencar | "Budget Monitor" di header, "Salin dari periode lalu" di bar periode, tampil bertumpuk di kanan | Navigasi ke Monitor jadi tab/tautan; aksi periode di bar periode; periode tanpa `font-mono` |
| UI-6 | "Tidak ada akses toko" (warna peringatan) untuk Super Admin di instalasi baru | `ScopeSwitcher` menganggap 0 toko = tidak punya akses | Bedakan: belum ada toko (ajakan "Tambah toko" untuk admin) vs memang tidak diberi akses |
| UI-7 | Filter ganda | Job Applications: dropdown "Semua status" + chip status (Baru/Ditinjau/…) | Pakai satu (chip status dengan hitungan), dropdown dihapus |
| UI-8 | Instalasi baru terasa kosong & membingungkan | Tidak ada panduan awal | Checklist "Siapkan perusahaan" di Beranda: brand → toko → COA & pemetaan akun → rekening → pengguna → impor data (AI membantu tiap langkah) |
| UI-9 | Konsistensi angka/periode | `font-mono` dipakai untuk periode di beberapa halaman | Pakai `tabular-nums` font biasa |

## 5. Rencana bertahap (usulan)

| Fase | Isi | Perkiraan |
|---|---|---|
| **F0 — perbaikan cepat UI** | UI-1…UI-9 (font, warna, tombol, empty state, filter ganda, checklist awal) | 1–2 hari |
| **F1 — AI-native** | Beranda AI per peran, satu mesin chat (hapus Executive Q&A), panel hasil (dashboard/file/usulan) tanpa pindah halaman, unggah di chat, Persetujuan & Temuan digabung, pengaturan AI ke Admin | 4–6 hari |
| **F2 — IA ulang** | Struktur menu §2.2, Pengajuan Saya (ESS), pecah hub Payments/Compensation/Reports, data master ke modulnya, redirect route lama + tour diperbarui | 4–6 hari |
| **F3 — Finance** | Kas & Bank (rekening, pemindahan dana, BKM/BKK/BBM/BBK), refund/credit note/retur & debit note, Pemetaan Akun, COA di Finance, jurnal berulang & auto-reverse, aturan rekonsiliasi | 6–10 hari |

**Status F2 (11 Des 2026):** selesai — Pengajuan Saya `/me` (cuti, kasbon, reimburse `RB-`, lembur `OT-`, slip gaji PDF;
API `/api/me/*`), SDM › Reimburse & Lembur `/hr/requests` + rekap jam lembur per periode, SDM › Karyawan `/hr/employees`
(HR `hr.write` boleh menulis entitas karyawan), cuti pribadi keluar dari modul HR, sidebar per fungsi kerja
(Kerja Saya · Operasional · Manajemen · Pengaturan; nama modul Indonesia; Owner + Executive = **Eksekutif**; **Website**
dipisah dari Admin) — `lib/unifiedNav.js` `NAV_GROUPS`. Dipindah ke F3: pecah hub Payments (Hutang / Kas & Bank /
Piutang) & satu daftar Jurnal. ~~Belum: pecah Compensation (Voucher/FOC → Outlet), satu tempat Laporan & Budget
(IA-5/6/7)~~ — selesai 22 Des 2026, lihat status di bawah.

**Status IA-5/6/7/11 + tour (22 Des 2026):** selesai. Pengelompokan sidebar dipindah ke `lib/navGroups.js` (juga dibaca
`scripts/gen_ai_guide.py`); halaman tetap di URL & guard asalnya — hanya grup menu yang berubah, jadi bookmark, tour &
izin tidak berubah. Seksi ber-id sama dari portal lain digabung; grup yang bagi seorang pengguna hanya berisi satu
halaman titipan memakai nama halaman itu. Crumb modul hanya bertaut bila `canOpenPath` lolos (kini ikut guard portal).

| Butir | Dulu | Sekarang |
|---|---|---|
| IA-5 Budget | Eksekutif › Outlet Budget (4) · Keuangan › Aset & Anggaran › Budget · Outlet › Outlet Budget | **Manajemen › Anggaran**: Budget per COA (`/finance/budget-hub`) + Budget Outlet (Allocation, Monitor, Approvals, Increase Requests); Keuangan › Aset Tetap; Outlet › **Budget Toko** = tampilan budget toko aktif (konteks TopNav) + ajukan tambahan |
| IA-6 Laporan | Keuangan › Laporan › Laporan Keuangan · Laporan › Report Center | **Manajemen › Laporan**: Report Center + Laporan Keuangan; katalog `/reports` punya kategori "Laporan Keuangan di layar" (kartu hanya bila guard tujuan lolos) |
| IA-7 Reservasi | Eksekutif › Reservations · Outlet › CRM & Reservations | **Outlet › CRM & Reservasi**: Dashboard CRM + Ringkasan Reservasi (`/executive/reservations`, kini dijaga izin API-nya `executive.view`/`reservations.read`/`reservations.reports`) |
| IA-11 Compensation | SDM › Compensation 7 tab (+Voucher, FOC, LB Fund) | SDM › Compensation 4 tab (Payroll, Incentive, Advances, Service Charge); **Outlet › Voucher & FOC** (`/hr/voucher`, `/hr/foc`); **Keuangan › LB Fund** (`/hr/lb-fund`); `?tab=voucher\|foc\|lb-fund` lama dialihkan |

Tour baru: Report Center + satu tour pola halaman laporan Excel (`/reports/*`), Menu & Resep, Pemakaian & Waste, Hampir
Kedaluwarsa, Rekonsiliasi, Karyawan, Sourcing detail item, Impor Cerdas, Monitor & Otomasi, Memori & Pengetahuan,
WhatsApp, Kualitas Data, Pengaturan AI, Keamanan Akun (2FA); tour Beranda + pemilih agen, Perlu tindakan, panel Hasil.
`scripts/audit_tours.py` tidak lagi menghitung file tour sebagai sumber testid (dulu setiap target "menemukan dirinya
sendiri"). Catatan izin: LB Fund butuh `hr.lb_fund.*` — peran Finance bawaan belum memilikinya (beri lewat layar Peran
bila Finance perlu melihatnya).

**Status F3a (11 Des 2026):** selesai — **Kas & Bank** `/finance/cash-bank` (API `/api/finance/cash-bank/*`,
`services/cash_bank_service.py`): Rekening (kas, kas kecil, bank, e-wallet; wajib tertaut akun COA aset, saldo buku dari
jurnal), **Voucher** BKM/BKK (kas) & BBM/BBK (bank) bernomor `BKK-YYMM-0001`, di atas ambang `VOUCHER_APPROVAL_THRESHOLD`
(bawaan Rp 5 jt) perlu `finance.voucher.approve_high` (Finance Manager/Owner), disetujui → jurnal otomatis, batal setelah
posting → jurnal pembalik; **Bayar Reimburse** (reimburse disetujui → voucher → status *paid*); **Pemindahan Dana**
`TRF-` + biaya transfer ke Biaya Administrasi Bank. Voucher & transfer masuk **Pusat Persetujuan**. Hub Payments dipecah:
**Hutang (AP)** `/finance/ap`, **Kas & Bank**, **Piutang (AR)** `/finance/ar` (`/finance/payments-hub?tab=…` tetap
diarahkan). Menu Keuangan per §3.2 (Ringkasan · Kas & Bank · Piutang · Hutang · Penjualan · Buku Besar · Aset & Anggaran ·
Pajak · Tutup Buku · Laporan); **Jurnal** satu menu (Buat Jurnal dari daftar jurnal) + opsi **jurnal pembalik otomatis**
tanggal 1 bulan berikut. **F3b (11 Des 2026):** **Pemetaan Akun** `/finance/gl-mapping` (API `/api/finance/gl-mapping`,
`services/gl_mapping_admin.py`): 48 kunci jurnal otomatis berlabel per kelompok, status terpetakan/belum diisi/bermasalah,
validasi (akun ada, bisa diposting, aktif, jenis cocok), simpan mempertahankan akun khusus per toko, **Isi Otomatis** dari
kode COA standar; **COA dikelola di Keuangan** (Tambah/Ubah Akun, izin `finance.coa.manage` → Finance Manager; server
mengunci jenis/saldo normal akun yang sudah berjurnal). **F3c (11 Des 2026):** **Nota & Refund** (API
`/api/finance/credit-notes`, `services/credit_note_service.py`, koleksi `credit_notes`): **credit note pelanggan** CN-
(Piutang › Credit note & refund — potong tagihan atau refund uang atas invoice terbayar), **retur & debit note supplier**
DN- (Hutang › Retur & debit note — retur barang per baris GR dengan stok keluar `return_to_vendor`, atau koreksi harga;
potong hutang atau **refund dari supplier** ke rekening), **refund penjualan toko** RFD- (Penjualan › Refund penjualan
`/finance/sales-refunds` — tunai/QRIS/kartu/marketplace, membalik pendapatan + PB1/PPN). Akun baru `sales_returns` (4091
Retur & Refund Penjualan) di Pemetaan Akun; persetujuan memakai ambang voucher (K6) & masuk Pusat Persetujuan; batal =
jurnal pembalik + saldo invoice/hutang & stok dikembalikan; sisa hutang GR untuk pembayaran ikut berkurang. Deposit
reservasi sudah punya refund sendiri. **F3d (11 Des 2026):** **Jurnal Berulang** (`/finance/recurring-journals`, tombol
"Jurnal Berulang" di Jurnal; API `/api/finance/recurring-journals`, `services/recurring_journal_service.py`) — templat
bulanan/triwulanan/tahunan, tanggal 1–28 atau akhir bulan, batas jumlah posting/tanggal akhir, opsi jurnal pembalik
otomatis (akrual); job `recurring_journals` tiap 00:10 memposting atas nama pembuat (izin tetap dicek), mengejar jadwal
yang terlewat, gagal → `last_error` tanpa memajukan jadwal; Posting sekarang / Jeda / Lanjutkan. **Aturan Rekonsiliasi**
(Kas & Bank › Bank reconciliation › Aturan; `services/_bank_recon/rules.py`, koleksi `bank_recon_rules`) — kata kunci
keterangan + arah + rentang nominal → akun lawan; "Jalankan aturan" (pratinjau lalu konfirmasi) membuat jurnal
`bank_rule` untuk biaya admin/bunga dll. dan menandai baris "(aturan)"; Lepas match membalik jurnalnya; auto-match tidak
menimpa match manual/aturan. Aturan bawaan: biaya administrasi, biaya transfer, bunga/jasa giro.

Tiap fase: tes backend & e2e di CI, audit UI (`ux_audit`, `audit_tours`, `audit_ui_ia`), deploy ke VPS lewat
`install.sh`.

## 6. Keputusan yang dibutuhkan

| # | Pertanyaan | Usulan |
|---|---|---|
| K1 | Beranda = AI untuk **semua** peran (termasuk staf toko)? | Ya, isi menyesuaikan peran |
| K2 | Hapus Executive Q&A (diganti Asisten AI)? | Ya |
| K3 | Gabung Owner + Executive jadi satu modul "Eksekutif"? | Ya |
| K4 | Struktur menu §2.2 & Finance §3.2 disetujui / ada yang diubah? | — |
| K5 | Pengajuan Saya berisi apa saja? (cuti, kasbon, reimburse, slip gaji, lembur?) | Cuti, kasbon, reimburse, slip gaji |
| K6 | BKK/BKM: format nomor & batas persetujuan berjenjang? | `BKK-YYMM-0001`; > Rp 5 jt perlu Finance Manager |
| K7 | Refund mencakup apa? (penjualan POS, deposit, supplier, marketplace) | Semua, bertahap |
| K8 | Urutan fase | F0 → F1 → F2 → F3 (F3 bisa paralel setelah F2 dimulai) |
