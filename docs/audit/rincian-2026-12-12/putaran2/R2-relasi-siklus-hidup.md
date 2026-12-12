# R2 — Relasi antar-data dan siklus hidup (mesin status)

Putaran 2, sudut R2. Repo `/home/user/ERPFNB` @ `e89753d` (hanya-baca). Eksperimen: skrip `KERJA/r2/exp_r2.py`, `exp_r2b.py`, `exp_r2c.py`, `exp_r2d.py` (keluaran `*.raw`), harness in-process DB `audit_r2*` (mongomock). Semua path kode relatif `backend/` kecuali disebut lain. Kode verifikasi: TK = terbaca di kode, DE = terbukti eksperimen, ST = bukti statis, DG = dugaan.

Catatan jujur: riset sumber primer web (WebSearch/WebFetch) tidak sempat dijalankan ulang di sesi ini. URL di §9 adalah sumber primer yang dikenal; **belum diverifikasi ulang pada 2026-12-12** dan harus dicek sebelum dikutip ke pihak luar. Semua butir yang berkaitan dengan regulasi pajak/akuntansi ditandai "perlu dikonfirmasi ke konsultan".

## 1. Ringkasan

| Severity | Jumlah |
|---|---|
| Kritis | 0 |
| Tinggi | 5 (R2-01…R2-05) |
| Sedang | 11 (R2-06…R2-16) |
| Rendah | 5 (R2-17…R2-21) |

Pola akar yang berulang (satu akar, banyak gejala):

1. **Tidak ada integritas referensial sama sekali** (tidak di DB, tidak di layanan): target FK tidak dicek saat tulis, tidak ada RESTRICT saat hapus. Master DELETE hanya soft-delete dengan satu guard (COA ber-posting).
2. **Status "approved" kelebihan beban**: mesin persetujuan (`services/_approval/runtime.py`) menulis `status` generik, lalu efek (movement/JE) dikerjakan pemanggil di luar mesin tanpa status "posted". Gagal di tengah → dokumen terjebak permanen.
3. **Claim-state transien tanpa janitor** (`posting/paying/sending/receiving/committing/approving`); hanya `daily_sales.validating` punya pelepasan basi (`_VALIDATING_STALE_SEC=300`, `outlet_service.py` ~263-290).
4. **Dokumen terposting tidak punya jalur pembalikan** (payroll, daily_sales, service charge, insentif, payment run, GR, FOC), dan **tidak ada hapus/void AR invoice**. Koreksi hanya lewat credit note / jurnal manual.
5. **Tanpa transaksi Mongo (standalone)**: urutan tulis multi-koleksi tidak atomik; kompensasi manual hanya di sebagian tempat (GR).

## 2. Model ER aktual vs ideal (inti)

### 2.1 ER aktual (dari kode, bukan niat)

Garis putus = referensi yang dipegang tetapi tidak diverifikasi saat tulis dan tidak dijaga saat hapus.

```mermaid
erDiagram
  PURCHASE_REQUESTS ||..o{ PURCHASE_ORDERS : "converted_to_po_ids (PR->PO, tanpa CAS)"
  PURCHASE_ORDERS ||..o{ GOODS_RECEIPTS : "po_id"
  GOODS_RECEIPTS ||--o| AP_LEDGERS : "ap_id / gr_id (1 GR : 1 AP)"
  GOODS_RECEIPTS ||..o{ INVENTORY_MOVEMENTS : "inventory_movement_ids"
  GOODS_RECEIPTS ||..o| JOURNAL_ENTRIES : "journal_entry_id"
  AP_LEDGERS ||..o{ PAYMENTS : "alokasi via payment (apply_gr_payment)"
  PAYMENTS ||..o| JOURNAL_ENTRIES : "source_type/source_id (unik)"
  PAYMENT_RUNS ||..o{ PAYMENTS : "run_id (claim approved->paying)"
  VENDORS ||..o{ PURCHASE_ORDERS : "vendor_id (TIDAK dicek)"
  VENDORS ||..o{ PAYMENTS : "payee (TIDAK dicek)"
  BANK_ACCOUNTS ||..o{ PAYMENTS : "bank_account_id (TIDAK dicek)"
  ITEMS ||..o{ PURCHASE_REQUESTS : "item_ids (TIDAK dicek)"
  DAILY_SALES ||..o{ SALES_TRANSACTIONS : "tidak ada FK kuat; dihitung ulang dari semua tx"
  SALES_TRANSACTIONS ||--o{ SALES_LINES : "transaction_id"
  DAILY_SALES ||..o| JOURNAL_ENTRIES : "journal_entry_id"
  AR_INVOICES ||..o{ AR_RECEIPTS : "invoice_id"
  AR_INVOICES ||..o{ CREDIT_NOTES : "invoice_id (status credited/overdue tersimpan)"
  PAYROLL_CYCLES ||..o| JOURNAL_ENTRIES : "journal_entry_id"
  EMPLOYEES ||..o{ SALARY_MASTER : "employee_id (yatim saat employee dihapus)"
  EMPLOYEES ||..o{ EMPLOYEE_ADVANCES : "employee_id"
  FOC_ENTRIES ||..o| JOURNAL_ENTRIES : "status posted SEBELUM jurnal"
  FOC_ENTRIES ||..o{ LB_FUND_LEDGER : "source_id tanpa unique, tanpa link JE"
  OUTLETS ||..o{ USERS : "outlet_ids (outlet dihapus tetap dirujuk)"
```

