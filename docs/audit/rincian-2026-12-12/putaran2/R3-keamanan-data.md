# R3 — Keamanan lapisan data (putaran 2)

HEAD `e89753d` · 12 Des 2026 · auditor R3 (sudut keamanan data). Semua uji berjalan **in-process** memakai harness
`App(db_name="audit_keamanan", seed="snapshot")` (mongomock, tanpa jaringan, DB dibuang di akhir). Repo tidak diubah
(`git status --porcelain` bersih setelah setiap run). Tidak ada nilai rahasia di laporan ini. Yang disebut hanya letaknya.

`KERJA` = `KERJA`

Skrip dan keluaran:

| Berkas | Isi |
|---|---|
| `KERJA/keamanan/probe_r3.py` | 17 eksperimen E1–E18 |
| `KERJA/keamanan/hasil_probe_r3.json`, `.txt` | keluaran probe_r3 |
| `KERJA/keamanan/scan_bopla.py` | pindai semua GET tanpa path-param |
| `KERJA/keamanan/scan_bopla.json`, `.txt` | keluaran pindai |
| `KERJA/keamanan/probe_r3_tambahan.py` | T1–T3: sapuan dataset AI, rekonsiliasi AI, ekspor PR |
| `KERJA/keamanan/hasil_probe_r3_tambahan.json` | keluaran probe tambahan |
| `KERJA/keamanan/explore_roles.py`, `.json` | peta peran, pengguna, outlet |

---

## 0. Ringkasan untuk pemilik

- **Pintu izin kuat; kebocoran ada di jalur samping.** R6 membuktikan 873 route dijaga. Di luar route per-id, saya menemukan **tiga jalur** tempat lingkup toko tidak berlaku:
  - **Dataset Asisten AI (R3-01).** Manajer outlet cukup menambahkan filter `outlet_id` toko lain untuk membaca penjualan, PO, kas kecil, anggaran, dan nama tamu reservasi **semua toko**. Terbukti pada 13 dari 19 dataset. 6 sisanya kosong di snapshot, tetapi lewat kode yang sama.
  - **Rekonsiliasi AI kas kecil dan transfer (R3-06).** Staf outlet bisa membaca saldo buku vs GL ketujuh toko.
  - **Ekspor PR (E-42).** Terbukti lagi.
- **Menonaktifkan karyawan lewat layar Pengguna tidak memutus semua jalur (R3-02).** Web menolak (401). Tetapi bot WhatsApp tetap melayani, dan otomasi terjadwal tetap mengirim data ke WhatsApp orang itu. Ini terbukti. Digest Telegram juga tetap bisa dipicu (TK).
- **Unggahan gambar dapat berisi HTML/JS (R3-03).** Berkas disajikan di origin yang sama sebagai `text/html`, dan CSP mengizinkan `unsafe-inline`. Pemegang izin CMS/loyalty (peran kustom) dapat menjalankan skrip di sesi admin. Berlaku bila `STORAGE_BACKEND=local`, yaitu bawaan produksi.
- **Formulir publik terlalu percaya input (R3-04).**
  - Tamu anonim dapat membuat reservasi berstatus **DP lunas Rp 5 juta** dengan nomor transfer palsu. Saat dibatalkan, status otomatis menjadi "refunded" dan mengubah laporan deposit.
  - Operator Mongo (`{"$ne": null}`) diterima dan **tersimpan** di field `outlet_id`.
- **Kontrol login lebih lemah dari yang terlihat:**
  - **Lockout:** 20 percobaan paralel hanya menambah hitungan gagal 1, sehingga lockout 5× tidak pernah terpicu (R3-07).
  - **bcrypt:** berjalan sinkron di event loop tunggal. 10 login pelanggan salah membekukan **semua** request 2,2 detik (R3-08).
  - **Access token:** berlaku 24 jam dan tetap sah setelah logout atau reset password (R3-09).
- **Jumlah temuan baru R3:** 0 Kritis, 4 Tinggi, 10 Sedang, 6 Rendah.
- **Temuan putaran 1 yang kini terbukti dinamis:** E-01 (diperluas), E-04, E-26 (diperluas), E-27 (ambil alih SUPER_ADMIN terbukti), E-42, E-70.
- **Yang bekerja baik:**
  - lingkup diambil dari server;
  - cek CSRF Origin;
  - rotasi refresh token atomik;
  - path traversal `/uploads` tertolak;
  - `/api/files` hanya untuk prefiks publik;
  - dataset pelanggan tanpa kontak;
  - restore backup aman;
  - rahasia sistem termasking;
  - tidak ada field rahasia di 1.000-an respons GET yang dipindai.

---

## 1. Cakupan, metode, dan ukuran sampel

Semua uji dinamis berjalan di mongomock. Batasannya ada di §7.

| # | Pemeriksaan sistematis | Sampel | Hasil singkat |
|---|---|---|---|
| 1 | **Isolasi lingkup** (multi-tenant per toko/brand) | 326 GET tanpa path-param × 3 pengguna ber-lingkup/grup + 17 publik anonim. Ini **995 request**, ditambah **380** request ulang dengan `?outlet_id=RST` / `?outlet_ids=RST` untuk respons 200. Juga 19 dataset AI (seluruh dataset ber-kolom toko yang boleh dibaca Outlet Manager). Route ber-path-param (359) **tidak** diulang; itu matriks R6 | 3 jalur bocor (R3-01, R3-06, E-42). Saat diberi `outlet_id` asing, 8 route (staf) dan 10 route (manajer) menolak dengan 403 (benar) |
| 2 | **Otorisasi objek/properti** (BOLA/BOPLA, mass assignment) | Respons dipindai untuk kunci rahasia/PII (5 kelas regex). 13 route publik non-GET ditinjau. 2 dibuktikan dinamis (reservasi, lamaran) | Tidak ada kunci rahasia di respons GET. Mass assignment di 2 form publik (R3-04, R3-14). R6-03 (master PATCH) dirujuk |
| 3 | **Injeksi** (operator NoSQL, regex, formula, XSS berkas, log) | 4 titik operator diuji dinamis (reservasi, lamaran, analytics CMS, filter dataset). 2 format ekspor. 5 endpoint unggah publik. Log JSON | Operator tersimpan (R3-04, R3-11, R3-14). Formula aktif di XLSX (R3-10). XSS same-origin (R3-03). Regex → R6-04 |
| 4 | **Rahasia & autentikasi** | `core/security.py`, `auth_service.py`, `routers/auth.py`, `loyalty.py`, `customer_service.py`, `wa_bot`, `telegram`, `install.sh`, `docker-compose.yml`, `Caddyfile`. 7 eksperimen (E5, E5b, E6, E12, E14, E15, E18) | R3-07, R3-08, R3-09, R3-12, R3-15, R3-16, R3-18, R3-20. `JWT_SECRET` produksi acak 48 byte (`install.sh:307`): **menjawab permintaan verifikasi R6-07** |
| 5 | **Siklus hidup PII** | 9 koleksi ber-PII di registri retensi (`core/collections.py`). Jalur hak subjek. 26 modul pemanggil LLM (E-56). Log | R3-14. E-56/E-58 dikonfirmasi tetap terbuka |
| 6 | **Jejak audit** | 16 modul sensitif dihitung pemanggilan `audit_log`/`audit.log` (44 berkas dari 355 di `routers/` + `services/` menulis audit) | R3-13 (ekspor/impor massal, gagal login, bot WA tidak teraudit). E-04 terbukti (5 entri hash) |
| 7 | **Batas penyalahgunaan** | 13 route publik non-GET dipetakan ke bucket limiter. 3 diuji banjir (E6, E8, E18) | R3-11 (analytics CMS tanpa kuota & ukuran), R3-12 (Telegram dikecualikan), R3-08 (CPU) |

Pengguna uji:

| Pengguna | Asal | Lingkup |
|---|---|---|
| `cfs.manager` | peran bawaan OUTLET_MANAGER | CFS |
| `cfs.area` | peran bawaan OUTLET_MANAGER | 3 toko |
| `hr.officer` | peran bawaan | grup |
| `finance` | peran bawaan | grup |
| `admin` | peran bawaan | grup |
| `bst.manager` | peran bawaan OUTLET_MANAGER | BST |
| `rst.manager` | peran bawaan OUTLET_MANAGER | RST |
| OUTLET_STAFF@CFS | dibuat lewat API admin | CFS |
| peran kustom `admin.cms.write` | dibuat lewat API admin | — |
| peran kustom IT-helpdesk (`admin.user.read` + `reset_password`) | dibuat lewat API admin | — |
| peran kustom `admin.user.update` | dibuat lewat API admin | — |

Kata sandi pengguna buatan dibangkitkan acak dan tidak pernah dicetak.

---

## 2. Topologi yang mengubah severity

| Kondisi deploy | Dampak pada temuan |
|---|---|
| `STORAGE_BACKEND=local` (bawaan kode dan `deploy/env.production.example:38`) | `/uploads` disajikan `StaticFiles` di origin aplikasi. E-01 Kritis, R3-03 Tinggi, R3-05 Sedang. |
| `STORAGE_BACKEND=s3` | Berkas tidak ada di mount statis. E-01 → Sedang (daftar path saja), R3-03 → Rendah (berkas di origin S3 dengan `Content-Type` dari unggahan), R3-05 → Rendah. |
| **Caddy langsung** (bawaan `install.sh` dengan domain) | Caddy mengisi ulang `X-Forwarded-For` untuk klien internet. Spoof XFF (R3-07 bagian rate limit) tidak bisa dari internet. Tetapi `trusted_proxies static private_ranges` (`deploy/Caddyfile:2-4`) mempercayai **semua** IP privat: mesin lain di VPC/LAN yang sama bisa memalsukan IP. Tanpa batas ukuran body (tidak ada `request_body max_size`), jadi R3-11 berlaku penuh. |
| **nginx "VPS bersama"** (`install.sh:294-299`: Caddy di `127.0.0.1:ERP_PORT`, `TRUSTED_PROXY_HOPS=2`) | Konfigurasi benar untuk pengunjung internet. Tetapi **proses atau situs lain di VPS yang sama** bisa langsung memanggil `127.0.0.1:ERP_PORT` dengan XFF palsu. Caddy mempercayai loopback/bridge, backend mengambil hop ke-2 = nilai penyerang, sehingga rate limit per-IP tembus. Bersama R3-07 (lockout tembus), brute force kata sandi tidak lagi dibatasi. `client_max_body_size 25m` (`install.sh:394`) membatasi R3-11. Bila situs lain berada di domain induk yang sama (`*.domain`), mereka *same-site*: cookie `SameSite=Lax` ikut terkirim pada `fetch`, dan R3-15 menjadi relevan bila `CORS_ORIGINS` kosong. |
| **Tanpa domain** (`install.sh:302-305`: HTTP, `COOKIE_SECURE=false`) | Cookie sesi lewat HTTP polos. Semua temuan sesi (R3-09) memburuk. Hanya untuk uji, dan diberi peringatan oleh skrip. |
| `CORS_ORIGINS` kosong (jalankan backend tanpa compose/installer) | Bawaan kode `"*"` + `allow_credentials=True` memantulkan origin apa pun (R3-15). Compose mewajibkan variabel ini. |
| `TELEGRAM_WEBHOOK_SECRET` tidak diisi (dikomentari di `env.production.example:47`) | R3-12 berlaku. |
| Mode demo `install.sh` | Semua akun berbagi satu kata sandi acak (R3-20). |

---

## 3. Daftar temuan

