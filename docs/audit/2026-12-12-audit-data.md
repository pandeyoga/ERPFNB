# Audit data FnB Group ERP — laporan gabungan putaran 1

> **Status (konsolidasi akhir, 12 Des 2026):** laporan ini adalah putaran 1 (gejala). Severity, status verifikasi, dan prioritas terbaru ada di [`2026-12-12-audit-data-lanjutan.md`](2026-12-12-audit-data-lanjutan.md) — antara lain E-65 **dibantah** (sudah diperbaiki sejak `4126248`), E-06 naik ke Kritis, P0-11 turun ke P1, dan ada P0-12..P0-16 baru.


- **Tanggal:** 12 Desember 2026
- **Kode yang diaudit:** repo `ERPFNB` @ `e89753d` (baca-saja)
- **Penggabung:** laporan A1 (Keuangan), A2 (Operasi), A3 (SDM & Platform), B (profil empiris), C (fitur rencana),
  inventaris, dan matriks cakupan.
- **Rincian:** semua laporan sudut ada di [`rincian-2026-12-12/`](rincian-2026-12-12/) (tautan lengkap di §13).
- **Kode verifikasi:**
  - **TK** = dicek di kode HEAD (`berkas:baris`);
  - **DE** = dibuktikan lewat eksperimen yang bisa diulang (skrip + keluaran disebut);
  - **DG** = dugaan, belum terbukti;
  - **ST** = bukti statis/hitungan.
- **Jalur skrip:** relatif ke folder kerja audit (`KERJA/`). Saat disalin ke repo, letaknya di bawah `rincian-2026-12-12/`
  dengan struktur yang sama.

---

## 1. Ringkasan untuk pemilik

**Kesehatan data secara umum: inti pembukuan sehat, tetapi tepi-tepinya bocor.** Jurnal selalu seimbang. Saldo hutang
supplier sama dengan buku besar. Backup bisa dipulihkan identik byte per byte. Penjualan harian tahan klik ganda dan
terkunci per toko.

Masalahnya ada di empat tempat:
- dokumen "samping" yang mengubah uang tanpa jurnal;
- tombol yang bisa diproses dua kali bila diklik bersamaan;
- aturan pajak yang tertinggal;
- beberapa pintu akses yang terbuka.

Ada **75 temuan sistem berjalan**: 3 Kritis, 24 Tinggi, 35 Sedang, 13 Rendah. Fitur yang baru direncanakan (POS) punya
32 temuan rancangan tersendiri (§9).

**Tujuh risiko terbesar.** Angka di bawah berasal dari eksperimen pada data demo. Besaran di data produksi belum diukur
(§11, R4).

1. **Berkas lampiran privat bisa diunduh siapa saja tanpa login** bila alamatnya diketahui. Daftar lampiran
   menampilkan alamat itu ke semua karyawan yang login. Lampiran bisa berisi kontrak, KTP, atau bukti bayar.
   Ini risiko UU PDP (E-01).
2. **Pajak karyawan dan faktur pajak tidak sesuai aturan yang berlaku.**
   - PPh 21 belum memakai tarif efektif (TER).
   - Ekspor SPT mengisi NPWP nol, ikut menghitung draft, dan hanya 50 baris.
   - Nomor e-Faktur tidak disimpan, dan invoice AR ber-PPN tidak ikut.
   Akibatnya: risiko sanksi dan pembetulan SPT (E-03, E-19). **Perlu konsultan pajak.**
3. **Potongan PPh supplier bisa salah 100 kali lipat.** Tarif "0,5 %" dibaca 50 %, sehingga tagihan Rp10 jt dipotong
   Rp5 jt, bukan Rp50 rb. Bila akun PPh tidak diisi, bank dicatat keluar penuh dan utang pajak hilang dari buku (E-07, E-08).
4. **Uang tercatat dua kali bila dua orang menekan tombol hampir bersamaan.** Contoh yang terbukti:
   - invoice supplier Rp100 rb jadi hutang Rp200 rb;
   - kas kecil terpotong Rp100 rb untuk belanja Rp50 rb;
   - voucher ditukar dua kali;
   - credit note mengurangi piutang dua kali;
   - service charge dihitung dua kali;
   - stok disesuaikan dua kali.

   Untuk pembayaran dan validasi penjualan harian, pengamannya sudah ada. Pola yang sama belum dipasang di tempat lain
   (E-10–E-15).
5. **Ada dokumen yang mengubah saldo tanpa jurnal, dan sistem diam saja.**
   - Write-off piutang: invoice jadi nol, tetapi buku besar tetap mencatat piutang (E-06).
   - Penyusutan aset tetap: tidak satu pun dijurnal karena kode akun tidak ada di bagan akun (E-02).

   Laba-rugi dan neraca menjadi salah tanpa peringatan.
6. **Jejak audit bisa dihapus, dan isinya terlalu banyak.**
   - Admin teknis bisa menghapus atau mengganti seluruh data keuangan dan log audit dari menu Data Management tanpa
     jejak (E-05).
   - Log audit menyimpan hash kata sandi pengguna dan bisa dibaca Executive, Owner, dan Finance Manager (E-04).
7. **Nilai stok di laporan tidak bisa dipercaya.** Laporan memakai "harga beli terakhir × qty", dan ada ≥ 5 cara hitung
   berbeda. Satu mutasi kecil bisa menjatuhkan nilai stok dari Rp2,19 jt ke Rp36. Untuk pengguna dengan lebih dari satu toko, dashboard eksekutif
   menjumlahkan semua toko grup (E-21, E-22).

**Yang terbukti baik:**
- Jurnal otomatis seimbang dan idempoten per sumber (0 duplikat).
- Index unik `id`/`doc_no` aktif tanpa kegagalan.
- Registri koleksi lengkap (0 koleksi tak terdaftar).
- Backup BSON lossless (144 koleksi, 7.562 dokumen, 0 beda).
- Lingkup toko ditegakkan pada penjualan harian, BDO, dan reservasi.
- Kunci periode berlaku di sebagian besar jalur.
- GR per PO, mark-paid, receipt AR penuh, dan validasi penjualan harian tahan klik ganda.
- Duplikat pelanggan lewat format telepon/email ditolak.

**Yang diminta dari pemilik:**
- Setujui paket P0 (§7): 11 tindakan, kebanyakan kecil.
- Putuskan K-01–K-10 (§8), terutama status PKP, PPh 21, dan metode biaya persediaan.
- Izinkan hitung baca-saja di produksi untuk mengukur kerusakan data lama.

---

## 2. Cakupan, metode, dan batasan

### 2.1 Denominator (inventaris @ e89753d)

| Besaran | Nilai |
|---|---|
| Route API | **873** (GET 442, POST 323, DELETE 50, PUT 32, PATCH 26); 359 ber-path-param |
| Auth route | 724 berizin, 96 login-saja (42 non-GET), 36 publik, 9 per peran, 8 pelanggan-loyalty |
| Route by-id tanpa lingkup (heuristik) | 234, dari jumlah itu 210 menyentuh koleksi ber-lingkup toko |
| Koleksi terdaftar | **150** (147 aktif, 3 deprecated); 0 nama tak terdaftar; +11 `*_archive` dinamis di luar registri |
| Koleksi berisi di seed demo | 53 dari 147 (94 kosong) |
| Situs tulis aplikasi | **628** |
| — membawa lingkup toko | 25 (**4 %**) |
| — klaim atomik/CAS | 51 (**8 %**; 11,4 % dari 447 update/delete) |
| — baca-ubah-tulis tanpa CAS | 197 dari 447 |
| — dibangun dari model Pydantic | 8 (**1 %**) |
| — di dalam transaksi | **0** (MongoDB standalone, tanpa `start_session`) |
| Validator `$jsonSchema` | **0** |
| Koleksi tanpa kunci unik bisnis | 99 dari 145 (27 di antaranya koleksi uang/legal) |
| `INDEX_FAILURES` setelah boot | 0 |
| Job terjadwal | 17 (proses tunggal) |

### 2.2 Per laporan

| Laporan | Cakupan | Metode | Temuan asal |
|---|---|---|---|
| A1 Keuangan | 32 koleksi (21 mendalam), 12 dari 21 router, ±45 dari 109 service, 86 dari 109 baris route | statis P1–P9 + 5 skrip eksperimen (`putaran1/A1/exp1–5.py`) | 33 (K1 · T9 · S15 · R8) |
| A2 Operasi | 43 koleksi (27 penuh, 4 sebagian), 97 + 33 dari 196 situs tulis, 65 dari 95 baris route | statis + `A2/exp/exp_a2.py` (E1–E7), `exp_a2b.py` (E8–E9) | 23 (T7 · S13 · R3) |
| A3 SDM & Platform | 35 dari 72 koleksi (semua 16 uang/legal), 89 dari 155 route by-id, ±115 dari 290 situs tulis | statis + `A3/eksperimen_a3.py` (E1–E4) | 22 (K2 · T8 · S8 · R4) |
| B Profil empiris | 145 koleksi diprofil di 5 keadaan; 235 panggilan API dengan 9 peran | seed asli → alur API → profiler + cek domain + pemeriksa bawaan; eksperimen E1–E6 | 19 (T3 · S11 · R5) |
| C Fitur rencana | kontrak POS API v1 + OpenAPI vs kode yang ada; rencana AI; sisa P4/P5 | analisis rancangan (TK/ST), 3 skrip statis | 32 (K1 · T15 · S13 · R3) |

### 2.3 Batasan (berlaku untuk semua angka di laporan ini)

- **mongomock, bukan MongoDB 7.**
  - Race dibuktikan dengan selang-seling `asyncio` (`yield_ops=True`, `sleep(0)` per operasi DB). Ini setara dengan
    produksi yang memakai 1 worker uvicorn dan MongoDB standalone.
  - Latensi asimetris dan multi-worker **tidak** diuji, sehingga hasil "terbantah" hanya berlaku untuk interleaving tersebut.
  - Semantik `$sum` atas string, collation, `collStats`/`$indexStats` berbeda atau tidak tersedia.
- **Seed kecil, jalur normal.** 74 koleksi tetap kosong setelah alur API, misalnya penyusutan, jurnal berulang,
  e-Faktur/e-Bupot, insentif, FOC, `sales_*`, dan semua koleksi AI. Koleksi ini hanya dinilai dari kode.
- **Sampel.** A2 dan A3 menyatakan bagian yang tidak dibaca (§10.3). `smart_import/service.py` (19 situs tulis),
  `_outlet_budget/*`, CMS, AI Auditor, dan `data_migrations.py` belum dibaca.
- **Tanpa data produksi.** Besaran kerusakan nyata belum diketahui. Konfigurasi VPS juga belum dilihat, termasuk
  `STORAGE_BACKEND`, `TAX_PPH21_ENABLED`, dan pemakaian modul aset.
- **Tes aplikasi tidak dijalankan.** Klaim hukum/pajak/PDP **perlu dikonfirmasi ke konsultan**.

---

## 3. Register temuan gabungan (E-xx)

Satu masalah yang dilaporkan beberapa sudut digabung menjadi satu E, dengan semua ID asalnya disebut. Severity
mengikuti rubrik KONTEKS §9. Bila severity diubah dari laporan asal, alasannya ditulis miring di judul.

**Jumlah: Kritis 3 · Tinggi 24 · Sedang 35 · Rendah 13 (total 75).** Ke-97 ID asal A1/A2/A3/B semuanya terpetakan,
ditambah 4 bagian sistem berjalan dari C (C-06, C-13, C-17, C-25) dan 1 temuan penggabung.

