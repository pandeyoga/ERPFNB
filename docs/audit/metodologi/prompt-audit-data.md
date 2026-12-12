# Prompt audit data (siap pakai)

Prompt ini menyertai [`metodologi-audit-data.md`](metodologi-audit-data.md). Bacalah metodologinya dulu supaya tahu alasan setiap langkah.

## Cara pakai

**Jalur 1: sekali tempel.** Tempel **Prompt 0 (orkestrator)** ke Claude Code di proyek target. Orkestrator menjalankan semua fase dengan subagen memakai prompt 1–13 di bawah.

**Jalur 2: bertahap.** Jalankan prompt satu per satu, masing-masing di subagen atau sesi terpisah. Urutannya ada di §10 metodologi.

Untuk jalur mana pun:

- Ganti semua `{{PLACEHOLDER}}` sebelum dipakai.
- Prompt 1–13 masing-masing berdiri sendiri. Tiap prompt **sudah memuat aturan keselamatan** lewat blok `[[ATURAN]]`. Tempelkan blok itu (§A) di tempat yang ditandai.

### Legenda placeholder

| Placeholder | Isi | Contoh |
|---|---|---|
| `{{PROYEK}}` | Nama dan uraian singkat bisnis | "Estora, ERP/CRM developer properti di Indonesia" |
| `{{REPO}}` | Path repo | `/home/user/proyek` |
| `{{STACK}}` | Stack backend/DB/frontend | "FastAPI + MongoDB (motor), React" atau "Django + PostgreSQL, Next.js" |
| `{{BACKEND}}`, `{{FRONTEND}}` | Path kode | `{{REPO}}/backend`, `{{REPO}}/frontend/src` |
| `{{KERJA}}` | Folder kerja di luar repo | `/tmp/audit-proyek` |
| `{{DB_URL}}` | URL server DB lokal untuk uji | `mongodb://127.0.0.1:27017` / `postgresql://audit@127.0.0.1/postgres` |
| `{{DB_TERLARANG}}` | DB yang tidak boleh disentuh | `app_test, app_dev` |
| `{{CARA_BOOT}}` | Cara menjalankan app in-process beserta seed | "lihat `backend/tests/conftest.py` (httpx ASGITransport + lifespan)" |
| `{{DOMAIN_1}}`, `{{DOMAIN_2}}` | Pembagian domain untuk audit statis | "sales/CRM/kontrak/portal", "keuangan/GL/AR/AP/pajak" |
| `{{FITUR_RENCANA}}` | Spek/prototipe fitur yang belum dibangun | `docs/specs/x.md`, `frontend/src/prototype/` |
| `{{REGULASI}}` | Regulasi dan standar domain | "PP 12/2021, Permen PUPR 11/2019, UU 1/2011, PSAK 72, UU PDP 27/2022, UU KUP" |
| `{{BAHASA}}` | Bahasa laporan | Indonesia |
| `{{TANGGAL}}` | Tanggal audit | 2026-12-12 |
| `{{KELUARAN}}` | Folder laporan final di repo | `docs/audit/` |

---

## §A. Blok aturan keselamatan `[[ATURAN]]`

Tempel blok ini di setiap prompt subagen. Ganti `<NAMA_DB_UJI_UNIK>` dengan nama DB khusus subagen itu, misalnya `audit_sec_01`.

```text
ATURAN KESELAMATAN (wajib):
1. Baca-saja terhadap {{REPO}}: jangan mengedit berkas, jangan menjalankan git yang mengubah state (commit, checkout, reset, stash, push, rebase). Proses lain mungkin sedang commit.
2. Database: hanya boleh memakai DB bernama <NAMA_DB_UJI_UNIK> di {{DB_URL}}, dan DROP DB itu di akhir. Jangan membaca, menulis, atau men-drop DB lain, terutama {{DB_TERLARANG}}. Jangan pernah menyentuh produksi.
3. Jangan menjalankan test suite aplikasi (bisa bertabrakan dengan proses lain).
4. Pengujian keamanan hanya in-process/lokal. Tidak ada request ke sistem jarak jauh selain riset web baca-saja.
5. Jangan menulis nilai rahasia apa pun (OTP termasuk OTP bawaan/fallback, kata sandi, token, kunci API, JWT secret, kredensial di env contoh/seed/riwayat git) ke laporan atau ke keluaran yang dicetak. Sebut lokasinya saja (berkas:baris atau hash commit).
6. Skrip dan keluaran mentah hanya di {{KERJA}}/<subfolder-anda>/.
7. Jangan membuat subagen.
8. Setiap temuan wajib membawa bukti berkas:baris @ commit HEAD (jalankan `git rev-parse --short HEAD` sekali di awal) atau hasil eksperimen yang bisa diulang. Yang belum terbukti penuh diberi label "dugaan". Laporkan juga hal yang ternyata TIDAK bermasalah atau terbantah.
9. Severity memakai rubrik: Kritis (uang hilang/ganda/salah catat tanpa terdeteksi; dokumen legal/pajak salah; akses tanpa autentikasi atau lintas tenant ke data pribadi/keuangan; penghapusan catatan wajib simpan), Tinggi (sama tetapi bersyarat atau terdeteksi rekonsiliasi; korupsi data yang mengubah laporan; eskalasi hak dalam tenant), Sedang (inkonsistensi yang bisa dikoreksi tanpa dampak eksternal; validasi lemah), Rendah (kebersihan/teoretis).
10. Laporan dalam bahasa {{BAHASA}}, Markdown, untuk dua pembaca: pemilik (bukan database engineer) dan engineer. Balasan akhir Anda ke saya maksimal 20 baris; isi lengkap ada di berkas laporan.
```

---

## Prompt 0: orkestrator (tempel di sesi utama Claude Code)

