# R1 — Akar Masalah Terdalam & Kesenjangan terhadap Standar (Audit Data Putaran 2)

- **Repo / HEAD:** `/home/user/ERPFNB` @ `e89753d` (baca-saja; tidak ada berkas repo yang diubah, tidak ada git yang mengubah state)
- **Tanggal:** 2026-12-12 · **Sudut:** R1 (akar masalah + standar). Bukan cakupan R1: relasi/state machine (R2), keamanan (R3), eksperimen FMEA (R4), desain POS ideal (R5), pemindai/matriks otorisasi (R6).
- **Skrip & keluaran mentah:** `KERJA/r1/` (= `KERJA/r1/`) — daftar di Lampiran A.
- **DB:** tidak dipakai (sudut ini statis + arkeologi git). Tidak ada test suite aplikasi yang dijalankan.
- **Input:** `KERJA/putaran1/2026-12-12-audit-data.md` (E-01…E-75, AM-1…AM-10), `KERJA/inventaris/*`, `docs/audit/AUDIT_DATA_SCHEMA_2026-12-11.md` (AK1–AK7, P0–P5, D1–D10), `memory/*.md`, `CLAUDE.md`, `.github/workflows/ci.yml`.

---

## 0. Ringkasan untuk pemilik (bacaan 3 menit)

**Inti:** 75 temuan putaran 1 bukan 75 masalah terpisah. Hampir semuanya tumbuh dari **lima akar** yang
berlapis dari teknis ke organisasi. Selama kelima akar ini tidak disentuh, setiap perbaikan per temuan
akan diulang lagi oleh fitur berikutnya — dan itu sudah terbukti terjadi: aturan "klaim status secara atomik"
ditulis 24 Okt 2026, tetapi tiga fitur keuangan yang dibuat 11 Des 2026 (Kas & Bank, Nota & Refund, Jurnal berulang)
menambah **21 transisi status baru tanpa klaim atomik**.

| # | Akar terdalam (teknis → organisasi) | Lapisan | Gejala yang ditimbulkan (contoh) |
|---|---|---|---|
| 1 | Database berjalan **standalone** (tanpa replica set) → tidak ada transaksi, retry tulis, change stream, maupun pemulihan titik-waktu; tidak ada jalur tulis baku, jadi tiap modul menulis "baca-cek-tulis" sendiri | Teknis/platform | E-09–E-15, E-31, E-66 (persetujuan ganda, bayar ganda, kompensasi setengah jadi) |
| 2 | **Tidak ada pemilik tunggal per konsep** (agregat): satu status ditulis banyak modul; definisi (waktu, uang, satuan, valuasi, kode akun) disalin, bukan dipanggil | Desain | E-02, E-06, E-07, E-21–E-23, E-28, E-38, E-60–E-64 |
| 3 | **Kontrol detektif/opsional/fail-open menggantikan kontrol preventif-bawaan**: kunci idempoten dikirim tapi diabaikan, `retryWrites` tak berlaku, gagal indeks hanya di-log, lingkup outlet opt-in & lolos bila kosong, normalisasi nomor invoice hanya di AI Auditor | Desain | E-13, E-15, E-16, E-39, E-01 |
| 4 | **Aturan integritas data hanya berupa prosa** di berkas yang tidak dimuat agen AI (CLAUDE.md tidak merujuknya), dan **CI tidak menguji domain uang** (34 berkas tes + suite regresi audit Sep-2026 yang sudah offline tidak dijalankan) | Proses | kepatuhan CAS era Claude 34%; regresi berulang |
| 5 | **Pengembangan oleh agen AI dalam PR raksasa tanpa keputusan arsitektur tertulis (ADR) dan tanpa pemilik keputusan**; perbaikan dibingkai per ID temuan; keputusan pajak "menunggu konsultan" sejak Sep 2026 tanpa tenggat | Organisasi | E-03, E-17, E-19 tetap aktif; AM-1 tumbuh di fitur baru |

**Kematangan data (skala 0–4, 15 area):** rata-rata **1,2** sekarang → target realistis **2,9** dalam 12 bulan.
Terendah: transaksi/atomisitas (0). Tertinggi (2): keunikan, buku besar, retensi, backup.

**Lima kesenjangan terbesar terhadap standar:**
1. **Atomisitas** — MongoDB mensyaratkan replica set untuk transaksi; aplikasi memakai kompensasi manual (hapus + void).
2. **Konkurensi & idempotensi** — 74% transisi status pada koleksi uang/legal tanpa compare-and-set, 0 penguncian optimistik (versi), `Idempotency-Key` tidak diproses server.
3. **Buku besar bukan syarat sahnya transaksi** — 11 penangkap error menelan kegagalan posting; kode akun literal di luar pemetaan GL; koreksi lewat void/hapus, bukan jurnal pembalik; tidak ada rekonsiliasi subledger↔GL terjadwal dengan alarm.
4. **Backup & retensi** — backup harian disimpan 14 hari **di server yang sama**, tanpa salinan luar server dan tanpa pemulihan titik-waktu, sementara dokumen pajak/perusahaan wajib disimpan 10 tahun (perlu dikonfirmasi ke konsultan).
5. **Proses** — CI hanya menegakkan aturan UI; aturan data tidak dimuat dan tidak ditegakkan mesin; tidak ada ADR.

**Yang perlu diputuskan pemilik** (detail §13): migrasi ke replica set (jeda layanan beberapa menit), lokasi backup luar server
+ kebijakan simpan 10 tahun, penanggung jawab kepatuhan pajak dengan tenggat, aturan "PR agen AI wajib lolos gerbang data dan dibatasi ukurannya",
dan representasi uang (integer sen vs Decimal128).

---

## 1. Metode, batas, cara membaca

1. **Rantai sebab** untuk tiap akar: *gejala (E-xx) → teknis → desain → proses/organisasi*, gaya "5 mengapa" + Ishikawa (§4–5).
   Tiap tautan didukung `berkas:baris` @ `e89753d`, `git log/blame/show`, atau angka skrip `KERJA/r1/*.py`.
2. **Arkeologi git (baca-saja):** `git log -S`, `--follow`, `blame`, `show --stat`. Dua era kode:
   **Emergent** (`emergent-agent-e1`, commit massal `321d887` 2026-09-28: 1.083 berkas, +201.649 baris; sampai 2026-09-30) dan
   **Claude Code** (mulai 2026-10-24). Pemilik (`pandeyoga`) menggabungkan PR. 127 commit: Claude 115, Emergent 8, pemilik 4.
3. **Kuantifikasi** memakai inventaris putaran 1 (`KERJA/inventaris/*.json`) + AST/grep. Heuristik ditandai; positif palsu yang diketahui dicatat di §14.
4. **Riset standar:** WebSearch. **WebFetch ke `www.mongodb.com` diblokir proxy (ENOTFOUND)** — kutipan MongoDB diambil dari cuplikan hasil
   pencarian halaman dokumentasi resmi; URL primer tetap dicantumkan. Sumber non-primer diberi tanda *"sekunder — perlu dikonfirmasi"*.
   Klaim hukum/pajak: **perlu dikonfirmasi ke konsultan**.
5. **Kode verifikasi:** TK (terverifikasi di kode), DE (eksperimen), ST (bukti statis sumber/skrip), DG (dugaan).
   **Severity temuan akar** = severity realistis tertinggi dari gejala yang ditimbulkannya, diturunkan satu tingkat bila bersyarat (rubrik KONTEKS §9).

---

## 2. Kuantifikasi (angka yang menjadi dasar)

| Ukuran | Nilai @ e89753d | Sumber |
|---|---|---|
| Situs tulis aplikasi | 628 | `inventaris/write_sites.json` |
| Dokumen ditulis dari dict buatan tangan (bukan model) | **620/628 = 98,7%**; koleksi uang/legal 332/332 | `r1/kuantifikasi.py` |
| Situs yang menulis body klien langsung (tanpa whitelist) | 76 | `r1/kuantifikasi.py` |
| Route tulis (POST/PUT/PATCH) | 381: model Pydantic 83, **dict/Any mentah 220 (72,6% dari yang ber-body)**, tanpa body 78 | `r1/route_body.py` |
| Situs update yang menulis `status` | 171; dengan status/versi di filter (CAS) **44 = 25,7%** | `r1/kuantifikasi.py` |
| … pada koleksi uang/legal | 133; CAS 34 = **25,6%** | idem |
| Penguncian optimistik (field `version`/`rev`) | **0** | idem |
| Baca-ubah-tulis tanpa CAS | 197; koleksi uang/legal 113 (teratas `payment_requests` 7, `users` 5, `ar_invoices` 5, `employee_advances` 5) | idem |
| Klasifikasi 113 RMW uang/legal (95 fungsi) | 56 hanya `$set` (penulis terakhir menang), **18 efek samping tak tertutup idempotensi JE**, 10 status+JE (JE idempoten, status tidak), 8 ada klaim/lock lain di fungsi, 3 memanggil service lain | `r1/rmw_efek.py` |
| Literal status | 268 literal di 97 pasangan (koleksi, field); enum dideklarasikan 24; **24 field status punya >1 berkas penulis** | `r1/kuantifikasi.py` |
| Penulis field kritis | `journal_entries.status` 5 situs/4 berkas; `ar_invoices` outstanding/paid/status 11 situs/5 berkas; `ap_ledgers` 8/4; `goods_receipts` bayar 5/2; `inventory_movements` insert 7 fungsi/4 berkas; `accounting_periods.status` 4/3 | idem |
| Koleksi uang/legal ditulis di luar `owners` registri | **22 dari 62** (9 di antaranya oleh mesin persetujuan dinamis `db[col]`) | `r1/penulis_vs_owner.py` |
| Koleksi uang/legal dengan unik bisnis (selain `id`/`doc_no`) | 18/62 = **29,0%** | `r1/kuantifikasi.py` |
| Indeks unik parsial yang dekoratif | 1 (`sc_period_outlet_inprogress_unique`); 1 berjendela (`payroll_cycles`, status `posting`) | `r1/index_dekoratif.py` |
| Route tulis tanpa helper lingkup/pemilik terdeteksi | izin 335/368 (91%), login-saja 41/42, publik 13/13 (heuristik; route tingkat Group sengaja tanpa outlet) | `r1/route_lingkup.py` |
| `except Exception`/bare tanpa `raise` | 275 dari 320; **11 menelan error posting/gl_mapping di 8 berkas** | `r1/telan_posting.py` |
| Helper waktu lokal (`_now` dsb.) | **66 berkas** (DUP-04 Sep 2026: 35 → "diterima sebagai utang teknis"); `[:10]` 31; `date.today()` 12; `datetime.now()` naif 10; berkas yang memakai `core.clock` 36 | grep (Lampiran A) |
| Uang | `float(` 715× di services/routers non-AI; `round(…,2)` 344×; field uang di `models/` float 72 vs int/Decimal 4; **Decimal hanya di gerbang JE** (`services/_journal/_common.py:64-70`); Decimal128 0 | grep |
| Transaksi multi-dokumen / `$jsonSchema` | **0 / 0** | inventaris |
| Arkeologi: baris terakhir situs tulis | Emergent 398, Claude 230; situs CAS: Emergent 24, Claude 27 | `r1/kuantifikasi.py` |
| Transisi status per era | Emergent 89 tanpa CAS / 24 CAS; **Claude 38 tanpa / 20 CAS (34%)** | idem |
| Transisi tanpa CAS era Claude per commit | `eff5aa3` F3a Kas&Bank 9, `41c569d` F3c Nota&Refund 8, `98413a0` F3d 4 (ketiganya 2026-12-11), `4b9dba1` 3, lainnya ≤3 | idem |
| Tes backend | 33 berkas offline di CI; **34 berkas "live" di luar CI** (jurnal, periode, payment run, write-off, AR, procurement, inventory, approval, lingkup brand/outlet, auth…) | `.github/workflows/ci.yml:8,46-52` |
| Suite regresi audit Sep-2026 (`tests/audit_regression/`, mongomock = offline) | 15 berkas, 32 fungsi tes, 72 rujukan impor backend, **0 rujukan hilang (statis)**, **tidak dipanggil CI** | `r1/regresi_basi.py` |
| Tes balapan (`asyncio.gather`) di CI | hanya `test_scheduler_lock`, `test_wa_bot`; **0 pada jalur uang** | grep |
| ADR | **0** (tidak ada folder/berkas keputusan arsitektur) | find/grep |