| ID | Judul | Severity | Domain | ID asal | Verifikasi | Roadmap |
|---|---|---|---|---|---|---|
| E-01 | Lampiran privat bisa diunduh tanpa login lewat `/uploads/...`; daftar lampiran membuka `storage_path` ke semua pengguna login — _Kritis bila `STORAGE_BACKEND=local` (bawaan & contoh produksi); dengan s3 tinggal kebocoran daftar (Sedang)_ | Kritis | Platform/PII | A3-01 | DE+TK | P0-1 |
| E-02 | Aset tetap tidak tersambung ke GL: kode COA hard-code tidak ada di COA, kegagalan jurnal ditelan, periode tak dicek, hapus setelah penyusutan — _Bila modul aset dipakai di produksi_ | Kritis | Keuangan | A1-04 | DE+TK | P0-4 |
| E-03 | PPh 21 bukan TER, BPJS pemberi kerja tidak di bruto, flag default mati; ekspor SPT memasukkan draft, maks. 50 baris, NPWP nol — _Perlu konsultan pajak_ | Kritis | SDM/Pajak | A3-02 | TK | P0-9 → P1-2 |
| E-04 | Hash kata sandi pengguna tersimpan di `audit_log` dan terbaca EXECUTIVE/OWNER/FINANCE_MANAGER | Tinggi | Platform/PII | A3-05 | DE+TK | P0-2 |
| E-05 | Data Management bisa menghapus/mengganti seluruh data keuangan & `audit_log` tanpa jejak audit; override retensi 1 hari — _Bersyarat peran SUPER_ADMIN + frasa konfirmasi → Tinggi, bukan Kritis_ | Tinggi | Platform/Keuangan | A1-10, A3-06 | TK | P0-3 |
| E-06 | Write-off piutang tanpa jurnal (konfigurasi bawaan), menelan kunci periode, menerima draft, berlomba dengan receipt — _Terdeteksi bila AR subledger dibandingkan GL (kontrol itu belum ada, E-35)_ | Tinggi | Keuangan | A1-05, B-01, A1-18(sebagian) | DE+TK | P0-5 |
| E-07 | Tarif PPh potong ≤ 1 % dibaca sebagai pecahan: 0,5 % → 50 %, 1 % → 100 % | Tinggi | Keuangan/Pajak | A1-03 | DE+TK | P0-6 |
| E-08 | PPh potong tanpa `wh_coa_id` → bank dikredit bruto, utang PPh tak tercatat; gagal catat withholding ditelan | Tinggi | Keuangan/Pajak | A1-07 | DE+TK | P0-6 |
| E-09 | Payment run dengan `pay_ids` ganda menggandakan jurnal (Dr beban 2×, Cr bank 2×) | Tinggi | Keuangan | A1-02 | DE+TK | P0-6 |
| E-10 | Credit note disetujui dua kali bersamaan → outstanding invoice dikurangi dua kali, JE sekali | Tinggi | Keuangan | A1-06 | DE+TK | P0-7 |
| E-11 | Pembelian mendesak disetujui dua kali → kas kecil terpotong dua kali | Tinggi | Operasi | A2-01 | DE+TK | P0-7 |
| E-12 | Mesin approval tanpa klaim status (CAS): keputusan ganda; adjustment disetujui dua kali → mutasi stok ganda — _A3-12 (Sedang) digabung ke A2-02 (Tinggi, DE)_ | Tinggi | Operasi/Platform | A2-02, A3-12 | DE+TK | P0-7 |
| E-13 | Service charge/insentif: dokumen ganda per periode+toko (unik parsial pada status yang tak pernah ditulis); payroll menjumlah semua | Tinggi | SDM/Payroll | A3-03 | DE+TK | P0-7 |
| E-14 | Voucher ditukar dua kali bersamaan; dua penukaran sukses, satu jurnal — _Lokasi nyata `services/_hr/voucher.py`; `voucher_service.consume_voucher` = kode mati (E-75)_ | Tinggi | Penjualan/CRM | B-02 | DE+TK | P0-7 |
| E-15 | Invoice vendor sama diterima dua kali (lewat PO berbeda bersamaan, atau beda huruf/spasi) → AP & JE ganda | Tinggi | Pengadaan/Keuangan | B-03, A2-11, A1-33 | DE+TK | P0-8 |
| E-16 | Penulisan persediaan (transfer, kirim, terima, adjustment, approve/reject, baris & submit opname) tanpa lingkup outlet — _Bersyarat peran INVENTORY_* tersekop_ | Tinggi | Operasi | A2-05 | DE+TK | P0-10 |
| E-17 | Lembur: manajer outlet melihat & memutus lembur semua outlet; lembur tidak pernah masuk payroll — _Aspek bayar perlu konsultan ketenagakerjaan_ | Tinggi | SDM | A3-08 | TK | P0-10 + P1-2 |
| E-18 | Kunci periode bisa dilewati lewat bulan yang belum punya dokumen periode (di antara/sebelum periode closed) | Tinggi | Keuangan | A1-01 | DE+TK | P0-11 |
| E-19 | e-Faktur: nomor tidak disimpan per dokumen, AR ber-PPN tidak ikut, tarif & NPWP tetap; e-Bupot hanya PPh 23 tanpa nomor tersimpan — _Perlu konsultan (status PKP, Coretax)_ | Tinggi | Pajak | A1-08, A1-22 | TK | P1-1 |
| E-20 | Saldo awal AP hasil impor tidak bisa dilunasi; rollback impor meninggalkan subledger ≠ GL | Tinggi | Keuangan | A1-09 | TK | P1-5 |
| E-21 | Valuasi persediaan = qty × biaya mutasi terakhir, ≥ 5 metode berbeda; dashboard eksekutif tanpa filter outlet — _B-04 (Sedang) dinaikkan: laporan, eksekutif, transfer & rekon AI bergantung padanya_ | Tinggi | Operasi/Keuangan | A2-03, B-04 | DE+TK | P1-3 |
| E-22 | Adjustment: biaya dari klien + netting nilai → selalu Tier 1, JE bernilai 0 | Tinggi | Operasi/Keuangan | A2-04 | DE+TK | P1-3 |
| E-23 | Satuan (UOM) tidak kanonis: stok tampil 'pcs', penjumlahan & perbandingan harga lintas satuan | Tinggi | Operasi/Pengadaan | A2-07, A2-08 | DE+TK | P1-3 |
| E-24 | Cuti dari UI menyimpan `users.id` sebagai `employee_id`, outlet kosong; `days_count` & lewati kuota dari klien — _B-12 (Sedang) dinaikkan: 100 % cuti dari UI salah identitas_ | Tinggi | SDM | A3-07, B-12 | DE+TK | P1-4 |
| E-25 | Payroll tanpa keunikan per karyawan-periode; karyawan pindah outlet bisa ikut dua run | Tinggi | SDM/Payroll | A3-04 | TK | P1-4 |
| E-26 | Uang muka reservasi hanya status: tanpa jurnal, batal → 'refunded' otomatis, nominal tak divalidasi | Tinggi | Penjualan | A2-22, C-25(bagian sistem ada) | TK | P1-5 |
| E-27 | Reset password/ubah pengguna tanpa cek peran target (pemegang izin bisa mengambil alih SUPER_ADMIN) — _Laten: izin bawaan hanya SUPER_ADMIN_ | Tinggi | Platform/RBAC | A3-10 | TK | P1-8 |
| E-28 | Tier approval kasbon membaca `amount`, data menyimpan `principal` — _Diturunkan dari Tinggi: butuh workflow bertingkat kustom; approver & SoD tetap wajib_ | Sedang | SDM | A3-09 | TK | P1-4 |
| E-29 | AR receipt parsial: dugaan lost update pada latensi asimetris (tidak tereproduksi) — _B-E1d hanya membantah receipt penuh ganda_ | Sedang | Keuangan | A1-11 | DG | P1-7 |
| E-30 | Rekon bank: target dipakai ulang; apply rekon AI tidak idempoten | Sedang | Keuangan | A1-12, A1-13 | TK | P1-7 |
| E-31 | Transisi status tanpa CAS: voucher kas, transfer dana, reimburse, cancel payment, periode, PR→PO (2 PO), RFQ, redemption, keputusan HR, aksi AI — _A2-10 DE (2 PO)_ | Sedang | Lintas domain | A1-14, A2-10, A2-18, A3-19 | DE+TK | P1-7 |
| E-32 | Tanpa pemisahan tugas (SoD) pada dokumen keuangan selain Payment | Sedang | Keuangan | A1-15 | TK | P2-5 |
| E-33 | JE manual lemah (sen/akun postable), auto-reverse setengah jadi, jurnal berulang bisa ganda | Sedang | Keuangan | A1-16 | TK | P2-5 |
| E-34 | Settlement pajak tidak diulang setelah periode dibuka ulang | Sedang | Pajak | A1-17 | TK | P1-9 |
| E-35 | Laporan AR: aging/overdue/rekap menghitung draft; 'AR Reconciliation' tanpa GL & memakai saldo hari ini | Sedang | Keuangan | A1-18, B-09 | DE+TK | P1-9 |
| E-36 | Klasifikasi COA bebas (type/category tanpa kendali) | Sedang | Keuangan | A1-19 | TK | P2-3 |
| E-37 | Cek tutup buku tanpa subledger vs GL; checklist memakai source_type salah | Sedang | Keuangan | A1-20 | TK | P1-9 |
| E-38 | Dashboard: tanggal UTC, pendapatan bruto, MTD ikut data terhapus | Sedang | Keuangan | A1-21 | TK | P1-9 |
| E-39 | Nomor bisnis tanpa index unik: invoice_no AR, asset_code, penyusutan (aset, periode), sumber voucher kas, nomor PR; `doc_no` tanpa unik di 3 koleksi — _A1-31 (race seri nomor) tetap dugaan_ | Sedang | Lintas domain | A1-23, A1-31, B-10 | DE+TK | P1-6 |
| E-40 | Dua skema dokumen di `payment_requests` | Sedang | Keuangan | A1-24 | TK | P2-2 |
| E-41 | PPN 12 % × DPP penuh (bukan DPP nilai lain 11/12) — _Perlu konsultan_ | Sedang | Pajak | A1-25 | TK | P1-1 |
| E-42 | Ekspor PR (xlsx) tanpa lingkup outlet | Sedang | Pengadaan | A2-06 | DE+TK | P0-10 |
| E-43 | Kosakata `movement_type` terpecah: GR menulis `receipt`, pembaca AI mencari `purchase_receive`/`sale` (tak ada penulis `sale`) | Sedang | Operasi | A2-09, B-05, C-13(bagian sistem ada) | DE+TK | P1-3 |
| E-44 | Opname: qty negatif diterima, tanpa approval; izin `inventory.opname.approve` tak dipakai | Sedang | Operasi | A2-12 | DE+TK | P1-3 |
| E-45 | Kas kecil bisa overdraw | Sedang | Operasi | A2-13 | TK | P1-7 |
| E-46 | Pembelian mendesak: total negatif diterima; tanpa tanggal → 500 | Sedang | Operasi | A2-14 | DE+TK | P1-10 |
| E-47 | Master generik tanpa model/referensi: mass assignment, kode berspasi kembar, field bebas | Sedang | Master | A2-15, B-14 | DE+TK | P2-3 |
| E-48 | KDO/BDO: regex nama tak di-escape (item salah/baru/500), auto-create item, `unit_cost` dari pemanggil | Sedang | Pengadaan | A2-16, B-06 | DE+TK | P2-3 |
| E-49 | PII pelanggan/loyalty terbaca manajer outlet lintas grup; member otomatis + WA tanpa persetujuan — _Perlu konsultan PDP_ | Sedang | CRM/PII | A2-17, C-17(bagian sistem ada) | TK | P1-11 |
| E-50 | Tanpa batch/kedaluwarsa/halal; PPN masukan dikapitalisasi — _Statis + dugaan_ | Sedang | Operasi/Pajak | A2-19 | DG | P2-6 |
| E-51 | `vendor_items` di-upsert dari PO draft | Sedang | Pengadaan | A2-21 | TK | P2-3 |
| E-52 | Tautan karyawan↔pengguna lewat email/user_id tak unik & tak dinormalisasi (slip gaji bisa tampil ke orang lain) | Sedang | SDM/PII | A3-11, B-13 | DE+TK | P1-4 |
| E-53 | Rute HR tanpa lingkup; `/api/master/employees` terbuka untuk semua login; masking blacklist; izin kasbon memberi payroll | Sedang | SDM/PII | A3-13 | TK | P1-11 |
| E-54 | Cicilan kasbon bisa terlewat | Sedang | SDM/Payroll | A3-14 | TK | P1-2 |
| E-55 | `post_payroll` gagal sebagian meninggalkan status campur | Sedang | SDM/Payroll | A3-15 | TK | P1-2 |
| E-56 | `mask_pii` AI default mati; gaji/kesehatan tidak termasuk kunci PII | Sedang | Platform/PII | A3-16 | TK | P1-11 |
| E-57 | Ekspor/preview Data Management membawa `password_hash`, `refresh_tokens`, `system_settings`; ekspor→impor tidak lossless | Sedang | Platform | A3-17, B-16 | DE+TK | P0-3 |
| E-58 | 11 koleksi `*_archive` tak terdaftar & tanpa retensi; lamaran kerja tanpa persetujuan/retensi | Sedang | Platform/Retensi | A3-18 | TK | P1-11 |
| E-59 | Tanggal non-ISO ('31/12/2026') disimpan mentah; periode jadi '31/12/2' | Sedang | Lintas domain | B-07 | DE+TK | P1-10 |
| E-60 | Waktu UTC dipotong, bukan dikonversi ke WIB; `date.today()` UTC; nomor per tahun UTC | Sedang | Lintas domain | B-08, A1-27, A2-20 | DE+TK | P1-10 |
| E-61 | Uang/qty tersimpan sebagai string; `$sum` mengabaikan string → dasar insentif kurang — _Konsumen `$sum` diverifikasi lewat kode (mongomock)_ | Sedang | Lintas domain | B-11 | DE+TK | P1-10 |
| E-62 | Metode bayar tipe `other`/tak dikenal dijurnal ke Kas; metode ber-rekening dibukukan bruto ke bank — _Sistem kini: butuh admin membuat tipe di luar daftar; terlihat di hitung kas. C-06 tetap Tinggi untuk POS_ | Sedang | Keuangan | C-06(bagian sistem ada), A1-30 | TK | P2-2 |
| E-63 | Validasi input lemah (qty/total negatif tersimpan sebagai draft) | Rendah | Keuangan | A1-26 | DE | P2-7 |
| E-64 | Enum basi / status tanpa daftar pusat | Rendah | Lintas domain | A1-28 | TK | P2-2 |
| E-65 | GET jurnal per id tanpa lingkup (hanya peran finance tingkat grup) | Rendah | Keuangan | A1-29 | TK | P2-7 |
| E-66 | Kompensasi GR me-void JE posted secara lunak (bukan jurnal pembalik) | Rendah | Keuangan | A1-32 | TK | P2-7 |
| E-67 | Field `outlets.brand` tak ada (pembaca memakainya) | Rendah | Master | A2-23 | TK | P2-7 |
| E-68 | Higiene RBAC (izin tak terpakai/tumpang tindih) | Rendah | Platform/RBAC | A3-20 | TK | P2-7 |
| E-69 | Ketidakcocokan nama field baca/tulis kecil | Rendah | Platform | A3-21 | TK | P2-7 |
| E-70 | `is_secret` ditentukan pemanggil; kunci Fernet dibuat ulang diam-diam; webhook Telegram tanpa secret bila env kosong | Rendah | Platform/Keamanan | A3-22 | TK | P1-8 |
| E-71 | AR `auto_post` gagal → 409 tetapi draft & nomor sudah tersimpan | Rendah | Keuangan | B-15 | DE | P2-4 |
| E-72 | `seed_reset` tanpa drop membuat cuti & payroll yatim | Rendah | Data demo | B-17 | DE | P2-4 |
| E-73 | Seed demo rusak secara akuntansi (GL 1301 kredit, 39 GR posted tanpa JE) → pemeriksa bawaan selalu merah — _Dampak proses: tes di atas seed tak menangkap GL salah_ | Rendah | Data demo | B-18 | DE | P2-4 |
| E-74 | Representasi campur (coa_code null di JE otomatis, dll.) | Rendah | Lintas domain | B-19 | DE | P2-1 |
| E-75 | `voucher_service.consume_voucher` kode mati dengan pola tanpa CAS — _Temuan rekonsiliasi B-02_ | Rendah | Penjualan | PENGGABUNG | TK | P2-4 |

