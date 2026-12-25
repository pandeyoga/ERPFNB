"""seed_ledger_demo.py — transaksi demo lewat fungsi produsen asli (L-53 / B-18 / E-73, audit data 2026-12-12).

Menggantikan seed transaksi lama yang menulis langsung ke DB (`seed_phase7b_demo`: daily sales + JE HPP manual tanpa
mutasi + GR tanpa JE/AP; bagian keuangan `seed_transactions`; `seed_inventory_opening`; `backfill_ap_opening`; AP ledger
& payroll `seed_missing_demo`). Semua dokumen dibuat lewat service yang sama dengan UI, sehingga buku demo seimbang dan
subledger = GL (AR/AP/persediaan) — dibuktikan `services/data_invariants.run_invariants()` di `tests/test_p2_seed_demo.py`.

Alur per toko:
  1. PO → kirim → GR (procurement_service): persediaan + AP + jurnal; lead time vendor bervariasi (scorecard vendor).
  2. Transfer antar-toko (inventory_service create → send → receive).
  3. Daily Sales per hari: draft → submit → validate oleh Finance (jurnal penjualan per metode bayar).
  4. Petty cash: isi ulang (disetujui Finance) + pembelian kecil (jurnal biaya).
  5. Payroll bulan lalu: dibuat HR Officer → disetujui HR Manager → diposting (jurnal gaji).
  6. Stok opname hari ini: pemakaian bahan → HPP (metode periodik; produsen opname tidak menerima tanggal mundur,
     jadi HPP demo diakui di periode berjalan).

Run (setelah `seed.seed_demo`): cd backend && python3 -m seed.seed_ledger_demo [--days 60]
"""
from __future__ import annotations

import argparse
import asyncio
import random
import sys
from datetime import date, timedelta
from pathlib import Path

from dotenv import load_dotenv

ROOT_DIR = Path(__file__).parent.parent
sys.path.insert(0, str(ROOT_DIR))
load_dotenv(ROOT_DIR / ".env")

from core.db import close_db, get_db, init_db  # noqa: E402

_COST = {"kg": 60_000, "liter": 25_000, "pack": 35_000, "btl": 15_000, "pcs": 8_000}
_PAY_MIX = (("CASH", 0.40), ("QRIS", 0.30), ("BCA-TRF", 0.20), ("CARD", 0.10))


async def _actors() -> dict:
    from core.security import load_active_user
    db = get_db()
    out = {}
    for key, email in (("admin", "admin@fnbgroup.id"), ("finance", "finance@fnbgroup.id"),
                       ("hr_officer", "hr.officer@fnbgroup.id"), ("hr_manager", "hr.manager@fnbgroup.id")):
        u = await db.users.find_one({"email": email, "deleted_at": None}, {"id": 1})
        out[key] = await load_active_user(u["id"]) if u else None
    if not out["admin"]:
        raise SystemExit("Pengguna demo belum ada — jalankan seed.seed_demo dulu.")
    for key in ("finance", "hr_manager"):           # SoD: penyetuju ≠ pembuat
        out[key] = out[key] or out["admin"]
    out["hr_officer"] = out["hr_officer"] or out["finance"]
    return out


async def _store_person(outlet_id: str, fallback: dict) -> dict:
    """Orang toko itu sendiri (penghitung opname, penerima kiriman)."""
    from core.security import load_active_user
    u = await get_db().users.find_one({"outlet_ids": outlet_id, "default_portal": "outlet", "deleted_at": None}, {"id": 1})
    return await load_active_user(u["id"]) if u else fallback


