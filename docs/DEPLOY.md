# Deploy FnB Group ERP ke server sendiri

Insiden di produksi (server mati, pulihkan data, secret bocor, biaya AI, rollback, disk penuh, HTTPS): **`docs/RUNBOOK.md`**.

Aplikasi tidak lagi bergantung pada platform Emergent. Deploy standar memakai **Docker Compose** di satu server
Linux (VPS) dengan tiga container:

```
browser ──HTTPS──▶ web (Caddy)
                     ├─ /            → build React (statis)
                     ├─ /api/*                          ─┐
                     └─ /uploads/aurora-erpfnb/public/* ─┴─▶ backend (FastAPI :8001) ──▶ mongo (MongoDB 7, replica set 1 node rs0)
```

(`/uploads/...` lain dijawab 404 oleh Caddy — lampiran privat tidak pernah tersaji statis; lihat §4b.)

**Kenapa frontend dan `/api` harus satu domain?** Backend menolak aksi simpan (POST/PATCH/DELETE) dari origin
lain (cek CSRF same-origin → `403 CSRF_ORIGIN_MISMATCH`) dan cookie login bersifat `Secure`/`SameSite`.
Karena itu frontend dibangun dengan `REACT_APP_BACKEND_URL` kosong dan Caddy meneruskan `/api` ke backend di
domain yang sama. Caddy juga mengambil sertifikat HTTPS (Let's Encrypt) secara otomatis.

Berkas yang terlibat: `docker-compose.yml`, `deploy/backend.Dockerfile`, `deploy/web.Dockerfile`,
`deploy/Caddyfile`, `deploy/env.production.example`.

## Cara cepat: satu perintah di VPS baru

Di VPS Ubuntu 22.04/24.04 atau Debian 12/13 (arahkan dulu A record domain ke IP VPS). **VPS sudah dipakai
project lain?** Jalankan dulu `deploy/check-vps.sh` (hanya membaca) — lihat §6a.

```bash
curl -fsSL https://raw.githubusercontent.com/pandeyoga/ERPFNB/main/deploy/install.sh -o install.sh
sudo bash install.sh
```

Script menanyakan domain, jenis data (kosong + Super Admin / data demo / pulihkan arsip lama), email admin dan
`ANTHROPIC_API_KEY` (opsional), lalu mengerjakan semua langkah di bawah secara otomatis: swap bila RAM < 4 GB,
Docker + Compose, kode di `/opt/fnb-erp`, `.env` dengan secret acak, build & jalan (MongoDB sebagai replica set
→ transaksi, §4a), HTTPS otomatis, isi database, backup harian database + upload ke `/var/backups/fnb-erp` (harian 14 · mingguan 8 · bulanan 6;
`.env` tidak ikut, §5). Password Super Admin dibuat acak, ditampilkan sekali dan disimpan di `/root/fnb-erp-admin.txt`
— ganti setelah login lalu hapus berkas itu.

- **Update:** `sudo bash /opt/fnb-erp/deploy/install.sh` (tarik kode terbaru, build ulang; `.env` & data tetap).
  Instalasi lama yang MongoDB-nya masih standalone di-upgrade sekali ke replica set — jadwalkan di luar jam
  operasional (§4a).
- **Tanpa pertanyaan:** `sudo bash install.sh --domain erp.contoh.com --email owner@contoh.com --yes`
- **Pindah dari server lama:** `sudo bash install.sh --data restore --restore-file /root/erp.archive.gz`
  (arsip dari `mongodump --archive --gzip`; isi kunci `.app_secret` lama saat ditanya agar API key integrasi terbaca
  dan akun ber-2FA tetap bisa login).
- Opsi lengkap: `bash install.sh --help`. Script ini diuji ujung-ke-ujung di CI (instal, update, backup → pulihkan, demo,
  upgrade MongoDB standalone berisi data → replica set).

Bagian berikut menjelaskan langkah manual yang sama, untuk yang ingin memasang sendiri.

## 1. Prasyarat

| Kebutuhan | Catatan |
|---|---|
| Server Linux | Minimal 2 vCPU, **4 GB RAM** (build frontend butuh ±3 GB), disk 20 GB+ |
| Docker Engine + plugin Compose | `docker compose version` harus jalan |
| Domain | A record (mis. `erp.contoh.com`) mengarah ke IP server |
| Port 80 dan 443 terbuka | Dipakai Caddy untuk HTTPS otomatis |

## 2. Deploy pertama

```bash
git clone https://github.com/pandeyoga/ERPFNB.git
cd ERPFNB
cp deploy/env.production.example .env
```

Isi `.env` — minimal empat nilai ini:

| Variabel | Isi |
|---|---|
| `SITE_ADDRESS` | Domain, mis. `erp.contoh.com` |
| `CORS_ORIGINS` | `https://erp.contoh.com` |
| `JWT_SECRET` | `python3 -c "import secrets; print(secrets.token_urlsafe(48))"` |
| `SECRETS_ENCRYPTION_KEY` | `python3 -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"` atau `openssl rand -base64 32 \| tr '+/' '-_'` |

`SECRETS_ENCRYPTION_KEY` mengenkripsi API key yang disimpan lewat Admin → Integrations. **Simpan salinannya di
tempat aman** — bila berganti, key integrasi harus diisi ulang **dan semua akun ber-2FA tidak bisa login** (kode autentikator
maupun kode pemulihan ditolak) sampai kunci lama dikembalikan atau 2FA-nya direset (`docs/RUNBOOK.md` §3). Bila hilang sama
sekali, backend menolak start.

Lalu jalankan:

```bash
docker compose up -d --build
docker compose ps          # tunggu backend "healthy"
```

Buka `https://erp.contoh.com`. Sertifikat HTTPS dibuat otomatis pada akses pertama (butuh DNS sudah mengarah
ke server dan port 80/443 terbuka).

## 3. Isi data

Database baru masih kosong. Pilih salah satu:

### A. Pindahkan database lama (bila sudah ada data asli)

Dari database lama, buat arsip:

```bash
mongodump --uri "mongodb://<host-lama>:27017/<db-lama>" --archive=erp.archive.gz --gzip
```

Pulihkan ke server baru (ganti `<db-lama>` dengan nama database lama; `fnb_erp` = `DB_NAME` di `.env`):

```bash
docker compose exec -T mongo mongorestore --archive --gzip --nsFrom '<db-lama>.*' --nsTo 'fnb_erp.*' < erp.archive.gz
docker compose restart backend
```

API key integrasi di database lama terenkripsi dengan kunci server lama. Di deployment Emergent kunci itu ada di
berkas `/app/.app_secret`; bila masih bisa diakses, isi nilainya sebagai `SECRETS_ENCRYPTION_KEY`. Bila tidak,
isi ulang key di Admin → Integrations dan reset 2FA akun yang memakainya (`docs/RUNBOOK.md` §3).

Upload lama (foto, struk, PDF) ikut dipindah dengan menyalin isi folder upload lama ke volume `uploads`:

```bash
docker compose cp ./uploads-lama/. backend:/data/uploads/
docker compose exec -u root backend chown -R erp:erp /data/uploads
```

### B. Database kosong untuk pemakaian sungguhan

```bash
docker compose exec backend python -m seed.seed_production --email owner@perusahaan.com --name "Nama" --company "PT …"
```

Membuat peran bawaan, COA standar F&B, kode pajak, metode bayar, penomoran dokumen, GL mapping dan satu Super Admin
(password acak dicetak sekali) — tanpa data demo. Brand, toko, item, supplier & saldo awal diisi lewat aplikasi atau
Impor Cerdas. Aman dijalankan ulang (dilewati bila sudah ada pengguna).

### C. Data demo (uji coba)

```bash
docker compose exec backend bash -c "cd /srv/erp && bash scripts/seed_reset.sh"
```

Tekan Enter untuk konfirmasi. **Script ini men-drop seluruh database `DB_NAME`** (lalu membuat ulang index) dan
menolak database yang berisi pengguna non-demo kecuali `SEED_RESET_FORCE=1` — jangan jalankan pada data asli. Akun demo memakai password publik bawaan seed (daftar akun di `docs/LOCAL_SETUP.md` §8) — di server yang bisa
diakses publik segera ganti: tiap akun mendapat password acak **berbeda** (dicetak sekali; installer mode demo
menyimpannya di berkas kredensial root):

```bash
docker compose exec backend python -m seed.seed_production --reset-all-passwords
```

## 4. Update aplikasi

```bash
git pull
docker compose up -d --build
```

Data aman di volume Docker (`mongo_data`, `uploads`, `secrets`, `backups`, `caddy_data`). Jangan jalankan
`docker compose down -v` — opsi `-v` menghapus volume beserta datanya. Update pertama dari versi sebelum Desember 2026
mengubah MongoDB menjadi replica set — ikuti §4a (backup dulu, di luar jam operasional).

## 4a. MongoDB replica set & transaksi

MongoDB berjalan sebagai **replica set 1 node `rs0`** (keputusan pemilik; audit data 2026-12-12 L-20/L-19). Hanya
replica set yang mendukung **transaksi multi-dokumen**: alur yang menulis beberapa dokumen sekaligus tersimpan utuh atau
tidak sama sekali — juga bila server mati di tengah jalan. Contoh pertama: posting Goods Receipt (jurnal + GR + mutasi
stok + hutang + status PO). Replica set juga mengaktifkan `retryWrites` dan oplog (backup konsisten titik-waktu, §5).

| Bagian | Isi |
|---|---|
| `docker-compose.yml` | `mongod --replSet rs0 --bind_ip_all`. Healthcheck menjalankan `rs.initiate` **sekali** bila belum pernah (anggota `mongo:27017`; idempoten, data lama ikut terpakai) dan baru "sehat" bila node ini PRIMARY; backend start setelah itu. `stop_grace_period: 60s` agar mongod berhenti bersih. |
| `MONGO_URL` backend | `mongodb://mongo:27017/?directConnection=true` (lihat alasan di bawah). |
| Aplikasi | `backend/core/tx.py` (`run_in_transaction` / `transaction()`); di standalone (instalasi lama, Mongo lokal pengembang) otomatis **fallback** tanpa transaksi + satu peringatan di log. |
| Cek | `/api/health` → `"db_transactions": true, "db_replica_set": "rs0"`; `sudo bash deploy/check-vps.sh` → bagian "MongoDB ERP" (status anggota + jendela oplog). |
| Disk | oplog (koleksi `local.oplog.rs`) default ±5 % disk kosong saat dibuat (min ±1 GB, maks 50 GB) di volume `mongo_data`. |

**Kenapa `directConnection=true`, bukan `replicaSet=rs0`?** Dengan 1 node tidak ada failover yang bisa dimanfaatkan
driver. `directConnection` membuat backend selalu menyambung ke `mongo:27017` tanpa bergantung pada nama host yang
tercatat di konfigurasi replica set, dan URL yang sama tetap jalan bila MongoDB dikembalikan ke standalone (rollback —
transaksi otomatis fallback). Saat kelak menjadi 3 node, ganti ke `replicaSet=rs0` + daftar anggota.

### Upgrade instalasi lama (standalone → replica set)

Sekali saja, otomatis saat update dengan `install.sh`:

1. Jadwalkan **di luar jam operasional**. Jeda layanan biasanya 1–5 menit (backup + restart MongoDB + backend);
   sediakan 5–15 menit. Pastikan disk kosong cukup untuk backup penuh + oplog (±1 GB).
2. `sudo bash /opt/fnb-erp/deploy/install.sh`. Script membangun image baru dulu (aplikasi lama masih melayani), lalu
   bila MongoDB masih standalone: konfirmasi → **backend dihentikan** → backup penuh ke
   `/var/backups/fnb-erp/pre-replset-<waktu>.archive.gz` (gagal = berhenti, tidak ada yang diubah, backend jalan lagi) →
   container mongo dibuat ulang dengan `--replSet rs0` (data tetap di volume `mongo_data`) → healthcheck menjalankan
   `rs.initiate` → backend start. Akhir: "MongoDB replica set rs0 aktif … Upgrade ke replica set selesai — data tetap".
   Sesudah lompatan beberapa versi, backend menyesuaikan data lama dulu sebelum menjawab. Script menunggu sampai 30 menit dan
   menulis "Masih menyiapkan data"; biarkan berjalan. Bila backend mati karena galat, script berhenti dan menampilkan log-nya.
3. Cek: `curl -s https://erp.contoh.com/api/health` → `"db_transactions": true`; login & buka beberapa transaksi.

Tanpa `install.sh` (deploy manual §2/§4):

```bash
docker compose stop backend
docker compose exec -T mongo mongodump --archive --gzip --db fnb_erp > pre-replset.archive.gz   # titik rollback
git pull && docker compose up -d --build        # mongo dibuat ulang dengan --replSet; healthcheck → rs.initiate
docker compose exec mongo mongosh --quiet --eval 'rs.status().members.map(m => m.name + " " + m.stateStr)'
# → [ 'mongo:27017 PRIMARY' ]
```

**Rollback**

- *Kembali ke versi sebelumnya* (masalah di aplikasi): `git checkout <commit sebelumnya> && docker compose up -d --build`.
  mongod versi lama berjalan tanpa `--replSet` di data yang sama — MongoDB mencatat peringatan "started without
  --replSet" lalu berjalan sebagai standalone; data tetap. (Naik lagi nanti cukup update biasa; konfigurasi replica set
  yang sudah ada dipakai ulang.)
