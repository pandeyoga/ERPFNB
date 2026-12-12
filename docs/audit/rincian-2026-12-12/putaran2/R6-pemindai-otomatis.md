# R6 — Pemindai otomatis, matriks otorisasi semua route, uji berbasis properti, perjalanan waktu

HEAD `e89753d`. Semua eksperimen in-process (harness `audit_r6`, mongomock, tanpa jaringan: soket keluar dan DNS diblokir di skrip). Semua artefak ada di `KERJA/r6/` (`KERJA` = `.../scratchpad/audit`).

## 0. Ringkasan untuk pemilik

- **Pintu gerbang izin kuat.** Dari 873 route, **0 penyimpangan**. Tanpa login semua route non-publik menjawab 401, dan pengguna login tanpa peran menjawab 403 di semua 724 route berizin dan 9 route peran. Tidak ada route yang lupa dijaga.
- **Celah ada di lingkup data, bukan di izin.** Hanya route "login-saja" dan modul back-office yang tidak memeriksa outlet saat dibaca per id. Peran outlet bawaan (Outlet Manager) hampir bersih.
- Temuan baru: 6 Sedang, 6 Rendah, 0 Kritis/Tinggi baru. Uji properti menemukan satu pelanggaran invarian yang sudah dikenal (A1-05) dan satu toleransi 1 sen.
- Gitleaks atas seluruh riwayat: 7 hit. Semuanya tidak berbahaya: 3 positif palsu dan 4 token JWT uji yang sudah kedaluwarsa.
- Dependensi: `starlette 0.37.2` (terkunci oleh `fastapi 0.110.1`), `pypdf 5.1.0`, `pillow`, `pyjwt` punya banyak advisori. Frontend tidak punya lockfile.

## 1. Metode, alat, versi

| Alat | Versi / sumber | Catatan |
|---|---|---|
| semgrep | 1.189.0 (PyPI, venv `r6/venv`) | `p/python` dan `p/owasp-top-ten` tidak bisa diunduh (semgrep.dev diblokir proxy). Pengganti: klon `semgrep/semgrep-rules` (`r6/semgrep-rules`, folder `python` + `generic/secrets`, 594 aturan) ditambah 7 aturan kustom `r6/rules/custom.yml` (dibangkitkan `r6/tools/gen_rules.py`) |
| bandit | PyPI | `-r backend`, tes/seed/scripts dikecualikan |
| ruff | PyPI | `--select F,B,S --no-cache` |
| gitleaks | 8.18.4 (`go install`, modul resmi) | `--log-opts=--all --redact`, 121 commit dipindai |
| pip-audit | PyPI | `-r backend/requirements.txt` |
| npm audit | npm 22 | `package-lock-only` atas SALINAN `package.json` di `r6/npm/` (repo tidak punya lockfile, lihat R6-09) |
| Hypothesis, time-machine | PyPI (`r6/hyp`, dipasang `--target`) | Uji properti dan perjalanan waktu |

osv-scanner tidak dipasang karena pip-audit dan npm audit sudah mencakupnya.

**Berkas yang sempat saya buat di dalam repo `/home/user/ERPFNB` (untuk dibersihkan orkestrator, belum saya hapus):**
- `backend/npm/package.json` (salinan, untracked)
- `backend/pip-audit.log` (untracked)

Keduanya muncul karena beberapa perintah awal berjalan dengan cwd `backend/`. `git status` sekarang hanya menampilkan dua berkas itu. Setelah teguran koordinator, semua perintah memakai path absolut ke `KERJA/r6`. Alat lain menulis keluaran ke `r6/` (ruff memakai `--no-cache`, semgrep dengan `-o`).

## 2. Pemindai statis

### 2.1 Aturan kustom semgrep

