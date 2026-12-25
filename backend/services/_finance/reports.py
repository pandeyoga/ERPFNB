"""Trial Balance and Profit & Loss reports."""
from __future__ import annotations

from typing import Optional

from core.db import get_db
from core.money import cents_to_float, require_cents
from services._finance.balances import _aggregate_balance_sen, _prev_period, is_debit_normal


_PL_CATEGORIES = {
    "revenue": ["pendapatan", "revenue", "income", "sales"],
    "cogs": ["hpp", "cogs", "harga pokok", "cost of goods"],
    "expense": ["beban", "expense", "biaya", "operating"],
}


def pl_section(coa: dict) -> Optional[str]:
    """Bagian P&L sebuah akun: revenue | cogs | expense | None (bukan akun laba rugi).

    L-42 / A1-19: jenis akun kanonis (`services/coa_classification.py`) menentukan MASUK-tidaknya akun ke laba rugi —
    sama dengan neraca (laba berjalan = revenue/cogs/expense). `category` hanya memilih bagian di dalam laba rugi."""
    from services.coa_classification import GROUP_OF, normalize_type
    t = normalize_type(coa.get("type"))
    if t and GROUP_OF[t] in ("asset", "liability", "equity"):
        return None
    cat = (coa.get("category") or coa.get("type") or "").lower()
    if any(k in cat for k in _PL_CATEGORIES["revenue"]):
        return "revenue"
    if any(k in cat for k in _PL_CATEGORIES["cogs"]):
        return "cogs"
    if any(k in cat for k in _PL_CATEGORIES["expense"]):
        return "expense"
    return t


def _pl_net(section: str, dr: int, cr: int) -> int:
    """Nilai sebuah akun di laba rugi (sen). FIN-06: tanda mengikuti BAGIAN P&L, bukan saldo normal akunnya — kontra-pendapatan
    (4010 Discount, normal Dr) harus MENGURANGI pendapatan (cr − dr < 0), bukan menambahnya."""
    return cr - dr if section == "revenue" else dr - cr


def _pl_sums(revenue: int, cogs: int, expense: int) -> dict:
    """Lima angka laba rugi satu sisi (sen) — dipakai P&L, Profit Walk, dan Period Compare."""
    return {"revenue": revenue, "cogs": cogs, "gross_profit": revenue - cogs, "expense": expense,
            "net_income": revenue - cogs - expense}


async def profit_loss_between(date_from: str, date_to: str, *, scope=None) -> dict:
    """Laba rugi untuk rentang tanggal (kedua ujung ikut dihitung) dalam integer sen, dengan aturan akun, tanda, dan
    cakupan yang sama dengan `profit_loss`. Dipakai Profit Walk & Period Compare pemilik (satu angka, satu fungsi).

    `accounts` = {coa_id: {code, name, section, amount}} untuk akun yang bernilai."""
    coas = await get_db().chart_of_accounts.find({"deleted_at": None}).to_list(None)
    balances = await _aggregate_balance_sen([c["id"] for c in coas], date_to[:7], scope=scope, since=date_from, until=date_to)
    tot = {"revenue": 0, "cogs": 0, "expense": 0}
    accounts: dict[str, dict] = {}
    for coa in coas:
        section = pl_section(coa)
        b = balances.get(coa["id"], {})
        amount = _pl_net(section, b.get("cumulative_dr", 0), b.get("cumulative_cr", 0)) if section in tot else 0
        if amount:
            tot[section] += amount
            accounts[coa["id"]] = {"code": coa.get("code"), "name": coa.get("name"), "section": section, "amount": amount}
    return {**_pl_sums(**tot), "accounts": accounts}


def _default_normal(coa: dict) -> str:
    from services.coa_classification import DEFAULT_NORMAL, normalize_type
    return DEFAULT_NORMAL.get(normalize_type(coa.get("type")) or "", "Dr")


