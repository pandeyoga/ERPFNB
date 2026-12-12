#!/usr/bin/env bash
# =============================================================================
# FnB Group ERP — latihan pulih & pemulihan backup ke database BARU (audit data 2026-12-12 P1-14 / L-21 / R4-32).
#
#   sudo bash deploy/restore-drill.sh                 LATIHAN: arsip backup terbaru → database sementara <db>_drill →
#                                                     verifikasi → laporan → database sementara dihapus. Database aktif
#                                                     dan aplikasi tidak disentuh.
#   sudo bash deploy/restore-drill.sh --archive FILE  arsip tertentu: db-*.archive.gz (backup harian, mongodump) atau
#                                                     fnb-backup-*.tar.gz (unduhan Admin › Data management)
#   sudo bash deploy/restore-drill.sh --swap [--archive FILE]
#                                                     PULIHKAN SUNGGUHAN: backend berhenti (tidak ada tulisan) → arsip →
#                                                     database BARU <db>_rYYYYmmddHHMM → verifikasi → DB_NAME di .env
#                                                     diganti → backend start. Database lama tetap utuh (jalan kembali).
#   sudo bash deploy/restore-drill.sh --rollback      kembali ke database sebelum swap (DB_NAME_PREVIOUS di .env)
#   sudo bash deploy/restore-drill.sh --drop-old      hapus database sebelumnya setelah hasil swap diterima
#
# Opsi: --source-db NAMA  nama database DI DALAM arsip harian (bawaan: DB_NAME aktif)
#       --keep            database sementara/hasil gagal tidak dihapus (untuk diperiksa)
#       --yes             tanpa pertanyaan (wajib untuk --swap/--rollback/--drop-old tanpa terminal)
#       --app-dir DIR     folder instalasi (bawaan: folder induk skrip ini)
# Exit: 0 lulus · 1 verifikasi/pemulihan gagal · 2 galat penggunaan/prasyarat.
# Laporan: /var/log/fnb-erp-restore-drill/<waktu>-<mode>.txt; ringkasan: /var/log/fnb-erp-restore-drill.log.
# install.sh memasang latihan triwulanan (/etc/cron.d/fnb-erp-restore-drill) dan perintah `fnb-erp-restore-drill`.
# Panduan: docs/DEPLOY.md §5b.
# =============================================================================
set -Eeuo pipefail

MODE=drill
ARCHIVE=""
SOURCE_DB=""
KEEP=0
ASSUME_YES="${ASSUME_YES:-0}"
APP_DIR="${APP_DIR:-$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)}"
BACKUP_DIR="${BACKUP_DIR:-/var/backups/fnb-erp}"
REPORT_DIR="${REPORT_DIR:-/var/log/fnb-erp-restore-drill}"
SUMMARY_LOG="${SUMMARY_LOG:-/var/log/fnb-erp-restore-drill.log}"
LOCK_FILE="${LOCK_FILE:-/run/lock/fnb-erp-restore-drill.lock}"
CTMP=/data/backups/tmp            # folder sementara di volume backups container backend

usage() { sed -n '3,24p' "${BASH_SOURCE[0]}" | sed -e 's/^# \{0,1\}//'; exit 0; }
info() { echo "    $*"; }
ok()   { echo "  ✓ $*"; }
warn() { echo "  ! $*" >&2; }
die()  { echo "  ✗ $1" >&2; exit "${2:-2}"; }
need_arg() { [ -n "${2:-}" ] || die "$1 butuh nilai (lihat --help)"; }

while [ $# -gt 0 ]; do
  case "$1" in
    --archive) need_arg "$1" "${2:-}"; ARCHIVE="$2"; shift 2 ;;
    --source-db) need_arg "$1" "${2:-}"; SOURCE_DB="$2"; shift 2 ;;
    --app-dir) need_arg "$1" "${2:-}"; APP_DIR="$2"; shift 2 ;;
    --swap) MODE=swap; shift ;;
    --rollback) MODE=rollback; shift ;;
    --drop-old) MODE=drop-old; shift ;;
    --keep) KEEP=1; shift ;;
    --yes|-y) ASSUME_YES=1; shift ;;
    -h|--help) usage ;;
    *) die "Opsi tidak dikenal: $1 (lihat --help)" ;;
  esac
