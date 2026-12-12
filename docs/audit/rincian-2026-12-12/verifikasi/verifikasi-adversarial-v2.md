# Verifikasi adversarial V2: keamanan, platform, SDM/HR, akar masalah, fitur rencana

Repo `/home/user/ERPFNB` @ `e89753d` (baca-saja) · tanggal 12 Des 2026 · DB uji `audit_verifikasi_2` (in-process, mongomock, di-drop harness).
Lingkup: temuan asal A3 di register (E-01, 03, 04, 05, 13, 17, 24, 25, 27, 28), R1 Kritis/Tinggi, R3-01..04, R6-01/02, serta klaim faktual C dan R5.
Metode: metodologi §7.3. Saya mencari alasan sebuah temuan salah, terlalu luas atau severity-nya keliru, lalu mengulang eksperimen dengan variasi: peran bawaan vs kustom, outlet kedua, urutan, dan dua pengguna berbeda.
Severity memakai rubrik KONTEKS §9.

Skrip dan keluaran mentah ada di `KERJA/verifikasi/v2/`. Tidak ada nilai rahasia yang ditulis: kata sandi uji dibuat acak dan tidak dicetak.

## 1. Ringkasan per vonis

Jumlah item yang diperiksa: 61. Satu isu ber-ID ganda (E-05 = A3-06 + A1-10) dihitung sekali.

| Vonis | Jumlah | ID |
|---|---|---|
| **DIKONFIRMASI** | 36 | E-01, E-03\*, E-05, E-13, E-17, E-24, E-25, E-27, E-28; R1-02, R1-05, R1-17; R3-01, R3-03, R3-04; R6-02; C-01, 02, 03, 04, 05, 06, 09, 10, 11, 12, 13, 14, 17, 18, 20, 28 (fakta kontrak/kode); R5-04, R5-05, R5-08, R5-26 (bagian faktual) |
| **DIPERSEMPIT** | 8 | E-04, R1-01, R1-03, R1-06, R1-08, R1-13, R3-02, R6-01 |
| **DIBANTAH** (seluruh temuan) | 0 | — |
| **TIDAK BISA DIVERIFIKASI** | 17 | R5-14, R5-15, R5-16 (regulasi, perlu konsultan); R5-01, 02, 03, 06, 07, 09, 10, 11, 12, 13, 17, 19, 21, 29 (rancangan DG; dasar faktualnya = C-xx yang dikonfirmasi) |

\* Ada sub-klaim yang dibantah, walau temuan induknya tetap berdiri:

| ID | Sub-klaim yang dibantah | Fakta |
|---|---|---|
| E-03 | "ekspor SPT maks. 50 baris" (register baris 41, 147, 358) | `to_list(50)` membatasi jumlah **siklus payroll**, bukan baris karyawan (`routers/tax.py:164-168`). Per periode paling banyak ada (jumlah outlet + 1) siklus aktif, jadi batas ini praktis tidak pernah memotong. |
| R6-01 | "nominal kasbon karyawan terbaca" | `approval-state` kasbon selalu mengembalikan `amount = 0`, dengan atau tanpa workflow, karena evaluator membaca `amount` dan bukan `principal` (cacat yang sama dengan E-28). Yang benar-benar bocor hanya nominal PR/PO/adjustment. |
| R1-01 | "CLAUDE.md hanya berisi aturan UI" | CLAUDE.md @e89753d:100-110 punya bagian "Data": registri koleksi, satu angka satu fungsi, tes kontrak, `id`/`doc_no` unik. Yang tidak ada hanya aturan CAS, idempotensi dan larangan menelan error. |
| R1-01 | angka 34% | Heuristik menghitung ≥ 10 dari 38 positif palsu (§3.2). |
| R1-08 | "11 penangkap / 8 berkas menelan posting" | Hanya 6 situs di 4 berkas yang benar-benar menelan. 5 lainnya adalah fallback baca atau dilaporkan ke pengguna. |
| R3-02 | "cara layar menonaktifkan = PATCH" | Ada dua jalur di UI. Aksi baris "Nonaktifkan user" memakai DELETE, mengisi `deleted_at`, dan karena itu bot ikut menolak. |
| E-01 | "lampiran bisa berisi KTP/kontrak" (register baris 37) | Tidak ada kategori atau jalur unggah KTP/kontrak. Yang ada struk, rekening koran, invoice, slip setor, bukti opname, dan `general` (dipakai price list). |

### Usulan perubahan severity

| ID | Asal → usulan | Alasan singkat (rubrik §9) |
|---|---|---|
| R3-02 | Tinggi → **Sedang** (tetap Tinggi bila bot WA/Telegram aktif di produksi) | Butuh tiga syarat sekaligus: nonaktif lewat dialog Edit (bukan aksi "Nonaktifkan user"); integrasi WA/Telegram dikonfigurasi, padahal contoh produksi `WHATSAPP_PROVIDER=mock` dan tanpa `WHATSAPP_WEBHOOK_SECRET`, sehingga webhook 403; dan pengguna sudah menautkan WA atau membuat otomasi. CVSS 6.5 = Medium. |
| R6-02 | Sedang (bersyarat) → **Tinggi (bersyarat)** | Isinya akses lintas lingkup ke data pribadi/keuangan (slip gaji, salary master, rekening kas), plus aksi tulis (PATCH/DELETE rekening kas, PUT/DELETE/revalue aset, approve SC, kirim PO ke supplier) pada data snapshot nyata. Rubrik menggolongkan "seperti Kritis tetapi bersyarat peran" sebagai Tinggi. Syaratnya pun konfigurasi biasa, bukan kasus langka: layar Pengguna memilih outlet per centang, dan "pilih semua" menyimpan daftar id, bukan `*` (`UserDialog.jsx:59,103`). |
| C-01..C-28 | nilai tetap, **label** diubah | Severity C dinilai "untuk saat fitur dibangun". POS belum ada sebaris pun, jadi risiko data hari ini nol. Di register sebaiknya diberi label *risiko rancangan* dan tidak dicampur dengan P0 operasional. Pengecualian: C-06 (`voucher`/`other` → Kas di Tangan) sudah berlaku hari ini untuk daily sales manual. |
| Lainnya | tetap | Lihat tabel §2. E-04 tetap Tinggi walau dipersempit (eskalasi hak dalam grup, bersyarat). |

