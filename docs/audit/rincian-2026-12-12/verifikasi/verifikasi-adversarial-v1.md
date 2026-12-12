# Verifikasi adversarial V1 — uang & operasi

Tanggal: 12 Desember 2026 · Kode: HEAD `e89753d` (repo bersih, tidak diubah) · Verifikator: V1 · DB uji: `audit_verifikasi_1`
(harness in-process mongomock, dibuang di akhir). Skrip dan keluaran mentah: `KERJA/verifikasi/v1/`.

## 1. Ringkasan

- Cakupan: **52 ID** Kritis/Tinggi. Rinciannya 20 butir register gabungan yang berasal dari A1/A2/B, 5 butir R2 Tinggi,
  dan 27 butir R4 (5 Kritis + 22 Tinggi). Duplikat hanya diperiksa sekali dan dirujuk silang di tabel. Setelah
  duplikat digabung, ada sekitar 40 masalah unik.
- Vonis:

  | Vonis | Jumlah |
  |---|---|
  | DIKONFIRMASI | 27 |
  | DIPERSEMPIT | 25 |
  | DIBANTAH | 0 |
  | TIDAK BISA DIVERIFIKASI | 0 |

  Tidak ada temuan utama yang terbantah. Beberapa klaim pendukung memang terbantah sebagian (§4): `it.last_price` di A2-03,
  narasi "10 kasir" di B-02/K10, dan asumsi "backup 02:30 WIB" di R4-33.
- Dampak konfigurasi produksi: semua eksperimen inti diulang dengan COA dan peran produksi
  (`seed_production.init_production` lalu boot ulang, skrip `v1_prod.py`).
  - Empat temuan uang **tetap terjadi**, malah lebih pasti: E-02 (penyusutan tanpa JE), E-06 (write-off tanpa JE),
    E-08 (PPh potong tanpa akun) dan R4-26 (PPN 12 % × DPP penuh).
  - Penyebabnya: COA produksi (64 akun, menjadi 72 setelah boot) **tidak memuat** 6500, 1511/1513/1519, 1601, 6101,
    2112/2113/2114, 1001, 3200, 3300, 7001 dan 8001. `gl_mapping` juga tidak punya `bad_debt_expense` maupun
    `withholding_pph23/42`.
- Usulan perubahan severity (rinci di §3):
  - **Naik:** E-06 Tinggi → **Kritis** (disamakan dengan R4-16).
  - **Kritis → Tinggi:** R4-08, R4-18, R4-26.
  - **Tinggi → Sedang:** E-09, E-12, E-14, E-18; R2-01, R2-03, R2-04, R2-05; R4-01, R4-02, R4-05, R4-06, R4-07, R4-09,
    R4-13, R4-15, R4-21, R4-23, R4-24, R4-25, R4-31, R4-32, R4-33, R4-34.
  - Selain itu tetap.
- Alasan penurunan, ada empat pola:
  - (a) jalur UI sudah dijaga (tombol dinonaktifkan selama proses, daftar ID unik, daftar tarif pecahan), sehingga sisa
    jalurnya hanya API/agen oleh pengguna berizin;
  - (b) butuh dua pengguna berbeda melakukan aksi berbeda pada dokumen yang sama dalam jendela milidetik, tanpa jalur
    klik ganda;
  - (c) keadaan akhir tetap konsisten dengan GL, atau dampaknya hanya catatan internal yang bisa dikoreksi;
  - (d) hanya bisa dilakukan SUPER_ADMIN dalam operasi darurat yang sudah diberi frasa konfirmasi/peringatan.
- Rubrik §9 tidak memuat dimensi kemungkinan, jadi pemilik/penggabung bisa mempertahankan Tinggi untuk butir (b) bila
  memilih tafsiran ketat "bersyarat urutan = Tinggi". Butir yang paling borderline: R4-01, R4-02, R4-07.

## 2. Catatan metodologi (berlaku untuk semua butir race)

- **Harness memaksa interleaving.**
  - `yield_ops=True` menyisipkan `asyncio.sleep(0)` di setiap operasi DB. Ini meniru motor asli: setiap `await` ke
    MongoDB menyerahkan event loop. Uji paralel memakai `asyncio.gather`.
  - Dengan `yield_ops=False` (`nh9`), semua race yang diuji ulang **hilang**:
    - K05 reimburse: 200 + 409;
    - K07 CN: 1 OK;
    - K08 urgent: 1 OK;
    - K09 kas kecil: saldo benar 189.149;
    - K10 voucher: 1 OK;
    - K12 SC: 1 dokumen.
  - Kesimpulannya, mekanismenya nyata pada motor, tetapi frekuensinya di produksi bergantung pada **tumpang-tindih
    request di server**. Jeda klik ganda (~100–250 ms) belum tentu lebih pendek daripada durasi request (beberapa ms
    hingga puluhan ms pada 1 worker uvicorn). Klik ganda paling realistis bila tombol tidak dikunci **dan** server
    lambat/sibuk.
- **Tidak ada retry otomatis atas POST yang sudah diproses.** Bukti di `frontend/src/lib/api.js`:
  - `:13`: timeout 30 dtk;
  - `:80-91`: retry hanya untuk 429, yang ditolak sebelum handler;
  - `:113-114`: retry setelah refresh 401, yang juga ditolak sebelum handler.
  - Duplikasi berurutan hanya terjadi lewat kirim ulang manual setelah timeout atau putus jaringan (R4-18).
  - Agen AI menjalankan endpoint in-process tanpa retry (`services/ai/agent/executor.py:60-75`), dan aksinya dilindungi
    klaim CAS (nh2 W02: 2 × 200 + 409, 1 voucher).
