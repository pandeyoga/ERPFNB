"""Uang toko yang tertahan: tunai belum disetor & uang kartu/QRIS/marketplace belum masuk bank (M-006, keputusan pemilik
2026-12-25: tunai 2 hari, kartu/QRIS 3 hari, bisa diganti di Control limits).

Dasarnya buku besar: Kas di Tangan dan Piutang kartu/marketplace per toko. Setoran/pencairan melunasi penjualan TERTUA dulu
(FIFO), jadi yang tersisa = penjualan terbaru. Setoran yang jurnalnya tanpa toko melunasi sisa tertua semua toko.
"""
from __future__ import annotations

from datetime import date
from typing import Optional

from core.clock import date_label, today_local
from core.db import get_db
from core.money import cents_to_float
from services._finance.cash_balances import daily_movements
from services.cache_service import cache_or_compute
from services.control_limits import get_limits
from utils.rupiah import rp

LIMIT_KEYS = {"cash": "cash_deposit_days", "card": "card_settlement_days"}
LABELS = {"cash": "Uang tunai belum disetor", "card": "Uang kartu/QRIS belum masuk bank"}
_FIX = {"cash": "Setor ke bank; keuangan mencatat setorannya di Kas & Bank › Pemindahan Dana.",
        "card": "Keuangan perlu mengecek mutasi bank dan mencatat pencairannya di Rekonsiliasi Bank."}


async def _accounts() -> dict[str, str]:
    """{akun GL: "cash" | "card"} tempat uang penjualan menunggu; akun bank & kas kecil tidak termasuk."""
    from core.enums import PaymentMethodType as PMT, normalize_payment_type
    from core.exceptions import AuroraException
    from services import gl_mapping
    from services._journal._common import resolve_receipt_target
    db = get_db()
    try:
        mapping = await gl_mapping.get_mapping()
    except AuroraException:      # Pemetaan Akun belum diisi: penjualan pun belum bisa dijurnal
        return {}

    def mapped(*names: str) -> set[str]:
        vals = [v for k, v in mapping.items() if k.split(".")[0] in names]
        return {x for v in vals for x in (v.values() if isinstance(v, dict) else [v]) if x}
    out = {**dict.fromkeys(mapped("cash_on_hand"), "cash"),
           **dict.fromkeys(mapped("cards_receivable", "marketplace_receivable"), "card")}
    async for pm in db.payment_methods.find({"deleted_at": None, "active": {"$ne": False}}, {"_id": 0}):
        kind = normalize_payment_type(pm.get("type"))
        if kind == PMT.CASH or kind == PMT.MARKETPLACE or kind in PMT.SETTLES_LATER:
            try:
                out.setdefault(await resolve_receipt_target(pm, None), "cash" if kind == PMT.CASH else "card")
            except AuroraException:      # metode yang belum lengkap ditolak saat dipakai, tidak menahan uang
                continue
    not_waiting = mapped("petty_cash", "bank_default") | {b["gl_account_id"] async for b in db.bank_accounts.find(
        {"deleted_at": None, "type": {"$nin": ["cash"]}, "gl_account_id": {"$ne": None}}, {"_id": 0, "gl_account_id": 1})}
    return {k: v for k, v in out.items() if k not in not_waiting}


def _settle(lots: list[list], paid: int) -> None:
    """Kurangi `paid` (sen) dari lot `[tanggal, sen]` tertua dulu."""
    for lot in lots:
        used = min(lot[1], paid)
        lot[1] -= used
        paid -= used
        if not paid:
            return


@cache_or_compute("held_money", ttl_sec=120)
async def _held_lots() -> dict:
    """{jenis: {toko: [[tanggal, sen], …]}} uang penjualan yang belum disetor/cair, tertua dulu (semua toko)."""
    kinds = await _accounts()
    out: dict = {"cash": {}, "card": {}}
    per_coa: dict[str, dict] = {}
    for m in await daily_movements(list(kinds), until=today_local().isoformat()):
        side = per_coa.setdefault(m["coa"], {}).setdefault(m["outlet"] or "", {"lots": {}, "paid": 0})
        side["paid"] += m["cr"]
        if m["dr"]:
            side["lots"][m["date"]] = side["lots"].get(m["date"], 0) + m["dr"]
    for coa, stores in per_coa.items():
        central = stores.pop("", None)
        lots = {o: [[d, sen] for d, sen in sorted(s["lots"].items())] for o, s in stores.items()}
        for o, rows in lots.items():
            _settle(rows, stores[o]["paid"])
        if central:      # setoran tanpa toko; uang yang diterima Pusat sendiri dihitung lunas lebih dulu
            _settle(sorted((lot for rows in lots.values() for lot in rows), key=lambda x: x[0]),
                    max(central["paid"] - sum(central["lots"].values()), 0))
        for o, rows in lots.items():
            out[kinds[coa]].setdefault(o, []).extend(lot for lot in rows if lot[1])
    return out