## 2. Tabel verifikasi

Singkatan: `v2/` = `KERJA/verifikasi/v2/`. DE = eksperimen saya, TK = kode dibaca @e89753d.

### 2.1 Asal A3 (SDM/platform)

| ID asli | Judul singkat | Vonis | Bukti saya | Syarat bila dipersempit | Severity asal → usulan |
|---|---|---|---|---|---|
| E-01 (A3-01) | Lampiran privat terbuka tanpa login di `/uploads` | **DIKONFIRMASI** | DE `v2/ulang_eksperimen_a3.out` E1 dan `v2/ulang_probe_r3.json` E1: anonim 200, isi identik, tetap 200 setelah DELETE, ekspor AI `-gaji.csv` 200. DE `v2/v2_variasi.json` V1: pengguna **tanpa peran** `GET /api/uploads/list` 200 dan melihat item orang lain beserta `storage_path`; direktori tidak bisa di-list (400). TK `server.py:342-345`, `upload_service.py:158-166, 286-301`, `routers/uploads.py:37-50`. Pengembang tahu folder ini publik: `docs/DEPLOY.md:184`, `services/backup_service.py:27,109-112`. | Berlaku penuh bila `STORAGE_BACKEND=local` (bawaan `core/object_storage.py:27-43`; `install.sh:293` menyalin `env.production.example`). UUID 122-bit tidak tertebak, jadi jalur realistis = akun login mana pun (termasuk tanpa peran) → daftar → unduh anonim. Kata "KTP/kontrak" tidak didukung kode (lihat §1). | Kritis → Kritis |
| E-03 (A3-02) | PPh 21 bukan TER, SPT NPWP nol, ikut draft | **DIKONFIRMASI** (sub-klaim "50 baris" dibantah) | TK `hr_constants.py:87-105` (metode disetahunkan); `_hr_payroll/cycle.py:96-97` (flag bawaan `false`), `:139-167` (bruto tanpa BPJS pemberi kerja; snapshot tanpa `npwp`); `routers/tax.py:164-168` (status `posted/approved/draft`, `to_list(50)` atas **siklus**), `:175` (NPWP bawaan nol). Ekspor dipakai UI (`frontend/.../TaxCenterPkg/index.jsx`). Kesesuaian dengan PP 58/2023 / PMK 168/2023: tidak bisa diverifikasi (konsultan). | — | Kritis → Kritis (dengan catatan: dampak nyata bergantung pada apakah ekspor/flag dipakai di produksi, register P0-9) |
| E-04 (A3-05) | `password_hash` di `audit_log` | **DIPERSEMPIT** | DE `v2/v2_variasi.json` V2: hash hanya ada pada aksi `create`; `update` dan `reset_password` tidak membawa hash; `finance@` (FINANCE_MANAGER) membaca 200 dan melihat hash. TK `routers/admin.py:149` (create), `:164-189` (update memakai proyeksi tanpa hash), `:190-210` (reset tanpa before/after). Tidak ada paksaan ganti sandi pertama kali (grep `must_change_password` nihil), jadi hash awal tetap berlaku bila pengguna tak pernah menggantinya. | Hanya akun yang dibuat lewat `POST /api/admin/users`, dan hanya hash sandi **awal**. SUPER_ADMIN dari `seed_production` tidak ikut karena disisipkan langsung tanpa audit. Pembaca di produksi: EXECUTIVE, FINANCE_MANAGER (+SUPER_ADMIN). OWNER hanya ada di seed demo (`seed/seed_phase11_demo.py:37`), bukan produksi. Eksploit butuh peretasan bcrypt cost 12 secara offline terhadap kebijakan sandi (`core/validators.py:30-55`). | Tinggi → Tinggi |
| E-05 (A3-06, A1-10) | Data Management hapus/ganti semua tanpa jejak audit | **DIKONFIRMASI** | TK `routers/data_management.py:41-60` (hanya `*`/SUPER_ADMIN); import `replace` = `delete_many({})` + `insert_many` (`:375-376`) **tanpa** cek `PROTECTED`, sehingga `users`, `roles`, `audit_log` bisa diganti; `/delete` "ALL" melewati 4 koleksi `protected` (`:103`). Catatannya hanya `logger.info/warning` (`:391, :543`). Override retensi min. 1 hari **memindah** ke `*_archive`, tidak menghapus (`archival_service.py:67-79`). | Nuansa: "tanpa jejak" berarti tanpa `audit_log`. Satu baris log JSON tetap ke stdout/docker logs. Data masih bisa dipulihkan dari mongodump harian ≤ 14 hari di VPS yang sama (`install.sh:479-498`). | Tinggi → Tinggi |
| E-13 (A3-03) | Service charge ganda → dibayar dua kali | **DIKONFIRMASI** (DE ujung ke ujung) | DE `v2/v2_variasi_b.json` V3b: daily sales SC Rp 1 jt dibuat lewat produsen asli (draft → submit → validate). `calculate` **bersamaan oleh dua orang** (hr.officer + hr.manager) menghasilkan 2 dokumen, `doc_no` sama, `distributable` 950.000 masing-masing. Keduanya approve 200 dan post 200, dengan **2 jurnal SC**. Payroll (dibuat hr.officer, disetujui dan diposting hr.manager) memberi `service_share` = **2,0×** alokasi satu dokumen untuk 5 karyawan; total variabel 1.900.000 vs 950.000. TK: indeks `core/db.py:399-404` hanya untuk status `in_progress/draft`, sedangkan kode menulis `calculated`; `service_charge_periods` tidak ada di `_DOC_NO_UNIQUE` (`core/db.py:212-217`). Penghalang yang memang ada: recalculate setelah `posted` ditolak (`service_charge.py:161-162`), dan post memakai klaim atomik (`:223-225`). Jadi jalur berurutan aman; yang rentan hanya jalur bersamaan. Insentif: pola sama (TK, tidak diuji). | Butuh dua permintaan `calculate` yang hampir bersamaan (dua pengguna/tab, atau retry jaringan). Klik ganda satu pengguna diredam `disabled={submitting}` (`ServiceChargeList.jsx:148-219`). Akun 2120 (SC liability) terdebit dua kali, sehingga bisa terdeteksi lewat rekonsiliasi. | Tinggi → Tinggi |
| E-17 (A3-08) | Lembur: manajer outlet memutus lembur semua outlet; tidak masuk payroll | **DIKONFIRMASI** | DE `v2/v2_variasi.json` V5: lembur karyawan RST diajukan lewat `POST /api/me/overtime` (produsen asli; tautan via email `employee_of`). `cfs.manager` (OUTLET_MANAGER@CFS, `outlet_ids=[CFS]`) melihatnya di `GET /api/hr/overtime` dan **approve 200** sampai status `approved`. TK `services/self_service.py:175-205` (tanpa filter lingkup; hanya cek persetujuan diri sendiri `:121`), `routers/me.py:130-155`. Grep `overtime` di `_hr_payroll/` dan `_journal/` = 0. | — (peran bawaan) | Tinggi → Tinggi |
| E-24 (A3-07, B-12) | Cuti dari UI menyimpan `users.id`, outlet kosong, kuota bisa dilewati | **DIKONFIRMASI** | DE `v2/v2_variasi.json` V6: pengguna yang tertaut ke karyawan, payload persis UI → `employee_id` = `users.id`, tidak ada di `employees`, `outlet_id` null. Non-HR mengirim `allow_over_quota` dengan `days_count` 60 → 200, 60 tersimpan. TK UI selalu mengirim `employee_id: currentUserId` (`LeaveRequests.jsx:414`). Koreksi atas catatan saya sebelumnya: SEC-10 (`routers/leave.py:62-72`) **membolehkan** `employees.id` milik sendiri (DE: 200). Akar masalahnya adalah UI, ditambah daftar dan IDOR guard yang membandingkan dengan `users.id` (`leave.py:18-26, 50-52`). Kalau UI mengirim `employees.id`, karyawan tidak akan melihat cutinya sendiri. | — | Tinggi → Tinggi |
| E-25 (A3-04) | Payroll tanpa keunikan karyawan-periode | **DIKONFIRMASI** (DE, sebelumnya hanya TK) | DE `v2/v2_variasi_b.json` V4b: payroll outlet A dibuat hr.officer, lalu approve dan post oleh hr.manager (lolos SoD). Karyawan dipindah ke B, payroll B dibuat, approve dan post 200. Karyawan itu ada di **2 payroll `posted`**, dengan 2 jurnal payroll. DE `v2/v2_variasi.json` V4: payroll grup dan outlet bersamaan → 200/200, 2 siklus aktif. Penghalang yang ada dan bekerja: berurutan grup lalu outlet → 409; outlet sama bersamaan → 200/409 (indeks unik parsial ditegakkan, juga oleh mongomock: `v2/v2_mongomock_schema.json`); SoD pembuat ≠ penyetuju (`cycle.py:206-207`). | Berlaku bila karyawan dipindah antar outlet di tengah periode setelah payroll asal diposting, atau payroll grup dan outlet dibuat hampir bersamaan. | Tinggi → Tinggi |
| E-27 (A3-10) | Reset sandi/ubah pengguna tanpa cek hak target | **DIKONFIRMASI** (laten) | DE `v2/ulang_probe_r3.json` E12: peran kustom (`admin.user.read` + `reset_password`) me-reset sandi SUPER_ADMIN → login 200 → Data Management 200. Peran kustom `admin.user.update` menonaktifkan super admin (200). TK `routers/admin.py:80-99` (`_guard_assignment` hanya memeriksa role/outlet yang diberikan). Tidak ada peran bawaan selain SUPER_ADMIN yang memegang izin ini (AST `seed_demo.ROLES` + `rbac_sync.GRANTS`). | Butuh peran kustom; layar Peran memungkinkannya. | Tinggi (bersyarat) → tetap |
| E-28 (A3-09) | Tier kasbon membaca `amount`, bukan `principal` | **DIKONFIRMASI** (DE, sebelumnya hanya TK) | DE `v2/v2_variasi_c.json` V9: admin memasang workflow kasbon (<5 jt: 1 langkah; ≥5 jt: 2 langkah, termasuk Direktur). Kasbon `principal` 20 jt → evaluator `amount = 0`, **tier kecil**, 1 langkah. Satu approve hr.manager langsung `repaying` dan jurnal terbit. TK `_approval/evaluator.py:26-27` vs `_hr/advances.py:113,128`; `queue.py` `legacy_amount` sudah benar (`principal`). Snapshot tidak punya workflow `employee_advance` (8 workflow lain ada). | Hanya bila admin memasang workflow kasbon bertier, karena bawaannya tidak ada. | Sedang → Sedang |

