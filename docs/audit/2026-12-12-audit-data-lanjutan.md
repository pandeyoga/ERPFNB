# Audit data lanjutan (putaran 2): konsolidasi akhir

> **Status perbaikan (12 Desember 2026, cabang `claude/bold-newton-uplp38`).** Seluruh P0 gelombang 0–2 dikerjakan, plus
> replica set & transaksi (L-19/L-20) yang dimajukan dari P1 atas keputusan pemilik:
> P0-1 `/uploads` privat ✔ · P0-2 redaksi audit ✔ · P0-3 legal hold DM ✔ · P0-4 aset wajib jurnal ✔ · P0-5 write-off ✔ ·
> P0-6 satuan PPh ✔ · P0-7 klaim atomik ✔ · P0-8 invoice vendor unik ✔ · P0-9 SPT dibekukan ✔ · P0-10 lingkup outlet
> (`authz_assert` 27 → 0 gagal) ✔ · P0-12 COA/mapping ✔ · P0-13 gerbang CI + `tests/audit_regression` ✔ · P0-14 form publik ✔ ·
> P0-15 idempotensi 4 alur uang ✔ (middleware umum P1-15 belum) · P0-16 sebagian: `.env` keluar dari arsip ✔, salinan off-site ditunda
> (KP-12: tetap lokal dulu). Transaksi multi-dokumen: posting GR, Payment, Payment Run, payroll, receipt AR. Langkah deploy:
> `docs/DEPLOY.md` §4a–§4c. Bug P1/P2 yang belum diperbaiki tercatat sebagai `xfail(strict)` di
> `backend/tests/audit_regression/`.
>
> **P1 gelombang 1 (12 Desember 2026, cabang yang sama).** P1-1 pajak keluaran (profil PKP/non-PKP, `tax_invoices`, Coretax,
> e-Bupot) ✔ · P1-2 PPh 21 TER, lembur ke payroll, cicilan kasbon, posting idempoten, e-Bupot 21 ✔ · P1-3 valuasi rata-rata bergerak, satuan, `movement_type` ✔ ·
> P1-4 identitas karyawan ✔ · P1-5 DP reservasi sebagai kewajiban, AP pembuka, impor idempoten ✔ · P1-6 health `degraded` bila
> index unik gagal ✔ · P1-8 auth ✔ · P1-9 `data_invariants` harian + alarm ✔ · P1-10 sebagian: waktu WIB, regex & kode aman
> (validasi Pydantic route uang belum) · P1-11 sebagian: masking bawaan, arsip terdaftar, ekspor anti formula (ledger
> persetujuan KP-23 belum) · P1-12 periode tanpa celah, tutup berurutan ✔ · P1-13 outbox + penyapu klaim ✔ · P1-14 restore ke
> DB baru + swap + latihan triwulanan ✔ · P1-17 siklus pengadaan (batal/tutup PO, pembalikan GR, three-way match, transfer)
> ✔. Belum: P1-7 (G1 = 0), P1-15 (middleware idempotensi umum), P1-16 (lingkup di lapisan data), P1-18 (ADR, G5–G15),
> P1-19 (dependensi). Langkah deploy: `docs/DEPLOY.md` §4d, §5b. Aturan pajak yang belum bersumber resmi ditandai
> **perlu verifikasi konsultan** di kode dan dokumen.
>
> **P1 gelombang 2 (12 Desember 2026, cabang yang sama).** P1-7 transisi status atomik (G1 52 → 0, G11 116 → 0) ✔ ·
> P1-10 validasi Pydantic body route uang (25 route, G9 223 → 200) + tanggal WIB di frontend ✔ · P1-11 ledger persetujuan &
> hapus data subjek (KP-23) ✔ · P1-15 middleware `Idempotency-Key` untuk 94 route uang ✔ · P1-16 lingkup outlet di lapisan
> data, modul tingkat Group (G3 35 → 0, G8 334 → 333) ✔ · P1-18 ADR 0001–0011, gerbang G5–G15, batas ukuran PR ✔ ·
> P1-19 dependensi dikunci dengan hash + job audit `deps` ✔. Verifikasi pajak ke sumber resmi
> (`docs/tax/VERIFIKASI_PAJAK_2026-12.md`): 15 sesuai, 5 diperbaiki, 9 belum pasti. Langkah deploy: `docs/DEPLOY.md` §4e.
>
> **P2 (13 Desember 2026, cabang yang sama).** P2-1 helper stempel waktu + migrasi format lama + buku migrasi
> `schema_migrations` (L-37, E-74, L-58; ADR-0014) ✔ · P2-2 kosakata status & metode bayar `core/enums.py`, satu skema
> `payment_requests`, metode bayar tanpa akun ditolak (L-40, L-41) ✔ · P2-3 rujukan master + RESTRICT, klasifikasi COA,
> JE manual ketat, jurnal berulang unik, `vendor_items` dari PO final (L-42, L-47) ✔ · P2-4 seed demo lewat produsen asli,
> kode mati dihapus (L-53, L-54) ✔ · P2-5 SoD dokumen keuangan, klaim baris rekon bank, settlement PPN setelah buka ulang
> (L-42, L-43, L-44) ✔ · P2-6 batch & kedaluwarsa FEFO (KP-10: tanpa halal; ADR-0013) ✔ · P2-7 L-51, L-52, L-55, L-57,
> L-59, S-21, S-26..S-32 + sisa lingkup P1 ✔ · P2-8 uang integer sen (KP-14): desain ADR-0012 + `core/money.py` ✔,
> konversi data fase F1–F8 berjalan dengan PR terpisah · P2-9 POS ditunda. Gerbang: G8 333 → 327, G10 3 → 0, G12 60 → 59.
> Langkah deploy: `docs/DEPLOY.md` §4f.

Kode yang diaudit: HEAD `e89753d` (12 Desember 2026). Laporan ini menggabungkan putaran 1 ([2026-12-12-audit-data.md](2026-12-12-audit-data.md)),
enam jalur putaran 2 (R1–R6), dua verifikasi adversarial (V1, V2), dan pemeriksaan ulang kode oleh penyusun konsolidasi.
Pembacanya ada dua: pemilik (non-engineer), yang cukup membaca bagian 1, 8, dan 9, serta engineer, yang membaca semua bagian.
Rincian setiap jalur ada di `rincian-2026-12-12/` (lihat bagian 10.3). Register lengkap: L di bagian 10.1, S di bagian 5, H di bagian 7.

**Cara membaca ID**

- **L-xx** = temuan sistem/data. **S-xx** = keamanan. **H-xx** = fitur yang direncanakan (risiko rancangan, belum ada kodenya).
  **KP-xx** = keputusan pemilik.
- Setiap ID gabungan mencantumkan **semua** ID asalnya:
  - putaran 1: E-xx, A1/A2/A3/B/C-xx
  - putaran 2: R1–R6-xx
  - akar masalah: AM-x (asal), R4-A1..R4-A5 (pola akar R4; berbeda dari ID agen A1/A2/A3-xx putaran 1), Pr/De/Te (hierarki di bagian 2)
- Kode bukti:
  - **TK** = terbaca di kode
  - **DE** = didemonstrasikan dengan eksperimen (harness in-memory)
  - **ST** = standar/dokumen resmi
  - **DG** = dugaan, tidak dinaikkan menjadi fakta
- Status verifikasi: DIKONFIRMASI / DIPERSEMPIT / DIBANTAH / TIDAK BISA. "–" berarti belum diverifikasi independen; bukti
  pada tabel tetap milik peneliti jalurnya.
- Butir hukum/pajak (PPh 21 TER, PPN DPP 11/12, Coretax/e-Faktur, PBJT, UU PDP, retensi) ditandai **perlu dikonfirmasi ke konsultan**.

---

## 1. Ringkasan eksekutif

**Yang ditambahkan putaran 2.** Putaran 1 menemukan 75 masalah. Putaran 2 menelusuri mengapa masalah-masalah itu terus muncul, lalu menguji
batas sistem dengan cara yang lebih keras:

- **R1** memetakan akar masalah dan membandingkannya dengan standar (MongoDB, OWASP, PSAK/IAS, UU KUP/PDP).
- **R2** memeriksa relasi antar-data dan siklus hidup dokumen.
- **R3** mengaudit keamanan data.
- **R4** menjalankan 60 kelompok jalur tidak bahagia (±130 sub-kasus: klik ganda, retry, proses mati, jam mundur, restore).
- **R5** menyusun desain ideal untuk POS yang direncanakan.
- **R6** menjalankan pemindai otomatis, matriks otorisasi untuk **873 route** (359 di antaranya ber-path-param), uji properti (Hypothesis),
  dan uji perjalanan waktu.

Dua verifikator independen lalu menguji ulang 113 klaim. Selain itu sudah disiapkan **83 kueri produksi baca-saja**, tetapi kueri ini
**belum dijalankan** ke produksi.

**Hasil gabungan (setelah deduplikasi):** 129 temuan. Untuk H, angka ini adalah risiko rancangan.

| Register | Kritis | Tinggi | Sedang | Rendah | Jumlah |
|---|---|---|---|---|---|
| L (sistem/data) | 3 | 23 | 24 | 9 | 59 |
| S (keamanan) | 1 | 9 | 15 | 9 | 34 |
| H (fitur rencana) | 2 | 19 | 12 | 3 | 36 |

**Paling mendesak:**

1. **Transaksi tidak masuk buku besar, dan tidak ada yang memberi tahu.**
   - Penyusutan dan pelepasan aset tetap (L-01) serta write-off piutang (L-02) diberi status "selesai" walaupun jurnalnya gagal, karena galat
     jurnal ditelan diam-diam.
   - Dengan COA dan pemetaan akun yang dibuat installer produksi, kegagalan ini terjadi **setiap kali**: akun 1601/6101/6500 dan kunci
     `bad_debt_expense` tidak ada (V1).
   - Akibatnya neraca menyimpang dari buku pembantu.
2. **Berkas privat bisa diunduh tanpa login** (S-01). Folder unggahan yang sama juga bisa dipakai untuk menjalankan skrip di sesi admin (S-05).
   Keduanya berlaku bila penyimpanan "local", yaitu bawaan produksi.
3. **Uang keluar dua kali karena klik ganda, dua orang bersamaan, atau kiriman ulang**: credit note, pembelian mendesak, service charge,
   payroll, dan POST yang diulang (L-05 … L-09). Penyebabnya status dicek lalu ditulis tanpa klaim atomik.
4. **Pajak.** Payment ber-PPh tanpa akun PPh mengkredit bank secara bruto (L-04, terbukti pada konfigurasi produksi). PPh 21 tidak memakai
   metode TER (L-03). Keduanya **perlu dikonfirmasi ke konsultan**.
5. **Lingkup toko bocor di jalur yang tidak terlihat:**
   - filter dataset AI (S-04);
   - lembur lintas outlet (S-08);
   - form reservasi publik yang bisa menandai DP "lunas" (S-06).

**Vonis terhadap standar.** Kematangan rata-rata **1,2 dari 4** ("ad hoc"), dengan target realistis 2,9 dalam 12 bulan.
- Kondisi yang menahan skor:
  - Transaksi multi-dokumen berada di 0, karena MongoDB berjalan standalone.
  - Hanya 25,7 % transisi status memakai klaim atomik.
  - CI tidak menjalankan tes domain uang.
  - Tidak ada rekonsiliasi terjadwal antara buku pembantu dan GL.
- Yang sudah kuat:
  - Gerbang izin bekerja di **873 dari 873 route** tanpa penyimpangan.
  - Jurnal selalu seimbang, dengan 1 jurnal aktif per dokumen sumber.
  - Penomoran dokumen atomik.
  - Jalur utama sudah memakai tanggal WIB yang benar.

**Daftar jujur.**

**DIBANTAH**
- **E-65 (A1-29), "GET jurnal per id tanpa lingkup":** sudah diperbaiki sejak commit `4126248` (5 Nov 2026), sebelum putaran 1. Temuan
  putaran 1 itu keliru.
- **Sub-klaim yang dibantah:**
  - "kasir bisa redeem voucher" (E-14): endpoint hanya untuk HR;
  - "ekspor SPT maks. 50 baris" (E-03): yang dibatasi 50 adalah jumlah siklus;
  - "KTP/kontrak bocor" (E-01): tidak ada jalur unggah untuk dokumen itu;
  - "CLAUDE.md hanya berisi aturan UI" dan "kepatuhan 34 %" (R1-01): angka yang benar ≈ 50 %;
  - "11 penelan posting" (R1-08): yang benar 6;
  - "nominal kasbon terbaca" (R6-01): nilainya selalu 0;
  - "`last_price` tidak ada" (E-21);
  - "OWNER membaca hash di produksi" (E-04): OWNER tidak ada di produksi;
  - lockout login sebagai kontrol efektif (R3).
- **Koreksi orkestrator:** spot-check putaran 1 menunjuk `voucher_service.consume_voucher` untuk B-02/E-14. Fungsi itu ternyata **kode
  mati**. Jalur yang sebenarnya adalah `services/_hr/voucher.py` (bagian 5 dan 6).

**DIPERSEMPIT**
- 33 butir (V1: 25, V2: 8). Severity yang turun:
  - Tinggi → Sedang: E-09, E-12, E-14, E-18, R2-01, R2-03/04/05, R3-02, serta 16 butir R4 (antara lain R4-01, R4-05, R4-06, R4-09, R4-23,
    R4-24, R4-31, R4-34).
  - Kritis → Tinggi: R4-08, R4-18, R4-26.
- Severity yang naik: E-06 (Tinggi → Kritis), R6-02 (Sedang → Tinggi bersyarat), E-41 (Sedang → Tinggi bersyarat).

**Masih DUGAAN**
- Semua H-xx: desain, regulasi primer tidak terbaca.
- E-50: batch/halal.
- 81 route di matriks R6 yang diuji pada dokumen kerangka.
- 34 hit "body → `$set`" dan 79 hit "update tanpa status asal" dari semgrep yang belum diperiksa satu per satu.
- **Besarnya dampak di produksi**: 83 kueri belum dijalankan.

---

## 2. Peta sebab-akibat

Akar dari tiga sumber digabung menjadi satu hierarki:
- AM-1..AM-10 (putaran 1);
- AM-11..AM-15 dan R1-xx (R1);
- akar per temuan R3, ditambah A1–A5 dari R4.

Tingkat **Proses** menjelaskan mengapa pola terus terulang, **Desain** menjelaskan apa yang dipilih (atau tidak dipilih), **Teknis**
menjelaskan pola kode, lalu **Temuan** adalah gejalanya.

