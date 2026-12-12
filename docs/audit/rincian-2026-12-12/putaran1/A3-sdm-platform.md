# A3 — Audit statis domain SDM & Platform (putaran 1) · commit `e89753d`

Subagen A3. Sudut pandang: **audit statis** (membaca kode jalur tulis/baca) untuk SDM (karyawan, gaji, cuti, lembur,
reimburse, kasbon, payroll, service charge/insentif, PPh 21/BPJS), persetujuan, auth/RBAC, platform data (Data
Management, backup/arsip/retensi, audit log, berkas/unggahan, pengaturan rahasia), AI & integrasi, serta konten publik.
Ditambah 4 eksperimen in-process (harness mongomock, DB `audit_a3`, di-drop otomatis) untuk temuan yang paling berat.

## Ringkasan untuk pemilik

- **Ada 22 temuan: 2 Kritis, 8 Tinggi, 8 Sedang, 4 Rendah.**
- **Kritis 1 — berkas lampiran privat terbuka tanpa login** (struk, rekening koran, invoice, slip setor, bukti opname).
  Berkasnya tersaji di alamat `/uploads/...` tanpa pemeriksaan login. Selain itu, setiap pengguna yang login (termasuk
  staf toko) bisa melihat daftar semua lampiran beserta alamat tersebut. Ini sudah dibuktikan lewat eksperimen.
- **Kritis 2 — hitungan dan laporan PPh 21 tidak sesuai aturan yang berlaku sejak 2024 (TER, PP 58/2023).**
  - Ekspor SPT PPh 21 selalu mengisi NPWP dengan nol.
  - Ekspor itu juga ikut menghitung payroll yang masih draft.
  - Perlu dikonfirmasi ke konsultan pajak.
- **Uang bisa keluar dua kali:**
  - Service charge/insentif satu periode bisa terbentuk dua kali (dua dokumen, nomor sama), keduanya bisa disetujui,
    lalu payroll menjumlahkan keduanya. Sudah dibuktikan lewat eksperimen.
  - Seorang karyawan bisa ikut dua payroll pada periode yang sama bila pindah toko.
- **Jejak audit tidak bisa dipercaya penuh:**
  - Hash kata sandi tersimpan di audit log dan terbaca peran Executive/Owner/Finance Manager (dibuktikan).
  - Super admin bisa menghapus atau menimpa audit log lewat Data Management tanpa meninggalkan jejak.
- **Proses SDM tidak tersambung dengan benar:**
  - Cuti yang diajukan dari layar memakai ID akun, bukan ID karyawan, sehingga kuota dan rekap per toko keliru (dibuktikan).
  - Lembur bisa disetujui manajer toko untuk toko lain, dan lembur tidak pernah dibayar lewat payroll.

## 1. Metode & cakupan

**Pendekatan** (dikutip di tiap temuan):
- P1 model vs jalur tulis
- P2 jalur baca vs jalur tulis
- P3 relasi
- P4 lingkup/kepemilikan/identitas
- P5 invarian domain
- P6 cek frontend
- P7 waktu & uang
- P8 PII & standar (UU PDP)
- P9 status perbaikan lama

**Penyebut** dari `inventaris/` (heuristik, setiap temuan dikonfirmasi ulang di kode):

| Unsur lingkup A3 | Total | Dibaca/diperiksa | Catatan |
|---|---|---|---|
| Koleksi aktif (matriks) | 72 | 35 (49%) | Semua 16 koleksi bertanda uang/legal dibaca; 13 di antaranya dibaca alur tulis-bacanya secara mendalam, sedangkan `foc_entries`, `vouchers` dan `lb_fund_ledger` hanya sekilas. Koleksi PII/izin/audit utama juga dibaca: `users`, `roles`, `refresh_tokens`, `audit_log`, `attachments`, `employees`, `system_settings`, `job_applications`. |
| Route by-id A3 (baris matriks) | 155 | 89 (57%) | Seluruh rute HR/approval/admin user/upload/data/AI-actions. CMS/SEO/anomali/AI-knowledge/bulk-import/voucher = sampel tidak dibaca. Matriks: `KERJA/putaran1/A3-matriks.csv` (generator `KERJA/A3/buat_matriks_a3.py`). |
| Route A3 total (ringkasan) | 377 | ±170 | Termasuk rute non-by-id di router yang dibaca. |
| Situs tulis app ke koleksi A3 | 290 (ringkasan: 286) | ±115 (40%) | Hitungan per berkas di `KERJA/A3/a3_sites.json`; semua situs di `_hr_payroll/`, `_hr/` (kecuali voucher/foc/lb_fund), `leave_service`, `self_service`, `admin.py`, `auth_service`, `_approval/`, `upload_service`, `ai/agent/actions`, `ai/automations`, `ai/privacy`. |
| Router | 47 | 20 | hr, me, leave, admin, approvals, approval_matrix (sebagian), data_management, master, uploads, files, telegram, public_content/public_menu (sebagian), report_schedules (guard), notifications, admin_ops (arsip), auth, ai_agent (aksi), tax (PPh 21). |
| Service | 104 | 33 | Daftar di §5. |
| Core / model | 21 / 4 | 8 / 2 | security, db, collections, audit, secrets, object_storage, config, scope; models/leave_request, models/master. |

**Eksperimen** (dapat diulang):
- Skrip: `KERJA/A3/eksperimen_a3.py`.
- Keluaran mentah: `KERJA/A3/hasil_eksperimen_a3.txt`.
- Harness `KERJA/harness/boot.py`, seed `snapshot`, DB `audit_a3`, `yield_ops=True`.
- Tidak ada nilai rahasia yang dicetak. Untuk hash, skrip hanya mencetak boolean "berawalan `$2`".

| Eksperimen | Hasil |
|---|---|
| E1 lampiran privat | Upload oleh `hr.officer`. Pengguna lain (`cfs.manager`) memanggil `/api/uploads/list` dan mendapat item itu beserta `storage_path`. `GET /api/uploads/{id}` → **403** (guard bekerja), tetapi klien **anonim** `GET /uploads/<storage_path>` → **200**, isi identik. |
| E2 audit user | Admin membuat user; `executive@` membaca `/api/admin/audit-log` → 200, field `after.password_hash` **ada**, dan nilainya berbentuk bcrypt. |
| E3 service charge | 2× `calculate` bersamaan → **2 dokumen** periode+toko sama, `doc_no` identik; keduanya **approve 200**. |
| E4 cuti dari UI | Payload persis seperti `LeaveRequests.jsx:414` → `employee_id` = `users.id`, **tidak ada** di `employees`; `outlet_id` = null. |

**Batasan:**
- mongomock ≠ MongoDB. Race dibuktikan dengan `yield_ops` (meniru round-trip jaringan; produksi 1 worker uvicorn + MongoDB standalone tanpa transaksi).
- Klaim pajak/ketenagakerjaan diberi label "perlu dikonfirmasi ke konsultan".
- Tes aplikasi tidak dijalankan.

## 2. Tabel ringkas temuan