---

## 3. Garis waktu arkeologi (mengapa pola terus berulang)

| Tanggal | Peristiwa | Bukti | Arti untuk akar masalah |
|---|---|---|---|
| 2026-09-27 | Audit Phase 2: 133 temuan; DUP-02 "status posting ditulis ulang di tiap modul… kandidat state machine bersama"; rekomendasi "atomisitas lewat MongoDB transaction atau outbox" | `memory/AUDIT_2026-09-27_PHASE2.md` (DUP-02, l.390) | Akar AM-1/AM-13 **sudah dikenali 2,5 bulan lalu** |
| 2026-09-28 | Commit massal Emergent `321d887` (1.083 berkas). Mesin persetujuan, voucher, write-off, transisi periode, `core/audit.py`, COA aset tetap, `_wh_fraction` lahir di sini | `git blame` | Kode tanpa jalur tulis baku menjadi fondasi |
| 2026-09-28 | Addendum guardrail: `wh_rate` sebagai fraksi; tanggal bisnis lewat `core.clock.today_str()` | `memory/ENGINEERING_GUARDRAILS.md:350-351` | Aturan unit ditulis, tetapi data lama "diperbaiki" dengan heuristik baca (E-07) |
| 2026-09 | Suite regresi `tests/audit_regression/` (mongomock, offline) dibuat; PLAN: "18 PASS" | `memory/PLAN.md:169`; `git log -- tests/audit_regression` | Kontrol yang benar dibuat, **tidak pernah dipasang di CI** |
| 2026-09 | INV-01 "guard stok negatif lintas dokumen tetap butuh transaksi Mongo (replica set)" ditunda; DUP-04/05 "diterima sebagai utang teknis" | `memory/PLAN.md:74,243` | Keputusan arsitektur ditunda tanpa ADR/pemilik |
| 2026-09 | Pajak (PBJT/PPN, DPP 11/12, TER, e-Bupot) "Tidak diubah sampai ada konfirmasi konsultan" | `memory/PLAN.md:124-125,255` | Keputusan legal tanpa pemilik/tenggat; keluaran tetap aktif |
| 2026-10-24 | Era Claude dimulai; `6e61e5a` menulis aturan "Idempotensi = unique index…", "Transisi status: klaim atomik… sebelum efek samping", "jangan menelan exception tanpa log" | `memory/ENGINEERING_GUARDRAILS.md:370-379` | Aturan benar, **di berkas yang tidak dimuat agen** |
| 2026-11-25 | CI pertama `8b77358`: tes offline daftar putih manual; "Tes integrasi lain … belum di CI" | `.github/workflows/ci.yml:8,46-52` | Domain uang di luar gerbang |
| 2026-11-25 | `a7ef9b5` storage keluar dari Emergent → default lokal = direktori yang di-mount publik `/uploads` | `server.py:342-345`, `core/object_storage.py:27,42-43` | Migrasi platform tanpa threat model → E-01 |
| 2026-11-25 | `1f5b1bd` mengganti path di `tests/audit_regression` (agen menyentuh suite itu) tetapi tidak menambahkannya ke CI | `git show 1f5b1bd` | Kesempatan terlewat; DoD tidak menuntutnya |
| 2026-12-11 | Audit skema AK1–AK7; P4 (helper stempel tulis) & P5 (D1–D10) belum jalan | `docs/audit/AUDIT_DATA_SCHEMA_2026-12-11.md:191-192,243` | Akar desain dikenali, belum ditindak |
| 2026-12-11 | F3a/F3c/F3d (`eff5aa3`, `41c569d`, `98413a0`) menambah 21 transisi tanpa CAS; F3d membuat mesin aturan rekonsiliasi **ketiga** (D5) | `r1/kuantifikasi.json`; `AUDIT_DATA_SCHEMA:165` | Pola "dibangun di samping" (AK5) & AM-1 berulang **setelah** aturan dan audit |
| 2026-12-12 | Registri koleksi + ratchet `6ff32e5`: 0 koleksi tak terdaftar | `tests/test_collection_registry.py` | **Bukti kontrastif**: aturan yang ditegakkan mesin dipatuhi 100% |

**Kesimpulan arkeologi:** aturan yang **ditegakkan mesin** (registri, ratchet lintas-domain, gerbang UI `ux_audit --strict`) dipatuhi;
aturan yang **hanya prosa** (CAS, idempotensi, larangan menelan error, satu helper waktu) dipatuhi ±34% dan terus tergerus. Ini
inti AM-11.

---

## 4. Rantai sebab untuk AM-1 … AM-10

Format: **G** gejala → **T** teknis → **D** desain → **P** proses/organisasi. "Tambalan gagal karena" menjelaskan mengapa perbaikan
sebelumnya tidak menutup akar.

### AM-1 · Baca-cek-tulis tanpa klaim atomik (E-09–E-15, E-29, E-31, E-39, E-45, E-75)
- **G:** dua klik "Setujui"/"Bayar" → efek ganda (credit note, petty cash, voucher, invoice vendor).
- **T1:** status dicek di memori lalu `update_one({"id": …})` tanpa status di filter — mis. `services/_approval/runtime.py:44-60` (cek) lalu `:128`, `:204`; `services/cash_bank_service.py:241-298` (F3a). Hanya 25,7% transisi CAS; 0 penguncian versi.
- **T2:** tidak ada transaksi (standalone, `docker-compose.yml:9`), jadi pengembang tidak punya cara mudah membuat "cek+tulis+efek samping" atomik → menyerah pada RMW.
- **D1:** tidak ada helper standar `claim_transition(col, id, from, to)`; `repositories/base.py` (89 baris) hanya dipakai `routers/admin.py`. 56–66 berkas memiliki `_now()` sendiri → tiap modul punya "jalur tulis" sendiri (AK4).
- **D2:** tidak ada pemilik tunggal status: mesin persetujuan generik menulis status 9 koleksi domain lain lewat `db[col]` dinamis (`runtime.py:28-38`), dan domain itu juga menulis statusnya sendiri (mis. `payment_requests` 5 berkas). Dua penulis tanpa protokol = balapan.
- **D3:** idempotensi hanya di JE (`(source_type, source_id)` unik). Efek samping lain (kas, saldo, voucher, notifikasi) tidak punya kunci → 18 fungsi RMW dengan efek samping tak tertutup (`r1/rmw_efek.json`).
- **P1:** aturan CAS hanya di `memory/ENGINEERING_GUARDRAILS.md:372` (tidak dimuat CLAUDE.md) → F3a/F3c/F3d menambah 21 transisi tanpa CAS 7 minggu kemudian.
- **P2:** tes di CI untuk fitur itu (`test_cash_bank.py`, `test_credit_notes.py`) hanya jalur bahagia; tidak ada templat tes balapan.
- **P3:** DUP-02/FIN-10 (state machine bersama) "diperbaiki" per modul (payroll/SC/insentif — `memory/PLAN.md:241`), bukan sebagai pustaka wajib.
- **Tambalan gagal karena:** setiap perbaikan E-xx menambahkan filter status di satu fungsi; fungsi baru tidak mewarisi apa pun.
- **Perbaikan akar:** (a) `core/write.py::claim_transition` + field `version`; (b) gerbang CI G1 (§12) yang menolak update status tanpa klaim; (c) replica set + transaksi untuk alur multi-dokumen; (d) tabel idempotensi untuk efek samping/outbox.

### AM-2 · Posting GL best-effort, kegagalan ditelan, COA literal (E-02, E-06, E-08, E-20, E-26, E-34)
- **G:** aset tetap/penyusutan/write-off tersimpan tanpa jurnal; subledger ≠ GL.
- **T1:** 11 handler menelan error posting/gl_mapping di 8 berkas (`r1/telan_posting.json`), contoh `services/fixed_asset_service.py:265-266` (`except Exception: logger.warning("dep JE failed")`, lalu entri penyusutan tetap disimpan).
- **T2:** akun dicari dengan kode literal (`fixed_asset_service.py:45-53` 1501/1601/6101; `:338,343` 1001/8001/7001; `services/_ar/journal.py:34-35` fallback `by_code("1201")`, `("4101","4003","4001")`; `services/tax_service.py:343` `pph21→2112…`). Seed COA hanya punya 1500/1501 → posting penyusutan **selalu** gagal di data nyata, dan kegagalannya ditelan.
- **D1:** posting diperlakukan sebagai **efek samping setelah commit**, bukan **syarat commit**. Tanpa transaksi, pilihan desainnya "simpan dokumen dulu, jurnal kalau bisa".
- **D2:** `gl_mapping` adalah pemetaan resmi, tetapi tidak ada larangan literal kode akun di luar seed/pemetaan.
- **D3:** tidak ada rekonsiliasi terjadwal subledger↔GL; AI Auditor punya 11 pemeriksaan (`services/ai_audit/auditor.py:393`) dan tidak satu pun neraca saldo/subledger.
- **P1:** tes modul ini menyisipkan COA buatan sendiri (fixture sesuai asumsi konsumen) — tidak pernah dijalankan di atas seed COA asli; `tests/test_*` aset tetap tidak di CI.
- **P2:** aturan "jangan menelan exception tanpa log" (`GUARDRAILS:379`) dipenuhi secara harfiah (ada `logger.warning`), tetapi semangatnya (gagal = batal) tidak tertulis.
- **Tambalan gagal karena:** perbaikan E-02/E-06 per modul tidak menghapus pola "warning lalu lanjut" di 8 berkas lain.
- **Perbaikan akar:** posting di dalam transaksi yang sama dengan dokumen (atau outbox yang di-retry sampai berhasil + status `gl_pending` terlihat), larangan literal akun (G3), rekonsiliasi harian + alarm (§10.6).

### AM-3 · Nilai klien dipercaya, payload dict (E-07, E-22, E-24, E-46–48, E-59, E-61, E-63)
- **T:** 220 route tulis memakai `dict`/`Any` (72,6%); 98,7% situs tulis membangun dict tangan; 76 situs menulis body klien langsung; 0 `$jsonSchema`.
- **D:** tidak ada kontrak tulis per koleksi (model + validator DB); `models/` punya 94 kelas tetapi dipakai ±37 parameter route.
- **P:** fitur baru tetap dict (F3a cash-bank) karena tidak ada gerbang; DoD = "data + render" (`GUARDRAILS` §DoD) — validasi negatif tidak diuji.
- **Contoh pola tambalan (E-07):** ambiguitas satuan `wh_rate` (persen vs fraksi) "diperbaiki" dengan **heuristik saat baca** `if r > 1: r/100` di dua tempat (`services/_finance/payment_run_templates.py:60-63`, `services/payment_service.py:164-165`), sementara UI mengirim persen dengan langkah 0,5 (`frontend/src/portals/finance/PaymentRunTemplateDetail.jsx:265-266,375-377`) → 0,5% dibaca sebagai 50%. Perbaikan akar = **satuan di skema** (`wh_rate_bp` integer basis poin), migrasi sekali, validator menolak nilai ambigu.