- *Data bermasalah setelah upgrade*: pulihkan backup pra-upgrade —
  `docker compose stop backend`, lalu
  `docker compose exec -T mongo mongorestore --archive --gzip --drop < /var/backups/fnb-erp/pre-replset-<waktu>.archive.gz`,
  lalu `docker compose start backend`. Tulisan setelah backup itu hilang — karena itu backend dihentikan saat upgrade.
- *mongo tetap "unhealthy" / `install.sh` berhenti di `docker compose up`*: `docker compose logs mongo` dan
  `docker compose exec mongo mongosh --eval 'rs.status()'`. Data tidak berubah oleh langkah ini; setelah penyebab
  diperbaiki jalankan ulang `install.sh`, atau rollback seperti di atas.

**Untuk pengembang** — pola pemakaian ada di docstring `backend/core/tx.py`: tulisan multi-dokumen di dalam
`run_in_transaction(fn)` (diulang utuh bila `TransientTransactionError`), sesi tidak perlu diteruskan manual (koleksi dari
`get_db()` menyuntikkan `session=`), kunci `stock_lock` diambil sebelum transaksi, efek samping di luar MongoDB
(notifikasi, AI, hook best-effort) setelah commit, tanpa `asyncio.gather` operasi DB di dalam transaksi. Kompensasi lama
tetap ada untuk mode fallback (`if not tx_active()`). Mongo lokal pengembang boleh standalone (fallback); untuk menguji
transaksi: `mongod --replSet rs0` lalu `mongosh --eval 'rs.initiate()'`.

## 4b. Penyimpanan berkas (upload)

Berkas disimpan di `UPLOAD_DIR` (`STORAGE_BACKEND=local`, volume `uploads` → `/data/uploads`) atau bucket S3
(`STORAGE_BACKEND=s3`). Folder ini **tidak disajikan statis** (audit data 2026-12-12, P0-1 / S-01 / S-05):

| Jenis | Lokasi | Disajikan lewat | Akses |
|---|---|---|---|
| Lampiran privat (struk, bukti setor, rekening koran, bukti bayar, lampiran dokumen) | `aurora-erpfnb/private/<kategori>/<yyyy-mm>/…` | `GET /api/uploads/{id}` | login + pengunggah / super / izin domain entitas sumber; lampiran yang dihapus → 404 |
| File hasil Asisten AI (ekspor/laporan) | `aurora-erpfnb/private/ai/…` | `GET /api/ai/agent/files/{id}` | hanya pemilik; yang dihapus → 404 |
| Gambar publik (menu, CMS, loyalty) & PDF menu | `aurora-erpfnb/public/<folder>/…` | `GET /api/files/…` (alias lama `/uploads/aurora-erpfnb/public/…`) | publik, hanya bila tercatat aktif di koleksi `files` |

- Unggahan publik hanya JPG/PNG/WEBP/GIF (dan PDF untuk menu PDF). Tipe & ekstensi ditentukan dari **isi berkas**
  (magic bytes + Pillow), bukan nama berkas/`Content-Type` dari peramban; SVG/HTML ditolak (`core/file_safety.py`).
- Saat disajikan, tipe dideteksi ulang dari isi: gambar/PDF tampil `inline`, selain itu selalu diunduh
  (`Content-Disposition: attachment`), dengan `X-Content-Type-Options: nosniff` dan CSP `sandbox`.
- Respons API tidak pernah memuat `storage_path`. Daftar `/api/uploads/list` hanya berisi lampiran yang boleh diakses
  pemanggil.
- Jalankan di belakang proxy lain (nginx, tanpa Docker)? Teruskan `/api/*` dan (opsional)
  `/uploads/aurora-erpfnb/public/*` saja — **jangan** sajikan folder upload langsung dari web server.
- Upload lama yang disalin ke volume (§3A) tetap terbaca lewat API; berkas di luar `aurora-erpfnb/public/` tidak lagi
  bisa dibuka lewat URL `/uploads/...`.

## 4c. Update dengan perbaikan audit data P0 (Desember 2026)

Update ini (audit data 2026-12-12, `docs/audit/2026-12-12-audit-data-lanjutan.md`) mengubah beberapa perilaku yang
perlu dicek sekali setelah `install.sh`/`docker compose up -d --build`:

1. **Replica set** — otomatis (§4a). Sediakan jendela 5–15 menit di luar jam operasional.
2. **Telegram** — `TELEGRAM_WEBHOOK_SECRET` kini **wajib** bila bot Telegram dipakai; tanpa itu webhook selalu 403.
   Isi di `.env` (lihat `deploy/env.production.example`), lalu daftarkan ulang webhook dengan secret yang sama.
3. **Reverse proxy** — hanya `/api/*` dan `/uploads/aurora-erpfnb/public/*` yang diteruskan ke backend (§4b). Proxy
   sendiri (nginx dsb.) yang dulu menyajikan folder upload langsung harus diubah.
4. **Index unik baru** (mencegah dobel bayar/posting): `sc_period_outlet_live_unique`,
   `inc_scheme_period_outlet_live_unique`, `payroll_period_outlet_live_unique`, `payroll_employee_period_unique`,
   `pc_ref_unique`, `cv_source_live_unique`, `dep_asset_period_unique`, `gr_vendor_invoice_norm_unique`,
   `ap_vendor_invoice_norm_unique`. Data lama yang sudah kembar **tidak** menggagalkan startup — index itu dilewati dan
   log backend memuat `ensure_indexes: N index gagal dibuat`. Cek setelah update:
   `docker compose logs backend | grep -i "index gagal"`. Bila ada: jalankan diagnosa (§5a) dan
   `backend/scripts/audit_impact.py` (baca-saja) untuk melihat dokumen kembar, bereskan (batalkan salah satu), lalu
   restart backend agar index dibuat.
5. **Satuan tarif PPh potong** — item template Payment Run memakai **persen** (2 = 2 %); data lama dimigrasi otomatis
   saat startup (nilai lama disimpan di `*_legacy`). Payment yang sudah dibayar tidak diubah.
6. **Ekspor SPT PPh 21 dibekukan** (409 `SPT_PPH21_FROZEN`) sampai perhitungan TER selesai — jangan lapor dari ERP dulu.
7. **COA & Pemetaan Akun** — akun standar yang belum ada ditambahkan otomatis saat startup; cek Finance → Pemetaan Akun
   bahwa semua kunci terisi. Posting yang butuh akun belum dipetakan ditolak dengan pesan jelas
   (409 `GL_MAPPING_MISSING`) sebelum ada data yang berubah.
8. **Lingkup outlet lebih ketat** — pengguna back-office yang memegang semua toko perlu `outlet_ids` berisi semua
   outlet aktif (atau `*`). Outlet baru → tambahkan ke daftar pengguna grup, kalau tidak dokumen tanpa outlet/toko baru
   tidak terlihat olehnya.

## 4d. Update dengan perbaikan audit data P1 gelombang 1

Semua migrasi berjalan otomatis & idempoten saat backend start. Setelah update, cek sekali:

1. **Semua pengguna login ulang satu kali** — token akses kini 15 menit (`JWT_ACCESS_MINUTES`) dengan refresh otomatis;
   logout, ganti/reset password, dan menonaktifkan pengguna mencabut semua sesinya.
2. **Kunci enkripsi wajib ada** — bila database berisi rahasia terenkripsi tetapi `SECRETS_ENCRYPTION_KEY` / volume
   `secrets` (`.app_secret`) hilang, backend **menolak start** (dulu diam-diam membuat kunci baru dan rahasia lama hilang).
   Simpan salinan kunci itu terpisah dari backup (§5).
3. **Profil Pajak** — Finance › Tax & Compliance › PPN: pilih PKP atau non-PKP (+ NPWP/NITKU bila PKP). Sebelum diisi,
   e-Faktur ditolak 409 `TAX_PROFILE_MISSING`; entitas non-PKP tidak bisa memungut PPN di invoice. Format Coretax, kode,
   dan pembulatan **perlu diverifikasi konsultan pajak** sebelum dipakai lapor.
4. **DP reservasi** dicatat sebagai kewajiban (akun 2170 `customer_deposit`, dibuat otomatis). Pastikan metode bayar
   `DPRSV` (tipe deposit) ada di Master › Metode Bayar.
5. **Persediaan** — buku persediaan dimigrasi ke valuasi rata-rata bergerak (`inventory_cost_balances`) dan kosakata
   `movement_type` baru; selisih nilai lama terlihat di `backend/scripts/audit_impact.py` (E-21).
6. **Periode** — bulan tak terdaftar yang lebih lama dari periode tertutup terakhir otomatis dianggap tertutup; tutup
   buku harus berurutan; buka ulang hanya periode tertutup terakhir (dengan alasan).
7. **Pengadaan** — GR ke Payment memeriksa kecocokan PO–GR–invoice (toleransi `PROCUREMENT_MATCH_TOLERANCE_PCT`,
   default 2 % + Rp 100); selisih perlu disetujui (izin `procurement.gr.match_approve`). GR yang belum dibayar bisa
   dibatalkan (`procurement.gr.reverse`).
8. **Index unik baru** (impor, struk penjualan, karyawan, kode voucher/referral, faktur pajak): duplikat lama tidak
   menggagalkan start, tetapi `/api/health` kini melapor `"status": "degraded"` + daftar index → bereskan lalu restart.
9. **Job baru** (jalan sendiri): `outbox_dispatch` (tiap menit), penyapu klaim macet (tiap 10 menit, ambang
   `CLAIM_SWEEP_STALE_MINUTES`=15), `data_invariants` (harian 04:40 WIB, alarm ke peran `ALERT_FINANCE_ROLES`,
   default FINANCE_MANAGER), latihan pulih backup triwulanan (§5b).
10. **IP klien** — `X-Forwarded-For` kini hanya dipercaya bila koneksi langsung ke backend datang dari jaringan privat
    (bawaan `TRUSTED_PROXY_CIDRS` = 10/8, 172.16/12, 192.168/16 — Caddy di Docker sudah tercakup). Backend dijalankan
    tanpa Docker di belakang proxy host → `TRUSTED_PROXY_CIDRS=127.0.0.1/32,::1/128`. `TRUSTED_PROXY_HOPS` tetap berlaku.
11. **PPh 21 (TER PP 58/2023)** — payroll kini menghitung PPh 21 dengan TER (Jan–Nov) dan Pasal 17 setahun di masa terakhir
    (Desember/bulan keluar; kelebihan potong dikembalikan). Database lama yang berisi `TAX_PPH21_ENABLED=false` tetap
    mati: ubah ke `true` di Pengaturan Sistem › Pajak bila PPh 21 dihitung di ERP. Ekspor e-Bupot 21 (BPMP/BPA1) hanya
    untuk siklus payroll baru yang sudah diposting; siklus lama tetap 409 `SPT_PPH21_FROZEN`. NIK/NPWP karyawan wajib
    terisi. Lembur yang disetujui masuk payroll sekali; cicilan kasbon jatuh tempo dipotong otomatis. Pembulatan, pemetaan
    komponen BPA1, dan aturan lembur **perlu verifikasi konsultan pajak** sebelum dipakai lapor.

## 4e. Update dengan perbaikan audit data P1 gelombang 2

Migrasi & index tetap otomatis saat backend start. Yang berubah bagi operator:

1. **Image dibangun ulang** — dependensi kini dikunci (`backend/requirements.lock` dengan hash, `frontend/yarn.lock`
   `--frozen-lockfile`, Node 22). Build pertama lebih lama; jangan melewati `--require-hashes`. Rollback = checkout
   commit sebelumnya lalu build ulang (lockfile ikut mundur).
2. **Idempotency-Key** — tombol simpan uang mengirim kunci; ulangan yang sama memutar ulang respons
   (`Idempotent-Replayed: true`), isi beda → 422 `IDEMPOTENCY_KEY_REUSED`, masih berjalan → 409. Env:
   `IDEMPOTENCY_REQUIRED` = `ai` (bawaan: agen AI wajib berkunci) / `all` / `off`; `IDEMPOTENCY_LEASE_SECONDS` (600).
   Setelah frontend baru tersebar, cari log `IDEMPOTENCY_KEY_MISSING`; bila sudah tidak muncul, ubah ke `all`.
   Reverse proxy harus meneruskan header `Idempotency-Key` (Caddy bawaan sudah). Koleksi `idempotency_keys` menyimpan
   body respons 2 hari (`RETENTION_IDEMPOTENCY_KEYS_DAYS` ≥ 1).
3. **Validasi body uang** — 25 route uang menolak field tak dikenal & nilai tidak valid dengan 422 (amplop standar).
   Index baru `ar_invoice_no_norm_unique` (nomor invoice AR ternormalisasi, di-backfill otomatis); nomor kembar lama
   → `INDEX_FAILURES` + `/api/health` `degraded` → bereskan lalu restart.
