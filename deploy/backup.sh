#!/usr/bin/env bash
# =============================================================================
# FnB Group ERP — backup harian: database + upload → BACKUP_DIR. install.sh memasangnya sebagai `fnb-erp-backup`
# (cron 02:30, log /var/log/fnb-erp-backup.log).
#
#   sudo fnb-erp-backup                      (= sudo bash deploy/backup.sh --app-dir DIR --backup-dir DIR)
#
# Isi: db-<waktu>.archive.gz (mongodump) + uploads-<waktu>.tar.gz. .env (JWT_SECRET, SECRETS_ENCRYPTION_KEY) sengaja
# TIDAK ikut (audit S-24) — simpan salinannya terpisah (password manager/brankas).
# Replica set → mongodump --oplog: arsip konsisten titik-waktu (pulihkan dengan --oplogReplay, docs/DEPLOY.md §5);
# --oplog mensyaratkan dump seluruh instance (container mongo ERP hanya berisi database ERP). Standalone → per database.
# Retensi bertingkat: harian 14 hari · mingguan 8 (backup pertama tiap minggu ISO, folder weekly/) · bulanan 6 (backup
# pertama tiap bulan, monthly/). Mingguan/bulanan = hard link arsip harian (tidak memakan disk dua kali).
# Sebelum dump: sisa disk dicek (perkiraan ukuran backup terakhir × 1,5 + cadangan BACKUP_MIN_FREE_MB, bawaan 1024).
# Alarm (tanpa secret di skrip):
#   - gagal → baris "backup GAGAL" di log + syslog (tag fnb-erp-backup); ping <URL>/fail ke pemantau luar; alarm ops lewat
#     backend (notifikasi Super Admin + Telegram ops, maks. 1 per 6 jam: python -m services.ops_alerts backup-failed);
#   - sukses → ping <URL>. URL = BACKUP_PING_URL di .env (kosong → HEALTHCHECK_PING_URL). Di pemantau (mis.
#     healthchecks.io) atur periode 1 hari + tenggang 2 jam: backup yang TIDAK jalan sama sekali juga terdeteksi.
# Pengaturan (env proses atau .env): BACKUP_KEEP_DAILY (14) · BACKUP_KEEP_WEEKLY (8) · BACKUP_KEEP_MONTHLY (6) ·
#   BACKUP_MIN_FREE_MB (1024).
# Exit: 0 OK · 1 gagal · 2 galat penggunaan.
# =============================================================================
set -euo pipefail

APP_DIR="${APP_DIR:-$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)}"
BACKUP_DIR="${BACKUP_DIR:-/var/backups/fnb-erp}"
LOCK_FILE="${BACKUP_LOCK_FILE:-/run/lock/fnb-erp-backup.lock}"

usage() { sed -n '3,22p' "${BASH_SOURCE[0]}" | sed -e 's/^# \{0,1\}//'; exit 0; }
while [ $# -gt 0 ]; do
  case "$1" in
    --app-dir) APP_DIR="${2:?--app-dir butuh nilai}"; shift 2 ;;
    --backup-dir) BACKUP_DIR="${2:?--backup-dir butuh nilai}"; shift 2 ;;
    -h|--help) usage ;;
    *) echo "Opsi tidak dikenal: $1 (lihat --help)" >&2; exit 2 ;;
  esac
done

ENV_FILE="$APP_DIR/.env"
get_env() {  # nilai KEY dari .env (baris terakhir), tanpa tanda kutip pembungkus
  [ -f "$ENV_FILE" ] || return 0
  { grep -E "^$1=" "$ENV_FILE" 2>/dev/null || true; } | tail -1 | cut -d= -f2- | sed -e 's/^["'\'']//' -e 's/["'\'']$//'
}
setting() {  # setting KEY BAWAAN — env proses > .env > bawaan (cron install.sh ditulis ulang tiap update → atur di .env)
  local v="${!1:-}"; [ -n "$v" ] || v="$(get_env "$1")"; echo "${v:-$2}"
}
KEEP_DAILY="$(setting BACKUP_KEEP_DAILY 14)"
KEEP_WEEKLY="$(setting BACKUP_KEEP_WEEKLY 8)"
KEEP_MONTHLY="$(setting BACKUP_KEEP_MONTHLY 6)"
MIN_FREE_MB="$(setting BACKUP_MIN_FREE_MB 1024)"
for n in "$KEEP_DAILY" "$KEEP_WEEKLY" "$KEEP_MONTHLY" "$MIN_FREE_MB"; do
  [[ "$n" =~ ^[0-9]+$ ]] || { echo "BACKUP_KEEP_*/BACKUP_MIN_FREE_MB harus angka: $n" >&2; exit 2; }
done