### 2.2 R1 (akar dan standar)

| ID asli | Judul singkat | Vonis | Bukti saya | Syarat / koreksi | Severity asal → usulan |
|---|---|---|---|---|---|
| R1-01 | Aturan integritas hanya prosa; kepatuhan era Claude 34% | **DIPERSEMPIT** | TK: aturan CAS/idempotensi/larangan menelan error hanya ada di `memory/ENGINEERING_GUARDRAILS.md:370-379`; CLAUDE.md @e89753d tidak merujuknya; gerbang "Cek sebelum selesai" (`CLAUDE.md:46-51`) hanya UI. **Tetapi** CLAUDE.md:100-110 memuat aturan data skema. Heuristik `KERJA/r1/kuantifikasi.json` diuji ulang (skrip sebaris, §3.2): 9 dari 38 situs "tanpa CAS" era Claude berada **setelah** klaim `find_one_and_update` di fungsi yang sama (mis. `ai/agent/actions.py:123,138` setelah klaim `:115`; `smart_import/service.py:497,499`). `outlet_service.py:287` **adalah** klaim atomik itu sendiri. `data_migrations.py:161` adalah upsert `$setOnInsert`, bukan transisi. | Positif palsu ≥ 10/38 → kepatuhan nyata ≈ 50%, bukan 34%. Perbandingan antar era (21% vs 34%) tidak andal dengan heuristik ini. Inti temuan tetap: commit F3 (`eff5aa3` kas/bank 9 situs, `41c569d` nota kredit 5 situs) menambah transisi uang tanpa CAS, dan aturan tidak di-encode sebagai gerbang. | Tinggi → Tinggi |
| R1-02 | CI tidak menjalankan tes domain uang/regresi audit | **DIKONFIRMASI** | TK `.github/workflows/ci.yml:1-8,46-52` (daftar eksplisit, tanpa `tests/audit_regression`); suite ada di **root repo** `tests/audit_regression/` (32 fungsi tes, mongomock); `git show 1f5b1bd` (2026-11-25) mengubah path suite. Status lulus tidak diuji (aturan §11.3). | — | Tinggi → Tinggi |
| R1-03 | 22/62 koleksi uang ditulis di luar `owners`; approval runtime tak terlihat ratchet | **DIPERSEMPIT** | Dari 22 pelanggaran: **9** koleksi memang tanpa `owners` di registri (artefak klasifikasi: `audit_log`, `users`, `roles`, `number_series`, …); **9** penulisan oleh approval runtime (asli; `_approval/runtime.py` lewat `ENTITY_COLLECTIONS`); **4** tooling/migrasi (`ar_customers` impor, `daily_sales` dedupe `core/db.py:129-150`, `journal_entries` & `reservations` `data_migrations.py`). Ratchet buta terhadap peta entitas: `tests/collection_scan.py:27` hanya menangkap kunci `col/collection/coll`, sedangkan `ENTITY_COLLECTIONS` memakai bentuk lain (dikonfirmasi). | Masalah nyata = 9 koleksi approval runtime + ratchet buta. Angka "22" menggembungkan. | Tinggi → Tinggi |
| R1-05 | Mongo standalone tanpa keputusan tertulis | **DIKONFIRMASI** | TK `docker-compose.yml` `image: mongo:7` tanpa `--replSet`; `core/db.py:31` `retryWrites=True` (tak berlaku di standalone); `find` ADR = kosong (`docs/` hanya DEPLOY, DESIGN_SYSTEM, LOCAL_SETUP, UX, ai, audit, pos). | — | Tinggi → Tinggi |
| R1-06 | Backup 14 hari di VPS yang sama, tanpa salinan luar | **DIPERSEMPIT** | TK `deploy/install.sh:479-498` (mongodump + tar uploads + salinan `.env` → `$BACKUP_DIR` lokal, `-mtime +14`). Namun `docs/DEPLOY.md:148-156` §5 **menginstruksikan** salinan ke luar server (manual). | Benar bahwa salinan luar server tidak otomatis. Bahwa salinan itu "tidak ada" belum terbukti: kondisi VPS nyata tidak diketahui (dugaan). | Tinggi → Tinggi |
| R1-08 | 11 penangkap menelan posting di 8 berkas | **DIPERSEMPIT** | Dicek satu per satu. **Menelan sungguhan (6 situs/4 berkas):** `fixed_asset_service.py:265,361,426`; `_ar/write_off.py:87`; `payment_service.py:443`; `_finance/payment_runs.py:466`. **Bukan "dokumen tersimpan tanpa jurnal" (5):** `cashflow_service.py:99` (laporan baca-saja), `tax_service.py:341` (fallback ke kode akun), `smart_import/records.py:447` & `ai_finance/recon.py:329` (gagal dikumpulkan ke daftar `failed` yang dikembalikan ke pengguna), `smart_import/records.py:597` (dihitung `jurnal_gagal_dibalik`). | 6 situs, 4 berkas. Dampak terbesar tetap di aset tetap (E-02). | Tinggi → Tinggi |
| R1-13 | Tanpa rekonsiliasi terjadwal; health hanya ping | **DIPERSEMPIT** | TK: `_scheduler/jobs.py` 17 job tanpa rekonsiliasi; `metrics_service.health_extended` (`:112-127`) = ping/latensi/uptime; `ai_audit/auditor.py:393-396` 11 cek tanpa TB. **Tetapi** tutup periode punya blocker "Trial Balance seimbang (Dr=Cr)" (`_period/checks.py:38-60`), dan checklist tutup buku AI (`ai_finance/close.py:43-90`) memeriksa daily sales, GRNI, AP jatuh tempo, rekon bank, payroll, penyusutan. Keduanya on-demand. | Benar bahwa tidak ada job terjadwal, subledger↔GL, maupun alarm. Kontrol TB saat tutup periode ada. | Tinggi → Tinggi |
| R1-17 | Keputusan pajak menunggu konsultan tanpa pemilik/tenggat | **DIKONFIRMASI** (faktual) | TK `memory/PLAN.md:124-125,171,255`; `hr_constants.py:87-100`. Aspek hukum: konsultan. | — | Tinggi → Tinggi |

