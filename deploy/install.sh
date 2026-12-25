#!/usr/bin/env bash
# =============================================================================
# FnB Group ERP — instal & deploy sekali jalan di VPS (Ubuntu 22.04/24.04, Debian 12/13)
# =============================================================================
# Di VPS baru (sebagai root / pakai sudo):
#
#   curl -fsSL https://raw.githubusercontent.com/pandeyoga/ERPFNB/main/deploy/install.sh -o install.sh
#   sudo bash install.sh
#
# Script menanyakan domain, email admin, dan jenis data, lalu:
#   1. cek server (RAM/disk/port), tambah swap bila RAM kecil
#   2. pasang Docker + Compose (bila belum ada), git, curl, openssl
#   3. ambil kode ke /opt/fnb-erp, buat .env dengan secret acak (JWT, kunci enkripsi)
#   4. build & jalankan MongoDB (replica set 1 node rs0 → transaksi) + backend + Caddy (HTTPS Let's Encrypt otomatis)
#      — VPS bersama (port 80/443 dipakai nginx situs lain): ERP di port lokal 127.0.0.1:8090, blok server nginx
#        baru untuk domain ERP + HTTPS via certbot; konfigurasi situs lain tidak diubah (nginx -t sebelum & sesudah)
#   5. isi database: kosong + Super Admin (produksi) | data demo | pulihkan arsip mongodump
#   6. pasang backup harian (database + upload; .env TIDAK ikut) ke /var/backups/fnb-erp, simpan harian 14 · mingguan 8 · bulanan 6
#
# Jalankan ulang script yang sama untuk UPDATE: tarik kode terbaru, build ulang, data & secret tetap. Instalasi lama
# (MongoDB standalone) di-upgrade sekali ke replica set: backup penuh dulu, aplikasi berhenti ±1–5 menit (§4a DEPLOY.md).
#   sudo bash /opt/fnb-erp/deploy/install.sh
#
# Tanpa pertanyaan (otomasi):
#   sudo bash install.sh --domain erp.contoh.com --email owner@contoh.com --yes
#   (secret lewat env: sudo env ANTHROPIC_API_KEY=sk-ant-… bash install.sh … — `sudo -E` tidak selalu meneruskan env)
#
# Opsi / variabel:
#   --domain D        DOMAIN          domain (A record → IP server). Kosong = akses via http://IP (uji saja, tanpa HTTPS)
#   --email E         ADMIN_EMAIL     email Super Admin (mode data "kosong")
#   --name N          ADMIN_NAME      nama Super Admin (default: Administrator)
#   --company C       COMPANY         nama perusahaan (default: FnB Group)
#   --data M          DATA_MODE       kosong (default) | demo | restore
#   --restore-file F  RESTORE_FILE    arsip `mongodump --archive --gzip` untuk mode restore
#   --dir P           INSTALL_DIR     folder instalasi (default: /opt/fnb-erp)
#   --branch B        BRANCH          branch git (default: main; saat update: branch yang sedang terpasang)
#   --repo URL        REPO_URL        repo git (default: https://github.com/pandeyoga/ERPFNB.git)
#   --no-backup       NO_BACKUP=1     jangan pasang backup harian
#   --no-update       SKIP_GIT_UPDATE=1  pakai kode yang ada apa adanya (tanpa git pull)
#   --behind-nginx    BEHIND_NGINX=1  pasang di belakang nginx yang ada (otomatis bila nginx memakai port 80)
#   --standalone      BEHIND_NGINX=0  Caddy memegang port 80/443 sendiri (VPS khusus ERP)
#   --port P          ERP_PORT        port lokal ERP di mode nginx (default: port bebas pertama mulai 8090)
#   --yes             ASSUME_YES=1    tanpa pertanyaan
#   ANTHROPIC_API_KEY                 kunci Claude untuk Asisten AI (bisa juga diisi nanti di Admin › Integrations)
#   SECRETS_ENCRYPTION_KEY            kunci enkripsi dari server lama (mode restore; tanpa ini API key tersimpan
#                                     tidak terbaca DAN semua akun ber-2FA tidak bisa login sampai 2FA-nya direset)
#   ADMIN_PASSWORD                    password Super Admin (kosong = dibuat acak)
# =============================================================================
set -Eeuo pipefail
ORIG_ARGS=("$@")

REPO_URL="${REPO_URL:-https://github.com/pandeyoga/ERPFNB.git}"
BRANCH="${BRANCH:-}"            # kosong: instal baru = main, update = branch yang sedang terpasang
INSTALL_DIR="${INSTALL_DIR:-/opt/fnb-erp}"
DOMAIN="${DOMAIN:-}"
ADMIN_EMAIL="${ADMIN_EMAIL:-}"
ADMIN_NAME="${ADMIN_NAME:-Administrator}"
COMPANY="${COMPANY:-FnB Group}"
DATA_MODE="${DATA_MODE:-}"
RESTORE_FILE="${RESTORE_FILE:-}"
NO_BACKUP="${NO_BACKUP:-0}"
ASSUME_YES="${ASSUME_YES:-0}"
SKIP_GIT_UPDATE="${SKIP_GIT_UPDATE:-0}"
ADMIN_PASSWORD="${ADMIN_PASSWORD:-}"
ANTHROPIC_API_KEY="${ANTHROPIC_API_KEY:-}"
SECRETS_ENCRYPTION_KEY="${SECRETS_ENCRYPTION_KEY:-}"
BEHIND_NGINX="${BEHIND_NGINX:-}"
ERP_PORT="${ERP_PORT:-}"
CRED_FILE="/root/fnb-erp-admin.txt"
BACKUP_DIR="/var/backups/fnb-erp"
MIN_MEM_MB=4096          # build frontend butuh ±3 GB; kekurangan ditutup swap

# ── tampilan ─────────────────────────────────────────────────────────────────
if [ -t 1 ]; then B=$'\e[1m'; G=$'\e[32m'; Y=$'\e[33m'; R=$'\e[31m'; C=$'\e[36m'; N=$'\e[0m'; else B=; G=; Y=; R=; C=; N=; fi
step() { echo; echo "${B}${C}==> $*${N}"; }
info() { echo "    $*"; }
ok()   { echo "    ${G}✓${N} $*"; }
warn() { echo "    ${Y}!${N} $*"; }
die()  { echo; echo "${R}${B}GAGAL:${N} $*" >&2; exit 1; }
# shellcheck disable=SC2154  # rc diisi di dalam trap
trap 'rc=$?; echo; echo "${R}${B}Berhenti di baris ${LINENO} (kode ${rc}).${N} Lihat log: cd ${APP_DIR:-$INSTALL_DIR} && docker compose logs --tail=100" >&2' ERR

