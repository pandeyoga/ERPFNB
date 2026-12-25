"""Cash Position: saldo kas & bank menurut PEMBUKUAN (M-005), hutang, runway, ramalan kas (M-002), uang tertahan (M-006).

Saldo resmi = `_finance/cash_balances.cash_rows` (buku besar), sama di semua layar. `cash_accounts` = saldo menurut bank yang
diketik/diunggah tangan, hanya pembanding untuk rekening yang mutasinya tidak diunggah — bukan saldo yang dijumlahkan.
"""
import csv
import io
import logging
import uuid
from datetime import date, datetime, timezone, timedelta
from fractions import Fraction
from typing import Optional

from pymongo import ReturnDocument

from core.db import get_db, serialize
from core.money import HALF_UP, cents_to_float, dual, prorate, read_cents, round_sen, to_cents
from services._money.spec import mark as money_mark
from core.enums import ApStatus  # L-40 (E-64): AP jatuh tempo dihitung dari due_date, bukan status
from core.clock import days_ago_str, today_local
from core.exceptions import NotFoundError, ValidationError
from services import sales_days
from services._finance import cash_balances
from services.cache_service import cache_or_compute
from services.held_money_service import held_money
from core.clock import now_iso as _now

logger = logging.getLogger("aurora.cash_position")

VALID_TYPES = ("bank", "petty_cash", "ewallet", "other")
ESTIMATE_DAYS = 30        # ramalan kas: rata-rata penjualan N hari terakhir (M-002)
ESTIMATE_MIN_DAYS = 7     # data penjualan kurang dari ini → tidak diperkirakan


def _doc(extra: dict | None = None) -> dict:
    base = {
        "id": str(uuid.uuid4()),
        "created_at": _now(),
        "updated_at": _now(),
        "deleted_at": None,
        "is_active": True,
    }
    if extra:
        base.update(extra)
    return base


# ====================== CASH ACCOUNT CRUD ======================

async def _scope_or(outlet_ids: Optional[list[str]], brand_ids: Optional[list[str]]) -> Optional[list[dict]]:
    """Rekening dalam konteks brand/toko + rekening pusat (tanpa toko & brand), yang tetap tampil sebagai "Pusat"."""
    if not outlet_ids and not brand_ids:
        return None
    from core.scope import brand_outlet_ids

    oids = set(outlet_ids or [])
    for b in brand_ids or []:
        oids |= set(await brand_outlet_ids(b))
    ors: list[dict] = [{"outlet_id": None, "brand_id": None}]
    if oids:
        ors.append({"outlet_id": {"$in": sorted(oids)}})
    if brand_ids:
        ors.append({"brand_id": {"$in": brand_ids}, "outlet_id": None})
    return ors


async def list_accounts(
    *, account_type: Optional[str] = None, outlet_id: Optional[str] = None,
    brand_id: Optional[str] = None, active: Optional[bool] = True,
    scope_outlet_ids: Optional[list[str]] = None,
) -> list[dict]:
    """`scope_outlet_ids` = lingkup toko pembaca (None = Group): rekening pusat & toko lain tidak ikut (S-09)."""
    db = get_db()
    q: dict = {"deleted_at": None}
    if account_type:
        q["type"] = account_type
    ors = await _scope_or([outlet_id] if outlet_id else None, [brand_id] if brand_id else None)
    if ors:
        q["$or"] = ors
    if scope_outlet_ids is not None:
        q["outlet_id"] = {"$in": list(scope_outlet_ids)}
    if active is not None:
        q["is_active"] = active
    # B13 fix: asyncio.gather untuk load accounts + outlets + brands secara paralel
    import asyncio as _aio
    accounts_future = db.cash_accounts.find(q).sort([("type", 1), ("name", 1)]).to_list(None)
    outlet_ids_future = db.outlets.find({"deleted_at": None}, {"id": 1, "name": 1, "_id": 0}).to_list(100)
    brand_ids_future  = db.brands.find({"deleted_at": None},  {"id": 1, "name": 1, "_id": 0}).to_list(20)
    accounts, outlets_all, brands_all = await _aio.gather(
        accounts_future, outlet_ids_future, brand_ids_future
    )
    outlet_map = {o["id"]: o["name"] for o in outlets_all}
    brand_map  = {b["id"]: b["name"] for b in brands_all}
    out = []
    for r in accounts:
        d = serialize(r)
        d["outlet_name"] = outlet_map.get(d.get("outlet_id"))
        d["brand_name"]  = brand_map.get(d.get("brand_id"))
        out.append(d)
    return out