| ID | Severity | Judul | Verifikasi | Terkait |
|---|---|---|---|---|
| R3-01 | **Tinggi** | Filter `outlet_id` di query dataset AI menimpa lingkup toko (pin, otomasi, agen, ekspor) | DE | E-17, AM-4, R6-02 |
| R3-02 | **Tinggi** | Pengguna yang dinonaktifkan dari layar tetap dilayani bot WA, otomasi, dan digest Telegram | DE + TK | E-27, A3-20 |
| R3-03 | **Tinggi** (local) / Rendah (s3) | Stored XSS same-origin lewat unggahan "gambar" `.html`/`.svg` | DE | E-01 |
| R3-04 | **Tinggi** | Form reservasi publik: mass assignment DP/member/brand/source dan operator NoSQL tersimpan | DE | E-26 |
| R3-05 | Sedang (perluasan E-01) | Lampiran yang dihapus dan berkas ekspor AI (mis. gaji) tetap tersaji anonim di `/uploads` | DE | E-01 |
| R3-06 | Sedang | Rekonsiliasi AI kas kecil dan transfer tanpa lingkup toko | DE | E-42, R6-02 |
| R3-07 | Sedang | Lockout login tembus dengan request paralel; rate limit per-IP tembus bila XFF dapat dipalsukan | DE | A3 §kontrol |
| R3-08 | Sedang | bcrypt sinkron di event loop tunggal: login pelanggan (tanpa lockout) membekukan seluruh API | DE | — |
| R3-09 | Sedang | Access token 24 jam tidak dicabut saat logout/reset; reuse refresh tidak mencabut rantai | DE | A3-20 |
| R3-10 | Sedang | Formula injection: data form publik menjadi formula aktif di ekspor XLSX/CSV | DE | — |
| R3-11 | Sedang | Endpoint publik tanpa kuota/ukuran (`/api/admin/cms/analytics/track`, `/api/errors/client`) dan koleksi tanpa retensi | DE | — |
| R3-12 | Sedang | Webhook Telegram tanpa rahasia bawaan dan dikecualikan dari rate limit: digest berat dipicu tanpa batas | DE | E-70 |
| R3-13 | Sedang | Jejak audit tidak mencakup ekspor/impor massal, kegagalan login, dan aksi bot/otomasi | TK | E-05, E-57 |
| R3-14 | Sedang | Siklus hidup PII pelanggan/tamu/pelamar: tanpa retensi, tanpa hak subjek, PII di teks log, input lamaran tak divalidasi | TK + DE | E-49, E-56, E-58 |
| R3-15 | Rendah | CORS bawaan `*` + kredensial memantulkan origin apa pun | DE | — |
| R3-16 | Rendah | Enumerasi akun (ACCOUNT_LOCKED, timing login pelanggan), status dicek setelah bcrypt | TK | — |
| R3-17 | Rendah | Log akses memakai XFF paling kiri; penyimpanan limiter tak terbatas | TK | — |
| R3-18 | Rendah | Kode tautan WA tidak terikat nomor dan tanpa batas percobaan; hitungan gagal PIN berlomba | TK | — |
| R3-19 | Rendah | OWNER dapat memindahkan penyimpanan berkas lewat pengaturan sistem; `UPLOAD_DIR` DB ≠ mount statis | TK | E-70 |
| R3-20 | Rendah | Mode demo installer: satu kata sandi untuk semua akun termasuk SUPER_ADMIN | TK | — |

Konfirmasi dinamis temuan putaran 1 ada di §5. Item itu tidak dihitung ulang.

---

## 4. Temuan rinci

### R3-01 · Tinggi · Filter `outlet_id` di query dataset AI menimpa lingkup toko (pin, otomasi, agen, ekspor)

- **Bukti (kode @ e89753d):**
  - `services/ai/agent/datasets.py:453-458`: `put()` menimpa kondisi lama bila salah satunya bukan dict, atau menggabung dict dengan kunci yang baru menang.
  - `datasets.py:475-486`: lingkup dipasang lebih dulu sebagai `{"$in": allowed}`.
  - `datasets.py:490-495`: filter pengguna dipasang **sesudahnya** lewat `put(f.path, _cond(...))`. Akibatnya `eq RST` mengganti `$in` sepenuhnya, dan `in [RST,BST]` mengganti `$in` lingkup.
  - Pintu masuk:
    - `routers/ai_agent.py:196-207` (`POST /api/ai/agent/pins` dengan `spec.source_query` langsung dari body, izin `ai.agent.use`);
    - `services/ai/automations.py:157,185,228` (otomasi "kondisi", izin `ai.agent.automate`, berjalan terjadwal);
    - `services/ai/agent/tools.py:421-445` (`query_data` dari chat agen; pengguna cukup *meminta* AI memfilter toko lain);
    - ekspor `datasets.to_file`.
  - Hak bawaan: `services/rbac_sync.py:43-44` memberi OUTLET_MANAGER `ai.agent.use` dan `ai.agent.automate`.
- **Eksperimen:**
  - `probe_r3.py` E3: sebagai `cfs.manager` via HTTP `POST /api/ai/agent/pins`, kontrol hanya menampilkan toko CFS. `eq RST` → baris RST, `in [RST,BST]` → 120 baris dua toko. Otomasi "kondisi" dengan filter RST dibuat (200) dan dijalankan → "terpenuhi" dengan nilai RST.
  - `probe_r3_tambahan.py` T1: sapuan **19 dataset** yang boleh dibaca Outlet Manager dan punya kolom toko, dengan filter `outlet_id in [6 toko lain]`. **13 dataset bocor**: `sales_daily` 360 baris, `sales_channels` 1.080, `sales_payments` 1.440, `purchase_orders` 39, `po_lines` 80, `gr_lines` 68, `purchase_requests` 175, `petty_cash` 90, `inventory_movements` 208, `transfers` 20, `kitchen_orders` 108, `reservations` 24 (dengan `customer_name`), `outlet_budgets` 24. Semuanya dari 6 toko di luar lingkup.
  - 6 dataset sisanya kosong di snapshot dan memakai kode yang sama (TK): `sales_transactions`, `sales_lines`, `overtime`, `loyalty_transactions`, `opname_lines`, `purchase_history`.
- **Verifikasi:** DE (13 dataset, pin, otomasi). TK (agen chat, ekspor, 6 dataset kosong).
- **Akibat:**
  - Setiap manajer outlet (peran bawaan, pengguna terbanyak) dapat membaca penjualan per metode bayar, pembelian, kas kecil, anggaran, mutasi stok, dan nama tamu reservasi **seluruh grup**.
  - Lewat otomasi, data itu dikirim berkala ke WhatsApp atau notifikasi.
  - Tidak perlu alat khusus: pertanyaan di chat "tampilkan sales outlet The Restaurant" cukup bila model mengisi filter.
- **CVSS v3.1:** `AV:N/AC:L/PR:L/UI:N/S:U/C:H/I:N/A:N` = **6.5**.
- **Alasan severity:** huruf rubrik §9 ("lintas lingkup ke data keuangan") mengarah ke Kritis. Saya tetapkan **Tinggi** karena pelaku harus login dengan peran outlet di grup yang sama dan data tidak keluar grup. Ini konsisten dengan kalibrasi E-17.
- **Akar masalah:**
  - Teknis: urutan `put` membuat filter pengguna menang atas lingkup.
  - Desain: lingkup diperlakukan sebagai "filter biasa" yang bisa digabung, bukan **batas keras** yang di-AND-kan. Modul AI membangun query sendiri, bukan lewat fungsi baca pemilik domain (AM-4).
  - Proses: `tests/test_ai_agent.py` tidak punya kasus "filter lintas lingkup". R6 hanya menguji route ber-path-param.
- **Standar:**
  - OWASP API1:2023 BOLA: https://owasp.org/API-Security/editions/2023/en/0xa1-broken-object-level-authorization/
  - OWASP Multi-Tenant Security Cheat Sheet (filter tenant wajib di lapisan data, tidak bisa ditimpa input): https://cheatsheetseries.owasp.org/cheatsheets/Multi_Tenant_Security_Cheat_Sheet.html
  - ASVS 4.0.3 V4.2.1 (IDOR / akses data di luar hak).
- **Kontrol ideal:** predikat lingkup dirangkai dengan `$and` di **luar** semua filter pengguna, sehingga tidak ada jalur yang bisa menimpanya. Uji properti: untuk spesifikasi acak, setiap baris hasil ∈ lingkup.
- **Perbaikan konkret:**
  - Di `_build_match`, kumpulkan filter pengguna di `user_pre`, lalu `pre = {"$and": [base, scope_clause, date_clause, user_pre]}`.
  - Atau tolak (`ValidationError`/403) filter pada `d.outlet_field` dan `d.brand_field` yang nilainya di luar `scope`. Arahkan pengguna ke `spec.outlet_ids`, yang sudah diiris dengan lingkup di baris 481.
  - Lakukan hal yang sama untuk `brand_field`.
- **Perbaikan data:**
  - Tinjau `ai_pins.spec.source_query.filters` dan `ai_automations.condition.spec.filters` yang memuat `outlet_id`/`brand_id` di luar `outlet_ids` pemiliknya.
  - Nonaktifkan otomasi yang lintas lingkup, dan beri tahu pemilik data bila ada.
- **Tes yang membuktikan perbaikan:**
  - `probe_r3.py E3` dan `probe_r3_tambahan.py` T1 harus menghasilkan `baris_luar == 0` untuk semua dataset.
  - Tambahkan ke `tests/test_ai_agent.py`: Outlet Manager CFS + `filters=[{field: outlet_id, op: eq/in/ne, value: RST}]` → 0 baris RST (atau 403).
- **Terkait:** E-17 (lembur lintas toko, akar yang sama), AM-4 putaran 1, R6-02.

### R3-02 · Tinggi · Pengguna yang dinonaktifkan dari layar tetap dilayani bot WA, otomasi, dan digest Telegram

- **Bukti (kode):**
  - **Cara layar menonaktifkan:** `frontend/src/portals/admin/UsersAdmin/UserDialog.jsx:376-379` mengirim `PATCH /api/admin/users/{id}` dengan `status: "disabled"`. `routers/admin.py:165-189` hanya menulis `status`; `deleted_at` tetap null dan refresh token tidak dicabut.
  - **Web menolak dengan benar:** `core/security.py:83-107` memeriksa `status == "active"`.
  - **Tiga jalur lain tidak memeriksa `status`:**
    - `services/wa_bot/service.py:59-64` `_load_user` hanya memeriksa `deleted_at`, `is_active`, `active`. Dipakai bot (`:272`) dan otomasi (`services/ai/automations.py:286-290`).
    - Jalur bot dan `query_data` membaca dataset langsung (`datasets.run`), bukan lewat API, sehingga `current_user` tidak pernah dievaluasi.
    - `routers/telegram.py:59-67` `/digest` memuat `users` tanpa cek status lalu memanggil `owner_digest_service.send_digest_to_user` (`:278`), yang juga tanpa cek status dan izin. Job harian memeriksa `status: "active"` (`:362`).
- **Eksperimen:** `probe_r3.py` E4.
  - `cfs.area` menautkan WA (`/api/wa/link` + webhook `LINK <kode>`) dan membuat otomasi kondisi dengan kanal app+whatsapp.
  - Admin lalu PATCH `status=disabled`.
  - Hasil: `/api/auth/me` → **401** (benar). Webhook pesan "bantuan" → bot **membalas menu bantuan**; untuk pengguna tak berhak seharusnya dijawab "Akun Anda tidak punya akses bot". `automations.run_one` → "terpenuhi", terkirim ke **app dan whatsapp** (1 pesan WA keluar).
- **Verifikasi:** DE (bot dan otomasi). TK (jawaban data lewat LLM tidak dijalankan karena AI dimatikan di harness; digest Telegram).
- **Akibat:**
  - Karyawan yang keluar dan dinonaktifkan lewat layar tetap menerima ringkasan otomatis berisi data toko di nomor WA pribadinya.
  - Ia tetap bisa bertanya ke bot. Aksi tulis gagal karena eksekutor memanggil API dengan token pengguna dan `current_user` menolak, tetapi **baca** berhasil.
  - Untuk eksekutif dengan langganan digest Telegram, digest kas/omzet grup tetap bisa dipicu dengan `/digest`, lewat R3-12 bahkan oleh siapa saja.