usage() { sed -n '2,47p' "$0" 2>/dev/null | sed 's/^# \{0,1\}//'; exit 0; }
while [ $# -gt 0 ]; do
  case "$1" in
    --domain) DOMAIN="${2:-}"; shift 2 ;;
    --email) ADMIN_EMAIL="${2:-}"; shift 2 ;;
    --name) ADMIN_NAME="${2:-}"; shift 2 ;;
    --company) COMPANY="${2:-}"; shift 2 ;;
    --data) DATA_MODE="${2:-}"; shift 2 ;;
    --restore-file) RESTORE_FILE="${2:-}"; shift 2 ;;
    --dir) INSTALL_DIR="${2:-}"; shift 2 ;;
    --branch) BRANCH="${2:-}"; shift 2 ;;
    --repo) REPO_URL="${2:-}"; shift 2 ;;
    --no-backup) NO_BACKUP=1; shift ;;
    --no-update) SKIP_GIT_UPDATE=1; shift ;;
    --behind-nginx) BEHIND_NGINX=1; shift ;;
    --standalone) BEHIND_NGINX=0; shift ;;
    --port) ERP_PORT="${2:-}"; shift 2 ;;
    -y|--yes) ASSUME_YES=1; shift ;;
    -h|--help) usage ;;
    *) die "Opsi tidak dikenal: $1 (lihat --help)" ;;
  esac
done

# Pertanyaan dibaca dari terminal walau script dijalankan lewat pipe.
TTY=/dev/tty
can_ask() { [ "$ASSUME_YES" != 1 ] && { : <"$TTY"; } 2>/dev/null; }
ask() {  # ask VAR "Pertanyaan" "default"
  local __var="$1" __q="$2" __def="${3:-}" __ans=""
  if can_ask; then
    read -r -p "    ${__q}${__def:+ [${__def}]}: " __ans <"$TTY" || true
  fi
  printf -v "$__var" '%s' "${__ans:-$__def}"
}
ask_secret() {  # ask_secret VAR "Pertanyaan"
  local __var="$1" __q="$2" __ans=""
  if can_ask; then read -r -s -p "    ${__q}: " __ans <"$TTY" || true; echo; fi
  printf -v "$__var" '%s' "$__ans"
}
confirm() {  # confirm "Pertanyaan" → 0 = ya
  [ "$ASSUME_YES" = 1 ] && return 0
  can_ask || return 0
  local a; read -r -p "    $1 [Y/n]: " a <"$TTY" || true
  [[ -z "$a" || "$a" =~ ^[YyJj] ]]
}

# ── 0. prasyarat dasar ───────────────────────────────────────────────────────
if [ "$(id -u)" -ne 0 ]; then
  if [ -f "$0" ] && command -v sudo >/dev/null; then
    # teruskan variabel yang di-set secara eksplisit (sudo/sudo-rs membuang env biasa)
    pass_env=()
    for v in REPO_URL BRANCH INSTALL_DIR DOMAIN ADMIN_EMAIL ADMIN_NAME COMPANY DATA_MODE RESTORE_FILE NO_BACKUP \
             ASSUME_YES SKIP_GIT_UPDATE ADMIN_PASSWORD ANTHROPIC_API_KEY SECRETS_ENCRYPTION_KEY PUBLIC_IP \
             BEHIND_NGINX ERP_PORT; do
      if [ -n "${!v:-}" ]; then pass_env+=("$v=${!v}"); fi
    done
    exec sudo env "${pass_env[@]}" bash "$0" "${ORIG_ARGS[@]}"
  fi
  die "Jalankan sebagai root: sudo bash install.sh"
fi
step "Memeriksa server"
. /etc/os-release 2>/dev/null || true
case "${ID:-}" in
  ubuntu|debian) ok "OS: ${PRETTY_NAME:-$ID}" ;;
  *) warn "OS ${PRETTY_NAME:-tidak dikenal} belum diuji (yang didukung: Ubuntu 22.04/24.04, Debian 12/13)"
     confirm "Lanjutkan?" || exit 1 ;;
esac
command -v apt-get >/dev/null || die "Butuh apt-get (Ubuntu/Debian)"
export DEBIAN_FRONTEND=noninteractive

mem_mb=$(awk '/MemTotal/ {print int($2/1024)}' /proc/meminfo)
avail_mb=$(awk '/MemAvailable/ {print int($2/1024)}' /proc/meminfo)   # VPS bersama: yang dipakai project lain tidak dihitung
swap_mb=$(awk '/SwapFree/ {print int($2/1024)}' /proc/meminfo)
disk_gb=$(df -BG --output=avail / | tail -1 | tr -dc '0-9')
info "CPU $(nproc) core · RAM ${mem_mb} MB (tersedia ${avail_mb} MB) · swap bebas ${swap_mb} MB · disk kosong ${disk_gb} GB"
[ "${disk_gb:-0}" -ge 10 ] || die "Disk kosong < 10 GB — image Docker & database butuh ruang"
[ "${disk_gb:-0}" -ge 20 ] || warn "Disk kosong < 20 GB — cukup untuk mulai, perhatikan pertumbuhan data & backup"
if [ $((avail_mb + swap_mb)) -lt "$MIN_MEM_MB" ] && [ ! -f /swapfile ]; then
  need=$(( (MIN_MEM_MB - avail_mb - swap_mb + 1023) / 1024 )); [ "$need" -lt 2 ] && need=2
  info "RAM tersedia + swap < 4 GB → membuat swap ${need} GB (/swapfile) agar build tidak menghabiskan memori project lain"
  fallocate -l "${need}G" /swapfile 2>/dev/null || dd if=/dev/zero of=/swapfile bs=1M count=$((need * 1024)) status=none
  chmod 600 /swapfile && mkswap /swapfile >/dev/null && swapon /swapfile
  grep -q '^/swapfile ' /etc/fstab || echo '/swapfile none swap sw 0 0' >> /etc/fstab
  ok "Swap aktif"
fi