async def get_account(account_id: str) -> dict:
    db = get_db()
    row = await db.cash_accounts.find_one({"id": account_id, "deleted_at": None})
    if not row:
        raise NotFoundError("Cash account tidak ditemukan")
    return serialize(row)


async def create_account(payload: dict, *, user: dict) -> dict:
    db = get_db()
    if not payload.get("name"):
        raise ValidationError("Nama akun wajib diisi", field="name")
    if payload.get("type") not in VALID_TYPES:
        raise ValidationError(
            f"Tipe akun harus salah satu: {', '.join(VALID_TYPES)}", field="type")
    await _require_cash_coa(payload.get("linked_coa_id"))
    code = payload.get("code") or f"CA-{uuid.uuid4().hex[:6].upper()}"
    # Uniqueness on code
    if await db.cash_accounts.find_one({"code": code, "deleted_at": None}):
        raise ValidationError("Kode akun sudah dipakai", field="code")
    rec = _doc({
        "code": code,
        "name": payload["name"],
        "type": payload["type"],
        "outlet_id": payload.get("outlet_id"),
        "brand_id": payload.get("brand_id"),
        "bank_name": payload.get("bank_name"),
        "bank_account_no": payload.get("bank_account_no"),
        "currency": payload.get("currency", "IDR"),
        **dual("current_balance", to_cents(payload.get("current_balance") or 0, rounding=HALF_UP)),
        **dual("opening_balance", to_cents(payload.get("opening_balance") or 0, rounding=HALF_UP)),
        **money_mark("cash_accounts"),
        "last_updated_at": _now(),
        "last_updated_by": user.get("id"),
        "last_reconciled_at": None,
        "notes": payload.get("notes"),
        "linked_coa_id": payload.get("linked_coa_id"),
    })
    await db.cash_accounts.insert_one(rec)
    # Initial snapshot
    await _snapshot(rec["id"], rec["current_balance_sen"], source="opening", user=user)
    await _audit(user, "cash_account.create", rec["id"], rec)
    return serialize(rec)


async def _require_cash_coa(coa_id: Optional[str]) -> None:
    """Saldo menurut bank hanya bisa dibandingkan dengan akun kas/bank di pembukuan."""
    from services.cashflow_service import _cash_coa_ids
    if coa_id and coa_id not in await _cash_coa_ids():
        raise ValidationError("Akun ini bukan akun kas atau bank. Pilih akun yang tampil di Cash Position", field="linked_coa_id")


async def update_account(account_id: str, payload: dict, *, user: dict) -> dict:
    db = get_db()
    existing = await db.cash_accounts.find_one({"id": account_id, "deleted_at": None})
    if not existing:
        raise NotFoundError("Cash account tidak ditemukan")
    if "type" in payload and payload["type"] not in VALID_TYPES:
        raise ValidationError("Tipe akun invalid", field="type")
    await _require_cash_coa(payload.get("linked_coa_id"))
    # Saldo tidak pernah lewat PATCH (→ update_balance); daftar kunci literal agar penulis uang terlacak (G17).
    update_fields = {k: payload[k] for k in ("name", "bank_name", "bank_account_no", "currency", "notes",
                                             "linked_coa_id", "is_active", "outlet_id", "brand_id", "type")
                     if k in payload}
    await db.cash_accounts.update_one({"id": account_id}, {"$set": {**update_fields, "updated_at": _now()}})
    await _audit(user, "cash_account.update", account_id, update_fields)
    return await get_account(account_id)