- **CVSS v3.1:** `AV:N/AC:L/PR:L/UI:N/S:U/C:H/I:N/A:N` = **6.5**.
- **Alasan severity:** akses data setelah hak dicabut, bersyarat (pengguna punya tautan WA, otomasi, atau digest). Tinggi.
- **Akar masalah:**
  - Teknis: definisi "pengguna aktif" ada di tiga tempat dengan tiga kriteria berbeda (`deleted_at`; `status`; `is_active`/`active`).
  - Desain: kanal non-HTTP (WA, Telegram, scheduler) tidak melewati `current_user`. Penonaktifan (PATCH) dan penghapusan (DELETE) tidak melakukan hal yang sama: DELETE mencabut refresh token, PATCH tidak.
  - Proses: tidak ada tes "nonaktifkan → semua kanal mati".
- **Standar:**
  - OWASP API2:2023 Broken Authentication: https://owasp.org/API-Security/editions/2023/en/0xa2-broken-authentication/
  - OWASP API5:2023 BFLA: https://owasp.org/API-Security/editions/2023/en/0xa5-broken-function-level-authorization/
  - ASVS 4.0.3 V3.3 (terminasi sesi) dan V4.1.
  - UU PDP 27/2022 Pasal 35–36 (kewajiban menjaga keamanan dan kerahasiaan data pribadi; data karyawan dan pelanggan di ringkasan) — *perlu dikonfirmasi konsultan*: https://peraturan.bpk.go.id/Details/229798/uu-no-27-tahun-2022
- **Kontrol ideal:** satu fungsi `core.security.load_active_user(user_id)` dengan kriteria `deleted_at is None and status == "active"`, dipakai **semua** kanal (HTTP, WA, Telegram, scheduler, AI). Penonaktifan memicu pencabutan: refresh token, `wa_links.status="revoked"`, `ai_automations.enabled=False`, dan `digest_subscriptions.enabled=False`.
- **Perbaikan konkret:**
  - Ganti `wa_bot/service.py:59-64` dengan cek `status == "active"`.
  - Di `routers/telegram.py:64-67` dan `send_digest_to_user`, tambahkan cek status dan izin `owner.digest.manage`.
  - Di `update_user`, bila `status` berubah dari `active`, panggil `revoke_all_refresh_tokens` dan nonaktifkan tautan WA dan otomasi.
  - Validasi `UserUpdateIn.status` sebagai enum (`active|disabled|locked`); saat ini teks bebas (`routers/admin.py:48`).
- **Perbaikan data:** daftar pengguna `status != "active"` yang masih punya `wa_links.status=active`, `ai_automations.enabled=true`, atau `digest_subscriptions.enabled=true`, lalu matikan.
- **Tes:** `probe_r3.py E4` harus menghasilkan bot menjawab "tidak punya akses" dan otomasi `status = skipped/disabled`, dengan 0 WA keluar.
- **Terkait:** A3-20 (higiene RBAC), R3-12, R3-09.

### R3-03 · Tinggi (STORAGE_BACKEND=local) / Rendah (s3) · Stored XSS same-origin lewat unggahan "gambar" `.html`/`.svg`

- **Bukti (kode):** lima endpoint unggah publik mengambil **ekstensi dari nama berkas klien**, dan satu-satunya cek adalah `Content-Type` yang dinyatakan klien (tanpa magic bytes):

  | Endpoint | Lokasi | Izin |
  |---|---|---|
  | menu upload-image | `routers/admin_menu.py:72,83-85` | `admin.cms.write` |
  | rewards upload-image | `routers/admin_loyalty.py:331,342-344` | `admin.loyalty.manage_rewards` |
  | media CMS (tunggal dan massal) | `routers/_cms_advanced/media.py:83-96,146-154` | `admin`,`cms` |
  | unggah CMS | `routers/_admin_cms/uploads.py:61-65` | `admin`,`cms` |

  - `core/object_storage.py:142-148` `store_public` memakai ekstensi itu apa adanya.
  - Berkas tersimpan di root penyimpanan yang sama dengan mount `app.mount("/uploads", StaticFiles(...))` (`server.py:345`). Caddy meneruskan `/uploads/*` ke backend (`deploy/Caddyfile:16`).
  - `StaticFiles` menebak MIME dari ekstensi.
  - CSP `script-src 'self' 'unsafe-inline' 'unsafe-eval'` (`core/middleware.py:31-41`) tidak menghalangi skrip inline.
  - Pembanding yang benar: lampiran privat memakai daftar putih MIME → ekstensi + magic bytes (`services/upload_service.py`).
- **Eksperimen:** `probe_r3.py` E2. Peran kustom dengan `admin.cms.write` mengunggah `menu.html` dengan `Content-Type: image/png`.
  - Hasil: 200. `GET /uploads/aurora-erpfnb/public/menu_images/<uuid>.html` → **200 `text/html; charset=utf-8`**, CSP `unsafe-inline` aktif. `.svg` → `image/svg+xml` (SVG dengan skrip dijalankan bila dibuka langsung).
  - Lewat `/api/files/...` berkas yang sama disajikan sebagai `image/png` + `nosniff`, jadi aman. Hanya jalur statis yang rentan.
- **Verifikasi:** DE.
- **Akibat:**
  - Pemegang izin CMS atau loyalty (biasanya peran Marketing kustom) membuat tautan `https://erp.domain/uploads/.../x.html`.
  - Bila admin membukanya, skrip berjalan di origin ERP, memanggil API dengan cookie httpOnly admin (cek CSRF Origin lolos karena origin sama), dan bisa membuat pengguna SUPER_ADMIN baru.
  - Ini eskalasi hak di dalam grup.
- **CVSS v3.1:** `AV:N/AC:L/PR:H/UI:R/S:C/C:H/I:H/A:N` = **8.1**.
- **Alasan severity:** rubrik "eskalasi hak di dalam grup", bersyarat peran kustom: Tinggi. Dengan s3: Rendah, karena konten tersaji dari origin bucket dengan `Content-Type` gambar.
- **Akar masalah:**
  - Teknis: ekstensi dari klien, tanpa magic bytes.
  - Desain: berkas publik dan aplikasi berbagi origin dan mount statis tanpa header `Content-Disposition`/`nosniff`-by-design. CSP longgar demi build CRA.
  - Proses: validasi unggahan diterapkan per router (5 salinan), bukan lewat satu fungsi.
- **Standar:**
  - OWASP File Upload Cheat Sheet (ekstensi dari daftar putih, validasi konten, sajikan dari domain terpisah): https://cheatsheetseries.owasp.org/cheatsheets/File_Upload_Cheat_Sheet.html
  - ASVS 4.0.3 V12.2.1 dan V12.5.2 (berkas unggahan tidak pernah dieksekusi sebagai HTML/JS).
  - XSS Prevention Cheat Sheet: https://cheatsheetseries.owasp.org/cheatsheets/Cross_Site_Scripting_Prevention_Cheat_Sheet.html
  - CWE-434.
- **Kontrol ideal:** satu fungsi `validate_image(upload)`: magic bytes (Pillow `verify()`), ekstensi diturunkan dari MIME hasil deteksi, SVG ditolak atau disanitasi. Berkas publik disajikan dengan `Content-Type` dari catatan `files`. CSP tanpa `unsafe-inline` untuk skrip (nonce/hash).
- **Perbaikan konkret:**
  - Pakai pemetaan `ALLOWED_MIME → ext` milik `upload_service` di kelima endpoint dan abaikan `Path(file.filename).suffix`.
  - Hapus atau ganti mount `/uploads` untuk prefiks `public/` dengan route yang memakai `content_type` tercatat (sudah ada: `/api/files`).
  - Sementara itu, di Caddy tambahkan `header /uploads/* Content-Security-Policy "default-src 'none'; sandbox"` dan `Content-Disposition: attachment` untuk ekstensi non-gambar.
- **Perbaikan data:** cari `files.storage_path` berakhiran selain `.jpg/.jpeg/.png/.webp/.gif/.pdf`, dan cari berkas di `public/` yang isinya bukan gambar (cek magic bytes). Karantina.
- **Tes:** `probe_r3.py E2` harus memberi unggah `.html` → 422, dan jalur statis untuk berkas publik tidak pernah `text/html`.
- **Terkait:** E-01 (mount statis yang sama), R3-05, R3-19.

### R3-04 · Tinggi · Form reservasi publik: mass assignment DP/member/brand/source dan operator NoSQL tersimpan

- **Bukti (kode):**
  - `routers/reservations.py:39-61`: `payload: dict` tanpa skema. Hanya kehadiran field wajib dan `pax ≥ 1` dicek. `outlet_id` dipakai langsung di `find_one({"id": payload["outlet_id"]})` (`:54`).
  - `services/_reservation/crud.py:92-128` menyalin dari payload publik: `member_id`, `brand_id`, `deposit_amount`, `deposit_status`, `dp_deadline`, `dp_payment_method`, `dp_reference`, `source`.
  - `services/_reservation/status.py:90-96`: batal dengan DP `paid` → `refunded`; no-show → `forfeited`.
  - `services/_reservation/reports.py:110-130` menjumlahkan deposit per status di laporan deposit.
- **Eksperimen:** `probe_r3.py` E7, anonim.
  - Reservasi CFS dengan `deposit_status=paid`, `deposit_amount=5000000`, `dp_reference="TRF-PALSU"`, `member_id` pelanggan nyata, `brand_id="brand-lain"`, `source="pos"` → **200, semua tersimpan**, dan tampil di daftar manajer CFS.
  - Batal → `deposit_status=refunded`.
  - Kedua, `outlet_id={"$ne": null}` → **200**. `find_one` cocok dengan outlet pertama, dan **`outlet_id` tersimpan sebagai dokumen `{"$ne": None}`**.
- **Verifikasi:** DE. Penyimpanan kunci berawalan `$` di MongoDB 7 nyata *perlu dikonfirmasi* (lihat §7); operasi pencocokan operator berlaku sama.
- **Akibat:**
  - Siapa pun di internet dapat menyuntikkan reservasi "DP lunas" dengan nominal bebas. Staf melihatnya sebagai sudah dibayar.
  - Laporan deposit berubah (paid/refunded/forfeited).
  - Reservasi dapat ditautkan ke member orang lain, mencemari riwayat CRM, dan diberi `source=pos` untuk mengelabui analitik kanal.
  - Dokumen dengan `outlet_id` bukan string merusak agregasi dan filter lingkup.
- **CVSS v3.1:** `AV:N/AC:L/PR:N/UI:N/S:U/C:N/I:L/A:N` = **5.3**.
- **Alasan severity:** rubrik "korupsi data yang mengubah laporan", oleh anonim → Tinggi. Tidak ada jurnal otomatis, jadi tidak Kritis (E-26).
- **Akar masalah:**
  - Teknis: `payload: dict` di endpoint publik.
  - Desain: satu fungsi `create_reservation` melayani staf dan publik tanpa daftar field per pemanggil.
  - Proses: 6 dari 13 route publik non-GET menerima `dict` mentah (reservasi, lamaran, analytics ×2, telegram, error klien).
- **Standar:**
  - OWASP API3:2023 BOPLA (mass assignment): https://owasp.org/API-Security/editions/2023/en/0xa3-broken-object-property-level-authorization/
  - Mass Assignment Cheat Sheet: https://cheatsheetseries.owasp.org/cheatsheets/Mass_Assignment_Cheat_Sheet.html
  - OWASP WSTG NoSQL Injection: https://owasp.org/www-project-web-security-testing-guide/latest/4-Web_Application_Security_Testing/07-Input_Validation_Testing/05.6-Testing_for_NoSQL_Injection
  - API6:2023: https://owasp.org/API-Security/editions/2023/en/0xa6-unrestricted-access-to-sensitive-business-flows/