| ID | Sev. | Pend. | Ver. | Judul |
|---|---|---|---|---|
| A3-01 | Kritis | P4/P8/P9 | DE | Lampiran privat tersaji tanpa login lewat `/uploads/…`; daftar lampiran + path terbuka untuk semua pengguna login |
| A3-02 | Kritis | P2/P5/P7/P8 | TK | PPh 21 bukan TER (PP 58/2023), 2 mesin berbeda, BPJS tidak masuk bruto; ekspor SPT: NPWP selalu nol, ikut draft; THR tak ada |
| A3-03 | Tinggi | P1/P5 | DE | Service charge/insentif: dobel dokumen per periode (indeks unik tak berlaku), keduanya bisa approve/post → dibayar dua kali; tanpa SoD |
| A3-04 | Tinggi | P5/P3 | TK | Tidak ada keunikan karyawan-per-periode di payroll: pindah toko / payroll grup vs toko → gaji dobel |
| A3-05 | Tinggi | P8 | DE | `audit_log` menyimpan `password_hash` user baru; terbaca Executive/Owner/Finance Manager |
| A3-06 | Tinggi | P5/P9 | TK | Audit log bisa dihapus/ditimpa (DM delete/import, restore parsial, override retensi 1 hari); delete/import/export DM tak diaudit |
| A3-07 | Tinggi | P1/P4/P5/P6 | DE | Cuti: `employee_id` campur ID akun/ID karyawan, `outlet_id` kosong, kuota bisa dilewati klien, status konsumen salah |
| A3-08 | Tinggi | P4/P2/P5 | TK | Lembur: manajer toko melihat & menyetujui lembur semua toko; lembur tak pernah dibayar payroll; tanpa batas jam legal |
| A3-09 | Tinggi (bersyarat) | P2 | TK | Tier persetujuan kasbon membaca `amount` (tidak ada) bukan `principal` → selalu tier terendah |
| A3-10 | Tinggi (bersyarat) | P4 | TK | Reset password/ubah user tanpa cek hak target → pemegang izin reset bisa mengambil alih super admin |
| A3-11 | Sedang | P4/P6/P3 | TK | Tautan karyawan↔akun lewat email/user_id tanpa unik; UI tidak bisa mengisi tautan → self-service praktis mati / salah orang |
| A3-12 | Sedang | P5 | TK | Engine approval (`_approval/runtime`) tulis tanpa CAS status → lost update (mis. dibatalkan lalu "disetujui") |
| A3-13 | Sedang | P4/P8 | TK | Rute payroll/gaji/kasbon/karyawan tanpa lingkup toko; `/api/master/employees` terbuka untuk semua login dengan masking daftar-hitam |
| A3-14 | Sedang | P5/P7 | TK | Kasbon: cicilan periode lewat/terlewat tak pernah dipotong otomatis; overwrite array jadwal tanpa CAS; JE gagal → status menggantung |
| A3-15 | Sedang | P5 | TK | `post_payroll` gagal sebagian: JE sudah terposting & sebagian kasbon lunas, status kembali approved; batal tak membalik JE |
| A3-16 | Sedang | P8 | TK | PII ke LLM: `mask_pii` default mati; gaji/kesehatan (data spesifik UU PDP) tidak masuk pola PII |
| A3-17 | Sedang | P8 | TK | Ekspor/preview Data Management ikut `password_hash`, `refresh_tokens`, `system_settings`; flag `include_system` tak dipakai |
| A3-18 | Sedang | P8/P9 | TK | Koleksi `*_archive` tanpa registri/indeks/retensi (log & notifikasi disimpan selamanya); data pelamar tanpa retensi/persetujuan, PII di log |
| A3-19 | Rendah | P5 | TK | Keputusan reimburse/lembur/batal cuti/mark-paid kasbon tanpa CAS; aksi AI macet di `executing` |
| A3-20 | Rendah | P4 | TK | Higiene RBAC: role terhapus tetap memberi izin, delegasi abaikan status pendelegasi, access token tak dicabut saat reset, `approval-state` login-saja |
| A3-21 | Rendah | P2/P1 | TK | Ketidakcocokan baca/tulis kecil: cari `employee_code` (field `code`), AI staffing baca status `pending`, model karyawan usang, mesin PPh 21 mati |
| A3-22 | Rendah | P8 | TK | Rahasia/pengaturan: `is_secret` bisa dimatikan pemanggil, kunci Fernet diregenerasi diam-diam, webhook Telegram tanpa rahasia bila env kosong |

## 3. Rincian temuan

### A3-01 · Kritis · Lampiran privat tersaji tanpa login lewat `/uploads/…`, dan path-nya dibagikan ke semua pengguna login
- **Bukti:** semua @ e89753d.
  - `backend/server.py:344-345` memasang `app.mount("/uploads", StaticFiles(directory=settings.upload_dir))` tanpa auth.
  - `backend/core/config.py:29-32` memberi komentar "single root (== /uploads static mount)".
  - `core/object_storage.py:42-43`: `_local_root()` = `UPLOAD_DIR` yang sama.
  - `services/upload_service.py:163` menyimpan berkas privat di `aurora-erpfnb/private/<kategori>/<yyyy-mm>/<uuid>.<ext>`, di dalam root itu.
  - `deploy/Caddyfile:16` meneruskan `/uploads/*` ke backend.
  - `routers/uploads.py:37-50` dan `services/upload_service.py:286-301`: `list_attachments` hanya memakai `current_user`, tanpa guard kepemilikan, dan mengembalikan `storage_path`.
  - Guard `_assert_can_access_attachment` (`upload_service.py:201-258`) hanya dipakai di rute by-id.
  - Eksperimen E1 (`KERJA/A3/eksperimen_a3.py`): anonim → 200, isi identik.
- **Verifikasi:** DE.
- **Akibat:**
  - Struk, rekening koran, invoice vendor, slip setor bank dan bukti opname (`ALLOWED_CATEGORIES`, `upload_service.py:68-77`) bisa diunduh siapa pun yang memegang URL-nya, tanpa login.
  - Staf toko mana pun bisa mendaftar **semua** lampiran grup (nama berkas, pengunggah, tautan dokumen) lalu mengunduhnya.
  - URL juga bocor lewat riwayat browser, log proxy dan tangkapan layar.
- **Akar masalah:**
  - Teknis: penyatuan root unggahan dengan static mount (SSOT-09/B6) membuat folder `private/` ikut tersaji statis.
  - Desain: "UUID tak tertebak" diperlakukan sebagai kontrol akses.
  - Proses: tidak ada tes yang memanggil `/uploads/<private>` tanpa cookie.
- **Standar:**
  - OWASP ASVS V4.1 (akses dikontrol di sisi server, setiap permintaan): https://owasp.org/www-project-application-security-verification-standard/
  - CWE-552: https://cwe.mitre.org/data/definitions/552.html
  - UU PDP 27/2022 Pasal 35 (kewajiban mengamankan data pribadi).
- **Kontrol ideal:**
  - Berkas privat hanya keluar lewat endpoint yang memeriksa hak.
  - Static mount hanya untuk prefiks `public/`.
- **Perbaikan konkret:**
  - Ganti mount `/uploads` dengan handler yang menolak path di bawah `aurora-erpfnb/private/`, atau pindahkan root privat ke direktori lain.
  - `list_attachments` menerima `user` dan memfilter dengan aturan yang sama seperti `_assert_can_access_attachment` (minimal `uploaded_by = user` kecuali `*`, atau wajib `source_type/source_id` plus izin domain).
  - Jangan kembalikan `storage_path` ke klien.
- **Perbaikan data:**
  - Tidak perlu memindahkan berkas bila mount diubah.
  - Telusuri log akses proxy untuk `GET /uploads/aurora-erpfnb/private/` dari klien tak berlogin.
- **Tes yang membuktikan perbaikan:** E1 dibalik. Anonim `GET /uploads/<private>` → 404/403; pengguna lain `GET /api/uploads/list` tidak melihat item milik orang lain.
- **Terkait:** A3-13, R3.

