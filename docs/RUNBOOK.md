# Runbook insiden — FnB Group ERP

Pegangan cepat saat ada masalah di server produksi. Detail instalasi & pemulihan: `docs/DEPLOY.md` (§5 backup, §5b
pulihkan ke database baru, §7 masalah umum). Semua perintah di server, folder instalasi bawaan `/opt/fnb-erp`.

## Kontak & sasaran pemulihan (isi oleh pemilik)

| Peran | Nama | Kontak |
|---|---|---|
| Pemilik / pengambil keputusan | ‹isi› | ‹telp/WA› |
| Admin teknis (akses root VPS) | ‹isi› | ‹telp/WA› |
| Penyedia VPS / domain (DNS) | ‹isi› | ‹portal + no. tiket› |

- **RPO** (data maksimal yang boleh hilang): ‹isi, mis. 24 jam› — backup harian 02:30 (`/var/backups/fnb-erp`).
- **RTO** (lama maksimal aplikasi mati): ‹isi, mis. 4 jam›.
- Pemantau luar (healthchecks.io/sejenis): `HEALTHCHECK_PING_URL` (heartbeat tiap 5 menit) & `BACKUP_PING_URL` (backup
  harian) di `.env`. Alarm internal (job gagal, backup gagal) → notifikasi Super Admin + `TELEGRAM_OPS_CHAT_ID`.

## Pemeriksaan pertama (selalu)

```bash
cd /opt/fnb-erp
sudo docker compose ps                         # mongo/backend/web harus "running (healthy)"
curl -fsS http://127.0.0.1/api/health          # mode nginx: curl -H "Host: <domain>" http://127.0.0.1/api/health
sudo docker compose logs --tail=200 backend    # juga: mongo, web
df -h / /var/lib/docker /var/backups/fnb-erp   # disk
sudo tail -20 /var/log/fnb-erp-backup.log      # backup terakhir: "backup OK" / "backup GAGAL"
```

## 1. VPS / backend mati

1. VPS tidak menjawab (ping/SSH) → hubungi penyedia VPS, cek konsol mereka (reboot, kuota habis, tagihan).
2. Container berhenti → `sudo docker compose up -d` (aman: data di volume). Jangan `docker compose down -v` (`-v` = hapus data).
3. Backend restart terus → `sudo docker compose logs backend`: biasanya `.env` salah (variabel wajib kosong) atau mongo
   belum sehat (`sudo docker compose logs mongo`; replica set: `DEPLOY.md` §4a).
4. Server tidak bisa dipakai lagi → server baru: `install.sh --data restore --restore-file <db-*.archive.gz>` dengan
   `SECRETS_ENCRYPTION_KEY` lama (`DEPLOY.md` "Cara cepat"), lalu arahkan DNS. Tanpa kunci lama, semua akun ber-2FA tidak
   bisa login → "2FA: tidak ada yang bisa masuk" di §3.

## 2. Database korup / data terhapus — pulihkan

1. Hentikan kerusakan lebih lanjut: `sudo docker compose stop backend`.
2. Pilih arsip: `ls -lt /var/backups/fnb-erp/ /var/backups/fnb-erp/weekly /var/backups/fnb-erp/monthly`.
3. Pulihkan ke database BARU (database lama tetap ada sebagai jalan kembali):
   `sudo fnb-erp-restore-drill --swap --archive /var/backups/fnb-erp/db-<waktu>.archive.gz`
4. Cek aplikasi; salah arsip → `sudo fnb-erp-restore-drill --rollback`; sudah benar → `sudo fnb-erp-restore-drill --drop-old`.
5. Catat data yang hilang sejak backup (input ulang dari bukti fisik/POS).

## 3. Secret bocor (rotasi)

| Secret | Tindakan |
|---|---|
| `JWT_SECRET` | Buat baru (`openssl rand -hex 32`) → ganti di `/opt/fnb-erp/.env` → `sudo docker compose up -d backend`. Semua sesi login berakhir (pengguna login ulang). |
| `ANTHROPIC_API_KEY` | Cabut di console.anthropic.com → buat kunci baru → Admin › Integrations › AI (Claude) (atau `.env` + restart backend). |
| Token bot (Telegram/WhatsApp/Resend/Twilio/Meta/Fonnte) | Cabut di penyedia (Telegram: @BotFather `/revoke`) → isi token baru di Admin › Integrations. Webhook secret ikut diganti. |
| Password pengguna | Admin › Pengguna: reset password akun terdampak; cek Audit Log aktivitas akun itu. |
| `SECRETS_ENCRYPTION_KEY` | Jangan diganti sembarangan — mengenkripsi kunci integrasi **dan rahasia 2FA** di database. Setelah diganti, kode autentikator **dan kode pemulihan semua akun ber-2FA ditolak**. Bila bocor: ganti di `.env` → `sudo docker compose up -d backend` → reset 2FA satu Super Admin dari server (di bawah) → isi ulang SEMUA kunci di Admin › Integrations → reset 2FA akun lain di Admin › Users › *Reset 2FA*, lalu semua mengaktifkan 2FA lagi. |

