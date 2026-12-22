# ADR-0014: Stempel waktu kanonik, BSON Date hanya untuk koleksi baru, dan buku migrasi data

- Status: Diterima
- Tanggal: 2026-12-13
- Pemilik: backend · Temuan: L-37 (E-59, R1-15), L-40 (E-74), L-58 (R1-18), KP-27, P2-1
- Kode: `backend/core/clock.py`, `backend/core/migrations.py`, `backend/services/data_migrations.py`

## Konteks
ADR-0009 menetapkan tanggal bisnis WIB dan stempel UTC, tetapi stempel tetap ditulis dalam banyak bentuk: teks naif
(`datetime.now()` di rekonsiliasi bank & riwayat job), teks ber-`Z`/ber-offset lain, BSON Date di koleksi yang
dibaca sebagai teks (dan sebaliknya: member dari reservasi bertanggal teks di `customers` yang dikueri dengan
datetime). Perbandingan rentang/urutan teks lintas bentuk salah tanpa galat. Migrasi data saat boot mengubah buku
besar tanpa catatan kapan dan berapa dokumen (R1-18), tanpa kunci saat beberapa worker start bersamaan.

## Keputusan
- Satu helper: `core/clock.py`. Stempel koleksi LAMA = teks UTC ISO-8601 ber-offset `+00:00` (`now_iso()`; nilai dari
  luar dinormalkan `to_utc_iso`). Tanggal bisnis = `YYYY-MM-DD` WIB (`today_str`, `local_date_str`).
- BSON Date (`now_utc()`) hanya untuk koleksi BARU dan dipakai konsisten di seluruh koleksi itu (KP-27); koleksi lama
  yang sejak awal BSON (loyalty/CRM/CMS) tetap BSON. Datetime naif dari MongoDB = UTC (`as_utc`); `serialize`
  menulisnya dengan offset `+00:00`.
- Data lama dinormalkan oleh migrasi idempoten `normalize_time_formats` (stempel → kanonik; tanggal bisnis → WIB)
  dan `backfill_journal_coa_codes` (E-74). Nilai yang akan pindah periode, berada di periode tertutup/terkunci, atau
  berbeda dengan field `period` dokumen TIDAK diubah — dihitung untuk koreksi lewat jurnal di periode berjalan.
- Semua migrasi boot lewat `core/migrations.run_migration`: satu dokumen per migrasi di `schema_migrations` (versi,
  waktu, hasil, jumlah berubah, riwayat run yang mengubah data, galat), kunci sewa antar-proses (proses kedua menunggu
  lalu melewati), mode `every_boot` (migrasi lama, logika tetap) atau `once` per versi (migrasi baru; naikkan versi
  untuk mengulang). Galat dicatat lalu dilempar ulang.

## Konsekuensi
- Kueri rentang/urut teks benar lintas penulis; jejak audit perubahan data oleh migrasi tersedia (legal hold).
- Boot pertama setelah rilis memindai koleksi di `TIME_FORMAT_SPEC` sekali (regex di server); boot berikutnya tidak.
- Utang dilunasi (2026-12-22): 93 helper jam lokal (`_now()`, `_now_iso()`, `NOW()` …) diganti impor `core/clock`
  (`now_iso as _now` / `now_utc`; nilai identik, tipe tersimpan tidak berubah). Jendela "N hari terakhir" atas tanggal
  bisnis = `days_ago_str(N)` (WIB). Penjaga: `tests/test_p4_clock_helpers.py` (helper lokal, jendela UTC, jam naif).