### 2.2 ER ideal (inti)

```mermaid
erDiagram
  PURCHASE_ORDER ||--o{ GOODS_RECEIPT : "po_id (wajib, dicek)"
  PURCHASE_ORDER ||--o{ VENDOR_INVOICE : "po_id"
  VENDOR_INVOICE ||--|| THREE_WAY_MATCH : "PO + GR + invoice"
  VENDOR_INVOICE ||--o{ AP_LEDGER : "1 faktur : 1 hutang"
  AP_LEDGER ||--o{ PAYMENT_ALLOCATION : "alokasi eksplisit"
  PAYMENT ||--o{ PAYMENT_ALLOCATION : "SUM(alokasi) <= nominal"
  PAYMENT ||--|| JOURNAL_ENTRY : "1 sumber : 1 jurnal aktif"
  JOURNAL_ENTRY ||--o| JOURNAL_ENTRY : "reversal_of"
  DAILY_SALES ||--|{ SALES_TRANSACTION : "SUM(tx)=total (invarian)"
  VENDOR ||--o{ PURCHASE_ORDER : "RESTRICT saat hapus"
```

Prinsip ideal: agregat dengan satu penulis per status (DDD), invarian lintas-entitas ditegakkan di layanan agregat + indeks unik + rekonsiliasi periodik; referensi dicek saat tulis dan RESTRICT saat hapus.

## 3. Relasi: kardinalitas, pemegang, cek saat tulis, perilaku hapus

| Relasi | Kardinalitas | Pemegang | Target dicek saat tulis? | Perilaku saat hapus/batal | Bukti |
|---|---|---|---|---|---|
| PR→PO | 1:N | PR `converted_to_po_ids` | PR harus `approved`; **tanpa CAS** | Batal PO tidak melepas PR (stuck `converted`) | `procurement_service.py:169-248` (update_many :235-238), DE X2 |
| PO→vendor/outlet/item | N:1 | PO | **Tidak** | PO hantu diterima (200), vendor_item otomatis dibuat | DE X1, TK :169-248 |
| PO→GR | 1:N | GR `po_id` | PO harus approved/sent/partial | Batal PO dari `partial` membiarkan GR `posted` + AP `open` | DE X4, `cancel_po` :319-335 |
| GR→AP | 1:1 | GR `ap_id`, AP `gr_id` | n/a | GR tidak punya void/hapus | `routers/procurement.py` (404 pada DELETE), DE X4 |
| GR (salinan AP) | denormalisasi | GR `payment_status/paid_amount/credited_amount` | n/a | Disinkron tidak atomik setelah `$inc` AP | `_finance/ap_settlement.py` |
| Payment→vendor/bank | N:1 | payment | **Tidak** (`create_payment` :118-203) | Payment ke vendor + bank yang sudah dihapus = 200 | DE C9 |
| Payment→JE | 1:1 | JE `(source_type, source_id)` | n/a | Indeks unik parsial `je_source_unique_partial` (`core/db.py` ~371-380) | TK, DE D1 |
| Payment run→payment | 1:N | payment `run_id` | n/a | Run posted tanpa pembalikan | `_finance/payment_runs.py:279-294` |
| daily_sales→sales_transactions | 1:N (logis) | tidak ada | n/a | `_apply_day` hitung ulang dari SEMUA tx → duplikat menggelembungkan | `smart_import/service.py:603`, DE S2 |
| sales_transactions→sales_lines | 1:N | line `transaction_id` | n/a | Rollback soft-delete keduanya sebelum cek kunci daily_sales | `service.py:663`, DE S1 |
| AR invoice→CN/receipt | 1:N | CN/receipt `invoice_id` | status `_AR_OK` | Void CN memulihkan status; tidak ada cancel/void invoice | DE X6, `credit_note_service.py` |
| Employee→salary master/kasbon | 1:N | child `employee_id` | n/a | Hapus employee = 200, salary master yatim | DE C4/C5 |
| Outlet→user/movement | 1:N | child | n/a | Hapus outlet = 200 (8 user, 35 movement merujuk) | DE C6 |
| Item→stock | 1:N | stock | n/a | Hapus item dengan stok 275 = 200 | DE C3 |
| Vendor→AP | 1:N | AP `vendor_id` | n/a | Hapus vendor dengan AP terbuka 13.175.504 = 200 | DE C1 |
| Bank account→payment method | 1:N | PM | n/a | Hapus akun bank yang dirujuk 3 PM = 200 | DE C2 |
| lb_fund_ledger→sumber | N:1 | `source_type/source_id` | tanpa unique | Tidak ada link ke JE; `balance_after` race | `_hr/lb_fund.py` `_lb_ledger_add` |
| number_series | counter atomik | `utils/number_series.py` | n/a | Atomik (60 paralel unik); format tanpa token `{0000}` menghasilkan nomor kembar | DE X8 |