```text
Anda adalah orkestrator audit data untuk {{PROYEK}} (stack: {{STACK}}; repo {{REPO}}). Tujuan: audit menyeluruh skema data, relasi dan siklus hidup, keamanan data, dan jalur tidak bahagia. Bukan hanya akibat, tetapi AKAR MASALAH sampai lapis proses, dan perbandingan dengan STANDAR (bukan sekadar "apakah jalan"). Juga mencakup fitur yang masih direncanakan/prototipe: {{FITUR_RENCANA}}.

Ikuti metodologi di docs/audit/metodologi/metodologi-audit-data.md bila berkas itu ada; bila tidak, ikuti langkah di bawah. Anda TIDAK mengaudit sendiri. Anda menyiapkan, membagi kerja ke subagen, memverifikasi, dan menggabungkan.

Langkah:
0. Persiapan:
   - Catat HEAD commit, jumlah commit, dan tanggal mulai riwayat git.
   - Cari commit yang pesannya memuat kredensial: catat hash-nya saja, jangan salin nilainya.
   - Siapkan server DB lokal {{DB_URL}} untuk uji, dan buat {{KERJA}}.
   - Tentukan skema ID (A1/A2/B/C → E-xx; R1..R5 → L/S/H-xx; akar AM-x; peta jalan P0/P1/P2; keputusan K-xx/KP-xx).
   - Pelajari topologi produksi dari konfigurasi deploy: satu DB per tenant atau multi-tenant; jumlah worker; scheduler di proses mana; mode DB (standalone/replica set, atau level isolasi SQL); backup.
1. Jalankan Prompt 1 (inventaris) di satu subagen dan tunggu hasilnya. Hasilnya menjadi denominator matriks cakupan.
2. Putaran 1, paralel (satu pesan, banyak subagen, di latar belakang):
   - Prompt 2 untuk {{DOMAIN_1}} dan untuk {{DOMAIN_2}};
   - Prompt 3 (profil empiris);
   - Prompt 4 (fitur rencana).
   Setiap subagen memakai DB uji bernama unik.
3. Setelah semua selesai, jalankan Prompt 5 (konsolidasi 1). Lalu spot-check sendiri 3–5 klaim terberat langsung di kode.
4. Tanyakan ke saya apakah boleh menjalankan Prompt 12 (kueri agregat produksi baca-saja). Jangan jalankan tanpa izin; produksi hanya disentuh oleh saya/DBA.
5. Putaran 2, paralel: Prompt 6 (R1 akar dan standar), 7 (R2 relasi), 8 (R3 keamanan), 9 (R4 non-happy), 10 (R5 fitur rencana ideal). Di setiap brief, sebut sudut yang dipegang subagen lain agar tidak tumpang-tindih.
6. Jalankan Prompt 11 (verifikasi adversarial) atas semua temuan Kritis/Tinggi dari putaran 1 dan 2.
7. Jalankan Prompt 13 (konsolidasi akhir).
8. Sebelum memasukkan laporan ke repo:
   - spot-check klaim terpenting;
   - pastikan semua DB uji sudah di-drop (daftar DB);
   - pindai laporan dari rahasia, dengan cara: ambil literal rahasia dari kode/env contoh/seed/riwayat git dan nilai fallback OTP, lalu cocokkan dengan word-boundary tanpa mencetak nilainya; juga cari email dan nama pribadi.
9. Salin laporan ke {{KELUARAN}} (gabungan di root, rincian di subfolder). Commit hanya bila saya izinkan. Jangan push ke branch utama tanpa izin eksplisit.
10. Laporkan ke saya dalam bahasa {{BAHASA}} yang mudah dipahami. Isinya: vonis terhadap standar, akar terdalam, temuan Kritis, apa yang terbantah, P0, dan keputusan yang butuh saya.

Aturan orkestrator:
- Brief subagen harus berdiri sendiri dan menyertakan blok ATURAN KESELAMATAN.
- Jangan menyampaikan hasil subagen yang belum masuk.
- Jangan mempercayai laporan subagen tanpa spot-check.
- Pilih model terkuat untuk penggabung dan untuk R1/R3/R4.
```

---

## Prompt 1: inventaris mesin-terbaca (fase 0)

```text
Tugas: buat INVENTARIS mesin-terbaca dari {{PROYEK}} ({{STACK}}) di {{REPO}}, sebagai dasar matriks cakupan audit. Tulis skrip (AST/parsing, bukan membaca manual) di {{KERJA}}/inventaris/ dan hasilkan:

1. collections.json: semua koleksi/tabel yang disebut kode. Untuk tiap entri:
   - model/ORM yang mendefinisikannya (bila ada);
   - indeks yang DIDEKLARASIKAN di kode;
   - setelah boot aplikasi di DB uji: indeks dan validator/constraint AKTUAL (MongoDB: index_information(), listCollections options.validator; SQL: information_schema, pg_indexes, constraint FK/CHECK/UNIQUE);
   - jumlah dokumen di DB uji setelah seed.
2. write_sites.json: SETIAP operasi tulis (insert/update/replace/delete/upsert/bulk; ORM save/create/update/delete; raw SQL INSERT/UPDATE/DELETE). Untuk tiap entri:
   - berkas:baris, fungsi, koleksi/tabel;
   - kunci/kolom yang ditulis;
   - apakah filter memuat tenant (org_id/tenant_id);
   - apakah filter memuat status asal (compare-and-set) atau version;
   - apakah dokumen dibangun dari model/skema atau dict tangan;
   - apakah di dalam transaksi.
   Catat juga dokumen yang dibangun sebagai variabel lalu di-insert; tandai "perlu baca manual" bila kunci tidak bisa ditentukan statis.
3. status_literals.json: untuk setiap field bernama status/state/stage/phase atau berakhiran _status, catat semua nilai literal yang ditulis, per koleksi, beserta berkas:baris penulisnya. Bandingkan dengan registri enum bila ada.
4. routes.json: setiap route (metode, path, path param, dependensi autentikasi/izin, handler berkas:baris, apakah handler memfilter tenant pada query by-id).
5. jobs.json: scheduler, sweeper, consumer event, webhook, CLI/migrasi. Catat di proses mana mereka jalan menurut konfigurasi deploy.
6. ringkasan.md: angka-angka kunci, yaitu:
   - jumlah koleksi, situs tulis, dan route;
   - % situs tulis dengan filter tenant, dengan CAS, dengan model, dan di dalam transaksi;
   - jumlah koleksi tanpa indeks unik bisnis;
   - jumlah field status dengan >1 penulis;
   - matriks cakupan kosong (baris = koleksi/route; kolom = model-vs-tulis, baca-vs-tulis, relasi, tenancy, keamanan, non-happy).

Boot aplikasi in-process memakai {{CARA_BOOT}} pada DB uji audit_inventaris.

[[ATURAN]]  (DB: audit_inventaris)

Balasan akhir: angka ringkasan dan path berkas.
```

---

## Prompt 2: audit statis per domain (putaran 1; jalankan sekali per domain)

