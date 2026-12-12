# audit_impact.py — pengukur dampak data di PRODUKSI (baca-saja)

Skrip ini menghitung berapa banyak data produksi yang terkena temuan audit putaran 1 (E-01..E-75).
Hanya agregat (jumlah, total nominal). Tidak menulis apa pun ke MongoDB.

## Menjalankan di VPS

Salin ke `backend/scripts/audit_impact.py`, lalu (sebaiknya di luar jam sibuk, mis. malam):

```bash
cd /opt/fnb-erp
sudo docker compose exec -T backend python scripts/audit_impact.py --list            # daftar kueri + estimasi biaya
sudo docker compose exec -T backend python scripts/audit_impact.py --selftest        # cek skrip tidak punya operasi tulis
sudo docker compose exec -T backend python scripts/audit_impact.py --skip-heavy > audit-impact.json   # tahap 1 (ringan)
sudo docker compose exec -T backend python scripts/audit_impact.py > audit-impact-penuh.json          # tahap 2 (semua, termasuk BERAT)
```

Opsi: `--only E-06,E-21` (juga menerima ID asal seperti `A1-05`), `--skip-heavy`, `--out berkas.json`,
`--max-time-ms` (default 30000), `--heavy-max-time-ms` (default 180000),
`--time-budget` detik total (default 1800), `--no-examples`, `--no-fs`, `--upload-dir`, `--mongo-url`, `--db`.
JSON keluar di stdout, progres di stderr. Koneksi dari `MONGO_URL`/`DB_NAME` container.

## User MongoDB baca-saja (bila auth diaktifkan kelak)

```js
use admin
db.createUser({user: "audit_ro", pwd: passwordPrompt(), roles: [{role: "read", db: "<DB_NAME>"}]})
```
Lalu jalankan dengan `MONGO_URL=mongodb://audit_ro:...@mongo:27017/<DB_NAME>?authSource=admin`. Jangan menulis sandi di berkas yang di-commit.

## Estimasi durasi (perkiraan, belum diukur di mongod)

| Kelas | Isi | Perkiraan |
|---|---|---|
| Ringan | koleksi kecil / index / metadata | detik per kueri |
| Sedang | scan koleksi sedang | puluhan detik |
| BERAT (`--skip-heavy` melewatinya) | E-04, E-12, E-21, E-23, E-43, E-35, E-37, E-74, KTR-JE-SEIMBANG, KTR-TANGGAL, E-60, KTR-UANG, R2-02, R4-28: scan penuh `journal_entries`/`inventory_movements`/`audit_log`/`sales_transactions`/`goods_receipts` | menit; batas `maxTimeMS` 180 dtk |

Kueri yang melewati batas waktu berstatus `timeout` dan tidak menghentikan kueri lain.

## Kueri putaran 2 (R1-R6)

25 kueri tambahan (total 83), aturan sama: agregat saja, baca-saja, contoh maks. 5 `id` internal. Jalankan hanya putaran 2:
`... audit_impact.py --only R2-01,R2-02,...` atau tahap ringan dulu dengan `--skip-heavy`. Beberapa temuan putaran 2 memakai kueri yang sudah ada
(ID-nya ditambahkan ke kolom `asal`, jadi `--only R4-03` menjalankan E-10): R4-01 → E-31, R4-03 → E-10, R4-04 → E-11, R4-05 → E-45, R4-06 → E-14, R4-07 → E-13,
R4-08 → E-25, R4-15/R4-16 → E-06, R4-23 → E-18, R4-25 → E-07, R4-26 → E-41, R4-27 → E-15.

Catatan: gabungan sisi klien (join) dibatasi 20,000 id per kueri; R2-04 melewati `inventory_movements` bila > 200k dokumen; R3-05 hanya memeriksa
keberadaan berkas (path tidak ditulis ke keluaran) dan memerlukan `--upload-dir` yang terpasang.

