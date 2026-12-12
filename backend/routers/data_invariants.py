"""/api/finance/invariants — kontrol invarian data keuangan (audit data 2026-12-12 P1-9 / L-25, L-44, KP-15).

Hasil job harian `data_invariants` (TB seimbang, AR/AP/persediaan/aset vs GL, jurnal seimbang, settlement PPN) dan
tombol "Jalankan sekarang". Logika di `services/data_invariants.py`."""
from fastapi import APIRouter, Depends, Query

from core.exceptions import ok_envelope
from core.security import require_perm
from services import data_invariants

router = APIRouter(prefix="/api/finance/invariants", tags=["finance-invariants"])


@router.get("/latest")
async def latest_invariants(_: dict = Depends(require_perm("finance.invariants.read"))):
    """Hasil run invarian data terakhir (null bila belum pernah dijalankan)."""
    return ok_envelope(await data_invariants.latest())


@router.get("/runs")
async def list_invariant_runs(limit: int = Query(30, ge=1, le=200),
                              _: dict = Depends(require_perm("finance.invariants.read"))):
    """Riwayat run invarian data (terbaru dulu, tanpa nilai rinci per cek)."""
    return ok_envelope(await data_invariants.list_runs(limit=limit))


@router.post("/run")
async def run_invariants_now(user: dict = Depends(require_perm("finance.invariants.run"))):
    """Jalankan semua cek invarian sekarang (baca-saja terhadap data bisnis; hasil disimpan & alarm bila berubah)."""
    return ok_envelope(await data_invariants.run_invariants(trigger="manual", user=user))
