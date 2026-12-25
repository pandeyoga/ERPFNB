#!/usr/bin/env bash
# Uji ujung-ke-ujung deploy/install.sh di runner CI (Docker asli, MongoDB asli, tanpa domain → http://localhost):
#   1. instal baru: database kosong + Super Admin → login & /api/auth/me; MongoDB replica set rs0 + transaksi aktif;
#      validator *_sen (ADR-0015) menolak float; header keamanan halaman SPA (CSP, Permissions-Policy, tanpa HSTS di
#      http) & jalur SSE chat agen tanpa buffering
#   2. jalankan ulang (update): .env/secret tidak berubah, data tetap, login tetap jalan
#   3. backup harian (fnb-erp-backup, mongodump --oplog, tanpa .env; retensi mingguan/bulanan = hard link; disk kurang →
#      gagal + alarm Super Admin) → pulihkan ke instalasi baru → login akun lama
#   3b. latihan pulih (fnb-erp-restore-drill → DB sementara, verifikasi, dihapus) → pulihkan ke DB BARU + swap DB_NAME
#       → login → rollback → hapus DB lama (P1-14)
#   4. instal baru dengan data demo → password demo publik (Demo@2026) sudah tidak berlaku
#   4b. upgrade instalasi lama: mongo compose standalone berisi data → update → backup pra-upgrade + replica set rs0
#   5. VPS bersama: nginx situs lain sudah memegang port 80 → ERP otomatis di belakang nginx (port lokal 127.0.0.1),
#      situs lain tetap jalan, login lewat nginx, IP pengguna terbaca benar, update tidak mengubah blok nginx
set -Eeuo pipefail
cd "$(dirname "$0")/../.."
CRED=/root/fnb-erp-admin.txt

