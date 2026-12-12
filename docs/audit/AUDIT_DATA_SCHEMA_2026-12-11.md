# Analisis Skema Data — FnB Group ERP (11 Des 2026)

Cakupan: seluruh koleksi MongoDB yang dipakai backend (`backend/`), index di `core/db.py` dan modul lain, serta bentuk
data nyata dari data demo (20 skrip seed → 74 koleksi, 7.314 dokumen). Metode: pemindaian statis semua pemakaian
`db.<koleksi>.<operasi>` (tanpa folder tests), profil tipe field per koleksi dari data demo, dan cek integritas
23.700 referensi `*_id`. Setiap temuan di bawah sudah dicek ke baris kode yang disebut.

## 1. Ringkasan

| Ukuran | Nilai |
|---|---|
| Nama koleksi yang muncul di kode | 166 |
| Koleksi yang benar-benar ditulis kode | 148 (lampiran A) |
| Koleksi "hantu" (dirujuk, tidak pernah ditulis) | 18 (+9 nama fiktif di Data Management) |
| Koleksi aktif tanpa index sama sekali | 67 yang dipakai ≥ 4 kali (termasuk `payment_requests`, `ar_invoices`, `credit_notes`) |
| Relasi rusak di data demo | 21 dari 93 jenis relasi |

**Yang sudah baik dan perlu dipertahankan**
- Kunci dokumen `id` = UUID string, konsisten 100% di semua koleksi berdata; `_id` Mongo tidak pernah bocor ke API (`serialize`).
- Soft delete seragam lewat `deleted_at` (+ index unik parsial `deleted_at: null` untuk kode master).
- Tanggal bisnis `YYYY-MM-DD` dan periode `YYYY-MM` sebagai string — konsisten.
- Jurnal idempoten: index unik `(source_type, source_id)` di `journal_entries`; pengecekan seimbang dalam sen (integer).
- Penomoran dokumen terpusat (`number_series`), persetujuan tertanam per dokumen (`approval_chain`).
- Satu daily sales per outlet+tanggal, satu daily close, satu payroll aktif per outlet+periode dijaga index unik.

**Temuan utama**: 10 bug data terkonfirmasi (§4), 7 risiko (§5), 10 duplikasi sumber kebenaran (§6). Semuanya adalah
**gejala** dari 7 akar masalah (§1A). Rencana perbaikan (§8) disusun per akar; bug di §4 menjadi tes penerimaan,
bukan daftar tambalan.

## 1A. Akar masalah (revisi setelah uji ulang)

Versi pertama dokumen ini mendaftar gejala lalu mengusulkan perbaikan satu per satu. Uji ulang — membaca riwayat
kode, menjalankan aplikasi, dan mengecek semua field yang dipakai query terhadap data — menunjukkan sebagian usulan itu
justru tambalan, dan bug B2 sendiri adalah hasil tambalan sebelumnya.

Bukti runtime (user Owner, saat yang sama, data demo): **Beranda & Pusat Persetujuan: 6 dokumen menunggu, 13 anomali
terbuka. Digest Owner: 0 persetujuan, 0 anomali.**