| ID | Yang diukur | Asal | Biaya |
|---|---|---|---|
| R2-01 | Payment dibatalkan yang punya jurnal bank / payment 'paid' dengan penanda batal (balapan cancel vs mark_paid) | R2-01, E-09 |  |
| R2-02 | Impor Cerdas: transaksi penjualan ganda (fingerprint kembar; outlet+tanggal+nomor struk kembar) | R2-02, R4-18, R4-37 | BERAT |
| R2-05 | Impor Cerdas: batch committed berisi hari 'gagal'; daily_sales terkunci hasil impor tanpa transaksi pendukung | R2-05, R4-35 |  |
| R2-03 | Adjustment / kasbon berstatus approved tanpa jurnal (atau tanpa mutasi stok) | R2-03, E-12 |  |
| R2-04 | Rujukan yatim: vendor / rekening bank / karyawan / item yang dirujuk dokumen tetapi sudah dihapus atau tidak ada | R2-04, R4-30 |  |
| R2-06 | PR berstatus converted padahal tidak ada PO aktif yang merujuknya (PR terkunci selamanya) | R2-06 |  |
| R2-07 | PO dibatalkan tetapi masih punya GR posted dan hutang (AP) terbuka | R2-07 |  |
| R2-08 | Dokumen macet di status transien (paying/posting/sending/receiving/committing) lebih dari 1 jam | R2-08, R2-01, R2-15 |  |
| R2-14 | FOC berstatus posted tanpa journal_entry_id (jurnal gagal tanpa kompensasi) | R2-14 |  |
| R2-16 | Payroll: siklus 'approved' padahal sudah berjurnal; >1 JE gaji untuk (periode, outlet) yang sama | R2-16, R4-12, R4-08 |  |
| R2-18 | Voucher berstatus issued yang sudah lewat expire_date (belum pernah ditandai expired; breakage tak diakui) | R2-18 |  |
| R2-20 | number_series: format tanpa token {0000} (nomor kembar), token lain tidak diganti, reset_key lebih maju dari sekarang (jam mundur) | R2-20, R4-21 |  |
| R3-02 | Pengguna dinonaktifkan (status ≠ active) yang masih punya tautan WA aktif / otomasi AI aktif / langganan digest aktif | R3-02 |  |
| R3-04 | Reservasi publik: deposit 'paid/refunded/forfeited' tanpa bukti, member/source disuntik, outlet_id bukan string | R3-04, E-26 |  |
| R4-38 | Reservasi kembar (outlet + telepon + tanggal + jam sama, belum dibatalkan) — hanya hitungan | R4-38 |  |
| R3-05 | Lampiran yang sudah dihapus (deleted_at) tetapi berkas fisiknya masih ada di storage lokal (hitung saja, tanpa nama) | R3-05, E-01 | FS |
| R4-11 | Payment run: total kredit JE > total_amount run (batch gagal di tengah lalu dibayar ulang) | R4-11, E-09 |  |
| R4-13 | GR posted tanpa hutang (ap_ledgers.gr_id) atau tanpa journal_entry_id (proses mati setelah JE) | R4-13, R4-35 |  |
| R4-17 | Penyusutan: aset aktif tanpa akun beban penyusutan, entri penyusutan tanpa JE, JE fixed_asset_dep | R4-17, E-02 |  |
| R4-22 | Dokumen kas & credit note yang dibuat 17:00–23:59 UTC (00:00–06:59 WIB) dengan tanggal dokumen = tanggal UTC (jatuh ke hari sebelumnya) | R4-22, E-60, B-08 |  |
| R4-24 | Invoice AR dengan baris qty ≤ 0 atau > 1.000.000.000 (tanpa validasi) | R4-24 |  |
| R4-28 | GR: satuan baris berbeda dari satuan default item (mis. g untuk item kg) — dugaan salah skala | R4-28, E-23 | BERAT |
| R4-31 | Siklus payroll (draft/approved/posted) memuat karyawan yang sudah dihapus / tidak ada di master | R4-31 |  |
| R4-37 | Invoice AR kembar (pelanggan + tanggal + total sama; saldo awal diimpor dua kali) dan invoice non-draft tanpa jurnal | R4-37, R4-35, E-06 |  |
| R6-05 | Invoice AR yang tahun pada nomornya (INV-YYYY-…) ≠ tahun invoice_date (nomor memakai tahun UTC) | R6-05, R2-20 |  |