### 2.3 R3 (keamanan data)

| ID asli | Judul singkat | Vonis | Bukti saya | Syarat bila dipersempit | Severity asal → usulan |
|---|---|---|---|---|---|
| R3-01 | Filter dataset AI menimpa lingkup outlet | **DIKONFIRMASI** | DE `v2/ulang_probe_r3.json` E3 (kontrol hanya CFS; `eq RST` → baris RST; `in [RST,BST]` → keduanya; otomasi ber-filter RST jalan). DE `v2/v2_variasi.json` V8 dengan peran **bawaan** lain: INVENTORY_STAFF@CFS pin `inventory_movements` + `outlet_id eq RST` → 200, 34 baris RST (kontrol: hanya CFS). TK `ai/agent/datasets.py:446-500` (`_build_match`: filter pengguna ditulis setelah lingkup). Produksi `FEATURE_AI_ENABLED=true` (contoh env); `ai.agent.use` dimiliki banyak peran bawaan (GRANTS). | — | Tinggi → Tinggi (CVSS 6.5 sesuai) |
| R3-02 | Pengguna nonaktif tetap dilayani bot WA/otomasi/digest | **DIPERSEMPIT** | DE `v2/ulang_probe_r3.json` E4 terulang (bot membalas, otomasi "terpenuhi" ke app+whatsapp, `/auth/me` 401). Namun: aksi baris "Nonaktifkan user" memanggil **DELETE** (`UsersAdmin/index.jsx:205,240-247`), yang mengisi `deleted_at` dan mencabut refresh token (`routers/admin.py:213-227`). `_load_user` bot menyaring `deleted_at` (`wa_bot/service.py:59-64`), jadi jalur ini aman. Hanya dialog Edit → status "Nonaktif" (PATCH, `UserDialog.jsx:370-382`) yang rentan. Webhook WA menolak (403) bila `WHATSAPP_WEBHOOK_SECRET` kosong (`routers/whatsapp_bot.py:21-24`); `env.production.example` memakai `WHATSAPP_PROVIDER=mock` tanpa secret. Telegram butuh token bot (dikomentari di contoh). | (a) nonaktif lewat dialog Edit; (b) integrasi WA/Telegram dikonfigurasi di produksi; (c) pengguna punya tautan WA, otomasi, atau langganan digest. Data terbatas pada lingkup lama pengguna. | Tinggi → **Sedang** (Tinggi bila bot aktif) |
| R3-03 | Unggahan publik HTML/SVG → XSS tersimpan same-origin | **DIKONFIRMASI** (laten) | DE `v2/ulang_probe_r3.json` E2: `.html` yang diunggah sebagai `image/png` disajikan `text/html; charset=utf-8`; `.svg` → `image/svg+xml`. CSP backend `script-src 'self' 'unsafe-inline' 'unsafe-eval'` (`core/middleware.py:31-60`) mengizinkan skrip inline. Token disimpan di cookie httpOnly (`frontend/src/lib/auth.js:6-14`): token tidak bisa dicuri, tetapi skrip tetap bisa bertindak sebagai korban (same-origin). Guard: `admin.cms.write` / `admin.loyalty.manage_rewards` / literal `admin`+`cms`; **tidak ada** peran bawaan selain SUPER_ADMIN yang memegangnya (grep `cms|manage_rewards` di seed/GRANTS nihil). CVSS 8.1 dihitung ulang: cocok. | Butuh peran kustom (mis. "Marketing/CMS"), admin membuka tautan (UI:R), dan `STORAGE_BACKEND=local`. | Tinggi → Tinggi (bersyarat, laten) |
| R3-04 | Form reservasi publik: mass assignment DP/member + operator NoSQL | **DIKONFIRMASI** | DE `v2/ulang_probe_r3.json` E7: anonim `deposit=paid/5.000.000`, `member`, `brand=brand-lain`, `source=pos` tersimpan; `outlet_id={"$ne": null}` tersimpan sebagai dict; batal → `refunded`. TK `routers/reservations.py:39-61` (`payload: dict`). Peredam yang ada: rate limit `public_form` 5/menit/IP (`core/middleware.py:131-146`), cukup untuk menyuntik satu reservasi palsu. Tidak ada jurnal otomatis. Penyimpanan kunci `$` di MongoDB 7: tetap *perlu dikonfirmasi*. Pencocokan operator pada `find_one` berlaku sama di MongoDB 7. | — | Tinggi → Tinggi (korupsi data yang mengubah laporan deposit, oleh anonim) |

