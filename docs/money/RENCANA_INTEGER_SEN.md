# Rencana implementasi: uang integer sen (ADR-0012)

- Status: F1–F7 selesai (G16/G17/G18 = 0 di seluruh backend); F8 bertahap terpasang (P4, [ADR-0015](../adr/0015-baca-dari-sen-f8-bertahap.md):
  baca dari `_sen`, penjaga tulis, validator, G19); F8 penuh (pensiun cermin) menunggu keputusan pemilik · Tanggal: 2026-12-13
- Temuan: L-38 (E-61, B-11, R1-14, R6-06), P2-8, KP-14 · Dasar commit inventaris: `1fe063f`
- Keputusan: [ADR-0012](../adr/0012-uang-integer-sen.md) · Buku migrasi: [ADR-0014](../adr/0014-stempel-waktu-kanonik-dan-buku-migrasi.md)
- Sumber angka: `python3 scripts/audit_data/money_fields.py` (Markdown) / `--format json` / `--phase F2` / `--g16`.
  Angka di dokumen ini adalah potret; inventaris skrip yang berlaku.

## 0. Ringkas

Uang ledger dan buku pembantu disimpan sebagai **integer sen** di field baru `<field>_sen`; field lama tetap ada
sebagai **cermin rupiah** yang selalu diturunkan dari sen. API, frontend, agen AI, ekspor, Coretax dan e-Bupot tetap
rupiah. Konversi dilakukan per domain dalam 8 PR fase (F1–F8), masing-masing ≤ 50 berkas / 2.000 baris (G14), setelah
perbaikan paralel C1–C6 digabung. Inventaris @`1fe063f`: 63 koleksi, 221 pasangan (koleksi, field), 17 situs `$inc`,
62 situs `$sum`, 29 situs tulis generik yang koleksinya tidak terselesaikan statis, ±1.100 situs `float(`/`round(…, 2)`.

## 1. Fondasi F0 (PR ini — tanpa mengubah modul uang yang ada)

| Berkas | Isi |
|---|---|
| `backend/core/money.py` | API aritmetika (tabel di bawah); murni, tanpa DB/IO, hanya pustaka standar |
| `backend/tests/test_p2_money_core.py` | 99 tes: properti (alokasi Σ persis, round-trip, batas int64), kecocokan dengan `_journal._common._to_sen`, `money_in._sen`, `tax_rules_id.round_rupiah`/`_allocate`, `inc_pipeline` di mongomock, inventaris |
| `scripts/audit_data/money_fields.py` | inventaris field uang dari registri `core/collections.py` + pindai AST kode; peta fase `FASE`; pratinjau G16 |
| `docs/adr/0012-uang-integer-sen.md` | keputusan |

API `core/money.py`:

| Fungsi | Pakai untuk |
|---|---|
| `to_cents(v, rounding=None)` | rupiah (int/Decimal/teks kanonik/float via `repr`) → sen; > 2 desimal tanpa `rounding=` → `MoneyError`; NaN/Inf/bool/teks bebas ditolak; batas int64 |
| `from_cents(c)` / `cents_to_float(c)` | sen → `Decimal` rupiah (ekspor/teks) / float rupiah (respons API, cermin; eksak s.d. 10^15 sen = `MONEY_MAX`) |
| `legacy_to_cents(v)` | data LAMA (float/teks/Decimal128) → sen HALF_UP; `None`/`""` → `None` (backfill saja) |
| `require_cents(v)` | penjaga tipe di batas fungsi (int, bukan bool/float, rentang int64) |
| `sum_cents(xs)` | Σ yang menolak non-int (B-11: teks tidak boleh diam-diam hilang) |
| `mul_qty(qty, harga_sen)`, `apply_rate`, `pct` | qty desimal × harga, tarif 0–1, persen 0–100; dibulatkan sekali (HALF_UP bawaan) |
| `allocate(total, bobot)`, `split_even`, `prorate` | pembagian sisa terbesar (Σ = total persis; identik `tax_rules_id._allocate`) |
| `round_sen`, `round_to_unit(c, 100)` | pembulatan eksplisit; `round_to_unit(c,100)` = `round_rupiah` pajak |
| `per_unit(nilai_sen, qty)` | biaya per satuan turunan (Decimal rupiah, 6 desimal) — tidak pernah dijumlahkan |
| `sen_field`, `dual`, `read_cents`, `sen_ready`, `inc_pipeline` | nama `_sen`; tulis-ganda `{f_sen, f}`; baca dengan cadangan field lama; filter "sudah backfill"; `$inc` atomik sen + cermin |