| Akar | Bukti | Gejala | Perbaikan akar | Tambalan yang dihindari |
|---|---|---|---|---|
| **AK1** Tidak ada kepemilikan data per domain | `journal_entries` diakses langsung dari 40 file, `daily_sales` 34, `goods_receipts` 26, `anomaly_events` 12. Logika antrean persetujuan ada di router (`routers/approvals.py::_build_queue_for_user`): Beranda mengimpornya dari router, Briefing/Digest menulis query sendiri ke koleksi yang tidak ada | B2, B3, B4, B7, B8, B10; angka yang sama dihitung beda (persetujuan, posisi kas D6, sisa hutang D9) | tiap domain menyediakan fungsi baca resmi — **satu angka, satu fungsi** (`approvals.pending_for(user)`, `anomaly.open_summary()`, `kdo.list_orders()`, `cash.position()`, `ap.outstanding()`); modul lain wajib memanggilnya. Tes arsitektur: koleksi transaksi hanya boleh diakses modul pemiliknya | mengganti nama koleksi/field di tiap konsumen — logika tetap terduplikasi dan pecah lagi saat penyimpanan berubah |
| **AK2** Kegagalan diam-diam + tes tidak lewat jalur produsen | MongoDB mengembalikan hasil kosong untuk koleksi/field yang tidak ada. Tes "F4 forensik 2026-06" hanya mengecek "200 + xlsx" laporan KDO, lalu laporan diarahkan ke koleksi seed (komentar kodenya menyebut `kdo_bdo_orders` "canonical"). 25 dari 65 file tes adalah tes HTTP live yang tidak jalan di CI | semua bug "angka 0 / daftar kosong" lolos tanpa error | **tes kontrak**: data dibuat lewat fungsi produsen (mis. simpan anomali, ajukan voucher) lalu konsumen wajib menampilkan angka itu; mode ketat di tes yang menolak nama koleksi tak terdaftar | tes yang menyisipkan dokumen fixture berbentuk sesuai asumsi konsumen |
| **AK3** Metadata koleksi tersebar | daftar koleksi ditulis tangan di `ensure_indexes`, Data Management, arsip, dataset AI, skrip patch index | B1, B5, B9, R3, R4 | **registri koleksi tunggal** (domain, pemilik, index, retensi, cadangan) dibaca semua pihak + tes "nama koleksi di kode harus terdaftar" | melengkapi `ALL_COLLECTIONS` dengan 105 nama |
| **AK4** Tidak ada jalur tulis standar | `repositories/base.py` (stempel waktu & soft delete seragam) hanya dipakai 1 file; 56 file membuat `_now()` sendiri | format tanggal campur, `created_by` tidak seragam, `active`/`is_active`, field ganda `fixed_assets` | satu helper tulis (stempel `created_at/updated_at/created_by/deleted_at`) dipakai semua service + cek yang melarang stempel manual; **baru setelah itu** migrasi data lama | migrasi data 7 koleksi saja — penulis lama terus menghasilkan format campur |
| **AK5** Fitur baru dibangun di samping, bukan menggantikan | `public_*` vs master, `cash_accounts` vs `bank_accounts`, `kdo_bdo_orders` vs `purchase_requests`, tiga mesin aturan rekonsiliasi (termasuk `bank_recon_rules` buatan F3d) | D1–D10 | per konsep bisnis tetapkan satu pemilik (keputusan bisnis), migrasi, hapus yang lama; fitur baru wajib memakai/menggantikan penyimpanan yang ada | job sinkronisasi antar-salinan |
| **AK6** Retensi tanpa kebijakan tunggal | TTL `log_entries.ts_dt` mati; `archival_service` hanya manual (tidak terjadwal); retensi AI terpisah (terjadwal) | log, audit, notifikasi tumbuh terus | kebijakan retensi per koleksi di registri + satu job terjadwal (arsip dulu, baru hapus) | mengisi `ts_dt` agar TTL aktif — TTL akan menghapus log sebelum diarsipkan |
| **AK7** Cadangan lewat ekspor JSON | ekspor mengubah datetime jadi teks; impor menyisipkan apa adanya (`routers/data_management.py`) | pemulihan dari UI merusak tipe data, selain tidak lengkap (B1) | cadangan/pulihkan di UI memakai `mongodump`/`mongorestore` (sudah dipakai backup harian VPS); ekspor JSON/Excel hanya untuk analisis | melengkapi daftar ekspor |

**Koreksi atas usulan versi pertama**
- R1 "index untuk 67 koleksi" adalah tebakan: volume data FnB 7 toko kecil, index tambahan menambah beban tulis tanpa
  bukti manfaat. Yang tetap benar: index unik `id` dan `doc_no` sebagai **penjaga integritas**. Index kinerja ditetapkan
  dari pengukuran di VPS (profiler MongoDB / `$indexStats`), termasuk menghapus index yang tak pernah dipakai.
- B6 "isi `ts_dt`" bertentangan dengan desain arsip → hapus TTL mati, jadwalkan retensi (AK6).
- B1 "lengkapi daftar ekspor" tetap menghasilkan cadangan yang merusak tipe data (AK7).
- S2 versi pertama memigrasi data sebelum memperbaiki penulisnya (AK4).

**Celah metode analisis ini**
- Data yang diprofil adalah **data demo** (snapshot 25 Nov), bukan data produksi di VPS → perlu skrip diagnosa
  baca-saja yang dijalankan di VPS (jumlah dokumen, tipe field, referensi yatim, pemakaian index) tanpa mengirim isi data.
- Pemindaian statis berbasis pola teks. Penulisan dengan nama koleksi dinamis sudah dicek manual (tidak ada yang menulis
  ke koleksi hantu). Pengecekan field query vs field data menemukan B10; 18 kandidat lain adalah field yang hanya muncul
  pada kondisi tertentu (mis. `payment_status` setelah dibayar) dan belum terbukti salah.
- Identitas karyawan ↔ pengguna hanya lewat `employees.user_id` **atau** email yang sama, tanpa relasi eksplisit;
  dampaknya pada data nyata belum dianalisis.

## 2. Peta domain

| Domain | Koleksi inti | Catatan |
|---|---|---|
| Master & organisasi | `groups` → `brands` → `outlets`; `items`/`categories`; `vendors`; `employees`; `chart_of_accounts`; `bank_accounts`; `users`/`roles` | CRUD generik `routers/master.py` |
| Penjualan & outlet | `daily_sales` (ringkasan/hari), `sales_transactions` + `sales_lines` (detail impor POS), `daily_close_records`, `petty_cash_transactions` | |
| Procurement | `purchase_requests` (juga KDO/BDO/FDO via `source`) → `purchase_orders` → `goods_receipts` | |
| Hutang | `goods_receipts` (status bayar per GR) + `ap_ledgers` (invoice/opening) → `payment_requests` → `payment_runs` | dua sub-ledger, lihat D9 |
| Piutang | `ar_customers` → `ar_invoices` (+`receipts[]`) ↔ `ar_receipts`; `credit_notes` | |
| Kas & Bank | `bank_accounts` (GL) → `cash_vouchers`, `fund_transfers`, `bank_recon_sessions`, `bank_recon_rules` | `cash_accounts` terpisah, lihat D6 |
| Buku besar | `journal_entries` (baris tertanam `lines[]`), `accounting_periods`, `recurring_journals` | |
| Inventori | `inventory_movements` (sumber saldo stok), `transfers`, `adjustments`, `opname_sessions` | saldo dihitung dari movement |
| HR | `employees` → `payroll_cycles` (`employees[]` tertanam), `salary_masters`, `leave_requests`, `employee_advances`, `service_charge_periods` | |
| CRM | `customers` (member, punya login) → `loyalty_transactions`, `redemptions` → `rewards`; `reservations` | |
| Website & e-menu | `public_brands`, `public_outlets`, `public_menu_items`, `brand_menu_*` | terpisah dari master ERP, lihat D1–D3 |
| AI | `ai_sessions`, `ai_runs`, `ai_actions`, `ai_memories`, `ai_knowledge_*`, `ai_automations`, `anomaly_events`, `wa_*` | |