**Sumber DE untuk butir Sedang/Rendah.** Butir Kritis/Tinggi ada di §4.

| E | Skrip → keluaran | Hasil |
|---|---|---|
| E-31 | `A2/exp/exp_a2.py` → `exp_a2.out` E4 | 2 PO dari 1 PR |
| E-35 | `putaran1/B/s4_checkers.py` → `checkers_E_api.json` | rekon AR tanpa GL |
| E-39 | `putaran1/B/s2_flows.py` → `flows_log.json` | `invoice_no` kembar diterima |
| E-39 | `putaran1/A1/exp5.out` | 2 entri penyusutan untuk periode yang sama |
| E-42 | `exp_a2.out` E5 | ekspor PR 71 baris, 7 outlet, oleh pengguna 1 toko |
| E-43 | `putaran1/B/s3_experiments.json` E4 | `total_pembelian` tidak berubah setelah GR |
| E-44 | `exp_a2.out` E7 | `counted_qty = -5` diterima |
| E-46 | `exp_a2.out` E1b/E1c | total −75.000 → 200; tanpa tanggal → 500 |
| E-47 | `s2_flows.py` → `profile_E_api.json` | vendor kembar setelah normalisasi; field `balance` bebas |
| E-48 | `s3_experiments.json` E3 | `.*` → item lain; `[` → 500 |
| E-52 | `s2_flows.py` → `flows_log.json` | email huruf besar → slip tampil ke pengguna lain |
| E-57 | `s3_experiments.json` E5 | datetime → string pada 4.012 dokumen; `system_settings` kembar |
| E-59–E-61 | `s2_flows.py` → `diff_A_vs_E.json`, `profile_E_api.json` | tanggal `31/12/2026`, `Z` dipotong, angka string |
| E-63 | `putaran1/A1/exp2.out` E5 | total negatif tersimpan sebagai draft |
| E-71–E-74 | `s2_flows.py`, `s1_seed_idem.py`, `checks_db.py` → `checks_{A_fresh,D_clean,E_api}.json` | — |

Hanya E-29 (A1-11), E-50 (A2-19), dan bagian A1-31 di E-39 yang berstatus **DG**.

---

## 4. Verifikasi ulang Kritis & Tinggi di HEAD `e89753d`

Semua 27 butir dibaca ulang di kode oleh penggabung. **Tidak ada yang terbantah.** Kolom "lapisan lain" mencatat
pengaman yang dicari sebelum temuan dikonfirmasi: dependency FastAPI, middleware/proxy, index, konfigurasi produksi,
dan idempotensi jurnal.