```mermaid
flowchart LR
  subgraph PR["Proses"]
    Pr1["Pr1 aturan data hanya prosa<br/>AM-11 / R1-01"]
    Pr2["Pr2 CI tanpa tes domain uang<br/>AM-12, AM-10 / R1-02"]
    Pr3["Pr3 keputusan tanpa ADR atau pemilik<br/>AM-13 / R1-05, R1-17"]
    Pr4["Pr4 PR agen AI raksasa, DoD jalur bahagia<br/>AM-15 / R1-19"]
  end
  subgraph DE["Desain"]
    De1["De1 MongoDB standalone<br/>tanpa transaksi, PITR"]
    De2["De2 kontrol detektif, palsu, fail-open<br/>AM-14, R4-A5"]
    De3["De3 lingkup per handler<br/>AM-4, akar R3"]
    De4["De4 konsep dan identitas ganda<br/>AM-5, AM-9"]
    De5["De5 pajak tidak terparameter<br/>AM-7"]
    De6["De6 audit dan berkas tidak terlindungi<br/>AM-6, akar R3"]
    De7["De7 input klien atau publik dipercaya<br/>AM-3, akar R3"]
  end
  subgraph TE["Teknis"]
    Te1["Te1 baca-cek-tulis tanpa CAS<br/>AM-1, R4-A1"]
    Te2["Te2 posting GL best-effort, galat ditelan<br/>AM-2, R4-A3"]
    Te3["Te3 multi-dokumen tanpa atomisitas<br/>R4-A2, R1-10"]
    Te4["Te4 tanpa idempotensi permintaan<br/>R4-A4, R1-04"]
    Te5["Te5 keunikan hanya di aplikasi<br/>AM-8, R1-07"]
    Te6["Te6 payload dict, validasi lemah<br/>R1-16"]
  end
  subgraph TM["Temuan"]
    F1["uang atau stok ganda<br/>L-05..L-08, L-27..L-30"]
    F2["dokumen tanpa jurnal<br/>L-01, L-02, L-04, L-19, L-33"]
    F3["retry atau impor ganda<br/>L-09, L-10, L-12"]
    F4["lintas lingkup<br/>S-04, S-07..S-09, S-11, S-23"]
    F5["pajak salah<br/>L-03, L-13, L-14"]
    F6["rahasia atau jejak hilang<br/>S-01..S-03, S-05, S-19, S-24"]
    F7["angka tak sepakat<br/>L-15, L-16, L-37, L-40"]
  end
  Pr1 --> Te1 & Te2 & Te6
  Pr2 --> Te1 & Te2 & Te5
  Pr3 --> De1 & De5
  Pr4 --> De2 & Te6
  De1 --> Te3 & Te4
  De2 --> Te2 & Te5 & F4
  De3 --> F4
  De4 --> F7
  De5 --> F5
  De6 --> F6
  De7 --> Te6
  Te1 --> F1
  Te2 --> F2
  Te3 --> F2 & F1
  Te4 --> F3
  Te5 --> F3 & F1
  Te6 --> F7 & F4 & F6
```

| Akar gabungan | ID asal | Bukti kunci (HEAD `e89753d`) | Temuan yang ditimbulkan |
|---|---|---|---|
| **Pr1** Aturan integritas hanya prosa, tidak dimuat agen | AM-11, R1-01 | `memory/ENGINEERING_GUARDRAILS.md:370-379` tidak diimpor `CLAUDE.md`; `CLAUDE.md:100-110` memuat bagian Data, tetapi tanpa klaim atomik/idempotensi | Semua Te; L-23 |
| **Pr2** Gerbang otomatis tak mencakup domain uang; tes tidak lewat produsen; seed rusak | AM-12, AM-10, R1-02 | `.github/workflows/ci.yml` memuat 33 berkas tes (dari 67 di `backend/tests`); `tests/audit_regression/` (32 tes) tidak dipanggil CI | L-22, L-53; regresi E-xx berulang |
| **Pr3** Keputusan arsitektur dan pajak tanpa ADR/pemilik | AM-13, R1-05, R1-17 | 0 ADR; "menunggu konsultan" sejak Sep 2026 | L-20, L-26, L-03 |
| **Pr4** PR agen AI raksasa, DoD jalur bahagia, perbaikan per gejala | AM-15, R1-19 | commit 11 Des (`eff5aa3`, `41c569d`, `98413a0`) menambah 21 transisi tanpa CAS | L-23 |
| **De1** Topologi standalone | R1-05, R4-A2 | 0 transaksi; `retryWrites` tidak berlaku; tanpa change stream/PITR | L-19, L-20, L-21, L-33 |
| **De2** Kontrol detektif, palsu, atau fail-open | AM-14, R1-04, R1-07, R1-11, R1-12, R4-A5 | `Idempotency-Key` hanya dikirim (`backend/services/ai/agent/executor.py:73-74`); unik parsial dekoratif (`backend/core/db.py:399-404`); `enforce_outlet_scope` lolos bila `outlet_id` kosong (`backend/core/security.py:205-210`); deteksi nh8 hanya 3/20 | L-07, L-09, L-12, S-09 |
| **De3** Lingkup ditegakkan per handler, bukan di lapisan data | AM-4, R6-02, R6-12, akar R3 (§9) | 287 akses DB langsung di 35 router; `LedgerScope` hanya di jurnal | S-04, S-07, S-08, S-09, S-11, S-23 |
| **De4** Satu konsep banyak definisi; `users` vs `employees` | AM-5, AM-9 | ≥ 5 cara menilai stok; cuti memakai `users.id` | L-15, L-16, L-17, L-40, L-45, L-46 |
| **De5** Pajak/hukum tidak terparameter | AM-7, R1-17 | tarif dan metode ditulis di kode (`backend/services/hr_constants.py:87-106`) | L-03, L-04, L-13, L-14, L-44 |
| **De6** Jejak audit tidak append-only; berkas privat disajikan di origin aplikasi | AM-6, akar R3-03/R3-05 | `core/audit.py` tanpa redaksi; `docs/DEPLOY.md:184` menyebut folder unggah "disajikan publik" | S-01, S-02, S-03, S-05, S-19, S-24 |
| **De7** Input klien/publik dipercaya | AM-3, akar R3-04/R3-10 | form publik meneruskan `payload` utuh | S-06, S-16, S-21, L-15, L-39 |
| **Te1** Baca-cek-tulis tanpa CAS | AM-1, R4-A1 | 44/171 transisi memakai CAS (25,7 %); 24 field status multi-penulis | L-05..L-08, L-27..L-32 |
| **Te2** Posting GL best-effort, COA literal | AM-2, R4-A3, R1-08, R1-09 | 6 situs penelan nyata di 4 berkas (V2) | L-01, L-02, L-04 |
| **Te3** Multi-dokumen tanpa atomisitas; kompensasi manual | R4-A2, R1-10 | payment run, payroll post, GR, receipt | L-19, L-33, L-11 |
| **Te4** Tanpa idempotensi permintaan | R4-A4, R1-04 | server tidak membaca header | L-09, L-10, S-18 |
| **Te5** Keunikan bisnis hanya di aplikasi | AM-8, R1-07, R1-11 | 18/62 koleksi uang punya unik bisnis | L-07, L-08, L-12, L-36 |
| **Te6** Payload dict, validasi di batas lemah | AM-3, R1-16 | 620/628 dokumen dibentuk tangan; 220 route tulis memakai dict | L-39, S-06, S-21 |

**Kesimpulan untuk pemilik.** Perbaikan per gejala tidak akan menutup pola ini. Arkeologi R1 menunjukkan bahwa aturan klaim atomik sudah
ditulis sejak Oktober, tetapi commit Desember tetap menambah 21 transisi tanpa klaim. Pola baru berhenti hanya bila aturan **ditegakkan
mesin**, yaitu dengan gerbang CI dan ratchet G1–G15 (bagian 8, butir P0-13 dan P1-18).

---

## 3. Penilaian terhadap standar

### 3.1 Matriks gap ringkas

| Area | Standar (bagian 10.2) | Kondisi sekarang | Gap → risiko | Target 12 bulan | ID |
|---|---|---|---|---|---|
| Atomisitas | MongoDB transaksi (S1, S2) | standalone, 0 transaksi | data setengah jadi | replica set + transaksi alur uang | L-19, L-20 |
| Konkurensi | atomisitas tulis (S11), optimistic lock (S17) | 25,7 % CAS | bayar/setujui ganda | 100 % transisi uang lewat `claim_transition` | L-05..L-08, L-27 |
| Idempotensi | Stripe (S13), IETF draft (S14) | hanya JE | duplikasi saat retry | `idempotency_keys` di semua POST uang | L-09, L-10 |
| Keunikan | indeks parsial (S10) | 18/62; satu indeks dekoratif | duplikat | `business_key` di registri | L-07, L-12, L-36 |
| Skema | validasi skema (S4, S5) | 0 `$jsonSchema` | tipe/satuan salah | validator `error` di koleksi uang | L-16, L-38, L-39 |
| Buku besar | IAS 2 / PSAK 216 (S25, S26) | posting opsional | GL ≠ buku pembantu | posting = syarat commit; koreksi lewat jurnal pembalik | L-01, L-02, L-04 |
| Rekonsiliasi | SRE monitoring (S24) | hanya ping; 17 job tanpa rekonsiliasi | salah berbulan-bulan | rekonsiliasi harian + alarm berpemilik | L-25 |
| Lingkup | OWASP API1 BOLA, ASVS | opt-in, fail-open | baca/tulis lintas outlet | `load_scoped`/`scoped_query`, fail-closed | S-04, S-07..S-09 |
| Jejak audit | OWASP Logging, CWE-532 | tanpa redaksi, bisa dihapus | hash bocor, jejak hilang | redaksi + append-only | S-02, S-03, S-19 |
| Retensi | UU KUP ps. 28(11), UU 8/1997 (perlu dikonfirmasi ke konsultan) | Data Management bisa menghapus | catatan wajib simpan hilang | `legal_hold` | S-03 |
| Backup/DR | `mongodump --oplog` (S9) | 14 hari di VPS sama | kehilangan total | off-site terenkripsi + PITR + latihan | L-21 |
| Pajak | PP 58/2023 TER (S31, perlu dikonfirmasi ke konsultan) | metode disetahunkan | potongan salah | tabel aturan berlaku-tanggal + RACI | L-03, L-26 |
| Proses/AI | Claude Code memory (S32) | guardrail tidak dimuat | pola berulang | `CLAUDE.md` data + G1–G15 | L-22, L-23 |

### 3.2 Tabel kematangan (0 = tidak ada … 4 = terukur dan teruji)

| Area | Sekarang | Target 12 bln | Syarat | Berubah setelah verifikasi? |
|---|---|---|---|---|
| Skema/validasi | 1 | 3 | validator koleksi uang; G9 | – |
| Keunikan | 2 | 3 | `business_key` + dedup + indeks | – |
| Idempotensi | 1 | 3 | `idempotency_keys` + outbox | – |
| Konkurensi | 1 | 3 | `claim_transition`, G1 = 0, tes balapan | – |
| Transaksi | **0** | 3 | replica set (KP-11) | – |
| Buku besar | 2 | 3 | posting wajib; jurnal pembalik | E-65 dibantah tidak mengubah skor |
| Waktu | 1 | 3 | G4 = 0; `business_date` | R6: WIB di jalur utama benar |
| Uang | 1 | 2 | integer sen di ledger (KP-14) | – |
| Lingkup | 1 | 3 | G8 + fail-closed | R6: gerbang izin 100 % |
| Retensi | 2 | 3 | `legal_hold` | – |
| Jejak audit | 1 | 3 | redaksi + append-only | E-04 dipersempit |
| Backup | 2 | 3 | off-site + PITR | R1-06 dipersempit (`docs/DEPLOY.md` §5 memerintahkan salinan manual) |
| Observabilitas | 1 | 3 | rekonsiliasi + alarm | R1-13 dipersempit (blocker TB di tutup periode) |
| Proses/CI | 1 | 3 | glob tes, regresi, ADR | – |
| Kontrol agen AI | 1 | 3 | `CLAUDE.md` data + gerbang | R1-01 dipersempit |
| **Rata-rata** | **1,2** | **2,9** | | Verifikasi tidak mengubah skor area |

---

## 4. Relasi dan siklus hidup

Diagram di bawah **dipakai ulang tanpa perubahan** dari R2 ([R2 §2, §4.2](rincian-2026-12-12/putaran2/R2-relasi-siklus-hidup.md)).
R2 tidak melakukan riset web, jadi URL standar di R2 belum diverifikasi.

**ER aktual.** Garis putus menandai referensi yang tidak diperiksa saat tulis dan tidak dijaga saat hapus.

```mermaid
erDiagram
  PURCHASE_REQUESTS ||..o{ PURCHASE_ORDERS : "converted_to_po_ids (PR->PO, tanpa CAS)"
  PURCHASE_ORDERS ||..o{ GOODS_RECEIPTS : "po_id"
  GOODS_RECEIPTS ||--o| AP_LEDGERS : "ap_id / gr_id (1 GR : 1 AP)"
  GOODS_RECEIPTS ||..o{ INVENTORY_MOVEMENTS : "inventory_movement_ids"
  GOODS_RECEIPTS ||..o| JOURNAL_ENTRIES : "journal_entry_id"
  AP_LEDGERS ||..o{ PAYMENTS : "alokasi via payment (apply_gr_payment)"
  PAYMENTS ||..o| JOURNAL_ENTRIES : "source_type/source_id (unik)"
  PAYMENT_RUNS ||..o{ PAYMENTS : "run_id (claim approved->paying)"
  VENDORS ||..o{ PURCHASE_ORDERS : "vendor_id (TIDAK dicek)"
  VENDORS ||..o{ PAYMENTS : "payee (TIDAK dicek)"
  BANK_ACCOUNTS ||..o{ PAYMENTS : "bank_account_id (TIDAK dicek)"
  ITEMS ||..o{ PURCHASE_REQUESTS : "item_ids (TIDAK dicek)"
  DAILY_SALES ||..o{ SALES_TRANSACTIONS : "tidak ada FK kuat; dihitung ulang dari semua tx"
  SALES_TRANSACTIONS ||--o{ SALES_LINES : "transaction_id"
  DAILY_SALES ||..o| JOURNAL_ENTRIES : "journal_entry_id"
  AR_INVOICES ||..o{ AR_RECEIPTS : "invoice_id"
  AR_INVOICES ||..o{ CREDIT_NOTES : "invoice_id (status credited/overdue tersimpan)"
  PAYROLL_CYCLES ||..o| JOURNAL_ENTRIES : "journal_entry_id"
  EMPLOYEES ||..o{ SALARY_MASTER : "employee_id (yatim saat employee dihapus)"
  EMPLOYEES ||..o{ EMPLOYEE_ADVANCES : "employee_id"
  FOC_ENTRIES ||..o| JOURNAL_ENTRIES : "status posted SEBELUM jurnal"
  FOC_ENTRIES ||..o{ LB_FUND_LEDGER : "source_id tanpa unique, tanpa link JE"
  OUTLETS ||..o{ USERS : "outlet_ids (outlet dihapus tetap dirujuk)"
```

**ER ideal (inti).**

```mermaid
erDiagram
  PURCHASE_ORDER ||--o{ GOODS_RECEIPT : "po_id (wajib, dicek)"
  PURCHASE_ORDER ||--o{ VENDOR_INVOICE : "po_id"
  VENDOR_INVOICE ||--|| THREE_WAY_MATCH : "PO + GR + invoice"
  VENDOR_INVOICE ||--o{ AP_LEDGER : "1 faktur : 1 hutang"
  AP_LEDGER ||--o{ PAYMENT_ALLOCATION : "alokasi eksplisit"
  PAYMENT ||--o{ PAYMENT_ALLOCATION : "SUM(alokasi) <= nominal"
  PAYMENT ||--|| JOURNAL_ENTRY : "1 sumber : 1 jurnal aktif"
  JOURNAL_ENTRY ||--o| JOURNAL_ENTRY : "reversal_of"
  DAILY_SALES ||--|{ SALES_TRANSACTION : "SUM(tx)=total (invarian)"
  VENDOR ||--o{ PURCHASE_ORDER : "RESTRICT saat hapus"
```

**Persetujuan: aktual vs ideal.** Status `approved` menanggung terlalu banyak arti. Bila efek samping gagal, dokumen macet (L-33/R2-03).

```mermaid
stateDiagram-v2
  [*] --> draft
  draft --> awaiting_approval : submit (PR: tidak ada jalur submit)
  awaiting_approval --> approved
  awaiting_approval --> rejected
  approved --> approved : efek gagal = macet (adjustment, kasbon)
```

```mermaid
stateDiagram-v2
  [*] --> draft
  draft --> awaiting_approval
  awaiting_approval --> approved
  awaiting_approval --> rejected
  approved --> executed
  approved --> execution_failed
  execution_failed --> executed : retry
  rejected --> draft : revisi
```

**Voucher: aktual vs ideal** (L-28, L-55).

```mermaid
stateDiagram-v2
  [*] --> issued
  issued --> redeemed
  issued --> expired : hanya saat redeem dicoba
```