# inst [VAR=nilai ...] [opsi install.sh] — variabel dikirim eksplisit (sudo -E tidak selalu meneruskan env)
inst()  {
  local envs=(PUBLIC_IP=localhost SKIP_GIT_UPDATE=1 ASSUME_YES=1)
  while [[ "${1:-}" == *=* ]]; do envs+=("$1"); shift; done
  sudo env "${envs[@]}" bash deploy/install.sh "$@"
}
cred()  { sudo sed -n "s/^$1 *: //p" "$CRED"; }
login() {  # login EMAIL PASSWORD → email pengguna dari /api/auth/me
  local tok
  tok=$(curl -fsS -X POST http://localhost/api/auth/login -H 'content-type: application/json' \
          -d "{\"email\":\"$1\",\"password\":\"$2\"}" | python3 -c 'import sys,json;print(json.load(sys.stdin)["data"]["access_token"])')
  curl -fsS http://localhost/api/auth/me -H "Authorization: Bearer $tok" | python3 -c 'import sys,json;print(json.load(sys.stdin)["data"]["email"])'
}
fresh() { sudo docker compose down -v --remove-orphans >/dev/null 2>&1 || true; sudo rm -f .env "$CRED"; }
users() { sudo docker compose exec -T mongo mongosh --quiet fnb_erp --eval 'db.users.countDocuments({})' | tr -dc '0-9'; }
# "rs0 true" = replica set rs0, node ini PRIMARY; /api/health melaporkan transaksi multi-dokumen aktif (core/tx.py)
rs_state() { sudo docker compose exec -T mongo mongosh --quiet --eval 'const h = db.hello(); print((h.setName || "standalone") + " " + h.isWritablePrimary)' | tr -d '\r'; }
health_tx() { curl -fsS http://localhost/api/health | python3 -c 'import sys,json;print(json.load(sys.stdin)["data"]["db_transactions"])'; }
pass()  { echo "::notice::$*"; echo "✓ $*"; }

echo "::group::0. Cek VPS (hanya membaca)"
sudo bash deploy/check-vps.sh
echo "::endgroup::"

echo "::group::1. Instal baru (kosong + Super Admin)"
fresh
inst ADMIN_EMAIL=CI.Owner@Contoh.com "ADMIN_NAME=Pemilik CI" "COMPANY=PT Uji Rasa" --data kosong
[ "$(git rev-parse HEAD)" = "${GITHUB_SHA:-$(git rev-parse HEAD)}" ]          # --no-update: kode yang diuji tidak berganti
PW="$(cred Password)"; [ -n "$PW" ]
[ "$(login ci.owner@contoh.com "$PW")" = ci.owner@contoh.com ]
[ "$(users)" = 1 ]
# Isi/header diambil dulu, baru dicari: `curl | tr | grep -q` gagal acak di bawah pipefail (grep berhenti saat ketemu →
# "tr: write error: Broken pipe" dianggap header tidak ada)
page="$(curl -fsS http://localhost/)"
grep -q '<div id="root">' <<<"$page"
[ "$(curl -fsS http://localhost/api/auth/login-options | python3 -c 'import sys,json;print(json.load(sys.stdin)["data"]["demo_accounts"])')" = False ]  # login tanpa panel akun demo
if grep -qi 'emergent\|posthog' <<<"$page"; then echo "index.html memuat skrip pihak ketiga"; exit 1; fi
# Aset /static: chunk yang ada → 200 + cache immutable; chunk yang tidak ada → 404 (bukan index.html ber-cache immutable)
chunk="$(grep -o '/static/js/main\.[0-9a-f]*\.js' <<<"$page" | head -1)"; [ -n "$chunk" ]
[ "$(curl -s -o /dev/null -w '%{http_code}' "http://localhost$chunk")" = 200 ]
hdr="$(curl -fsS -D - -o /dev/null "http://localhost$chunk" | tr -d '\r')"
grep -qi '^cache-control: public, max-age=31536000, immutable$' <<<"$hdr" \
  || { echo "chunk /static tanpa cache immutable:"; echo "$hdr"; exit 1; }
[ "$(curl -s -o /dev/null -w '%{http_code}' http://localhost/static/js/tidak-ada.0000.chunk.js)" = 404 ] \
  || { echo "chunk /static yang tidak ada tidak dijawab 404"; exit 1; }
[ "$(curl -fsS -D - -o /dev/null http://localhost/finance | tr -d '\r' | tr 'A-Z' 'a-z' | grep '^cache-control:')" = "cache-control: no-cache" ] \
  || { echo "route SPA tidak no-cache"; exit 1; }
# Header keamanan halaman SPA dari Caddy (setara _CSP backend) — http (SITE_ADDRESS :80) → tanpa HSTS
hdr="$(curl -fsS -D - -o /dev/null http://localhost/ | tr -d '\r')"
echo "$hdr" | grep -qi "^content-security-policy: default-src 'self';.*media-src 'self' blob:;.*connect-src 'self' wss:;.*frame-ancestors 'none'" \
  || { echo "CSP halaman SPA hilang/berubah:"; echo "$hdr"; exit 1; }
echo "$hdr" | grep -qi '^permissions-policy: camera=(), microphone=(self), geolocation=()$' \
  || { echo "Permissions-Policy halaman SPA hilang/berubah:"; echo "$hdr"; exit 1; }
if echo "$hdr" | grep -qi '^strict-transport-security:'; then echo "HSTS terkirim lewat http"; exit 1; fi
# SSE chat agen lewat blok @sse Caddyfile (flush_interval -1, tanpa encode): penanda X-Accel-Buffering, tanpa kompresi
sse="$(curl -sS -D - -o /dev/null -H 'Accept-Encoding: gzip, zstd' http://localhost/api/ai/agent/runs/e2e/stream | tr -d '\r')"
echo "$sse" | grep -qi '^x-accel-buffering: no$' || { echo "jalur SSE tidak lewat blok @sse:"; echo "$sse"; exit 1; }
if echo "$sse" | grep -qi '^content-encoding:'; then echo "respons SSE dikompresi"; exit 1; fi
[ "$(rs_state)" = "rs0 true" ]
[ "$(health_tx)" = True ]
pass "instal baru: Super Admin bisa login, hanya 1 pengguna, halaman tersaji tanpa skrip pihak ketiga (CSP + Permissions-Policy, tanpa HSTS di http, SSE tanpa buffer), MongoDB replica set rs0 (transaksi aktif)"
# ADR-0015: validator $jsonSchema *_sen (int/long) dipasang saat boot setelah migrasi uang — float di *_sen DITOLAK server
mq() { sudo docker compose exec -T mongo mongosh --quiet fnb_erp --eval "$1" | tr -d '\r'; }
[ "$(mq 'const o = (db.getCollectionInfos({name: "journal_entries"})[0] || {}).options || {}; const v = o.validator || {};
  const s = v.$jsonSchema || ((v.$and || []).find(x => x.$jsonSchema) || {}).$jsonSchema;
  print([o.validationAction, o.validationLevel, !!(s && s.properties && s.properties.total_dr_sen)].join(" "))')" = "error moderate true" ]
res="$(mq 'try { db.journal_entries.insertOne({id: "e2e-sen-float", total_dr_sen: 1.5}); print("DITERIMA") } catch (e) { print("DITOLAK " + e.code) }')"
mq 'db.journal_entries.deleteMany({id: {$in: ["e2e-sen-float", "e2e-sen-int"]}})' >/dev/null    # bersihkan bila lolos
[ "$res" = "DITOLAK 121" ] || { echo "validator *_sen tidak menolak float: $res"; exit 1; }
[ "$(mq 'db.journal_entries.insertOne({id: "e2e-sen-int", total_dr_sen: NumberInt(150)}); print(db.journal_entries.deleteOne({id: "e2e-sen-int"}).deletedCount)')" = 1 ]
pass "validator *_sen (ADR-0015): journal_entries jsonSchema error/moderate; float di total_dr_sen ditolak (121), int diterima"
echo "::endgroup::"

echo "::group::2. Update (jalankan ulang sebagai user biasa → script naik ke root sendiri lewat sudo)"
before="$(sudo sha256sum .env | cut -d' ' -f1)"
PUBLIC_IP=localhost SKIP_GIT_UPDATE=1 ASSUME_YES=1 bash deploy/install.sh | tee /tmp/update.log
[ "$(sudo sha256sum .env | cut -d' ' -f1)" = "$before" ]
[ "$(users)" = 1 ]
[ "$(login ci.owner@contoh.com "$PW")" = ci.owner@contoh.com ]
[ "$(rs_state)" = "rs0 true" ]
if grep -q 'standalone → replica set' /tmp/update.log; then echo "upgrade replica set dijalankan pada replica set"; exit 1; fi
pass "update: .env & data tidak berubah, login tetap jalan, replica set tetap (tanpa upgrade/backup pra-upgrade ulang)"
echo "::endgroup::"

echo "::group::3. Backup → pulihkan"
sudo install -m 600 /dev/null /var/backups/fnb-erp/env-lama-dari-versi-sebelumnya   # salinan .env versi lama (S-24)
inst                                                                                  # update memasang ulang skrip backup
[ -z "$(sudo find /var/backups/fnb-erp -maxdepth 1 -name 'env-*')" ] || { echo "salinan .env lama tidak dihapus"; exit 1; }
sudo fnb-erp-backup | tee /tmp/backup.log
grep -q '(oplog)' /tmp/backup.log                                                     # replica set → mongodump --oplog
ARCH="$(sudo bash -c 'ls -t /var/backups/fnb-erp/db-*.archive.gz | head -1')"
sudo test -s "$ARCH"
sudo bash -c 'ls /var/backups/fnb-erp/uploads-*.tar.gz' >/dev/null
[ -z "$(sudo find /var/backups/fnb-erp -maxdepth 1 \( -name 'env-*' -o -name '*.part' \))" ] \
  || { echo ".env / arsip setengah jadi ada di folder backup"; exit 1; }
# Retensi bertingkat: backup pertama minggu/bulan ini → hard link (inode sama, tanpa salinan kedua) di weekly/ & monthly/
for t in weekly monthly; do
  L="$(sudo bash -c "ls /var/backups/fnb-erp/$t/*--db-*.archive.gz" | head -1)"; [ -n "$L" ]
  [ "$(sudo stat -c %i "$L")" = "$(sudo stat -c %i "/var/backups/fnb-erp/$(basename "${L#*--}")")" ] \
    || { echo "$t bukan hard link arsip harian: $L"; exit 1; }
done
# Disk kurang → backup gagal (exit 1), tanpa arsip baru/.part, baris "backup GAGAL" + alarm ops ke Super Admin
n_before="$(sudo find /var/backups/fnb-erp -maxdepth 1 -name 'db-*.archive.gz' | wc -l)"
if fail_out="$(sudo env BACKUP_MIN_FREE_MB=99999999 fnb-erp-backup 2>&1)"; then echo "backup tidak gagal saat disk kurang"; exit 1; fi
printf '%s\n' "$fail_out" > /tmp/backup-fail.log
grep -q 'backup GAGAL: langkah .cek sisa disk.' /tmp/backup-fail.log || { cat /tmp/backup-fail.log; exit 1; }
[ "$(sudo find /var/backups/fnb-erp -maxdepth 1 -name 'db-*.archive.gz' | wc -l)" = "$n_before" ]
[ -z "$(sudo find /var/backups/fnb-erp -maxdepth 1 -name '*.part')" ]
[ "$(sudo docker compose exec -T mongo mongosh --quiet fnb_erp --eval 'db.notifications.countDocuments({title: "Backup harian gagal"})' | tr -dc '0-9')" -ge 1 ] \
  || { echo "alarm backup gagal tidak sampai ke Super Admin"; exit 1; }
KEY="$(sudo sed -n 's/^SECRETS_ENCRYPTION_KEY=//p' .env)"
sudo cp "$ARCH" /tmp/restore.archive.gz
fresh
inst "SECRETS_ENCRYPTION_KEY=$KEY" RESTORE_FILE=/tmp/restore.archive.gz --data restore
[ "$(sudo sed -n 's/^SECRETS_ENCRYPTION_KEY=//p' .env)" = "$KEY" ]
[ "$(login ci.owner@contoh.com "$PW")" = ci.owner@contoh.com ]
[ "$(rs_state)" = "rs0 true" ]
pass "backup harian (oplog) berisi database+upload, tanpa .env, mingguan/bulanan = hard link; disk kurang → gagal + alarm Super Admin; pulihkan ke instalasi baru: akun lama login, kunci enkripsi lama dipakai"
echo "::endgroup::"

echo "::group::3b. Latihan pulih → pulihkan ke database baru (swap) → rollback → hapus database lama"
envv() { sudo sed -n "s/^$1=//p" .env | tail -1; }
dbs() { sudo docker compose exec -T mongo mongosh --quiet --eval \
  'print(db.getMongo().getDBNames().filter(n => !["admin", "config", "local"].includes(n)).sort().join(","))' | tr -d '\r'; }
sudo fnb-erp-backup >/dev/null
sudo fnb-erp-restore-drill | tee /tmp/drill.log                  # arsip terbaru → fnb_erp_drill → verifikasi → hapus
grep -q 'LATIHAN PULIH OK' /tmp/drill.log
[ "$(dbs)" = fnb_erp ]
sudo grep -q ' drill LULUS ' /var/log/fnb-erp-restore-drill.log
sudo fnb-erp-restore-drill --swap --yes                          # backend berhenti → DB baru → verifikasi → DB_NAME
NEWDB="$(envv DB_NAME)"
[[ "$NEWDB" =~ ^fnb_erp_r[0-9]{12}$ ]]
[ "$(envv DB_NAME_PREVIOUS)" = fnb_erp ]
[ "$(login ci.owner@contoh.com "$PW")" = ci.owner@contoh.com ]
[ "$(health_tx)" = True ]
sudo fnb-erp-restore-drill --rollback --yes
[ "$(envv DB_NAME)" = fnb_erp ]
[ "$(envv DB_NAME_PREVIOUS)" = "$NEWDB" ]
[ "$(login ci.owner@contoh.com "$PW")" = ci.owner@contoh.com ]
sudo fnb-erp-restore-drill --drop-old --yes
[ "$(dbs)" = fnb_erp ]
[ -z "$(envv DB_NAME_PREVIOUS)" ]
pass "latihan pulih lulus & DB sementara dihapus; pulihkan ke $NEWDB + swap: login & transaksi jalan; rollback ke fnb_erp; DB lama dihapus"
echo "::endgroup::"

echo "::group::4. Instal baru dengan data demo"
fresh
inst --data demo
DPW="$(cred Password)"; [ -n "$DPW" ]
[ "$(login admin@fnbgroup.id "$DPW")" = admin@fnbgroup.id ]
[ "$(users)" -gt 5 ]
if login admin@fnbgroup.id 'Demo@2026' >/dev/null 2>&1; then echo "password demo publik masih berlaku"; exit 1; fi
# S-30: password acak BERBEDA per akun (dulu satu password untuk semua akun termasuk Super Admin)
FPW="$(sudo awk '$1 == "finance@fnbgroup.id" {print $2}' "$CRED")"; [ -n "$FPW" ]; [ "$FPW" != "$DPW" ]
[ "$(login finance@fnbgroup.id "$FPW")" = finance@fnbgroup.id ]
if login finance@fnbgroup.id "$DPW" >/dev/null 2>&1; then echo "password admin berlaku untuk akun demo lain"; exit 1; fi
[ "$(curl -fsS http://localhost/api/auth/login-options | python3 -c 'import sys,json;print(json.load(sys.stdin)["data"]["demo_accounts"])')" = False ]
pass "data demo: $(users) akun, password publik Demo@2026 diganti password acak berbeda per akun"
echo "::endgroup::"

echo "::group::4b. Upgrade instalasi lama: MongoDB standalone berisi data → replica set, data tetap"
# Instalasi lama = container mongo compose TANPA --replSet (compose versi sebelumnya: command bawaan image, healthcheck
# ping) yang sedang berjalan dengan data. .env dari langkah 4 dipakai ulang; volume mongo dikosongkan dulu.
sudo docker compose down --remove-orphans >/dev/null
sudo docker volume rm fnb-erp_mongo_data >/dev/null
OLD=/tmp/compose-mongo-standalone.yml
printf '%s\n' 'services:' '  mongo:' '    command: ["mongod"]' '    healthcheck:' \
  '      test: ["CMD", "mongosh", "--quiet", "--eval", "db.adminCommand({ping: 1}).ok"]' > "$OLD"
sudo docker compose -f docker-compose.yml -f "$OLD" up -d mongo
for _ in $(seq 1 60); do
  sudo docker compose exec -T mongo mongosh --quiet --eval 'db.adminCommand({ping: 1}).ok' >/dev/null 2>&1 && break; sleep 2
done
sudo docker compose exec -T mongo mongosh --quiet fnb_erp --eval \
  'db.users.insertOne({id: "u-lama", email: "lama@contoh.com", deleted_at: null}); db.goods_receipts.insertOne({id: "gr-lama", doc_no: "GR-LAMA-1"})' >/dev/null
[ "$(rs_state)" = "standalone true" ]                       # standalone = selalu "primary" bagi dirinya
inst | tee /tmp/upgrade.log                                # update biasa → backup pra-upgrade, mongo dibuat ulang --replSet
grep -q 'Upgrade ke replica set selesai' /tmp/upgrade.log
PRE="$(sudo bash -c 'ls -t /var/backups/fnb-erp/pre-replset-*.archive.gz | head -1')"
sudo test -s "$PRE"
[ "$(rs_state)" = "rs0 true" ]
[ "$(users)" = 1 ]
[ "$(sudo docker compose exec -T mongo mongosh --quiet fnb_erp --eval 'db.goods_receipts.countDocuments({id: "gr-lama"})' | tr -dc '0-9')" = 1 ]
[ "$(health_tx)" = True ]
# Data lama yang ditolak migrasi: pemasang berhenti dalam hitungan menit dan menyebut sebabnya, bukan diam menunggu
sudo docker compose stop backend >/dev/null
sudo docker compose exec -T mongo mongosh --quiet fnb_erp --eval \
  'db.schema_migrations.deleteOne({id: "money_sen.payroll_cycles"}); db.payroll_cycles.insertOne({id: "pc-rusak", employees: "rusak"})' >/dev/null
SECONDS=0
if inst > /tmp/gagal.log 2>&1; then echo "pemasang mengaku berhasil padahal backend mati"; exit 1; fi
grep -q 'Backend berhenti karena galat saat menyala' /tmp/gagal.log && grep -q 'MoneyMigrationError' /tmp/gagal.log \
  || { tail -40 /tmp/gagal.log; exit 1; }
pass "backend yang mati saat menyala dilaporkan beserta sebabnya (${SECONDS} dtk)"
fresh
pass "upgrade: MongoDB standalone lama → backup $(basename "$PRE") → replica set rs0, data tetap, transaksi aktif"
echo "::endgroup::"

echo "::group::5. VPS bersama: di belakang nginx yang sudah ada"
fresh
sudo apt-get install -y -qq nginx >/dev/null
printf '%s\n' 'server { listen 80; server_name lain.test; location / { return 200 "situs-lain-ok\n"; } }' \
  | sudo tee /etc/nginx/sites-enabled/lain >/dev/null
sudo systemctl restart nginx
inst ADMIN_EMAIL=ci.owner@contoh.com --data kosong --domain erp.ci.test        # nginx terdeteksi otomatis
PW="$(cred Password)"; [ -n "$PW" ]
binds="$(ss -Hltn 'sport = :8090' | awk '{print $4}')"; [ -n "$binds" ]
if echo "$binds" | grep -qv '^127\.0\.0\.1:8090$'; then echo "port ERP terbuka ke luar: $binds"; exit 1; fi
sudo nginx -t
[ "$(curl -fsS -H 'Host: lain.test' http://127.0.0.1/)" = situs-lain-ok ]
nlogin() {  # login lewat nginx dengan Host & Origin domain ERP
  local tok
  tok=$(curl -fsS -X POST http://127.0.0.1/api/auth/login -H 'Host: erp.ci.test' -H 'Origin: https://erp.ci.test' \
          -H 'X-Forwarded-For: 203.0.113.9' -H 'content-type: application/json' \
          -d "{\"email\":\"$1\",\"password\":\"$2\"}" | python3 -c 'import sys,json;print(json.load(sys.stdin)["data"]["access_token"])')
  curl -fsS http://127.0.0.1/api/auth/me -H 'Host: erp.ci.test' -H "Authorization: Bearer $tok" \
    | python3 -c 'import sys,json;print(json.load(sys.stdin)["data"]["email"])'
}
[ "$(nlogin ci.owner@contoh.com "$PW")" = ci.owner@contoh.com ]
# IP pengguna = klien nginx (127.0.0.1), bukan gateway Docker (172.x) dan bukan XFF palsu (203.0.113.9)
ipline="$(sudo docker compose logs backend 2>/dev/null | grep '/api/auth/me' | tail -1)"
echo "$ipline" | grep -q '"client_ip": "127.0.0.1"' || { echo "client_ip salah: $ipline"; exit 1; }
before="$(sudo sha256sum /etc/nginx/sites-available/fnb-erp.conf | cut -d' ' -f1)"
inst                                                                            # update
[ "$(sudo sha256sum /etc/nginx/sites-available/fnb-erp.conf | cut -d' ' -f1)" = "$before" ]
[ "$(nlogin ci.owner@contoh.com "$PW")" = ci.owner@contoh.com ]
[ "$(curl -fsS -H 'Host: lain.test' http://127.0.0.1/)" = situs-lain-ok ]
pass "VPS bersama: ERP di belakang nginx (127.0.0.1 saja), situs lain tetap jalan, login & IP pengguna benar, update tidak mengubah nginx"
echo "::endgroup::"