### A3-02 · Kritis · PPh 21 tidak memakai TER, mesin ganda tidak konsisten, dan ekspor SPT berisi NPWP nol serta payroll draft
- **Bukti:**
  - `services/hr_constants.py:87-97`: `_calc_pph21` memakai metode lama yang disetahunkan (`monthly_gross * 12`, biaya jabatan 5% maks 6 jt, PTKP, tarif progresif, lalu `/12`). Tidak ada TER bulanan dan tidak ada rekonsiliasi Desember.
  - `services/_hr_payroll/cycle.py:97,143-147`:
    - setting `TAX_PPH21_ENABLED` default `"false"`, jadi tanpa setting **PPh 21 = 0 untuk semua**;
    - bruto tidak menambah JKK/JKM/JKes porsi pemberi kerja dan tidak mengurangi iuran JHT/JP karyawan;
    - variabel (service charge/insentif) ikut dikali 12.
  - Mesin kedua: `services/tax_service.py:134` `calc_pph21_monthly` (tanpa biaya jabatan) dan `:164-182` `calc_pph21_for_payroll` membaca `employee_lines`/`gross_salary` yang tidak pernah ditulis payroll (mati). `TAX_PPH21_METHOD` (`tax_service.py:48`) tidak dipakai.
  - Ekspor SPT `routers/tax.py:149-175`:
    - `status $in ["posted","approved","draft"]` (`:166`, juga `:223`);
    - `.to_list(50)`;
    - `"NPWP": emp.get("npwp", "000000000000000")` (`:175`), padahal snapshot karyawan payroll (`cycle.py:157-167`) tidak memuat `npwp`/NIK, sehingga NPWP selalu nol.
  - THR: tidak ada kode THR di `services/_hr_payroll/` maupun `hr_constants.py` (grep kosong).
  - BPJS `hr_constants.py:18` memakai batas upah JP `9_559_600` (nilai 2023; perlu dikonfirmasi ke konsultan, angka terbaru lebih tinggi).
- **Verifikasi:** TK.
- **Akibat:**
  - Potongan PPh 21 bulanan berbeda dari TER: kurang atau lebih potong tiap bulan, tanpa koreksi akhir tahun.
  - Bukti potong dan SPT Masa yang dibuat dari ekspor memuat NPWP salah dan memasukkan payroll yang belum final.
  - Bila setting PPh 21 belum dinyalakan, tidak ada potongan sama sekali.
  - Semua ini menimbulkan risiko sanksi dan selisih pajak yang ditanggung perusahaan. Perlu dikonfirmasi ke konsultan pajak.
- **Akar masalah:** mesin pajak ditulis sebelum PP 58/2023 dan tidak diperbarui; snapshot payroll tidak dirancang sebagai sumber dokumen pajak; tidak ada uji kontrak payroll ke ekspor SPT.
- **Standar** (perlu dikonfirmasi ke konsultan):
  - PP 58/2023 dan PMK 168/2023 (TER PPh 21): https://peraturan.bpk.go.id (cari "PP 58 Tahun 2023") dan https://jdih.kemenkeu.go.id (cari "PMK 168 Tahun 2023").
  - Permenaker 6/2016 (THR).
- **Kontrol ideal:**
  - Satu mesin PPh 21 (TER kategori A/B/C untuk Januari–November, perhitungan tahunan Desember) yang memakai bruto lengkap.
  - Snapshot NPWP/NIK/PTKP per karyawan di payroll.
  - Ekspor hanya dari payroll `posted`.
- **Perbaikan konkret:**
  - Implementasikan tabel TER.
  - Hapus `tax_service.calc_pph21_for_payroll`/`calc_pph21_monthly`, atau jadikan satu fungsi.
  - Simpan `npwp`, `nik` dan `ptkp_status` di `employees[]` saat `create_payroll`.
  - Ekspor: hanya `posted`, tanpa batas 50, tolak bila NPWP/NIK kosong.
  - Tambah komponen THR.
  - Batas BPJS diambil dari setting bertanggal.
- **Perbaikan data:** hitung ulang PPh 21 untuk periode sejak Januari 2024 bersama konsultan, lalu buat pembetulan SPT bila perlu.
- **Tes yang membuktikan perbaikan:** kasus TER resmi (contoh di PMK 168/2023) dihitung oleh `create_payroll`; ekspor SPT dari payroll draft ditolak; NPWP di ekspor = NPWP karyawan.
- **Terkait:** A1 (jurnal payroll / utang PPh 21), A3-21.

### A3-03 · Tinggi · Service charge dan insentif satu periode bisa terbentuk dua kali, keduanya disetujui dan diposting, lalu dibayar dua kali
- **Bukti:**
  - `services/_hr/service_charge.py:140-176`: cari dulu lalu insert (`find_one` lalu `insert_one`).
  - Indeks pelindung `core/db.py:399-404` berlaku parsial hanya pada status `["in_progress","draft"]`, padahal kode hanya menulis `calculated/approved/posting/posted`, jadi indeks **tidak pernah berlaku** (P9: perbaikan "Phase 4-Perf"/RC-1 tidak tuntas).
  - `doc_no` `SC-{period}-{code}` tidak unik (tidak ada di `_DOC_NO_UNIQUE`).
  - Pola yang sama ada di `services/_hr/incentive.py:182-217`.
  - Approve dan post hanya mengecek status masing-masing dokumen (`service_charge.py:200-226`); tidak ada cek "sudah ada dokumen posted untuk periode+toko".
  - Payroll menjumlahkan semua dokumen posted (`_hr_payroll/cycle.py:41-55`, `sc_by_emp[...] += amount`).
  - Recalculate `update_one({"id"})` (`:173`) tanpa CAS status.
  - Tidak ada SoD: `approve` tidak membandingkan `calculated_by`; HR_MANAGER memegang `calculate` dan `post` (`seed/seed_demo.py:214`).
  - Eksperimen E3: 2 dokumen, `doc_no` sama, keduanya approve 200.
- **Verifikasi:** DE untuk dokumen dobel dan approve; TK untuk payroll yang menjumlahkan.
- **Akibat:** klik ganda atau dua pengguna menghitung bersamaan menghasilkan bagi hasil service charge dan insentif yang masuk ke gaji dua kali, plus jurnal dobel. Satu orang bisa menghitung, menyetujui dan memposting sendiri.
- **Akar masalah:** find-then-insert tanpa indeks unik yang hidup; desain status tidak sinkron dengan indeks; tidak ada SoD.
- **Standar:** CWE-362: https://cwe.mitre.org/data/definitions/362.html ; prinsip SoD (COSO).
- **Kontrol ideal:** satu dokumen aktif per (periode, toko) dijamin DB, dan pemisahan pembuat dan penyetuju.
- **Perbaikan konkret:**
  - Indeks unik `(period, outlet_id)` parsial `status ∈ {calculated, approved, posting, posted}` dan `deleted_at: null` untuk `service_charge_periods` dan `incentive_runs` (insentif: `(period, scheme_id, outlet_id)`).
  - Masukkan keduanya ke `_DOC_NO_UNIQUE`.
  - `insert_one` yang menangkap `DuplicateKeyError` lalu mengubahnya jadi update.
  - Recalculate dengan filter `status: "calculated"`.
  - Approve menolak bila `calculated_by == user.id`.
- **Perbaikan data:** cari periode+toko dengan lebih dari 1 dokumen non-cancelled; untuk payroll yang sudah memakainya, hitung kelebihan bayar per karyawan.
- **Tes yang membuktikan perbaikan:** E3 diulang → 1 dokumen / 1×409; approve oleh penghitung → 403.
- **Terkait:** A3-04, A1.

### A3-04 · Tinggi · Payroll tidak menjamin satu karyawan dibayar sekali per periode
- **Bukti:**
  - Indeks `core/db.py:409-414`: unik `(period, outlet_id)` parsial `["draft","approved","posted"]`, tidak mencakup `posting`.
  - Cek duplikat `services/_hr_payroll/cycle.py:90-93` berupa find-then-insert, dengan `outlet_id $in [outlet, None]`.
  - Daftar karyawan diambil dari `employees.outlet_id` **saat ini** (`cycle.py:100-107`).
  - Tidak ada pemeriksaan bahwa karyawan sudah ada di payroll lain pada periode itu.
  - Tidak ada `termination_date` atau proporsi hari kerja.
- **Verifikasi:** TK.
- **Akibat:**
  - Karyawan yang pindah toko setelah payroll toko A diposting akan masuk lagi ke payroll toko B pada periode yang sama.
  - Dua payroll toko yang dibuat hampir bersamaan dengan payroll grup (outlet kosong) bisa lolos bersama, karena kunci indeksnya berbeda.
  - Akibatnya gaji, BPJS dan PPh 21 dobel.
