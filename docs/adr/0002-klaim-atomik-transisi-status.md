# ADR-0002: Transisi status lewat klaim atomik (compare-and-set)

- Status: Diterima
- Tanggal: 2026-12-12
- Pemilik: backend · Temuan: L-05..L-08, L-27..L-33 (R4-A1, A2-02, R1-03), P0-7, P1-7
- Kode: `backend/core/claims.py`, `backend/services/claim_sweeper.py`, `backend/tests/race.py`

## Konteks
Pola `doc = find_one(...)` → cek status di Python → `update_one({"id": ...})` membiarkan dua permintaan bersamaan
(klik ganda, dua penyetuju, retry, agen AI) sama-sama lolos cek lalu sama-sama menjalankan efek samping: jurnal ganda,
pembayaran ganda, saldo kas kecil minus. Audit menghitung hanya 44 dari 171 situs transisi memakai CAS.

## Keputusan
- Setiap transisi status (setujui/posting/bayar/batal/redeem) memakai `core/claims.py`:
  `claim_transition(coll, id, from_status, to_status)` = satu `find_one_and_update` dengan status asal di filter;
  hanya satu pemanggil menang, sisanya `ConflictError` 409 dan tidak ada yang berubah.
- Bila efek samping bisa gagal: `async with claimed(coll, id, asal, antara, akhir)` — status antara (mis. `posting`,
  `voiding`, `redeeming`) selama efek berjalan; gagal → status dikembalikan ke asal dan galat diteruskan.
- Saldo memakai `$inc` bersyarat di filter (mis. `{"outstanding": {"$gte": amt}}`), bukan hitung di Python.
- Dokumen yang macet di status antara (proses mati) dibereskan job `claim_sweeper` (tiap 10 menit): selesaikan bila
  efek lengkap, lepas bila tanpa efek, alarm bila sebagian — selalu lewat CAS dan tercatat di audit_log.
- Gerbang G1 (situs tanpa CAS) dan G6 (penulis status di luar pemilik) hanya boleh turun; target G1 = 0 (P1-7).
- Uji konkurensi offline: `tests/race.py` (`yield_db_ops` + `race`).

## Konsekuensi
- Tepat satu pemenang per transisi; status antara terlihat dan bisa diulang/disapu, bukan "disetujui tanpa jurnal".
- Status antara baru harus ikut di query, index unik parsial (lihat G7) dan penyapu.
- Mesin persetujuan generik masih menulis status koleksi domain secara dinamis (`services/_approval/runtime.py`) —
  aman secara atomik, tetapi kepemilikan tulis belum satu (L-24, diukur G6).