- **Konfigurasi produksi** (`v1_prod.py`, `seed="none"` → `init_production` → boot ulang):
  - COA = `COA_TREE` dari `seed/seed_demo.py` lewat `seed/seed_production.py:48-111`;
  - `gl_mapping.ensure_default_accounts` saat boot hanya menambah 10 kunci (bpjs, pb1, marketplace, bank_charges,
    interest, sales_returns, ar_receivable/revenue);
  - `services/gl_mapping_admin.py` CATALOG tidak punya kunci `bad_debt_expense`, jadi pemetaan itu tidak bisa diisi
    dari UI.
- **Batasan.**
  - mongomock bukan MongoDB 7: tanpa jaringan, durasi tidak mewakili RTO/latensi.
  - Index unik dan parsial terbukti bekerja di harness: K14 stock_lock GR, K23 `loyalty_ref_unique`, doc_no unik di B06.
  - Uji tulis selama backup/restore memakai `services/backup_service.py`, sedangkan produksi memakai `mongodump`
    (lihat R4-33).

## 3. Tabel vonis

Kolom "Bukti saya": `berkas:baris` @ `e89753d` atau skrip/keluaran di `KERJA/verifikasi/v1/`. Rujukan `nh*` berarti salinan
skrip R4 yang dijalankan ulang (`nh/out/*.json|.stdout`). `a1/`, `a2/`, `b/`, `r2/` adalah salinan skrip putaran 1/R2.

### 3.1 Register gabungan (asal A1/A2/B)