- **Akar masalah:** keunikan dijaga di tingkat dokumen (toko), bukan di tingkat baris karyawan.
- **Kontrol ideal:** invarian "satu karyawan, satu baris gaji aktif per periode".
- **Perbaikan konkret:**
  - Saat `create_payroll`, tolak karyawan yang sudah muncul di `payroll_cycles` aktif periode itu (`employees.employee_id`).
  - Lebih kuat lagi: koleksi pengunci `payroll_employee_period` dengan unik `(employee_id, period)` yang diisi saat create dan dilepas saat cancel.
  - Masukkan `posting` ke partial index.
- **Perbaikan data:** query periode × `employees.employee_id` yang muncul di lebih dari 1 payroll non-cancelled.
- **Tes yang membuktikan perbaikan:** pindahkan karyawan setelah posting payroll toko A → create payroll toko B menolak atau melewati karyawan itu.
- **Terkait:** A3-03, A3-15.

### A3-05 · Tinggi · Hash kata sandi user baru tersimpan di audit log dan bisa dibaca peran non-admin
- **Bukti:**
  - `routers/admin.py:149`: `audit_log(..., action="create", after=serialize(doc))`. `serialize` hanya membuang `_id` (`core/db.py:518-534`), sehingga `password_hash` ikut masuk.
  - `routers/admin.py:482-510` mengembalikan `serialize(d)` kepada pemegang `admin.audit_log.read` (GRANTS: EXECUTIVE, OWNER, FINANCE_MANAGER, `services/rbac_sync.py:24`).
  - Eksperimen E2: kunci ada dan nilainya berbentuk bcrypt.
- **Verifikasi:** DE.
- **Akibat:**
  - Hash bisa diserang offline (terutama kata sandi lemah atau awal), lalu dipakai untuk mengambil alih akun, termasuk admin.
  - Hash ikut terbawa ke backup, ekspor dan arsip audit.
- **Akar masalah:** helper audit menyimpan dokumen mentah tanpa daftar-hitam field rahasia.
- **Standar:** OWASP ASVS V7.1.1 (jangan mencatat kredensial); CWE-532: https://cwe.mitre.org/data/definitions/532.html
- **Kontrol ideal:** `core/audit.log` menyaring kunci rahasia secara terpusat (`password_hash`, `pin_hash`, token, secret).
- **Perbaikan konkret:** redaksi kunci di `core/audit.py` sebelum insert, dan di `list_audit_log` saat baca.
- **Perbaikan data:** `$unset` `after.password_hash`/`before.password_hash` di `audit_log` dan `audit_log_archive`. Sarankan reset kata sandi untuk akun yang dibuat sejak fitur ini ada.
- **Tes yang membuktikan perbaikan:** E2 → kunci tidak ada.
- **Terkait:** A3-06, A3-17.

### A3-06 · Tinggi · Jejak audit tidak append-only: bisa dihapus, ditimpa atau disembunyikan, dan aksi data massal tidak tercatat
- **Bukti** (`routers/data_management.py`):
  - `:509-543` `/delete` dengan `"ALL"` atau kategori `system` menghapus semua koleksi kecuali `PROTECTED` (`:103`). Yang terhapus termasuk `audit_log`, `*_archive`, `payroll_cycles` dan `journal_entries`. Hanya `logger.warning` (`:543`), **tanpa entri audit**.
  - `:328-391` `/import` dengan `mode="replace"` → `delete_many({})` lalu `insert_many` ke koleksi terdaftar mana pun, termasuk `audit_log`, `users` dan `journal_entries`. Hanya `logger.info` (`:391`).
  - `:182-207` `/export` tanpa audit.
  - Restore `services/backup_service.py:574` hanya mengganti koleksi yang ada di arsip, dan arsip tidak ditandatangani. Tar berisi `audit_log.bson` saja bisa mengganti audit log. Entri audit restore ditulis **setelah** pemulihan (`data_management.py:470`).
  - `routers/admin_ops.py:125-132` menerima `retention_overrides` (minimum 1 hari, `archival_service.py:78`). Audit bisa dipindah ke `audit_log_archive`, yang tidak ditampilkan `/api/admin/audit-log`.
  - `core/audit.py` menelan kegagalan tulis.
- **Verifikasi:** TK.
- **Akibat:**
  - Satu akun super admin (atau sesi yang dicuri) bisa menghapus bukti transaksi dan jejak audit tanpa sisa di aplikasi.
  - Dokumen keuangan wajib disimpan 10 tahun (UU KUP Pasal 28; perlu dikonfirmasi ke konsultan).
- **Akar masalah:** Data Management dirancang sebagai alat developer, bukan operasi produksi; tidak ada kategori "tidak boleh dihapus".
- **Standar:** ISO 27001 A.8.15 (perlindungan log); OWASP ASVS V7.3.
- **Kontrol ideal:**
  - `audit_log`, arsipnya dan dokumen bernomor tidak bisa dihapus atau ditimpa dari UI.
  - Setiap aksi massal dicatat **sebelum** dijalankan, lengkap dengan alasan.
- **Perbaikan konkret:**
  - Tambah `immutable=True` di `core/collections.py` untuk `audit_log`, `journal_entries` dan dokumen pajak/payroll. Delete dan import replace menolak koleksi itu.
  - `audit.log` sebelum delete/import/export.
  - Batas minimum override retensi audit (≥ 365 hari).
  - Restore yang mengganti `audit_log` wajib mengandung semua koleksi (snapshot penuh) atau ditolak.
  - Kirim salinan audit ke penyimpanan append-only di luar DB.
- **Perbaikan data:** tidak ada.
- **Tes yang membuktikan perbaikan:** DM delete `["system"]` tidak menyentuh `audit_log`; import replace `audit_log` → 403; entri audit `data_delete` ada.
- **Terkait:** A3-05, A3-17, A3-18.

### A3-07 · Tinggi · Cuti tersimpan dengan identitas karyawan yang salah, tanpa toko, dan kuotanya bisa dilewati
- **Bukti:**
  - Frontend `frontend/src/portals/hr/LeaveRequests.jsx:414` mengirim `api.post("/hr/leaves", { ...form, employee_id: currentUserId })`, yaitu `users.id`.
  - `services/leave_service.py:106-116`: `employee_id = payload.get("employee_id") or user_id`. Bila tidak ada di `employees`, jatuh ke profil user dan `outlet_id = payload.get("outlet_id")` (form tidak mengirimnya).
  - Modul lain (payroll, kasbon, lembur) memakai `employees.id`.
  - Kuota:
    - `allow_over_quota` dan `days_count` datang dari klien tanpa cek izin (`leave_service.py:130-136`);
    - kuota hanya dicek saat create;
    - `_used_leave_days` hanya menghitung `submitted/approved` (`:63`), tidak `awaiting_approval`.
  - Konsumen `services/ai_domain/outlet_hr.py:161` membaca status `pending` (tidak pernah ditulis) dan memetakan nama via `employees.id`.
  - Eksperimen E4: `employee_id` = `users.id`, tidak ada di `employees`, `outlet_id` null.
- **Verifikasi:** DE.
- **Akibat:**
  - Rekap cuti per karyawan dan per toko keliru.
  - Satu orang punya dua "identitas" kuota (yang dibuat HR dan yang dibuat sendiri), sehingga kuota tahunan bisa terlampaui.
  - Daftar cuti per toko dan perencanaan staf AI tidak melihat cuti ini.
  - Siapa pun bisa mengajukan cuti melebihi kuota lewat flag klien; persetujuan tetap diperlukan.