### 3.1 Registri yang dipercaya vs perilaku nyata

| Registri | Yang dipercaya | Kenyataan |
|---|---|---|
| `core/collections.py` `owners` | Satu pemilik per koleksi | Hanya mencegah akses lintas-domain baru (baseline), bukan integritas data |
| Kategori Data Management (`routers/data_management.py`) | Kategori = kelompok mandiri | Hapus per kategori tidak menangani dependensi lintas-kategori (hapus `finance` tanpa `procurement` meninggalkan GR/AP yatim); `PROTECTED` hanya users/roles/number_series/system_settings |
| DM import JSON mode `merge` (:328) | Impor data | `$set` upsert per id dengan status apa pun = pintu samping menghidupkan dokumen batal |
| `backup_service` | Backup lossless | BSON per koleksi berurutan pada app hidup, bukan snapshot konsisten lintas koleksi; cron `mongodump --archive` pada standalone tanpa oplog |
| `retention=` | Umur data | Hanya koleksi AI/sistem; koleksi keuangan tanpa retensi (aman untuk kewajiban 10 tahun, tetapi tanpa arsip/legal hold) |

## 4. Mesin status

### 4.1 Tabel penulis per status (aktual)

| Entitas | Nilai status tertulis | Penulis | Catatan |
|---|---|---|---|
| purchase_requests | draft, submitted, awaiting_approval, approved, rejected, converted, closed | `create_pr`, `_approval/runtime.py`, `create_po` (converted), migrasi (closed) | `draft` jalan buntu (tidak ada submit); `converted` tidak pernah dilepas |
| purchase_orders | draft, awaiting_approval, approved, rejected, sent, partial, received, cancelled | `create_po`, runtime, `send_po`, `_post_gr_unlocked`, `cancel_po` | `closed` dibaca tapi tidak pernah ditulis; cancel boleh dari partial/sent/rejected |
| goods_receipts | posted, rejected | `_post_gr_unlocked` | tanpa void; kegagalan = hapus keras + void JE |
| ap_ledgers | open, partial, paid | `ap_settlement` (apply/revert) | `revert_gr_payment` mengabaikan debit note |
| payments | draft/approved/paying/paid/cancelled | `create_payment`, `mark_paid`, `cancel_payment`, payment_runs | cancel menerima `paying` tanpa CAS |
| payment_runs | draft, confirmed, posting, posted, cancelled | `payment_runs.py` | posted tanpa pembalikan; `net_amount` basi |
| journal_entries | posted, void (+ boolean `reversed`) | `_post_journal`, `reverse_journal`, 2 jalur void kompensasi | satu bidang, dua dimensi |
| daily_sales | draft, submitted, validating, validated, rejected | `outlet_service` | tanpa void/pembalikan |
| ar_invoices | open, sent, partial, paid, overdue, credited, (cancelled dibaca saja) | `_ar/*`, `credit_note_service._ar_status`, runtime | status persisten vs turunan campur |
| stock_adjustments | draft, awaiting_approval, approved, rejected | `create_adjustment`, runtime, `_post_adjustment_movements_locked` | `approved` berarti dua hal |
| stock_transfers | draft, sending, sent, receiving, received | `inventory_service` | tanpa cancel/selisih |
| payroll_cycles | draft, approved, posting, posted, cancelled | `_hr_payroll/cycle.py` | posted tanpa pembalikan |
| service_charge/incentive | calculated, approved, posting, posted | `_hr/service_charge.py`, `incentive.py` | posted terminal |
| employee_advances | draft, awaiting_approval, approved, repaying, settled | `_hr/advances.py` | pola approved-tapi-tidak-terposting |
| leave_requests | submitted, awaiting_approval, approved, rejected, cancelled | `leave_service.py` | cancel tanpa CAS |
| vouchers | issued, redeemed, expired | `_hr/voucher.py` | kedaluwarsa hanya malas saat redeem |
| reservations | status + `deposit_status` terpisah | `_reservation/status.py` | `deposit_status` tanpa guard |
| foc_entries | posted | `create_foc` | `posted` sebelum JE |