```text
Tugas: audit STATIS skema data untuk domain {{DOMAIN_X}} pada {{PROYEK}} ({{STACK}}), kode di {{BACKEND}} dan {{FRONTEND}}. Subagen lain memegang domain {{DOMAIN_LAIN}}, profil empiris (data nyata hasil seed), dan fitur rencana. Jangan mengerjakan sudut mereka.

Bila tersedia, gunakan inventaris {{KERJA}}/inventaris/*.json.

Pakai SEMUA pendekatan berikut, dan sebutkan pendekatan mana yang menemukan setiap temuan:
P1 Model vs jalur tulis: bandingkan model/ORM, registri enum, dan dokumentasi field dengan dict/kolom yang benar-benar ditulis (nama, tipe, enum liar, field yatim).
P2 Jalur baca vs jalur tulis: untuk setiap field yang dibaca laporan, dokumen cetak, filter, gerbang, metrik, atau ekspor, telusuri apakah ada penulisnya dan apakah nama, tipe, satuan, dan maknanya cocok.
P3 Integritas referensial dan denormalisasi: apa yang terjadi pada anak dan salinan saat delete/void/batal/reversal/force-delete/purge; registri relasi yang dirawat tangan; join lewat nama.
P4 Multi-tenancy dan identitas: query tanpa filter tenant, lookup by-id, id vs _id/PK, indeks unik untuk nomor bisnis dan identitas (email/telepon dinormalisasi?), penomoran dokumen.
P5 Invarian domain sebagai skema: misalnya debit=kredit, arah saldo, pembulatan, kunci periode, kunci idempotensi, keunikan nomor, total = Σ baris. Kunci yang hanya dijaga kode aplikasi dianggap TIDAK dijaga.
P6 Kontrak frontend (spot-check): grep endpoint, nilai status, dan field yang dirender di frontend.
P7 Waktu dan uang: format tanggal, zona waktu (UTC vs tanggal bisnis lokal), periode, tipe uang (float vs integer/decimal), pembulatan.

Catatan:
- Ekstraksi statis tidak menangkap dokumen yang dibangun sebagai variabel. Baca manual bagian itu.
- Hasil skrip baru menjadi temuan setelah dikonfirmasi dengan membaca kode.

Keluaran {{KERJA}}/putaran1/A-{{KODE_DOMAIN}}.md:
- metode dan cakupan (sebut sampel bila tidak semua dibaca);
- tabel ringkas temuan;
- rincian per temuan (ID {{KODE_DOMAIN}}-xx, severity, pendekatan, bukti, akibat, perbaikan);
- daftar hal yang diperiksa dan ternyata baik.

[[ATURAN]]  (DB: tidak perlu; bila perlu skrip baca-saja atas fungsi murni, tanpa DB)

Balasan akhir: jumlah per severity, 5 temuan teratas, path laporan.
```

---

## Prompt 3: profil empiris (putaran 1)

```text
Tugas: PROFIL EMPIRIS data {{PROYEK}} ({{STACK}}), untuk membuktikan atau membantah masalah skema dengan data yang benar-benar terbentuk. Subagen lain mengerjakan audit statis per domain dan fitur rencana.

Langkah:
1. Seed nyata. Boot aplikasi in-process dengan startup/lifespan aslinya ({{CARA_BOOT}}) pada DB kosong audit_profil, dengan seed demo, indeks, dan migrasi seperti produksi. Lakukan boot KEDUA untuk menguji idempotensi seed dan migrasi.
2. Alur API in-process per peran. Jalankan alur bisnis utama dari awal sampai akhir lewat endpoint sungguhan, dengan login tiap peran. Gunakan minimal dua tenant bila aplikasi mendukung multi-tenant. Sertakan sengaja variasi format: tanggal tanpa zona, tanggal "31/12/YYYY", telepon dengan spasi/+62/08, dan email huruf besar.
3. Profiler per koleksi/tabel (skrip {{KERJA}}/profil/profile_db.py):
   - path field/kolom, % kehadiran, tipe, field multi-tipe, rasio null/"";
   - format tanggal (ISO+offset, Z, naive, date-only, YYYY-MM, non-ISO);
   - identitas: id ada dan unik, nomor bisnis ganda dibandingkan dengan indeks AKTUAL dan yang dideklarasikan;
   - tenancy: org_id/tenant_id hilang atau tidak dikenal;
   - referensi: setiap *_id menunjuk ke dokumen yang ada, termasuk rujukan polimorfik (entity_type/entity_id); ada rujukan lintas tenant?
4. Cek domain (checks_db.py): keseimbangan buku besar, subledger vs GL, entitas inti ↔ status turunannya, telepon/email setelah normalisasi, drift denormalisasi, enum di luar kamus, dan duplikasi bisnis (misalnya komisi ganda).
5. Validator bawaan aplikasi, bila ada; uji round-trip ekspor → impor tanpa edit (harus 0 perubahan).
6. Eksperimen kecil untuk membuktikan AKIBAT temuan berat yang Anda lihat (maksimal 6).
7. Seed ulang bersih tanpa alur API, untuk memisahkan anomali bawaan seed dari anomali yang ditulis lewat API.

Tulis jujur batasannya:
- koleksi kosong hanya bisa dinilai dari kode;
- hasil "sehat" di seed kecil jalur normal TIDAK membantah masalah konkurensi atau jalur langka.

Keluaran {{KERJA}}/putaran1/B-profil-empiris.md: metode, cakupan data (koleksi berisi/kosong, jumlah dokumen), temuan B-xx, hasil eksperimen, dan hal yang sehat.

[[ATURAN]]  (DB: audit_profil)

Balasan akhir: cakupan, jumlah temuan per severity, eksperimen yang membuktikan sesuatu, path laporan.
```

---

## Prompt 4: fitur rencana/prototipe (putaran 1)

