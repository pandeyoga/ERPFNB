"""Pemeriksaan anggaran toko saat pembelian diajukan — satu aturan & satu pesan untuk semua jalur (M-082): KDO/BDO/FDO,
PR biasa, belanja mendadak (urgent purchase), dan PO (yang langsung, atau kelebihannya di atas perkiraan PR-nya).

P3/F6–F7a (ADR-0012): anggaran, realisasi, sisa & kekurangan dihitung dan dibandingkan dalam integer sen; keluaran rupiah."""
from contextlib import asynccontextmanager
from datetime import date
from typing import Optional

from core.claims import short_lock
from core.clock import period_label
from core.exceptions import AuroraException
from core.money import HALF_UP, cents_to_float, read_cents, round_sen, to_cents
from models.outlet_budget import month_key, month_range
from services import procurement_reads
from services._outlet_budget._common import get_db, serialize, BUCKETS, budget_day, budget_total_sen, pr_estimate_sen
from services._outlet_budget.actuals import compute_actuals
from services._outlet_budget.lookup import find_active_budget
from services._outlet_budget.purchases import allocated_estimate, bucket_of
from services._procurement import line_prices
from utils.rupiah import rp

BLOCK_CODE = "OUTLET_BUDGET_BLOCK"


@asynccontextmanager
async def spend_lock(outlet_id: Optional[str]):
    """Cek sisa anggaran + tulis pembeliannya bergiliran per toko: dua pengajuan bersamaan tidak sama-sama lolos memakai
    sisa yang sama."""
    if not outlet_id:
        yield
        return
    async with short_lock(f"outlet_budget:{outlet_id}", message="Pembelian lain toko ini sedang diajukan. Tunggu sebentar lalu coba lagi."):
        yield


def ensure_allowed(verdict: dict) -> None:
    """Tolak (422 `OUTLET_BUDGET_BLOCK`) bila pemeriksaan anggaran menahan pembelian ini."""
    if verdict.get("block"):
        raise AuroraException(verdict.get("message") or "Pembelian ini ditahan anggaran toko", code=BLOCK_CODE, status_code=422,
                              field=str(verdict.get("reason", "")))


async def check_pr_against_budget(pr_payload: dict, *, on_date: Optional[str] = None, preview: bool = False) -> dict:
    """PR (semua sumber) terhadap anggaran tokonya → vonis `check_purchase`. PR tanpa toko (pusat) tidak memakai anggaran.
    `preview` = isi form yang belum disimpan: harga perkiraannya dihitung ulang, supaya angkanya sama dengan saat disimpan."""
    asked = pr_payload.get("request_date")
    source = str(pr_payload.get("source") or "").lower()
    bucket, outlet_id = bucket_of(source), pr_payload.get("outlet_id")
    if not outlet_id:
        if bucket == "other":
            return {"ok": True, "block": False, "applicable": False, "bucket": source}
        return {"ok": False, "block": True, "applicable": True, "bucket": source, "reason": "outlet_id missing"}
    lines = pr_payload.get("lines") or []
    if preview or any(not line_prices.typed_price(ln) and ln.get("price_source") != line_prices.UNKNOWN for ln in lines):
        lines = await line_prices.fill_prices(lines, outlet_id=outlet_id)
    return await check_purchase(outlet_id=outlet_id, bucket=bucket, amount_c=pr_estimate_sen(lines),
                                on_date=on_date or budget_day(asked, pr_payload.get("needed_by")), doc_date=asked)


async def check_po_against_budget(po: dict, *, on_date: Optional[str] = None) -> dict:
    """PO saat diajukan/dikirim. PO dari PR toko ini: PR-nya sudah memakai anggaran sebesar perkiraan, jadi yang diperiksa
    hanya kelebihannya, terhadap anggaran bulan PO-nya. PO langsung: seluruh nilainya (sebelum pajak)."""
    amount_c = read_cents(po, "subtotal")
    when = {"on_date": on_date or budget_day(po.get("order_date"), po.get("expected_delivery_date")), "doc_date": po.get("order_date")}
    prs = [p for p in await procurement_reads.prs_by_ids(po.get("pr_ids") or []) if p.get("outlet_id") == po.get("outlet_id")]
    if not prs:
        return await check_purchase(outlet_id=po["outlet_id"], bucket="other", amount_c=amount_c, **when)
    extra_c = amount_c - round_sen(sum(allocated_estimate(p, po["id"])[0] for p in prs) * 100)
    buckets = {bucket_of(p.get("source")) for p in prs}
    bucket = buckets.pop() if len(buckets) == 1 else "other"
    if extra_c <= 0 or not any(a.get("po_id") == po["id"] for p in prs for a in p.get("po_allocations") or []):
        return {"ok": True, "block": False, "applicable": False, "bucket": bucket}
    return await check_purchase(outlet_id=po["outlet_id"], bucket=bucket, amount_c=extra_c, **when, excess=True,
                                noun="Kelebihan harga PO ini dari perkiraan PR-nya")


