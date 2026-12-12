#!/bin/bash
# Jalankan ulang penuh skrip R4 yang JSON-nya parsial; nh1b/nh2/nh4/nh5 paralel, nh7 sendirian (peka waktu).
# Keluaran: $AUDIT_WORK_DIR/nonhappy/out (default <tmp>/erp_audit). Env: PYTHON (default python3).
cd "$(dirname "$0")"
export PYTHONDONTWRITEBYTECODE=1
PY=${PYTHON:-python3}
W=${AUDIT_WORK_DIR:-${TMPDIR:-/tmp}/erp_audit}
O=$W/nonhappy/out; mkdir -p "$O"
run() { local n=$1 f=$2 w=$3; AUDIT_WORKDIR=$W/$w timeout 1500 $PY $f 2> $O/$n.full.err | grep "^\[$n" > $O/$n.full.txt; echo "$n EXIT ${PIPESTATUS[0]}" >> $O/rerun_status.txt; }
: > $O/rerun_status.txt
run nh1b nh1b_konkurensi_lanjut.py work_k2 &
run nh2 nh2_retry.py work_r &
run nh4 nh4_scheduler.py work_s &
run nh5 nh5_batas.py work_b &
wait
run nh7 nh7_impor_backup.py work_i
echo DONE >> $O/rerun_status.txt