async def delete_account(account_id: str, *, user: dict) -> bool:
    db = get_db()
    existing = await db.cash_accounts.find_one({"id": account_id, "deleted_at": None})
    if not existing:
        raise NotFoundError("Cash account tidak ditemukan")
    await db.cash_accounts.update_one(
        {"id": account_id},
        {"$set": {"deleted_at": _now(), "is_active": False, "updated_at": _now()}},
    )
    await _audit(user, "cash_account.delete", account_id, {})
    return True


# ====================== BALANCE UPDATE ======================

async def update_balance(
    account_id: str, balance: float, *, user: dict,
    source: str = "manual", notes: Optional[str] = None,
    attachment_id: Optional[str] = None, recorded_at: Optional[str] = None,
) -> dict:
    db = get_db()
    bal_c = to_cents(balance, rounding=HALF_UP)       # ADR-0012 F3: saldo & delta dalam integer sen
    balance = cents_to_float(bal_c)
    if bal_c < 0:
        raise ValidationError("Saldo tidak boleh negatif", field="balance")
    # P3 (G12): saldo lama diambil ATOMIK dari dokumen sebelum $set (ReturnDocument.BEFORE). Dulu find_one → hitung
    # delta → update_one: dua pembaruan bersamaan sama-sama membaca saldo lama yang sama → rantai delta snapshot putus.
    existing = await db.cash_accounts.find_one_and_update(
        {"id": account_id, "deleted_at": None},
        {"$set": {
            **dual("current_balance", bal_c),
            "last_updated_at": _now(),
            "last_updated_by": user.get("id"),
            "updated_at": _now(),
        }},
        return_document=ReturnDocument.BEFORE,
    )
    if not existing:
        raise NotFoundError("Cash account tidak ditemukan")
    prev_c = read_cents(existing, "current_balance")
    prev, delta = cents_to_float(prev_c), cents_to_float(bal_c - prev_c)
    snap = await _snapshot(
        account_id, bal_c, source=source, user=user,
        notes=notes, attachment_id=attachment_id, recorded_at=recorded_at,
        delta_sen=bal_c - prev_c,
    )
    await _audit(user, "cash_account.balance_update", account_id, {
        "prev": prev, "new": balance, "delta": delta, "source": source,
    })
    await cash_balances.refresh_screens()
    return {
        "account_id": account_id,
        "prev_balance": prev,
        "new_balance": balance,
        "delta": delta,
        "snapshot": snap,
    }


async def reconcile_account(account_id: str, *, user: dict) -> dict:
    db = get_db()
    existing = await db.cash_accounts.find_one({"id": account_id, "deleted_at": None})
    if not existing:
        raise NotFoundError("Cash account tidak ditemukan")
    await db.cash_accounts.update_one(
        {"id": account_id},
        {"$set": {
            "last_reconciled_at": _now(),
            "updated_at": _now(),
        }},
    )
    await _audit(user, "cash_account.reconcile", account_id, {})
    return await get_account(account_id)


async def _snapshot(
    account_id: str, balance_sen: int, *, source: str, user: dict,
    notes: Optional[str] = None, attachment_id: Optional[str] = None,
    recorded_at: Optional[str] = None, delta_sen: int = 0,
) -> dict:
    """Snapshot saldo rekening kas. P3/F7a (ADR-0012): `cash_balance_snapshots` = koleksi sen (`balance_sen`,
    `delta_sen` + cermin rupiah, tanda `_money_v`) — saldo & delta dibaca ulang sebagai angka (riwayat, tren)."""
    db = get_db()
    rec = {
        "id": str(uuid.uuid4()),
        "cash_account_id": account_id,
        **dual("balance", balance_sen),
        **dual("delta", delta_sen),
        **money_mark("cash_balance_snapshots"),
        "recorded_at": recorded_at or _now(),
        "source": source,
        "uploaded_by": user.get("id"),
        "attachment_id": attachment_id,
        "notes": notes,
        "created_at": _now(),
    }
    await db.cash_balance_snapshots.insert_one(rec)
    return serialize(rec)