| E | Bukti kode @ e89753d | Bukti eksperimen | Lapisan lain yang dicek | Vonis |
|---|---|---|---|---|
| E-01 | `server.py:340-345` (StaticFiles `/uploads` di root penyimpanan yang sama); `deploy/Caddyfile:16-20` (`/uploads/*` diteruskan ke backend); `core/object_storage.py` (`_backend()` bawaan `local`); `deploy/env.production.example:38`; `services/upload_service.py:158-166` (berkas di `…/private/…`), `:286-301` (`list_attachments` tanpa filter pengguna); `routers/uploads.py:35-50` (hanya `current_user`) | DE `A3/eksperimen_a3.py` → `A3/hasil_eksperimen_a3.txt` E1: anonim `GET /uploads/<path>` 200, isi identik; API by-id 403 | Guard API bekerja, tetapi mount statis berada di luar dependency FastAPI. Tidak ada middleware auth untuk `/uploads`. Dengan `STORAGE_BACKEND=s3`, eksposur statis hilang tetapi daftar + path tetap bocor | **Terkonfirmasi** (Kritis untuk backend `local`) |
| E-02 | `services/fixed_asset_service.py:45-53` (COA 1601/6101/1001/8001/7001/3300/3200 tidak ada di `seed/seed_demo.py` COA_TREE, yang juga dipakai seed produksi); `:228-289`, `:335-365`, `:400-428` (try/except menelan; entri penyusutan disisipkan walau JE None; periode & hapus tak dicek) | DE `putaran1/A1/exp5.py` → `exp5.out`: 0 JE penyusutan, 2 entri periode sama, periode closed/"abc" diterima, hapus setelah penyusutan diterima | Frontend tidak mengirim akun aset (grep `coa_asset_id`/`coa_dep_exp_id`/`coa_accum_dep_id` nihil). Tidak ada unik `(asset_id, period)`. Checklist tutup buku memakai `source_type` lain sehingga tidak ada alarm | **Terkonfirmasi** |
| E-03 | `services/hr_constants.py:87-100` (metode disetahunkan ×12; `TAX_PPH21_ENABLED` bawaan `"false"`); `services/_hr_payroll/cycle.py:94-170` (bruto = gaji + tunjangan + SC + insentif tanpa BPJS pemberi kerja; snapshot tanpa NPWP); `routers/tax.py:158-178` (status `posted/approved/draft`, `to_list(50)`, NPWP bawaan nol) | — (TK) | Tidak ada mesin TER lain. Bila flag produksi mati, PPh 21 tidak dihitung sama sekali | **Terkonfirmasi**, perlu konsultan |
| E-04 | `routers/admin.py:140-152` (`audit_log(after=serialize(doc))` sebelum `password_hash` dibuang); `core/audit.py:8-36` (tanpa redaksi); `services/rbac_sync.py:14,16,24` (EXECUTIVE/OWNER/FINANCE_MANAGER punya `admin.audit_log.read`) | DE A3 E2: `after.password_hash` ada, berawalan bcrypt (hanya boolean yang dicetak) | Tidak ada proyeksi/redaksi di endpoint baca audit | **Terkonfirmasi** |
| E-05 | `routers/data_management.py:101-105` (impor replace = `delete_many({})` + `insert_many`); `:325-392` (hapus "ALL" kecuali 4 koleksi `protected`); `:505-562` (preview tanpa cek registri/redaksi); hanya `logger`, tanpa `audit_log`; `routers/admin_ops.py:121-136` + `services/archival_service.py:67-79,109-128` (override retensi min. 1 hari memindahkan `audit_log` ke `audit_log_archive`) | — (TK) | Dijaga `require_role(["SUPER_ADMIN"])` + frasa konfirmasi → bersyarat peran. `protected` hanya users/roles/number_series/system_settings. Arsip retensi = pindah, bukan hapus, tetapi arsip tak terdaftar dan tak tampil | **Terkonfirmasi** (Tinggi) |
| E-06 | `services/_ar/write_off.py:35-105` (tolak hanya paid/cancelled/written_off; mapping `bad_debt_expense` hilang → `warning` "JE skipped"; except menelan; `update_one({"id"})` tanpa status) | DE `putaran1/A1/exp1.out` E4, `exp2.out` E4b; `putaran1/B/s3b_experiments.py` → `s3b_experiments_E2.json`: periode tertutup 200 dengan `je_id` null; receipt + write-off bersamaan → paid + JE write-off | Log eksperimen: "COA 1201 or 6500 not found — JE skipped" pada COA bawaan. Tidak ada index/klaim yang menahan | **Terkonfirmasi** |
| E-07 | `services/_finance/payment_run_templates.py:59-63` (`_wh_fraction` membagi 100 hanya bila > 1), `:205-240`; `frontend/src/portals/finance/PaymentRunTemplateDetail.jsx:265-266,376-377` (UI dalam persen, step 0,5) | DE `putaran1/A1/exp3.out` E9: 0,5 → 5 jt, 1 → 10 jt; `exp4.out` E10 | UI mengirim nilai persen yang sah, jadi 0,5 dan 1 adalah input normal | **Terkonfirmasi** |
| E-08 | `services/_finance/payment_runs.py:355-400`; `services/payment_service.py:164-166,406` (JE PPh hanya bila `wh_coa_id`), `:442-444` (gagal catat withholding ditelan) | DE `exp4.out` E10: PPh 23 tanpa COA → Cr bank bruto 10 jt; withholding 2 dari 3 | Tidak ada validasi model yang mewajibkan `wh_coa_id` | **Terkonfirmasi** |
| E-09 | `services/_finance/payment_runs.py:135-155` (baris JE per `pay_ids` tanpa dedup), `:313-316` (klaim `len(set(pay_ids))`) | DE `exp1.out` E1: Dr 5101 1 jt ×2 / Cr 1110 2 jt | `je_source_unique_partial` tidak menolong karena satu JE run memuat baris ganda | **Terkonfirmasi** |
| E-10 | `services/credit_note_service.py:276-295,369-414` (`approve_note` membaca status, lalu `_claim` `$inc` outstanding sebelum JE idempoten; tanpa klaim status) | DE `exp3.out` E7: outstanding 400 rb (seharusnya 700 rb), 1 JE | Idempotensi JE (FIN-28) hanya melindungi JE, bukan `$inc` | **Terkonfirmasi** |
| E-11 | `services/outlet_service.py:638-678` (status dicek di memori → JE → insert kas kecil tanpa kunci → `update_one({"id"})` tanpa CAS) | DE `A2/exp/exp_a2.out` E1: 2 baris kas kecil, 1 JE, saldo 1.522.524 → 1.422.524 (pembelian 50 rb) | JE idempoten; `petty_cash_transactions` tanpa unik `ref_id` | **Terkonfirmasi** |
| E-12 | `services/_approval/runtime.py:44-60` (SoD di memori), `:118-130`, `:196-206` (`update_one({"id": entity_id})` tanpa status asal); `services/inventory_service.py:462-545` (`_post_adjustment_movements` bila `not journal_entry_id`) | DE `A2/exp/exp_a2.out` E2: mutasi 2, baris 1, JE 1 | Kasbon terlindungi JE idempoten, adjustment tidak. 9 entitas memakai mesin ini (`_approval/constants.py:10-21`); dampak per entitas lain belum diuji (R4) | **Terkonfirmasi** (adjustment) |
| E-13 | `services/_hr/service_charge.py:138-178` (find-then-insert, `doc_no` `SC-{period}-{code}`); `core/db.py:396-404` (unik parsial pada status `in_progress/draft`, padahal kode menulis `calculated`); `services/_hr_payroll/cycle.py:43-58` (payroll menjumlah semua SC/insentif `posted`) | DE A3 E3: 2 dokumen periode+toko sama, `doc_no` identik, keduanya approve 200 | `service_charge_periods` tidak termasuk `_DOC_NO_UNIQUE` (inventaris) | **Terkonfirmasi** |
| E-14 | `services/_hr/voucher.py:107-139` (`redeem_voucher`: status dicek di memori, `update_one({"id"})` tanpa status) | DE `putaran1/B/s3c_voucher_race.py` → `s3c_voucher_race.json`: 2×200, 1 JE redeem, 2 audit redeem; redeem ketiga berurutan 400 | Klaim voucher penjualan harian `outlet_service.py:362-372` **sudah** CAS (jalur lain) | **Terkonfirmasi** (lokasi dikoreksi, §5) |
| E-15 | `services/procurement_service.py:365-372` (`stock_lock` hanya per PO), `:380-400` (`invoice_no.strip()` exact-match `find_one`) | DE `putaran1/B/s3b_experiments.py` → `s3b_experiments.json` E1f: 2×200, 2 GR posted, 2 AP, 2 JE, total AP 200.000; varian huruf/spasi berurutan diterima | Tidak ada index unik `(vendor_id, invoice_no)`. Handler `DuplicateKeyError` tidak berperan | **Terkonfirmasi** |
| E-16 | `routers/inventory.py:74-130,158-180` (transfer create/send/receive, adjustment create/approve/reject, opname lines/submit tanpa `enforce_outlet_scope`); `services/inventory_service.py` (grep: tanpa helper lingkup) | DE `A2/exp/exp_a2.out` E6 (peran sintetis INVENTORY_STAFF tersekop CFS): transfer RST→CFS 200, kirim dari RST 200, adjustment RST 200; kontrol: mulai opname RST 403 | Guard hanya `require_perm`. Peran bawaan INVENTORY_STAFF/MANAGER punya izin tulis; OUTLET_MANAGER tidak (`seed/seed_demo.py`) | **Terkonfirmasi** (bersyarat peran) |
| E-17 | `services/self_service.py:172-202` (`list_overtime`/`decide_overtime` tanpa lingkup); `services/rbac_sync.py:43-45` (OUTLET_MANAGER mendapat `hr.overtime.approve`); grep `overtime` di `services/_hr_payroll/` = 0 | — (TK) | Peran bawaan terdampak langsung | **Terkonfirmasi** |
| E-18 | `services/_period/transitions.py:59-85` (tutup hanya cek periode lebih awal yang `open`; kunci tanpa cek urutan); `services/_period/guards.py:11-20` (tanpa dokumen = terbuka); `services/_journal/_common.py:19-37` (periode yang tak ada dibuat `open`) | DE `exp1.out` E3: tutup 06 & 09, JE 2026-07 → 200; kontrol 06 → 400 | Tidak ada cek kontinuitas periode di lapisan lain | **Terkonfirmasi** |
| E-19 | `services/efaktur_service.py:30-90` (counter di `system_settings`, nomor dibuat per ekspor), `:255-262` (tarif "12" tetap, NPWP perusahaan bawaan nol), `:330-366` (dataset hanya `daily_sales` ber-`tax_type: ppn`; nomor tidak disimpan) | — (TK) | Tidak ada jalur e-Faktur lain (Coretax) | **Terkonfirmasi**, perlu konsultan |
| E-20 | `services/smart_import/records.py:505-522` (AP pembuka `gr_id: None`); `services/_finance/ap_settlement.py:1-45` (pelunasan berbasis `gr_id`); `records.py:585-612` (rollback membalik semua JE, tetapi hanya menghapus `ap_ledgers` tanpa pembayaran) | — (TK) | Tidak ada jalur pelunasan non-GR | **Terkonfirmasi** |
| E-21 | `services/inventory_service.py:95-135` (`$last unit_cost`); `services/executive_service.py:131-135` (tanpa filter bila > 1 outlet) | DE `A2/exp/exp_a2.out` E3 (2.196.684 → 36,01), `exp_a2b.out` E8 (237.472 → 0); B `checks_E_api.json` | GL benar di tingkat transaksi (B: Δmutasi = ΔGL), jadi selisih muncul di laporan/AI/eksekutif | **Terkonfirmasi** |
| E-22 | `services/inventory_service.py:420-440` (`unit_cost` dari klien, `total_value` neto); `services/_approval/evaluator.py:7-30` (`abs(total_value)`); `services/_approval/constants.py:108-129` (Tier 1 < 500 rb); `services/_journal/inventory.py:8-34` | DE `A2/exp/exp_a2b.out` E9: Tier 1, Σdr JE 0 | — | **Terkonfirmasi** |
| E-23 | `services/inventory_service.py:208-225` (baca `unit`, master menulis `unit_default`); `services/procurement_service.py:466-484,555` (satuan teks bebas per baris, bawaan "pcs") | DE tampilan `exp_a2.out` E3/E7; penjumlahan lintas satuan TK | Konversi `ai_purchasing/units.py` tidak dipakai jalur stok | **Terkonfirmasi** |
| E-24 | `services/leave_service.py:104-142` (`employee_id = payload.get("employee_id") or user_id`; `days_count`/`allow_over_quota` dari klien); `frontend/src/portals/hr/LeaveRequests.jsx:414` | DE A3 E4 (`employee_id` = `users.id`, outlet null); B `s2_flows.py` → `flows_log.json` | Model tidak memvalidasi `employee_id ∈ employees` | **Terkonfirmasi** |
| E-25 | `core/db.py:406-416` (unik `(period, outlet_id)` parsial); `services/_hr_payroll/cycle.py:81-107` (duplikat dicek per outlet; karyawan dipilih menurut `outlet_id` saat ini) | — (TK; DE di R4) | Tidak ada unik per karyawan-periode | **Terkonfirmasi** |
| E-26 | `services/_reservation/status.py:80-100` (batal → `deposit_status: refunded`, no-show → forfeited, tanpa uang bergerak), `:145-186` (`update_deposit` tanpa validasi nominal/CAS); grep `deposit` di `services/_journal/` = 0 | — (TK) | — | **Terkonfirmasi** |
| E-27 | `routers/admin.py:78-100,186-212` (`reset_password`/ubah pengguna hanya `require_perm`, tanpa cek peran target) | — (TK) | Izin bawaan hanya dimiliki SUPER_ADMIN → laten sampai ada peran kustom | **Terkonfirmasi** (bersyarat) |

Butir Sedang yang ikut dicek ulang: E-28 (`_approval/evaluator.py:31-56` vs `_hr/advances.py:113,128`) dan E-62
(`_journal/_common.py:220-241`, `models/master.py:164`, `_journal/outlet.py:33-41`).

---

## 5. Konflik antar-laporan dan penyelesaiannya

| # | Konflik | Bukti yang menentukan | Penyelesaian |
|---|---|---|---|
| 1 | Lokasi B-02. Cek orkestrator menunjuk `services/voucher_service.py consume_voucher` | Grep backend: `consume_voucher` **tanpa pemanggil**. Klaim voucher penjualan harian `outlet_service.py:362-372` sudah CAS (`{"voucher_code", "status": "pending"}`). Skrip B `s3c_voucher_race.py` memanggil redeem pada `services/_hr/voucher.py:107-139` | E-14 menunjuk `_hr/voucher.py`. `consume_voucher` menjadi E-75 (Rendah: hapus atau jadikan CAS) |
| 2 | A1-11 "dugaan lost update receipt AR" vs B-E1d "terbantah" | B-E1d menguji dua receipt **penuh** dan klaim atomik bekerja. A1-11 menyangkut receipt **parsial** dengan latensi asimetris; A1-E2/E2b juga tidak mereproduksinya | Tidak bertentangan. E-29 tetap **DG** (Sedang); uji di MongoDB nyata (R4) |
| 3 | Valuasi: A2-03 Tinggi vs B-04 Sedang | B membuktikan GL benar per transaksi. A2 membuktikan laporan, dashboard eksekutif (lintas toko), transfer, dan rekon AI memakai biaya terakhir; satu mutasi menjatuhkan nilai (DE) | Digabung **Tinggi** (E-21): "korupsi data yang mengubah laporan" |
| 4 | Cuti: A3-07 Tinggi vs B-12 Sedang | A3 E4: 100 % cuti dari UI menyimpan `users.id` | Digabung **Tinggi** (E-24) |
| 5 | A3-09 Tinggi (bersyarat) | Tier hanya berlaku dengan workflow bertingkat kustom; approver & SoD tetap wajib; dampaknya pintas tingkat persetujuan, bukan uang hilang | Diturunkan ke **Sedang** (E-28) |
| 6 | A1 §5 "metode bayar tak dikenal → JE tak seimbang → ditolak" vs C-06 "voucher/other → Kas" | `_journal/outlet.py:33-41`: `payment_method_id` yang tidak ada dilewati → JE tak seimbang → ditolak (A1 benar). Metode yang **ada** dengan tipe `other` (sah menurut `models/master.py:164`) → `resolve_receipt_target` → `cash_on_hand` (C benar) | Keduanya benar. E-62 **Sedang** untuk sistem kini (perlu admin membuat tipe di luar daftar; terlihat saat hitung kas). C-06 tetap Tinggi untuk POS |
| 7 | A3-12 Sedang vs A2-02 Tinggi (mesin approval tanpa CAS) | A2 E2 membuktikan mutasi stok ganda. Untuk kasbon, JE idempoten menahan | Digabung **Tinggi** (E-12) |
| 8 | B "kunci periode ditegakkan" vs A1-01 | B menguji periode yang **punya** dokumen closed; A1 menguji bulan **tanpa** dokumen periode | Keduanya benar → E-18 |
| 9 | B "persediaan konsisten Δmutasi = ΔGL" vs A2-04 | B tidak menguji adjustment ber-netting; A2 E9 menunjukkan mutasi ada, JE 0 | Keduanya benar; E-22 pengecualian dari klaim B |
| 10 | A3-06 "override retensi 1 hari menghapus audit log" | `archival_service.py:109-128`: aksi bawaan `archive` = pindah ke `audit_log_archive` lalu hapus dari sumber. Tidak hilang, tetapi arsip tak terdaftar dan tak tampil (E-58) | E-05 dipertahankan Tinggi karena hapus nyata tetap lewat Data Management. Bagian retensi diberi nuansa "pindah, tak terlihat" |
| 11 | Severity A1-30 Rendah dan C-06 Tinggi untuk akar yang sama | lihat #6 | Digabung E-62 Sedang |