```mermaid
stateDiagram-v2
  [*] --> issued
  issued --> redeemed
  issued --> expired : job terjadwal + pelepasan breakage
  issued --> void
```

Diagram PO, GR, AP/payment, JE, AR, `daily_sales`, dan payroll ada di R2 §4.2 dan tidak diulang di sini.

**Invarian lintas entitas.** Ini gabungan R2 I1–I12 dan konfirmasi putaran 2.

| # | Invarian | Ditegakkan sekarang | Seharusnya | ID gabungan |
|---|---|---|---|---|
| I1 | Maksimal 1 JE aktif per dokumen sumber | **Ya**: indeks unik `je_source_unique_partial`. R6: 909 JE di snapshot dan 150 skenario stateful, 0 pelanggaran | Dipertahankan | — (kontrol baik) |
| I2 | Dokumen batal/void tidak menerima bayar | Sebagian | Layanan agregat + cek status | L-34, L-35 |
| I3 | JE terposting tidak berubah | Hanya konvensi; ada dua jalur soft-void | Satu jalur pembalik | L-51, L-35 |
| I4 | Jumlah alokasi ≤ total | AP ya; refund credit note tidak | Guard + rekonsiliasi | L-05, L-32 |
| I5 | Satu payroll per karyawan per periode | **Tidak** | Unik `(employee_id, period)` | L-08 |
| I6 | Saldo stok = Σ mutasi | Tidak ada penulis konsumsi | Rekonsiliasi periodik | L-56, L-15 |
| I7 | Satu penulis per status | Dilanggar (±24 pasangan) | `transition()` per agregat | L-24, L-27 |
| I8 | `daily_sales` = Σ transaksi | Tidak | Unik + rekonsiliasi | L-10 |
| I9 | Referensi ada saat tulis, RESTRICT saat hapus | Tidak | Registri relasi + helper | L-34 |
| I10 | `approved` ⇒ efek sudah diposting | Tidak | `executed`/`execution_failed` + retry | L-33 |
| I11 | Status klaim transien bisa dipulihkan | Tidak, kecuali `daily_sales` | Penyapu generik | L-33 |
| I12 | Nomor dokumen unik | **Ya** (atomik). Format tanpa token menghasilkan kembar | Validasi format | L-36 |
| I13 (baru) | Dokumen berstatus final ⇒ JE ada (aset, write-off, PPh) | **Tidak** (galat ditelan) | Posting = syarat commit | L-01, L-02, L-04 |
| I14 (baru) | Buku pembantu AR/AP/persediaan/aset = akun kontrol GL | Tidak diperiksa terjadwal | Job `data_invariants` harian | L-25 |

---

## 5. Keamanan (terdeduplikasi)

Kolom **Bukti**: kode bukti asal, lalu status verifikasi. Konfigurasi produksi yang menentukan severity:
- `STORAGE_BACKEND=local` adalah bawaan (`deploy/env.production.example:38`).
- Caddy/nginx dan `TELEGRAM_WEBHOOK_SECRET` dikomentari.
- Peran OWNER tidak dibuat di produksi.
- Lihat juga KP-32.

| ID | Sev | Temuan | Standar | Bukti | Perbaikan | ID asal |
|---|---|---|---|---|---|---|
| **S-01** | **Kritis** (local) / Sedang (s3) | Lampiran privat dapat diunduh tanpa login lewat `/uploads/...`. `storage_path` dibagikan ke semua pengguna login. Lampiran yang sudah dihapus dan ekspor AI (mis. gaji) tetap tersaji | OWASP API1/API8, CWE-284, UU PDP (perlu dikonfirmasi ke konsultan) | DE + TK, DIKONFIRMASI (V2). TK ulang: `backend/server.py:344-345`, `backend/core/object_storage.py:42-43`, `backend/services/upload_service.py:178,299`, `backend/routers/uploads.py:37-50` | Hapus mount statis untuk privat; layani lewat endpoint berizin per entitas; proyeksikan `storage_path` keluar; hapus fisik saat `deleted_at`; tinjau log akses (KP-06) | E-01, A3-01, R3-05 |
| **S-02** | Tinggi | `password_hash` tersimpan di `audit_log` (aksi create user) dan terbaca EXECUTIVE/FINANCE_MANAGER | OWASP Logging, CWE-532 | DE + TK, DIPERSEMPIT (V2: hanya create; OWNER tidak ada di produksi). TK ulang: `backend/routers/admin.py:120-149`, `backend/core/audit.py` tanpa redaksi | Daftar tolak di `core/audit.py`; `$unset` entri lama | E-04, A3-05 |
| **S-03** | Tinggi | Data Management menghapus/mengganti koleksi (termasuk keuangan dan `audit_log`) tanpa jejak audit; override retensi; merge menghidupkan dokumen batal | UU KUP ps. 28(11) (perlu dikonfirmasi ke konsultan), CWE-778 | TK, DIKONFIRMASI (V1). TK ulang: `backend/routers/data_management.py:374-375,509-540`; hanya backup/restore yang mencatat (`:431,471`) | `legal_hold` di registri; DM menolak koleksi wajib simpan; setiap aksi menulis audit (KP-04) | E-05, A1-10, A3-06, R2-13 |
| **S-04** | Tinggi | Filter `outlet_id` pengguna di dataset AI menimpa lingkup toko. 13 dari 19 dataset bocor (pin, otomasi, agen, ekspor) | OWASP API1, CWE-639 | DE + TK, DIKONFIRMASI (V2: INVENTORY_STAFF CFS → 34 baris RST). TK ulang: `backend/services/ai/agent/datasets.py:453-460` (put menimpa), `:482-486`, `:490-495` | Lingkup dipasang terakhir dengan `$and`; tolak filter di path lingkup | R3-01 |
| **S-05** | Tinggi (local) / Rendah (s3) | XSS same-origin: unggahan "gambar" `.html`/`.svg` disajikan sebagai `text/html`; CSP `unsafe-inline` | OWASP File Upload, CWE-434/79 | DE, DIKONFIRMASI (V2) | `Content-Disposition: attachment`, `nosniff`, domain berkas terpisah, tolak SVG/HTML | R3-03 |
| **S-06** | Tinggi | Form reservasi publik menerima DP "paid", `member_id`, `source`, `brand_id`, dan operator NoSQL yang ikut tersimpan | OWASP API3/API6, CWE-915/943 | DE + TK, DIKONFIRMASI (V2). TK ulang: `backend/routers/reservations.py:39-61`, `backend/services/_reservation/crud.py:92,121-125` | Model Pydantic daftar-putih untuk form publik; field DP hanya dari back-office | R3-04 |
| **S-07** | Tinggi (bersyarat peran INVENTORY_* terlingkup) | Tulis persediaan (transfer, kirim, terima, adjustment, approve/reject) tanpa `enforce_outlet_scope` | OWASP API1/API5 | DE + TK, DIKONFIRMASI (V1, bersyarat) | Lingkup asal dan tujuan di setiap tulis | E-16, A2-05 |
| **S-08** | Tinggi | Manajer outlet melihat dan memutus lembur **semua** outlet (peran bawaan). Lembur tidak pernah masuk payroll (perlu dikonfirmasi ke konsultan ketenagakerjaan) | OWASP API1 | TK + DE, DIKONFIRMASI (V2 V5). TK ulang: `backend/services/self_service.py:188-201`; grep `overtime` di `_hr_payroll/` = 0 | `scoped_outlet_ids` di list/decide; integrasi payroll (KP-08) | E-17, A3-08 |
| **S-09** | Tinggi (bersyarat) | Peran back-office yang dibatasi satu outlet tetap membaca/mengubah dokumen outlet lain per id: PO dikirim email, kas, aset, HR, payroll, slip; rute HR tanpa lingkup; lingkup fail-open bila `outlet_id` kosong | OWASP API1, ASVS V8 | DE (18 BOCOR + 9 UBAH data nyata), DIKONFIRMASI (V2; dinaikkan karena `UserDialog.jsx:59,103` menyimpan daftar id). TK ulang: `backend/core/security.py:205-210` | `load_scoped(coll,id,user)` + `scoped_query`; fail-closed; ratchet `authz_assert.py` | R6-02, E-53, A3-13, R1-12 |
| **S-10** | Tinggi (laten) | Reset password/ubah pengguna tanpa cek peran target (pemegang izin bisa mengambil alih SUPER_ADMIN) | OWASP API5, CWE-269 | TK + DE, DIKONFIRMASI (V2 DE E12). TK ulang: `backend/routers/admin.py:190-209` | Tolak target dengan peran ≥ pelaku | E-27, A3-10 |
| S-11 | Sedang | `approval-state` PR/PO/adjustment hanya butuh login (nominal dan alur terbaca). Untuk kasbon nominal selalu 0 | OWASP API1 | DE, DIPERSEMPIT (V2) | Izin baca entitas + lingkup | R6-01, A3-20 (bagian) |
| S-12 | Sedang (Tinggi bila bot aktif) | Pengguna yang dinonaktifkan lewat dialog Edit tetap dilayani bot WA, otomasi, dan digest | ASVS V3 | DE, DIPERSEMPIT (V2: aksi baris "Nonaktifkan" memakai DELETE dan aman) | Satu cek status di semua kanal | R3-02 |
| S-13 | Sedang | Lockout tembus oleh login paralel; rate limit per-IP tembus bila XFF bisa dipalsukan (VPS bersama/LAN); log memakai XFF paling kiri | OWASP API2/API4, CWE-307 | DE | Hitung gagal atomik (`$inc`); daftar proxy tepercaya sempit | R3-07, R3-17 |
| S-14 | Sedang | bcrypt sinkron di event loop: 10 login salah membekukan seluruh API 2,2 detik | OWASP API4 | DE | `run_in_threadpool`; limiter login pelanggan | R3-08 |
| S-15 | Sedang | Access token 24 jam tidak dicabut saat logout/reset; reuse refresh tidak mencabut rantai | ASVS V3, CWE-613 | DE | Token akses pendek + daftar cabut/versi sesi | R3-09 |
| S-16 | Sedang | Formula injection di ekspor XLSX/CSV dari data form publik | OWASP CSV Injection | DE | `strings_to_formulas=False` + prefiks `'` | R3-10 |
| S-17 | Sedang | Endpoint publik (mis. analytics CMS) tanpa kuota/ukuran; koleksi tanpa retensi | OWASP API4 | DE | Kuota, batas body, `retention=` | R3-11 |
| S-18 | Sedang | Webhook Telegram tanpa secret bawaan dan dikecualikan dari rate limit; `update_id` tidak di-dedup; `is_secret` dari pemanggil; kunci Fernet dibuat ulang diam-diam | ASVS V14 | DE + TK | Secret wajib; dedup `update_id`; gagal start bila kunci hilang | R3-12, E-70, A3-22, R4-19 |
| S-19 | Sedang | Jejak audit tidak mencakup ekspor/impor massal, login gagal, aksi bot/otomasi; tidak append-only | OWASP Logging | TK | Audit append-only + cakupan tulis uang dan akses massal | R3-13, AM-6 |
| S-20 | Sedang | Siklus hidup PII: tanpa retensi/hak subjek; PII loyalty lintas grup; member + WA tanpa persetujuan; `mask_pii` AI mati bawaan; `*_archive` tak terdaftar; lamaran kerja tanpa persetujuan (perlu dikonfirmasi ke konsultan, UU PDP) | UU 27/2022 | TK | `consent_ledger`, retensi, masking bawaan (KP-05, KP-23) | R3-14, E-49, A2-17, E-56, A3-16, E-58, A3-18 |
| S-21 | Sedang | `PATCH /api/master/{entity}/{id}` menerima field apa pun (mass assignment), melewati servis domain | OWASP API3, CWE-915 | TK (R6), DE (P1) | Daftar putih per entitas | R6-03, E-47, A2-15, B-14 |
| S-22 | Sedang | Nama baris KDO/BDO dipakai sebagai regex mentah: 500 dan item salah cocok | CWE-1333/943 | DE | `re.escape` / `name_lower` | R6-04, E-48, A2-16, B-06 |
| S-23 | Sedang | Ekspor PR dan rekonsiliasi AI kas kecil/transfer tanpa lingkup toko | OWASP API1 | DE | `scoped_query` | E-42, A2-06, R3-06 |
| S-24 | Sedang | Ekspor/preview DM membawa `password_hash`, `refresh_tokens`, `system_settings`. Backup harian menyalin `.env` ke folder backup di VPS yang sama (`deploy/install.sh:492`) | CWE-312/530 | DE + TK (V2 sampingan) | Redaksi ekspor; `.env` dikeluarkan dari arsip atau dienkripsi | E-57, A3-17, B-16 |
| S-25 | Sedang | Dependensi rentan (`starlette 0.37.2`, `pypdf 5.1.0`, `pillow`, `python-multipart`) dan frontend tanpa lockfile | OWASP A06 | TK (versi), DG (keterjangkauan per CVE) | Naikkan versi; hapus `python-jose`/`ecdsa`; commit lockfile; audit di CI | R6-08 |
| S-26 | Rendah | CORS bawaan `*` + kredensial bila `CORS_ORIGINS` kosong | OWASP API8 | TK | Tolak start tanpa daftar origin | R3-15 |
| S-27 | Rendah | Enumerasi akun dan urutan pemeriksaan login | CWE-204 | DE | Respons seragam | R3-16 |
| S-28 | Rendah | Kode tautan WA tidak terikat nomor dan tanpa batas percobaan | CWE-307 | TK | Ikat nomor + batas | R3-18 |
| S-29 | Rendah | OWNER dapat memindah penyimpanan berkas lewat pengaturan | — | TK | Hanya lewat env | R3-19 |
| S-30 | Rendah | Mode demo installer: satu kata sandi untuk semua akun | CWE-521 | TK | Hanya untuk uji; paksa ganti | R3-20 |
| S-31 | Rendah | Token JWT uji (kedaluwarsa, akun demo) masuk riwayat git: `test_reports/pytest/iter16_results.xml` | CWE-540 | TK (tanda tangan tidak cocok dengan rahasia repo) | Hapus berkas, `.gitignore` | R6-07 |
| S-32 | Rendah | Kode referral (4 karakter) dan voucher memakai `random` | CWE-338 | TK | `secrets`, ≥ 8 karakter | R6-10 |
| S-33 | Rendah | 47 route "login-saja" terlalu longgar (NPWP perusahaan, katalog izin, daftar unggahan); hapus resep impor tanpa cek pemilik; higiene RBAC | OWASP API5 | DE | `require_perm` ringan / filter field | R6-11, E-68, A3-20 |
| S-34 | Rendah | 287 akses DB langsung di 35 router (jalur yang melewati penegakan lingkup) | — | ST | Ratchet semgrep `r6-a-router-direct-db` | R6-12 |

**Kontrol keamanan yang terbukti bekerja:**
- Gerbang izin di 873 route: tanpa token → 401 (837/837), tanpa peran → 403 (733/733).
- Peran outlet bawaan tidak bocor per id (292 route teruji).
- `JWT_SECRET` produksi dibuat acak (lokasi pembuatan `deploy/install.sh:307`, nilainya tidak dibaca).
- Tanpa default rahasia di `os.environ.get`.
- `/uploads` tanpa listing/traversal.
- SEC-10 cuti.
- Tidak ada rahasia sungguhan di riwayat git: dari 7 hit gitleaks, 3 positif palsu dan 4 token uji kedaluwarsa.

---

## 6. Jalur tidak bahagia

### 6.1 FMEA, 12 teratas menurut RPN (R4; S × O × D, skala 1–10)