- **Kontrol ideal:** model Pydantic `PublicReservationIn` (str/int/date ketat, `extra="forbid"`) dengan daftar putih `outlet_id, reservation_date, reservation_time, pax, customer_name, customer_phone, customer_email, occasion, special_requests`. Server menetapkan `deposit_status="none"`, `source="website"`, `member_id=None`, dan `brand_id` dari outlet.
- **Perbaikan konkret:** di `routers/reservations.py:39-61`, ganti `payload: dict` dengan model tersebut, lalu panggil `create_reservation(model.model_dump(), ...)`. Di `crud.create_reservation`, tambahkan parameter `trusted: bool` yang menentukan field DP/member/brand mana yang boleh dari payload.
- **Perbaikan data:**
  - `reservations` dengan `created_by=None` (publik) dan `deposit_status != "none"` atau `source != "website"` atau `member_id` terisi: tinjau manual.
  - `outlet_id` bertipe bukan string: hapus atau perbaiki.
- **Tes:** `probe_r3.py E7`: deposit tetap `none`, `outlet_id` dict → 422.
- **Terkait:** E-26 (DP hanya status, Tinggi), R3-10 (nama tamu menjadi formula), R3-14.

### R3-05 · Sedang (perluasan E-01; Rendah bila s3) · Lampiran yang dihapus dan berkas ekspor AI (mis. gaji) tetap tersaji anonim di `/uploads`

- **Bukti (kode):**
  - `services/upload_service.py:304-316` `delete_attachment` hanya menyetel `deleted_at`; berkas tidak dihapus dari penyimpanan.
  - `services/ai/agent/executor.py:109-114` menyimpan ekspor agen di `aurora-erpfnb/private/ai/<yyyy-mm>/<uuid>-<nama>`, di bawah mount statis yang sama (`server.py:345`).
  - `routers/ai_agent.py:175-180` mengunduh tanpa memeriksa `deleted_at` (hanya pemilik).
  - `list_attachments` (`upload_service.py:286-301`) tanpa filter pengguna/toko dan mengembalikan `storage_path`.
- **Eksperimen:** `probe_r3.py` E1.
  - `cfs.manager` mengunggah PDF "rekening koran" → anonim `GET /uploads/<path>` **200**, isi identik.
  - Setelah `DELETE /api/uploads/{id}` (200) → anonim masih **200**.
  - Berkas ekspor AI `…/private/ai/…-gaji.csv` → anonim **200**, isi identik.
  - `rst.manager` melihat lampiran CFS lengkap dengan `storage_path` di `/api/uploads/list`.
  - Path traversal (`/uploads/../server.py`, `%2e%2e`, `..%2f`) → 404/400. `/api/files/<path privat>` → 404.
- **Verifikasi:** DE.
- **Akibat:**
  - Penghapusan oleh pengguna (mis. KTP atau rekening koran yang salah unggah) tidak menghapus berkas.
  - Siapa pun yang pernah melihat daftar atau tautan tetap bisa mengunduh tanpa login.
  - Ekspor AI (data gaji, penjualan) memperluas kelas data di jalur E-01. Path AI tidak dibuka API (UUID), jadi eksposurnya butuh kebocoran tautan (riwayat peramban, log proxy, tangkapan layar).
- **CVSS v3.1:** `AV:N/AC:H/PR:N/UI:N/S:U/C:H/I:N/A:N` = **5.9**.
- **Alasan severity:** Sedang sebagai perluasan. Payung E-01 tetap Kritis untuk `local`.
- **Akar masalah:**
  - Teknis: soft delete tanpa hapus objek; mount statis di luar dependensi auth.
  - Desain: "privat" ditentukan oleh prefiks path, bukan oleh jalur penyajian.
  - Proses: retensi berkas (`on_delete`) baru ada untuk `ai_files`, tidak untuk `attachments`.
- **Standar:**
  - File Upload Cheat Sheet (simpan di luar webroot): https://cheatsheetseries.owasp.org/cheatsheets/File_Upload_Cheat_Sheet.html
  - ASVS 4.0.3 V12.5.1.
  - UU PDP 27/2022 Pasal 43–44 (penghapusan/pemusnahan data pribadi) — *perlu dikonfirmasi konsultan*.
- **Kontrol ideal:** tidak ada mount statis untuk `private/`. Unduhan hanya lewat route ber-auth dengan cek pemilik/toko. Hapus = hapus objek (atau pindah ke karantina dengan retensi).
- **Perbaikan konkret:**
  - Batasi `StaticFiles` ke subdirektori `public/` atau hapus mount (ikuti P0-1 putaran 1).
  - `delete_attachment` memanggil `object_storage.delete_object`.
  - `list_attachments` difilter `uploaded_by == user.id` atau lingkup toko, tanpa `storage_path` di respons.
  - `download_file` AI menolak `deleted_at`.
- **Perbaikan data:** pindai root penyimpanan untuk berkas yang catatannya `deleted_at != null`, lalu hapus.
- **Tes:** `probe_r3.py E1`: anonim → 401/404, setelah hapus → 404.
- **Terkait:** E-01, A3-01, R3-03.

### R3-06 · Sedang · Rekonsiliasi AI kas kecil dan transfer tanpa lingkup toko

- **Bukti (kode):**
  - `routers/ai_finance.py:104-107` (`/reconcile/petty-cash`, izin `outlet.petty_cash.read` dimiliki OUTLET_STAFF, OUTLET_MANAGER, EXECUTIVE) dan `:110-113` (`/reconcile/transfers`, izin `inventory.view`, dimiliki juga KITCHEN_STAFF, BAR_STAFF, FLOOR_STAFF, dan peran inventory/procurement menurut snapshot).
  - `services/ai_finance/reconcile.py:341-346`: query tanpa `user`; `outlet_id` dari query diterima mentah.
  - `reconcile.py:382-387`: semua transfer grup.
  - Fungsi lain di modul yang sama (`three_way`, `inventory_vs_gl`, `non_cash`) juga tidak memakai `user` untuk lingkup, tetapi dijaga izin finance tingkat grup.
- **Eksperimen:**
  - `scan_bopla.py`: OUTLET_STAFF@CFS dan `cfs.manager` → `/api/ai/finance/reconcile/petty-cash` 200 dengan 6 baris toko lain. `?outlet_id=RST` → baris RST.
  - `probe_r3_tambahan.py` T2: kas kecil 7 toko (kolom `saldo_buku`, `saldo_gl`, `selisih`, `keterangan`). Transfer 8 baris, 4 tidak melibatkan CFS.
  - T3 (E-42): daftar PR dibatasi (CFS saja; `?outlet_id=RST` → 403), tetapi `GET /api/procurement/prs/export/xlsx` memuat PR **7 toko**, dan `?outlet_id=RST` → 200 berisi RST (`routers/procurement.py:47-61` tidak meneruskan `user`).
- **Verifikasi:** DE.
- **Akibat:** staf kasir/outlet melihat saldo kas kecil, saldo GL, dan catatan selisih semua toko, serta arus transfer barang antar toko. Bocornya terbatas pada ringkasan.
- **CVSS v3.1:** `AV:N/AC:L/PR:L/UI:N/S:U/C:L/I:N/A:N` = **4.3**.
- **Alasan severity:** Sedang, konsisten dengan E-42.
- **Akar masalah:** sama dengan R3-01. Modul AI Finance ditulis untuk peran finance grup, lalu izinnya diperluas ke `outlet.petty_cash.read` tanpa menambah lingkup.
- **Standar:**
  - API1:2023: https://owasp.org/API-Security/editions/2023/en/0xa1-broken-object-level-authorization/
  - Multi-Tenant Cheat Sheet: https://cheatsheetseries.owasp.org/cheatsheets/Multi_Tenant_Security_Cheat_Sheet.html
- **Kontrol ideal:** setiap fungsi `reconcile.*` menerima `user` dan memanggil `resolve_outlet_filter(user, outlet_id)`.
- **Perbaikan konkret:**
  - `petty_cash`: `ids = resolve_outlet_filter(user, outlet_id)` → `q["outlet_id"] = {"$in": ids}`.
  - `transfers`: filter `$or: [{from_outlet_id: {$in}}, {to_outlet_id: {$in}}]`.
  - `export_prs_xlsx`: salin logika lingkup `list_prs` (`procurement.py:22-41`) dan teruskan `outlet_ids`.
- **Perbaikan data:** tidak ada.
- **Tes:** `scan_bopla.py` dengan `luar_lingkup == 0` dan T2/T3 `toko_luar == 0`.
- **Terkait:** E-42, R3-01, R6-02.

### R3-07 · Sedang · Lockout login tembus dengan request paralel; rate limit per-IP tembus bila XFF dapat dipalsukan

- **Bukti (kode):**
  - `services/auth_service.py:61-76`: hitungan gagal dibaca dari dokumen `user` yang diambil sebelum bcrypt, lalu ditulis `failed_login_count = lama + 1` (read-modify-write, bukan `$inc`).
  - `core/middleware.py:19-24` `client_ip`: XFF paling kanan sesuai `TRUSTED_PROXY_HOPS`.
- **Eksperimen:**
  - E5 (pengguna kustom): 20 percobaan salah **paralel** → `failed_login_count=1`, tidak terkunci, login benar sesudahnya 200. Pembanding: 6 percobaan **berurutan** → percobaan ke-6 `ACCOUNT_LOCKED` (lockout berfungsi bila berurutan).
  - E6: 32 percobaan dari satu IP → 2×429 (batas 30/menit berfungsi). 32 percobaan dengan XFF berganti → **0×429** saat backend dipanggil tanpa proxy.
- **Verifikasi:** DE. Di MongoDB nyata jendela lomba sama: `find_one` semua request terjadi sebelum `update_one` pertama karena bcrypt memblokir loop di antaranya (lihat R3-08).
- **Akibat:**
  - Lockout per akun tidak menahan penebakan paralel.
  - Di topologi Caddy langsung, sisa pertahanan adalah 30 percobaan/menit/IP. Dengan banyak IP (IPv6 /64, botnet) penebakan sandi admin berjalan tanpa penguncian.
  - Di mode nginx "VPS bersama" atau dari IP privat yang dipercaya Caddy, XFF palsu membuat rate limit per-IP juga hilang (§2).
  - Kebijakan kekuatan sandi (`validate_password_strength`) tetap menjadi penghalang utama.
- **CVSS v3.1:** `AV:N/AC:H/PR:N/UI:N/S:U/C:L/I:L/A:N` = **4.8** (lapisan pertahanan hilang; sukses butuh sandi lemah).
- **Alasan severity:** Sedang. Naik ke Tinggi pada topologi XFF dapat dipalsukan.
- **Akar masalah:**
  - Teknis: read-modify-write tanpa operasi atomik.
  - Desain: lockout dan rate limit di memori proses; tidak ada pembatas per-akun yang atomik.
  - Proses: tidak ada uji konkurensi untuk kontrol keamanan. Putaran 1 mencatat lockout sebagai kontrol yang bekerja (A3 §kontrol) berdasarkan baca kode.
- **Standar:**
  - OWASP API2:2023: https://owasp.org/API-Security/editions/2023/en/0xa2-broken-authentication/
  - Authentication Cheat Sheet (account lockout): https://cheatsheetseries.owasp.org/cheatsheets/Authentication_Cheat_Sheet.html
  - ASVS 4.0.3 V2.2.1.
  - CWE-362 dan CWE-307.
- **Kontrol ideal:**
  - `find_one_and_update({"id": uid}, {"$inc": {"failed_login_count": 1}}, return_document=AFTER)`, lalu kunci bila hasil ≥ 5.
  - Batas per akun di samping per IP.
  - Rate limit di proxy tepi (Caddy `rate_limit` atau nginx `limit_req`), bukan hanya di memori backend.
- **Perbaikan konkret:**
  - `auth_service.py:68-76` → `$inc` atomik + `$set locked_until` bersyarat (`{"failed_login_count": {"$gte": 4}}`).
  - Caddy: `trusted_proxies static 127.0.0.1/32 <subnet docker>`, bukan `private_ranges`.
  - Mode nginx: `client_ip` hanya mempercayai XFF bila peer = gateway docker.
- **Perbaikan data:** tidak ada.
- **Tes:** `probe_r3.py E5` dengan `failed_login_count ≥ 5` dan `terkunci=True` setelah 20 paralel. E6 dijalankan dengan proxy di depan.
- **Terkait:** R3-08, R3-16, R3-17.