```mermaid
erDiagram
  brands ||--o{ outlets : punya
  outlets ||--o{ daily_sales : "1 per tanggal"
  purchase_requests ||--o{ purchase_orders : converted_to_po_ids
  purchase_orders ||--o{ goods_receipts : po_id
  vendors ||--o{ goods_receipts : vendor_id
  goods_receipts ||--o{ payment_requests : gr_id
  vendors ||--o{ ap_ledgers : vendor_id
  ap_ledgers ||--o{ payment_runs : "payments[]"
  ar_customers ||--o{ ar_invoices : customer_id
  ar_invoices ||--o{ ar_receipts : "receipts[]"
  ar_invoices ||--o{ credit_notes : ref_id
  goods_receipts ||--o{ credit_notes : gr_id
  bank_accounts }o--|| chart_of_accounts : gl_account_id
  bank_accounts ||--o{ cash_vouchers : account_id
  bank_accounts ||--o{ bank_recon_sessions : bank_account_id
  journal_entries }o--|| chart_of_accounts : "lines[].coa_id"
  daily_sales ||--o| journal_entries : "source_type+source_id"
  goods_receipts ||--o| journal_entries : "source_type+source_id"
  items ||--o{ inventory_movements : item_id
  outlets ||--o{ inventory_movements : outlet_id
  employees ||--o{ leave_requests : employee_id
  customers ||--o{ loyalty_transactions : customer_id
  rewards ||--o{ redemptions : reward_id
```

## 3. Konvensi & konsistensi

| Aspek | Kondisi sekarang | Dampak | Usulan standar |
|---|---|---|---|
| Timestamp | 6.166 nilai string ISO UTC (`+00:00`), 4.318 nilai BSON datetime (`customers`, `loyalty_transactions`, `rewards`, `brand_menu_*`, `public_menu_items`, `public_news`) | filter rentang string tidak cocok dengan field datetime; dataset AI perlu flag khusus `datetime_dates` | string ISO UTC untuk semua `*_at` (mayoritas kode sudah begitu); field datetime terpisah hanya untuk index TTL |
| Penanda aktif | `active` (187 rujukan), `is_active` (32), `enabled` (58); `users` punya `active` + `is_active` + `status` | filter "aktif" bisa salah koleksi | `active` untuk master; `status` untuk dokumen; `enabled` hanya untuk fitur/jadwal |
| `created_by` | user id, employee id (`leave_requests`), nama/email (`ar_invoices`), `"system-seed"`/`"system"` | jejak audit tidak bisa di-join ke `users` | selalu user id; aktor sistem `system:<job>`; karyawan di `employee_id` |
| Nominal | double 2 desimal, campur int/double (`amount:int` vs `grand_total:double`) | aman untuk Rupiah karena jurnal dicek dalam sen | pertahankan; bulatkan 2 desimal saat tulis (sudah di jurnal) dan dokumentasikan |
| `brand_id` | ERP memakai `brands.id` (kode `BKY`), e-menu/website memakai `public_brands.id` (kode `the-bakery`) | tidak bisa menghubungkan penjualan dengan konten brand | lihat D1 |
| Nama ter-denormalisasi | `outlet_name`, `customer_name`, `brand_name`, `brand_code` disalin ke dokumen | basi bila master diganti nama | boleh untuk dokumen ter-posting (snapshot); jangan dipakai sebagai kunci |
| Field ganda | `fixed_assets`: `acquisition_value`/`purchase_cost`, `acquisition_date`/`purchase_date`, `depreciation_method`/`dep_method`, `accumulated_depreciation`/`accumulated_dep`, `asset_number`/`asset_code` | dua versi skema hidup bersama | migrasi ke satu set nama (yang dipakai dataset AI: `purchase_*`, `asset_code`) |

## 4. Bug data (terkonfirmasi di kode)

Daftar ini adalah **gejala**; kolom "Akar" menunjuk ke §1A. Tiap bug menjadi tes penerimaan perbaikan akarnya.