### 2.4 R6 (pemindai otomatis)

| ID asli | Judul singkat | Vonis | Bukti saya | Syarat bila dipersempit | Severity asal → usulan |
|---|---|---|---|---|---|
| R6-01 | `approval-state` hanya butuh login | **DIPERSEMPIT** | DE `v2/v2_variasi.json` V7: pengguna tanpa peran membaca approval-state PR RST (200; kunci `amount, tier, steps, …`) sementara detail PR 403. DE `v2/v2_variasi_c.json` V10: nominal PR RST > 0 (tier 2). Untuk **kasbon** principal 20 jt, `amount` yang terbaca = **0,0**, baik tanpa maupun dengan workflow. TK `routers/hr.py:121-123`, `procurement.py:88,187`, `inventory.py:127` (`current_user` saja). | Bocor nominal + alur hanya untuk PR/PO/adjustment. Untuk kasbon yang bocor hanya keberadaan, status, dan struktur workflow. | Sedang → Sedang |
| R6-02 | Peran back-office ber-outlet sempit membaca/mengubah dokumen outlet lain per id | **DIKONFIRMASI** (bersyarat) | Matriks `KERJA/r6/authz_matrix.csv` diperiksa per baris: rute yang dikutip R6 sebagai data nyata memang berkelas `BOCOR`/`UBAH_LINTAS_LINGKUP` dengan `victim` outlet RST nyata, mis. `PATCH/DELETE /api/finance/cash/accounts/{id}`, `PUT/DELETE/revalue /api/assets/{id}`, `POST /pos/{id}/email`, `POST /service-charges/{id}/approve`, `GET /payroll/{cycle}/payslip/{emp}`. Ringkasan `authz_summary.json`: 18 rute BOCOR + 9 rute UBAH pada data nyata; 81 rute diuji dengan dokumen sintetis/kerangka (bukti lemah, DG, sudah dipisahkan R6). TK `core/security.py:178-211` (`*` di `outlet_ids` = tanpa batas; selain itu daftar). UI Pengguna menyimpan daftar id outlet, bukan `*` (`UserDialog.jsx:59,103`), sehingga pembatasan per outlet adalah konfigurasi wajar. | Hanya bila admin mempersempit `outlet_ids` akun back-office. Seed memberi semua outlet. | Sedang → **Tinggi (bersyarat)** |

