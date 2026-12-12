# Deploy FnB Group ERP ke server sendiri

Aplikasi tidak lagi bergantung pada platform Emergent. Deploy standar memakai **Docker Compose** di satu server
Linux (VPS) dengan tiga container:

```
browser ──HTTPS──▶ web (Caddy)
                     ├─ /            → build React (statis)
                     ├─ /api/*                          ─┐
                     └─ /uploads/aurora-erpfnb/public/* ─┴─▶ backend (FastAPI :8001) ──▶ mongo (MongoDB 7)
```

(`/uploads/...` lain dijawab 404 oleh Caddy — lampiran privat tidak pernah tersaji statis; lihat §4a.)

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
Docker + Compose, kode di `/opt/fnb-erp`, `.env` dengan secret acak, build & jalan, HTTPS otomatis, isi database,
backup harian ke `/var/backups/fnb-erp` (14 hari). Password Super Admin dibuat acak, ditampilkan sekali dan disimpan
di `/root/fnb-erp-admin.txt` — ganti setelah login lalu hapus berkas itu.

- **Update:** `sudo bash /opt/fnb-erp/deploy/install.sh` (tarik kode terbaru, build ulang; `.env` & data tetap).
- **Tanpa pertanyaan:** `sudo bash install.sh --domain erp.contoh.com --email owner@contoh.com --yes`
- **Pindah dari server lama:** `sudo bash install.sh --data restore --restore-file /root/erp.archive.gz`
  (arsip dari `mongodump --archive --gzip`; isi kunci `.app_secret` lama saat ditanya agar API key integrasi terbaca).
- Opsi lengkap: `bash install.sh --help`. Script ini diuji ujung-ke-ujung di CI (instal, update, backup → pulihkan, demo).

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
tempat aman** — bila hilang atau berganti, key integrasi harus diisi ulang (aplikasi tetap jalan).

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
isi ulang key di Admin → Integrations.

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

Tekan Enter untuk konfirmasi. **Script ini menghapus data di database `DB_NAME`** — jangan jalankan pada data
asli. Akun demo memakai password publik `Demo@2026` (daftar di `docs/LOCAL_SETUP.md` §8) — di server yang bisa
diakses publik segera ganti dengan password acak untuk semua akun (dicetak sekali):

```bash
docker compose exec backend python -m seed.seed_production --reset-all-passwords
```

## 4. Update aplikasi

```bash
git pull
docker compose up -d --build
```

Data aman di volume Docker (`mongo_data`, `uploads`, `secrets`, `backups`, `caddy_data`). Jangan jalankan
`docker compose down -v` — opsi `-v` menghapus volume beserta datanya.

## 4a. Penyimpanan berkas (upload)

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

## 5. Backup

Simpan rutin (mis. lewat cron harian) ke luar server:

```bash
# database
docker compose exec -T mongo mongodump --archive --gzip --db fnb_erp > backup-db-$(date +%F).archive.gz
# file upload
docker compose exec -T backend tar czf - -C /data uploads > backup-uploads-$(date +%F).tar.gz
```

Simpan juga berkas `.env` (berisi `JWT_SECRET` dan `SECRETS_ENCRYPTION_KEY`) di tempat aman.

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
- Backup harian `fnb-erp-backup` (`mongodump --archive`) tidak diunggah lewat menu ini — pulihkan dengan
  `mongorestore --archive --gzip --drop` seperti §3A. Di belakang nginx (mode "VPS bersama") unggahan dibatasi
  `client_max_body_size 25m` dan waktu tunggu 300 dtk; untuk database besar pakai `mongorestore`.
- Ekspor JSON/Excel di tab Ekspor data hanya untuk **analisis** (tanggal & ID menjadi teks) — bukan backup.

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
  sama (lihat `deploy/Caddyfile` & §4a; folder upload jangan disajikan langsung).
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
| API key integrasi tiba-tiba kosong | `SECRETS_ENCRYPTION_KEY` berubah. Kembalikan nilai lama, atau isi ulang key di Admin → Integrations. |
| Fitur AI menjawab "AI tidak aktif" | Isi `ANTHROPIC_API_KEY` di `.env` atau Admin → Integrations → AI (Claude). |