| ID asal | Judul singkat | Vonis | Bukti saya | Syarat / catatan | Severity asal → usulan |
|---|---|---|---|---|---|
| **E-02** (A1-04; = R4-17) | Aset tetap tak tersambung ke GL | DIKONFIRMASI | `v1_prod.out` P2: aset dibuat seperti UI → `coa_*` null; penyusutan 200, entri `je_id` null, 0 JE, akumulasi 1.000.000. `fixed_asset_service.py:45-53` (default 1601/6101, kategori 1510-1520 tak ada di COA produksi), `:231-291` (galat JE ditelan, entri tetap ditulis). Rerun `a1/exp5.out`: 2 entri paralel 0 JE, periode closed/"abc" 200, hapus setelah penyusutan 200. UI `FixedAssetList/Detail` tidak mengirim field COA. | Bila modul aset dipakai dan admin tidak membuat COA 1511–1519/1601/6101 manual. Checklist tutup buku (`ai_finance/close.py:86-89`) mencari `source_type` `depreciation/asset_depreciation`, padahal penulis memakai `fixed_asset_dep` (`fixed_asset_service.py:257`), jadi peringatannya permanen (warning, bukan blocker) | Kritis → **Kritis** |
| **E-05** (A1-10, A3-06) | Data Management hapus/ganti tanpa jejak audit | DIKONFIRMASI (statik, ringan; V2 utama) | `routers/data_management.py:509-517` (hapus, `require_role(["SUPER_ADMIN"])` + frasa), `:328-334` impor, keduanya tanpa `audit.log` (hanya backup `:431` & restore `:471` yang mencatat) | SUPER_ADMIN + frasa | Tinggi → **Tinggi** |
| **E-06** (A1-05, B-01, A1-18 sebagian; = R4-16) | Write-off piutang tanpa jurnal | DIKONFIRMASI (diperkuat) | `v1_prod.out` P1: invoice `sent`, write-off 200, `je_id` null, log "COA 1201 or 6500 not found — JE skipped", 0 JE, GL 1201 = 1.000.000 vs subledger 0. `_ar/write_off.py:22-113` (draft lolos, `except` menelan, `update_one({"id"})` tanpa syarat). Rerun `a1/exp1` E4, `exp2` E4b (draft → written_off), `b/s3b` E2b (periode tertutup → 200, `je_id` null). UI `ARInvoiceList/index.jsx:163` tidak memperingatkan `je_id` null | Terjadi pada **setiap** write-off di konfigurasi produksi bawaan. Kunci `bad_debt_expense` tidak ada di katalog UI; satu-satunya jalan keluar membuat COA 6500 manual. Tidak ada pemeriksa subledger-vs-GL (nh8: 0 deteksi) | Tinggi → **Kritis** (pasti terjadi, tak terdeteksi, piutang hilang dari subledger tanpa beban) |
| **E-07** (A1-03) | Tarif PPh ≤ 1 % dibaca pecahan di template payment run | DIKONFIRMASI (bersyarat) | Rerun `a1/exp3` E9: 0,5 → 5 jt, 1 → 10 jt; `exp4` E10. `_finance/payment_run_templates.py:59-63`; UI `PaymentRunTemplateDetail.jsx:265-266,376-377` dalam persen, step 0,5 | Hanya template dengan tarif ≤ 1 % (mis. PPh final UMKM 0,5 %). PAY hasil template berstatus `submitted`, jadi approver bisa melihat potongan 50/100 % sebelum dibayar | Tinggi → **Tinggi** |
| **E-08** (A1-07) | PPh potong tanpa `wh_coa_id` → bank dikredit bruto | DIKONFIRMASI (diperkuat) | `v1_prod.out` P3: alur UI `PaymentForm.jsx:101-104` mencari kode 2113, yang tidak ada di COA produksi, sehingga `wh_coa_id` kosong. Mark-paid 200 → JE Dr 5101 10 jt / Cr 1110 **10 jt**, `withholding_tx` 0, `wh_amount` 200.000. `payment_service.py:397-450`. Rerun `a1/exp4` E10. `tax_service.resolve_wh_coa_id` (`:333-349`) tak punya pemanggil | Terjadi pada **setiap** pembayaran ber-PPh dari UI di COA produksi (2112–2114 hanya dibuat `seed_sprint1_tax.py` demo). Bank recon menangkap selisih bersih; e-Bupot dari ERP kosong | Tinggi → **Tinggi** (naik ke Kritis bila SPT/e-Bupot PPh 23 disusun dari ERP) |
| **E-09** (A1-02) | `pay_ids` ganda di payment run menggandakan JE | DIPERSEMPIT | Rerun `a1/exp1` E1 (reproduksi). UI `PaymentRunList.jsx:186-243` mengirim `selectedIds` unik; `_finance/payment_runs.py:130-160` | Hanya lewat API/agen/skrip oleh pengguna berizin `finance.payment.*`; UI tidak bisa | Tinggi → **Sedang** |
| **E-10** (A1-06; = R4-03) | CN di-approve ganda → outstanding dikurangi berkali-kali | DIKONFIRMASI | Rerun `nh1` K07: N=5 → 3 × 200 (2 × 403), outstanding 700.000 untuk CN 100.000, 1 JE. `a1/exp3` E7. `credit_note_service.py:276-300,370-394,405-414`. UI `CreditNotes.jsx:282-303`: konfirmasi lalu POST; aksi baris tidak dikunci selama request | Butuh approve kedua saat request pertama masih berjalan (dua approver, atau ulang klik + konfirmasi saat server lambat). `yield_ops=False`: 1 OK (`nh9`) | Tinggi → **Tinggi** |
| **E-11** (A2-01; = R4-04) | Urgent purchase disetujui ganda → kas kecil terpotong ganda | DIKONFIRMASI | Rerun `a2/exp_a2` E1 (2 baris, 1 JE, saldo −100 rb untuk 50 rb), `nh1` K08 (5 baris, 250 rb). UI `UrgentPurchaseList.jsx:75-82,137-138`: tombol approve **tanpa** `disabled`/busy | Klik ganda realistis (tombol tidak dikunci) | Tinggi → **Tinggi** |
| **E-12** (A2-02, +A3-12) | Mesin approval tanpa CAS; adjustment disetujui ganda → mutasi stok ganda | DIPERSEMPIT | Rerun `a2/exp_a2` E2 (mutasi 2 untuk 1 baris, JE 1); `nh1` K02/K03, `nh1b` K20. UI dikunci: `AdjustmentList.jsx:161` memakai `AsyncButton` (`AsyncButton.jsx:24,39` menolak klik re-entrant), `MyApprovals.jsx:350,362` `disabled={busy}`; aksi WA/agen memakai klaim CAS (nh2 W02) | Butuh dua sesi/approver bersamaan. Dampak uangnya: kartu stok ganda, sedangkan GL hanya 1 JE, terdeteksi saat opname dan bisa dikoreksi. Aspek jejak audit = R4-10 (Sedang) | Tinggi → **Sedang** |
| **E-14** (B-02; = R4-06) | Voucher diredeem ganda bersamaan | DIPERSEMPIT | Rerun `b/s3c`: 2 × 200, 1 JE, audit 2; `nh1` K10 (10 × 200). Route `routers/hr.py:254-257` `require_perm("hr.voucher.redeem")`, dimiliki hanya HR_OFFICER/HR_MANAGER (`seed/seed_demo.py:207,216`) + SUPER_ADMIN. K10 memakai sesi admin, bukan kasir. UI `VoucherList.jsx:270-300` `disabled={busy}` | Endpoint back-office HR, bukan gerbang kasir/POS (sistem voucher penjualan lain sudah CAS: `outlet_service.py:362-372`). Status akhir `redeemed`, JE sekali | Tinggi → **Sedang** |
| **E-15** (B-03, A2-11, A1-33) | Invoice vendor sama diterima dua kali | DIKONFIRMASI | Rerun `b/s3b` E1f: beda PO bersamaan → 2 GR, 2 AP, 2 JE; berurutan → 400; varian huruf/spasi lolos. `procurement_service.py:365-400` | Varian bersamaan butuh dua PO dari vendor yang sama dengan nomor invoice sama. Varian huruf/spasi berurutan realistis. Kontrol detektif: AI Auditor `duplicate_invoice` (`ai_audit/auditor.py:64-88`) berjalan otomatis tiap 3 jam (`_scheduler/jobs.py:27-30`; nh8 D19 tertangkap) | Tinggi → **Tinggi** |
| **E-16** (A2-05) | Tulis persediaan tanpa lingkup outlet | DIKONFIRMASI (bersyarat) | Rerun `a2/exp_a2` E6: INVENTORY_STAFF tersekop CFS → transfer RST→CFS 200, kirim 200, adjustment RST 200; opname 403. `routers/inventory.py:74-130,158-180` tanpa `enforce_outlet_scope`; peran INVENTORY_* punya izin (`seed_demo.py:144-160`); OUTLET_MANAGER tidak | Hanya pengguna INVENTORY_* yang `outlet_ids`-nya dibatasi | Tinggi → **Tinggi** |
| **E-18** (A1-01; = R4-23) | Kunci periode dilewati lewat bulan tanpa dokumen periode | DIPERSEMPIT | `v1_prod.out` P5: setelah `GET /finance/periods?year=2026` (dipanggil `PeriodList.jsx:23-35`, juga di PeriodClosingHub) → 12 bulan ada; tutup 09 langsung → 400 "2026-01 masih open"; tutup 01..09 berurutan → JE 2026-07 400. Sisa: JE 2025-12 → **200** (tahun yang tak pernah dibuka di layar). `_period/crud.py:13-43`, `transitions.py:59-75` | Celah dalam tahun berjalan hanya terbuka bila periode ditutup lewat API/agen tanpa membuka layar Periode. Celah tahun sebelum go-live tetap ada (JE manual finance) | Tinggi → **Sedang** |
| **E-19** (A1-08, A1-22) | e-Faktur/e-Bupot tidak andal | DIPERSEMPIT | `efaktur_service.py:60-80` (dataset hanya `daily_sales` `tax_type` ppn); `outlet_service.py:118-121` (default `sales_tax_type` = pb1/PBJT); AR ber-PPN tidak ikut | Penjualan resto dikenai PBJT daerah, bukan PPN. Dampak hanya bila entitas PKP **dan** ada outlet `sales_tax_type='ppn'` atau AR B2B ber-PPN. Perlu konsultan (Coretax) | Tinggi → **Tinggi** (bersyarat PKP) |
| **E-20** (A1-09) | Saldo awal AP impor tak bisa dilunasi | DIKONFIRMASI | `smart_import/records.py:505-519` (`gr_id: None`); `_finance/ap_settlement.py:9-45` (pelunasan hanya per `gr_id`); `payment_service.py:382-395` hanya memanggil `apply_gr_payment` | Bila saldo awal AP diimpor. Jalan pintas debit note (`credit_note_service.py:298-308`) butuh koreksi manual. Aging AP tetap "terbuka", sehingga ada risiko bayar ulang | Tinggi → **Tinggi** |
| **E-21** (A2-03, B-04) | Valuasi = qty × biaya mutasi terakhir | DIKONFIRMASI (klaim pendukung dikoreksi) | Rerun `a2/exp_a2` E3 (2.196.684 → 36,01), `exp_a2b` E8 (237.472 → 0). **Koreksi:** `it.last_price` **ada**. `/ai/items/suggest` mengembalikan harga GR/vendor terakhir (`services/ai_service.py:100-133`) dan dipakai `AdjustmentList.jsx:364-368`. Rp 0 hanya untuk item tanpa riwayat harga. Biaya terakhir ikut ke GL lewat selisih opname (`inventory_service.py:565-600`) | — | Tinggi → **Tinggi** |
| **E-22** (A2-04) | Adjustment: biaya dari klien + netting → Tier 1, JE 0 | DIKONFIRMASI | Rerun `a2/exp_a2b` E9: Tier 1, Σdr JE 0 | — | Tinggi → **Tinggi** |
| **E-23** (A2-07, A2-08; = R4-28) | Satuan tak kanonis | DIKONFIRMASI (bersyarat) | Rerun `a2/exp_a2` E3/E7 (`/balance` tampil `pcs` untuk kg/liter); nh5 B05 & nh8 D15 (PO "g" untuk item kg → stok +2.000 kg). UI PO `POFormPkg/index.jsx:438,479-481`: satuan default `unit_default`, tetapi teks bebas | Bila baris PO diubah ke satuan lain atau mewarisi satuan PR | Tinggi → **Tinggi** |
| **E-24** (B-12 bagian; A3-07 = V2) | Cuti dari UI menyimpan `users.id` | DIKONFIRMASI (statik, ringan) | `LeaveRequests.jsx:74,414` (`employee_id: user.id`); `leave_service.py:104-116` (fallback ke `users`, outlet dari payload) | — | Tinggi → **Tinggi** (penilaian akhir V2) |
| **E-26** (A2-22) | Uang muka reservasi tanpa jurnal | DIKONFIRMASI | `_reservation/status.py:85-96` (batal → `refunded`, no-show → `forfeited` tanpa uang bergerak), `:149-186` (`update_deposit` tanpa validasi nominal/CAS); grep `deposit` di `services/_journal/` = 0 | Bila DP diterima lewat modul reservasi. Detektif parsial: `finance_deposit_summary` (`_reservation/reports.py:92`) | Tinggi → **Tinggi** |