| # | Temuan | Bukti | Dampak |
|---|---|---|---|
| B1 | **Ekspor "Semua data" (Data Management) tidak lengkap.** Daftar `ALL_COLLECTIONS` berisi 59 nama: 19 di antaranya hantu, dan 105 koleksi nyata tidak ikut (`ap_ledgers`, `ar_invoices`, `accounting_periods`, `payroll_cycles`, `customers`, `credit_notes`, `cash_vouchers`, `recurring_journals`, dll.). Hapus-per-kategori juga melewatkan koleksi yang sama. | `routers/data_management.py:55-145` | Cadangan dari UI tidak bisa dipakai memulihkan sistem; hapus kategori Finance meninggalkan nota/voucher yatim. Backup harian VPS (`mongodump`) tetap utuh. |
| B2 | **Laporan Excel KDO/BDO & dataset AI `kitchen_orders` membaca `kdo_bdo_orders`**, padahal order asli disimpan di `purchase_requests` (`source` = KDO/BDO/FDO). `kdo_bdo_orders` hanya diisi seed. | `reports_excel_sales_service.py:308`, `ai/agent/datasets.py:191` vs `kdo_bdo_service.py:43` | Laporan & jawaban AI hanya melihat data demo, bukan order nyata. |
| B3 | **Anomali di Digest Owner selalu kosong**: query memfilter `detected_at >= 24 jam`, field itu tidak pernah diisi (anomali memakai `created_at`/`scan_date`). Briefing harian juga mengurutkan dengan `detected_at`. | `owner_digest_service.py:145`, `daily_briefing_service.py:159` vs `_anomaly/storage_notif.py:43` | Owner tidak pernah melihat anomali di digest. |
| B4 | **Jumlah persetujuan tertunda selalu 0** di Briefing, Digest, dan jadwal laporan: dihitung dari `approval_steps`, koleksi yang tidak pernah ditulis (persetujuan tersimpan di `approval_chain` tiap dokumen). | `daily_briefing_service.py:185`, `owner_digest_service.py:155`, `report_schedule_service.py:96` | Angka persetujuan menyesatkan. |
| B5 | **Index salah field**: `goods_receipts` di-index pada `received_at`, padahal field-nya `receive_date`. | `core/db.py` bagian Procurement | Index tidak berguna; query GR per tanggal tetap scan (index `receive_date` baru dibuat saat modul Sourcing dipanggil). |
| B6 | **TTL log tidak jalan**: index TTL dibuat pada `log_entries.ts_dt`, field yang tidak pernah ditulis (log menulis `ts` string). | `core/db.py:309` vs `core/logging_config.py:91` | Log hanya terpangkas bila job arsip berjalan; tanpa itu tumbuh terus. |
| B7 | **Lamaran kerja kehilangan judul lowongan**: mencari `db.jobs`, padahal lowongan ada di `job_listings`. | `job_application_service.py:46` | `job_title` lamaran selalu kosong. |
| B8 | **Drilldown outlet membaca `incentives`** (tidak ada); data insentif ada di `incentive_runs`. | `_exec_drilldown/outlet_drilldown.py:83` | Insentif per outlet selalu 0. |
| B9 | **`foc_logs` vs `foc_entries`**: index & Data Management memakai `foc_logs`, modul FOC menulis `foc_entries`. | `core/db.py`, `routers/data_management.py` vs `_hr/foc.py:77` | Index tidak terpakai; FOC tidak ikut ekspor/hapus. |
| B10 | **Notifikasi permintaan tambahan budget outlet tidak pernah terkirim**: mencari user lewat field `users.permissions`, padahal izin diturunkan dari `role_ids` saat request (`core/security.py:106`) dan tidak pernah disimpan; galat ditelan `try`. | `_outlet_budget/increase.py:53` | Eksekutif tidak tahu ada permintaan. |
| B11 | **Halaman kustom (Page Builder) terjadwal tidak pernah terbit**: job `cms_schedule_publish` memperbarui `public_pages` (hantu; halaman ada di `custom_pages`), dan `publish_at`/`unpublish_at` halaman disimpan sebagai string ISO sehingga perbandingan `$lte` dengan datetime tidak pernah cocok. Ditemukan oleh mode ketat registri (P1). | `_scheduler/jobs.py:205`, `_cms_advanced/pages.py:63` | Jadwal terbit/tarik halaman diabaikan diam-diam. |
| B12 | **Reset data demo meninggalkan hutang lama**: `seed_demo.py` & `seed_phase7b_demo.py` mengosongkan `ap_ledger` (hantu; yang asli `ap_ledgers`); skrip patch index memverifikasi `service_charge_runs`/`payroll_runs` (mati). Ditemukan oleh pemindai pola loop. | `seed/seed_demo.py:393`, `seed/seed_phase7b_demo.py:54`, `seed/patch_indexes_phase4_perf.py:69` | Demo yang di-reset menampilkan AP yatim. |
| B13 | **Notifikasi "item baru menunggu approval" (KDO/BDO/FDO) tidak sampai ke siapa pun**: penerima difilter `users.active: True`, padahal pengguna (seed produksi & UI admin) hanya punya `status`. Akar sama dengan B10: tiap modul mencari "pengguna yang memegang izin X" dengan query sendiri. | `kdo_bdo_service.py:234` | Item master baru dari order dapur tidak pernah ditinjau. |
| B14 | **Antrean persetujuan beda aturan dengan tombol Setujui**: antrean hanya memeriksa `any_of_perms`; langkah workflow mode role/user (izin kosong) dianggap "semua berhak" sehingga muncul di antrean & angka Beranda semua pengguna padahal approve ditolak; penerima delegasi justru tidak melihat dokumen yang boleh ia setujui. | `routers/approvals.py::_build_queue_for_user` vs `_approval/permissions.py::_user_matches_step` | Angka persetujuan membengkak / dokumen tak terlihat oleh delegasi. |