# ── 1. paket & Docker ────────────────────────────────────────────────────────
step "Memasang paket yang dibutuhkan"
missing=()
for p in curl git openssl; do command -v "$p" >/dev/null || missing+=("$p"); done
[ -e /etc/ssl/certs/ca-certificates.crt ] || missing+=(ca-certificates)
if [ ${#missing[@]} -gt 0 ]; then
  apt-get update -qq && apt-get install -y -qq "${missing[@]}" >/dev/null
  ok "Terpasang: ${missing[*]}"
else
  ok "curl, git, openssl sudah ada"
fi
if ! command -v docker >/dev/null; then
  info "Memasang Docker Engine (skrip resmi get.docker.com)…"
  curl -fsSL https://get.docker.com | sh >/dev/null
fi
systemctl enable --now docker >/dev/null 2>&1 || true
if ! docker compose version >/dev/null 2>&1; then
  apt-get update -qq && apt-get install -y -qq docker-compose-plugin >/dev/null
fi
docker info >/dev/null 2>&1 || die "Docker terpasang tetapi daemon tidak berjalan (systemctl status docker)"
ok "$(docker --version | cut -d, -f1) · $(docker compose version --short 2>/dev/null | sed 's/^/Compose /')"

# ── 2. kode aplikasi ─────────────────────────────────────────────────────────
step "Mengambil kode aplikasi"
SELF_DIR="$(cd "$(dirname "${BASH_SOURCE[0]:-$0}")" 2>/dev/null && pwd || true)"
if [ -n "$SELF_DIR" ] && [ -f "$SELF_DIR/../docker-compose.yml" ] && [ -f "$SELF_DIR/../backend/server.py" ]; then
  APP_DIR="$(cd "$SELF_DIR/.." && pwd)"         # dijalankan dari dalam repo
else
  APP_DIR="$INSTALL_DIR"
fi
if [ -d "$APP_DIR/.git" ]; then
  cd "$APP_DIR"
  git config --global --get-all safe.directory 2>/dev/null | grep -qxF "$APP_DIR" \
    || git config --global --add safe.directory "$APP_DIR"      # repo milik user lain, dijalankan via sudo
  cur_branch="$(git rev-parse --abbrev-ref HEAD 2>/dev/null || true)"
  [ -n "$BRANCH" ] || { [ -n "$cur_branch" ] && [ "$cur_branch" != HEAD ] && BRANCH="$cur_branch"; } || BRANCH=main
  if [ "$SKIP_GIT_UPDATE" = 1 ]; then
    info "--no-update: memakai kode yang ada"
  elif [ -n "$(git status --porcelain --untracked-files=no)" ]; then
    warn "Ada perubahan lokal di $APP_DIR — kode tidak diperbarui (simpan/hapus dulu bila ingin update)"
  elif git remote get-url origin >/dev/null 2>&1; then
    if ! git fetch -q origin "$BRANCH"; then
      warn "Gagal mengambil origin/$BRANCH — memakai kode yang ada"
    else
      git checkout -q "$BRANCH" 2>/dev/null || git checkout -q -B "$BRANCH" "origin/$BRANCH"
      git merge -q --ff-only "origin/$BRANCH" || warn "Tidak bisa fast-forward ke origin/$BRANCH — kode tidak diperbarui"
    fi
  fi
elif [ -f "$APP_DIR/docker-compose.yml" ]; then
  cd "$APP_DIR"                                    # salinan tanpa git (mis. diunggah manual)
else
  [ -e "$APP_DIR" ] && [ -n "$(ls -A "$APP_DIR" 2>/dev/null)" ] && die "$APP_DIR sudah ada dan bukan instalasi ERP"
  BRANCH="${BRANCH:-main}"
  git clone -q --branch "$BRANCH" "$REPO_URL" "$APP_DIR" \
    || die "Gagal clone $REPO_URL. Repo privat? Pakai --repo https://<token>@github.com/... atau deploy key SSH"
  cd "$APP_DIR"
fi
ok "Kode di $APP_DIR (${BRANCH:-?} @ $(git rev-parse --short HEAD 2>/dev/null || echo tanpa-git))"

ENV_FILE="$APP_DIR/.env"
set_env() {  # set_env KEY VALUE — ganti baris KEY= (juga "# KEY=") atau tambahkan
  local k="$1" v="$2"
  if grep -qE "^#? ?${k}=" "$ENV_FILE"; then
    awk -v k="$k" -v v="$v" 'BEGIN{d=0} { if (!d && $0 ~ ("^#? ?" k "=")) { print k "=" v; d=1 } else print }' \
      "$ENV_FILE" > "$ENV_FILE.tmp" && cat "$ENV_FILE.tmp" > "$ENV_FILE" && rm -f "$ENV_FILE.tmp"
  else
    echo "${k}=${v}" >> "$ENV_FILE"
  fi
}
get_env() { grep -E "^$1=" "$ENV_FILE" 2>/dev/null | tail -1 | cut -d= -f2- ; }
mongo_eval() { docker compose exec -T mongo mongosh --quiet "$DB_NAME" --eval "$1"; }
mongo_admin() { docker compose exec -T mongo mongosh --quiet --eval "$1" 2>/dev/null | tr -d '\r'; }
port_free() { ! ss -Hltn "sport = :$1" 2>/dev/null | grep -q . && [ -z "$(docker ps -q --filter "publish=$1" 2>/dev/null)" ]; }
pick_port() { local p; for p in $(seq "$1" $(($1 + 200))); do port_free "$p" && { echo "$p"; return 0; }; done; return 1; }
nginx_on_80() { ss -Hltnp "sport = :80" 2>/dev/null | grep -q '"nginx"'; }

# ── 3. konfigurasi (.env) ────────────────────────────────────────────────────
FIRST_INSTALL=0
[ -f "$ENV_FILE" ] || FIRST_INSTALL=1
PUBLIC_IP="${PUBLIC_IP:-$(curl -fsS -4 --max-time 5 https://api.ipify.org 2>/dev/null || hostname -I 2>/dev/null | awk '{print $1}')}"
if [ "$FIRST_INSTALL" = 1 ]; then
  step "Konfigurasi"
  [ -n "$DOMAIN" ] || ask DOMAIN "Domain aplikasi (mis. erp.perusahaan.com; kosongkan untuk uji via http://${PUBLIC_IP})" ""
  DOMAIN="$(echo "$DOMAIN" | tr '[:upper:]' '[:lower:]' | sed -e 's#^https\?://##' -e 's#/.*$##')"
  if [ -n "$DOMAIN" ] && ! [[ "$DOMAIN" =~ ^[a-z0-9]([a-z0-9-]*[a-z0-9])?(\.[a-z0-9]([a-z0-9-]*[a-z0-9])?)+$ ]]; then
    die "Domain tidak valid: $DOMAIN"
  fi
  if [ -z "$BEHIND_NGINX" ]; then
    if nginx_on_80; then
      info "Port 80/443 dipakai nginx (situs/project lain). ERP akan dipasang DI BELAKANG nginx itu:"
      info "  container ERP di port lokal 127.0.0.1 + blok server nginx baru untuk domain ERP + HTTPS via certbot."
      info "  Konfigurasi situs lain tidak diubah; nginx diuji (nginx -t) sebelum & sesudah, gagal = dibatalkan."
      confirm "Pasang di belakang nginx?" || die "Dibatalkan. Opsi lain: docs/DEPLOY.md §6a"
      BEHIND_NGINX=1
    else
      BEHIND_NGINX=0
    fi
  fi
  if [ "$BEHIND_NGINX" = 1 ]; then
    [ -n "$DOMAIN" ] || die "Mode di belakang nginx butuh domain (mis. --domain erp.perusahaan.com)"
    command -v nginx >/dev/null || die "--behind-nginx: nginx tidak terpasang di server ini"
    ERP_PORT="${ERP_PORT:-$(pick_port 8090)}" || die "Tidak ada port bebas mulai 8090 (isi --port)"
    port_free "$ERP_PORT" || die "Port $ERP_PORT sudah dipakai — pilih lain dengan --port"
    ERP_PORT2="$(pick_port $((ERP_PORT + 1)))" || die "Tidak ada port bebas setelah $ERP_PORT"
  fi
  [ -n "$DATA_MODE" ] || { [ -n "$RESTORE_FILE" ] && DATA_MODE=restore; } || true
  if [ -z "$DATA_MODE" ]; then
    info "Isi database:  1) kosong + akun Super Admin (pemakaian sungguhan)"
    info "               2) data demo (uji coba; contoh brand, toko, transaksi)"
    info "               3) pulihkan arsip mongodump dari server lama"
    _d=""; ask _d "Pilih 1/2/3" "1"
    case "$_d" in 2|demo) DATA_MODE=demo ;; 3|restore) DATA_MODE=restore ;; *) DATA_MODE=kosong ;; esac
  fi
  case "$DATA_MODE" in kosong|demo|restore) ;; *) die "--data harus kosong, demo, atau restore" ;; esac
  if [ "$DATA_MODE" = kosong ]; then
    [ -n "$ADMIN_EMAIL" ] || ask ADMIN_EMAIL "Email Super Admin" ""
    [[ "$ADMIN_EMAIL" =~ ^[^@[:space:]]+@[^@[:space:]]+\.[^@[:space:]]+$ ]] || die "Email admin tidak valid: '${ADMIN_EMAIL}' (isi --email)"
    [ "$ASSUME_YES" = 1 ] || ask ADMIN_NAME "Nama Super Admin" "$ADMIN_NAME"
    [ "$ASSUME_YES" = 1 ] || ask COMPANY "Nama perusahaan" "$COMPANY"
  fi
  if [ "$DATA_MODE" = restore ]; then
    [ -n "$RESTORE_FILE" ] || ask RESTORE_FILE "Path arsip mongodump (.archive.gz) di server ini" ""
    [ -f "$RESTORE_FILE" ] || die "Arsip tidak ditemukan: '${RESTORE_FILE}'"
    RESTORE_FILE="$(cd "$(dirname "$RESTORE_FILE")" && pwd)/$(basename "$RESTORE_FILE")"
    [ -n "$SECRETS_ENCRYPTION_KEY" ] || ask_secret SECRETS_ENCRYPTION_KEY \
      "Kunci enkripsi server lama (SECRETS_ENCRYPTION_KEY di .env lama / isi file .app_secret; Enter = lewati: API key integrasi diisi ulang DAN semua akun ber-2FA tidak bisa login sampai direset)"
    [ -n "$SECRETS_ENCRYPTION_KEY" ] || warn "Tanpa kunci enkripsi lama: kode 2FA & kode pemulihan semua akun akan ditolak (cara reset: docs/RUNBOOK.md §3)"
  fi
  [ -n "$ANTHROPIC_API_KEY" ] || ask_secret ANTHROPIC_API_KEY "ANTHROPIC_API_KEY untuk Asisten AI (Enter = isi nanti di Admin › Integrations)"

  cp deploy/env.production.example "$ENV_FILE"
  chmod 600 "$ENV_FILE"
  if [ "$BEHIND_NGINX" = 1 ]; then
    # Caddy hanya HTTP di 127.0.0.1:ERP_PORT; nginx host memegang HTTPS. 2 proxy (nginx + Caddy) → IP pengguna asli.
    set_env SITE_ADDRESS ":80"; set_env BIND_ADDR 127.0.0.1; set_env HTTP_PORT "$ERP_PORT"; set_env HTTPS_PORT "$ERP_PORT2"
    set_env CORS_ORIGINS "https://$DOMAIN"; set_env COOKIE_SECURE true; set_env TRUSTED_PROXY_HOPS 2
    set_env DEPLOY_MODE nginx
  elif [ -n "$DOMAIN" ]; then
    set_env SITE_ADDRESS "$DOMAIN"; set_env CORS_ORIGINS "https://$DOMAIN"; set_env COOKIE_SECURE true
  else
    warn "Tanpa domain: aplikasi di http://${PUBLIC_IP} TANPA HTTPS — hanya untuk uji. Jalankan ulang dengan --domain untuk produksi."
    set_env SITE_ADDRESS ":80"; set_env CORS_ORIGINS "http://${PUBLIC_IP}"; set_env COOKIE_SECURE false
    set_env TRUSTED_PROXY_HOPS 1
    # Mode uji tidak memakai HTTPS, tetapi compose tetap memetakan portnya: 443 terpakai program lain → port bebas lain
    if ! port_free 443; then
      ERP_PORT2="$(pick_port 8443)" || die "Tidak ada port bebas mulai 8443"
      set_env HTTPS_PORT "$ERP_PORT2"; info "Port 443 dipakai program lain — HTTPS (tidak dipakai di mode uji) dipetakan ke $ERP_PORT2"
    fi
  fi
  set_env JWT_SECRET "$(openssl rand -hex 48)"
  set_env SECRETS_ENCRYPTION_KEY "${SECRETS_ENCRYPTION_KEY:-$(openssl rand -base64 32 | tr '+/' '-_')}"
  [ -z "$ANTHROPIC_API_KEY" ] || set_env ANTHROPIC_API_KEY "$ANTHROPIC_API_KEY"
  set_env ERP_DOMAIN "$DOMAIN"
  echo "# install.sh: data=${DATA_MODE} dibuat $(date -u +%FT%TZ)" >> "$ENV_FILE"
  ok ".env dibuat (secret acak, hanya bisa dibaca root): $ENV_FILE"