| Aturan | Hit | Berkas teratas | Hasil konfirmasi manual |
|---|---|---|---|
| (a) router akses DB langsung | **287** hit `db.<coll>.<op>` di 35 router, plus **200** pemanggilan `get_db()` di 41 berkas router (grep) | `admin.py` 41, `crm_analytics.py` 26, `admin_menu.py` 21, `public_content.py` 14, `hr.py` 12 | Benar secara arsitektur, bukan cacat tersendiri (R6-12) |
| (b) `random` untuk kode rahasia | 2 | `customer_service.py:16` (kode referral), `reward_service.py:22` (kode voucher 10 karakter) | Benar, risiko Rendah (R6-11) |
| (c) body klien langsung ke `$set`/insert | 40 | `payment_service.py`, `admin.py`, `hr.py`, `master.py` | Dari 6 yang diperiksa: 1 benar (`routers/master.py:228-255`, R6-03) dan 5 positif palsu (daftar putih ada: `cash_bank_service.py:138-143`, `seo.py` memakai model Pydantic, dst.). Sisa 34 belum diperiksa satu per satu |
| (d) `$regex` dari input tanpa `re.escape` | 18 | `leave_service.py` 3, `cash_bank_service.py` 2, `efaktur_service.py` 2 | 1 benar dengan bukti dinamis (`kdo_bdo_service.py:193`, R6-04). Sisanya berpola `^{period}` / `^{year}` dari parameter periode, tidak terbukti 500 (`/api/hr/leaves?period=(` menjawab 200 kosong). Status dugaan |
| (e) update status tanpa status asal (tanpa CAS) | 79 | `cash_bank_service.py` 8, `credit_note_service.py` 7, `inventory_service.py` 5, `_finance/payment_runs.py` 4 | Belum dikonfirmasi satu per satu. Ini bahan R4 (konkurensi). Daftar ada di `semgrep_custom.json` |
| (f) `except` menelan galat posting jurnal | 4 | `fixed_asset_service.py:252,351,401`, `_ar/write_off.py:55` | Semuanya benar dan sama dengan A1-04 dan A1-05 (R6-10) |
| (g) `os.environ.get(<rahasia>, <default>)` | **0** | n/a | Grep manual juga tidak menemukan default rahasia. Hal baik |

**Rasio positif palsu aturan kustom (sampel yang saya periksa):** (b) 0/2, (c) 5/6, (d) 0/1 pada sampel kecil, dan 0/4 untuk (f). Aturan (c) terlalu lebar karena nama variabel `update/patch/data` ikut tertangkap.

### 2.2 Aturan registri `semgrep-rules` (594 aturan Python + secrets)
95 hit, **0 temuan keamanan yang valid**. Hampir semuanya aturan gaya yang salah menafsirkan dict-literal di kelas (`return-not-in-function` 57), pola `is-function-without-parentheses` 15 yang saya sampel (semuanya atribut Pydantic atau `is_all`), dan `string-concat-in-list` 5 (f-string bersambung, bukan kehilangan koma). Hash SHA1/MD5 dipakai untuk kunci cache dan tanda tangan impor, bukan keamanan. **FP ≈ 100%** untuk kategori keamanan.

### 2.3 bandit
143 hit: 4 HIGH (semuanya B324 MD5/SHA1 untuk kunci cache dan fingerprint impor, **positif palsu**) dan 139 LOW (`try/except/pass`, `random`, `assert`). Tidak ada SQL/command injection.

### 2.4 ruff (F,B,S): 1981 hit
Mayoritas `B008` 1738 (`Depends()` di argumen default, pola FastAPI yang sah). Relevan untuk data:
- `S110/S112` 67 kali `except: pass/continue` (kandidat galat tertelan, perlu ditinjau dalam R4).
- `B904` 78 `raise` tanpa `from`.
- `B023` 1 (`salary_master.py:180`, closure variabel loop).
- `F811` 2 (`import gl_mapping` ganda, `_journal/_common.py:208,227`).
- `S105` 3, semuanya positif palsu (`token_type="..."` bernilai literal sah, dan `DEMO_PASSWORD` yang sudah dicatat §5 KONTEKS).

### 2.5 gitleaks atas seluruh riwayat (nilai tidak ditulis)
7 hit di 2 commit:

| Aturan | Berkas | Commit | Jumlah | Vonis |
|---|---|---|---|---|
| `jwt` | `test_reports/pytest/iter16_results.xml` (baris 1 dan 3) | `0102166f` ("Auto-generated changes", 2026-09-30) | 4 | Benar, tapi risiko kecil (R6-08) |
| `generic-api-key` | `frontend/src/portals/admin/TaxConfig.jsx` baris 27, 36, 45 | `321d887c` (2026-09-28) | 3 | **Positif palsu**: nama kunci setting pajak (`enabledKey`), bukan rahasia |

Cakupan: gitleaks melaporkan 121 commit dipindai, sedangkan `git log` mencatat 127. Selisih kemungkinan karena commit merge/kosong dan tidak saya telusuri.

### 2.6 Dependensi
**pip-audit:** 337 advisori di 24 paket. Yang relevan menurut keterjangkauan:

