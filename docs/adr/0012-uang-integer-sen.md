# ADR-0012: Uang di ledger & buku pembantu disimpan sebagai integer sen (int64)

- Status: Diterima
- Tanggal: 2026-12-13
- Pemilik: pemilik (KP-14) + backend · Temuan: L-38 (E-61, B-11, R1-14, R6-06), P2-8
- Kode: `backend/core/money.py`, `backend/services/_money/*.py`, `scripts/audit_data/money_fields.py`, `backend/core/migrations.py`
- Rencana fase, migrasi, gerbang: `docs/money/RENCANA_INTEGER_SEN.md` · inventaris: `python3 scripts/audit_data/money_fields.py`

## Konteks
Uang dihitung & disimpan sebagai float/teks di hampir semua jalur; Decimal hanya di gerbang jurnal (`_to_sen`). Akibat:
selisih bulat buku pembantu vs GL, `$sum` mengabaikan teks (dasar insentif kurang, B-11), toleransi 1 sen membuat
terbayar > total (R6-06), toleransi Rp 1/Rp 1.000 di rekonsiliasi harian. Inventaris @`1fe063f`: 63 koleksi, 221 field
uang, 17 situs `$inc`, 62 situs `$sum`, ±1.100 situs `float(`/`round(…, 2)` pada nilai uang. Modul uang belum dipakai
di produksi; enam perbaikan P2 lain sedang mengubah modul yang sama → konversi bertahap per domain, bukan sekaligus.

## Keputusan
1. **Representasi**: integer sen (Rp 1 = 100 sen; Python `int`, BSON int32/int64) di field BARU bersufiks `_sen`
   (`total` → `total_sen`, `lines[].amount_sen`). Makna field lama tidak diganti: tanpa sufiks = rupiah. Alasan: masa
   campuran tidak ambigu (×100 tidak bisa tertukar diam-diam), tiap dokumen bisa dicek `field × 100 = field_sen`,
   rollback = berhenti membaca `_sen`. Field lama menjadi **cermin** rupiah yang selalu diturunkan dari sen
   (`money.dual`, `money.inc_pipeline`) sampai fase pensiun cermin (F8). Decimal128 ditolak (tidak JSON-native,
   mongomock terbatas, aritmetika Python tetap perlu konversi).
2. **Batas konversi**: API, frontend, agen AI (body hint, usulan aksi), ekspor, Coretax/e-Bupot tetap **rupiah desimal
   ≤ 2 digit** (tipe `Money` P1-10). Konversi hanya di service: masuk `to_cents` setelah validasi model, keluar
   `from_cents`/`cents_to_float`. API sen ditolak: menyentuh ±600 berkas frontend + agen + ekspor sekaligus dengan risiko
   ×100 yang tidak terdeteksi tipe. Float rupiah tepat (round-trip) sampai Rp 10 triliun = `MONEY_MAX`.
3. **Aritmetika** hanya lewat `core/money.py` (eksak, pecahan rasional, dibulatkan SEKALI dengan mode eksplisit; >2
   desimal tanpa `rounding=` ditolak; NaN/Infinity/teks/bool ditolak; hasil dicek rentang int64):
   - bawaan HALF_UP (setengah menjauhi nol) — sama dengan gerbang JE `_to_sen` dan `money_in._sen`;
   - pajak mengikuti aturan resmi yang sudah ada di kode: rupiah penuh HALF_UP (`tax_rules_id.round_rupiah`,
     PER-11/PJ/2025 Ps. 129 = `round_to_unit(c, 100)`), PKP turun ke ribuan (`_pph21`), PPN tingkat dokumen lalu dibagi;
   - pembagian (diskon header, PPN/DPP per baris, service charge, cicilan, penyusutan, biaya tambahan GR): `allocate`
     sisa terbesar — Σ bagian = total persis, identik dengan `tax_rules_id._allocate`; HALF_EVEN hanya angka analitik
     yang tidak diposting;
   - qty desimal × harga: `mul_qty` per baris, total dokumen = Σ baris (tidak dibulatkan ulang); persen `pct`/`apply_rate`.
4. **Harga satuan**: harga ketikan dokumen (PO/GR/AR, Money 2 desimal) → `_sen`. Biaya per satuan TURUNAN (`avg_cost`,
   `unit_cost` per satuan dasar) tetap tarif desimal, tidak pernah dijumlahkan; yang otoritatif `value_sen` + qty.
   Rata-rata bergerak (ADR-0004): nilai keluar = `prorate(value_sen, qty_keluar, qty_di_tangan)`; stok habis = sisa nilai
   persis (tanpa sen yatim). Referensi harga (sourcing, menu, price list) tetap desimal, dikonversi di titik pakai.
5. **Migrasi per koleksi** (fase di rencana): backfill `<f>_sen = legacy_to_cents(<f>)` idempoten (CAS per dokumen,
   hanya yang belum bertanda), lewat buku migrasi ADR-0014 (`run_migration("money_sen.<koleksi>", …, mode=ONCE,
   version=n)`), saat startup sebelum melayani. Teks non-numerik dilaporkan, tidak menjadi 0. Semua penulis
   satu koleksi pindah di PR yang sama. Urutan: backfill → tulis-ganda → pembaca domain ke `_sen` → `$sum`/kondisi
   ke `_sen` (toleransi 0,01 dihapus) → validator `$jsonSchema` `bsonType: [int, long]` (`warn` → `error`).
6. **Verifikasi tiap fase** (job `data_invariants`, nol toleransi untuk koleksi yang sudah sen): Σ per field sebelum =
   sesudah; 0 dokumen dengan `to_cents(field) ≠ field_sen`; tiap JE dan neraca saldo seimbang persis; buku pembantu
   AR/AP/persediaan/aset = saldo akun kontrol GL persis.
7. **Rollback**: sebelum F8 cukup revert PR fase (field rupiah tetap ditulis-ganda); maju lagi → backfill mode `repair`
   (hitung ulang `_sen` yang ≠ cermin). Sesudah F8: bangun ulang cermin dari `_sen` (skrip diuji sebelum F8). Backup
   BSON sebelum tiap migrasi (ADR-0010).

## Konsekuensi
- Σ baris = total dan GL = buku pembantu persis; `$sum` tidak bisa diam-diam mengabaikan nilai; R6-06 hilang.
- Biaya: field ganda selama transisi, 8 PR fase (≤ 50 berkas / 2.000 baris, G14); cermin bisa menyimpang bila ada
  penulis di luar `core/money` → usulan gerbang G16–G18 + cek cermin harian. Valas tidak dicakup (semua IDR).