| # | R4 | Gabungan | Mode kegagalan | S | O | D | RPN | Sev R4 → konsolidasi | Kontrol sekarang |
|---|---|---|---|---|---|---|---|---|---|
| 1 | R4-17 | L-01 | Penyusutan tanpa JE; checklist tutup buku memakai `source_type` salah sehingga tidak pernah "beres" | 8 | 7 | 9 | 504 | Kritis → Kritis | tidak ada |
| 2 | R4-18 | L-09 | POST bernilai uang yang diulang menggandakan transaksi; `Idempotency-Key` diabaikan | 8 | 7 | 9 | 504 | Kritis → **Tinggi** (V1: tanpa auto-retry di `lib/api.js`) | dedup alami di GR (`invoice_no`) dan reservasi |
| 3 | R4-16 | L-02 | Write-off tanpa JE | 9 | 6 | 8 | 432 | Kritis → Kritis | tidak ada |
| 4 | R4-06 | L-28 | Voucher diskon diredeem 10× | 7 | 6 | 9 | 378 | Tinggi → **Sedang** | UI `disabled={busy}` |
| 5 | R4-26 | L-13 | PPN 12 % × harga tanpa DPP 11/12; pembulatan per baris | 9 | 6 | 7 | 378 | Kritis (bersyarat) → **Tinggi** bersyarat PKP + AR B2B | tidak ada |
| 6 | R4-01 | L-27 | Reimburse dibayar 2× | 8 | 5 | 9 | 360 | Tinggi → **Sedang** | `find_one` hanya efektif berurutan |
| 7 | R4-03 | L-05 | Credit note di-approve berkali-kali | 9 | 5 | 8 | 360 | Tinggi → Tinggi | JE idempoten (menutupi gejala) |
| 8 | R4-28 | L-16 | PO "g" untuk item "kg": stok +2.000 kg | 8 | 5 | 8 | 320 | Tinggi → Tinggi | tidak ada |
| 9 | R4-34 | L-49 | Ekspor DM terpotong 10.000; impor "replace" menghapus sisanya | 8 | 4 | 9 | 288 | Tinggi → **Sedang** | label "BUKAN backup" |
| 10 | R4-04 | L-06 | Urgent purchase di-approve 5× → kas kecil terpotong 5× | 8 | 5 | 7 | 280 | Tinggi → Tinggi | JE idempoten |
| 11 | R4-05 | L-29 | Kas kecil minus −945.739 | 7 | 5 | 8 | 280 | Tinggi → **Sedang** | cek saldo non-atomik |
| 12 | R4-08 | L-08 | Payroll ALL ∥ per-outlet sama-sama diposting | 10 | 4 | 7 | 280 | Kritis → **Tinggi** | dup-check non-atomik |

Daftar lengkap #13–#38 ada di [R4 §3](rincian-2026-12-12/putaran2/R4-non-happy-path.md).

**Tiga pelajaran dari R4:**
- Dari 20 mode kegagalan, **hanya 3 yang ditangkap spesifik** oleh pemeriksa yang ada: `schema_diagnose`, three-way match, dan AI Auditor.
  Satu lagi tertangkap tidak langsung. Baseline pemeriksa sudah merah sejak awal, sehingga alarm baru tidak terlihat.
- Selisih AR bersih yang terlihat hanya 650.000, padahal kesalahan kotornya 2.750.000, karena kesalahan saling menutupi.
- Dengan `yield_ops=False`, keenam balapan hilang. Artinya tes mock biasa **tidak bisa** menemukan cacat ini, dan tes balapan perlu harness
  yang menyela setiap operasi DB.

### 6.2 Status temuan putaran 1 yang disentuh putaran 2

Legenda: **TERBUKTI** = dibuktikan ulang (DE/TK); **DIPERSEMPIT** = benar dengan syarat lebih sempit; **TIDAK TERBUKTI** = dibantah;
**BELUM DIUJI** = tidak disentuh.

| E | Status | Oleh | Catatan → ID gabungan |
|---|---|---|---|
| E-01 | TERBUKTI | V2, R3, TK ulang | sub-klaim KTP/kontrak dibantah; diperluas R3-05 → S-01 |
| E-02 | TERBUKTI | V1 (konfigurasi produksi), R4-17, R6, TK ulang | → L-01 |
| E-03 | TERBUKTI (sebagian dibantah) | V2, TK ulang | "maks. 50 baris" = 50 siklus → L-03 |
| E-04 | DIPERSEMPIT | V2, R3 | hanya aksi create; pembaca EXECUTIVE/FINANCE_MANAGER → S-02 |
| E-05 | TERBUKTI | V1, V2, TK ulang | → S-03 |
| E-06 | TERBUKTI, naik Kritis | V1, R4-16, R6 (Hypothesis), TK ulang | → L-02 |
| E-07 | TERBUKTI (bersyarat) | V1, R4-25 | tarif ≤ 1 % di template; PAY `submitted` masih ditinjau → L-04 |
| E-08 | TERBUKTI (diperkuat) | V1, TK ulang | UI mencari kode 2113 yang tidak ada di COA produksi → L-04 |
| E-09 | DIPERSEMPIT → Sedang | V1 | UI mengirim id unik → L-30 |
| E-10 | TERBUKTI | V1, R4-03, TK ulang | → L-05 |
| E-11 | TERBUKTI | V1, R4-04, TK ulang | tombol tanpa `disabled` → L-06 |
| E-12 | DIPERSEMPIT → Sedang | V1 | UI `AsyncButton`, WA/agen ber-CAS → L-27 |
| E-13 | TERBUKTI | V2 (dua peran HR), R4-07, TK ulang | → L-07 |
| E-14 | DIPERSEMPIT → Sedang | V1, R4-06, TK ulang | hanya HR + SUPER_ADMIN; narasi kasir keliru → L-28 |
| E-15 | TERBUKTI | V1, R4-27 | detektif AI Auditor 3 jam → L-12 |
| E-16 | TERBUKTI (bersyarat) | V1 | → S-07 |
| E-17 | TERBUKTI | V2, TK ulang | → S-08 |
| E-18 | DIPERSEMPIT → Sedang | V1, R4-23 | celah hanya di tahun yang belum pernah dibuka → L-31 |
| E-19 | DIPERSEMPIT | V1 | bersyarat PKP; resto = PBJT → L-14 |
| E-20 | TERBUKTI | V1 | → L-11 |
| E-21 | TERBUKTI (klaim pendukung dikoreksi) | V1 | `last_price` ada → L-15 |
| E-22 | TERBUKTI | V1 | → L-15 |
| E-23 | TERBUKTI (bersyarat) | V1, R4-28 | → L-16 |
| E-24 | TERBUKTI | V1, V2 | → L-17 |
| E-25 | TERBUKTI | V2 (2 payroll posted), R4-08, TK ulang | → L-08 |
| E-26 | TERBUKTI, diperluas | V1, R3-04 | → L-18, S-06 |
| E-27 | TERBUKTI (laten) | V2 DE, TK ulang | → S-10 |
| E-28 | TERBUKTI | V2 (principal 20 jt → amount 0 → tier kecil) | → L-45 |
| E-29 | TERBUKTI bersyarat (dulu DG) | R4-02, V1 | hanya pada latensi asimetris → L-32 |
| E-31 | TERBUKTI | R4-01/09/10, R2-01, V1 (dipersempit) | → L-27 |
| E-35, E-37 | TERBUKTI, diperluas | R4 (nh8), R1-13 | checklist salah sumber → L-25, L-01 |
| E-39 | TERBUKTI | R2-20, R4-21 | → L-36 |
| E-41 | TERBUKTI, naik Tinggi bersyarat | V1, R4-26 | → L-13 |
| E-42 | TERBUKTI | R3 | → S-23 |
| E-45 | DIPERSEMPIT | R4-05, V1 | → L-29 |
| E-48 | TERBUKTI | R6-04 | → S-22 |
| E-53 | TERBUKTI, diperluas | R6-02 | → S-09 |
| E-55 | TERBUKTI, diperluas | R4-12 | → L-19 |
| E-57 | TERBUKTI, diperluas | R4-34, V2 (`.env` di backup) | → S-24, L-49 |
| E-58, E-70 | TERBUKTI | R3 | → S-20, S-18 |
| E-60 | TERBUKTI, diperluas | R4-22, R6-05 | → L-37 |
| E-62 | TERBUKTI | V2 (C-06) | → L-41 |
| **E-65** | **TIDAK TERBUKTI** | R6, TK ulang | `backend/routers/finance.py:61-66` memeriksa `ledger_scope` sejak `4126248` |
| E-75 | TERBUKTI (koreksi orkestrator) | K1/V1 | `consume_voucher` kode mati; jalur nyata E-14 → L-54 |

**BELUM DIUJI di putaran 2** (status putaran 1 tetap): E-30, E-32, E-33, E-34, E-36, E-38, E-40, E-43, E-44, E-46, E-47, E-49, E-50, E-51,
E-52, E-54, E-56, E-59, E-61, E-63, E-64, E-66, E-67, E-68, E-69, E-71, E-72, E-73, E-74.

### 6.3 Konflik antar-sumber dan cara penyelesaiannya

| Konflik | Putusan | Bukti |
|---|---|---|
| E-13 (Tinggi) vs R4-07 (V1 mengusulkan turun) | **L-07 Tinggi**, dengan catatan O rendah (butuh dua pengguna bersamaan) | V2 V3b: hr.officer + hr.manager → 2 dokumen, 2 JE, payroll `service_share` 2,0×; indeks dekoratif `backend/core/db.py:399-404` |
| E-41 (Sedang) vs R4-26 (Kritis bersyarat) | **L-13 Tinggi**, bersyarat PKP + AR B2B | V1 P4: PPN 120.000 atas 1 jt; resto default PBJT (`outlet_service.py:118-121`) |
| E-06 Tinggi (P1) vs V1 | **L-02 Kritis** | V1 P1 pada konfigurasi produksi: GL 1201 1 jt vs subledger 0, tanpa peringatan |
| R4-08 / R4-18 Kritis vs V1 | **Tinggi** | V1: R4-08 butuh dua operator; tidak ada auto-retry klien (`frontend/src/lib/api.js:13,80-91`) |
| R6-02 Sedang (R6) vs V2 Tinggi | **S-09 Tinggi (bersyarat)**: vonis verifikator dihormati | `UserDialog.jsx:59,103` menyimpan daftar outlet untuk akun back-office, jadi pembatasan adalah fitur yang dipakai UI |
| R3-02 Tinggi (R3) vs V2 Sedang | **S-12 Sedang** (Tinggi bila bot aktif, KP-32) | Aksi baris "Nonaktifkan" memakai DELETE dan aman; hanya dialog Edit yang rentan |
| Lokasi B-02/E-14 (orkestrator: `consume_voucher`) | **Koreksi orkestrator**: jalur nyata `backend/services/_hr/voucher.py:107-139`; `consume_voucher` = kode mati (L-54) | TK ulang: cek status di `:110`, update tanpa status di `:126`; route `backend/routers/hr.py:254-256` hanya `hr.voucher.redeem` (HR), sehingga narasi "kasir" keliru |
| E-65 (P1: GET jurnal tanpa lingkup) vs R6 | **DIBANTAH** | `backend/routers/finance.py:61-66` memeriksa `ledger_scope` sejak commit `4126248` (5 Nov 2026); token `fin_cfs` tidak bocor |
| R1-01 "CLAUDE.md hanya UI, kepatuhan 34 %" vs V2 | **Dipersempit**: `CLAUDE.md:100-110` punya bagian Data; kepatuhan ≈ 50 % | V2: ≥ 10 dari 38 sampel positif palsu |
| R1-08 "11 penelan / 8 berkas" vs V2 | **6 situs / 4 berkas** | `fixed_asset_service.py:265,361,426`, `_ar/write_off.py:87`, `payment_service.py:443`, `_finance/payment_runs.py:466` |
| R4-33 premis backup vs V1 | **Dipersempit** | Produksi memakai `mongodump` cron `30 2 * * *` (`deploy/install.sh:496`); zona waktu VPS tidak diatur (KP-32) |
| R4-15 receipt ∥ write-off vs V1 | **Sedang**; tidak ganda di produksi | Tanpa mapping bad-debt salah satu menjawab 409; ganda hanya setelah P0-12. Karena itu P0-5 wajib memakai klaim yang sama dengan receipt |
| E-04 "OWNER membaca hash" vs V2 | **Dipersempit** | OWNER hanya dibuat seed demo; pembaca produksi EXECUTIVE/FINANCE_MANAGER |
| E-21 "`last_price` tidak ada" vs V1 | **Klaim pendukung dikoreksi**, temuan tetap | `services/ai_service.py:100-133` mengembalikan harga terakhir |
| E-18 Tinggi vs V1 | **Sedang**, P0-11 → P1-12 | Layar Periode membuat 12 bulan; celah hanya di tahun yang tak pernah dibuka |

---

## 7. Fitur rencana (POS dan turunannya)

**Desain ideal (R5).** Lima keputusan kunci menjadi syarat masuk spek:

1. **Terima-lalu-tandai.** Penjualan yang sudah terjadi tidak pernah ditolak karena alasan bisnis. Order terlambat masuk karantina/`held`
   dan dibukukan sebagai penyesuaian di periode terbuka.
2. **Pisahkan tanggal.** `business_date` dan `tax_masa` dipisah dari `accounting_period`.
3. **`pos_ledger` append-only.** `daily_sales` menjadi proyeksi turunan, bukan dokumen yang ditulis tiga penulis.
4. **Schema-first.** Validator `$jsonSchema` (strict) + `$expr` + indeks unik di registri, dan boot gagal bila pemasangan gagal.
   Konvensi data:
   - uang integer rupiah, qty `qty_milli`, tarif `rate_bp`;
   - instan BSON Date (TTL hanya bekerja pada Date);
   - idempotensi dua lapis.
5. **Regulasi sebagai data.** PBJT (yurisdiksi, kebijakan berlaku-tanggal bersumber, NPWPD), uang service sebagai kewajiban, dan
   persetujuan PDP.

**Regulasi yang mengubah model data.** Semuanya **perlu dikonfirmasi ke konsultan**. R5 tidak bisa membuka situs pemerintah dari lingkungan
audit, jadi teks primer belum dibaca.

| Regulasi | Perubahan model | H |
|---|---|---|
| PBJT makanan/minuman (UU HKPD; perda per daerah; contoh Pergub DKI 35/2024) | `tax_jurisdictions`, `policy_versions` berlaku-tanggal dengan `source_ref`, NPWPD per outlet, umpan Pemda/tapping box | H-14 |
| PPN DPP nilai lain 11/12 (PMK 131/2024) dan status PKP | `tax_category` per produk; restoran tidak dikenai PPN | H-14, L-13 |
| Uang service (PP 35/2021, PP 51/2023, PP 49/2025) | `service_charge_payable` + pool per periode lewat payroll | H-15 |
| UU 27/2022 PDP | `consent_ledger`, `data_access_log`, minimisasi per audiens, hapus PII tanpa merusak arsip pajak | H-16, H-32 |
| UU KUP ps. 28(11) (retensi 10 tahun) | arsip order/persetujuan 10 tahun; `audit_log` 180 hari bukan satu-satunya bukti | H-26 |
| PBI QRIS/MDR, uang elektronik (PBI 23/6/2021, PBI 20/6/2018) | event QRIS append-only, `unmatched_payments`, settlement + MDR aktual; saldo pelanggan di luar MVP | H-10, KP-29 |
| PSAK 115 (loyalitas), PSAK 202 (persediaan) | `alloc_value_idr` poin; `cogs_idr` snapshot per baris | H-28, H-27 |

**Register H** (H-01..H-32 = R5-01..R5-32 satu-satu; H-33..H-36 dari C yang tidak dicakup R5). Verifikasi V2: fakta tentang rencana C
dikonfirmasi; rekomendasi desain berstatus TIDAK BISA (tidak dapat difalsifikasi di kode); butir regulasi berstatus TIDAK BISA (konsultan).