STEP="persiapan"
DB_OUT=""
UP_OUT=""
ping_url() {
  local u; u="$(get_env BACKUP_PING_URL)"; [ -n "$u" ] || u="$(get_env HEALTHCHECK_PING_URL)"
  [[ "$u" =~ ^https?:// ]] && echo "${u%/}" || true
}
ping_monitor() {  # ping_monitor [fail] — best-effort, tanpa data
  local u; u="$(ping_url)"; [ -n "$u" ] || return 0
  [ "${1:-}" = fail ] && u="$u/fail"
  curl -fsS -m 10 --retry 3 -o /dev/null "$u" >/dev/null 2>&1 || echo "  ! ping pemantau luar gagal" >&2
}
log_err() { command -v logger >/dev/null 2>&1 && logger -t fnb-erp-backup -p user.err "$1" 2>/dev/null || true; }

NO_ALARM=0
finish() {  # trap EXIT: keluar tidak-nol (set -e di langkah mana pun) → bersihkan + alarm
  local rc=$?
  [ "$rc" -eq 0 ] && return 0
  [ "$NO_ALARM" = 1 ] && exit "$rc"   # tidak memegang kunci → berkas *.part milik backup yang sedang berjalan
  rm -f ${DB_OUT:+"$DB_OUT.part"} ${UP_OUT:+"$UP_OUT.part"} 2>/dev/null || true
  local msg="langkah '$STEP' gagal (exit $rc)"
  echo "$(date '+%F %T') backup GAGAL: $msg" || true
  log_err "backup GAGAL: $msg"
  ping_monitor fail || true
  # Alarm ops lewat backend (notifikasi + Telegram ops). Backend mati → baris log + ping /fail di atas tetap jalan.
  (cd "$APP_DIR" && timeout 90 docker compose exec -T backend python -m services.ops_alerts backup-failed \
     --detail "$msg" >/dev/null 2>&1) || echo "  ! alarm ops lewat backend tidak terkirim (backend mati?)" >&2
  exit 1
}
trap finish EXIT

cd "$APP_DIR"
install -d -m 700 "$BACKUP_DIR"
mkdir -p "$(dirname "$LOCK_FILE")"
exec 9>"$LOCK_FILE"
if ! flock -n 9; then NO_ALARM=1; echo "  ✗ Backup lain sedang berjalan ($LOCK_FILE)" >&2; exit 1; fi
rm -f "$BACKUP_DIR"/*.part 2>/dev/null || true   # sisa proses yang mati mendadak (kunci sudah dipegang: tidak ada pemilik lain)

# ── sisa disk ──────────────────────────────────────────────────────────────
STEP="cek sisa disk"
last_kb() {  # ukuran (KB) arsip terbaru yang cocok pola, 0 bila belum ada
  local f; f="$(find "$BACKUP_DIR" -maxdepth 1 -type f -name "$1" -printf '%T@ %p\n' 2>/dev/null | sort -nr | head -1 | cut -d' ' -f2-)"
  [ -n "$f" ] && du -k "$f" | cut -f1 || echo 0
}
need_kb=$(( ( $(last_kb 'db-*.archive.gz') + $(last_kb 'uploads-*.tar.gz') ) * 3 / 2 + MIN_FREE_MB * 1024 ))
free_kb="$(df -Pk "$BACKUP_DIR" | awk 'NR==2 {print $4}')"
if [ "${free_kb:-0}" -lt "$need_kb" ]; then
  echo "  ✗ Sisa disk $BACKUP_DIR $((free_kb / 1024)) MB < perkiraan kebutuhan $((need_kb / 1024)) MB (docs/RUNBOOK.md: disk penuh)" >&2
  false
fi

# ── dump ──────────────────────────────────────────────────────────────────
STEP="baca DB_NAME"
db_name="$(get_env DB_NAME)"; db_name="${db_name:-fnb_erp}"
ts="$(date +%F-%H%M)"
umask 077
DB_OUT="$BACKUP_DIR/db-$ts.archive.gz"
UP_OUT="$BACKUP_DIR/uploads-$ts.tar.gz"
STEP="mongodump"
if [ "$(docker compose exec -T mongo mongosh --quiet --eval 'db.hello().setName || ""' | tr -d '\r\n')" = rs0 ]; then
  mode=oplog; docker compose exec -T mongo mongodump --quiet --archive --gzip --oplog > "$DB_OUT.part"
else
  mode=db; docker compose exec -T mongo mongodump --quiet --archive --gzip --db "$db_name" > "$DB_OUT.part"
fi
[ -s "$DB_OUT.part" ]
mv "$DB_OUT.part" "$DB_OUT"
STEP="arsip upload"
docker compose exec -T backend tar czf - -C /data uploads > "$UP_OUT.part"
[ -s "$UP_OUT.part" ]
mv "$UP_OUT.part" "$UP_OUT"

# ── retensi bertingkat ─────────────────────────────────────────────────────
STEP="retensi"
tier() {  # tier DIR KUNCI SIMPAN — hard link set ini ke DIR/KUNCI--* bila KUNCI belum ada; simpan SIMPAN kunci terbaru
  local dir="$BACKUP_DIR/$1" key="$2" keep="$3" f
  install -d -m 700 "$dir"
  if [ "$keep" -gt 0 ] && ! compgen -G "$dir/$key--*" >/dev/null; then
    for f in "$DB_OUT" "$UP_OUT"; do ln -f "$f" "$dir/$key--$(basename "$f")" 2>/dev/null || cp -p "$f" "$dir/$key--$(basename "$f")"; done
  fi
  find "$dir" -maxdepth 1 -type f -name '*--*' -printf '%f\n' | sed 's/--.*//' | sort -ru | tail -n +"$((keep + 1))" \
    | while read -r old; do rm -f "$dir/$old--"*; done
}
tier weekly "$(date +%G-W%V)" "$KEEP_WEEKLY"
tier monthly "$(date +%Y-%m)" "$KEEP_MONTHLY"
# Harian: berkas di folder utama lebih tua dari KEEP_DAILY hari (termasuk pre-replset-*, seperti dulu); set terbaru aman.
find "$BACKUP_DIR" -maxdepth 1 -type f -mtime +"$KEEP_DAILY" ! -name "$(basename "$DB_OUT")" ! -name "$(basename "$UP_OUT")" -delete

STEP="ping pemantau"
ping_monitor
echo "$(date '+%F %T') backup OK: $(basename "$DB_OUT") ($mode) + $(basename "$UP_OUT") ·" \
  "mingguan $(find "$BACKUP_DIR/weekly" -maxdepth 1 -name '*--db-*' | wc -l)/$KEEP_WEEKLY," \
  "bulanan $(find "$BACKUP_DIR/monthly" -maxdepth 1 -name '*--db-*' | wc -l)/$KEEP_MONTHLY"