## 2. Resep standar per koleksi (dipakai setiap fase)

1. **Spesifikasi**: `money_fields.py --phase Fn --format json` → daftar field, penulis, `$sum`/`$inc`, kondisi, index.
   Field lalu dibekukan di `MONEY_SPEC` (modul migrasi fase) — skalar (`total`) dan larik (`lines[].amount`).
   Field yang ternyata bukan uang (hitungan, poin, persen) dicatat sebagai pengecualian di `money_fields.py`.
2. **Penulis** (semua penulis satu koleksi dalam PR yang sama, termasuk seed & smart import): nilai masuk dari model
   `Money` → `to_cents` sekali di service; aritmetika di sen; dokumen ditulis dengan `money.dual(f, c)` (cermin =
   `cents_to_float(c)`). Larik baris: tiap baris `dual`; total = `sum_cents(baris)`, bukan dibulatkan ulang.
3. **`$inc` saldo** (`paid_amount`, `outstanding`, `used_amount`, saldo kas kecil, budget): `update_one({..., **sen_ready(f),
   "$expr": {...syarat dalam sen...}}, inc_pipeline(f, delta_sen))` — tambah sen dan tulis ulang cermin atomik. Syarat
   bersyarat (tidak melebihi sisa) dibandingkan dalam sen tanpa toleransi.
4. **Pembaca domain** (cek status, validasi bayar ≤ sisa, rekonsiliasi): `read_cents(doc, f)` (cadangan field lama untuk
   jendela rolling deploy); toleransi `0.01` dihapus (lihat F2).
5. **Agregasi**: `$sum: "$f_sen"` (dan `$gt/$lt` pada `f_sen`) hanya setelah backfill koleksi itu terverifikasi; hasil
   dibagi 100 di Python lewat `cents_to_float`. Tidak memakai `$round`/`$convert`/`$toDecimal` (mongomock tidak
   mendukung; hasilnya tidak bisa diuji offline).
6. **API & frontend**: respons tetap rupiah (cermin atau `cents_to_float`). Bentuk respons tidak berubah → frontend,
   agen AI, body hint tidak disentuh. Field `_sen` dihapus dari respons (`serialize` + proyeksi) sampai F8.
7. **Jurnal**: `_post_journal` menerima baris `dr_sen`/`cr_sen` (int). Bila semua baris sen: residu harus 0 (tanpa
   penyerapan residu); pemanggil float lama tetap lewat `_to_sen` + penyerapan ≤ (n+1)//2 sen sampai dikonversi.
   `total_dr_sen = Σ dr_sen` (hari ini `total_dr` dijumlahkan float).
8. **Validator**: `collMod` `$jsonSchema` `bsonType: ["int","long","null"]` untuk `f_sen` (null = konvensi "kosong" yang
   sudah ada bersama cermin None), `validationLevel: moderate`, `validationAction` env `MONEY_SEN_VALIDATOR` (bawaan
   `error`; `warn`/`off` darurat). Dipasang `services/_money/validator.py` saat startup SETELAH backfill (P4/ADR-0015);
   mongomock dilewati — diuji di `deploy-e2e` (mongod nyata).
9. **Tes kontrak**: data dibuat lewat fungsi produsen asli; konsumen (laporan, ekspor, dataset AI) dibandingkan dengan
   nilai golden sebelum konversi — respons rupiah harus **identik**, Σ sen harus **persis**.