### 3.2 R2 — relasi & siklus hidup

| ID asal | Judul singkat | Vonis | Bukti saya | Syarat / catatan | Severity asal → usulan |
|---|---|---|---|---|---|
| **R2-01** | `cancel_payment` ∥ `mark_paid` → `paid` | DIPERSEMPIT | Rerun `r2/exp_r2` X9 (reproduksi, JE diperlambat 0,3 dtk). `payment_service.py:304-322,325-395` | Butuh dua pengguna berbeda (pembatal & pembayar) pada payment yang sama dalam jendela posting. Keadaan akhir `paid` + 1 JE konsisten dengan uang keluar; yang salah hanya `cancelled_by` & 200 palsu ke pembatal | Tinggi → **Sedang** |
| **R2-02** | Impor Cerdas: komit paralel tumpang-tindih → omzet +50 % | DIPERSEMPIT | Rerun `r2/exp_r2b` S2: 5 tx, 900.000 vs 600.000; berurutan benar (S2b 600.000). Batch yang sama dijaga CAS (`nh1b` K26, `nh1` K18) | Butuh dua batch **berbeda** yang isinya tumpang-tindih, dikomit bersamaan. Jendela komit file besar bisa berdetik. `daily_sales` masih harus divalidasi finance; hitung kas akan memperlihatkan kekurangan | Tinggi → **Tinggi** |
| **R2-03** | Persetujuan selesai, efek gagal → terjebak `approved` | DIKONFIRMASI | Rerun `r2/exp_r2c` X5b: approve gagal stok → `approved`, tanpa JE/movement, approve ulang 400. `inventory_service.py:464-478,500-540`; kasbon `_hr/advances.py:175-235` (TK) | Galat tampil ke approver; stok & GL sama-sama tidak bergerak, jadi tetap konsisten satu sama lain; dokumen bisa dibatalkan & dibuat ulang | Tinggi → **Sedang** |
| **R2-04** | Tanpa integritas referensial (hapus master) | DIKONFIRMASI | Rerun `r2/exp_r2*` C1–C9 (hapus vendor/bank/item/karyawan/outlet bereferensi 200; GR ke vendor terhapus 400; payment ke vendor+bank terhapus 200); nh6 V03 | Soft delete; transaksi tetap bisa diproses; tidak ada uang hilang. Sama dengan R4-30 (Sedang) | Tinggi → **Sedang** |
| **R2-05** | Rollback impor menghapus detail sebelum cek kunci | DIKONFIRMASI | Rerun `r2/exp_r2b` S1 (`daily_sales` validated, 0 tx aktif), S3 (hari ditutup → tx tanpa `daily_sales`, impor ulang "kosong") | Angka resmi (`daily_sales` + JE) utuh; yang rusak rincian analitik | Tinggi → **Sedang** |

