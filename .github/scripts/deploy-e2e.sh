#!/usr/bin/env bash
# Uji ujung-ke-ujung deploy/install.sh di runner CI (Docker asli, MongoDB asli, tanpa domain → http://localhost):
#   1. instal baru: database kosong + Super Admin → login & /api/auth/me
#   2. jalankan ulang (update): .env/secret tidak berubah, data tetap, login tetap jalan
#   3. backup harian (fnb-erp-backup) → pulihkan ke instalasi baru dari arsip → login dengan akun lama
#   4. instal baru dengan data demo → password demo publik (Demo@2026) sudah tidak berlaku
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
curl -fsS http://localhost/ | grep -q '<div id="root">'
[ "$(curl -fsS http://localhost/api/auth/login-options | python3 -c 'import sys,json;print(json.load(sys.stdin)["data"]["demo_accounts"])')" = False ]  # login tanpa panel akun demo
if curl -fsS http://localhost/ | grep -qi 'emergent\|posthog'; then echo "index.html memuat skrip pihak ketiga"; exit 1; fi
pass "instal baru: Super Admin bisa login, hanya 1 pengguna, halaman tersaji tanpa skrip pihak ketiga"
echo "::endgroup::"

echo "::group::2. Update (jalankan ulang sebagai user biasa → script naik ke root sendiri lewat sudo)"
before="$(sudo sha256sum .env | cut -d' ' -f1)"
PUBLIC_IP=localhost SKIP_GIT_UPDATE=1 ASSUME_YES=1 bash deploy/install.sh
[ "$(sudo sha256sum .env | cut -d' ' -f1)" = "$before" ]
[ "$(users)" = 1 ]
[ "$(login ci.owner@contoh.com "$PW")" = ci.owner@contoh.com ]
pass "update: .env & data tidak berubah, login tetap jalan"
echo "::endgroup::"

echo "::group::3. Backup → pulihkan"
sudo fnb-erp-backup
ARCH="$(sudo bash -c 'ls -t /var/backups/fnb-erp/db-*.archive.gz | head -1')"
sudo test -s "$ARCH"
sudo bash -c 'ls /var/backups/fnb-erp/uploads-*.tar.gz /var/backups/fnb-erp/env-*' >/dev/null
KEY="$(sudo sed -n 's/^SECRETS_ENCRYPTION_KEY=//p' .env)"
sudo cp "$ARCH" /tmp/restore.archive.gz
fresh
inst "SECRETS_ENCRYPTION_KEY=$KEY" RESTORE_FILE=/tmp/restore.archive.gz --data restore
[ "$(sudo sed -n 's/^SECRETS_ENCRYPTION_KEY=//p' .env)" = "$KEY" ]
[ "$(login ci.owner@contoh.com "$PW")" = ci.owner@contoh.com ]
pass "backup harian berisi database+upload+.env; pulihkan ke instalasi baru: akun lama login, kunci enkripsi lama dipakai"
echo "::endgroup::"

echo "::group::4. Instal baru dengan data demo"
fresh
inst --data demo
DPW="$(cred Password)"; [ -n "$DPW" ]
[ "$(login admin@fnbgroup.id "$DPW")" = admin@fnbgroup.id ]
[ "$(users)" -gt 5 ]
if login admin@fnbgroup.id 'Demo@2026' >/dev/null 2>&1; then echo "password demo publik masih berlaku"; exit 1; fi
[ "$(curl -fsS http://localhost/api/auth/login-options | python3 -c 'import sys,json;print(json.load(sys.stdin)["data"]["demo_accounts"])')" = False ]
pass "data demo: $(users) akun, password publik Demo@2026 diganti password acak"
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
