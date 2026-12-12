# A2 · Audit statis domain OPERASI — putaran 1

Repo `/home/user/ERPFNB` @ `e89753d` (baca-saja). Auditor: subagen A2. Tanggal: 2026-12-12.
Cakupan domain: master (item/satuan/kategori/supplier/outlet/brand/wilayah), pengadaan (PR→PO→approval→GR, urgent purchase, RFQ,
sourcing, vendor items), persediaan (stok, movement, transfer, adjustment, opname, valuasi), KDO/BDO, menu & resep (HPP),
daily sales & daily close, outlet ops (petty cash), CRM (customer, loyalty, reward, voucher, reservasi & deposit), forecasting, AI purchasing.

> **Ringkasan untuk pemilik.** Alur harian utama (daily sales, transfer, GR per PO, poin loyalty) sudah jauh lebih rapat
> dibanding audit 11 Des. Masalah terbesar yang tersisa ada di **persediaan dan persetujuan**:
> - Dua klik "Setujui" yang hampir bersamaan bisa memotong petty cash dua kali (terbukti) dan menggandakan mutasi stok (terbukti).
> - Nilai stok dihitung dari harga mutasi *terakhir*. Satu penyesuaian kecil berharga Rp 0 atau Rp 1 membuat nilai stok satu
>   bahan jatuh dari Rp 2,2 juta menjadi Rp 36 (terbukti).
> - Penyesuaian stok bisa menghapus kerugian Rp 1 juta tanpa jurnal rugi dan cukup dengan 1 penyetuju (terbukti).
> - Staf gudang satu outlet bisa memindahkan stok outlet lain (terbukti).
> - Satuan barang tidak dikunci: stok "kg" tampil "pcs", dan kuantitas beda satuan dijumlah begitu saja.
> - Deposit reservasi hanya berupa status, tanpa catatan keuangan.

---

## 1. Metode & cakupan

**Penyebut (denominator)** diambil dari `KERJA/inventaris/domain_split.json` kelompok A2:

| Unsur | Total A2 | Diperiksa penuh | Diperiksa sebagian/terarah | Tidak dibaca (sampel) |
|---|---|---|---|---|
| Koleksi | 46 (43 aktif di registri; 3 deprecated: `kdo_bdo_orders`, `petty_cash`, `stock_transfers`) | 27 | 4 (`price_periods`, `supplier_prices`, `menu_items` dari sisi pembaca/HPP; `forecast_guard_logs` via E1b) | 12 aktif: `budget_increase_requests`, `groups`, `import_batches`, `import_recipes`, `market_list_prices`, `market_list_quarters`, `outlet_budgets`, `pricelist_analyses`, `purchase_history`, `vendor_item_price_history`, `sales_lines`/`sales_transactions` (milik C) |
| Berkas router | 21 (+3 terkait: admin_menu, public_menu, bulk_import) | 8 (procurement, inventory, daily_sales, outlet, admin_loyalty, master, reservations, daily_close) | 3 (rfq, sourcing, vendor_items) | 10 (ai_ops, crm_analytics, forecasting, kdo_bdo, loyalty, market_list, menu_master, outlet_budget, rewards, smart_import) |
| Berkas service | 53 | 14 | ±12 (sourcing, rfq, credit_note, smart_import/records, _journal/*, executive, inventory_matrix, reports_excel_inventory, ai_domain/inventory, agent/datasets, vendor_comparison, _approval/evaluator) | ±27 |
| Berkas model | 9 | 2 (master, reservation) | – | 7 (dicek hanya untuk "dipakai atau tidak") |
| Situs tulis (write site) | 196 relevan A2 (175 di berkas A2 + 21 di berkas lain yang menulis koleksi A2) | 97 | 33 | 66 (terbesar: `smart_import/service.py` 19, `data_migrations.py` 8, `_outlet_budget/*` 9, `market_list_service.py` 6, `routers/menu_master.py` 6) |
| Route | 266 route di berkas A2 (`KERJA/A2/routes_a2.txt`); 95 baris route A2 di matriks (route by-id) | 95 baris matriks diisi: 65 ✓/ID dari kode, 30 "–" (sampel) | | |

**Langkah kerja:**
1. Daftar situs tulis per berkas dibuat dengan `KERJA/A2/ws_a2.py` → `ws_a2.json`, `ws_a2_list.txt`. Isinya: filter, CAS, lingkup, upsert dan baca-manual.
2. Setiap kandidat dari inventaris (heuristik) dikonfirmasi dengan membaca kodenya sebelum dijadikan temuan.
3. Pendekatan P1–P9 sesuai brief. Label ada di setiap temuan.
4. Eksperimen in-process memakai harness `KERJA/harness/boot.py` dengan DB `audit_a2` (mongomock, `yield_ops=True` meniru
   selang-seling event loop produksi). Skripnya:
   - `KERJA/A2/exp/exp_a2.py` → `exp_a2.out` (E1–E7);
   - `KERJA/A2/exp/exp_a2b.py` → `exp_a2b.out` (E8–E9).

   Akun demo dipakai sesuai perannya. Satu user sintetis `INVENTORY_STAFF` dibuat di DB uji untuk E6 dengan kata sandi uji buatan sendiri.
5. Batasan harness: mongomock bukan MongoDB sungguhan. Tidak ada contention multi-thread di server, dan sebagian operator agregasi
   berbeda. Race dibuktikan dengan selang-seling `asyncio`, yang sama dengan produksi (1 worker uvicorn, MongoDB standalone tanpa transaksi).
6. Laporan C (C-01..C-32) **tidak diulang**. Bila bersinggungan, ditulis "konfirmasi C-xx".

---

## 2. Tabel ringkas temuan

| ID | Sev | Pend. | Judul | Verif | Status audit lama |
|---|---|---|---|---|---|
| A2-01 | Tinggi | P5 | Approve urgent purchase ganda → petty cash terpotong 2× (jurnal 1×) | DE | FIN-06/FIN-28: JE idempoten, efek samping tidak |
| A2-02 | Tinggi | P5 | Approve adjustment ganda → mutasi stok ganda (jurnal 1×); mesin approval tanpa CAS | DE | FIN-28 hanya menutup JE |
| A2-03 | Tinggi | P8/P2/P7 | Nilai stok = qty × biaya mutasi terakhir; 1 mutasi Rp 0/Rp 1 meruntuhkan nilai item; ≥5 metode valuasi berbeda | DE | DUP-07 & DUP-04 terbuka |
| A2-04 | Tinggi | P5/P7 | Adjustment: harga dari klien + netting baris +/− → tier 1 penyetuju, JE nol/tidak ada; kerugian tersembunyi | DE | FIN-12 terbuka |
| A2-05 | Tinggi | P4 | Tulis persediaan tanpa lingkup outlet (transfer/adjustment/opname/approve) | DE | DUP-03 hanya di jalur baca |
| A2-06 | Sedang | P4 | Ekspor PR xlsx tanpa lingkup: manajer 1 outlet mengunduh PR 7 outlet | DE | baru |
| A2-07 | Tinggi | P1/P7/P6 | Satuan (UOM) tidak dikanonisasi; stok dijumlah lintas satuan; layar stok/opname menampilkan "pcs" | DE | FIN-16 sebagian, FIN-26 terbuka |
| A2-08 | Sedang | P8/P2 | Perbandingan harga lintas satuan: vendor comparison & HPP resep | TK | baru (aturan CLAUDE.md) |
| A2-09 | Sedang | P2/P1 | Kosakata `movement_type`/field mutasi tanpa registri: pembaca memakai tipe/field yang tak pernah ditulis | TK | FIN-15/POS-16 (sisi pembaca) |
| A2-10 | Sedang | P5 | PR→PO dan RFQ accept tidak atomik: 2 PO dari 1 PR; cancel/send PO tanpa CAS | DE | baru |
| A2-11 | Sedang | P5 | Cek invoice vendor ganda tidak atomik; GR non-PO tanpa kunci → AP ganda | TK | baru |
| A2-12 | Sedang | P5/P1 | Opname: qty negatif diterima, tanpa langkah approval, update baris tanpa CAS, baris baru berharga 0 | DE | FIN-13 terbuka |
| A2-13 | Sedang | P5 | Petty cash: cek saldo lalu insert tanpa kunci (overdraw), dokumen "posted" sebelum JE | TK | FIN-05 sebagian |
| A2-14 | Sedang | P1/P5 | Urgent purchase: total negatif diterima, `purchase_date` kosong → 500, belanja bahan tidak masuk stok | DE | baru |
| A2-15 | Sedang | P3/P1 | Master: CRUD generik tanpa model; hapus/ubah satuan tanpa cek referensi; PO/GR/resep tidak memvalidasi item | TK | DB-xx sebagian |
| A2-16 | Sedang | P3/P5 | KDO/BDO: regex nama tanpa escape, auto-create item master, `unit_cost` pemanggil melewati budget guard | TK | B2 (baca) sudah baik |
| A2-17 | Sedang | P4 | Data pribadi member loyalty se-grup terbaca/terubah manajer outlet; verifikasi voucher membuka PII | TK | POS-22 terbuka |
| A2-18 | Rendah | P5/P7 | Redemption: ubah status tanpa CAS/refund poin; kompensasi hapus keras; tipe tanggal campur | TK | terkait C-26 |
| A2-19 | Sedang | P8 | Standar: tanpa kedaluwarsa/batch/halal; PPN masukan dianggap dapat dikreditkan; PPN RFQ untuk semua vendor | ST/DG | perlu dikonfirmasi ke konsultan |
| A2-20 | Rendah | P7 | `date.today()` (UTC) di scorecard vendor, RFQ, menu engineering | TK | POS-14 sudah baik di home |
| A2-21 | Sedang | P5/P2 | `vendor_items` di-upsert dari PO draft & tanpa indeks unik → harga referensi tercemar/ganda | TK | FIN-27 terbuka |
| A2-22 | Tinggi | P8/P5 | Deposit reservasi hanya status: tanpa jurnal/liabilitas, nominal bebas, batal → "refunded" otomatis | TK | terkait C-25 |
| A2-23 | Rendah | P2 | `list_daily_sales` membaca `outlets.brand` (field tak ada) → brand kosong | TK | DB-19 terbuka |

**Jumlah per severity:** Kritis 0 · Tinggi 7 (A2-01, 02, 03, 04, 05, 07, 22) · Sedang 13 · Rendah 3.

---

## 3. Rincian temuan

### A2-01 · Tinggi · Persetujuan urgent purchase yang dikirim dua kali memotong petty cash dua kali, sedangkan jurnal hanya sekali
- **Pendekatan:** P5 (invarian "1 dokumen → 1 potongan kas"), P9.
- **Bukti:** `backend/services/outlet_service.py:640-678` @ e89753d.
  - Status dibaca dulu (`:643-647`), lalu jurnal diposting (idempoten per sumber).
  - Lalu `petty_cash_transactions.insert_one` (`:660`), **tanpa kunci idempoten**.
  - Baru kemudian `update_one({"id": id_}, {"$set": {"status": "approved"...}})` (`:671`) **tanpa syarat status (CAS)**.
  - Tidak ada indeks unik `(ref_type, ref_id)` pada `petty_cash_transactions` (`core/db.py:351`).
- **Eksperimen:** `KERJA/A2/exp/exp_a2.py` E1, dua POST `/api/outlet/urgent-purchases/{id}/approve` bersamaan oleh finance@. Hasil:
  - keduanya 200;
  - `petty_cash_rows 2`, `journal_entries 1`;
  - saldo petty cash CFS 1.522.524 → 1.422.524, padahal belanja Rp 50.000 (terpotong Rp 100.000).
- **Verifikasi:** DE.
- **Akibat:**
  - Saldo petty cash di aplikasi lebih kecil dari kas fisik, dan subledger tidak sama dengan GL.
  - Selisih bisa "ditutup" dengan replenish fiktif.
  - Terdeteksi hanya lewat hitung kas fisik.
- **Akar masalah:**
  - Teknis: baca-cek-tulis tanpa klaim atomik.
  - Desain: perbaikan FIN-28 membuat JE idempoten, tetapi efek samping lain di fungsi yang sama tidak.
  - Proses: tes konkurensi hanya untuk JE.
- **Standar:** atomisitas dokumen tunggal MongoDB (https://www.mongodb.com/docs/manual/core/write-operations-atomicity/); prinsip *one event → one entry* (pengendalian internal COSO, aktivitas pengendalian).
- **Kontrol ideal:** klaim status atomik sebelum efek samping, dan indeks unik untuk setiap efek samping turunan.
- **Perbaikan konkret:**
  1. `find_one_and_update({"id": id_, "status": "submitted"}, {"$set": {"status": "approving", ...}})`. Bila `None`, tolak 409.
  2. Kemudian JE, lalu petty cash, lalu `status: approved`.
  3. Tambah indeks unik partial `petty_cash_transactions (ref_type, ref_id)` untuk `ref_type ∈ {urgent_purchase}`.
- **Perbaikan data:** cari `petty_cash_transactions` ganda per `(ref_type, ref_id)` dan beri status `void` pada salinan kedua.
- **Tes yang membuktikan perbaikan:** `asyncio.gather` dua approve. Harapannya satu 200, satu 409/400, dan tepat 1 baris petty cash.
- **Terkait:** A2-02, A2-13, FIN-06, FIN-28.

### A2-02 · Tinggi · Persetujuan adjustment yang dikirim dua kali menggandakan mutasi stok; mesin approval tidak memakai CAS
- **Pendekatan:** P5, P9.
- **Bukti:**
  - `backend/services/_approval/runtime.py:44-128`: status dan `approval_chain` dibaca, lalu `update_one({"id": entity_id}, {"$set": update})` (`:128`) tanpa syarat status maupun panjang chain. `reject` juga sama (`:204`).
  - `backend/services/inventory_service.py:464-478`: bila hasil engine `approved` dan `journal_entry_id` kosong, dipanggil `_post_adjustment_movements`.
  - `:494-497`: kunci hanya untuk baris negatif.
  - `:500-541`: tidak ada pemeriksaan ulang di dalam kunci. Mutasi disisipkan sebelum JE, dan JE idempoten.
- **Eksperimen:** E2. Adjustment 1 baris (+2) dibuat admin, lalu dua approve bersamaan oleh finance@. Hasil:
  - keduanya 200;
  - `movements 2 (baris=1)`, `journal_entries 1`.
- **Verifikasi:** DE.
- **Akibat:**
  - Stok sistem bertambah/berkurang dua kali, sedangkan GL persediaan sekali. Laporan stok ≠ GL.
  - Penyebab realistis: klik ganda, retry jaringan, atau dua penyetuju sekaligus.
  - Pola yang sama berlaku untuk semua entitas mesin approval yang punya efek samping setelah `approved` (PR, PO, payment request, transfer). Itu wilayah A3/A1; di sini dibuktikan untuk adjustment.
- **Akar masalah:** engine approval tidak punya versi/CAS. Efek samping bergantung pada "JE belum ada", padahal JE dibuat paling akhir.
- **Standar:** sama dengan A2-01.
- **Kontrol ideal:** `update_one({"id", "status": cur_status, "approval_chain": {"$size": len(chain_lama)}}, ...)` lalu cek `modified_count`. Efek samping diklaim dengan `find_one_and_update({"id", "movement_ids": []}, {"$set": {"posting": true}})`.
- **Perbaikan konkret:** CAS di `runtime.approve/reject`. Di `_post_adjustment_movements`, klaim atomik sebelum insert mutasi (atau indeks unik `inventory_movements (ref_type, ref_id, line_no)`).
- **Perbaikan data:** cari mutasi `ref_type=adjustment` yang jumlahnya melebihi jumlah baris adjustment, lalu soft-delete salinannya.
- **Tes yang membuktikan perbaikan:** E2 harus menghasilkan `movements == len(lines)`.
- **Terkait:** A2-01, A2-04, A2-12.

### A2-03 · Tinggi · Nilai stok memakai biaya mutasi terakhir; satu mutasi berharga Rp 0 atau Rp 1 menghapus nilai stok item; minimal 5 metode valuasi yang berbeda
- **Pendekatan:** P8 (PSAK 202), P2 (baca vs tulis), P7 (uang).
- **Bukti:**
  - `backend/services/inventory_service.py:99-108` (`$sort movement_date` lalu `last_unit_cost: {"$last": "$unit_cost"}`).
  - `:211-223` `valuation()` = qty × last cost.
  - Metode lain:
    - `:293-302` `_avg_unit_cost` = rata-rata seluruh masuk sepanjang masa (dipakai transfer);
    - `inventory_matrix_service.py:147` = Σ`total_cost`;
    - `reports_excel_inventory_service.py:59-61` = Σ`total_cost` per (item, outlet, **unit**);
    - opname = biaya terakhir saat sesi dimulai;
    - adjustment = harga ketikan klien (A2-04).
  - `executive_service.py:131-135`: untuk lebih dari 1 outlet (mis. filter brand), `valuation()` dipanggil **tanpa filter**, sehingga nilai persediaan se-grup tampil (DUP-04 masih terbuka).
  - UI adjustment memakai default `unit_cost: 0` dan `it.last_price` (field yang tidak ada di master): `frontend/src/portals/inventory/AdjustmentList.jsx:280,367`.
- **Eksperimen:**
  - E3: item ITM-001 di CFS bernilai 2.196.684. Setelah adjustment +0,01 kg @ Rp 1 (total 0,01 → tier 1, 1 penyetuju), nilainya menjadi **36,01** dan `last_unit_cost 1.0`.
  - E8: adjustment +1 dengan harga default UI (0) membuat ITM-003 turun dari 237.472 menjadi **0**. Adjustment itu juga **tidak** menghasilkan JE.
- **Verifikasi:** DE.
- **Akibat:**
  - Laporan nilai persediaan, dashboard eksekutif, rekonsiliasi stok-vs-GL AI (`ai_finance/reconcile.py`) dan valuasi transfer tidak pernah sepakat.
  - Nilainya bisa dijatuhkan, sengaja atau tidak, oleh satu mutasi. Angka persediaan di laporan manajemen tidak andal.
- **Akar masalah:**
  - Tidak ada satu fungsi biaya persediaan ("satu angka, satu fungsi" di CLAUDE.md dilanggar).
  - Biaya mutasi keluar tidak dihitung server (adjustment).
- **Standar:** PSAK 202 *Persediaan* (adopsi IAS 2) mengizinkan FIFO atau rata-rata tertimbang (IAS 2 ¶25); "biaya terakhir" bukan rumus biaya yang diakui (https://www.ifrs.org/issued-standards/list-of-standards/ias-2-inventories/). Pemilihan metode perlu dikonfirmasi ke konsultan.
- **Kontrol ideal:** satu modul biaya (moving average per item-outlet disimpan sebagai saldo). Mutasi keluar dinilai server. Semua laporan memanggil fungsi itu.
- **Perbaikan konkret:**
  - `inventory_service.item_cost(outlet, item, as_of)` (moving average);
  - `valuation`, matrix, Excel dan eksekutif memanggilnya;
  - adjustment/opname memakai biaya itu, bukan input klien;
  - eksekutif memakai `valuation(outlet_ids=effective_outlets)`.
- **Perbaikan data:** hitung ulang nilai persediaan dari GR; bandingkan dengan GL `inventory` per outlet.
- **Tes yang membuktikan perbaikan:** E3/E8 tidak boleh mengubah nilai lebih dari qty × biaya rata-rata; nilai yang sama di `/valuation`, matrix dan Excel.
- **Terkait:** A2-04, A2-07, DUP-07, DUP-04.

### A2-04 · Tinggi · Adjustment memakai harga dari klien dan menetting baris plus/minus: kerugian bisa dihapus tanpa jurnal rugi dan cukup 1 penyetuju
- **Pendekatan:** P5 (tier persetujuan), P7 (uang), P9.
- **Bukti:**
  - `backend/services/inventory_service.py:426-431`: `unit_cost` diambil dari payload, `total_value = Σ(qty_delta × unit_cost)` (netting).
  - `services/_approval/constants.py:110-129`: tier berdasarkan `total_value` (<500rb → 1 langkah).
  - `services/_approval/evaluator.py:31-55`: nilai negatif tidak cocok tier mana pun dan jatuh ke tier terakhir.
  - `services/_journal/inventory.py:8-34`: JE dibuat dari **total net** (satu arah).
- **Eksperimen:**
  - E9: baris −5 kg ITM-003 @200.000 dan +5 kg ITM-005 @200.000, dengan total 0. Hasilnya `Tier 1`, 1 langkah, disetujui, dan nilai JE Σdr = 0. Kerugian Rp 1.000.000 lenyap dari GL.
  - E8: harga 0 berarti adjustment disetujui tanpa JE.
- **Verifikasi:** DE.
- **Akibat:** penghapusan stok (pencurian/kerusakan) bisa disamarkan dengan baris tambah fiktif atau harga rendah, dan lolos dengan satu penyetuju. Baru terlihat di opname berikutnya.
- **Akar masalah:** harga bukan dari server; tier memakai nilai net, bukan nilai absolut; jurnal per dokumen, bukan per baris.
- **Standar:** PSAK 202 ¶34 (penurunan nilai/kerugian diakui sebagai beban pada periode terjadinya); pengendalian otorisasi berbasis nilai (COSO).
- **Kontrol ideal:** biaya server (A2-03); tier memakai Σ|nilai baris|; JE per arah (rugi → `loss_breakage`, untung → variance).
- **Perbaikan konkret:** abaikan `unit_cost` dari payload; `total_value_abs` untuk tier; `post_for_adjustment` membuat dua kelompok baris.
- **Perbaikan data:** daftar adjustment dengan baris campuran atau `total_value` ≈ 0; posting jurnal koreksi.
- **Tes yang membuktikan perbaikan:** E9 harus masuk Tier 2 dan JE mencatat Dr rugi 1.000.000.
- **Terkait:** A2-02, A2-03, FIN-12.

### A2-05 · Tinggi · Penulisan persediaan tidak memeriksa lingkup outlet: staf satu outlet bisa memindahkan dan menyesuaikan stok outlet lain
- **Pendekatan:** P4.
- **Bukti:**
  - `backend/routers/inventory.py:75-90` (create/send/receive transfer), `:106-110` (create adjustment), `:112-125` (approve/reject adjustment hanya `current_user`), `:161-180` (opname lines/submit): tidak ada satu pun `enforce_outlet_scope`.
  - `inventory_service.create_transfer` (`:256-290`) tidak memeriksa outlet asal/tujuan.
  - `:202`, `:246` (`balance-matrix`, `low-stock`): `if scope:` sehingga daftar outlet kosong berarti **tanpa batas**, berbeda dari `resolve_outlet_filter` (kosong = tidak ada).
  - Jalur baca (`/balance`, `/movements`, `get_t`, `get_o`) sudah memakai `resolve_outlet_filter`.
- **Eksperimen:** E6. User sintetis `INVENTORY_STAFF` dengan `outlet_ids=[CFS]`:
  - transfer RST→CFS **200** dan send dari RST **200**: stok RST berkurang oleh staf CFS;
  - adjustment outlet RST **200**;
  - opname start RST 403, karena perannya tidak punya izin opname, bukan karena lingkup.
- **Verifikasi:** DE. Catatan: user demo bawaan dengan peran ini belum ada; peran dan izinnya ada di `seed_demo.py:144-160`.
- **Akibat:** pemindahan stok antar-outlet tanpa sepengetahuan outlet asal; penyesuaian stok outlet lain; lingkup brand/outlet tidak berlaku untuk tulis.
- **Akar masalah:** DUP-03 menambahkan helper lingkup ke daftar baca saja; router tulis tidak diaudit.
- **Standar:** OWASP API Security Top 10 2023 — API1 *Broken Object Level Authorization* (https://owasp.org/API-Security/editions/2023/en/0xa1-broken-object-level-authorization/).
- **Kontrol ideal:**
  - setiap tulis by-id memuat dokumen lalu `enforce_outlet_scope(user, doc.outlet_id)`;
  - transfer: pengirim wajib di lingkup `from_outlet_id`, penerima di lingkup `to_outlet_id`;
  - approve dicek oleh engine dan lingkup.
- **Perbaikan konkret:** tambahkan pemeriksaan di router atau service (lebih aman di service agar agen AI ikut terjaga). Matrix/low-stock pakai `resolve_outlet_filter`.
- **Perbaikan data:** audit `transfers` yang `created_by` atau `sent_by`-nya di luar lingkup outlet asal.
- **Tes yang membuktikan perbaikan:** E6 menghasilkan 403 untuk semua tulis lintas outlet.
- **Terkait:** A2-06, A2-12, DUP-03.

### A2-06 · Sedang · Ekspor PR (xlsx) tidak dibatasi lingkup: manajer satu outlet mengunduh PR seluruh grup
- **Pendekatan:** P4.
- **Bukti:**
  - `backend/routers/procurement.py:47-57`: `generate_pr_xlsx(status, outlet_id, source)` dipanggil tanpa lingkup user. Daftar PR (`list_prs`) sudah terlingkup.
  - Aksi PO by-id (`submit/send/cancel/pdf/email`, `POST /pos`) juga tanpa lingkup outlet. Dampaknya kecil karena izinnya hanya dimiliki peran pengadaan tingkat grup.
- **Eksperimen:** E5. `cfs.manager@` (1 outlet) mengunduh `/prs/export/xlsx` dan mendapat 200 berisi 71 baris dengan 7 outlet unik (PR CFS hanya 10 dari 70). Ekspor PO 403, karena izinnya memang tidak ada.
- **Verifikasi:** DE.
- **Akibat:** harga dan permintaan outlet/brand lain bocor. Ini bocor info terbatas.
- **Perbaikan konkret:** `outlet_ids = resolve_outlet_filter(user, outlet_id)` lalu teruskan ke `generate_pr_xlsx`. Ekspor PO juga perlu.
- **Tes yang membuktikan perbaikan:** E5 hanya mengembalikan outlet CFS.
- **Terkait:** A2-05.

### A2-07 · Tinggi · Satuan barang tidak dikunci ke satuan dasar: kuantitas beda satuan dijumlah, layar stok dan opname menampilkan "pcs"
- **Pendekatan:** P1 (model vs tulis), P7, P6 (kontrak frontend), P9.
- **Bukti:**
  - Master item menulis `unit_default`, tetapi:
    - `inventory_service.py:116-120` membaca `item_doc.get("unit", "pcs")`, sehingga `/balance` dan daftar mutasi selalu "pcs";
    - opname baris baru `unit: it.get("unit")` (`:625`).
  - PO/GR: `unit` teks bebas per baris (`procurement_service.py` create_po & `_post_gr_unlocked`); tanpa konversi ke `unit_default`.
  - `stock_balance` menjumlah `qty` lintas satuan.
  - `reports_excel_inventory_service.py:59` mengelompokkan per `unit`, sehingga satu item bisa muncul di dua baris.
  - Frontend: `AdjustmentList.jsx:280,367` dan `TransferList.jsx:310` memakai default `unit: "pcs"` / `it.unit` (field tidak ada); `OpnameSession.jsx:195` dan `StockBalance.jsx:138` menampilkan `unit` dari API. Hanya `InventoryHome.jsx:148` yang memakai `unit_default`.
  - Model `models/master.py` (`unit_default`, `conversion_units`) tidak dipakai router master.
- **Eksperimen:**
  - E3: ITM-001 `unit_default=kg`, tetapi `/balance` → `unit=pcs`.
  - E7: baris opname `unit=pcs` untuk item `unit_default=liter`.
- **Verifikasi:** DE.
- **Akibat:**
  - Petugas opname menghitung dalam satuan yang salah.
  - GR "1 karton" dan "12 pcs" dijumlah menjadi 13, sehingga stok dan nilai salah.
  - Analisis harga dan HPP ikut salah (A2-08).
- **Akar masalah:** tidak ada konversi kanonis saat tulis (`ai_purchasing/units.py` sudah punya `dim_of/per_unit`, tetapi tidak dipakai di jalur stok).
- **Standar:** PSAK 202 (kuantitas dan biaya per unit konsisten); CLAUDE.md "Jangan membandingkan harga beda satuan".
- **Kontrol ideal:** semua mutasi disimpan dalam `unit_default` (`qty_base`) plus `unit_input`/`factor`; tolak satuan yang tidak bisa dikonversi.
- **Perbaikan konkret:**
  - helper `to_base(item, qty, unit)` dipakai PO, GR, transfer, adjustment dan opname;
  - `stock_balance` membaca `unit_default`;
  - frontend memakai `unit_default`.
- **Perbaikan data:** profil `inventory_movements` per item: daftar `unit` berbeda; konversi manual dengan faktor yang disetujui.
- **Tes yang membuktikan perbaikan:** GR 1 kg + GR 500 g → saldo 1,5 kg; `/balance.unit == unit_default`.
- **Terkait:** A2-03, A2-08, A2-12, FIN-16, FIN-26.

### A2-08 · Sedang · Harga dibandingkan lintas satuan di perbandingan vendor dan HPP resep
- **Pendekatan:** P8 (aturan CLAUDE.md), P2.
- **Bukti:**
  - `backend/services/vendor_comparison_service.py:86-175`: agregat per `(item_id, vendor_id)` **tanpa unit**; `best_price_vendor_id`/`spread_pct` dipilih lintas satuan (`:160-175`). Endpoint `/api/procurement/vendor-comparison`.
  - `backend/services/menu_recipe_service.py:27-55` (`item_costs`):
    - rata-rata tertimbang Σqty×biaya dari semua baris GR apa pun satuannya, sedangkan satuan diambil dari baris pertama (`:38`);
    - tanpa filter status GR/baris ditolak;
    - fallback `supplier_prices` mengambil harga **termurah** tanpa memandang satuan, wilayah atau masa berlaku (`:48-52`).
  - Sebaliknya `sourcing_service` sudah sadar satuan (`unit_norm`), lihat §4.
- **Verifikasi:** TK.
- **Akibat:** rekomendasi vendor "termurah" dan HPP menu bisa salah berlipat (harga per karton dibanding per pcs). Keputusan harga jual dan pemilihan vendor ikut terdampak.
- **Perbaikan konkret:** kelompokkan per `unit` yang dinormalisasi (`per_unit()` dari `ai_purchasing/units.py`); abaikan baris yang tidak bisa dikonversi dan tandai; filter GR `status` dan baris ditolak.
- **Tes yang membuktikan perbaikan:** dua GR vendor A (1 kg @100rb) dan vendor B (1 g @1rb) → B bukan "termurah".
- **Terkait:** A2-07.

### A2-09 · Sedang · Kosakata mutasi stok tidak terdaftar: pembaca memakai tipe dan field yang tidak pernah ditulis
- **Pendekatan:** P2, P1. Sisi penulis (tidak ada `sale`/konsumsi resep) sudah dibahas di **C-13** dan tidak diulang.
- **Bukti:**
  - Penulis hanya memakai `receipt`, `transfer_out/in`, `adjustment`, `opname_diff`, `return_to_vendor` (`credit_note_service`) dan `opening` (`smart_import/records.py:547`), dengan field `total_cost`, `ref_type`, `ref_id`.
  - Pembaca:
    - `inventory_service.py:149,162` (`issue/sale/wastage`, `waste_value` dari `wastage`);
    - `ai_domain/inventory.py:21,103,139-141` (`OUT_TYPES` sale/consumption/production_out/wastage; masuk = `purchase_receive`, sehingga **GR tidak terhitung**; waste selalu kosong);
    - `ai/agent/datasets.py:182-184` (label `purchase_receive/sale/wastage`; field `total_value`, `ref_doc` tidak ada di data);
    - `:336` (metrik wastage = Σ`total_value`).
- **Verifikasi:** TK.
- **Akibat:** KPI waste selalu 0; analisis pemakaian AI mengabaikan pembelian; agen AI diberi kamus field yang salah, sehingga jawabannya kosong tetapi tampak meyakinkan.
- **Perbaikan konkret:** konstanta `MOVEMENT_TYPES` di satu modul (registri seperti `core/collections.py`) dan tes yang memindai literal `movement_type` di kode; perbaiki dataset (`total_cost`, `ref_type/ref_id`).
- **Tes yang membuktikan perbaikan:** tes registri: setiap literal `movement_type` yang dibaca juga punya penulis.
- **Terkait:** C-13, FIN-15, POS-16.

### A2-10 · Sedang · Konversi PR ke PO dan penerimaan RFQ tidak atomik: satu PR bisa menjadi dua PO
- **Pendekatan:** P5.
- **Bukti:**
  - `backend/services/procurement_service.py:177-182`: status PR dicek dengan `count_documents`, lalu PO disisipkan.
  - `:235-238`: `update_many` PR → `converted` **tanpa filter status**.
  - `rfq_service.py:183-235` (`accept_quote`): tanpa cek/CAS status RFQ; terima dua kali → dua PO.
  - `cancel_po`, `send_po` dan `submit`: baca-cek lalu `update_one({"id"})`; `cancel_po` tidak memakai kunci PO yang dipakai GR, sehingga bisa membatalkan PO saat GR sedang diposting.
- **Eksperimen:** E4. Dua `POST /api/procurement/pos` bersamaan dengan `pr_ids=[sama]` → `[200, 200]`, dan dua PO memuat PR itu.
- **Verifikasi:** DE (PR→PO); TK (RFQ, cancel).
- **Akibat:** pembelian ganda ke vendor; GR dan AP ganda bila tidak tertangkap saat penerimaan.
- **Perbaikan konkret:**
  - klaim PR dengan `update_many({"id": {"$in": pr_ids}, "status": "approved"}, {"$set": {"status": "converting", "po_id": new}})`; batalkan bila `modified_count < len(pr_ids)`;
  - `accept_quote` memakai `find_one_and_update({"id": rfq_id, "status": {"$in": [...]}})`;
  - `cancel_po` di dalam `stock_lock("po", [id])` dengan CAS status.
- **Tes yang membuktikan perbaikan:** E4 menghasilkan satu 200 dan satu 400/409.
- **Terkait:** A2-02, A2-11.

### A2-11 · Sedang · Pemeriksaan nomor invoice vendor ganda tidak atomik, dan GR tanpa PO tidak dikunci
- **Pendekatan:** P5.
- **Bukti:**
  - `backend/services/procurement_service.py:365-372`: kunci hanya bila ada `po_id`.
  - `:396-399`: `find_one` invoice `(vendor_id, invoice_no)` lalu insert; tidak ada indeks unik `(vendor_id, invoice_no)` di `core/db.py`.
  - Urutan simpan: JE (`:541`), lalu GR/mutasi/AP, dengan kompensasi hapus keras bila gagal (`:587-592`).
- **Verifikasi:** TK. Tidak dieksperimenkan; polanya sama dengan E4.
- **Akibat:** dua GR untuk invoice yang sama (dua PO berbeda atau tanpa PO) menghasilkan AP ganda. Terdeteksi saat pembayaran/rekonsiliasi vendor.
- **Perbaikan konkret:** indeks unik partial `goods_receipts (vendor_id, invoice_no_norm)` dengan `deleted_at: null`; tangkap `DuplicateKeyError` dan kembalikan 409.
- **Tes yang membuktikan perbaikan:** dua `post_gr` bersamaan dengan invoice sama → satu gagal.
- **Terkait:** A2-10.

### A2-12 · Sedang · Opname menerima hitungan negatif, tidak punya langkah persetujuan, dan baris baru berharga 0
- **Pendekatan:** P5, P1, P9.
- **Bukti:**
  - `backend/services/inventory_service.py:610-647`:
    - `counted_qty` diterima tanpa batas bawah (`:631-633`);
    - baris baru `unit_cost = it.last_cost or it.cost or 0` (`:626`; field itu tidak ada di master, jadi 0);
    - update `{"id"}` tanpa CAS status (`:642`), sehingga bisa menimpa baris sesi yang sudah `submitted` (race dengan submit).
  - `submit_opname` (`:650-703`): JE lalu klaim lalu mutasi; status `submitted` final.
  - Izin `inventory.opname.approve` ada di katalog (`core/perms_catalog.py:54`) tetapi **tidak dipakai di mana pun**.
- **Eksperimen:** E7. `PATCH /opname/{id}/lines` dengan `counted_qty=-5` → 200 (diterima).
- **Verifikasi:** DE.
- **Akibat:** satu orang bisa memposting selisih stok (dan jurnal COGS) tanpa review; hitungan negatif menghasilkan selisih palsu.
- **Perbaikan konkret:** `counted_qty >= 0`; status `submitted → approved` lewat engine (`stock_opname`) sebelum JE/mutasi; `update_one({"id", "status": "in_progress"})`; biaya dari A2-03.
- **Tes yang membuktikan perbaikan:** E7 → 400; submit tanpa approve tidak membuat JE.
- **Terkait:** A2-03, A2-05, FIN-13.

### A2-13 · Sedang · Petty cash: saldo dicek lalu transaksi disisipkan tanpa kunci; dokumen sudah "posted" sebelum jurnal berhasil
- **Pendekatan:** P5.
- **Bukti:**
  - `backend/services/outlet_service.py:454-510`: `cur_bal = petty_cash_balance()` (`:476`), lalu `insert_one` dengan status `posted` (`:501,507`), lalu `post_for_petty_cash` (`:509`).
  - Tanpa `stock_lock`/kunci per outlet; `balance_after` basi pada transaksi bersamaan.
  - Bila JE gagal, dokumen tetap `posted` tanpa JE.
  - Approve replenish sudah CAS (baik).
- **Verifikasi:** TK.
- **Akibat:** saldo petty cash bisa negatif; subledger tanpa JE.
- **Perbaikan konkret:** kunci per outlet (pola `stock_lock`); status `draft → posted` hanya setelah JE; atau `$inc` saldo pada dokumen saldo dengan guard `$gte`.
- **Tes yang membuktikan perbaikan:** dua pembelian bersamaan yang masing-masing ≤ saldo tetapi jumlahnya > saldo → satu ditolak.
- **Terkait:** A2-01.

### A2-14 · Sedang · Urgent purchase menerima total negatif dan gagal 500 bila tanggal kosong; belanja bahan tidak masuk stok
- **Pendekatan:** P1, P5.
- **Bukti:**
  - `backend/services/outlet_service.py:569-637`:
    - `total = Σ it.total` dari klien tanpa batas (`:579`);
    - `payload["purchase_date"]` → `KeyError` (`:589,601`) karena `require_fields` hanya `outlet_id`;
    - item tidak divalidasi ke master dan tidak membuat mutasi stok.
  - JE (`_journal/outlet.py:135-164`) memakai `gl_account_id` per item dari klien.
- **Eksperimen:**
  - E1b: total −75.000 → 200 (disimpan; log forecast guard error ditelan).
  - E1c: tanpa `purchase_date` → **500**. Ini juga melanggar kewajiban `test_ai_action_coverage` (tidak boleh 500).
- **Verifikasi:** DE.
- **Akibat:** dokumen negatif bisa disetujui (jurnal kredit beban, "kas masuk" fiktif); bahan dibeli darurat tidak tercatat di stok, sehingga variance opname.
- **Perbaikan konkret:** `require_fields(payload, "outlet_id", "purchase_date", "items")`; `total > 0` per item; opsi `item_id` untuk bahan, lalu mutasi `receipt` saat approve.
- **Tes yang membuktikan perbaikan:** E1b → 400, E1c → 400.
- **Terkait:** A2-01, A2-09.

### A2-15 · Sedang · Data master ditulis tanpa model dan dihapus atau diubah tanpa cek referensi; dokumen pengadaan dan resep tidak memvalidasi item
- **Pendekatan:** P3, P1.
- **Bukti:**
  - `backend/routers/master.py:180-280`: CRUD generik `dict` mentah; `models/master.py` (Item dengan `unit_default`, `conversion_units`) tidak dipakai.
  - `delete_entity` (`:262-280`) soft-delete item/vendor/outlet tanpa cek referensi (hanya COA yang dicek, `:84`, `:244`).
  - `update_entity` mengizinkan ganti `unit_default` meski sudah ada mutasi.
  - `create_po`/GR non-PO tidak memeriksa `item_id` ada/aktif.
  - `menu_recipe_service.save_recipe` tidak memeriksa item; versi resep dibaca-lalu-tulis.
- **Verifikasi:** TK.
- **Akibat:** stok "yatim" (item terhapus masih bersaldo); satuan berganti diam-diam, sehingga semua saldo lama salah tafsir; resep menunjuk item terhapus dan HPP diam-diam 0.
- **Perbaikan konkret:** model Pydantic per entitas; `delete` → tolak bila ada saldo/dokumen terbuka; `unit_default` hanya bisa diubah lewat migrasi konversi; validasi `item_id` di PO/GR/resep.
- **Tes yang membuktikan perbaikan:** hapus item bersaldo → 409.
- **Terkait:** A2-07, A2-16.

### A2-16 · Sedang · KDO/BDO mencari nama dengan regex tanpa escape, membuat item master otomatis, dan menerima harga dari pemanggil
- **Pendekatan:** P3, P5.
- **Bukti:**
  - `backend/services/kdo_bdo_service.py:193`: `{"name": {"$regex": f"^{name}$", "$options": "i"}}` tanpa `re.escape`. Nama berisi `(`, `+` atau `.` salah cocok atau tidak cocok sama sekali.
  - `:200-219`: item baru `NEW-xxxx`, `active`, langsung disisipkan ke `items` oleh staf dapur (tanpa indeks unik nama, sehingga duplikat saat bersamaan).
  - `:157-160`: "Caller-provided unit_cost wins", sehingga nilai PR bisa diperkecil untuk lolos budget guard dan tier approval.
  - Pembacaan order lewat `iter_orders`/`count_orders` sudah baik (B2).
- **Verifikasi:** TK.
- **Akibat:** master item tercemar duplikat; harga PR tidak mencerminkan harga acuan.
- **Perbaikan konkret:** `re.escape(name)` atau `name_key` ternormalisasi dengan indeks unik; item baru berstatus `pending_review` (tidak aktif) sampai disetujui; `unit_cost` dari harga acuan sourcing (bukan input).
- **Tes yang membuktikan perbaikan:** nama "Telur (Ayam)" dua kali → 1 item.
- **Terkait:** A2-15.

### A2-17 · Sedang · Data pribadi member loyalty se-grup bisa dibaca dan diubah manajer outlet
- **Pendekatan:** P4 (data pribadi, UU PDP), P9. Berbeda dari C-17 (perangkat POS).
- **Bukti:**
  - `backend/routers/admin_loyalty.py:123-260`: daftar, detail, ubah, disable dan enable pelanggan hanya dengan izin `admin.loyalty.read/manage_customers`, tanpa lingkup brand/outlet.
  - `seed/seed_demo.py` memberi peran `OUTLET_MANAGER` kedua izin itu.
  - `routers/outlet.py:217-253` (cari pelanggan) dan `:342` (`verify/{code}`) mengembalikan `phone`/`email`.
- **Verifikasi:** TK. Program loyalty mungkin dirancang lintas brand; temuan ini soal minimisasi akses.
- **Akibat:** setiap manajer outlet bisa mengekspor/mengubah nomor telepon dan email seluruh member grup.
- **Standar:** UU 27/2022 tentang Pelindungan Data Pribadi, prinsip pembatasan tujuan dan minimisasi (Pasal 16) — https://peraturan.bpk.go.id/Details/229798/uu-no-27-tahun-2022. Perlu dikonfirmasi ke konsultan.
- **Perbaikan konkret:** izin `admin.loyalty.*` hanya untuk peran CRM pusat; manajer outlet mendapat tampilan bermasker (`mask_pii` di `services/ai/privacy.py`); `verify` tidak mengembalikan email/telepon penuh.
- **Tes yang membuktikan perbaikan:** `cfs.manager` GET `/api/admin/loyalty/customers` → 403 atau PII bermasker.
- **Terkait:** POS-22, C-17.

### A2-18 · Rendah · Status redemption diubah tanpa CAS dan tanpa pengembalian poin; kompensasi loyalty menghapus baris ledger
- **Pendekatan:** P5, P7.
- **Bukti:**
  - `backend/services/reward_service.py:169-196`: `update_one({"id"})` tanpa syarat status; batal tidak mengembalikan poin/stok.
  - `:271-335`: stok reward atomik (baik), lalu `create_transaction`, lalu insert redemption (bila insert gagal, poin sudah terpotong).
  - `loyalty_service.py:66`: kompensasi = `delete_one` baris ledger.
  - `created_at/expires_at/claimed_at` bertipe `datetime` di redemption/voucher, sedangkan di tempat lain string ISO (`routers/outlet.py`), sehingga perbandingan tanggal campur.
- **Verifikasi:** TK.
- **Perbaikan konkret:** CAS status; pembalikan poin sebagai transaksi `reversal`, bukan hapus; satu tipe tanggal.
- **Terkait:** C-26.

### A2-19 · Sedang · Standar pangan dan pajak belum tercermin di data (perlu dikonfirmasi ke konsultan)
- **Pendekatan:** P8.
- **Bukti:**
  - Item, GR dan mutasi tidak punya field kedaluwarsa, nomor batch/lot, suhu terima, atau status halal/sertifikat supplier (`models/master.py`, `procurement_service._post_gr_unlocked`). Alasan tolak GR "kedaluwarsa" ada, tetapi tidak ada data batch.
  - `_journal/procurement.py`: PPN masukan dibukukan sebagai aset dapat dikreditkan.
  - `rfq_service.py:198-210`: PPN diterapkan ke semua baris tanpa melihat status PKP vendor.
- **Verifikasi:** ST/DG.
- **Akibat:**
  - Penelusuran (recall) bahan per batch tidak mungkin dilakukan.
  - Bila grup tidak berstatus PKP (restoran umumnya subjek PBJT daerah, bukan PPN), PPN masukan seharusnya menjadi bagian biaya persediaan (PSAK 202 ¶11). Dengan pencatatan sekarang, HPP terlalu rendah dan ada aset pajak fiktif.
- **Standar:**
  - PP 86/2019 tentang Keamanan Pangan (ketertelusuran);
  - UU 33/2014 jo. PP 39/2021 Jaminan Produk Halal;
  - UU 1/2022 HKPD (PBJT makanan/minuman);
  - UU PPN Pasal 9 ayat (8);
  - IAS 2 ¶11.

  Semuanya perlu dikonfirmasi ke konsultan.
- **Perbaikan konkret:** field `batch_no`, `expiry_date`, `halal_cert_ref` di baris GR dan mutasi (opsional per kategori); flag `is_pkp` pada entitas legal dan vendor yang menentukan kapitalisasi PPN.
- **Terkait:** A2-03.

### A2-20 · Rendah · Beberapa tanggal "hari ini" memakai UTC, bukan tanggal bisnis
- **Pendekatan:** P7.
- **Bukti:**
  - `backend/routers/procurement.py:277` (scorecard vendor);
  - `rfq_service.py:222` (tanggal kirim PO dari RFQ);
  - `menu_recipe_service` (menu engineering, `date.today()`).

  Home outlet sudah memakai tanggal bisnis (POS-14 baik).
- **Verifikasi:** TK.
- **Akibat:** antara 00:00 dan 07:00 WIB, data jatuh ke hari sebelumnya.
- **Perbaikan konkret:** helper tanggal bisnis yang dipakai `_biz_today()` di inventory.

### A2-21 · Sedang · Katalog harga vendor diperbarui dari PO draft dan tidak punya indeks unik
- **Pendekatan:** P5, P2, P9.
- **Bukti:**
  - `backend/services/procurement_service.py:241-247`: `vendor_item_service.upsert_from_po` dipanggil saat PO **draft** dibuat.
  - `vendor_item_service.upsert_vendor_item` cari-lalu-sisip per (vendor, item, unit) tanpa indeks unik.
  - `mark_unavailable` memfilter tanpa `unit`.
- **Verifikasi:** TK.
- **Akibat:** harga referensi tercemar PO yang tidak jadi; baris ganda pada pembuatan bersamaan.
- **Perbaikan konkret:** upsert hanya dari PO `sent`/GR; indeks unik `(vendor_id, item_id, unit_norm)`; `update_one(..., upsert=True)`.
- **Terkait:** FIN-27, A2-08.

### A2-22 · Tinggi · Deposit reservasi hanya berupa status: tanpa jurnal, tanpa validasi nominal, dan "refunded" otomatis saat dibatalkan
- **Pendekatan:** P8 (PSAK 72 liabilitas kontrak), P5. Berbeda dari C-25 (keterhubungan ke order POS).
- **Bukti:**
  - `backend/services/_reservation/status.py:149-184` (`update_deposit`): `deposit_status`/`deposit_amount` di-`$set` tanpa validasi nominal (boleh negatif), tanpa CAS dan tanpa jurnal.
  - `:85-96`: batal → `deposit_status: refunded` otomatis tanpa bukti pengembalian; no-show → `forfeited` tanpa pendapatan dicatat.
  - `crud.py:196-210`: `PUT` umum juga boleh mengubah `deposit_amount/deposit_status`.
  - `delete_reservation` menghapus reservasi berdeposit tanpa syarat.
  - Tidak ada producer jurnal reservasi di `services/_journal/`.
- **Verifikasi:** TK.
- **Akibat:**
  - DP pelanggan (uang diterima) tidak tercatat sebagai liabilitas.
  - DP tunai bisa "dikembalikan" di sistem tanpa uang keluar.
  - Pendapatan no-show tidak masuk GL.
  - Transfer DP terlihat hanya di rekonsiliasi bank, sedangkan DP tunai bisa tidak terdeteksi.
- **Standar:** PSAK 72 (IFRS 15) liabilitas kontrak/uang muka pelanggan (https://www.ifrs.org/issued-standards/list-of-standards/ifrs-15-revenue-from-contracts-with-customers/).
- **Kontrol ideal:** DP sebagai transaksi kas (Dr Kas/Bank, Cr Uang Muka Pelanggan); refund atau forfeit sebagai transaksi terpisah dengan persetujuan; status turunan dari transaksi.
- **Perbaikan konkret:**
  - `deposit_amount > 0`;
  - `deposit_*` dikeluarkan dari `updatable_fields`;
  - `update_deposit` dengan CAS + producer jurnal `reservation_deposit`;
  - batal → `refund_pending`, bukan `refunded`;
  - hapus ditolak bila deposit `paid`.
- **Tes yang membuktikan perbaikan:** paid → JE liabilitas; cancel → tidak ada `refunded` tanpa transaksi refund.
- **Terkait:** C-25, A1 (GL).

### A2-23 · Rendah · Daftar daily sales membaca field `outlets.brand` yang tidak ada
- **Pendekatan:** P2, P9.
- **Bukti:** `backend/services/outlet_service.py:47-60`: proyeksi `{"brand": 1}` dan `outlet_doc.get("brand", "")`, padahal outlet menyimpan `brand_id`.
- **Verifikasi:** TK.
- **Akibat:** kolom brand di daftar daily sales kosong.
- **Perbaikan konkret:** lookup `brands` via `brand_id`.
- **Terkait:** DB-19.

---

## 4. Diperiksa dan ternyata baik / terbantah

| Area | Hasil | Bukti |
|---|---|---|
| Daily sales: draft unik per outlet+tanggal | Baik: indeks `ds_outlet_date_unique` + lipat DuplicateKey | `core/db.py`; `outlet_service.py:124-399` |
| Daily sales: submit/validate/reject | Baik: CAS status, klaim validasi dengan *stale claim* 300 dtk, SoD, voucher klaim/lepas | `outlet_service.py` |
| Daily sales: lingkup outlet | Baik: `resolve_outlet_filter`/`_load_scoped` di semua route | `routers/daily_sales.py` |
| Daily sales: validasi isi | Baik: tanpa tanggal masa depan, angka ≥0, metode bayar ada | `_validate_draft_payload` |
| Daily sales: tax/service | Konfirmasi C-10: `tax_amount`/`service_charge` masih dari klien (POS-13 sebagian) | – |
| Daily close | Baik: indeks unik `dc_outlet_date_closed`; reopen hanya admin (dicek di service meski route login-saja), menyimpan riwayat (DUP-14, POS-10); `assert_day_open` membekukan hari | `daily_close_service.py:50-128,182-240` |
| Petty cash approve replenish | Baik: klaim CAS | `outlet_service.py` (FIN-05) |
| Transfer send/receive | Baik: CAS status + guard stok negatif; biaya dihitung server (P0-08). Sisa: JE lalu insert per baris tidak atomik (crash → "sending") | `inventory_service.py:305-400` |
| GR atas PO | Baik: kunci per PO, cek over-receipt, CAS status PO, vendor harus ada, cek invoice ganda (non-atomik → A2-11) | `procurement_service.py:365-603` |
| Validasi baris PO (FIN-14) | Baik: qty>0, harga/diskon ≥0, diskon ≤ nilai baris, tarif pajak dinormalisasi | `procurement_service.py:186-200` |
| Lingkup daftar/detail PR & PO | Baik (kecuali ekspor, A2-06) | `routers/procurement.py` |
| Poin loyalty | Baik: ledger unik `(reference_type, reference_id)` + `$inc` atomik dengan guard `$gte`; poin pelanggan tidak bisa negatif | `loyalty_service.py`, `customer_service.py` |
| Identitas pelanggan (POS-05) | Baik: `phone_key` & email unik partial (migrasi `customer_identity_keys`, 0 grup duplikat di seed) | `data_migrations.py`; log harness |
| Stok reward | Baik: `$inc` atomik dengan `stock > 0` | `reward_service.py:316` |
| Klaim voucher di stasiun | Baik: klaim atomik (tipe tanggal campur → A2-18) | `routers/outlet.py` |
| Sourcing/harga acuan | Baik: sadar satuan (`unit_norm`), validasi penawaran, skor supplier (sampel baris 340-400, 505-875) | `sourcing_service.py` |
| KDO/BDO baca | Baik: lewat `kdo_bdo_service.iter_orders/count_orders` (B2) | – |
| Penerima notifikasi (B13) | Baik | – |
| Nama field RFQ (FIN-20) | Baik (status RFQ tetap tanpa CAS → A2-10) | `rfq_service.py:183-235` |
| Home outlet tanggal bisnis (POS-14) | Baik | `routers/outlet.py` |
| Konversi satuan resep | Baik: `cost_recipe` hanya mengonversi dalam dimensi yang sama dan memberi peringatan (`ai_purchasing/units.py` benar) | `menu_recipe_service.py:77-80` |
| JE idempoten (FIN-28/POS-03) | Baik untuk JE; efek samping lain tidak (A2-01/02) | `_journal/_common.py:150-200` |
| Baca stok/mutasi lintas outlet | Terbantah sebagai celah: `/balance` & `/movements` terlingkup (E6 kontrol mengembalikan data kosong untuk RST) | `routers/inventory.py:13-43` |
| Baca master oleh semua user | Terbantah: `_guard_read` per entitas + masker karyawan | `routers/master.py:52-70` |
| Approval tier untuk nilai negatif | Terbantah sebagai bypass: nilai negatif jatuh ke tier tertinggi (konservatif); bypass nyata via netting → A2-04 | `evaluator.py:53-54` |

---

## 5. Status perbaikan lama (P9)

| ID lama | Status @ e89753d | Rujukan |
|---|---|---|
| FIN-05 petty cash approve | Diperbaiki (CAS); jalur purchase masih tanpa kunci | A2-13 |
| FIN-06 urgent purchase SoD/GL | Sebagian: SoD & GL ada; approve ganda merusak subledger | A2-01 |
| FIN-12 harga adjustment dari klien | **Terbuka** | A2-04 |
| FIN-13 opname negatif | **Terbuka** | A2-12 |
| FIN-14 validasi baris PO | Diperbaiki | §4 |
| FIN-15 / POS-16 mutasi konsumsi | Terbuka (C-13) + pembaca salah kosakata | A2-09 |
| FIN-16 tampilan satuan | Sebagian (InventoryHome benar; balance/opname salah) | A2-07 |
| FIN-20 field RFQ | Diperbaiki | §4 |
| FIN-26 konversi satuan | **Terbuka** | A2-07 |
| FIN-27 vendor items dari PO draft | **Terbuka** | A2-21 |
| FIN-28 JE idempoten | Diperbaiki lokal (JE saja); efek samping lain berulang | A2-01, A2-02 |
| DUP-03 helper lingkup | Sebagian: baca ya, tulis persediaan tidak | A2-05 |
| DUP-04 nilai persediaan eksekutif | **Terbuka** | A2-03 |
| DUP-07 metode valuasi | **Terbuka** (≥5 metode) | A2-03 |
| DUP-14 / POS-10 reopen daily close | Diperbaiki | §4 |
| POS-05 identitas pelanggan | Diperbaiki | §4 |
| POS-13 pajak/SC dari klien | Sebagian (konfirmasi C-10) | §4 |
| POS-14 tanggal bisnis home | Diperbaiki (tempat lain masih UTC → A2-20) | A2-20 |
| POS-22 lingkup data member | **Terbuka** | A2-17 |
| DB-19 `outlets.brand` | **Terbuka** | A2-23 |
| B2 baca KDO lewat service | Diperbaiki | §4 |
| P0-08 biaya transfer server | Diperbaiki | §4 |

---

## 6. Matriks cakupan baris A2

Berkas: `KERJA/putaran1/A2-matriks.csv` (kolom sama dengan `inventaris/matriks_cakupan.csv`). Isinya 43 baris koleksi aktif A2 dan
95 baris route A2. Isi sel:
- `✓` = diperiksa, baik;
- `A2-xx` = ada temuan;
- `– alasan` = tidak diperiksa (sampel) atau bukan wilayah A2.

Ringkasan isian:
- koleksi: 27 diperiksa penuh, 4 sebagian, 2 koleksi POS ditandai "– milik C", 10 "– tidak dibaca" (total 43);
- route: 65 diperiksa dengan ✓/ID, 30 "–":
  - impor cerdas, market list, outlet budget, sebagian reservasi, menu master, vendor-items, forecasting;
  - route ini menjadi prioritas putaran 2.

## 7. Saran putaran 2

1. Baca `smart_import/service.py` (19 situs tulis, termasuk commit/rollback penjualan dan stok pembuka) dan `_outlet_budget/*`.
2. Uji DE untuk A2-11 (invoice ganda bersamaan), A2-13 (overdraw petty cash) dan A2-21.
3. Periksa semua entitas engine approval (PR/PO/payment request/transfer) terhadap pola A2-02 bersama A3.
4. Data produksi (baca-saja): jumlah `unit` berbeda per item di `inventory_movements`; adjustment dengan `total_value` ≈ 0;
   `petty_cash_transactions` ganda per `ref_id` (lewat `backend/scripts/schema_diagnose.py`).