else
  step "Update instalasi yang ada"
  ok "Memakai .env yang ada — secret & data tidak diubah"
  [ -z "$ANTHROPIC_API_KEY" ] || [ -n "$(get_env ANTHROPIC_API_KEY)" ] || { set_env ANTHROPIC_API_KEY "$ANTHROPIC_API_KEY"; ok "ANTHROPIC_API_KEY ditambahkan"; }
  DOMAIN="$(get_env ERP_DOMAIN)"; [ -n "$DOMAIN" ] || { DOMAIN="$(get_env SITE_ADDRESS)"; [[ "$DOMAIN" == :* ]] && DOMAIN=""; }
  BEHIND_NGINX=0; [ "$(get_env DEPLOY_MODE)" = nginx ] && BEHIND_NGINX=1
  # Audit S-26: backend menolak start bila CORS_ORIGINS kosong atau "*" (dulu bawaan "*" + cookie) → isi dari domain
  _cors="$(get_env CORS_ORIGINS)"
  if [ -z "$_cors" ] || [[ "$_cors" == *"*"* ]]; then
    if [ -n "$DOMAIN" ]; then set_env CORS_ORIGINS "https://$DOMAIN"; else set_env CORS_ORIGINS "http://${PUBLIC_IP}"; fi
    ok "CORS_ORIGINS diisi: $(get_env CORS_ORIGINS) (tanpa '*')"
  fi
  DATA_MODE=""