async def _purchases(rnd, outlets, vendors, items, days: int, user: dict, today: date) -> int:
    from services import procurement_service as ps
    n = 0
    profiles = [(v, [3, 5, 7, 2, 4, 6][i % 6], [0.95, 0.85, 0.7, 0.6, 0.9, 0.8][i % 6]) for i, v in enumerate(vendors)]
    for o in outlets:
        for d in range(days, 0, -4):
            vendor, lead, on_time = rnd.choice(profiles)
            order = today - timedelta(days=d)
            recv = order + timedelta(days=lead if rnd.random() < on_time else lead + rnd.randint(1, 4))
            if recv > today:
                continue
            taxed = vendor.get("name", "").startswith("PT ")
            lines = [{"item_id": it["id"], "item_name": it["name"], "unit": it.get("unit_default", "pcs"),
                      "qty": rnd.randint(10, 40),
                      "unit_cost": round(_COST.get(it.get("unit_default"), 10_000) * rnd.uniform(0.9, 1.1), -2),
                      "tax_rate": 0.11 if taxed else 0}
                     for it in rnd.sample(items, k=min(3, len(items)))]
            po = await ps.create_po({"vendor_id": vendor["id"], "outlet_id": o["id"], "lines": lines,
                                     "order_date": order.isoformat(),
                                     "expected_delivery_date": (order + timedelta(days=lead)).isoformat()}, user=user)
            await ps.send_po(po["id"], user=user)
            await ps.post_gr({"po_id": po["id"], "vendor_id": vendor["id"], "outlet_id": o["id"],
                              "receive_date": recv.isoformat(), "invoice_no": f"DEMO-{o['code']}-{order:%m%d}-{n}",
                              "invoice_date": recv.isoformat(),
                              "lines": [{"po_line_index": i, "item_id": ln["item_id"],
                                         "qty_received": ln["qty"] if rnd.random() > 0.15 else ln["qty"] - 1}
                                        for i, ln in enumerate(lines)]}, user=user)
            n += 1
    return n