## 3. Mesin migrasi (dibangun di F1, dipakai ulang F2–F6)

```python
# services/_money/migrate.py (F1) — dipanggil di server.lifespan, TIDAK dibungkus try/except-lanjut
await run_migration(f"money_sen.{coll}", partial(backfill, coll, MONEY_SPEC[coll]),
                    mode=ONCE, version=MONEY_SPEC[coll].version, title=f"ADR-0012: {coll} → integer sen")
```

- **Idempoten & CAS**: dokumen dipilih bila `_money_v ≠ versi`; nilai dihitung `legacy_to_cents`; update bersyarat
  `{"id": .., "_money_v": {"$ne": v}, <field lama = nilai yang dibaca>}` → `$set` semua `f_sen` + `_money_v`. Dokumen yang
  berubah di tengah jalan dilewati lalu dicoba ulang (maks. 3 putaran). Batch 500, urut `_id`.
- **Larik**: baris ditulis ulang utuh (`lines` beserta `*_sen`) dalam update CAS yang sama.
- **Nilai tak terbaca** (teks bebas, NaN): TIDAK menjadi 0 — dihitung `unparsed` (+ contoh `id`, tanpa nilai) di
  `last_result`; dokumen itu tidak bertanda dan migrasi berstatus gagal → startup berhenti (fail-closed, sama dengan cek
  kunci rahasia). Perbaikan data manual lalu boot ulang. Ukur dulu di produksi: `backend/scripts/audit_impact.py`.
- **Default 0**: hanya field penghitung yang memang berawal 0 (`paid_amount`, `used_amount`) — dideklarasikan di spesifikasi.
- **Periode tertutup**: angka tidak berubah (sen = cermin × 100 persis), jadi backfill boleh menyentuh periode tertutup;
  bila `to_cents(f) ≠ legacy_to_cents(f)` (cermin lama > 2 desimal), cermin TIDAK diubah di periode tertutup —
  selisih dilaporkan dan dikoreksi lewat jurnal periode berjalan (aturan ADR-0014).
- **Cek akhir** (dalam fungsi migrasi, sebelum `applied`): Σ `legacy_to_cents(f)` sebelum = Σ `f_sen` sesudah per field;
  0 dokumen tanpa tanda; untuk `journal_entries` tiap JE Σ dr_sen = Σ cr_sen.
- **Mode `repair`**: hitung ulang `f_sen` dari cermin untuk semua dokumen dengan `f_sen ≠ legacy_to_cents(f)` atau tanpa
  tanda, lalu cek akhir yang sama — dipakai setelah rollback lalu maju lagi (jalur operator tanpa ubah kode: §5).
- Backup BSON (`services/backup_service.py`, ADR-0010) wajib sebelum rilis yang membawa migrasi fase.

## 4. Verifikasi pasca-migrasi (setiap fase)

| Cek | Di mana | Ambang |
|---|---|---|
| Σ per field sebelum = sesudah | fungsi migrasi (§3) | persis |
| cermin = sen (`round(f*100) == f_sen`) | job `data_invariants` (cek baru `money_mirror`) | 0 dokumen |
| tiap JE & neraca saldo seimbang | `data_invariants` (toleransi `0.01` → 0 untuk JE sen) | persis |
| buku pembantu = akun kontrol GL (AR, AP, persediaan, aset, kas kecil) | `data_invariants` | 0 sen (hari ini Rp 1 / Rp 1.000) |
| respons API & ekspor tidak berubah | tes golden per fase (CI offline) | identik |
| produksi | `audit_impact.py` (KTR-UANG) sebelum/sesudah rilis | tidak naik |

## 5. Rollback

