"""Finance home dashboard and sales validation queue."""
from __future__ import annotations

from typing import Optional

from core.db import get_db, serialize
from core.money import cents_to_float
from services import cash_count_service, daily_close_service, outlet_reads


async def sales_validation_queue(
    *,
    period: Optional[str] = None,
    outlet_id: Optional[str] = None,
    outlet_ids: Optional[list[str]] = None,
    status: Optional[str] = None,
    date_from: Optional[str] = None,
    date_to: Optional[str] = None,
    page: int = 1,
    per_page: int = 20,
    sort_by: Optional[str] = None,
    sort_dir: str = "asc",
) -> tuple[list[dict], dict]:
    """Queue of daily sales waiting for Finance validation. Yang menunggu: terlama dulu (dikerjakan berurutan);
    yang sudah diproses: terbaru dulu. `sort_by` (judul kolom di layar) mengurutkan seluruh daftar, bukan satu halaman."""
    db = get_db()
    crit = {"month": period or None, "outlet": outlet_ids if outlet_ids is not None else (outlet_id or None),
            "date_from": date_from or None, "date_to": date_to or None, "status": status or ["submitted", "validated", "rejected"]}
    order = 1 if status == outlet_reads.SALES_AWAITING_VALIDATION else -1
    sort = [("sales_date", order), ("outlet_id", 1)]
    if sort_by:
        field = {"grand_total": "grand_total_sen"}.get(sort_by, sort_by)
        sort = [(field, -1 if sort_dir == "desc" else 1)] + [s for s in sort if s[0] != field]
    skip = (page - 1) * per_page
    items = await outlet_reads.find_sales(**crit, sort=sort, skip=skip, limit=per_page)
    total = await outlet_reads.count_sales(**crit)
    outlet_ids = list({d.get("outlet_id") for d in items if d.get("outlet_id")})
    outlet_names: dict[str, str] = {}
    async for o in db.outlets.find({"id": {"$in": outlet_ids}}):
        outlet_names[o["id"]] = o.get("name", o["id"])
    cash_counts = await daily_close_service.cash_counts_of(items)     # M-228: angka yang sama dengan rinciannya
    result = []
    for d in items:
        r = {k: v for k, v in serialize(d).items() if k.removesuffix("_sen") not in cash_count_service.STORED_FIELDS}
        r["cash_count"] = cash_counts.get(d["id"])
        r["outlet_name"] = outlet_names.get(r.get("outlet_id"), r.get("outlet_id", ""))
        result.append(r)
    return result, {"page": page, "per_page": per_page, "total": total}


async def finance_home(*, outlet_ids: Optional[list[str]] = None, scope=None) -> dict:
    """Finance dashboard summary (Finance › Overview KPI tiles).

    Penjualan & jurnal mengikuti konteks brand/toko; AP, AR dan status periode tetap tingkat Group.
    """
    from core.clock import month_bounds, period_now
    from services._finance import store_results
    from services._finance.scope import coerce_scope
    db = get_db()
    period = period_now()  # SSOT-11: WIB business period, not the server's UTC date
    je: dict = {"deleted_at": None, **coerce_scope(scope).entry_match()}

    pending_sales = await outlet_reads.count_awaiting_validation(outlet=outlet_ids)
    rejected_sales = await outlet_reads.count_sales(outlet=outlet_ids, status="rejected")
    je_this_period = await db.journal_entries.count_documents({**je, "period": period})
    je_total = await db.journal_entries.count_documents(je)
    # M-042: satu angka dengan Laba Rugi (cakupan yang sama)
    revenue_mtd = cents_to_float(await store_results.revenue_sen(*month_bounds(period), scope=scope))

    from services._finance.ap import ap_aging
    ap_data = await ap_aging()
    # P3/F7a: ap_aging sudah rupiah tepat dari Σ sen (F2) — tidak dibulatkan ulang
    ap_overdue_total = ap_data.get("buckets", {}).get("d_90p", 0)

    # Status periode = penjaga posting (L-31: periode belum terdaftar mengikuti periode tertutup terakhir)
    from services._period.guards import is_period_locked
    period_status = (await is_period_locked(period))["status"] or "open"

    # Piutang terbuka = saldo buku pembantu AR (satu angka dengan kontrol data_invariants). Dulu Σ outstanding semua
    # invoice selain paid/cancelled — invoice DRAFT (belum dijurnal ke piutang) ikut terhitung.
    from services._ar.aging import ar_subledger_balance
    outstanding_ar = (await ar_subledger_balance())["balance_sen"]      # Σ integer sen

    return {
        "period": period,
        "pending_sales_validation": pending_sales,
        # UI-DATA-04: Finance Overview reads these keys — they were never returned, so the
        # tiles always showed 0 while the validation queue held hundreds of daily sales.
        "submitted_validations": pending_sales,
        "rejected_count": rejected_sales,
        "je_this_period": je_this_period,
        "je_total": je_total,
        "revenue_mtd": revenue_mtd,
        "ap_overdue_90p": ap_overdue_total,
        "ar_outstanding": cents_to_float(outstanding_ar),
        "period_status": period_status,
        "ap_exposure": ap_data.get("grand_total", 0),
    }
