# Verifikasi aturan pajak terhadap sumber resmi — 12 Desember 2026

Bagian dari P1 gelombang 2 (B7; temuan KP-01 / H-14 dan butir bertanda "perlu verifikasi konsultan"). Tiap butir
dibandingkan dengan **naskah resmi**: peraturan di pajak.go.id / jdih.kemenkeu.go.id, serta template & converter XML
resmi DJP di halaman *Kenali Coretax → Template XML*. Sumber sekunder (artikel, blog, GitHub) **tidak** dipakai untuk
menyatakan "sesuai". Bila naskah resmi tidak bisa diunduh atau tidak memastikan, status = **belum pasti** dan butir tetap
bertanda *perlu verifikasi konsultan*.

Tes: `backend/tests/test_p1_tax_verified.py`, memakai contoh angka & urutan elemen yang disalin dari dokumen resmi.
Kode: data bersumber di `backend/services/tax_rules_id.py` (`SOURCES`, `terverifikasi=True` + URL resmi) dan
`backend/services/_pph21/rules.py`.

## Sumber resmi yang dibaca

| Kunci | Dokumen | URL | Berlaku |
|---|---|---|---|
| PER-11 | PER-11/PJ/2025 (Pasal 37, 51–53, 123, 129, 136) | https://www.pajak.go.id/id/peraturan/y3Q2jcvwL1 | 22 Mei 2025 |
| PER-12 | PER-12/PJ/2026 (mengubah PER-11; sisip Pasal 129A/129B, ganti Lampiran A/B/E/G/H) | https://www.pajak.go.id/en/regulations/yNdK4DJlB8-per-12-pj-2026 | 1 Okt 2026 |
| PMK131 | PMK 131/2024 Pasal 2–3 | https://jdih.kemenkeu.go.id/api/download/ad276b82-94bd-4197-b409-af33e2842cd6/2024pmkeuangan131.pdf | 1 Jan 2025 |
| PMK112 | PMK 112/2022 (konsolidasi) Pasal 1 angka 6, 2 ayat (4), 7 ayat (2) | https://jdih.kemenkeu.go.id/download/b0704e44-4871-4180-a453-ad3246d7a8bd/PMK%20112%202022.pdf | 14 Jul 2022 |
| PMK168 | PMK 168/2023 Pasal 9 | https://jdih.kemenkeu.go.id/api/download/e60a82e0-b218-40f5-9d18-b924aa1e11ce/2023pmkeuangan168.pdf | 1 Jan 2024 |
| PP58 | PP 58/2023 Pasal 2 + Lampiran TER | https://jdih.kemenkeu.go.id/api/download/e47c3fc4-a912-4bf1-bcad-335fee3f71f8/2023pp058.pdf | 1 Jan 2024 |
| UUPPh | UU 36/2008 Pasal 21 ayat (5a) (tidak diubah UU HPP) | https://jdih.kemenkeu.go.id/api/download/fulltext/2008/36TAHUN2008UU.htm | 1 Jan 2009 |
| UUHPP | UU 7/2021 Pasal 2 ayat (1a); Pasal 4 ayat (3) huruf f (UU PPh) | https://jdih.kemenkeu.go.id/api/download/a9faab97-aca7-4f87-9fdc-faa8123d1454/7TAHUN2021UU.pdf | 29 Okt 2021 |
| UUKUP | UU 28/2007 Pasal 28 ayat (11) — simpan dokumen 10 tahun | https://jdih.kemenkeu.go.id/api/download/fulltext/2007/28TAHUN2007UU.htm | 1 Jan 2008 |
| HKPD | UU 1/2022 Pasal 50–51, 57–59 (PBJT makanan/minuman) | https://jdih.kemenkeu.go.id/api/download/770ecf1d-664b-48a1-88f4-8849b8ca7258/1TAHUN2022UU.pdf | 5 Jan 2022 (PBJT paling lambat 5 Jan 2024) |
| TPL-FK | Sample Faktur PK Template v1.4 (XML) | https://www.pajak.go.id/media/sample-faktur-pk-template-v-1-4-xml-9f784a6c | template DJP |
| CONV-FK | Converter e-Faktur Coretax v1.6 (22 Jul 2025): sheet REF-General, Keterangan, DetailFaktur | https://www.pajak.go.id/media/converterefakturcoretax-v1-6-9484abb8 | template DJP |
| TPL-RT | SPT PPN digunggung XML (RetailInvoiceBulk) + Excel v1.2 (28 Okt 2025) | https://www.pajak.go.id/media/spt-ppn-digunggung-xml-165271a1 · https://www.pajak.go.id/media/retail-xml-induk-ia5-ia9-dan-ib-935faca9 | template DJP |
| TPL-21 | BPMP & BPA1 XML + converter Excel | https://www.pajak.go.id/media/bpmp-043e3dc2 · https://www.pajak.go.id/media/bpmp-excel-to-xml-v-3-0d913cdb · https://www.pajak.go.id/media/bpa1-9e30156d · https://www.pajak.go.id/media/bpa1-excel-to-xml-182c0d0f | template DJP |
| TPL-BPPU | BPPU XML (BpuBulk) + converter (sheet REF kode objek pajak & tarif) | https://www.pajak.go.id/media/bppu-4a993562 · https://www.pajak.go.id/media/bppu-excel-to-xml-v-3-51841003 | template DJP |