- **Akar masalah:** guard IDOR cuti (`routers/leave.py:18-32`) membandingkan `employee_id == user.id`, sehingga UI dipaksa mengirim ID akun. Modelnya tidak punya satu definisi "karyawan".
- **Kontrol ideal:** `leave_requests.employee_id` selalu `employees.id`, diturunkan server dari akun (`employee_of`), dan `outlet_id` dari data karyawan.
- **Perbaikan konkret:**
  - `create_leave_request` menurunkan `employee_id` dari `self_service.employee_of(user)` bila pemanggil bukan HR.
  - Guard view/manage membandingkan ke karyawan milik user.
  - `allow_over_quota` hanya untuk `hr.leave.approve`.
  - `days_count` dihitung server.
  - Cek kuota ulang saat submit/approve dengan menghitung `awaiting_approval`.
  - Perbaiki status di `outlet_hr.py`.
- **Perbaikan data:** petakan `leave_requests.employee_id` yang berupa `users.id` ke `employees.id` (via `employees.user_id`/email), lalu isi `outlet_id`.
- **Tes yang membuktikan perbaikan:** E4 → `employee_id` ∈ `employees`, `outlet_id` terisi; `allow_over_quota` dari non-HR → ditolak.
- **Terkait:** A3-11, A3-21.

### A3-08 · Tinggi · Lembur: manajer toko melihat dan memutus lembur semua toko, dan lembur yang disetujui tidak pernah dibayar
- **Bukti:**
  - `routers/me.py:130-151`: list dan approve/reject memakai `require_any_perm("hr.overtime.approve","hr.read")` / `hr.overtime.approve`.
  - `services/self_service.py:175-200`: `list_overtime` dan `decide_overtime` tanpa filter atau cek `outlet_id` terhadap lingkup user.
  - GRANTS memberi `hr.overtime.approve` ke OUTLET_MANAGER (`services/rbac_sync.py:43-45`).
  - Pembayaran: tidak ada pembaca `overtime_requests` di `services/_hr_payroll/` (grep). `overtime_summary` hanya laporan.
  - Batas: `_hours` maksimal 12 jam per pengajuan (`self_service.py:144-153`). Tidak ada batas harian/mingguan dan tidak ada cek tumpang-tindih.
- **Verifikasi:** TK.
- **Akibat:**
  - Data jam kerja karyawan toko lain terbuka, dan keputusan lembur bisa diambil manajer yang tidak berwenang.
  - Lembur yang disetujui tidak masuk gaji, sehingga ada kewajiban upah lembur yang tidak tercatat.
  - PP 35/2021 membatasi lembur 4 jam/hari dan 18 jam/minggu (perlu dikonfirmasi ke konsultan).
- **Akar masalah:** fitur self-service ditambahkan tanpa `enforce_outlet_scope`; tidak ada konsumen payroll.
- **Standar:** PP 35/2021 Pasal 26 & 31 (perlu dikonfirmasi ke konsultan); CWE-639.
- **Kontrol ideal:** daftar dan keputusan dibatasi `scoped_outlet_ids(user)`; lembur disetujui → komponen payroll periode itu.
- **Perbaikan konkret:**
  - `list_overtime`/`decide_overtime` memakai `resolve_outlet_filter`/`enforce_outlet_scope`.
  - `create_payroll` menambah komponen lembur (tarif sesuai PP 35/2021) dan mengunci baris lembur yang dipakai.
  - Validasi batas harian/mingguan dan tumpang-tindih.
- **Perbaikan data:** daftar lembur `approved` yang belum dibayar per periode.
- **Tes yang membuktikan perbaikan:** `cfs.manager` menyetujui lembur karyawan toko lain → 403; payroll memuat lembur disetujui.
- **Terkait:** A3-13, A3-19.

### A3-09 · Tinggi (bersyarat) · Tier persetujuan kasbon selalu jatuh ke tier terendah karena nominalnya dibaca nol
- **Bukti:**
  - `services/_approval/evaluator.py:26-27`: `compute_amount("employee_advance")` membaca `entity["amount"]`, padahal kasbon menyimpan `principal` (`services/_hr/advances.py:20-24`).
  - Bandingkan `services/_approval/queue.py:207`, yang sudah benar membaca `principal`.
  - Field `amount_field` di workflow (`evaluator.py:83`, `routers/approval_matrix.py:221`) tidak pernah diisi UI (grep frontend kosong).
  - `DEFAULT_WORKFLOWS` (`_approval/constants.py`) tidak punya `employee_advance`. Tanpa workflow, satu pemegang `hr.advance.approve` menyetujui nominal berapa pun; SoD pembuat ada (`advances.py:185-186`).
- **Verifikasi:** TK.
- **Akibat:** bila pemilik mengonfigurasi tier (mis. > Rp 5 jt harus Direktur), kasbon besar tetap hanya butuh penyetuju tier terendah. Kontrol yang dikira ada ternyata tidak bekerja.
- **Akar masalah:** nama field tidak seragam (`amount` vs `principal`); dua fungsi menghitung angka yang sama (melanggar "satu angka satu fungsi").
- **Kontrol ideal:** satu `compute_amount` per entitas yang dipakai evaluator dan antrean.
- **Perbaikan konkret:** evaluator memakai `principal` untuk `employee_advance` (atau panggil fungsi yang sama dengan `queue.legacy_amount`); tambah default workflow kasbon bertier.
- **Perbaikan data:** daftar kasbon yang disetujui saat workflow bertier aktif, lalu bandingkan tier seharusnya.
- **Tes yang membuktikan perbaikan:** kasbon `principal` di atas ambang memicu step tier tinggi (tes kontrak lewat `create_advance` asli).
- **Terkait:** A3-12, A3-14.

### A3-10 · Tinggi (bersyarat) · Reset password dan ubah user tidak memeriksa hak akun target
- **Bukti:**
  - `routers/admin.py:190-210`: `reset_password` hanya `require_perm("admin.user.reset_password")`, tanpa cek bahwa hak target ≤ hak aktor, dan tanpa cek lingkup toko.
  - `update_user` (`:164-172`) memanggil `_guard_assignment` (`:80-99`), yang hanya memeriksa role/outlet **yang diberikan**, bukan siapa targetnya. Status super admin bisa diubah menjadi `inactive`.
  - Tidak ada peran bawaan selain SUPER_ADMIN (`*`) yang memegang izin ini (grep `seed_demo.py`/`rbac_sync.py`). Risiko muncul begitu dibuat peran kustom (mis. "IT Support").
- **Verifikasi:** TK. Perlu konfirmasi R3 (keamanan).
- **Akibat:** pemegang izin reset bisa mengatur kata sandi super admin lalu login sebagai super admin. Ini eskalasi penuh, termasuk akses ke Data Management (A3-06).
- **Akar masalah:** guard SEC-09 hanya untuk penugasan role, tidak untuk aksi terhadap akun yang lebih tinggi.
- **Standar:** OWASP ASVS V4.2 / CWE-269.
- **Kontrol ideal:** aksi atas user lain hanya bila `perms(target) ⊆ perms(aktor)` dan target di dalam lingkup toko aktor.
- **Perbaikan konkret:** helper `_guard_target(actor, target)` dipakai di reset-password, update, disable dan delete.
- **Perbaikan data:** audit log `reset_password` terhadap akun ber-`*`.
- **Tes yang membuktikan perbaikan:** peran kustom dengan `admin.user.reset_password` → reset akun super admin → 403.
- **Terkait:** A3-06, R3.

### A3-11 · Sedang · Tautan karyawan↔akun tidak unik dan tidak bisa diisi dari UI, sehingga self-service tidak jalan atau salah orang
- **Bukti:**
  - `services/self_service.py:32-35`: `employee_of` mencari `employees` dengan `user_id == user.id` **atau** email sama (case-insensitive, sudah `re.escape`).
  - Tidak ada indeks unik `employees.user_id`/`employees.email` (`core/db.py`); `find_one` mengambil sembarang dokumen bila ada duplikat.
  - Slip gaji `my_payslip` (`:219-238`), kasbon, reimburse dan lembur bergantung padanya.
  - Form karyawan `frontend/src/portals/admin/MasterData.jsx:60-77` tidak punya field email atau `user_id`.
  - `models/master.py:123-136` juga tidak punya email.
  - `pages/MyRequests.jsx:71` menampilkan "Akun belum tertaut ke data karyawan".