Akar per bug: B1 → AK3 + AK7 · B2, B3, B4, B7, B8, B10, B13, B14 → AK1 + AK2 · B5, B9, B11, B12 → AK3 (+ AK2 untuk B11) · B6 → AK6.

## 5. Risiko kinerja & integritas

| # | Temuan | Usulan |
|---|---|---|
| R1 | **Koleksi aktif tanpa index** — bahkan lookup `{"id": ...}` men-scan seluruh koleksi. Terbanyak dipakai: `payment_requests` (48 operasi), `ar_invoices` (34), `redemptions`, `wa_links`, `fixed_assets`, `ai_actions`, `leave_requests`, `bank_recon_sessions`, `credit_notes`, `recurring_journals`, `cash_vouchers`, `fund_transfers`, `sales_transactions`/`sales_lines` (volume terbesar dari impor POS). | **Dikoreksi (§1A):** index unik `id` untuk semua koleksi sebagai penjaga integritas; index kinerja hanya dari pengukuran di VPS |
| R2 | **Nomor dokumen tidak unik di level DB** (`doc_no`, `invoice_no`) — hanya bergantung pada `number_series`. | index unik parsial `(doc_no)` per koleksi dokumen, `deleted_at: null` |
| R3 | **Skrip `seed/patch_indexes_*` tidak dijalankan otomatis** dan menargetkan nama yang salah (`audit_logs`, `reward_redemptions`, `ap_invoices`, `item_price_history`, field `event_type`). | pindahkan index yang valid ke `ensure_indexes`, hapus skripnya |
| R4 | `categories` dan `regions` tidak punya index unik `code` (master lain punya). | tambahkan bersama R1 |
| R5 | **Riwayat `ai_sessions.messages` tidak dibatasi** — tiap giliran mengirim seluruh riwayat (biaya naik linear) dan dokumen bisa mendekati batas 16 MB. Hasil alat sudah diringkas, riwayatnya belum. | pangkas/ringkas riwayat lama (mis. simpan 30 giliran terakhir + ringkasan) |
| R6 | **Dua master rekening**: `bank_accounts` (terhubung GL; dipakai Kas & Bank, payment, rekonsiliasi) vs `cash_accounts` (saldo diisi manual; dipakai Posisi Kas, Briefing, Digest, detektor anomali). | saldo Posisi Kas dihitung dari GL per `bank_accounts`; `cash_accounts` jadi tampilan/target, lalu dipensiunkan |
| R7 | `$push` tanpa batas: `anomaly_events.comments`, `ap_ledgers.payments`, `ar_invoices.receipts`, `procurement email_log`, `ai_runs.events`. Volume per dokumen wajar, kecuali `ai_runs.events` pada run panjang. | `$slice` untuk `ai_runs.events` |

## 6. Duplikasi sumber kebenaran (utang desain)

| # | Area | Koleksi | Masalah | Arah |
|---|---|---|---|---|
| D1 | Brand | `brands` vs `public_brands` | tidak ada field penghubung; kode berbeda (`BKY` vs `the-bakery`) | tambah `erp_brand_id` di `public_brands`, isi lewat pemetaan sekali |
| D2 | Menu & harga | `menu_items` (HPP/resep) vs `brand_menu_items` (e-menu) vs `public_menu_items` (website) | 3 harga untuk menu yang sama | `menu_items` sebagai master; e-menu & website menyimpan `menu_item_id` + flag tampil |
| D3 | Outlet | `outlets` vs `public_outlets` | alamat/jam buka/telepon bisa beda | `public_outlets.outlet_id` + ambil data dasar dari master |
| D4 | Pelanggan | `customers` (member) vs `ar_customers` (B2B); `loyalty_users` hantu | terpisah wajar, tapi tidak ada tautan untuk korporat yang juga member | opsional `customer_id` di `ar_customers` |
| D5 | Aturan pencocokan bank/jurnal | `recon_rules` (dipelajari AI), `bank_recon_rules` (manual, F3d), `categorization_rules` (AI jurnal) | tiga mesin aturan dengan tujuan mirip — termasuk yang baru dibuat di F3d | satukan ke `bank_recon_rules`; pola AI masuk sebagai usulan aturan |
| D6 | Rekening & saldo kas | `bank_accounts` vs `cash_accounts` (+`cash_balance_snapshots`) | lihat R6 | — |
| D7 | Pengaturan | `system_settings` vs `system_configs` vs `seo_settings` | tiga tempat konfigurasi | `system_settings` dengan kategori |
| D8 | Berkas | `attachments`, `files`, `ai_files`, `media_library`, `brand_menu_pdfs` | lima indeks berkas | `attachments` dengan `category` |
| D9 | Hutang | `goods_receipts` (paid/credited per GR) vs `ap_ledgers` (balance) | aging & sisa hutang dihitung dari dua tempat | satu sub-ledger AP (`ap_ledgers` dibuat dari GR saat diterima) |
| D10 | Preferensi | `user_preferences` vs `ai_user_prefs` | dua tempat preferensi pengguna | gabung per pengguna dengan namespace |