done

[ "$(id -u)" -eq 0 ] || die "Jalankan sebagai root: sudo bash $0"
cd "$APP_DIR" 2>/dev/null || die "Folder instalasi tidak ada: $APP_DIR"
[ -f docker-compose.yml ] && [ -f .env ] || die "Bukan folder instalasi ERP (docker-compose.yml/.env tidak ada): $APP_DIR"
ENV_FILE="$APP_DIR/.env"

mkdir -p "$(dirname "$LOCK_FILE")"
exec 9>"$LOCK_FILE"
flock -n 9 || die "Latihan/pemulihan lain sedang berjalan ($LOCK_FILE)"

# ── pembantu ─────────────────────────────────────────────────────────────────
get_env() { { grep -E "^$1=" "$ENV_FILE" 2>/dev/null || true; } | tail -1 | cut -d= -f2- ; }
set_env() {  # set_env KEY VALUE — ganti baris KEY= atau tambahkan (sama seperti install.sh)
  local k="$1" v="$2"
  if grep -qE "^#? ?${k}=" "$ENV_FILE"; then
    awk -v k="$k" -v v="$v" 'BEGIN{d=0} { if (!d && $0 ~ ("^#? ?" k "=")) { print k "=" v; d=1 } else print }' \
      "$ENV_FILE" > "$ENV_FILE.tmp" && cat "$ENV_FILE.tmp" > "$ENV_FILE" && rm -f "$ENV_FILE.tmp"
  else
    echo "${k}=${v}" >> "$ENV_FILE"
  fi
}
unset_env() { sed -i "/^$1=/d" "$ENV_FILE"; }
valid_db() { [[ "$1" =~ ^[A-Za-z0-9_-]{1,64}$ ]]; }
confirm() {  # aksi yang mengubah data: tanpa --yes dan tanpa terminal → TIDAK
  [ "$ASSUME_YES" = 1 ] && return 0
  { : </dev/tty; } 2>/dev/null || return 1
  local a; read -r -p "    $1 [y/N]: " a </dev/tty || true
  [[ "$a" =~ ^[YyJj] ]]
}
mongosh_eval() { docker compose exec -T mongo mongosh --quiet --eval "$1" | tr -d '\r'; }
db_exists() { [ "$(mongosh_eval "print(db.getMongo().getDBNames().includes('$1'))")" = true ]; }
drop_db() {  # drop_db NAMA — tidak pernah database aktif
  valid_db "$1" && [ "$1" != "$LIVE" ] || die "Menolak menghapus database $1"
  docker compose exec -T mongo mongosh --quiet "$1" --eval 'db.dropDatabase().ok' >/dev/null
}
dc_run() { docker compose run --rm --no-deps -T backend "$@"; }   # container sekali-jalan (backend boleh berhenti)
backend_ok() { docker compose exec -T backend python -c \
  "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8001/api/health', timeout=4).status == 200 else 1)" >/dev/null 2>&1; }
wait_backend() { local _; for _ in $(seq 1 "${HEALTH_TRIES:-60}"); do backend_ok && return 0; sleep 5; done; return 1; }