- **Sebelum F8**: revert PR fase. Field rupiah tetap ditulis (cermin), jadi kode lama membaca data yang benar;
  `_sen` yang tertinggal diabaikan. Maju lagi: kode lama sempat menulis dokumen tanpa `_sen` (tanpa `_money_v`) atau
  mengubah cermin tanpa `_sen` (sen basi), sedangkan `money_sen.<koleksi>` (ONCE) sudah `applied` → pembaca `$sum *_sen`
  salah dan invarian `money_mirror` gagal. Perbaiki dengan mode `repair` (`_sen` = cermin), TANPA ubah kode:
  - env **`MONEY_SEN_REPAIR=1`** saat boot → `migrate_all()` menjalankan repair untuk semua koleksi `MONEY_SPEC` SEBELUM
    melayani (dan sebelum langkah ONCE); cek akhir gagal → server tidak start. Hapus env setelah boot berhasil
    (tiap boot dengan env = pindai penuh);
  - atau CLI saat backend berhenti: **`python -m services._money.migrate --repair`**
    (`docker compose run --rm backend python -m services._money.migrate --repair`) — sama dengan env, exit 1 bila gagal;
    `--check` tetap uji kering baca-saja.
  - Hasil dicatat di `schema_migrations` (`money_sen.repair.<koleksi>`, mode every_boot: `last_changed`, `history`) dan log
    `aurora.money_migrate`. Alternatif butuh rilis: naikkan `CollSpec.version` (backfill penuh, hasil sama).
- **Validator** `error` dilonggarkan dulu ke `warn` (env `MONEY_SEN_VALIDATOR=warn`, atau `off` = validator dicabut saat
  boot); penjaga tulis aplikasi `MONEY_MIRROR_GUARD=warn|off` (darurat). Revert F8 bertahap aman: cermin tetap ditulis.
- **Sesudah F8** (cermin berhenti ditulis): skrip `rebuild_mirror` (cermin = `cents_to_float(f_sen)`) wajib diuji di
  latihan pulih (ADR-0010) sebelum F8 dirilis.

## 6. Fase

Urutan mengikuti ketergantungan jurnal: semua domain memposting ke GL, jadi F1 dulu. Semua fase dimulai **setelah PR
C1–C6 digabung** (mereka mengubah penulis yang sama). Perkiraan berkas = penulis + situs `$sum`/`$inc` koleksi fase +
modul migrasi/invarian + tes; pembaca yang hanya menampilkan cermin tidak disentuh.

| Fase | Koleksi (inventaris) | Penulis | Perkiraan | Bergantung |
|---|---|---|---|---|
| F1 GL/jurnal & aset | `journal_entries`, `recurring_journals`, `fixed_assets` | 4 | 18–22 berkas, ±900 baris | F0, C1 |
| F2 AP/AR/payment | `ar_invoices`, `ap_ledgers`, `credit_notes`, `payment_requests`, `payment_runs`, `payment_run_templates` | 10 | 20–25, ±1.200 | F1, C2 |
| F3 kas/bank & penjualan harian | `daily_sales`, `sales_transactions`, `sales_lines`, `cash_accounts`, `cash_vouchers`, `fund_transfers`, `petty_cash_*`, `bank_recon_sessions`, `daily_close_records`, `urgent_purchases` | 6 | 22–28, ±1.400 | F1 |
| F4 persediaan & pengadaan | `inventory_movements`, `inventory_cost_balances`, `goods_receipts`, `purchase_orders`, `purchase_requests`, `rfqs`, `adjustments`, `transfers`, `opname_sessions` | 7 | 18–24, ±1.300 | F1, F2 |
| F5 payroll, HR & pajak | `payroll_cycles`, `salary_masters`, `employee_advances`, `reimbursements`, `incentive_runs`, `service_charge_periods`, `tax_invoices`, `withholding_transactions`, `ebupot_export_jobs` | 9 | 18–24, ±1.300 | F1, F3 (insentif dari penjualan) |
| F6 loyalty, voucher, reservasi, budget | `reservations`, `vouchers`, `customers`, `loyalty_transactions`, `foc_entries`, `lb_fund_ledger`, `outlet_budgets`, `budget_increase_requests` | 7 | 14–18, ±800 | F1, F3 |
| F7 laporan, ekspor, AI & turunan | `cash_balance_snapshots`, `digest_logs`, `forecast_guard_logs`, `recon_analyses`, `pricelist_analyses`, `anomaly_events`, `system_configs` + dataset AI | 6 | 2 PR × 20–25 (F7a laporan GL/keuangan, F7b AI/ekspor/digest) | F1–F6 |
| F8 pensiun cermin (opsional, keputusan pemilik) | semua koleksi sen | – | 10–15 | F1–F7 + latihan pulih |
| R referensi (tidak dikonversi) | `items`, `menu_items`, `supplier_prices`, `vendor_items`, `market_list_prices`, `purchase_history`, … | – | 0 | – |