**2FA: tidak ada yang bisa masuk** (kunci enkripsi hilang/diganti, atau HP + kode pemulihan Super Admin hilang):

1. Kunci lama masih ada → kembalikan ke `.env`, `sudo docker compose up -d backend`. Selesai, 2FA lama berlaku lagi.
2. Kunci hilang → reset satu akun Super Admin dari server (menghapus 2FA akun itu, mengakhiri sesinya, tercatat di Audit Log;
   password tidak berubah):
   `cd /opt/fnb-erp && sudo docker compose exec backend python -m scripts.mfa_reset --email <email> --reason "<alasan>"`
   Backend menolak start karena kunci kosong → buat kunci baru dulu di `.env` (`openssl rand -base64 32 | tr '+/' '-_'`).
3. Masuk dengan password, reset 2FA akun lain di Admin › Users, lalu aktifkan lagi 2FA di Keamanan Akun.

Tanda di log backend: `SECRETS_ENCRYPTION_KEY tidak cocok dengan rahasia 2FA: N dari M akun 2FA TIDAK BISA LOGIN`.

Setelah rotasi: periksa `git log`/riwayat chat agar secret tidak tertulis di repo; catat insiden (waktu, cakupan).

## 4. Biaya AI melonjak

1. Tombol darurat: **Pengaturan AI** (`/ai/settings`) → matikan "AI aktif" — semua fitur AI berhenti seketika.
   Alternatif lewat server: `FEATURE_AI_ENABLED=false` di `.env` → `sudo docker compose up -d backend`.
2. Hanya ingin menahan aksi tulis agen: matikan "Aksi tulis oleh AI" di halaman yang sama.
3. Cari penyebab: biaya & jumlah panggilan bulan ini di Pengaturan AI, otomasi berulang di **Monitor & Otomasi**
   (`/ai/automations`), lalu atur anggaran bulanan (peringatan) sebelum menyalakan lagi. Kunci dicurigai bocor → §3.

## 5. Rollback rilis

1. Backup dulu: `sudo fnb-erp-backup`.
2. Kembali ke commit sebelumnya lalu bangun ulang tanpa `git pull`:
   `cd /opt/fnb-erp && sudo git log --oneline -5 && sudo git checkout <commit-lama>`
   `sudo bash deploy/install.sh --no-update`
3. Rilis yang menjalankan migrasi data (lihat catatan rilis di `DEPLOY.md` §4c–§4p) bisa tidak kompatibel mundur — ikuti
   catatan rollback rilis itu (mis. `MONEY_SEN_REPAIR`), atau pulihkan backup sebelum update (§2).
4. Kembali ke versi terbaru: `sudo git checkout main && sudo bash deploy/install.sh`.

## 6. Disk penuh

1. Lihat pemakaian: `df -h`, `sudo du -sh /var/backups/fnb-erp /var/lib/docker`, `sudo docker system df`.
2. Bersihkan image/cache build lama: `sudo docker image prune -f && sudo docker builder prune -f` (TIDAK `volume prune`).
3. Backup: kurangi retensi di `.env` (`BACKUP_KEEP_DAILY`=14, `BACKUP_KEEP_WEEKLY`=8, `BACKUP_KEEP_MONTHLY`=6) atau
   pindahkan arsip lama ke luar server; jangan hapus satu-satunya arsip terbaru. Backup menolak jalan bila disk kurang (alarm).
4. Log container sudah dibatasi (5 × 20 MB per container, `docker-compose.yml`). Log host: `sudo journalctl --vacuum-size=200M`.
5. Tambah disk di penyedia VPS bila pemakaian data memang tumbuh.

## 7. Sertifikat HTTPS gagal

1. `sudo docker compose logs web | grep -i -E "acme|certificate|tls"`.
2. Penyebab umum: A record domain tidak mengarah ke IP server, port 80/443 ditutup firewall/penyedia, batas Let's Encrypt.
   Cek: `dig +short <domain>`, `sudo ss -ltnp | grep -E ':80|:443'`.
3. Setelah diperbaiki: `sudo docker compose restart web` (sertifikat di volume `caddy_data` — jangan dihapus).
4. Mode di belakang nginx (VPS bersama): sertifikat dipegang certbot → `sudo certbot renew --dry-run`, `sudo nginx -t`.

## 8. Backup gagal (alarm "Backup harian gagal")

`sudo tail -50 /var/log/fnb-erp-backup.log` → baris "backup GAGAL: langkah '…'" menunjukkan langkahnya (cek sisa disk,
mongodump, arsip upload). Perbaiki penyebab (disk §6, mongo/backend §1), lalu `sudo fnb-erp-backup` dan pastikan
"backup OK". Latihan pulih triwulanan: `sudo fnb-erp-restore-drill` (hasil `/var/log/fnb-erp-restore-drill.log`).