## Status hasil

`ok`, `timeout`, `error` (pesan singkat di `catatan`), `tidak_berlaku` (koleksi/data tidak ada), `dilewati` (`--skip-heavy` atau anggaran waktu habis).
Format: `hasil[ID] = {jumlah, nominal_rupiah, catatan, status, ...}`; ada juga `meta` (versi, waktu, durasi, jumlah dokumen per koleksi) dan `tidak_bisa_diukur`.

## Mengirim hasil

Kirim berkas JSON (tempel atau lampirkan) ke pemilik audit. Isinya angka agregat saja, aman dibagikan.

## Jaminan privasi dan keamanan

- Hanya `count_documents`, `aggregate`, `listIndexes`; semua pipeline/filter divalidasi allowlist operator (tanpa `$out`, `$merge`, `$function`, `$where`).
- Wrapper DB tidak memiliki metode tulis; `--selftest` memindai kode sumber (AST) dan menolak jalan bila ada.
- Tidak ada dokumen mentah yang dikeluarkan. Contoh hanya `id` internal (UUID), maksimal 5 per temuan (`--no-examples` mematikannya).
- Field PII (nama, email, telepon, NPWP, rekening, hash sandi, dll.) ditolak pada `$project` dan akumulator; E-01 hanya menghitung berkas/ukuran per folder tanpa nama berkas.
- Diuji: data PII sintetis yang ditanam tidak muncul di keluaran.

## Temuan yang tidak (sepenuhnya) bisa diukur