### R3-08 · Sedang · bcrypt sinkron di event loop tunggal: login pelanggan (tanpa lockout) membekukan seluruh API

- **Bukti (kode):**
  - `core/security.py` / `auth_service.py` memanggil verifikasi bcrypt (cost 12, ±216 ms) **sinkron** di handler async. `services/customer_service.py:160-183` (passlib) juga.
  - Satu worker uvicorn (compose).
  - Login pelanggan tidak punya lockout. Registrasi pelanggan terbuka (`/api/loyalty/register`, bucket `public_form`).
  - `POST /api/auth/change-password` tanpa lockout.
- **Eksperimen:** E5b mengukur jeda event loop dengan tik 10 ms selama 10 login pelanggan salah paralel.
  - **Jeda maksimum 2.222 ms** (ideal ±10 ms). 10 login selesai 2,24 s, berurutan (tidak paralel).
  - 12 percobaan ganti sandi salah → 12×401, sesi tetap aktif (tanpa penguncian).
- **Verifikasi:** DE.
- **Akibat:**
  - Setiap login gagal menahan **semua** pengguna ±216 ms.
  - Dengan batas 30/menit/IP, satu IP memakan ±11 % waktu loop. **±9 IP** cukup untuk membuat ERP tidak responsif (POS, approval, semua).
  - Penyerang tidak perlu akun: cukup email pelanggan, atau email ERP pada `/api/auth/login`.
  - Pemegang token curian dapat menebak sandi lama lewat change-password tanpa penguncian (dibatasi bucket `api` 1.000/menit).
- **CVSS v3.1:** `AV:N/AC:H/PR:N/UI:N/S:U/C:N/I:N/A:H` = **5.9**.
- **Alasan severity:** Sedang (ketersediaan).
- **Akar masalah:**
  - Teknis: fungsi CPU-berat di loop async.
  - Desain: satu proses, satu loop untuk semua kanal.
  - Proses: uji beban tidak mencakup jalur gagal-login.
- **Standar:**
  - OWASP API4:2023 Unrestricted Resource Consumption: https://owasp.org/API-Security/editions/2023/en/0xa4-unrestricted-resource-consumption/
  - Password Storage Cheat Sheet (biaya hash vs DoS): https://cheatsheetseries.owasp.org/cheatsheets/Password_Storage_Cheat_Sheet.html
- **Kontrol ideal:** verifikasi hash di thread pool dengan semafor (mis. maks 4 bersamaan), lockout per akun pelanggan, `--workers ≥ 2`.
- **Perbaikan konkret:**
  - `await anyio.to_thread.run_sync(bcrypt.checkpw, ...)` di `verify_password` (ERP dan pelanggan).
  - Lockout dan `$inc` untuk `customers`.
  - Lockout atau penundaan bertingkat di `change_password`.
- **Tes:** `probe_r3.py E5b` dengan `jeda_loop_maks_ms < 100`.
- **Terkait:** R3-07, R3-16.

### R3-09 · Sedang · Access token 24 jam tidak dicabut saat logout/reset; reuse refresh tidak mencabut rantai

- **Bukti (kode):**
  - `core/constants.py:28` `ACCESS_TOKEN_DEFAULT_MINUTES = 1440`.
  - `services/auth_service.py` `logout` hanya mencabut refresh token; tidak ada daftar cabut `jti`/`token_version`.
  - `refresh_session` (`:114-148`) menolak refresh yang sudah dipakai, tetapi tidak mencabut penerusnya.
  - Token agen AI dicetak 24 jam (`services/ai/agent/executor.py:68-70`).
- **Eksperimen:** E14.
  - Bearer access token setelah logout → `/api/auth/me` **200**.
  - Setelah admin reset sandi pengguna → token lama **200**.
  - Refresh lama setelah logout → 401 (benar). Reuse refresh → 401 (benar), tetapi refresh **penerus** tetap 200 (rantai tidak dicabut).
- **Verifikasi:** DE.
- **Akibat:** token yang dicuri (XSS R3-03, perangkat bersama, log) berlaku sampai 24 jam meski korban logout atau admin mereset sandinya. Deteksi reuse tidak mengusir pencuri yang sudah memegang refresh penerus.
- **CVSS v3.1:** `AV:N/AC:H/PR:N/UI:N/S:U/C:L/I:L/A:N` = **4.8**.
- **Alasan severity:** Sedang. Menonaktifkan pengguna tetap efektif karena `current_user` memeriksa status tiap request.
- **Akar masalah:**
  - Teknis: JWT tanpa klaim versi.
  - Desain: TTL access token disamakan dengan "sesi kerja satu hari", padahal sudah ada refresh 7 hari.
  - Proses: tidak ada tes logout → token lama.
- **Standar:**
  - Session Management Cheat Sheet: https://cheatsheetseries.owasp.org/cheatsheets/Session_Management_Cheat_Sheet.html
  - ASVS 4.0.3 V3.3.1 (logout/expiry membatalkan token) dan V3.3.3 (akhiri sesi lain setelah ganti sandi).
  - API2:2023.
  - CWE-613.
- **Kontrol ideal:** access token 10–15 menit, `users.token_version` (atau `password_changed_at`) diperiksa di `current_user` (yang sudah memuat ulang dokumen pengguna, jadi tanpa query tambahan), dan pencabutan seluruh keluarga refresh saat reuse.
- **Perbaikan konkret:**
  - Tambahkan klaim `tv` dan bandingkan dengan `user.token_version` di `current_user`.
  - Naikkan `token_version` di `logout_all`, `change_password`, `reset_password`, dan PATCH status.
  - Turunkan `ACCESS_TOKEN_MINUTES` ke 15.
  - Saat reuse terdeteksi: `refresh_tokens.update_many({"family": fam}, revoke)`.
- **Tes:** `probe_r3.py E14` dengan `/me` setelah logout/reset = 401 dan penerus setelah reuse = 401.
- **Terkait:** A3-20, R3-02, R3-03.

### R3-10 · Sedang · Formula injection: data form publik menjadi formula aktif di ekspor XLSX/CSV

- **Bukti (kode):**
  - `services/ai/agent/datasets.py:668-692` `to_file`: `pd.ExcelWriter(engine="xlsxwriter")` dengan opsi bawaan `strings_to_formulas=True`; CSV memakai `df.to_csv` tanpa prefiks.
  - `routers/data_management.py:259-300` `_export_xlsx` (xlsxwriter `write`).
  - Tidak ada fungsi escape `= + - @` di eksportir mana pun (grep: 0).
- **Eksperimen:** E10. Reservasi publik dengan `customer_name='=HYPERLINK("https://contoh.invalid/x","Klik")'` → 200.
  - Ekspor dataset `reservations` (xlsx) oleh `rst.manager` → sel bertipe **formula (`f`)**.
  - Ekspor Data Management xlsx → sel formula (`f`).
  - CSV: nilai dikutip (karena koma), tetapi Excel tetap mengevaluasi field CSV berawalan `=` (TK). Detektor skrip hanya mencari baris berawalan `=`, sehingga 0.
- **Verifikasi:** DE (xlsx), TK (csv).
- **Akibat:** penyerang anonim menanam formula di nama tamu, lamaran, atau nama pelanggan. Saat staf membuka ekspor, `HYPERLINK`/`WEBSERVICE` dapat mengirim isi sel lain ke server luar atau mengarahkan ke phishing. Excel modern memberi peringatan untuk beberapa fungsi, jadi tetap butuh interaksi.
- **CVSS v3.1:** `AV:N/AC:L/PR:N/UI:R/S:C/C:L/I:L/A:N` = **6.1**.
- **Alasan severity:** Sedang.
- **Akar masalah:**
  - Teknis: opsi bawaan xlsxwriter.
  - Desain: tidak ada fungsi ekspor tunggal; ada lebih dari 10 eksportir: `excel_export_service`, `excel_reports_service`, `datasets.to_file`, `reconcile.to_report`, `data_management`, `tax`, `anomalies`, dst.
  - Proses: data dari kanal publik tidak ditandai tak tepercaya.
- **Standar:**
  - OWASP CSV Injection: https://owasp.org/www-community/attacks/CSV_Injection
  - CWE-1236.
  - ASVS 4.0.3 V5.3 (output encoding sesuai konteks).
- **Kontrol ideal:** semua ekspor lewat satu helper: `Workbook(options={"strings_to_formulas": False})` untuk xlsx, dan prefiks `'` untuk sel teks berawalan `= + - @ \t \r` di CSV.
- **Perbaikan konkret:**
  - `pd.ExcelWriter(buf, engine="xlsxwriter", engine_kwargs={"options": {"strings_to_formulas": False}})` di `to_file` dan `data_management`.
  - Fungsi `core/export_safe.py::safe_cell()` untuk CSV.
  - Grep `xlsxwriter|openpyxl|to_csv` untuk eksportir lain.
- **Tes:** `probe_r3.py E10` dengan `xlsx_sel_formula == []` dan CSV berprefiks `'`.
- **Terkait:** R3-04, R3-14.

### R3-11 · Sedang · Endpoint publik tanpa kuota/ukuran dan koleksi tanpa retensi

- **Bukti (kode):**
  - `routers/_cms_advanced/analytics.py:19-36` `POST /api/admin/cms/analytics/track` **tanpa auth**, `payload: dict`, upsert ke `content_analytics_daily` dengan `content_id` bebas.
  - Path ini tidak ada di `PUBLIC_FORM_PATHS` (`core/middleware.py:142-147`), jadi masuk bucket `api` 1.000/menit/IP.
  - `core/collections.py:182`: `content_analytics_daily` tanpa `retention`.
  - `server.py:365-373` `POST /api/errors/client` publik, mencatat pesan ke log (bucket `api`).
  - Tidak ada batas ukuran body di aplikasi maupun Caddyfile. Mode nginx: 25 MB.
- **Eksperimen:** E8.
  - 30 request × 200 KB → **30×200, 30 dokumen, 6,0 MB tersimpan** dalam 0,16 s.
  - Payload operator (`content_type: {"$gt": ""}`) → **200**.
  - Pembanding: `/api/public/analytics/track` → 5×200 lalu 429 (kuota `public_form` bekerja).
- **Verifikasi:** DE.
- **Akibat:** satu IP dapat menulis ±1.000 dokumen × ukuran bebas per menit. Disk Mongo dan backup terisi, dan analitik CMS tercemar. Dokumen dengan kunci operator merusak agregasi.
- **CVSS v3.1:** `AV:N/AC:L/PR:N/UI:N/S:U/C:N/I:L/A:L` = **6.5**.
- **Alasan severity:** Sedang.
- **Akar masalah:**
  - Teknis: endpoint duplikat ("admin" + publik) dengan perlakuan limiter berbeda.
  - Desain: daftar `PUBLIC_FORM_PATHS` ditulis tangan, tidak diturunkan dari "route tanpa auth".
  - Proses: retensi baru diwajibkan untuk koleksi baru.
- **Standar:**
  - API4:2023: https://owasp.org/API-Security/editions/2023/en/0xa4-unrestricted-resource-consumption/
  - API8:2023 Security Misconfiguration: https://owasp.org/API-Security/editions/2023/en/0xa8-security-misconfiguration/
- **Kontrol ideal:** semua route publik non-GET otomatis masuk bucket ketat, berdasarkan inventaris route (auth = publik). Body ≤ 4 KB untuk pelacakan. Skema Pydantic. Retensi 400 hari untuk agregat analitik.
- **Perbaikan konkret:**
  - Hapus `/api/admin/cms/analytics/track` (frontend memakai yang publik) atau masukkan ke `PUBLIC_FORM_PATHS`.
  - Model `TrackIn(content_type: Literal[...], content_id: constr(max_length=64))`.
  - `request_body { max_size 10MB }` di Caddyfile.
  - `Retention("date", 400)` untuk `content_analytics_daily`.
  - `/api/errors/client`: batasi panjang pesan dan bucket `public_form`.