| Paket (versi) | Advisori | Terjangkau? |
|---|---|---|
| `starlette 0.37.2` | 14 (multipart tanpa batas CVE-2024-47874, `request.url` dari Host/path tak divalidasi, dll.) | Multipart hanya di 15 route berautentikasi (tidak ada route publik berunggah). `request.url` dipakai di hulu Caddy, risiko kecil. Perbaikan butuh naik `fastapi` |
| `pypdf 5.1.0` | 103 (kebanyakan DoS PDF buatan) | Ya, `services/ai/knowledge.py:117-120` memproses PDF unggahan pengguna `ai.knowledge.manage` |
| `pillow 12.2.0` | 67 | Ya, unggahan gambar CMS (admin) |
| `pyjwt 2.13.0` | 15 (confusion HMAC/asimetris, JWKS) | Tidak terjangkau: aplikasi hanya HS256 dengan rahasia simetris dan tanpa JWKS |
| `pymongo 4.5.0` | 7 (BSON out-of-bounds, dsb.) | Terjangkau sebagian: BSON dari server sendiri |
| `python-multipart 0.0.29` | 6 | Ya, route unggah berautentikasi |
| `python-jose 3.5.0`, `ecdsa 0.19.2` | 1, 2 (tanpa perbaikan) | **Tidak diimpor** (`grep`: hanya komentar `routers/loyalty.py:106`). Hapus dari `requirements.txt` |
| `aiohttp`, `cryptography`, `urllib3`, dll. | 45 / 7 / 3 | Klien keluar saja, risiko kecil |

**npm audit:** 58 (1 critical `websocket-driver`, 16 high, 36 moderate, 5 low). Hampir seluruhnya rantai `react-scripts`/`craco` (alat build dan dev-server), **tidak masuk bundel produksi**. Repo tidak memiliki `package-lock.json`/`yarn.lock` (`git ls-files | grep lock` kosong), jadi build tidak reproduktif.

## 3. Matriks otorisasi otomatis (`r6/authz_matrix.py`)

**Cara kerja.** Harness `App(db_name="audit_r6", seed="snapshot")` dengan limiter longgar. Sebelum tiap panggilan tulis, DB diganti ke baseline hanya untuk koleksi yang berubah (pelacakan `DIRTY` lewat patch mongomock), jadi setiap panggilan berjalan pada data bersih. Body dan query dibangkitkan dari OpenAPI.

**Token (11):**
- `anon`
- `noperm` (login, tanpa peran)
- `staff_cfs` (Outlet Staff, CFS)
- `cfs.manager`, `cfs.area` (peran outlet bawaan)
- `hr.officer`, `procurement` (peran back-office bawaan, semua outlet)
- `proc_cfs`, `fin_cfs`, `hr_cfs`, `inv_cfs` (peran Procurement/Finance/HR/Inventory Manager yang **dibatasi ke 1 outlet CFS**, konfigurasi sah menurut model data)

**Fase 0 (bootstrap data).** 111 route POST tanpa param dipanggil oleh admin untuk mengisi koleksi yang kosong di snapshot. Hasilnya 30 berhasil, 12 koleksi baru, dan `outlet_id`-nya dipindah ke RST. Untuk koleksi yang masih kosong dipakai dokumen **kerangka** (hanya atribut lingkup, ditandai `sintetis`) sebagai bukti lebih lemah.

**Fase 1 (gerbang, semua 873 route).** Dengan id fiktif:

| Kondisi | Hasil |
|---|---|
| anon pada route non-publik (724 izin + 96 login-saja + 8 loyalty + 9 peran) | **837/837 = 401** |
| `noperm` pada route berizin (724) dan peran (9) | **733/733 = 403** |
| route "login-saja" yang menjawab 200 ke pengguna tanpa peran | 47 (lihat R6-12) |
| route publik (36) | 18 menjawab 200, sisanya 400/404/422 (id fiktif atau body) |

**Fase 2 (lingkup, 359 route ber-path-param, 4 metode tulis dipanggil sungguhan).**

| Ukuran | Jumlah |
|---|---|
| Teruji dengan id nyata | **292 / 359** (81%). Dari ini: 173 data snapshot, 20 data hasil bootstrap API, 81 dokumen kerangka, 18 lain |
| Tidak teruji | **67 / 359** (19%). Alasan: koleksi kosong dan tidak bisa dibuat lewat API otomatis (`payment_methods` 13 karena salah petakan nama, `journal_entries` 6, `salary_masters` 5, `brand_menu_items` 5, id berupa nama berkas atau slug `lit` 8, `transfers` 3, lainnya). Daftar per route di `authz_matrix.csv` kolom `alasan` |
| Route yang menolak lintas lingkup dengan benar (401/403/404 untuk semua token yang tidak berhak) | **285** route punya kelas TERTOLAK, ditambah 11 TERTOLAK_404 |
| Route dengan **BOCOR** (baca lintas lingkup 2xx berisi data) | **31** unik: **18 data nyata**, 13 hanya pada dokumen kerangka |
| Route dengan **UBAH_LINTAS_LINGKUP** (tulis 2xx dan dokumen benar-benar berubah) | **18** unik: **9 data nyata**, 9 kerangka |
| GALAT 500 | 13 route. 12 di antaranya artefak dokumen kerangka (kolom wajib kosong, mis. `_own()` mengakses `a["owner_id"]`). 1 pada data nyata (`POST /api/assets/{id}/dispose`, terkait A1-04) |
| Handler terjangkau dengan 400/409 untuk id luar lingkup | 50 route. Sinyal lemah: pengecekan status terjadi sebelum atau tanpa cek lingkup |