async def list_history(account_id: str, *, days: int = 30) -> list[dict]:
    db = get_db()
    since = (datetime.now(timezone.utc) - timedelta(days=days)).isoformat()
    rows = await db.cash_balance_snapshots.find({
        "cash_account_id": account_id,
        "recorded_at": {"$gte": since},
    }).sort([("recorded_at", -1)]).to_list(None)
    return [serialize(r) for r in rows]


# ====================== AGGREGATED POSITION ======================

async def group_cash() -> tuple[float, dict]:
    """(saldo kas & bank seluruh Group menurut pembukuan, ringkasan pembanding bank) untuk digest & briefing (M-005)."""
    rows = await cash_balances.cash_rows()
    banks = await cash_balances.bank_comparison(rows, await list_accounts())
    return cents_to_float(sum(r["balance_sen"] for r in rows)), cash_balances.bank_summary(rows, banks)


@cache_or_compute("cash_position", ttl_sec=45)
async def compute_position(
    *, outlet_ids: Optional[list[str]] = None,
    brand_ids: Optional[list[str]] = None,
    scope_outlet_ids: Optional[list[str]] = None,
) -> dict:
    """Saldo kas & bank menurut pembukuan + pembanding bank, hutang, runway. `scope_outlet_ids` = lingkup pembaca (None =
    Group). Konteks brand/toko memuat barisnya + baris Pusat (tanpa toko)."""
    from core.scope import brand_outlet_ids
    db = get_db()
    wanted: Optional[set] = None
    if outlet_ids or brand_ids:
        wanted = {None, *(outlet_ids or [])}
        for b in brand_ids or []:
            wanted |= set(await brand_outlet_ids(b))
    if scope_outlet_ids is not None:
        wanted = set(scope_outlet_ids) if wanted is None else wanted & set(scope_outlet_ids)
    rows = [r for r in await cash_balances.cash_rows() if wanted is None or r["outlet_id"] in wanted]
    typed = [t for t in await list_accounts() if wanted is None or t.get("outlet_id") in wanted]
    banks = await cash_balances.bank_comparison(rows, typed)
    outlets = {o["id"]: o.get("name") async for o in db.outlets.find({}, {"_id": 0, "id": 1, "name": 1})}

    # P3/F7a (ADR-0012): saldo & total dijumlah dalam integer sen; respons rupiah (cents_to_float)
    rp = cents_to_float
    by_type: dict = {t: {"total": 0, "count": 0, "accounts": []} for t in ("bank", "cash", "petty_cash", "ewallet")}
    by_outlet: dict = {}
    total = sum(r["balance_sen"] for r in rows)
    for r in rows:
        grp = by_type.setdefault(r["type"], {"total": 0, "count": 0, "accounts": []})
        grp["total"] += r["balance_sen"]
        grp["count"] += 1
        manual = next((t for t in typed if t.get("linked_coa_id") == r["coa_id"]
                       and (not r["split"] or t.get("outlet_id") == r["outlet_id"])), None)
        grp["accounts"].append({
            **{k: r[k] for k in ("key", "coa_id", "gl_code", "name", "type", "bank_account_id", "outlet_id")},
            "outlet_name": outlets.get(r["outlet_id"]), "balance": rp(r["balance_sen"]), "bank_compare": banks.get(r["key"]),
            "manual_account_id": (manual or {}).get("id"),
        })
        if r["outlet_id"]:
            o = by_outlet.setdefault(r["outlet_id"], {"name": outlets.get(r["outlet_id"]) or r["outlet_id"], "total": 0,
                                                      "count": 0})
            o["total"] += r["balance_sen"]
            o["count"] += 1
    for grp in (*by_type.values(), *by_outlet.values()):
        grp["total"] = rp(grp["total"])
    unlinked = [{k: t.get(k) for k in ("id", "code", "name", "type", "outlet_id", "outlet_name", "current_balance",
                                       "last_updated_at")} for t in cash_balances.unlinked_accounts(rows, typed)]

    # AP exposure (unpaid ledger entries) — canonical store is `ap_ledgers` (field: balance)
    ap_q: dict = {"status": {"$in": list(ApStatus.OUTSTANDING)}, "deleted_at": None}
    ap_rows = await db.ap_ledgers.find(ap_q, {"balance": 1, "balance_sen": 1, "due_date": 1}).to_list(2000)
    ap_total = sum(read_cents(r, "balance") for r in ap_rows)

    # 30-day burn rate (avg daily expenses from journal_entries last 30 days)
    cut = days_ago_str(30)  # entry_date = tanggal bisnis WIB (ADR-0014)
    pipeline = [
        {"$match": {"status": "posted", "deleted_at": None, "entry_date": {"$gte": cut}}},
        {"$unwind": "$lines"},
        {"$lookup": {"from": "chart_of_accounts", "localField": "lines.coa_id",
                     "foreignField": "id", "as": "coa"}},
        {"$match": {"coa.type": "expense"}},
        {"$group": {"_id": None, "total": {"$sum": "$lines.dr_sen"}}},     # P3/F1: Σ sen
    ]
    burn_rows = await db.journal_entries.aggregate(pipeline).to_list(1)
    burn_30d_sen = burn_rows[0]["total"] if burn_rows else 0
    burn_30d = cents_to_float(burn_30d_sen) if burn_rows else 0
    daily_burn = burn_30d / 30 if burn_30d else 0      # estimasi (rata-rata), bukan nominal yang dibukukan
    days_runway = round(total * 30 / burn_30d_sen, 1) if burn_30d_sen > 0 else None

    health = "green"
    if days_runway is not None:
        if days_runway < 14:
            health = "red"
        elif days_runway < 45:
            health = "amber"

    return {
        "gl_cash_balance": rp(total),       # = net_liquid_cash (M-005: saldo resmi hanya pembukuan)
        "net_liquid_cash": rp(total),
        "ap_exposure": rp(ap_total),
        "net_after_ap": rp(total - ap_total),
        "daily_burn": daily_burn,
        "burn_30d": burn_30d,
        "days_runway": days_runway,
        "health": health,
        "bank_summary": cash_balances.bank_summary(rows, banks),
        "by_type": by_type,
        "by_outlet": list(by_outlet.values()),
        "account_count": len(rows),
        "held_money": await held_money(outlet_ids=None if wanted is None else [o for o in wanted if o]),      # M-006
        "unlinked": unlinked,               # saldo ketikan tanpa akun di pembukuan: ditampilkan, tidak dijumlahkan
        "computed_at": _now(),
    }