```text
Tugas: audit SKEMA DATA fitur yang belum dibangun sungguhan pada {{PROYEK}}: {{FITUR_RENCANA}} (spek, rencana, prototipe frontend/fixture). Nilai severity untuk SAAT FITUR DIBANGUN SUNGGUHAN, bukan untuk demo.

Langkah:
- Baca spek, rencana, seluruh state/fixture/API tiruan prototipe, dan layar yang membaca state.
- Baca modul backend yang kelak menjadi sumber datanya.
- Periksa rujukan silang antar-fixture dengan skrip atas SALINAN fixture di {{KERJA}}/prototipe/, bukan di repo.

Bagian 1, konsistensi internal model prototipe:
- kunci kepemilikan (tenant/kawasan/unit/rumah tangga) di setiap entitas;
- rujukan lewat id, bukan nama;
- status atau pelunasan yang ditentukan klien, dan nominal dari klien;
- nilai turunan yang disimpan;
- konvensi uang/tanggal/zona;
- enum tidak selaras antara fixture, API, dan layar;
- pembangkitan id;
- sinkron state (last-writer-wins);
- kredensial/PIN/kode polos;
- bentuk store yang menjadi kontrak API de facto.

Bagian 2, kecocokan dengan sistem yang ada:
- entitas mana yang dipakai ulang, diperluas, atau baru;
- di mana prototipe bertentangan dengan prinsip backend (misalnya "bukti bayar = klaim, bukan pelunasan");
- identitas pengguna vs pelanggan, agar data KYC tidak bocor;
- tenancy.

Bagian 3: usulan skema target bertahap (MVP/P1/P2) dan daftar keputusan pemilik.

Keluaran {{KERJA}}/putaran1/C-fitur-rencana.md: peta entitas prototipe, temuan C-xx, skema target, keputusan.

[[ATURAN]]  (DB: tidak perlu)

Balasan akhir: jumlah per severity, 5 temuan teratas, path laporan.
```

---

## Prompt 5: konsolidasi putaran 1

```text
Tugas: GABUNGKAN laporan audit putaran 1 {{PROYEK}} di {{KERJA}}/putaran1/ (A-*.md, B-profil-empiris.md, C-fitur-rencana.md), beserta inventaris {{KERJA}}/inventaris/ bila ada, menjadi satu laporan.

Isi wajib:
1. Ringkasan eksekutif untuk pemilik (≤1 halaman).
2. Cakupan dan metode per laporan, serta batasannya.
3. Register temuan gabungan E-xx, dideduplikasi, dengan severity dan ID asal.
4. VERIFIKASI ULANG SETIAP temuan Kritis dan Tinggi langsung di kode HEAD (baca-saja), dengan kolom Verifikasi (terverifikasi / dibuktikan eksperimen / dugaan). Jangan menaikkan dugaan menjadi fakta.
5. Akar masalah awal AM-x yang menjelaskan kelompok temuan.
6. Peta jalan P0/P1/P2, masing-masing dengan kebutuhan perbaikan data dan cara verifikasi.
7. Keputusan pemilik K-xx beserta rekomendasi.
8. Bagian terpisah untuk fitur rencana (temuan C).
9. Matriks cakupan terisi (dari inventaris): sel yang kosong harus diberi alasan.
10. Tautan relatif ke laporan rinci yang akan ditaruh di {{KELUARAN}}/rincian/.

Rekonsiliasi konflik antar-laporan dengan bukti, dan jelaskan resolusinya. Tidak ada rahasia: scan keluaran Anda sendiri untuk literal OTP 6 digit, kata sandi, token, email, dan nama pribadi.

Keluaran: {{KERJA}}/putaran1/{{TANGGAL}}-audit-data.md.

[[ATURAN]]  (DB: tidak perlu)

Balasan akhir: jumlah per severity, daftar P0, konflik yang diselesaikan, apa yang tidak bisa diverifikasi.
```

---

## Prompt 6: R1, akar masalah dan standar (putaran 2)

```text
Tugas: audit PUTARAN 2 pada {{PROYEK}} ({{STACK}}). Sudut Anda: AKAR MASALAH sedalam mungkin dan KESENJANGAN TERHADAP STANDAR untuk integritas data. Pemilik tidak mau hanya verifikasi akibat; ia mau sebab dan "bagaimana seharusnya menurut standar".

Baca dulu laporan putaran 1: {{KELUARAN}}/{{LAPORAN_P1}} (E-xx, AM-x) dan rinciannya.

Sudut subagen lain, jangan dikerjakan: relasi/mesin status (R2), keamanan (R3), eksperimen non-happy (R4), fitur rencana (R5).

1. Rantai sebab ("5 whys"/Ishikawa) untuk setiap AM-x dan akar baru, dari TEKNIS ke DESAIN ke PROSES/ORGANISASI. Gunakan arkeologi git:
   - `git log -S'<identifier>'`, `git log --follow`, dan `git blame` pada baris kunci, untuk menentukan KAPAN dan BAGAIMANA tiap kelas masalah masuk;
   - pola berkas per fase;
   - jalur legacy yang dibiarkan hidup;
   - perbaikan yang hanya lokal;
   - ada atau tidaknya ADR, CI, uji paralel, uji dua tenant, dan constraint di DB;
   - mode DB di deploy (standalone vs replica set/level isolasi).
2. Kuantifikasi (pakai {{KERJA}}/inventaris bila ada):
   - % situs tulis yang memakai dict tangan;
   - jumlah validator/constraint DB;
   - % transisi status ber-CAS/version;
   - jumlah literal status per field;
   - jumlah penulis per field kritis;
   - % koleksi uang/legal dengan indeks unik bisnis;
   - jumlah transaksi DB.
3. Riset standar dengan SUMBER PRIMER (URL):
   - dokumentasi resmi DB: validasi skema, indeks unik/parsial, transaksi dan prasyaratnya, write/read concern atau isolation level, retryable writes, change streams/CDC, PITR;
   - idempotensi (desain Idempotency-Key Stripe, draf IETF "The Idempotency-Key HTTP Header Field");
   - transactional outbox/inbox;
   - optimistic concurrency;
   - buku besar append-only, koreksi lewat reversal, penutupan periode;
   - invarian double-entry;
   - standar akuntansi/pajak/arsip terkait: {{REGULASI}};
   - konvensi waktu (instant UTC + tanggal bisnis lokal, ISO 8601);
   - uang sebagai integer/decimal;
   - dimensi mutu data (ISO 8000/DAMA-DMBOK).
4. Matriks kesenjangan: standar → kondisi sekarang (bukti berkas:baris) → gap → risiko → E-xx yang dijelaskan → target konkret untuk codebase ini.
5. Kematangan 0–4 per area (minimal: skema, keunikan, idempotensi, konkurensi, transaksi, buku besar, waktu, uang, tenancy, retensi, audit trail, backup, observabilitas, proses/CI): sekarang vs target 12 bulan.
6. Arsitektur target lapisan data dan strategi migrasi aman untuk data yang sudah ada (validator mode warn dulu, laporan pelanggaran, backfill, dual-write, baru ditegakkan), plus keputusan baru untuk pemilik.

Temuan baru diberi ID R1-xx dan ditautkan ke E-xx. Akar baru diberi ID AM-(lanjutan).

Keluaran: {{KERJA}}/putaran2/R1-akar-standar.md, dengan daftar sumber.

[[ATURAN]]  (DB: tidak perlu)

Balasan akhir: 5 akar terdalam (satu baris masing-masing, teknis→proses), ringkasan kematangan, 5 gap terbesar, path.
```

