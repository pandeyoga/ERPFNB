"""Saldo kas & bank RESMI = saldo buku besar tiap akun kas/bank (M-005, keputusan pemilik 2026-12-25).

Semua layar, digest, WhatsApp, dan AI memakai `cash_rows`; angka yang diketik tangan bukan saldo lagi. Σ semua
baris = kas di Neraca & Cashflow. Rekening bank/e-wallet = satu baris (seluruh saldo akunnya); kas di tangan & kas kecil
dipakai bersama banyak toko, jadi dipecah per toko barisnya. `bank_comparison` = saldo di bank di samping saldo pembukuan.
"""
from __future__ import annotations

from typing import Any, Optional

from core.clock import date_label
from core.db import get_db
from core.money import cents_to_float, read_cents, require_cents, to_cents
from services.cashflow_service import _cash_coa_ids
from utils.rupiah import rp

_SPLIT = ("cash", "petty_cash")     # satu akun untuk banyak toko → baris per toko


async def _movements(match: dict, line_match: dict, keys: dict) -> list[dict]:
    """Σ Dr/Cr (sen) baris jurnal terposting per `keys` (selalu memuat `outlet` = toko baris, atau toko header jurnal)."""
    rows = await get_db().journal_entries.aggregate([
        {"$match": {"status": "posted", "deleted_at": None, **match}},
        {"$unwind": "$lines"},
        {"$match": line_match},
        {"$group": {"_id": {"coa": "$lines.coa_id", "o": "$lines.dim_outlet", "ho": "$outlet_id", **keys},
                    "dr": {"$sum": "$lines.dr_sen"}, "cr": {"$sum": "$lines.cr_sen"}}},
    ]).to_list(None)
    return [{**r["_id"], "outlet": r["_id"].get("o") or r["_id"].get("ho") or None,
             "dr": require_cents(r["dr"]), "cr": require_cents(r["cr"])} for r in rows]


async def daily_movements(coa_ids: list[str], *, until: Optional[str] = None) -> list[dict]:
    """Mutasi per (akun, toko, tanggal): `{"coa", "outlet", "date", "dr", "cr"}` — dasar umur uang tertahan (M-006).
    Jurnal yang sudah dibalik dan pembaliknya dilewati (penjualan dibuka kembali atau setoran dibatalkan = tidak pernah terjadi)."""
    if not coa_ids:
        return []
    live = {"reversed": {"$ne": True}, "reversal_of": None}
    return await _movements({**live, **({"entry_date": {"$lte": until}} if until else {})}, {"lines.coa_id": {"$in": list(coa_ids)}},
                            {"date": "$entry_date"})


async def _account_kinds() -> dict[str, str]:
    """{akun GL: jenis} dari Pemetaan Akun, untuk akun kas yang belum terdaftar sebagai rekening."""
    from core.exceptions import AuroraException
    from services import gl_mapping
    try:
        mapping = await gl_mapping.get_mapping()
    except AuroraException:      # belum dipetakan → jenis ditebak dari nama akun
        return {}
    out: dict[str, str] = {}
    for logical, kind in (("bank_default", "bank"), ("cash_on_hand", "cash"), ("petty_cash", "petty_cash")):
        for key, val in mapping.items():
            if key == logical or key.startswith(f"{logical}."):
                out.update(dict.fromkeys([v for v in (val.values() if isinstance(val, dict) else [val]) if v], kind))
    return out


async def cash_rows() -> list[dict]:
    """Baris saldo kas & bank seluruh Group: `{"key", "coa_id", "gl_code", "gl_name", "name", "type", "bank_account_id",
    "outlet_id", "active", "split", "balance_sen"}`. `bank_account_id` None = akun kas yang belum didaftarkan sebagai
    rekening; `split` = baris satu toko dari akun yang dipakai banyak toko."""
    db = get_db()
    coa_ids = await _cash_coa_ids()
    coas = {c["id"]: c async for c in db.chart_of_accounts.find({"id": {"$in": coa_ids}},
                                                                {"_id": 0, "id": 1, "code": 1, "name": 1})}
    accounts: dict[str, dict] = {}
    async for a in db.bank_accounts.find({"deleted_at": None, "gl_account_id": {"$in": coa_ids}}, {"_id": 0}).sort("code", 1):
        if a["gl_account_id"] not in accounts or accounts[a["gl_account_id"]].get("active") is False:
            accounts[a["gl_account_id"]] = a
    kinds, balances = await _account_kinds(), {}
    for m in await _movements({}, {"lines.coa_id": {"$in": coa_ids}}, {}):
        per = balances.setdefault(m["coa"], {})
        per[m["outlet"]] = per.get(m["outlet"], 0) + m["dr"] - m["cr"]
    out = []
    for cid in coa_ids:
        coa, acc, per = coas.get(cid) or {}, accounts.get(cid), balances.get(cid) or {}
        kind = (acc or {}).get("type") or ("bank" if acc else None) or kinds.get(cid) or (
            "bank" if "bank" in (coa.get("name") or "").lower() else "cash")
        base = {"coa_id": cid, "gl_code": coa.get("code"), "gl_name": coa.get("name"), "type": kind,
                "name": (acc or {}).get("name") or coa.get("name") or cid, "bank_account_id": (acc or {}).get("id"),
                "active": (acc or {}).get("active") is not False}
        home = (acc or {}).get("outlet_id")
        base["split"] = kind in _SPLIT and not home
        if base["split"]:
            parts = [(o, sen) for o, sen in per.items() if sen]
        else:
            parts = [(home, sum(per.values()))]
        if not parts and acc:
            parts = [(None, 0)]
        out += [{**base, "key": f"{cid}:{o or 'pusat'}", "outlet_id": o, "balance_sen": sen} for o, sen in parts
                if sen or (acc and base["active"])]
    return sorted(out, key=lambda r: (r["gl_code"] or "", r["outlet_id"] or ""))