### AM-4 · Lingkup ditegakkan saat baca, tidak saat tulis/by-id/ekspor (E-01, E-16, E-17, E-42, E-49, E-53, E-65)
- **T:** `enforce_outlet_scope` lolos bila `outlet_id` kosong (`core/security.py:205-210`: `if scope is None or not outlet_id or outlet_id in scope: return`); helper lingkup opt-in (31 `enforce_outlet_scope` + 36 `scoped_outlet_ids/resolve_outlet_filter` di 26 berkas); 91% route tulis berizin tanpa helper terdeteksi (heuristik).
- **D:** lingkup adalah **tanggung jawab tiap handler**, bukan properti route/repositori; default = izinkan. GET otomatis membawa konteks di frontend (`lib/api.js`), sehingga di UI semuanya "terlihat benar".
- **P:** tidak ada tes dua-lingkup di CI (`test_scope_brand_outlet.py` live, di luar CI). (Detail eksploitasi → R3/R6.)
- **Perbaikan akar:** kebijakan lingkup dideklarasikan per route (`scope="outlet"|"brand"|"group"|"owner"|"public"`), gerbang G8 menolak route tulis tanpa deklarasi; `enforce_outlet_scope` fail-closed untuk koleksi bertenant.

### AM-5 · Tidak ada satu definisi per konsep (E-21, E-23, E-28, E-38, E-40, E-43, E-60, E-62, E-64, E-74)
- **T:** ≥5 cara valuasi stok, `movement_type` bebas, UOM ganda, `amount`/`principal`, 66 helper waktu, `payment type other→cash`, dua skema `payment_requests`, 24 field status multi-penulis, 268 literal status vs 24 enum.
- **D:** tidak ada **kamus konsep** (enum/unit/zona waktu) yang dipakai kode dan indeks sekaligus → indeks parsial bisa merujuk literal yang tak pernah ditulis (E-13, R1-07).
- **P:** fitur baru dibangun di samping (AK5): F3d membuat mesin aturan ketiga pada hari yang sama audit skema menandai duplikasi (D5).
- **Apakah AM-5/AM-9 bisa digabung ke P5 (D1–D10)?** **Sebagian.** D1–D10 (`AUDIT_DATA_SCHEMA:161-170`) adalah duplikasi **entitas** (brand, menu, outlet, pelanggan, aturan, kas, pengaturan, berkas, AP, preferensi). D9 (AP) dan D6 (kas) menutup sebagian AM-5. Yang **tidak tercakup**: definisi **nilai** (valuasi, satuan, tipe pembayaran, enum status, waktu, uang) dan **identitas orang** `users` vs `employees` (AM-9). Usul: tambah **D11 Orang** (`person_id` tunggal, `users.employee_id` wajib untuk karyawan) dan **D12–D18 Kamus nilai** (status-enum per agregat, satuan & konversi, metode valuasi per item, tipe pembayaran→akun, uang, waktu, tarif pajak berlaku-tanggal), dengan gerbang G5/G4.

### AM-6 · Data legal & jejak audit tidak append-only (E-04, E-05, E-56–E-58)
- **T:** Data Management bisa menghapus semua (E-05); arsip tak terdaftar (E-58); `audit_log` menyimpan dokumen utuh termasuk `password_hash` (`routers/admin.py:149`, `pop` baru di `:151`); `core/audit.py:8-36` tanpa redaksi, kegagalan tulis audit di-log lalu dilanjutkan (`:33-36`); koreksi transaksi lewat hapus/void (`services/procurement_service.py:587-591`).
- **D:** tidak ada klasifikasi field (rahasia/pribadi/legal) di registri; tidak ada atribut `legal_hold`/`append_only` per koleksi; tidak ada pola jurnal pembalik sebagai satu-satunya koreksi.
- **P:** retensi dirancang untuk *menghapus* data lama (job `data_retention`), bukan *menjamin* simpan 10 tahun; backup 14 hari (R1-06).

### AM-7 · Aturan pajak/hukum tidak terparameter (E-03, E-17, E-19, E-41, E-49, E-50)
- **T:** PPh 21 progresif disetahunkan (`services/hr_constants.py:87-100`), bukan TER (PP 58/2023, berlaku 1 Jan 2024 — perlu dikonfirmasi ke konsultan); DPP 11/12, e-Faktur, lembur, PDP tertanam di kode.
- **D:** tidak ada tabel aturan berlaku-tanggal (`tax_rules(effective_from, …)`) — perubahan aturan = ubah kode.
- **P/Org:** `memory/PLAN.md:124-125,255` "Tidak diubah sampai ada konfirmasi konsultan" sejak Sep 2026, **tanpa pemilik, tenggat, atau penonaktifan keluaran** yang diragukan → modul tetap menghasilkan angka pajak yang diduga salah selama ±3 bulan (R1-17).

### AM-8 · Keunikan bisnis hanya di kode aplikasi (E-13, E-15, E-25, E-39)
- **T:** 44/62 koleksi uang/legal tanpa unik bisnis; nomor invoice vendor dicek `strip()` eksak (`procurement_service.py:396-399`) sementara AI Auditor menormalisasi (`auditor.py:64-88`); indeks parsial dekoratif (`core/db.py:399-404`); kegagalan membuat indeks hanya dicatat (`core/db.py:172-186`, `INDEX_FAILURES`).
- **D:** registri tidak punya atribut `business_key`; normalisasi kunci (huruf kecil, buang tanda baca) bukan fungsi bersama.
- **P:** tidak ada tes yang membuktikan indeks benar-benar **menolak** duplikat; tidak ada laporan duplikat sebelum indeks dibuat.

### AM-9 · Identitas orang ganda `users` vs `employees` (E-24, E-25, E-52)
- **D:** dua agregat orang tanpa kunci wajib penghubung; cuti/penggajian memakai `employee_id` yang kadang `user.id`.
- **P:** tidak masuk D1–D10 (lihat AM-5) → belum ada rencana.

### AM-10 · Tes tidak lewat produsen, tanpa tes balapan/peran, seed rusak (E-02, E-06, E-72, E-73)
- **T:** fixture sesuai asumsi konsumen; seed demo rusak (E-73) sehingga tes "live" tak bisa dipercaya → tidak dimasukkan CI.
- **D/P:** CI daftar putih manual (`ci.yml:46-52`); 34 berkas live di luar CI; suite regresi Sep-2026 yang **sudah offline** (mongomock) tidak dipanggil CI (R1-02). Ini satu rantai dengan AM-12.

---

## 5. Akar baru AM-11 … AM-15

### Diagram Ishikawa (ringkas)

```
 METODE (proses)                 MESIN (platform)                 MATERIAL (data/skema)
 - DoD = UI + jalur bahagia      - Mongo standalone, 0 transaksi  - 98,7% dict tangan, 0 $jsonSchema
 - perbaikan per ID temuan       - retryWrites tak berlaku        - uang float, tanggal string campur
 - PR raksasa (753 berkas)       - 1 proses, scheduler in-proc    - 268 literal status vs 24 enum
 - tanpa ADR                     - backup di VPS yang sama        - kunci bisnis tak dinormalisasi
            \                              |                               /
             \_____________________________|______________________________/
                                           |
                     DATA UANG/LEGAL TIDAK KONSISTEN & TAK TERDETEKSI
              _____________________________|______________________________
             /                             |                              \
 MANUSIA/ORGANISASI              PENGUKURAN                       LINGKUNGAN/WARISAN
 - reviewer non-insinyur         - CI tanpa tes domain uang       - 1.083 berkas Emergent sekaligus
 - agen AI tanpa memori aturan   - 0 tes balapan jalur uang       - guardrail era Emergent tak dimuat
 - keputusan pajak tanpa pemilik - health = ping; tanpa alarm     - seed demo rusak
                                 - rekonsiliasi tak terjadwal
```

### AM-11 · (Proses) Aturan integritas data hanya prosa, tidak dimuat dan tidak ditegakkan mesin
- **Bukti:** aturan CAS/idempotensi/no-swallow ada di `memory/ENGINEERING_GUARDRAILS.md:370-379`; `CLAUDE.md` tidak merujuk berkas itu (grep "GUARDRAIL"/"memory/" kosong) dan bagian "Cek sebelum selesai" (`CLAUDE.md:46-51`) hanya tiga audit UI. Dokumentasi Claude Code: berkas lain hanya ikut dimuat bila diimpor `@path` dari CLAUDE.md [S32].
- **Kontras:** aturan yang ditegakkan (registri koleksi, ratchet lintas domain, `ux_audit --strict`) → kepatuhan ~100%. Aturan prosa (CAS) → 34% di era Claude.
- **Akibat:** setiap fitur baru mengulang AM-1/AM-2/AM-5; audit berulang menemukan kelas yang sama.

### AM-12 · (Proses/pengukuran) Gerbang otomatis tidak mencakup domain uang
- **Bukti:** `ci.yml:8` "Tes integrasi lain … belum di CI"; `ci.yml:46-52` daftar putih 33 berkas; 34 berkas live di luar CI; `tests/audit_regression/` (32 tes, mongomock) tidak dipanggil CI (`r1/regresi_basi.json`); skrip `scripts/verify_data_integrity.py`, `audit_data_integrity.py`, `idor_ownership_probe.py`, `rbac_endpoint_guard_audit.py`, `e2e_write_flows.py` tidak terjadwal/CI; probe audit (zip Sep, scratchpad Des) tidak dikonversi menjadi tes.
- **Akibat:** regresi uang hanya terlihat saat audit manual; seed rusak membuat tes live dianggap "berisik" → makin tidak dijalankan.

### AM-13 · (Desain/arsitektur) Keputusan arsitektur tanpa ADR — topologi warisan dipertahankan secara default
- **Bukti:** `docker-compose.yml:9` `image: mongo:7` tanpa replSet; `core/db.py:31` `retryWrites=True` (tak berlaku di standalone [S3]); PLAN INV-01 menunda transaksi (`memory/PLAN.md:74`); Phase 2 l.390 merekomendasikan transaksi/outbox; tidak ada folder ADR; migrasi storage `a7ef9b5` tanpa threat model (E-01); migrasi data saat boot tanpa buku migrasi (`services/data_migrations.py:9-21` mengubah `journal_entries`).
- **Akibat:** setiap modul menciptakan kompensasi manual sendiri; tidak ada PITR; keputusan yang "sementara" menjadi permanen.

### AM-14 · (Desain) Kontrol detektif, palsu, atau fail-open menggantikan kontrol preventif-bawaan
- **Bukti:** `Idempotency-Key` dikirim agen (`services/ai/agent/executor.py:73-74`) tetapi tidak ada kode server yang membacanya; `retryWrites` tak berlaku; `INDEX_FAILURES` hanya di-log (`core/db.py:172-186,512-514`); health = `ping` (`services/metrics_service.py:112-127`); lingkup fail-open (`core/security.py:205-210`); normalisasi nomor invoice hanya di AI Auditor (`auditor.py:64-88`) bukan di jalur tulis (`procurement_service.py:396-399`); kegagalan audit_log di-log lalu lanjut (`core/audit.py:33-36`).
- **Akibat:** tim (dan agen) merasa terlindungi; deteksi datang belakangan atau tidak sama sekali.

### AM-15 · (Organisasi) Pengembangan oleh agen AI dalam PR raksasa dengan DoD jalur-bahagia dan pembingkaian per gejala
- **Bukti:** PR#1 `0485d8a` 753 berkas (+62.159/−25.667, 88 commit); PR#3 `5ba3717` 202 berkas (+14.152, termasuk F3a–F3d); pemilik non-insinyur sebagai peninjau; commit "Fix P0/P1 audit findings…" (`4b9dba1`) memperbaiki per ID; DoD guardrail = "data + render"; keputusan pajak tanpa pemilik (AM-7).
- **Akibat:** peninjauan manusia tidak mungkin menangkap pola lintas berkas; tanpa gerbang mesin, kualitas data bergantung pada ingatan agen per sesi.

---

## 6. Temuan baru R1-xx