async def _uses_budget(outlet_id: str, on_date: str) -> bool:
    """Toko ini pernah dianggarkan sampai tanggal itu (gudang/kantor tanpa anggaran tidak ditahan)."""
    return await get_db().outlet_budgets.count_documents(
        {"outlet_id": outlet_id, "deleted_at": None, "period_start": {"$lte": on_date}}, limit=1) > 0


async def check_purchase(*, outlet_id: str, bucket: str, amount_c: int, on_date: Optional[str] = None,
                         doc_date: Optional[str] = None, noun: str = "Pesanan ini", excess: bool = False) -> dict:
    """Satu pembelian baru senilai `amount_c` sen terhadap anggaran toko yang berlaku pada `on_date` (`budget_day`).
    `doc_date` = tanggal di dokumennya, hanya untuk menjelaskan tanggal mundur di pesan; `excess` = nilainya kelebihan PO di
    atas perkiraan PR.

    → {ok, block, applicable, bucket, effective_bucket?, mode?, pr_total, budget, actuals, remaining, shortfall?, budget_id,
    period_type, reason?: NO_BUDGET|BUCKET_ZERO|OVER_BUDGET, message?}. Mode per bagian: dapur/bar/floor dibatasi budget
    bagiannya DAN budget total toko; pembelian lain dibatasi budget total. `effective_bucket` = yang perlu ditambah.
    NO_BUDGET membawa `period_key`/`period_label`/`spent` untuk meminta budget bulan itu (`create_increase_request`)."""
    out = {"ok": True, "block": False, "applicable": True, "bucket": bucket, "pr_total": cents_to_float(amount_c), **({"excess": True} if excess else {})}
    on_date = on_date or budget_day(doc_date)
    # Prefer monthly budget for spend (broader window); fall back to weekly
    budget, period_type = None, "monthly"
    for period_type in ("monthly", "weekly"):
        if budget := await find_active_budget(outlet_id, on_date=on_date, period_type=period_type):
            break
    if not budget:
        if bucket not in BUCKETS and not await _uses_budget(outlet_id, on_date):
            return {**out, "applicable": False}
        # Budget bulan itu akan menghitung semua pembelian tokonya, jadi yang diminta paling sedikit yang sudah terpakai + ini
        first, last = month_range(date.fromisoformat(str(on_date)[:10]))
        key = month_key(first)
        spent_c = to_cents((await compute_actuals(outlet_id, first.isoformat(), last.isoformat()))["total"], rounding=HALF_UP)
        return {**out, "ok": False, "block": True, "reason": "NO_BUDGET", "budget_id": None, "period_type": "monthly",
                "period_key": key, "period_label": period_label(key), "spent": cents_to_float(spent_c),
                "shortfall": cents_to_float(spent_c + amount_c),
                "message": f"Budget toko untuk {period_label(key)} belum ditetapkan, jadi pembelian ini ditahan. Manajer toko bisa "
                           "memintanya di menu Outlet › Budget Toko; ajukan lagi setelah budgetnya disetujui."}
    actuals = await compute_actuals(outlet_id, budget["period_start"], budget["period_end"])
    mode = (budget.get("budget_mode") or "per_bucket").lower()
    used_c = to_cents(actuals["total"], rounding=HALF_UP)
    if mode == "combined":
        limits = [("combined", read_cents(budget, "combined_budget"), used_c)]
    else:
        own = [(bucket, read_cents(budget, f"{bucket}_budget"), to_cents(actuals[bucket], rounding=HALF_UP))] if bucket in BUCKETS else []
        limits = [*own, ("other", budget_total_sen(budget), used_c)]
    label = {"combined": "budget gabungan", "other": "budget toko"}.get
    late = (f" Walau bertanggal {str(doc_date)[:10]}, yang dipakai budget periode {budget['period_key']} karena baru diajukan sekarang."
            if doc_date and str(doc_date)[:10] < budget["period_start"] else "")
    left = [(name, limit, limit - used) for name, limit, used in limits]
    out |= {"effective_bucket": left[0][0], "mode": mode, "budget": serialize(budget), "actuals": actuals,
            "remaining": cents_to_float(min(r for *_, r in left)), "budget_id": budget["id"], "period_type": period_type}
    for name, limit, rest in left:
        named = label(name) or f"budget {name.upper()}"
        if limit <= 0:
            return {**out, "ok": False, "block": True, "effective_bucket": name, "remaining": 0, "reason": "BUCKET_ZERO",
                    "message": f"{named[0].upper()}{named[1:]} untuk periode ini = 0. Hubungi Executive untuk set budget.{late}"}
        if amount_c > rest:
            return {**out, "ok": False, "block": True, "effective_bucket": name, "remaining": cents_to_float(rest), "reason": "OVER_BUDGET",
                    "shortfall": cents_to_float(amount_c - min(r for *_, r in left)),
                    "message": f"{noun} {rp(cents_to_float(amount_c))}, melebihi sisa {named} ({rp(cents_to_float(max(rest, 0)))}). "
                               f"Ajukan tambahan budget dulu, atau kurangi pesanannya.{late}"}
    return out