### 3.3 R4 — non-happy-path (5 Kritis + 22 Tinggi)

| ID asal | Judul singkat | Vonis | Bukti saya | Syarat / catatan | Severity asal → usulan |
|---|---|---|---|---|---|
| **R4-16** (= E-06) | Write-off tanpa JE | DIKONFIRMASI | lihat E-06 (`v1_prod` P1; `nh3` T07: JE gagal → tetap `written_off`) | — | Kritis → **Kritis** |
| **R4-17** (= E-02) | Penyusutan tanpa JE | DIKONFIRMASI | lihat E-02 (`v1_prod` P2) | — | Kritis → **Kritis** |
| **R4-18** | POST uang yang diulang menggandakan transaksi | DIPERSEMPIT | Rerun `nh2` W04: voucher post_now 2× → 2 voucher/2 JE; receipt parsial 2× → 2; kas kecil 2×; urgent 2×; GR dengan `invoice_no` → 400 (kontrol), tanpa `invoice_no` → 2. `lib/api.js:13,80-91,113-114`: tidak ada retry otomatis atas POST yang sudah diproses | Hanya kirim ulang **manual** setelah timeout/putus jaringan (realistis di ponsel outlet). Tidak ada auto-retry di klien maupun agen. Duplikat berurutan muncul sebagai dua dokumen terpisah, dan rekon kas/bank menangkapnya | Kritis → **Tinggi** |
| **R4-26** | PPN 12 % × harga (tanpa DPP 11/12) | DIPERSEMPIT | `v1_prod` P4: `tax_amount` 120.000 atas 1.000.000. `_ar/invoice.py:40-49` (tarif dari setting, tarif klien diabaikan); UI `ARInvoiceDialogs/index.jsx:29` `include_ppn: true` | Hanya entitas PKP yang menerbitkan AR B2B barang/jasa non-mewah. Tarif bisa diubah di setting (`TAX_PPN_RATE`). Faktur resmi dibuat di Coretax, bukan dari ERP (E-19). Konflik dengan E-41 (Sedang): usul keduanya **Tinggi** | Kritis → **Tinggi** |
| **R4-08** (≈ E-25) | Payroll ALL + per-outlet ganda; pindah outlet ikut dua siklus | DIPERSEMPIT | Rerun `nh1` K13: ALL ∥ CFS → 2 × 200, 5 karyawan ganda; `b_pindah_outlet`: payroll CFS → pindah → payroll RST → karyawan di dua siklus. `_hr_payroll/cycle.py:81-110` (dup-check berurutan memblok ALL↔outlet; karyawan dipilih menurut outlet **saat ini**) | Varian bersamaan langka (berurutan diblok). Varian pindah outlet nyata, tetapi bersyarat: grup memakai payroll **per-outlet** + mutasi karyawan di tengah periode; tiap siklus melewati approval SoD (`nh1b` K27) | Kritis → **Tinggi** (pemilik bisa mempertahankan Kritis bila payroll per-outlet + mutasi rutin) |
| **R4-01** | Reimburse dibayar dua kali | DIPERSEMPIT | Rerun `nh1` K05 (2 voucher, 240 rb untuk 120 rb; berurutan ke-3 ditolak); `nh9`: 200 + 409. `cash_bank_service.py:185-215`. UI `CashVouchers.jsx:302-311` (pilih reimburse → dialog, simpan `disabled={saving}`) | Butuh dua pengguna finance membayar reimburse yang sama bersamaan **dan** dua voucher kembar (deskripsi sama) sama-sama di-approve | Tinggi → **Sedang** (borderline) |
| **R4-02** (= E-29) | Dua receipt AR parsial: lost update | DIPERSEMPIT | Rerun `nh1` K06: simetris → benar; asimetris (latensi disuntik) → outstanding 700.000, total diterima 1,7 jt. `_ar/receipt.py:55-120` | Dua receipt **berbeda** untuk invoice sama, bersamaan, dan selesai terbalik. Konflik dengan E-29 (Sedang): usul Sedang | Tinggi → **Sedang** (borderline) |
| **R4-03** (= E-10) | CN approve berkali-kali | DIKONFIRMASI | lihat E-10 | — | Tinggi → **Tinggi** |
| **R4-04** (= E-11) | Urgent purchase approve 5× | DIKONFIRMASI | lihat E-11 | — | Tinggi → **Tinggi** |
| **R4-05** (≈ E-45) | Kas kecil bisa minus; rekon membaca saldo basi | DIPERSEMPIT | Rerun `nh1` K09 (saldo −945.739); `nh9` → 2 OK + 3 × 400, saldo benar. `outlet_service.py:454-507` | Butuh beberapa pembelian kas kecil dari outlet yang sama bersamaan. Pembelian sendiri sah; yang terlewati batas saldonya. Konflik dengan E-45 (Sedang): usul Sedang | Tinggi → **Sedang** |
| **R4-06** (= E-14) | Voucher diredeem berkali-kali | DIPERSEMPIT | lihat E-14 | — | Tinggi → **Sedang** |
| **R4-07** (≈ E-13, V2) | Service charge dihitung ganda dan bisa diposting dua kali | DIPERSEMPIT | Rerun `nh1b` K24 (5 dokumen `SC-2026-12-CFS`, 2 diposting → 2 JE 8.808.000); `nh9`: 1 dokumen. `_hr/service_charge.py:139-176` (berurutan = upsert); UI `ServiceChargeList.jsx:150-168,217` `disabled={submitting}` | Butuh hitung bersamaan oleh dua sesi/API **dan** approver meng-approve + posting dua dokumen ber-`doc_no` sama yang terlihat di daftar. Penggabung perlu menyelaraskan dengan vonis V2 atas E-13 | Tinggi → **Sedang** (borderline) |
| **R4-09** | Void voucher kalah oleh approve bersamaan | DIPERSEMPIT | Rerun `nh1` K04 (posted, JE 425 rb, tanpa pembalik). `cash_bank_service.py:279-331` (tanpa filter status) | Dua pengguna dengan aksi berbeda pada voucher yang sama dalam jendela posting. Berurutan benar (approve → void = pembalik; void → approve ditolak). Keadaan akhir `posted` + JE konsisten dengan keputusan approver | Tinggi → **Sedang** |
| **R4-11** | Payment run gagal di tengah → sisa dibayar ulang | DIKONFIRMASI (bersyarat galat) | Rerun `nh3` T02: galat di PAY ke-2 → JE batch 603.000 tetap, PAY 1 paid, 2 approved; batal + run baru → kredit bank 1.006.000 (lebih 403.000) | Butuh galat di tengah loop (galat DB/restart). Jalan operator berikutnya (batal + run baru) alami. Rekon bank menangkap | Tinggi → **Tinggi** |
| **R4-12** | Payroll post gagal di tengah → JE gaji ganda | DIKONFIRMASI (bersyarat galat) | Rerun `nh3` T03: 1 cicilan lunas tanpa potong; retry 400; batal + ulang → 2 JE 105.013.000 periode sama (JE siklus batal tidak di-void) | Butuh galat di tengah loop cicilan kasbon | Tinggi → **Tinggi** |
| **R4-13** | GR: proses mati setelah JE → AP hilang | DIPERSEMPIT | Rerun `nh3` T01: galat biasa → kompensasi bersih, retry 200 (kontrol); hanya `CancelledError` (proses mati) → JE + stok tanpa AP, retry 400. nh8 D08: **three-way match menangkap** | Hanya bila proses mati tepat di antara JE dan insert AP (restart/OOM). Ada detektor bawaan | Tinggi → **Sedang** |
| **R4-15** | Receipt ∥ write-off → piutang dikredit dua kali | DIPERSEMPIT | Rerun `nh1b` K22: **tanpa** mapping bad-debt (bawaan produksi) → salah satu 409, tidak ganda; **dengan** COA 6500/mapping → paid + JE receipt + JE write-off. `b/s3b` E2c sama | Hanya setelah admin menambah COA 6500. Di konfigurasi bawaan berlaku R4-16. Butuh dua pengguna bersamaan. Dampaknya beban piutang lebih saji (internal) | Tinggi → **Sedang** |
| **R4-21** | Jam mundur lewat pergantian bulan → posting 409 | DIPERSEMPIT | `utils/number_series.py:20-44` (reset bila `reset_key ≠ key`, tidak monoton); rerun `nh5` (B06 tercatat di R4). Index unik `doc_no` mencegah nomor kembar | Produksi 1 host/1 worker; butuh jam melangkah mundur melewati tengah malam tanggal 1 (NTP biasanya *slew*). Dampaknya ketersediaan (posting gagal terlihat), bukan data salah | Tinggi → **Sedang** |
| **R4-23** (= E-18) | Periode tak ada dibuat `open` | DIPERSEMPIT | lihat E-18 | — | Tinggi → **Sedang** |
| **R4-24** | AR invoice menerima qty negatif/nol/1e12 | DIKONFIRMASI | Rerun `nh5` B03: qty −1 → 200 (−100.000), 0 → 200, 1e12 → 1e17. UI `ARInvoiceDialogs/index.jsx:195-200,808`: `parseFloat(..) \|\| 1` (0 jadi 1, negatif lolos, tanpa `min`) | Pembuat butuh izin AR finance. Baris negatif juga pola diskon yang sah. Risikonya CN terselubung tanpa approval (sejenis E-32 Sedang). Konflik dengan E-63 (Rendah) | Tinggi → **Sedang** |
| **R4-25** | `wh_rate` 1 = 100 % di payment | DIPERSEMPIT | Rerun `nh5` B04 (1 → 100 %, 0,5 → 50 %). `payment_service.py:155-175`. UI `PaymentForm.jsx:18-37,108` memakai daftar tarif **pecahan** tetap dan menghitung `wh_amount` sendiri | Hanya lewat API/agen; dari UI tidak bisa | Tinggi → **Sedang** |
| **R4-28** (= E-23) | Satuan PO "g" untuk item "kg" | DIKONFIRMASI | lihat E-23 | — | Tinggi → **Tinggi** |
| **R4-31** | Karyawan dihapus tetap dibayar di payroll draft | DIPERSEMPIT | Rerun `nh6` V04 (hapus 200 → approve/post 200). `_hr_payroll/cycle.py:159` (snapshot `employment_status`, tidak divalidasi ulang). Status `terminated` tidak diuji (skrip memakai "resigned" yang tidak sah) | Penghapusan setelah draft dan sebelum post; payroll melewati approval SoD (`nh1b` K27); karyawan keluar umumnya tetap berhak atas gaji hari kerja | Tinggi → **Sedang** |
| **R4-32** | Restore membuang tulis; gagal di tengah mengosongkan koleksi | DIPERSEMPIT | Rerun `nh3` T05 (40 tulis → 0 tersisa; gagal tengah → `journal_entries` 0, pre-backup ada, restore ulang pulih). `routers/data_management.py:440-446` `require_role(["SUPER_ADMIN"])` + frasa "PULIHKAN" | Operasi darurat SUPER_ADMIN. Hilangnya tulis setelah titik backup memang sifat restore; kekurangan nyatanya hanya tidak ada mode pemeliharaan | Tinggi → **Sedang** |
| **R4-33** | Backup harian tidak konsisten titik-waktu | DIPERSEMPIT (koreksi premis) | Rerun `nh7` D02: 2 dari 12 GR tidak konsisten saat backup diperlambat. **Koreksi:** produksi memakai `mongodump` lewat cron (`deploy/install.sh:490,496` `30 2 * * *`), bukan `backup_service`. `mongodump` tanpa `--oplog` juga tidak titik-waktu, jadi mekanismenya tetap. `install.sh` tidak mengatur zona waktu; bila VPS UTC, backup jalan 09:30 WIB (jam penerimaan barang) | Dampaknya hanya terwujud saat restore | Tinggi → **Sedang** (cek jam server) |
| **R4-34** | Ekspor DM terpotong 10.000; impor replace menghapus sisa | DIPERSEMPIT | Rerun `nh7` I02: 10.050 → 10.000 → replace → 50 hilang. `data_management.py:221` (`limit(10000)`), `:106-107` (`EXPORT_PURPOSE`: "BUKAN backup"), `:328-334` SUPER_ADMIN; UI `ImportTab.jsx:216-221` memperingatkan mode Replace | SUPER_ADMIN yang mengabaikan label "bukan backup" + peringatan Replace. Potongan diam pada ekspor analisis tetap cacat | Tinggi → **Sedang** |
| **R4-37** | Saldo awal AR tanpa `invoice_no` bisa diimpor dua kali | DIKONFIRMASI | Rerun `nh7` I01(b): file beda byte (newline) → 2 invoice 750 rb + JE ganda; dengan `invoice_no` → duplikat terdeteksi. `smart_import/mapping.py:103` (`opening_ar` wajib hanya customer + amount) | Bila file saldo awal tanpa kolom No Invoice dan diunggah ulang setelah disimpan ulang | Tinggi → **Tinggi** |