async def trial_balance(
    *,
    period: str,
    outlet_id: Optional[str] = None,
    dim_outlet: Optional[str] = None,
    scope=None,
) -> dict:
    """Compute Trial Balance for the given period."""
    if dim_outlet and not outlet_id:
        outlet_id = dim_outlet
    db = get_db()
    all_coa = await db.chart_of_accounts.find({"deleted_at": None}).to_list(None)
    coa_ids = [c["id"] for c in all_coa]
    balances = await _aggregate_balance_sen(coa_ids, period, outlet_id=outlet_id, scope=scope)

    # P3/F7a (ADR-0012): semua saldo & total dihitung dalam integer sen, rupiah hanya di respons (cents_to_float).
    rows = []
    total_period_dr = total_period_cr = total_cumul_dr = total_cumul_cr = 0
    rp = cents_to_float

    for coa in sorted(all_coa, key=lambda x: x.get("code", "")):
        coa_id = coa["id"]
        b = balances.get(coa_id, {})
        period_dr, period_cr = b.get("period_dr", 0), b.get("period_cr", 0)
        cumul_dr, cumul_cr = b.get("cumulative_dr", 0), b.get("cumulative_cr", 0)
        if period_dr == 0 and period_cr == 0 and cumul_dr == 0 and cumul_cr == 0:
            continue

        normal_balance = coa.get("normal_balance") or _default_normal(coa)  # L-42: sama dengan neraca
        if is_debit_normal(normal_balance):
            balance_cumul = cumul_dr - cumul_cr
        else:
            balance_cumul = cumul_cr - cumul_dr

        period_net = (period_dr - period_cr) if is_debit_normal(normal_balance) else (period_cr - period_dr)
        rows.append({
            "coa_id": coa_id, "code": coa.get("code"), "name": coa.get("name"),
            "category": coa.get("category"), "normal_balance": normal_balance,
            "type": (coa.get("type") or coa.get("category") or "other"),
            "opening": rp(balance_cumul - period_net),
            "closing": rp(balance_cumul),
            "period_dr": rp(period_dr), "period_cr": rp(period_cr),
            "cumulative_dr": rp(cumul_dr), "cumulative_cr": rp(cumul_cr),
            "balance_cumulative": rp(balance_cumul),
        })
        total_period_dr += period_dr
        total_period_cr += period_cr
        total_cumul_dr += cumul_dr
        total_cumul_cr += cumul_cr

    return {
        "period": period,
        "outlet_id": outlet_id,
        "rows": rows,
        "totals": {
            "period_dr": rp(total_period_dr),
            "period_cr": rp(total_period_cr),
            "cumulative_dr": rp(total_cumul_dr),
            "cumulative_cr": rp(total_cumul_cr),
            "opening_dr": rp(total_cumul_dr - total_period_dr),
            "opening_cr": rp(total_cumul_cr - total_period_cr),
            "closing_dr": rp(total_cumul_dr),
            "closing_cr": rp(total_cumul_cr),
            "is_balanced_period": total_period_dr == total_period_cr,     # dulu |selisih| < 0,01 (float)
            "is_balanced_cumul": total_cumul_dr == total_cumul_cr,
        },
    }


