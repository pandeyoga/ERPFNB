# ADR-0015: F8 bertahap — uang dibaca dari `_sen`, cermin rupiah tetap ditulis, selisih ditolak

- Status: Diterima
- Tanggal: 2026-12-13
- Pemilik: pemilik (keputusan P4 "F8 bertahap") + backend · Temuan: L-38, KP-14 · Lanjutan [ADR-0012](0012-uang-integer-sen.md)
- Kode: `backend/core/money_guard.py`, `backend/core/db.py`, `backend/services/_money/validator.py`, `backend/services/_money/migrate.py`, `backend/services/backup_service.py`, `.github/scripts/deploy-e2e.sh`

## Konteks
F1–F7 (ADR-0012) menyimpan `<f>_sen` int di 50 koleksi `MONEY_SPEC` + cermin rupiah `<f>` lewat `money.dual` /
`inc_pipeline`; G17/G18 = 0. Tetapi pembaca & respons API masih memakai cermin: cermin yang menyimpang dari sen (penulis
di luar aplikasi, rollback, bug baru) tetap tampil dan dipakai, dan baru terlihat di invarian harian `money_mirror`.
Pemilik memutuskan F8 BERTAHAP: semua pembacaan nominal & respons dari `_sen`; cermin TIDAK dihapus dan TETAP ditulis;
selisih ditolak saat tulis atau dialarmkan. F8 penuh (pensiun cermin) tidak dikerjakan.

## Keputusan
1. **Baca di lapisan DB** (`core/money_guard.py`, dipasang `core/db._bind`): dokumen `find_one`,
   `find_one_and_update/replace/delete` dan kursor `find` koleksi `MONEY_SPEC` dihidrasi `<f>` =
   `cents_to_float(<f>_sen)` (skalar, sub-dokumen, larik & larik bersarang). Tanpa `_sen` → apa adanya; `<f>` tidak ada +
   sen 0 → tidak ditambahkan (bentuk respons tetap). `aggregate`/`distinct` tidak dihidrasi → pipeline wajib `_sen`.
   `serialize()` juga menurunkan cermin dari `<k>_sen` sebelum membuangnya (dokumen in-memory).
2. **Penjaga tulis** pada koleksi yang sama: cermin tanpa `_sen` (dan sebaliknya) di satu operasi, cermin ≠ sen/100,
   `$inc/$mul/$min/$max` pada cermin/sen, `$unset` sepihak, pipeline yang menghitung cermin bukan dari sen →
   `MoneyMirrorError` → HTTP 500 `MONEY_MIRROR_VIOLATION` + log error (bug kode, bukan input). Darurat: env
   `MONEY_MIRROR_GUARD=warn|off`. Pengecualian HANYA lewat `money_guard_bypass("alasan")` eksplisit & tercatat: mesin
   migrasi/repair/verifikasi (`_money/migrate.py`) dan backup/pulih BSON lossless (`backup_service.py`). Impor Data
   Management lewat `with_sen` menurunkan cermin dari sen (tanpa bypass).
3. **Validator MongoDB** (`services/_money/validator.py`, boot setelah migrasi uang): `$jsonSchema` `*_sen`
   `bsonType: [int, long, null]` (null = konvensi "kosong" yang sudah ada bersama cermin None), `validationLevel:
   moderate`, `validationAction` dari env `MONEY_SEN_VALIDATOR=error|warn|off` (off = dicabut); validator lain digabung
   `$and`. Diuji di `deploy-e2e.sh` (mongod asli; mongomock dilewati).
4. **Gerbang G19** (ratchet): filter kesamaan/`$in`/`$exists`/`$ne`, sort, proyeksi tanpa `_sen`, `distinct` dan
   `"$<cermin>"` aggregate di luar G18. Baseline awal = situs domain yang menunggu dipindah ke `_sen`.
5. Invarian `money_mirror` tetap status `fail` → alarm Finance; pesannya menyebut langkah repair.

## Konsekuensi
- Selisih cermin ↔ sen tidak bisa lagi masuk lewat aplikasi; respons API selalu = sen walau cermin tersimpan basi.
- Biaya: satu pembungkus per koleksi uang (tanpa query tambahan; hidrasi O(ukuran dokumen)); penulis baru yang lupa
  `dual` gagal keras di tes (semua tes lewat `get_db()` memakai penjaga yang sama).
- **Rollback**: rilis sebelumnya tetap aman — cermin selalu ditulis, jadi kode lama membaca data yang benar; `_sen` dan
  validator (hanya membatasi tipe `*_sen`) tidak mengganggu kode lama. Darurat tanpa rollback: `MONEY_MIRROR_GUARD=warn`
  / `MONEY_SEN_VALIDATOR=warn|off`; selisih yang lolos dari penulis yang hanya menulis cermin → `MONEY_SEN_REPAIR=1`
  (sen dari cermin, ADR-0012 §7); cermin yang diubah di luar aplikasi → kembalikan cermin = sen/100 (jangan repair).
- Lanjutan: domain memindahkan situs G19 ke `_sen` (angka hanya turun); F8 penuh tetap keputusan pemilik terpisah.