### R1-01 · Tinggi · Aturan integritas data (klaim atomik, idempotensi, larangan menelan error) hanya prosa di berkas yang tidak dimuat agen; kepatuhan era Claude 34%
- **Bukti:** `memory/ENGINEERING_GUARDRAILS.md:370-379`; `CLAUDE.md:46-51` (gerbang hanya UI), tidak ada rujukan ke guardrail; skrip `KERJA/r1/kuantifikasi.py` (hasil: era Claude 20 CAS / 38 tanpa; `eff5aa3` 9, `41c569d` 8, `98413a0` 4 transisi tanpa CAS pada 2026-12-11, 7 minggu setelah aturan `6e61e5a` 2026-10-24).
- **Verifikasi:** TK + ST (git blame)
- **Akibat:** setiap fitur keuangan baru menambah jalur bayar/setujui ganda (kelas E-10/E-12/E-31).
- **Akar masalah:** teknis: tidak ada helper klaim → desain: aturan tidak di-encode sebagai API/gerbang → proses: memori agen = CLAUDE.md, yang hanya berisi aturan UI (AM-11).
- **Standar:** pembaruan dokumen tunggal atomik/`findAndModify` [S11]; Optimistic Offline Lock [S17]; impor memori Claude Code `@path` [S32].
- **Kontrol ideal:** aturan data di CLAUDE.md (ringkas) + `@memory/ENGINEERING_GUARDRAILS.md` + gerbang G1/G2 yang gagal di CI.
- **Perbaikan konkret:** tambah bagian "Data — wajib" di CLAUDE.md dan `scripts/data_gates.py --strict` ke "Cek sebelum selesai"; **perbaikan data:** tidak ada (pencegahan).
- **Tes yang membuktikan perbaikan:** PR percobaan yang menambah `update_one({"id": x}, {"$set": {"status": "paid"}})` gagal di CI.
- **Terkait:** AM-1, AM-11, E-10, E-12, E-31, R1-02

### R1-02 · Tinggi · CI tidak menjalankan tes domain uang — termasuk suite regresi audit Sep-2026 yang sudah offline
- **Bukti:** `.github/workflows/ci.yml:8,46-52`; `tests/audit_regression/README.md` (mongomock, "TIDAK menyentuh DB nyata"), `tests/audit_regression/test_audit_fixes.py` (32 fungsi tes); `git show 1f5b1bd` (2026-11-25, agen mengubah path di suite tanpa memasukkannya ke CI); skrip `KERJA/r1/regresi_basi.py` (hasil: 72 rujukan impor, 0 hilang secara statis, `dipanggil_CI=false`). Status lulus saat ini **tidak diketahui** (suite tidak dijalankan sesuai aturan §11.3).
- **Verifikasi:** TK + ST
- **Akibat:** P0 Sep-2026 (jurnal payroll tak seimbang, AR parsial tak masuk GL, penyusutan hanya bulan pertama, e-Faktur membakar nomor) bisa kembali tanpa terdeteksi.
- **Akar masalah:** teknis: daftar putih manual → desain: tes live butuh server+seed rusak → proses: DoD tidak menuntut tes uang di CI (AM-12).
- **Standar:** praktik integrasi berkelanjutan (sekunder — praktik industri); SRE: kontrol harus otomatis & dapat ditindaklanjuti [S24].
- **Kontrol ideal:** CI menjalankan **semua** tes offline lewat glob/penanda (`-m "not live"`), berkas tes baru tanpa penanda = gagal.
- **Perbaikan konkret:** tambah `tests/audit_regression` ke job backend; konversi 34 tes live ke harness mongomock bertahap (urut: jurnal, periode, payment run, write-off, AR, procurement, approval, lingkup).
- **Tes yang membuktikan perbaikan:** job CI menampilkan 32 tes `audit_regression` lulus; menghapus satu perbaikan P0 membuat CI merah.
- **Terkait:** AM-10, AM-12, E-02, E-06, E-72, E-73

### R1-03 · Tinggi · Kepemilikan tulis tidak ditegakkan: 22/62 koleksi uang/legal ditulis di luar `owners`, dan mesin persetujuan menulis status 9 koleksi lewat `db[col]` dinamis yang tak terlihat ratchet
- **Bukti:** `services/_approval/runtime.py:28-38` (`_collection_for`), `:128`, `:204` (`update_one({"id": entity_id}, …)` tanpa status); `core/collections.py:60-66` (`TOOLING_PATHS`/`GENERIC_READERS`); `tests/test_collection_registry.py:60-80` (pemindai berbasis nama literal); skrip `KERJA/r1/penulis_vs_owner.py` (hasil: 22 koleksi, mis. `payment_requests`, `ar_invoices`, `budgets`, `employee_advances`, `purchase_orders` ← approval runtime; `journal_entries` ← `data_migrations`).
- **Verifikasi:** TK + ST
- **Akibat:** dua penulis status tanpa protokol → setujui/tolak/batal bersamaan meninggalkan status yang tidak sesuai efek sampingnya (E-12); ratchet "akses lintas domain hanya boleh berkurang" memberi rasa aman palsu.
- **Akar masalah:** teknis: akses koleksi dinamis → desain: status bukan milik agregat; mesin persetujuan generik memutasi langsung, bukan memanggil fungsi domain → proses: registri `owners` hanya metadata, tidak diuji terhadap penulis (AM-1, AM-5).
- **Standar:** konsistensi agregat/pemilik tunggal (DAMA-DMBOK, *data ownership* — sekunder [S23]); kontrol atomik dokumen tunggal [S11].
- **Kontrol ideal:** mesin persetujuan memanggil `domain.on_approved(entity_id, version)` milik domain; registri punya `writers` eksplisit (termasuk dinamis) dan tes menolak penulis tak terdaftar.
- **Perbaikan konkret:** callback domain + `claim_transition`; deklarasi `dynamic_writes={"_approval/runtime.py": [...]}` di registri; G6 (§12).
- **Tes yang membuktikan perbaikan:** `asyncio.gather(approve, reject)` pada `payment_requests` → tepat satu berhasil, status konsisten dengan efek samping.
- **Terkait:** AM-1, AM-5, E-12, E-31

### R1-04 · Sedang · `Idempotency-Key` dikirim agen AI tetapi tidak diproses server (kontrol palsu)
- **Bukti:** `services/ai/agent/executor.py:73-74`; grep seluruh backend: tidak ada middleware/handler yang membaca header ini (hanya komentar `services/_ar/receipt.py:85`).
- **Verifikasi:** TK
- **Akibat:** saat ini risiko terbatas (transport in-process, aksi AI diklaim CAS di `services/ai/agent/actions.py:103-140`), tetapi pengembang/peninjau menganggap POST uang aman diulang. Klien lain (WA bot, retry jaringan, klik ganda) tidak terlindungi.
- **Akar masalah:** teknis: header tanpa penyimpanan kunci → desain: idempotensi hanya di JE → proses: tidak ada tes "kirim dua kali, hasil sama" (AM-14).
- **Standar:** Stripe idempotent requests (kunci disimpan ≥24 jam, respons disimpan, parameter beda = error) [S13]; IETF draft Idempotency-Key [S14].
- **Kontrol ideal:** koleksi `idempotency_keys` unik `(actor_id, key)` berisi hash body + respons; retensi via registri.
- **Perbaikan konkret:** dependency FastAPI `idempotent()` pada route POST uang; **perbaikan data:** tidak ada.
- **Tes yang membuktikan perbaikan:** dua POST identik dengan kunci sama → satu dokumen, respons identik; body beda → 422.
- **Terkait:** AM-1, AM-14, E-09, E-11, E-14

### R1-05 · Tinggi · Topologi MongoDB standalone dipertahankan tanpa keputusan tertulis: 0 transaksi, `retryWrites` tak berlaku, tanpa change stream/PITR
- **Bukti:** `docker-compose.yml:9` (`image: mongo:7`, tanpa `--replSet`); `core/db.py:31` (`retryWrites=True`); `memory/PLAN.md:74` (INV-01 ditunda "butuh transaksi Mongo (replica set)"); `memory/AUDIT_2026-09-27_PHASE2.md` l.390; tidak ada ADR (find/grep kosong).
- **Verifikasi:** TK + ST
- **Akibat:** setiap alur multi-dokumen (GR+AP+JE, payment run+WHT+JE, payroll post) bisa berhenti setengah jalan; kompensasi manual (R1-10).
- **Akar masalah:** teknis: standalone → desain: tidak ada unit kerja/transaksi → organisasi: arsitektur warisan Emergent tidak pernah diputuskan ulang (AM-13).
- **Standar:** "standalone deployments do not support transactions" [S1]; transaksi [S2]; retryable writes tidak didukung di standalone [S3]; konversi standalone→replica set [S7]; change stream hanya replica set/sharded [S8].
- **Kontrol ideal:** replica set (mulai 1 node: transaksi + change stream + oplog; kemudian 3 node), write concern `majority` [S12], ADR yang mencatat alasan.
- **Perbaikan konkret:** ADR-0001 + `--replSet rs0` + `rs.initiate()` di compose/installer; uji `deploy-e2e.sh` di CI dengan replica set; **perbaikan data:** tidak ada.
- **Tes yang membuktikan perbaikan:** tes integrasi yang memaksa error di tengah `with session.start_transaction()` → tidak ada dokumen parsial.
- **Terkait:** AM-1, AM-13, E-66, R1-06, R1-10

### R1-06 · Tinggi · Backup harian disimpan 14 hari di VPS yang sama, tanpa salinan luar server dan tanpa pemulihan titik-waktu
- **Bukti:** `deploy/install.sh:479-497` (`mongodump --archive --gzip` 02:30 → `$BACKUP_DIR`, `find -mtime +14 -delete`; pesan "Salin juga ke luar server secara berkala" hanya himbauan).
- **Verifikasi:** TK
- **Akibat:** kehilangan VPS/disk/ransomware = kehilangan data produksi + semua backup; RPO hingga 24 jam; kesalahan yang baru ketahuan >14 hari tidak bisa dipulihkan. Kombinasi dengan E-05 (Data Management bisa menghapus semua) → catatan wajib simpan bisa hilang permanen.
- **Akar masalah:** teknis: dump harian lokal → desain: tanpa oplog (standalone) tidak ada PITR → proses: tidak ada RPO/RTO yang diputuskan dan latihan pemulihan di produksi (AM-13, AM-6).
- **Standar:** `mongodump --oplog` untuk snapshot konsisten/PITR (replica set) [S9]; kewajiban simpan dokumen 10 tahun: UU KUP ps. 28(11) [S27][S28], UU 8/1997 ps. 11 [S29] (perlu dikonfirmasi ke konsultan).
- **Kontrol ideal:** RPO ≤15 menit (oplog), salinan terenkripsi luar server (lokasi/region lain), retensi berjenjang (harian 30 hari, bulanan 12 bulan, tahunan 10 tahun), latihan pemulihan triwulanan.
- **Perbaikan konkret:** tahap backup off-site di `fnb-erp-backup` + checksum + alarm gagal; **perbaikan data:** tidak ada.
- **Tes yang membuktikan perbaikan:** latihan pulihkan dari salinan luar server ke server kosong, bandingkan jumlah dokumen & saldo neraca.
- **Terkait:** E-05, E-58, AM-6, AM-13

### R1-07 · Sedang · Indeks unik parsial merujuk literal status yang tak pernah ditulis; kegagalan pembuatan indeks hanya di-log
- **Bukti:** `core/db.py:399-404` (`status ∈ {in_progress, draft}`) vs penulis `services/_hr/service_charge.py:151,203-246` (`calculated/approved/posting/posted`); `core/db.py:172-186,512-514` (`INDEX_FAILURES` log); skrip `KERJA/r1/index_dekoratif.py` (hasil: 1 dekoratif, `payroll_cycles` berjendela pada `posting`).
- **Verifikasi:** TK + ST
- **Akibat:** service charge ganda per periode/outlet (E-13) meski "ada indeks unik".
- **Akar masalah:** teknis: literal disalin → desain: tidak ada enum tunggal yang dipakai kode **dan** indeks → proses: tidak ada tes bahwa indeks menolak duplikat (AM-5, AM-8).
- **Standar:** indeks parsial hanya menegakkan keunikan pada dokumen yang cocok filter [S10].
- **Kontrol ideal:** `partialFilterExpression` dibangun dari enum agregat; gerbang G5 membandingkan literal filter dengan literal yang ditulis.
- **Perbaikan konkret:** ganti filter → `status ∈ {calculated, approved, posting, posted}`; `INDEX_FAILURES` non-kosong → health merah; **perbaikan data:** laporan duplikat SC per (period, outlet) → putuskan yang sah sebelum indeks dibuat.
- **Tes yang membuktikan perbaikan:** dua `calculate_service_charge` paralel → satu `DuplicateKeyError` → 409.
- **Terkait:** E-13, E-25, AM-8