---

## Prompt 7: R2, relasi dan siklus hidup (putaran 2)

```text
Tugas: audit PUTARAN 2 pada {{PROYEK}} ({{STACK}}). Sudut Anda: RELASI antar-data dan SIKLUS HIDUP (mesin status). Baca dulu laporan putaran 1 {{KELUARAN}}/{{LAPORAN_P1}}.

Sudut subagen lain: akar/standar integritas (R1), keamanan (R3), eksperimen non-happy (R4), fitur rencana (R5).

1. Rekonstruksi model ER AKTUAL dari kode, bukan dari niat, untuk domain inti. Untuk setiap relasi:
   - kardinalitas;
   - sisi yang memegang referensi;
   - apakah keberadaan target dicek saat tulis;
   - apa yang terjadi saat hapus/batal (cascade/restrict/yatim/soft-delete);
   - salinan denormalisasi dan apakah sinkron.
   Bandingkan registri relasi yang dipercaya kode (REF_MAP, daftar purge/force-delete, FK di SQL) dengan apa yang benar-benar dilakukan penulisan.
2. Rekonstruksi mesin status AKTUAL untuk entitas inti: semua nilai yang ditulis, siapa penulisnya, dan transisi nyata. Cari:
   - status ilegal, tak terjangkau, atau ambigu;
   - transisi dengan banyak penulis;
   - satu field yang menyandikan beberapa dimensi;
   - entitas yang sudah batal tetapi masih bisa "hidup lagi" lewat pintu samping.
3. Riset model IDEAL (sumber primer, URL):
   - alur bisnis dan dokumen hukum domain beserta prasyaratnya: {{REGULASI}};
   - kebijakan pembatalan/refund;
   - kapan pendapatan diakui;
   - referensi desain domain: agregat DDD, bounded context, invarian agregat, referential actions.
4. Keluaran:
   (a) diagram Mermaid ER aktual vs ideal (inti saja, mudah dibaca);
   (b) stateDiagram aktual vs ideal untuk entitas inti;
   (c) tabel cacat R2-xx (severity, bukti, akibat, AKAR, aturan ideal, tautan E-xx);
   (d) DAFTAR INVARIAN LINTAS ENTITAS yang wajib ditegakkan (contoh pola: "paling banyak satu transaksi aktif per objek", "entitas batal tidak menerima langkah lanjutan/pembayaran/pengakuan pendapatan", "jurnal terposting tidak bisa diubah"). Untuk setiap invarian: di mana ditegakkan sekarang (atau tidak), dan di mana seharusnya (constraint DB / layanan agregat / rekonsiliasi berkala).
   Ketidaksesuaian dengan regulasi ditandai "perlu dikonfirmasi ke konsultan hukum".

Keluaran: {{KERJA}}/putaran2/R2-relasi-siklus-hidup.md, dengan sumber.

[[ATURAN]]  (DB: tidak perlu; boleh skrip baca-saja)

Balasan akhir: jumlah per severity, 5 cacat teratas, 5 invarian terpenting yang belum ditegakkan, path.
```

---

## Prompt 8: R3, keamanan data (putaran 2)

```text
Tugas: audit KEAMANAN lapisan data {{PROYEK}} ({{STACK}}). Ini audit defensif atas kode milik pemilik sendiri dan atas permintaannya. Baca dulu bagian keamanan laporan putaran 1 {{KELUARAN}}/{{LAPORAN_P1}}.

Sudut subagen lain: akar/standar integritas (R1), relasi (R2), non-happy (R4), fitur rencana (R5).

Kerangka (rujuk dan beri URL):
- OWASP API Security Top 10 2023 (API1 BOLA, API3 BOPLA/mass assignment, API4, API5 BFLA, API8);
- OWASP ASVS (bab akses, validasi, proteksi data, logging);
- OWASP NoSQL/SQL injection;
- OWASP Multi-tenant Security Cheat Sheet;
- OWASP Logging Cheat Sheet;
- regulasi data pribadi: {{REGULASI}} (misalnya UU PDP 27/2022: dasar pemrosesan, minimisasi, data spesifik, retensi, notifikasi kebocoran 3×24 jam, hak subjek).

Periksa secara sistematis. Nyatakan sampel Anda (berapa router/route dari total; pakai {{KERJA}}/inventaris/routes.json bila ada).
1. Isolasi tenant:
   - tenant diambil dari token atau dari request?
   - query tanpa tenant;
   - lookup by-id yang mengabaikan tenant;
   - portal/akun eksternal;
   - alat AI/integrasi yang memakai token pengguna;
   - ekspor, backup/restore.
2. Otorisasi objek dan properti:
   - scope RBAC;
   - endpoint by-id yang melompati scope;
   - field berlebih di respons (KTP/NIK, NPWP, rekening, hash sandi);
   - mass assignment: body/dict langsung ke $set/UPDATE/insert tanpa whitelist;
   - siapa yang boleh mengubah peran/izin, termasuk izin global.
3. Injeksi: nilai pengguna yang mencapai filter sebagai dict/operator, regex tanpa escape, sort/proyeksi dari input, raw SQL.
4. Rahasia dan autentikasi:
   - nilai bawaan/fallback di kode, env contoh, dan seed;
   - OTP: generator (CSPRNG?), hash, batas percobaan, kedaluwarsa, sekali-pakai, kode ikut terkirim di respons;
   - JWT: rahasia, masa berlaku, pencabutan saat logout/ganti sandi;
   - kredensial di riwayat git: laporkan HASH COMMIT saja, jangan pernah nilainya;
   - enkripsi rahasia tersimpan dan manajemen kunci.
5. Siklus hidup PII:
   - koleksi mana yang memegang data pribadi/keuangan;
   - enkripsi/masking, termasuk di log (misalnya OTP/PII di log pesan);
   - retensi/penghapusan;
   - isi dan akses ekspor/backup;
   - akses berkas (MIME, HTML/SVG inline = stored XSS, link berbagi yang bisa ditebak/tanpa kedaluwarsa);
   - data apa yang dikirim ke LLM atau pihak ketiga.
6. Jejak audit: ada atau tidak, append-only/tamper-evident, cakupan perubahan uang/legal, bisa dihapus lewat restore/force-delete atau tidak.
7. Batas penyalahgunaan: limit tanpa batas, ekspor/impor besar, rate limit login/OTP, CORS.

BUKTIKAN secara dinamis bila murah dan aman:
- boot aplikasi in-process ({{CARA_BOOT}}) di DB audit_keamanan, seed DUA tenant;
- coba baca/ubah lintas tenant, eskalasi peran, mass assignment, injeksi, brute-force OTP, restore lintas tenant;
- simpan skrip di {{KERJA}}/keamanan/ dalam bentuk yang mudah dibalik menjadi tes regresi (ekspektasi 403/404/429).

Setiap temuan R3-xx berisi:
- severity dengan alasan mirip CVSS;
- rujukan standar;
- bukti (+ bukti dinamis);
- akibat;
- AKAR (teknis → desain → proses);
- kontrol ideal;
- perbaikan konkret.
Bila severity bergantung pada topologi produksi (satu DB per tenant vs multi-tenant satu DB), tulis kedua skenario.

Keluaran: {{KERJA}}/putaran2/R3-keamanan-data.md, dengan sumber.

[[ATURAN]]  (DB: audit_keamanan)

Balasan akhir: jumlah per severity, 5 temuan teratas, apa yang terbukti dinamis, path.
```