Catatan khusus per fase:

- **F1**: `_post_journal` sen (§2.7); `total_dr_sen`; `_finance/balances.py`, `_finance/reports.py`,
  `balance_sheet_service`, `cashflow_service`, `profit_walk_service`, `cash_position_service`, `_period/tax_settlement`,
  `ai_finance/reconcile` → `$sum` `lines.dr_sen`/`cr_sen` (24 situs). Penyusutan aset: `allocate` jadwal (Σ = nilai
  tersusutkan persis; bulan terakhir tidak lagi menyerap sisa float). Mesin migrasi §3 + cek `money_mirror`.
- **F2**: hapus toleransi `0.01` @`1fe063f`: `services/_ar/receipt.py:75,118,153,156` (bayar ≤ sisa + 0,01 → R6-06),
  `services/payment_service.py:282,329`, `services/_finance/ap_settlement.py` (8 situs, 26–82); `$inc` 11 situs (receipt, write_off,
  ap_settlement, credit_note) → `inc_pipeline`. Tes R6-06: bayar 224.000,01 atas sisa 224.000 ditolak. AR/AP = GL persis.
  *Status P3/F2: selesai* (+ `ar_receipts`; tes `backend/tests/test_p3_money_f2.py`, golden dari kode sebelum konversi).
  Tidak dikonversi: `ar_invoices.lines.unit_price` & `credit_notes.lines.unit_cost` (tarif, ADR-0004), `ppn_terms.*` &
  `lines.dpp_faktur/dpp_nilai_lain` (F5), `goods_receipts.paid_amount/credited_amount` (F4, toleransi GR tetap sampai F4).
  Saldo nol yang hanya berubah lewat `inc_pipeline` (`credited_*`, `refunded_amount`, `written_off_amount`,
  `debit_note_amount`, `total_wht`) ditulis `<f>_sen: 0` tanpa cermin — sama dengan hasil migrasi `zero_default`; cermin
  muncul saat pertama berubah (respons API tidak berubah). Invarian `ar_control`/`ap_control` toleransi 0.
- **F3**: tutup B-11 — body draft `routers/daily_sales.py` dari `dict` ke model `BodyIn` (`Money`), normalisasi
  `revenue_buckets[].amount` (teks lama dilaporkan migrasi, bukan dibuang), `$sum` insentif `_hr/incentive.py` &
  `_hr/service_charge.py` ke `_sen`. Toleransi invarian kas harian Rp 1 → 0. `$inc` `outlet_service.py` (2).
- **F4**: `_inventory/valuation.py`: `value_sen` otoritatif, keluar = `prorate(value_sen, qty_keluar, qty)`; stok habis
  → nilai 0 persis; `avg_cost`/`unit_cost` tetap tarif desimal (ADR-0004). Biaya tambahan GR/landed cost dibagi `allocate`.
  Invarian persediaan Rp 1.000 → 0 (GL persediaan = Σ `value_sen`).
- **F5**: angka pajak tidak boleh berubah: PPh 21 TER (`_pph21`, PKP turun ke ribuan), PPN `compute_ppn_document`
  (tingkat dokumen lalu `allocate`), e-Faktur/e-Bupot tetap rupiah. Golden test: slip, CSV e-Faktur, XML e-Bupot
  identik byte. Payroll: pembulatan per komponen sesuai aturan yang ada, total = Σ komponen.
