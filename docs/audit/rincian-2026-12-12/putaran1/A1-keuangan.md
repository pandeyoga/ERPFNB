# Audit data putaran 1 — A1 · Domain KEUANGAN (statis + eksperimen terarah)

Repo `/home/user/ERPFNB` @ `e89753d` (baca-saja). Semua rujukan `berkas:baris` relatif ke `backend/` kecuali diawali `frontend/`.
Skrip & keluaran mentah: `KERJA/putaran1/A1/` (`exp1.py`…`exp5.py` + `*.out`), DB uji in-process `audit_a1` (harness, di-drop otomatis).

---

## 1. Metode dan cakupan

**Denominator (dari `inventaris/domain_split.json`, kelompok A1):**

| Unit | Total A1 | Dibaca | Catatan |
|---|---|---|---|
| Koleksi | 32 | 32 disentuh, 21 diperiksa mendalam | dangkal: budgets, cash_accounts, cash_balance_snapshots, categorization_rules, ocr_receipt_cache, payment_methods, tax_codes, asset_events, recon_analyses, recon_rules, ebupot_export_jobs |
| Berkas penulis situs-tulis A1 (berkas A1 ∪ penulis koleksi A1) | 45 | 31 | 155 dari 194 situs tulis berada di berkas yang dibaca (±80 %); 39 situs di 14 berkas tidak dibaca (cash_position, owner_digest subscription, _budget/crud+imports, ai_service, data_migrations, reports saved, archival, excel_import, session_extras, smart_import/service, reminder, ai_ocr, gl_mapping_admin) |
| Router A1 | 21 | 12 (finance, ar, payments, payment_runs, payment_requests, payment_run_templates, credit_notes, cash_bank, fixed_asset, efaktur, master[COA], data_management[A3]) | |
| Service A1 | 109 | ±45 (jalur tulis inti + laporan: reports, balances, balance_sheet, cashflow, profit_walk, executive, owner_digest, ai_finance/close, ai_finance/receipts, _ar/aging, _finance/ap, _period/*) | sampel, diprioritaskan jalur uang |
| Model | 7 | 4 (journal, ar, payment_request, fixed_asset) | |
| Route (baris matriks) | 109 | 86 diperiksa (✓ atau ID temuan), 23 "–" tidak diperiksa | lihat `A1-matriks.csv` (141 baris: 434 sel ✓, 172 sel ID temuan, 240 sel "–") |

**Pendekatan:** P1 model vs jalur tulis · P2 baca vs tulis · P3 relasi/denormalisasi · P4 lingkup & identitas · P5 invarian domain · P6 kontrak frontend · P7 waktu & uang · P8 standar akuntansi/pajak · P9 status perbaikan lama (`docs/audit/AUDIT_DATA_SCHEMA_2026-12-11.md`, `docs/audit/findings/finance_inventory.md`, klaim commit `4b9dba1`).

**Eksperimen dinamis (harness in-process, mongomock, `yield_ops=True`, seed `snapshot`, akun `finance@`/`admin@`):**

| Skrip | Isi | Hasil ringkas |
|---|---|---|
| `exp1.py` | E1 payment run `pay_ids` ganda; E2 AR receipt paralel; E3 posting ke bulan yang tidak terdaftar di antara periode closed; E4 write-off invoice sent | E1 GL dobel (Dr 2 jt/Cr bank 2 jt untuk payment 1 jt); E2 tidak terjadi lost update; E3 JE 2026-07 diterima (200) sementara 2026-06 ditolak (400); E4 write-off 200, 0 JE |
| `exp2.py` | E2b AR receipt paralel 3 variasi + 3 paralel; E4b write-off draft; E5 qty negatif | E2b tidak terjadi lost update; E4b draft → written_off, 0 JE, API mengembalikan status "overdue"; E5 invoice total negatif tersimpan sebagai draft |
| `exp3.py` | E7 credit note disetujui 2× paralel; E9 template WHT 0,5 %/1 %/2 % tanpa COA | E7 outstanding 400 rb (seharusnya 700 rb), 1 JE 300 rb; E9 PPh 0,5 % → 5 jt (50 %), 1 % → 10 jt (100 %) |
| `exp4.py` | E10 eksekusi payment run dari template E9 | JE: pph23 tanpa COA → Cr bank bruto 10 jt; 0,5 % → Cr 2114 5 jt; 1 % → Cr 2114 10 jt, bank 0; withholding_tx hanya 2 dari 3 |
| `exp5.py` | E11–E15 aset tetap | 0 JE penyusutan; 2 entri penyusutan untuk periode sama (paralel); penyusutan ke periode closed & periode "abc" diterima; hapus aset tersusutkan diterima |

**Batasan:** mongomock ≠ MongoDB (tanpa transaksi, interleaving async deterministik `sleep(0)`); race yang butuh latensi tak simetris (A1-11) tidak tereproduksi dan diberi label dugaan. Pada E10 status payment diset `approved` langsung di DB (rantai approval multi-langkah bukan objek uji). COA & data mengikuti snapshot demo; COA produksi memakai `COA_TREE` yang sama (`seed/seed_demo.py`, dipakai juga seed produksi).

---

## 2. Tabel ringkas temuan

| ID | Sev | Judul | P | Verif |
|---|---|---|---|---|
| A1-01 | Tinggi | Kunci periode bisa dilewati lewat bulan yang belum pernah dibuat (di antara/ sebelum periode closed) | P5 | DE |
| A1-02 | Tinggi | Payment run dengan `pay_ids` ganda menggandakan debit beban & kredit bank di GL | P5 | DE |
| A1-03 | Tinggi | Tarif PPh ≤ 1 % di template payment run dibaca sebagai pecahan → dipotong 50 %/100 % | P7 | DE |
| A1-04 | **Kritis** | Aset tetap terputus dari GL: JE penyusutan/disposal/revaluasi selalu gagal (COA tidak ada) dan galatnya ditelan, register tetap berubah | P2/P5/P9 | DE |
| A1-05 | Tinggi | Write-off AR tanpa jurnal (COA 6500/`bad_debt_expense` tidak ada), menerima invoice draft, galat ditelan | P5/P6/P9 | DE |
| A1-06 | Tinggi | Credit note disetujui ganda paralel memotong saldo invoice 2× (GL sekali) | P5 | DE |
| A1-07 | Tinggi | Pembayaran ber-PPh tanpa `wh_coa_id`: bank dikredit bruto, utang PPh & bukti potong hilang; total run ≠ jurnal | P2/P5/P9 | DE |
| A1-08 | Tinggi | e-Faktur: NSFP dibuat sendiri & dialokasikan ulang tiap ekspor tanpa disimpan; AR invoice ber-PPN tidak masuk faktur keluaran | P2/P4/P8 | TK |
| A1-09 | Tinggi | AP saldo awal (tanpa GR) tidak bisa dilunasi lewat Payment; rollback impor membuat subledger ≠ GL | P3/P5 | TK |
| A1-10 | Tinggi | Data Management dapat menghapus/menimpa jurnal & dokumen keuangan tanpa jejak audit (UU KUP 10 thn) | P8 | TK |
| A1-11 | Sedang (dugaan) | AR receipt: `$set` final dari snapshot klaim dapat menimpa klaim paralel; tidak ada idempotency key | P5 | DG |
| A1-12 | Sedang | Rekonsiliasi bank: target dipakai ganda/lintas sesi, apply rule ulang memakai JE yang sudah dibalik, `rows` ditulis ulang dari snapshot | P5/P9 | TK |
| A1-13 | Sedang | AI recon `apply` tidak idempoten: JE manual ganda pada apply ulang | P5 | TK |
| A1-14 | Sedang | Transisi status tanpa CAS (voucher/transfer void vs approve, periode, cancel payment "paying", reimburse) | P5 | TK |
| A1-15 | Sedang | Tidak ada pemisahan tugas (maker-checker) pada voucher, credit note, JE manual, payment run | P8 | TK |
| A1-16 | Sedang | JE manual: toleransi float, akun nonaktif lolos, tanpa audit_log, auto-reverse setengah jadi → duplikat di jurnal berulang | P5/P9 | TK |
| A1-17 | Sedang | Tax settlement tidak dibuat ulang setelah reopen → PPN setelah reopen tidak di-settle | P5/P9 | TK |
| A1-18 | Sedang | Laporan & tampilan AR salah: aging memuat draft, rekonsiliasi AR mengurangi 2×, "overdue" untuk draft/written_off, outstanding pelanggan selalu 0 | P2/P6/P9 | DE |
| A1-19 | Sedang | Klasifikasi COA bebas; BS, P&L, arus kas memakai klasifikasi berbeda → akun hilang dari laporan | P1/P2/P8 | TK |
| A1-20 | Sedang | Checklist/cek tutup buku tidak menguji subledger vs GL; checklist AI memakai source_type salah | P5/P8 | TK |
| A1-21 | Sedang | Angka dashboard executive/owner: tanggal UTC, pendapatan bruto pajak, MTD menghitung data terhapus | P2/P7/P9 | TK |
| A1-22 | Sedang | e-Bupot: hanya PPh 23, nomor bukti potong tidak persisten, kode objek perlu konfirmasi | P4/P8 | TK |
| A1-23 | Sedang | Nomor bisnis tanpa index unik (invoice_no, asset_code, entri penyusutan, voucher reimburse) & nomor PR berbasis jam | P4 | DE (sebagian) |
| A1-24 | Sedang | Dua skema dokumen berbeda dalam koleksi `payment_requests` (PR mingguan vs PAY) | P1 | TK |
| A1-25 | Sedang | PPN AR = 12 % × DPP penuh; tarif PPN tidak satu sumber | P8 | TK (perlu konsultan) |
| A1-26 | Rendah | Validasi input lemah (qty/harga negatif, `wh_type`/`wh_coa_id`, tanggal invoice) | P5 | DE |
| A1-27 | Rendah | Tanggal default UTC/server-local di beberapa jalur keuangan | P7 | TK |
| A1-28 | Rendah | Model/enum basi (JE "void"/flag reversed, periode "closing") | P1 | TK |
| A1-29 | Rendah | `GET /api/finance/journals/{id}` tanpa lingkup outlet | P4 | TK |
| A1-30 | Rendah | QRIS/kartu yang ditautkan rekening dibukukan langsung ke bank bruto | P5 | TK |
| A1-31 | Rendah | Race reset nomor seri di pergantian bulan; nomor memakai bulan pembuatan | P4/P7 | DG |
| A1-32 | Rendah | Kompensasi gagal men-*soft-void* JE terposting (bukan pembalik) | P8 | TK |
| A1-33 | Rendah | Duplikat invoice vendor hanya dicek aplikasi (titik sambung A2) | P4 | TK |

**Jumlah:** Kritis 1 · Tinggi 9 · Sedang 15 · Rendah 8 (total 33).

---

## 3. Rincian temuan

### A1-01 · Tinggi · Kunci periode bisa dilewati lewat bulan yang belum pernah dibuat
- **Pendekatan:** P5 (kunci periode di semua jalur).
- **Bukti:** `services/_period/transitions.py:68` — urutan tutup hanya mengecek periode lama yang **ada** dan `open`; `services/_period/guards.py:15-20` — periode yang tidak ada dianggap `open`; `services/_journal/_common.py:23-32` — jalur otomatis membuat periode yang hilang berstatus `open`; `services/_period/transitions.py:78-85` — `lock_period` tidak mengecek urutan sama sekali; `services/_period/crud.py` (`list_periods`) hanya mengisi 12 bulan tahun berjalan. Eksperimen `exp1.py` E3: periode snapshot `2026-06, 09, 10, 11, 12` (07/08 tidak ada). Close 2026-06 → 200, close 2026-09 → 200, lalu `POST /api/finance/journals/manual` bertanggal 2026-07-15 → **200**; kontrol bertanggal 2026-06-15 → 400.
- **Verifikasi:** DE.
- **Akibat:** saldo kumulatif (TB/neraca) per akhir periode yang sudah ditutup (2026-09) berubah setelah tutup buku; laporan dan SPT masa yang sudah dilaporkan tidak lagi cocok dengan buku. Berlaku untuk semua jalur posting (manual, otomatis, impor) dan setiap bulan yang tidak pernah dibuat (tahun lalu, bulan yang dilompati).
- **Akar masalah:** "tidak ada dokumen periode = terbuka" (default terbuka) → status periode disimpan per dokumen tanpa batas bawah → tutup buku dirancang per bulan, bukan "tutup sampai tanggal X".
- **Standar:** prinsip *period close / cut-off* (SAK/PSAK 201 penyajian; kontrol internal COSO "closing").
- **Kontrol ideal:** simpan `closed_through` (tanggal tutup buku terakhir) di satu dokumen; setiap posting dengan `entry_date ≤ closed_through` ditolak tanpa melihat ada/tidaknya dokumen periode.
- **Perbaikan konkret:** `close_period`/`lock_period` membuat dulu semua periode sebelum target yang belum ada lalu mewajibkan semuanya closed; `assert_period_unlocked` & `_ensure_period_open` menolak bila ada periode closed/locked **setelah** periode target; **perbaikan data:** cari JE dengan `entry_date` di bulan yang tidak terdaftar yang lebih tua dari periode closed terakhir.
- **Tes:** tutup M dan M+2 dengan M+1 tidak ada → posting M+1 harus 409.
- **Terkait:** A1-17, A1-04 (E13).

### A1-02 · Tinggi · Payment run dengan `pay_ids` ganda menggandakan jurnal
- **Pendekatan:** P5 (debit = jumlah dibayar; idempotensi per payment).
- **Bukti:** `services/_finance/payment_runs.py:143-150` validasi per id tanpa deduplikasi; `:152-154` total header dari `pays` (unik, hasil `$in`); `:313-316` klaim memakai `len(set(pay_ids))`; `:362-381` baris debit dibangun dengan loop atas `pay_ids` (termasuk duplikat) dan `:384-399` kredit bank = jumlah baris; `update_payment_run` `:214` sama. Eksperimen `exp1.py` E1: run `pay_ids=[X, X]`, payment 1.000.000 → header `total_amount` 1.000.000, status payment `paid`, **JE: Dr 5101 1.000.000 + Dr 5101 1.000.000 / Cr 1110 2.000.000**.
- **Verifikasi:** DE.
- **Akibat:** saldo bank di GL berkurang 2× dan beban/hutang terdebit 2×, sementara subledger AP (`apply_gr_payment` idempoten per payment_id) turun sekali → GL ≠ AP ≠ mutasi bank. Pemicu: API/agen AI/`PATCH` run (UI `PaymentRunList.jsx:243` mengirim pilihan checkbox yang unik).
- **Akar masalah:** daftar id dari klien dipercaya → total dihitung dari dua sumber berbeda (header vs baris).
- **Kontrol ideal:** normalisasi `pay_ids = list(dict.fromkeys(...))` di create/update; JE dibangun dari `pays` unik; assert total JE = `total_amount` header sebelum posting.
- **Perbaikan konkret:** dedupe + assert; **perbaikan data:** cari JE `source_type=payment_run` dengan `total_dr` ≠ `payment_runs.total_amount − WHT`.
- **Tes:** create run dengan id ganda → 422 atau run berisi 1 id; post → total JE = total run.
- **Terkait:** A1-07, A1-15.

### A1-03 · Tinggi · Tarif PPh ≤ 1 % pada template dibaca sebagai pecahan (50 %/100 %)
- **Pendekatan:** P7 (satuan uang/tarif).
- **Bukti:** UI memakai persen: `frontend/src/portals/finance/PaymentRunTemplateDetail.jsx:265-266` (`amount × wh_rate / 100`), `:376-377` input `step=0.5`; backend menyimpan apa adanya `services/_finance/payment_run_templates.py:369,382`; saat eksekusi `_wh_fraction` `:60-63` hanya membagi 100 bila `rate > 1`, lalu `:214-215,235`. Heuristik yang sama di `services/payment_service.py:164-166`. Eksperimen `exp3.py`/`exp4.py`: item 10 jt dengan `wh_rate` 0,5 → `wh_amount` **5.000.000**; `wh_rate` 1 → **10.000.000** (net bank 0); JE `Cr 2114 5 jt`/`Cr 2114 10 jt`; `withholding_transactions` tercatat 5 jt dan 10 jt.
- **Verifikasi:** DE.
- **Akibat:** PPh final 0,5 % (PP 55/2022) atau tarif 1 % dipotong 100× / 100 %; vendor kurang dibayar, utang PPh 4(2) (2114) dan data bukti potong salah, setoran pajak berlebih bila disetor sesuai buku. Layar template menampilkan nilai benar (persen) sehingga sulit terdeteksi sebelum eksekusi.
- **Akar masalah:** satuan tarif ambigu (persen vs pecahan) ditebak dari besarnya angka.
- **Standar:** PP 55/2022 (PPh final 0,5 %), PMK tarif PPh 4(2)/23.
- **Kontrol ideal:** satu satuan eksplisit di API (`wh_rate_pct` atau pecahan) + validasi `wh_amount < amount`.
- **Perbaikan konkret:** simpan template dalam pecahan saat create/update (konversi sekali dari UI persen) atau kirim `wh_rate_pct`; tolak `wh_amount ≥ amount` di template apply; **perbaikan data:** cari `payment_requests` dengan `wh_amount/amount ≥ 0,3`.
- **Tes:** template 0,5 % → PAY `wh_amount = 0,5 % × amount`.
- **Terkait:** A1-07, A1-22.

### A1-04 · Kritis · Aset tetap terputus dari GL (penyusutan, disposal, revaluasi)
- **Pendekatan:** P2, P5 (subledger = kontrol), P9 (FIN-07 belum).
- **Bukti:** `services/fixed_asset_service.py:52-53` default COA `1601`/`6101`, `models/fixed_asset.py:19-26` akun kategori `1510–1520`; tidak ada di COA standar (`seed/seed_demo.py` COA_TREE; snapshot hanya `1500/1501`); 40/40 aset snapshot `coa_asset_id/coa_accum_dep_id/coa_dep_exp_id = None`; frontend tidak mengirim field COA. `post_depreciation` `:250-266` galat JE ditelan (`logger.warning`) lalu `:268-289` entri penyusutan & akumulasi tetap ditulis; cek "sudah diposting" `:239` hanya level aplikasi (tanpa index unik); periode tidak divalidasi. `dispose_asset` `:338-343` memakai kode `1001/8001/7001` (tidak ada), galat ditelan `:361`; `revalue_asset` `:403-405` `3300/3200` (tidak ada), `:426`; `delete_asset` `:119-127` soft-delete tanpa syarat. Eksperimen `exp5.py`: 2 POST paralel periode 2026-11 → **2 entri `depreciation_entries`, 0 JE**, akumulasi 12,75 jt → 13,125 jt; penyusutan ke periode **closed** 2026-06 → 200; periode `"abc"` → 200; hapus aset tersusutkan → 200. `services/ai_finance/close.py:87` mencari source_type `depreciation` sementara penulis memakai `fixed_asset_dep` (`fixed_asset_service.py:256`).
- **Verifikasi:** DE.
- **Akibat:** beban penyusutan tidak pernah masuk Laba Rugi dan akumulasi penyusutan tidak masuk Neraca — laba & aset dilebihkan setiap bulan untuk semua aset, sementara register aset menampilkan nilai buku "benar" → register ≠ GL tanpa alarm. Disposal/revaluasi juga hanya mengubah register.
- **Akar masalah:** posting GL "best effort" (try/except) → kode akun di-hardcode, tidak lewat `gl_mapping` → tidak ada cek konsistensi subledger-GL saat tutup buku.
- **Standar:** PSAK 216 (Aset Tetap) penyusutan sistematis & eliminasi akumulasi saat revaluasi; PSAK 201.
- **Kontrol ideal:** akun aset/akumulasi/beban wajib (validasi saat create, lewat `gl_mapping`), JE dan entri subledger atomik (gagal JE = gagal seluruhnya), index unik `(asset_id, period)`, periode lewat `assert_period_unlocked`.
- **Perbaikan konkret:** tambahkan akun ke `ensure_default_accounts` + `gl_mapping` (`fixed_asset`, `accum_dep`, `dep_expense`, `gain_disposal`, `loss_disposal`, `revaluation_surplus`), hapus `except` penelan, validasi periode; larang hapus aset yang punya entri penyusutan/JE; **perbaikan data:** backfill COA pada aset, posting ulang JE untuk entri `je_id=None`, hapus entri penyusutan ganda per (asset, period).
- **Tes:** post penyusutan → 1 JE `fixed_asset_dep` dan 1 entri; POST paralel → 1 entri; periode closed → 409.
- **Terkait:** A1-20, A1-01.

### A1-05 · Tinggi · Write-off AR tanpa jurnal, menerima draft, galat ditelan
- **Pendekatan:** P5, P6, P9 (FIN-08 belum).
- **Bukti:** `services/_ar/write_off.py:41-42` hanya menolak `paid/cancelled/written_off` (draft lolos); `:61` akun dari `bad_debt_expense` atau kode 6500 — keduanya tidak ada; `:86` `JE skipped`; `:87-88` galat JE ditelan; `:91-95` invoice tetap `written_off`, outstanding 0. `frontend/src/portals/finance/ARInvoiceList/index.jsx:280` tombol write-off muncul bila status "overdue" (termasuk draft lewat jatuh tempo, lihat A1-18). Eksperimen: `exp1.py` E4 (invoice sent) → 200, `written_off`, **0 JE**, log "COA 1201 or 6500 not found — JE skipped"; `exp2.py` E4b (invoice **draft**) → 200, `written_off`, 0 JE, `GET` invoice mengembalikan status **"overdue"**.
- **Verifikasi:** DE.
- **Akibat:** piutang di subledger hilang, piutang di GL tetap; beban kerugian piutang tidak diakui. Invoice draft (yang tidak pernah diposting) bisa "dihapusbukukan" sehingga tercatat sebagai kerugian semu di daftar write-off.
- **Akar masalah:** akun hard-code di luar `gl_mapping` → posting best-effort → tidak ada cek AR subledger vs GL.
- **Standar:** PSAK 109 (penurunan nilai/penghapusan piutang).
- **Kontrol ideal:** hanya `sent/partial` yang bisa di-write-off; JE wajib (gagal = 4xx, invoice tidak berubah); akun dari `gl_mapping.resolve("bad_debt_expense")`.
- **Perbaikan konkret:** tambah `bad_debt_expense` ke mapping/ensure_default_accounts; hapus `except`; tolak draft; **perbaikan data:** invoice `written_off` tanpa JE → posting JE write-off atau kembalikan status.
- **Tes:** write-off draft → 4xx; write-off sent → 1 JE Dr beban/Cr piutang.
- **Terkait:** A1-18.

### A1-06 · Tinggi · Credit note disetujui ganda paralel memotong saldo invoice dua kali
- **Pendekatan:** P5 (alokasi ≤ sisa, idempotensi transisi).
- **Bukti:** `services/credit_note_service.py:405-414` `approve_note` membaca status lalu memanggil `_post` tanpa klaim status atomik; `_post` `:370-393` menjalankan `_claim(+1)` (`:276-291`, `$inc` outstanding) dan `_stock_out` sebelum `_post_journal` (idempoten per `source_id`). Eksperimen `exp3.py` E7: invoice 1.000.000, credit note offset 300.000, dua `approve` paralel → keduanya **200**, outstanding **400.000** (seharusnya 700.000), `credited_amount` 600.000, **1 JE** 300.000.
- **Verifikasi:** DE.
- **Akibat:** subledger AR berkurang 2× sementara GL sekali; pelanggan tampak membayar lebih sedikit; untuk retur supplier/refund penjualan, `_stock_out` membuat mutasi stok keluar ganda (statis).
- **Akar masalah:** guard status di aplikasi (baca → tulis) → efek samping dijalankan sebelum transisi status diklaim.
- **Kontrol ideal:** klaim `find_one_and_update({"id", "status": {"$in": ["submitted","draft"]}}, {"$set": {"status": "posting"}})` sebelum `_claim`.
- **Perbaikan konkret:** CAS status + rollback ke `submitted` saat gagal; **perbaikan data:** bandingkan `ar_invoices.credited_amount` dengan jumlah `credit_notes` posted per invoice.
- **Tes:** dua approve paralel → satu 200, satu 409; outstanding turun sekali.
- **Terkait:** A1-14, A1-15.

### A1-07 · Tinggi · Pembayaran ber-PPh tanpa `wh_coa_id`: bank dikredit bruto, utang PPh hilang
- **Pendekatan:** P2, P5, P9 (FIN-21 belum).
- **Bukti:** `services/payment_service.py:162-167` `wh_type`/`wh_coa_id` tidak divalidasi; `:406` JE ber-PPh hanya bila `wh_coa_id` ada, selain itu jurnal standar Dr beban/Cr bank **bruto**; `:442-444` kegagalan pencatatan withholding ditelan. Payment run: `services/_finance/payment_runs.py:153-154` `wht_total`/`net_amount` tanpa syarat `wh_coa_id`, sedangkan `:398` JE memakai syarat `wh_coa_id`. UI template mengizinkan `wh_coa_id` kosong (`PaymentRunTemplateDetail.jsx:243`). Eksperimen `exp4.py` E10: PPh 23 2 % atas 10 jt tanpa COA → `wh_amount` 200 rb, JE **Dr 5101 10 jt / Cr 1110 10 jt**, tidak ada `withholding_transactions`; run `net_amount` 14,8 jt vs kredit bank di GL 15 jt.
- **Verifikasi:** DE.
- **Akibat:** saldo bank GL lebih kecil dari mutasi nyata, utang PPh 23 tidak tercatat, e-Bupot tidak memuat potongan → kewajiban pajak pemotong tidak dilaporkan (sanksi UU KUP/PPh pasal 23).
- **Akar masalah:** field pajak opsional di model → dua predikat berbeda untuk "ada PPh".
- **Kontrol ideal:** `wh_type` ⇒ `wh_coa_id` wajib (default `gl_mapping` `withholding_pph23/pph42`), satu fungsi predikat dipakai create, run total, dan JE; pencatatan withholding dalam jalur yang sama (gagal = gagal).
- **Perbaikan konkret:** validasi + default mapping; hapus `except` penelan; **perbaikan data:** payment `paid` dengan `wh_amount>0` tanpa `wh_coa_id` → JE koreksi (Dr bank/Cr utang PPh) + entri withholding.
- **Tes:** PAY PPh tanpa COA → 422 atau COA default; JE berisi baris utang PPh.
- **Terkait:** A1-03, A1-22.

### A1-08 · Tinggi · e-Faktur keluaran: nomor dibuat sendiri, tidak persisten, AR ber-PPN terlewat
- **Pendekatan:** P2, P4, P8 (FIN-18 sebagian).
- **Bukti:** `services/efaktur_service.py:37-54` membuat nomor `010.000-YY.NNNNNNNN` dari counter lokal; `:83` nomor diambil tiap ekspor (`assign_numbers=True` di `:339`); `:352-363` job hanya menyimpan nama berkas (`"<inline>"`), nomor tidak disimpan ke `daily_sales` maupun job → ekspor ulang memberi nomor baru untuk transaksi yang sama dan tidak ada arsip isi berkas. `:70-77` dataset keluaran hanya `daily_sales` `tax_type=ppn`; AR invoice yang memposting PPN keluaran (`services/_ar/journal.py:51-52`) tidak ikut. `:223-225,246-255` `int()` memotong; `:260` tarif `"12"` ditulis keras (juga untuk masukan).
- **Verifikasi:** TK.
- **Akibat:** (bila PKP) PPN keluaran di GL > PPN di faktur; nomor faktur ganda/terlompati untuk satu transaksi; tidak ada jejak nomor yang pernah diterbitkan. Sejak Coretax (2025) NSFP dialokasikan oleh DJP — format berkas & alur nomor perlu dikonfirmasi ke konsultan pajak.
- **Akar masalah:** faktur diperlakukan sebagai ekspor laporan, bukan dokumen legal yang diterbitkan sekali.
- **Standar:** UU PPN pasal 13; PER-03/PJ/2022 & ketentuan Coretax (perlu dikonfirmasi ke konsultan).
- **Kontrol ideal:** dokumen `tax_invoices` per sumber (unik `source_type+source_id`, nomor unik), status (draft/diunggah/diganti/batal), ekspor membaca dokumen itu.
- **Perbaikan konkret:** simpan nomor ke dokumen faktur & sumber; ikutkan `ar_invoices` ber-PPN; tarif dari data baris; pembulatan sesuai ketentuan; **perbaikan data:** rekonsiliasi PPN keluaran GL (2110) vs rekap faktur per masa.
- **Tes:** ekspor 2× → nomor sama; invoice AR ber-PPN muncul di dataset.
- **Terkait:** A1-25.

### A1-09 · Tinggi · AP saldo awal tidak bisa dilunasi; rollback impor membuat subledger ≠ GL
- **Pendekatan:** P3, P5 (subledger = kontrol).
- **Bukti:** saldo awal AP dibuat dengan `gr_id: None` (`services/smart_import/records.py:514-519`); satu-satunya pengurang saldo `ap_ledgers` adalah `ap_settlement` berbasis `gr_id` (`services/_finance/ap_settlement.py:16`) dan debit note (`services/credit_note_service.py:298-308`) — daftar seluruh situs tulis `ap_ledgers` diperiksa; payment hanya menautkan GR (`services/payment_service.py:212-236`). Rollback impor `records.py:595` membalik **seluruh** JE, tetapi `:605-608` hanya menghapus dokumen yang belum dibayar.
- **Verifikasi:** TK.
- **Akibat:** pembayaran utang saldo awal (Dr 2101/Cr bank) menurunkan GL tetapi `ap_ledgers` tetap open → AP aging & jatuh tempo menampilkan utang yang sudah dibayar → risiko bayar ganda ke vendor; setelah rollback sebagian, GL nol tetapi dokumen yang sudah dibayar tetap ada.
- **Akar masalah:** subledger AP dirancang hanya untuk GR → saldo awal ditambahkan belakangan tanpa jalur pelunasan.
- **Kontrol ideal:** pembayaran bisa dialokasikan ke `ap_ledgers.id` (bukan hanya GR), alokasi ≤ sisa, atomik; rollback impor menolak bila ada pembayaran/alokasi.
- **Perbaikan konkret:** field `ap_ledger_id` pada payment + `apply_ap_payment`; rollback parsial = pembalik JE per dokumen yang benar-benar dihapus; **perbaikan data:** cocokkan pembayaran vendor non-GR dengan saldo awal terbuka.
- **Tes:** saldo awal 1 jt → payment teralokasi → `ap_ledgers.balance` 0 dan aging tidak memuatnya.
- **Terkait:** A1-18 (AP aging), titik sambung A2 (GR → AP).

### A1-10 · Tinggi · Data Management dapat menghapus/menimpa data keuangan tanpa jejak audit
- **Pendekatan:** P8 (append-only, retensi 10 tahun).
- **Bukti:** `routers/data_management.py:510-545` `delete_data` (SUPER_ADMIN + frasa konfirmasi) `delete_many({})` atas semua koleksi non-protected; `:329-376` `import_data` mode `replace` mengosongkan lalu mengisi koleksi apa pun yang terdaftar; hanya `logger.warning` (`:543`), tanpa `audit_log`. `core/collections.py:124,131` `journal_entries`/`ar_invoices` tidak `protected` (protected hanya 4 koleksi, `:83,209-211`); `audit_log` sendiri retensi 180 hari (`:213`).
- **Verifikasi:** TK.
- **Akibat:** buku besar, faktur, bukti potong bisa hilang atau diganti tanpa pembalik dan tanpa jejak; jejak perubahan (reopen periode, perubahan COA) hilang setelah 180 hari. Bertentangan dengan kewajiban simpan 10 tahun.
- **Akar masalah:** fitur reset data demo tersedia di produksi → koleksi legal tidak dibedakan dari data operasional.
- **Standar:** UU KUP pasal 28 ayat (11) (simpan 10 tahun); PSAK — jejak audit (perlu dikonfirmasi ke konsultan hukum).
- **Kontrol ideal:** koleksi keuangan/pajak `protected` atau `legal_hold`; penghapusan hanya lewat pembalik; nonaktifkan delete/replace di produksi; audit_log keuangan ≥ 10 tahun.
- **Perbaikan konkret:** tandai koleksi A1 `protected=True`; `import_data replace` ditolak untuk koleksi uang/legal; tulis `audit_log` untuk aksi Data Management; retensi audit_log entitas keuangan 10 tahun; **perbaikan data:** –.
- **Tes:** `delete_data ALL` tidak menyentuh `journal_entries`; tercatat di audit_log.
- **Terkait:** titik sambung A3 (keamanan admin).

### A1-11 · Sedang (dugaan) · AR receipt: lost update `outstanding` & tanpa idempotency key
- **Pendekatan:** P5.
- **Bukti:** klaim atomik `services/_ar/receipt.py:62-70` (FIN-01 ✓), tetapi penyelesaian `:104-110` men-`$set` `paid_amount`/`outstanding` dari dokumen hasil klaim **penerima itu sendiri**; bila penerimaan A (klaim pertama) selesai setelah B, nilai A (lebih besar) menimpa nilai B. Tidak ada kunci idempotensi: dua klik bayar sebagian = dua penerimaan sah. Header `Idempotency-Key` dikirim agen (`services/ai/agent/executor.py:73-74`) tetapi tidak dibaca server mana pun (grep). Eksperimen `exp1.py` E2 & `exp2.py` E2b (4 variasi, termasuk 3 paralel): **tidak** terjadi lost update — interleaving harness simetris.
- **Verifikasi:** DG (statis; tidak tereproduksi di harness).
- **Akibat:** `outstanding` lebih besar dari seharusnya → pelanggan bisa membayar lebih/aging salah; bisa dikoreksi dari jumlah `ar_receipts`.
- **Perbaikan konkret:** ganti `$set` final dengan `$set status` berbasis nilai saat ini (atau hitung status di klaim yang sama); dukung `Idempotency-Key`/`client_ref` unik di `ar_receipts`.
- **Tes:** suntik jeda pada JE penerimaan pertama → outstanding akhir = total − Σ penerimaan.
- **Terkait:** A1-14.

### A1-12 · Sedang · Rekonsiliasi bank: target ganda, JE pembalik dipakai ulang, rows ditulis ulang
- **Pendekatan:** P5, P9 (FIN-31 belum).
- **Bukti:** `services/_bank_recon/session.py:142-165` `set_manual_match` menerima target apa pun tanpa cek `reconciled_at` atau dipakai baris/sesi lain; `:201-203` commit menimpa `reconciled_session_id`; `:137,164,185` seluruh array `rows` ditulis ulang dari salinan yang dibaca (aksi paralel saling menimpa). `services/_bank_recon/rules.py:179-181` source_id `{session}:{row}`; setelah baris dilepas, `reverse_rule_journal` (`:197-204`) membalik JE; apply ulang → `_post_journal` mengembalikan JE lama karena idempotensi tidak mengecek flag `reversed` (`services/_journal/_common.py:109-114`) → baris "cocok" ke JE yang sudah dibalik, mutasi tidak terbukukan.
- **Verifikasi:** TK.
- **Akibat:** satu jurnal/payment bisa menutup dua mutasi; mutasi bank bisa tampak terekonsiliasi tanpa jurnal efektif → saldo GL bank ≠ rekening koran.
- **Perbaikan konkret:** index/klaim atomik `reconciled_at: None` saat match; idempotensi `_post_journal` mengabaikan JE `reversed: True` (atau source_id baru per apply); update per baris dengan `rows.$` + filter versi.
- **Tes:** match target yang sama di dua baris → 409; unmatch + apply ulang → JE baru.
- **Terkait:** A1-13.

### A1-13 · Sedang · AI recon `apply` tidak idempoten
- **Pendekatan:** P5.
- **Bukti:** `services/ai_finance/recon.py:296-327` setiap baris terpilih memposting JE manual (`source_id=None`, tanpa dedupe) lalu `set_manual_match`; tidak mengecek baris sudah cocok; apply ulang/retry → JE kedua; bila `set_manual_match` gagal setelah JE terposting, JE yatim (galat hanya dicatat di `failed`).
- **Verifikasi:** TK.
- **Akibat:** jurnal penyesuaian ganda (beban admin bank, bunga, dll.).
- **Perbaikan konkret:** kunci `source_type="bank_recon_ai", source_id="{session}:{row}"` lewat `_post_journal`; tolak baris yang sudah `matched`.
- **Tes:** apply 2× → 1 JE.
- **Terkait:** A1-12, A1-16.

### A1-14 · Sedang · Transisi status tanpa compare-and-set
- **Pendekatan:** P5.
- **Bukti:** `services/cash_bank_service.py:279-285` approve voucher (baca status → posting) dan `:311-330` void: void voucher `submitted` yang berbalapan dengan approve men-`$set status void` tanpa pembalik → voucher void tetapi JE posted; transfer dana `:406-444` pola sama; cek reimburse sudah dibayar `:204-206` tidak atomik dan tanpa index unik `source.id` → dua voucher paralel untuk satu reimburse; `services/payment_service.py:311-316` `cancel_payment` boleh dari status `paying` (sedang dieksekusi run); `services/_period/transitions.py:49` update periode tanpa filter status lama.
- **Verifikasi:** TK (balapan belum dieksperimenkan kecuali A1-06).
- **Akibat:** register kas/voucher ≠ GL; reimburse dibayar ganda (titik sambung A3/HR).
- **Perbaikan konkret:** semua transisi `update_one({"id", "status": <lama>}, ...)` + cek `modified_count`; index unik parsial `cash_vouchers(source.id)` untuk status aktif.
- **Tes:** approve‖void paralel → satu menang, keadaan konsisten.
- **Terkait:** A1-06, A1-11.

### A1-15 · Sedang · Tidak ada pemisahan tugas pada dokumen kas/jurnal
- **Pendekatan:** P8 (kontrol internal).
- **Bukti:** `services/cash_bank_service.py:226-228` `post_now` membolehkan pembuat sekaligus memposting; `:279-285` approve tidak mengecek `created_by`; `services/rbac_sync.py:29-30` FINANCE_STAFF punya `finance.voucher.create` + `finance.voucher.approve`; credit note `services/credit_note_service.py:405-409` sama; JE manual langsung `posted` tanpa persetujuan (`services/_finance/journals.py:178-188`); payment run confirm & post dengan izin yang sama (`routers/payment_runs.py:67-87`); PR mingguan `services/payment_request_service.py:169-206`. Pembanding baik: mesin approval Payment `services/_approval/runtime.py:57-63` (SoD).
- **Verifikasi:** TK.
- **Akibat:** satu orang bisa membuat & mengeluarkan kas/merekayasa jurnal tanpa pemeriksa.
- **Perbaikan konkret:** wajibkan approver ≠ pembuat untuk voucher/CN/run (kecuali di bawah ambang yang dikonfigurasi), JE manual di atas ambang lewat approval engine.
- **Terkait:** A1-16.

### A1-16 · Sedang · JE manual lemah & auto-reverse setengah jadi
- **Pendekatan:** P5, P9 (FIN-09/11 hanya di jalur otomatis).
- **Bukti:** `services/_finance/journals.py:120-123` keseimbangan float dengan toleransi 0,01 (jalur otomatis memakai sen integer); `:163-164` hanya menolak `deleted_at`/`is_postable False` — akun `active: False` lolos, padahal `_post_journal` menolaknya (`services/_journal/_common.py:88`); tidak ada `audit_log` di `post_manual_journal`/`reverse_journal` (`:114-247`); `source_id=None` → tanpa idempotensi. Auto-reverse: insert `:188` sebelum pembalik `:201-207`; pembalik bertanggal +1 bulan dari `entry_date` ditolak `normalize_entry_date` bila > 1 bulan ke depan (`_common.py:44,60`) → JE asli tersimpan tanpa pembalik dan API mengembalikan galat. Jurnal berulang `services/recurring_journal_service.py:193-203`: galat sesudah insert → klaim jadwal dikembalikan → dijalankan ulang → JE ganda. Reverse paralel → `DuplicateKeyError` (index `je_source_unique_partial`, `core/db.py:375-384`) → 500 (pembalik ganda tercegah).
- **Verifikasi:** TK.
- **Akibat:** akrual yang seharusnya dibalik tetap menempel; duplikat jurnal berulang; posting ke akun nonaktif; tidak ada jejak siapa membalik/alasan selain di dokumen.
- **Perbaikan konkret:** validasi pembalik sebelum insert (atau insert keduanya dalam satu langkah ter-kompensasi); `_post_journal` sebagai satu-satunya pintu (dengan `source_type="manual"`, `source_id=client_ref`); audit_log.
- **Tes:** entry 1 bulan ke depan + auto_reverse → ditolak tanpa JE tersimpan.
- **Terkait:** A1-15, A1-13.

### A1-17 · Sedang · Tax settlement tidak diulang setelah reopen periode
- **Pendekatan:** P5, P9 (FIN-32 belum).
- **Bukti:** `services/_period/tax_settlement.py:67-72` idempoten per `reference_key=tax_settlement_{period}`; `services/_period/transitions.py:88-92` reopen tidak membalik settlement; close ulang memakai JE lama. Tanggal JE `{period}-28` (`:113`). Log `exp1.py`: "Tax settlement JE generated: None" (`transitions.py:74` membaca `je_number` yang tidak ada di hasil).
- **Verifikasi:** TK.
- **Akibat:** PPN keluaran/masukan yang diposting setelah reopen tetap di 2110/1160 dan tidak dipindah ke utang PPN periode itu.
- **Perbaikan konkret:** reopen membalik settlement (atau close menghitung selisih dan memposting JE penyesuaian bernomor versi).
- **Terkait:** A1-01, A1-25.

### A1-18 · Sedang · Laporan & tampilan AR/AP tidak konsisten dengan data tulis
- **Pendekatan:** P2, P6, P9 (FIN-24 belum).
- **Bukti:** `services/_ar/invoice.py:131,144` status "overdue" ditimpa untuk semua status selain `paid/cancelled` (draft, written_off, credited ikut; DE `exp2.py` E4b); `services/_ar/aging.py:18,70` aging mengecualikan `paid/cancelled/credited` saja → draft (outstanding = total, `models/ar.py`) masuk aging; `:134-158` rekonsiliasi AR: saldo awal = outstanding **saat ini** sehingga penerimaan periode dikurangi dua kali, tanpa pembanding GL. `models/ar.py:135` `total_outstanding: 0.0` tidak pernah diperbarui, tetapi ditampilkan `frontend/.../ARInvoiceList/index.jsx:343-345`; filter `status=overdue` (`:37,:66-68`) dikirim ke backend yang tidak pernah menyimpan status itu → daftar kosong; KPI dari 100 baris pertama (`:66`). AP aging `services/_finance/ap.py:20-24` hari ini UTC; `as_of` hanya menggeser bucket, bukan saldo per tanggal.
- **Verifikasi:** DE (overdue) / TK.
- **Akibat:** piutang dilebihkan oleh draft; laporan rekonsiliasi AR tidak bisa dipakai menutup buku; layar pelanggan menunjukkan outstanding 0.
- **Perbaikan konkret:** satu fungsi status tampilan (`display_status`) hanya untuk `sent/partial`; aging & rekonsiliasi `status ∈ {sent, partial}` + saldo per tanggal dari JE/receipt; agregasi outstanding per pelanggan; filter overdue = `due_date < today ∧ status ∈ {sent,partial}` di backend.
- **Terkait:** A1-05, A1-09, A1-20.

### A1-19 · Sedang · Klasifikasi COA bebas; laporan memakai aturan berbeda
- **Pendekatan:** P1, P2, P8.
- **Bukti:** `routers/master.py:180-210` `create_entity` menyimpan payload COA apa adanya (`type`/`normal_balance` tanpa enum); `services/balance_sheet_service.py:64,79` neraca hanya `asset/liability/equity` dan laba berjalan hanya `revenue/cogs/expense`; `services/_finance/reports.py:17-27` P&L memakai pencocokan substring `category or type`; profit walk mengenal `opex/other_expense`. `services/cashflow_service.py:23-51,160` peta sumber arus kas tanpa `cash_voucher`, `fund_transfer`, `credit_note`, aturan bank → semua "Lainnya"; `:150` `to_list(20000)` memotong diam-diam. Neraca `as_of` default `datetime.now()` (`:31`). Snapshot demo: tipe COA masih dalam himpunan standar (tidak ada akun yang hilang saat ini).
- **Verifikasi:** TK.
- **Akibat:** satu akun bertipe di luar himpunan (mis. `other_income`) muncul di P&L tetapi hilang dari neraca → neraca tidak seimbang; arus kas (PSAK 207) salah klasifikasi untuk modul Kas & Bank baru.
- **Perbaikan konkret:** enum `type` + `normal_balance` turunan; satu fungsi klasifikasi dipakai BS/P&L/arus kas/profit walk; peta arus kas berbasis akun lawan, bukan source_type.
- **Terkait:** A1-21.

### A1-20 · Sedang · Cek tutup buku tidak menguji subledger vs GL
- **Pendekatan:** P5, P8.
- **Bukti:** `services/_period/checks.py:35,51` hanya dua blocker (sales submitted, TB seimbang); cek lain non-blocker dan tidak ada AR/AP/aset/kas vs GL maupun status rekonsiliasi bank; `services/ai_finance/close.py:86-89` menghitung JE `source_type ∈ {depreciation, asset_depreciation}` (penulis memakai `fixed_asset_dep`) dan aset `status ∈ {active, None}`.
- **Verifikasi:** TK.
- **Akibat:** A1-04/05/06/09 lolos tutup buku tanpa peringatan; checklist AI selalu menyatakan penyusutan belum dijalankan (alarm palsu → diabaikan).
- **Perbaikan konkret:** cek blocker "subledger = kontrol" (AR 1201, AP 2101, aset/akumulasi, kas) dan "rekonsiliasi bank committed"; perbaiki source_type.
- **Terkait:** A1-04, A1-18.

### A1-21 · Sedang · Angka keuangan di dashboard executive/owner
- **Pendekatan:** P2, P7, P9 (FIN-23 sebagian).
- **Bukti:** `services/executive_service.py:53,202,297` `today` = tanggal UTC (00:00–07:00 WIB menampilkan hari sebelumnya); pendapatan = `grand_total` (`:85,113,127,236,331`) yang memuat pajak & service charge; `services/owner_digest_service.py:133-137` agregat MTD tanpa `deleted_at` (data harian kemarin sudah benar); kas digest dari `cash_accounts` manual (bukan GL); `services/profit_walk_service.py:31` UTC.
- **Verifikasi:** TK.
- **Akibat:** "pendapatan" di dashboard > pendapatan di Laba Rugi (PB1/PPN & service charge adalah liabilitas); MTD memuat penjualan yang sudah dihapus.
- **Standar:** PSAK 115 (pendapatan tidak termasuk pajak yang dipungut untuk pihak ketiga) — perlu dikonfirmasi ke konsultan untuk service charge.
- **Perbaikan konkret:** `today_local()`; pendapatan = net (revenue_buckets) atau dari GL; `deleted_at: None` di MTD.
- **Terkait:** A1-19.

### A1-22 · Sedang · e-Bupot terbatas dan nomor tidak persisten
- **Pendekatan:** P4, P8.
- **Bukti:** `services/ebupot_service.py:57` hanya `wh_type=pph23` (PPh 4(2) yang dipotong lewat payment tidak dilaporkan); `:74,112` nomor bukti potong dari urutan iterasi bila belum ada dan tidak disimpan; `:88` tanggal = `created_at` UTC; kode objek `:26-34` `23-100-xx` (Unifikasi/Coretax memakai kode `24-1xx-xx` — perlu dikonfirmasi ke konsultan).
- **Verifikasi:** TK.
- **Akibat:** bukti potong berbeda nomor antar-ekspor; PPh 4(2) tidak terlapor.
- **Perbaikan konkret:** dokumen bukti potong persisten (nomor unik), cakup 4(2), tanggal = tanggal bayar.
- **Terkait:** A1-07, A1-03.

### A1-23 · Sedang · Nomor bisnis tanpa index unik
- **Pendekatan:** P4.
- **Bukti:** `services/_ar/invoice.py:36` `invoice_no` dari klien diterima apa adanya, counter `:17-28` per tahun UTC; tidak ada index unik `ar_invoices.invoice_no` (`core/db.py:212-217` hanya `doc_no`); `services/fixed_asset_service.py:27-30` `asset_code` = count+1 (bentrok setelah hapus/paralel); `depreciation_entries (asset_id, period)` tanpa unik (DE `exp5.py`: 2 entri); `cash_vouchers.source.id` tanpa unik; `models/payment_request.py:85-90` nomor PR = `PR-YYMM-HHMMSS` → dua PR dengan jam:menit:detik sama dalam satu bulan → `DuplicateKeyError` (index unik `doc_no`) → 500.
- **Verifikasi:** DE (penyusutan) / TK.
- **Perbaikan konkret:** index unik parsial untuk tiap nomor bisnis + `next_doc_no`; validasi `invoice_no` unik bila diisi manual.
- **Terkait:** A1-04, A1-14, A1-24.

### A1-24 · Sedang · Dua skema dokumen dalam koleksi `payment_requests`
- **Pendekatan:** P1.
- **Bukti:** `services/payment_request_service.py:24-80` (PR mingguan: `items[]`, `doc_no PR-…`, status draft/submitted/approved/paid) dan `services/payment_service.py:118-198` (PAY: `amount`, `gl_debit_id`, `payee_*`) menulis ke koleksi yang sama (`core/collections.py:127`); `list_payments` (`payment_service.py:51-73`) tanpa diskriminator; payment run hanya mengecek status (`payment_runs.py:143-150`) → PR mingguan `approved` lolos validasi lalu gagal di JE; `mark_payment_request_paid` (`:251-265`) menandai "paid" tanpa JE/AP. UI sudah mengalihkan rute (`frontend/src/portals/finance/FinancePortal.jsx:65-66`), API & agen AI masih aktif.
- **Verifikasi:** TK.
- **Perbaikan konkret:** pindahkan PR mingguan ke koleksi sendiri atau pensiunkan endpoint; tambahkan `kind` + filter.
- **Terkait:** A1-23.

### A1-25 · Sedang · PPN AR 12 % × DPP penuh; tarif tidak satu sumber
- **Pendekatan:** P8 (FIN-19).
- **Bukti:** `services/_ar/invoice.py:41-50` `ppn = dpp × get_ppn_rate()` (default 0,12, `core/constants.py:20`); seed produksi memuat tax code `PPN-11`; e-Faktur menulis tarif "12" keras (`efaktur_service.py:260`).
- **Verifikasi:** TK — **perlu dikonfirmasi ke konsultan pajak** (PMK 131/2024: untuk barang/jasa non-mewah PPN = 12 % × DPP nilai lain 11/12).
- **Akibat:** bila ketentuan DPP nilai lain berlaku, PPN terutang & faktur berbeda dari perhitungan.
- **Perbaikan konkret:** parameter `dpp_nilai_lain` (11/12) di satu fungsi perhitungan PPN yang dipakai AR, credit note, e-Faktur.
- **Terkait:** A1-08.

### A1-26 · Rendah · Validasi input lemah
- **Bukti:** `services/_ar/invoice.py:44-50` qty/harga/diskon negatif diterima (DE `exp2.py` E5: draft total negatif tersimpan; `send` ditolak oleh validasi `_post_journal`); `invoice_date` tidak dinormalisasi (`:37`); `payment_service.py:162-167` `wh_type`/`wh_coa_id` bebas. **Verifikasi:** DE/TK. **Perbaikan:** `require_fields` + validasi tanda & enum.

### A1-27 · Rendah · Tanggal default UTC/server-local
- **Bukti:** `services/credit_note_service.py:235`, `services/cash_bank_service.py:196,367` (tanggal default UTC); `services/balance_sheet_service.py:31` `datetime.now()`; `services/_finance/ap.py:22-24`; `services/_ar/invoice.py:19` (tahun nomor invoice); `services/ebupot_service.py:88`; `services/profit_walk_service.py:31`. **Akibat:** dokumen dibuat 00:00–07:00 WIB tercatat di hari/bulan sebelumnya. **Perbaikan:** `core.clock.today_local()`. **Verifikasi:** TK.

### A1-28 · Rendah · Model/enum basi
- **Bukti:** `models/journal.py:30` status `draft/posted/reversed` padahal yang ditulis `void` + flag `reversed`; `:47` status periode `closing` tidak pernah ditulis. **Verifikasi:** TK.

### A1-29 · Rendah · `GET /api/finance/journals/{je_id}` tanpa lingkup outlet
- **Bukti:** `routers/finance.py:61-66` membaca per id tanpa `LedgerScope`; risiko kecil karena peran outlet tidak punya izin `finance.*` (`seed/seed_demo.py:162-185`). **Verifikasi:** TK.

### A1-30 · Rendah · QRIS/kartu bertautan rekening dibukukan ke bank bruto
- **Bukti:** `services/_journal/_common.py:230-238` cabang `bank_account_id` dicek sebelum tipe `qris/card` → payment method QRIS/kartu yang ditautkan rekening (seed demo) langsung ke bank bruto, bukan `cards_receivable`; seed produksi `bank_account_id: None` (aman). **Akibat:** selisih MDR & waktu settlement muncul sebagai selisih rekonsiliasi. **Verifikasi:** TK.

### A1-31 · Rendah (dugaan) · Race reset nomor seri di pergantian bulan
- **Bukti:** `utils/number_series.py:36-44` dua pemanggil bersamaan di batas bulan: cabang `reset_key $ne key` bisa mengembalikan counter ke 1 setelah pemanggil lain menaikkannya → nomor ganda → `DuplicateKeyError` 500 (index unik `doc_no`); nomor memakai bulan pembuatan, bukan tanggal dokumen. **Verifikasi:** DG.

### A1-32 · Rendah · Kompensasi men-soft-void JE terposting
- **Bukti:** `services/_finance/payment_runs.py:438-440`, `services/procurement_service.py:591` `status void + deleted_at` atas JE yang sudah posted (dalam kompensasi kegagalan). JE hilang dari laporan tanpa pembalik. **Akibat:** jejak audit lemah (nomor JE terlompati). **Verifikasi:** TK.

### A1-33 · Rendah · Duplikat invoice vendor hanya dicek aplikasi
- **Bukti:** `services/procurement_service.py:396-399` (titik sambung A2: GR → AP). **Verifikasi:** TK.

---

## 4. Status perbaikan lama (P9)

| Kode | Status @ e89753d | Bukti |
|---|---|---|
| FIN-01 AR receipt ganda | Sebagian ✓ (klaim atomik), sisa A1-11 | `_ar/receipt.py:62-70` |
| FIN-03 payment run ganda | ✓ klaim CAS, kecuali id ganda (A1-02) | `payment_runs.py:313-316` |
| FIN-04 validasi GR link | ✓ | `payment_service.py:212-236` |
| FIN-05 edit invoice terposting | ✓ | `_ar/invoice.py:174-177` |
| FIN-06 kontra-pendapatan P&L | ✓ | `_finance/reports.py` |
| FIN-07 aset tetap ↔ GL | ✗ (A1-04) — label "FIN-07" di `ap_settlement.py:11` merujuk hal lain | |
| FIN-08 write-off tanpa JE | ✗ (A1-05) | |
| FIN-09 sen integer | ✓ jalur otomatis; ✗ JE manual (A1-16) | `_common.py:116-159` |
| FIN-10 tanggal/periode tak valid | ✓ | `_common.py:47-62`, `guards.py:35-42` |
| FIN-11 akun postable/aktif | ✓ jalur otomatis; ✗ JE manual (A1-16) | `_common.py:75-90` |
| FIN-18 e-Faktur hanya PPN | ✓ PB1 dikecualikan; ✗ AR ber-PPN terlewat (A1-08) | |
| FIN-19 DPP 11/12 | ✗ perlu konsultan (A1-25) | |
| FIN-21 WHT tanpa COA | ✗ (A1-07) | |
| FIN-22 / FIN-28 idempotensi source | ✓ index unik parsial | `core/db.py:375-384` |
| FIN-23 owner digest | Sebagian ✓ (kemarin), MTD ✗ (A1-21) | |
| FIN-24 aging as_of | ✗ (A1-18) | |
| FIN-31 bank recon target ganda | ✗ (A1-12) | |
| FIN-32 settlement setelah reopen | ✗ (A1-17) | |
| FIN-33 nomor invoice per tahun UTC | ✗ (A1-23/A1-27) | |

Klaim commit `4b9dba1` (FIN-01/03/04/05/06/09/10/11/22/28) sesuai kode, dengan batas yang disebut di atas.

## 5. Diperiksa dan ternyata baik

- `_post_journal`: sen integer & penyerapan pembulatan, akun ada/postable/aktif, `normalize_entry_date`, idempotensi + `DuplicateKeyError` ditangani, audit_log (`services/_journal/_common.py:92-203`).
- Index unik `je_source_unique_partial`, `accounting_periods.period`, `doc_no` 19 koleksi (`core/db.py:212-217,375-391`); pembalik ganda tercegah index (`source_type=reversal`).
- Klaim atomik `mark_paid` Payment (`payment_service.py:365`) dan klaim run (`payment_runs.py:313-316`); `apply_gr_payment` atomik, idempoten per payment_id, tolak overpayment (`ap_settlement.py:9-42`).
- Mesin approval Payment punya SoD (pembuat ≠ approver, approver beda per step) (`_approval/runtime.py:57-63`).
- Edit invoice AR terkunci setelah JE (`_ar/invoice.py:174-177`); kirim invoice total negatif ditolak `_post_journal` (E5).
- P&L memperlakukan kontra-pendapatan benar (FIN-06); profit walk OPEX = opex + expense + other_expense.
- Penjualan harian → jurnal: PB1 ke `pb1_payable` (2116), PPN ke output VAT, service charge ke liabilitas, metode bayar tak dikenal → JE tidak seimbang → ditolak (terlihat) (`_journal/outlet.py:10-97`); e-Faktur mengecualikan outlet PB1.
- Jurnal berulang: klaim jadwal CAS (`recurring_journal_service.py:186-190`).
- Voucher kas & transfer dana idempoten lewat `source_type/source_id` ke `_post_journal`; void posted memakai pembalik.
- Credit note `void` membalik JE (bukan hapus) dan mengembalikan saldo.
- Registri: koleksi keuangan tanpa `retention` (tidak dihapus job retensi).
- Peran outlet tidak punya izin `finance.*`; JE manual mengecek `enforce_outlet_scope` untuk `outlet_id` (`journals.py:136-142`).
- Dedupe struk AI (`image_hash`) sebelum JE manual (`journals.py:143-150`, `ai_finance/receipts.py`).
- COA dengan posting: `type/normal_balance/category` dibekukan & tidak bisa dihapus (`routers/master.py:244-269`).
- AR receipt paralel (4 variasi) tetap konsisten di harness (E2/E2b).

## 6. Titik sambung lintas domain (dicatat singkat)

- A2: GR → AP (`procurement_service.py:568`, kompensasi `:586-592`), duplikat invoice vendor (A1-33).
- A3: Data Management (A1-10), reimburse HR → voucher (A1-14), approval engine.
- B (profil empiris): perlu hitung di produksi — aset tanpa COA, `depreciation_entries` tanpa `je_id`, invoice `written_off` tanpa JE, payment `wh_amount>0` tanpa `wh_coa_id`, `ap_ledgers` `gr_id=None` dengan saldo > 0, bulan tanpa dokumen periode sebelum periode closed terakhir.