Positif palsu yang saya singkirkan manual:
- `GET /api/public/news/{id}` (publik).
- `ai/knowledge/docs/{id}`: basis pengetahuan memang lintas lingkup (`knowledge.py:259`).
- `imports/recipes/{id}`: resep impor global (tetap dicatat di R6-12).
- 4 route `ai/automations/*` (500 hanya karena kerangka, `_own` melakukan cek pemilik yang benar, `automations.py:167-173`).
- Pembaca HR/procurement bawaan pada dokumen outlet lain: sah (cakupan grup).

**Hasil tervalidasi manual per token bawaan:**
- `cfs.manager` dan `cfs.area` (Outlet Manager): 0 BOCOR/UBAH pada data nyata selain `approval-state` (R6-01). Pagar peran outlet bawaan efektif.
- `anon`: 0 BYPASS_AUTH. `noperm`/`staff_cfs`: hanya `approval-state`.
- Kebocoran terkonsentrasi pada token berperan back-office yang dibatasi 1 outlet (R6-02).

Keluaran: `authz_matrix.json` (gate + lingkup + status per token + `berubah`), `authz_matrix.csv`, `authz_summary.json`. **Regresi:** `r6/authz_assert.py` (pytest parametris: gate anon=401, tanpa izin=403, dan tidak ada BOCOR/UBAH pada data nyata). Saat ini 27 kasus gagal (= celah R6-01/02) dan 1754 lulus. Setelah perbaikan, jalankan ulang `authz_matrix.py` lalu pytest.

## 4. Uji berbasis properti (Hypothesis, `r6/prop/`)

| Uji | Invarian | Hasil |
|---|---|---|
| `test_ar_stateful.py` (150 contoh × 16 langkah: buat invoice ±auto_post, kirim, receipt nominal 0/0,01/…/-1000/lebih besar dari total, retry ganda, write-off) | outstanding ≥ 0; paid ≤ total; outstanding = total − paid; Σreceipt = paid; Σreceipt ≤ total; setiap JE seimbang; tidak ada dua JE posted untuk sumber sama | **Lulus** (dengan toleransi 0,0151). Contoh terkecil yang melanggar versi ketat: lihat R6-06 |
| `test_ar_writeoff_je.py` (40 contoh) | invoice `written_off` wajib punya tepat satu JE `ar_write_off` | **Dilanggar.** Contoh terkecil: `create (auto_post=False)` → `write-off` → 200 tanpa JE. Sama dengan **A1-05** |
| `static_invariants.py` atas snapshot (909 JE, 9 AR, 242 movement) | JE seimbang; sumber unik; AR/AP konsisten; saldo stok ≥ 0, nilai ≥ 0; tanda qty | Semua lulus (0 pelanggaran) |

Tidak dikerjakan karena waktu: invarian poin/voucher pakai-dua-kali dan stok lewat API transfer/penyesuaian (konkurensi dan retry adalah bagian R4). Batas mongomock berlaku (tanpa transaksi, sama dengan produksi standalone).

## 5. Perjalanan waktu (time-machine, `prop/time_travel.py`, hasil `time_travel.json`)

Jalur utama AR (tanggal default, period, JE, receipt) memakai `core.clock` (WIB) dengan benar di semua tepi. Satu pengecualian di R6-05.

| Kasus (UTC → WIB) | invoice_date | period | nomor invoice | JE |
|---|---|---|---|---|
| 31 Des 16:30Z (23:30 WIB) | 2026-12-31 | 2026-12 | INV-2026-00011 | JAE-2612 ok |
| **31 Des 17:30Z (00:30 WIB 1 Jan 2027)** | 2027-01-01 | 2027-01 | **INV-2026-00012** | JAE-2701-00001 ok |
| 31 Jan 17:30Z (1 Feb) | 2027-02-01 | 2027-02 | INV-2027-00001 | JAE-2702 ok |
| 28 Feb 2028 17:30Z (**29 Feb 2028**) | 2028-02-29 | 2028-02 | INV-2028-00001 | JAE-2802 ok |
| 29 Feb 2028 17:30Z (1 Mar) | 2028-03-01 | 2028-03 | INV-2028-00002 | JAE-2803 ok |

R4 mengerjakan eksperimen batas manual. Hasil otomatisasi ini konsisten dengan prinsip WIB di `core/clock.py`.

## 6. Temuan