async def _transfers(rnd, outlets, user: dict, other: dict) -> int:
    from services import inventory_service as inv
    from services._inventory.valuation import stock_rows
    n = 0
    for src, dst in zip(outlets, outlets[1:3]):
        rows = [r for r in await stock_rows(outlet_id=src["id"]) if float(r.get("qty") or 0) >= 4]
        if not rows:
            continue
        lines = [{"item_id": r["item_id"], "qty": int(float(r["qty"]) // 4), "unit": r.get("unit")}
                 for r in rnd.sample(rows, k=min(2, len(rows)))]
        t = await inv.create_transfer({"from_outlet_id": src["id"], "to_outlet_id": dst["id"], "lines": lines,
                                       "notes": "Demo transfer bahan"}, user=user)
        await inv.send_transfer(t["id"], user=user)
        await inv.receive_transfer(t["id"], user=await _store_person(dst["id"], other))   # M-196: diterima toko tujuan
        n += 1
    return n


async def _daily_sales(rnd, outlets, pms: dict, days: int, maker: dict, checker: dict, today: date) -> int:
    from services import outlet_service as os_
    n = 0
    for o in outlets:
        base = rnd.choice([6_500_000, 8_000_000, 9_500_000, 12_000_000])
        for d in range(days, 0, -1):          # sampai kemarin: hari ini masih berjalan
            day = today - timedelta(days=d)
            gross = round(base * (1.4 if day.weekday() in (4, 5) else 1.0) * rnd.uniform(0.75, 1.25), -3)
            food, bev = round(gross * 0.55, -3), round(gross * 0.30, -3)
            buckets = [{"bucket": "food", "amount": food}, {"bucket": "beverage", "amount": bev},
                       {"bucket": "other", "amount": gross - food - bev}]
            sc = round(gross * 0.05, -2)
            total, pays = gross + sc, []
            for code, share in _PAY_MIX[:-1]:
                pays.append({"payment_method_id": pms[code], "amount": round(total * share, -2)})
            pays.append({"payment_method_id": pms[_PAY_MIX[-1][0]], "amount": total - sum(p["amount"] for p in pays)})
            ds = await os_.upsert_daily_sales_draft({
                "outlet_id": o["id"], "sales_date": day.isoformat(), "transaction_count": rnd.randint(50, 220),
                "revenue_buckets": buckets, "payment_breakdown": pays, "service_charge": sc, "tax_amount": 0,
                "channels": [{"channel": "Dine-in", "amount": round(gross * 0.7, -3)},
                             {"channel": "Take-Away", "amount": gross - round(gross * 0.7, -3)}]}, user=maker)
            await os_.submit_daily_sales(ds["id"], user=maker)
            await os_.validate_daily_sales(ds["id"], user=checker)
            n += 1
    return n


_PETTY_ITEMS = ({"description": "Es batu", "category_id": "bahan"}, {"description": "Gas elpiji", "category_id": "bahan"},
                {"description": "Sabun cuci", "category_id": "kebersihan"}, {"description": "Plastik", "category_id": "lainnya"})


async def _petty_cash(rnd, outlets, days: int, maker: dict, checker: dict, today: date) -> int:
    from services import outlet_service as os_
    n = 0
    for o in outlets:
        start = (today - timedelta(days=days)).isoformat()
        top = await os_.add_petty_cash({"outlet_id": o["id"], "type": "replenish", "amount": 2_000_000,
                                        "txn_date": start, "description": "Isi ulang kas kecil"}, user=maker)
        await os_.approve_petty_cash(top["id"], user=checker)
        for d in range(days - 1, 0, -7):
            await os_.add_petty_cash({"outlet_id": o["id"], "type": "purchase", "txn_date": (today - timedelta(days=d)).isoformat(),
                                      "amount": round(rnd.uniform(50_000, 250_000), -3), **rnd.choice(_PETTY_ITEMS)},
                                     user=maker)
            n += 1
    return n


async def _payroll(outlets, users: dict, today: date) -> int:
    from services._hr_payroll import cycle
    first = today.replace(day=1)
    period = (first - timedelta(days=1)).strftime("%Y-%m")
    n = 0
    for o in outlets:
        if not await get_db().employees.count_documents({"outlet_id": o["id"], "deleted_at": None}):
            continue
        p = await cycle.create_payroll({"period": period, "outlet_id": o["id"]}, user=users["hr_officer"])
        # data demo: service charge bulan itu dihitung terpisah (seed_hr_demo), sengaja tidak ikut payroll ini
        await cycle.approve_payroll(p["id"], user=users["hr_manager"], confirm_unposted_variable=True)
        await cycle.post_payroll(p["id"], user=users["admin"], confirm_unposted_variable=True)
        n += 1
    return n


async def _opname(rnd, outlets, other: dict, approver: dict) -> int:
    """Pemakaian bahan = selisih opname (60–80 % stok terpakai) → Dr HPP / Cr Persediaan; di atas batas disahkan `approver`."""
    from services import inventory_service as inv
    from services._inventory.opname_approval import approve_opname
    n = 0
    for o in outlets:
        user = await _store_person(o["id"], other)
        s = await inv.start_opname({"outlet_id": o["id"], "notes": "Opname demo"}, user=user)
        if not s["lines"]:
            continue
        await inv.update_opname_lines(s["id"], [
            {"item_id": ln["item_id"], "counted_qty": round(float(ln["system_qty"]) * rnd.uniform(0.2, 0.4), 1)}
            for ln in s["lines"]], user=user)
        res = await inv.submit_opname(s["id"], user=user, confirmed_item_ids=[ln["item_id"] for ln in s["lines"]])
        if res["status"] == "awaiting_approval":
            await approve_opname(s["id"], user=approver)
        n += 1
    return n


async def run(*, days: int = 60, seed: int = 53) -> dict:
    """Isi transaksi demo lewat produsen. Mengembalikan jumlah dokumen per jenis."""
    from core.clock import today_local
    from services import gl_mapping
    db = get_db()
    await gl_mapping.ensure_default_accounts()      # sama dengan startup server & installer produksi (ar_receivable, …)
    gl_mapping.invalidate_cache()
    rnd = random.Random(seed)
    today = today_local()
    users = await _actors()
    outlets = await db.outlets.find({"deleted_at": None}).sort("code", 1).to_list(50)
    vendors = await db.vendors.find({"deleted_at": None}).sort("code", 1).to_list(50)
    items = await db.items.find({"deleted_at": None}).sort("code", 1).to_list(50)
    pms = {p["code"]: p["id"] async for p in db.payment_methods.find({"deleted_at": None}, {"code": 1, "id": 1})}
    if not (outlets and vendors and items) or any(c not in pms for c, _ in _PAY_MIX):
        raise SystemExit("Master data belum lengkap — jalankan seed.seed_demo dulu.")
    admin, finance = users["admin"], users["finance"]
    out = {"goods_receipts": await _purchases(rnd, outlets, vendors, items, days, admin, today)}
    out["transfers"] = await _transfers(rnd, outlets, admin, finance)
    out["daily_sales"] = await _daily_sales(rnd, outlets, pms, days, admin, finance, today)
    out["petty_cash"] = await _petty_cash(rnd, outlets, days, admin, finance, today)
    out["payroll_cycles"] = await _payroll(outlets, users, today)
    out["opname_sessions"] = await _opname(rnd, outlets, finance, admin)
    return out


async def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--days", type=int, default=60)
    args, _ = ap.parse_known_args()   # dipanggil juga dari seed_master (argv milik seed_master)
    await init_db()
    try:
        res = await run(days=args.days)
        for k, v in res.items():
            print(f"  ✓ {k:<16}: {v}")
    finally:
        await close_db()


if __name__ == "__main__":
    asyncio.run(main())