| ID | Sev | Inti yang wajib masuk spek | Verif | ID asal |
|---|---|---|---|---|
| H-01 | Kritis | Penjualan nyata tidak ditolak: terima-lalu-tandai, karantina | DG, TIDAK BISA | R5-01, C-01, C-18, K-11 |
| H-02 | Kritis | `business_date`/`tax_masa` ≠ `accounting_period`; penyesuaian di periode terbuka | DG, TIDAK BISA | R5-02, C-01, C-08, C-11 |
| H-03 | Tinggi | Ledger append-only seimbang; `daily_sales` turunan; rekonsiliasi harian | DG, TIDAK BISA | R5-03, C-02, C-04, C-12 |
| H-04 | Tinggi | Uang integer, qty milli, tarif bp; contoh kontrak = tes | ST, DIKONFIRMASI | R5-04, C-03, C-23 |
| H-05 | Tinggi | Instan = BSON Date (skema C memakai string ISO + TTL yang tidak akan pernah menghapus) | ST, DIKONFIRMASI | R5-05, C-30, C-22 |
| H-06 | Tinggi | Idempotensi dua lapis; respons dari dokumen; kode galat dibedakan | DG, TIDAK BISA | R5-06, C-18 |
| H-07 | Tinggi | Penulis tunggal per status + CAS | DG, TIDAK BISA | R5-07, C-12 |
| H-08 | Tinggi | Schema-first; tes `jsonschema` karena mongomock tidak menegakkan validator | DG, DIKONFIRMASI (fakta) | R5-08, C-22 |
| H-09 | Tinggi | Outbox tepat-sekali dengan kunci unik tujuan | DG, TIDAK BISA | R5-09, C-12, C-13 |
| H-10 | Tinggi | QRIS: event mentah, mesin status, `unmatched_payments`, settlement + MDR | DG, TIDAK BISA | R5-10, C-06 |
| H-11 | Tinggi | Laci kas sebagai ledger, hitung buta, chain hash | DG, TIDAK BISA | R5-11, C-20, C-21 |
| H-12 | Tinggi | Void/refund/chargeback sebagai dokumen koreksi | DG, TIDAK BISA | R5-12, C-11 |
| H-13 | Tinggi | Voucher sekali-pakai hanya online; poin offline terbatas | DG, TIDAK BISA | R5-13, C-05, C-26 |
| H-14 | Tinggi | Yurisdiksi PBJT berlaku-tanggal (perlu dikonfirmasi ke konsultan) | ST-sekunder, TIDAK BISA | R5-14, C-10, K-15 |
| H-15 | Tinggi | Uang service = kewajiban (perlu dikonfirmasi ke konsultan) | TIDAK BISA | R5-15, C-10 |
| H-16 | Tinggi | PDP: persetujuan, minimisasi, HMAC-hash, log akses (perlu dikonfirmasi ke konsultan) | TIDAK BISA | R5-16, C-17, K-19 |
| H-17 | Tinggi | Prinsipal perangkat; BOLA ditegakkan di repositori lingkup | DG, TIDAK BISA | R5-17, C-16 |
| H-18 | Sedang | Pairing CSPRNG, refresh berputar, kunci publik perangkat | DG | R5-18, C-15 |
| H-19 | Tinggi | PIN tidak pernah disimpan; bukti otorisasi bertanda tangan | DG, TIDAK BISA | R5-19, C-14 |
| H-20 | Sedang | Batas penyalahgunaan (batch/ukuran/laju) | DG | R5-20, C-18, C-27 |
| H-21 | Tinggi | Cutover per outlet + `external_order_refs` (hindari hitung ganda) | DG, TIDAK BISA | R5-21, C-04, C-28, K-12 |
| H-22 | Sedang | Hierarki lingkup + siklus hidup outlet + kalender outlet | DG | R5-22, C-08 |
| H-23 | Sedang | Change log master `seq` tunggal; snapshot harga di baris | DG | R5-23, C-09 |
| H-24 | Sedang | Nomor struk per terminal; void bernomor; reprint `COPY` (perlu dikonfirmasi ke konsultan) | DG | R5-24, C-19, K-20 |
| H-25 | Sedang | Satu kamus enum; tipe bayar tak dikenal ditolak | TK (via L-41) | R5-25, C-06, C-07 |
| H-26 | Tinggi | Retensi 10 tahun arsip; idempotensi 45 hari | ST, DIKONFIRMASI | R5-26, C-22 |
| H-27 | Sedang | HPP per resep via outbox + `cogs_idr` | DG | R5-27, C-13, K-17 |
| H-28 | Sedang | Poin = liabilitas PSAK 115 (akuntan) | ST | R5-28, C-26, K-18 |
| H-29 | Tinggi | Gerbang Definition of Ready untuk spek | DG, TIDAK BISA | R5-29 |
| H-30 | Sedang | Contoh kontrak/OpenAPI dieksekusi sebagai tes | ST | R5-30, C-03, C-27 |
| H-31 | Rendah | SSE hanya hint; polling 60 detik | ST | R5-31, C-24 |
| H-32 | Sedang | `data_access_log` PII per audiens | DG | R5-32, C-17 |
| H-33 | Sedang | Reservasi → DP → order → refund sebagai satu alur kewajiban | TK (via L-18) | C-25 |
| H-34 | Sedang | Konteks AI untuk data POS (dataset + izin) | DG | C-29 |
| H-35 | Rendah | Rencana AI tanpa utang data baru | DG | C-31 |
| H-36 | Rendah | Fitur tiruan di frontend | TK (P1) | C-32 |

**Wajib masuk spek (Definition of Ready, R5 §7.2).** Spek POS tidak boleh dimulai sebelum memuat:
- skema validator + indeks unik;
- tabel penulis per status;
- keputusan KP-17..KP-30;
- jalur non-happy U1–U20;
- uji wajib (balapan, retry, offline, lintas lingkup, round-trip).

Dependensi ke sistem kini: **P0-7** (`claim_transition`), **P1-12** (kunci periode), **L-41** (enum metode bayar), dan helper waktu minimum
(KP-27). Batas desain ini ada dua. Pertama, `$jsonSchema`/`$expr` belum diuji pada MongoDB 7 nyata. Kedua, angka batas (50 order/batch,
7/30 hari, 45 hari) adalah usulan, bukan hasil ukur.

---

## 8. Peta jalan terpadu

### 8.1 Perubahan prioritas terhadap P0-1..P0-11 putaran 1

| P lama | Keputusan | Alasan (bukti) |
|---|---|---|
| P0-1 `/uploads` | **Tetap**, diperluas S-05 (XSS) dan lampiran terhapus | R3: mount yang sama melayani skrip dan berkas terhapus |
| P0-2 redaksi audit | **Tetap** (dipersempit) | V2: hanya aksi create; murah |
| P0-3 Data Management | **Tetap**, + R4-34 (ekspor 10.000) | V1; KP-04 |
| P0-4 aset | **Naik ke gelombang 1**; prasyarat baru P0-12 | V1: konfigurasi produksi gagal 100 % |
| P0-5 write-off | **Naik ke gelombang 1** (E-06 Kritis) | V1 P1: GL 1201 1 jt vs subledger 0 |
| P0-6 payment/PPh | **Dipecah**: E-07/E-08 tetap P0; E-09 → P1-7 | V1: E-08 terbukti di konfigurasi produksi; UI mengirim id unik |
| P0-7 klaim | **Dipersempit dan ditambah**: CN, urgent, SC tetap; **payroll (E-25) naik dari P1-4**; E-12/E-14 → P1-7 | V2: 2 payroll posted; V1: UI E-12 terkunci, E-14 hanya HR |
| P0-8 invoice vendor | **Tetap** (dedup dulu) | V1; ada detektif AI Auditor, tetapi AP ganda tetap bisa dibayar |
| P0-9 bekukan SPT | **Tetap** | V2 |
| P0-10 lingkup tulis | **Diperluas**: + S-04 (dataset AI), S-09 bila back-office dibatasi outlet | V2 DE |
| P0-11 kunci periode | **Turun ke P1-12** | V1: layar Periode membuat 12 bulan; celah hanya di tahun yang belum dibuka |
| (baru) P0-12 | COA/`gl_mapping` produksi lengkap + pemeriksaan kelengkapan | prasyarat P0-4/5/6 |
| (baru) P0-13 | Gerbang verifikasi minimal di CI | tanpa ini P0 tidak bisa dinyatakan selesai (L-22) |
| (baru) P0-14 | Form reservasi publik daftar-putih | S-06 tanpa login |
| (baru) P0-15 | Idempotensi minimal 4 alur uang | L-09 RPN 504 |
| (baru) P0-16 | Backup off-site + `.env` keluar dari arsip | L-21, S-24; murah |

### 8.2 P0 (0–4 minggu), berurutan dalam gelombang

| ID | Isi | Temuan | Bergantung pada | Perbaikan data | Cara verifikasi |
|---|---|---|---|---|---|
| **Gelombang 0 (hari 1–3)** | | | | | |
| P0-13 | Tambah `tests/audit_regression` + tes regresi P0 (`xfail(strict=True)` ber-ID) ke CI; harness balapan `yield_ops=True` | L-22 | — | — | CI merah bila xfail lolos tanpa dilepas |
| P0-12 | Tambah akun & kunci `gl_mapping`: `bad_debt_expense`, akun aset/akumulasi/beban penyusutan, `withholding_pph23/42`; health check "mapping wajib lengkap" | L-01, L-02, L-04 | akuntan menetapkan akun (selaras KP-07) | — | `gl_mapping_admin` summary `missing_required = 0` di produksi |
| P0-1 | Blok `/uploads` privat (Caddy + aplikasi); `Content-Disposition: attachment` + `nosniff` | S-01, S-05 | KP-06 | Inventaris berkas privat; tinjau log akses Caddy | Probe anonim → 401/404; unggah `.svg` tersaji sebagai unduhan |
| P0-9 | Bekukan ekspor SPT | L-03 | KP-02 | — | Endpoint ekspor 409 dengan pesan |
| P0-2 | Redaksi di `core/audit.py` | S-02 | — | `$unset` hash di `audit_log` | Kueri `E-04` = 0 |
| P0-16 | Salinan backup off-site terenkripsi; `.env` tidak ikut arsip (atau dienkripsi terpisah) | L-21, S-24 | KP-12 | — | Uji pulih dari salinan luar server |
| **Gelombang 1 (minggu 1–2)** | | | | | |
| P0-4 | Aset: akun dari mapping (tolak bila kosong); JE wajib (gagal → 4xx tanpa entri); unik `(asset_id, period)`; checklist tutup buku memakai `fixed_asset_dep` | L-01 | P0-12 | Jurnal susulan penyusutan/disposal per periode (KP-07) | Injeksi galat JE → status tidak berubah; kueri `E-02`/`R4-17` = 0 |
| P0-5 | Write-off: JE wajib; cek kunci periode; hanya sent/overdue/partial; klaim `$inc outstanding` yang sama dengan receipt | L-02, L-32 (R4-15) | P0-12, P0-7 | Jurnal susulan write-off | Hypothesis `test_ar_writeoff_je` lulus; kueri `E-06`, `E-35` selisih 0 |
| P0-6 | PPh potong: satuan persen 0–100; `wh_coa_id` wajib bila `wh_amount > 0`; gagal catat withholding → galat | L-04 | P0-12 | Jurnal koreksi Cr utang PPh / Dr bank | Kueri `E-07`, `E-08` = 0; tes nominal 0,5 % |
| P0-7 | `claim_transition(coll,id,from,to)` + efek samping hanya setelah klaim menang: CN, urgent, SC (perbaiki indeks parsial ke status nyata), payroll (unik `(employee_id, period)`) | L-05..L-08 | P0-13; **dedup sebelum indeks unik** | Koreksi outstanding CN ganda, balik baris kas kecil ganda, void SC/payroll kedua | Tes N=5 paralel → 1 efek, sisanya 409; kueri `E-10`, `E-11`, `E-13`, `E-25`, `KTR-GANDA-5S` = 0 |
| P0-10 | Lingkup tulis: persediaan, lembur, ekspor PR, dataset AI (lingkup dipasang terakhir), dan `load_scoped` untuk route S-09 | S-04, S-07, S-08, S-09, S-23 | — | — | `authz_assert.py`: 27 kasus gagal → 0; probe R3-01 → 0 baris lintas toko |
| **Gelombang 2 (minggu 2–4)** | | | | | |
| P0-14 | Model daftar-putih form publik reservasi; tolak operator Mongo | S-06 | — | Tandai DP "paid" tanpa bukti | Kueri `R3-04` = 0; probe operator → 422 |
| P0-8 | Normalisasi nomor invoice vendor + unik `(vendor_id, invoice_no_norm)` | L-12 | **dedup data dulu**, P0-7 | Gabung/void AP & GR ganda | Kueri `E-15` = 0; tes varian huruf/spasi/zero-width → 409 |
| P0-15 | Tombol aksi uang terkunci + kunci alami unik untuk voucher kas `post_now`, receipt parsial, kas kecil, urgent | L-09 | P0-7, dedup | — | Tes "POST identik 2×" → 1 efek |
| P0-3 | `legal_hold` di registri; DM menolak koleksi wajib simpan; semua aksi DM teraudit; ekspor bertotal + checksum | S-03, L-49 | KP-04 | — | Tes DM hapus koleksi `legal_hold` → 403; round-trip ekspor-impor 0 perubahan |

### 8.3 P1 (1–3 bulan)

| ID | Isi | Temuan | Bergantung pada | Verifikasi |
|---|---|---|---|---|
| P1-1 | Pajak keluaran: nomor e-Faktur per dokumen, DPP dari pengaturan, NPWP wajib; e-Bupot semua jenis | L-13, L-14 | KP-01 (konsultan) | Kueri `E-19`, `E-41`; tes DPP 11/12 |
| P1-2 | PPh 21 TER + tahunan; BPJS di bruto; lembur ke payroll; cicilan kasbon; `post_payroll` idempoten | L-03, L-19, L-45, S-08 | KP-02, KP-08, P1-13 | Kueri `E-03`, `E-54`, `E-55`, `R2-16`; injeksi galat di tengah posting |
| P1-3 | Satu fungsi valuasi (KP-03); satuan kanonis + konversi; `movement_type` tunggal; opname | L-15, L-16, L-40 | KP-03 | Kueri `E-21`, `E-23`, `R4-28` |
| P1-4 | Identitas orang: `employee_id` dari server, unik `employees.user_id`, email ternormalisasi | L-17, L-46, L-45 | KP-16 | Kueri `E-24`, `E-52` |
| P1-5 | DP reservasi sebagai kewajiban; AP pembuka bisa dilunasi; impor: kunci alami + kunci batch; rollback ditolak bila ada turunan | L-18, L-11, L-10 | KP-09 | Kueri `E-26`, `E-20`, `R2-02`, `R2-05`, `R4-37` |
| P1-6 | Unik bisnis di DB untuk semua kunci terdaftar; gagal indeks = health merah | L-36, L-07 (R1-07) | dedup | `KTR-INDEX` lengkap |
| P1-7 | `claim_transition` ke semua transisi sisa (G1 = 0) | L-27..L-30, L-32, L-43 | P0-7 | ratchet G1; kueri `E-31`, `E-09`, `R4-11` |
| P1-8 | Auth: cek peran target, lockout atomik, bcrypt di threadpool, token pendek/cabut, secret Telegram, status pengguna di semua kanal | S-10, S-12..S-15, S-18 | — | Probe R3 E5/E6/E12/E14 terbalik |
| P1-9 | Rekonsiliasi terjadwal `data_invariants` (TB, AR/AP/persediaan/aset vs GL) + alarm berpemilik; checklist tutup buku | L-25, L-44 | KP-15, P0-4/5 | Kueri `E-35`, `E-37`, `KTR-JE-SEIMBANG` di job harian |
| P1-10 | Validasi di batas: model Pydantic di route uang; tanggal ISO + WIB; qty > 0; nomor tahun WIB | L-37, L-38, L-39, S-21, S-22 | P2-1 (minimum) | ratchet G9; `time_travel.py` kasus 2 → `INV-2027-00001` |
| P1-11 | PII & retensi: masking bawaan, `*_archive` terdaftar, persetujuan, formula injection, audit akses massal | S-11, S-16, S-17, S-19, S-20 | KP-05, KP-23 | Tes ekspor tanpa formula; kueri `E-58` |
| P1-12 | Kunci periode tanpa celah; tutup berurutan | L-31 | — | Kueri `E-18` = 0 |
| P1-13 | **Replica set** (1 node dulu), lalu transaksi untuk payment run, payroll post, GR, receipt; outbox; penyapu status klaim | L-19, L-20, L-33 | **KP-11**; urutan: replica set → transaksi/outbox → PITR | Injeksi galat (nh3) → tidak setengah jadi; kueri `R2-08`, `R4-13` |
| P1-14 | PITR (`mongodump --oplog`), restore ke DB baru lalu swap, latihan triwulanan | L-21 | P1-13, KP-12 | Latihan pulih + rekonsiliasi pasca-restore |
| P1-15 | Middleware `Idempotency-Key` (simpan respons, kunci dipangkas ≥ 24 jam) | L-09, S-18 | P0-15 | Tes retry pada semua POST uang |
| P1-16 | Lingkup fail-closed di lapisan data untuk semua baca per id/daftar/ekspor | S-09, S-23, S-33, S-34 | P0-10 | `authz_matrix.py` ulang + 67 route yang belum teruji |
| P1-17 | Integritas referensial (RESTRICT) dan siklus hidup lengkap (batal PO partial, pembalikan, transfer in-transit, three-way match) | L-34, L-35 | P0-7 | Kueri `R2-04`, `R2-06`, `R2-07`, `R4-31` |
| P1-18 | Proses: aturan data di `CLAUDE.md` (impor guardrail), ratchet G1–G15, ADR, batas ukuran PR | L-22..L-24, L-26 | KP-13 | Baseline G1–G15 hanya turun |
| P1-19 | Dependensi: naikkan `fastapi/starlette`, `pypdf`, `pillow`, `python-multipart`, `pymongo`; lockfile; audit di CI | S-25 | — | `pip-audit`/`npm audit` di CI |