## 4. Klaim pendukung yang terbantah atau dikoreksi

1. **A2-03 / E-21.** Klaim "`it.last_price` field yang tidak ada di master" tidak tepat. `ItemAutocomplete` → `/ai/items/suggest`
   mengembalikan `last_price` (biaya GR terakhir, atau harga vendor bila belum ada GR) dan `unit` = `unit_default`
   (`services/ai_service.py:100-133`). UI adjustment memakainya (`AdjustmentList.jsx:364-368`). Rp 0 hanya terjadi untuk item
   tanpa riwayat harga. Temuan valuasinya tetap.
2. **B-02 / E-14 / R4-06 (K10).** Narasi "10 kasir" tidak berlaku. Uji memakai sesi admin. Endpoint hanya bisa dipakai pemegang
   `hr.voucher.redeem` (HR + SUPER_ADMIN), dan UI mengunci tombol selama proses.
3. **R4-33.** Premis "backup 02:30 WIB lewat `backup_service`" keliru. Produksi memakai `mongodump` pada jam server, yang zona
   waktunya tidak diatur installer.
4. **E-18.** Contoh A1 ("tutup 06 & 09 lalu JE 07") tidak bisa diulang lewat UI. Layar Periode membuat 12 bulan sekaligus, dan
   CTL-08 memaksa urutan tutup.