- **Verifikasi:** TK.
- **Akibat:**
  - Fitur "Pengajuan Saya" dan slip gaji tidak bisa dipakai kecuali tautan diisi lewat impor/API.
  - Bila dua data karyawan berbagi email (salah ketik atau akun bersama), slip gaji dan pengajuan bisa tertaut ke orang yang salah.
- **Akar masalah:** identitas karyawan dan akun tidak dimodelkan sebagai relasi 1:1.
- **Kontrol ideal:** `employees.user_id` unik (parsial, non-null), diisi admin dari UI; tidak ada pencocokan email implisit.
- **Perbaikan konkret:**
  - Field "Akun pengguna" di form karyawan.
  - Indeks unik parsial `employees.user_id`.
  - `employee_of` hanya memakai `user_id`; email dipakai sekali untuk migrasi.
- **Perbaikan data:** laporan email ganda di `employees` dan isi `user_id` dari kecocokan email yang unik.
- **Tes yang membuktikan perbaikan:** dua karyawan email sama → `employee_of` tidak memilih salah satunya (konflik dilaporkan); slip gaji hanya milik karyawan tertaut.
- **Terkait:** A3-07.

### A3-12 · Sedang · Engine persetujuan menimpa dokumen tanpa memeriksa status terkini (lost update)
- **Bukti:** `services/_approval/runtime.py:44-128` dan `:156-204`. `approve`/`reject` membaca dokumen, menghitung `approval_chain`/`status`, lalu `update_one({"id": entity_id}, {"$set": update})` **tanpa** filter status atau versi. Engine ini dipakai untuk 9 tipe (`_approval/constants.py`: cuti, kasbon, PR, PO, dll.).
- **Verifikasi:** TK (pola race yang sama sudah DE di A3-03).
- **Akibat:**
  - Approve dan cancel/reject yang bersamaan bisa menghasilkan dokumen "approved" yang tadinya dibatalkan.
  - Dua approver bisa menulis step yang sama sehingga satu tanda tangan hilang dari rantai.
- **Kontrol ideal:** compare-and-set: filter `status` dan `len(approval_chain)` (atau `version`).
- **Perbaikan konkret:** `find_one_and_update({"id", "status": prev_status, "approval_chain": {"$size": n}}, ...)`; bila gagal → 409.
- **Perbaikan data:** cari dokumen dengan `cancelled_at` terisi tetapi status `approved`.
- **Tes yang membuktikan perbaikan:** `asyncio.gather(approve, cancel)` di harness → tepat satu berhasil.
- **Terkait:** A3-19.

### A3-13 · Sedang · Data gaji dan karyawan tanpa batas lingkup toko, dan master karyawan terbuka untuk semua pengguna login
- **Bukti:**
  - `routers/hr.py:300-355`: payroll list/get/create/approve/post/cancel dan payslip memakai `require_any_perm("hr.payroll.*", "hr.advance.approve")` tanpa `resolve_outlet_filter`. Salary master dan kasbon by-id (`:89-91`) juga tanpa lingkup.
  - `/api/hr/employees` (`:24-43`) hanya `hr.read`, dokumen penuh.
  - `routers/master.py:43-47`: `_READ_PERMS` tidak memuat `employees`, jadi `GET /api/master/employees` dan by-id (`:133-175`) hanya `current_user`.
  - `_mask` (`:63-67`) memakai **daftar hitam** `_EMP_SENSITIVE` (`:48-49`), sehingga field lain (telepon, email, alamat, `user_id`, tanggal masuk) tetap terkirim.
  - `hr.advance.approve` dipakai sebagai izin alternatif approve/post payroll, sehingga izin kasbon menjadi izin payroll.
- **Verifikasi:** TK.
- **Akibat:**
  - Data kontak dan identitas seluruh karyawan grup terbuka untuk staf toko mana pun.
  - Peran HR yang seharusnya per brand/toko melihat gaji semua toko.
  - Izin kasbon diam-diam memberi kuasa posting payroll.
  - Saat ini hanya HR_MANAGER yang memegangnya (`seed_demo.py:213`).
- **Standar:** UU PDP 27/2022 Pasal 16 (minimisasi), CWE-200.
- **Kontrol ideal:**
  - Daftar-putih field untuk pembaca non-HR.
  - Lingkup toko pada semua rute HR.
  - Izin payroll terpisah dari izin kasbon.
- **Perbaikan konkret:**
  - `_READ_PERMS["employees"]`, atau proyeksi whitelist (`id`, `code`, `full_name`, `position`, `outlet_id`) untuk non-HR.
  - `resolve_outlet_filter` di list payroll/salary/kasbon dan `enforce_outlet_scope` di by-id.
  - Hapus `hr.advance.approve` dari guard payroll.
- **Perbaikan data:** tidak ada.
- **Tes yang membuktikan perbaikan:** staf toko `GET /api/master/employees` → hanya field whitelist; HR toko A tidak melihat payroll toko B.
- **Terkait:** A3-01, A3-08, A3-16.

### A3-14 · Sedang · Cicilan kasbon yang terlewat tidak pernah dipotong otomatis, dan jadwal bisa tertimpa
- **Bukti:**
  - `services/_hr_payroll/cycle.py:120-128` hanya memotong baris jadwal dengan `period == periode payroll` (lalu `break`). Baris periode sebelumnya yang belum lunas tidak diambil lagi.
  - `_build_schedule` (`services/_hr/advances.py:20-35`) mulai bulan setelah `advance_date`, sehingga persetujuan yang terlambat meninggalkan periode lewat.
  - Potongan dilewati bila take-home akan negatif (peringatan saja).
  - `mark_advance_installment_paid` (`advances.py:251-290`) menulis ulang seluruh array `schedule` tanpa CAS.
  - Bila JE gagal setelah `approval_service.approve`, status tetap `approved` tanpa disbursement (`advances.py:194-210`).
- **Verifikasi:** TK.
- **Akibat:** piutang kasbon menggantung dan tidak tertagih tanpa peringatan. Saldo piutang di neraca tidak turun sesuai jadwal.
- **Kontrol ideal:** payroll menagih semua baris jatuh tempo ≤ periode yang belum lunas; jadwal diperbarui per elemen.
- **Perbaikan konkret:**
  - Ambil semua baris `period <= payroll.period and not paid`.
  - Update per elemen dengan `$elemMatch` (seperti `_settle_advances`).
  - Status `disbursement_failed` + antrean perbaikan.
- **Perbaikan data:** daftar kasbon `repaying` dengan baris jatuh tempo lewat yang belum lunas.
- **Tes yang membuktikan perbaikan:** kasbon disetujui 2 bulan terlambat → payroll berikutnya memotong 2 baris (atau sesuai kebijakan).
- **Terkait:** A3-09, A3-15, A1.

### A3-15 · Sedang · Posting payroll yang gagal di tengah meninggalkan jurnal terposting untuk payroll yang tidak "posted"
- **Bukti:** `services/_hr_payroll/cycle.py:249-271`.
  - Urutannya: klaim `approved→posting`, lalu `post_for_payroll` (JE), lalu `_settle_advances` (per baris).
  - Pada exception, status kembali `approved`, padahal JE (idempoten per sumber) dan sebagian pelunasan kasbon sudah terjadi.
  - Percobaan ulang diblok `_preflight_advances` (`:218-227`), dengan pesan "batalkan lalu generate ulang".
  - `cancel_payroll` (`:274-290`) tidak membalik JE.
  - Payroll baru = id baru = JE kedua.
  - Crash proses di antara langkah meninggalkan status `posting` selamanya.
