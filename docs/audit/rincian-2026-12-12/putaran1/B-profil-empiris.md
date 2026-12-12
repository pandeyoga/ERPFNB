# Audit B — Profil Empiris Data (putaran 1)

Commit yang diaudit: `e89753d` · Tanggal: 2026-12-12 · DB uji: `audit_profil` (mongomock in-process, di-drop otomatis)
Skrip & keluaran mentah: `KERJA/putaran1/B/` (KERJA = `KERJA`)

## Ringkasan untuk pemilik

Data demo dan jalur API diuji langsung. Datanya diisi seed asli, lalu ditulis lewat endpoint sungguhan dengan 9 peran,
format tanggal/telepon/uang yang beragam, dan klik ganda bersamaan.

**Yang sehat:**
- Pembukuan inti stabil: jurnal selalu seimbang, saldo hutang sama dengan buku besar, dan boot ulang tidak mengubah data.
- Sebagian besar jalur bayar/validasi tahan klik ganda.
- Backup/pulihkan menghasilkan data yang identik byte per byte.

**Masalah yang terbukti dengan data (bukan dugaan):**
1. **Write-off piutang tidak pernah dijurnal** dengan konfigurasi bawaan. Endpoint menjawab "sukses", invoice menjadi
   0, tetapi buku besar tetap mencatat piutang. Kegagalan jurnal apa pun ditelan, termasuk periode tertutup. Bila
   receipt dan write-off jalan bersamaan, piutang dikredit dua kali.
2. **Voucher bisa ditukar dua kali** bila dua kasir memprosesnya hampir bersamaan. Kedua penukaran sukses, tetapi hanya
   satu yang tercatat di jurnal.
3. **Invoice supplier yang sama bisa diterima dua kali** sehingga hutang ganda tercatat. Ini terjadi lewat dua PO
   berbeda yang diproses bersamaan, atau cukup dengan mengetik nomornya beda huruf/spasi.
4. Nilai stok di laporan memakai **harga beli terakhir**, sehingga tidak pernah cocok dengan buku besar. Laporan AI juga
   mengabaikan penerimaan barang asli, dan "rekonsiliasi AR" bawaan sebenarnya tidak membandingkan dengan buku besar.
5. Beberapa form menyimpan tanggal "31/12/2026" atau jam UTC apa adanya. Akibatnya periode menjadi "31/12/2", tanggal
   bisa bergeser satu hari, dan dokumen hilang dari laporan per periode.

**Hitungan temuan:** Kritis 0 · Tinggi 3 · Sedang 11 · Rendah 5. Ada 7 eksperimen; 6 di antaranya membuktikan masalah.

---

## 1. Metode

| Langkah | Apa yang dilakukan | Skrip | Keluaran |
|---|---|---|---|
| 1 Seed & idempotensi | Seed asli 20 modul (`boot.run_seeds`) → state A. Boot ulang lifespan → B. Seed kedua di atas data yang ada → C (C0 = sebelum). Seed bersih di proses baru → D | `s1_seed_idem.py`, `compare_states.py` | `state_*.pkl`, `cmp_A_vs_B_reboot.json`, `cmp_C0_vs_C_seed2.json` |
| 2 Alur API per peran | 235 panggilan httpx→FastAPI asli (snapshot seed HEAD), 12 alur a–j. Peran: admin, finance, procurement, executive, hr.manager, hr.officer, cfs.manager, rst.manager, cfs.area, anonim. Variasi format: `31/12/2026`, `+07:00`, `Z` (00:30 WIB), telepon `08…`/`+62…`/spasi, email huruf besar, `1250000.75`, angka sebagai string | `s2_flows.py` | `state_E_api.pkl`, `flows_log.json` |
| 3 Profiler | Per koleksi: path field, tipe, multi-tipe, null/"", format tanggal, identitas (id/doc_no/kunci bisnis vs `index_information()`), scope, referensi `*_id` + polimorfik, uang | `profile_db.py`, `diff_profiles.py` | `profile_{A_fresh,B_reboot,C_seed2,D_clean,E_api}.json`, `diff_A_vs_E.json` |
| 4 Cek domain | Keseimbangan JE & TB (sen), JE ganda per sumber, AP/AR subledger vs GL, persediaan vs GL, daily sales vs JE, status turunan, normalisasi telepon/email, drift denormalisasi, enum | `checks_db.py` | `checks_{A_fresh,D_clean,E_api}.json` |
| 5 Validator bawaan & round-trip | Ekspor→Impor Data Management, backup→pulihkan `backup_service`, `_anomaly.scan_all`, AI Auditor (non-LLM), `ai_finance.reconcile.inventory_vs_gl`, `_ar.reconciliation_report`, `scripts/schema_diagnose.collect()` diarahkan ke DB harness | `s3_experiments.py` (E5/E6), `s4_checkers.py` | `s3_experiments.json`, `checkers_{A_fresh,E_api}.json`, `checkers_*_schema_diagnose.md` |
| 6 Eksperimen | E1 race (+E1f, E1g), E2 write-off, E3 regex KDO, E4 jenis mutasi, E5 ekspor/impor, E6 backup/pulihkan | `s3_experiments.py`, `s3b_experiments.py`, `s3c_voucher_race.py` | `s3_experiments.json`, `s3b_experiments.json`, `s3b_experiments_E2.json`, `s3c_voucher_race.json` |
| 7 Seed bersih | Proses baru, seed tanpa alur API → D, lalu profil + cek ulang. Tujuannya memisahkan anomali bawaan seed dari anomali tulisan API | `s1_seed_idem.py clean` | `profile_D_clean.json`, `checks_D_clean.json` |

Konkurensi: harness `yield_ops=True` menyisipkan `await asyncio.sleep(0)` per operasi DB, meniru round-trip jaringan.
Ini dijalankan di satu event loop, sama seperti produksi yang memakai 1 worker uvicorn. Request bersamaan dikirim dengan
`asyncio.gather` dari dua klien yang login terpisah.

## 2. Cakupan data

| State | Koleksi | Berisi | Kosong | Dokumen | INDEX_FAILURES |
|---|---|---|---|---|---|
| A seed segar | 145 | 53 | 92 | 7.451 | 0 |
| D seed bersih (proses baru) | 145 | 53 | 92 | 7.451 | 0 |
| E snapshot + alur API | 145 | 71 | 74 | 7.741 | 0 |

**Koleksi terbesar (A):**

| Koleksi | Dokumen |
|---|---|
| `loyalty_transactions` | 3.755 |
| `audit_log` | 917 |
| `journal_entries` | 909 |
| `daily_sales` | 420 |
| `customers` | 250 |
| `inventory_movements` | 242 |

**Seed segar:** ±155 detik (`seed_crm_demo` ±115 detik). Semua 20 modul OK.

**Diisi oleh jalur API (18 koleksi):** `adjustments`, `attachments`, `bank_recon_sessions`, `cash_vouchers`,
`credit_notes`, `fund_transfers`, `import_batches`, `notification_queue`, `notifications`, `opname_sessions`,
`overtime_requests`, `payment_requests`, `payment_runs`, `refresh_tokens`, `reimbursements`,
`vendor_item_price_history`, `vendor_items`, `vouchers`.

**Masih kosong setelah alur API (74).** Koleksi ini hanya bisa dinilai dari kode:

- AI: `ai_*` (16 koleksi).
- Lainnya: `approval_delegations`, `asset_events`, `bank_recon_rules`, `brand_menu_pdfs`, `budgets`,
  `categorization_rules`, `cms_workflow_history`, `content_analytics_daily`, `content_versions`, `custom_pages`,
  `daily_close_records`, `depreciation_entries`, `digest_logs`, `digest_subscriptions`, `ebupot_export_jobs`,
  `efaktur_export_jobs`, `files`, `foc_entries`, `forecast_guard_logs`, `import_recipes`, `incentive_runs`,
  `incentive_schemes`, `job_applications`, `lb_fund_ledger`, `log_entries`, `market_list_prices`,
  `market_list_quarters`, `media_library`, `menu_items`, `ocr_receipt_cache`, `payment_run_templates`,
  `price_periods`, `pricelist_analyses`, `purchase_history`, `recipes`, `recon_analyses`, `recon_rules`,
  `recurring_journals`, `redemptions`, `regions`, `report_schedule_runs`, `report_schedules`, `rfqs`,
  `sales_lines`, `sales_transactions`, `saved_reports`, `scheduler_locks`, `scheduler_runs`, `seo_settings`,
  `stock_locks` (dikosongkan setelah dipakai), `supplier_prices`, `system_configs`, `tour_analytics_events`,
  `urgent_purchases`, `user_preferences`, `wa_links`, `wa_messages`, `withholding_transactions`.

