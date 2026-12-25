"""Semua pembelian toko dalam satu periode anggaran — M-082 (keputusan pemilik: anggaran menghitung SEMUA pembelian).

Tiap belanja dihitung sekali, dalam integer sen sebelum pajak:
- PR (dapur/bar/floor/permintaan lain) sejak diajukan, menurut tanggal pengajuannya, senilai perkiraannya.
- PO dari PR menggantikan perkiraan bagian PR yang dipesannya (jatuh di periode & bagian PR itu), bukan menambah.
- PO tanpa PR toko ini, dan barang datang (GR) tanpa PO, masuk "permintaan lain".
- Belanja mendadak (urgent purchase) sejak diajukan, menurut tanggal belanja; yang ditolak keluar lagi.
Kas kecil tidak termasuk. PO draf, ditolak, atau batal tidak dihitung; PO yang sisanya ditutup = yang benar-benar datang."""
from collections import defaultdict
from datetime import date, timedelta
from fractions import Fraction
from typing import Iterable

from core.enums import GrStatus, PoStatus
from core.money import allocate, read_cents, round_sen
from services import outlet_reads, procurement_reads
from services._outlet_budget._common import BUCKETS, exact_num, pr_estimate_sen, pr_line_price
from services._procurement.pr_progress import committed_lines

SPENT_KEYS = (*BUCKETS, "other", "urgent")
PR_COMMITTED = ("submitted", "awaiting_approval", "approved", "converted", "converted_to_po")      # CTL-06/SSOT-19
PO_COMMITTED = (PoStatus.AWAITING_APPROVAL, PoStatus.APPROVED, PoStatus.SENT, PoStatus.PARTIAL, PoStatus.RECEIVED, PoStatus.CLOSED)
URGENT_COMMITTED = ("submitted", "approving", "approved")
_PO_FIELDS = {"_id": 0, "id": 1, "status": 1, "pr_ids": 1, "outlet_id": 1, "order_date": 1, "subtotal_sen": 1}


def bucket_of(source) -> str:
    """Bagian anggaran satu PR: kdo/bdo/fdo (huruf besar/kecil sama saja), selain itu "other" (permintaan lain)."""
    s = str(source or "").lower()
    return s if s in BUCKETS else "other"


def allocated_estimate(pr: dict, po_id: str) -> tuple[Fraction, Fraction]:
    """(perkiraan rupiah, jumlah) baris PR ini yang dipesan PO itu."""
    lines, est, qty = pr.get("lines") or [], Fraction(0), Fraction(0)
    for a in pr.get("po_allocations") or []:
        if a.get("po_id") == po_id and 0 <= a["line_index"] < len(lines):
            q = exact_num(a.get("qty"))
            est, qty = est + q * pr_line_price(lines[a["line_index"]]), qty + q
    return est, qty


async def po_values(pos: Iterable[dict]) -> dict[str, int]:
    """{po_id: nilai sen sebelum pajak}; PO yang sisanya ditutup = Σ barang yang datang."""
    pos = list(pos)
    out = {p["id"]: read_cents(p, "subtotal") for p in pos if p.get("status") != PoStatus.CLOSED}
    closed = [p["id"] for p in pos if p.get("status") == PoStatus.CLOSED]
    if closed:
        out |= dict.fromkeys(closed, 0)
        for g in await procurement_reads.find_grs(po=closed, status=GrStatus.POSTED):
            out[g["po_id"]] += read_cents(g, "subtotal")
    return out


async def _linked_prs(pos: Iterable[dict], outlet_id: str) -> dict[str, dict]:
    ids = list({i for p in pos for i in p.get("pr_ids") or []})
    return {p["id"]: p for p in await procurement_reads.prs_by_ids(ids) if p.get("outlet_id") == outlet_id}


async def _pr_spend(outlet_id: str, start: str, end: str) -> tuple[dict[str, int], int]:
    out: dict[str, int] = defaultdict(int)
    prs = await procurement_reads.find_prs(outlet=outlet_id, status=PR_COMMITTED, date_from=start, date_to=end)
    for pr in prs:
        out[bucket_of(pr.get("source"))] += pr_estimate_sen(committed_lines(pr))
    mine = {p["id"]: p for p in prs}
    po_ids = {a.get("po_id") for p in prs for a in p.get("po_allocations") or []}
    pos = await procurement_reads.find_pos(ids=list(po_ids), status=PO_COMMITTED, projection=_PO_FIELDS) if po_ids else []
    values, linked = await po_values(pos), await _linked_prs(pos, outlet_id)
    for po in pos:      # nilai PO dibagi ke PR sumbernya menurut perkiraannya (tanpa harga: menurut jumlahnya)
        parts = [(pid, *allocated_estimate(linked[pid], po["id"])) for pid in po.get("pr_ids") or [] if pid in linked]
        weights = [est for _, est, _ in parts] if any(est for _, est, _ in parts) else [qty for _, _, qty in parts]
        if not any(weights):
            continue
        for (pid, est, _), share in zip(parts, allocate(values[po["id"]], weights)):
            if pid in mine:
                out[bucket_of(mine[pid].get("source"))] += share - round_sen(est * 100)
    return out, len(prs)


async def _direct_spend(outlet_id: str, start: str, end: str) -> tuple[int, int]:
    """PO tanpa PR toko ini + GR tanpa PO."""
    pos = await procurement_reads.find_pos(outlet=outlet_id, status=PO_COMMITTED, date_from=start, date_to=end, projection=_PO_FIELDS)
    linked = await _linked_prs(pos, outlet_id)
    direct = [p for p in pos if not any(i in linked for i in p.get("pr_ids") or [])]
    grs = [g for g in await procurement_reads.find_grs(outlet=outlet_id, status=GrStatus.POSTED, date_from=start, date_to=end)
           if not g.get("po_id")]
    return sum((await po_values(direct)).values()) + sum(read_cents(g, "subtotal") for g in grs), len(direct) + len(grs)


async def purchases_sen(outlet_id: str, start: str, end: str) -> tuple[dict[str, int], int]:
    """({bagian: sen}, jumlah dokumen) untuk semua pembelian toko pada `start`..`end` (inklusif)."""
    by_pr, n_pr = await _pr_spend(outlet_id, start, end)
    direct, n_direct = await _direct_spend(outlet_id, start, end)
    urgent = await outlet_reads.find_urgent_purchases(outlet=outlet_id, status=URGENT_COMMITTED, date_from=start,
                                                      date_before=(date.fromisoformat(end) + timedelta(days=1)).isoformat())
    out = {k: by_pr.get(k, 0) for k in SPENT_KEYS}
    out["other"] += direct
    out["urgent"] = sum(read_cents(u, "total") for u in urgent)
    return out, n_pr + n_direct + len(urgent)