4. **Lingkup outlet lebih ketat** — akun yang bukan tingkat Group kini 403 di AR, rekonsiliasi bank, e-Faktur, laporan
   terjadwal, Owner Cockpit, anggaran Group, dan rekonsiliasi statement vendor; akun berlingkup outlet tidak lagi melihat
   rekening bank pusat atau karyawan tanpa outlet. Periksa peran Finance/Area Manager: beri lingkup `*` bila memang
   mengurus tingkat Group.
5. **Transisi status atomik** — status antara baru (mis. sedang diposting) dipantau penyapu klaim; alarm "klaim macet"
   berarti proses terputus, cek log. CMS: setujui/tolak hanya dari `pending_review`; RFQ yang sudah dikirim tidak bisa
   diubah bebas; dua orang mengubah rekonsiliasi bank yang sama → yang kedua 409 (muat ulang).
6. **Persetujuan & hapus data subjek (UU PDP)** — isi `PII_HASH_KEY` (acak panjang) di `.env` **sebelum** start pertama
   dan jangan pernah diganti (kunci ledger persetujuan; bawaan memakai `JWT_SECRET`, jadi jangan rotasi `JWT_SECRET`
   tanpa mengisi `PII_HASH_KEY` dulu). Ledger `consent_ledger` disimpan 5 tahun (`RETENTION_CONSENT_LEDGER_DAYS`).
   Daftar member di kasir/aplikasi wajib centang persetujuan (409 `CONSENT_REQUIRED`); WA/email pemasaran hanya ke
   subjek yang setuju (pesan transaksional tetap terkirim). Hapus data subjek hanya OWNER (`crm.data_subject.erase`);
   dokumen uang & pajak tetap disimpan. Masa simpan & teks persetujuan **perlu verifikasi konsultan**.
7. **Pajak** — aturan diverifikasi ke sumber resmi (`docs/tax/VERIFIKASI_PAJAK_2026-12.md`: 15 sesuai, 5 diperbaiki,
   9 belum pasti). XML Coretax berubah (struktur & kode) dan ada ekspor faktur digunggung; uji impor di Coretax
   dengan satu dokumen dulu sebelum massal.

## 4f. Update dengan perbaikan audit data P2 (Desember 2026)

Migrasi tetap otomatis & idempoten saat backend start, kini tercatat di koleksi `schema_migrations` (cek:
`db.schema_migrations.find({}, {history: 0})`; nilai yang dilewati ada di `last_result`). Sebelum update: backup (§5).

1. **`CORS_ORIGINS` wajib** — produksi menolak start bila kosong atau `*` (isi domain, mis. `https://erp.contoh.com`;
   `install.sh` mengisinya otomatis saat update). Setelan penyimpanan berkas/S3 yang dulu disimpan di Admin ›
   Integrations kini **hanya dari `.env`** — log startup menyebut baris lama yang diabaikan; pindahkan nilainya ke `.env`.
2. **Waktu** — boot pertama menjalankan sekali `normalize_time_formats` (stempel → UTC ber-offset, tanggal bisnis →
   `YYYY-MM-DD` WIB; periode tertutup dilewati) dan `journal_coa_codes`.
3. **Metode bayar** — isi **Akun GL** untuk metode bertipe Lainnya/Voucher; tanpa itu Daily Sales/DP ditolak 409
   `PAYMENT_METHOD_UNMAPPED` (dulu diam-diam masuk Kas). Metode QRIS/kartu yang menunjuk akun GL rekening bank: kosongkan
   — penerimaannya masuk Piutang kartu (1120) dan diselesaikan saat settlement/rekonsiliasi. PR mingguan lama ditandai
   `legacy_weekly_pr` (hanya-baca).
4. **COA & master** — akun lama diberi jenis/saldo normal dari kode standar; cek log `klasifikasi COA: N akun tanpa jenis
   yang sah` lalu lengkapi di Master › COA (jurnal ke akun itu ditolak `COA_UNCLASSIFIED`). Master yang masih dipakai
   dokumen tidak bisa dihapus (409 `MASTER_IN_USE`) — nonaktifkan saja. Jurnal manual: ≥ 2 baris, seimbang, akun aktif &
   bisa diposting; ke akun kontrol (piutang/hutang/persediaan) butuh izin `finance.journal_entry.control_account`
   (bawaan FINANCE_MANAGER).
5. **Pemisahan tugas (SoD)** — pembuat voucher kas, transfer dana, credit/debit note, payment run, invoice AR (terbit),
   write-off, dan selisih invoice vendor **tidak bisa** menyetujui/memposting dokumennya sendiri (403
   `APPROVAL_SOD_VIOLATION`); berlaku juga untuk Super Admin (`*`). Usaha dengan satu orang keuangan: beri peran OWNER
   atau izin `finance.sod.override` (setiap pemakaian tercatat di audit log; berlaku setelah restart).
6. **Rekonsiliasi bank** — satu baris mutasi bank hanya bisa dipakai satu sesi (409 `RECON_ROW_USED`). Settlement PPN
   periode yang dibuka ulang lalu ditutup lagi dibalik dan dibuat ulang otomatis.
7. **Batch & kedaluwarsa** (opsional per item) — Master › Item Catalog: nyalakan *Lacak batch* / *Lacak kedaluwarsa*;
   GR item itu wajib nomor batch/tanggal kedaluwarsa, pengeluaran otomatis FEFO, menu Persediaan › Hampir Kedaluwarsa,
   job `inventory_batch_expiry` 05:25 (ambang `BATCH_EXPIRY_WARN_DAYS`, bawaan 7). Stok lama menjadi batch "tanpa nomor".
   Entitas non-PKP: PPN masukan GR dibukukan sebagai biaya perolehan persediaan.
8. **Login & WA** — semua kegagalan login memberi pesan yang sama (`INVALID_CREDENTIALS`; alasan asli di audit log).
   Kode tautan WhatsApp 8 karakter, berlaku 10 menit, terikat nomor, terkunci setelah 5 kali salah.
9. **Lain-lain** — AR terbit langsung di periode terkunci → 400 `PERIOD_LOCKED` tanpa draft tersisa; voucher HR kedaluwarsa
   ditandai tiap hari 00:10 WIB; reservasi bersamaan tidak melebihi kapasitas; email lamaran kerja ke HR kini terkirim;
   `scripts/seed_reset.sh` men-drop seluruh database (lihat §3C), `backfill_ap_opening.py` dihapus.
10. **Uang integer sen (ADR-0012)** — baru desain + modul `core/money.py`; konversi data menyusul per fase dengan PR
    terpisah, masing-masing dengan langkah deploy sendiri. Sebelum tiap fase: backup BSON.

## 4g. Update P3 bagian A — pelunasan utang gerbang audit (Desember 2026)

Tidak ada migrasi data. Sebelum update: backup (§5).

1. **Index unik baru** (G5) — saldo biaya persediaan per (outlet, item), saldo kas kecil per outlet, potong pajak per
   sumber, JE per event aset/penerimaan AR, kode aset tetap. Data lama yang kembar **tidak** menggagalkan start: dilaporkan
   di log startup & Admin › Monitoring (`INDEX_FAILURES`) — bereskan dulu baris kembarnya, lalu restart.
2. **Body request lebih ketat** — field asing di body ditolak 422 (route uang, HR, pengadaan, admin, AI). Integrasi
   eksternal yang mengirim body ke API ERP: cek tidak ada field tambahan. Jadwal laporan wajib jam `HH:MM`;
   `ephemeral_creds` tes WhatsApp hanya untuk variabel penyedia WA; nilai setelan sistem harus skalar.
3. **Website publik** — hanya konten berstatus terbit yang tampil (draft tidak lagi bisa dibuka lewat `?status=draft`),
   field internal (email staf peninjau, komentar review) tidak dikirim ke publik, detail brand id yang tidak ada → 404.
4. **Lain-lain** — pembatalan reservasi yang bersamaan dengan penerimaan DP → 409 (ulangi); DP tetap `refund_pending`.
   Batal payroll yang sudah batal → 409. Saldo kas kecil di Beranda outlet kini sama dengan menu Kas Kecil.

## 4h. Update P3 bagian B — uang integer sen F1: jurnal & aset tetap (Desember 2026)

Fase pertama konversi uang ke integer sen (ADR-0012, `docs/money/RENCANA_INTEGER_SEN.md`): `journal_entries`,
`recurring_journals`, `manual_journal_requests`, `fixed_assets` kini menyimpan `<field>_sen` (int) di samping nilai
rupiah. API & layar tetap rupiah; laporan GL menjumlahkan sen sehingga selisih pembulatan float hilang.

1. **Backup BSON dulu** (§5) — wajib untuk fase ini.
2. **Cek kering sebelum update** (baca-saja, dari kode baru):
   `sudo docker compose exec -T backend python -m services._money.migrate --check`. Laporan menyebut jumlah dokumen yang
   akan diisi `_sen`, nilai yang tak terbaca, dan JE yang tidak seimbang dalam sen (tanpa isi data).
3. **Boot pertama** menjalankan migrasi `money_sen.<koleksi>` (tercatat di `schema_migrations`) **sebelum** server
   melayani. Bila ada nilai tak terbaca atau JE tidak seimbang, **server tidak start** (gagal-tertutup) — perbaiki data
   itu, atau, untuk JE lama yang sudah ditinjau dan memang tidak seimbang, isi
   `MONEY_SEN_ACCEPT_UNBALANCED_JE=<id,id>` di `.env` (tetap dilaporkan), lalu start ulang. Jangan rolling deploy: hentikan
   backend lama dulu agar tidak ada penulis versi lama saat migrasi.
4. **Rollback** ke rilis sebelumnya aman (nilai rupiah utuh, `_sen` diabaikan kode lama). **Saat naik lagi** setelah
   rollback, dokumen yang ditulis versi lama belum punya `_sen` yang benar — jalankan sekali mode repair sebelum dipakai:
   isi `MONEY_SEN_REPAIR=1` di `.env`, start backend (repair jalan sebelum melayani; gagal → tidak start), lalu **hapus
   env itu** dan restart (tiap boot dengan env = pindai penuh). Alternatif saat backend berhenti:
   `sudo docker compose run --rm backend python -m services._money.migrate --repair`. Lupa? Invarian harian baru
   `money_mirror` (Admin › Monitoring) melaporkan rupiah ≠ sen dan menyebut langkah ini.
5. **Jurnal manual (SoD)** — pembuat tidak lagi memposting JE manualnya sendiri: tombol **Ajukan jurnal** membuat
   pengajuan, lalu pengguna lain dengan izin `finance.journal_entry.post` memposting/menolaknya di daftar jurnal. Posting
   langsung hanya dengan izin `finance.sod.override` (tercatat di audit log; `*` Super Admin tidak dihitung) — tanpa itu
   403 `APPROVAL_SOD_VIOLATION`. Usaha satu orang keuangan: beri izin override (lihat §4f butir 5).
6. **Aset tetap** — kode aset dari seri nomor atomik `FA-<kategori>` (kode kembar → 409 `ASSET_CODE_EXISTS`); aset dengan
   akun kredit perolehan langsung mendapat JE perolehan dalam transaksi yang sama. Penyusutan garis lurus dibagi rata
   dalam sen (Σ penyusutan = biaya − residu persis, tanpa koreksi bulan terakhir).

## 4i. Update P3 — uang integer sen F6: reservasi, voucher, loyalty, budget toko (Desember 2026)

Langkah sama dengan §4h (backup BSON, `migrate --check`, boot gagal-tertutup, `MONEY_SEN_REPAIR=1` setelah rollback).
Koleksi baru yang dimigrasi saat boot: `money_sen.{reservations, vouchers, customers, loyalty_transactions, foc_entries,
lb_fund_ledger, outlet_budgets, budget_increase_requests}`. Poin loyalty bukan uang (tidak diubah).

- **DP reservasi** — jurnal terima/kembalikan/hangus DP memakai nominal DP tersimpan persis (sen). Nominal pelunasan
  dibandingkan persis per sen (dulu toleransi float 0,005).
- **Voucher** — nominal redeem ≤ nilai voucher dicek persis per sen secara atomik saat klaim.
- **Tambahan budget toko** — persetujuan yang bersamaan semuanya masuk persis (`$inc` sen atomik). Dokumen yang belum
  termigrasi ditolak (404/409), tidak dianggap 0 — artinya migrasi boot harus sukses dulu.

## 4j. Update P3 — uang integer sen F3: kas/bank, kas kecil & penjualan harian (Desember 2026)

Langkah sama dengan §4h (backup BSON, `migrate --check`, boot gagal-tertutup, `MONEY_SEN_REPAIR=1` setelah rollback).
Koleksi yang dimigrasi saat boot: `money_sen.{daily_sales, sales_transactions, sales_lines, cash_accounts, cash_vouchers,
fund_transfers, petty_cash_balances, petty_cash_transactions, bank_recon_sessions, bank_recon_row_claims,
daily_close_records, urgent_purchases}`.