---

## 6. Akar masalah awal (AM-x) dan hubungannya dengan audit 11 Des (AK1–AK7)

| AM | Lapis | Akar | E terkait | Hubungan AK lama |
|---|---|---|---|---|
| **AM-1** | teknis | **Baca-cek-tulis tanpa klaim atomik.** Status dicek di memori lalu `update_one({"id"})` (197 dari 447 situs). Idempotensi hanya ada di jurnal (FIN-28), sehingga efek samping lain tetap ganda: `$inc` saldo, kas kecil, mutasi stok, dokumen SC, voucher. Tanpa transaksi multi-dokumen (standalone) | E-09–E-15, E-29, E-31, E-39, E-45, E-75 | **AK4 masih hidup** (tidak ada jalur tulis standar). Perbaikan FIN-28/FIN-03 efektif tetapi lokal |
| **AM-2** | teknis | **Posting GL "best effort".** Kegagalan jurnal ditelan (`try/except` → warning) sementara dokumen tetap berubah status. Kode akun hard-code di luar `gl_mapping`/COA | E-02, E-06, E-08, E-20, E-26, E-34 | **AK2 masih hidup** di jalur posting (kegagalan diam-diam). Akar baru: COA di luar `gl_mapping` |
| **AM-3** | teknis/desain | **Nilai dari klien dipercaya:** harga/`unit_cost`, tarif, `days_count`/flag kuota, `employee_id`, total, tanggal bebas format. Payload `dict` tanpa model (1 % situs tulis lewat model) | E-07, E-22, E-24, E-46, E-47, E-48, E-59, E-61, E-63 | Bagian dari **AK4**. Tidak ada di P0–P3 |
| **AM-4** | desain | **Lingkup toko ditegakkan di jalur baca, tidak di tulis/by-id/ekspor.** 4 % situs tulis membawa lingkup; 234 route by-id tanpa lingkup (heuristik) | E-01 (daftar), E-16, E-17, E-42, E-49, E-53, E-65 | **Akar baru** (tidak ada di AK1–AK7) |
| **AM-5** | desain | **Tidak ada satu definisi per konsep:** valuasi (≥ 5 cara), `movement_type`, satuan, `amount` vs `principal`, format waktu, tipe metode bayar, dua skema `payment_requests`, 24 field status multi-penulis tanpa enum pusat | E-21, E-23, E-28, E-38, E-40, E-43, E-60, E-62, E-64, E-74 | **AK1 + AK3 masih hidup** untuk konsep (registri koleksi sudah menutup AK3 untuk *nama koleksi*). P2 lama efektif hanya untuk persetujuan/anomali/KDO |
| **AM-6** | desain/proses | **Data hukum & jejak audit tidak append-only.** Data Management bisa hapus/ganti semua kecuali 4 koleksi. Audit menyimpan rahasia dan gagal diam-diam (`core/audit.py:33-36`). Ekspor membawa rahasia. Arsip tak terdaftar | E-04, E-05, E-56, E-57, E-58 | **AK7 tertutup untuk backup** (BSON, E6 lossless), tetapi jalur ekspor/impor JSON Data Management masih ada (B-16). **AK6 tertutup sebagian** (job retensi), tetapi `*_archive` tanpa retensi |
| **AM-7** | proses/kepatuhan | **Aturan pajak/hukum tidak diparameterkan dan tertinggal:** PPh 21 TER, DPP 11/12, nomor e-Faktur/e-Bupot (Coretax), lembur PP 35/2021, persetujuan PDP | E-03, E-17, E-19, E-41, E-49, E-50 | **Akar baru** |
| **AM-8** | teknis | **Keunikan bisnis hanya di kode aplikasi** (find-then-insert). 99 koleksi tanpa unik bisnis; index parsial pada status yang tak pernah ditulis; `doc_no` tanpa unik di 3 koleksi | E-13, E-15, E-25, E-39 | P3 lama (unik `id`/`doc_no`) **efektif**, tetapi tidak menjangkau kunci bisnis |
| **AM-9** | desain | **Identitas orang ganda:** `users` vs `employees` dihubungkan lewat email/`user_id` yang tidak unik; UI mengirim `users.id` sebagai `employee_id` | E-24, E-25, E-52 | Pola **AK5** (dua penyimpanan untuk satu konsep, mirip D4 `customers`/`ar_customers`) |
| **AM-10** | proses | **Uji tidak lewat produsen dan tanpa uji balapan/peran.** Seed akuntansi demo rusak (GL 1301 kredit, 39 GR tanpa JE), sehingga pemeriksa bawaan selalu merah dan tidak dipercaya. Uji race hanya untuk JE | E-02, E-06, E-72, E-73 (+ semua E bertanda DE yang lolos CI) | **AK2 masih hidup** di sisi tes. Tes kontrak P1 lama efektif untuk B2–B10, belum untuk jalur uang ini |

**Perbaikan lama yang terbukti efektif (dengan bukti putaran 1):**

| Perbaikan 11 Des | Bukti efektif |
|---|---|
| P1 registri koleksi + mode ketat | 150 terdaftar, 0 nama tak terdaftar di kode (inventaris). Sisa: `*_archive` |
| P2 fungsi baca resmi | antrean persetujuan/anomali/KDO dipakai konsumen; baseline lintas domain 223 → 210 (C §7) |
| P3 unik `id`/`doc_no`, index dari registri | `INDEX_FAILURES` 0 di semua keadaan B; 0 `(source_type, source_id)` ganda |
| P3 backup BSON | B-E6: 144 koleksi / 7.562 dokumen, 0 hilang / 0 tambahan / 0 beda byte |
| P3 job retensi | `audit_log` 180 hari diarsip; koleksi keuangan tanpa `retention` (tidak terhapus job) |
| P0 `schema_diagnose` | jalan di harness, cocok dengan profiler untuk referensi yatim. **Tidak** menangkap tanggal non-ISO, `period` invalid, `invoice_no` kembar (B §5) |
| FIN-01/03/04/05/06/09/10/11/22/28 | sesuai kode (A1 §4), dengan batas: FIN-03 (`pay_ids` ganda → E-09), FIN-09/11 (JE manual → E-33) |

**Belum dikerjakan:**
- P4 (helper stempel, AK4);
- P5 (D1–D10, AK5).

Keduanya menjadi prasyarat POS (C-30).

---

## 7. Roadmap perbaikan

Prinsip urutan:
1. **perbaiki penulis dulu, baru data lama** (pelajaran AK4);
2. **dedup sebelum index unik** (index gagal hanya tercatat di `INDEX_FAILURES`);
3. setiap butir P0 menjadi **tes CI tanpa jaringan** berbasis skrip eksperimen yang sudah ada.

### 7.1 P0 — segera (uang, legal, kebocoran)

| ID | Tindakan | Temuan | Dependensi | Perbaikan data | Cara verifikasi |
|---|---|---|---|---|---|
| P0-1 | Hentikan penyajian statis berkas privat: mount `/uploads` hanya untuk prefix publik, atau dihapus dan dilayani lewat endpoint berizin. Hapus `/uploads/*` privat dari Caddy. `list_attachments` difilter per izin entitas, tanpa `storage_path` | E-01 | Cek tautan frontend/CMS yang memakai `/uploads` publik | Tinjau log akses Caddy untuk `GET /uploads/…/private/…` anonim (K-06) | Tes: anonim `GET /uploads/<private>` → 404/401; pengguna lain tidak melihat lampiran di daftar; ulang A3 E1 |
| P0-2 | Redaksi rahasia di `core/audit.py` (deny-list: `password_hash`, `refresh_token*`, `pin*`, `secret*`, `api_key*`) dan perbaiki `routers/admin.py` | E-04 | — | `$unset` `before/after.password_hash` di `audit_log` dan `audit_log_archive`. Pertimbangkan reset kata sandi wajib untuk akun yang hash-nya terekspos | Tes: buat pengguna → entri audit tanpa field rahasia; hitung baca-saja `after.password_hash` = 0 |
| P0-3 | Kunci Data Management di produksi: koleksi uang/legal/audit ditandai `legal_hold` di registri (tidak bisa dihapus/replace/import), setiap aksi DM menulis `audit_log`, override retensi `audit_log` dibatasi minimum, preview/ekspor diredaksi | E-05, E-57 | K-04 | — | Tes: hapus "ALL"/kategori keuangan → 403; impor replace `journal_entries` → 403; aksi DM tercatat; ekspor `users` tanpa `password_hash` |
| P0-4 | Aset tetap: akun dari `gl_mapping` (tolak bila tidak ada); penyusutan = satu jalur dengan JE wajib (gagal → 4xx, tanpa entri); cek periode; unik `(asset_id, period)`; larang hapus aset yang punya penyusutan | E-02 | K-07 | Hitung `depreciation_entries` tanpa `je_id` dan aset tanpa akun. Jurnal susulan per periode bersama akuntan. Dedup entri ganda **sebelum** index | Ulang `exp5.py` sebagai tes: 1 entri = 1 JE seimbang; periode closed/"abc" → 400; paralel → 1 entri |
| P0-5 | Write-off: JE wajib (gagal → tanpa perubahan status); hormati kunci periode; hanya status sent/overdue/partial; klaim CAS status yang sama dengan jalur receipt | E-06 | AM-1 helper klaim | Invoice `written_off` tanpa JE → jurnal koreksi (Dr beban/CKPN, Cr piutang) di periode berjalan (K-07); cek pasangan receipt + write-off pada invoice yang sama | Ulang `s3b_experiments_E2` + `exp2` E4b sebagai tes: periode tertutup → 4xx; draft → 4xx; bersamaan → satu menang |
| P0-6 | Payment run & PPh potong: tolak `pay_ids` ganda; satu satuan tarif (persen) + validasi 0–100; `wh_coa_id` wajib bila `wh_amount > 0` (dari `gl_mapping` per jenis PPh); gagal catat withholding → error | E-07, E-08, E-09 | — | Template dengan rate ≤ 1 → tinjau dan migrasikan. Payment `wh_amount > 0` tanpa `wh_coa_id` → jurnal koreksi (Dr bank / Cr utang PPh). Run dengan id ganda → jurnal pembalik | `exp1` E1, `exp3` E9, `exp4` E10 menjadi tes CI dengan hasil benar |
| P0-7 | Helper klaim transisi bersama, mis. `claim_transition(coll, id, from, to)` = `update_one({id, status: from})` + cek `matched_count`. Efek samping hanya setelah klaim menang. Terapkan ke approve credit note, pembelian mendesak, mesin approval (`runtime.py`), hitung SC/insentif (perbaiki index parsial ke status yang benar), redeem voucher | E-10–E-14 | — (fondasi untuk P1-7) | Dedup SC/insentif per periode+toko (pilih satu, void lainnya; payroll terdampak → K-07). Cek `petty_cash_transactions` ganda per `ref_id`, mutasi adjustment ganda, CN `outstanding` vs Σ aplikasi, voucher dengan 2 audit redeem | Tes race pola B `s3c` (`yield_ops`) per entitas: tepat satu 200 |
| P0-8 | Invoice vendor: normalisasi nomor (trim, upper, tanpa spasi) + index unik `(vendor_id, invoice_no_norm)` parsial non-deleted; cek di dalam klaim GR | E-15 | — | Cari AP/GR ganda per vendor + nomor ternormalisasi. Batalkan yang kedua dengan jurnal pembalik **sebelum** membuat index | Ulang B E1f: satu 200, satu 409; varian huruf/spasi → 409 |
| P0-9 | PPh 21: pastikan status `TAX_PPH21_ENABLED` dan pemakaian ekspor SPT di produksi. **Bekukan ekspor SPT** (NPWP nol, draft, 50 baris) sampai P1-2 selesai | E-03 | K-02 (konsultan) | Rekap ulang PPh 21 masa yang sudah dilaporkan, untuk menilai perlu tidaknya pembetulan (konsultan) | Ekspor SPT tidak tersedia/berlabel; tes ekspor hanya status final |
| P0-10 | Lingkup tulis: `enforce_outlet_scope` pada transfer (asal & tujuan), adjustment, approve/reject, opname; lembur list/decide difilter `scoped_outlet_ids`; ekspor PR berlingkup | E-16, E-17 (lingkup), E-42 | — | Baca-saja: transfer/adjustment/keputusan lembur oleh pengguna di luar lingkupnya (pembuat vs outlet) | Tes peran tersekop: lintas toko → 403 (ulang A2 E5/E6) |
| P0-11 | Kunci periode tanpa celah: posting ke bulan < periode closed terakhir ditolak bila dokumennya belum ada; penutupan wajib berurutan | E-18 | — | Cari JE di bulan tanpa dokumen periode sebelum periode closed terakhir → tinjau dengan akuntan | Ulang `exp1` E3 → 400 |

