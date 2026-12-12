# Metodologi audit skema data, relasi, keamanan, dan jalur tidak bahagia

Dokumen ini menjelaskan cara audit data Estora (Desember 2026) dijalankan, lalu menambahkan langkah-langkah agar audit berikutnya lebih rinci dan lebih pasti. Isinya sengaja dibuat **tidak bergantung pada proyek**, sehingga bisa dipakai di proyek lain dengan stack apa pun (MongoDB, PostgreSQL/MySQL, dan sebagainya).

Prompt siap pakai untuk setiap langkah ada di [`prompt-audit-data.md`](prompt-audit-data.md).

Contoh hasil nyata dari metode ini:

- Putaran 1: [`../2026-12-12-audit-skema-data.md`](../2026-12-12-audit-skema-data.md)
- Putaran 2: [`../2026-12-12-audit-skema-lanjutan.md`](../2026-12-12-audit-skema-lanjutan.md)

---

## 1. Gambaran singkat

Audit dijalankan dalam **dua putaran** dengan pertanyaan yang berbeda.

| Putaran | Pertanyaan | Hasil di Estora |
|---|---|---|
| **1. Gejala** | Apa yang salah di skema dan data, dan apa akibatnya? | 50 temuan sistem eksisting, 33 temuan prototipe, 9 akar masalah awal |
| **2. Sebab dan standar** | Mengapa itu terjadi, bagaimana seharusnya menurut standar, bagaimana relasi dan keamanannya, dan apa yang terjadi bila sesuatu tidak berjalan mulus? | 127 temuan sumber, dideduplikasi menjadi 66 temuan baru, 14 temuan putaran 1 terbukti eksperimen, dan 3 terbantah atau menyempit |

Setiap putaran memakai beberapa **subagen paralel**. Masing-masing memegang satu sudut pandang dan menulis laporan sendiri. Sesudah itu **satu subagen penggabung** menyatukan, mendeduplikasi, dan memverifikasi ulang laporan-laporan tersebut.

Orkestrator (sesi utama) tidak ikut mengaudit. Tugasnya:

- menyiapkan lingkungan;
- menulis brief setiap subagen;
- melakukan *spot-check* independen;
- memindai rahasia di laporan;
- memasukkan hasil ke repo.

```mermaid
flowchart TD
  F0["Fase 0: persiapan<br/>(lingkungan, DB uji, aturan keselamatan, skema ID)"]
  subgraph P1["Putaran 1: gejala (paralel)"]
    A1["A1 statis domain 1"]
    A2["A2 statis domain 2"]
    B["B profil empiris"]
    C["C fitur rencana/prototipe"]
  end
  K1["Konsolidasi 1<br/>(dedup, verifikasi Kritis/Tinggi, akar awal, peta jalan)"]
  subgraph P2["Putaran 2: sebab dan standar (paralel)"]
    R1["R1 akar masalah + standar"]
    R2["R2 relasi + siklus hidup"]
    R3["R3 keamanan data"]
    R4["R4 eksperimen jalur tidak bahagia"]
    R5["R5 desain ideal fitur rencana"]
  end
  V["Verifikasi adversarial<br/>(tambahan, §7.3)"]
  K2["Konsolidasi 2<br/>(peta sebab-akibat, matriks standar, peta jalan terpadu, keputusan pemilik)"]
  T["Tindak lanjut<br/>(probe jadi tes regresi, gerbang CI, audit ulang berkala)"]
  F0 --> P1 --> K1 --> P2 --> V --> K2 --> T
```

### Mengapa dua putaran

Putaran pertama selalu cenderung melaporkan **akibat**, misalnya "nomor dokumen bisa kembar". Bila perbaikan berhenti di sini, hasilnya tambalan per gejala, dan gejala yang sama muncul lagi di modul lain.

Putaran kedua memaksa setiap temuan ditarik sampai **tiga lapis sebab**:

| Lapis | Contoh di Estora |
|---|---|
| **Teknis** | Tidak ada indeks unik |
| **Desain** | Keunikan dianggap tugas kode aplikasi, bukan constraint database |
| **Proses** | Tidak ada gerbang CI yang memeriksa indeks, dan fitur diterima lewat uji jalur normal di data satu tenant |

Selain itu, setiap lapis **dibandingkan dengan standar**, bukan hanya dengan pertanyaan "apakah jalan". Inilah yang membuat perbaikannya bersifat struktural.

---

## 2. Prinsip yang dipegang sepanjang audit

