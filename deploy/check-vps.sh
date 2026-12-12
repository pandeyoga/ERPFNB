#!/usr/bin/env bash
# =============================================================================
# Cek VPS sebelum memasang FnB Group ERP — HANYA MEMBACA, tidak mengubah/memasang apa pun.
#
#   curl -fsSL https://raw.githubusercontent.com/pandeyoga/ERPFNB/main/deploy/check-vps.sh -o check-vps.sh
#   sudo bash check-vps.sh | tee vps-report.txt
#
# Hasilnya menunjukkan apakah ERP bisa dipasang langsung (port 80/443 bebas) atau harus berbagi dengan project lain
# (reverse proxy yang sudah ada), serta sisa RAM/disk untuk build. Tidak menampilkan isi .env, password, atau
# argumen proses.
# =============================================================================
set -u
sec() { echo; echo "== $* =="; }
has() { command -v "$1" >/dev/null 2>&1; }

sec "Sistem"
. /etc/os-release 2>/dev/null && echo "OS        : ${PRETTY_NAME:-?}"
echo "Kernel    : $(uname -r) ($(uname -m))"
echo "CPU       : $(nproc) core · load $(cut -d' ' -f1-3 /proc/loadavg)"
free -m | awk 'NR==1{print "Memori    :", $0} NR>1{print "           ", $0}'
echo "Swap      : $(swapon --show=NAME,SIZE,USED --noheadings 2>/dev/null | tr '\n' ' ')"
df -h / /var/lib/docker 2>/dev/null | awk 'NR==1 || !seen[$1]++' | sed 's/^/            /'

sec "Port yang sedang dipakai (TCP listen)"
if has ss; then
  ss -Hltnp 2>/dev/null | awk '{split($4,a,":"); port=a[length(a)]; match($0,/users:\(\("[^"]+"/); p=substr($0,RSTART+9,RLENGTH-10); print port, p}' \
    | sort -n -u | awk '{printf "  %-6s %s\n", $1, $2}'
fi
for p in 80 443; do
  if ss -Hltn "sport = :$p" 2>/dev/null | grep -q .; then echo "  → port $p TERPAKAI"; else echo "  → port $p bebas"; fi
done

sec "Web server / reverse proxy di host"
for s in nginx apache2 httpd caddy traefik haproxy openlitespeed lsws; do
  st="$(systemctl is-active "$s" 2>/dev/null || true)"; [ "$st" = active ] && echo "  $s: aktif"