### R1-08 · Tinggi · 11 penangkap error menelan kegagalan posting/gl_mapping di 8 berkas; dokumen tetap tersimpan tanpa jurnal
- **Bukti:** skrip `KERJA/r1/telan_posting.py` (hasil: `fixed_asset_service.py:265` post_depreciation, `:361` dispose_asset, `:426` revalue_asset; `_ar/write_off.py:87`; `payment_service.py:443`; `_finance/payment_runs.py:466`; `tax_service.py:341`; `cashflow_service.py:99`; `smart_import/records.py:447,597`; `ai_finance/recon.py:329`).
- **Verifikasi:** TK + ST
- **Akibat:** subledger ≠ GL tanpa tanda (E-02 Kritis, E-06); laporan keuangan salah.
- **Akar masalah:** teknis: `except Exception: logger.warning` → desain: jurnal = efek samping opsional (tanpa transaksi) → proses: tes memakai COA buatan sendiri; tidak ada rekonsiliasi (AM-2).
- **Standar:** pembukuan berpasangan — setiap transaksi tercatat lengkap di buku besar; koreksi lewat jurnal (PSAK 208, dahulu 25 — penomoran [S26]); OWASP: kegagalan harus tercatat dan dapat ditindaklanjuti [S20].
- **Kontrol ideal:** gagal posting = transaksi batal (atau `gl_status="pending"` terlihat + job retry + alarm), tidak pernah diam.
- **Perbaikan konkret:** hapus `except` di 11 titik → raise; gerbang G2; **perbaikan data:** skrip temukan dokumen bersumber (aset, write-off, payment run) tanpa JE `(source_type, source_id)` → posting susulan di periode terbuka/jurnal koreksi.
- **Tes yang membuktikan perbaikan:** dengan seed COA asli, `post_depreciation` → JE ada atau 4xx; tidak ada entri penyusutan tanpa JE.
- **Terkait:** E-02, E-06, E-08, E-20, E-26, AM-2, R1-09, R1-13

### R1-09 · Sedang · Kode akun literal di luar pemetaan GL
- **Bukti:** `services/fixed_asset_service.py:45-53,338,343`; `models/fixed_asset.py` (15xx); `services/_ar/journal.py:34-35`; `services/tax_service.py:343`; `ai_journal_generator_service` (6101/1101) — `KERJA/r1/telan_posting.json` bagian literal.
- **Verifikasi:** TK
- **Akibat:** di COA pelanggan yang berbeda dari asumsi, posting gagal (lalu ditelan, R1-08) atau masuk akun salah.
- **Akar masalah:** desain: `gl_mapping` tidak menjadi satu-satunya sumber akun → proses: tidak ada larangan mesin (AM-2, AM-5).
- **Standar:** ISO 8000-8 kualitas semantik (makna kode konsisten) [S22].
- **Kontrol ideal:** semua akun lewat `gl_mapping.resolve(key)` dengan kunci terdaftar; kunci hilang = error konfigurasi yang terlihat di layar GL Mapping.
- **Perbaikan konkret:** kunci `fixed_asset.depreciation_expense/accumulated/gain/loss`, `tax.pph21_payable…`; G3; **perbaikan data:** pemetaan sekali dari kode lama.
- **Tes yang membuktikan perbaikan:** grep/AST G3 = 0; tes posting dengan COA berkode berbeda.
- **Terkait:** E-02, E-08, R1-08

### R1-10 · Sedang · Kompensasi manual (hapus dokumen + void JE) dipakai sebagai pengganti transaksi; koreksi bukan jurnal pembalik
- **Bukti:** `services/procurement_service.py:587-591` (hapus GR/movement/AP + soft-void JE); `services/_finance/payment_runs.py:435-441` (void JE saat WHT gagal).
- **Verifikasi:** TK
- **Akibat:** bila kompensasi sendiri gagal → data setengah; jejak koreksi tidak mengikuti praktik akuntansi (void menghapus efek, bukan membalik).
- **Akar masalah:** teknis: tanpa transaksi → desain: ledger tidak append-only → organisasi: tanpa ADR (AM-13, AM-6).
- **Standar:** transaksi multi-dokumen [S2]; outbox [S15][S16]; koreksi via jurnal (PSAK 208 [S26]; praktik jurnal pembalik — sekunder).
- **Kontrol ideal:** transaksi (abort = tidak ada jejak) untuk kegagalan teknis; jurnal pembalik bertanggal untuk koreksi bisnis.
- **Perbaikan konkret:** bungkus alur di `session.with_transaction`; ganti void → `reverse_journal`; **perbaikan data:** laporan JE `void` yang dokumennya hilang.
- **Tes yang membuktikan perbaikan:** suntik error setelah insert GR → tidak ada GR/AP/JE.
- **Terkait:** E-66, R1-05

### R1-11 · Sedang · Normalisasi kunci bisnis ada di jalur detektif (AI Auditor) tetapi tidak di jalur preventif
- **Bukti:** `services/ai_audit/auditor.py:64-88` (`re.sub(r"[^a-z0-9]","",lower())`) vs `services/procurement_service.py:396-399` (`strip()` eksak).
- **Verifikasi:** TK
- **Akibat:** "INV-001" dan "inv 001" lolos dua kali (E-15), lalu baru ditandai sebagai anomali.
- **Akar masalah:** desain: kontrol dibangun sebagai fitur AI baru, bukan memperbaiki jalur tulis (AK5) → proses: tidak ada aturan "setiap pemeriksaan detektif harus punya padanan preventif atau alasan" (AM-14, AM-8).
- **Standar:** ISO 8000-8 kualitas sintaktik [S22].
- **Kontrol ideal:** fungsi bersama `normalize_doc_no()` dipakai saat tulis + field `invoice_no_norm` + indeks unik `(supplier_id, invoice_no_norm)`.
- **Perbaikan konkret:** seperti di atas; **perbaikan data:** backfill `invoice_no_norm`, laporan duplikat → keputusan finance → indeks.
- **Tes yang membuktikan perbaikan:** dua invoice berbeda format → 409.
- **Terkait:** E-15, E-39, AM-8, AM-14

### R1-12 · Sedang · Lingkup outlet bersifat opt-in per handler dan fail-open bila `outlet_id` kosong
- **Bukti:** `core/security.py:205-210`; 31+36 panggilan helper di 26 berkas; `KERJA/r1/route_lingkup.py` (91% route tulis berizin tanpa helper terdeteksi; heuristik, route tingkat Group menggelembungkan angka).
- **Verifikasi:** TK + ST (eksploitasi konkret = cakupan R3/R6)
- **Akibat:** penulisan lintas outlet (E-16) bergantung pada ingatan pengembang.
- **Akar masalah:** desain: lingkup bukan properti deklaratif route/repositori; default izinkan (AM-4, AM-14).
- **Standar:** OWASP ASVS — kontrol akses ditegakkan di sisi server, default menolak (sekunder untuk rujukan bab; rincian di R3).
- **Kontrol ideal:** deklarasi `scope=` per route + fail-closed untuk koleksi bertenant.
- **Perbaikan konkret:** G8; ubah `not outlet_id` → error untuk koleksi bertenant; **perbaikan data:** laporan dokumen bertenant tanpa `outlet_id`.
- **Tes yang membuktikan perbaikan:** tes dua-lingkup terparametrisasi atas semua route tulis bertenant.
- **Terkait:** E-16, E-42, E-53, AM-4

### R1-13 · Tinggi · Tidak ada rekonsiliasi terjadwal (neraca saldo, subledger↔GL) dan tidak ada alarm ke pemilik; health hanya `ping`
- **Bukti:** `services/_scheduler/jobs.py` (17 job, tidak ada rekonsiliasi TB/AR/AP/stok↔GL); `services/metrics_service.py:112-127` (`ping`); `services/ai_audit/auditor.py:393` (11 cek, tanpa TB); `core/logging_config.py` (stdout JSON + buffer DB 200).
- **Verifikasi:** TK
- **Akibat:** E-02 (aset tetap tidak di GL) dan E-06 dapat bertahan berbulan-bulan tanpa ada yang tahu; metodologi §7.10 (di mana log, alarm rekonsiliasi merah, siapa ditugasi) belum terjawab.
- **Akar masalah:** desain: observabilitas berorientasi teknis (proses hidup), bukan gejala bisnis → proses: tidak ada pemilik alarm (AM-14).
- **Standar:** SRE — pantau gejala, alarm harus dapat ditindaklanjuti dan punya penerima [S24]; OWASP Logging [S20].
- **Kontrol ideal:** job harian: TB seimbang per periode, AR/AP/stok/aset subledger = saldo akun kontrol, dokumen bersumber tanpa JE = 0; hasil → Anomaly Feed + WA/email ke peran Finance Lead; `/health` merah bila rekonsiliasi gagal atau `INDEX_FAILURES` ≠ 0.
- **Perbaikan konkret:** `services/_scheduler` job `ledger_reconciliation` via fungsi pemilik domain; **perbaikan data:** jalankan sekali untuk baseline.
- **Tes yang membuktikan perbaikan:** suntik dokumen aset tanpa JE → job menghasilkan anomali + notifikasi.
- **Terkait:** E-35, E-37, E-02, R1-08

### R1-14 · Sedang · Uang dihitung sebagai float di hampir semua jalur; presisi desimal hanya di gerbang JE
- **Bukti:** `services/_journal/_common.py:64-70` (`_to_sen` Decimal HALF_UP) vs 715 `float(` dan 344 `round(…,2)`; field uang di `models/` float 72 vs int/Decimal 4; Decimal128 0.
- **Verifikasi:** ST (grep)
- **Akibat:** selisih pembulatan subledger vs GL; uang tersimpan sebagai string (E-61); netting penyesuaian (E-22).
- **Akar masalah:** desain: tidak ada tipe `Money` → proses: tidak ada aturan/gerbang (AM-5).
- **Standar:** MongoDB *Model Monetary Data*: Decimal128 atau faktor skala integer [S6].
- **Kontrol ideal:** integer rupiah (atau sen) int64 untuk semua field uang baru; validator `$jsonSchema` `bsonType: long/int`.
- **Perbaikan konkret:** tipe `Money` + field `*_sen` dual-write (§11 Fase 5); **perbaikan data:** backfill + laporan selisih.
- **Tes yang membuktikan perbaikan:** property test: Σ baris = total untuk 10⁴ kombinasi diskon/pajak.
- **Terkait:** E-22, E-61, AM-5

### R1-15 · Sedang · Helper waktu lokal tumbuh dari 35 (Sep, "diterima sebagai utang teknis") menjadi 66 berkas
- **Bukti:** `memory/PLAN.md:243` (DUP-04 diterima); grep @ e89753d: 66 berkas helper `_now`-sejenis, 31 `[:10]`, 12 `date.today()`, 10 `datetime.now()` naif; `core/clock.py` hanya dipakai 36 berkas.
- **Verifikasi:** ST
- **Akibat:** transaksi 00:00–07:00 WIB tercatat di tanggal UTC sebelumnya (E-60); format campur (E-59).
- **Akar masalah:** desain: P4 (helper stempel tulis) belum dibuat → proses: "utang teknis" tanpa ratchet tumbuh 89% (AM-5, AM-11).
- **Standar:** RFC 3339 (offset wajib) [S18], RFC 9557 (zona) [S19].
- **Kontrol ideal:** simpan instan UTC (`datetime` BSON) + `business_date` (Asia/Jakarta) eksplisit; hanya `core.clock`.
- **Perbaikan konkret:** G4 ratchet (baseline 66 → 0); **perbaikan data:** migrasi string tanggal → BSON date + `business_date` (§11).
- **Tes yang membuktikan perbaikan:** freeze-time 23:30 UTC (06:30 WIB) → `business_date` = hari WIB.
- **Terkait:** E-59, E-60, AM-5