Usulan penulis tunggal per status: satu fungsi `transition(entity, from, to, actor)` per agregat dengan tabel transisi eksplisit (compare-and-set `find_one_and_update` dengan filter status asal), dipanggil oleh router, mesin persetujuan, impor, agen AI, dan DM. Mesin persetujuan hanya mengelola bidang `approval_status` terpisah dari `status` siklus-hidup (hari ini hanya `budget` yang begitu, `ENTITY_STATUS_FIELD`). Tambahkan status eksplisit `posted`/`failed_posting` setelah `approved` agar kegagalan efek dapat dicoba ulang.

### 4.2 Diagram aktual vs ideal

**PO**

```mermaid
stateDiagram-v2
  [*] --> draft
  draft --> awaiting_approval
  draft --> sent
  awaiting_approval --> approved
  awaiting_approval --> rejected
  approved --> sent
  sent --> partial
  partial --> received
  draft --> cancelled
  sent --> cancelled
  partial --> cancelled : AKTUAL (GR posted + AP open tertinggal)
  rejected --> cancelled : AKTUAL
  note right of cancelled : PR tetap converted
```

```mermaid
stateDiagram-v2
  [*] --> draft
  draft --> awaiting_approval
  awaiting_approval --> approved
  awaiting_approval --> rejected
  approved --> sent
  sent --> partially_received
  partially_received --> received
  received --> closed : setelah 3-way match + invoice
  partially_received --> closed : tutup sisa manual
  draft --> cancelled
  approved --> cancelled
  sent --> cancelled : hanya bila belum ada GR
  cancelled --> [*]
```

**GR**

```mermaid
stateDiagram-v2
  [*] --> posted
  [*] --> rejected : semua baris ditolak
  posted --> [*] : AKTUAL tanpa void
```

```mermaid
stateDiagram-v2
  [*] --> posted
  posted --> matched : 3-way match
  posted --> reversed : retur/void bersyarat (pembalik movement+JE+AP)
  matched --> [*]
```

**AP / payment**

```mermaid
stateDiagram-v2
  [*] --> open
  open --> partial
  partial --> paid
  open --> paid
  paid --> partial : revert (abaikan debit note)
  note right of open : Payment: approved -> paying -> paid, cancel menerima paying (cacat)
```

```mermaid
stateDiagram-v2
  [*] --> open
  open --> partially_paid
  partially_paid --> paid
  paid --> partially_paid : payment returned/failed
  open --> disputed
  disputed --> open
  open --> void : hanya via debit note penuh
```

**JE**

```mermaid
stateDiagram-v2
  [*] --> posted
  posted --> reversed : reverse_journal (flag boolean)
  posted --> void : jalur kompensasi (set deleted_at), tidak lewat reversal
```

```mermaid
stateDiagram-v2
  [*] --> posted
  posted --> reversed : hanya via jurnal pembalik (immutable)
  reversed --> [*]
```

**AR invoice**

```mermaid
stateDiagram-v2
  [*] --> open
  open --> sent
  sent --> partial
  partial --> paid
  sent --> credited : CN penuh (tersimpan)
  credited --> sent : void CN
  sent --> overdue : tersimpan oleh _ar_status
```

```mermaid
stateDiagram-v2
  [*] --> draft
  draft --> issued
  issued --> partially_paid
  partially_paid --> paid
  issued --> credited : CN penuh
  issued --> cancelled : sebelum ada pembayaran
  note right of issued : overdue = turunan dari due_date, tidak disimpan
```

**daily_sales**

```mermaid
stateDiagram-v2
  [*] --> draft
  draft --> submitted
  submitted --> validating : claim (basi 300 dtk dilepas)
  validating --> validated
  submitted --> rejected
  validated --> [*] : AKTUAL tanpa void
```

```mermaid
stateDiagram-v2
  [*] --> draft
  draft --> submitted
  submitted --> validated
  submitted --> rejected
  validated --> reversed : void bersyarat (pembalik JE + unlock tx)
  rejected --> draft
```

**Payroll**

```mermaid
stateDiagram-v2
  [*] --> draft
  draft --> approved
  approved --> posting
  posting --> posted
  posting --> approved : gagal (JE bisa sudah ada)
  draft --> cancelled
  approved --> cancelled
  posted --> [*] : AKTUAL tanpa pembalikan
```

```mermaid
stateDiagram-v2
  [*] --> draft
  draft --> approved
  approved --> posted
  approved --> failed_posting
  failed_posting --> posted : retry idempoten
  posted --> reversed : koreksi periode berjalan
```

**Approval request**