- **Perbaikan data:** hapus dokumen `content_analytics_daily` dengan `content_id` > 64 karakter atau bertipe non-string.
- **Tes:** `probe_r3.py E8` dengan 429 setelah ≤ 5 request dan 413/422 untuk body besar.
- **Terkait:** R3-12, R3-14.

### R3-12 · Sedang · Webhook Telegram tanpa rahasia bawaan dan dikecualikan dari rate limit: digest berat dipicu tanpa batas

- **Bukti (kode):**
  - `routers/telegram.py:20-28` memeriksa `TELEGRAM_WEBHOOK_SECRET` **hanya bila diisi**. `deploy/env.production.example:47` mengomentarinya.
  - `core/middleware.py:139` `EXCLUDED` memuat `/api/telegram/webhook`.
  - `/digest` (`:55-67`) memanggil `build_digest_payload` (agregasi penjualan, AP, kas, anomali, approval) untuk langganan yang `target`-nya cocok dengan `chat_id` di payload.
- **Eksperimen:** E18. 40 update palsu `/digest` dengan `chat_id` langganan uji → **40×200, digest dipicu 40×**. Fungsi kirim di-monkeypatch; tidak ada panggilan keluar.
- **Verifikasi:** DE.
- **Akibat:**
  - Siapa pun yang tahu atau menebak `chat_id` pelanggan digest dapat membanjiri chat eksekutif. Isinya tetap ke chat terdaftar, tidak ke penyerang.
  - Setiap update memicu agregasi berat tanpa kuota, sehingga menjadi amplifikasi DoS.
  - Digabung R3-02: digest juga terkirim untuk pengguna yang sudah dinonaktifkan.
- **CVSS v3.1:** `AV:N/AC:L/PR:N/UI:N/S:U/C:N/I:N/A:L` = **5.3**.
- **Alasan severity:** Sedang. Dinaikkan dari E-70 (Rendah) karena pengecualian rate limit dan biaya per update terbukti.
- **Akar masalah:**
  - Teknis: rahasia opsional.
  - Desain: pengecualian limiter dibuat agar Telegram tidak *retry storm*, padahal penolakan bisa tetap 200.
  - Proses: contoh `.env` tidak mewajibkan rahasia.
- **Standar:**
  - API8:2023: https://owasp.org/API-Security/editions/2023/en/0xa8-security-misconfiguration/
  - API10:2023 Unsafe Consumption of APIs: https://owasp.org/API-Security/editions/2023/en/0xaa-unsafe-consumption-of-apis/
- **Kontrol ideal:** webhook mati (404) bila rahasia kosong; verifikasi `compare_digest` seperti WA (`routers/whatsapp_bot.py`); bucket khusus 60/menit; cooldown `/digest` per langganan (mis. 1×/10 menit).
- **Perbaikan konkret:**
  - `if not expected: return ok_envelope({"ignored": True})`.
  - `hmac.compare_digest`.
  - Hapus dari `EXCLUDED` dan buat bucket `webhook`.
  - Simpan `last_manual_digest_at` per langganan.
  - Wajibkan `TELEGRAM_WEBHOOK_SECRET` di `install.sh` bila token bot diisi.
- **Tes:** `probe_r3.py E18`: tanpa rahasia → digest 0×; dengan rahasia benar, maksimal 1× per cooldown.
- **Terkait:** E-70, A3-22, R3-02.

### R3-13 · Sedang · Jejak audit tidak mencakup ekspor/impor massal, kegagalan login, dan aksi bot/otomasi

- **Bukti (kode):** pemetaan 16 modul sensitif.
  - **Teraudit:**
    - login sukses dan logout (`auth_service.py:103,164`);
    - ganti sandi (`:181`);
    - CRUD pengguna/peran (`routers/admin.py`, 9 titik);
    - unggah/hapus lampiran (`upload_service.py:187,316`);
    - aksi AI (`agent/actions.py`, 4);
    - pengaturan sistem tanpa nilai (`_system_settings/crud.py:101,115,125`);
    - backup/restore (`data_management.py:431,471`).
  - **Tidak teraudit:**
    - `POST /api/admin/data/export` (`data_management.py:182-207`, ekspor koleksi apa pun termasuk `users`; E-57);
    - `POST /import` (hanya `logger.info`, `:391`);
    - `POST /delete` (hanya `logger.warning`, `:543`; E-05);
    - ekspor dataset AI dan ekspor laporan/PR (`datasets.to_file`, `procurement.py:47`, `hr.py:312`);
    - login **gagal** (hanya counter, tanpa IP/waktu);
    - tautan WA, pesan bot, dan eksekusi otomasi (`wa_bot`, `automations.py`: 0).
  - `audit_log` berumur 180 hari lalu diarsipkan (`core/collections.py:213`). Ini bekerja, tetapi arsip juga membawa hash sandi (E-04).
- **Verifikasi:** TK.
- **Akibat:**
  - Kebocoran massal (unduhan seluruh koleksi pelanggan/karyawan) tidak meninggalkan jejak siapa, kapan, dan apa.
  - Percobaan brute force tidak terlihat di log audit.
  - Pemberitahuan insiden UU PDP (Pasal 46, 3×24 jam) sulit tanpa jejak akses — *perlu dikonfirmasi konsultan*.
- **CVSS:** n/a (kontrol detektif).
- **Alasan severity:** Sedang.
- **Akar masalah:**
  - Teknis: audit dipanggil manual per handler.
  - Desain: tidak ada kelas peristiwa "akses data massal".
  - Proses: tidak ada daftar peristiwa wajib-audit.
- **Standar:**
  - OWASP Logging Cheat Sheet (peristiwa yang wajib dicatat: kegagalan autentikasi, akses data sensitif, ekspor): https://cheatsheetseries.owasp.org/cheatsheets/Logging_Cheat_Sheet.html
  - ASVS 4.0.3 V7.2.1 (semua keputusan autentikasi dicatat) dan V7.1.
- **Kontrol ideal:** dekorator `@audited("export", entity=...)` untuk semua route yang mengembalikan berkas atau `per_page > N`; peristiwa `auth.login_failed` (email ter-hash, IP, UA); laporan audit "akses data massal".
- **Perbaikan konkret:**
  - Tambahkan `audit.log(..., action="export", after={"collections": ..., "format": ...})` di `export_data`, `import_data`, `delete_data`, `_out(export=...)`, dan `to_file`.
  - `audit_log(action="login_failed")` di cabang gagal `auth_service.login`.
  - Tambahkan audit di `wa_bot` (`link`/`unlink`) dan `automations.run_one`.
- **Tes:** setelah ekspor DM, `audit_log` memuat 1 entri `export`.
- **Terkait:** E-04, E-05, E-57.

### R3-14 · Sedang · Siklus hidup PII pelanggan/tamu/pelamar: tanpa retensi, tanpa hak subjek, PII di teks log, input lamaran tak divalidasi

- **Bukti (kode):**
  - **Retensi** (`core/collections.py`): `customers` (:164), `reservations` (:168), `job_applications` (:162), `wa_links` (:206), dan `refresh_tokens` (:217) **tanpa** `retention`. `wa_messages` dan data AI ikut `ai_policy`, yang secara bawaan menyimpan selamanya bila `retention_days` kosong (:43).
  - **Hak subjek:** `services/ai/privacy.py:118` `delete_my_data` hanya untuk data AI pengguna ERP. Pelanggan loyalty tidak punya ekspor/hapus data (`routers/loyalty.py`: tidak ada route), dan tidak ada OTP/lupa sandi meski komentar SEC-03 (`customer_service.py:214`) mengandalkannya.
  - **Log:** `services/job_application_service.py:70` mencatat nama dan email pelamar di **teks** pesan. Redaksi `core/logging_config.py` hanya berdasarkan nama kunci, jadi tidak tersaring.
  - **Lamaran publik:** `routers/public_content.py:279-292` `payload: dict`, lalu `create_application` tanpa validasi (`cv_url` bebas `:57`).
  - **LLM:** 26 modul memanggil LLM dan hanya `agent/tools.py` yang menyamarkan, dengan `mask_pii` bawaan mati (E-56). Impor cerdas mengirim 6 baris contoh per kolom (`smart_import/mapping.py:343-351`).
- **Eksperimen:**
  - E17: lamaran dengan `cv_url="javascript:…"`, `job_id={"$ne": null}`, `phone` 5.000 karakter → **200, semua tersimpan** (`job_title` menjadi "General Application"). `cv_url` belum dirender di frontend (grep 0), jadi XSS belum terjangkau.
  - E9: tidak menangkap baris log lamaran karena konfigurasi logger di harness. Bukti log tetap TK.
- **Verifikasi:** TK + DE (lamaran).
- **Akibat:**
  - Data pribadi pelanggan, tamu, dan pelamar disimpan tanpa batas waktu dan tanpa mekanisme bagi subjek untuk meminta akses atau penghapusan.
  - Pelamar yang ditolak tetap tersimpan.
  - Log aplikasi (30 hari) memuat PII pelamar.
- **CVSS:** n/a (kepatuhan).
- **Alasan severity:** Sedang.
- **Akar masalah:**
  - Teknis: registri retensi belum diisi untuk koleksi CRM/HR publik.
  - Desain: hak subjek hanya dipikirkan untuk modul AI.
  - Proses: tidak ada inventaris pemrosesan data pribadi (RoPA).
- **Standar:**
  - UU PDP 27/2022: Pasal 5–13 (hak subjek: akses, perbaikan, penghapusan), Pasal 16 ayat (2) (pemrosesan terbatas, retensi sesuai tujuan), Pasal 43–44 (penghapusan/pemusnahan), Pasal 35–39 (keamanan) — *perlu dikonfirmasi konsultan*: https://peraturan.bpk.go.id/Details/229798/uu-no-27-tahun-2022
  - Logging Cheat Sheet (jangan mencatat PII): https://cheatsheetseries.owasp.org/cheatsheets/Logging_Cheat_Sheet.html
  - ASVS 4.0.3 V8.3.8 (klasifikasi retensi data pribadi) dan V7.1.1.
- **Kontrol ideal:**
  - Retensi per koleksi di registri: lamaran ditolak 6–12 bulan, reservasi selesai 24 bulan dianonimkan, pelanggan non-aktif N tahun.
  - Endpoint hak subjek untuk pelanggan (ekspor JSON, hapus/anonimkan).
  - Redaksi pola (email/telepon) di formatter log.
  - Skema Pydantic untuk lamaran.
- **Perbaikan konkret:**
  - Tambahkan `retention=Retention("applied_at", 365, action="delete")` untuk `job_applications`, `Retention("reservation_date", 730, action="archive")` + anonimisasi untuk `reservations`, dan `Retention("expires_at", 30, action="delete")` untuk `refresh_tokens`.
  - Ubah log `:70` menjadi id saja.
  - `JobApplicationIn` dengan `EmailStr`, `phone: constr(max_length=20)`, `cv_url` hanya id lampiran internal.
  - Aktifkan `mask_pii` bawaan (P1-11).
- **Perbaikan data:** anonimkan atau hapus lamaran lama yang tidak diproses, sesuai kebijakan yang ditetapkan konsultan.
- **Tes:** `probe_r3.py E17` → 422. `tests/test_retention.py` mencakup koleksi baru.
- **Terkait:** E-49, E-56, E-58, R3-11.

### R3-15 · Rendah · CORS bawaan `*` + kredensial memantulkan origin apa pun

- **Bukti:** `server.py:162-172` `allow_origins=os.environ.get("CORS_ORIGINS", "*").split(",")` dengan `allow_credentials=True`. Starlette memantulkan `Origin` peminta bila daftar berisi `*` dan kredensial aktif.
- **Eksperimen:** E15. Preflight dari `https://penyerang.contoh` → `Access-Control-Allow-Origin: https://penyerang.contoh` + `Allow-Credentials: true`. POST ber-cookie dengan Origin asing → **403** (cek CSRF bekerja).
- **Verifikasi:** DE (harness memakai `*`, sama dengan bawaan kode).
- **Akibat:** kecil.
  - Compose dan installer mewajibkan atau menyetel `CORS_ORIGINS`.
  - Cookie `SameSite=Lax` tidak ikut pada `fetch` lintas situs.
  - Relevan bila backend dijalankan tanpa env **dan** penyerang *same-site* (subdomain saudara di VPS bersama).
