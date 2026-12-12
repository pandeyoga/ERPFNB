#!/bin/bash
# Verifikasi v1, batch 1 (a1/a2/b/r2). Keluaran (.out/.err/status) -> $AUDIT_WORK_DIR/verifikasi_v1. Env: PYTHON.
cd "$(dirname "$0")"
export PYTHONDONTWRITEBYTECODE=1
PY=${PYTHON:-python3}
W=${AUDIT_WORK_DIR:-${TMPDIR:-/tmp}/erp_audit}; O=$W/verifikasi_v1; mkdir -p "$O"
run(){ local d=$1 f=$2; (cd $d && AUDIT_WORKDIR=$O/work_${f%.py} timeout 1200 $PY $f > $O/${d}_${f%.py}.out 2> $O/${d}_${f%.py}.err; echo "$d/$f EXIT $?" >> $O/batch1_status.txt); }
: > $O/batch1_status.txt
run a1 exp1.py & run a1 exp2.py & run a1 exp3.py & run a1 exp4.py &
wait
run a1 exp5.py & run a2 exp_a2.py & run a2 exp_a2b.py & run b s3b_experiments.py &
wait
run b s3c_voucher_race.py & run r2 exp_r2.py & run r2 exp_r2b.py & run r2 exp_r2c.py &
wait
echo DONE >> $O/batch1_status.txt