### 2.5 C (fitur rencana POS): klaim faktual

Semua kutipan dibaca @e89753d. Tidak ada kode POS (`routers/pos*`/`pos_*` nihil), jadi severity C bersifat **rancangan** (lihat §1).

| ID | Klaim faktual yang diuji | Vonis | Bukti saya | Catatan adversarial | Severity |
|---|---|---|---|---|---|
| C-01 | Order terlambat ke hari terkunci tak punya jalur GL | **DIKONFIRMASI** | Kontrak `POS_API_CONTRACT.md:342` (offline 7 hari), `:212` (`DAY_CLOSED`), `:259` (auto-submit setelah Z); `outlet_service.py:142-146` (draf ditolak bila submitted/validated), `:273-275` (validasi hanya dari submitted); `daily_close_service.py:354-359` (`assert_day_open` hanya memeriksa `daily_close_records`). Tidak ada jalur buka ulang daily sales yang sudah tervalidasi (izin `finance.sales.request_fix` terdaftar tetapi tidak dipakai di kode mana pun). | Jurnal manual tetap mungkin, jadi tepatnya "tanpa jalur terstruktur dan tanpa deteksi". Untuk hari yang sudah di-close, kontrak menolak (409), bukan menerima diam-diam. | Kritis (rancangan) |
| C-02 | daily_sales tanpa tempat pembulatan/diskon/void/refund | **DIKONFIRMASI** | `outlet_service.py:394-397` (`_calc_grand_total`), `:251-254` (toleransi ±1 saat submit); OpenAPI `rounding` integer, `order_discounts` `voucher|promotion|manual` (`openapi:736-748`). | — | Tinggi (rancangan) |
| C-03 | Contoh kontrak bertentangan | **DIKONFIRMASI** | Kontrak `:196-200` (Σ amount 150.000 vs total 145.000 = kembalian), `:211` (aturan tanpa kembalian), `:234-235` (server 147.800 vs klaim 145.000; pembulatan −40 vs −200); `KERJA/putaran1/C/check_example.py` memakai angka yang sama dengan dokumen (`:143-146, 191-192`). | — | Tinggi (rancangan) |
| C-04 | Tiga penulis daily_sales tanpa penanda sumber | **DIKONFIRMASI** | `smart_import/service.py:603-623` (`_apply_day`, `import_managed`, merge), `:614` `to_list(100000)`; draf manual `outlet_service.py:124-216`. | Sudah ada `import_managed` sebagai penanda parsial. Belum ada `source` untuk POS. | Tinggi (rancangan) |
| C-05 | Voucher satu per daily_sales, default Rp 10.000 | **DIKONFIRMASI** | `voucher_service.py:175-185` (default 10.000), `outlet_service.py:296-300` (klaim saat validasi). | Kutipan "POS-06 `:182`" salah baris: POS-06 ada di kontrak `:286`. | Tinggi (rancangan) |
| C-06 | Tipe bayar tak dikenal → Kas di Tangan | **DIKONFIRMASI** | `_journal/_common.py:220-241` (fallback `cash_on_hand`); OpenAPI `:636` enum tanpa `marketplace`. | **Berlaku hari ini** untuk daily sales manual yang memakai metode bertipe `voucher`/`other`. | Tinggi |
| C-09 | Harga menu diubah tanpa `updated_at`; 3 sumber harga | **DIKONFIRMASI** | `menu_recipe_service.py:136-137` (`$set price` tanpa `updated_at`). | — | Tinggi (rancangan) |
| C-10 | PB1 tanpa entitas; `tax_type` per outlet | **DIKONFIRMASI** | `outlet_service.py:118-121` (`_sales_tax_type` per outlet); OpenAPI `tax_category` per produk. | Aspek perda/PBJT: konsultan. | Tinggi (rancangan) |
| C-11 | Void/refund setelah agregasi tanpa jalur satu angka | **DIKONFIRMASI** | `credit_note_service.py:516-523` (refund hanya dari daily sales `validated`, per daily sales); indeks unik loyalty `(reference_type, reference_id)` `core/db.py:345`; tipe `earn/redeem/…` `loyalty_service.py`. | — | Tinggi (rancangan) |
| C-12 | Efek samping asinkron tanpa outbox di standalone | **DIKONFIRMASI** | Topologi R1-05; `smart_import/service.py:614` `to_list(100000)`. | — | Tinggi (rancangan) |
| C-13 | Tidak ada penulis stok `sale` dan jurnal HPP | **DIKONFIRMASI** | `inventory_service.py:149` dan `ai_domain/inventory.py:21` hanya konstanta; `_journal/inventory.py` hanya adjustment/opname/transfer. | — | Tinggi (rancangan) |
| C-14 | `supervisor_pin` di body | **DIKONFIRMASI** (fakta kontrak) | OpenAPI `:338-341, 357, 371, 416, 699, 744`; kontrak `:119`. | Bahwa PIN "ikut tersimpan di entitas" bergantung implementasi yang belum ada (DG). | Tinggi (rancangan) |
| C-17 | Pelanggan POS tanpa persetujuan PDP | **DIKONFIRMASI** (faktual) | OpenAPI `consent_marketing` ada di `:497` (bukan "~840"); tidak ada field consent di model/servis pelanggan (grep nihil); `routers/outlet.py:588-648` (member auto + WA); `core/collections.py:87` `sales_transactions` tanpa `retention`. | Aspek UU PDP: konsultan. | Tinggi (rancangan) |
| C-18 | Makna 409/422 bertabrakan dengan kontrak | **DIKONFIRMASI** | `server.py:228-241` (Pydantic → **422** `VALIDATION_ERROR`; kontrak 400); `:250-255` (`DuplicateKeyError` → 409 `CONFLICT` untuk semua indeks unik); kontrak `:66-76` (409 = "anggap sukses bila order sama"); `core/middleware.py:169` `RATE_LIMIT_EXCEEDED` vs kontrak `RATE_LIMITED`. | — | Tinggi (rancangan) |
| C-20 | Z/penutupan shift tanpa penghalang kelengkapan | **DIKONFIRMASI** | Kontrak `:272` & OpenAPI `:449-451` (`counted_cash, counted_by` saja). | — | Tinggi (rancangan) |
| C-28 | Model order kedua di samping `sales_transactions` | **DIKONFIRMASI** | `smart_import/service.py:545-557` (field order sudah ada); `ai/agent/datasets.py:98` (dibaca AI); `core/collections.py:87-88`. | — | Tinggi (rancangan) |