LIVE="$(get_env DB_NAME)"; LIVE="${LIVE:-fnb_erp}"
valid_db "$LIVE" || die "DB_NAME di .env tidak valid: $LIVE"
BASE="$(echo "$LIVE" | sed -E 's/_r[0-9]{12}$//')"
TS="$(date +%F-%H%M%S)"
mkdir -p "$REPORT_DIR"
chmod 700 "$REPORT_DIR"
REPORT="$REPORT_DIR/$TS-$MODE.txt"
WORK="$(mktemp -d)"
TARGET=""
DROP_TARGET_ON_EXIT=0
START_BACKEND_ON_EXIT=0
cleanup() {
  local rc=$?
  if [ "$DROP_TARGET_ON_EXIT" = 1 ] && [ -n "$TARGET" ] && [ "$KEEP" != 1 ]; then
    if drop_db "$TARGET" 2>/dev/null; then info "Database $TARGET dihapus"; else warn "Gagal menghapus database $TARGET — hapus manual"; fi
  fi
  if [ "$START_BACKEND_ON_EXIT" = 1 ]; then
    if docker compose start backend >/dev/null 2>&1; then info "Backend dijalankan lagi (database $LIVE, tidak berubah)"
    else warn "Backend gagal dijalankan lagi — jalankan: docker compose start backend"; fi
  fi
  rm -rf "$WORK"
  exit "$rc"
}
trap cleanup EXIT
summary() {  # satu baris per jalan di $SUMMARY_LOG
  local rep=""; [ -f "$REPORT" ] && rep=" laporan=$REPORT"
  echo "$(date '+%F %T') $MODE $1 db=${TARGET:-$LIVE}${ARCHIVE:+ arsip=$(basename "$ARCHIVE")}$rep" >> "$SUMMARY_LOG"
}

mongosh_eval 'db.hello().ok' >/dev/null 2>&1 || die "MongoDB (service mongo) tidak berjalan — docker compose up -d mongo"

pick_archive() {
  if [ -z "$ARCHIVE" ]; then
    ARCHIVE="$(find "$BACKUP_DIR" -maxdepth 1 -type f -name 'db-*.archive.gz' -printf '%T@ %p\n' 2>/dev/null \
               | sort -nr | head -1 | cut -d' ' -f2-)"
    [ -n "$ARCHIVE" ] || die "Tidak ada backup harian db-*.archive.gz di $BACKUP_DIR (jalankan: fnb-erp-backup)"
  fi
  [ -s "$ARCHIVE" ] || die "Arsip tidak ada/kosong: $ARCHIVE"
  ARCHIVE="$(readlink -f "$ARCHIVE")"
}

check_disk() {  # ruang kosong Docker ≥ 1,5 × ukuran database aktif (data + index)
  local need avail root
  need="$(mongosh_eval "const s = db.getSiblingDB('$LIVE').stats(); print(Math.ceil((s.storageSize + s.indexSize) * 1.5 / 1024))" || echo 0)"
  root="$(docker info -f '{{.DockerRootDir}}' 2>/dev/null || echo /var/lib/docker)"
  avail="$(df -Pk "$root" 2>/dev/null | awk 'NR==2 {print $4}')"
  if [ -n "$avail" ] && [ "${need:-0}" -gt "$avail" ] 2>/dev/null; then
    die "Ruang disk kurang: butuh ±$((need / 1024)) MB kosong di $root, tersedia $((avail / 1024)) MB"
  fi
}

check_image() {
  dc_run test -f scripts/restore_drill.py >/dev/null 2>&1 \
    || die "Image backend belum memuat scripts/restore_drill.py — perbarui aplikasi dulu: sudo bash $APP_DIR/deploy/install.sh"
}

APP_ARCHIVE=0   # 1 = arsip aplikasi .tar.gz: jumlah per koleksi ada di $CTMP/restore-drill.expect.json (volume backups)
ctmp_clean() { dc_run rm -f "$CTMP/restore-drill.tar.gz" "$CTMP/restore-drill.expect.json" >/dev/null 2>&1 || true; }

restore_into() {  # restore_into DB_TUJUAN → $WORK/restore.log
  local target="$1"
  if [[ "$ARCHIVE" == *.tar.gz ]]; then
    APP_ARCHIVE=1
    info "Arsip aplikasi (BSON .tar.gz) → $target (divalidasi penuh oleh backend)"
    if ! dc_run sh -c "mkdir -p $CTMP && cat > $CTMP/restore-drill.tar.gz" < "$ARCHIVE" \
       || ! dc_run python scripts/restore_drill.py restore --archive "$CTMP/restore-drill.tar.gz" --target "$target" \
              --expect-out "$CTMP/restore-drill.expect.json" > "$WORK/restore.log" 2>&1; then
      tail -20 "$WORK/restore.log" >&2
      ctmp_clean
      return 1
    fi
  else
    local src="${SOURCE_DB:-$LIVE}"
    valid_db "$src" || die "--source-db tidak valid: $src"
    info "Backup harian (mongodump) $src.* → $target.* (oplog arsip tidak diputar saat ganti nama)"
    if ! docker compose exec -T mongo mongorestore --archive --gzip --nsInclude "${src}.*" \
         --nsFrom "${src}.\$coll\$" --nsTo "${target}.\$coll\$" < "$ARCHIVE" > "$WORK/restore.log" 2>&1; then
      tail -20 "$WORK/restore.log" >&2
      return 1
    fi
    if grep -qE '(^|[[:space:]])0 document\(s\) restored successfully' "$WORK/restore.log"; then
      warn "Tidak ada dokumen $src.* di arsip ini — arsip dari sebelum swap? Ulangi dengan --source-db <nama DB saat backup>"
    fi
  fi
}