done
has nginx && echo "  $(nginx -v 2>&1)"
has certbot && echo "  certbot: $(certbot --version 2>&1 | head -1)"
if [ -d /etc/nginx ]; then
  echo "  Situs nginx aktif (berkas: domain → tujuan):"
  for f in /etc/nginx/sites-enabled/* /etc/nginx/conf.d/*.conf; do   # sites-enabled berisi symlink → baca per berkas
    [ -f "$f" ] || continue
    body="$(grep -vE '^[[:space:]]*#' "$f")"
    names="$(echo "$body" | grep -oE "server_name[[:space:]]+[^;]+" | sed -E 's/^server_name[[:space:]]+//' | tr -s ' \n' ' ')"
    ups="$(echo "$body" | grep -oE "proxy_pass[[:space:]]+[^;]+" | sed -E 's/^proxy_pass[[:space:]]+//' | sort -u | tr '\n' ' ')"
    ssl="$(grep -q ssl_certificate "$f" && echo " [HTTPS]")"
    echo "    $(basename "$f"): ${names:-(tanpa server_name)}→ ${ups:-statis/lainnya}${ssl}"
  done
fi
if [ -d /etc/apache2/sites-enabled ]; then
  echo "  Domain di apache:"; grep -rhoiE "^\s*Server(Name|Alias)\s+.*" /etc/apache2/sites-enabled 2>/dev/null \
    | awk '{for(i=2;i<=NF;i++) print "    - " $i}' | sort -u
fi

sec "Panel hosting / platform"
for d in /usr/local/cpanel:cPanel /usr/local/psa:Plesk /www/server/panel:aaPanel /usr/local/CyberCP:CyberPanel \
         /data/coolify:Coolify /etc/easypanel:Easypanel /etc/dokploy:Dokploy /captain:CapRover; do
  [ -e "${d%%:*}" ] && echo "  ${d##*:} terdeteksi (${d%%:*})"
done

sec "Docker"
if has docker; then
  echo "  $(docker --version 2>/dev/null)"; echo "  $(docker compose version 2>/dev/null || echo 'compose plugin: tidak ada')"
  echo "  Container berjalan:"
  docker ps --format '    {{.Names}} | {{.Image}} | port: {{.Ports}} | project: {{.Label "com.docker.compose.project"}}' 2>/dev/null
  echo "  Volume ERP lama: $(docker volume ls -q 2>/dev/null | grep -c '^fnb-erp_' || true)"
  docker system df 2>/dev/null | sed 's/^/    /'
else
  echo "  Docker belum terpasang"
fi

sec "Database di host"
for s in mongod mongodb postgresql mysql mariadb redis-server; do
  st="$(systemctl is-active "$s" 2>/dev/null || true)"; [ "$st" = active ] && echo "  $s: aktif"
done
if has mongosh && systemctl is-active mongod >/dev/null 2>&1; then
  echo "  Database MongoDB di host (nama · ukuran):"
  mongosh --quiet --eval 'db.adminCommand({listDatabases:1}).databases.forEach(d=>print("    - "+d.name+" · "+(d.sizeOnDisk/1048576).toFixed(1)+" MB"))' 2>/dev/null \
    || echo "    (butuh login — dilewati)"
fi
true

sec "Aplikasi di host (port → folder kerja)"
ss -Hltnp 2>/dev/null | grep -vE '"(sshd|nginx|apache2|docker-proxy|systemd-resolve|mongod|containerd|dockerd)"' \
  | while read -r _ _ _ local _ proc; do
      pid="$(echo "$proc" | grep -o 'pid=[0-9]*' | head -1 | cut -d= -f2)"; [ -n "$pid" ] || continue
      name="$(echo "$proc" | grep -o '"[^"]*"' | head -1 | tr -d '"')"
      echo "  ${local##*:} ${name} → $(readlink "/proc/$pid/cwd" 2>/dev/null || echo '?')"
    done | sort -n -u

sec "Firewall"
has ufw && ufw status 2>/dev/null | sed 's/^/  /' | head -15
has firewall-cmd && echo "  firewalld: $(firewall-cmd --state 2>/dev/null)"

sec "Instalasi FnB ERP sebelumnya"
[ -d /opt/fnb-erp ] && echo "  /opt/fnb-erp ada ($(git -C /opt/fnb-erp rev-parse --short HEAD 2>/dev/null || echo tanpa-git))" || echo "  belum ada"
[ -f /etc/cron.d/fnb-erp-backup ] && echo "  backup harian terpasang"
# MongoDB ERP: replica set wajib untuk transaksi (docs/DEPLOY.md §4a). Hanya membaca status (rs.status / oplog).
mongo_c="$(has docker && docker ps -q --filter label=com.docker.compose.project=fnb-erp --filter label=com.docker.compose.service=mongo 2>/dev/null | head -1)"
if [ -n "$mongo_c" ]; then
  docker exec "$mongo_c" mongosh --quiet --eval '
    const h = db.hello();
    if (!h.setName) {
      print("  MongoDB ERP: STANDALONE — transaksi tidak aktif (jalankan ulang install.sh untuk upgrade ke replica set)");
    } else {
      const s = rs.status(), r = db.getReplicationInfo();
      print("  MongoDB ERP: replica set " + s.set + " · " + s.members.map(m => m.name + " " + m.stateStr).join(", "));
      print("  oplog: " + Math.round(r.logSizeMB) + " MB, jendela " + r.timeDiffHours + " jam (" + r.tFirst + " → " + r.tLast + ")");
    }' 2>/dev/null || echo "  MongoDB ERP: status tidak terbaca"
elif [ -d /opt/fnb-erp ]; then
  echo "  MongoDB ERP: container tidak berjalan"
fi

sec "Proses pemakai memori terbesar (nama saja)"
ps -eo rss=,comm= --sort=-rss 2>/dev/null | head -10 | awk '{printf "  %6d MB  %s\n", $1/1024, $2}'
echo
echo "Selesai — tidak ada yang diubah. Kirim hasil di atas untuk menentukan cara pasang yang aman."
