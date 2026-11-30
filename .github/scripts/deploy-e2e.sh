#!/usr/bin/env bash
# Uji ujung-ke-ujung deploy/install.sh di runner CI (Docker asli, MongoDB asli, tanpa domain → http://localhost):
#   1. instal baru: database kosong + Super Admin → login & /api/auth/me
#   2. jalankan ulang (update): .env/secret tidak berubah, data tetap, login tetap jalan
#   3. backup harian (fnb-erp-backup) → pulihkan ke instalasi baru dari arsip → login dengan akun lama
#   4. instal baru dengan data demo → password demo publik (Demo@2026) sudah tidak berlaku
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
pass "data demo: $(users) akun, password publik Demo@2026 diganti password acak"
echo "::endgroup::"