### R1-16 · Sedang · Payload dict masih menjadi pola route tulis baru
- **Bukti:** `KERJA/r1/route_body.py` (220/303 route ber-body = dict/Any); route F3a cash-bank memakai dict.
- **Verifikasi:** ST
- **Akibat:** field tak dikenal/tipe salah tersimpan (E-46–48, E-63).
- **Akar masalah:** desain: model tidak wajib → proses: tanpa gerbang (AM-3).
- **Standar:** validasi skema DB [S4][S5]; ISO 8000-8 sintaktik [S22].
- **Kontrol ideal:** model Pydantic `extra="forbid"` untuk route uang/legal + validator DB.
- **Perbaikan konkret:** G9 ratchet (baseline 220).
- **Tes yang membuktikan perbaikan:** body dengan field asing → 422.
- **Terkait:** AM-3

### R1-17 · Tinggi · Keputusan pajak "menunggu konsultan" sejak Sep 2026 tanpa pemilik/tenggat, sementara keluaran pajak yang diragukan tetap aktif
- **Bukti:** `memory/PLAN.md:124-125,171,255`; `services/hr_constants.py:87-100`.
- **Verifikasi:** TK + ST
- **Akibat:** pemotongan PPh 21 bulanan diduga tidak sesuai TER (E-03 Kritis); e-Faktur/DPP (E-19) — perlu dikonfirmasi ke konsultan.
- **Akar masalah:** teknis: tarif di kode → desain: tanpa tabel aturan berlaku-tanggal → organisasi: tidak ada pemilik kepatuhan (AM-7, AM-15).
- **Standar:** PP 58/2023 & PMK 168/2023 (TER) [S31] — perlu dikonfirmasi ke konsultan.
- **Kontrol ideal:** RACI kepatuhan (pemilik + tenggat), keluaran yang belum dikonfirmasi diberi label "draf — belum diverifikasi" atau dimatikan.
- **Perbaikan konkret:** `tax_rules` berlaku-tanggal; bendera fitur per keluaran pajak; **perbaikan data:** hitung ulang periode 2024+ setelah keputusan.
- **Tes yang membuktikan perbaikan:** tes tabel kasus TER resmi (kategori A/B/C) dari dokumen DJP.
- **Terkait:** E-03, E-17, E-19, AM-7

### R1-18 · Rendah · Migrasi data saat boot tanpa buku migrasi/versi
- **Bukti:** `services/data_migrations.py:9-21` (`unify_journal_schema` `update_many` atas `journal_entries` setiap boot, idempoten).
- **Verifikasi:** TK
- **Akibat:** tidak ada catatan kapan/berapa dokumen buku besar diubah; sulit diaudit.
- **Akar masalah:** desain: tanpa koleksi `schema_migrations` (AM-13).
- **Standar:** jejak audit perubahan data legal (UU 8/1997 [S29]; OWASP Logging [S20]).
- **Kontrol ideal:** `schema_migrations(id, started, finished, counts)`; migrasi atas ledger hanya lewat jurnal koreksi atau dengan catatan.
- **Perbaikan konkret:** ledger migrasi + laporan jumlah dokumen terubah.
- **Tes yang membuktikan perbaikan:** boot dua kali → satu entri migrasi, hitungan 0 kedua kalinya.
- **Terkait:** AM-6, AM-13

### R1-19 · Sedang · Perubahan dikirim sebagai PR raksasa dengan DoD jalur-bahagia, ditinjau non-insinyur
- **Bukti:** `git show --stat 0485d8a` (753 berkas, +62.159/−25.667, 88 commit), `5ba3717` (202 berkas, +14.152); `memory/ENGINEERING_GUARDRAILS.md` DoD "data + render"; `4b9dba1` "Fix P0/P1 audit findings…" (per ID).
- **Verifikasi:** ST
- **Akibat:** pola lintas berkas tidak mungkin ditangkap peninjau manusia; kualitas bergantung pada ingatan agen.
- **Akar masalah:** organisasi: pengembangan oleh agen tanpa batas ukuran & gerbang data (AM-15).
- **Standar:** sekunder — praktik industri (perubahan kecil, review otomatis); kontrol agen via memori/hook [S32].
- **Kontrol ideal:** PR jalur uang ≤ ±50 berkas/±2.000 baris atau wajib dipecah; ringkasan otomatis gerbang data di deskripsi PR.
- **Perbaikan konkret:** G14 (peringatan ukuran), template PR berisi "kelas risiko data yang disentuh".
- **Tes yang membuktikan perbaikan:** CI menandai PR besar yang menyentuh `services/_finance/**` tanpa label "dipecah/disetujui".
- **Terkait:** AM-15, R1-01

---

## 7. Riset standar — apa kata standar & implikasinya

| ID | Topik | Isi kunci (parafrase) | Implikasi untuk ERP ini | Jenis |
|---|---|---|---|---|
| S1 | Transaksi — pertimbangan produksi | Transaksi butuh replica set/sharded; standalone tidak mendukung | 0 transaksi bukan kelalaian kode semata — platform tidak memungkinkan | Primer |
| S2 | Transaksi multi-dokumen | ACID lintas dokumen/koleksi dalam sesi | Alur GR+AP+JE, payroll, payment run | Primer |
| S3 | Retryable writes | Tidak didukung di standalone | `retryWrites=True` = kontrol palsu | Primer |
| S4/S5 | Validasi skema: level & aksi | `validationLevel: moderate` tidak memeriksa dokumen lama yang tidak valid; `validationAction: warn` mencatat, `error` menolak | Jalur migrasi aman: warn → laporan → backfill → error | Primer |
| S6 | Model data moneter | Decimal128 atau faktor skala integer | Ganti float | Primer |
| S7 | Konversi standalone → replica set | Prosedur resmi (restart dengan `--replSet`, `rs.initiate`) | Jeda layanan singkat | Primer |
| S8 | Change streams | Hanya replica set/sharded | Outbox/rekonsiliasi berbasis event baru mungkin setelah S7 | Primer |
| S9 | mongodump (`--oplog`) | Snapshot konsisten titik-waktu memakai oplog | PITR perlu replica set | Primer |
| S10 | Indeks parsial | Keunikan hanya pada dokumen yang cocok filter | Menjelaskan E-13 | Primer |
| S11 | Atomisitas tulis | Operasi satu dokumen atomik; `findAndModify` untuk klaim | Dasar `claim_transition` | Primer |
| S12 | Write concern | `majority` untuk ketahanan | Target setelah 3 node | Primer |
| S13 | Stripe idempotent requests | Kunci klien, respons disimpan, kunci dipangkas ≥24 jam, parameter beda = error | Desain `idempotency_keys` | Primer (vendor) |
| S14 | IETF `Idempotency-Key` header | Draft standar (draft-09, aktif) | Format header | Primer (draft) |
| S15/S16 | Transactional outbox | Tulis event di transaksi yang sama, relay terpisah | Efek samping (WA, email, AI, notifikasi) | Pola; S15 sekunder, S16 panduan vendor |
| S17 | Optimistic Offline Lock | Cek versi saat commit | Field `version` | Sekunder (katalog pola) |
| S18/S19 | RFC 3339 / RFC 9557 | Timestamp dengan offset; ekstensi zona | Instan UTC + zona bisnis | Primer |
| S20/S21 | OWASP Logging / CWE-532 | Jangan mencatat rahasia; kegagalan harus tercatat | E-04, R1-08 | Primer |
| S22 | ISO 8000-8 | Kualitas data sintaktik, semantik, pragmatik | Kamus konsep, normalisasi | Primer (abstrak) |
| S23 | DAMA-DMBOK | Kepemilikan/penatalayanan data | Registri `owners` ditegakkan | Sekunder — perlu dikonfirmasi |
| S24 | Google SRE — monitoring | Pantau gejala; alarm dapat ditindaklanjuti | Rekonsiliasi + alarm | Primer |
| S25/S26 | IAS 2 / penomoran PSAK (202, 208, 216, 115) | FIFO/rata-rata tertimbang, LIFO dilarang; penyusutan sistematis; koreksi kesalahan | Satu metode valuasi per kelompok; penyusutan wajib masuk GL | Primer |
| S27/S28 | UU 28/2007 KUP (+HPP) ps. 28(11) | Simpan pembukuan/dokumen 10 tahun | Retensi/legal hold, backup | Primer — perlu dikonfirmasi ke konsultan |
| S29 | UU 8/1997 Dokumen Perusahaan ps. 11 | Simpan 10 tahun | idem | Primer |
| S30 | UU 27/2022 PDP | Kewajiban pengendali; notifikasi kegagalan pelindungan 3×24 jam | Klasifikasi data pribadi, audit_log | Primer |
| S31 | PP 58/2023 (TER) | Tarif efektif rata-rata PPh 21 mulai 2024 (PMK 168/2023) | E-03 | Artikel DJP; teks resmi perlu dikonfirmasi |
| S32 | Claude Code memory | CLAUDE.md dapat mengimpor berkas `@path`; dimuat saat sesi mulai | Guardrail harus diimpor agar berlaku bagi agen | Primer |

---

## 8. Matriks kesenjangan (standar → kondisi → gap → risiko → target)

| # | Area | Standar | Kondisi @ e89753d (bukti) | Gap | Risiko | Terkait | Target 12 bulan |
|---|---|---|---|---|---|---|---|
| 1 | Atomisitas | S1, S2, S15 | standalone (`docker-compose.yml:9`); 0 transaksi; kompensasi manual (`procurement_service.py:587-591`, `payment_runs.py:435-441`) | Tidak ada unit kerja | Data setengah jadi | E-66, R1-05, R1-10 | Replica set; transaksi di semua alur uang multi-dokumen; outbox efek samping |
| 2 | Retry | S3 | `core/db.py:31` | Kontrol palsu | Salah kaprah | R1-05 | Retry aktif (replica set) + idempotensi |
| 3 | Konkurensi | S11, S17 | 25,7% transisi CAS; 0 versi; `runtime.py:128,204`; `cash_bank_service.py:246` | 74% transisi uang tanpa klaim | Bayar/setujui ganda | E-10–E-12, E-31, R1-01, R1-03 | 100% transisi uang lewat `claim_transition` (G1 = 0) |
| 4 | Idempotensi | S13, S14 | Hanya JE; header diabaikan (`executor.py:73-74`) | Tanpa penyimpanan kunci | Duplikasi saat retry | E-09, E-11, E-14, R1-04 | `idempotency_keys` di semua POST uang |
| 5 | Keunikan | S10 | 18/62 unik bisnis; dekoratif (`core/db.py:399-404`); gagal indeks di-log | Kunci bisnis di app | Duplikat | E-13, E-15, E-25, E-39, R1-07, R1-11 | `business_key` di registri, 100% koleksi uang; gagal indeks = health merah |
| 6 | Skema | S4, S5, S22 | 0 `$jsonSchema`; 98,7% dict; 220 route dict | Tanpa kontrak | Tipe/satuan salah | E-07, E-59, E-61, R1-16 | Validator `error` di koleksi uang; model wajib di route uang |
| 7 | Uang | S6 | float; Decimal hanya `_common.py:64-70` | Representasi | Selisih bulat | E-22, E-61, R1-14 | Integer sen di ledger & subledger |
| 8 | Waktu | S18, S19 | 66 helper lokal; 31 `[:10]` | Banyak definisi | Tanggal salah | E-59, E-60, R1-15 | Hanya `core.clock`; instan UTC + `business_date` |
| 9 | Buku besar | S25, S26 | 11 penelan (`telan_posting.json`); literal akun; void/hapus | Posting opsional | GL ≠ subledger | E-02, E-06, E-08, R1-08–R1-10 | Posting = syarat commit; koreksi = pembalik; append-only |
| 10 | Rekonsiliasi/observabilitas | S24, S20 | ping saja (`metrics_service.py:112-127`); 17 job tanpa rekonsiliasi | Tak terdeteksi | Kesalahan berbulan-bulan | E-35, E-37, R1-13 | Rekonsiliasi harian + alarm ber-pemilik |
| 11 | Lingkup tulis | ASVS (R3) | fail-open (`security.py:205-210`); opt-in | Default izinkan | Tulis lintas outlet | E-16, R1-12 | Deklarasi lingkup per route, fail-closed |
| 12 | Jejak audit | S20, S21, S30 | `admin.py:149`; `audit.py:33-36` | Tanpa redaksi/append-only | Bocor hash; jejak hilang | E-04, E-05, E-56, E-57 | Redaksi berdasarkan klasifikasi; audit append-only |
| 13 | Retensi | S27–S29 | DM hapus semua; arsip tak terdaftar | Tanpa legal hold | Catatan wajib hilang | E-05, E-58 | `legal_hold` di registri; DM menolak hapus |
| 14 | Backup/DR | S9, S27 | `install.sh:479-497` 14 hari, server sama | Tanpa off-site/PITR | Kehilangan total | R1-06 | Off-site terenkripsi, PITR, latihan triwulanan |
| 15 | Pajak | S31 | `hr_constants.py:87-100`; PLAN "menunggu" | Tanpa pemilik/tabel | Potongan salah | E-03, E-19, R1-17 | Tabel aturan berlaku-tanggal + RACI |
| 16 | Proses/CI | S24 (sekunder: praktik CI) | `ci.yml:8,46-52`; suite regresi tak di CI; 0 ADR | Domain uang tanpa gerbang | Regresi | R1-02, R1-05 | Glob semua tes offline; ADR |
| 17 | Kontrol agen AI | S32 | `CLAUDE.md:46-51`; guardrail tak diimpor | Aturan tak dimuat/ditegakkan | Pola berulang | R1-01, R1-19 | CLAUDE.md data + gerbang G1–G15 |