### 7.2 P1 — berikutnya (struktur & koreksi, 1–2 sprint)

| ID | Tindakan | Temuan | Dependensi | Perbaikan data | Cara verifikasi |
|---|---|---|---|---|---|
| P1-1 | Dokumen pajak keluaran: nomor e-Faktur disimpan per dokumen (unik); sumber termasuk AR ber-PPN; tarif/DPP dari pengaturan; NPWP wajib. e-Bupot semua jenis + nomor disimpan | E-19, E-41 | K-01 (konsultan) | Faktur yang sudah diekspor tanpa nomor tersimpan → rekonsiliasi dengan Coretax | Tes: ekspor dua kali → nomor sama; AR ber-PPN ikut; DPP sesuai keputusan K-01 |
| P1-2 | PPh 21 TER + perhitungan tahunan Desember, BPJS dalam bruto sesuai aturan, THR, lembur masuk payroll, cicilan kasbon tidak terlewat, `post_payroll` atomik per siklus (klaim + kompensasi) | E-03, E-17 (bayar), E-54, E-55 | K-02, K-08 | Selisih masa lalu (konsultan) | Tes kasus TER per kategori; payroll dengan lembur; kegagalan di tengah → status konsisten |
| P1-3 | Persediaan: satu fungsi valuasi (metode K-03) dipakai laporan/eksekutif/AI/transfer; biaya adjustment dari server; tier dari nilai bruto; satuan kanonis + konversi; kosakata `movement_type` tunggal; opname tanpa qty negatif + approval | E-21, E-22, E-23, E-43, E-44 | K-03 | Hitung ulang nilai persediaan. Jurnal penyesuaian kartu stok vs GL per akhir periode (akuntan). Normalisasi satuan mutasi lama | Tes: nilai laporan = GL; adjustment +/− → tier dari Σ\|nilai\|; konsumen AI melihat GR |
| P1-4 | Identitas orang: `employees.user_id` unik + email ternormalisasi unik; cuti memakai employee dari server; `days_count` dihitung server; unik payroll per `(employee_id, period)`; tier kasbon membaca `principal` | E-24, E-25, E-28, E-52 | — | Petakan `leave_requests.employee_id` (users.id → employees.id lewat `user_id`). Dedup tautan email | Tes kontrak: cuti dari payload UI → `employee_id ∈ employees`; karyawan pindah outlet → 1 slip per periode |
| P1-5 | Uang muka reservasi dijurnal sebagai kewajiban, refund eksplisit; AP pembuka bisa dilunasi; rollback impor konsisten subledger↔GL | E-20, E-26 | K-09 | Deposit tercatat tanpa jurnal → jurnal susulan. AP pembuka yatim → tinjau | Tes: deposit → JE; batal → refund dokumen; rollback → subledger = GL |
| P1-6 | Unik bisnis di DB: `invoice_no` AR, `asset_code`, `(asset_id, period)`, sumber voucher kas, nomor PR dari `number_series`; `doc_no` unik untuk `daily_sales`, `incentive_runs`, `service_charge_periods` | E-39 | P0-7 (dedup SC) | Dedup **sebelum** index; periksa `INDEX_FAILURES` setelah deploy | `test_db_indexes` diperluas; `INDEX_FAILURES` = 0 di produksi |
| P1-7 | Terapkan helper klaim (P0-7) ke semua transisi status uang lainnya: voucher kas, transfer dana, reimburse, cancel payment, periode, PR→PO, RFQ, redemption, keputusan HR, aksi AI; rekon bank idempoten; kas kecil tanpa overdraw | E-29, E-30, E-31, E-45 | P0-7 | PO ganda dari PR yang sama → tinjau | Tes race per transisi (template P0-7) |
| P1-8 | Admin pengguna: reset password/ubah pengguna menolak target dengan peran ≥ diri. Webhook Telegram wajib secret. Kunci Fernet tidak dibuat ulang diam-diam (gagal start bila hilang). `is_secret` ditentukan server | E-27, E-70 | — | — | Tes: pemegang izin non-SUPER_ADMIN gagal reset SUPER_ADMIN; webhook tanpa secret → 401 |
| P1-9 | Kontrol tutup buku & laporan: rekon AR/AP/persediaan/aset subledger vs GL di checklist; aging `as_of`; draft dikecualikan; settlement pajak diulang saat reopen; dashboard WIB & neto | E-34, E-35, E-37, E-38 | P1-3 | — | Tes: checklist merah bila subledger ≠ GL (memakai kasus E-06) |
| P1-10 | Validasi terpusat di jalur tulis uang (model Pydantic): tanggal ISO + konversi WIB (bukan potong), angka numerik, qty/total ≥ 0 | E-46, E-59, E-60, E-61 | P2-1 (helper stempel) | Migrasi idempoten tanggal non-ISO, `period` invalid, angka string | Tes: `31/12/2026` → 422; `…Z` → tanggal WIB benar; `$sum` lengkap |
| P1-11 | PII & retensi: masking bawaan untuk peran non-HR; gaji/kesehatan masuk kunci PII; PII loyalty per lingkup; persetujuan WA/member; `*_archive` terdaftar + retensi; lamaran kerja dengan persetujuan & retensi; `/api/master/employees` dibatasi | E-49, E-53, E-56, E-58 | K-05, K-19 | Kebijakan hapus/arsip data lama sesuai K-05 | Tes: manajer outlet hanya melihat pelanggan tokonya; registri memuat arsip |

### 7.3 P2 — struktural & higiene

| ID | Tindakan | Temuan | Dependensi | Perbaikan data | Cara verifikasi |
|---|---|---|---|---|---|
| P2-1 | P4 lama: helper stempel tulis + cek yang melarang `_now()` manual, **lalu** migrasi format | E-74 (+C-30) | — | migrasi idempoten `data_migrations.py` | cek statis di CI; profil B ulang: 0 format campur |
| P2-2 | Enum pusat untuk status, `movement_type`, tipe metode bayar (tipe tak dikenal ditolak, akun eksplisit); satu skema `payment_requests` | E-40, E-62, E-64 | P2-1 | normalisasi nilai lama | tes: tipe tak dikenal → 400 |
| P2-3 | Model untuk master generik + referensi; regex di-escape; klasifikasi COA terkendali; `vendor_items` hanya dari PO final | E-36, E-47, E-48, E-51 | — | dedup vendor/kode setelah normalisasi | ulang B E3 (KDO) & mass assignment → 422 |
| P2-4 | Seed demo seimbang secara akuntansi; `seed_reset` drop; tes kontrak lewat produsen untuk aset/write-off/PPh; uji race di CI; hapus kode mati | E-71, E-72, E-73, E-75 | P0-* | — | pemeriksa bawaan hijau di seed; daftar tes CI bertambah |
| P2-5 | SoD dokumen keuangan; JE manual lewat validasi yang sama dengan otomatis; jurnal berulang idempoten | E-32, E-33 | — | — | tes SoD & jurnal berulang ganda |
| P2-6 | Batch/kedaluwarsa/halal & perlakuan PPN masukan (bila diputuskan) | E-50 | K-10 | — | — |
| P2-7 | Higiene: validasi input keuangan, lingkup GET jurnal, kompensasi GR dengan jurnal pembalik, `outlets.brand`, RBAC & field baca/tulis | E-63, E-65–E-69 | — | — | tes per butir |

---

## 8. Keputusan pemilik (K-xx)

K-01–K-10 berasal dari temuan sistem berjalan. K-11–K-23 adalah K-01–K-14 laporan C yang dinomori ulang; K-09 C
digabung ke K-09.

| ID | Pertanyaan | Opsi | Rekomendasi | Alasan | Perlu konsultan? | Asal |
|---|---|---|---|---|---|---|
| K-01 | Apakah entitas PKP, dan penjualan mana yang wajib e-Faktur (AR B2B ber-PPN, penjualan outlet PPN)? DPP nilai lain 11/12? | a) PKP: e-Faktur dari AR + daily_sales PPN, DPP 11/12; b) non-PKP: matikan modul | Konfirmasi status. Sampai itu, ekspor e-Faktur diberi label "draf" | E-19/E-41 bergantung sepenuhnya pada status ini | **Ya** (pajak) | E-19, E-41 |
| K-02 | PPh 21 dihitung di ERP atau di luar? | a) ERP (TER + tahunan); b) di luar (konsultan/vendor payroll), ERP hanya mencatat | (b) segera, (a) di P1-2 bila ingin otomatis | Mesin sekarang salah metode dan flag bawaannya mati | **Ya** (pajak) | E-03 |
| K-03 | Metode biaya persediaan | a) rata-rata tertimbang bergerak; b) FIFO; c) periodik (opname) | (a) | Diizinkan standar akuntansi persediaan, cocok untuk F&B, dan bisa dihitung dari GR yang ada. "Harga terakhir" bukan metode yang diakui | Akuntan (ringan) | E-21, E-22 |
| K-04 | Data Management di produksi | a) nonaktifkan hapus/impor replace untuk koleksi uang/legal/audit; b) tetap aktif dengan dua orang + audit | (a) untuk uang/legal/audit; (b) untuk master non-legal | Retensi dokumen pembukuan 10 tahun (UU KUP); pemulihan sudah tersedia lewat backup BSON | Tidak | E-05, E-57 |
| K-05 | Siapa boleh membaca log audit dan PII pelanggan/karyawan lintas toko? | a) hanya SUPER_ADMIN/auditor internal; b) tetap Executive/Owner/Finance Manager dengan redaksi | (a) untuk log mentah, (b) untuk ringkasan teredaksi. PII per lingkup toko | Minimisasi data UU PDP | Hukum (ringan) | E-04, E-49, E-53, E-56 |
| K-06 | Tindak lanjut kebocoran lampiran (E-01) | a) tinjau log akses Caddy, beri notifikasi bila ada akses anonim ke berkas privat; b) hanya perbaiki | (a) | Kewajiban notifikasi PDP bila data pribadi terakses | **Ya** bila ditemukan akses | E-01 |
| K-07 | Cara mengoreksi data historis (aset, write-off, PPh potong, AP ganda, SC ganda) | a) jurnal koreksi di periode berjalan; b) buka ulang periode lama | (a), kecuali periode belum dilaporkan | Periode yang sudah dilaporkan tidak diubah; jejak koreksi jelas | **Ya** (akuntan) | E-02, E-06, E-07–E-09, E-13, E-15 |
| K-08 | Lembur dibayar lewat payroll? Siapa yang menyetujui? | a) payroll + manajer toko (berlingkup); b) di luar sistem | (a) | Lembur wajib dibayar (PP 35/2021); kini tak pernah sampai ke slip | Ketenagakerjaan (tarif) | E-17 |
| K-09 | Akuntansi uang muka (DP) reservasi | a) kewajiban → dikompensasi saat order / refund dokumen; b) pendapatan langsung | (a) | Uang pelanggan sebelum layanan = kewajiban kontrak | Akuntan | E-26, C:K-09 |
| K-10 | Perlu pelacakan batch/kedaluwarsa/halal & perlakuan PPN masukan? | a) ya untuk bahan berisiko; b) tunda | (b), kecuali ada kewajiban sertifikasi halal/audit pemasok | Biaya implementasi besar; belum ada kewajiban yang terdokumentasi | Ya (halal/pajak) bila (a) | E-50 |
| K-11 | Order terlambat ke hari terkunci | ditolak / diterima sebagai penyesuaian | Diterima ke `late` + dokumen penyesuaian; > 7 hari perlu manajer | Uang sudah masuk | Tidak | C:K-01 (C-01) |
| K-12 | Satu koleksi struk untuk impor & POS? | ya / koleksi POS terpisah | Ya: `sales_transactions` + `services/sales_ledger/` | Hindari AK5 | Tidak | C:K-02 (C-28) |
| K-13 | Pemilik `daily_sales` per sumber | — | Hari `source=pos` hanya ditulis agregator; koreksi lewat dokumen penyesuaian | Satu penulis | Tidak | C:K-03 (C-04) |
| K-14 | Sumber harga menu & harga per outlet | — | `menu_items` master + `menu_prices` | D2 | Tidak | C:K-04 |
| K-15 | Kebijakan pajak PB1/SC | — | MVP eksklusif, satu jenis pajak per outlet | Perda bervariasi | **Ya** | C:K-05 (C-10) |
| K-16 | Pembulatan tunai | — | Akun "Pembulatan penjualan", per order, setelah pajak, tunai saja | — | Tidak | C:K-06 |
| K-17 | HPP penjualan per resep atau periodik | — | Per resep harian, opname = selisih | Sejalan dengan K-03 | Akuntan | C:K-07 (C-13) |
| K-18 | Basis poin loyalty | — | Neto setelah diskon, sebelum SC/pajak | — | Tidak | C:K-08 |
| K-19 | Persetujuan pelanggan (PDP) & minimisasi | — | Persetujuan per tujuan; perangkat simpan `member_id` | UU PDP | **Ya** (hukum) | C:K-10 (C-17) |
| K-20 | Penomoran struk boleh bercelah? | — | Per terminal, celah dijelaskan | — | **Ya** (pajak/perda) | C:K-11 |
| K-21 | Order offline dari perangkat yang dicabut | — | Diterima bila `closed_at ≤ revoked_at`, ditandai tinjau | — | Tidak | C:K-12 |
| K-22 | Selisih kas Z-report | — | Akun selisih kas; ambang per outlet; manajer menyetujui | — | Tidak | C:K-13 |
| K-23 | Kerjakan P4 (helper stempel) sebelum POS? | ya / tidak | Ya | Prasyarat sinkron, retensi, idempotensi | Tidak | C:K-14 (C-30) |