1. **Bukti atau "dugaan".** Setiap temuan wajib membawa bukti `berkas:baris` pada commit tertentu, atau hasil eksperimen yang bisa diulang. Yang belum terbukti penuh diberi label **dugaan** dan tidak boleh dinaikkan menjadi fakta oleh penggabung.
2. **Kode yang benar-benar menulis adalah sumber kebenaran.** Dokumentasi, model, dan spek dianggap *niat*. Yang dinilai adalah apa yang ditulis ke database dan apa yang dibaca kembali. Selisih keduanya sendiri merupakan temuan.
3. **Constraint yang hanya dijaga kode aplikasi dianggap tidak dijaga.** Keunikan, idempotensi, keseimbangan jurnal, dan transisi status dianggap aman hanya bila dijamin oleh database (indeks unik, validator, transaksi) atau oleh satu modul penulis dengan *compare-and-set*.
4. **Baca-saja terhadap repo dan produksi.** Subagen tidak mengedit repo, tidak melakukan git yang mengubah state, dan tidak menyentuh database selain database uji sekali-pakai miliknya sendiri, yang di-*drop* di akhir.
5. **Satu subagen, satu sudut.** Sudut yang tidak tumpang-tindih menghasilkan laporan yang lebih dalam. Tumpang-tindih yang tersisa diselesaikan penggabung, dan konflik antar-laporan dijelaskan, bukan dipilih diam-diam.
6. **Bangun di atas putaran sebelumnya.** Putaran 2 membaca laporan putaran 1 dan memakai ID-nya. Temuan baru diberi ID baru yang ditautkan ke ID lama. Temuan lama yang terbantah **harus dilaporkan** juga, karena kejujuran sama pentingnya dengan temuan.
7. **Standar dengan sumber primer.** Klaim "seharusnya" wajib merujuk ke dokumentasi resmi, standar (OWASP, ISO, IETF, PSAK/IFRS), atau teks peraturan. Sumber sekunder seperti berita atau blog ditandai sebagai sekunder dan "perlu dikonfirmasi".
8. **Tanpa rahasia di laporan.** Nilai OTP, kata sandi, token, dan kunci tidak pernah ditulis. Yang dilaporkan hanya *fakta dan lokasinya* (`berkas:baris` atau hash commit). Orkestrator memindai laporan sebelum masuk repo.
9. **Untuk dua pembaca.** Ringkasan untuk pemilik yang bukan *database engineer*, dan rincian untuk engineer yang akan memperbaiki.

---

## 3. Fase 0: persiapan

### 3.1 Yang dilakukan di Estora

- **Database uji.** `mongod` lokal dijalankan di folder scratchpad. Setiap subagen yang butuh data hidup mendapat nama DB sendiri (`estora_security_audit`, `estora_nonhappy_audit`, dan seterusnya) dan wajib men-*drop*-nya di akhir. DB lain yang sedang dipakai tes paralel (`estora_ai_test`) dinyatakan terlarang di brief.
- **Pola eksekusi in-process.** Aplikasi FastAPI dijalankan lewat `httpx.ASGITransport` beserta *lifespan* aslinya, sehingga seed, indeks, dan migrasi yang dipakai sama dengan aplikasi sungguhan, dan login dilakukan per peran. Polanya diambil dari `conftest.py` tes yang sudah ada.
- **Riwayat git.** Jumlah commit dan tanggal mulai dicatat untuk arkeologi git. Commit yang pesannya memuat kredensial demo juga dicatat, supaya brief bisa melarang nilainya disalin.
- **Folder kerja di luar repo.** Skrip dan keluaran mentah ada di scratchpad. Hanya laporan Markdown yang dimasukkan ke repo.
- **Skema ID.** ID ditetapkan sebelum subagen jalan, supaya penggabungan mudah:

  | Tahap | ID |
  |---|---|
  | Putaran 1 per sudut | `A1-xx`, `A2-xx`, `B-xx`, `C-xx` |
  | Gabungan putaran 1 | `E-xx`, akar `AM-x`, peta jalan `P0-x`/`P1-x`/`P2-x`, keputusan pemilik `K-xx` |
  | Putaran 2 | `R1-xx` s/d `R5-xx` |
  | Gabungan putaran 2 | `L-xx` (sistem), `S-xx` (keamanan), `H-xx` (fitur rencana), keputusan `KP-xx` |

### 3.2 Tambahan agar lebih pasti

- **Inventaris mesin-terbaca dulu** (§7.1). Sebelum subagen mana pun jalan, hasilkan daftar koleksi/tabel, situs tulis, indeks, enum, route, dan job terjadwal dalam bentuk JSON. Inventaris ini menjadi denominator **matriks cakupan**, sehingga "sudah semua diperiksa" bisa dibuktikan.
- **Topologi produksi.** Catat satu DB per tenant atau multi-tenant dalam satu DB, jumlah worker, scheduler jalan di proses mana, mode DB (standalone/replica set; untuk SQL: level isolasi), dan cara backup. Di Estora hal ini baru diketahui di putaran 2, padahal mengubah severity keamanan.
- **Akses data produksi yang aman.** Lihat §7.2. Ini kekurangan terbesar audit Estora.
- **Wawancara 30 menit** dengan pemilik, finance, dan legal tentang perilaku yang *diharapkan*: kapan pendapatan diakui, kebijakan pembatalan, siapa yang boleh menyetujui apa. Tanpa ini, auditor hanya bisa menebak niat dari kode.
- **Rubrik severity ditetapkan di awal** (§8.1), supaya semua subagen menilai dengan ukuran yang sama.

---

## 4. Putaran 1: menemukan gejala

### 4.1 Audit statis per domain (A1, A2)

Domain dibagi menjadi dua kelompok besar yang kira-kira seimbang. Di Estora pembagiannya: (A1) sales/CRM/kontrak/KPR/portal/WA/AI, dan (A2) keuangan/GL/AR/AP/pajak/konstruksi/pengadaan. Setiap subagen memakai pendekatan berikut dan wajib mencantumkan pendekatan mana yang menemukan setiap temuan.

