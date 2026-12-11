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

**Temuan utama**: 9 bug data yang sudah terkonfirmasi (§4), 7 risiko kinerja/integritas (§5), 10 duplikasi sumber kebenaran
(§6). Akar masalah sebagian besar sama: **tidak ada daftar koleksi terpusat** — nama koleksi ditulis manual di
`ensure_indexes`, Data Management, arsip, dataset AI, dan seed, sehingga mudah salah ketik/tertinggal (§8 R0).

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

## 5. Risiko kinerja & integritas

| # | Temuan | Usulan |
|---|---|---|
| R1 | **Koleksi aktif tanpa index** — bahkan lookup `{"id": ...}` men-scan seluruh koleksi. Terbanyak dipakai: `payment_requests` (48 operasi), `ar_invoices` (34), `redemptions`, `wa_links`, `fixed_assets`, `ai_actions`, `leave_requests`, `bank_recon_sessions`, `credit_notes`, `recurring_journals`, `cash_vouchers`, `fund_transfers`, `sales_transactions`/`sales_lines` (volume terbesar dari impor POS). | `id` unik untuk semua koleksi + index sesuai filter dominan (status+tanggal, outlet+tanggal, `next_run_date`) |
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

## 8. Rekomendasi & urutan kerja

**R0 — Registri koleksi (akar masalah).** Buat `backend/core/collections.py`: satu daftar setiap koleksi dengan domain,
modul pemilik, index, retensi, dan kategori cadangan. `ensure_indexes`, Data Management (ekspor/hapus), arsip, dan
dataset AI membaca daftar ini. Tambah tes yang gagal bila kode memakai nama koleksi yang tidak terdaftar — ini
mencegah B1, B5, B6, B8, B9 dan R3 terulang.

| Tahap | Isi | Perkiraan |
|---|---|---|
| S1 — perbaikan bug | B1–B9; index `id` + filter utama untuk koleksi R1; unik `doc_no` (R2); pindahkan index valid dari skrip patch (R3, R4); registri R0 + tesnya | 1 sesi |
| S2 — standardisasi | migrasi timestamp datetime → string ISO di 7 koleksi CRM/menu; `active`/`is_active`; `created_by`; field ganda `fixed_assets`; batas riwayat AI (R5); perbaiki seed (§7) | 1 sesi |
| S3 — konsolidasi | D1–D3 (brand/outlet/menu website ↔ master), D5 (satu mesin aturan), D6/R6 (saldo kas dari GL), D9 (satu sub-ledger AP) | 2–3 sesi, butuh keputusan bisnis |
| S4 — kebersihan | D7, D8, D10; hapus koleksi hantu dari kode | 1 sesi |

Migrasi data (S2/S3) dijalankan lewat `services/data_migrations.py` agar idempoten dan ikut berjalan saat startup.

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