@cache_or_compute("cash_projection", ttl_sec=60)
async def project_position(*, days: int = 30, outlet_ids: Optional[list[str]] = None,
                           brand_ids: Optional[list[str]] = None) -> dict:
    """Ramalan kas N hari: saldo pembukuan sekarang − hutang per jatuh tempo − beban harian rata-rata + perkiraan penjualan
    harian (rata-rata 30 hari terakhir). Piutang yang akan masuk TIDAK dihitung.

    UAT M-001: hutang yang sudah lewat jatuh tempo (atau tanpa tanggal jatuh tempo) dianggap keluar hari ini. Beban harian
    & perkiraan penjualan dihitung mulai besok.
    M-063: saldo awal memakai saringan Brand/Toko yang sama dengan `compute_position`; hutang, beban harian, dan perkiraan
    penjualan tetap tingkat Group (kartunya juga), supaya uang masuk dan keluar sebanding.
    M-002: `balance` = dengan perkiraan penjualan, `balance_no_sales` = tanpa. Perkiraan tanpa service charge & pajak, karena
    keduanya hanya titipan yang nanti keluar lagi dan tidak ada di sisi uang keluar."""
    pos = await compute_position(outlet_ids=outlet_ids, brand_ids=brand_ids)
    db = get_db()
    # AP outflow projection by due_date
    today = today_local()  # L-37: hari bisnis WIB, bukan tanggal UTC
    horizon = today + timedelta(days=days)
    ap_rows = await db.ap_ledgers.find({
        "status": {"$in": list(ApStatus.OUTSTANDING)}, "deleted_at": None,
        "$or": [{"due_date": {"$lte": horizon.isoformat()}}, {"due_date": None}],
    }, {"balance": 1, "balance_sen": 1, "due_date": 1}).to_list(5000)
    ap_buckets: dict[str, int] = {}      # P3/F7a: Σ sen per tanggal kas keluar (jatuh tempo, paling cepat hari ini)
    today_s, overdue_c, overdue_n = today.isoformat(), 0, 0
    for r in ap_rows:
        due, bal = str(r.get("due_date") or "")[:10], read_cents(r, "balance")
        if due < today_s:
            overdue_c, overdue_n, due = overdue_c + bal, overdue_n + 1, today_s
        ap_buckets[due] = ap_buckets.get(due, 0) + bal

    # Burn rate flat distribution
    daily_burn = float(pos.get("daily_burn", 0))

    # P3/F7a (ADR-0012): saldo awal & AP dalam sen; beban harian = Σ beban 30 hari / 30 (pecahan eksak) — saldo
    # proyeksi tiap titik dihitung eksak lalu dibulatkan SEKALI (HALF_UP), sama dengan dulu (float lalu round 2).
    series = []
    start_c = to_cents(pos["net_liquid_cash"], rounding=HALF_UP)
    burn30_c = to_cents(pos.get("burn_30d", 0) or 0, rounding=HALF_UP)
    inflow = await _sales_estimate(today)
    sales_c, sales_days_n = inflow["total_sen"], inflow["days"] or 1
    running = no_sales = start_c
    ap_cum = 0
    for i in range(days + 1):
        d = today + timedelta(days=i)
        ap_today = ap_buckets.get(d.isoformat(), 0)
        ap_cum += ap_today                                  # apply AP outflow
        out_c = Fraction(30 * (start_c - ap_cum) - burn30_c * i, 30)   # apply daily burn (mulai besok)
        no_sales, running = round_sen(out_c), round_sen(out_c + Fraction(sales_c * i, sales_days_n))
        series.append({
            "date": d.isoformat(),
            "balance": cents_to_float(running),
            "balance_no_sales": cents_to_float(no_sales),
            "sales_in": cents_to_float(prorate(sales_c, 1, sales_days_n)) if i else 0.0,
            "ap_outflow": cents_to_float(ap_today),
            "burn": cents_to_float(prorate(burn30_c, 1, 30)) if i else 0.0,
        })

    end_balance = series[-1]["balance"] if series else pos["net_liquid_cash"]
    end_c = running if series else start_c
    return {
        "days": days,
        "start_balance": pos["net_liquid_cash"],
        "end_balance": end_balance,
        "end_change": cents_to_float(end_c - start_c),
        "end_balance_no_sales": cents_to_float(no_sales),
        "sales_estimate": {k: v for k, v in inflow.items() if k != "total_sen"},
        "daily_burn": daily_burn,
        "ap_total": cents_to_float(sum(ap_buckets.values())),
        "ap_overdue": cents_to_float(overdue_c),
        "ap_overdue_count": overdue_n,
        "series": series,
        "health": pos["health"],
        "days_runway": pos["days_runway"],
    }


