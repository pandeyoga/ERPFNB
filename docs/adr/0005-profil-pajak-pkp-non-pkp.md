# ADR-0005: Profil pajak entitas PKP / non-PKP yang berlaku-tanggal

- Status: Diterima
- Tanggal: 2026-12-12
- Pemilik: pemilik (keputusan "dukung PKP dan non-PKP"; KP-01) · Temuan: L-13, L-14 (E-19, E-41), P1-1
- Kode: `backend/services/tax_profile_service.py`, `backend/services/tax_rules_id.py`, `backend/services/efaktur_service.py`

## Konteks
Keluaran pajak (e-Faktur, DPP, tarif PPN) mengasumsikan entitas PKP dan menulis tarif/format di kode. Restoran
umumnya memungut pajak daerah (PB1/PBJT), bukan PPN; entitas non-PKP tidak boleh menerbitkan Faktur Pajak.
Aturan PPN (tarif, DPP 11/12, format Coretax) berubah menurut tanggal.

## Keputusan
- Setiap entitas hukum (dokumen `groups`; satu grup per instalasi) punya profil pajak berversi berlaku-tanggal di
  `groups.tax_profiles`: `effective_from`, `is_pkp`, NPWP/NITKU, nama & alamat PKP, `ppn_rate`/`dpp_method`
  opsional, `efaktur_format`, peta kode objek pajak. Versi berlaku = `effective_from` ≤ tanggal dokumen terakhir.
- Tanpa profil → e-Faktur 409 `TAX_PROFILE_MISSING`; non-PKP → 409 `ENTITY_NOT_PKP` dan invoice tidak boleh
  memungut PPN.
- PPN/DPP dihitung HANYA lewat `tax_rules_id.compute_ppn_document`; tarif & format sebagai data berlaku-tanggal
  bersumber, bukan konstanta tersebar.
- Faktur Pajak keluaran per dokumen di `tax_invoices` (satu per dokumen sumber; NSFP dari Coretax unik).
- Jenis objek PPh potong (PPh 23 / PPh 4(2)) — tarif, KOP e-Bupot, dasar hukum — juga data berlaku-tanggal di
  `tax_rules_id.WITHHOLDING_OBJECTS` (menurut tanggal pembayaran; satu sumber Tax Center, form Pembayaran, kalkulator,
  e-Bupot). Kode `wh_subtype` tidak dipakai ulang: aturan baru = kode baru, kode lama tetap untuk dokumen lama.

## Konsekuensi
- Entitas PKP dan non-PKP didukung lewat setelan, tanpa ubah kode; perubahan tarif = data baru + tanggal berlaku.
- Format Coretax, kode, pembulatan **perlu verifikasi konsultan pajak** sebelum dipakai lapor.
- Multi-entitas hukum per instalasi belum didukung (brand/outlet tidak punya identitas pajak sendiri).
