"""Path bersama alat audit data (tanpa path absolut).

- REPO    : env `ERP_REPO`, bila tidak ada = akar repo (folder ini ada di <repo>/scripts/audit_data/harness).
- BACKEND : <REPO>/backend
- WORK    : env `AUDIT_WORK_DIR`, bila tidak ada = <tmp>/erp_audit  (DI LUAR repo; semua keluaran ditulis ke sini).
- AUDIT_IMPACT : env `AUDIT_IMPACT_PATH`, bila tidak ada = <REPO>/backend/scripts/audit_impact.py
"""
import os
import tempfile
from pathlib import Path

HARNESS = Path(__file__).resolve().parent
AUDIT_DIR = HARNESS.parent                                   # <repo>/scripts/audit_data
REPO = Path(os.environ.get("ERP_REPO") or AUDIT_DIR.parents[1]).resolve()
BACKEND = REPO / "backend"
WORK = Path(os.environ.get("AUDIT_WORK_DIR") or Path(tempfile.gettempdir()) / "erp_audit")
AUDIT_IMPACT = Path(os.environ.get("AUDIT_IMPACT_PATH") or BACKEND / "scripts" / "audit_impact.py")


def work(*parts: str) -> str:
    """Folder keluaran/kerja di bawah WORK (dibuat bila belum ada); mengembalikan str path."""
    p = WORK.joinpath(*parts)
    p.mkdir(parents=True, exist_ok=True)
    return str(p)