Halaman induk template: https://www.pajak.go.id/id/kenali-coretax/spt-tahunan/template-xml.

## Ringkasan

| Status | Jumlah |
|---|---|
| sesuai | 15 |
| diperbaiki | 5 |
| belum pasti | 9 |
| **total butir** | **29** |

## Tabel verifikasi

| # | Butir | Aturan di kode | Sumber resmi | Status | Catatan |
|---|---|---|---|---|---|
| 1 | Pembulatan rupiah PPN/PPh (batas 0,50) | `tax_rules_id.round_rupiah` = ROUND_HALF_UP | PER-11 Pasal 129 ayat (1)–(3): DPP & PPh bukti potong PPh 21/26 & Unifikasi, DPP/PPN/PPnBM faktur & SPT Masa PPN dibulatkan rupiah penuh; "< 0,50 ke bawah; ≥ 0,50 ke atas". PER-12 tidak mengubah Pasal 129 | sesuai | Dulu sumber ditandai "bertentangan" (artikel sekunder). Kini `terverifikasi`. Tes batas 100,49/100,50 |
| 2 | Tarif PPN & DPP nilai lain 11/12 | 12% × (11/12 × harga jual) mulai 1 Jan 2025; barang mewah 12% × harga jual | PMK131 Pasal 2 (mewah) & Pasal 3 ayat (2)–(3) (nilai lain 11/12) | sesuai | Contoh converter v1.6: 120 jt → 110 jt → 13,2 jt (kode 04) ditambahkan ke `WORKED_EXAMPLES` |
| 3 | Kode transaksi faktur | `DPP_METHODS`: harga_jual → 01, nilai_lain_11_12 → 04 | CONV-FK sheet REF-General: 01–10 (04 = DPP Nilai Lain) | diperbaiki | Tabel resmi 01–10 kini data `KODE_TRANSAKSI`; tes memastikan kode metode ada di tabel |
| 4 | NSFP 17 digit dari DJP | ERP tidak membuat NSFP; dicatat dari Coretax | PER-11 Pasal 37: 2 digit kode transaksi + 2 digit status + 13 digit nomor urut dari DJP | sesuai | |
| 5 | Struktur XML faktur keluaran (TaxInvoiceBulk) | Urutan elemen di `generate_coretax_xml` | TPL-FK: …CustomDoc, **CustomDocMonthYear**, RefDesc… | diperbaiki | Elemen `CustomDocMonthYear` dulu tidak ada. Urutan kini dari `CORETAX_FAKTUR_ELEMENTS`; tes membandingkan dengan sampel resmi |
| 6 | Jenis ID pembeli | `BUYER_DOC_TYPES` TIN/National ID/Passport/**Other** | CONV-FK REF: TIN, National ID, Passport, **Other ID** | diperbaiki | "Other" bukan nilai resmi (belum dipakai di keluaran, data diperbaiki) |
| 7 | NPWP/ID TKU pembeli non-TIN | BuyerTin 0000000000000000, BuyerIDTKU 000000 | CONV-FK Keterangan: "isikan dengan 0000000000000000 jika Jenis ID Pembeli selain TIN"; "jika selain TIN isikan dengan 000000" | sesuai | |
| 8 | NITKU 22 digit (pusat = NPWP + 000000) | `nitku_for` | PMK112 Pasal 1 angka 6 (definisi); TPL-FK/TPL-BPPU: SellerIDTKU/IDPlaceOfBusinessActivity = TIN + 000000; Keterangan "Wajib diisi 22 digit NITKU" | sesuai | Format 22 digit dibuktikan template resmi, bukan pasal |
| 9 | Kode negara pembeli | `IDN` | CONV-FK REF negara: IDN = Indonesia (IND = India) | sesuai | Sampel XML v1.4 memakai "IND". Kode mengikuti tabel referensi |
| 10 | Satuan & kode barang | UM.0018, kode 000000, Opt A/B | CONV-FK REF: UM.0018 = Unit; TPL-FK: Code 000000, Opt A (Barang) / B (Jasa) | sesuai | Dulu ditandai "perlu verifikasi" |
| 11 | NPWP 16 digit | 15 digit → "0" + 15 digit | PMK112 Pasal 7 ayat (2) | sesuai | |
| 12 | PPN per baris di XML | Nilai dokumen dibulatkan rupiah lalu dialokasikan ke baris (sisa terbesar) | CONV-FK DetailFaktur: rumus per baris `J = 11/12*I`, `L = J*K/100`; Keterangan: maks. 2 desimal, "PPN = Tarif × DPP Nilai Lain", tidak boleh nilai lain untuk kode 01/04/09; kolom PPN "Validasi DJP: Tidak" | belum pasti | Selisih per baris < Rp1 terhadap tarif × DPP lain baris. Konsultan: kirim nilai baris 2 desimal (Coretax membulatkan total) atau alokasi rupiah? |
| 13 | Faktur digunggung pedagang eceran | Dulu CSV kerja (format rekap Coretax "belum terverifikasi") | PER-11 Pasal 51–53 (tanpa identitas pembeli; kode & nomor seri ditentukan PKP; bisa berupa struk), Pasal 123; TPL-RT `RetailInvoiceBulk` | diperbaiki | Baru: `generate_digunggung_xml` (berkas `xml_digunggung`) mengikuti template resmi: TrxCode Normal (Lampiran I.A.5), BuyerIdOpt NIK + 0000000000000000, SerialNo teks bebas |
| 14 | Pembulatan baris digunggung | `compute_ppn_document` per penjualan harian | TPL-RT v1.2: `ROUND(11/12*harga,0)`, `ROUND(DPP lain*12%,0)`; 7 baris contoh resmi | sesuai | Tes memakai ketujuh baris contoh resmi |
| 15 | GoodServiceOpt & BuyerName digunggung | Barang (A) bawaan, atau `goods_or_service` penjualan; nama = "PENJUALAN ECERAN <tanggal>" | TPL-RT memakai keterangan "PENJUALAN HARI PERTAMA" untuk pembeli tanpa identitas | belum pasti | Apakah penjualan outlet ber-PPN = barang atau jasa bergantung jenis usaha. Konsultan memastikan |
| 16 | Restoran: PBJT, bukan PPN | Penjualan restoran `tax_type` pb1 tidak masuk faktur/digunggung | HKPD Pasal 50–51 (makanan/minuman objek PBJT), Pasal 58 (tarif maks. 10% per Perda) | sesuai | |
| 17 | PBJT atas DP reservasi, DP hangus & porsi DP ditahan (biaya pembatalan, pengembalian sebagian P4) | DP = liabilitas (COA 2170); porsi ditahan → Pendapatan lain seperti DP hangus; ERP tidak menghitung PBJT atas DP | HKPD Pasal 57 ayat (1) (dasar = jumlah yang dibayar konsumen), Pasal 59 ayat (3) (terutang saat pembayaran, penyerahan, **atau** konsumsi) | belum pasti | Saat terutang atas DP bergantung Perda setempat. Docstring `forfeit_deposit` diperbarui |
| 18 | KOP e-Bupot Unifikasi | Dulu hanya sewa 24-100-02 & sewa bangunan 28-403-02 (sumber sekunder) | TPL-BPPU sheet REF: 24-100-02 (2%), 24-103-01 Royalti (15%), 24-104-01 Teknik, 24-104-02 Manajemen, 24-104-03 Konsultan (2%), 28-403-02 (10%) | diperbaiki | `KOP_DEFAULTS` kini kode + tarif resmi, `terverifikasi`. Tarif transaksi ≠ tarif referensi → peringatan. Lampiran A (KOP) diganti PER-12 per 1 Okt 2026: cocokkan saat DJP memperbarui converter |
| 19 | KOP yang sengaja tidak diisi | jasa (umum), bunga/hadiah, dividen, konstruksi, hak tanah → None (baris ditahan) | TPL-BPPU REF memuat puluhan kode jasa 24-104-xx; konstruksi 28-409-xx tarif PP 9/2022 (1,75/2,65/4/3,5/6%) | belum pasti | `models/tax.py` masih memakai tarif konstruksi PP 51/2008 (2/3/4/4/6%), di luar cakupan B7, perlu diperbarui. Label "Dividen ke WP Badan" bertentangan dengan UU HPP (UU PPh Pasal 4 ayat (3) huruf f angka 1 b): dividen dalam negeri yang diterima WP badan dalam negeri bukan objek PPh |
| 20 | Format berkas e-Bupot Unifikasi | CSV kerja | TPL-BPPU: `BpuBulk` (urutan elemen diketahui; Document = TaxInvoice/CommercialInvoice/Contract/PaymentProof/…) | belum pasti | Generator XML ditunda: pemetaan dokumen dasar ERP (voucher pembayaran) ke `Document` & `TaxCertificate` perlu konsultan |
| 21 | Struktur XML BPMP (MmPayrollBulk) | `ebupot21._bpmp` | TPL-21 bpmp.xml | sesuai | Tes membandingkan urutan elemen dengan sampel resmi |
| 22 | Struktur XML BPA1 (A1Bulk) | `ebupot21._bpa1`; Article21IncomeTax 0; StatusOfWithholding FullYear/PartialYear | TPL-21 bpa1.xml + converter: "DIISI 0"; pilihan FullYear/PartialYear/Annualized | sesuai | |
| 23 | CounterpartOpt | "Resident" (pegawai NIK) | TPL-21 converter: Resident / Foreign | sesuai | Konstanta `CORETAX_COUNTERPART_OPT`. Pegawai WNA (Foreign + paspor) belum didukung |
| 24 | Pemetaan komponen BPA1 | lembur + service charge → OtherBenefit; insentif → TantiemBonusThr | TPL-21 converter: OtherBenefit = "Tunjangan Lainnya / Lembur" | belum pasti | Lembur sesuai label resmi. Service charge (tunjangan lain?) & insentif (bonus?) perlu konsultan |
| 25 | Status PTKP K/I/n | Dipotong sebagai K/n + catatan | TPL-21 REF status: TK/0–3, K/0–3, HB/0–3 (tidak ada K/I); PMK168 Pasal 9 ayat (2)–(4) | belum pasti | Referensi DJP tidak punya K/I, jadi K/n satu-satunya nilai yang bisa diunggah. Aturan pemetaannya tidak eksplisit. Status HB/0–3 belum didukung mesin TER (ditolak) |
| 26 | Tabel TER bulanan A/B/C | `TER_MONTHLY` (dari Lampiran PP58) | PP58 Lampiran; contoh sheet DATA converter BPMP (TK/0 6.300.001 → 1%; K/2 14 jt → 5%; K/3 15 jt → 5%; TK/1 5,7 jt → 0,5%; TK/3 6,9 jt → 0,75%; K/3 40 jt → 15%) | sesuai | Tes parametrik dengan enam contoh resmi |
| 27 | Tarif 120% tanpa NPWP | Faktor 1,2 bila tanpa NPWP/NIK valid | UUPPh Pasal 21 ayat (5a): "lebih tinggi 20%"; UUHPP Pasal 2 ayat (1a): NIK sebagai NPWP OP penduduk | sesuai | Rumus terverifikasi |
| 28 | NIK yang belum diaktivasi = ber-NPWP? | NIK 16 digit valid dianggap ber-NPWP | PMK112 Pasal 2 ayat (4): NIK diaktivasi sebagai NPWP atas permohonan atau jabatan | belum pasti | Apakah NIK belum aktif tetap bebas faktor 1,2: konsultan |
| 29 | Lembur PP 35/2021 (1,5×/2×, 1/173, 4 jam/hari, 18 jam/minggu) | `_hr_payroll/overtime.py` | PP 35/2021: naskah resmi **tidak terjangkau** (peraturan.go.id memutus koneksi, peraturan.bpk.go.id tantangan Cloudflare, JDIH Kemnaker diblokir proxy; dicoba ulang 12 Des 2026) | belum pasti | Tetap "perlu verifikasi konsultan ketenagakerjaan". Lembur hari libur belum didukung |

Pembagian status:
- **sesuai (15):** 1, 2, 4, 7, 8, 9, 10, 11, 14, 16, 21, 22, 23, 26, 27
- **diperbaiki (5):** 3, 5, 6, 13, 18
- **belum pasti (9):** 12, 15, 17, 19, 20, 24, 25, 28, 29

Butir 27 (rumus 20% lebih tinggi) terverifikasi; pertanyaan apakah NIK yang belum diaktivasi dianggap ber-NPWP dipisah
sebagai butir 28.

## Tetap perlu konsultan pajak / ketenagakerjaan

1. PPN per baris di XML faktur: 2 desimal per baris atau alokasi rupiah (butir 12).
2. GoodServiceOpt penjualan eceran outlet ber-PPN: barang atau jasa (butir 15).
3. PBJT atas DP reservasi, DP hangus & porsi DP ditahan saat pengembalian sebagian menurut Perda tiap daerah outlet
   (butir 17).
4. KOP untuk jasa umum, bunga/hadiah, dividen, konstruksi (PP 9/2022), dan pembaruan tarif konstruksi `models/tax.py`
   (butir 19). Isi lewat Profil Pajak `kop_map`.
5. Pemetaan dokumen dasar & fasilitas untuk XML BPPU (butir 20).
6. Pemetaan service charge & insentif di BPA1. Pegawai WNA, status HB (butir 23–25).
7. NIK belum diaktivasi dan faktor 120% (butir 28).
8. Lembur PP 35/2021 (butir 29), perlu naskah resmi.
9. Lampiran A PER-11 (KOP) diganti PER-12/PJ/2026 per 1 Okt 2026: cocokkan `KOP_DEFAULTS` dengan converter BPPU
   terbaru setiap DJP merilis versi baru.
