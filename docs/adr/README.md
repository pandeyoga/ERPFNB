# Architecture Decision Records (ADR)

ADR mencatat **keputusan arsitektur yang sudah diambil**: apa yang diputuskan, kenapa, dan akibatnya. Tujuannya
supaya keputusan tidak hilang di riwayat chat/PR dan tidak "diputuskan ulang" diam-diam oleh perubahan berikutnya
(audit data 2026-12-12: 0 ADR, keputusan topologi & pajak tanpa pemilik — akar Pr3, temuan L-26, keputusan KP-13).

## Kapan menulis ADR

- Mengubah topologi/deploy data (MongoDB, backup, `docker-compose.yml`, `deploy/**`).
- Mengubah pola inti uang: transaksi, klaim status, outbox, idempotensi, valuasi, pajak, lingkup akses, waktu bisnis,
  retensi/legal hold.
- Menambah modul inti uang baru (daftar `MODUL_INTI_UANG` di `scripts/audit_data/gates.py`) — wajib tercakup baris
  `Kode:` sebuah ADR (gerbang **G13**).
- Keputusan pemilik (KP-xx) yang mengubah perilaku sistem.

Bukan untuk: perbaikan bug biasa, refactor yang tidak mengubah keputusan, detail implementasi (tulis di docstring).

## Aturan

- Nama berkas `NNNN-judul-pendek.md` (nomor urut 4 digit, huruf kecil, tanda hubung). Nomor tidak dipakai ulang.
- Maksimal ±1 halaman (gerbang G13 menolak > 60 baris). Detail teknis tetap di docstring modul.
- Bagian wajib: baris meta `Status`, `Tanggal`, `Kode`; judul `## Konteks`, `## Keputusan`, `## Konsekuensi`.
- `Kode:` = daftar path (relatif akar repo, dalam backtick, boleh glob) yang diatur ADR ini. Path harus ada.
- Status: `Diusulkan` → `Diterima` → (`Diganti oleh ADR-NNNN` | `Ditinggalkan`). ADR yang diterima tidak diedit
  isinya; keputusan baru = ADR baru yang menggantikan, lalu status ADR lama diubah.
- PR yang mengubah modul inti uang menyebut ADR-nya di deskripsi PR (mis. "ADR-0002"); `scripts/audit_data/pr_size.py`
  memberi peringatan bila tidak. PR jalur uang yang sengaja besar boleh dicatat di ADR dengan baris
  `Pengecualian ukuran PR: <alasan>` (G14).
- Angka/aturan hukum (pajak, ketenagakerjaan, retensi) ditandai **perlu verifikasi konsultan** sampai dikonfirmasi.

## Templat

```markdown
# ADR-NNNN: <keputusan dalam satu kalimat>

- Status: Diterima
- Tanggal: YYYY-MM-DD
- Pemilik: <peran/orang yang memutuskan> · Temuan: <L-xx, KP-xx>
- Kode: `backend/core/x.py`, `backend/services/_y/*.py`

## Konteks
Masalah dan batasan yang memaksa keputusan (fakta, angka, temuan audit).

## Keputusan
Apa yang dilakukan — aturan yang harus diikuti kode baru.

## Konsekuensi
Yang menjadi lebih baik, biaya/risiko yang diterima, pekerjaan lanjutan.
```

## Indeks

| ADR | Keputusan | Status |
|---|---|---|
| ADR-0001 | [MongoDB replica set `rs0` + transaksi multi-dokumen](0001-replica-set-dan-transaksi.md) | Diterima |
| ADR-0002 | [Transisi status lewat klaim atomik (compare-and-set)](0002-klaim-atomik-transisi-status.md) | Diterima |
| ADR-0003 | [Efek samping lewat transactional outbox](0003-transactional-outbox.md) | Diterima |
| ADR-0004 | [HPP persediaan = rata-rata tertimbang bergerak, satu fungsi valuasi](0004-valuasi-rata-rata-bergerak.md) | Diterima |
| ADR-0005 | [Profil pajak entitas PKP / non-PKP berlaku-tanggal](0005-profil-pajak-pkp-non-pkp.md) | Diterima |
| ADR-0006 | [PPh 21 dihitung di ERP dengan TER](0006-pph21-ter-di-erp.md) | Diterima |
| ADR-0007 | [Lingkup outlet fail-closed](0007-lingkup-outlet-fail-closed.md) | Diterima |
| ADR-0008 | [Idempotensi permintaan uang (`Idempotency-Key`)](0008-idempotensi-permintaan-uang.md) | Diterima |
| ADR-0009 | [Waktu bisnis WIB, stempel waktu UTC](0009-waktu-bisnis-wib.md) | Diterima |
| ADR-0010 | [Backup BSON lossless + latihan pulih ke database baru](0010-backup-bson-dan-latihan-pulih.md) | Diterima |
| ADR-0011 | [Legal hold koleksi uang/pajak/audit](0011-legal-hold.md) | Diterima |
| ADR-0012 | [Uang di ledger & buku pembantu = integer sen (int64)](0012-uang-integer-sen.md) | Diterima |
| ADR-0013 | [Batch & kedaluwarsa persediaan (FEFO, sub-buku qty) + PPN masukan non-PKP](0013-batch-dan-kedaluwarsa-persediaan.md) | Diterima |
| ADR-0014 | [Stempel waktu kanonik, BSON Date hanya koleksi baru, buku migrasi data](0014-stempel-waktu-kanonik-dan-buku-migrasi.md) | Diterima |
| ADR-0015 | [F8 bertahap: uang dibaca dari `_sen`, cermin tetap ditulis, selisih ditolak](0015-baca-dari-sen-f8-bertahap.md) | Diterima |