fi
DB_NAME="$(get_env DB_NAME)"; DB_NAME="${DB_NAME:-fnb_erp}"
HTTP_PORT="$(get_env HTTP_PORT)"; HTTP_PORT="${HTTP_PORT:-80}"
HTTPS_PORT="$(get_env HTTPS_PORT)"; HTTPS_PORT="${HTTPS_PORT:-443}"

# ── 4. jaringan: port, firewall, DNS ─────────────────────────────────────────
step "Memeriksa jaringan"
for port in "$HTTP_PORT" "$HTTPS_PORT"; do
  # Container project lain (Traefik, Nginx Proxy Manager, Coolify, …) juga terhitung — hanya container ERP ini yang boleh
  others="$(docker ps --filter "publish=$port" --format '{{.Names}} {{.Label "com.docker.compose.project"}}' 2>/dev/null \
            | awk '$2 != "fnb-erp" {print $1}' | paste -sd, - || true)"
  [ -z "$others" ] || die "Port $port sudah dipakai container lain: $others. VPS ini menjalankan project lain — lihat
    docs/DEPLOY.md bagian \"VPS bersama\" (pasang di belakang reverse proxy yang ada, port lain)."
  holder="$(ss -Hltnp "sport = :$port" 2>/dev/null | grep -o 'users:(("[^"]*"' | head -1 | cut -d'"' -f2 || true)"
  if [ -n "$holder" ] && [ "$holder" != docker-proxy ]; then
    die "Port $port sudah dipakai '$holder' (mis. nginx/apache untuk situs lain). Jangan dihentikan bila melayani
    project lain — lihat docs/DEPLOY.md bagian \"VPS bersama\"."
  fi
done
ok "Port ${HTTP_PORT} & ${HTTPS_PORT} tersedia"
if [ "$BEHIND_NGINX" = 1 ]; then
  ok "Mode di belakang nginx: ERP di 127.0.0.1:${HTTP_PORT} (tidak dibuka ke internet; firewall tidak diubah)"
elif command -v ufw >/dev/null && ufw status 2>/dev/null | grep -q "Status: active"; then
  ufw allow "${HTTP_PORT}/tcp" >/dev/null; ufw allow "${HTTPS_PORT}/tcp" >/dev/null
  ok "Firewall ufw: port ${HTTP_PORT}/${HTTPS_PORT} dibuka"
else
  info "Firewall ufw tidak aktif — pastikan firewall penyedia VPS membuka port ${HTTP_PORT} & ${HTTPS_PORT}"
fi
DNS_OK=0
if [ -n "$DOMAIN" ]; then
  dns_ip="$(getent ahostsv4 "$DOMAIN" 2>/dev/null | awk '{print $1; exit}' || true)"
  [ -z "$dns_ip" ] || DNS_OK=1
  if [ -z "$dns_ip" ]; then
    warn "DNS $DOMAIN belum ada. Buat A record → ${PUBLIC_IP}; HTTPS aktif otomatis setelah DNS mengarah ke server."
  elif [ "$dns_ip" != "$PUBLIC_IP" ]; then
    warn "DNS $DOMAIN → $dns_ip, IP server ${PUBLIC_IP}. Bila tidak lewat proxy (mis. Cloudflare), perbaiki A record."
  else
    ok "DNS $DOMAIN → $dns_ip"
  fi
fi

# ── 5. build & jalankan ──────────────────────────────────────────────────────
# MongoDB replica set (audit data 2026-12-12 L-20): compose menjalankan mongod --replSet rs0 dan healthcheck-nya
# menjalankan rs.initiate sekali (idempoten; data standalone lama ikut terpakai apa adanya). Instalasi lama yang masih
# standalone: sebelum container mongo dibuat ulang, backend dihentikan & database dibackup penuh (titik rollback).
REPLSET_UPGRADE=0
replset_upgrade_prepare() {
  [ -n "$(docker compose ps -q mongo 2>/dev/null)" ] || return 0      # instal baru / container tidak berjalan
  local set_name pre
  set_name="$(mongo_admin 'db.hello().setName || "standalone"')" || return 0
  [ "$set_name" = standalone ] || return 0
  step "Upgrade MongoDB: standalone → replica set rs0 (sekali saja)"
  info "Wajib untuk transaksi multi-dokumen (GR, hutang & jurnal tersimpan utuh atau tidak sama sekali)."
  info "Data tetap di volume yang sama. Aplikasi BERHENTI selama backup + restart MongoDB (biasanya 1–5 menit;"
  info "rencanakan 5–15 menit di luar jam operasional). Rollback: docs/DEPLOY.md §4a."
  confirm "Lanjutkan upgrade sekarang?" \
    || die "Dibatalkan — belum ada yang diubah (image baru sudah dibangun; container lama tetap berjalan)."
  install -d -m 700 "$BACKUP_DIR"
  pre="$BACKUP_DIR/pre-replset-$(date +%F-%H%M).archive.gz"
  docker compose stop backend >/dev/null 2>&1 || true                 # hentikan tulis → backup konsisten
  if ! (umask 077; docker compose exec -T mongo mongodump --quiet --archive --gzip --db "$DB_NAME" > "$pre.part") \
     || [ ! -s "$pre.part" ]; then
    rm -f "$pre.part"; docker compose start backend >/dev/null 2>&1 || true
    die "Backup sebelum upgrade gagal — MongoDB tidak diubah, backend dijalankan lagi"
  fi
  mv "$pre.part" "$pre"
  ok "Backup sebelum upgrade: $pre ($(du -h "$pre" | cut -f1)) — pulihkan: docs/DEPLOY.md §4a"
  REPLSET_UPGRADE=1
}

step "Build & menjalankan aplikasi (pertama kali ±5–15 menit)"
docker compose build --pull
replset_upgrade_prepare
docker compose up -d --remove-orphans backend      # mongo ikut; web menyusul sesudah backend benar-benar menjawab
backend_ok() { docker compose exec -T backend python -c \
  "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8001/api/health', timeout=4).status == 200 else 1)" >/dev/null 2>&1; }
# Sesudah naik versi, backend menyesuaikan data lama sebelum melayani (±3,5 menit di VPS 2 core, 25 Des 2026): ditunggu
# sampai 30 menit. Backend yang mati berulang = galat sungguhan → berhenti segera dan tampilkan log-nya.
backend_restarts() { docker inspect -f '{{.RestartCount}}' "$(docker compose ps -aq backend)" 2>/dev/null || echo 0; }
wait_backend() {
  local start=$SECONDS before next=1 min
  before="$(backend_restarts)"
  until backend_ok; do
    if [ $(($(backend_restarts) - before)) -ge 2 ]; then
      docker compose logs --tail=60 backend; die "Backend berhenti karena galat saat menyala (log di atas). Data tidak dihapus."
    fi
    min=$(((SECONDS - start) / 60))
    [ "$min" -lt 30 ] || { docker compose logs --tail=60 backend; die "Backend belum menjawab dalam 30 menit"; }
    if [ "$min" -ge "$next" ]; then info "Masih menyiapkan data ($min menit) — wajar sesudah naik versi, biarkan berjalan"; next=$((min + 1)); fi
    sleep 5
  done
}
wait_backend
docker compose up -d --remove-orphans
ok "MongoDB, backend & web berjalan"
rs_state="$(mongo_admin 'const h = db.hello(); print((h.setName || "standalone") + " " + (h.isWritablePrimary ? "primary" : "bukan-primary"))' || true)"
if [ "$rs_state" = "rs0 primary" ]; then
  ok "MongoDB replica set rs0 aktif (transaksi multi-dokumen tersedia)"
  [ "$REPLSET_UPGRADE" != 1 ] || ok "Upgrade ke replica set selesai — data tetap ($(mongo_eval 'db.users.countDocuments({})' | tr -dc '0-9') pengguna)"
else
  warn "MongoDB belum replica set (${rs_state:-tidak terbaca}) — transaksi TIDAK aktif; alur uang berjalan tanpa atomisitas."
  warn "Periksa: docker compose logs mongo; docs/DEPLOY.md §4a"
fi

setup_nginx() {
  step "Menghubungkan ke nginx yang ada (situs lain tidak diubah)"
  local conf link="" v6=""
  if [ -d /etc/nginx/sites-enabled ]; then conf=/etc/nginx/sites-available/fnb-erp.conf; link=/etc/nginx/sites-enabled/fnb-erp.conf
  else conf=/etc/nginx/conf.d/fnb-erp.conf; fi
  if [ -f "$conf" ]; then
    ok "Blok nginx ERP sudah ada ($conf) — tidak diubah"
  else
    nginx -t >/dev/null 2>&1 || { nginx -t || true; die "Konfigurasi nginx yang ada sedang error — perbaiki dulu (ERP belum mengubah apa pun)"; }
    if grep -RqsE "server_name[^;]*[[:space:]]${DOMAIN//./\\.}([[:space:];]|$)" /etc/nginx/sites-enabled /etc/nginx/conf.d /etc/nginx/nginx.conf; then
      die "Domain $DOMAIN sudah dipakai blok server nginx lain — pakai subdomain khusus ERP (mis. erp.<domain-anda>)"
    fi
    grep -RqsE "listen[[:space:]]+\[::\]" /etc/nginx/sites-enabled /etc/nginx/conf.d && v6="    listen [::]:80;"
    cat > "$conf" <<NGINX
# FnB Group ERP — dibuat deploy/install.sh. Meneruskan $DOMAIN ke container ERP (127.0.0.1:${HTTP_PORT}).
# certbot menambahkan HTTPS ke blok ini. Situs lain tidak bergantung pada berkas ini.
server {
    listen 80;
${v6}
    server_name $DOMAIN;
    client_max_body_size 25m;

    location / {
        proxy_pass http://127.0.0.1:${HTTP_PORT};
        proxy_http_version 1.1;
        proxy_set_header Host \$host;                                   # wajib: cek CSRF same-origin
        proxy_set_header X-Forwarded-For \$proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto \$scheme;
        proxy_read_timeout 300s;                                         # laporan/AI yang lama
        proxy_send_timeout 300s;
    }
}
NGINX
    [ -z "$link" ] || ln -sf "$conf" "$link"
    if ! nginx -t >/dev/null 2>&1; then
      nginx -t || true; rm -f "$conf"; [ -z "$link" ] || rm -f "$link"
      die "nginx menolak blok ERP — dibatalkan, konfigurasi nginx kembali seperti semula"
    fi
    systemctl reload nginx
    ok "nginx: $DOMAIN → 127.0.0.1:${HTTP_PORT} ($conf)"
  fi
  if grep -q "ssl_certificate" "$conf"; then ok "HTTPS sudah terpasang"; return 0; fi
  if [ "$DNS_OK" != 1 ]; then
    warn "HTTPS belum dipasang: DNS $DOMAIN belum ada. Setelah A record → ${PUBLIC_IP}: sudo certbot --nginx -d $DOMAIN --redirect"
    return 0
  fi
  if ! command -v certbot >/dev/null || ! certbot plugins 2>/dev/null | grep -q nginx; then
    apt-get install -y -qq certbot python3-certbot-nginx >/dev/null
  fi
  local acct=(--register-unsafely-without-email); [ -z "$ADMIN_EMAIL" ] || acct=(-m "$ADMIN_EMAIL")
  if certbot --nginx -d "$DOMAIN" --non-interactive --agree-tos --redirect --keep-until-expiring "${acct[@]}"; then
    ok "HTTPS aktif untuk $DOMAIN (certbot, perpanjangan otomatis)"
  else
    warn "certbot gagal — cek DNS/port 80, lalu: sudo certbot --nginx -d $DOMAIN --redirect"
  fi
}
[ "$BEHIND_NGINX" != 1 ] || setup_nginx

# ── 6. isi database ──────────────────────────────────────────────────────────
users="$(mongo_eval 'db.users.countDocuments({})' 2>/dev/null | tr -dc '0-9' || echo 0)"
ADMIN_PW=""; ADMIN_LOGIN=""
pw_from() { sed -n 's/^PASSWORD=//p' | tail -1; }
pw_env=(); [ -z "$ADMIN_PASSWORD" ] || pw_env=(-e "ADMIN_PASSWORD=$ADMIN_PASSWORD")  # kosong → dibuat acak di container
if [ "${users:-0}" -gt 0 ] && [ -n "$DATA_MODE" ]; then
  warn "Database $DB_NAME sudah berisi ${users} pengguna — langkah isi data dilewati"
  DATA_MODE=""
fi
case "$DATA_MODE" in
  kosong)
    step "Menyiapkan database produksi + Super Admin"
    out="$(docker compose exec -T "${pw_env[@]}" backend \
           python -m seed.seed_production --email "$ADMIN_EMAIL" --name "$ADMIN_NAME" --company "$COMPANY")"
    echo "$out" | grep -v '^PASSWORD=' | sed 's/^/    /'
    ADMIN_LOGIN="$(echo "$ADMIN_EMAIL" | tr '[:upper:]' '[:lower:]')"; ADMIN_PW="${ADMIN_PASSWORD:-$(echo "$out" | pw_from)}"
    [ -n "$ADMIN_PW" ] || die "Super Admin tidak dibuat: $out"
    ;;
  demo)
    step "Mengisi data demo (±2–5 menit)"
    printf '\n' | docker compose exec -T backend bash -c "cd /srv/erp && bash scripts/seed_reset.sh" \
      | grep -E "✓|✗|GAGAL|SELESAI|step" | tail -25 | sed 's/^/    /' || true
    [ "$(mongo_eval 'db.users.countDocuments({})' | tr -dc '0-9')" -gt 0 ] || die "Seed data demo gagal (lihat output di atas)"
    # Akun demo memakai password publik → ganti dengan password acak BERBEDA per akun (audit S-30: dulu satu password
    # untuk semua akun, termasuk Super Admin). Tabel akun hanya ditulis ke berkas kredensial root, tidak ke layar/log.
    out="$(docker compose exec -T "${pw_env[@]}" backend python -m seed.seed_production --reset-all-passwords)"
    echo "$out" | grep -vE '^(PASSWORD|ACCOUNT)=' | sed 's/^/    /'
    ADMIN_LOGIN="admin@fnbgroup.id"; ADMIN_PW="${ADMIN_PASSWORD:-$(echo "$out" | pw_from)}"
    DEMO_ACCOUNTS="$(echo "$out" | sed -n 's/^ACCOUNT=//p')"
    warn "Mode demo: hanya untuk uji coba — jangan dipakai untuk data nyata. Password akun demo lain: ${CRED_FILE}"
    ;;
  restore)
    step "Memulihkan database dari $(basename "$RESTORE_FILE")"
    # Arsip dari database bernama apa pun dipetakan ke DB_NAME. Arsip backup harian replica set (mongodump --oplog)
    # juga diterima: admin.* dilewati, oplog di dalamnya tidak diputar (pindah server = salinan malam hari saat sepi;
    # pulih titik-waktu di server yang sama: --oplogReplay, docs/DEPLOY.md §5).
    docker compose exec -T mongo mongorestore --quiet --archive --gzip --drop \
      --nsExclude 'admin.*' --nsExclude 'config.*' --nsExclude 'local.*' \
      --nsFrom '$db$.$coll$' --nsTo "${DB_NAME}.\$coll\$" < "$RESTORE_FILE"
    docker compose restart backend >/dev/null && wait_backend
    ok "Database dipulihkan ($(mongo_eval 'db.users.countDocuments({})' | tr -dc '0-9') pengguna). Login dengan akun lama."
    # check_key_on_startup mencatat baris ini bila kunci enkripsi bukan milik database yang dipulihkan (kosong/salah ketik)
    if [ "$(docker compose logs --tail=400 backend 2>/dev/null | grep -c '2FA TIDAK BISA LOGIN' || true)" -gt 0 ]; then
      warn "SECRETS_ENCRYPTION_KEY tidak cocok dengan database ini: akun ber-2FA TIDAK bisa login. Isi kunci lama di $ENV_FILE lalu"
      warn "  docker compose up -d backend — atau reset satu Super Admin: docker compose exec backend python -m scripts.mfa_reset --email <email>"
    fi
    info "Upload lama (foto/struk): docker compose cp ./uploads-lama/. backend:/data/uploads/ (lihat docs/DEPLOY.md)"
    ;;