## 7. Data demo

Dari 23.700 referensi `*_id` yang diperiksa, 21 jenis relasi rusak. Ini hanya terjadi di seed, bukan di kode
transaksi, tapi membuat dashboard demo tampak kosong:
- `loyalty_transactions.outlet_id/brand_id` berisi slug (`outlet-1`, `brand-bensu`), bukan id outlet/brand → analitik loyalty per outlet kosong (3.640 baris).
- `public_menu_items` & `public_news` merujuk brand yang tidak ada di `brands` maupun `public_brands`.
- `created_by`/`posted_by` berisi `system-seed`/`seed` (lihat konvensi `created_by`).

## 8. Rencana perbaikan per akar masalah (revisi)

Prinsip: **tulis tes yang mereproduksi gejala dulu (harus gagal), perbaiki akarnya, tes lulus** — bukan menambal
konsumen satu per satu. Urutan:

| Tahap | Akar | Isi | Selesai bila | Perkiraan |
|---|---|---|---|---|
| P0 — ukur data nyata | celah metode | `scripts/schema_diagnose.py` baca-saja untuk VPS: jumlah dokumen, tipe field campur, referensi yatim, `$indexStats`, ukuran koleksi — hanya angka, tanpa isi data | laporan diagnosa produksi tersedia; prioritas & index kinerja ditetapkan dari angka ini | < 1 sesi (+ Anda menjalankan 1 perintah di VPS) |
| P1 — fondasi pencegah | AK3, AK2 | registri koleksi `core/collections.py`; tes "nama koleksi di kode harus terdaftar"; mode ketat di tes; **tes kontrak** produsen→konsumen untuk B2–B4, B7, B8, B10 (gagal dulu) | tes kontrak ada di CI dan mereproduksi bug | 1 sesi (bersama P2) |
| P2 — kepemilikan domain | AK1 | antrean persetujuan pindah dari router ke `services/_approval/queue.py`; fungsi baca resmi anomali, order KDO/BDO, insentif, approver yang berhak, lowongan; Briefing/Digest/Beranda/laporan/dataset AI memanggilnya; tes arsitektur untuk koleksi transaksi (daftar izin yang menyusut bertahap) | tes kontrak P1 lulus; Beranda = Briefing = Digest = Pusat Persetujuan | |
| P3 — retensi & cadangan | AK6, AK7, AK3 | satu job retensi terjadwal dari registri (arsip dulu, baru hapus), hapus TTL mati; cadangan/pulihkan UI lewat `mongodump`; ekspor & hapus-per-kategori membaca registri; index dari registri (B5, B9, R3, R4); unik `id` & `doc_no` | B1, B5, B6, B9 tidak bisa terjadi lagi (dicek tes registri) | 1 sesi |
| P4 — jalur tulis standar | AK4 | helper stempel tulis + cek yang melarang stempel manual; **lalu** migrasi idempoten (`data_migrations.py`): timestamp, `created_by`, `active`, field ganda `fixed_assets`; batas riwayat AI (R5); perbaiki seed (§7) | tidak ada lagi format campur di data baru maupun lama | 1 sesi |
| P5 — satu pemilik per konsep | AK5 | D1–D10, termasuk menyatukan `recon_rules`/`categorization_rules` ke `bank_recon_rules` (F3d) dan saldo kas dari GL | tiap konsep bisnis punya satu koleksi pemilik | 2–3 sesi, **butuh keputusan bisnis** |

Migrasi data dijalankan lewat `services/data_migrations.py` agar idempoten dan ikut berjalan saat startup.

## 9. Status implementasi (12 Des 2026)

**P0–P3 selesai.** Tiap bug: tes kontrak lewat produsen asli dibuat dulu dan **gagal**, akar diperbaiki, tes lulus.

| Tahap | Hasil |
|---|---|
| P0 | `backend/scripts/schema_diagnose.py` (baca-saja; hanya nama/tipe/angka). Perintah VPS di `docs/DEPLOY.md` §5a. Pada data demo menemukan 21 relasi yatim (sama dengan audit) dan index salah field B5. |
| P1 | Registri `core/collections.py` (150 koleksi: domain, kategori Data Management, `owners`, status, `protected`, `GENERIC_READERS`). `get_db()` mode ketat di tes (`conftest.py`) menolak nama tak terdaftar; produksi hanya memberi peringatan. `tests/test_collection_registry.py` memindai seluruh kode (atribut, `db["x"]`, konstanta, `Dataset(...)`, loop nama koleksi). Data Management: kategori, daftar ekspor & `PROTECTED` dari registri; impor menolak nama tak terdaftar. Index mati dibuang saat startup (`_drop_stale_indexes`). `scripts/verify_contract.py` kini membaca registri. |
| P2 | Fungsi baca resmi: antrean persetujuan `services/_approval/queue.py` (`build_queue`/`pending_count`), anomali `_anomaly/queries.open_summary`, penerima per izin `core.security.users_with_any_perm`, order KDO `kdo_bdo_service.iter_orders/count_orders/storage_filter`, lowongan `job_listing_service`, insentif `_hr/incentive.outlet_period_totals`, harga terakhir `vendor_item_service.latest_prices`, petty cash `outlet_service.petty_cash_pending_count`. Konsumen (Beranda, Briefing, Digest, jadwal laporan, drilldown, laporan Excel, dataset AI, AI vendor) memanggilnya. Utang akses lintas domain: 223 → 210 pasangan (`tests/collection_access_baseline.json`, hanya boleh berkurang). |