- **Nominal teks lama di Daily Sales** (`revenue_buckets`/`payment_breakdown`): angka berbentuk teks (`"250000"`)
  dikonversi dan kini ikut basis insentif/service charge (dulu diam-diam 0). Teks bukan angka (`"Rp 250.000"`)
  **menghentikan start** dengan daftar id dokumennya — betulkan nilainya, lalu start ulang. `migrate --check` menunjukkannya
  lebih dulu.
- **Daily Sales submit** — total pembayaran wajib sama persis dengan grand total (dulu toleransi Rp 1). Pecahan > 2
  desimal dari form lama dibulatkan HALF_UP per baris.
- **Kas kecil & voucher kas** — cek saldo dan reimburse persis per sen (dulu toleransi Rp 0,5–1). Saldo yang belum
  termigrasi → 409, tidak dianggap 0.
- **Rekening kas** — saldo tidak bisa diubah lewat edit rekening (hanya lewat transaksi). Body dengan field asing → 422.
- **Rekonsiliasi bank AI** — satu baris mutasi tidak bisa diterapkan dua sesi rekon (AI atau manual) → 409
  `RECON_ROW_USED`.

## 4k. Update P3 — uang integer sen F5: payroll, HR & pajak (Desember 2026)

Langkah sama dengan §4h (backup BSON, `migrate --check`, boot gagal-tertutup, `MONEY_SEN_REPAIR=1` setelah rollback).
Koleksi yang dimigrasi saat boot: `money_sen.{payroll_cycles, salary_masters, employee_advances, reimbursements,
incentive_runs, service_charge_periods, tax_invoices, withholding_transactions, efaktur_export_jobs, ebupot_export_jobs}`.

- **Angka pajak tidak berubah**: PPh 21 TER, PPN, CSV/XML e-Faktur & e-Bupot, dan slip gaji identik byte dengan versi
  sebelumnya (diuji golden).
- **Payroll** — JE payroll seluruhnya dalam sen (tanpa baris penyerap selisih); cicilan kasbon tanpa toleransi 0,005;
  komponen BPJS yang jatuh tepat di ½ sen dibulatkan HALF_UP.
- **Service charge & insentif** — pembagian service charge memakai `allocate` (Σ bagian = jumlah yang dibagikan persis);
  bagian insentif tidak pernah negatif.
- **Route pajak** (Pengaturan Pajak, kalkulator, profil pajak, ekspor e-Faktur/e-Bupot): field tak dikenal → 422 (dulu
  diabaikan); `tax_type` tak dikenal → 422; nominal berupa teks → 422 (dulu 500); periode wajib `YYYY-MM`; nilai `null` di
  pengaturan dilewati (dulu tersimpan teks "None").
- **Struk → Jurnal (AI)** — entitas non-PKP pada tanggal struk: PPN struk masuk beban (bukan PPN masukan).

## 4l. Update P3 — uang integer sen F2: piutang (AR), hutang (AP) & payment (Desember 2026)

Langkah sama dengan §4h (backup BSON, `migrate --check`, boot gagal-tertutup, `MONEY_SEN_REPAIR=1` setelah rollback).
Koleksi yang dimigrasi saat boot: `money_sen.{ar_invoices, ar_receipts, ap_ledgers, credit_notes, payment_requests,
payment_runs, payment_run_templates}`. Dokumen yang belum termigrasi menolak pembayaran (409), tidak dianggap 0.

- **Bayar/terima tanpa toleransi** — pembayaran melebihi sisa walau 0,01 → 400 (dulu toleransi Rp 0,01); nominal dengan
  > 2 desimal → 400. Buku pembantu AR/AP kini sama persis dengan akun kontrol GL; invarian `ar_control`/`ap_control` tanpa
  toleransi, jadi data lama yang selisih 1 sen akan tampil **gagal** — tinjau sebelum go-live.
- **Penerimaan AR mengikuti metode bayar** — tunai → Kas, QRIS/kartu → Piutang kartu (diselesaikan saat
  settlement/rekonsiliasi), metode "Lainnya" tanpa akun GL → 409 `PAYMENT_METHOD_UNMAPPED`, rekening bank tak dikenal →
  400. Isi Akun GL metode bayar (lihat §4f butir 3).
- **Kirim invoice AR** atomik (status baru `sending` sementara; penyapu klaim hanya memberi peringatan bila macet).
  Invoice/Payment hanya bisa diubah selama masih draft — sesudah diajukan/dikirim → 409. Endpoint payment-request lama
  yang sudah pensiun selalu 410.
- Body route AR/payment/payment run/credit note dengan field asing → 422.

## 4m. Update P3 — uang integer sen F4: persediaan & pengadaan (Desember 2026)

Langkah sama dengan §4h (backup BSON, `migrate --check`, boot gagal-tertutup, `MONEY_SEN_REPAIR=1` setelah rollback).

1. **Migrasi saat start** (sekali, ledger `schema_migrations`): `inventory_ledger` (mengisi `*_sen` mutasi & saldo biaya,
   lalu menghitung ulang saldo), kemudian `money_sen.inventory_movements`, `money_sen.inventory_cost_balances`,
   `money_sen.goods_receipts`, `money_sen.purchase_orders`, `money_sen.transfers`, `money_sen.adjustments`,
   `money_sen.opname_sessions`. Nilai tak terbaca → start berhenti dengan contoh id-nya. API tetap rupiah.
2. **Kontrol GL persediaan tanpa toleransi** — setelan `INVARIANT_INVENTORY_TOLERANCE` (Rp 1.000) dihapus; selisih 1 sen =
   gagal. Selisih lama yang kini terlihat (mis. saldo awal impor tanpa jurnal, biaya yang menjurnal persediaan tanpa
   mutasi stok) ditelusuri lewat Rekonsiliasi Stok vs GL.
3. **Total PO/GR** = Σ baris (qty × harga dibulatkan sekali ke sen); PPN pembelian dihitung per tarif di tingkat dokumen
   lalu dibagi ke baris → grand total = subtotal + PPN persis (dulu bisa beda 1 sen yang terserap ke persediaan).
4. **Opname per batch** — item ber-batch dihitung per batch di layar Opname (hitungan per item untuk item itu ditolak
   400); selisih masuk ke batch yang dihitung. Sesi yang dibuka sebelum update tetap per item. Impor saldo awal stok
   menerima kolom No. batch & Tanggal kedaluwarsa.
5. **Vendor non-PKP** — Master › Vendors › Status PKP. PO dari penawaran RFQ vendor Non-PKP dibuat tanpa PPN; kosong =
   belum diketahui (PPN tetap seperti dulu). Isi status vendor yang memang non-PKP.

## 4n. Update P3 — uang integer sen F7: laporan, AI, ekspor & digest (Desember 2026)

Langkah sama dengan §4h (backup BSON, `migrate --check`, boot gagal-tertutup, `MONEY_SEN_REPAIR=1` setelah rollback).
Setelah fase ini gerbang G16 (aritmetika float pada uang) = 0 di seluruh backend.

1. **Migrasi saat start** (sekali): `money_sen.cash_balance_snapshots` (riwayat saldo rekening kas: `balance`, `delta`)
   dan `money_sen.forecast_guard_logs` (`amount`, `mtd_amount`, `projected`). Koleksi turunan lain tetap rupiah
   (alasannya dicatat di `services/_money/spec.py`). API tetap rupiah.
2. **Laporan keuangan dihitung dalam sen** — angka TB, P&L, neraca, arus kas, posisi kas, aging AR/AP, drill-down
   eksekutif dan Excel keuangan sama dengan sebelumnya; `is_balanced` TB/neraca kini eksak (tanpa toleransi float).
3. **Pembulatan ½ sen kini HALF_UP** (+1 sen dibanding float lama): estimasi Purchase Request (Σ qty × harga) dan tier
   persetujuannya, antrean persetujuan, KDO/BDO, workboard pengadaan, diskon voucher persen, input revaluasi aset,
   parser mutasi bank, nominal forecast guard, input poin loyalty kasir (batas `LOYALTY_CASHIER_MAX_AMOUNT` dibanding
   dalam sen; nominal < ½ sen ditolak). Median/rata-rata di Asisten AI memakai HALF_EVEN.
4. **Validasi lebih ketat** (dulu lolos diam-diam atau 500): impor anggaran menolak `nan`/`inf`; kas kecil tanpa nominal
   ditolak; baris mutasi bank ber-NaN dilewati; teks bukan angka di forecast guard / rekonsiliasi statement vendor → 400;
   OCR struk tanpa total terbaca → "gagal"; usulan jurnal AI memberi peringatan tidak seimbang mulai selisih 1 sen.
5. **Asisten AI** — filter nominal dataset memakai field `_sen` (lebih dari 2 desimal pada `=`/`in` tidak cocok apa pun).
   **Impor Data Management** ke koleksi sen menghitung ulang `*_sen` dari kolom rupiah (kolom `_sen` di berkas diabaikan;
   nominal tak terbaca → 422 sebelum data diubah). **Batal GR** ditolak bila sudah dibayar/dipotong ≥ 1 sen.

## 4o. Update P4 — refund sebagian DP & uang dibaca dari sen (Desember 2026)

Langkah sama dengan §4h (backup BSON, `migrate --check`). Tidak ada migrasi data baru.

1. **Refund sebagian DP reservasi** — hanya untuk reservasi **batal / no-show**: di panel DP isi *Nominal dikembalikan*
   (bawaan = DP penuh). Sisanya langsung dibukukan sebagai Pendapatan lain (biaya pembatalan) di jurnal yang sama, DP
   selesai. Reservasi aktif tetap hanya pengembalian penuh. Cek Finance › Pemetaan Akun: `revenue_other` (bawaan 4003)
   sesuai. Laporan DP: *Dikembalikan* = nominal yang benar-benar keluar; kolom baru *Ditahan*. Pajak daerah (PBJT) atas
   porsi ditahan **perlu verifikasi konsultan** (ERP tidak menghitungnya, sama seperti DP hangus).
2. **Uang dibaca dari `*_sen`** (ADR-0015, F8 bertahap) — layar, laporan dan API mengambil nominal dari field sen;
   cermin rupiah tetap ditulis (rollback ke rilis sebelumnya tetap aman). Tulisan yang membuat cermin ≠ sen **ditolak**:
   HTTP 500 `MONEY_MIRROR_VIOLATION` + log error = bug kode, laporkan. Darurat saja (fitur penting terblokir menunggu
   perbaikan): `MONEY_MIRROR_GUARD=warn` di `.env`, lalu kosongkan lagi setelah rilis perbaikan.
3. **Validator MongoDB** — saat boot (setelah migrasi uang) setiap koleksi uang diberi `$jsonSchema`: field `*_sen` wajib
   bilangan bulat (`MONEY_SEN_VALIDATOR`, bawaan `error`; `warn`/`off` hanya darurat). Pulihkan dump lewat `mongorestore`
   yang ditolak validator → tambahkan `--bypassDocumentValidation` (pulihkan dari menu Backup aplikasi tidak terdampak
   untuk data yang ditulis aplikasi).
4. **Sesudah update**: `sudo docker compose logs backend | grep -c MONEY_MIRROR_VIOLATION` = 0 dan invarian
   `money_mirror` di Admin › Monitoring hijau. Selisih yang muncul setelah `warn` atau rollback: penulis hanya mengubah
   rupiah → `MONEY_SEN_REPAIR=1` (§4h butir 4); rupiah diubah di luar aplikasi → samakan rupiah dengan sen, jangan repair.

## 4p. Update — suara untuk Asisten AI (Desember 2026)

Tidak ada migrasi data. Claude hanya menerima teks: ucapan diubah jadi teks (STT) sebelum dikirim, jawaban dibacakan
(TTS) oleh mesin terpisah. Audio tidak disimpan di server.

1. **Langsung jalan tanpa setting** — di Asisten AI (halaman `/ai` & panel samping) muncul tombol **mic** (dikte ke kotak
   tulis) dan **Mode suara** (bicara → terkirim otomatis saat diam → jawaban singkat dibacakan → mendengar lagi). Bawaan
   memakai pengenal & suara bawaan browser: Chrome, Edge, Safari (termasuk HP). Firefox tidak punya pengenal suara → tombol
   tidak tampil kecuali STT server diisi. Dengan mesin browser, ucapan diproses layanan Google/Apple — beri tahu pengguna;
   bila kebijakan perusahaan melarang, isi STT server (butir 3).
2. **Mikrofon hanya jalan di HTTPS** (Caddy deploy ini memasang HTTPS otomatis bila `SITE_ADDRESS` = domain; `localhost` dikecualikan). Browser meminta izin
   mikrofon sekali per situs; bila ditolak, izinkan lagi dari ikon gembok di address bar.