### 8.4 P2 (3–12 bulan)

| ID | Isi | Temuan | Bergantung pada |
|---|---|---|---|
| P2-1 | Helper stempel waktu + migrasi format lama | L-37, L-40 (E-74) | KP-27 |
| P2-2 | Enum pusat (status, `movement_type`, metode bayar); satu skema `payment_requests` | L-40, L-41 | P2-1 |
| P2-3 | Model master + referensi; klasifikasi COA; `vendor_items` dari PO final | L-42, L-47, S-21 | — |
| P2-4 | Seed demo seimbang; kode mati dihapus | L-52..L-54 | P0-* |
| P2-5 | SoD dokumen keuangan; JE manual tervalidasi; rekon bank idempoten | L-42, L-43 | — |
| P2-6 | Batch/kedaluwarsa/halal (bila diputuskan) | L-48 | KP-10 |
| P2-7 | Higiene: L-51, L-55..L-59, S-26..S-32 | — | — |
| P2-8 | Uang integer di ledger dan buku pembantu | L-38 | KP-14 |
| P2-9 | POS tahap 0–8 (R5 §8) | H-01..H-36 | DoR, P0-7, P1-12, L-41, KP-17..KP-30 |

**Aturan urutan (R1):**
1. dedup sebelum indeks unik;
2. gerbang tulis sebelum validator `error`;
3. replica set sebelum transaksi, outbox, atau PITR;
4. enum tunggal sebelum indeks parsial;
5. keputusan pajak/retensi sebelum merombak data historis;
6. COA/mapping produksi sebelum memperbaiki JE aset, write-off, dan PPh.

**Cara verifikasi umum:**
- **Konkurensi:** harness dengan `yield_ops=True`, lalu ulangi di MongoDB nyata.
- **Lintas lingkup:** matriks otomatis R6.
- **Injeksi kegagalan:** galat atau `CancelledError` di tengah alur.
- **Rekonsiliasi:** buku pembantu ↔ GL lewat kueri `audit_impact.py` sebelum dan sesudah perbaikan.

---

## 9. Keputusan pemilik (gabungan)

**Dari putaran 1 (K-01..K-10):**

| ID | Pertanyaan | Rekomendasi | Konsultan | Asal |
|---|---|---|---|---|
| KP-01 | Apakah entitas PKP? Penjualan mana yang wajib e-Faktur, DPP 11/12? | Konfirmasi; restoran = PBJT; PPN hanya produk non-resto; sampai ada konfirmasi ekspor e-Faktur dinonaktifkan | **Ya, perlu dikonfirmasi ke konsultan** | K-01, KP-R5-H |
| KP-02 | PPh 21 dihitung di ERP atau di luar? Siapa penanggung jawab pajak, dan kapan tenggatnya? | Di luar segera (ERP hanya mencatat); TER di P1-2 bila ingin otomatis; tunjuk penanggung jawab bernama + tenggat | **Ya, perlu dikonfirmasi ke konsultan** | K-02, KP-R1-04, R1-17 |
| KP-03 | Metode biaya persediaan | Rata-rata tertimbang bergerak | Akuntan | K-03, K-17 |
| KP-04 | Data Management di produksi | Nonaktifkan hapus/replace untuk koleksi uang/legal/audit; `legal_hold` | **Ya** (retensi 10 tahun, perlu dikonfirmasi ke konsultan) | K-04, KP-R1-03 |
| KP-05 | Siapa membaca `audit_log` mentah dan PII lintas toko? | Mentah: SUPER_ADMIN/auditor; lainnya ringkasan teredaksi per lingkup | Tidak | K-05 |
| KP-06 | Tindak lanjut kebocoran `/uploads` | Tinjau log akses; notifikasi bila ada akses anonim ke berkas pribadi | **Ya** (UU PDP, perlu dikonfirmasi ke konsultan) | K-06 |
| KP-07 | Cara koreksi data historis | Jurnal koreksi di periode berjalan; periode yang sudah dilaporkan tidak diubah | Akuntan | K-07 |
| KP-08 | Lembur lewat payroll? Siapa menyetujui? | Payroll + manajer toko berlingkup | Ketenagakerjaan | K-08 |
| KP-09 | DP reservasi | Kewajiban, dikompensasi saat order/refund | Akuntan | K-09 |
| KP-10 | Batch/kedaluwarsa/halal | Tunda kecuali ada kewajiban sertifikasi | Ya (halal) | K-10 |

**Platform dan proses (dari R1):**

| ID | Pertanyaan | Rekomendasi | Konsultan | Asal |
|---|---|---|---|---|
| KP-11 | Migrasi MongoDB ke replica set | 1 node sekarang (jeda 5–15 menit di luar jam operasional); 3 node dalam 6–12 bulan | Tidak | KP-R1-01 |
| KP-12 | Backup luar server dan retensi | Penyimpanan objek di region lain, terenkripsi; jenjang 30 hari/12 bulan/10 tahun; tentukan RPO/RTO; `.env` tidak ikut arsip | Retensi: ya | KP-R1-02 |
| KP-13 | Aturan kerja agen AI | PR jalur uang dibatasi ukuran; wajib lolos G1–G15; ADR | Tidak | KP-R1-05 |
| KP-14 | Representasi uang | Integer sen (int64) | Tidak | KP-R1-06 |
| KP-15 | Pemilik alarm rekonsiliasi | Peran penerima (mis. Finance Lead) + SLA | Tidak | KP-R1-07 |
| KP-16 | Kamus konsep dan identitas orang | Masukkan D11–D18 ke rencana | Tidak | KP-R1-08 |

**POS (dari C dan R5):**

| ID | Pertanyaan | Rekomendasi | Konsultan | Asal |
|---|---|---|---|---|
| KP-17 | Order terlambat dan batas offline | Terima-lalu-tandai; > 7 hari `held`; > 30 hari persetujuan finance; tidak pernah ditolak | Pajak daerah: ya | K-11, KP-R5-E |
| KP-18 | Koleksi POS dan pemilik `daily_sales` | Dua koleksi tulis, satu identitas, satu proyeksi; cutover per outlet | Tidak | K-12, K-13 |
| KP-19 | Harga menu | `menu_prices` berlaku-tanggal | Tidak | K-14 |
| KP-20 | Pajak daerah PBJT | `tax_jurisdictions` + `policy_versions`; daftar outlet ↔ kab/kota ↔ NPWPD; kewajiban tapping box per daerah | **Ya, perlu dikonfirmasi ke konsultan** | K-15, KP-R5-A |
| KP-21 | Pembulatan tunai | Tunda sampai dipastikan tidak mengubah dasar pajak | **Ya** | K-16 |
| KP-22 | Basis poin loyalty | Neto setelah diskon; `alloc_value_idr` (PSAK 115) | Akuntan | K-18 |
| KP-23 | Persetujuan pelanggan dan penghapusan data | `consent_ledger`; hapus PII tanpa merusak arsip pajak 10 tahun | **Ya** (UU PDP, perlu dikonfirmasi ke konsultan) | K-19, KP-R5-F |
| KP-24 | Penomoran struk | Per terminal tanpa celah tak terjelaskan; reprint `COPY` | **Ya** | K-20 |
| KP-25 | Perangkat dicabut | `held`, lalu karantina (tidak dibuang) | Tidak | K-21 |
| KP-26 | Selisih kas | Akun `cash_over_short`; ambang + persetujuan manajer | Akuntan | K-22 |
| KP-27 | Helper waktu sebelum POS; tipe waktu | Helper minimum; BSON Date untuk koleksi baru | Tidak | K-23, KP-R5-G |
| KP-28 | Model QRIS | Statis/EDC + nomor referensi wajib + impor settlement; ERP tidak menyimpan dana | Tahap 6: kontrak PJP | KP-R5-B |
| KP-29 | Saldo/gift card | Di luar MVP | **Ya** (BI) | KP-R5-C |
| KP-30 | Uang service | Kewajiban, pool per periode | **Ya** (ketenagakerjaan/akuntan) | KP-R5-D |

**Baru dari konsolidasi:**

| ID | Pertanyaan | Rekomendasi | Konsultan | Asal |
|---|---|---|---|---|
| KP-31 | Penyimpanan berkas | `docs/DEPLOY.md:184` menyebut folder unggah "disajikan publik" dan diperlakukan sebagai keputusan desain. Ubah keputusan: berkas privat tidak pernah disajikan statis; pertimbangkan `s3` | Tidak | S-01, S-05 |
| KP-32 | Konfirmasi konfigurasi produksi yang menentukan severity | Jawab ya/tidak: `STORAGE_BACKEND`; modul aset dipakai; bot WA/Telegram aktif; akun back-office dibatasi outlet; status PKP; `TELEGRAM_WEBHOOK_SECRET` terisi; zona waktu VPS. Lalu jalankan `audit_impact.py` | Tidak | lintas |

---

## 10. Lampiran

### 10.1 Indeks silang: ID asal → ID gabungan

Format: `ID asal → ID gabungan`, empat pasangan per baris. Satu ID asal bisa bermuara ke lebih dari satu ID gabungan. ID A1/A2/A3/B-xx
putaran 1 dipetakan ke E-xx di laporan putaran 1 (kolom "Asal"), lalu lewat tabel ini ke L/S. ID asal itu juga tercantum di kolom
terakhir register L dan S.

| ID asal | → | ID asal | → | ID asal | → | ID asal | → |
|---|---|---|---|---|---|---|---|
| E-01 | S-01 | E-02 | L-01 | E-03 | L-03 | E-04 | S-02 |
| E-05 | S-03 | E-06 | L-02 | E-07, E-08 | L-04 | E-09 | L-30 |
| E-10 | L-05 | E-11 | L-06 | E-12 | L-27 | E-13 | L-07 |
| E-14 | L-28 | E-15 | L-12 | E-16 | S-07 | E-17 | S-08 |
| E-18 | L-31 | E-19 | L-14 | E-20 | L-11 | E-21, E-22 | L-15 |
| E-23 | L-16 | E-24 | L-17 | E-25 | L-08 | E-26 | L-18 |
| E-27 | S-10 | E-28 | L-45 | E-29 | L-32 | E-30 | L-43 |
| E-31 | L-27 | E-32, E-33 | L-42 | E-34 | L-44 | E-35 | L-25 |
| E-36 | L-42 | E-37 | L-25, L-01 | E-38 | L-37 | E-39 | L-36 |
| E-40 | L-40 | E-41 | L-13 | E-42 | S-23 | E-43 | L-40 |
| E-44 | L-39 | E-45 | L-29 | E-46 | L-39 | E-47 | S-21 |
| E-48 | S-22 | E-49 | S-20 | E-50 | L-48 | E-51 | L-47 |
| E-52 | L-46 | E-53 | S-09 | E-54 | L-45 | E-55 | L-19 |
| E-56 | S-20 | E-57 | S-24, L-49 | E-58 | S-20 | E-59, E-60 | L-37 |
| E-61 | L-38 | E-62 | L-41 | E-63 | L-39 | E-64 | L-40 |
| E-65 | DIBANTAH | E-66 | L-51 | E-67 | L-59 | E-68 | S-33 |
| E-69 | L-59 | E-70 | S-18 | E-71 | L-52 | E-72, E-73 | L-53 |
| E-74 | L-40 | E-75 | L-54 | R1-01 | L-23 | R1-02 | L-22 |
| R1-03 | L-24 | R1-04 | L-09 | R1-05 | L-20 | R1-06 | L-21 |
| R1-07 | L-07, L-36 | R1-08 | L-01, L-02, L-04 | R1-09 | L-01, L-02 | R1-10 | L-33 |
| R1-11 | L-12 | R1-12 | S-09 | R1-13 | L-25 | R1-14 | L-38 |
| R1-15 | L-37 | R1-16 | L-39 | R1-17 | L-26, L-03 | R1-18 | L-58 |
| R1-19 | L-23 | R2-01 | L-27 | R2-02 | L-10 | R2-03 | L-33 |
| R2-04 | L-34 | R2-05 | L-10 | R2-06, R2-07 | L-35 | R2-08 | L-33 |
| R2-09, R2-10 | L-35 | R2-11 | L-17 | R2-12 | L-35 | R2-13 | S-03, L-49 |
| R2-14 | L-33 | R2-15 | L-35 | R2-16 | L-08 | R2-17 | L-30 |
| R2-18 | L-55 | R2-19 | L-18 | R2-20 | L-36 | R2-21 | L-56 |
| R3-01 | S-04 | R3-02 | S-12 | R3-03 | S-05 | R3-04 | S-06 |
| R3-05 | S-01 | R3-06 | S-23 | R3-07 | S-13 | R3-08 | S-14 |
| R3-09 | S-15 | R3-10 | S-16 | R3-11 | S-17 | R3-12 | S-18 |
| R3-13 | S-19 | R3-14 | S-20 | R3-15 | S-26 | R3-16 | S-27 |
| R3-17 | S-13 | R3-18 | S-28 | R3-19 | S-29 | R3-20 | S-30 |
| R4-01 | L-27 | R4-02 | L-32 | R4-03 | L-05 | R4-04 | L-06 |
| R4-05 | L-29 | R4-06 | L-28 | R4-07 | L-07 | R4-08 | L-08 |
| R4-09, R4-10 | L-27 | R4-11, R4-12 | L-19 | R4-13, R4-14 | L-33 | R4-15 | L-32 |
| R4-16 | L-02 | R4-17 | L-01 | R4-18 | L-09 | R4-19 | S-18 |
| R4-20 | L-50 | R4-21 | L-36 | R4-22 | L-37 | R4-23 | L-31 |
| R4-24 | L-39 | R4-25 | L-04 | R4-26 | L-13 | R4-27 | L-12 |
| R4-28 | L-16 | R4-29 | L-43 | R4-30, R4-31 | L-34 | R4-32, R4-33 | L-21 |
| R4-34 | L-49 | R4-35 | L-10 | R4-36 | L-11 | R4-37 | L-10 |
| R4-38 | L-57 | R5-01..R5-32 | H-01..H-32 (satu-satu) | R6-01 | S-11 | R6-02 | S-09 |
| R6-03 | S-21 | R6-04 | S-22 | R6-05 | L-37 | R6-06 | L-38 |
| R6-07 | S-31 | R6-08 | S-25 | R6-09 | L-01, L-02 | R6-10 | S-32 |
| R6-11 | S-33 | R6-12 | S-34 | C-06 (bagian sistem kini) | L-41 | C-25 | L-18, H-33 |
| C-29 | H-34 | C-31 | H-35 | C-32 | H-36 | C-xx lain | lewat R5 ke H-xx (kolom ID asal di register H) |
| K-01..K-23, KP-R1-01..08, KP-R5-A..H | KP-01..KP-30 (kolom Asal di bagian 9) |  |  |  |  |  |  |