```mermaid
stateDiagram-v2
  [*] --> draft
  draft --> awaiting_approval : submit (PR: tidak ada jalur submit)
  awaiting_approval --> approved
  awaiting_approval --> rejected
  approved --> approved : efek gagal = macet (adjustment, kasbon)
```

```mermaid
stateDiagram-v2
  [*] --> draft
  draft --> awaiting_approval
  awaiting_approval --> approved
  awaiting_approval --> rejected
  approved --> executed
  approved --> execution_failed
  execution_failed --> executed : retry
  rejected --> draft : revisi
```

**Voucher**

```mermaid
stateDiagram-v2
  [*] --> issued
  issued --> redeemed
  issued --> expired : hanya saat redeem dicoba
```

```mermaid
stateDiagram-v2
  [*] --> issued
  issued --> redeemed
  issued --> expired : job terjadwal + pelepasan breakage
  issued --> void
```

## 5. Daftar cacat R2-xx

### R2-01 · Tinggi · `cancel_payment` menerima `paying` tanpa CAS; `mark_paid` menimpa ke `paid`
- **Bukti**: `services/payment_service.py:304-322` (cancel menolak hanya paid/cancelled), `:325-` (claim `approved→paying`, update akhir `paid` tanpa filter status). `X9` di `exp_r2.py`.
- **Verifikasi**: DE (mongomock, jurnal diperlambat 0,3 dtk).
- **Akibat**: pengguna melihat 200 pada pembatalan, namun hasil akhir `paid`, `cancelled_by` terisi, 1 JE bank terposting. Uang keluar sementara catatan menyatakan batal.
- **Akar masalah**: status transien tanpa tabel transisi; penulis ganda tanpa filter status asal.
- **Standar**: aturan ideal single-writer + CAS (DDD aggregate invariant).
- **Kontrol ideal**: `find_one_and_update({id, status: {$in:[draft,approved]}}, ...)`; `paying` hanya boleh keluar lewat `mark_paid`/pelepas basi.
- **Perbaikan konkret**: ganti cancel dengan CAS; `mark_paid` update akhir dengan filter `status:"paying"`.
- **Tes**: dua tugas paralel cancel vs mark_paid; tepat satu berhasil.
- **Terkait**: E-xx pola claim (putaran 1), R2-08.

### R2-02 · Tinggi · Impor Cerdas: komit paralel tumpang-tindih menggandakan transaksi dan omzet +50%
- **Bukti**: `services/smart_import/service.py:233` (`_resolve` baca-lalu-sisip, tanpa indeks unik fingerprint), `:603` (`_apply_day` hitung dari semua tx). `S2` di `exp_r2b.py`.
- **Verifikasi**: DE. Dua batch tumpang-tindih dikomit paralel: 5 tx aktif, grand_total 900000 vs benar 600000. Komit berurutan benar.
- **Akibat**: omzet harian dan jurnal penjualan menggelembung bila divalidasi; sulit terdeteksi.
- **Akar masalah**: dedupe di aplikasi tanpa kendala DB; daily_sales diturunkan ulang dari himpunan yang bisa berisi duplikat.
- **Standar**: PSAK 115 (pengakuan pendapatan sesuai transaksi nyata).
- **Kontrol ideal**: indeks unik parsial `(outlet_id, fingerprint)` aktif; komit satu batch per outlet-hari (kunci klaim).
- **Perbaikan konkret**: tambah indeks unik, tangkap `DuplicateKeyError` sebagai "sudah diimpor".
- **Tes**: S2 menjadi hijau (600000).
- **Terkait**: E-57 (DM import), R2-05.

### R2-03 · Tinggi · Persetujuan selesai tetapi efek gagal, dokumen terjebak `approved` selamanya
- **Bukti**: `services/inventory_service.py:464-478, 500-540`; `services/_hr/advances.py:175-235`. `X5b`.
- **Verifikasi**: DE untuk adjustment, TK untuk kasbon.
- **Akibat**: adjustment `approved` tanpa JE dan tanpa movement; approve ulang ditolak ("Status saat ini: approved"); stok dan GL tidak sinkron dengan dokumen yang tampak selesai.
- **Akar masalah**: `approved` dipakai untuk "disetujui" dan "terposting"; efek di luar mesin, tanpa status gagal/retry.
- **Kontrol ideal**: status `posted` terpisah + `failed_posting` yang dapat di-retry idempoten.
- **Perbaikan konkret**: tambah endpoint/penyapu retry; pindahkan penulisan `approved` ke setelah efek berhasil, atau tulis `posted`.
- **Tes**: kegagalan stok lalu retry setelah stok cukup menghasilkan JE + movement.
- **Terkait**: R2-07, R2-13.