async def profit_loss(
    *,
    period: str,
    compare_prev: bool = True,
    outlet_id: Optional[str] = None,
    dim_outlet: Optional[str] = None,
    scope=None,
) -> dict:
    """P&L for the given period, with optional prior-period comparison.

    M-023: bulan yang masih berjalan dibandingkan dengan rentang hari yang sama bulan lalu (`services/period_compare.py`):
    `prev_*` = bulan lalu s.d. hari itu, dan `compare.current`/`compare.previous` = kedua sisi dalam rentang yang sama
    (dasar persentase naik/turun). `total` tetap seluruh bulan. `compare.label` menyebut rentangnya;
    `compare.cogs_comparable=False` + `cogs_note` = HPP salah satu sisi belum/tidak ada di rentang itu, jadi HPP, laba kotor,
    dan laba bersih tidak dibandingkan."""
    if dim_outlet and not outlet_id:
        outlet_id = dim_outlet
    from core.clock import month_bounds as _bounds
    from services._finance.scope import coerce_scope as _scope
    from services._finance.store_results import opname_note
    db = get_db()
    all_coa = await db.chart_of_accounts.find({"deleted_at": None}).to_list(None)
    coa_ids = [c["id"] for c in all_coa]

    current_balances = await _aggregate_balance_sen(coa_ids, period, outlet_id=outlet_id, scope=scope)
    prev_balances: dict = {}
    to_date_balances: dict = current_balances      # periode ini dalam rentang pembanding
    prev_period = _prev_period(period)
    window = None
    if compare_prev:
        from core.clock import month_bounds
        from services._finance.scope import coerce_scope
        from services.period_compare import cogs_gap_note, compare_window
        window = await compare_window(period, prev_period, outlet=coerce_scope(scope, outlet_id).outlet_ids)
        prev_balances = await _aggregate_balance_sen(coa_ids, prev_period, period_only=True, outlet_id=outlet_id,
                                                     scope=scope, until=window.prev_to if window.partial else None)
        if window.partial:
            to_date_balances = await _aggregate_balance_sen(coa_ids, period, period_only=True, outlet_id=outlet_id,
                                                            scope=scope, until=window.date_to)

    def _period_net(b: dict, section: str) -> int:
        return _pl_net(section, b.get("period_dr", 0), b.get("period_cr", 0))

    # P3/F7a (ADR-0012): nilai & total dalam integer sen; respons rupiah (cents_to_float).
    rp = cents_to_float
    revenue_rows, cogs_rows, expense_rows = [], [], []
    tot = {sec: [0, 0, 0] for sec in ("revenue", "cogs", "expense")}     # [periode, pembanding, periode s.d. hari pembanding] sen

    for coa in sorted(all_coa, key=lambda x: x.get("code", "")):
        section = pl_section(coa)
        if section is None:
            continue
        b = current_balances.get(coa["id"], {})
        bp = prev_balances.get(coa["id"], {}) if compare_prev else {}
        period_net = _period_net(b, section)
        prev_net = _period_net(bp, section) if compare_prev else None
        key = section if section in ("revenue", "cogs") else "expense"
        tot[key][2] += _period_net(to_date_balances.get(coa["id"], {}), section)
        if period_net == 0 and (not compare_prev or prev_net == 0):
            continue
        row = {"coa_id": coa["id"], "code": coa.get("code"), "name": coa.get("name"),
               "amount": rp(period_net), "period": rp(period_net),
               "prev_period": rp(prev_net) if compare_prev else None}
        {"revenue": revenue_rows, "cogs": cogs_rows}.get(section, expense_rows).append(row)
        tot[key][0] += period_net
        tot[key][1] += prev_net or 0

    (total_revenue, total_revenue_prev), (total_cogs, total_cogs_prev), (total_expense, total_expense_prev) = (
        tot["revenue"][:2], tot["cogs"][:2], tot["expense"][:2])
    net_income = rp(total_revenue - total_cogs - total_expense)
    net_prev = rp(total_revenue_prev - total_cogs_prev - total_expense_prev) if compare_prev else None

    def _section(key: str, label: str, rows: list, total: int, prev: int) -> dict:
        return {"key": key, "label": label, "rows": rows, "total": rp(total),
                "prev_total": rp(prev) if compare_prev else None}

    def _side(i: int) -> dict:
        return {k: rp(v) for k, v in _pl_sums(*(tot[k][i] for k in ("revenue", "cogs", "expense"))).items()}

    def _legacy(rows: list, total: int, prev: int) -> dict:
        return {"rows": rows, "total": rp(total), "prev_total": rp(prev) if compare_prev else None}

    compare = None
    if window:
        # HPP dicatat saat stok opname, bukan harian: laba kotor/bersih hanya dibandingkan bila HPP kedua sisi ada (uji GKM-7)
        prev_month = tot["cogs"][1]
        if window.partial and not prev_month:
            prev_month = (await profit_loss_between(*month_bounds(prev_period), scope=coerce_scope(scope, outlet_id)))["cogs"]
        note = cogs_gap_note(window, current=tot["cogs"][2], current_month=tot["cogs"][0], previous=tot["cogs"][1],
                             previous_month=prev_month) if total_revenue_prev else None
        compare = {**window.as_dict(), "current": _side(2), "previous": _side(1), "cogs_comparable": note is None,
                   "cogs_note": note}

    return {
        "period": period,
        "outlet_id": outlet_id,
        "sections": [
            _section("revenue", "Pendapatan", revenue_rows, total_revenue, total_revenue_prev),
            _section("cogs", "HPP", cogs_rows, total_cogs, total_cogs_prev),
            _section("expense", "Beban", expense_rows, total_expense, total_expense_prev),
        ],
        "prev_period": prev_period if compare_prev else None,
        "revenue": _legacy(revenue_rows, total_revenue, total_revenue_prev),
        "cogs": _legacy(cogs_rows, total_cogs, total_cogs_prev),
        "expense": _legacy(expense_rows, total_expense, total_expense_prev),
        "net_income": net_income,
        "net_income_prev": net_prev,
        "compare": compare,
        "opname": await opname_note(*_bounds(period), scope=_scope(scope, outlet_id)),      # M-030
    }


