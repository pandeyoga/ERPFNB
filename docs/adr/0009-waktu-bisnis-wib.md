# ADR-0009: Waktu bisnis WIB, stempel waktu UTC

- Status: Diterima
- Tanggal: 2026-12-12
- Pemilik: backend · Temuan: L-37 (E-59, E-60, R1-15), P1-10
- Kode: `backend/core/clock.py`, `backend/utils/number_series.py`

## Konteks
Tanggal, periode dan tahun bisnis diturunkan dari waktu UTC (`datetime.now(timezone.utc)`, `[:10]` atas timestamp):
transaksi 00:00–06:59 WIB jatuh ke hari/periode sebelumnya, dan nomor dokumen 1 Januari memakai tahun lama.

## Keputusan
- Stempel waktu tersimpan tetap UTC (`datetime.now(timezone.utc).isoformat()`).
- Semua besaran BISNIS (tanggal transaksi bawaan, periode `YYYY-MM`, tahun nomor dokumen, batas hari laporan)
  diturunkan di zona bisnis lewat `core/clock.py` (`settings.timezone`, bawaan Asia/Jakarta): `now_local`,
  `today_local`/`today_str`, `period_now`, `local_date_of` (timestamp ber-zona dikonversi dulu; tanggal saja dan
  datetime naif dianggap sudah waktu bisnis).
- Nomor dokumen (`utils/number_series.py`) memakai tahun/bulan WIB.
- Kode baru tidak memakai `date.today()`, `datetime.now()` naif, atau potongan `[:10]` timestamp untuk tanggal bisnis.

## Konsekuensi
- Hari, periode dan nomor dokumen konsisten dengan kalender toko.
- Data lama bercampur format (string vs BSON date); helper stempel waktu tunggal + migrasi format = P2-1.
- Bila kelak ada toko di zona lain, zona per entitas/toko butuh ADR baru.