esac
if [ -n "$ADMIN_PW" ]; then
  umask 077
  { echo "FnB Group ERP — akun awal ($(date '+%F %T'))"; echo "URL      : ${DOMAIN:+https://$DOMAIN}${DOMAIN:-http://$PUBLIC_IP}";
    echo "Login    : $ADMIN_LOGIN"; echo "Password : $ADMIN_PW";
    echo "Segera ganti password setelah login, simpan di password manager, lalu hapus file ini.";
    if [ -n "${DEMO_ACCOUNTS:-}" ]; then
      echo; echo "Semua akun demo — password acak, berbeda per akun (mode demo: jangan untuk data nyata):"
      echo "$DEMO_ACCOUNTS" | awk '{printf "  %-42s %s\n", $1, $2}'
    fi; } > "$CRED_FILE"
fi

# ── 7. backup harian ─────────────────────────────────────────────────────────
if [ "$NO_BACKUP" != 1 ]; then
  step "Memasang backup harian"
  install -d -m 700 "$BACKUP_DIR"
  # Logika backup, retensi bertingkat (harian 14 · mingguan 8 · bulanan 6), cek sisa disk & alarm gagal/ping pemantau
  # luar: deploy/backup.sh (ikut ter-update bersama kode). Bantuan: sudo fnb-erp-backup --help
  cat > /usr/local/bin/fnb-erp-backup <<EOF