**Alur API (snapshot):** 235 panggilan, 151 sukses, sisanya ditolak (sebagian besar sengaja, untuk menguji). Total ±31
detik. Panggilan per alur:

| Alur | Panggilan |
|---|---|
| HR | 60 |
| P2P (2 varian, 2 toko) | 55 |
| periode | 26 |
| CRM | 15 |
| persediaan | 14 |
| impor | 11 |
| kas/bank | 9 |
| daily sales | 16 |
| KDO/BDO | 8 |
| CN/write-off | 8 |

---

## 3. Temuan

### B-01 · Tinggi · Write-off piutang tidak menjurnal, menelan kegagalan jurnal (termasuk periode tertutup), dan berlomba dengan receipt

- **Bukti:**
  - Kode (@ e89753d):
    - `backend/services/_ar/write_off.py:18-19`: akun `_COA_BAD_DEBT="6500"`.
    - `:55-87`: blok `try` mencari mapping `bad_debt_expense` atau COA 6500. Bila keduanya tidak ada, isinya hanya
      `logger.warning(...)`. Blok `except Exception` hanya mencatat log.
    - `:89-103`: `update_one({"id": invoice_id}, {"$set": {"status": "written_off", "outstanding": 0.0, …}})` tanpa
      kondisi status/outstanding.
  - Pencarian repo: `bad_debt_expense` hanya muncul di `write_off.py:61`. Kunci itu tidak ada di default `gl_mapping`
    (`services/gl_mapping.py`). Kode 6500 tidak ada di `COA_TREE` demo maupun `seed_production.py:29,72-82`.
  - Data alur API (`s2_flows.py`, `checks_E_api.json`):
    - Write-off INV-2026-00010 menjawab 200 dengan `je_id: null`.
    - Log server: `write_off: COA 1201 or 6500 not found — JE skipped`.
    - AR subledger 180.418.000 vs GL 1201 181.568.007,90 (selisih −1.150.007,90).
  - Eksperimen E2 (`s3b_experiments_E2.json`), setelah COA 6500 ditambahkan lewat `/api/master/chart-of-accounts`:

    | Kasus | Hasil |
    |---|---|
    | (a) periode terbuka | JE `ar_write_off` terbentuk (kontrol OK) |
    | (b) `write_off_date` di periode tertutup 2026-01 | Jawaban 200, `je_id: null`, invoice `written_off`. `PERIOD_LOCKED` tertelan. |
    | (c) receipt 300.000 + write-off bersamaan | Keduanya 200. Invoice akhir `paid` dengan `paid_amount` 300.000 **dan** `write_off_je_id` terisi. Piutang dikredit dua kali (Bank Dr + Beban piutang Dr). |
    | (d) berurutan | Benar: receipt ditolak setelah write-off |

- **Verifikasi:** DE (dua jalur: alur API + E2) + TK.
- **Akibat:**
  - Dengan konfigurasi bawaan, setiap write-off tidak masuk buku besar. Piutang di neraca terlalu besar dan beban
    piutang tak tertagih terlalu kecil, sementara pengguna melihat "sukses".
  - Write-off bertanggal periode tertutup tetap mengubah subledger.
  - Bila receipt dan write-off berbarengan, piutang dikredit dua kali.
  - Masalah ini hanya terdeteksi lewat rekonsiliasi AR vs GL manual, karena rekonsiliasi bawaan tidak membandingkan
    dengan GL (B-09).
- **Akar masalah:**
  - Teknis: `except Exception` dan cabang "COA tidak ada" tidak menggagalkan transaksi. Update tidak bersyarat.
  - Desain: akun yang dibutuhkan sebuah fitur tidak dijamin ada di default mapping (`ensure_default_accounts`).
  - Proses: FIN-08 di `docs/audit/AUDIT_REPORT_2026-10-24.md:176` menuntut write-off berjurnal tanpa `except: pass`,
    tetapi tidak ada tes kontrak yang membuat write-off lalu membandingkan GL.
- **Standar:** PSAK 71 (penurunan nilai piutang harus diakui di laporan keuangan); prinsip *completeness* pada
  pengendalian internal (COSO).
- **Kontrol ideal:** Write-off = satu unit kerja. Klaim atomik dulu
  (`find_one_and_update({id, status∈[sent,partial,overdue], outstanding>0}, {status:"writing_off"})`), lalu
  `assert_period_unlocked`, lalu JE wajib sukses. Bila JE gagal, kembalikan status dan jawab 4xx/5xx.
- **Perbaikan konkret:**
  - Tambahkan `bad_debt_expense` (COA 6xxx "Beban Penurunan Nilai Piutang") ke `gl_mapping.ensure_default_accounts` dan
    `COA_TREE`.
  - Hapus `except Exception` dan cabang `logger.warning`.
  - Gunakan klaim atomik yang sama seperti `_ar/receipt.py:60-66`.
  - **Perbaikan data:** cari `ar_invoices{status:"written_off", write_off_je_id:null}`, lalu posting JE susulan
    bertanggal `write_off_date`. Bila periodenya sudah tertutup, posting di periode terbuka dengan keterangan koreksi.
- **Tes yang membuktikan perbaikan:**
  - Tes kontrak: buat invoice lewat `create_invoice(auto_post)`, lalu `write_off_invoice`. Pastikan JE `ar_write_off`
    ada dan saldo GL 1201 turun sebesar outstanding.
  - Variasi periode tertutup harus ditolak 409.
  - `asyncio.gather(receipt, write_off)`: tepat satu yang sukses.
- **Terkait:** B-09, B-07.

### B-02 · Tinggi · Voucher bisa di-redeem dua kali bersamaan; hanya satu yang dijurnal

- **Bukti:**
  - `backend/services/_hr/voucher.py:107-139`: `find_one({"code"})`, lalu cek `status != "issued"` di memori, lalu
    `update_one({"id": v["id"]}, {"$set": {"status": "redeemed", …}})` tanpa kondisi `status:"issued"`.
  - Eksperimen E1g (`s3c_voucher_race.py` → `s3c_voucher_race.json`). Voucher 50.000 diterbitkan, lalu dua
    `POST /api/hr/vouchers/{code}/redeem` dikirim bersamaan:
    - Keduanya **200**.
    - `journal_entries{source_type:"voucher_redeem"}` = 1 (indeks unik sumber menahan JE kedua).
    - `audit_log` redeem = 2.
    - `redeemed_ref` akhir = "KASIR-2". Ref kasir pertama tertimpa.
    - Redeem ketiga yang berurutan ditolak 400 (kontrol).
- **Verifikasi:** DE.
- **Akibat:** Nilai voucher diberikan dua kali, tetapi buku besar hanya mencatat sekali dan dokumen menunjukkan satu
  penukaran. Kerugian tidak terlihat di laporan.
- **Akar masalah:** Baca→cek→tulis tanpa klaim atomik (teknis). Status dokumen bernilai uang tidak dijaga oleh kondisi
  di query (desain). Pola klaim atomik sudah dipakai di receipt AR, mark-paid, dan validasi daily sales, tetapi belum
  disapu ke modul lain (proses).
- **Kontrol ideal:** `find_one_and_update({"code": code, "status": "issued", "deleted_at": None}, {"$set": {"status": "redeemed", …}})`.
  Hasil `None` berarti 409.
- **Perbaikan konkret:** Ganti `update_one` di `:128` dengan update bersyarat di atas. Pindahkan cek kedaluwarsa ke
  filter.
  - **Perbaikan data:** bandingkan `audit_log{entity_type:"voucher", action:"redeem"}` per `entity_id` (lebih dari 1 =
    penukaran ganda).