- **F6**: DP reservasi & refund parsial (`_reservation/deposit.py`), `vouchers` nilai/terpakai, `outlet_budgets` (`$inc`
  `_outlet_budget/increase.py`), `lb_fund_ledger` (3 `$sum`). Poin loyalty bukan uang (tidak dikonversi).
- **F7**: tipe field dataset AI `F(path, "money")` membaca `_sen` dan mengembalikan rupiah; ekspor lewat `from_cents`
  (teks tepat 2 desimal di `core/export_safe.py`); turunan (snapshot, digest) ditulis dari sen. `smart_import/records.py`
  & penulis generik (`routers/master.py`, `routers/data_management.py`, `excel_import_service`) dipastikan tidak bisa
  menulis koleksi sen tanpa `dual` (koleksi uang sudah `LEGAL_HOLD` → impor ditolak; sisanya lewat G17).
  *Status P3/F7: selesai* (F7a laporan GL/keuangan, F7b AI/ekspor/digest; tes `test_p3_money_f7a.py`/`_f7b.py`).
  Masuk `MONEY_SPEC`: `cash_balance_snapshots`, `forecast_guard_logs`; turunan lain tetap rupiah (alasan di spec.py).
  Harga satuan/tarif, persen, estimasi & kalkulator pajak ditandai `# money-ok: alasan` (bukan nominal ledger).
- **F8 bertahap** — *Status P4: selesai* ([ADR-0015](../adr/0015-baca-dari-sen-f8-bertahap.md), tes
  `test_p4_f8_read_from_sen.py`): `core/money_guard.py` menghidrasi cermin dari `_sen` pada setiap baca koleksi sen
  (find/find_one/find_one_and_*; `serialize` juga), menolak tulis yang memecah pasangan (cermin tanpa sen, cermin ≠ sen,
  `$inc`/`$mul` cermin/sen, `$unset` sebelah → 500 `MONEY_MIRROR_VIOLATION`; env `MONEY_MIRROR_GUARD`), validator
  `$jsonSchema` `error` (env `MONEY_SEN_VALIDATOR`), gerbang G19 (filter/sort/proyeksi/aggregate pada cermin; baseline
  awal = situs domain yang belum pindah — hanya boleh turun; kini 0: analitik CRM, settlement GR, rekonsiliasi AI,
  impor cerdas, payment run & migrasi membaca `_sen` — `test_p4_g19_sen_reads.py`). Cermin TETAP ditulis.
- **F8 penuh**: hanya bila pemilik memutuskan (G19 = 0 dulu): cermin berhenti ditulis, respons dari `cents_to_float`.

Kriteria selesai tiap fase: koleksi fase 0 situs G16/G17/G18 baru; `money_fields.py --phase Fn` menunjukkan semua penulis
menulis `_sen`; seluruh daftar tes CI offline lulus; verifikasi §4 hijau di staging (data salinan produksi).

## 7. Gerbang ratchet (terpasang di `gates.py` sejak P3; baseline di `tests/audit_gates_baseline.json`)

