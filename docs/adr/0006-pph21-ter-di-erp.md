# ADR-0006: PPh 21 pegawai tetap dihitung di ERP dengan TER

- Status: Diterima
- Tanggal: 2026-12-12
- Pemilik: pemilik (KP-02: "PPh 21 dihitung di ERP dengan TER") · Temuan: L-03 (A3-02, E-03), L-26, P1-2
- Kode: `backend/services/_pph21/*.py`, `backend/services/_hr_payroll/pph21.py`, `backend/services/_hr_payroll/ebupot21.py`

## Konteks
Potongan PPh 21 bulanan dihitung dengan metode disetahunkan lama, bukan Tarif Efektif Rata-rata (PP 58/2023,
PMK 168/2023) yang berlaku sejak Januari 2024 → potongan salah. Keputusan "menunggu konsultan" berlarut tanpa
pemilik sementara keluaran pajak tetap aktif (L-26).

## Keputusan
- Mesin hitung murni `services/_pph21/engine.py` (tanpa DB) membaca aturan sebagai DATA berlaku-tanggal di
  `services/_pph21/rules.py` (tabel TER A/B/C, PTKP, tarif Pasal 17, sumber + tanggal riset). Tidak ada angka pajak
  lain di kode.
- Masa Januari–November (selain masa terakhir): TER bulanan × penghasilan bruto sebulan. Masa terakhir (Desember
  atau bulan berhenti bekerja): PPh setahun tarif Pasal 17 dikurangi PPh yang sudah dipotong; boleh negatif
  (kelebihan dikembalikan ke pegawai).
- Bruto = seluruh penghasilan dari pemberi kerja (gaji, tunjangan, lembur, SC/insentif) + premi JKK, JKM, BPJS
  Kesehatan porsi pemberi kerja. Gross-up belum didukung. Versi mesin disimpan di siklus payroll.
- Setelan `TAX_PPH21_ENABLED` (kosong = aktif). Ekspor SPT/e-Bupot 21 dibekukan 409 `SPT_PPH21_FROZEN` kecuali
  untuk payroll yang dihitung dengan TER; NIK/NPWP karyawan wajib.

## Konsekuensi
- Potongan bulanan mengikuti metode yang berlaku; perubahan aturan = ubah data `rules.py` + sumber + tanggal.
- Pembulatan, pemetaan komponen BPA1, aturan lembur **perlu verifikasi konsultan pajak** sebelum dipakai lapor.
- Siklus payroll lama (sebelum TER) tidak bisa diekspor; koreksi historis lewat periode berjalan (KP-07).
