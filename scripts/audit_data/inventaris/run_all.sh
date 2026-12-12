#!/bin/bash
# Urutan penuh pembangunan inventaris -> $AUDIT_WORK_DIR/inventaris/*.json (+ ringkasan.md, matriks_cakupan.csv).
# Pakai:  ERP_REPO=<repo> AUDIT_WORK_DIR=<dir> bash scripts/audit_data/inventaris/run_all.sh
# Env: PYTHON (default python3). Semua keluaran di luar repo; sumber hanya dibaca.
set -e
cd "$(dirname "$0")"
export PYTHONDONTWRITEBYTECODE=1
PY=${PYTHON:-python3}
$PY boot_inventaris.py      # boot harness (mongomock) -> live.json
$PY scan_sites.py
$PY build_routes.py
$PY build_status.py
$PY build_jobs.py
$PY build_domain.py
$PY declared_indexes.py
$PY build_collections.py
$PY build_ringkasan.py
