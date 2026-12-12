# ADR-0011: Legal hold koleksi uang, pajak, dan jejak audit

- Status: Diterima
- Tanggal: 2026-12-12
- Pemilik: pemilik (KP-04) · Temuan: S-03, L-49 (E-05, KP-R1-03), P0-3
- Kode: `backend/core/collections.py`, `backend/routers/data_management.py`, `backend/services/archival_service.py`

## Konteks
Admin › Data Management bisa menghapus, mengosongkan, atau menimpa (impor merge/replace) koleksi jurnal, hutang,
piutang, payroll, pajak dan audit_log. Catatan pembukuan wajib disimpan (UU KUP ps. 28(11), UU 8/1997 — masa simpan
±10 tahun, **perlu dikonfirmasi konsultan**); satu klik salah bisa menghapusnya permanen.

## Keputusan
- Registri `core/collections.py::LEGAL_HOLD` mendaftar koleksi wajib simpan beserta alasannya: keuangan, pajak,
  payroll & kewajiban karyawan, pembelian (PO/GR), persediaan, penjualan & kas toko, `audit_log`. Salinan arsip
  `<koleksi>_archive` ikut terkunci.
- Data Management menolak (403) hapus/kosongkan/impor merge/replace untuk koleksi legal hold; ekspor & backup tetap
  boleh (baca-saja, tercatat di audit_log). Pemulihan backup lengkap = prosedur DR resmi (frasa konfirmasi + backup
  otomatis + audit), bukan jalur DM biasa.
- Umur data diatur hanya lewat `retention=` di registri dan job harian `data_retention`
  (`services/archival_service.py`): koleksi legal hold diarsip, bukan dihapus; arsip audit_log 10 tahun.
- Koleksi uang/pajak/audit BARU wajib masuk `LEGAL_HOLD` saat didaftarkan.

## Konsekuensi
- Catatan wajib simpan tidak bisa hilang lewat UI; pembersihan data uji di produksi harus lewat pemulihan backup.
- Durasi simpan & penghapusan data pribadi (UU PDP) perlu konfirmasi konsultan; perubahan durasi = data registri.
- Gerbang G5 mengukur koleksi legal hold yang belum punya index unik kunci bisnis (duplikat tetap mungkin).