---

## Prompt 9: R4, eksperimen jalur tidak bahagia (putaran 2)

```text
Tugas: buktikan perilaku {{PROYEK}} ({{STACK}}) di JALUR TIDAK BAHAGIA secara EMPIRIS, lalu jelaskan akar masalah dan kontrol ideal. Baca dulu laporan putaran 1 {{KELUARAN}}/{{LAPORAN_P1}}, terutama temuan konkurensi/idempotensi yang baru terbukti statis atau berlabel "dugaan".

Setup: boot in-process ({{CARA_BOOT}}) di DB audit_nonhappy, lalu jalankan endpoint sungguhan. Skrip di {{KERJA}}/nonhappy/.

Format setiap eksperimen: hipotesis → setup → aksi → hasil teramati → vonis. Dahulukan alur uang dan legal.
1. Konkurensi/klik ganda: kirim N permintaan identik dengan asyncio.gather (atau thread/k6) untuk:
   - pembuatan pembayaran/kuitansi;
   - penomoran dokumen;
   - posting jurnal dari event yang sama;
   - persetujuan dan pembayaran AP/komisi/fee;
   - pemesanan objek yang sama oleh dua pembeli;
   - konversi status.
   Amati duplikat, lost update, double posting, dan double booking.
2. Retry/redelivery:
   - replay webhook yang sama dua kali (berurutan dan bersamaan);
   - retry POST uang setelah timeout;
   - apakah header Idempotency-Key dihormati?
3. Gagal di tengah alur: monkeypatch satu fungsi di alur multi-tulis supaya melempar error setelah tulis pertama. Periksa data setengah jadi, kompensasi, dan apakah retry aman.
4. Scheduler/sweeper: jalankan job yang sama dua kali bersamaan. Periksa di konfigurasi deploy berapa proses yang menjalankan scheduler.
5. Batas:
   - tanggal bisnis di 23:30 dan 00:30 waktu lokal pada tanggal 1, vs kunci periode, laporan bulanan, dan nomor dokumen;
   - akhir bulan dan kabisat;
   - nol/negatif/sangat besar;
   - pembulatan persentase pajak;
   - bayar lebih dan bayar melebihi sisa;
   - unicode/spasi/format telepon.
6. Rantai pembalikan:
   - batal setelah bayar sebagian dan setelah tiap tahap legal;
   - void dokumen yang sudah dialokasikan;
   - reversal di periode tertutup;
   - hapus master yang punya anak.
7. Impor/ekspor: duplikat, tipe salah, gagal sebagian, round-trip tanpa edit.
8. Deteksi: setelah semua kerusakan, jalankan rekonsiliasi/pemeriksa bawaan aplikasi. Kerusakan mana yang tertangkap dan mana yang tidak (sebutkan nilainya)?

Untuk setiap mode kegagalan:
- severity;
- kemungkinan di produksi (perhitungkan jumlah worker, klik ganda, kebijakan redelivery penyedia yang memang mengirim ulang);
- deteksi;
- akibat;
- AKAR (teknis → desain → proses);
- kontrol IDEAL dengan URL (dokumentasi transaksi/retryable writes/indeks unik DB, Idempotency-Key, outbox, optimistic concurrency, semantik retry webhook penyedia, praktik reversal akuntansi);
- perbaikan konkret.

Sajikan tabel FMEA (mode, sebab, akibat, S/O/D 1–10, RPN, kontrol sekarang, kontrol ideal) + detail per eksperimen. ID R4-xx; tautkan ke E-xx dan nyatakan yang TERBUKTI dan yang TERBANTAH. Laporkan juga kontrol yang ternyata bekerja.

Keluaran: {{KERJA}}/putaran2/R4-non-happy-path.md, plus bagian "cara mengulang".

[[ATURAN]]  (DB: audit_nonhappy)

Balasan akhir: jumlah eksperimen, terbukti/terbantah, 5 mode gagal ber-RPN tertinggi, path.
```

---

## Prompt 10: R5, desain ideal fitur rencana (putaran 2)