verify() {  # verify DB_TUJUAN → laporan di $REPORT, exit status verifikasi (0 lulus)
  local target="$1" rc=0
  local args=(python scripts/restore_drill.py verify --db "$target" --compare-db "$LIVE"
              --archive-label "$(basename "$ARCHIVE")")
  if [ "$APP_ARCHIVE" = 1 ]; then
    args+=(--expect-json "$CTMP/restore-drill.expect.json")
  else
    args+=(--restore-log -)
  fi
  { echo "Mode: $MODE · waktu: $(date '+%F %T %Z') · server: $(hostname) · DB aktif: $LIVE"; echo; } > "$REPORT"
  dc_run "${args[@]}" < "$WORK/restore.log" | tee -a "$REPORT" || rc=$?
  [ "$APP_ARCHIVE" != 1 ] || ctmp_clean
  { echo; echo "Log pemulihan:"; tail -50 "$WORK/restore.log"; } >> "$REPORT"
  chmod 600 "$REPORT"
  return "$rc"
}

# ── mode ─────────────────────────────────────────────────────────────────────
do_drill() {
  pick_archive
  check_image
  check_disk
  TARGET="${BASE}_drill"
  echo "Latihan pulih: $(basename "$ARCHIVE") → database sementara $TARGET (database aktif $LIVE tidak disentuh)"
  if db_exists "$TARGET"; then drop_db "$TARGET"; info "Sisa latihan sebelumnya ($TARGET) dihapus"; fi
  DROP_TARGET_ON_EXIT=1
  local rc=0
  restore_into "$TARGET" || rc=1
  if [ "$rc" = 0 ]; then verify "$TARGET" || rc=$?; fi
  if [ "$rc" = 0 ]; then
    summary LULUS; echo "LATIHAN PULIH OK — laporan: $REPORT"
  else
    summary GAGAL; echo "LATIHAN PULIH GAGAL — laporan: $REPORT" >&2
  fi
  [ "$KEEP" != 1 ] || info "--keep: database $TARGET TIDAK dihapus (hapus manual setelah diperiksa)"
  return "$rc"
}