5. **R4-15.** Di konfigurasi bawaan, receipt ∥ write-off **tidak** menggandakan kredit (salah satu 409). Penggandaan hanya
   terjadi setelah COA 6500 dibuat. Kedua konfigurasi saling eksklusif dengan R4-16.
6. **E-09 / R4-25.** UI tidak bisa menghasilkan input pemicunya. Daftar ID dari UI unik, dan tarif PPh di `PaymentForm` berupa
   pecahan tetap.

## 5. Lampiran — temuan sampingan (tanpa severity)

- `services/tax_service.py:333-349` `resolve_wh_coa_id` tidak punya pemanggil (kode mati). `PaymentForm.jsx:101-104` mencari
  kode COA 2113/2114 sendiri.
- `PaymentForm.jsx:18-37`: daftar tarif PPh 4(2) tetap di frontend, tanpa opsi ≤ 1 %. Kesesuaian dengan aturan berlaku
  (mis. PP 9/2022 jasa konstruksi, PP 55/2022 UMKM) perlu dicek konsultan pajak.
- `ARInvoiceList/index.jsx:163`: write-off menampilkan sukses tanpa peringatan walau `je_id` null.
- `v1_prod` P5: JE manual bertanggal 2025-12-15 diterima **tanpa** membuat dokumen `accounting_periods` 2025-12
  (`period_2025_12: null`), sehingga periode itu tidak tampil di daftar periode.
