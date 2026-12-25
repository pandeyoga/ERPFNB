"""Arus kas metode langsung: pergerakan akun kas/bank dikelompokkan menurut AKUN LAWAN jurnalnya (M-032).

  operating  = pendapatan, HPP, beban, piutang, persediaan, hutang usaha/gaji/pajak, uang muka
  investing  = aset tetap (kode 15xx/16xx, induk/nama "Aset Tetap", akun pemetaan GL aset)
  financing  = ekuitas & kewajiban pinjaman (nama akun/induknya memuat pinjaman, utang bank, leasing, …)
  transfer   = pindah dana ke/dari rekening di luar lingkup yang dilihat (hanya saat dipotong per toko/brand)
  other      = jenis akun lawan tidak dikenal

Dulu dikelompokkan menurut `source_type`: semua jurnal manual (gaji, listrik, sewa) jatuh ke "Lainnya". Pindah dana antar
rekening sendiri tidak dihitung sebagai uang masuk maupun keluar (T3-66) — nominalnya di `internal_transfers`.
"""
import logging
import re
from datetime import datetime, timedelta
from typing import Optional

from core.db import get_db
from core.money import allocate, cents_to_float, read_cents, require_cents
from core.exceptions import ValidationError
from services.coa_classification import group_of

logger = logging.getLogger("aurora.cashflow")


# Dokumen yang aktivitasnya pasti walau akun lawannya campuran (pelepasan aset: aset + akumulasi + laba/rugi).
SOURCE_CATEGORY: dict[str, str] = {
    "fixed_asset_acquisition": "investing",
    "fixed_asset_disposal": "investing",
    "fixed_asset_purchase": "investing",
    "fixed_asset": "investing",
    "loan": "financing",
    "capital": "financing",
    "dividend": "financing",
}

CATEGORY_LABELS = {
    "operating": "Aktivitas Operasi",
    "investing": "Aktivitas Investasi",
    "financing": "Aktivitas Pendanaan",
    "other": "Lainnya",
    "transfer": "Pindah dana ke/dari rekening lain",
}

_FIXED_ASSET_RE = re.compile(r"\b(aset|aktiva) (tetap|tak berwujud)|fixed asset", re.I)
_LOAN_RE = re.compile(r"pinjam|\b(h?utang|kredit) (bank|investasi|modal|leasing|pemegang saham|jangka panjang)"
                      r"|\bloan|leasing|sewa pembiayaan|kewajiban jangka panjang|long[- ]term|dividen", re.I)


def account_activity(coa: Optional[dict], parent: Optional[dict] = None) -> str:
    """Kelompok arus kas dari satu akun lawan."""
    coa = coa or {}
    group = group_of(coa)
    names = f"{coa.get('name') or ''} | {(parent or {}).get('name') or ''}"
    if group == "asset":
        fixed = str(coa.get("code") or "").startswith(("15", "16")) or _FIXED_ASSET_RE.search(names)
        return "investing" if fixed else "operating"
    if group == "equity" or (group == "liability" and _LOAN_RE.search(names)):
        return "financing"
    return "operating" if group else "other"


async def _activity_map() -> dict[str, str]:
    """coa_id → kelompok arus kas (termasuk akun yang sudah dihapus: jurnal lamanya tetap terbaca)."""
    accounts = {c["id"]: c async for c in get_db().chart_of_accounts.find(
        {}, {"_id": 0, "id": 1, "code": 1, "name": 1, "type": 1, "parent_id": 1})}
    return {cid: account_activity(c, accounts.get(c.get("parent_id"))) for cid, c in accounts.items()}