**Register L lengkap.** Kolom Verif: status verifikasi independen. ID asal lengkap ada di kolom terakhir. Bukti TK ulang di HEAD dicatat di
lampiran (c).

| ID | Sev | Temuan | Verif | ID asal |
|---|---|---|---|---|
| L-01 | Kritis | Aset tetap: perolehan tanpa JE, penyusutan/disposal/revaluasi menelan galat JE; COA literal 1501/1601/6101 tidak ada di COA produksi; checklist tutup buku salah `source_type` | DIKONFIRMASI | E-02, A1-04, R4-17, R6-09, R1-08, R1-09, E-37 (bagian) |
| L-02 | Kritis | Write-off AR berstatus `written_off` tanpa JE (mapping `bad_debt_expense` tidak ada di katalog); menerima draft; menelan kunci periode | DIKONFIRMASI | E-06, A1-05, B-01, A1-18 (bagian), R4-16, R6-09, R1-08 |
| L-03 | Kritis | PPh 21 disetahunkan, bukan TER; BPJS pemberi kerja tidak di bruto; flag bawaan mati; ekspor SPT memuat draft dan NPWP nol (perlu dikonfirmasi ke konsultan) | DIKONFIRMASI (sub-klaim dibantah) | E-03, A3-02, R1-17 (bagian) |
| L-04 | Tinggi | PPh potong: `wh_rate` ≤ 1 dibaca pecahan; tanpa `wh_coa_id` bank dikredit bruto; gagal catat withholding ditelan. Kritis bila e-Bupot disusun dari ERP | DIKONFIRMASI | E-07, E-08, A1-03, A1-07, R4-25, R1-08 |
| L-05 | Tinggi | Credit/debit note di-approve ganda → outstanding dikurangi berkali-kali, JE sekali | DIKONFIRMASI | E-10, A1-06, R4-03 |
| L-06 | Tinggi | Pembelian mendesak di-approve ganda → kas kecil terpotong ganda | DIKONFIRMASI | E-11, A2-01, R4-04 |
| L-07 | Tinggi | Service charge/insentif dokumen ganda per periode+toko (indeks parsial pada status yang tak pernah ditulis) → payroll `service_share` 2× | DIKONFIRMASI | E-13, A3-03, R4-07, R1-07 |
| L-08 | Tinggi | Payroll ganda: ALL ∥ per-outlet; karyawan pindah outlet ikut dua siklus; tanpa unik per karyawan-periode | DIKONFIRMASI | E-25, A3-04, R4-08, R2-16 |
| L-09 | Tinggi | POST uang yang diulang menggandakan transaksi; `Idempotency-Key` palsu | DIPERSEMPIT | R4-18, R1-04 |
| L-10 | Tinggi | Impor Cerdas: komit paralel tumpang-tindih (+50 % omzet); saldo awal AR tanpa nomor diimpor 2×; gagal sebagian; rollback hapus detail dulu | DIKONFIRMASI (R2-02 dipersempit) | R2-02, R2-05, R4-37, R4-35 |
| L-11 | Tinggi | AP pembuka hasil impor tak bisa dilunasi; rollback setelah pembayaran merusak subledger–GL | DIKONFIRMASI | E-20, A1-09, R4-36 |
| L-12 | Tinggi | Invoice vendor ganda (PO berbeda bersamaan; varian huruf/spasi/zero-width); normalisasi hanya di jalur detektif | DIKONFIRMASI | E-15, B-03, A2-11, A1-33, R4-27, R1-11 |
| L-13 | Tinggi (bersyarat PKP + AR B2B) | PPN 12 % × DPP penuh, bukan DPP nilai lain 11/12; pembulatan per baris dalam sen (perlu dikonfirmasi ke konsultan) | DIPERSEMPIT | E-41, A1-25, R4-26 |
| L-14 | Tinggi (bersyarat PKP) | e-Faktur/e-Bupot: nomor tidak disimpan per dokumen, AR ber-PPN tidak ikut, tarif & NPWP tetap (perlu dikonfirmasi ke konsultan) | DIPERSEMPIT | E-19, A1-08, A1-22 |
| L-15 | Tinggi | Valuasi stok = qty × biaya mutasi terakhir (≥ 5 metode); adjustment: biaya dari klien + netting → Tier 1, JE 0 | DIKONFIRMASI | E-21, A2-03, B-04, E-22, A2-04 |
| L-16 | Tinggi | Satuan tidak kanonis: PO "g" untuk item "kg" (+2.000 kg); penjumlahan lintas satuan | DIKONFIRMASI | E-23, A2-07, A2-08, R4-28 |
| L-17 | Tinggi | Cuti menyimpan `users.id` sebagai `employee_id`; `days_count`/lewati kuota dari klien; kuota abaikan `awaiting_approval` | DIKONFIRMASI | E-24, A3-07, B-12, R2-11 |
| L-18 | Tinggi | DP reservasi hanya status tanpa jurnal; batal → `refunded` otomatis; `update_deposit` tanpa guard | DIKONFIRMASI | E-26, A2-22, C-25 (sistem), R2-19 |
| L-19 | Tinggi | Gagal di tengah: payment run → dibayar ulang (+403.000); payroll post → JE gaji ganda dan cicilan "lunas" tanpa potong; `post_payroll` status campur | DIKONFIRMASI (bersyarat galat) | R4-11, R4-12, E-55, A3-15 |
| L-20 | Tinggi | MongoDB standalone tanpa keputusan tertulis: 0 transaksi, `retryWrites` tak berlaku, tanpa change stream/PITR | DIKONFIRMASI | R1-05, AM-13 |
| L-21 | Tinggi | Backup 14 hari di VPS sama, tanpa off-site otomatis/PITR; fuzzy (2/12 GR); restore tanpa mode pemeliharaan | DIPERSEMPIT | R1-06, R4-33, R4-32 |
| L-22 | Tinggi | CI tidak menjalankan tes domain uang, termasuk `tests/audit_regression` | DIKONFIRMASI | R1-02, AM-12, AM-10 |
| L-23 | Tinggi | Aturan integritas hanya prosa, tidak dimuat agen; PR raksasa | DIPERSEMPIT | R1-01, R1-19, AM-11, AM-15 |
| L-24 | Tinggi | Kepemilikan tulis tidak ditegakkan: approval runtime menulis status 9 koleksi lewat `db[col]` dinamis | DIPERSEMPIT (22 → 9 asli) | R1-03 |
| L-25 | Tinggi | Tanpa rekonsiliasi terjadwal subledger↔GL dan tanpa alarm; laporan/cek tutup buku AR/AP tanpa GL | DIPERSEMPIT | R1-13, E-35, A1-18, B-09, E-37, A1-20 |
| L-26 | Tinggi | Keputusan pajak "menunggu konsultan" sejak Sep 2026 tanpa pemilik, sementara keluaran pajak tetap aktif | DIKONFIRMASI | R1-17 |
| L-27 | Sedang | Transisi tanpa CAS (sisa): mesin approval, voucher kas, reimburse 2×, void kalah approve, last-writer-wins, cancel ∥ mark_paid, PR → 2 PO | DIPERSEMPIT | E-12, A2-02, A3-12, E-31, A1-14, A2-10, A2-18, A3-19, R4-01, R4-09, R4-10, R2-01 |
| L-28 | Sedang | Voucher HR diredeem ganda (endpoint HR, bukan kasir) | DIPERSEMPIT | E-14, B-02, R4-06 |
| L-29 | Sedang | Kas kecil overdraw; rekon membaca saldo basi | DIPERSEMPIT | E-45, A2-13, R4-05 |
| L-30 | Sedang | Payment run `pay_ids` ganda (via API); `net_amount` tidak dihitung ulang | DIPERSEMPIT | E-09, A1-02, R2-17 |
| L-31 | Sedang | Kunci periode bercelah di tahun yang belum pernah dibuka | DIPERSEMPIT | E-18, A1-01, R4-23 |
| L-32 | Sedang | Receipt AR paralel lost update (latensi asimetris); receipt ∥ write-off (hanya bila mapping bad-debt ada) | DIPERSEMPIT | E-29, A1-11, R4-02, R4-15 |
| L-33 | Sedang | Efek gagal setelah `approved`/`posted`: dokumen macet, FOC posted sebelum JE, GR tanpa AP, receipt tanpa dokumen, status klaim tanpa penyapu, kompensasi manual | DIKONFIRMASI | R2-03, R2-08, R2-14, R4-13, R4-14, R1-10 |
| L-34 | Sedang | Tanpa integritas referensial: hapus master bereferensi; karyawan terhapus tetap dibayar | DIKONFIRMASI | R2-04, R4-30, R4-31 |
| L-35 | Sedang | Siklus hidup tak lengkap: PR `converted` tak dilepas, batal PO partial, tanpa pembalikan/void AR, transfer tanpa cancel/in-transit, tanpa three-way match/entitas faktur, status turunan AR | – | R2-06, R2-07, R2-09, R2-10, R2-12, R2-15 |
| L-36 | Sedang | Nomor bisnis tanpa unik; format seri tanpa token → kembar; jam mundur → badai 409; gagal indeks hanya di-log | DIPERSEMPIT | E-39, A1-23, A1-31, B-10, R2-20, R4-21, R1-07 |
| L-37 | Sedang | Waktu: UTC dipotong, tanggal non-ISO, default tanggal UTC (00–07 WIB), nomor invoice tahun UTC, dashboard UTC, 66 helper waktu | – | E-59, E-60, B-07, B-08, A1-21, A1-27, A2-20, E-38, R4-22, R6-05, R1-15 |
| L-38 | Sedang | Uang float/string; `$sum` abaikan string; toleransi 1 sen membuat terbayar > total | – | E-61, B-11, R1-14, R6-06 |
| L-39 | Sedang | Validasi di batas lemah: qty AR negatif/0/1e12, opname negatif, urgent total negatif, payload dict | DIKONFIRMASI | E-63, A1-26, E-44, A2-12, E-46, A2-14, R4-24, R1-16 |
| L-40 | Sedang | Kosakata ganda: `movement_type`, enum basi, dua skema `payment_requests`, representasi campur | – | E-43, A2-09, B-05, C-13 (sistem), E-64, A1-28, E-40, A1-24, E-74, B-19 |
| L-41 | Sedang | Metode bayar tipe `other` → Kas; ber-rekening dibukukan bruto | DIKONFIRMASI | E-62, C-06 (sistem), A1-30 |
| L-42 | Sedang | SoD hanya di Payment; JE manual lemah; jurnal berulang ganda; COA bebas | – | E-32, A1-15, E-33, A1-16, E-36, A1-19 |
| L-43 | Sedang | Rekon bank: target dipakai ulang; rekon AI tak idempoten; void voucher sudah direkonsiliasi | – | E-30, A1-12, A1-13, R4-29 |
| L-44 | Sedang | Settlement pajak tak diulang setelah periode dibuka ulang | – | E-34, A1-17 |
| L-45 | Sedang | Kasbon: tier membaca `amount` (0) bukan `principal`; cicilan bisa terlewat | DIKONFIRMASI | E-28, A3-09, E-54, A3-14 |
| L-46 | Sedang | Tautan karyawan↔pengguna lewat email/user_id tak unik (slip tampil ke orang lain) | – | E-52, A3-11, B-13 |
| L-47 | Sedang | `vendor_items` di-upsert dari PO draft | – | E-51, A2-21 |
| L-48 | Sedang | Tanpa batch/kedaluwarsa/halal; PPN masukan dikapitalisasi | DG | E-50, A2-19 |
| L-49 | Sedang | Ekspor DM terpotong 10.000; replace menghapus sisa; ekspor→impor tidak lossless; merge menghidupkan dokumen batal | DIPERSEMPIT | R4-34, E-57 (bagian), R2-13 (bagian) |
| L-50 | Sedang | Job terjadwal bisa jalan dua kali (Run now / kunci gagal / jam geser) | – | R4-20 |
| L-51 | Rendah | Kompensasi GR me-void JE secara lunak (bukan jurnal pembalik) | – | E-66, A1-32 |
| L-52 | Rendah | AR `auto_post` gagal → 409 tetapi draft dan nomor tersimpan | – | E-71, B-15 |
| L-53 | Rendah | Seed demo rusak secara akuntansi; `seed_reset` meninggalkan data yatim | – | E-72, E-73, B-17, B-18 |
| L-54 | Rendah | `voucher_service.consume_voucher` kode mati dengan pola tanpa CAS | – | E-75 |
| L-55 | Rendah | Voucher kedaluwarsa hanya ditandai saat redeem; breakage tidak diakui | – | R2-18 |
| L-56 | Rendah | Inventori berkala tanpa mutasi konsumsi penjualan (perlu dikonfirmasi ke konsultan, PSAK 202) | – | R2-21 |
| L-57 | Rendah | Reservasi melebihi kapasitas/duplikat bila bersamaan | – | R4-38 |
| L-58 | Rendah | Migrasi data saat boot tanpa buku migrasi/versi | – | R1-18 |
| L-59 | Rendah | Field kecil: `outlets.brand`, nama field baca/tulis tak cocok | – | E-67, A2-23, E-69, A3-21 |

### 10.2 Sumber

**Primer:**
- MongoDB: transaksi, retryable writes, validasi skema, model moneter, konversi ke replica set, change streams, `mongodump --oplog`,
  indeks parsial, atomisitas, write concern (R1 S1–S12). Halaman ini dikonfirmasi **lewat cuplikan hasil pencarian**, karena akses langsung
  ke `www.mongodb.com` diblokir proxy. Perlu dibuka ulang.
- Stripe idempotent requests (S13); IETF draft `Idempotency-Key` (S14).
- RFC 3339 / RFC 9557; OWASP API Security Top 10 2023, ASVS 4.0.3/5.0, Cheat Sheets (Logging, File Upload, Mass Assignment, Multi-Tenant,
  Authentication, Session, XSS); CWE terkait; CVSS v3.1 (R3).
- IAS 2 / penomoran PSAK (S25, S26).
- Hukum (semuanya perlu dikonfirmasi ke konsultan):
  - UU 28/2007 KUP + HPP ps. 28(11) (S27, S28);
  - UU 8/1997 Dokumen Perusahaan (S29);
  - UU 27/2022 PDP (S30).
- Claude Code memory (S32).

**Primer yang teksnya tidak terbaca di sesi** (R4/R5 tidak dapat membuka situs pemerintah, `core.telegram.org`, maupun `mongodb.com`).
Semuanya perlu dikonfirmasi ke konsultan:
- PP 35/2021, PP 51/2023, PP 49/2025, PP 35/2023;
- PBI 23/6/2021, PBI 20/6/2018;
- Pergub DKI 35/2024;
- buku saku PBJT Bapenda DKI;
- PMK 131/2024, PMK 168/2023.