- **Verifikasi:** TK (jalur kode); kejadian nyata = DG.
- **Akibat:** beban gaji bisa terjurnal dua kali, atau ada JE gaji tanpa payroll posted. Pelunasan kasbon tercatat untuk payroll yang dibatalkan.
- **Kontrol ideal:** langkah idempoten dengan status per langkah; pembatalan yang membalik JE.
- **Perbaikan konkret:**
  - Pada exception, biarkan status `posting_failed` (bukan `approved`).
  - Post ulang melanjutkan dari langkah yang belum selesai.
  - `cancel_payroll` untuk payroll ber-JE wajib reversal JE + membuka kembali baris kasbon.
  - Job pemulihan untuk `posting` lebih dari N menit.
- **Perbaikan data:** cari `journal_entries` bersumber payroll yang payroll-nya bukan `posted`.
- **Tes yang membuktikan perbaikan:** suntik exception di `_settle_advances` → post ulang selesai tanpa JE kedua.
- **Terkait:** A3-04, A3-14, A1.

### A3-16 · Sedang · Data pribadi sensitif dikirim ke model AI tanpa disamarkan secara default
- **Bukti:**
  - `services/ai/client.py:48`: `"mask_pii": False` (default).
  - Masking hanya di `services/ai/agent/tools.py:390,437`.
  - Pola `PII_KEYS` (`services/ai/privacy.py:19-20`) mencakup kontak/NIK/NPWP/rekening/alamat/BPJS, tetapi **tidak** `salary`, `basic`, `gross`, `take_home`, `pph21`, `allowances`, maupun diagnosis/alasan sakit pada cuti.
  - Agen bisa membaca semua endpoint HR lewat katalog (`agent/catalog.py`).
- **Verifikasi:** TK.
- **Akibat:**
  - Data keuangan pribadi dan kesehatan (data pribadi **spesifik**, UU PDP Pasal 4 ayat 2) dikirim ke pemroses pihak ketiga tanpa minimisasi.
  - Ini memperbesar kewajiban DPIA dan perjanjian pemrosesan. Perlu dikonfirmasi ke konsultan hukum.
- **Kontrol ideal:** default mask aktif untuk data spesifik; whitelist field per dataset (`agent/datasets.py`).
- **Perbaikan konkret:** `mask_pii` default True; tambah pola gaji/kesehatan; masking diterapkan di executor untuk semua respons API.
- **Perbaikan data:** tinjau retensi `ai_sessions`/`ai_runs` yang sudah memuat data gaji.
- **Tes yang membuktikan perbaikan:** `privacy.mask({"basic_salary": 1})` → tersamar; respons executor HR tersamar saat default.
- **Terkait:** A3-13, A3-18.

### A3-17 · Sedang · Ekspor dan preview Data Management membawa hash kata sandi, refresh token dan pengaturan sistem
- **Bukti:**
  - `routers/data_management.py:182-207`: `collections: ["all"]` mengekspor semua `ALL_COLLECTIONS`. `include_system` (`:135`) dideklarasikan tetapi tidak dipakai.
  - `/preview/{collection}` (`:549-560`) tanpa cek registri dan tanpa redaksi; `users` mengembalikan `password_hash`.
  - Ekspor JSON/XLSX tidak diaudit.
- **Verifikasi:** TK.
- **Akibat:**
  - Berkas ekspor (sering diunduh ke laptop) memuat hash, token sesi dan pengaturan sistem; nilai rahasia tersimpan terenkripsi kecuali yang `is_secret=false` (A3-22).
  - Kebocoran laptop = kebocoran kredensial.
- **Kontrol ideal:** ekspor JSON/XLSX tidak pernah menyertakan koleksi kredensial; backup BSON terenkripsi dipakai untuk pemulihan.
- **Perbaikan konkret:**
  - Kecualikan `users.password_hash`, `refresh_tokens`, `wa_links.pin_hash` dan `system_settings` rahasia dari ekspor/preview (proyeksi).
  - Hormati `include_system`.
  - Audit setiap ekspor.
- **Perbaikan data:** tidak ada.
- **Tes yang membuktikan perbaikan:** ekspor `all` → tidak ada kunci `password_hash`.
- **Terkait:** A3-05, A3-06.

### A3-18 · Sedang · Arsip menumpuk tanpa batas dan data pelamar disimpan selamanya tanpa dasar persetujuan
- **Bukti:**
  - `core/collections.py:213-215`: retensi `audit_log` 180 hari, `log_entries` 30, `notifications` 90 (aksi `archive`) ke `<koleksi>_archive` (`services/archival_service.py:109-146`). Arsip **tidak terdaftar** di registri, tanpa indeks dan tanpa retensi, sehingga disimpan selamanya.
  - `job_applications` (`collections.py:162`) tanpa retensi.
  - `services/job_application_service.py` membuat lamaran publik tanpa field persetujuan dan mencatat nama serta email pelamar ke log aplikasi (`:70`).
- **Verifikasi:** TK.
- **Akibat:** PII (isi notifikasi, log, CV pelamar) disimpan tanpa batas waktu, melanggar prinsip pembatasan penyimpanan; pencarian arsip juga lambat.
- **Standar:** UU PDP 27/2022 Pasal 16 ayat 2 dan Pasal 43 (perlu dikonfirmasi ke konsultan).
- **Kontrol ideal:** setiap koleksi arsip terdaftar dengan retensi akhir (hapus); lamaran berlandaskan persetujuan + retensi (mis. 1–2 tahun); log tanpa PII.
- **Perbaikan konkret:**
  - Daftarkan `*_archive` di registri dengan `retention` delete.
  - Indeks `timestamp`.
  - Field `consent_at` pada lamaran + retensi.
  - Log memakai id saja.
- **Perbaikan data:** pangkas arsip `log_entries`/`notifications` yang melampaui kebijakan baru.
- **Tes yang membuktikan perbaikan:** `test_retention` untuk arsip; `create_application` tanpa persetujuan → 422.
- **Terkait:** A3-06, A3-16.

### A3-19 · Rendah · Beberapa keputusan status tanpa compare-and-set
- **Bukti:**
  - `services/self_service.py:125` (`decide_reimbursement`), `:200` (`decide_overtime`) dan `:138` (`cancel_my`): `update_one({"id"})` setelah cek status di memori.
  - `leave_service.cancel_leave_request` serupa.
  - Aksi AI yang crash saat `executing` tidak dipulihkan (`services/ai/agent/actions.py`).
- **Verifikasi:** TK.
- **Akibat:** keputusan ganda atau balapan batal-vs-setuju (dampak uang kecil, karena reimburse dibayar via Finance).
- **Perbaikan konkret:** filter `status` di update; job pemulihan `executing` lebih dari N menit → `failed`.
- **Tes yang membuktikan perbaikan:** gather(approve, cancel) → satu menang.
- **Terkait:** A3-12.

### A3-20 · Rendah · Higiene RBAC
- **Bukti:**
  - `core/security.py:111-121`: `get_user_permissions` tidak memfilter `roles.deleted_at`; role yang di-soft-delete tetap memberi izin. Mitigasi: `delete_role` diblok bila masih dipakai.
  - `services/_approval/delegations.py:72-90`: delegasi tidak memeriksa `status` pendelegasi (hanya `deleted_at`). Akun `inactive` tetap mendelegasikan hak approve.
  - `auth_service`: ganti/reset kata sandi mencabut refresh token tetapi access token hidup sampai kedaluwarsa.
  - `GET /api/hr/advances/{id}/approval-state` (`routers/hr.py:121-123`) hanya butuh login.
- **Verifikasi:** TK.
- **Perbaikan konkret:** filter `deleted_at: None` di `get_user_permissions`; cek `status == active` pendelegasi; versi token di user (`token_version`); guard `hr.advance.read` pada approval-state.
- **Terkait:** A3-10.