async def held_money(*, outlet_ids: Optional[list[str]] = None) -> dict:
    """Uang tertahan per toko & jenis; `outlet_ids` = toko yang boleh dilihat (None = semua). Peringatan (`late`) = ada
    bagian yang umurnya LEBIH dari batas hari toko itu (umur = hari ini − tanggal penjualan)."""
    today = today_local()
    held = await _held_lots()
    names = {o["id"]: o.get("name") or o["id"] async for o in get_db().outlets.find({}, {"_id": 0, "id": 1, "name": 1})}
    rows, limits = [], {}
    for kind, stores in held.items():
        for oid, lots in stores.items():
            if not lots or (outlet_ids is not None and oid not in outlet_ids):
                continue
            if oid not in limits:
                limits[oid] = await get_limits(outlet_id=oid, on_date=today.isoformat())
            limit = int(limits[oid][LIMIT_KEYS[kind]])
            oldest = min(d for d, _ in lots)
            days = (today - date.fromisoformat(oldest)).days
            late = sum(sen for d, sen in lots if (today - date.fromisoformat(d)).days > limit)
            total = sum(sen for _, sen in lots)
            rows.append({
                "outlet_id": oid, "outlet_name": names.get(oid, oid), "kind": kind, "label": LABELS[kind],
                "amount": cents_to_float(total), "late_amount": cents_to_float(late), "oldest_date": oldest, "days": days,
                "limit_days": limit, "late": late > 0,
                "message": f"{LABELS[kind]} {rp(cents_to_float(late))}, penjualan paling lama {date_label(oldest)} "
                           f"({days} hari, batasnya {limit} hari). {_FIX[kind]}" if late else None})
    rows.sort(key=lambda r: (not r["late"], -r["days"], r["outlet_name"], r["kind"]))
    return {"as_of": today.isoformat(), "rows": rows, "late_count": sum(r["late"] for r in rows)}


async def _store_managers(outlet_id: str) -> list[str]:
    """Pemegang izin manajer toko yang ditugaskan di toko itu (`'*'` = tingkat Group, tidak menerima per toko)."""
    from core.security import users_with_any_perm
    users = await users_with_any_perm(["outlet.manager"], projection={"_id": 0, "id": 1, "outlet_ids": 1})
    return sorted({u["id"] for u in users if outlet_id in (u.get("outlet_ids") or [])})


async def run_held_money_job() -> dict:
    """Job harian: satu pemberitahuan per toko ke manajernya + satu ringkasan ke keuangan. Kunci outbox per tanggal →
    diulang pun tidak terkirim dua kali."""
    from core import outbox
    from core.security import outlet_in_scope, users_with_any_perm
    from core.tx import run_in_transaction
    today = today_local().isoformat()
    late: dict[str, list[dict]] = {}
    for r in (await held_money())["rows"]:
        if r["late"]:
            late.setdefault(r["outlet_id"], []).append(r)
    if not late:
        return {"date": today, "stores": 0, "sent": 0}
    # keuangan tingkat Group cukup menerima satu ringkasan, tidak per toko
    finance = {u["id"] for u in await users_with_any_perm(["finance.cash.update"], projection={"_id": 0, "id": 1, "outlet_ids": 1})
               if outlet_in_scope(u, None)}
    notices: list[tuple[str, str, dict]] = []      # (kunci, penerima, isi)
    for oid, rows in late.items():
        body = {"title": f"Uang toko belum masuk bank: {rows[0]['outlet_name']}", "body": " ".join(r["message"] for r in rows),
                "link": "/outlet", "source_id": oid}
        notices += [(f"{oid}:{uid}", uid, body) for uid in await _store_managers(oid) if uid not in finance]
    flat = [r for rows in late.values() for r in rows]
    text = "; ".join(f"{r['outlet_name']}: {r['label'].lower()} {rp(r['late_amount'])} ({r['days']} hari)" for r in flat[:6])
    summary = {"title": f"{len(late)} toko punya uang yang belum masuk bank", "link": "/finance/cash-bank?tab=cash-position",
               "body": text + (f"; dan {len(flat) - 6} lainnya" if len(flat) > 6 else ""), "source_id": "group"}
    notices += [(f"group:{uid}", uid, summary) for uid in sorted(finance)]

    async def _write() -> list[str]:
        return [await outbox.enqueue("notification.push", {"user_id": uid, "type": "warn", "source_type": "held_money", **body},
                                     key=f"held-money:{today}:{key}", source_type="held_money", source_id=body["source_id"])
                for key, uid, body in notices]
    await outbox.flush(await run_in_transaction(_write))
    return {"date": today, "stores": len(late), "sent": len(notices)}