**Sekunder (perlu dikonfirmasi):**
- microservices.io outbox (S15), Fowler Optimistic Offline Lock (S17), DAMA-DMBOK (S23);
- artikel DJP tentang PP 58/2023 TER (S31);
- DDTC (PBJT, ambang pajak restoran), Hukumonline (uang servis, uang elektronik), PwC PSAK pocket guide, contoh laporan tahunan PSAK 115.

**Belum diverifikasi:** R2 tidak melakukan riset web, sehingga URL standar di R2 §9 belum diverifikasi.

### 10.3 Tautan

Semua tautan relatif terhadap `docs/audit/`.

| Dokumen | Tautan |
|---|---|
| Laporan putaran 1 | [2026-12-12-audit-data.md](2026-12-12-audit-data.md) |
| Metodologi | [metodologi/metodologi-audit-data.md](metodologi/metodologi-audit-data.md) |
| Prompt (termasuk T1/T2) | [metodologi/prompt-audit-data.md](metodologi/prompt-audit-data.md) |
| Rincian putaran 1 | [rincian-2026-12-12/putaran1/](rincian-2026-12-12/putaran1/) |
| R1 | [rincian-2026-12-12/putaran2/R1-akar-standar.md](rincian-2026-12-12/putaran2/R1-akar-standar.md) |
| R2 | [rincian-2026-12-12/putaran2/R2-relasi-siklus-hidup.md](rincian-2026-12-12/putaran2/R2-relasi-siklus-hidup.md) |
| R3 | [rincian-2026-12-12/putaran2/R3-keamanan-data.md](rincian-2026-12-12/putaran2/R3-keamanan-data.md) |
| R4 | [rincian-2026-12-12/putaran2/R4-non-happy-path.md](rincian-2026-12-12/putaran2/R4-non-happy-path.md) |
| R5 | [rincian-2026-12-12/putaran2/R5-fitur-ideal.md](rincian-2026-12-12/putaran2/R5-fitur-ideal.md) |
| R6 | [rincian-2026-12-12/putaran2/R6-pemindai-otomatis.md](rincian-2026-12-12/putaran2/R6-pemindai-otomatis.md) |
| Verifikasi V1 | [rincian-2026-12-12/verifikasi/verifikasi-adversarial-v1.md](rincian-2026-12-12/verifikasi/verifikasi-adversarial-v1.md) |
| Verifikasi V2 | [rincian-2026-12-12/verifikasi/verifikasi-adversarial-v2.md](rincian-2026-12-12/verifikasi/verifikasi-adversarial-v2.md) |
| Inventaris | [rincian-2026-12-12/inventaris/](rincian-2026-12-12/inventaris/) |
| Kueri produksi | [rincian-2026-12-12/produksi/README.md](rincian-2026-12-12/produksi/README.md), skrip [`backend/scripts/audit_impact.py`](../../backend/scripts/audit_impact.py) |

---

## Tambahan (a): hasil R6 dan bagaimana R6 memperkuat register S

- **Pemindai statis:**
  - semgrep: 594 aturan registri + 7 aturan kustom. Kategori keamanan registri memberi ≈ 100 % positif palsu.
  - Aturan kustom yang berguna:
    - (a) 287 akses DB langsung di router → S-34;
    - (c) body ke `$set`: 40 hit, baru 6 diperiksa (1 benar) → S-21;
    - (d) regex tanpa escape: 1 terbukti → S-22;
    - (e) 79 update status tanpa status asal → bahan L-27, belum diperiksa satu per satu;
    - (f) 4 penelan posting → L-01, L-02. Aturan ini layak menjadi gerbang CI;
    - (g) default rahasia: 0.
  - bandit: 4 HIGH, semuanya positif palsu (MD5/SHA1 untuk kunci cache).
  - ruff: 67 `except: pass/continue` sebagai kandidat penelan.
  - gitleaks: 7 hit, tidak ada rahasia hidup → S-31.
  - pip-audit 337 advisori dan npm audit 58, sebagian besar rantai build → S-25.
- **Matriks otorisasi:**
  - Cakupan: 873 route dan 11 token. Gerbang: anon → 401 untuk 837/837, tanpa peran → 403 untuk 733/733.
  - Lingkup per id: 292 dari 359 route ber-path-param teruji (81 %). Di antaranya 81 hanya dengan dokumen kerangka (bukti DG).
  - Hasil: **18 BOCOR dan 9 UBAH pada data nyata**, terpusat di peran back-office yang dibatasi satu outlet → S-09 dan S-11.
  - 67 route belum teruji, karena koleksi kosong atau id berupa slug.
  - R3 melengkapi bagian yang tidak tercakup matriks per-id, yaitu route tanpa path-param dan lapisan AI (S-04, S-23).
- **Uji properti:**
  - Hypothesis menemukan pelanggaran "write-off wajib punya tepat satu JE" pada contoh terkecil → L-02.
  - Juga ditemukan toleransi 1 sen → L-38.
  - Invarian statis atas 909 JE, 9 AR, dan 242 mutasi: 0 pelanggaran.
- **Perjalanan waktu:** jalur AR benar di semua tepi, termasuk 29 Februari 2028. Satu pengecualian: nomor invoice memakai tahun UTC
  (`INV-2026-…` untuk dokumen 1 Januari 2027) → L-37.
- **Integritas proses audit:** saat berjalan, R6 sempat membuat dua berkas sementara di repo (salinan `package.json` dan log pip-audit).
  Keduanya sudah dibersihkan; `git status` bersih saat konsolidasi.

## Tambahan (b): cara mengukur di produksi

Skrip: [`backend/scripts/audit_impact.py`](../../backend/scripts/audit_impact.py), 83 kueri agregat baca-saja. Cara pakai ada di
[README produksi](rincian-2026-12-12/produksi/README.md). Kueri berlabel BERAT dilewati dengan `--skip-heavy`. Jalankan setelah menjawab
KP-32.

| ID gabungan | Kueri (`--only`) | Tidak terukur / alasan |
|---|---|---|
| L-01 | `E-02`, `R4-17` | — |
| L-02 | `E-06`, `E-35` (BERAT) | — |
| L-03 | `E-03` | sebagian: metode bukan TER adalah perilaku kode |
| L-04 | `E-07`, `E-08` | — |
| L-05 / L-06 / L-07 / L-08 | `E-10` / `E-11` / `E-13` / `E-25`, `R2-16`; semuanya + `KTR-GANDA-5S` | — |
| L-09 | `KTR-GANDA-5S`, `KTR-JE-GANDA` | tidak langsung: retry tidak meninggalkan penanda |
| L-10 / L-11 | `R2-02` (BERAT), `R2-05`, `R4-37` / `E-20`, `E-37` (BERAT) | — |
| L-12 / L-13 / L-14 | `E-15` / `E-41` / `E-19` | kebenaran pajak: konsultan |
| L-15 / L-16 | `E-21`, `E-22` / `E-23`, `R4-28` (BERAT) | — |
| L-17 / L-18 / L-19 | `E-24` / `E-26`, `R3-04` / `R4-11`, `E-55`, `R2-16` | — |
| L-20..L-24, L-26 | — | proses/konfigurasi; periksa manual `rs.status()`, cron backup, CI |
| L-25 | `E-35`, `E-37`, `KTR-JE-SEIMBANG` (BERAT) | — |
| L-27 / L-28 / L-29 / L-30 | `E-31`, `E-12`, `R2-01`, `R2-03` / `E-14`, `R2-18` / `E-45` / `E-09`, `R4-11` | — |
| L-31 / L-32 | `E-18` / — | L-32: lost update tidak terlihat di data akhir |
| L-33 / L-34 / L-35 | `R2-03`, `R2-08`, `R2-14`, `R4-13`, `E-55` / `R2-04`, `R4-31` / `R2-06`, `R2-07` | R2-09/10/12/15: kekurangan fitur |
| L-36 / L-37 / L-38 | `E-39`, `KTR-INDEX`, `R2-20`, `R6-05` / `KTR-TANGGAL`, `E-60`, `R4-22` (BERAT) / `KTR-UANG` (BERAT) | — |
| L-39 / L-40 / L-41 | `E-63`, `E-44`, `E-46`, `R4-24` / `E-43`, `E-64`, `E-40`, `E-74` / `KTR-METODE-BAYAR` | — |
| L-42 / L-45 / L-46 | `E-32`, `E-36` / `E-28`, `E-54` / `E-52` | — |
| L-43, L-44, L-47, L-48, L-50, L-56, L-58, L-59 | — | perilaku kode/riwayat tidak disimpan |
| L-49 / L-51 / L-52 / L-55 / L-57 | `E-57` / `E-66` / `E-71` / `R2-18` / `R4-38` | R4-34: riwayat ekspor tidak disimpan |
| L-53, L-54 | — | hanya data demo / kode mati |
| S-01 / S-02 / S-03 | `E-01`, `R3-05` (perlu `--upload-dir`) / `E-04` (BERAT) / `E-05` | S-03: hapus massal tidak meninggalkan jejak |
| S-06 / S-08 / S-12 | `R3-04`, `R4-38` / `E-17` / `R3-02` | — |
| S-07 | `KTR-OUTLET` (tidak langsung) | otorisasi |
| S-20 / S-21 / S-24 | `E-58` / `E-47` / `E-57` | sisa S-20: kebijakan |
| S-04, S-05, S-09..S-11, S-13..S-19, S-22, S-23, S-25..S-34 | — | perilaku kode/konfigurasi; ukur lewat matriks R6 dan probe R3 |
| H-01..H-36 | — | belum dibangun |

## Tambahan (c): rekap verifikasi per register

Status gabungan dihitung dari status ID asal utama setiap baris.

| Register | DIKONFIRMASI | DIPERSEMPIT | DIBANTAH | TIDAK BISA | Belum diverifikasi independen / DG |
|---|---|---|---|---|---|
| L (59) | 24 (K 3, T 16, S 5) | 15 (T 7, S 8) | 0 baris; 1 ID asal (E-65) | 0 | 20 (S 11 + R 9), termasuk 1 DG (L-48) |
| S (34) | 9 (K 1, T 8) | 3 (T 1, S 2) | 0 | 0 | 22 (S 13, R 9) |
| H (36) | 4 (fakta rencana/standar) | 0 | 0 | 17 (desain DG dan konsultan) | 15 |

**Sumber verifikasi:**
- **V1** (52 ID): 27 DIKONFIRMASI, 25 DIPERSEMPIT, 0 DIBANTAH, 0 TIDAK BISA.
- **V2** (61 item): 36 DIKONFIRMASI, 8 DIPERSEMPIT, 0 DIBANTAH, 17 TIDAK BISA.
- **TK ulang oleh penyusun di HEAD `e89753d`** (baca-saja):
  - 4 Kritis: S-01, L-01, L-02, L-03;
  - 13 Tinggi: L-04, L-05, L-06, L-07, L-08, L-09, L-22, S-02, S-03, S-04, S-06, S-08, S-10;
  - 2 penunjang: lingkup fail-open (`backend/core/security.py:205-210`) dan `.env` di backup (`deploy/install.sh:490-496`).

  Hasilnya **semua cocok dengan klaim**. Satu temuan putaran 1 dibantah (E-65, lihat 6.2).

**Rujukan TK ulang:**
- L-01: `backend/services/fixed_asset_service.py:46-53,252-266,351-363,418-427`;
  `backend/services/ai_finance/close.py:87` (`depreciation`/`asset_depreciation`, sedangkan penulis memakai `fixed_asset_dep` di
  `fixed_asset_service.py:257`).
- L-02: `backend/services/_ar/write_off.py:53-100`; `backend/services/gl_mapping_admin.py:21-77` (tanpa `bad_debt_expense`).
- L-03: `backend/services/hr_constants.py:87-106`; `backend/services/_hr_payroll/cycle.py:97-98`.
- L-04: `backend/services/payment_service.py:404,441-442`.
- L-05: `backend/services/credit_note_service.py:276-288,375,388,405-410`.
- L-06: `backend/services/outlet_service.py:645-646,659-675`.
- L-07: `backend/core/db.py:399-404` vs `backend/services/_hr/service_charge.py:140-176`.
- L-08: `backend/services/_hr_payroll/cycle.py:88-95`.
- L-28: `backend/services/_hr/voucher.py:110,126-134`; `backend/routers/hr.py:254-256`.

## Tambahan (d): usulan T1 dan T2 (merujuk lampiran T1/T2 di prompt)

**T1: probe menjadi tes regresi dengan ekspektasi terbalik.** Setiap tes yang saat ini gagal ditandai `xfail(strict=True, reason="L-05")`.
Begitu perbaikan masuk, tanda itu wajib dilepas.

| Kelas | Sumber probe | Ekspektasi | ID |
|---|---|---|---|
| Lintas lingkup per route ber-path-param (otomatis dari OpenAPI) | `r6/authz_matrix.py`, `authz_assert.py` (27 kasus gagal sekarang) | 403/404, dokumen tidak berubah | S-09, S-11 |
| Lintas lingkup tanpa path-param dan dataset AI | probe R3-01/R3-06, E-42 | 0 baris luar lingkup | S-04, S-23 |
| Brute-force / login paralel | probe R3 E5/E6 | 429 + lockout atomik | S-13, S-14 |
| N permintaan identik → 1 efek | `nonhappy/nh1`, `nh1b`, `nh2`, `nh9` (`yield_ops=True`) | 1 dokumen/JE/pembayaran, sisanya 409 atau respons sama | L-05..L-10, L-27..L-30 |
| Gagal di tengah → tidak setengah jadi | `nonhappy/nh3` (galat dan `CancelledError`) | tidak ada dokumen tanpa JE | L-01, L-02, L-19, L-33 |
| Round-trip ekspor-impor → 0 perubahan | `nonhappy/nh7` I02, B E5 | jumlah + checksum sama | L-49, S-24 |
| Properti AR | `r6/prop/test_ar_*` | invarian ketat lulus | L-02, L-38 |
| Waktu | `r6/prop/time_travel.py` | nomor = tahun WIB | L-37 |
| Tes kontrak lewat produsen | aset, write-off, PPh | dibuat lewat fungsi asli, dibaca konsumen | L-01, L-02, L-04 |

**T2: gerbang CI, pre-commit, dan ratchet.** Baseline hanya boleh turun. Aturan yang sama ditulis di `CLAUDE.md` (bagian Data) dan
guardrail diimpor lewat `@path`.

| Butir T2 | Gerbang R1 | Baseline sekarang | Alat |
|---|---|---|---|
| (1) router akses DB langsung | G8 | 287 akses / 35 router; 335 route tanpa lingkup | semgrep `r6-a-router-direct-db` |
| (2) status ditulis di luar penulis tunggal | G1, G6 | 127 situs transisi; 22 penulis tak terdaftar | skrip R1 `penulis_vs_owner.py` |
| (3) koleksi tanpa validator/unik bisnis | G5, G7 | 44 kunci bisnis; 1 indeks dekoratif | `tests/test_collection_registry.py` diperluas |
| (4) default rahasia / `random` untuk kode | — | 0 / 2 | semgrep (b), (g) |
| (5) body ke `$set` | G9 | 220 route dict | semgrep (c) |
| (6) endpoint uang tanpa idempotensi/tes konkurensi | G11, G12 | 0 / 0 | daftar route uang + marker tes |
| (7) rahasia di diff/riwayat | — | 0 hidup | gitleaks |
| (8) dependensi rentan | — | 337 / 58 advisori | pip-audit, npm audit |
| Tambahan R1 | G2 penelan posting (6 nyata), G3 literal akun (±15), G4 waktu (66 berkas), G10 cakupan tes, G13 ADR, G14 ukuran PR, G15 `CLAUDE.md` | — | skrip `KERJA/r1/*` |

---

*Batas laporan ini:*
- Semua eksperimen berjalan di harness in-memory (mongomock), yang tidak menegakkan validator dan tidak punya transaksi.
- Regulasi primer tidak dibaca.
- 83 kueri produksi belum dijalankan.
- Severity "bersyarat" bergantung pada jawaban KP-32.