### 2.6 R5 (fitur ideal): bagian faktual

| ID | Vonis | Bukti / alasan |
|---|---|---|
| R5-05 | **DIKONFIRMASI** | C §5 (`putaran1/C-fitur-rencana.md:307`) menetapkan "waktu = ISO UTC string" dan sekaligus TTL pada `expires_at`/`at` (`:317, 319, 329`). Indeks TTL MongoDB hanya berlaku untuk tipe Date. Pembanding di kode ERP sendiri: `auth_service.py:144` ("SEC-16: datetime so the TTL index applies"), `cache_service.py:83`. |
| R5-08 | **DIKONFIRMASI** (+ nuansa) | DE `v2/v2_mongomock_schema.json`: mongomock 4.3.0 `create_collection(validator=…)` → `NotImplementedError`, dan dokumen tak valid tetap diterima. Nuansa: usulan "gagal pasang validator = boot gagal" akan membuat harness uji (mongomock) gagal boot. Perlu jalur lewati khusus tes, atau tes dengan Mongo nyata. Indeks unik parsial **ditegakkan** mongomock. |
| R5-26 | **DIKONFIRMASI** | `core/collections.py:213` `audit_log` `Retention("timestamp", 180)` dengan aksi bawaan `archive` (`:32-38`): dipindah ke `audit_log_archive`, bukan dihapus. Klaim R5 bahwa log ini "tidak boleh jadi satu-satunya bukti" tetap tepat, karena arsip tidak tampil di `/api/admin/audit-log` dan bisa dihapus/ditimpa lewat Data Management (E-05). |
| R5-04 | **DIKONFIRMASI** (ST) | Uang dihitung `float` di jalur ERP (mis. `outlet_service._num`, `cycle.py`); contoh kontrak bertentangan (C-03). |
| R5-14, R5-15, R5-16 | **TIDAK BISA DIVERIFIKASI** | Regulasi PBJT, uang service, UU PDP: perlu konsultan. |
| R5-01, 02, 03, 06, 07, 09, 10, 11, 12, 13, 17, 19, 21, 29 | **TIDAK BISA DIVERIFIKASI** (rancangan, DG) | Isinya usulan desain, bukan cacat yang bisa diuji. Dasar faktualnya sudah dikonfirmasi lewat C-01, 02, 04, 05, 06, 11, 12, 14, 18, 20, 21, 28 dan R1-01/R1-05. R5-17 "404 bukan 403": kondisi kini memang 403 `OUTLET_OUT_OF_SCOPE` (V7: detail PR 403), jadi enumerasi id mungkin. |

## 3. Catatan metode

### 3.1 Variasi yang saya coba untuk membantah, beserta hasilnya

| Hipotesis bantahan | Hasil |
|---|---|
| SC ganda hanya terjadi bila satu pengguna klik ganda (sudah diredam UI). | **Gagal membantah:** dua pengguna berbeda (hr.officer + hr.manager) tetap menghasilkan 2 dokumen, dan payroll membayar 2×. |
| Payroll sudah dilindungi indeks unik `(period, outlet_id)`. | **Sebagian benar:** outlet sama bersamaan → 409, dan grup lalu outlet berurutan → 409. Tetapi karyawan pindah outlet tetap dibayar dua kali, dan grup + outlet bersamaan lolos. |
| SoD payroll menghalangi satu orang menjalankan semuanya. | **Benar** (`cycle.py:206-207`). Eksperimen memakai dua pengguna dan tetap berhasil. |
| Kebocoran lembur butuh peran kustom. | **Salah:** OUTLET_MANAGER bawaan sudah cukup. |
| R3-01 hanya berlaku untuk satu peran. | **Salah:** INVENTORY_STAFF bawaan juga bocor. |
| Hash di audit log bocor pada setiap perubahan pengguna. | **Benar sebagian:** hanya pada `create` (dipersempit). |
| Bot WA tetap melayani setiap pengguna yang dinonaktifkan. | **Benar sebagian:** jalur DELETE memblokir; hanya jalur PATCH yang rentan (dipersempit). |
| `approval-state` membocorkan nominal kasbon. | **Salah:** nilainya selalu 0 (dipersempit). |
| `/uploads` bisa di-list. | **Salah:** respons 400, tanpa listing. Akses tetap butuh path, yang dibagikan `/api/uploads/list` ke akun mana pun. |

### 3.2 Uji ulang heuristik R1-01

Untuk tiap situs dalam `KERJA/r1/kuantifikasi.json` → `arkeologi_transisi.transisi_tanpa_CAS_era_claude_daftar` (38 situs), saya mencari `find_one_and_update` di badan fungsi yang sama sebelum baris itu. Skrip sebaris dijalankan dengan venv; hasilnya tercetak di sesi, tidak disimpan sebagai berkas.