### R2-04 · Tinggi · Tanpa integritas referensial: master DELETE dan penulisan tanpa cek FK
- **Bukti**: `routers/master.py` (soft-delete generik, guard hanya COA); `procurement_service.py:58-115,169-248`; `payment_service.py:118-203`. `X1`, `C1-C9`.
- **Verifikasi**: DE. Hapus vendor dengan AP terbuka 13.175.504, akun bank yang dirujuk 3 PM, item bersaldo 275, employee berkasbon, employee bergaji (salary master yatim), outlet yang dirujuk 8 user dan 35 movement, metode bayar QRIS: semua 200. PO hantu diterima; payment ke vendor + bank terhapus = 200 (GR ke vendor terhapus ditolak 400, tidak konsisten).
- **Akibat**: hutang tak terbayar kehilangan pemilik; laporan lintas-domain bocor; vendor_item hantu.
- **Akar masalah**: tidak ada registri relasi; cek keberadaan tidak seragam.
- **Standar**: referential actions (SQL standar RESTRICT/NO ACTION) dan invarian agregat DDD.
- **Kontrol ideal**: registri relasi di `core/collections.py` (child, field, aksi) dipakai satu helper `assert_exists`/`assert_no_children`.
- **Perbaikan konkret**: guard RESTRICT per entitas master; cek keberadaan di PR/PO/Payment/GR.
- **Tes**: hapus vendor dengan AP terbuka → 409.
- **Terkait**: E-05, E-12 (putaran 1, sebagaimana tercatat).

### R2-05 · Tinggi · Rollback impor menghapus detail sebelum cek kunci; kegagalan parsial tersimpan
- **Bukti**: `service.py:663` (soft-delete tx+lines sebelum cek kunci), `:508-580` (`_commit_sales` sisip lalu `_apply_day` dalam try/except). `S1`, `S3`.
- **Verifikasi**: DE. S1: daily_sales `validated` 330000 dengan JE, tx aktif 0. S3: hari ditutup antara preview dan komit: 200, hari "gagal", 2 tx tersimpan tanpa daily_sales, batch `committed`; impor ulang berverdict `kosong`.
- **Akibat**: angka resmi tanpa rincian pendukung; data yatim yang menyembunyikan dirinya dari impor ulang.
- **Kontrol ideal**: cek kunci dahulu lalu hapus; komit per-hari atomik (sisip hanya jika `_apply_day` lolos, atau kompensasi); status batch `partial`.
- **Tes**: S1/S3 dengan perbaikan.

### R2-06 · Sedang · PR dan PO: PR `converted` tidak pernah dilepas; PR `draft` jalan buntu
- **Bukti**: `procurement_service.py:235-238, 319-335`; `routers/procurement.py` (tanpa submit); `procurement_workboard_service.ALLOWED_TRANSITIONS`. `X2`, `X3`. DE.
- **Akibat**: PR dan anggaran outlet (`actuals.py:29` menghitung `converted`) terkunci; PR draft tidak bisa diajukan (approve 400, submit 404, PUT 405).
- **Perbaikan**: endpoint submit PR; cancel PO melepas PR bila belum ada GR; CAS pada konversi PR.

### R2-07 · Sedang · Batal PO dari `partial` meninggalkan GR `posted` dan AP `open`
- **Bukti**: `cancel_po` `procurement_service.py:319-335`. `X4` DE (PO cancelled, GR posted, AP open 40000; GR baru ditolak).
- **Perbaikan**: tolak cancel bila ada GR; gunakan "tutup sisa" (status `closed`, yang tidak pernah ditulis hari ini).

### R2-08 · Sedang · Claim-state transien tanpa janitor
- **Bukti**: pola `posting/paying/sending/receiving/committing/approving` di `payment_runs.py`, `payment_service.py`, `inventory_service.py`, `cycle.py`, `service_charge.py`, `smart_import/service.py:472`; hanya `outlet_service.py` ~263-290 punya pelepasan. TK/ST.
- **Akibat**: crash di tengah membuat dokumen macet tanpa alat pemulihan (batch impor, payroll, run).
- **Perbaikan**: `claimed_at` + penyapu generik ber-TTL seperti `_VALIDATING_STALE_SEC`.
- **Terkait**: R2-01.

### R2-09 · Sedang · Tidak ada three-way match dan tidak ada entitas faktur vendor
- **Bukti**: `invoice_unit_cost` tersimpan tidak dipakai (`_post_gr_unlocked` :365-622); nominal AP dari harga PO. TK.
- **Standar**: praktik 3-way match; pajak masukan butuh faktur pajak vendor (perlu dikonfirmasi ke konsultan).
- **Akibat**: selisih harga faktur vs PO tidak terdeteksi; PPN masukan tidak terhubung dokumen sumber.