---

## 9. Fitur rencana (temuan C) — ringkas

**Status:** POS API v1 belum dibangun (tidak ada `routers/pos*` maupun koleksi `pos_*`). Kontrak transport-nya matang,
tetapi model datanya masih "bentuk API". Jumlah temuan: **Kritis 1 · Tinggi 15 · Sedang 13 · Rendah 3** (C-01–C-32).
Severity dinilai untuk saat fitur dibangun.

**Tiga keputusan yang menentukan:**
1. **C-01 (Kritis).** Order yang tiba setelah hari/periode dikunci tidak punya jalur ke GL → K-11.
2. **C-02/C-11.** `daily_sales` tidak bisa menampung pembulatan, diskon, void, dan refund.
3. **C-28 (AK5).** POS akan membuat model penjualan kedua di samping `sales_transactions` → K-12.

| Severity | Temuan C |
|---|---|
| Kritis | C-01 order terlambat ke hari terkunci |
| Tinggi | C-02 agregat harian tak lengkap · C-03 contoh kontrak bertentangan · C-04 tiga penulis `daily_sales` · C-05 voucher satu per hari · C-06 enum metode bayar (bagian sistem kini → E-62) · C-09 sinkron master · C-10 kebijakan pajak PB1 · C-11 void/refund setelah agregasi · C-12 efek samping tanpa outbox · C-13 tanpa penulis `sale` & jurnal HPP (bagian sistem kini → E-43) · C-14 PIN supervisor di body · C-17 persetujuan pelanggan (bagian sistem kini → E-49) · C-18 semantik idempotensi/409 · C-20 Z-report tanpa kelengkapan · C-28 model order kedua |
| Sedang | C-07 kosakata channel · C-08 hari bisnis/cut-off · C-15 kredensial perangkat · C-16 prinsipal perangkat · C-19 penomoran struk · C-21 hitung buta · C-22 koleksi order tanpa index/retensi · C-23 konvensi uang · C-25 reservasi & deposit (bagian sistem kini → E-26) · C-26 poin loyalty · C-27 OpenAPI · C-29 konteks AI · C-30 P4/P5 belum dikerjakan |
| Rendah | C-24 SSE proses tunggal · C-31 rencana AI tanpa utang data baru · C-32 fitur tiruan frontend |

**Skema target (ringkas, rincian di C §5).** Semua koleksi baru:
- didaftarkan di `core/collections.py` dengan pemilik `services/pos/` (atau `services/sales_ledger/`);
- uang dalam integer rupiah;
- waktu lewat helper stempel P4;
- `business_date` dihitung sekali.

| Tahap | Koleksi/perluasan | Kunci & invarian utama |
|---|---|---|
| MVP | `outlets` (+zona, cut-off, struk), `pos_terminals`, `pos_devices`, `pos_pairing_codes`, `pos_staff_credentials`, `pos_idempotency`, `sales_transactions`/`sales_lines` (+field POS), `daily_sales` (+sumber, penyesuaian, breakdown), `pos_shifts`, `pos_receipt_blocks`, `pos_outbox`, `business_rules.tax_policy`, `payment_methods` (+tipe bersama, akun eksplisit), `menu_items` (+SKU, pajak), `pos_change_log` | unik `(outlet_id, client_id)` & `(outlet_id, receipt_no)` untuk `source=pos`; unik `(device_id, key)` idempotensi; satu shift terbuka per terminal; Σ pembayaran = total yang dihitung server; struk append-only (koreksi lewat refund); tipe bayar tak dikenal ditolak |
| P1 | `pos_refunds` (→ credit note RFD), `pos_cash_movements`, `pos_approvals`, `pos_modifier_groups`, `menu_prices`, `customers.consents[]`, `reservations.phone_key`, `deposit_offset`, jurnal HPP + penulis `sale`, akun pembulatan/diskon/selisih kas | rekon harian Σ order = `daily_sales` |
| P2 | `promotions`, event SSE dari `pos_change_log`, rekon payout marketplace per struk, PB1 per produk | — |

**Keterkaitan dengan sistem kini:**
- POS bergantung pada **P0-7** (klaim atomik), **P2-1/P4** (stempel), **P2-2** (enum metode bayar), dan **K-03/K-17**
  (HPP).
- Jangan membangun POS di atas `daily_sales`/`payment_methods` sebelum E-62 dan E-43 diperbaiki.

---

## 10. Matriks cakupan terisi

Berkas: [`rincian-2026-12-12/putaran1/matriks_cakupan_terisi.csv`](rincian-2026-12-12/putaran1/matriks_cakupan_terisi.csv).
Isinya 506 baris (147 koleksi + 359 route ber-param) dengan kolom inventaris dan enam kolom audit dari A1/A2/A3. Ada
tiga kolom tambahan:
- `temuan_B_C`: temuan B/C per koleksi;
- `E_terkait`: ID gabungan;
- `profil_B`: jumlah dokumen dan anomali dari profil empiris, atau "kosong → hanya statis".

Skrip: `putaran1/gabung/build.py` (register di `gabung/register.py`).

### 10.1 Ringkasan isian per kelompok × kolom

Persentase = sel berisi ✓ atau ID temuan. Angka dalam kurung = jumlah sel yang berisi ID temuan. Sisanya "– alasan"
(tidak diperiksa, beralasan) atau kosong.

| Kelompok | Tipe baris | Baris | model_vs_tulis | baca_vs_tulis | relasi | lingkup_tenancy | keamanan | non_happy |
|---|---|---|---|---|---|---|---|---|
| A1 | koleksi | 32 | 81 % (7 T) | 84 % (16 T) | 75 % (19 T) | 59 % (9 T) | 81 % (5 T) | 62 % (19 T) |
| A1 | route | 109 | 66 % (9 T) | 79 % (24 T) | 73 % (14 T) | 70 % (8 T) | 79 % (11 T) | 59 % (31 T) |
| A2 | koleksi | 43 | 63 % (17 T) | 70 % (10 T) | 65 % (14 T) | 53 % (9 T) | 53 % (6 T) | 65 % (17 T) |
| A2 | route | 95 | 68 % (28 T) | 68 % (11 T) | 65 % (11 T) | 56 % (25 T) | 58 % (15 T) | 65 % (33 T) |
| A3 | koleksi | 72 | 44 % (3 T) | 44 % (11 T) | 32 % (4 T) | 26 % (10 T) | 47 % (21 T) | 40 % (15 T) |
| A3 | route | 155 | 49 % (13 T) | 54 % (35 T) | 41 % (16 T) | 34 % (38 T) | 57 % (38 T) | 54 % (23 T) |

**Total 3.036 sel audit:**
- **57,5 % terisi**;
- 41,6 % "–" dengan alasan;
- 0,9 % kosong tanpa alasan.

Baris lain:
- 246 baris punya setidaknya satu E;
- 74 koleksi kosong di data demo, sehingga hanya bisa dinilai statis.

A3 paling rendah (26–57 %) karena ruangnya terbesar (72 koleksi, 155 route). A3 menyatakan sampelnya: CMS/SEO/AI
knowledge/anomali.

### 10.2 Sel penting (baris uang/legal/publik) yang kosong **tanpa alasan** — celah putaran 2

Ada 17 sel pada 4 baris. Semuanya ditulis "–" saja di matriks asal.

| Kelompok | Tipe | Baris | Kolom |
|---|---|---|---|
| A3 | koleksi | `lb_fund_ledger` | model_vs_tulis |
| A3 | koleksi | `lb_fund_ledger` | lingkup_tenancy |
| A3 | koleksi | `lb_fund_ledger` | keamanan |
| A3 | koleksi | `lb_fund_ledger` | non_happy |
| A3 | koleksi | `number_series` | baca_vs_tulis |
| A3 | koleksi | `number_series` | relasi |
| A3 | koleksi | `number_series` | non_happy |
| A2 | koleksi | `sales_lines` | baca_vs_tulis |
| A2 | koleksi | `sales_lines` | relasi |
| A2 | koleksi | `sales_lines` | lingkup_tenancy |
| A2 | koleksi | `sales_lines` | keamanan |
| A2 | koleksi | `sales_lines` | non_happy |
| A2 | koleksi | `sales_transactions` | baca_vs_tulis |
| A2 | koleksi | `sales_transactions` | relasi |
| A2 | koleksi | `sales_transactions` | lingkup_tenancy |
| A2 | koleksi | `sales_transactions` | keamanan |
| A2 | koleksi | `sales_transactions` | non_happy |

Alasan yang ditemukan penggabung dari catatan baris:
- `sales_lines`/`sales_transactions` diserahkan ke C, tetapi C hanya menilai rancangan POS. **Penulis yang ada**
  (`smart_import/service.py`, 19 situs tulis) belum diaudit siapa pun.
- `lb_fund_ledger` hanya dilihat sekilas lewat `service_charge.post`.
- `number_series` dianggap milik A1/A2, tetapi tidak ada yang memeriksa balapan seri. A1-31 dan C-19 masih dugaan.

Keempatnya masuk R4/R2.

### 10.3 Baris penting yang tidak diperiksa (beralasan) — antrean putaran 2

