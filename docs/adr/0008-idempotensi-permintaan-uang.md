# ADR-0008: Idempotensi permintaan uang lewat `Idempotency-Key`

- Status: Diterima
- Tanggal: 2026-12-12
- Pemilik: backend · Temuan: L-09, S-18 (R4-18, R1-04), P0-15, P1-15
- Kode: `backend/core/idempotency.py`, `frontend/src/lib/idempotency.js`

## Konteks
Retry setelah timeout (jaringan outlet seluler), klik ganda, atau agen AI yang mengulang membuat voucher kas,
penerimaan AR, kas kecil dan urgent purchase ganda. Agen AI sudah mengirim header `Idempotency-Key`, tetapi server
tidak membacanya (kontrol palsu).

## Keputusan
- Klien mengirim satu kunci unik PER AKSI PENGGUNA (bukan per percobaan) lewat header `Idempotency-Key`, atau field
  body `idempotency_key`/`client_request_id`. Frontend: `lib/idempotency.js` + `AsyncButton` pada tombol simpan uang.
- Server: `core/idempotency.run_once(scope, key, user_id, payload, run, load)` menyimpan catatan di
  `idempotency_keys` dengan `_id` deterministik sha256(pengguna, alur, kunci) — keunikan dijamin MongoDB.
- Ulangan setelah sukses → hasil pertama diputar ulang (`idempotent_replay: true`) tanpa efek baru; saat percobaan
  pertama masih berjalan → 409; kunci sama dengan isi berbeda → 422; percobaan yang gagal menghapus catatannya.
- Tanpa kunci → perilaku lama. Catatan disimpan 2 hari (retensi registri).
- Dipakai: voucher kas (termasuk `post_now`), penerimaan AR, kas kecil, urgent purchase. Perluasan ke semua POST
  uang (middleware umum) = P1-15; cakupannya diukur gerbang G11.

## Konsekuensi
- Retry aman untuk alur yang sudah dipasang; respons ulang identik bagi klien.
- Alur uang lain masih bergantung pada klaim atomik (ADR-0002) / index unik bisnis untuk menolak duplikat.
- Kunci per pengguna: dua pengguna berbeda dengan kunci sama tidak saling memblokir.