| # | Pendekatan | Cara kerja | Apa yang tertangkap |
|---|---|---|---|
| 1 | **Model vs jalur tulis** | Ekstraktor AST memetakan semua operasi DB (di Estora 3.598 operasi `db.<koleksi>` di 192 koleksi). Kunci yang ditulis dibandingkan dengan model (Pydantic/ORM) dan registri enum. | Field yang ditulis tanpa ada di model, tipe berbeda, nilai enum liar ("canceled" vs "cancelled") |
| 2 | **Jalur baca vs jalur tulis** | Untuk setiap field yang dibaca laporan, dokumen cetak, filter, atau gerbang, telusuri apakah ada penulisnya, dan apakah nama, tipe, dan maknanya cocok. | Dokumen cetak membaca `land_area` padahal yang ditulis `luas_tanah`; laporan menjumlah `amount` padahal yang disimpan `revenue` |
| 3 | **Integritas referensial dan denormalisasi** | Baca registri relasi (REF_MAP, DENORM_MAP), modul hapus/purge/force-delete, dan semua penulis status bersama. | Anak yatim, salinan denormalisasi basi, hapus paksa yang melepas unit milik deal lain |
| 4 | **Multi-tenancy dan identitas** | Hitung query tanpa filter tenant (di Estora 1.078 operasi berfilter diperiksa), periksa indeks unik, dan kunci identitas (id/email/telepon). | Lookup by-id lintas tenant, nomor bisnis tanpa indeks unik |
| 5 | **Invarian domain sebagai skema** (khusus keuangan) | Debit = kredit, arah saldo, pembulatan, kunci periode, kunci idempotensi, keunikan penomoran. | Jurnal ganda, denda diakui dua kali, pajak terhapus |
| 6 | **Kontrak frontend (spot-check)** | `grep` frontend untuk endpoint, nilai status, dan field yang dirender. | Tab kosong karena nama field beda, label status salah |

**Catatan metode yang penting:**

- Ekstraktor statis tidak menangkap dokumen yang dibangun sebagai dict lalu di-`insert(doc)`. Bagian itu wajib dibaca manual.
- Hasil skrip seperti "field dibaca tetapi tidak pernah ditulis" baru menjadi temuan setelah dikonfirmasi dengan membaca kode.

### 4.2 Profil empiris (B)

Tujuannya membuktikan atau membantah temuan statis dengan data yang benar-benar terbentuk.

1. **Seed nyata.** Jalankan *lifespan*/startup aplikasi di DB kosong, dengan seed demo, indeks, dan migrasi yang sama seperti produksi. Lakukan boot kedua untuk menguji idempotensi seed dan migrasi.
2. **Alur API in-process per peran.** Jalankan alur bisnis utama dari awal sampai akhir. Di Estora: lead, reservasi, booking fee, booking, konversi, aktivasi kontrak, PPJB, pembatalan, kuitansi, jurnal manual, AP, dan OTP portal. Sengaja masukkan juga variasi format, misalnya tanggal tanpa zona dan tanggal `31/12/2026`.
3. **Profiler per koleksi/tabel:**
   - path field, persentase kehadiran, tipe, field multi-tipe, rasio null/kosong;
   - format tanggal (ISO+offset, `Z`, naive, date-only, `YYYY-MM`, non-ISO);
   - identitas: `id` ada dan unik, nomor bisnis ganda dibandingkan dengan indeks yang benar-benar ada (`index_information()`) dan yang dideklarasikan;
   - tenancy: `org_id` hilang atau tidak dikenal;
   - referensi: setiap `*_id` diperiksa keberadaan targetnya, termasuk rujukan polimorfik.
4. **Cek domain:**
   - keseimbangan GL, AR/AP terhadap GL, dan unit↔deal;
   - normalisasi telepon/email dan duplikat setelah normalisasi;
   - drift denormalisasi;
   - enum di luar kamus;
   - rujukan lintas tenant.
5. **Validator bawaan aplikasi**, bila ada (misalnya validasi ekspor-impor), dan uji round-trip ekspor → impor tanpa edit.
6. **Eksperimen kecil (E1–E6)** untuk membuktikan *akibat* dari temuan statis yang paling berat.
7. **Seed ulang bersih tanpa alur API**, untuk memisahkan anomali bawaan seed dari anomali yang ditulis lewat API.

**Batasan yang harus ditulis jujur di laporan:**

- Koleksi kosong (di Estora 46 dari 166) hanya bisa dinilai dari kode.
- Hasil "sehat" pada seed kecil jalur normal **tidak membantah** temuan konkurensi atau jalur langka.

### 4.3 Fitur yang masih direncanakan atau prototipe (C)

- Baca spek, rencana, state/fixture prototipe, dan layar yang membaca state.
- Baca juga modul backend yang kelak menjadi sumber datanya.
- Periksa rujukan silang antar-fixture dengan skrip atas **salinan** fixture.

Dua bagian:

1. **Konsistensi internal model prototipe:**
   - kunci kepemilikan (tenant/kawasan/unit);
   - rujukan lewat id, bukan nama;
   - status yang ditentukan klien;
   - nilai turunan yang disimpan;
   - konvensi uang dan tanggal;
   - kredensial polos.
2. **Kecocokan dengan sistem yang ada:** entitas mana yang dipakai ulang, diperluas, atau baru, dan di mana prototipe bertentangan dengan prinsip backend.

Severity dinilai **untuk saat fitur dibangun sungguhan**, bukan untuk demo.

### 4.4 Konsolidasi putaran 1

Penggabung:

- membaca keempat laporan;
- mendeduplikasi temuan menjadi `E-xx`;
- **memverifikasi ulang semua temuan Kritis/Tinggi di kode HEAD**;
- menarik akar masalah awal (AM-x);
- menyusun peta jalan P0/P1/P2 beserta kebutuhan perbaikan data;
- menyusun daftar keputusan pemilik dengan rekomendasi.

