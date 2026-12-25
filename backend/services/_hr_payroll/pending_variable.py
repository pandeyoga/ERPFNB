"""Service charge & insentif yang TIDAK ikut satu payroll karena belum diposting (uji lapangan IJ no. 1).

Payroll hanya mengambil service charge/insentif berstatus posted, dan begitu payroll bulan itu disetujui, keduanya tidak
bisa diposting lagi (`service_charge.assert_payroll_open`). Dulu payroll disetujui dan diposting tanpa sepatah kata:
bagian karyawan hilang dari gaji. Sekarang nilainya ditampilkan di payroll, dan setujui/posting ditolak 409 sampai
pengguna menyatakan sadar (`confirm_unposted_variable`, tercatat di dokumen & audit).
"""
from __future__ import annotations

from typing import Optional

from core.exceptions import ConflictError
from core.money import cents_to_float, read_cents
from services import outlet_reads
from services.hr_constants import _now
from utils.rupiah import rp

OPEN_CYCLE_STATUSES = ("draft", "approved")     # payroll yang isinya masih bisa diperbaiki (batal → buat ulang)
_STATUS = {"calculated": "sudah dihitung tetapi belum disetujui Finance", "approved": "sudah disetujui tetapi belum diposting",
           "rejected": "ditolak Finance dan belum dihitung ulang"}
FIX = ("Agar ikut dibayar: batalkan payroll ini, minta manajer keuangan menyetujui dan memposting nilainya di Keuangan › Uang "
       "Karyawan, lalu buat ulang payroll-nya. "
       "Bila payroll tetap dilanjutkan, nilai ini tidak ikut gaji bulan ini dan tidak pindah sendiri ke bulan berikutnya.")


async def unposted_variable(db, cycle: dict) -> list[dict]:
    """`[{kind, status, doc_no, outlet_id, amount, message}]` untuk toko/karyawan payroll ini (kosong = tidak ada).
    Service charge yang belum dihitung sama sekali dikenali dari penjualan harian toko itu (termasuk yang masih menunggu
    validasi Finance); nominalnya sebelum potongan L&B/L&D."""
    from services._hr.incentive import pending_runs
    from services._hr.service_charge import live_service_charge
    period, outlet_id = cycle["period"], cycle.get("outlet_id")
    found: list[tuple] = []     # (kind, status, doc_no, outlet_id, sen, kalimat awal)
    settled: set = set()        # toko yang service charge-nya sudah/sedang diposting atau sudah tercatat di bawah
    for sc in await live_service_charge(period, outlet_id=outlet_id):
        amount = read_cents(sc, "distributable")
        if sc["status"] in _STATUS and amount <= 0:
            continue            # dihitung saat penjualannya belum ada → periksa penjualannya di bawah
        settled.add(sc.get("outlet_id"))
        if sc["status"] in _STATUS:
            found.append(("service_charge", sc["status"], sc.get("doc_no"), sc.get("outlet_id"), amount, None))
    sales = await outlet_reads.service_charge_by_outlet(
        month=period, outlet=outlet_id,
        status=[outlet_reads.SALES_VALIDATED, outlet_reads.SALES_AWAITING_VALIDATION])
    found += [("service_charge", "not_calculated", None, oid, sen, None)
              for oid, sen in sorted(sales.items(), key=lambda x: str(x[0])) if sen > 0 and oid not in settled]
    emp_ids = {e.get("employee_id") for e in cycle.get("employees", [])}
    for run in await pending_runs(period):
        amount = sum(read_cents(a, "amount") for a in run.get("allocations", []) if a.get("employee_id") in emp_ids)
        if amount > 0:
            found.append(("incentive", run["status"], run.get("doc_no"), run.get("outlet_id"), amount,
                          run.get("scheme_name")))
    if not found:
        return []
    names = {o["id"]: o.get("name") async for o in db.outlets.find(
        {"id": {"$in": [f[3] for f in found if f[3]]}}, {"_id": 0, "id": 1, "name": 1})}
    return [_row(period, names, *f) for f in found]


def _row(period: str, names: dict, kind: str, status: str, doc_no: Optional[str], outlet_id: Optional[str], sen: int,
         label: Optional[str]) -> dict:
    amount, where = cents_to_float(sen), names.get(outlet_id) or outlet_id or "semua toko"
    if status == "not_calculated":
        text = f"Service charge {where} {period} dari penjualan harian ({rp(amount)}) belum dihitung"
    elif kind == "service_charge":
        text = f"Service charge {where} {period} untuk karyawan ({rp(amount)}) {_STATUS[status]}"
    else:
        text = f"Insentif {label or doc_no or ''} {period} ({rp(amount)}) {_STATUS[status]}"
    return {"kind": kind, "status": status, "doc_no": doc_no, "outlet_id": outlet_id, "amount": amount,
            "message": f"{text}, jadi tidak ikut payroll ini."}


async def require_confirmed(db, cycle: dict, *, confirmed: bool, user: dict) -> Optional[dict]:
    """Setujui/posting payroll: tolak bila masih ada yang belum diposting dan pengguna belum menyatakan sadar.
    → catatan keputusan untuk dokumen (`None` = tidak ada yang tertinggal)."""
    rows = await unposted_variable(db, cycle)
    if not rows:
        return None
    reasons = [r["message"] for r in rows]
    if not confirmed:
        raise ConflictError(" ".join([*reasons, FIX]), code="VARIABLE_PAY_NOT_POSTED")
    return {"by": user["id"], "at": _now(), "reasons": reasons}


def audit_reason(note: Optional[dict]) -> Optional[str]:
    return f"Tetap dilanjutkan walau: {' '.join(note['reasons'])}" if note else None