---

## 9. Kematangan 0–4

**Definisi tingkat:**
- **0 — Tidak ada:** tidak ada kontrol; hasil bergantung keberuntungan.
- **1 — Ad hoc:** ada di sebagian tempat, tergantung pengembang; tidak diukur.
- **2 — Didefinisikan:** pola resmi tertulis & tersedia, dipakai sebagian besar kode baru; belum ditegakkan mesin.
- **3 — Ditegakkan:** DB constraint/gerbang CI/ratchet; pelanggaran baru gagal; baseline menurun terukur.
- **4 — Terukur & teruji:** dipantau di produksi dengan alarm ber-pemilik; dibuktikan uji balapan/pemulihan/latihan berkala.

| Area | Sekarang | Alasan singkat | Target 12 bln | Syarat mencapai target |
|---|---|---|---|---|
| Skema/validasi | 1 | 0 `$jsonSchema`, 98,7% dict; `schema_diagnose` hanya membaca | 3 | Validator `error` koleksi uang; G9 |
| Keunikan | 2 | `id`/`doc_no` unik global, JE `(source_type,source_id)`; 29% kunci bisnis | 3 | `business_key` registri + dedup + indeks |
| Idempotensi | 1 | Hanya JE | 3 | `idempotency_keys` + outbox konsumen idempoten |
| Konkurensi | 1 | 25,7% CAS, 0 versi | 3 | `claim_transition` + G1 = 0 + tes balapan |
| Transaksi/atomisitas | 0 | Standalone, 0 transaksi | 3 | Replica set + transaksi alur uang |
| Buku besar | 2 | `_post_journal` seimbang, sen integer, kunci periode | 3 | Posting = syarat commit; pembalik; G2/G3 |
| Waktu | 1 | `core.clock` ada, 66 helper lokal | 3 | G4 = 0; `business_date` |
| Uang | 1 | float; Decimal di gerbang JE saja | 2 | Integer sen di ledger/subledger (sisanya bertahap) |
| Lingkup/tenancy | 1 | Baca terlingkup; tulis opt-in & fail-open | 3 | G8 + fail-closed |
| Retensi | 2 | Registri `retention=` + job | 3 | `legal_hold` + larangan hapus |
| Jejak audit | 1 | Ada, tanpa redaksi, tidak append-only | 3 | Redaksi + append-only + cakupan semua tulis uang |
| Backup/pemulihan | 2 | Dump harian BSON, restore diuji di CI e2e | 3 | Off-site + PITR + latihan |
| Observabilitas (§7.10) | 1 | Log JSON, ping | 3 | Rekonsiliasi + alarm + runbook |
| Proses/CI | 1 | CI ada (UI + 33 offline); sub-bagian registri = 3 | 3 | Glob tes, regresi audit, ADR |
| Kontrol agen AI | 1 | Gerbang UI kuat; data tidak | 3 | CLAUDE.md data + gerbang + batas PR |
| **Rata-rata** | **1,2** | | **2,9** | |

---

## 10. Arsitektur target lapisan data

```
 HTTP route (Pydantic extra=forbid, scope= dideklarasikan, Idempotency-Key)
        │
        ▼
 Layanan perintah per domain (pemilik agregat; satu-satunya penulis status)
        │  memanggil
        ▼
 core/write.py  (gerbang tulis tunggal)
   - stempel: created_at/updated_at (UTC instan), business_date (Asia/Jakarta), created_by/updated_by
   - assert lingkup (fail-closed untuk koleksi bertenant)
   - claim_transition(col, id, from_states, to_state, expected_version) → findOneAndUpdate
   - idempotent(actor, key, body_hash) → simpan respons
   - audit_event(redaksi berdasarkan klasifikasi field di registri)
        │  dalam satu sesi transaksi (replica set)
        ▼
 Repositori per agregat ──► koleksi dengan $jsonSchema + indeks unik bisnis (dari registri)
        │
        ├─► Buku besar append-only (JE; koreksi = jurnal pembalik; periode tertutup = tolak)
        └─► outbox_events (dalam transaksi yang sama) ──► dispatcher (job) ──► WA/email/AI/notifikasi
                                                         (konsumen idempoten, retry, dead-letter)
 Job harian rekonsiliasi (TB, AR/AP/stok/aset ↔ GL, dokumen tanpa JE) ──► Anomaly Feed + alarm ke pemilik
 Registri (core/collections.py): owners/writers, business_key, money_fields, field_classes, legal_hold, retention
```

Prinsip:
1. **Satu agregat, satu penulis status** (mesin persetujuan memanggil callback domain).
2. **Posting GL adalah bagian dari commit**, bukan efek samping.
3. **Preventif dulu, detektif sebagai jaring kedua** — setiap pemeriksaan AI Auditor punya padanan preventif atau alasan tertulis.
4. **Metadata di registri, ditegakkan tes** (bukan prosa).
5. **Keputusan arsitektur via ADR** (`docs/adr/NNNN-*.md`).

---

## 11. Strategi migrasi aman (urutan dependensi)

| Fase | Isi | Prasyarat | Kriteria selesai | Rollback |
|---|---|---|---|---|
| 0 · Fondasi (2–3 mgg) | ADR-0001 topologi; CLAUDE.md bagian data + `@memory/ENGINEERING_GUARDRAILS.md`; CI: `tests/audit_regression` + glob tes offline; gerbang G1–G9 sebagai **ratchet** (baseline hari ini, tidak boleh naik) | — | CI merah bila pelanggaran baru | Tidak perlu (tanpa data) |
| 1 · Replica set | Backup penuh + uji pulihkan; restart Mongo `--replSet rs0`, `rs.initiate()` (1 node); backup `--oplog` + salinan luar server | Fase 0; KP-R1-01, KP-R1-02 | Transaksi uji berjalan; backup off-site harian terverifikasi | Kembali ke standalone dari backup (data sama) |
| 2 · Gerbang tulis | `core/write.py` (stempel, `claim_transition`, `idempotent`, audit redaksi); migrasi transisi uang berurutan risiko: approval runtime → cash_bank → credit_note → payment_requests → urgent purchase/petty cash → voucher → AR/AP | Fase 0 | G1 baseline turun ke 0 di koleksi uang; tes balapan per transisi | Per fungsi (perubahan lokal) |
| 3 · Skema & keunikan | Validator `validationAction: warn` + `validationLevel: moderate` di koleksi uang → laporan `schema_diagnose` → backfill → **dedup dengan keputusan pemilik** → indeks unik bisnis (gagal indeks = health merah) → `validationAction: error` | Fase 2 (tulisan baru sudah patuh) | 0 dokumen invalid; indeks dibuat tanpa `INDEX_FAILURES` | Matikan validator (`warn`) |
| 4 · Transaksi & outbox | Alur multi-dokumen dalam `with_transaction`; posting GL di dalamnya; void → pembalik; `outbox_events` + dispatcher | Fase 1, 2 | Tidak ada kompensasi manual; dokumen bersumber tanpa JE = 0 | Bendera fitur per alur |
| 5 · Uang & waktu | Field `*_sen` (int64) dual-write → backfill → baca baru dengan fallback → hentikan tulis lama; tanggal string → BSON date + `business_date` | Fase 3 | Laporan selisih = 0 | Baca field lama (masih ditulis selama dual-write) |
| 6 · Observabilitas & DR | Job rekonsiliasi harian + alarm; `/health` mencakup rekonsiliasi & indeks; latihan pulihkan triwulanan; replica set 3 node + `w: majority` | Fase 1, 4 | Alarm uji sampai ke pemilik; RTO/RPO terukur | — |

**Aturan urutan yang tidak boleh dilanggar:**
1. **Dedup sebelum indeks unik** — `ensure_indexes` hanya mencatat kegagalan (`core/db.py:172-186`), jadi indeks di atas data kotor akan **diam-diam tidak ada**.
2. **Gerbang tulis sebelum validator `error`** — kalau tidak, tulisan lama akan mulai gagal di produksi.
3. **Replica set sebelum transaksi/outbox/change stream/PITR** [S1][S8][S9].
4. **Enum tunggal sebelum indeks parsial** (R1-07).
5. **Keputusan pajak & retensi (legal) sebelum menghapus/merombak data historis**.

---

## 12. Gerbang CI / ratchet agar tidak "menambal per gejala"

| ID | Gerbang | Apa yang dicek | Baseline @ e89753d | Menutup |
|---|---|---|---|---|
| G1 | Transisi status | AST: `update_*`/`find_one_and_update` yang men-`$set` `status`/`*_status` harus punya field itu di filter atau lewat `claim_transition` | 127 situs (171−44) | AM-1 |
| G2 | Penelan posting | `except Exception` tanpa `raise` dalam fungsi yang memanggil `_post_journal`/`post_*`/`record_withholding`/`gl_mapping` | 11 | AM-2 |
| G3 | Literal akun | String 4-digit yang dikirim ke `by_code`/`code=`/`coa_code` di luar seed & `gl_mapping` | ±15 (fixed asset, AR, pajak, AI journal) | AM-2 |
| G4 | Waktu | `def _now`, `datetime.now(`, `date.today(`, `[:10]` atas timestamp di luar `core/clock.py` | 66 berkas | AM-5 |
| G5 | Indeks parsial vs literal | Literal di `partialFilterExpression` harus ⊆ literal yang ditulis/enum (`r1/index_dekoratif.py`) | 1 | AM-8 |
| G6 | Penulis terdaftar | Semua tulis (termasuk `db[col]` dinamis yang dideklarasikan) harus dari `owners/writers` registri | 22 koleksi | AM-1, AM-5 |
| G7 | Kunci bisnis | Koleksi uang/legal wajib `business_key=` (atau `None` + alasan) dan indeksnya ada | 44 | AM-8 |
| G8 | Kebijakan lingkup route | Tiap route tulis mendeklarasikan `scope=`; tes enumerasi | 335 izin (heuristik) | AM-4 |
| G9 | Body model | Route tulis domain uang/legal wajib model Pydantic | 220 dict | AM-3 |
| G10 | Cakupan tes CI | Semua tes offline dijalankan (glob/penanda), termasuk `tests/audit_regression`; berkas tes tanpa penanda = gagal | 33 dijalankan, 15 regresi + 34 live di luar | AM-10, AM-12 |
| G11 | Tes balapan | Setiap pemanggilan `claim_transition` pada koleksi uang punya tes `asyncio.gather` (templat) | 0 | AM-1 |
| G12 | Idempotensi | Route POST uang memakai dependency `idempotent()` | 0 | AM-1 |
| G13 | ADR | Perubahan `docker-compose.yml`, `core/db.py`, `deploy/**`, `core/security.py` wajib menyentuh `docs/adr/` | 0 ADR | AM-13 |
| G14 | Ukuran PR | Peringatan bila PR menyentuh `services/_finance|_ar|_journal|procurement|payroll` > ±50 berkas/±2.000 baris | — | AM-15 |
| G15 | CLAUDE.md | "Cek sebelum selesai" menambah `python3 scripts/data_gates.py --strict` (G1–G9) | tidak ada | AM-11 |