```text
Tugas: rancang versi IDEAL skema data dan aturan untuk fitur yang belum dibangun pada {{PROYEK}}: {{FITUR_RENCANA}}, SEBELUM dibangun, supaya kesalahan sistem lama tidak terulang. Kesalahan lama yang dimaksud: tanpa skema DB, banyak penulis per status, tanpa idempotensi, tenant tidak sentral, uang di luar buku, waktu UTC tanpa tanggal bisnis.

Baca dulu laporan fitur rencana putaran 1 ({{KELUARAN}}/rincian/C-*.md) dan ringkasan putaran 1.

1. Riset regulasi dan standar dengan sumber primer (peraturan.bpk.go.id, JDIH, situs regulator), khususnya regulasi yang MENGUBAH MODEL DATA: {{REGULASI}}. Contoh untuk aplikasi kawasan/penghuni:
   - aturan BI tentang uang elektronik/PJP (dompet/top-up/poin), QRIS, BI-SNAP;
   - pengelolaan kawasan dan iuran (siapa berhak menarik, akuntabilitas, serah terima PSU);
   - PDP untuk CCTV, log tamu, data anak, dan persetujuan;
   - pajak sebatas yang menentukan field.
   Bila tidak pasti, tulis "perlu dikonfirmasi ke konsultan hukum/pajak". Sumber sekunder (berita/blog) ditandai sekunder.
2. Model data ideal:
   - hierarki lingkup;
   - identitas/kepemilikan/keanggotaan dengan masa berlaku dan persetujuan;
   - arus uang di buku terpisah (double-entry, append-only, koreksi lewat reversal);
   - Mermaid ER ideal;
   - stateDiagram untuk entitas berstatus.
3. Jalur tidak bahagia sejak desain:
   - callback pembayaran hilang/ganda/terlambat;
   - kedaluwarsa;
   - bayar kurang/lebih;
   - refund/chargeback;
   - sinkron perangkat offline;
   - pembatalan hulu setelah data turunan terbentuk;
   - jual ulang/waris;
   - akun diambil alih/HP hilang;
   - duplikat orang;
   - batas periode/zona.
   Untuk setiap kasus: perilaku ideal dan data yang dibutuhkan.
4. Desain keamanan:
   - authZ per peran;
   - risiko BOLA pada API berlingkup;
   - minimisasi PII per audiens;
   - log akses data sensitif;
   - batas penyalahgunaan;
   - OTP/sesi/perangkat.
5. Akar masalah di proses prototipe/spek, dan persyaratan yang wajib masuk spek: schema-first, kriteria penerimaan, uji kontrak.
6. Target konkret MVP:
   - koleksi/tabel dengan field, tipe, indeks unik (termasuk parsial), dan validator;
   - daftar INVARIAN dengan penegaknya;
   - tabel PENULIS TUNGGAL per status (modul mana, transisi sah, pemicu; semua transisi berupa compare-and-set);
   - aturan otorisasi API;
   - urutan bangun;
   - di luar MVP;
   - keputusan pemilik dengan rekomendasi dan alasan regulasi.

ID R5-xx, ditautkan ke temuan C-xx.

Keluaran: {{KERJA}}/putaran2/R5-fitur-ideal.md, dengan sumber.

[[ATURAN]]  (DB: tidak perlu)

Balasan akhir: 5 risiko desain teratas, regulasi yang mengubah model data, keputusan pemilik teratas dengan rekomendasi, path.
```

---

## Prompt 11: verifikasi adversarial (tambahan)

```text
Tugas: Anda VERIFIKATOR ADVERSARIAL. Tujuan Anda MEMBANTAH temuan, bukan mengonfirmasinya. Input: daftar temuan Kritis dan Tinggi di {{KERJA}}/putaran1/*.md dan {{KERJA}}/putaran2/*.md (gunakan ID aslinya).

Untuk SETIAP temuan:
1. Baca bukti yang dikutip pada commit HEAD.
2. Cari alasan temuan itu SALAH atau terlalu luas:
   - penahan di lapisan lain (middleware, dependensi, indeks yang dibuat di tempat lain, validasi frontend yang juga ada di backend);
   - jalur kode yang membuat kondisi mustahil;
   - konfigurasi produksi yang meniadakan risiko;
   - salah baca nama field;
   - eksperimen yang salah setup.
3. Bila ada skrip eksperimen, jalankan ulang di DB audit_verifikasi. Coba juga variasi: urutan berbeda, peran berbeda, tenant kedua.
4. Beri vonis:
   - DIKONFIRMASI (bukti Anda sendiri);
   - DIPERSEMPIT (berlaku hanya bila <syarat>);
   - DIBANTAH (bukti yang membantah);
   - TIDAK BISA DIVERIFIKASI (alasan).
5. Bila severity tampak salah kalibrasi menurut rubrik, usulkan severity baru beserta alasannya.

Jangan menambah temuan baru. Bila menemukan masalah baru secara kebetulan, catat di lampiran "temuan sampingan" tanpa severity.

Keluaran: {{KERJA}}/verifikasi/verifikasi-adversarial.md, berupa tabel (ID, vonis, bukti, syarat, usulan severity) + ringkasan.

[[ATURAN]]  (DB: audit_verifikasi)

Balasan akhir: jumlah per vonis, daftar yang dibantah/dipersempit, path.
```

---

## Prompt 12: kueri agregat produksi baca-saja (dijalankan pemilik/DBA)

```text
Tugas: susun SKRIP KUERI AGREGAT BACA-SAJA untuk mengukur besarnya kerusakan nyata di produksi {{PROYEK}} ({{STACK}}), berdasarkan temuan di {{KERJA}}/putaran1 dan {{KERJA}}/putaran2. Anda TIDAK menjalankannya ke produksi. Pemilik/DBA yang menjalankannya di snapshot atau read replica dengan user berhak baca-saja.

Syarat skrip:
- Hanya agregat: count, sum, dan distribusi. Jangan mengambil dokumen atau baris berisi data pribadi. Bila contoh benar-benar perlu, ambil maksimal 5 id internal saja, tanpa nama/NIK/telepon/email.
- Satu kueri per temuan yang bisa diukur, dengan ID temuan sebagai label. Contoh: nomor dokumen kembar, source_event jurnal kembar, entitas batal yang punya langkah lanjutan/pengakuan pendapatan, dokumen tanpa tenant, distribusi format tanggal, saldo subledger vs GL, alokasi > total, transaksi ganda dalam selang <5 detik dengan nominal sama.
- Sertakan perkiraan biaya kueri (pakai indeks atau scan penuh) dan sarankan jalankan di luar jam sibuk.
- Keluaran skrip berbentuk JSON {id_temuan: {jumlah, nominal_rupiah?, catatan}} yang bisa saya tempel kembali untuk dianalisis.
- Uji skrip di DB audit lokal (audit_kueri) agar sintaksnya benar, lalu drop DB itu.

Keluaran: {{KERJA}}/produksi/kueri-dampak.(js|sql|py) + {{KERJA}}/produksi/README.md berisi cara menjalankan, user baca-saja, dan cara mengirim hasil.

[[ATURAN]]  (DB: audit_kueri)

Balasan akhir: jumlah kueri, temuan yang tidak bisa diukur dan alasannya, path.
```

