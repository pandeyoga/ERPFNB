#!/bin/bash
# Verifikasi v1, batch 2 (nh/b). Keluaran -> $AUDIT_WORK_DIR/verifikasi_v1. Env: PYTHON.
cd "$(dirname "$0")"
export PYTHONDONTWRITEBYTECODE=1
PY=${PYTHON:-python3}
W=${AUDIT_WORK_DIR:-${TMPDIR:-/tmp}/erp_audit}; O=$W/verifikasi_v1; mkdir -p "$O"
runnh(){ local n=$1 f=$2 w=$3; (cd nh && AUDIT_WORKDIR=$O/$w timeout 1500 $PY $f > $O/$n.stdout 2> $O/$n.err; echo "nh/$f EXIT $?" >> $O/batch2_status.txt); }
runb(){ local f=$1; (cd b && AUDIT_WORKDIR=$O/work_${f%.py} timeout 1200 $PY $f > $O/${f%.py}.out 2> $O/${f%.py}.err; echo "b/$f EXIT $?" >> $O/batch2_status.txt); }
: > $O/batch2_status.txt
runnh nh1 nh1_konkurensi.py work_k & runnh nh1b nh1b_konkurensi_lanjut.py work_k2 & runnh nh2 nh2_retry.py work_r & runnh nh3 nh3_tengah.py work_t &
wait
runnh nh5 nh5_batas.py work_b & runnh nh6 nh6_balik.py work_v & runnh nh8 nh8_deteksi.py work_d & runnh nh9 nh9_noyield.py work_ny &
wait
runnh nh7 nh7_impor_backup.py work_i & runb s3b_experiments.py & runb s3c_voucher_race.py &
wait
echo DONE >> $O/batch2_status.txt