- **Tes yang membuktikan perbaikan:** `asyncio.gather` dua redeem (dengan `yield_ops`) harus menghasilkan satu 200 dan
  satu 409, serta satu entri audit.
- **Terkait:** B-03 (pola sama).

### B-03 · Tinggi · Invoice supplier yang sama bisa diterima dua kali (hutang ganda): kunci per PO saja + cek nomor exact-match

- **Bukti:**
  - Kode:
    - `backend/services/procurement_service.py:365-372`: `stock_lock` hanya pada `po_id`.
    - `:396-399`: cek duplikat dengan `inv_no.strip()`, lalu `find_one({"vendor_id", "invoice_no": inv_no, "status": "posted"})`.
      Ini baca→tulis yang peka huruf besar/kecil dan spasi dalam.
    - Tidak ada indeks unik `(vendor_id, invoice_no)` (`profile_E_api.json` → `goods_receipts.identity`).
  - Eksperimen E1f (`s3b_experiments.json`):

    | Kasus | Hasil |
    |---|---|
    | Dua GR bersamaan untuk **PO berbeda**, vendor & invoice `INV-DUP-XPO` sama | Keduanya **200** → 2 GR posted, 2 `ap_ledgers`, 2 JE, hutang 200.000 untuk satu invoice |
    | Berurutan | Ditolak (kontrol) |
    | Berurutan dengan nomor `" inv-dup-seq "` | **Diterima**. Tersimpan `"INV-DUP-SEQ"` dan `" inv-dup-seq "` |

  - Sebaliknya, AI Auditor `services/ai_audit/auditor.py:64-71` menormalkan nomor
    (`re.sub(r"[^a-z0-9]", "", no.lower())`). Jadi aturan "invoice sama" berbeda antara jalur tulis dan pendeteksi.
- **Verifikasi:** DE + TK.
- **Akibat:** Hutang ganda yang bisa ikut payment run sehingga supplier dibayar dua kali. Ini hanya tertangkap bila AI
  Auditor dijalankan dan ditindaklanjuti sebelum pembayaran.