Orkestrator lalu melakukan *spot-check* independen. Di Estora 5 klaim dicek langsung dan kelimanya benar.

---

## 5. Putaran 2: sebab, standar, relasi, keamanan, jalur tidak bahagia

Lima subagen berjalan paralel. Brief masing-masing menyebut **sudut yang dipegang subagen lain**, supaya tidak saling mengerjakan.

### 5.1 R1: akar masalah dan kesenjangan terhadap standar

1. **Rantai sebab ("5 whys"/Ishikawa) per akar masalah**, dari teknis ke desain ke proses.
2. **Arkeologi git:**
   - `git log -S'<identifier>'`, `git log --follow`, dan `git blame` pada baris kunci, untuk menentukan *kapan dan bagaimana* setiap kelas masalah masuk;
   - pola penamaan berkas per fase (`models_pNN.py`, `seed_phaseNN.py`) sebagai bukti pengembangan aditif;
   - perbaikan yang hanya lokal (di Estora: fase 58 memperbaiki 1 dari 5 pelepas unit).
3. **Kuantifikasi.** Contoh di Estora:
   - persentase situs tulis yang memakai dict tangan, bukan model (96%);
   - jumlah validator DB (0);
   - persentase transisi status dengan compare-and-set (13%);
   - jumlah koleksi uang/legal tanpa indeks unik (17);
   - jumlah transaksi DB (0).
4. **Riset standar dengan sumber primer**, misalnya:
   - dokumentasi resmi DB (validasi skema, indeks unik/parsial, transaksi dan prasyaratnya, *write/read concern*, *retryable writes*, *change streams*);
   - pola idempotensi (Stripe, draf IETF `Idempotency-Key`);
   - *transactional outbox/inbox*;
   - *optimistic concurrency*;
   - buku besar *append-only* dengan koreksi lewat jurnal balik, dan penutupan periode;
   - standar akuntansi (PSAK 72/IFRS 15);
   - kewajiban pajak dan penomoran;
   - retensi arsip (UU KUP 10 tahun);
   - konvensi waktu (UTC + tanggal bisnis lokal, ISO 8601);
   - uang dalam bilangan bulat;
   - dimensi mutu data (ISO 8000, DAMA-DMBOK).
5. **Matriks kesenjangan.** Untuk setiap standar: praktik ideal → kondisi sekarang (bukti) → gap → risiko → temuan yang dijelaskannya → target konkret untuk codebase itu.
6. **Tingkat kematangan 0–4 per area**, sekarang vs target. Di Estora: rata-rata 1,2 di 18 area, target 12 bulan ±3,1.
7. **Arsitektur target dan strategi migrasi:**
   - validator mode *warn* dulu;
   - *backfill*;
   - periode *dual-write*;
   - baru kemudian ditegakkan.

### 5.2 R2: relasi dan siklus hidup

1. **Rekonstruksi ER aktual dari kode**, bukan dari niat. Untuk setiap relasi dicatat:
   - kardinalitas;
   - sisi yang memegang referensi;
   - apakah keberadaan target dicek saat tulis;
   - apa yang terjadi saat hapus/batal (cascade/restrict/yatim/soft-delete);
   - salinan denormalisasi dan apakah sinkron.

   Bandingkan registri relasi yang *dipercaya* kode dengan apa yang *benar-benar* dilakukan penulisan.
2. **Rekonstruksi mesin status aktual.** Kumpulkan semua nilai status yang ditulis, siapa yang menulisnya, dan transisi yang terjadi dalam praktik. Cari:
   - status ilegal, tak terjangkau, atau ambigu;
   - field status dengan banyak penulis;
   - satu field yang menyandikan beberapa dimensi.
3. **Model ideal menurut domain dan regulasi.** Di Estora: alur booking → SPR → PPJB → AJB → BAST beserta prasyarat PP 12/2021, Permen PUPR 11/2019, dan UU 1/2011; akad dan pencairan KPR; aturan refund pembatalan; PSAK 72. Ditambah referensi DDD: agregat, *bounded context*, invarian agregat.
4. **Keluaran:**
   - diagram Mermaid ER aktual dan ideal;
   - diagram status aktual dan ideal untuk entitas inti;
   - tabel cacat relasi/siklus hidup;
   - **daftar invarian lintas entitas yang wajib ditegakkan**, masing-masing dengan tempat penegakannya sekarang dan seharusnya (constraint DB, layanan agregat, atau rekonsiliasi berkala).

### 5.3 R3: keamanan data