- `_period/transitions.py:78-85`: `lock_period` boleh dari `open` tanpa cek urutan CTL-08 (pengamatan; dampak belum diuji).
- `_hr/voucher.py:128-139` (dugaan, tidak diuji): dua redeem bersamaan dengan `amount` berbeda bisa berakhir dengan
  `redeemed_amount` yang berbeda dari nominal JE.
- `nh5` B01: pada 1 Des 00:30 WIB, voucher tanpa tanggal mendapat tanggal 30 Nov (sudah tercatat sebagai R4-22, Sedang;
  dicatat hanya karena muncul ulang).
- `deploy/install.sh:490-496`: backup `mongodump` disimpan di server yang sama tanpa pengaturan zona waktu (relevan untuk
  R4-33/RPO).

## 6. Cara mereproduksi

Lingkungan: Python venv `scratchpad/venv/bin/python`, harness `KERJA/harness/boot.py` (mongomock), DB `audit_verifikasi_1`,
`FEATURE_AI_ENABLED=false`. Tanpa jaringan, tanpa server MongoDB.

```bash
cd KERJA/verifikasi/v1
bash run_batch1.sh   # A1 exp1-5, A2 exp_a2/exp_a2b, R2 exp_r2/b/c → */*.out, status batch1_status.txt
bash run_batch2.sh   # R4 nh1,nh1b,nh2,nh3,nh5,nh6,nh8,nh9,nh7 + B s3b,s3c → nh/out/*.json|.stdout, b/*.json
../../../venv/bin/python v1_prod.py > v1_prod.out 2> v1_prod.err   # konfigurasi COA/peran produksi, uji P1–P5
```

- Semua skrip adalah **salinan** dari `putaran1/{A1,A2,B}`, `putaran2/R2` dan `putaran2/nonhappy` dengan dua perubahan:
  nama DB menjadi `audit_verifikasi_1` dan path kerja menjadi `verifikasi/v1`. Skrip asli tidak diubah.
- `b/s3b` dan `b/s3c` gagal di batch 1 karena `s3_experiments.py` belum disalin. Keduanya dijalankan ulang di batch 2
  (EXIT 0).
- Semua skrip batch 2 dan `v1_prod.py` selesai dengan EXIT 0.
- `v1_prod.py` membuat admin `verif.admin@fnbgroup.id` dengan kata sandi acak yang tidak dicetak.
- Hasil kunci yang dikutip di tabel:
  - `v1_prod.out`: blok JSON di akhir berkas;
  - `nh/out/nh1_konkurensi.json`: K02–K19;
  - `nh/out/nh1b_konkurensi_lanjut.json`: K20–K27;
  - `nh/out/nh2_retry.json`: W04;
  - `nh/out/nh3_tengah.json`: T01–T07;
  - `nh/out/nh5_batas.json`: B01–B05;
  - `nh/out/nh6_balik.json`: V02–V04;
  - `nh/out/nh7_impor_backup.json`: I01, I02, D02;
  - `nh/out/nh8_deteksi.json`: matriks deteksi, 0 tertangkap kecuali D08 three-way dan D19 duplicate_invoice;
  - `nh/out/nh9_noyield.json`: kontrol `yield_ops=False`.