### A3-21 · Rendah · Ketidakcocokan baca/tulis kecil (field dan status hantu)
- **Bukti:**
  - `routers/hr.py:43` mencari `employee_code`, padahal field tersimpan `code`.
  - `services/ai_domain/outlet_hr.py:161` membaca status `pending` yang tidak ditulis dan melewatkan `awaiting_approval`.
  - `models/master.py:123-136` masih memuat `gross_salary`/`basic_salary` (gaji pindah ke `salary_masters`) dan tidak memuat email, NIK atau tanggal keluar.
  - `tax_service.calc_pph21_for_payroll` membaca field yang tidak ada (lihat A3-02).
  - Job listing/aplikasi dijaga `hr.advance.read/approve` (`routers/hr.py:419,459`), izin kasbon dipakai untuk rekrutmen.
- **Verifikasi:** TK.
- **Perbaikan konkret:** samakan nama field/status; izin `hr.recruitment.*`; hapus kode mati.

### A3-22 · Rendah · Pengaturan rahasia dan webhook
- **Bukti:**
  - `services/_system_settings/crud.py`: `set_value(..., is_secret=...)` menerima nilai dari pemanggil, sehingga kunci rahasia bisa tersimpan polos bila `is_secret=false`.
  - `core/secrets.py`: berkas kunci Fernet yang tidak valid diregenerasi diam-diam (rahasia lama hilang), dan backup tidak menyertakan kunci (benar secara keamanan, tetapi tidak didokumentasikan sebagai bagian pemulihan).
  - `routers/telegram.py:25-26`: bila `TELEGRAM_WEBHOOK_SECRET` kosong, webhook menerima update palsu. Dampaknya terbatas: hanya memicu pengiriman digest ke chat terdaftar.
- **Verifikasi:** TK.
- **Perbaikan konkret:** `is_secret` ditentukan katalog kunci, bukan pemanggil; regenerasi kunci = gagal keras; webhook wajib rahasia di produksi (cek saat startup).

## 4. Diperiksa dan ternyata baik / terbantah

- **Auth:**
  - `current_user` memuat ulang user dan status di setiap request.
  - Rotasi refresh token dengan pencabutan atomik; `jti` unik + TTL (`core/db.py`).
  - Email user unik (indeks parsial) dan di-lowercase saat create/login.
  - Lockout 5× gagal.
  - Cookie httpOnly.
- **RBAC:**
  - `_guard_assignment` dan `_guard_role_perms` mencegah pemberian role/izin melebihi hak aktor.
  - `delete_role` diblok bila role masih dipakai.
  - `GET /api/admin/users/{id}` membuang `password_hash`.
  - `disable_user` mencabut refresh token.
- **Business rules:** inventaris menandai `/api/admin/business-rules/{id}` "login-saja". **Terbantah**: izin per `rule_type` diperiksa di handler (`routers/admin.py:530-540, 618-631`).
- **Payroll:**
  - Approve memakai CAS + SoD (pembuat ≠ penyetuju).
  - Post memakai klaim atomik.
  - `_assert_sources_unchanged` mendeteksi SC/insentif berubah.
  - `_preflight_advances` mencegah cicilan dibayar dua kali (tunai + payroll).
  - `mark_advance_installment_paid` mengecek payroll yang memuat baris itu.
- **Kasbon:** SoD pembuat ≠ penyetuju dan cek izin di service (`advances.py:185-191`).
- **Service charge & insentif:** approve dengan CAS dan post dengan klaim atomik, per dokumen. Masalahnya hanya dokumen ganda (A3-03).
- **Jurnal:** idempoten per `(source_type, source_id)`.
- **Gaji:** salary master unik per karyawan (indeks dibuat lazy).
- **Self-service:**
  - Reimburse/lembur menolak persetujuan diri sendiri.
  - Slip gaji `me` hanya untuk karyawan tertaut.
  - Guard IDOR cuti ada (meski berbasis ID akun, A3-07).
- **Delegasi & notifikasi:**
  - Cabut delegasi hanya oleh pembuat (`delegations.py:59-69`).
  - `mark_read` notifikasi difilter `user_id`.
- **AI:**
  - Aksi AI diklaim atomik `pending→executing` dan hanya bisa disetujui pemilik.
  - Executor memakai JWT pengguna, sehingga izin route berlaku.
  - Otomasi memuat ulang pemilik setiap jalan, cek `ai.agent.automate`, dan mati bila pemilik nonaktif.
  - Klaim tick memakai CAS `next_run_at`.
- **WA bot:** PIN bcrypt + kunci setelah 5 gagal; kode tautan berupa hash dengan kedaluwarsa.
- **Retensi & backup:**
  - Retensi `audit_log` = arsip (bukan hapus) dan idempoten.
  - Backup BSON lossless + backup pra-pulih + frasa `PULIHKAN` + hanya koleksi terdaftar.
  - Import DM menolak koleksi tak terdaftar.
- **Berkas & lampiran:**
  - `/api/files/{path}` hanya melayani prefiks `public/` yang terdaftar di `files`.
  - Rute by-id `/api/uploads/{id}` memakai `_assert_can_access_attachment` (E1: 403).
  - Path `public_menu/uploads/{filename}` satu segmen, tidak bisa traversal.
- **Konten publik:**
  - `/api/public/pages/{slug}` dan `/news/{id}` hanya `published` (+ jadwal).
  - Lamaran publik dibatasi rate limiter `public_form`.
- **Report schedules:** dijaga `report_schedules.manage` (hanya FINANCE_MANAGER). Catatan: penerima bebas (email/WA/Telegram), jadi pemegang izin bisa mengirim ringkasan grup ke alamat luar. Ini kebijakan, bukan bug.

## 5. Belum dibaca (sampel) dan daftar berkas yang dibaca

- **Tidak dibaca (dinyatakan sebagai sampel):**
  - CMS admin (`routers/_admin_cms/*`, `_cms_advanced/*`, `admin_menu`), SEO, tour analytics, `user_preferences`, `saved_reports`.
  - AI Auditor/anomali (`services/_anomaly/*`, `ai_audit`), Data Steward, `ai/knowledge`, `ai/inbox`, `ai_executive_qa_service`, email inbox.
  - `_scheduler/_state.py` dan `jobs.py` (kunci scheduler; ada tes `test_scheduler_lock.py`), `data_migrations.py`.
  - `voucher.py`, `foc.py`, `lb_fund.py`, `bulk_import`, `owner_digest_service`, `cache_service`.
  - Isian `perlu_baca_manual` di `write_sites.json` untuk berkas-berkas tersebut.
- **Dibaca:**
  - **Service:**
    - SDM & payroll: `hr_constants`, `tax_service` (PPh 21), `_hr_payroll/{cycle,salary_master,salary_migration,payslip,dashboard}`, `_hr/{service_charge,incentive,advances}`, `self_service`, `leave_service`.
    - Persetujuan: `_approval/{runtime,constants,evaluator,permissions,delegations,queue}`.
    - Auth & platform: `auth_service`, `rbac_sync`, `backup_service`, `archival_service`, `_system_settings/crud`, `upload_service`, `report_schedule_service` (sebagian).
    - AI & integrasi: `ai/{client,privacy,automations}`, `ai/agent/{actions,executor,tools}` (sebagian), `wa_bot/service` (PIN), `job_application_service`, `ai_domain/outlet_hr` (sebagian).
  - **Core & model:** `core/{security,db,collections,audit,secrets,object_storage,config,scope}`, `models/{leave_request,master}`.
  - **Frontend:** `LeaveRequests.jsx`, `MasterData.jsx`, `MyRequests.jsx`.

## 6. Catatan untuk subagen lain

- **A1:** jurnal payroll (A3-15), utang PPh 21/BPJS (A3-02) dan kelebihan bayar SC (A3-03) berdampak ke GL.
- **R3 (putaran 2):** A3-01 (static mount), A3-10 (reset password), A3-05 (hash di audit), A3-22 (webhook Telegram).
- **B (empiris):** jalankan `schema_diagnose` untuk:
  - `leave_requests.employee_id ∉ employees.id`;
  - `service_charge_periods` dobel per periode+toko;
  - `audit_log.after.password_hash` ada.