### R2-10 · Sedang · Tidak ada jalur pembalikan untuk dokumen terposting; AR invoice tanpa cancel/void
- **Bukti**: payroll `cycle.py`, `service_charge.py`, `incentive.py`, `payment_runs.py`, `outlet_service.py` (daily_sales), GR; `routers/ar.py` (DELETE 405, cancel/void 404 pada X6). DE/ST.
- **Akibat**: koreksi hanya via jurnal manual; faktur keliru tidak bisa dibatalkan, hanya di-credit note. Kesesuaian koreksi dokumen pajak: perlu dikonfirmasi ke konsultan.

### R2-11 · Sedang · Kuota cuti mengabaikan `awaiting_approval`
- **Bukti**: `leave_service.py:53-70`. `X7` DE: cuti 12 hari `awaiting_approval` dihitung 0,0 hari; `submitted` 12,0.
- **Akibat**: ajukan berulang saat persetujuan multi-langkah melampaui kuota.

### R2-12 · Sedang · Status turunan/persisten AR dan approval tak terjangkau
- **Bukti**: `credit_note_service._ar_status`, `_AR_OK`; `routers/approvals.py:176`, `_approval/queue.py`. TK/DE X6. `ar_invoice` dan `stock_transfer` tidak pernah `submitted`, jadi persetujuan keduanya jalur mati; inventaris melabeli `approval_status` padahal bidang nyata `status` (`runtime.py:118-125,200`).
- **Perbaikan**: `overdue` dihitung, tidak disimpan; hapus/aktifkan jalur mati.

### R2-13 · Sedang · Pintu samping: Data Management merge dan hapus kategori
- **Bukti**: `routers/data_management.py:328, 509`; `backup_service.py`; `core/collections.py`. ST.
- **Akibat**: impor `merge` menulis status apa pun termasuk menghidupkan dokumen batal; hapus per kategori meninggalkan yatim; backup tidak konsisten lintas koleksi (DG untuk dampak pemulihan).
- **Perbaikan**: DM hanya boleh status awal/arsip; backup dengan oplog/replica set.
- **Terkait**: E-05, E-57.

### R2-14 · Sedang · FOC `posted` sebelum JE; `lb_fund_ledger` race dan tanpa link JE
- **Bukti**: `_hr/foc.py` (`create_foc` sisip `posted` lalu JE tanpa kompensasi), `_hr/lb_fund.py` `_lb_ledger_add` (agregat global lalu sisip, tidak atomik, tanpa overdraw check, tanpa unique `(source_type, source_id)`, tanpa `journal_entry_id`). TK.
- **Akibat**: FOC tercatat tanpa jurnal; saldo LB salah di bawah paralelisme dan bukan per outlet.

### R2-15 · Sedang · Transfer stok tanpa cancel/selisih/in-transit
- **Bukti**: `inventory_service.py` (draft→sending→sent→receiving→received; movement dalam loop setelah JE). TK.
- **Akibat**: barang di jalan tidak tercermin; transfer macet di `sending/receiving`.

### R2-16 · Sedang · Payroll: duplikat lintas outlet dan efek samping setelah JE
- **Bukti**: `_hr_payroll/cycle.py` (guard hanya outlet sama/ALL; `_settle_advances` setelah JE, gagal → kembali `approved` padahal JE ada). TK. Pajak PPh 21 TER: perlu dikonfirmasi ke konsultan.

### R2-17 · Rendah · `update_payment_run` menghitung ulang `total_amount` tapi bukan `net_amount`. TK (`payment_runs.py`).
### R2-18 · Rendah · Voucher kedaluwarsa hanya malas saat redeem; tanpa job dan tanpa pelepasan breakage. TK (`_hr/voucher.py`; sistem paralel `redemptions`, E-14/E-75).
### R2-19 · Rendah · Reservasi: `update_deposit` tanpa guard; batas pembatalan memakai `datetime.now()` lokal. TK (`_reservation/status.py:149`, E-26).
### R2-20 · Rendah · `number_series`: format tanpa token `{0000}` menghasilkan nomor kembar (`ZZ-26`×3); token `{00000}` tidak diganti. DE X8. Counter kedua faktur AR di `system_settings` (UTC) berpotensi tidak sinkron dengan zona waktu bisnis.
### R2-21 · Rendah · Desain inventori berkala: tidak ada movement konsumsi penjualan; saldo ≠ Σ movement + penjualan. Void CN men-soft-delete movement stock-out. TK. Kesesuaian PSAK 202: perlu dikonfirmasi ke konsultan.

## 6. Invarian lintas-entitas