Hasil: 9 situs punya klaim atomik sebelumnya. Satu situs (`outlet_service.py:287`) adalah baris klaim itu sendiri, dan satu (`data_migrations.py:161`) adalah upsert `$setOnInsert`. Klaster uang yang asli tetap ada:
- `cash_bank_service.py:246, 267, 271, 298, 323, 327, 400, 422, 440`;
- `credit_note_service.py:253, 388, 400, 423, 449`;
- `self_service.py:125, 138, 200`;
- `recurring_journal_service.py:154, 242`.

## 4. Lampiran: temuan sampingan (tanpa severity, bukan temuan baru)

1. `deploy/install.sh:479-498`: skrip backup harian juga menyalin `.env` (berisi secret) ke `$BACKUP_DIR` di VPS yang sama (`cp "$APP_DIR/.env" "$BACKUP_DIR/env-$ts"`). Relevan untuk R1-06: siapa pun yang mengambil folder backup mendapat secret produksi. Nilainya tidak dibaca.
2. Peran **OWNER** hanya ada di `seed/seed_phase11_demo.py:37`. `seed_production` tidak membuatnya, sehingga `rbac_sync.GRANTS["OWNER"]` tidak berefek di produksi. Register E-04 menyebut OWNER sebagai pembaca; di produksi, pembacanya EXECUTIVE dan FINANCE_MANAGER.
3. `docs/DEPLOY.md:184` dan `services/backup_service.py:27,109-112` menyatakan folder unggahan sengaja tersaji publik di `/uploads`. Desainnya disadari, tetapi asumsi "UUID = kontrol akses" tidak dicatat sebagai keputusan risiko.
4. Karena E-28, UI persetujuan kasbon (`approval-state`) selalu menampilkan nominal 0. Penyetuju tidak melihat nominal di panel tier.
5. Dua jalur penonaktifan pengguna di UI berperilaku berbeda (DELETE: `deleted_at` + cabut token; PATCH: hanya `status`). Ini sudah dicakup R3-02; saya catat karena menentukan syarat R3-02.
6. Kutipan baris yang meleset (tidak mengubah isi temuan): C-05 "POS-06 `:182`" seharusnya `:286`; C-17 "`openapi:~840`" seharusnya `:497`.

## 5. Yang ternyata tidak bermasalah (penghalang yang bekerja)

- Payroll: SoD pembuat ≠ penyetuju; post memakai klaim atomik; outlet sama bersamaan → 409; grup lalu outlet berurutan → 409.
- Service charge: recalculate setelah `posted` ditolak; post memakai klaim atomik dan `assert_payroll_open`.
- Daily sales: validasi memakai klaim atomik (`outlet_service.py:285-292`) plus SoD (kecuali `*`).
- Cuti: SEC-10 tetap menolak pengajuan atas nama karyawan **lain** oleh non-HR. Yang diizinkan hanya `employees.id` milik sendiri.
- Lembur: penolakan persetujuan atas pengajuan sendiri (`self_service.py:121`).
- `/uploads`: tidak ada directory listing; traversal 404 (R3 E1).
- Jurnal kasbon idempoten per `source_id` (`_journal/_common.py:109-114`).

## 6. Cara mengulang

Semua perintah dijalankan dari `KERJA/verifikasi/v2/`. Variabel:
- `PY=<venv>/bin/python`
- `KERJA=KERJA`

Harness: `KERJA/harness/boot.py` (mongomock, DB `audit_verifikasi_2`, AI dan scheduler mati, seed `snapshot`). Tidak ada jaringan, dan tidak ada test suite aplikasi yang dijalankan.

```bash
cd $KERJA/verifikasi/v2
# 1) Ulang A3 E1–E4 (salinan, DB diganti)
AUDIT_WORKDIR=$PWD/work/a3  $PY ulang_eksperimen_a3.py > ulang_eksperimen_a3.out 2> ulang_eksperimen_a3.err
# 2) Ulang R3 E1 E2 E3 E4 E7 E12 (salinan probe_r3.py)
AUDIT_WORKDIR=$PWD/work/r3  $PY ulang_probe_r3.py E1 E2 E3 E4 E7 E12      # → ulang_probe_r3.json/.txt
# 3) Variasi V1–V8 (E-01, E-04, E-25 grup/outlet, E-17, E-24, R6-01, R3-01)
AUDIT_WORKDIR=$PWD/work/var  $PY v2_variasi.py   > v2_variasi.out   2> v2_variasi.err     # → v2_variasi.json
# 4) Variasi lanjutan V3b (SC ganda → payroll 2×) dan V4b/V4c (pindah outlet; outlet sama bersamaan)
AUDIT_WORKDIR=$PWD/work/varb $PY v2_variasi_b.py > v2_variasi_b.out 2> v2_variasi_b.err   # → v2_variasi_b.json
# 5) V9 E-28 (workflow kasbon bertier) dan V10 R6-01 (nominal approval-state)
AUDIT_WORKDIR=$PWD/work/varc $PY v2_variasi_c.py > v2_variasi_c.out 2> v2_variasi_c.err   # → v2_variasi_c.json
# 6) Perilaku mongomock: $jsonSchema dan indeks unik parsial (R5-08, E-25)
$PY v2_mongomock_schema.py                                                               # → v2_mongomock_schema.json
```

Hasil kunci yang diharapkan saat diulang:

| Skrip / bagian | Kunci | Nilai |
|---|---|---|
| `v2_variasi_b.json` V3b | `rasio_service_share_vs_satu_dokumen` | `[2.0]` |
| | `jurnal_sc` | 2 |
| `v2_variasi_b.json` V4b | `karyawan_pindah_di_payroll_posted` | 2 |
| `v2_variasi_c.json` V9 | `E28_state.tier_terpilih` | "Tier kecil (<5jt)" |
| | `E28_setelah_1_approve.status` | "repaying" |
| `v2_variasi_c.json` V10 | `R6_01_tanpa_wf_noperm.amount_terbaca` | 0.0 |
| `v2_variasi.json` V5 | `cfs_manager_approve` | 200 |
| `v2_variasi.json` V8 | `bocor` | true |