| Gerbang | Definisi | Detektor | Baseline @`1fe063f` |
|---|---|---|---|
| **G16** aritmetika float pada uang | `float(` atau `round(…, 2)` di `services/`+`routers/` yang argumennya/targetnya nama field uang (`money_fields.is_money`); `core/money.py` dikecualikan; pengecualian beralasan `# money-ok: alasan` | `money_fields.g16_sites` (`--g16`) | 1.101 (hanya boleh turun) |
| **G17** tulis-ganda tidak lengkap | di koleksi yang dideklarasikan sen (usulan `Coll(..., money_sen=(...))` di `core/collections.py`), situs tulis yang mengisi `f` tanpa `f_sen` (insert/`$set`/`$inc`), atau `$inc` pada field uang tanpa `inc_pipeline` | perluasan `money_fields.analyze` (sudah memetakan penulis per field) | 0 (mulai berlaku per koleksi saat fasenya digabung) |
| **G18** agregasi/perbandingan rupiah lama | di koleksi sen: `$sum`/`$inc`/`$gt`/`$gte`/`$lt`/`$lte` pada `f` tanpa sufiks; atau `* 100`/`/ 100`/`int(round(` pada nama uang di luar `core/money.py` | `money_fields` (`sum_sites`, `cond`) + pola AST | 0 |
| **G19** baca cermin di sisi Mongo (P4) | di koleksi sen, di luar G18: filter kesamaan/`$in`/`$exists`/`$ne`, `sort`, proyeksi cermin tanpa `_sen`, `distinct`, `"$f"` di tahap aggregate | `money_fields.SenScan` (`--list G19`) | 18 → **0** (P4 G19, `test_p4_g19_sen_reads.py`; migrasi boot pra-backfill `# money-ok`) |

Usulan tambahan non-gerbang: tes `test_p2_money_core.py::test_inventory_every_money_collection_has_a_phase` (sudah ada)
memaksa koleksi uang baru dipetakan ke fase.

## 8. Risiko & mitigasi

| Risiko | Mitigasi |
|---|---|
| **Terbesar: cermin dan `_sen` menyimpang** selama masa campuran karena penulis di luar `core/money` (seed, impor generik, merge duplikat AI Steward, agen paralel yang menambah penulis baru) | semua penulis satu koleksi dalam 1 PR (inventaris), G17, cek harian `money_mirror`, validator `$jsonSchema`, mode `repair` |
| Galat ×100 (sen tampil sebagai rupiah atau sebaliknya) | sufiks `_sen` wajib, API tetap rupiah, `require_cents` di batas fungsi, golden test respons identik |
| `$inc` pada dokumen belum ter-backfill saat rolling deploy | backfill di startup sebelum melayani + `sen_ready` dalam filter `$inc` (update ditolak, bukan salah hitung) |
| Pergeseran angka pajak | fungsi pajak tidak diubah; hanya representasi; golden e-Faktur/e-Bupot/PPh 21 |
| Uji offline terbatas (mongomock tanpa `$round`/`$convert`/`$jsonSchema`) | aplikasi tidak memakai operator itu; validator diuji di `deploy-e2e` |
| Konflik dengan perbaikan paralel | fase dimulai setelah C1–C6 digabung; satu fase = satu PR kecil |
| Durasi backfill koleksi besar (`journal_entries`, `inventory_movements`) | batch 500, ukur jumlah dokumen dengan `schema_diagnose.py`/`audit_impact.py` sebelum rilis |

## 9. Catatan dokumentasi (untuk orkestrator)

- CLAUDE.md (Backend → Data): "Uang: aritmetika lewat `core/money.py`; ledger/buku pembantu menyimpan `<field>_sen`
  int (cermin rupiah via `money.dual`/`inc_pipeline`), API tetap rupiah — ADR-0012, rencana
  `docs/money/RENCANA_INTEGER_SEN.md`, inventaris `scripts/audit_data/money_fields.py`."
- DEPLOY.md (per rilis fase): backup BSON sebelum upgrade; boot pertama menjalankan `money_sen.<koleksi>`
  (lihat `schema_migrations`); bila gagal karena nilai tak terbaca, server tidak start → perbaiki data atau kembali ke
  rilis sebelumnya (aman, cermin rupiah utuh).

## 10. Perlu verifikasi konsultan pajak

Representasi tidak mengubah aturan, tetapi dua titik dipastikan sebelum F5: (a) PPN dihitung tingkat dokumen lalu
dibagi ke baris dengan sisa terbesar (`compute_ppn_document`) — sudah ditandai "perlu verifikasi konsultan" di kode;
(b) pembulatan rupiah penuh HALF_UP (PER-11/PJ/2025 Ps. 129) dan PKP PPh 21 turun ke ribuan tetap berlaku untuk semua
komponen yang dikonversi.