#!/usr/bin/env bash
# Backup harian FnB Group ERP (dipasang oleh deploy/install.sh) — database + upload → $BACKUP_DIR. Bantuan: --help
exec bash "$APP_DIR/deploy/backup.sh" --app-dir "$APP_DIR" --backup-dir "$BACKUP_DIR" "\$@"
EOF
  chmod 700 /usr/local/bin/fnb-erp-backup
  echo "30 2 * * * root /usr/local/bin/fnb-erp-backup >> /var/log/fnb-erp-backup.log 2>&1" > /etc/cron.d/fnb-erp-backup
  chmod 644 /etc/cron.d/fnb-erp-backup
  # S-24: versi lama menyalin .env ke folder backup — salinan itu dihapus (.env asli di folder aplikasi tidak disentuh)
  old_env="$(find "$BACKUP_DIR" -maxdepth 1 -type f -name 'env-*' | wc -l)"
  if [ "$old_env" -gt 0 ]; then
    find "$BACKUP_DIR" -maxdepth 1 -type f -name 'env-*' -delete
    ok "$old_env salinan .env lama dihapus dari $BACKUP_DIR (secret tidak disimpan bersama arsip data)"
  fi
  ok "Tiap hari 02:30 → $BACKUP_DIR (database + upload; simpan harian 14 · mingguan 8 · bulanan 6; .env tidak ikut). Salin juga ke luar server secara berkala."
  if ! grep -qE '^(BACKUP_PING_URL|HEALTHCHECK_PING_URL)=.+' "$ENV_FILE" 2>/dev/null; then
    info "Alarm backup: gagal → log + notifikasi Super Admin. Tambah pemantau luar (mis. healthchecks.io): isi"
    info "  HEALTHCHECK_PING_URL / BACKUP_PING_URL di $ENV_FILE (docs/RUNBOOK.md)."
  fi
  # P1-14 / L-21: latihan pulih triwulanan — backup terbaru dipulihkan ke database sementara, diverifikasi, lalu
  # dihapus (database aktif tidak disentuh). Hasil: /var/log/fnb-erp-restore-drill.log (+ laporan per latihan).
  cat > /usr/local/bin/fnb-erp-restore-drill <<EOF