def _split_by_activity(je: dict, net: int, counter: list[dict], activity: dict[str, str]) -> list[tuple[str, int]]:
    """Bagi arus kas bersih satu jurnal ke kelompok akun lawannya, mis. cicilan: pokok → pendanaan, bunga → operasi.

    Akun lawan yang berlawanan arah (potongan, PPN masukan) tidak dipecah: seluruhnya ke kelompok yang terbesar."""
    fixed = SOURCE_CATEGORY.get(je.get("source_type") or "")
    if fixed:
        return [(fixed, net)]
    if not counter:
        return [("transfer", net)]
    sums: dict[str, int] = {}
    for ln in counter:
        cat = activity.get(ln.get("coa_id"), "other")
        sums[cat] = sums.get(cat, 0) + read_cents(ln, "cr") - read_cents(ln, "dr")
    parts = {c: v for c, v in sums.items() if v}
    if len(parts) > 1 and all((v > 0) == (net > 0) for v in parts.values()):
        return [(c, p) for c, p in zip(parts, allocate(net, [abs(v) for v in parts.values()])) if p]
    return [(max(sums, key=lambda c: abs(sums[c])), net)]


def _parse_period(period: str) -> tuple[str, str]:
    try:
        y, m = period.split("-")
        y, m = int(y), int(m)
    except Exception as e:  # noqa: BLE001
        raise ValidationError(f"period harus YYYY-MM: {e}")
    start = f"{y:04d}-{m:02d}-01"
    if m == 12:
        end_dt = datetime(y + 1, 1, 1) - timedelta(days=1)
    else:
        end_dt = datetime(y, m + 1, 1) - timedelta(days=1)
    return start, end_dt.strftime("%Y-%m-%d")


async def _cash_coa_ids() -> list[str]:
    """Return coa_ids that represent cash/bank (from bank_accounts + gl_mapping cash_on_hand/petty_cash)."""
    db = get_db()
    ids: set[str] = set()
    # Bank accounts
    async for ba in db.bank_accounts.find({"deleted_at": None}):
        if ba.get("gl_account_id"):
            ids.add(ba["gl_account_id"])
    # COA type=asset with code starting 110* (cash) or 11 (traditional)
    async for coa in db.chart_of_accounts.find({
        "deleted_at": None, "type": "asset",
    }):
        code = coa.get("code", "")
        name = (coa.get("name") or "").lower()
        # RPT-07: code-based only (name heuristics matched e.g. "Utang Bank"/"Kasbon")
        if code.startswith("110") or code.startswith("111"):
            ids.add(coa["id"])
    try:
        from services import gl_mapping
        m = await gl_mapping.get_mapping()
        for k, v in m.items():      # termasuk akun kas kecil per toko (`petty_cash.<toko>` atau peta per toko)
            if k.split(".")[0] in ("cash_on_hand", "petty_cash", "bank_default"):
                ids.update(x for x in (v.values() if isinstance(v, dict) else [v]) if x)
    except Exception:  # noqa: BLE001
        pass
    return list(ids)