---

## Prompt 13: konsolidasi akhir (putaran 2)

```text
Tugas: GABUNGKAN audit putaran 2 {{PROYEK}} menjadi SATU laporan dalam bahasa {{BAHASA}}, untuk pemilik (bukan database engineer) dan engineer.

Input (baca semua):
- laporan putaran 1 {{KELUARAN}}/{{LAPORAN_P1}} beserta rinciannya;
- {{KERJA}}/putaran2/R1..R5;
- {{KERJA}}/verifikasi/verifikasi-adversarial.md;
- hasil kueri produksi bila ada.

Struktur:
1. Ringkasan eksekutif (≤1 halaman):
   - apa yang ditambahkan putaran 2;
   - yang paling mendesak;
   - vonis terhadap standar (kematangan sekarang vs target);
   - daftar jujur yang terbantah/menyempit/masih dugaan.
2. Peta sebab-akibat: proses → desain → teknis → temuan. Gabungkan AM-x putaran 1, akar R1, dan akar keamanan R3 menjadi satu hierarki tanpa duplikat; ID asal tetap ada. Mermaid flowchart bila tetap terbaca.
3. Penilaian terhadap standar: matriks gap ringkas + tabel kematangan.
4. Relasi dan siklus hidup: kesimpulan ER/status utama (pakai ulang diagram R2, jangan mengarang baru) + daftar invarian lintas entitas (ditegakkan sekarang vs seharusnya).
5. Keamanan: tabel temuan dideduplikasi (severity, standar, status bukti, perbaikan). Satu masalah yang muncul di beberapa laporan digabung dengan semua ID asal.
6. Jalur tidak bahagia: FMEA top ±12 berdasar RPN + status SETIAP temuan putaran 1 yang tersentuh (terbukti / dipersempit / tidak terbukti / belum diuji).
7. Fitur rencana: kesimpulan desain ideal, regulasi yang mengubah model data, dan apa yang wajib masuk spek sebelum dibangun.
8. Peta jalan terpadu P0/P1/P2 dengan DEPENDENSI (misalnya platform transaksi dulu sebelum transaksi; perbaiki data dulu sebelum indeks unik), kebutuhan perbaikan data, dan CARA MEMVERIFIKASI setiap langkah (tes yang wajib ada: konkurensi, lintas tenant, injeksi kegagalan, rekonsiliasi). Jelaskan di mana putaran 2 mengubah prioritas putaran 1.
9. Keputusan pemilik: digabung dan dideduplikasi, dengan rekomendasi dan alasan. Butir hukum/pajak ditandai "perlu dikonfirmasi ke konsultan".
10. Lampiran: tabel silang ID (ID gabungan → ID asal), daftar sumber (sumber sekunder ditandai "perlu dikonfirmasi"), tautan relatif ke laporan rinci di {{KELUARAN}}/rincian/putaran2/.

Aturan mutu:
- Deduplikasi dan rekonsiliasi; konflik dijelaskan dengan bukti.
- VERIFIKASI ULANG di kode HEAD setiap temuan yang Anda nilai Kritis, ditambah sampel Tinggi. Pakai kode verifikasi: TK (terverifikasi di kode oleh Anda), DE (dibuktikan eksperimen), ST (bukti statis sumber, tidak diverifikasi ulang), DG (dugaan). Jangan menaikkan DG menjadi fakta. Hormati vonis verifikator adversarial.
- ID gabungan baru: L-xx (sistem), S-xx (keamanan), H-xx (fitur rencana), KP-xx (keputusan).
- Presisi, berkas:baris, tanpa basa-basi. Target 600–1000 baris.
- Tidak ada rahasia: scan keluaran Anda untuk literal OTP 6 digit, kata sandi, token, email, nama pribadi.

Keluaran: {{KERJA}}/putaran2/{{TANGGAL}}-audit-data-lanjutan.md.

[[ATURAN]]  (DB: tidak perlu)

Balasan akhir: jumlah temuan gabungan per severity per register, daftar P0, konflik yang diselesaikan, apa yang tidak bisa diverifikasi, path.
```

---

## Lampiran: prompt tindak lanjut (setelah audit)

### T1. Ubah probe dan eksperimen menjadi tes regresi

```text
Ubah skrip probe keamanan ({{KERJA}}/keamanan/) dan eksperimen non-happy ({{KERJA}}/nonhappy/) menjadi tes otomatis di repo {{REPO}}, dengan EKSPEKTASI TERBALIK:
- akses lintas tenant → 403/404;
- brute-force → 429;
- N permintaan identik → tepat 1 efek (1 dokumen, 1 jurnal, 1 pembayaran keluar), sisanya 409 atau respons idempoten yang sama;
- gagal di tengah alur → tidak ada data setengah jadi;
- round-trip ekspor-impor → 0 perubahan.

Bangkitkan tes lintas tenant OTOMATIS untuk setiap route ber-path-param (dari OpenAPI/routes). Tes yang saat ini gagal karena bug belum diperbaiki ditandai xfail(strict=True) dengan ID temuan, sehingga begitu diperbaiki tes itu wajib dilepas tandanya. Jangan menonaktifkan atau melewati tes lain.
```

### T2. Gerbang CI agar masalah yang sama tidak muncul lagi

```text
Buat gerbang otomatis di {{REPO}} (CI + pre-commit) yang gagal bila:
(1) router/handler mengakses DB langsung, bukan lewat repository berlingkup tenant;
(2) field status ditulis di luar modul penulis tunggalnya;
(3) koleksi/tabel baru tanpa skema/validator dan tanpa indeks unik bisnis yang terdaftar;
(4) os.environ.get/getenv untuk rahasia memakai nilai bawaan, atau `random` dipakai untuk OTP/token/kode;
(5) body request dipakai langsung di $set/UPDATE;
(6) endpoint uang tanpa Idempotency-Key dan tanpa tes konkurensi;
(7) ada rahasia di diff atau riwayat (gitleaks);
(8) dependensi rentan (pip-audit/npm audit).

Pelanggaran yang SUDAH ADA dicatat sebagai baseline yang hanya boleh berkurang (ratchet), jadi kode lama tidak langsung gagal tetapi tidak boleh bertambah. Tulis aturan yang sama dalam bahasa manusia di AGENTS.md/CLAUDE.md agar agen AI dan developer mengikutinya.
```