#!/usr/bin/env bash
# Latihan pulih / pemulihan ke database baru FnB Group ERP (dipasang oleh deploy/install.sh). Bantuan: --help
exec bash "$APP_DIR/deploy/restore-drill.sh" --app-dir "$APP_DIR" "\$@"
EOF
  chmod 700 /usr/local/bin/fnb-erp-restore-drill
  echo "15 4 1 1,4,7,10 * root /usr/local/bin/fnb-erp-restore-drill >> /var/log/fnb-erp-restore-drill-cron.log 2>&1" \
    > /etc/cron.d/fnb-erp-restore-drill
  chmod 644 /etc/cron.d/fnb-erp-restore-drill
  ok "Latihan pulih tiap triwulan (1 Jan/Apr/Jul/Okt 04:15) → /var/log/fnb-erp-restore-drill.log; manual: sudo fnb-erp-restore-drill"
fi

# ── 8. cek akhir ─────────────────────────────────────────────────────────────
step "Cek akhir"
if [ "$BEHIND_NGINX" = 1 ]; then
  URL="https://$DOMAIN"
  if curl -fsS --max-time 5 -H "Host: $DOMAIN" "http://127.0.0.1/api/health" >/dev/null 2>&1; then
    ok "nginx → ERP tersambung (http://127.0.0.1 dengan Host $DOMAIN)"
  else
    warn "nginx belum meneruskan $DOMAIN ke ERP — cek: nginx -t; curl -H 'Host: $DOMAIN' http://127.0.0.1/api/health"
  fi
  if curl -fsS --max-time 8 "$URL/api/health" >/dev/null 2>&1; then ok "$URL aktif (HTTPS)"
  else warn "$URL belum bisa diakses dari server ini — biasanya DNS/HTTPS belum siap (lihat pesan certbot di atas)"; fi
elif [ -n "$DOMAIN" ]; then
  URL="https://$DOMAIN"
  for _ in $(seq 1 24); do curl -fsS --max-time 5 "$URL/api/health" >/dev/null 2>&1 && break; sleep 5; done
  if curl -fsS --max-time 5 "$URL/api/health" >/dev/null 2>&1; then ok "$URL aktif (HTTPS)"
  else warn "$URL belum bisa diakses — biasanya DNS belum mengarah ke ${PUBLIC_IP} atau port 80/443 diblok. Cek: docker compose logs web"; fi
else
  URL="http://${PUBLIC_IP}"; [ "$HTTP_PORT" = 80 ] || URL="$URL:$HTTP_PORT"
  curl -fsS --max-time 5 "http://127.0.0.1:${HTTP_PORT}/api/health" >/dev/null && ok "$URL aktif (tanpa HTTPS — hanya uji)"
fi

echo
echo "${B}${G}Selesai.${N} FnB Group ERP berjalan di ${B}${URL}${N}"
if [ -n "$ADMIN_PW" ]; then
  echo "  Login    : ${B}${ADMIN_LOGIN}${N}"
  echo "  Password : ${B}${ADMIN_PW}${N}   (juga disimpan di ${CRED_FILE}, hanya root)"
  echo "  ${Y}Ganti password setelah login pertama, lalu hapus ${CRED_FILE}.${N}"
fi
echo "  Konfigurasi & secret : $ENV_FILE  ${Y}(TIDAK ikut backup harian — simpan salinannya terpisah di tempat aman)${N}"
echo "  Update aplikasi      : sudo bash $APP_DIR/deploy/install.sh"
echo "  Log                  : cd $APP_DIR && docker compose logs -f backend"
[ "$BEHIND_NGINX" != 1 ] || echo "  nginx ERP            : /etc/nginx/sites-available/fnb-erp.conf → 127.0.0.1:${HTTP_PORT}"
[ "$NO_BACKUP" = 1 ] || echo "  Backup manual        : sudo fnb-erp-backup   (otomatis tiap hari, $BACKUP_DIR)"
[ "$NO_BACKUP" = 1 ] || echo "  Latihan pulih        : sudo fnb-erp-restore-drill   (otomatis tiap triwulan; pemulihan: --swap, docs/DEPLOY.md §5b)"
echo "  Panduan lengkap      : $APP_DIR/docs/DEPLOY.md"