do_swap() {
  local prev
  prev="$(get_env DB_NAME_PREVIOUS)"
  if [ -n "$prev" ] && [ "$prev" != "$LIVE" ] && valid_db "$prev" && db_exists "$prev"; then
    die "Database sebelumnya ($prev) dari pemulihan terdahulu masih ada — selesaikan dulu: --rollback atau --drop-old"
  fi
  pick_archive
  check_image
  check_disk
  TARGET="${BASE}_r$(date +%Y%m%d%H%M)"
  db_exists "$TARGET" && die "Database $TARGET sudah ada — tunggu satu menit lalu ulangi"
  echo "PEMULIHAN: $(basename "$ARCHIVE") → database BARU $TARGET, lalu aplikasi dialihkan dari $LIVE."
  info "Aplikasi BERHENTI selama pemulihan & verifikasi (tidak ada tulisan yang hilang diam-diam)."
  info "Data sesudah waktu backup TIDAK ikut — tetap tersimpan di $LIVE (jalan kembali: --rollback)."
  confirm "Lanjutkan pemulihan?" || die "Dibatalkan (tanpa terminal: tambahkan --yes)" 1
  docker compose stop backend >/dev/null
  START_BACKEND_ON_EXIT=1
  DROP_TARGET_ON_EXIT=1
  local rc=0
  restore_into "$TARGET" || rc=1
  if [ "$rc" = 0 ]; then verify "$TARGET" || rc=$?; fi
  if [ "$rc" != 0 ]; then
    summary GAGAL
    die "Verifikasi GAGAL — aplikasi TIDAK dialihkan (tetap $LIVE). Laporan: $REPORT" 1
  fi
  set_env DB_NAME_PREVIOUS "$LIVE"
  set_env DB_NAME "$TARGET"
  DROP_TARGET_ON_EXIT=0
  START_BACKEND_ON_EXIT=0
  docker compose up -d backend >/dev/null
  if ! wait_backend; then
    warn "Backend tidak sehat dengan $TARGET — dikembalikan otomatis ke $LIVE"
    set_env DB_NAME "$LIVE"
    set_env DB_NAME_PREVIOUS "$TARGET"
    docker compose up -d backend >/dev/null
    wait_backend || warn "Backend juga belum sehat dengan $LIVE — cek: docker compose logs backend"
    summary GAGAL
    die "Swap dibatalkan; database $TARGET disimpan untuk diperiksa (hapus: --drop-old)" 1
  fi
  summary LULUS
  echo "PEMULIHAN SELESAI — aplikasi memakai $TARGET (sebelumnya $LIVE). Laporan: $REPORT"
  info "Cek aplikasi (login, beberapa transaksi). Kembali: sudo bash $0 --rollback"
  info "Setelah diterima: sudo bash $0 --drop-old (hapus $LIVE). Selama $LIVE ada, backup harian ikut memuatnya."
  info "Upload (foto/struk) tidak termasuk — pulihkan dari uploads-*.tar.gz bila perlu (docs/DEPLOY.md §5)."
}

do_rollback() {
  local prev
  prev="$(get_env DB_NAME_PREVIOUS)"
  [ -n "$prev" ] || die "DB_NAME_PREVIOUS tidak ada di .env — belum pernah swap"
  valid_db "$prev" && [ "$prev" != "$LIVE" ] || die "DB_NAME_PREVIOUS tidak valid: $prev"
  db_exists "$prev" || die "Database $prev sudah tidak ada"
  echo "ROLLBACK: aplikasi dialihkan dari $LIVE kembali ke $prev."
  info "Tulisan sejak swap tetap di $LIVE (tidak ikut pindah)."
  confirm "Lanjutkan rollback?" || die "Dibatalkan (tanpa terminal: tambahkan --yes)" 1
  set_env DB_NAME "$prev"
  set_env DB_NAME_PREVIOUS "$LIVE"
  docker compose up -d backend >/dev/null
  wait_backend || die "Backend tidak sehat setelah rollback — cek: docker compose logs backend" 1
  TARGET="$prev"
  summary LULUS
  echo "ROLLBACK SELESAI — aplikasi memakai $prev. Database $LIVE tetap ada (hapus: --drop-old)."
}

do_drop_old() {
  local prev
  prev="$(get_env DB_NAME_PREVIOUS)"
  if [ -z "$prev" ]; then echo "Tidak ada database sebelumnya (DB_NAME_PREVIOUS kosong) — tidak ada yang dihapus"; return 0; fi
  valid_db "$prev" && [ "$prev" != "$LIVE" ] || die "DB_NAME_PREVIOUS tidak valid: $prev"
  if ! db_exists "$prev"; then unset_env DB_NAME_PREVIOUS; echo "Database $prev sudah tidak ada"; return 0; fi
  echo "HAPUS PERMANEN database $prev (aplikasi memakai $LIVE). Pastikan hasil pemulihan sudah dicek."
  confirm "Hapus $prev?" || die "Dibatalkan (tanpa terminal: tambahkan --yes)" 1
  drop_db "$prev"
  unset_env DB_NAME_PREVIOUS
  TARGET="$prev"
  summary LULUS
  echo "Database $prev dihapus."
}

case "$MODE" in
  drill) do_drill ;;
  swap) do_swap ;;
  rollback) do_rollback ;;
  drop-old) do_drop_old ;;
esac
