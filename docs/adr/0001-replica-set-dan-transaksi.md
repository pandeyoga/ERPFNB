# ADR-0001: MongoDB replica set `rs0` dan transaksi multi-dokumen untuk alur uang

- Status: Diterima
- Tanggal: 2026-12-12
- Pemilik: pemilik produk (KP-11) · Temuan: L-19, L-20 (R1-05, R1-10), P1-13
- Kode: `docker-compose.yml`, `deploy/install.sh`, `backend/core/tx.py`, `backend/core/db.py`

## Konteks
MongoDB berjalan standalone: tidak ada transaksi, `retryWrites` tidak berlaku, tidak ada oplog. Alur uang menulis
beberapa dokumen berurutan (GR → mutasi stok → hutang → jurnal; payment run → payment → jurnal; posting payroll →
jurnal → cicilan kasbon; penerimaan AR). Galat atau proses mati di tengah meninggalkan data setengah jadi, dan
kompensasi manual bisa gagal sendiri. Pemilik memilih replica set 1 node sekarang, 3 node dalam 6–12 bulan.

## Keputusan
- MongoDB = replica set 1 node `rs0` (`mongod --replSet rs0`; healthcheck menjalankan `rs.initiate` sekali).
  Backend memakai `MONGO_URL=...?directConnection=true` (tidak bergantung nama host anggota; tetap jalan bila
  dikembalikan ke standalone). Upgrade instalasi lama otomatis lewat `install.sh` (backup → buat ulang container).
- Alur multi-dokumen ditulis di `async def _write()` lalu `await run_in_transaction(_write)` (`core/tx.py`):
  read concern `snapshot`, write concern `majority`, diulang utuh pada `TransientTransactionError` (maks 30 dtk).
- Sesi tidak diteruskan manual: koleksi dari `get_db()` menyuntikkan `session=` selama transaksi (contextvar).
- Klaim & validasi sebelum transaksi; notifikasi/hook sesudah commit (lewat outbox, ADR-0003); kunci `stock_lock`
  diambil sebelum transaksi; tanpa `asyncio.gather` operasi DB di dalam transaksi; `DuplicateKeyError` tidak
  ditangkap lalu dilanjutkan di dalam transaksi.
- Standalone/mongomock: fallback tanpa transaksi + peringatan sekali; kompensasi lama hanya `if not tx_active()`.

## Konsekuensi
- Alur uang tersimpan utuh atau tidak sama sekali; oplog memungkinkan backup konsisten (`mongodump --oplog`,
  ADR-0010) dan change stream di masa depan.
- 1 node = tanpa failover/HA; oplog memakai ±5 % disk (min ±1 GB); upgrade butuh jeda 5–15 menit.
- Tes offline (mongomock) tidak membuktikan atomisitas; pakai `tests/fake_tx.py` dan uji di replica set nyata.
- Pindah ke 3 node: ganti `MONGO_URL` ke `replicaSet=rs0` + daftar anggota (ADR baru).

## Alternatif yang ditolak
Tetap standalone + kompensasi manual: kompensasi tidak atomik dan tidak menolong bila proses mati (R1-10).