1. **Kerangka:**
   - OWASP API Security Top 10 2023 (API1 BOLA, API3 BOPLA/*mass assignment*, API4 konsumsi sumber daya, API5 BFLA, API8 miskonfigurasi);
   - OWASP ASVS;
   - panduan *NoSQL injection*;
   - *Multi-tenant Security Cheat Sheet*;
   - *Logging Cheat Sheet*;
   - UU PDP 27/2022 (minimisasi, data spesifik, retensi, notifikasi kebocoran 3×24 jam, hak subjek data).
2. **Pemeriksaan sistematis dengan pernyataan sampel.** Wajib menyebut berapa router/route yang diperiksa dari total.
   - **Isolasi tenant:** dari mana `org_id` diambil, query tanpa tenant, lookup by-id.
   - **Otorisasi objek dan properti:** *scope* RBAC dan kebocoran field di respons.
   - ***Mass assignment*:** body request yang langsung dipakai di `$set`/`UPDATE`.
   - **Injeksi:** operator di input, regex tanpa escape, sort/proyeksi dari input pengguna.
   - **Rahasia dan autentikasi:** nilai bawaan dan *fallback*, OTP (generator, hash, batas percobaan, kedaluwarsa, sekali-pakai), JWT, kredensial di riwayat git (hanya hash commit, nilainya tidak pernah ditulis).
   - **Siklus hidup PII:** koleksi mana yang memegang KTP/NIK, NPWP, rekening, dan dokumen; enkripsi, masking di log, retensi, ekspor/backup, akses berkas, *share link*, dan data apa yang dikirim ke LLM.
   - **Jejak audit:** ada atau tidak, *append-only*, bisa dihapus atau tidak.
   - **Batas penyalahgunaan:** `limit` tanpa batas, ekspor, impor.
3. **Bukti dinamis in-process di DB uji sekali-pakai.** Seed dua tenant, lalu jalankan probe lintas tenant, *mass assignment*, injeksi, dan brute-force OTP. Di Estora 15 dari 18 temuan terbukti dinamis. Probe ini nanti **dibalik menjadi tes regresi**.
4. **Setiap temuan berisi:**
   - severity dengan alasan mirip CVSS;
   - rujukan standar;
   - bukti;
   - akar masalah teknis → desain → proses;
   - kontrol ideal;
   - perbaikan konkret.
5. **Severity bersyarat.** Bila severity bergantung pada topologi produksi (misalnya satu DB per tenant), tulis kedua skenarionya.

### 5.4 R4: eksperimen jalur tidak bahagia

Setiap eksperimen ditulis sebagai **hipotesis → setup → aksi → hasil teramati → vonis**. Dikerjakan di DB uji sekali-pakai lewat endpoint sungguhan.

| Kelompok | Teknik | Contoh di Estora |
|---|---|---|
| **Konkurensi/klik ganda** | `asyncio.gather` N permintaan identik | Kuitansi ganda, komisi dibayar dua kali, jurnal kembar 5×, booking unit yang sama |
| **Retry/redelivery** | Replay webhook dua kali; retry POST uang setelah *timeout* | Header `Idempotency-Key` diabaikan |
| **Gagal di tengah alur** | *Monkeypatch* satu fungsi di alur multi-tulis supaya melempar error setelah tulis pertama, lalu periksa sisa data setengah jadi dan apakah retry aman | Kontrak → AR → pajak → jurnal |
| **Scheduler/sweeper tumpang-tindih** | Jalankan job yang sama dua kali bersamaan; cek berapa proses menjalankan scheduler di konfigurasi deploy | Denda, pengingat, kedaluwarsa reservasi |
| **Batas** | Tepi tanggal bisnis (23:30 dan 00:30 waktu lokal di tanggal 1), akhir bulan, kabisat, nol/negatif/sangat besar, pembulatan persentase pajak, bayar lebih, unicode/spasi/format telepon | Periode dan nomor dari jam UTC server |
| **Rantai pembalikan** | Batal setelah bayar sebagian, setelah PPJB, AJB, BAST; void kuitansi yang sudah dialokasikan; balik jurnal di periode tertutup; hapus master yang punya anak | Pendapatan diakui untuk deal batal |
| **Impor/ekspor** | Duplikat, tipe salah, gagal sebagian, round-trip | Mutasi bank identik yang sah dibuang diam-diam |
| **Deteksi** | Sesudah semua kerusakan, jalankan rekonsiliasi bawaan: apa yang tertangkap? | Hanya 4 dari ±10 jenis kerusakan |

**FMEA.** Setiap mode kegagalan dinilai S (severity), O (kemungkinan di produksi), dan D (sulitnya terdeteksi) dengan skala 1–10, lalu RPN = S×O×D. O harus mempertimbangkan:

- jumlah worker;
- klik ganda;
- kebijakan redelivery penyedia (Meta/WA memang mengirim ulang);
- frekuensi job.

**Kejujuran.** Laporkan juga yang **terbantah**. Di Estora: 100 permintaan nomor paralel tidak menghasilkan nomor kembar, dan reservasi paralel ditolak dengan benar. Laporkan pula **kontrol yang bekerja**, misalnya penahan yang lolos bila aksi datang berurutan.

### 5.5 R5: desain ideal fitur yang direncanakan

Tujuannya agar kesalahan sistem lama tidak terulang di fitur baru.

1. **Riset regulasi yang mengubah model data:**
   - pembayaran/uang elektronik (PBI, perizinan PJP, QRIS, BI-SNAP);
   - pengelolaan kawasan dan IPL (UU 1/2011, PSU, PPPSRS);
   - PDP (CCTV, log tamu, data anak, persetujuan);
   - pajak sebatas yang menentukan field.
2. **Model ideal:**
   - hierarki lingkup;
   - identitas/kepemilikan/rumah tangga dengan masa berlaku;
   - arus uang di buku terpisah (*double-entry*, *append-only*);
   - diagram status;
   - koleksi MVP dengan field, tipe, indeks unik, dan validator;
   - invarian;
   - **penulis tunggal per status**;
   - aturan otorisasi API.
3. **Jalur tidak bahagia fitur itu sejak desain:** callback hilang/ganda/terlambat, bayar kurang/lebih, refund, sinkron perangkat offline, jual ulang, waris, pengambilalihan akun, batas periode.
4. **Akar masalah di proses prototipe:** demo dulu, fixture sebagai kebenaran, state klien sebagai sumber. Ditambah persyaratan yang harus masuk spek dan kriteria penerimaan.
5. **Daftar keputusan pemilik** dengan opsi, rekomendasi, dan alasan regulasi. Bagian hukum ditandai "perlu dikonfirmasi ke konsultan hukum".

### 5.6 Konsolidasi putaran 2

Penggabung:

1. **Deduplikasi lintas laporan.** Satu masalah yang muncul di beberapa laporan (misalnya OTP portal di putaran 1, R3, dan R5) digabung menjadi satu butir yang mencantumkan semua ID asal.
2. **Rekonsiliasi konflik dengan bukti.** Contoh di Estora: "unit bisa dijual dua kali" (R2) vs "reservasi paralel ditolak" (R4) ternyata berasal dari jalur yang berbeda. Keduanya benar.
3. **Verifikasi ulang setiap temuan Kritis** di kode HEAD, ditambah sampel temuan Tinggi. Setiap temuan diberi kode verifikasi:

   | Kode | Arti |
   |---|---|
   | **TK** | Terverifikasi di kode oleh penggabung |
   | **DE** | Dibuktikan eksperimen |
   | **ST** | Bukti statis di laporan sumber, tidak diverifikasi ulang |
   | **DG** | Dugaan |

4. **Peta sebab-akibat** dari akar proses → akar desain → akar teknis → temuan. Ini yang membuat perbaikan menjadi struktural.
5. **Peta jalan terpadu dengan dependensi.** Contoh: replica set dulu sebelum transaksi; perbaiki data dulu sebelum indeks unik. Setiap langkah punya cara verifikasi (tes yang harus ada). Jelaskan di mana putaran 2 mengubah prioritas putaran 1.
6. **Keputusan pemilik yang digabung**, masing-masing dengan rekomendasi.
7. **Status setiap temuan putaran 1:** terbukti, dipersempit, tidak terbukti, atau belum diuji.

Orkestrator kemudian:

- melakukan *spot-check* klaim terpenting;
- memastikan DB uji sudah di-*drop*;
- memindai laporan untuk rahasia (nilai bawaan OTP, sandi seed/env, email, nama pribadi);
- memasukkan laporan ke repo.

---

## 6. Peran orkestrator (sesi utama)

| Tugas | Kenapa penting |
|---|---|
| Menulis brief yang lengkap dan berdiri sendiri | Subagen tidak tahu apa pun selain brief-nya |
| Memberi tahu sudut subagen lain | Mencegah duplikasi dan menjaga kedalaman |
| Menetapkan DB uji per subagen dan melarang DB lain | Mencegah saling merusak data uji yang sedang dipakai |
| Melarang rahasia dan menyebut lokasinya (commit berkredensial) | Laporan masuk repo dan bisa dibagikan |
| *Spot-check* independen 2–5 klaim per laporan | Laporan subagen bisa salah dengan nada yang sama yakinnya |
| Pemindaian rahasia otomatis sebelum commit | Lapisan terakhir sebelum laporan tersebar |
| Tidak menyampaikan hasil yang belum ada | Menunggu notifikasi, bukan menebak |

Biaya yang teramati di putaran 2 Estora: setiap subagen menghabiskan sekitar 150–350 ribu token, 70–220 pemanggilan alat, dan 17–30 menit. Penggabung sekitar 335 ribu token dan 21 menit.

---

## 7. Tambahan agar audit lebih rinci dan lebih pasti

Bagian ini adalah perbaikan atas cara yang dipakai di Estora.

### 7.1 Inventaris mesin-terbaca dan matriks cakupan

Sebelum audit, hasilkan berkas JSON berikut dengan skrip, bukan dengan membaca manual:

- **`collections.json`**: semua koleksi/tabel, jumlah dokumen (dari data uji dan, bila boleh, statistik produksi), indeks aktual, validator/constraint aktual.
- **`write_sites.json`**: setiap operasi tulis (insert/update/delete/upsert/bulk) dengan berkas:baris, koleksi, kunci yang ditulis, apakah ada filter tenant, apakah ada filter status asal (CAS), dan apakah memakai model atau dict tangan.
- **`status_literals.json`**: setiap nilai yang ditulis ke field bernama `status`/`state`/`stage` per koleksi, beserta penulisnya.
- **`routes.json`**: setiap route, metode, dependensi autentikasi/izin, path param, dan apakah handler memfilter tenant.
- **`jobs.json`**: scheduler, sweeper, consumer event, webhook.

Lalu buat **matriks cakupan** dengan baris koleksi/route dan kolom sudut audit (model-vs-tulis, baca-vs-tulis, relasi, tenancy, keamanan, non-happy). Penggabung wajib menolak laporan yang meninggalkan sel penting kosong tanpa alasan.

### 7.2 Bukti dari data produksi (baca-saja, tanpa PII)

Audit Estora **sama sekali tidak memeriksa produksi**, sehingga besar kerusakan nyata tidak diketahui. Cara aman untuk menutup celah ini:

1. Pemilik membuat **snapshot** (atau *read replica*) dengan user DB berhak baca-saja.
2. Jalankan **hanya query agregat**: hitung jumlah, jangan ambil dokumen.

   Contoh pertanyaan:
   - berapa nomor dokumen kembar;
   - berapa `source_event` kembar di jurnal;
   - berapa deal batal yang punya pengakuan pendapatan;
   - berapa dokumen tanpa `org_id`;
   - distribusi format tanggal.
3. Bila butuh contoh dokumen, ambil versi yang sudah dianonimkan: hash NIK/telepon, buang nama, dan bulatkan nominal.
4. Hasilnya: setiap temuan punya **angka dampak nyata** (jumlah dokumen dan rupiah terdampak), dan perbaikan data bisa diperkirakan.

### 7.3 Verifikasi adversarial terpisah

Penemu temuan cenderung yakin pada temuannya. Tambahkan satu subagen (atau satu per domain) yang tugasnya **membantah** setiap temuan Kritis/Tinggi:

- cari penahan yang terlewat;
- cari jalur kode yang membuat temuan tidak mungkin terjadi;
- coba ulang eksperimennya.

Keluarannya per temuan: *dikonfirmasi*, *dipersempit* (dengan syarat), atau *dibantah* (dengan bukti). Penggabung hanya memakai status ini.

### 7.4 Pengujian berbasis properti dan mesin status

- **Hypothesis** (Python) atau **fast-check** (JS) untuk invarian: "jumlah alokasi ≤ total tagihan", "jurnal selalu seimbang", "saldo kredit ≥ 0".
- **Pengujian stateful** (`RuleBasedStateMachine`): jalankan urutan aksi acak (bayar, batal, void, reversal, retry) terhadap API, lalu periksa invarian setelah setiap langkah. Teknik ini menemukan urutan yang tidak terpikirkan oleh manusia.

### 7.5 Fuzzing API dari OpenAPI

- **Schemathesis** terhadap `/openapi.json` dengan beberapa token (dua tenant, beberapa peran). Gunakan pemeriksaan *status code conformance*, *response schema*, dan **matriks otorisasi**: setiap route ber-path-param dipanggil dengan id milik tenant lain dan harus menghasilkan 403/404.
- Tes lintas tenant dibangkitkan **otomatis untuk setiap route**, bukan sampel tangan.

### 7.6 Pemindai otomatis sebagai lapisan dasar

| Alat | Untuk |
|---|---|
| `semgrep` (aturan OWASP + aturan kustom: router dilarang akses DB langsung, `random` untuk kode rahasia, `$set` dari body) | SAST |
| `bandit` (Python) / `eslint-plugin-security` (JS) | SAST bahasa |
| `gitleaks` atau `trufflehog` **atas seluruh riwayat git** | Rahasia di commit lama |
| `pip-audit`, `npm audit`, `osv-scanner` | Dependensi rentan |
| `ruff`/`mypy` | Tipe dan kode mati di jalur tulis |

Temuan alat tetap wajib dikonfirmasi manual sebelum masuk register.

### 7.7 Uji di topologi yang mirip produksi

In-process dengan satu event loop tidak memunculkan semua race. Tambahkan:

- `docker compose` dengan jumlah worker seperti produksi (misalnya `uvicorn --workers 4`) dan scheduler aktif di setiap worker bila produksi memang begitu;
- beban paralel dengan `k6` atau `locust` pada endpoint uang (klik ganda massal, retry agresif);
- **uji perjalanan waktu** dengan `time-machine`/`freezegun` untuk tepi tengah malam lokal, akhir bulan, dan kabisat.

### 7.8 Latihan backup dan pemulihan

- Pulihkan backup terakhir ke DB terpisah, lalu jalankan rekonsiliasi.
- Ukur RPO/RTO.
- Uji restore satu tenant tanpa menyentuh tenant lain.

Di Estora restore terbukti bisa menimpa tenant lain dan menghapus audit log.

### 7.9 Kalibrasi severity dan dampak

- **Keamanan:** skor CVSS v3.1/v4 lengkap dengan vektornya.
- **Keandalan:** FMEA S/O/D dengan tabel definisi (§8.2).
- **Keuangan:** estimasi rupiah terpapar per kejadian dan per bulan (dari §7.2).
- **Legal/pajak:** pasal yang dilanggar dan sanksinya, ditandai "perlu dikonfirmasi konsultan".

### 7.10 Observabilitas sebagai bagian audit

- Log aplikasi dan DB disimpan di mana? (Di Estora log mongod dibuang ke `/dev/null`.)
- Adakah alert untuk rekonsiliasi merah?
- Siapa yang menerima tugas bila invarian rusak?

Jawabannya menentukan nilai D di FMEA.

### 7.11 Reproduksibilitas dan tindak lanjut

- Setiap temuan menyertakan commit hash dan skrip reproduksi.
- Skrip audit yang bebas rahasia disimpan di repo (misalnya `audit/tools/`), bukan hanya di folder sementara. Di Estora skrip sempat hanya ada di scratchpad yang bisa hilang.
- Probe keamanan dan eksperimen non-happy **dibalik menjadi tes regresi** dengan ekspektasi terbalik (403/404/409/429, tepat satu efek).
- Masukkan pemeriksaan struktural ke CI: indeks wajib, validator, larangan akses DB dari router, dan penulis tunggal status.
- Jadwalkan audit ulang ringan setiap kuartal: jalankan ulang inventaris, matriks cakupan, dan tes regresi.

---

## 8. Rubrik dan templat

### 8.1 Rubrik severity

| Severity | Kriteria (cukup satu) |
|---|---|
| **Kritis** | Uang hilang, ganda, atau salah catat tanpa terdeteksi; dokumen legal/pajak salah; akses tanpa autentikasi atau lintas tenant ke data pribadi/keuangan; penghapusan catatan yang wajib disimpan |
| **Tinggi** | Sama dengan Kritis tetapi butuh syarat (peran tertentu, urutan aksi tertentu) atau terdeteksi rekonsiliasi; korupsi data yang mengubah laporan; eskalasi hak di dalam tenant |
| **Sedang** | Data tidak konsisten yang bisa dikoreksi tanpa dampak eksternal; validasi lemah; kebocoran informasi terbatas |
| **Rendah** | Kebersihan, konsistensi penamaan, risiko teoretis dengan banyak syarat |

### 8.2 Skala FMEA (1–10)

| Nilai | S (dampak) | O (kemungkinan di produksi) | D (sulit terdeteksi) |
|---|---|---|---|
| 9–10 | Salah saji keuangan/pajak, legal, atau kebocoran PII | Setiap hari/terjadi dengan klik ganda biasa | Tidak ada pemeriksaan sama sekali; baru tampak saat audit eksternal |
| 7–8 | Uang keluar ganda yang bisa ditarik, data inti rusak | Mingguan; retry/redelivery biasa | Hanya tampak bila seseorang mencari manual |
| 4–6 | Laporan salah yang bisa dikoreksi | Bulanan; butuh urutan aksi khusus | Rekonsiliasi menangkap sebagian |
| 1–3 | Kosmetik | Hampir tidak mungkin | Langsung terlihat atau ada alert |

### 8.3 Templat temuan

```markdown
### <ID> · <Severity> · <Judul satu kalimat>
- **Bukti:** `berkas:baris` @ <commit>; skrip/eksperimen: <path> (hasil: ...)
- **Verifikasi:** TK / DE / ST / DG
- **Akibat:** apa yang salah, untuk siapa, berapa besar (jumlah dokumen / rupiah bila diketahui)
- **Akar masalah:** teknis → desain → proses (tautkan AM-x)
- **Standar:** rujukan (OWASP/ASVS/dok resmi DB/PSAK/peraturan) + URL
- **Kontrol ideal:** ...
- **Perbaikan konkret:** ...; **perbaikan data:** ...
- **Tes yang membuktikan perbaikan:** ...
- **Terkait:** <ID lain>
```

### 8.4 Templat baris lain

- **Matriks standar:** `standar/praktik ideal | kondisi sekarang (bukti) | gap | risiko | temuan yang dijelaskan | target | kematangan sekarang→target`
- **Invarian:** `ID | aturan | ditegakkan sekarang di | seharusnya di (constraint DB / agregat / rekonsiliasi) | temuan terkait`
- **FMEA:** `ID | mode gagal | pemicu | akibat | S | O | D | RPN | kontrol sekarang | kontrol ideal`
- **Peta jalan:** `ID | tindakan | temuan | dependensi | perbaikan data | cara verifikasi`
- **Keputusan pemilik:** `ID | pertanyaan | opsi | rekomendasi | alasan (regulasi/desain) | perlu konsultan?`

---

## 9. Aturan keselamatan audit (salin ke setiap brief)

1. Baca-saja terhadap repo: tanpa edit, tanpa `git commit/checkout/reset/stash/push`.
2. Hanya DB uji milik sendiri (nama unik per subagen), di-*drop* di akhir. DB lain dan produksi tidak boleh disentuh. Untuk data produksi, ikuti §7.2 lewat pemilik.
3. Tidak menjalankan test suite aplikasi bila itu bisa bertabrakan dengan proses lain yang memakai DB yang sama.
4. Pengujian keamanan hanya in-process/lokal. Tidak ada serangan ke sistem jarak jauh atau milik pihak lain.
5. Tidak menulis nilai rahasia apa pun ke laporan atau keluaran yang dicetak; sebut lokasinya saja.
6. Skrip dan keluaran mentah ditulis di folder kerja di luar repo.
7. Subagen tidak membuat subagen lagi, dan balasan akhirnya singkat. Laporan lengkap ada di berkas.
8. Yang belum terbukti diberi label "dugaan"; yang terbantah dilaporkan.

---

## 10. Urutan kerja ringkas (checklist)

1. [ ] Fase 0: topologi produksi, wawancara singkat, rubrik, skema ID, DB uji, folder kerja, catatan rahasia di riwayat git (lokasi saja).
2. [ ] Inventaris mesin-terbaca dan matriks cakupan kosong.
3. [ ] Putaran 1 paralel: statis per domain (2–3 subagen), profil empiris, fitur rencana.
4. [ ] Konsolidasi 1, ditambah spot-check orkestrator.
5. [ ] (Bila diizinkan) query agregat produksi baca-saja.
6. [ ] Putaran 2 paralel: R1 akar dan standar, R2 relasi dan siklus hidup, R3 keamanan, R4 non-happy, R5 fitur rencana.
7. [ ] Verifikasi adversarial atas semua Kritis/Tinggi.
8. [ ] Konsolidasi 2: peta sebab-akibat, matriks standar, invarian, FMEA, peta jalan, keputusan pemilik.
9. [ ] Spot-check, pastikan DB uji sudah di-*drop*, pindai rahasia, masukkan ke repo.
10. [ ] Tindak lanjut: probe menjadi tes regresi, gerbang CI, audit ulang kuartalan.