3. **Opsional — STT server** (semua browser, kualitas Whisper, audio tetap di server Anda): isi `STT_API_URL` di
   Admin › Integrations › WhatsApp (setting yang sama dengan voice note WA) dengan endpoint kompatibel OpenAI
   `/v1/audio/transcriptions`, mis. server self-host [Speaches](https://speaches.ai/) (faster-whisper). `STT_API_KEY`
   (opsional) dan `STT_MODEL` mengikuti server tersebut.
4. **Opsional — TTS server** (suara lebih natural, Admin › Integrations › AI (Claude)): `TTS_API_URL` endpoint kompatibel `/v1/audio/speech`, plus `TTS_MODEL`
   dan `TTS_VOICE` sesuai server (bawaan `tts-1`/`alloy` = nama OpenAI; server lain memakai nama model/suara sendiri).
   **Pastikan model punya suara bahasa Indonesia** — bila tidak, kosongkan `TTS_API_URL` (suara browser dipakai). Gagal
   menghubungi TTS server → otomatis kembali ke suara browser.
5. **Persetujuan aksi tetap klik** — usulan AI (buat PO, posting jurnal, dll.) tidak bisa disetujui lewat ucapan; di mode
   suara AI hanya menyebutkan bahwa ada usulan yang menunggu di layar.
6. **Sesudah update**: buka Asisten AI → tombol mic & Mode suara tampil (di Chrome/Edge/Safari); AI › Pengaturan → kartu
   *Suara* menunjukkan mesin STT/TTS yang aktif (Server/Browser).

## 4q. Update — perbaikan gap: keamanan, 2FA, AI mengalir, tata kelola AI, pajak (Desember 2026)

Langkah sama dengan §4h (backup BSON dulu). Tidak ada migrasi data. **Jalankan ulang `sudo bash deploy/install.sh`**
(update) agar Caddyfile baru dan pembungkus backup `deploy/backup.sh` terpasang; frontend & backend dideploy bersamaan.

1. **Header keamanan halaman** — Caddy kini mengirim CSP, `Permissions-Policy` (mikrofon hanya situs sendiri) dan HSTS
   (hanya HTTPS) untuk halaman aplikasi. Jawaban Asisten AI **mengalir** lewat `/api/ai/agent/runs/*/stream` (Caddy tanpa
   buffering untuk path itu). Di belakang nginx ("VPS bersama", §6a) header `X-Accel-Buffering: no` sudah membuat nginx tidak
   menahan aliran; proxy lain: matikan buffering untuk path itu. Bila aliran gagal, UI otomatis kembali ke polling.
2. **Izin CMS** — route CMS kini memakai `admin.cms.read`/`admin.cms.write` (dulu hanya Super Admin yang lolos). Sejak §4r
   peran OWNER memegangnya; beri izin itu ke peran editor CMS lain di Admin › Roles bila perlu.
3. **2FA (TOTP)** — tiap pengguna bisa mengaktifkan di menu pengguna › *Keamanan Akun* (QR + 10 kode pemulihan).
   Untuk mewajibkan: aktifkan dulu 2FA akun Anda sendiri, lalu isi `MFA_REQUIRED_ROLES` (mis.
   `SUPER_ADMIN,OWNER,FINANCE_MANAGER`; `*` = semua staf) di Admin › Integrations › Lainnya — pengguna peran itu yang
   belum aktif diarahkan ke halaman aktivasi (berlaku ±15 menit). HP hilang: pakai kode pemulihan, atau admin ber-izin
   `admin.user.mfa_reset` → Admin › Users › *Reset 2FA*. Sisakan **≥ 2 akun Super Admin**. Kunci enkripsi
   `SECRETS_ENCRYPTION_KEY`/`.app_secret` WAJIB ikut dicadangkan (tanpanya rahasia 2FA tidak terbaca). Skrip yang login
   dengan password (`ai_eval.py`, health check) memakai akun tanpa 2FA di luar daftar wajib.
4. **Pemantauan & alarm** — galat browser kini terkirim ke log backend. Isi di `.env` (opsional, disarankan):
   `HEALTHCHECK_PING_URL` (pemantau luar, mis. healthchecks.io: periode 5 menit, tenggang 10) dan `BACKUP_PING_URL`
   (periode 1 hari, tenggang 2 jam), serta `TELEGRAM_OPS_CHAT_ID` untuk alarm backup gagal & job terjadwal gagal
   (maks. 1 alarm per job per 6 jam). Log container dibatasi 5 × 20 MB. Retensi backup bertingkat (§5).
   Isi kontak & RPO/RTO di `docs/RUNBOOK.md`.
5. **Tata kelola AI** — AI › Pengaturan: batas bulanan per pengguna / per fitur, override per peran (AI & aksi tulis AI
   boleh/tidak), riwayat versi kebijakan, jam tenang notifikasi, dan kartu *Kesehatan AI*. Bawaan tidak mengubah apa pun
   (tanpa batas, jam tenang mati). Bulan anggaran = bulan WIB (sejak §4r); pengguna berperan ganda mendapat nilai paling longgar.
6. **WhatsApp** — webhook resmi Meta: `WHATSAPP_PROVIDER=meta`, isi `META_WEBHOOK_VERIFY_TOKEN` & `META_APP_SECRET`,
   callback `https://<domain>/api/wa/webhook/meta` (field `messages`). Voice note masuk + `TTS_API_URL` terisi → jawaban
   juga dikirim sebagai audio (Evolution). Hasil otomasi bisa jatuh ke Telegram/email bila kanal utama gagal
   (`TELEGRAM_BOT_TOKEN`, `RESEND_API_KEY`).
7. **Pajak** — jenis potongan PPh 23/4(2) kini satu sumber berlaku-tanggal: tarif jasa konstruksi PP 9/2022 untuk
   pembayaran ≥ 21 Feb 2022 (kode PP 51/2008 hanya untuk tanggal sebelumnya), dividen dipisah sesuai UU HPP, bunga/hadiah
   dipisah. Periksa template pembayaran yang memakai kode lama (`bunga`, `dividen`, konstruksi lama) dan **minta
   konsultan pajak memverifikasi** (`docs/tax/VERIFIKASI_PAJAK_2026-12.md` butir 19).
8. **Sesudah update**: `curl -sI https://<domain>/ | grep -i content-security-policy` ada; buka Asisten AI → jawaban
   tampil mengalir; AI › Pengaturan → kartu Kesehatan hijau; `sudo fnb-erp-backup` sukses (cek ping/alarm).

## 4r. Update — izin bawaan peran, OWNER, kas kecil & revenue brand (23 Desember 2026)

Langkah sama dengan §4h (backup BSON dulu). Tidak ada perubahan `.env`.

1. **Izin bawaan peran dipulihkan saat boot.** Di instalasi yang dibuat dengan `deploy/install.sh`, backend menyala sebelum
   peran dibuat sehingga izin bawaan tambahan tidak pernah diberikan (mis. FINANCE_MANAGER kurang 30 izin, OUTLET_MANAGER 12).
   Boot pertama sesudah update melengkapinya **sekali**; izin yang tercatat sebagai bawaan lalu dicabut admin tidak dikembalikan.
   Akibatnya pengguna bisa melihat menu/aksi baru sesuai perannya. **Periksa Admin › Roles** sesudah update dan cabut yang
   tidak Anda inginkan. Pengguna perlu muat ulang halaman.
2. **Peran OWNER** dibuat bila belum ada (dulu hanya di data demo). Isinya akses baca lintas modul, persetujuan, CMS
   (`admin.cms.read`/`write`) dan `finance.sod.override`. Belum dipegang siapa pun: Super Admin memberikannya di Admin › Users.
   Bila Anda menghapus peran ini, ia tidak dibuat ulang.
3. **LB Fund** — FINANCE_MANAGER kini bisa membaca (`hr.lb_fund.read`). FINANCE_STAFF tidak, karena izin `hr.*` apa pun ikut
   membuka portal SDM.
4. **Tutup harian ditahan kas kecil yang menunggu persetujuan** (isi ulang/penyesuaian tanggal itu). Transaksi itu kini
   muncul di *Pusat Persetujuan* penyetujunya, dengan tombol *Setujui* dan *Tolak* (alasan wajib; tanpa jurnal); tombol yang
   sama ada di Outlet › Petty Cash. Penyetuju bawaan hanya **Finance Manager** dan Super Admin (butuh izin
   `finance.payment.approve` **dan** `outlet.daily_sales.validate`); pembuatnya tidak bisa menyetujui sendiri kecuali memegang
   `finance.sod.override`. Pastikan ada orang yang memegang peran itu, dan putuskan transaksi lama yang masih menunggu.
   Setujui/tolak kas kecil & urgent purchase kini hanya untuk toko dalam lingkup pengguna.
5. **Drilldown brand** — kartu Revenue kini revenue neto buku besar (tanpa pajak & service), sama dengan GP % dan Net di
   sebelahnya; penjualan kotor ada di keterangan kartu. Angkanya wajar lebih kecil dari sebelumnya.
6. **Anggaran AI** dihitung per bulan & hari WIB (dulu UTC). Pemakaian lama tidak dihitung ulang.

## 4s. Update — perbaikan hasil review keamanan, AI/WhatsApp & angka keuangan (23 Desember 2026)

Langkah sama dengan §4h (backup BSON dulu). Tidak ada `.env` baru yang wajib.

1. **2FA** — mengaktifkan 2FA kini meminta password akun. Peran yang salah ketik di `MFA_REQUIRED_ROLES` ditolak di layar
   pengaturan; bila diisi lewat `.env`, tercatat sebagai error di log saat startup. Terkunci karena HP hilang atau kunci
   enkripsi berganti: `docker compose exec backend python -m scripts.mfa_reset --email <email>` (`docs/RUNBOOK.md` §3).
2. **Kunci enkripsi** — backend menolak start bila `SECRETS_ENCRYPTION_KEY`/`.app_secret` hilang sementara masih ada akun
   ber-2FA (dulu hanya diperiksa untuk API key integrasi).
3. **Peran** — pengguna tidak bisa lagi mengubah, menghapus, atau mereset peran yang izinnya melebihi haknya sendiri, atau
   mengurangi izin peran milik akun setara. Super Admin tidak terpengaruh.
4. **Urgent Purchase** — yang menunggu muncul di *Pusat Persetujuan* GM, Finance Manager & Owner, dan kini bisa **ditolak**
   (alasan wajib, tanpa jurnal). Dulu praktis hanya Super Admin yang bisa memutuskan: putuskan yang lama masih menunggu.
5. **WhatsApp** — aksi di atas Rp10 jt **atau yang nominalnya tidak bisa dipastikan** kini hanya disetujui lewat aplikasi
   (dulu yang tidak dikenali dianggap Rp 0 dan lolos). Nomor usulan tetap dalam satu percakapan; usulan yang menunggu saat
   update ditampilkan ulang sebelum bisa disetujui. PIN atau SETUJUI yang sampai lebih dari 15 menit terlambat tidak dijalankan.
   **Minta pengguna mengganti PIN WhatsApp**: PIN lama pernah tersimpan polos di log pesan (disamarkan otomatis saat boot
   pertama, tetapi backup lama masih memuatnya).
6. **Pengaturan AI** — tab yang sudah terbuka sebelum update harus dimuat ulang sebelum menyimpan (jawaban 409); tombol
   mematikan AI selalu berhasil. Batas per pengguna & per peran kini berlaku untuk semua fitur AI, termasuk suara.
7. **PPh** — Payment dan template payment run menolak potongan PPh tanpa jenis, bertarif 0% tanpa dasar, atau memakai kode
   yang sudah tidak berlaku (pesannya menyebut penggantinya). Draft lama dengan kode itu tidak bisa diedit: batalkan lalu buat
   ulang. **Perbaiki template yang bertanda peringatan** di Keuangan › Hutang (AP) › Payment Run Templates sebelum dijalankan lagi.
8. **Piutang (AR)** — aging, rekonsiliasi, KPI daftar, dan Asisten AI tidak lagi menghitung invoice draft, sehingga angkanya
   sama dengan Beranda Finance dan buku besar. Total aging wajar turun sebesar nilai draft.
9. **DP reservasi** — DP yang macet saat diterima, dikembalikan, atau dihanguskan kini dibereskan otomatis bila jurnalnya
   cocok. Yang tidak bisa dipastikan (termasuk pemakaian DP di tagihan) hanya dilaporkan ke Finance dan perlu dicek manual.

## 4t. Update — perbaikan hasil audit layar (Desember 2026)

Langkah sama dengan §4h (backup BSON dulu). Tidak ada `.env` baru dan tidak ada migrasi data yang perlu dijalankan manual.

**Kerjakan SEBELUM memasang**

- Isi *Akun GL* di semua rekening bank aktif (Kas & Bank › Rekening). Sesudah versi ini, Payment dan Daily Sales yang memakai
  rekening tanpa akun ditolak; dulu uangnya masuk ke akun kas umum.
- Pastikan minimal dua orang bisa memposting jurnal. Jurnal rekonsiliasi bank di atas Rp 100.000, atau yang melewati jatah
  Rp 500.000 per orang per hari, kini diajukan dulu lalu diposting orang lain. Begitu juga jurnal perolehan aset tetap dan jurnal
  dari Asisten AI. Pemegang izin `finance.sod.override` tetap bisa langsung, dan tercatat di Audit Log.
- Isi status PKP semua vendor di Master Data › Vendors. PO dari penawaran (RFQ) memakai PPN efektif 11% untuk vendor PKP; vendor yang
  statusnya kosong dianggap tanpa PPN.
- Cari rekening bertanda "Gabungan dengan …" di Kas & Bank › Rekening. Dua rekening bank/e-wallet tidak boleh lagi memakai satu akun
  GL: buat akun terpisah, supaya saldonya tidak terhitung dua kali dan rekonsiliasinya bisa cocok.

**Hari kerja toko**

1. **Daily Sales** — tombol Ajukan selalu menyimpan isi layar dulu. Laporan Rp 0 hanya bisa diajukan lewat "Toko tutup / tidak
   ada penjualan" beserta alasannya. Laporan Rp 0 lama yang masih *Diajukan* tidak bisa disahkan: tolak agar toko mengisi ulang.
2. **Urgent Purchase** — akun GL diambil dari kategori barang. Isi *Akun GL* di Master Data › Kategori, lalu *Kategori* di tiap
   barang, supaya penyetuju tidak memilihnya satu per satu.

**Member & pelamar kerja**

3. **Izin identitas member** — mengubah nama/nomor HP serta menonaktifkan member butuh izin baru
   `admin.loyalty.edit_identity`. Tidak ada peran bawaan yang memilikinya selain Super Admin: beri di Admin › Peran.
4. **Reward** — poin minimal 1. Buka daftar Reward (centang *Tampilkan nonaktif*) dan perbaiki yang bertanda "Perbaiki poin";
   sebelum diperbaiki tidak bisa ditukar. Penyesuaian poin paling banyak 10.000 per transaksi dan tercatat di Audit Log.
5. **Rekrutmen** — lowongan dan data pelamar memakai izin `hr.recruitment.read` / `hr.recruitment.manage` (bawaan untuk HR Officer
   & HR Manager), bukan lagi izin kasbon. Beri izin ini ke peran buatan sendiri yang mengurus lamaran.

**Persetujuan & jurnal**

6. **Peran buatan sendiri** yang selama ini menyetujui tahap Executive hanya karena punya `executive.dashboard.read` tidak bisa lagi.
   Beri `executive.document.approve` atau `executive.document.approve_owner` di Admin › Peran. Peran bawaan sudah diberi otomatis.
7. Buka Admin › Approvals dan perbaiki tahap yang bertanda merah (tidak ada yang bisa menyetujuinya).
8. **Jurnal berulang** — templat lama tetap jalan, tetapi ditandai "Belum diperiksa orang kedua". Minta orang kedua memeriksanya;
   mengubah isi templat juga butuh persetujuan baru. Jadwal bulan depan tidak bisa diposting sekarang; ubah tanggalnya dulu.

**Kas, bank & pembelian**

9. **Payment run** — buka item template lama dan pilih tokonya; yang kosong dianggap biaya Pusat. Lengkapi rekening vendor yang kosong.
10. **Rekonsiliasi bank** — sesi lama yang di-commit dengan sisa tanpa alasan muncul "belum selesai" di tutup buku. Batalkan
    commit-nya, isi alasan tiap sisa, lalu commit lagi.
11. **Satuan barang** — satuan yang tidak dikenal ditolak di PR dan PO. Daftarkan konversinya di Master Data › Items.
12. PR lama berstatus *converted* dianggap habis dipesan. Barang yang dulu tercoret dari PO perlu PR baru.

**Aset, stok & tutup buku**

13. **Aset tetap** — buka aset bertanda "Belum ada" jurnal perolehan. Bila harganya sudah masuk saldo awal, pilih "sudah dicatat di
    jurnal lain"; membuat jurnal baru akan mencatatnya dua kali.
14. **Bahan terbuang** — cari Stock Adjustment lama beralasan Terbuang/Rusak/Kedaluwarsa yang nilainya plus. Tiap dokumen itu salah
    menambah stok; buat Koreksi kurang sebesar dua kali jumlahnya.
    Aset yang jurnalnya menunggu orang kedua belum bisa disusutkan atau dilepas.
15. **Tutup buku** — peringatan yang tersisa tidak menghalangi penutupan, tetapi layar tidak lagi menulis "siap". Jurnal yang
    diajukan tetapi belum diposting ikut muncul di daftar cek.

**HR, toko & pelanggan**

16. **Karyawan** — tautkan karyawan lama ke akun loginnya (formulir, atau impor Excel kolom "Email Akun Login") supaya slip gaji dan
    pengajuannya muncul. Slip tersedia sejak payroll disetujui dan bertanda "BELUM DIPOSTING" sampai diposting.
17. **Service charge** — periksa persennya di Configuration. Bila sudah diisi, hitungan berikutnya memakai angka itu, bukan 5%.
18. **Toko tanpa brand** ditandai "Belum ada brand"; isi brand-nya. Toko baru wajib punya brand.
19. **Situs & reservasi** — di CMS › Outlets, tautkan tiap outlet situs ke toko ERP dan isi nomor WhatsApp-nya. Tiap toko perlu pengguna
    dengan izin `reservations.manage`, sebab notifikasi reservasi dikirim kepadanya.
20. **Reward & penukaran** — isi jenis dan nilai reward yang bertanda "Atur potongan". Saat server pertama menyala, penukaran barang
    lama yang masih *Menunggu* diberi kode; tandai Klaim bila barangnya sudah pernah diserahkan.
21. **Member lama** — jumlah kunjungan dan belanja dihitung ulang sekali saat server menyala. Kunjungan lama yang nominalnya tidak
    pernah tersimpan ikut dihitung sebagai kunjungan, tanpa rupiah.

**Pesanan dapur, bar & floor**

22. **Peran buatan sendiri** yang hanya punya `inventory.view` tidak lagi melihat Stock Check dan Usage Log di portal Outlet. Datanya
    memang sudah ditolak server; beri izin outlet yang sesuai bila perlu.
23. Pesanan yang sudah disetujui seseorang tidak bisa dibatalkan pembuatnya lagi, dan draf FDO ikut menahan tutup harian.

**Penawaran, kasir & laporan**

24. **PO draft lama dari RFQ** masih memuat PPN 12%. Batalkan lalu terima ulang penawarannya sebelum PO dikirim ke vendor.
25. **Rekonsiliasi bank** — mutasi yang nominalnya beda lebih dari toleransi sesi (bawaan Rp 1.000) hanya bisa dicocokkan dengan alasan.
26. **Input Poin & Voucher Redemption** kini dijaga izin halamannya. Peran bawaan yang memilikinya hanya Outlet Manager; bila kasir
    memakai peran lain (mis. Outlet Staff), tambahkan empat izin di Admin › Peran: `loyalty.read`, `loyalty.transaction.create`,
    `loyalty.redemption.create`, dan `crm.view` (supaya menunya muncul). Peran buatan sendiri yang tanpa izin Outlet lain juga butuh
    `outlet.daily_sales.read` untuk membuka portal Outlet.
27. **Kategori** — kategori belanja hanya menerima akun beban, HPP, atau aset selain kas, bank, dan piutang; kategori revenue hanya akun
    pendapatan. Kategori lama yang akunnya tidak cocok tetap jalan sampai diubah: periksa di Master Data › Kategori.
28. **Forecasting** — ramalan beban kini memakai rata-rata 28 hari. Peringatan Forecast Guard bisa muncul lebih awal dari biasanya.

**Payroll, toko baru & impor**

29. **Service charge yang tertinggal** — buka HR › Compensation dan cari service charge berstatus "Dihitung" atau "Disetujui" pada bulan yang
    payroll-nya sudah diposting. Bagian karyawan itu belum pernah dibayar; bayar lewat Payment (layarnya menyebut akunnya).
    Mulai versi ini payroll bertanya dulu bila ada service charge atau insentif yang belum diposting.
30. **Akses toko** — bila pernah menambah toko, periksa di Admin › Pengguna bahwa pengguna Finance dan Owner sudah mencakup toko itu. Yang belum
    mencakup semua toko tidak melihat angka Group. Mulai versi ini sistem bertanya setiap kali toko ditambah.
31. **Impor Excel** — paling banyak 1.000 baris per berkas. Sel kosong tidak lagi menghapus data lama; kosongkan isian lewat layarnya.
    Kode yang sama dua kali dalam satu berkas ditolak, dan satuan item yang sudah punya mutasi stok tidak bisa diganti lewat impor.
    Vendor hasil impor lama tampak "nonaktif" di layarnya: impor ulang berkas yang sama untuk membetulkannya.
32. **Kasir dengan akses lebih dari satu toko** wajib memilih toko saat klaim voucher dan input poin.

**Aset, pembayaran rutin & reservasi**

33. **Penyusutan** bulan yang belum mulai ditolak. Aset yang jurnal perolehannya masih menunggu diposting belum bisa disusutkan, dilepas,
    atau direvaluasi; posting dulu jurnalnya di Finance › Jurnal.
34. **Template Payment Run** yang sudah di-Apply untuk satu bulan meminta konfirmasi bila di-Apply lagi untuk bulan yang sama. Payment yang
    dibuatnya selalu menunggu persetujuan orang lain.
35. **Reservasi** baru bisa ditandai Selesai atau Tidak Hadir pada harinya.
36. **AP Aging "Per tanggal"** untuk tanggal lampau kini menghitung hutang pada hari itu, jadi angkanya bisa berbeda dari cetakan lama.
37. **Report Builder** — Gross Profit kini pendapatan dikurangi HPP dari buku besar, sama dengan Laba Rugi. Angkanya lebih kecil dari versi
    lama yang masih memuat pajak dan service charge.

## 4u. Update — 31 keputusan pemilik (akhir Desember 2026)

Langkah sama dengan §4h (backup BSON dulu). Tidak ada `.env` baru dan tidak ada migrasi data yang perlu dijalankan manual.

**Kerjakan SEBELUM memasang**

- **Saldo awal** tiap rekening sudah dijurnal, dan *Akun GL*-nya terisi (Kas & Bank › Rekening). Saldo kas di semua layar kini diambil
  dari pembukuan, bukan ketikan. Rekening tanpa saldo awal dianggap Rp 0, sehingga setiap pembayaran meminta alasan.
- **Aturan kas kecil** yang tersimpan langsung berlaku: periksa di Admin › Business Rules › Petty cash. Bawaannya: di atas Rp 250.000
  menunggu disahkan, paling banyak Rp 500.000 per transaksi dan Rp 5 juta sebulan, foto struk wajib.
- **Orang yang harus ada:**
  - satu manajer gudang aktif yang lingkupnya memuat semua toko (mengesahkan opname dan barang kurang di jalan; manajer keuangan
    bisa menggantikannya untuk opname);
  - satu manajer untuk tiap toko, dengan tokonya dipilih di Admin › Pengguna. Manajer ber-akses "semua toko" tidak menerima
    pemberitahuan per toko;
  - satu HR yang menghitung service charge dan insentif, dan satu manajer keuangan yang menyetujuinya;
  - dua orang keuangan untuk pembatalan pembayaran, sebab pengaju tidak bisa memutus pengajuannya sendiri.
- **Tutup hari yang masih terbuka.** Hari yang belum ditutup saat pemasangan harus dihitung uang lacinya dulu.

**Izin**

1. Izin baru masuk sendiri ke peran bawaan saat aplikasi menyala. **Peran buatan sendiri** harus dicentang di Admin › Peran:

   | Pekerjaan | Izin |
   |---|---|
   | Menerima barang di lokasinya sendiri | `procurement.gr.receive` |
   | Mencatat / mengesahkan bahan terbuang | `outlet.waste.create` / `outlet.waste.approve` |
   | Mengirim / menerima antar toko | `inventory.transfer.create`, `.send`, `.receive` |
   | Memutus barang kurang di jalan | `inventory.transfer.approve_loss` |
   | Membuka penjualan yang sudah disahkan | `finance.sales.reopen` |
   | Menyetujui service charge & insentif | `finance.staff_pay.approve` |
   | Mencairkan kasbon | `finance.advance.disburse` |
   | Melihat Cash Position | `finance.cash.read` |
   | Membalas pesan dari situs | `crm.site_message.manage` |

2. Bila kasir memakai peran selain Outlet Manager, izin poin dan voucher tetap perlu ditambahkan (§4t nomor 26).

**Angka yang akan tampak berubah**

3. **Revenue** di semua layar kini tanpa service charge dan pajak, sama dengan Laba Rugi. Uang yang dibayar tamu bernama
   "Total diterima". Pemantau otomatis AI yang dibuat sebelumnya masih memakai angka lama; buat ulang bila dipakai. Petakan diskon
   voucher ke akun pendapatan. Bila dipetakan ke akun beban, Laba Rugi berbeda dari penjualan harian sebesar diskon itu.
4. **Saldo kas** bisa berubah besar pada hari pertama. Di sampingnya tampil saldo mutasi bank terakhir dan selisihnya. Bila tidak
   cocok, yang dibetulkan adalah pembukuannya.
5. **Budget toko** kini memuat semua pembelian toko: pesanan harian, PR, dan urgent purchase. Kabari manajer toko sebelum memasang.
6. **Uang yang belum disetor** — peringatannya bisa banyak di awal, karena setoran lama yang belum dicatat ikut terhitung.

**Sesudah memasang**

7. **Angka batas** — periksa di Admin › Business Rules › Control limits: opname Rp 500.000, barang kurang Rp 500.000, insentif 5%,
   kasbon 1 kali gaji, dan lama uang tertahan (tunai 2 hari, kartu/QRIS 3 hari).
   Pemilik (peran OWNER) bisa menggantinya sendiri, dan menyetujui kasbon manajer HR di Pusat Persetujuan. Izinnya sengaja sempit
   (`admin.control_limits.manage`, `executive.advance.approve`): aturan bisnis lain, payroll, dan kasbon karyawan lain tidak ikut terbuka.
8. **Kategori kas kecil** — minta keuangan memeriksa akun tiap kategori. ATK dan Lain-lain sementara masuk akun 5301.
9. **Service charge** yang dihitung dengan 22 hari dan belum dibukukan harus dihitung ulang, sesudah manajer toko mengirim hari
   kerja dan HR memeriksanya. **Skema insentif** tanpa penerima harus dibuat baru.
10. **Kasbon lama** yang disetujui tetapi belum berjurnal muncul di daftar pencairan. Yang uangnya sudah diserahkan tetap harus dicatat.
11. **WhatsApp ke tamu (Fonnte)** — sampai diaktifkan, situs tidak menjanjikan pesan WhatsApp dan member meminta sandi lewat toko.
    - Buat akun Fonnte, tambahkan perangkat, lalu pindai QR-nya dengan HP nomor perusahaan. HP itu harus tetap tersambung.
    - Di Admin › Integrations › WhatsApp isi `WHATSAPP_PROVIDER` = `fonnte` dan `FONNTE_API_TOKEN`. Jangan mengirim tokennya lewat chat.
    - Isi `PUBLIC_SITE_URL` ("Alamat situs"). Bila kosong, tautan sandi memakai alamat aplikasi dari pengaturan server.
    - Penyedia WhatsApp hanya satu untuk seluruh aplikasi: memilih Fonnte memindahkan juga pesan bot Asisten AI yang memakai Evolution.
    - Uji dengan reservasi bernomor sendiri sebelum dipakai tamu.
12. **Payroll Januari 2027** ditahan bila data pajak karyawan tahun itu belum lengkap. Lengkapi status pajak karyawan sebelum akhir
    Januari. Payroll Desember 2026 masih memakai cara lama.
    Untuk karyawan yang masuk di tengah tahun, HR harus menjawab dulu apakah ada penghasilan dari tempat lama; siapkan bukti
    potongnya bila ada.
13. **Opname bulan lalu** bisa dibuat selama buku bulan itu masih terbuka dan dibukukan di hari terakhir bulan itu. Bulan yang lebih
    lama ditolak. Jadi hitung dan sahkan opname Desember dulu, baru tutup bukunya. Opname lama yang telanjur masuk bulan yang salah
    tidak dipindahkan otomatis.
14. **Payroll yang tertahan** kini menyebut sebabnya: gaji bersih di bawah nol, gaji penyetuju sendiri yang baru berubah, service
    charge atau insentif yang penjualannya berubah. Payroll lama yang sudah dibukukan tidak dibetulkan otomatis. Sisa kasbon
    karyawan yang keluar dan tidak tertutup gaji terakhir ditagih HR, lalu dicatat lewat *Catat Lunas*.
15. **Jumlah "1.500"** di kotak jumlah barang ditanyakan dulu: 1500 atau 1,5. Beri tahu staf supaya tidak kaget.
16. **Formulir situs** dibatasi per alamat internet (10 kali per menit, 60 kali per jam) dan per nomor atau email (5 kali per jam). Bila
    Wi-Fi toko ramai, naikkan lewat `RATE_LIMIT_PUBLIC_FORM` dan `RATE_LIMIT_PUBLIC_FORM_HOUR` di `.env`.

## 5. Backup

`install.sh` memasang backup harian `fnb-erp-backup` (cron 02:30, log `/var/log/fnb-erp-backup.log`) ke
`/var/backups/fnb-erp` (logika di `deploy/backup.sh`), retensi bertingkat: harian 14 · mingguan 8 (`weekly/`) ·
bulanan 6 (`monthly/`, hard link — tidak memakan disk dua kali); ubah lewat `BACKUP_KEEP_DAILY/WEEKLY/MONTHLY` di `.env`.
Sebelum dump sisa disk dicek (`BACKUP_MIN_FREE_MB`); gagal → alarm ops (Telegram `TELEGRAM_OPS_CHAT_ID`) + ping `/fail`
ke `BACKUP_PING_URL` bila diisi. Jalankan manual kapan saja: `sudo fnb-erp-backup`.

- `db-<waktu>.archive.gz` — replica set: `mongodump --archive --gzip --oplog` (seluruh instance MongoDB ERP — isinya
  database ERP; sesudah pemulihan `--swap` juga database sebelumnya sampai `--drop-old`, §5b — plus oplog selama dump).
  Hasilnya **konsisten titik-waktu**: dulu dump per koleksi bisa setengah (mis. hutang ada tanpa GR) bila ada tulisan
  saat backup berjalan (audit R4-33). MongoDB masih standalone → `--db <DB_NAME>` seperti dulu (`DB_NAME` dibaca dari
  `.env` saat backup jalan). Ditulis ke `….part` lalu diganti nama, sehingga arsip yang tampak selalu utuh.
- `uploads-<waktu>.tar.gz` — folder upload.
- **`.env` tidak ikut** (audit S-24, keputusan pemilik): berisi `JWT_SECRET` & `SECRETS_ENCRYPTION_KEY`. Simpan salinannya
  **terpisah** di tempat aman (password manager/brankas pemilik), bukan di folder yang sama dengan arsip data. Update
  `install.sh` menghapus salinan `env-*` yang dibuat versi lama dari folder backup (`.env` asli tidak disentuh).
- Backup masih di server yang sama (keputusan pemilik; salinan luar server belum otomatis) — salin `db-*` & `uploads-*`
  ke luar server secara berkala.

Tanpa `install.sh`, setara dengan:

```bash
docker compose exec -T mongo mongodump --archive --gzip --oplog > backup-db-$(date +%F).archive.gz   # replica set
docker compose exec -T backend tar czf - -C /data uploads > backup-uploads-$(date +%F).tar.gz
```

### Pulihkan backup harian

**Cara yang dianjurkan: pulihkan ke database BARU lalu alihkan** — `sudo fnb-erp-restore-drill --swap` (§5b). Database
lama tetap utuh sebagai jalan kembali, hasil pulih diverifikasi dulu sebelum aplikasi dialihkan.

Cara lama — menimpa database aktif di tempat (hanya bila database aktif memang sudah rusak/terhapus dan ruang disk tidak
cukup untuk salinan kedua). Hentikan tulis dulu:

```bash
cd /opt/fnb-erp
sudo docker compose stop backend
sudo docker compose exec -T mongo mongorestore --archive --gzip --drop --oplogReplay < /var/backups/fnb-erp/db-<waktu>.archive.gz
sudo docker compose start backend
```

`--oplogReplay` memutar ulang tulisan yang terjadi selama dump → isi database = keadaan saat dump selesai. Arsip dari
sebelum replica set (tanpa oplog) — atau bila `mongorestore` menolak opsi itu — ulangi tanpa `--oplogReplay` (hasilnya
seperti backup lama). Ke server baru: `install.sh --data restore --restore-file …` (bagian "Cara cepat"); arsip
`--oplog` diterima, oplog-nya tidak diputar.

### Backup & pulihkan dari aplikasi (Admin → Monitoring → Data management → Backup & Pulihkan)

- **Unduh backup** membuat `fnb-backup-<db>-<waktu>.tar.gz`: BSON asli (tanggal, `_id`, Decimal128 utuh — *lossless*),
  tata letak `mongodump`: `dump/<db>/<koleksi>.bson` + `.metadata.json` (index), plus `manifest.json` (jumlah dokumen
  per koleksi). Isi: semua koleksi aktif di registri `backend/core/collections.py` + koleksi arsip `*_archive`; cache
  tidak ikut. Bukan snapshot transaksional — jalankan saat sepi. File upload **tidak** ikut (pakai backup upload di atas).
- Bisa dipulihkan tanpa aplikasi, dengan alat resmi MongoDB (index ikut dibuat dari metadata):

  ```bash
  tar xzf fnb-backup-fnb_erp-20261212-101500.tar.gz
  mongorestore --uri "mongodb://localhost:27017" --drop --dir dump/
  # ke database lain: tambahkan --nsFrom 'fnb_erp.*' --nsTo 'fnb_erp_uji.*'
  # di VPS: docker compose cp dump mongo:/tmp/dump && docker compose exec mongo mongorestore --drop --dir /tmp/dump
  ```
- **Pulihkan** (unggah `.tar.gz` + ketik `PULIHKAN`) mengganti isi setiap koleksi yang ada di file (kosongkan lalu
  isi ulang, `_id` dipertahankan; termasuk user & pengaturan). Arsip divalidasi penuh lebih dulu (path aman, tanpa
  symlink, hanya file `dump/<db>/…`, BSON utuh); koleksi yang tidak terdaftar dilewati dan dilaporkan. Index **tidak**
  dipulihkan dari metadata — index milik aplikasi (`ensure_indexes` saat backend start) tetap dipakai. Setelah
  memulihkan, sebaiknya `docker compose restart backend`. Pengaturan terenkripsi (API key integrasi) hanya terbaca bila
  `SECRETS_ENCRYPTION_KEY`/`.app_secret` sama dengan server asal.
- Sebelum memulihkan, aplikasi otomatis membackup koleksi yang akan diganti ke `BACKUP_DIR/pre-restore/`
  (3 terbaru disimpan; bisa diunduh dari tabel "Backup sebelum pemulihan").
- `BACKUP_DIR`: di docker-compose volume `backups` → `/data/backups` (juga tempat file sementara); lokal default
  `backend/backups/` (di-.gitignore). Tidak boleh di dalam `UPLOAD_DIR` (folder data aplikasi; jangan dicampur arsip backup).
  Batas isi arsip saat memulihkan: `BACKUP_MAX_RESTORE_GB` (default 20).
- Pulihkan tanpa menimpa database aktif (dianjurkan untuk pemulihan sungguhan): salin file ke server lalu
  `sudo fnb-erp-restore-drill --swap --archive /path/fnb-backup-….tar.gz` (§5b) — dipulihkan ke database baru,
  diverifikasi (jumlah per koleksi = `manifest.json`), baru dialihkan; database lama tetap ada untuk rollback.
- Backup harian `fnb-erp-backup` (`mongodump --archive`) tidak diunggah lewat menu ini — pulihkan dengan
  `fnb-erp-restore-drill --swap` (§5b) atau `mongorestore` seperti "Pulihkan backup harian" di atas. Di belakang nginx (mode "VPS bersama") unggahan dibatasi
  `client_max_body_size 25m` dan waktu tunggu 300 dtk; untuk database besar pakai `mongorestore`.
- Ekspor JSON/Excel di tab Ekspor data hanya untuk **analisis** (tanggal & ID menjadi teks) — bukan backup.

## 5b. Latihan pulih & pulihkan ke database baru

Backup yang tidak pernah dicoba dipulihkan belum terbukti (audit data 2026-12-12 P1-14 / L-21). `deploy/restore-drill.sh`
(dipasang `install.sh` sebagai `fnb-erp-restore-drill`) **selalu memulihkan ke database baru** — database aktif tidak
pernah ditimpa — lalu memverifikasi hasilnya dengan `backend/scripts/restore_drill.py` (di dalam container backend):

1. log `mongorestore`: 0 dokumen gagal, dan **jumlah dokumen per koleksi** di arsip = jumlah di database hasil pulih
   (arsip aplikasi `.tar.gz`: dibandingkan dengan `manifest.json`);
2. pembanding database aktif: koleksi yang berisi di DB aktif tetapi kosong di hasil pulih → peringatan;
3. **jurnal posted seimbang** (tiap jurnal Dr = Cr dengan toleransi 0,01 dan ≥ 2 baris — kontrol yang sama dengan invarian
   data harian);
4. ada pengguna aktif (bisa login);
5. ringkasan `schema_diagnose` (§5a; kunci kembar, referensi yatim, tipe campur) → peringatan.

Gagal pada 1, 3 atau 4 = **GAGAL**. Laporan hanya berisi nama koleksi & angka (tanpa isi dokumen).

**Latihan triwulanan (otomatis).** Cron `/etc/cron.d/fnb-erp-restore-drill` (1 Jan/Apr/Jul/Okt 04:15, sesudah backup
02:30): arsip `db-*.archive.gz` terbaru → database sementara `fnb_erp_drill` → verifikasi → laporan → database sementara
dihapus. Aplikasi tetap jalan, database aktif hanya dibaca (pembanding). Butuh ruang disk kosong ±1,5× ukuran database.

```bash
sudo fnb-erp-restore-drill                                  # latihan sekarang (arsip harian terbaru)
sudo fnb-erp-restore-drill --archive /var/backups/fnb-erp/db-2026-12-12-0230.archive.gz
sudo fnb-erp-restore-drill --archive fnb-backup-fnb_erp-20261212-101500.tar.gz   # unduhan Admin › Data management
sudo fnb-erp-restore-drill --keep                           # database sementara tidak dihapus (untuk diperiksa)
```

- Ringkasan satu baris per jalan: `/var/log/fnb-erp-restore-drill.log` (`drill LULUS`/`GAGAL`); laporan lengkap:
  `/var/log/fnb-erp-restore-drill/<waktu>-<mode>.txt` (hanya root); keluaran cron: `/var/log/fnb-erp-restore-drill-cron.log`.
  Exit 0 lulus · 1 gagal · 2 prasyarat (arsip tidak ada, MongoDB mati, image lama). Cek log ini tiap awal triwulan;
  latihan GAGAL = backup belum bisa diandalkan — perbaiki sebelum benar-benar dibutuhkan.
- "Image backend belum memuat scripts/restore_drill.py" → update aplikasi dulu (`sudo bash deploy/install.sh`).

**Pemulihan sungguhan (`--swap`).** Database rusak, data terhapus massal, dsb.:

```bash
sudo fnb-erp-restore-drill --swap                           # arsip harian terbaru; atau --archive FILE
```

1. Backend **berhenti** (tidak ada tulisan yang hilang diam-diam selama pemulihan); web tetap menampilkan halaman.
2. Arsip dipulihkan ke database baru `fnb_erp_rYYYYmmddHHMM`, lalu diverifikasi seperti latihan. Gagal → database baru
   dihapus, backend jalan lagi dengan database lama (tidak ada yang berubah).
3. Lulus → `.env`: `DB_NAME=fnb_erp_r…` dan `DB_NAME_PREVIOUS=<database lama>`, backend dibuat ulang
   (`docker compose up -d backend`) dan ditunggu sehat. Tidak sehat dalam 5 menit → otomatis kembali ke database lama.
4. Cek aplikasi (login, beberapa transaksi terakhir). Kembali ke database lama: `sudo fnb-erp-restore-drill --rollback`
   (tulisan sejak swap tetap di database hasil pulih, tidak ikut pindah).
5. Hasil diterima → `sudo fnb-erp-restore-drill --drop-old` menghapus database sebelumnya (wajib sebelum `--swap`
   berikutnya; selama masih ada, backup harian ikut memuatnya sehingga arsip lebih besar).

Catatan:
- Data **sesudah waktu backup tidak ikut** — tetap ada di database lama; catat ulang bila perlu sebelum `--drop-old`.
- Saat ganti nama database, **oplog di arsip tidak diputar** (`--oplogReplay` tidak dipakai bersama `--nsFrom/--nsTo`
  agar tidak pernah menulis ke database aktif). Hasilnya = isi tiap koleksi saat koleksi itu di-dump (backup 02:30, saat
  sepi). Butuh titik-waktu persis → cara lama di "Pulihkan backup harian" (§5) dengan `--oplogReplay`.
- Arsip harian dari sebelum swap memuat database dengan nama lama → `--source-db fnb_erp` (bawaan: `DB_NAME` aktif).
  Skrip memperingatkan bila 0 dokumen dipulihkan.
- Upload (foto/struk) tidak termasuk — pulihkan dari `uploads-*.tar.gz` bila perlu (§3A). `.env` tidak ada di backup
  (S-24) — kunci `SECRETS_ENCRYPTION_KEY` lama tetap di `.env` server ini.
- Backup masih **lokal** di server yang sama (keputusan pemilik; salinan luar server belum otomatis). Latihan ini
  membuktikan arsip bisa dipulihkan, bukan bahwa arsip selamat bila disk/VPS hilang.
- Tanpa `install.sh`: `sudo bash deploy/restore-drill.sh --help` (folder instalasi = folder induk skrip, atau `--app-dir`).

## 5a. Diagnosa skema data (baca-saja)

`backend/scripts/schema_diagnose.py` memeriksa database **tanpa menulis apa pun**: jumlah dokumen, ukuran & index per
koleksi (dibandingkan dengan registri `core/collections.py`), tipe field campur pada sampel dokumen terbaru (mis.
`created_at` teks vs tanggal, nominal teks vs angka), field ganda (`active`/`is_active`, nama ganda `fixed_assets`),
referensi yatim (`outlet_id`, `vendor_id`, `created_by`, …), pemakaian index (`$indexStats`), format timestamp, dan
koleksi lama/hantu. Laporan hanya berisi **nama, tipe, dan angka** — tanpa isi dokumen (email, telepon, nama,
nominal, id) — sehingga aman ditempel ke chat. Latar: `docs/audit/AUDIT_DATA_SCHEMA_2026-12-11.md` §1A & tahap P0.

Di VPS (setelah update aplikasi, dari folder instalasi):

```bash
cd /opt/fnb-erp && sudo docker compose exec -T backend python scripts/schema_diagnose.py > schema-report.md
```

- Versi JSON (data sama, lebih rinci): tambahkan `--out -` dan simpan ke `schema-report.json`.
- Image belum dibangun ulang dengan skrip ini? Jalankan langsung dari kode di host:
  `sudo docker compose exec -T backend python - < backend/scripts/schema_diagnose.py > schema-report.md`
- Opsi: `--sample 500` (dokumen terbaru per koleksi, maks. 5000), `--max-time-ms 30000` (batas per query),
  `--time-budget 900` (batas total, detik), `--only koleksi1,koleksi2`, `--no-full-scan`.
- Hitungan `$indexStats` direset saat MongoDB restart — jalankan setelah server dipakai beberapa hari agar daftar
  "index tidak pernah dipakai" bermakna.

Lokal (koneksi dari `backend/.env`):

```bash
cd backend && python scripts/schema_diagnose.py > schema-report.md
```

## 6. Variasi

- **Uji di komputer sendiri tanpa domain:** di `.env` isi `SITE_ADDRESS=:80`, `HTTP_PORT=8080`,
  `CORS_ORIGINS=http://localhost:8080`, lalu buka `http://localhost:8080`.
- **HTTPS ditangani pihak lain** (Cloudflare proxy, load balancer, nginx di host): `SITE_ADDRESS=:80`, arahkan
  proxy tersebut ke port `HTTP_PORT`, dan tambah `TRUSTED_PROXY_HOPS` sebanyak proxy tambahan di depan Caddy
  (Cloudflare → `TRUSTED_PROXY_HOPS=2`) agar rate limit membaca IP pengguna yang benar. Proxy di depan wajib
  meneruskan header `Host` asli.
- **Tanpa Docker:** prinsipnya sama — sajikan hasil `yarn build` (dengan `REACT_APP_BACKEND_URL` kosong) dan
  teruskan `/api` (+ `/uploads/aurora-erpfnb/public/` bila perlu) ke `uvicorn server:app --port 8001` di domain yang
  sama (lihat `deploy/Caddyfile` & §4b; folder upload jangan disajikan langsung).
  Jalankan backend **satu proses** (tanpa `--workers`) — scheduler & task AI berjalan di proses backend. Bila tetap
  memakai beberapa proses/server, job terjadwal tidak dijalankan dobel (kunci per tick di `scheduler_locks`).

## 6a. VPS bersama (sudah ada situs/project lain)

Cek dulu VPS-nya — script ini **hanya membaca**, tidak mengubah apa pun:

```bash
curl -fsSL https://raw.githubusercontent.com/pandeyoga/ERPFNB/main/deploy/check-vps.sh -o check-vps.sh
sudo bash check-vps.sh | tee vps-report.txt
```

- **Port 80 & 443 bebas** → pakai `install.sh` biasa (Caddy mengurus HTTPS). Container ERP berdiri sendiri
  (project `fnb-erp`, volume `fnb-erp_*`, MongoDB tidak dibuka ke luar) sehingga tidak menyentuh project lain.
- **Port 80/443 dipakai nginx di host** (mis. situs/project lain + certbot) → `install.sh` mendeteksinya dan memasang
  ERP **di belakang nginx itu** secara otomatis (atau paksa dengan `--behind-nginx`):
  container ERP di port lokal `127.0.0.1:8090` (port bebas pertama), blok server baru
  `/etc/nginx/sites-available/fnb-erp.conf` khusus domain ERP, HTTPS lewat `certbot --nginx`. Konfigurasi situs lain
  tidak diubah: `nginx -t` dijalankan sebelum & sesudah — bila konfigurasi yang ada sedang error, atau blok ERP
  ditolak, script berhenti dan nginx dibiarkan seperti semula; domain yang sudah dipakai situs lain ditolak. Saat
  update, blok nginx ERP tidak ditimpa. Diuji di CI bersama situs lain di nginx yang sama.

  ```bash
  sudo bash install.sh --domain erp.perusahaan.com --email owner@perusahaan.com
  ```

- **Port 80/443 dipakai apache atau proxy dalam Docker** (Traefik, Nginx Proxy Manager, Coolify) → `install.sh`
  berhenti sebelum mengubah apa pun. Pasang manual di belakang proxy tersebut:

1. `.env` (salin dari `deploy/env.production.example`), selain secret wajib:

   ```bash
   SITE_ADDRESS=:80              # Caddy hanya HTTP; HTTPS ditangani proxy yang ada
   BIND_ADDR=127.0.0.1           # port ERP hanya bisa diakses dari server ini (Docker melewati ufw!)
   HTTP_PORT=8080                # port bebas (lihat hasil check-vps.sh)
   HTTPS_PORT=8443               # tidak dipakai, cukup port bebas
   CORS_ORIGINS=https://erp.contoh.com
   COOKIE_SECURE=true
   TRUSTED_PROXY_HOPS=2          # nginx + Caddy → IP pengguna asli terbaca (rate limit login per pengguna)
   ```

2. `docker compose up -d --build`
3. Arahkan proxy ke `http://127.0.0.1:8080` dengan header berikut (contoh dalam format nginx — sama dengan blok yang
   dibuat `install.sh` di mode nginx):

   ```nginx
   server {
       listen 80;
       server_name erp.contoh.com;
       client_max_body_size 25m;
       location / {
           proxy_pass http://127.0.0.1:8080;
           proxy_set_header Host $host;                                  # wajib: cek CSRF same-origin
           proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
           proxy_set_header X-Forwarded-Proto $scheme;
           proxy_read_timeout 300s;                                      # laporan/AI yang lama
       }
   }
   ```

   Proxy dalam Docker (Nginx Proxy Manager, Traefik, Coolify): arahkan ke `http://<IP-host>:8080` (atau
   `host.docker.internal`) dan kosongkan `BIND_ADDR` bila container proxy tidak bisa menjangkau 127.0.0.1 host —
   lalu tutup port 8080 dari internet di firewall penyedia VPS.
4. RAM: build pertama memakai hingga ±3 GB. Di VPS yang sibuk, jalankan saat sepi atau tambah swap agar project lain
   tidak terkena OOM.

## 7. Masalah yang sering muncul

| Gejala | Penyebab & solusi |
|---|---|
| `docker compose up` berhenti: "Isi JWT_SECRET di .env" | Variabel wajib belum diisi di `.env`. |
| Simpan data gagal **403 `CSRF_ORIGIN_MISMATCH`** | Frontend dibuka dari domain lain dari API, atau proxy di depan tidak meneruskan header `Host`. |
| Setelah login kembali ke halaman login | Diakses lewat `http://` (bukan HTTPS) sementara `COOKIE_SECURE=true`. Pakai domain + HTTPS; hanya untuk uji via `http://<IP>` set `COOKIE_SECURE=false`. |
| Situs tidak bisa dibuka, log Caddy menyebut ACME/sertifikat | DNS belum mengarah ke server atau port 80/443 tertutup firewall. Cek `docker compose logs web`. |
| Backend tidak "healthy" | `docker compose logs backend` — biasanya `.env` salah atau MongoDB belum siap. |
| `docker compose up` berhenti: container mongo "unhealthy" | Replica set belum PRIMARY / `rs.initiate` gagal. `docker compose logs mongo`, `docker compose exec mongo mongosh --eval 'rs.status()'` — lihat §4a (rollback). |
| Log backend: "MongoDB tanpa dukungan transaksi" · `/api/health` `db_transactions: false` | MongoDB masih standalone: alur uang berjalan tanpa atomisitas. Jalankan ulang `install.sh` (upgrade §4a). |
| API key integrasi tiba-tiba kosong, atau semua kode 2FA ditolak | `SECRETS_ENCRYPTION_KEY` berubah. Kembalikan nilai lama; bila tidak ada, isi ulang key di Admin → Integrations dan reset 2FA (`docker compose exec backend python -m scripts.mfa_reset --email <email>`, `docs/RUNBOOK.md` §3). |
| 2FA wajib tidak berlaku, log: "MFA_REQUIRED_ROLES memuat peran tak dikenal" | Kode peran salah ketik di `.env`. Perbaiki sesuai kode yang disebut di log, atau isi di Admin → Integrations → Lainnya. |
| Fitur AI menjawab "AI tidak aktif" | Isi `ANTHROPIC_API_KEY` di `.env` atau Admin → Integrations → AI (Claude). |