Bug yang diperbaiki: B1 (daftar ekspor/hapus dari registri), B2, B3, B4, B5, B7, B8, B9, B10–B14, plus temuan saat implementasi: index hantu di
skrip patch (`item_price_history`, `audit_logs`, `ap_invoices`, `reward_redemptions`), `seed_compro` yang mengosongkan
koleksi inti dengan skema lama (dihapus), seed reservasi membaca `loyalty_users`, service charge drilldown membaca
field `distributable_amount` (salah), "petty cash menunggu" menghitung status `draft` yang tidak pernah ditulis,
`seed_outlet_budgets` mencari `users.permissions`, dan celah keamanan dataset AI (filter pengguna bisa menimpa filter
dasar dataset).

Verifikasi runtime (backend tiruan, Owner): Pusat Persetujuan = Beranda = Briefing = Digest = **6** (sebelumnya
Digest/Briefing 0); setelah pemindaian anomali, Digest menampilkan 8 anomali baru 24 jam (sebelumnya selalu 0).
Migrasi `kdo_bdo_orders` → `purchase_requests`: 42 order demo, status `closed` (asli di `legacy_status`) agar tidak
masuk antrean/PO/budget.

**Perubahan perilaku:** grup/brand/outlet pindah dari kategori hapus "CMS" ke "Master"; ekspor JSON berlabel "Ekspor
semua data (JSON)" (bukan cadangan penuh, AK7); vendor tanpa scorecard tidak lagi dinilai 0 (bobot dibagi ke harga,
lead time, recency); laporan riwayat order dapur dengan `outlet_ids=[]` = tidak ada toko (dulu semua toko).

**P3 selesai (12 Des 2026)** — tiap perbaikan dibuktikan dengan tes yang gagal pada kode lama:

| Bagian | Hasil |
|---|---|
| Integritas (AK2) | `core/db.py`: index unik `id` (parsial, id string) untuk semua koleksi aktif di registri — pengecualian beralasan `_ID_NOT_UNIQUE` (`recipe_versions` menyalin id resep); unik `doc_no` untuk 19 koleksi dokumen bernomor seri; `code` unik `categories`/`regions` (R4). Index yang gagal (data lama kembar) dicatat di `INDEX_FAILURES` + log — dulu satu index unik gagal = backend tidak start. Index valid dari `seed/patch_indexes_*` dipindah ke `ensure_indexes`, skripnya dihapus (R3). `schema_diagnose.py` menghitung kunci kembar (angka saja). |
| Retensi (AK6, B6) | Kebijakan `retention=` per koleksi di registri (11 koleksi; hari tetap + override env `RETENTION_<KOLEKSI>_DAYS`, atau ikut kebijakan AI). Satu job `data_retention` 02:15 WIB menggantikan arsip manual & `ai_retention` (id lama tetap jalan). Filter umur string ISO ∪ BSON datetime; arsip menyimpan `_id` asli & idempoten; anggaran waktu per run. TTL mati `log_entries.ts_dt` dibuang; field umur di-index otomatis. |
| Backup & pulihkan (AK7) | `services/backup_service.py`: backup `.tar.gz` lossless bertata letak mongodump (`dump/<db>/<koleksi>.bson` + metadata, `manifest.json`), bisa juga `mongorestore --drop --dir dump/`. Pulihkan dari UI (tab "Backup & Pulihkan", ketik `PULIHKAN`): arsip divalidasi penuh dulu (path, tipe anggota, ukuran, dekode tiap dokumen), backup otomatis sebelum pemulihan (3 terbaru, volume `backups`), hanya koleksi terdaftar. Restore JSON `/import/backup` yang mengubah tanggal jadi teks dihapus; ekspor JSON berlabel "untuk analisis — bukan backup". |

Temuan saat P3: riwayat scheduler ditulis `ran_at` tetapi arsip & index memakai `started_at` (tidak pernah ditulis →
riwayat tidak pernah terarsip); cek registri di `/import` ter-paste di dalam docstring (tidak pernah jalan); Impor Cerdas
membuat kode kategori kembar bila nama panjang terpotong (kini diberi akhiran `-2`); unduhan backup dikompres ulang oleh
GZip (kini dilewati).

**Perubahan perilaku P3:** arsip/retensi berjalan otomatis tiap malam; cache struk OCR dihapus (bukan diarsip);
dokumen ber-`id`/`doc_no` kembar kini ditolak database (`DuplicateKeyError`) alih-alih tersimpan diam-diam; pemulihan
mengganti seluruh koleksi termasuk pengguna & pengaturan (restart backend setelahnya).

**Sisa (belum dikerjakan):**
- Index kinerja dari hasil diagnosa VPS (`schema-report.md`) — termasuk membersihkan kunci kembar bila ada.
- Koleksi `*_archive` belum punya batas umur sendiri (tumbuh terus); pemulihan besar di mode "VPS bersama" (nginx,
  batas unggah 25 MB) lewat CLI `mongorestore`.