async def _sales_estimate(today: date) -> dict:
    """Rata-rata penjualan harian Group (tanpa service charge & pajak) dari 30 hari terakhir yang sudah lengkap dilaporkan.
    `available` False = data kurang dari 7 hari, tidak diperkirakan. Hari tanpa penjualan ikut membagi rata-rata."""
    days = await sales_days.load(None, today - timedelta(days=sales_days.MAX_LAG + ESTIMATE_DAYS), today)
    end = days.last_complete(today) or today - timedelta(days=1)
    window = [end - timedelta(days=i) for i in range(ESTIMATE_DAYS)]
    first = min((d for d in window if days.total_sen(d) is not None), default=None)
    total, reported = days.window(window[-1], end)
    base = {"available": False, "daily": 0.0, "total_sen": 0, "days": 0, "reported_days": reported,
            "min_days": ESTIMATE_MIN_DAYS, "date_from": first and first.isoformat(), "date_to": end.isoformat()}
    if first is None or reported < ESTIMATE_MIN_DAYS or total <= 0:
        return base
    span = (end - first).days + 1
    return {**base, "available": True, "total_sen": total, "days": span, "daily": cents_to_float(prorate(total, 1, span))}


async def daily_snapshot_all(*, user_id: str = "system") -> dict:
    """Scheduled daily job — take a snapshot of every active account's current balance."""
    db = get_db()
    accounts = await db.cash_accounts.find({"deleted_at": None, "is_active": True}).to_list(None)
    n = 0
    for a in accounts:
        await _snapshot(a["id"], read_cents(a, "current_balance"),
                        source="daily_auto",
                        user={"id": user_id})
        n += 1
    return {"snapshots_created": n}