async def cashflow(*, period: str, dim_outlet: Optional[str] = None, scope=None) -> dict:
    """Generate cashflow for a period.

    Returns:
      {
        period, start_date, end_date, dim_outlet,
        opening_balance, closing_balance, net_flow,
        by_category: {operating: {inflow, outflow, net, rows: [...]}, ...},   # "other"/"transfer" hanya bila berisi
        internal_transfers: {count, total},   # pindah dana antar rekening sendiri, di luar masuk/keluar
        daily: [{date, inflow, outflow, balance}],
        transactions: [...],   # top 200 for UI list
      }
    """
    from services._finance.scope import coerce_scope

    db = get_db()
    start, end = _parse_period(period)
    scope = coerce_scope(scope, dim_outlet)
    line_match = scope.line_match()

    cash_coas = await _cash_coa_ids()
    if not cash_coas:
        return {
            "period": period, "start_date": start, "end_date": end,
            "dim_outlet": dim_outlet,
            "opening_balance": 0.0, "closing_balance": 0.0, "net_flow": 0.0,
            "by_category": {}, "internal_transfers": {"count": 0, "total": 0.0}, "daily": [], "transactions": [],
        }

    # Opening balance: sum of (dr - cr) for cash COAs BEFORE start
    opening_pipe: list[dict] = [
        {"$match": {"deleted_at": None, "status": "posted", "entry_date": {"$lt": start}}},
        {"$unwind": "$lines"},
        {"$match": {"lines.coa_id": {"$in": cash_coas}}},
    ]
    if line_match:
        opening_pipe.append({"$match": line_match})
    opening_pipe.append({
        "$group": {"_id": None, "dr": {"$sum": "$lines.dr_sen"}, "cr": {"$sum": "$lines.cr_sen"}},   # P3/F1: Σ sen
    })
    # P3/F7a (ADR-0012): arus kas dihitung dalam integer sen; rupiah hanya di respons (cents_to_float)
    rp = cents_to_float
    opening = 0
    async for d in db.journal_entries.aggregate(opening_pipe):
        opening = require_cents(d.get("dr", 0)) - require_cents(d.get("cr", 0))

    # Period JE lines touching cash
    match = {"deleted_at": None, "status": "posted",
             "entry_date": {"$gte": start, "$lte": end}}
    jes = await db.journal_entries.find(match).sort("entry_date", 1).to_list(20000)

    by_cat: dict[str, dict] = {
        k: {"label": v, "inflow": 0, "outflow": 0, "net": 0, "rows": []}
        for k, v in CATEGORY_LABELS.items()
    }
    activity = await _activity_map()
    cash_set = set(cash_coas)
    daily: dict[str, dict] = {}
    txns: list[dict] = []
    internal_count = internal = 0
    for je in jes:
        src = je.get("source_type") or "manual"
        lines = je.get("lines") or []
        cash = [ln for ln in lines if ln.get("coa_id") in cash_set and scope.has_line(je, ln)]
        je_in = sum(read_cents(ln, "dr") for ln in cash)
        je_out = sum(read_cents(ln, "cr") for ln in cash)
        if je_in == 0 and je_out == 0:
            continue
        if moved := min(je_in, je_out):       # uang yang hanya berpindah di antara rekening dalam lingkup ini
            internal_count += 1
            internal += moved
        net = je_in - je_out
        if net == 0:
            continue
        other = [ln for ln in lines if ln.get("coa_id") not in cash_set]
        counter = [ln for ln in other if scope.has_line(je, ln)] or other
        d = je.get("entry_date", "")
        for cat, part in _split_by_activity(je, net, counter, activity):
            inflow, outflow = max(part, 0), max(-part, 0)
            by_cat[cat]["inflow"] += inflow
            by_cat[cat]["outflow"] += outflow
            by_cat[cat]["net"] += part
            row = {
                "row_id": f"{je['id']}:{cat}", "je_id": je["id"], "doc_no": je.get("doc_no"),
                "entry_date": d, "description": je.get("description"), "source_type": src,
                "inflow": rp(inflow), "outflow": rp(outflow), "net": rp(part),
            }
            by_cat[cat]["rows"].append(row)
            txns.append({**row, "category": cat})
        # Daily buckets
        bucket = daily.setdefault(d, {"date": d, "inflow": 0, "outflow": 0, "balance": 0})
        bucket["inflow"] += max(net, 0)
        bucket["outflow"] += max(-net, 0)
    for k in ("other", "transfer"):           # hanya tampil bila memang ada isinya
        if not by_cat[k]["rows"]:
            del by_cat[k]

    # Build daily list with running balance
    daily_list = sorted(daily.values(), key=lambda r: r["date"])
    running = opening
    for bucket in daily_list:
        running += bucket["inflow"] - bucket["outflow"]
        bucket["balance"] = rp(running)
        bucket["inflow"] = rp(bucket["inflow"])
        bucket["outflow"] = rp(bucket["outflow"])

    closing = running
    net_flow = closing - opening

    # Rupiah untuk respons
    for k, v in by_cat.items():
        v["inflow"] = rp(v["inflow"])
        v["outflow"] = rp(v["outflow"])
        v["net"] = rp(v["net"])
        v["rows"].sort(key=lambda r: r["entry_date"], reverse=True)

    return {
        "period": period,
        "start_date": start, "end_date": end,
        "dim_outlet": dim_outlet,
        "opening_balance": rp(opening),
        "closing_balance": rp(closing),
        "net_flow": rp(net_flow),
        "by_category": by_cat,
        "internal_transfers": {"count": internal_count, "total": rp(internal)},
        "daily": daily_list,
        "transactions": sorted(txns, key=lambda r: (r["entry_date"], r.get("doc_no") or ""), reverse=True)[:500],
    }