- P4: helper stempel tulis + migrasi format campur. P5: konsolidasi D1–D10 (butuh keputusan bisnis).
- Masih membaca koleksi domain lain langsung (tercatat di baseline): `daily_close_service`, `_outlet_budget/actuals`,
  `outlet_service`, `routers/outlet.py` (order KDO); `routers/hr.py` (lowongan); `ai_domain/outlet_hr.py`,
  `excel_reports_service.py` (anomali); petty cash & order mendesak belum masuk antrean persetujuan.
- `job_application_service`: email HR selalu gagal (argumen `send_email` salah, alamat tetap) — di luar skema data.

## Lampiran A — Inventaris koleksi aktif (148)

| Domain | Jumlah | Koleksi |
|---|---|---|
| Master & organisasi | 17 | `groups`, `brands`, `outlets`, `items`, `categories`, `vendors`, `vendor_items`, `employees`, `chart_of_accounts`, `tax_codes`, `payment_methods`, `bank_accounts`, `number_series`, `business_rules`, `users`, `roles`, `regions` (via CRUD generik) |
| Penjualan & outlet | 14 | `daily_sales`, `sales_transactions`, `sales_lines`, `daily_close_records`, `petty_cash_transactions`, `urgent_purchases`, `foc_entries`, `vouchers`, `lb_fund_ledger`, `outlet_budgets`, `budget_increase_requests`, `import_batches`, `import_recipes`, `kdo_bdo_orders` (seed saja) |
| Procurement & sourcing | 11 | `purchase_requests`, `purchase_orders`, `goods_receipts`, `rfqs`, `supplier_prices`, `market_list_prices`, `market_list_quarters`, `price_periods`, `vendor_item_price_history`, `purchase_history`, `pricelist_analyses` |
| Inventori & menu | 8 | `inventory_movements`, `transfers`, `adjustments`, `opname_sessions`, `stock_locks`, `menu_items`, `recipes`, `recipe_versions` |
| Keuangan | 27 | `journal_entries`, `accounting_periods`, `ap_ledgers`, `payment_requests`, `payment_runs`, `payment_run_templates`, `ar_customers`, `ar_invoices`, `ar_receipts`, `credit_notes`, `cash_vouchers`, `fund_transfers`, `recurring_journals`, `bank_recon_sessions`, `bank_recon_rules`, `recon_rules`, `recon_analyses`, `categorization_rules`, `cash_accounts`, `cash_balance_snapshots`, `budgets`, `fixed_assets`, `depreciation_entries`, `asset_events`, `withholding_transactions`, `efaktur_export_jobs`, `ebupot_export_jobs` |
| HR & payroll | 11 | `payroll_cycles`, `salary_masters`, `service_charge_periods`, `incentive_runs`, `incentive_schemes`, `employee_advances`, `leave_requests`, `overtime_requests`, `reimbursements`, `job_listings`, `job_applications` |
| CRM, loyalty & reservasi | 5 | `customers`, `loyalty_transactions`, `rewards`, `redemptions`, `reservations` |
| Website, e-menu & konten | 14 | `public_brands`, `public_outlets`, `public_menu_items`, `public_news`, `custom_pages`, `brand_menu_items`, `brand_menu_categories`, `brand_menu_pdfs`, `brand_instagram_posts`, `media_library`, `seo_settings`, `content_versions`, `content_analytics_daily`, `cms_workflow_history` |
| AI | 21 | `ai_actions`, `ai_sessions`, `ai_runs`, `ai_usage`, `ai_feedback`, `ai_files`, `ai_memories`, `ai_knowledge_docs`, `ai_knowledge_chunks`, `ai_research_notes`, `ai_pins`, `ai_inbox_items`, `ai_automations`, `ai_automation_runs`, `ai_user_prefs`, `ai_qa_sessions`, `forecast_guard_logs`, `anomaly_events`, `ocr_receipt_cache`, `wa_links`, `wa_messages` |
| Sistem & laporan | 20 | `system_settings`, `system_configs`, `audit_log`, `log_entries`, `notifications`, `notification_queue`, `refresh_tokens`, `scheduler_runs`, `scheduler_locks`, `digest_subscriptions`, `digest_logs`, `report_schedules`, `report_schedule_runs`, `saved_reports`, `attachments`, `files`, `user_preferences`, `tour_analytics_events`, `approval_delegations`, `_cache_kv` |

**Koleksi hantu (18)** — dirujuk tapi tidak pernah ditulis: `approval_steps`, `foc_logs`, `incentives`, `jobs`,
`item_price_history`, `vendor_scorecards`, `forecast_snapshots`, `report_templates`, `ai_categorize_history`,
`journal_lines`, `ap_invoices`, `loyalty_users`, `company_profile`, `cms_pages`, `cms_articles`, `cms_careers`,
`petty_cash`, `stock_transfers`, serta nama fiktif di Data Management (`payments`,
`rfq_sessions`, `stock_balances`, `stock_movements`, `stock_adjustments`, `periods`, `payroll_runs`,
`service_charge_runs`, `cms_media`).