- **CVSS v3.1:** `AV:N/AC:H/PR:N/UI:R/S:U/C:L/I:N/A:N` = **3.1**.
- **Standar:** ASVS 4.0.3 V14.5.3; API8:2023: https://owasp.org/API-Security/editions/2023/en/0xa8-security-misconfiguration/
- **Perbaikan:** tanpa bawaan. Gagal start bila `CORS_ORIGINS` kosong atau `*` saat `allow_credentials=True`.
- **Tes:** `probe_r3.py E15` dengan origin asing tidak dipantulkan.

### R3-16 · Rendah · Enumerasi akun dan urutan pemeriksaan login

- **Bukti:**
  - `auth_service.py:50-111`: akun terkunci menjawab `ACCOUNT_LOCKED` (membedakan email ada vs tidak); status dan nonaktif diperiksa **setelah** bcrypt.
  - `auth_service.py:53-55` (ERP) dan `customer_service.py:160-169` (pelanggan): email yang tidak ada kembali **tanpa** bcrypt. Selisih waktu ±200 ms membuka enumerasi akun karyawan dan pelanggan.
  - Pembanding yang benar: `demo_accounts_active` (bcrypt untuk `/api/auth/login-options` publik) di-cache 60 detik (`auth_service.py:38-47`), jadi bukan pengungkit DoS.
  - Akibat lain: penguncian dapat dipicu siapa pun terhadap admin (5 tebakan), yaitu DoS akun yang ditargetkan.
- **Verifikasi:** TK (E5 memperlihatkan `ACCOUNT_LOCKED`).
- **CVSS v3.1:** `AV:N/AC:L/PR:N/UI:N/S:U/C:L/I:N/A:N` = 5.3 (informasi). Rubrik: Rendah (email karyawan berpola dan bukan rahasia).
- **Standar:** Authentication Cheat Sheet (pesan dan waktu seragam): https://cheatsheetseries.owasp.org/cheatsheets/Authentication_Cheat_Sheet.html ; ASVS V2.2.
- **Perbaikan:** pesan seragam `INVALID_CREDENTIALS`; bcrypt dummy untuk email yang tidak ada; penguncian progresif (penundaan), bukan blokir keras, untuk akun admin.

### R3-17 · Rendah · Log akses memakai XFF paling kiri; penyimpanan limiter tak terbatas

- **Bukti:**
  - `core/middleware.py:97`: log akses mengisi `client_ip` dari XFF **paling kiri** (dapat dipalsukan klien). Limiter memakai `client_ip()` yang benar (`:19-24`).
  - `core/rate_limiter.py`: `_store` dict di memori tanpa batas atau eviksi kunci. Rotasi IPv6 menambah kunci terus-menerus.
- **Akibat:** forensik insiden menunjuk IP palsu; memori bertambah di bawah serangan.
- **Verifikasi:** TK.
- **Standar:** Logging Cheat Sheet (sumber data peristiwa tepercaya): https://cheatsheetseries.owasp.org/cheatsheets/Logging_Cheat_Sheet.html
- **Perbaikan:** pakai `client_ip(request)` di log akses (dan simpan XFF mentah di field terpisah); LRU atau sapuan kunci kedaluwarsa di limiter.

### R3-18 · Rendah · Kode tautan WA tidak terikat nomor dan tanpa batas percobaan; hitungan gagal PIN berlomba

- **Bukti:**
  - `services/wa_bot/service.py:87-99` (`start_link`) dan `:248-265`: kode 6 digit (CSPRNG, SHA-256 tanpa garam, TTL 10 menit) dicari **global** dari pesan "LINK <kode>" nomor mana pun, tanpa hitungan percobaan per nomor.
  - PIN: `pin_fail` dibaca dari dokumen tautan lama lalu `$inc` (`:311-324`). Percobaan paralel dapat melewati batas 5.
- **Akibat:** penyerang dengan banyak nomor WA dapat menebak kode tautan aktif. Peluangnya kecil (10⁶ ruang, 10 menit, kecepatan kirim WA). Tautan yang berhasil memberi bot atas nama korban (baca data, dan aksi butuh PIN).
- **Verifikasi:** TK.
- **Standar:** ASVS 4.0.3 V2.2.1, V2.7 (OTP out-of-band).
- **Perbaikan:**
  - Kode 8 karakter alfanumerik.
  - Batas 5 percobaan per jid per jam.
  - Kunci kode setelah 5 tebakan salah global.
  - `find_one_and_update` dengan `$inc` lalu cek nilai kembalian untuk PIN.

### R3-19 · Rendah · OWNER dapat memindahkan penyimpanan berkas lewat pengaturan sistem; `UPLOAD_DIR` DB ≠ mount statis

- **Bukti:**
  - Peran OWNER di data (dibuat `seed/seed_phase11_demo.py:61`, terlihat di snapshot via `explore_roles.json`) memiliki `system.settings.manage`. `GRANTS` di `rbac_sync.py` tidak mencabutnya.
  - `core/object_storage.py` `_local_root` membaca `UPLOAD_DIR` dari DB (DB > env); `server.py:345` me-mount direktori dari env/config saat start.
  - `STORAGE_BACKEND` dan kredensial S3 juga dari pengaturan.
- **Akibat:** pemegang izin pengaturan dapat mengalihkan unggahan baru ke bucket miliknya (eksfiltrasi struk, KTP, rekening koran) atau ke direktori yang tidak di-mount (unggahan "hilang"). Butuh peran tinggi, jadi ini masalah desain.
- **Verifikasi:** TK.
- **Standar:** ASVS 4.0.3 V1.4 (pemisahan kontrol akses tingkat sistem); API8:2023.
- **Perbaikan:** kunci penyimpanan dan backend hanya dari env (infra), bukan DB; atau batasi ke SUPER_ADMIN dan audit dengan notifikasi.

### R3-20 · Rendah · Mode demo installer: satu kata sandi untuk semua akun termasuk SUPER_ADMIN

- **Bukti:**
  - `deploy/install.sh:452-458` menjalankan `seed_production --reset-all-passwords`.
  - `backend/seed/seed_production.py:112-120` menyetel **satu** hash untuk semua pengguna aktif. Sandinya acak, ditampilkan sekali, dan ditulis ke berkas kredensial dengan `umask 077`.
  - Konstanta sandi demo publik tetap ada di beberapa berkas repo (lihat daftar di KONTEKS). `demo_accounts_active` hanya memeriksa akun admin.
- **Akibat:** di instalasi demo yang terbuka ke internet, siapa pun yang diberi akun Outlet Manager untuk mencoba demo juga memegang sandi SUPER_ADMIN.
- **Verifikasi:** TK.
- **Perbaikan:** sandi acak berbeda per akun (cetak tabel); peringatan "jangan pakai mode demo untuk data nyata"; `demo_accounts_active` memeriksa semua email demo.

---

## 5. Konfirmasi dinamis temuan putaran 1 (tidak dihitung ulang)

| ID | Status putaran 1 | Bukti dinamis R3 | Catatan |
|---|---|---|---|
| E-01 / A3-01 | Kritis (local), DE | E1: anonim 200 untuk lampiran, juga setelah dihapus; daftar lampiran oleh toko lain memuat `storage_path` | Diperluas → R3-05 (berkas AI, hapus tidak efektif) |
| E-04 / A3-05 | Tinggi, DE | E9: `audit_log` memuat `after.password_hash` (bcrypt) di **5** entri `user/create` | Hanya pola yang dicetak. Arsip 180 hari juga membawanya |
| E-26 | Tinggi, TK | E7: DP "paid" Rp 5 juta dari anonim, batal → `refunded` | Diperluas → R3-04 (mass assignment publik) |
| E-27 / A3-10 | Tinggi (laten), TK | **E12:** peran kustom IT-helpdesk (`admin.user.read` + `admin.user.reset_password`) mereset sandi SUPER_ADMIN → 200 → login sebagai admin 200 → `GET /api/admin/data/collections` 200. Peran kustom `admin.user.update` mem-PATCH admin `status=disabled` → 200 (lalu dipulihkan) | **Terbukti DE.** Eskalasi penuh dari peran dukungan ke SUPER_ADMIN. PATCH juga bisa memblokir admin terakhir: penjaga "admin terakhir" (`routers/admin.py:293`) hanya berlaku saat izin peran diubah, tidak saat pengguna dinonaktifkan |
| E-42 | Sedang, DE | T3: ekspor PR 7 toko × 10 baris untuk `cfs.manager`, daftar dibatasi | Digabung di R3-06 |
| E-58 | Sedang | E17: lamaran tanpa validasi | Digabung di R3-14 |
| E-70 / A3-22 | Rendah | E18: 40 digest dipicu | Dinaikkan → R3-12 |
| E-56 | Sedang | Tidak diuji dinamis (tanpa LLM) | Masih berlaku (TK: 26 modul, 1 menyamarkan) |
| R6-07 | Meminta R3 memverifikasi `JWT_SECRET` produksi | `install.sh:307` `openssl rand -hex 48` (384 bit). Compose mewajibkan env. `core/config.py` gagal start bila kosong | **Terverifikasi aman** untuk instalasi via installer. Instalasi manual bergantung operator |

---

## 6. Kontrol yang bekerja dan hal yang terbantah

**Bekerja (diuji atau terverifikasi):**

- **Lingkup dari server:**
  - `scoped_outlet_ids` memakai `user.outlet_ids`, dan `brand_id` hanya mempersempit (`core/scope.py`).
  - Pada 326 GET, `?outlet_id=RST` ditolak 403 oleh 8 route (OUTLET_STAFF) dan 10 route (Outlet Manager).
  - 356 kombinasi route × parameter lain (`outlet_id`/`outlet_ids`) yang menjawab 200 tidak memperlihatkan baris luar lingkup. Detektor hanya melihat kunci `outlet_id` dan nama toko di xlsx; lihat §7.
- **Tidak ada kunci rahasia** (`password_hash`, `pin_hash`, `token`, `*_secret`, `storage_path`, …) di respons 200 manapun dari 326 GET × 3 pengguna + 17 publik. Paparan `storage_path` hanya di `/api/uploads/list` (E-01).
- **PII di GET:** hanya yang wajar per peran:
  - kontak pelanggan untuk manajer (`/api/admin/loyalty/customers`, `/api/reservations`);
  - gaji/BPJS untuk HR (`/api/hr/payroll`, `/salary-master`);
  - NPWP perusahaan untuk semua login (R6-11).
  - Kebocoran lintas grup CRM tetap E-49.
