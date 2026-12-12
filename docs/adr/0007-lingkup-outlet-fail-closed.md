# ADR-0007: Lingkup outlet fail-closed

- Status: Diterima
- Tanggal: 2026-12-12
- Pemilik: pemilik ("akun back-office bisa dibatasi per outlet/brand") · Temuan: S-09, S-23, S-33 (R6-02), P0-10, P1-16
- Kode: `backend/core/security.py`, `backend/services/_finance/scope.py`

## Konteks
`enforce_outlet_scope` meloloskan permintaan bila `outlet_id` kosong (fail-open); route per-id membaca dokumen toko
lain tanpa cek; aturan "semua toko" berbeda di beberapa tempat. Matriks otorisasi menemukan 27 kasus lintas lingkup.

## Keputusan
- Satu model lingkup di `core/security.py`. Pengguna tingkat Group = izin `*`, `outlet_ids` berisi `*`, atau
  `outlet_ids` mencakup SEMUA toko aktif; selain itu terbatas pada daftar tokonya.
- Default menolak: dokumen tanpa toko = dokumen tingkat Group → hanya untuk pengguna Group.
- Route per-id memakai `load_scoped(coll, id, user)` → dokumen di luar lingkup = 404 (tidak membocorkan
  keberadaan). `enforce_outlet_scope` dipanggil hanya bila nilai filter diberikan; daftar memakai
  `scoped_outlet_ids`. Dataset AI menambahkan lingkup sebagai syarat terakhir (`$and`).
- Pengguna dimuat lewat `load_active_user` di semua kanal (HTTP, bot WA/Telegram, otomasi): nonaktif/terhapus ditolak.
- Buku besar memakai `LedgerScope` (`services/_finance/scope.py`) dengan definisi Group yang sama.

## Konsekuensi
- Kesalahan lupa mengisi toko berakhir dengan "tidak terlihat", bukan bocor lintas toko.
- Pengguna toko tidak melihat dokumen pusat; dokumen yang memang milik toko wajib menyimpan `outlet_id`.
- Penegakan masih per handler; penegakan di lapisan data untuk semua baca/daftar/ekspor = P1-16 (diukur G3/G8).
