# ADR-0010: Backup BSON lossless dan latihan pulih ke database baru

- Status: Diterima
- Tanggal: 2026-12-12
- Pemilik: pemilik (KP-12: backup lokal dulu, `.env` tidak ikut arsip) · Temuan: L-21 (R1-06, R4-33), S-24, P1-14
- Kode: `backend/services/backup_service.py`, `backend/scripts/restore_drill.py`, `deploy/restore-drill.sh`, `deploy/install.sh`

## Konteks
Ekspor JSON mengubah datetime/ObjectId/Decimal128 menjadi teks dan membuang `_id`; "restore" dari JSON membuat query
tanggal diam-diam kosong. Dump per koleksi bisa tidak konsisten bila ada tulisan saat backup. Backup tidak pernah
dicoba dipulihkan. Arsip lama menyertakan `.env` (berisi `JWT_SECRET`, kunci enkripsi).

## Keputusan
- Backup aplikasi (Admin › Data Management) menulis BSON asli dengan tata letak `mongodump` + `manifest.json`
  (`services/backup_service.py`); kompatibel `mongorestore`. Pemulihan lewat aplikasi memvalidasi arsip penuh dulu,
  membuat backup pra-pemulihan, dan hanya memulihkan koleksi terdaftar; index milik `ensure_indexes`.
- Backup harian `install.sh` (cron 02:30, simpan 14 hari): replica set → `mongodump --archive --gzip --oplog`
  (konsisten titik-waktu); `.env` TIDAK ikut — disimpan terpisah oleh pemilik.
- Latihan pulih `deploy/restore-drill.sh` + `backend/scripts/restore_drill.py` SELALU memulihkan ke database baru,
  lalu memverifikasi jumlah dokumen per koleksi, jurnal posted seimbang, ada pengguna aktif. Cron triwulanan.
- Pemulihan sungguhan `--swap`: backend dihentikan → pulih ke DB baru → verifikasi → `DB_NAME` diganti; tidak sehat
  dalam 5 menit → kembali otomatis; `--rollback` dan `--drop-old` eksplisit.

## Konsekuensi
- Backup terbukti bisa dipulihkan dan tipe data utuh; database aktif tidak pernah ditimpa saat latihan.
- Backup masih di server yang sama: hilangnya disk/VPS = hilang semua; salinan luar server ditunda (KP-12).
- Latihan butuh ±1,5× ukuran database ruang disk; folder upload dibackup terpisah.