- **Akar masalah:** Cek keunikan di aplikasi tanpa indeks unik. Normalisasi nomor tidak dipusatkan ("satu aturan, satu
  fungsi" dilanggar).
- **Standar:** Kontrol *duplicate payment prevention* AP (three-way match).
- **Kontrol ideal:** Field `invoice_no_key` = nomor yang dinormalkan, ditambah indeks unik parsial
  `(vendor_id, invoice_no_key)` dengan filter `{status:"posted", deleted_at:null}`.
- **Perbaikan konkret:**
  - Fungsi `normalize_doc_no()` bersama dipakai oleh `post_gr` dan AI Auditor.
  - Indeks unik di `core/db.py` dan tangani `DuplicateKeyError` sebagai 409.
  - **Perbaikan data:** jalankan `_dup_invoices`; batalkan salah satu GR/ap_ledger yang ganda sebelum dibayar.
- **Tes yang membuktikan perbaikan:** E1f harus menghasilkan satu 200 + satu 409. Nomor dengan spasi/huruf kecil
  harus ditolak.
- **Terkait:** B-14 (vendor ganda melemahkan kunci vendor_id).

### B-04 · Sedang · Nilai "kartu stok" memakai harga beli terakhir × qty, tidak bisa direkonsiliasi dengan GL

- **Bukti:**
  - `backend/services/inventory_service.py:99-134`:
    `"last_unit_cost": {"$last": "$unit_cost"}` dan `"total_value": round(qty * last_unit_cost, 2)`.
  - Dipakai oleh halaman stok (`routers/inventory.py:21`), drilldown eksekutif (`_exec_drilldown/outlet_drilldown.py:77`),
    dan rekonsiliasi bawaan (`ai_finance/reconcile.py:292-295`).
  - Data E (setelah satu GR 1,5 unit @1.250.000,75): "Bawang Putih" di toko cfs punya qty 42,5. Nilai last-cost
    53.125.031,88 vs nilai transaksi (Σ `total_value` mutasi) 3.396.366,12. Satu baris GR menaikkan nilai kartu stok
    toko ±49,7 jt, sementara GL hanya naik 1,9 jt.
  - Rekonsiliasi bawaan `inventory_vs_gl` (`checkers_E_api.json`): total kartu stok 221.947.128 (A: 124.147.221),
    padahal GL hanya bergerak +3.779.431. Cek transaksional saya (`checks_E_api.json`) menunjukkan Δ mutasi = Δ GL =
    +3.779.431,25.
- **Verifikasi:** DE + TK. Harga uji sengaja ekstrem; mekanismenya berlaku untuk setiap perubahan harga.
- **Akibat:**
  - Nilai persediaan di laporan operasional naik-turun mengikuti harga beli terakhir.
  - Rekonsiliasi bawaan selalu "selisih" sehingga selisih yang nyata tertutupi.
  - Keputusan pembelian/HPP berdasarkan nilai yang salah.
- **Akar masalah:** Ada dua metode penilaian: GL memakai biaya transaksi, laporan memakai last-cost. Tidak ada satu
  fungsi valuasi.
- **Standar:** PSAK 14 Persediaan (FIFO atau rata-rata tertimbang; *last cost* tidak diperkenankan).
- **Kontrol ideal:** Valuasi rata-rata tertimbang bergerak (moving average) disimpan per mutasi. Kartu stok = Σ
  `total_value` mutasi, sumber angka yang sama dengan JE.
- **Perbaikan konkret:** `stock_balance` menjumlahkan `total_value` (atau avg-cost yang disimpan), bukan
  `qty × $last`. **Perbaikan data:** tidak ada, karena nilainya turunan.
- **Tes yang membuktikan perbaikan:** GR dengan harga berbeda harus membuat Δ nilai kartu stok = Δ GL 1301.
- **Terkait:** B-05, B-18.

### B-05 · Sedang · GR asli menulis `movement_type: "receipt"`, konsumen AI mencari `"purchase_receive"` (hanya ada di seed)

- **Bukti:**
  - `backend/services/procurement_service.py:554` (`"movement_type": "receipt"`) vs:
    - `services/ai_domain/inventory.py:102-104` (pemakaian aktual: opname + penerimaan)
    - `:138-142` (waste vs pembelian)
    - `services/ai_finance/reconcile.py:310` (penjelasan selisih)
    - label dataset AI `services/ai/agent/datasets.py:182`
  - `purchase_receive` hanya ditulis oleh `seed/seed_transactions.py:385`.
  - Eksperimen E4 (`s3_experiments.json`): GR 1.000.000 lewat API menghasilkan mutasi `receipt`, tetapi
    `ai_domain.inventory.waste(...).ringkasan.total_pembelian` tetap 15.878.625 sebelum dan sesudah.
- **Verifikasi:** DE + TK.
- **Akibat:**
  - Di produksi, pembelian = 0 sehingga persen waste terhadap pembelian tidak terhitung atau menyesatkan.
  - "Pemakaian aktual" mengabaikan barang masuk sehingga kebocoran terlihat lebih kecil.
  - Penjelasan rekonsiliasi persediaan salah.
- **Akar masalah:** Enum `movement_type` tidak didefinisikan di satu tempat. Tes memakai data seed, bukan produsen asli
  (pola AK2 di `AUDIT_DATA_SCHEMA_2026-12-11.md`).
- **Kontrol ideal:** Konstanta enum di `inventory_service` (mis. `IN_TYPES`) diimpor oleh semua konsumen. Tes kontrak
  GR→waste.
- **Perbaikan konkret:** Ganti literal `"purchase_receive"` di 3 berkas dengan konstanta yang berisi `receipt`.
  **Perbaikan data:** seed menulis `receipt`.
- **Tes yang membuktikan perbaikan:** E4 harus membuat `total_pembelian` naik 1.000.000.
- **Terkait:** B-04.

### B-06 · Sedang · Baris KDO/BDO nama-saja dicocokkan dengan regex tanpa escape → item salah, item duplikat, atau 500

- **Bukti:**
  - `backend/services/kdo_bdo_service.py:192-194`: `{"name": {"$regex": f"^{name}$", "$options": "i"}}`.
  - `:201-219`: bila tidak cocok, item baru dibuat (`code NEW-…`, `ml_status: pending_review`).
  - Eksperimen E3 (`s3_experiments.json`):

    | Nama baris | Hasil |
    |---|---|
    | `".*"` | dipetakan ke **ITM-001 "Daging Sapi Has Dalam"** |
    | `"Ayam.*"` | dipetakan ke **ITM-002 "Ayam Fillet Dada"** |
    | `"Tepung Terigu (Segitiga Biru) 1kg"` | item baru tiap order (di E sudah 2 item kembar `NEW-1C8D581F`/`NEW-5B00D91F`) |
    | `"Kopi [promo"` | **500 INTERNAL_ERROR** |

- **Verifikasi:** DE.
- **Akibat:**
  - Order dapur bisa berubah menjadi barang lain (harga/HPP lain) tanpa peringatan; hanya nama baris yang berubah.
  - Master item tumbuh dengan item kembar.
  - Nama dengan `[` menggagalkan order.
- **Akar masalah:** Input pengguna dipakai sebagai pola. Bandingkan dengan `services/self_service.py:36` yang sudah
  memakai `re.escape`.
- **Kontrol ideal:** Pencocokan nama via kunci ternormalisasi (`name_key` = lower + spasi tunggal) dengan indeks.
- **Perbaikan konkret:** `re.escape(name.strip())`, lebih baik lagi field `name_key`. **Perbaikan data:** gabungkan
  item `created_from:"kdo_bdo_fdo"` yang namanya sama setelah normalisasi.
- **Tes yang membuktikan perbaikan:** E3: `".*"` membuat item baru (atau ditolak), dua order "(…)" memakai satu item,
  `"["` tidak 500.
- **Terkait:** B-14.

### B-07 · Sedang · Tanggal non-ISO ("31/12/2026") diterima dan disimpan mentah di banyak produsen; periode menjadi "31/12/2"

- **Bukti:**
  - Data E (`diff_A_vs_E.json` → `date_formats_new`), field yang menerima `NON_ISO_dmy`:
    - `ar_invoices.invoice_date/due_date` (2) dengan `period = "31/12/2"` (2)
    - `adjustments.adjustment_date` (ADJ-2612-0002, status submitted)
    - `leave_requests.start_date/end_date` (LR-2026-0003)
    - `purchase_requests.request_date` (PR-2612-0073)
    - `reservations.reservation_date` (publik, tanpa login)
    - `employees.join_date` (HR create)
  - Kode:
    - `services/_ar/invoice.py:36-38` (`period = invoice_date[:7]`) dan `:72-76` (gagal parse → `due_date = invoice_date`)
    - `services/_period/guards.py:60-67` (`derive_period_from_date` = `str(date)[:7]`, jadi guard periode menerima
      "31/12/2" sebagai periode yang tidak terkunci)
    - `services/inventory_service.py:435`
    - `services/leave_service.py:126-132` (gagal parse → `days_count` = 1)
  - Sebaliknya `daily_sales` (non-ISO/+07/Z ditolak) dan jurnal manual (`normalize_entry_date`) sudah ketat.
- **Verifikasi:** DE + TK.
- **Akibat:**
  - Dokumen tidak muncul di laporan/aging/rekonsiliasi per periode. Contoh: `reconciliation_report` memakai
    `invoice_date < "YYYY-MM-01"` dan `period == p`, sehingga invoice "31/12/2026" tidak pernah terhitung.
  - Pengurutan dan jatuh tempo salah.
  - Guard periode tidak mengenali tanggal tersebut. Jalur yang akhirnya membuat JE tetap tertahan oleh
    `normalize_entry_date` (ADJ non-ISO macet di submitted).
- **Akar masalah:** Validasi tanggal per modul, bukan satu tipe/validator bersama.
- **Kontrol ideal:** Satu fungsi `parse_business_date()` (ISO `YYYY-MM-DD`, tanggal WIB) dipakai semua produsen.
  Pydantic `date` di model request.
- **Perbaikan konkret:** Gunakan `normalize_entry_date` (atau versi tanpa batas masa depan) di `create_invoice`,
  `create_adjustment`, `create_leave_request`, PR, reservasi publik, master karyawan. `derive_period_from_date`
  menolak string yang bukan tanggal.
  - **Perbaikan data:** migrasi idempoten: cari field tanggal dengan regex `^\d{2}/\d{2}/\d{4}$` di koleksi di atas,
    ubah ke ISO, lalu hitung ulang `period`.
- **Tes yang membuktikan perbaikan:** Tiap endpoint di atas dengan "31/12/2026" harus menjawab 422.
- **Terkait:** B-08, B-09, B-10.

### B-08 · Sedang · Timestamp UTC ("…T17:30:00Z" = 00:30 WIB esoknya) dipotong, bukan dikonversi ke WIB; di GR disimpan mentah

- **Bukti:**
  - `services/_journal/_common.py:47-62`: `normalize_entry_date` mengambil `raw[:10]`.
  - Alur API:
    - JE manual `2026-11-30T17:30:00Z` → `entry_date 2026-11-30`, `period 2026-11` (seharusnya 2026-12-01 WIB).
    - Voucher kas `2026-11-30T17:30:00Z` → `date 2026-11-30`.
    - GR `receive_date "2026-12-11T17:30:00Z"` disimpan mentah (`procurement_service.py:390`). Nilai yang sama juga
      masuk ke `inventory_movements.movement_date` (2), `purchase_orders.order_date`, `ap_ledgers.invoice_date`, dan
      `vendor_items.*_date` (format campur dalam satu koleksi). Sementara JE GR-nya bertanggal `2026-12-11`.
  - Log server: `aurora.anomaly check_gr_live failed: unconverted data remains: T17:30:00Z`
    (`services/_anomaly/live.py:155`, `strptime(receive_date, "%Y-%m-%d")`). Deteksi anomali GR mati untuk dokumen
    itu.
- **Verifikasi:** DE + TK.
- **Akibat:**
  - Transaksi lewat tengah malam WIB yang dikirim dalam UTC jatuh ke hari/periode sebelumnya (cut-off akhir bulan).
  - Query rentang string `movement_date <= "2026-12-11"` melewatkan mutasi yang JE-nya ada.
  - Pemeriksa anomali gagal.
  - Antarmuka web mengirim `YYYY-MM-DD`, tetapi agen AI (katalog semua endpoint), Impor Cerdas, dan integrasi bisa
    mengirim timestamp.
- **Akar masalah:** Tidak ada konversi zona waktu di pintu masuk, dan tanggal bisnis tidak dibedakan dari timestamp.
- **Standar:** ISO 8601. Konvensi proyek: tanggal bisnis WIB (`core/clock`).
- **Kontrol ideal:** Bila input ber-offset, konversi ke `Asia/Jakarta` lalu ambil `.date()`. Simpan hanya
  `YYYY-MM-DD`.
- **Perbaikan konkret:** `normalize_entry_date` mem-parse `datetime.fromisoformat(raw.replace("Z","+00:00"))` lalu
  `.astimezone(WIB).date()`. `post_gr` menormalkan `receive_date`. `check_gr_live` memakai `[:10]`.
  **Perbaikan data:** normalkan field `*_date` yang memuat `T` di koleksi tersebut.
- **Tes yang membuktikan perbaikan:** JE `2026-11-30T17:30:00Z` → `entry_date 2026-12-01`. GR ber-Z tidak memicu log
  error anomali.
- **Terkait:** B-07.

### B-09 · Sedang · "AR Reconciliation" bawaan bukan rekonsiliasi: tanpa GL, memakai saldo hari ini, menghitung draft, mengabaikan nota kredit & write-off

- **Bukti:**
  - `backend/services/_ar/aging.py:130-162`, endpoint `GET /api/ar/reconciliation`:
    - `opening` = Σ `outstanding` **saat ini** dari invoice dengan `invoice_date < periode` (termasuk `draft`).
    - `invoiced` = Σ `total_amount` per `period` (termasuk draft).
    - `closing = opening + invoiced − receipts`.
    - Tidak ada GL, CN, maupun write-off.
  - Hasil `checkers_E_api.json`, periode 2026-12. Tiga angka berbeda untuk satu hal:

    | Sumber | Nilai |
    |---|---|
    | closing laporan bawaan | 181.821.008,40 |
    | subledger outstanding | 180.418.000 |
    | GL 1201 | 181.568.007,90 |

  - Selisih laporan vs subledger = 1.400.008,40 (INV-2026-00010: CN 250.000,50 + write-off 1.150.007,90) + 3.000
    (dua draft periode 2026-01).
  - Opening 2026-11 berubah dari 86.240.000 (A) menjadi 86.243.000 (E) karena draft bertanggal Januari ikut dihitung.
- **Verifikasi:** DE + TK.
- **Akibat:** Laporan bernama "rekonsiliasi" memberi rasa aman palsu. B-01 tidak tertangkap, dan saldo periode lalu
  berubah setiap kali ada pembayaran baru.
- **Akar masalah:** Laporan menghitung sendiri, bukan lewat fungsi saldo pemilik (aturan "satu angka, satu fungsi").
- **Kontrol ideal:** Rekonsiliasi = subledger as-of tanggal (dari histori receipt/CN/write-off) vs saldo GL akun
  `ar_receivable` as-of tanggal, dengan daftar selisih per dokumen.
- **Perbaikan konkret:** Bangun ulang di atas JE (`journal_entries` per `source_type`) dan
  `outstanding` historis. Kecualikan draft/cancelled. Tampilkan kolom GL dan selisih. **Perbaikan data:** tidak ada.
- **Tes yang membuktikan perbaikan:** Skenario E (CN + write-off + draft) harus menghasilkan closing = subledger.
  Write-off tanpa JE harus muncul sebagai selisih.
- **Terkait:** B-01, B-07.

### B-10 · Sedang · `invoice_no` AR dari klien tidak unik (tidak ada indeks; `ar_invoices` di luar `_DOC_NO_UNIQUE`)

- **Bukti:**
  - `services/_ar/invoice.py:36`: `invoice_no = payload.get("invoice_no") or await _next_invoice_no()`.
  - `core/db.py:212`: `_DOC_NO_UNIQUE` tanpa `ar_invoices`.
  - `profile_E_api.json`: `ar_invoices.invoice_no` `dup_values_live: 1` (INV-AUDIT-DUP ×2, keduanya diterima 200).
  - Pernah dicatat sebagai R2 di `AUDIT_DATA_SCHEMA_2026-12-11.md:150` (`invoice_no`). Index `doc_no` sudah dibuat,
    tetapi AR memakai `invoice_no`.
- **Verifikasi:** DE + TK.
- **Akibat:** Dua invoice pajak/tagihan bernomor sama ke pelanggan. Pencocokan pembayaran dan e-Faktur menjadi ambigu.
- **Akar masalah:** Field nomor dokumen AR tidak mengikuti konvensi `doc_no`.
- **Standar:** PMK e-Faktur (nomor faktur unik).
- **Kontrol ideal:** Indeks unik parsial `invoice_no` (`deleted_at:null`). Nomor manual hanya untuk migrasi, dan
  divalidasi.
- **Perbaikan konkret:** Tambahkan ke `ensure_indexes` (field `invoice_no`). Tolak `invoice_no` klien kecuali ada izin
  khusus. **Perbaikan data:** ganti nomor salah satu invoice kembar.
- **Tes yang membuktikan perbaikan:** POST kedua dengan nomor sama → 409.
- **Terkait:** B-07, B-15.

### B-11 · Sedang · Uang & qty tersimpan sebagai string; `$sum` MongoDB mengabaikan string → dasar insentif kurang

- **Bukti:**
  - `services/outlet_service.py:174` menyimpan `revenue_buckets` apa adanya (hanya `grand_total` yang di-float lewat
    `_calc_grand_total` `:394-395`).
  - Data E:
    - `daily_sales.revenue_buckets[].amount` = `"250000"` (string) pada daily sales **validated** (rst).
    - `purchase_requests.lines[].qty` = `"2"`.
    - `adjustments.lines[].qty_delta` = `"10"`.
    - `payroll_cycles.employees[].allowances` int (seed) vs array (API).
    - Ditandai juga oleh `schema_diagnose` (`checkers_E_api.json → flags.mixed_types`).
  - Konsumen: `services/_hr/incentive.py:131-134`:
    `{"$unwind": "$revenue_buckets"}, {"$group": {"total": {"$sum": "$revenue_buckets.amount"}}}`. MongoDB `$sum`
    mengabaikan nilai non-numerik (dokumentasi `$sum`).
- **Verifikasi:** DE (data tersimpan) + TK (konsumen). Agregasi tidak dijalankan di MongoDB sungguhan, karena mongomock
  ≠ semantik `$sum`.
- **Akibat:** Dasar insentif per toko/periode berkurang sebesar bucket yang berupa string, sehingga karyawan dibayar
  kurang. Laporan lain yang memakai agregasi juga ikut salah.
- **Akar masalah:** Body `dict` tanpa model/coercion. Tidak ada validator tipe uang bersama.
- **Kontrol ideal:** Model Pydantic `Decimal`/`float` untuk semua field uang/qty. Pembulatan 2 desimal di pintu masuk.
- **Perbaikan konkret:** Normalkan `revenue_buckets`, `payment_breakdown`, `lines.qty`, dan `qty_delta` di service.
  **Perbaikan data:** migrasi `$toDouble` untuk string numerik di field-field tersebut.
- **Tes yang membuktikan perbaikan:** Daily sales dengan bucket `"250000"` → tersimpan 250000.0. Insentif menghitung
  nilainya.
- **Terkait:** B-19.

### B-12 · Sedang · Cuti: `days_count` & `allow_over_quota` dikendalikan klien; tanpa `employee_id` tersimpan user id (bukan karyawan)

- **Bukti:**
  - `services/leave_service.py`:
    - `:106` `employee_id = payload.get("employee_id") or user_id`.
    - `:126-132` `days_count = float(payload.get("days_count") or …)`.
    - `:135-140` kuota dilewati bila `allow_over_quota`.
  - `routers/leave.py:60-72` hanya `current_user`.
  - Data E: LR-2026-0002 oleh cfs.manager.
    - Rentang 2026-12-01..31 dengan `days_count 0.5` dan `allow_over_quota` diterima.
    - `employee_id` = id **user**, `outlet_id null`.
  - `schema_diagnose` & `profile_E`: `leave_requests.employee_id → users` (2).
- **Verifikasi:** DE + TK.
- **Akibat:**
  - Cuti 31 hari bisa tercatat 0,5 hari sehingga sisa kuota dan potongan salah bila penyetuju tidak teliti.
  - Bypass kuota tersedia untuk semua pengguna.
  - Cuti tanpa toko tidak muncul di daftar HR yang dibatasi toko.
- **Akar masalah:** Nilai turunan dan pengecualian kebijakan diterima dari klien.
- **Kontrol ideal:** `days_count` dihitung server (hari kerja). `allow_over_quota` hanya untuk izin HR.
  `employee_id` di-resolve lewat `self_service.employee_of`, dan ditolak bila pengguna bukan karyawan.
- **Perbaikan konkret:** Abaikan `days_count`/`allow_over_quota` dari pengaju non-HR. Wajibkan karyawan yang
  terhubung. **Perbaikan data:** hitung ulang `days_count`; tautkan atau tandai cuti dengan `employee_id` ∈ users.
- **Tes yang membuktikan perbaikan:** Payload LR-2026-0002 harus 422/403 atau `days_count` = 31 hari kerja.
- **Terkait:** B-13.

### B-13 · Sedang · Tautan karyawan↔pengguna lewat email yang tidak dinormalkan & tidak unik; dua aturan pencocokan berbeda

- **Bukti:**
  - `services/self_service.py:32-37`: `employee_of` = `user_id` ATAU email regex case-insensitive, `find_one`.
  - `routers/leave.py:67`: pencocokan email **exact**.
  - `employees` tanpa indeks unik email (`profile_E_api.json`).
  - PATCH HR menyimpan `"CFS.MANAGER@FNBGROUP.ID"` apa adanya (data E). Setelah itu cfs.manager melihat slip gaji
    "Karyawan 1 (CFS)" (`GET /api/me/payslips` 200), dan lembur/kasbon atas nama karyawan itu.
  - Seed: tidak ada satu pun karyawan yang tertaut ke pengguna (A/D).
- **Verifikasi:** DE (tautan via huruf besar) + dugaan (bila dua karyawan berbagi email, `find_one` mengembalikan
  dokumen sembarang; ini tidak diuji).
- **Akibat:** Salah ketik email oleh HR dapat membuka slip gaji orang lain (data pribadi & gaji). Perilaku juga berbeda
  antar fitur (cuti menolak, slip gaji menerima).
- **Akar masalah:** Identitas ditautkan lewat atribut bebas, bukan foreign key `employees.user_id`.
- **Kontrol ideal:** `employees.user_id` (unik parsial) diisi lewat aksi "tautkan akun". Email dinormalkan lowercase.
  Satu fungsi resolusi.
- **Perbaikan konkret:** Normalkan email di master karyawan. Indeks unik `email` (lowercase, parsial). `routers/leave.py`
  memakai `employee_of`. **Perbaikan data:** lowercase semua `employees.email`; laporkan email kembar.
- **Tes yang membuktikan perbaikan:** Dua karyawan dengan email sama → 409. Cuti dan slip gaji memakai resolusi yang
  sama.
- **Terkait:** B-12, B-14.

### B-14 · Sedang · Master generik menyimpan payload apa adanya (mass assignment); kode unik hanya exact-match

- **Bukti:**
  - `routers/master.py:193` cek `find_one({code: code})` exact, dan `:195` `doc = dict(payload)`.
  - Data E: vendor `code " vnd-002 "` (kembar dengan VND-002 setelah trim+upper) diterima, beserta field bebas
    `balance: 999999` dan NPWP tanpa validasi. Vendor kedua "pt audit duplikat" dengan telepon/email beda format juga
    diterima.
  - `profile_E_api.json`: `vendors.email dup_after_normalize 1`, `vendors.phone dup_after_normalize 1`.
  - Sebaliknya CRM `customers` sudah benar: duplikat lewat `+62`/huruf besar/spasi ditolak (indeks `phone_key`/email).
- **Verifikasi:** DE + TK.
- **Akibat:**
  - Vendor/item/COA kembar sehingga histori dan hutang terpecah, dan kunci `vendor_id` untuk deteksi invoice ganda
    (B-03) bisa diakali.
  - Field tak dikenal (status, saldo, izin) bisa disuntikkan ke master.
- **Akar masalah:** Endpoint generik tanpa skema per entitas.
- **Kontrol ideal:** Whitelist field per entitas, normalisasi kode (trim+upper), indeks unik pada kode ternormalisasi,
  dedupe nama/telepon/NPWP vendor seperti `customer_identity_keys`.
- **Perbaikan konkret:** Pydantic per entitas di `routers/master.py`, dan `code = code.strip().upper()`.
  **Perbaikan data:** trim/upper kode yang ada; gabungkan vendor kembar.
- **Tes yang membuktikan perbaikan:** `" vnd-002 "` → 409. Field `balance` dibuang.
- **Terkait:** B-03, B-06.

### B-15 · Rendah · AR `auto_post` gagal → 409 dijawab, tetapi invoice draft sudah tersimpan (nomor terpakai)

- **Bukti:**
  - `services/_ar/invoice.py:96-100`: `insert_one` lalu `mark_sent`.
  - Data E: POST invoice 2026-01-15 `auto_post` → **409 PERIOD_LOCKED**, tetapi INV-2026-00011 (draft, 1.000) ada di
    DB (`flows_log.json`, alur `h_period`).
- **Verifikasi:** DE.
- **Akibat:** Klien mengira gagal lalu mencoba lagi, sehingga draft yatim menumpuk dan nomor seri bolong.
- **Akar masalah:** Tidak ada kompensasi atau validasi sebelum insert.
- **Kontrol ideal:** Cek periode sebelum insert, atau hapus draft bila `mark_sent` gagal.
- **Perbaikan konkret:** `assert_period_unlocked(period)` sebelum `insert_one` saat `auto_post`.
- **Tes yang membuktikan perbaikan:** Setelah 409, `ar_invoices` tidak bertambah.
- **Terkait:** B-07.

### B-16 · Rendah · Ekspor→Impor (merge) Data Management tidak lossless; ekspor ikut membawa `password_hash`

- **Bukti:**
  - E5 (`s3_experiments.json`). Ekspor JSON 8 koleksi lalu impor `merge` tanpa edit:

    | Koleksi | Dokumen berubah | Perubahan |
    |---|---|---|
    | `customers` | 250 | `created_at/updated_at` datetime→str 250, `last_transaction_at` 236 |
    | `loyalty_transactions` | 3.755 | datetime→str |
    | `refresh_tokens` | 7 | `expires_at` datetime→str |
    | `system_settings` | 11 → 13 dokumen | dokumen tanpa `id` di-upsert dengan `_id` acak → kembar (`data_management.py:383`) |

  - Ekspor `users` memuat field `password_hash` (hanya nama field yang diperiksa).
  - Batas `.limit(10000)` per koleksi (`:222,245,279`) tidak tercapai di seed (TK).
  - Sudah dicatat AK7 di `AUDIT_DATA_SCHEMA_2026-12-11.md:47`. Ekspor kini berlabel "untuk analisis", tetapi jalur
    impor merge yang mengubah tipe masih ada.
- **Verifikasi:** DE.
- **Akibat:**
  - Impor "tanpa edit" mengubah tipe: filter rentang datetime CRM dan TTL refresh token tidak lagi cocok.
  - Pengaturan menjadi kembar.
  - Hash kata sandi keluar dari sistem dalam berkas biasa (hanya SUPER_ADMIN).
- **Akar masalah:** `serialize_doc` dan impor tanpa *type hints* (EJSON).
- **Kontrol ideal:** Ekspor/impor memakai Extended JSON (`bson.json_util`). Field rahasia di-redact. Impor menolak
  dokumen tanpa `id` untuk koleksi berkunci `key`.
- **Perbaikan konkret:** `json_util.dumps/loads`, `REDACT = {"password_hash", "secret", …}`, upsert berdasar kunci
  alami registri. **Perbaikan data:** hapus `system_settings` kembar bila pernah diimpor.
- **Tes yang membuktikan perbaikan:** E5 → 0 dokumen berubah, jumlah tetap.
- **Terkait:** — (backup BSON sehat, lihat §5).

### B-17 · Rendah · Seed ulang tanpa drop (`scripts/seed_reset.sh`) membuat cuti & payroll yatim 100% dan menggandakan anomali

- **Bukti:**
  - `cmp_C0_vs_C_seed2.json`: hampir semua koleksi dihapus lalu diisi ulang dengan UUID baru, tetapi:
    - `leave_requests` (42) dan `payroll_cycles` (21) tidak direset. `employee_id`/`outlet_id`/`approved_by`
      menjadi yatim 42/42, 21/21, dan `employees[].employee_id` 105/105.
    - `anomaly_events` 14 → 28.
  - Penyebabnya `seed/seed_missing_demo.py:318-321, 383-386` (`$setOnInsert` per `doc_no`) dan `:509-512` (kunci
    `source_id` acak).
  - `seed_reset.sh` tidak men-drop DB. `deploy/install.sh` melewati seed bila sudah ada pengguna.
- **Verifikasi:** DE.
- **Akibat:** Demo yang di-reset menampilkan cuti/payroll tanpa karyawan dan anomali ganda (demo saja).
- **Akar masalah:** Sebagian seed reset dengan cara hapus-isi, sebagian lagi dengan upsert-idempoten.
- **Kontrol ideal:** `seed_reset.sh` men-drop DB (atau semua koleksi terdaftar) dulu. Kunci upsert deterministik.
- **Perbaikan konkret:** Drop di awal `seed_reset.sh`; `seed_missing_demo` menghapus dokumen `PAY-SEED`/`LR-SEED`
  sebelum insert.
- **Tes yang membuktikan perbaikan:** `s1_seed_idem.py seed2` → 0 referensi yatim baru.
- **Terkait:** B-18.

### B-18 · Rendah · Data seed bawaan rusak secara akuntansi → pemeriksa bawaan selalu merah pada demo

- **Bukti** (A = D, jadi bawaan seed, bukan dari API; `checks_A_fresh.json`, `checks_D_clean.json`,
  `checkers_A_fresh.json`):
  - GL persediaan 1301 bersaldo **kredit** −1.498.231.000 vs nilai mutasi 119.043.430 (selisih 1.617.274.430).
    Rekonsiliasi bawaan `inventory_vs_gl` menunjukkan 7/7 toko "selisih" dan "mutasi_penyesuaian_tanpa_jurnal 53".
  - 109 mutasi `total_value ≠ qty × unit_cost`.
  - 39 GR posted tanpa JE, 14 payroll posted tanpa JE, 6 PO received tanpa GR, 14 PR converted tanpa PO.
  - Referensi rusak (26 jalur, `profile_A_fresh.json → refs_broken`):
    - `loyalty_transactions.brand_id/outlet_id` berupa slug (3.755)
    - `created_by` berupa slug di 10 koleksi
    - `leave_requests.created_by` = id karyawan
    - `public_*`/`brand_menu_*.brand_id` tak ditemukan
    - `journal_entries.source_id` (manual/opex/ap_opening) 477/909 tak ditemukan
  - Migrasi boot pertama menambal seed: 909 JE (`je_number`→`doc_no`, `outlet_id` 840) dan `phone_key` 250 customer.
    Artinya seed menulis langsung ke DB, melewati jalur tulis.
  - Sebagian sudah tercatat (§7 `AUDIT_DATA_SCHEMA_2026-12-11.md`) dan masih ada di HEAD.
- **Verifikasi:** DE.
- **Akibat:** Demo dan uji kontrak di atas seed tidak bisa membedakan bug baru dari kerusakan seed. Bug B-05 lolos
  karena seed memakai enum lama.
- **Akar masalah:** Seed tidak memakai fungsi produsen.
- **Kontrol ideal:** Seed transaksi dibuat lewat service (post_gr, validate daily sales, approve payroll), lalu
  `checks_db`-like smoke di CI.
- **Perbaikan konkret:** Ganti `seed_transactions`/`seed_hr_demo` agar memanggil service.
- **Tes yang membuktikan perbaikan:** `checks_db.py` atas seed: inventory diff 0, "posted tanpa JE" 0.
- **Terkait:** B-04, B-05, B-17.

### B-19 · Rendah · Representasi campur & denormalisasi tidak konsisten

- **Bukti** (`profile_E_api.json`, `diff_A_vs_E.json`, `checks_E_api.json`):
  - `journal_entries.lines[].coa_code/coa_name` null untuk semua JE otomatis (sales 2.528 baris, ar_invoice, GR, dst.),
    tetapi terisi untuk manual/opex/payment.
  - JE transfer `source_id = "<id>:send"/":receive"`: referensi polimorfik tidak bisa di-join.
  - `purchase_orders.lines[].total` float dengan lebih dari 2 desimal (1.875.001,125).
  - Timestamp BSON datetime (CRM: `customers`, `loyalty_transactions`, `refresh_tokens.expires_at`) vs string ISO di
    domain lain (dicatat juga di `AUDIT_DATA_SCHEMA` §4).
  - `bank_recon_sessions.created_at` ISO tanpa zona.
  - Indeks `vouchers.employee_id_1_status_1` pada field yang tidak pernah ditulis (`schema_diagnose.index_findings`).
- **Verifikasi:** DE.
- **Akibat:** Laporan yang membaca `coa_code` dari baris JE menampilkan kosong. Join polimorfik gagal. Selisih sen
  pada PO.
- **Perbaikan konkret:** `_post_journal` mengisi `coa_code/coa_name` dari COA. `source_id` transfer = id dokumen +
  field `leg`. Bulatkan total baris. Satu tipe timestamp.
- **Tes yang membuktikan perbaikan:** Profil ulang → `coa_code` null 0, multi-tipe 0.
- **Terkait:** B-11.

---

## 4. Hasil eksperimen

| # | Hipotesis | Setup → aksi | Hasil | Vonis |
|---|---|---|---|---|
| E1a | GR ganda bersamaan pada PO yang sama melewati cek sisa qty | PO qty 10 → 2 GR qty 10 via `gather` | 1×200, 1×400 "PO berstatus received". 1 GR, 1 JE, 1 AP | **Terbantah**: `stock_lock` per PO (`procurement_service.py:365-372`) bekerja |
| E1b | Invoice vendor sama, PO sama, bersamaan | 2 GR qty 5, invoice sama | 1×200, 1×400 | Terbantah (diserialkan oleh kunci PO) |
| E1c | Mark-paid ganda | Payment approved → 2× mark-paid | 1×200, 1×409. 1 JE, 1 pembayaran AP | Terbantah (sehat) |
| E1d | AR receipt ganda | Invoice 100.000 → 2 receipt penuh | 1×200, 1×409. paid 100.000 | Terbantah (klaim atomik `_ar/receipt.py:60-66`) |
| E1e | Validasi daily sales ganda | 2× validate | 1×200, 1×409. 1 JE | Terbantah (klaim `validating_by`) |
| E1f | Invoice vendor sama lewat PO berbeda | 2 PO, 2 GR bersamaan | **2×200 → 2 AP, 2 JE**. Berurutan ditolak. Nomor beda huruf/spasi berurutan **diterima** | **Terbukti** → B-03 |
| E1g | Redeem voucher ganda | 2 redeem bersamaan | **2×200**, 1 JE, 2 audit | **Terbukti** → B-02 |
| E2 | Write-off menelan kegagalan JE & berlomba dengan receipt | COA 6500 dibuat; write-off di periode tertutup; receipt+write-off bersamaan | Kontrol OK. Periode tertutup: 200 tanpa JE. Bersamaan: paid + JE write-off | **Terbukti** → B-01 |
| E3 | Regex nama KDO tidak di-escape | 4 nama berisi metakarakter | `.*`/`Ayam.*` → item lain. `( )` → item baru. `[` → 500 | **Terbukti** → B-06 |
| E4 | Konsumen AI mencari `purchase_receive` | `waste()` sebelum/sesudah GR 1 jt | `total_pembelian` tidak berubah | **Terbukti** → B-05 |
| E5 | Ekspor→impor tidak identik | 8 koleksi, impor merge | datetime→str 4.012 dokumen. `system_settings` +2 kembar | **Terbukti** → B-16 |
| E6 | Backup→pulihkan byte-identik | `create_backup` → mutasi 3 dokumen → `restore_backup` | 144 koleksi, 7.562 dokumen: **0 hilang / 0 tambahan / 0 beda byte**. Index sama, kecuali `_cache_kv` (koleksi cache tanpa data). Arsip 724.861 byte | **Sehat** (lihat §5) |

Hitungan eksperimen: 7 topik (E1–E6, dengan E1 terdiri dari sub-kasus a–g). Enam topik membuktikan masalah: E1(f,g),
E2, E3, E4, E5. E6 sehat. Alur API juga membuktikan B-07, B-08, B-10–B-15 secara langsung.

## 5. Yang sehat / terbantah (bukan masalah di HEAD, pada cakupan ini)

**Boot dan seed**
- **Boot ulang idempoten.** `cmp_A_vs_B_reboot.json` menunjukkan 0 perubahan jumlah, dokumen, dan index.
- **Seed deterministik bentuknya.** A dan D (proses berbeda) identik jumlahnya per koleksi, referensi rusaknya, dan
  hasil cek domainnya. `INDEX_FAILURES` = 0 di semua state. Semua koleksi aktif berisi punya indeks unik `id`, dan 19
  koleksi bernomor punya unik `doc_no`.

**Buku besar dan subledger**
- **Jurnal:** 0 JE tidak seimbang dan 0 pasangan `(source_type, source_id)` ganda di A dan E. TB seimbang
  (E: 7.138.443.649,64 di kedua sisi).
- **AP subledger = GL 2101** di A dan E (124.220.874, selisih 0).
- **AR subledger = GL** di seed. Selisih di E sepenuhnya dijelaskan oleh B-01.
- **Persediaan via API konsisten pada tingkat transaksi:** Δ nilai mutasi = Δ GL = +3.779.431,25. `unit_cost` transfer
  dari klien (999.999) diabaikan; valuasi dilakukan server.

**Konkurensi**
- Lihat E1a–e: kunci GR per PO, mark-paid, receipt AR, dan validasi daily sales tahan klik ganda.

**Validasi input**
- **Tanggal daily sales ketat:** `31/12/2026`, `+07:00`, dan `Z` ditolak. Jurnal manual menolak `31/12/2026`.
- **Jurnal dengan input sub-sen:** dr 100,005 / cr 100,00 dibulatkan menjadi 100,00 lalu diterima seimbang. Tidak
  merusak, tetapi pembulatannya diam-diam.

**Hak akses dan pemisahan tugas**
- **Scope toko:** baca daily sales lintas toko 403, BDO lintas toko 403, reservasi toko lain kosong untuk rst.manager.
- **SoD payroll:** pembuat tidak bisa meng-approve. Executive ditolak 403 untuk approve voucher, CN, dan fund transfer.

**Periode tertutup**
- Ditegakkan pada JE manual, approve voucher, send/auto_post AR, validasi daily sales, dan post payroll (tetap draft).
- Pengecualian: write-off (B-01).

**CRM dan impor**
- **CRM:** duplikat pelanggan via `+62`/`08`/spasi/email huruf besar ditolak (indeks `phone_key`, `email`).
  Reservasi publik orang yang sama via `08…` dan `+62…` pada slot sama ditolak.
- **Impor Cerdas:** commit ulang ditolak ("Batch sudah diimpor"); unggah ulang file yang sama ditolak saat commit.

**Lain-lain**
- **Lembur lintas tengah malam** dihitung benar (22:00–00:30 = 2,5 jam).
- **Endpoint Payment Request mingguan** sudah pensiun (410).
- **Backup/pulihkan BSON (E6) lossless.** Pulihkan membatalkan insert/update/delete sesudah backup dan membuat backup
  pra-pemulihan.
- **Pemeriksa bawaan berjalan tanpa error** di harness: `scan_all` 50→51 event, AI Auditor 31→35 temuan, 0 error.
- **`schema_diagnose` setuju dengan profiler** untuk referensi yatim seed (21 jalur di A, 22 di E; tambahan
  `leave_requests.employee_id→users`). Namun alat ini **tidak** menangkap tanggal bisnis non-ISO, `period` invalid,
  `invoice_no` kembar, maupun kode/nama kembar setelah normalisasi (B-07, B-10, B-14). `duplicate_keys` hanya untuk
  kunci tertentu.

## 6. Batasan

- **mongomock ≠ MongoDB.**
  - Semantik `$sum` atas string, collation, dan sebagian operator agregasi bisa berbeda, sehingga B-11 diverifikasi lewat
    kode dan dokumentasi, bukan eksekusi.
  - `schema_diagnose` melaporkan `collStats` 145×, `$indexStats` 145×, dan `$type` 70× tidak didukung, sehingga ukuran,
    pemakaian index, dan sebagian cek timestamp tidak teruji.
  - Waktu tidak representatif: pulihkan 66 detik dan ekspor 39 detik di mongomock. RTO produksi harus diukur di MongoDB
    sungguhan. Backup itu sendiri 0,25 detik untuk 7,5 rb dokumen.
- **Konkurensi disimulasikan** dengan `sleep(0)` per operasi DB di satu event loop. Hasil "terbantah" (E1a–e) hanya
  menunjukkan logika benar pada interleaving ini. Multi-worker atau latensi nyata bisa memperlebar jendela race; misalnya
  `stock_lock` berbasis DB perlu diuji dengan TTL/crash.
- **Seed kecil dan jalur normal.** 74 koleksi tetap kosong (§2). Koleksi tersebut, termasuk depresiasi, recurring
  journal, aturan rekon bank, e-Faktur/e-Bupot, insentif, FOC, sales_lines, dan semua koleksi AI, hanya bisa dinilai
  dari kode (bagian audit statis A1–A3). "Sehat" di sini tidak membantah masalah jalur langka.
- **Alur API memakai snapshot seed HEAD; A/D memakai seed segar.** UUID antar-state berbeda, sehingga perbandingan
  A↔E dilakukan di tingkat profil, bukan per dokumen.
- **Penangkap log** (`common.LogCatcher`) tertimpa konfigurasi logging aplikasi. Peringatan server dibaca dari log JSON
  `s2.out`/`s3*.out`.
- **Fitur AI mati** (`FEATURE_AI_ENABLED=false`, tanpa kunci). Tidak ada panggilan Claude. Impor Cerdas memakai
  pemetaan non-LLM.
- `state_*.pkl` berisi data demo lengkap, termasuk hash kata sandi akun demo. Jangan dibagikan ke luar ruang kerja
  audit. Arsip backup E6 sudah dihapus setelah diukur.

## 7. Cara mengulang (perintah persis)

```bash
KERJA=KERJA
PY=$KERJA/../venv/bin/python   # = scratchpad/venv/bin/python
cd $KERJA/putaran1/B
# 1. seed & idempotensi (±3 menit per mode)
AUDIT_WORKDIR=$PWD/work_boot2 $PY s1_seed_idem.py boot2   # → state_A_fresh.pkl, state_B_reboot.pkl
AUDIT_WORKDIR=$PWD/work_seed2 $PY s1_seed_idem.py seed2   # → state_C0_beforeseed2.pkl, state_C_seed2.pkl
AUDIT_WORKDIR=$PWD/work_clean $PY s1_seed_idem.py clean   # → state_D_clean.pkl
$PY compare_states.py state_A_fresh.pkl state_B_reboot.pkl cmp_A_vs_B_reboot.json
$PY compare_states.py state_C0_beforeseed2.pkl state_C_seed2.pkl cmp_C0_vs_C_seed2.json
# 2. alur API per peran
AUDIT_WORKDIR=$PWD/work_api $PY s2_flows.py snapshot      # → state_E_api.pkl, flows_log.json
# 3-4. profil & cek domain
for s in A_fresh D_clean E_api; do $PY profile_db.py state_$s.pkl profile_$s.json; $PY checks_db.py state_$s.pkl checks_$s.json; done
$PY diff_profiles.py profile_A_fresh.json profile_E_api.json diff_A_vs_E.json
# 5-6. eksperimen & round-trip
AUDIT_WORKDIR=$PWD/work_s3 $PY s3_experiments.py                 # E1a-e, E3, E4, E5, E6 → s3_experiments.json
AUDIT_WORKDIR=$PWD/work_s3 $PY s3b_experiments.py                # E1f (+E2) → s3b_experiments.json
ONLY=E2 AUDIT_WORKDIR=$PWD/work_s3 $PY s3b_experiments.py        # E2 saja (simpan sebagai s3b_experiments_E2.json)
AUDIT_WORKDIR=$PWD/work_s3 $PY s3c_voucher_race.py               # E1g → s3c_voucher_race.json
# 5. pemeriksa bawaan atas state A dan E
for s in A_fresh E_api; do AUDIT_WORKDIR=$PWD/work_s4_$s $PY s4_checkers.py $PWD/state_$s.pkl $PWD/checkers_$s.json; done
```

Semua skrip memakai harness `KERJA/harness/boot.py` (mongomock, DB `audit_profil`, di-drop saat keluar). Tidak ada
skrip yang menyambung ke server MongoDB, mengubah repo, atau menjalankan `pytest` aplikasi.