PUSAT = "__pusat__"
UNKNOWN = "__tidak_dikenal__"   # kolom jurnal bertoko/ber-brand yang tidak ada di Master Data (M-475 / T3-60)
_SECTION_LABELS = {"revenue": "Pendapatan", "cogs": "HPP", "expense": "Beban"}


async def profit_loss_breakdown(*, period: str, by: str = "brand", scope=None) -> dict:
    """P&L satu periode dengan kolom per brand atau per toko, dalam cakupan `scope` (DESIGN_SYSTEM §10.7).

    Kolom "Pusat" memuat baris tanpa toko (dan, untuk `by=outlet`, baris tingkat brand) bila cakupan memuatnya.
    Jumlah semua kolom = P&L cakupan itu: jurnal bertoko tak dikenal (data lama, T3-60) tampil di kolom "Toko tidak
    dikenal" + `warning`, tidak dibuang.
    """
    from core.clock import month_bounds
    from services._finance.scope import coerce_scope
    from services._finance.store_results import opname_note

    scope = coerce_scope(scope)
    db = get_db()
    outlets = await db.outlets.find({"deleted_at": None}, {"_id": 0, "id": 1, "name": 1, "brand_id": 1}).to_list(None)
    brands = await db.brands.find({"deleted_at": None}, {"_id": 0, "id": 1, "name": 1}).to_list(None)
    outlet_brand = {o["id"]: o.get("brand_id") for o in outlets}
    coas = {c["id"]: c for c in await db.chart_of_accounts.find({"deleted_at": None}).to_list(None)}

    pipeline: list[dict] = [
        {"$match": {"deleted_at": None, "status": "posted", "period": period}},
        {"$unwind": "$lines"},
    ]
    if scope.line_match():
        pipeline.append({"$match": scope.line_match()})
    pipeline.append({"$group": {
        "_id": {"coa": "$lines.coa_id", "o": "$lines.dim_outlet", "ho": "$outlet_id", "b": "$lines.dim_brand"},
        "dr": {"$sum": "$lines.dr_sen"}, "cr": {"$sum": "$lines.cr_sen"},     # P3/F1: Σ sen
    }})

    cells: dict[tuple[str, str], int] = {}      # P3/F7a: sel & total dalam integer sen
    for g in await db.journal_entries.aggregate(pipeline).to_list(None):
        coa = coas.get(g["_id"].get("coa"))
        section = pl_section(coa) if coa else None
        if section is None:
            continue
        outlet = g["_id"].get("o") or g["_id"].get("ho") or None
        if by == "outlet":
            key = outlet or PUSAT
        elif outlet and outlet not in outlet_brand:
            key = UNKNOWN
        else:
            key = (outlet_brand.get(outlet) if outlet else g["_id"].get("b")) or PUSAT
        dr, cr = require_cents(g["dr"]), require_cents(g["cr"])
        net = cr - dr if section == "revenue" else dr - cr
        cells[(coa["id"], key)] = cells.get((coa["id"], key), 0) + net

    # Kolom: semua brand/toko dalam cakupan (juga yang nol), lalu Pusat bila ada isinya.
    in_scope = [o for o in outlets if scope.outlet_ids is None or o["id"] in scope.outlet_ids]
    brand_name = {b["id"]: b["name"] for b in brands}
    if by == "outlet":
        columns = [{"key": o["id"], "label": o["name"], "brand": brand_name.get(o.get("brand_id"), "")}
                   for o in sorted(in_scope, key=lambda o: (brand_name.get(o.get("brand_id"), ""), o["name"]))]
    else:
        ids = sorted({o.get("brand_id") for o in in_scope if o.get("brand_id")}, key=lambda b: brand_name.get(b, ""))
        columns = [{"key": b, "label": brand_name.get(b, b)} for b in ids]
    keys = [c["key"] for c in columns]
    if any(k == PUSAT for _, k in cells):
        columns.append({"key": PUSAT, "label": "Pusat"})
        keys.append(PUSAT)
    warning = None
    for coa_id, k in [c for c in cells if c[1] not in keys]:
        v = cells.pop((coa_id, k))
        cells[(coa_id, UNKNOWN)] = cells.get((coa_id, UNKNOWN), 0) + v
    if any(k == UNKNOWN for _, k in cells):
        columns.append({"key": UNKNOWN, "label": "Toko tidak dikenal"})
        keys.append(UNKNOWN)
        warning = ("Ada jurnal dengan toko yang tidak dikenal (tidak ada di Master Data). Nilainya dikumpulkan di kolom "
                   "\"Toko tidak dikenal\" agar jumlah semua kolom tetap sama dengan total. Perbaiki tokonya dengan "
                   "membalik jurnal itu lalu mencatatnya ulang pada toko yang benar.")
    opname = await opname_note(*month_bounds(period), scope=scope)       # M-030: kolom yang labanya belum final
    late = {o["id"] for o in opname["outlets"]}
    for c in columns:
        c["opname_pending"] = c["key"] in late if by == "outlet" else any(outlet_brand.get(o) == c["key"] for o in late)

    sections = []
    totals = {k: {"revenue": 0, "cogs": 0, "expense": 0} for k in keys + ["total"]}
    rp = cents_to_float
    for sec in ("revenue", "cogs", "expense"):
        rows = []
        for coa in sorted((c for c in coas.values() if pl_section(c) == sec), key=lambda c: c.get("code", "")):
            values = {k: cells.get((coa["id"], k), 0) for k in keys}
            total = sum(values.values())
            if not any(values.values()):
                continue
            rows.append({"coa_id": coa["id"], "code": coa.get("code"), "name": coa.get("name"),
                         "values": {k: rp(v) for k, v in values.items()}, "total": rp(total)})
            for k, v in values.items():
                totals[k][sec] += v
            totals["total"][sec] += total
        sections.append({"key": sec, "label": _SECTION_LABELS[sec], "rows": rows,
                         "totals": {k: rp(totals[k][sec]) for k in keys + ["total"]}})

    def _summary(field):
        out = {}
        for k in keys + ["total"]:
            t = totals[k]
            out[k] = rp(t["revenue"] - t["cogs"] - (t["expense"] if field == "net_income" else 0))
        return out

    return {"period": period, "by": by, "columns": columns, "sections": sections,
            "gross_profit": _summary("gross_profit"), "net_income": _summary("net_income"), "warning": warning,
            "opname": opname}