Prinsip ratchet: baseline disimpan di JSON (seperti `tests/collection_access_baseline.json`), **hanya boleh turun**; perbaikan
satu gejala otomatis menurunkan baseline, dan kode baru tidak bisa menambah pelanggaran. Ini mengubah "tambal per gejala" menjadi
"penutupan kelas".

---

## 13. Keputusan pemilik baru (usulan KP-R1)

| ID | Keputusan | Pilihan & rekomendasi | Dampak bila ditunda |
|---|---|---|---|
| KP-R1-01 | Migrasi MongoDB ke replica set | Rekomendasi: 1 node sekarang (jeda ±5–15 menit, di luar jam operasional), 3 node dalam 6–12 bulan | Transaksi/PITR tidak mungkin; AM-1 tetap |
| KP-R1-02 | Backup luar server & retensi | Lokasi (penyedia penyimpanan objek/region lain), enkripsi, jenjang 30 hari/12 bulan/10 tahun; RPO/RTO target | Kehilangan total saat insiden server |
| KP-R1-03 | Legal hold & Data Management | Koleksi wajib simpan (JE, faktur, payroll, pajak) tidak bisa dihapus dari UI | Pelanggaran kewajiban simpan (perlu dikonfirmasi ke konsultan) |
| KP-R1-04 | Penanggung jawab kepatuhan pajak | Nama + tenggat; keluaran pajak yang belum diverifikasi diberi label/dinonaktifkan | E-03/E-19 terus berjalan |
| KP-R1-05 | Aturan kerja agen AI | PR jalur uang dibatasi ukuran; wajib lolos G1–G15; ADR untuk keputusan arsitektur | Pola berulang di tiap fitur |
| KP-R1-06 | Representasi uang | Integer rupiah/sen (rekomendasi: sen int64, selaras `_to_sen`) vs Decimal128 | Selisih pembulatan |
| KP-R1-07 | Pemilik alarm rekonsiliasi | Peran penerima (mis. Finance Lead) + SLA tindak lanjut | Kesalahan tak terdeteksi |
| KP-R1-08 | D11 identitas orang & D12–D18 kamus nilai | Masukkan ke P5 | AM-5/AM-9 tidak punya rencana |

---

## 14. Yang diperiksa dan ternyata baik / terbantah / positif palsu

- **Baik:** klaim aksi AI memakai CAS `find_one_and_update({"id", "status": "pending"})` (`services/ai/agent/actions.py:103-140`).
- **Baik:** registri koleksi + mode ketat di tes + ratchet lintas domain efektif (0 koleksi tak terdaftar) — bukti bahwa gerbang mesin berhasil di repo ini.
- **Baik:** gerbang JE `_post_journal` menghitung dalam sen integer dengan `Decimal` HALF_UP (`services/_journal/_common.py:64-70`) dan idempoten per `(source_type, source_id)`.
- **Baik:** `id`/`doc_no` unik global (`core/db.py`), backup/pulihkan BSON lossless diuji di CI e2e, job retensi terpusat.
- **Baik:** `core/clock.py` sudah menyediakan helper tanggal bisnis yang benar — masalahnya adopsi, bukan ketiadaan.
- **Positif palsu heuristik `rmw_efek.py`:** `number_series.next_doc_no` (`$inc` atomik); transfer kirim/terima inventori (putaran 1: sudah aman balapan); `_ar/receipt.record_receipt` (B-E1d putaran 1: pelunasan penuh terlindungi — sisa risiko hanya parsial, DG); `ap_settlement.apply_gr_payment` (`$inc` bersyarat FIN-07, kemungkinan terlindungi).
- **Batas `route_lingkup.py`:** route tingkat Group sengaja tanpa outlet, dan lingkup yang dicek di fungsi lain tidak terlihat → angka 91% adalah batas atas.
- **`core/audit.py`:** kegagalan tulis audit **dicatat** (`logger.exception`), tidak sepenuhnya diam — masalahnya tulis bisnis tetap lanjut tanpa jejak audit, bukan "tanpa log".
- **`tests/audit_regression`:** secara statis semua rujukan impor masih ada (0 hilang) — suite kemungkinan besar masih dapat dijalankan; status lulus belum diverifikasi (DG).

---

## 15. Daftar sumber (URL)

**Primer**
- [S1] MongoDB — Production Considerations (Transactions): https://www.mongodb.com/docs/manual/core/transactions-production-consideration/
- [S2] MongoDB — Transactions: https://www.mongodb.com/docs/manual/core/transactions/
- [S3] MongoDB — Retryable Writes: https://www.mongodb.com/docs/manual/core/retryable-writes/
- [S4] MongoDB — Specify Validation Level: https://www.mongodb.com/docs/manual/core/schema-validation/specify-validation-level/
- [S5] MongoDB — Choose How to Handle Invalid Documents: https://www.mongodb.com/docs/manual/core/schema-validation/handle-invalid-documents/
- [S6] MongoDB — Model Monetary Data: https://www.mongodb.com/docs/manual/tutorial/model-monetary-data/
- [S7] MongoDB — Convert a Standalone to a Replica Set: https://www.mongodb.com/docs/manual/tutorial/convert-standalone-to-replica-set/
- [S8] MongoDB — Change Streams: https://www.mongodb.com/docs/manual/changeStreams/
- [S9] MongoDB — mongodump: https://www.mongodb.com/docs/database-tools/mongodump/
- [S10] MongoDB — Partial Indexes: https://www.mongodb.com/docs/manual/core/index-partial/
- [S11] MongoDB — Atomicity and Transactions (write operations): https://www.mongodb.com/docs/manual/core/write-operations-atomicity/
- [S12] MongoDB — Write Concern: https://www.mongodb.com/docs/manual/reference/write-concern/
- [S13] Stripe — Idempotent requests: https://docs.stripe.com/api/idempotent_requests
- [S14] IETF — The Idempotency-Key HTTP Header Field (draft): https://datatracker.ietf.org/doc/draft-ietf-httpapi-idempotency-key-header/
- [S16] AWS Prescriptive Guidance — Transactional outbox: https://docs.aws.amazon.com/prescriptive-guidance/latest/cloud-design-patterns/transactional-outbox.html
- [S18] RFC 3339: https://www.rfc-editor.org/rfc/rfc3339
- [S19] RFC 9557: https://www.rfc-editor.org/rfc/rfc9557
- [S20] OWASP Logging Cheat Sheet: https://cheatsheetseries.owasp.org/cheatsheets/Logging_Cheat_Sheet.html
- [S21] CWE-532: https://cwe.mitre.org/data/definitions/532.html
- [S22] ISO 8000-8:2015: https://www.iso.org/standard/60805.html
- [S24] Google SRE Book — Monitoring Distributed Systems: https://sre.google/sre-book/monitoring-distributed-systems/
- [S25] IFRS — IAS 2 Inventories: https://www.ifrs.org/issued-standards/list-of-standards/ias-2-inventories/
- [S26] IAI — Perubahan Penomoran PSAK/ISAK: https://web.iaiglobal.or.id/assets/files/file_publikasi/Perubahan_Penomoran_PSAK_ISAK_dalam_SAK_Indonesia.pdf
- [S27] UU 28/2007 (KUP) — JDIH Kemenkeu: https://jdih.kemenkeu.go.id/fullText/2007/28TAHUN2007UU.htm
- [S28] UU KUP stdtd UU HPP — DJP: https://www.pajak.go.id/sites/default/files/2021-11/SDSN%20UU%20KUP%20stdtd%20UU%20HPP.pdf
- [S29] UU 8/1997 Dokumen Perusahaan — JDIH BPK: https://peraturan.bpk.go.id/Details/45929/uu-no-8-tahun-1997
- [S30] UU 27/2022 PDP — JDIH Komdigi: https://jdih.komdigi.go.id/produk_hukum/view/id/832/t/undangundang%2Bnomor%2B27%2Btahun%2B2022
- [S32] Claude Code — Memory (CLAUDE.md, impor `@path`): https://code.claude.com/docs/en/memory

**Sekunder — perlu dikonfirmasi**
- [S15] microservices.io — Transactional Outbox (katalog pola): https://microservices.io/patterns/data/transactional-outbox.html
- [S17] Martin Fowler — Optimistic Offline Lock (PoEAA): https://martinfowler.com/eaaCatalog/optimisticOfflineLock.html
- [S23] DAMA International — DMBOK: https://www.dama.org/cpages/body-of-knowledge
- [S31] DJP — artikel "Mengulik PP 58/2023 TER" (teks PP/PMK resmi perlu dikonfirmasi): https://pajak.go.id/id/artikel/mengulik-pp-582023-ter-dan-perhitungan-pph-yang-lebih-simpel
- Praktik "jurnal pembalik sebagai satu-satunya koreksi" dan "PR kecil + gerbang otomatis": praktik industri, tanpa rujukan primer tunggal dalam riset ini.

Catatan: pengambilan langsung halaman `www.mongodb.com` diblokir proxy lingkungan audit; isi S1–S12 dikonfirmasi lewat cuplikan hasil pencarian halaman resmi tersebut.

---

## Lampiran A — Skrip & keluaran (`KERJA/r1/`, semuanya baca-saja terhadap repo)

| Skrip | Keluaran | Isi |
|---|---|---|
| `kuantifikasi.py` | `kuantifikasi.json` | dict tangan, transisi/CAS, RMW, literal status, penulis field kritis, unik bisnis, lingkup, arkeologi blame per era/commit |
| `rmw_efek.py` | `rmw_efek.json` | klasifikasi 113 RMW uang/legal per efek samping & klaim |
| `telan_posting.py` | `telan_posting.json` | `except` tanpa raise; 11 penelan posting; literal akun |
| `penulis_vs_owner.py` | `penulis_vs_owner.json` | penulis di luar `owners` registri (22/62) |
| `route_body.py` | `route_body.json` | route tulis: model vs dict |
| `route_lingkup.py` | `route_lingkup.json` | route tulis tanpa helper lingkup/pemilik (heuristik) |
| `index_dekoratif.py` | `index_dekoratif.json` | indeks parsial vs literal status yang ditulis |
| `regresi_basi.py` | `regresi_basi.json` | suite `tests/audit_regression`: rujukan impor (statis), status CI |

Angka grep (waktu/uang/ADR) diperoleh dengan `grep -rn` atas `backend/services`, `backend/routers`, `backend/models`, `backend/core` @ e89753d
(pola: `def _now`, `datetime.now(`, `date.today(`, `\[:10\]`, `float(`, `round(`, `Decimal128`, `find docs -iname "*adr*"`).