### R6-01 · Sedang · `approval-state` hanya butuh login: nominal dan alur persetujuan PR/PO/penyesuaian stok/kasbon outlet lain terbaca siapa saja
- **Bukti:** `routers/procurement.py:88` dan `:187`, `routers/inventory.py:127`, `routers/hr.py:121` (`Depends(current_user)` saja). Eksperimen: `r6/tools/probe4.py` dan matriks (kelas BOCOR untuk `noperm`, `staff_cfs`, `cfs.manager`, `cfs.area`, `proc_cfs`, `fin_cfs`, `hr_cfs`, `inv_cfs`). `cfs.manager` membaca `amount`, `tier`, `steps.any_of_perms` PR dan PO RST yang tidak boleh dilihatnya (`GET /api/procurement/prs/{id}` untuk token yang sama menjawab 403 `OUTLET_OUT_OF_SCOPE`). Penyesuaian stok teruji pada dokumen kerangka, tetapi kode handler-nya sama (TK).
- **Verifikasi:** DE (PR, PO, kasbon), TK (adjustment)
- **Akibat:** pengguna mana pun (termasuk akun tanpa peran) mengetahui nominal PR/PO dan **nominal kasbon karyawan** (`advances`) di outlet mana pun, dan dengan mengurutkan id bisa memetakan struktur persetujuan.
- **CVSS v3.1:** AV:N/AC:L/PR:L/UI:N/S:U/C:L/I:N/A:N = **4.3**
- **Akar masalah:** teknis: dependensi `current_user` tanpa `require_perm`/lingkup dan fungsi servis (`get_pr_approval_state`, dst.) tidak menerima `user`. Desain: "state persetujuan" dianggap metadata.
- **Standar:** OWASP API1:2023 BOLA (https://owasp.org/API-Security/editions/2023/en/0xa1-broken-object-level-authorization/).
- **Perbaikan konkret:** ganti dengan izin baca entitas yang sama dan `enforce_outlet_scope` atas dokumen; buat fungsi `approval_state_for(user, entity_type, id)` terpusat.
- **Tes:** `authz_assert.py::test_lintas_lingkup_ditolak[GET /api/procurement/prs/{id_}/approval-state]` harus lulus.
- **Terkait:** A3-20 (hanya kasbon, Rendah). R6 memperluas ke PR, PO, dan penyesuaian stok dengan efek nominal, jadi saya naikkan ke Sedang.

### R6-02 · Sedang (bersyarat) · Peran back-office yang dibatasi satu outlet tetap bisa membaca dan mengubah dokumen outlet lain per id
- **Bukti:** matriks token `proc_cfs`/`fin_cfs`/`hr_cfs`/`inv_cfs` pada **data snapshot nyata**:
  - Pengadaan: `GET /api/procurement/prs/{id}`, `GET /pos/{id}`, `GET /pos/{id}/pdf`, `POST /pos/{id}/email` (**tulis: PO outlet lain dikirim ke supplier**).
  - Kas: `GET/PATCH/DELETE /api/finance/cash/accounts/{id}` dan `/reconcile`, `/history`.
  - Aset: `GET/PUT/DELETE /api/assets/{id}`, `/schedule`, `/revalue`.
  - Anomali: `GET /api/anomalies/{id}`, `POST /triage`.
  - HR: `GET /api/hr/advances/{id}`, `GET /service-charges/{id}`, `POST /service-charges/{id}/approve`, `GET /payroll/{id}`, `GET /salary-master/{employee_id}`, `GET /payroll/{cycle}/payslip/{emp}`, `GET /leaves/{id}`, `GET /leaves/summary/{emp}`.
  - Pada dokumen kerangka (bukti lemah, DG): voucher kas, nota kredit, bank-recon session, report-schedules, incentive-runs, RFQ, lamaran kerja.
  - Bukan temuan: `cfs.manager`/`cfs.area` (peran outlet bawaan) tidak bocor.
- **Verifikasi:** DE (daftar nyata), DG (daftar kerangka)
- **Akibat:** bersyarat. Seed memberi peran back-office semua outlet, jadi dampak nyata hanya bila administrator mempersempit `outlet_ids` akun back-office (fitur yang disediakan model data dan layar pengguna). Dalam kasus itu pembatasan outlet tidak berlaku pada daftar di atas dan pengguna mengira data sudah terbatas.
- **CVSS v3.1:** AV:N/AC:L/PR:H/UI:N/S:U/C:L/I:L/A:N = **3.8**. Severity rubrik: Sedang bersyarat.
- **Akar masalah:** cek `enforce_outlet_scope` ditaruh per handler (ratusan titik) dan modul keuangan, pengadaan, SDM memakai model lingkup yang berbeda (`LedgerScope` hanya di jurnal, `routers/finance.py:62-66`). Tidak ada penegakan di lapisan data.
- **Perbaikan konkret:** satu fungsi `load_scoped(coll, id, user)` untuk semua baca/tulis per id, dan ratchet tes seperti `collection_access_baseline` untuk lingkup.
- **Tes:** `authz_assert.py` (27 kasus gagal saat ini).
- **Terkait:** A3-13 (HR), A2-05 (stok), A2-17, A1-29 (journal `GET` sekarang memeriksa `ledger_scope`, **terbantah/diperbaiki di HEAD**: `fin_cfs` tidak bocor di jurnal).

### R6-03 · Sedang · `PATCH /api/master/{entity}/{id}` menerima field apa pun dan melewati validasi servis domain
- **Bukti:** `routers/master.py:228-255`: `patch = dict(payload)`, hanya `id/created_at/created_by/deleted_at` dibuang, lalu `$set: patch` (aturan semgrep (c)). Entitas: `bank-accounts`, `outlets`, `items`, `employees`, `vendors`, `chart-of-accounts`, `tax-codes`, `number-series`, dst. Bandingkan `cash_bank_service.save_account` (`:138-143`) yang memakai daftar putih dan validasi `gl_account_id`. Bukan dieksperimenkan dinamis, jadi **ST/TK**.
- **Verifikasi:** TK
- **Akibat:** pemegang izin tulis master (admin) dapat menimpa kolom turunan/sistem (mis. `gl_account_id` tanpa cek tipe akun, `balance`, `active`) dan mengabaikan aturan validasi di jalur domain. Sebagian entitas punya pembatas khusus (number-series, COA bila sudah ada posting).
- **CVSS v3.1:** AV:N/AC:L/PR:H/UI:N/S:U/C:N/I:L/A:N = **2.7**. Rubrik: Sedang (validasi lemah).
- **Standar:** OWASP API3:2023 BOPLA (https://owasp.org/API-Security/editions/2023/en/0xa3-broken-object-property-level-authorization/).
- **Perbaikan konkret:** daftar putih field per entitas di `ENTITIES`, dan arahkan `bank-accounts`/`employees` ke servis domain.
- **Terkait:** akar AM (validasi di batas sistem), A3-13.

### R6-04 · Sedang · Nama baris KDO/BDO dipakai sebagai regex mentah: 500 dan pencocokan item yang salah
- **Bukti:** `services/kdo_bdo_service.py:193` `{"$regex": f"^{name}$", "$options": "i"}`. Eksperimen `r6/tools/probe7.py` sebagai `cfs.manager`: `POST /api/outlet/kdo` dengan `name="("` dan `name="a{1,3}["` → **500**. `name="(a+)+$"` → 200 (diterima). Nama `.*` akan cocok dengan item pertama mana pun, sehingga baris diberi `item_id` yang salah dan biaya `unit_cost` yang salah (dugaan: tidak dijalankan).
- **Verifikasi:** DE (500), TK (salah cocok)
- **Akibat:** order dapur tanpa `item_id` bisa gagal atau tertaut ke bahan yang salah, lalu `est_cost` memengaruhi tingkat persetujuan (komentar SSOT-07 di kode). ReDoS di MongoDB mungkin (`(a+)+$` diterima, tapi mongod membatasi regex). Tidak ada eskalasi hak.
- **CVSS v3.1:** AV:N/AC:L/PR:L/UI:N/S:U/C:N/I:L/A:L = **5.4**
- **Perbaikan konkret:** `re.escape(name)` atau pencocokan `name_lower` dengan indeks.
- **Tes:** `POST /api/outlet/kdo` dengan `name="("` harus 200/422, bukan 500.
- **Terkait:** 17 hit aturan (d) lain bersifat dugaan (parameter `period`/`year`): validasi format `YYYY-MM` di batas.

### R6-05 · Sedang · Nomor invoice AR memakai tahun UTC: invoice bertanggal 1 Januari WIB bernomor tahun lama
- **Bukti:** `services/_ar/invoice.py:19` `datetime.now(timezone.utc).year`. Eksperimen `r6/prop/time_travel.py` (`time_travel.json`): pada 31 Des 17:30Z (00:30 WIB 1 Jan 2027) invoice berstempel `invoice_date=2027-01-01`, `period=2027-01`, bernomor **`INV-2026-00012`**, sedangkan JE-nya `JAE-2701-00001` benar. Pola yang sama di `services/leave_service.py:87,272` dan `models/leave_request.py:25` (nomor cuti, tahun UTC). Jendela masalah: 00:00–07:00 WIB tiap 1 Januari.
- **Verifikasi:** DE
- **Akibat:** nomor dokumen tidak selaras dengan tanggal dokumen, deret `AR_INV_SEQ_2026` terus berjalan untuk dokumen tahun 2027, dan faktur pajak/rekonsiliasi per tahun mengacak. Dampak pajak perlu dikonfirmasi konsultan (tidak pasti).
- **CVSS:** n/a (integritas data, bukan keamanan).
- **Perbaikan konkret:** `core.clock.today_str()[:4]`; sama untuk 3 titik cuti.
- **Tes:** `time_travel.py` kasus 2 harus menghasilkan `INV-2027-00001`.
- **Terkait:** A1 (penomoran), SSOT-11. Prinsip WIB sudah dipakai di jalur lain.

### R6-06 · Rendah · Toleransi 1 sen pada receipt AR: total terbayar bisa melebihi tagihan
- **Bukti:** `services/_ar/receipt.py:37` `amount > outstanding + 0.01`. Hypothesis (versi invarian ketat) menemukan contoh terkecil: invoice 224.000 dibayar 224.000,01 → 200 dan `paid_amount = 224000.01 > total`. Dengan toleransi 1,5 sen, 150 contoh × 16 langkah tidak menemukan pelanggaran lain (tidak ada akumulasi).
- **Verifikasi:** DE
- **Akibat:** selisih Rp 0,01 per invoice. Tidak material, tetapi invarian "terbayar ≤ total" tidak ketat dan menghalangi tes properti.
- **Perbaikan konkret:** satuan sen integer, tolak > outstanding.
- **Terkait:** A1-16 (toleransi float JE).

### R6-07 · Rendah · Token JWT (access + refresh) uji masuk riwayat git dan masih ada di HEAD
- **Bukti:** gitleaks `jwt` ×4, `test_reports/pytest/iter16_results.xml:1,3`, commit `0102166f` (2026-09-30), berkas masih terlacak di HEAD. Dekode tanpa verifikasi: HS256, akun dengan domain `fnbgroup.id` (demo), `exp` Okt 2026 (**sudah kedaluwarsa**). Tanda tangan **tidak cocok** dengan nilai `JWT_SECRET` yang terlihat di repo (`r6/tools/jwt_check.py`).
- **Verifikasi:** TK
- **Akibat:** kecil. Token kedaluwarsa dan akun demo. Risikonya hanya bila `JWT_SECRET` produksi lemah (token memungkinkan serangan tebak-rahasia offline).
- **CVSS v3.1:** AV:N/AC:H/PR:N/UI:N/S:U/C:L/I:N/A:N = 3.7
- **Perbaikan konkret:** hapus berkas dari repo, tambahkan `test_reports/` ke `.gitignore`, dan pastikan `JWT_SECRET` produksi acak ≥ 32 byte (deploy script sudah menghasilkannya, perlu diverifikasi R3).
- **Tidak ditulis:** nilai token.

### R6-08 · Sedang · Dependensi rentan dan tanpa lockfile frontend
- **Bukti:** §2.6 (`pip-audit.json`, `npm/audit.json`).
- **Verifikasi:** TK (versi), DG (keterjangkauan per CVE; ringkasan di §2.6).
- **Akibat:** DoS oleh pengguna berautentikasi lewat PDF/gambar/multipart; build frontend tidak reproduktif, dan dev-server rentan hanya di mesin pengembang.
- **CVSS v3.1 (representatif, DoS unggah):** AV:N/AC:L/PR:L/UI:N/S:U/C:N/I:N/A:L = 4.3
- **Perbaikan konkret:** naikkan `fastapi`/`starlette`, `pypdf` (≥6.9.2), `pillow` 13, `python-multipart` 0.0.31, `pymongo` ≥ 4.6.3; hapus `python-jose`, `ecdsa`; commit `package-lock.json`; jadwalkan `pip-audit` dan `npm audit` di CI.

### R6-09 · Rendah · Galat posting jurnal ditelan di 4 titik (aset tetap dan write-off AR)
- **Bukti:** semgrep aturan (f) `fixed_asset_service.py:252-266,351-362,401-427`, `_ar/write_off.py:55-88`. Konfirmasi dinamis di round 1 (exp5) dan uji properti R6 (R6 §4).
- **Verifikasi:** TK dan DE
- **Akibat:** sudah tercakup A1-04 (Kritis) dan A1-05 (Tinggi). Tidak dihitung sebagai temuan baru. Aturan (f) menjadi alat deteksi regresi yang berguna di CI.

### R6-10 · Rendah · Kode referral dan kode voucher memakai `random` (bukan `secrets`)
- **Bukti:** `services/customer_service.py:16` (`TORA-` + 4 karakter, ruang 36⁴ ≈ 1,7 juta), `services/reward_service.py:22` (10 karakter). Semgrep aturan (b); bandit/ruff S311.
- **Verifikasi:** TK
- **Akibat:** kode referral 4 karakter bisa ditebak lewat enumerasi dan kode voucher dari PRNG Mersenne dapat diprediksi bila banyak keluaran terlihat. Risiko kecil dan tidak diuji dinamis.
- **CVSS v3.1:** AV:N/AC:H/PR:N/UI:N/S:U/C:N/I:L/A:N = 3.7
- **Perbaikan konkret:** `secrets.choice`, referral ≥ 8 karakter.

### R6-11 · Rendah · Hak baca/ubah terlalu longgar pada beberapa route "login-saja"
- **Bukti:** 47 route yang menjawab 200 ke pengguna tanpa peran (gate fase 1), mis. `GET /api/admin/permissions` (katalog 207 izin), `GET /api/tax/config`, `GET /api/efaktur/company-tax-info` (NPWP dan alamat perusahaan), `GET /api/outlet-budget/increase-requests`, `GET /api/uploads/list`. Plus `DELETE /api/imports/recipes/{id}` (`services/smart_import/service.py:787-789`: soft-delete resep impor bersama tanpa pemeriksaan pemilik; hanya butuh `import.smart.use`).
- **Verifikasi:** DE
- **Akibat:** informasi perusahaan dan konfigurasi terbuka ke semua akun login (termasuk pelanggan loyalty? tidak, mereka punya jalur sendiri). Resep impor bersama dapat dihapus oleh pemegang izin impor mana pun.
- **Perbaikan konkret:** `require_perm` ringan atau filter field. Tambah pemeriksaan pemilik pada delete resep.
- **Terkait:** A3-13, A3-20.

### R6-12 · Rendah · 287 akses DB langsung di 35 router dan 200 pemanggilan `get_db()`
- **Bukti:** semgrep aturan (a). Berkas teratas: `routers/admin.py` 41, `crm_analytics.py` 26, `admin_menu.py` 21.
- **Verifikasi:** ST
- **Akibat:** hilangnya satu jalur penegakan lingkup/validasi (R6-02 dan R6-03 berasal dari sini). Kebersihan arsitektur.
- **Perbaikan konkret:** ratchet semgrep di CI (aturan `r6-a-router-direct-db`) yang hanya boleh turun.

## 7. Terbantah dan hal yang baik
- **Gerbang izin lengkap:** tidak ada route tanpa dependensi auth (837 non-publik → 401) dan izin selalu dievaluasi sebelum validasi body (733 → 403).
- **Peran outlet bawaan** (Outlet Manager/Staff) tidak bocor lintas outlet pada 292 route teruji (kecuali R6-01).
- **A1-29 terbantah:** `GET /api/finance/journals/{id}` kini memeriksa `ledger_scope` (`routers/finance.py:62-66`); token `fin_cfs` tidak bocor.
- **Jurnal selalu seimbang** dan sumber unik di snapshot (909 JE) dan di 150 skenario stateful. Saldo stok tidak negatif.
- **Tanpa default rahasia** di `os.environ.get` (aturan g: 0 hit).
- **WIB di jalur utama:** `core.clock` benar di semua tepi yang diuji, termasuk 29 Februari 2028.
- **Tidak ada rahasia sungguhan di riwayat git** (gitleaks): tiga hit TaxConfig positif palsu dan satu berkas JWT kedaluwarsa.

## 8. Cara mengulang
```bash
cd KERJA/r6 && . ./env.sh
$PY authz_matrix.py > authz_run.log 2>&1      # ±50 detik, hasil authz_matrix.json/.csv
$PY tools/make_summary.py                     # authz_summary.json
$PY -m pytest authz_assert.py -q --tb=no -p no:cacheprovider
$PY prop/test_ar_stateful.py; $PY prop/test_ar_writeoff_je.py
$PY prop/time_travel.py; $PY prop/static_invariants.py
./venv/bin/python tools/gen_rules.py && ./venv/bin/semgrep scan --metrics=off --config rules/custom.yml --exclude tests --exclude seed /home/user/ERPFNB/backend
./bin/gitleaks detect --source /home/user/ERPFNB --log-opts=--all --redact --report-path gitleaks.json
./venv/bin/pip-audit -r /home/user/ERPFNB/backend/requirements.txt -f json -o pip-audit.json
```
Semua skrip mengacu path absolut dan memakai DB in-memory `audit_r6` yang dibuang di akhir.

## 9. Keterbatasan
- mongomock bukan MongoDB sungguhan (regex PCRE/agregasi berbeda; tanpa transaksi).
- 81 dari 292 route "teruji" memakai dokumen kerangka (bukti lemah). Kolom `sumber_id` memisahkan keduanya.
- 67 route tidak teruji dan 79 hit aturan (e) belum diperiksa satu per satu (bahan R4).
- Aturan (c) hanya 6 dari 40 hit dipastikan manual. Tidak ada uji dinamis untuk R6-03.
- Uji properti hanya menyentuh modul AR; poin/voucher dan stok lewat API belum.