| Kelompok | Tipe | Baris | Kolom yang dilewati | Alasan di matriks |
|---|---|---|---|---|
| A1 | koleksi | `ar_customers` | lingkup_tenancy, non_happy | tidak diperiksa |
| A1 | koleksi | `asset_events` | model_vs_tulis, baca_vs_tulis, lingkup_tenancy | tidak dibaca |
| A3 | koleksi | `audit_log` | relasi, lingkup_tenancy | tidak relevan |
| A1 | koleksi | `bank_accounts` | lingkup_tenancy, non_happy | tidak diperiksa |
| A2 | koleksi | `budget_increase_requests` | model_vs_tulis, baca_vs_tulis, relasi, lingkup_tenancy, keamanan, non_happy | tidak dibaca putaran 1 (sampel) |
| A1 | koleksi | `budgets` | model_vs_tulis, baca_vs_tulis, relasi, lingkup_tenancy, keamanan, non_happy | dibaca sekilas: transisi approval tanpa CAS, tidak memengaruhi GL; tidak diperiksa |
| A1 | koleksi | `cash_accounts` | model_vs_tulis, relasi, lingkup_tenancy, keamanan, non_happy | tidak dibaca |
| A1 | koleksi | `cash_balance_snapshots` | model_vs_tulis, baca_vs_tulis, relasi, lingkup_tenancy, keamanan, non_happy | tidak dibaca (di luar sampel; prioritas jalur posting uang) |
| A1 | koleksi | `ebupot_export_jobs` | non_happy | tidak diperiksa |
| A3 | koleksi | `foc_entries` | model_vs_tulis, baca_vs_tulis, relasi, lingkup_tenancy, keamanan, non_happy | tidak dibaca (sampel: foc.py; uang kecil, dicatat sebagai sisa) |
| A3 | koleksi | `number_series` | model_vs_tulis, lingkup_tenancy | milik A1/A2; tidak relevan |
| A2 | koleksi | `outlet_budgets` | model_vs_tulis, baca_vs_tulis, relasi, lingkup_tenancy, keamanan, non_happy | tidak dibaca putaran 1 (sampel) |
| A1 | koleksi | `payment_methods` | lingkup_tenancy, keamanan, non_happy | tidak diperiksa |
| A1 | koleksi | `payment_run_templates` | non_happy | tidak diperiksa |
| A3 | koleksi | `refresh_tokens` | lingkup_tenancy | tidak relevan |
| A3 | koleksi | `reimbursements` | baca_vs_tulis | konsumen pembayaran (Finance) tidak ditelusuri → A1 |
| A3 | koleksi | `roles` | lingkup_tenancy | tidak relevan |
| A2 | koleksi | `sales_lines` | model_vs_tulis | milik C (POS) |
| A2 | koleksi | `sales_transactions` | model_vs_tulis | milik C (POS) |
| A1 | koleksi | `tax_codes` | relasi, lingkup_tenancy, keamanan, non_happy | tidak diperiksa |
| A3 | koleksi | `vouchers` | model_vs_tulis, baca_vs_tulis, relasi, lingkup_tenancy, keamanan, non_happy | tidak dibaca (sampel: voucher.py) |
| A1 | koleksi | `withholding_transactions` | lingkup_tenancy | tidak diperiksa |
| A3 | route | `GET /api/files/{path:path}` | model_vs_tulis, relasi, lingkup_tenancy | tidak relevan |
| A2 | route | `GET /api/loyalty/rewards/{reward_id}` | model_vs_tulis, baca_vs_tulis, relasi, lingkup_tenancy, keamanan, non_happy | tidak dibaca putaran 1 (sampel) |
| A3 | route | `GET /api/public/brands/{brand_id}` | model_vs_tulis, baca_vs_tulis, relasi, lingkup_tenancy, keamanan, non_happy | tidak dibaca (sampel; di luar prioritas uang/PII/izin/audit) |
| A3 | route | `GET /api/public/brands/{brand_id}/instagram` | model_vs_tulis, baca_vs_tulis, relasi, lingkup_tenancy, keamanan, non_happy | tidak dibaca (sampel; di luar prioritas uang/PII/izin/audit) |
| A3 | route | `GET /api/public/menu/brands/{brand_slug}/categories` | model_vs_tulis, baca_vs_tulis, relasi, lingkup_tenancy, keamanan, non_happy | tidak dibaca (sampel; di luar prioritas uang/PII/izin/audit) |
| A3 | route | `GET /api/public/menu/brands/{brand_slug}/items` | model_vs_tulis, baca_vs_tulis, relasi, lingkup_tenancy, keamanan, non_happy | tidak dibaca (sampel; di luar prioritas uang/PII/izin/audit) |
| A3 | route | `GET /api/public/menu/brands/{brand_slug}/pdf` | model_vs_tulis, baca_vs_tulis, relasi, lingkup_tenancy, keamanan, non_happy | tidak dibaca (sampel; di luar prioritas uang/PII/izin/audit) |
| A3 | route | `GET /api/public/menu/uploads/menu_images/{filename}` | model_vs_tulis, baca_vs_tulis, relasi, lingkup_tenancy | tidak relevan |
| A3 | route | `GET /api/public/menu/uploads/menu_pdfs/{filename}` | model_vs_tulis, baca_vs_tulis, relasi, lingkup_tenancy | tidak relevan |
| A3 | route | `GET /api/public/news/{news_id}` | model_vs_tulis, relasi, lingkup_tenancy | tidak relevan |
| A3 | route | `GET /api/public/pages/{slug}` | model_vs_tulis, relasi, lingkup_tenancy | tidak relevan |

Prioritas antrean:
1. Koleksi uang yang dilewati utuh: `vouchers` (padahal E-14 terbukti), `foc_entries`, `budgets`, `outlet_budgets`,
   `budget_increase_requests`, `cash_accounts`, `cash_balance_snapshots`.
2. Kolom lingkup/non-happy pada `payment_methods`, `bank_accounts`, `tax_codes`, `ar_customers`,
   `withholding_transactions`.
3. Route publik `public/*`: rendah risiko data, tetapi publik.

---

## 11. Masukan untuk putaran 2

### R1 — akar masalah (konfirmasi & ukur)
- Ukur sebaran AM-1. Dari 197 situs baca-ubah-tulis tanpa CAS, berapa yang menyentuh koleksi uang/legal, dan berapa
  yang efek sampingnya tidak tertutup idempotensi JE?
- Daftar semua `try/except` yang menelan kegagalan `_post_journal`/`gl_mapping.resolve` (AM-2).
- Petakan semua kode akun hard-code di luar `gl_mapping`.
- Cek apakah AM-5 (konsep ganda) dan AM-9 (identitas ganda) bisa digabung ke rencana P5 (D1–D10).

### R2 — relasi & siklus hidup
- **Karyawan ↔ pengguna ↔ cuti ↔ payroll ↔ lembur ↔ kasbon:** siklus lengkap, termasuk karyawan pindah toko dan
  resign (E-24, E-25, E-52, E-54).
- **Reservasi → deposit → order → refund** (E-26, C-25).
- **PR → PO → GR → AP → payment run → PPh potong → e-Bupot**, termasuk kompensasi/hapus GR (E-15, E-66, E-07–E-09).
- **Aset:** beli → penyusutan → pelepasan/hapus (E-02).
- **Arsip retensi:** `*_archive` → pemulihan/backup → retensi akhir (E-58).
- **Penjualan:** `smart_import` → `sales_transactions`/`daily_sales` → JE (celah §10.2).
- `number_series` di bawah konkurensi.

### R3 — keamanan (hanya in-process/lokal)
- **E-01:** semua prefix di root penyimpanan, termasuk `public/`, nama berkas yang bisa ditebak, dan
  `GET /api/files/{path}`.
- **E-04, E-57:** sebaran rahasia lain di `audit_log`, ekspor DM, dan log aplikasi (CWE-532).
- **E-27:** eskalasi lewat peran kustom; izin `admin.*` lain tanpa cek target.
- **E-70:** webhook Telegram tanpa secret, 2 webhook publik lain, 36 route publik.
- **Kandidat BOLA:** 234 route by-id tanpa lingkup (210 pada koleksi ber-lingkup), 42 route login-saja non-GET,
  dan `/api/master/employees` (E-53).
- **PIN WA bot dan aksi agen AI:** usulan dijalankan sebagai pengguna; periksa lingkup.

### R4 — buktikan lewat eksperimen (klaim statis/dugaan)

**Race (harness `yield_ops`):**
- E-12 untuk 8 entitas approval lain (PR, PO, payment request, kasbon, budget, cuti, transfer, invoice AR);
- E-25 payroll ganda untuk karyawan pindah toko;
- E-29/A1-11 receipt parsial;
- E-39/A1-31 seri nomor;
- E-45 overdraw kas kecil;
- E-30 rekon bank;
- E-31 transisi lain.

**Jalur salah:**
- E-17 lembur lintas toko;
- E-27 reset password;
- E-28 tier kasbon;
- E-54 cicilan;
- E-55 `post_payroll` gagal di tengah;
- E-51 upsert `vendor_items` dari draft;
- E-20 pelunasan AP pembuka;
- E-19 ekspor e-Faktur dua kali.

**Di MongoDB 7 nyata (lokal):**
- `$sum` atas string (E-61);
- race di bawah latensi;
- `stock_lock` dengan TTL/crash.

**Data produksi (baca-saja lewat `schema_diagnose`, hanya angka).** Perlu izin pemilik. Yang dihitung:
- aset tanpa akun dan penyusutan tanpa `je_id`;
- invoice `written_off` tanpa JE;
- payment `wh_amount > 0` tanpa `wh_coa_id`;
- `ap_ledgers` dengan `gr_id` null dan saldo > 0;
- bulan tanpa dokumen periode sebelum periode closed terakhir;
- `leave_requests.employee_id ∉ employees`;
- `service_charge_periods` ganda per periode+toko;
- `audit_log.after.password_hash` ada;
- satuan berbeda per item di mutasi;
- adjustment dengan `total_value ≈ 0`;
- `petty_cash_transactions` ganda per `ref_id`;
- invoice vendor ganda setelah normalisasi;
- nilai konfigurasi `STORAGE_BACKEND` dan `TAX_PPH21_ENABLED`.

**Tambahan untuk `schema_diagnose`:** deteksi tanggal non-ISO, `period` invalid, dan kunci bisnis kembar setelah
normalisasi (B §5).

---

## 12. Diperiksa dan ternyata baik / terbantah (gabungan)

**Pembukuan inti**
- Jurnal: sen integer, penyerapan pembulatan, akun postable/aktif, idempotensi `(source_type, source_id)`.
- 0 JE tak seimbang dan TB seimbang (B).
- AP subledger = GL 2101 (B).
- Pembalik ganda dicegah index.

**Tahan klik ganda (DE)**
- GR per PO (B E1a/b).
- Mark-paid payment (B E1c).
- Receipt AR penuh (B E1d; A1 E2/E2b).
- Validasi penjualan harian (B E1e).
- Klaim payment run (FIN-03).
- Klaim jadwal jurnal berulang (eksekusi paralel).
- Transfer send/receive (A2).

**Lingkup & SoD**
- Lingkup ditegakkan untuk penjualan harian, BDO, dan reservasi (B).
- Peran outlet tanpa izin `finance.*`.
- SoD pembayaran dan payroll.
- Executive ditolak approve voucher/CN/transfer dana.

**Validasi**
- Tanggal penjualan harian ketat.
- JE manual menolak `31/12/2026`.
- Edit invoice AR terkunci setelah JE.
- COA yang sudah dipakai dibekukan.

**Data pelanggan & impor**
- `phone_key`/email unik menolak duplikat pelanggan.
- Poin loyalty idempoten per (outlet, struk).
- Impor Cerdas menolak commit ulang.

**Platform**
- Boot ulang idempoten.
- Seed deterministik.
- `INDEX_FAILURES` 0.
- Backup BSON lossless (B E6).
- Endpoint payment request mingguan sudah pensiun (410).
- Lembur lintas tengah malam dihitung benar.

**Kontrak & frontend (C §7)**
- Envelope kontrak sama dengan backend.
- PB1 ke 2116.
- `daily_sales` unik per outlet+hari.
- Tidak ada layar yang memanggil endpoint yang belum ada.

---

## 13. Tautan rincian

- [A1 Keuangan](rincian-2026-12-12/putaran1/A1-keuangan.md)
- [A2 Operasi](rincian-2026-12-12/putaran1/A2-operasi.md)
- [A3 SDM & Platform](rincian-2026-12-12/putaran1/A3-sdm-platform.md)
- [B Profil empiris](rincian-2026-12-12/putaran1/B-profil-empiris.md)
- [C Fitur rencana](rincian-2026-12-12/putaran1/C-fitur-rencana.md)
- [Inventaris](rincian-2026-12-12/inventaris/ringkasan.md)
- [Matriks cakupan terisi](rincian-2026-12-12/putaran1/matriks_cakupan_terisi.csv)
- Audit sebelumnya: [AUDIT_DATA_SCHEMA_2026-12-11.md](AUDIT_DATA_SCHEMA_2026-12-11.md)