# ====================== CSV BULK UPDATE ======================

async def bulk_update_via_csv(file_bytes: bytes, *, user: dict) -> dict:
    """CSV format: account_code,balance,recorded_at(optional ISO),notes(optional).
    Returns a summary with per-row outcome.
    """
    db = get_db()
    text = file_bytes.decode("utf-8-sig", errors="ignore")
    reader = csv.DictReader(io.StringIO(text))
    if not reader.fieldnames or "account_code" not in reader.fieldnames or "balance" not in reader.fieldnames:
        raise ValidationError(
            "CSV harus memiliki kolom 'account_code' dan 'balance'", field="file")
    summary = {"updated": 0, "skipped": 0, "errors": [], "rows": []}
    for i, row in enumerate(reader, start=2):
        code = (row.get("account_code") or "").strip()
        if not code:
            summary["skipped"] += 1
            summary["errors"].append({"row": i, "reason": "empty account_code"})
            continue
        try:
            # P3/F7a: teks saldo → integer sen (> 2 desimal dibulatkan HALF_UP); MoneyError ⊂ ValueError
            balance = cents_to_float(to_cents((row.get("balance") or "0").replace(",", "").strip(), rounding=HALF_UP))
        except ValueError:
            summary["skipped"] += 1
            summary["errors"].append({"row": i, "reason": "balance bukan angka"})
            continue
        acc = await db.cash_accounts.find_one({"code": code, "deleted_at": None})
        if not acc:
            summary["skipped"] += 1
            summary["errors"].append({"row": i, "reason": f"account_code {code} tidak ditemukan"})
            continue
        try:
            res = await update_balance(
                acc["id"], balance, user=user, source="csv_upload",
                notes=(row.get("notes") or None),
                recorded_at=(row.get("recorded_at") or None),
            )
            summary["updated"] += 1
            summary["rows"].append({
                "row": i, "code": code, "prev": res["prev_balance"],
                "new": res["new_balance"], "delta": res["delta"],
            })
        except Exception as e:  # noqa: BLE001
            summary["skipped"] += 1
            summary["errors"].append({"row": i, "reason": str(e)})
    return summary


# ====================== AUDIT ======================

async def _audit(user: dict, action: str, entity_id: str, payload: dict) -> None:
    db = get_db()
    await db.audit_log.insert_one({
        "id": str(uuid.uuid4()),
        "user_id": (user or {}).get("id"),
        "user_email": (user or {}).get("email"),
        "action": action,
        "entity_type": "cash_account",
        "entity_id": entity_id,
        "payload": payload,
        "timestamp": _now(),
    })