| ID | Alasan |
|---|---|
| E-03 | SEBAGIAN: yang diukur hanya paparan data (baris payroll ber-PPh 21 = 0, siklus dengan flag mati). Salahnya metode (bukan TER), BPJS pemberi kerja & ekspor SPT adalah perilaku kode. |
| E-05 | SEBAGIAN: penghapusan massal lewat Data Management tidak meninggalkan jejak, jadi tidak bisa dihitung. Hanya indikator tidak langsung (umur audit_log vs jurnal tertua, arsip retensi). |
| E-16 | Akses lintas outlet adalah perilaku/otorisasi di kode, bukan isi data. (Dokumen tanpa outlet: KTR-OUTLET.) |
| E-17 | Lembur tak masuk payroll: tidak ada tautan lembur→slip di data; hanya jumlah lembur disetujui yang diukur. |
| E-27 | Pengambilalihan akun lewat reset password = perilaku kode/RBAC; tidak meninggalkan jejak data khusus. |
| E-29 | Lost update parsial AR: butuh log urutan operasi; tidak terlihat di data akhir (dugaan). |
| E-30 | Pemakaian ulang target rekon bank & rekon AI tak idempoten: struktur sesi rekon dinamis; diukur lewat pemeriksaan manual rekon bank, bukan skrip ini. |
| E-34 | Settlement pajak tak diulang setelah periode dibuka ulang: butuh riwayat buka-ulang periode (tidak disimpan). |
| E-38 | Dashboard (UTC, bruto, MTD ikut data terhapus): kesalahan tampilan/kueri aplikasi, bukan data tersimpan. |
| E-42 | Ekspor PR tanpa lingkup outlet: perilaku kode. |
| E-48 | Regex nama tak di-escape pada KDO/BDO: perilaku kode (item dibuat otomatis tak bisa dibedakan dari item sah). |
| E-49 | PII terbaca lintas grup & persetujuan WA: perilaku kode/kebijakan. |
| E-50 | Batch/kedaluwarsa/halal tak ada di model data: tidak ada data untuk diukur (dugaan). |
| E-51 | vendor_items dari PO draft: asal baris tidak ditandai, tak bisa dibedakan dari baris sah. |
| E-53 | Rute HR tanpa lingkup & masking: perilaku kode. |
| E-56 | mask_pii AI default mati: konfigurasi/kode, bukan isi data. |
| E-62 | SEBAGIAN: tipe metode bayar tak dikenal diukur (KTR-METODE-BAYAR); dampak ke akun tujuan jurnal butuh pemetaan per transaksi. |
| E-64 | SEBAGIAN: kosakata status per koleksi diukur (E-64); 'enum basi' butuh daftar resmi dari kode. |
| E-65 | GET jurnal per id tanpa lingkup: perilaku kode. |
| E-67 | Field outlets.brand tak ada: kesalahan nama field di pembaca, bukan data rusak. |
| E-68 | Higiene RBAC (izin tak terpakai): bukan data transaksi. |
| E-69 | Ketidakcocokan nama field kecil: perilaku kode. |
| E-70 | is_secret/kunci Fernet/webhook Telegram: konfigurasi & kode. |
| E-72 | seed_reset yatim: hanya relevan di data demo, tidak di produksi. |
| E-73 | Seed demo rusak akuntansi: hanya data demo. |
| E-75 | Kode mati voucher_service: tidak ada data. |
| R1-xx | Akar masalah & proses (R1-01..R1-19): CI, ADR, topologi MongoDB, backup, kode akun literal, float, helper waktu — kualitas kode/proses, bukan isi data. Dampak datanya sudah diukur lewat E-xx / R2-R4 terkait (mis. R1-08 galat posting ditelan → E-02, E-06, R4-17, R2-14; R1-14 float → KTR-UANG). |
| R2-09 | Tidak ada three-way match/entitas faktur vendor: kekurangan fitur; `invoice_unit_cost` tersimpan tidak dipakai — tak ada pembanding di data. |
| R2-10 | Tidak ada jalur pembalikan dokumen terposting: kekurangan fitur, bukan data rusak. |
| R2-11 | Kuota cuti mengabaikan awaiting_approval: efek terjadi saat pengajuan; tak ada jejak 'kelebihan kuota' di data akhir yang pasti (perlu hitung per karyawan, tanpa saldo kuota tersimpan). |
| R2-12 | Status AR overdue tersimpan & jalur persetujuan mati: perilaku kode (kosakata status diukur di E-64). |
| R2-13 | Data Management merge menghidupkan dokumen batal / backup tak konsisten: tidak meninggalkan penanda di data (lihat E-05). |
| R2-15 | Transfer stok tanpa cancel/selisih/in-transit: yang terukur hanya transfer macet (R2-08). |
| R2-17 | update_payment_run tidak menghitung ulang net_amount: tak ada nilai pembanding resmi di data (net = total − PPh per payment dapat dihitung, tetapi tidak dilakukan agar tidak membaca withholding per baris). |
| R2-19 | Batas pembatalan reservasi memakai jam lokal server: perilaku kode. |
| R2-21 | Desain inventori berkala (tidak ada movement konsumsi penjualan): desain, bukan data rusak. |
| R3-01 | Filter outlet_id pada dataset AI menimpa lingkup toko: perilaku kode. |
| R3-03 | Stored XSS lewat unggahan .html/.svg: perilaku kode; jumlah berkas bertipe html/svg dapat diinventarisasi lewat E-01 (folder) tetapi bukan indikator eksploitasi. |
| R3-06 | Rekonsiliasi AI kas kecil/transfer tanpa lingkup toko: perilaku kode. |
| R3-07 | Lockout login tembus paralel & rate limit XFF: perilaku kode/jaringan. |
| R3-08 | bcrypt sinkron di event loop: performa/arsitektur. |
| R3-09 | Access token 24 jam tidak dicabut: perilaku kode (tidak ada daftar token tersimpan untuk dihitung). |
| R3-10 | Formula injection di ekspor XLSX/CSV: perilaku kode. (Menghitung nilai berawalan = + - @ di nama tamu memerlukan membaca field PII, ditolak oleh aturan privasi skrip.) |
| R3-11 | Endpoint publik tanpa kuota/retensi: perilaku kode; ukuran koleksi publik terlihat di meta.dokumen_per_koleksi. |
| R3-12 | Webhook Telegram tanpa rahasia: konfigurasi/kode. |
| R3-13 | Jejak audit tidak mencakup ekspor/impor massal/login gagal: ketiadaan jejak tidak bisa dihitung. |
| R3-14 | Siklus hidup PII (retensi, hak subjek): kebijakan/kode; mengukur umur PII = membaca tanggal pada koleksi PII (hanya hitungan umur, tidak dilakukan di versi ini). |
| R3-15 | CORS * + kredensial: konfigurasi. |
| R3-16 | Enumerasi akun login: perilaku kode. |
| R3-17 | XFF/limiter: konfigurasi/kode. |
| R3-18 | Kode tautan WA tidak terikat nomor: perilaku kode. |
| R3-19 | OWNER dapat memindah penyimpanan lewat pengaturan: perilaku/konfigurasi (nilai STORAGE_BACKEND dilaporkan E-01). |
| R3-20 | Mode demo installer (satu sandi untuk semua akun): konfigurasi; mengukur memerlukan membaca hash sandi, ditolak oleh aturan privasi. |
| R4-02 | Receipt AR paralel (lost update): tak terlihat di data akhir (lihat E-29). |
| R4-09 | Void voucher kalah oleh approve bersamaan: butuh struktur pembalik JE voucher yang tidak distandarkan; sebagian terlihat di E-14. |
| R4-10 | Persetujuan bersamaan, last-writer-wins: jejak audit bertentangan perlu pembacaan urutan log, tidak agregat. |
| R4-14 | Receipt AR gagal setelah JE (JE tanpa dokumen receipt): butuh pencocokan JE source_type receipt ke dokumen receipt; struktur sumber receipt belum dipetakan (lihat E-35 untuk selisih saldo). |
| R4-19 | Webhook Telegram diproses ulang: tak ada update_id tersimpan. |
| R4-20 | Job terjadwal jalan dua kali: lihat scheduler_locks, bukan data transaksi. |
| R4-26 | PPN tanpa DPP nilai lain 11/12: terukur sebagai paparan lewat E-41; kebenaran pajaknya perlu konsultan. |
| R4-29 | Void voucher yang sudah direkonsiliasi bank: butuh pencocokan JE pembalik ↔ reconciled_at; struktur rekon bank dinamis (lihat E-30). |
| R4-32 | Restore menerima tulis lalu membuangnya: peristiwa sekali (tak ada jejak data). |
| R4-33 | Backup tidak konsisten titik-waktu: butuh membandingkan arsip backup, bukan data hidup. |
| R4-34 | Ekspor Data Management terpotong 10.000: butuh riwayat ekspor/impor (tidak disimpan). |
| R4-36 | Rollback impor setelah ada pembayaran: tidak ada penanda; sebagian terlihat dari selisih subledger-GL (E-35/E-37). |
| R6-xx | R6-01..R6-04, R6-06..R6-12: otorisasi, kode, dependensi, rahasia di git — bukan isi data (R6-05 terukur; R6-06 toleransi 1 sen pada receipt dapat dilihat dari nominal terbayar > total invoice, tidak diukur karena field terbayar per invoice bervariasi). |

## Menambah kueri

Tambahkan fungsi di `audit_impact.py` dengan dekorator `@query("E-xx", judul, asal=[...], koleksi=[...], biaya=..., heavy=...)`
yang mengembalikan `R(jumlah, nominal, catatan, ...)`, lalu tambahkan skenario positif+negatif di `uji_kueri.py` (skrip uji menolak kueri tanpa skenario).

## Pengujian

`uji_kueri.py` (harness `App(db_name="audit_kueri", seed="snapshot")`, DB uji dihapus di akhir): 298 uji lulus, skenario positif 84/84, negatif 82/82, 83 kueri.
mongomock tidak mendukung `$type`, `$convert`, `$replaceAll`, `$substrCP`, `$strLenCP` (juga `$round`, `$reduce`, `$trim`, `$dateFromString`, yang tidak dipakai);
uji memasang shim untuk lima yang pertama. Sintaks operator dicocokkan dengan daftar operator MongoDB 7, bukan dijalankan di mongod asli, jadi
jalankan `--skip-heavy` dulu dan periksa status `error` di tahap 1. `$not:[x]` mongomock keliru, jadi skrip memakai `$eq:[expr,false]`.