| # | Invarian | Ditegakkan sekarang | Seharusnya |
|---|---|---|---|
| I1 | Maks. 1 JE aktif per dokumen sumber | Ya: indeks unik `je_source_unique_partial` (DE D1: reversal paralel 200 + 409, 1 JE) | Dipertahankan |
| I2 | Dokumen batal/void tidak menerima bayar/penerimaan | Sebagian: PO batal masih menyisakan AP; payment ke vendor terhapus lolos (R2-04/07) | Layanan agregat + cek status |
| I3 | JE terposting immutable | Hanya konvensi kode, tanpa guard DB; dua jalur soft-void | Aturan DB/layanan tunggal + pembalik |
| I4 | Σ alokasi ≤ total | AP via balance guard OK; `credited_amount` CN refund tanpa guard | Guard + rekonsiliasi periodik |
| I5 | Satu payroll per karyawan per periode | Tidak lintas outlet (E-25, R2-16) | Indeks unik `(employee_id, period)` |
| I6 | Saldo stok = Σ movement | Tidak ada penulis konsumsi; soft-delete movement | Rekonsiliasi periodik |
| I7 | Satu penulis per status | Dilanggar (~24 pasangan multi-penulis) | `transition()` per agregat |
| I8 | daily_sales = Σ transaksi | Tidak ditegakkan (R2-02) | Indeks unik + rekonsiliasi |
| I9 | FK ada saat tulis dan RESTRICT saat hapus | Tidak ada (R2-04) | Registri relasi + helper |
| I10 | Approved ⇒ efek terposting | Tidak ada (R2-03) | Status `posted`/`failed_posting` + retry |
| I11 | Claim-state dapat dipulihkan | Tidak, kecuali daily_sales (R2-08) | Penyapu generik |
| I12 | Nomor dokumen unik | Atomik OK; format tanpa token kembar (R2-20) | Validasi format |

## 7. Yang diperiksa dan TIDAK bermasalah

- `next_doc_no`: 60 panggilan paralel menghasilkan 60 nomor unik (DE X8).
- Pembalikan JE ganda: dilindungi indeks unik; 1 JE pembalik, pemanggil kedua 409 (DE D1). Catatan: respons kedua adalah galat benturan, sebaiknya dipetakan jadi pesan bersih.
- PATCH counter `number_series`: hanya SUPER_ADMIN, counter tidak bisa diturunkan, kode/format/prefix/reset/padding dibekukan setelah dipakai (`routers/master.py:236-247`, X10).
- JE tidak punya rute edit; mutasi JE terbatas pada flag rekon bank, `auto_reverse`, dua void, `reference_key`, migrasi.
- GR ke vendor terhapus ditolak (C8); komit impor berurutan benar (S2 berurutan).
- `apply_gr_payment` idempoten per payment_id dengan `$inc` atomik pada AP.

## 8. Cakupan area celah putaran 1

- `sales_lines`, `sales_transactions`, penulis `smart_import/service.py`: R2-02, R2-05 (DE S1-S3).
- `lb_fund_ledger`: R2-14 (TK).
- `number_series`: R2-20 dan negatif di §7.

## 9. Sumber primer (BELUM diverifikasi ulang pada 2026-12-12)

- PSAK 115 Pendapatan dari Kontrak dengan Pelanggan, IAI: https://web.iaiglobal.or.id/
- PSAK 202 Persediaan (adopsi IAS 2), IAI: https://web.iaiglobal.or.id/ ; IAS 2: https://www.ifrs.org/issued-standards/list-of-standards/ias-2-inventories/
- UU KUP (UU 6/1983 jo. UU 7/2021 HPP), retensi dokumen 10 tahun Pasal 28 ayat (11): https://jdih.kemenkeu.go.id/ ; DJP: https://pajak.go.id/
- e-Faktur/Coretax, pembetulan/pembatalan faktur: https://pajak.go.id/ (perlu dikonfirmasi ke konsultan)
- PPh 21 TER: PP 58/2023 dan PMK 168/2023: https://jdih.kemenkeu.go.id/
- Aggregate, invariants (DDD): Evans, "Domain-Driven Design" (2003); Vernon, "Effective Aggregate Design": https://www.dddcommunity.org/library/vernon_2011/
- Referential actions SQL: https://www.postgresql.org/docs/current/ddl-constraints.html#DDL-CONSTRAINTS-FK
- MongoDB transaksi/unique partial index: https://www.mongodb.com/docs/manual/core/transactions/ ; https://www.mongodb.com/docs/manual/core/index-partial/
- Three-way match: tidak ada standar tunggal; praktik umum P2P (rujukan vendor ERP), belum dikunci ke satu sumber primer.

## 10. Keterbatasan

Eksperimen memakai mongomock, bukan MongoDB nyata (perilaku indeks unik parsial dan race mengikuti harness `yield_ops`). Riset web tidak diulang. Rujukan E-xx mengikuti nomor laporan putaran 1; sebagian pemetaan ditulis dari ingatan ringkasan dan perlu dicek silang.