async def refresh_screens() -> None:
    """Panggil SESUDAH commit dokumen yang memindahkan uang toko (setoran, voucher, penjualan disahkan, jurnal manual, pembalik):
    saldo dan peringatan uang tertahan di layar langsung ikut berubah, tidak menunggu simpanannya habis (M-006)."""
    from core.tx import tx_active
    from services.cache_service import cache_invalidate
    if tx_active():      # belum commit: pemanggil di luar transaksi yang memanggilnya lagi
        return
    for prefix in ("held_money", "cash_position", "cash_projection", "owner_digest_payload"):
        await cache_invalidate(prefix)


async def _balance_at(row: dict, on: str) -> int:
    """Saldo pembukuan satu baris pada akhir tanggal `on` — selisih dengan bank dibandingkan pada tanggal yang sama."""
    rows = await _movements({"entry_date": {"$lte": on}}, {"lines.coa_id": row["coa_id"]}, {})
    return sum(m["dr"] - m["cr"] for m in rows if not row["split"] or m["outlet"] == row["outlet_id"])


async def bank_comparison(rows: list[dict], typed: list[dict]) -> dict[str, dict]:
    """{key baris: `{"balance", "date", "source", "gl_balance", "difference"}`} — saldo menurut bank di samping pembukuan.
    Sumber: saldo akhir mutasi bank terakhir yang diunggah; tanpa itu, saldo yang diketik di akun yang terhubung (`typed` =
    `cash_accounts`). `difference` = pembukuan − bank pada tanggal saldo bank itu."""
    from core.clock import local_date_of
    from services._bank_recon.session import latest_statement_balances
    statements = await latest_statement_balances([r["bank_account_id"] for r in rows if r["bank_account_id"]])
    out: dict[str, dict] = {}
    for r in rows:
        if st := statements.get(r["bank_account_id"]):
            sen, on, source = st["balance_sen"], st["date"], "statement"
        else:
            mine = [t for t in typed if t.get("linked_coa_id") == r["coa_id"]
                    and (not r["split"] or t.get("outlet_id") == r["outlet_id"])]
            if not mine:
                continue
            days = [d.isoformat() for t in mine if (d := local_date_of(t.get("last_updated_at")))]
            sen, on, source = sum(read_cents(t, "current_balance") for t in mine), min(days, default=None), "manual"
        book = await _balance_at(r, on) if on else r["balance_sen"]
        out[r["key"]] = {"balance": cents_to_float(sen), "date": on, "source": source, "gl_balance": cents_to_float(book),
                         "difference": cents_to_float(book - sen)}
    return out


def bank_summary(rows: list[dict], banks: dict[str, dict]) -> dict:
    """Pembanding bank dalam satu kalimat (`text`) untuk beranda pemilik, digest, dan briefing: `{"balance", "date", "differs",
    "missing", "text"}`. `date` = saldo bank yang paling lama; `missing` = rekening yang saldo banknya belum ada.
    Kas di tangan dan kas kecil tidak ikut: angkanya ketikan, bukan dari bank."""
    found = [(r["name"], banks[r["key"]]) for r in rows if r["key"] in banks and r["type"] not in _SPLIT]
    missing = sum(r["type"] not in _SPLIT and r["key"] not in banks for r in rows)
    if not found:
        return {"balance": None, "date": None, "differs": 0, "missing": missing, "text": "Belum ada saldo dari bank untuk dibandingkan."}
    total, day = sum(to_cents(b["balance"]) for _, b in found), min((b["date"] for _, b in found if b["date"]), default=None)
    off = sorted(((n, b["difference"]) for n, b in found if b["difference"]), key=lambda x: -abs(x[1]))
    more = f", dan {len(off) - 3} rekening lain" if len(off) > 3 else ""
    text = f"Menurut bank {rp(cents_to_float(total))}{f' per {date_label(day)}' if day else ''}. " + (
        "Selisih dengan pembukuan: " + ", ".join(f"{rp(d)} di {n}" for n, d in off[:3]) + more + "." if off
        else "Sama dengan pembukuan.")
    return {"balance": cents_to_float(total), "date": day, "differs": len(off), "missing": missing,
            "text": text + (f" {missing} rekening belum punya saldo dari bank." if missing else "")}


def unlinked_accounts(rows: list[dict], typed: list[dict]) -> list[dict]:
    """Akun yang saldonya diketik tetapi belum dihubungkan ke akun kas/bank di pembukuan: ditampilkan, tidak dijumlahkan."""
    known: set[Any] = {r["coa_id"] for r in rows}
    return [t for t in typed if t.get("linked_coa_id") not in known]