- **Dataset AI `customers` tanpa kontak pribadi** (`datasets.py:261-265`, "agregat saja"): minimisasi data yang baik.
- **`current_user` memuat ulang pengguna tiap request** dan memeriksa `deleted_at` + `status`. Web langsung 401 setelah dinonaktifkan (E4).
- **CSRF:** POST ber-cookie dengan Origin asing → 403 (E15).
- **Rotasi refresh:** klaim atomik; refresh setelah logout dan reuse → 401 (E14).
- **Rate limit login 30/menit/IP** (E6, tanpa spoof) dan **`public_form` 5/menit** (E8 pembanding).
- **Path traversal** `/uploads` (4 varian) → 404/400. **`/api/files`** menolak prefiks privat (404) dan memakai `content_type` tercatat (E1, E2).
- **Lampiran privat:** ekstensi dari MIME daftar putih + magic bytes (`upload_service`).
- **Penjaga eskalasi peran:** `_guard_assignment` dan `_guard_role_perms` (`routers/admin.py:80-110`) menolak memberi peran melebihi hak sendiri; peran SUPER_ADMIN terkunci; penjaga pemegang `admin.role.manage` terakhir saat izin peran diubah (`routers/admin.py:293-…`). Celahnya: target reset/PATCH/nonaktif tidak dicek (E-27).
- **Webhook WA:** rahasia wajib, `hmac.compare_digest`, kode dan PIN CSPRNG + hash + TTL, PIN terkunci setelah 5 (berurutan).
- **Aksi AI:** usulan → persetujuan pengguna, klaim CAS, dieksekusi sebagai pengguna lewat API (gagal untuk pengguna nonaktif, karena `current_user` menolak).
- **Backup/restore:** nama dicek regex, symlink/hardlink ditolak, batas ukuran (`backup_service.py`). Restore dan backup teraudit.
- **Pengaturan sistem:** daftar termasking; audit tanpa nilai.
- **Log JSON:** karakter baris baru di pesan di-escape (tidak ada *log forging* baris palsu); redaksi berdasarkan nama kunci.
- **`JWT_SECRET`** wajib (gagal start) dan acak 48 byte dari installer. **Cookie** httpOnly, Secure (bawaan), SameSite=Lax.
- **Compose:** mongo dan backend tidak dipublikasikan; `CORS_ORIGINS`, `JWT_SECRET`, `SECRETS_ENCRYPTION_KEY` wajib; `RATE_LIMIT_BYPASS_LOOPBACK=false`.
- **Header keamanan:** `nosniff`, HSTS, `X-Frame-Options DENY`, `Referrer-Policy` (Caddy + middleware), juga pada `/uploads`.
- **Pelanggan auto-dibuat kini bersandi acak** (SEC-03, `customer_service.py:214`, sejak `321d887` 28-09-2026).
  - *Dugaan:* akun yang dibuat sebelum tanggal itu mungkin masih bersandi = nomor HP. Perbaikan data: paksa rotasi untuk `customers` ber-email `@loyalty.fnbgroup.id` dengan `created_at < 2026-09-28`.
- **e-Faktur preview tidak memakai nomor.** **GET yang menulis** (27 dari inventaris) hanya housekeeping (auto-expire voucher).

**Terbantah atau dikoreksi:**

- **Lockout 5× sebagai kontrol efektif** (A3 putaran 1, §kontrol): **terbantah** untuk serangan paralel (R3-07). Hanya berlaku berurutan.
- **"`change-password` tanpa lockout memberi brute force tanpa batas":** dibatasi bucket `api` 1.000/menit dan butuh sesi sah. Dicatat di R3-08, bukan temuan sendiri.
- **"XFF palsu menembus rate limit dari internet":** **terbantah** untuk topologi Caddy langsung (Caddy mengisi ulang XFF untuk peer non-privat). Hanya berlaku dari IP privat atau dari proses lain di VPS bersama (§2).
- **"CORS `*` memungkinkan pembacaan lintas situs ber-cookie":** **dikoreksi** menjadi Rendah. SameSite=Lax mencegah cookie pada `fetch` lintas situs, dan compose mewajibkan `CORS_ORIGINS`.
- **"`cv_url` javascript: = XSS":** belum terjangkau, karena `cv_url` tidak dirender frontend (grep 0) dan React 19 memblokir URL `javascript:` pada `href`. Disimpan sebagai validasi lemah (R3-14).
- **Formula di CSV ekspor dataset:** detektor saya 0 karena nilai dikutip. Secara perilaku Excel tetap formula (TK), lihat R3-10.

---

## 7. Keterbatasan

- **mongomock, bukan MongoDB 7:**
  - (a) Penyimpanan field bernama `$ne` di sub-dokumen (R3-04, R3-14) *perlu dikonfirmasi* di server nyata. MongoDB ≥ 5.0 mengizinkan sebagian nama berawalan `$`. Pencocokan operator di `find_one` berlaku sama.
  - (b) Lomba E5 dibuat dengan harness `yield_ops=True`. Urutan await di server nyata sama (bcrypt memblokir di antara `find_one` dan `update_one`), tetapi jumlah persis hitungan gagal bisa berbeda.
  - (c) Agregasi berat digest (R3-12) tidak diukur waktunya.
- **Tanpa LLM** (`FEATURE_AI_ENABLED=false`): jalur chat agen dan bot WA yang menjawab data (R3-01, R3-02) dibuktikan lewat kode. Pin dan otomasi diuji langsung.
- **Pindai BOPLA** hanya mendeteksi `outlet_id` string dan nama toko di xlsx. Kunci lain (`from_outlet_id`, `toko`) dicek manual hanya untuk transfer (T2). Rute yang butuh parameter query wajib (12–18 per pengguna menjawab 422) tidak tercakup. Route ber-path-param diserahkan ke matriks R6.
- **Satu proses:** limiter di memori; perilaku multi-worker tidak diuji.
- **Topologi** (Caddy, nginx) dianalisis dari berkas konfigurasi, tidak dijalankan.
- **Tidak diuji:** SSRF pada `/api/admin/integrations` / webhook keluar, dan unggahan PDF berbahaya (lihat R6-08 `pypdf`).

---

## 8. Cara mengulang dan bentuk regresi

```bash
PY=<venv>/bin/python
cd KERJA/keamanan
$PY probe_r3.py                 # semua (±40 s); atau: $PY probe_r3.py E3 E4 E7
$PY probe_r3_tambahan.py        # T1–T3
$PY scan_bopla.py               # ±20 s
```

Setiap eksperimen mengembalikan `rentan: bool` dan `bukti`. Setelah perbaikan, semua harus `rentan=False`. Di `scan_bopla.json` setiap rute harus `luar == 0`, dan di `hasil_probe_r3_tambahan.json` setiap `baris_luar`/`toko_luar == 0`.

Pemetaan ke tes regresi yang disarankan (tanpa jaringan, bisa masuk CI):

| Eksperimen | Ekspektasi setelah perbaikan |
|---|---|
| E1 | 401/404 untuk `/uploads/…/private/…` dan setelah hapus |
| E2 | 422 untuk `.html`/`.svg`; tidak pernah `text/html` |
| E3 / T1 | 0 baris luar lingkup atau 403 |
| E4 | bot "tidak punya akses", otomasi tidak terkirim |
| E5 | terkunci setelah 20 paralel |
| E5b | jeda loop < 100 ms |
| E6 | 429 tetap muncul dengan XFF berganti (di belakang proxy) |
| E7 | 422 / deposit `none` |
| E8 | 429 setelah ≤ 5; 413/422 untuk body besar |
| E10 | tidak ada sel formula |
| E12 | 403 untuk reset/PATCH target ber-peran ≥ aktor |
| E14 | 401 setelah logout/reset |
| E15 | origin asing tidak dipantulkan |
| E17 | 422 |
| E18 | 0 digest tanpa rahasia |
| T2 / T3 | 0 toko luar |

---

## 9. Hubungan dengan R6 dan putaran 1

- **R6 (matriks 359 route per-id):** R6 menyimpulkan "peran outlet bawaan tidak bocor lintas outlet". R3 **melengkapi**: kebocoran peran outlet bawaan ada di route **tanpa path-param** dan di lapisan analitik AI (R3-01, R3-06), yang tidak tercakup matriks per-id.
- **Akar bersama dengan R6-02/R6-12:** penegakan lingkup per handler (AM-4). Usulan R6 `load_scoped(coll, id, user)` perlu dilengkapi `scoped_query(coll, user, filters)` untuk daftar, ekspor, dan dataset.
- **R6-03** (master PATCH tanpa daftar putih), **R6-04** (regex), dan **R6-10** (PRNG voucher) dirujuk dan tidak diulang.
- **R6-07:** verifikasi `JWT_SECRET` dijawab di §5.
- **Putaran 1:** E-01, E-04, E-26, E-27, E-42, E-58, E-70 dikonfirmasi atau diperluas (§5).
- **Usulan baru untuk rencana perbaikan:**
  - **P0:** R3-01 (filter lingkup AI), R3-02 (kanal non-HTTP + status), R3-03 bersama P0-1 (mount `/uploads`), R3-04 (skema form publik).
  - **P1:** R3-07/08/09 (autentikasi), R3-10 (ekspor), R3-11/12 (endpoint publik), R3-13 (audit).
  - **P2:** R3-14 (retensi PDP, bersama konsultan).

---

## Sumber

- OWASP API Security Top 10 2023:
  - https://owasp.org/API-Security/editions/2023/en/0x11-t10/
  - API1 https://owasp.org/API-Security/editions/2023/en/0xa1-broken-object-level-authorization/
  - API2 https://owasp.org/API-Security/editions/2023/en/0xa2-broken-authentication/
  - API3 https://owasp.org/API-Security/editions/2023/en/0xa3-broken-object-property-level-authorization/
  - API4 https://owasp.org/API-Security/editions/2023/en/0xa4-unrestricted-resource-consumption/
  - API5 https://owasp.org/API-Security/editions/2023/en/0xa5-broken-function-level-authorization/
  - API6 https://owasp.org/API-Security/editions/2023/en/0xa6-unrestricted-access-to-sensitive-business-flows/
  - API8 https://owasp.org/API-Security/editions/2023/en/0xa8-security-misconfiguration/
  - API10 https://owasp.org/API-Security/editions/2023/en/0xaa-unsafe-consumption-of-apis/
- OWASP ASVS:
  - 4.0.3 https://github.com/OWASP/ASVS/tree/v4.0.3
  - 5.0 https://github.com/OWASP/ASVS/tree/v5.0.0 (bab Authorization, Authentication, Session, File Handling, Security Logging; penomoran 5.0 tidak dikutip per butir)
- OWASP Cheat Sheets:
  - Multi-Tenant Security https://cheatsheetseries.owasp.org/cheatsheets/Multi_Tenant_Security_Cheat_Sheet.html
  - Logging https://cheatsheetseries.owasp.org/cheatsheets/Logging_Cheat_Sheet.html
  - File Upload https://cheatsheetseries.owasp.org/cheatsheets/File_Upload_Cheat_Sheet.html
  - Authentication https://cheatsheetseries.owasp.org/cheatsheets/Authentication_Cheat_Sheet.html
  - Session Management https://cheatsheetseries.owasp.org/cheatsheets/Session_Management_Cheat_Sheet.html
  - Password Storage https://cheatsheetseries.owasp.org/cheatsheets/Password_Storage_Cheat_Sheet.html
  - Mass Assignment https://cheatsheetseries.owasp.org/cheatsheets/Mass_Assignment_Cheat_Sheet.html
  - XSS Prevention https://cheatsheetseries.owasp.org/cheatsheets/Cross_Site_Scripting_Prevention_Cheat_Sheet.html
- OWASP WSTG NoSQL Injection: https://owasp.org/www-project-web-security-testing-guide/latest/4-Web_Application_Security_Testing/07-Input_Validation_Testing/05.6-Testing_for_NoSQL_Injection
- OWASP CSV Injection: https://owasp.org/www-community/attacks/CSV_Injection
- CWE:
  - 362 https://cwe.mitre.org/data/definitions/362.html
  - 307 https://cwe.mitre.org/data/definitions/307.html
  - 434 https://cwe.mitre.org/data/definitions/434.html
  - 613 https://cwe.mitre.org/data/definitions/613.html
  - 915 https://cwe.mitre.org/data/definitions/915.html
  - 943 https://cwe.mitre.org/data/definitions/943.html
  - 1236 https://cwe.mitre.org/data/definitions/1236.html
- CVSS v3.1 spesifikasi dan kalkulator: https://www.first.org/cvss/v3.1/specification-document · https://www.first.org/cvss/calculator/3.1 (skor di laporan dihitung dengan rumus spesifikasi)
- UU No. 27 Tahun 2022 tentang Pelindungan Data Pribadi: https://peraturan.bpk.go.id/Details/229798/uu-no-27-tahun-2022 (penerapan pasal pada temuan *perlu dikonfirmasi konsultan*)
- xlsxwriter `strings_to_formulas`: https://xlsxwriter.readthedocs.io/workbook.html (opsi konstruktor Workbook)
