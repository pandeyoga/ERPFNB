"""
seed_transactions.py — demo order KDO/BDO/FDO per toko (purchase_requests `source` kdo/bdo/fdo).

L-53 / B-18 (audit data 2026-12-12): bagian keuangan lama dihapus — daily sales `validated` tanpa jurnal, petty cash,
transfer & mutasi stok yang ditulis langsung (persediaan tidak sama dengan GL). Semuanya kini dibuat lewat produsen asli
di `seed/seed_ledger_demo.py`. Yang tersisa hanya order KDO/BDO/FDO (tanpa efek buku besar); status `converted` tanpa PO
tidak lagi dibuat.

Run: cd backend && python3 -m seed.seed_transactions
"""
_REPO_ROOT = str(__import__("pathlib").Path(__file__).resolve().parents[2])  # root repo
import asyncio
import random
import uuid
from datetime import datetime, timedelta, timezone

# Load .env if present
try:
    from dotenv import load_dotenv
    load_dotenv((_REPO_ROOT + "/backend/.env"))
except Exception:
    pass

from core.db import init_db, close_db, get_db


def uid() -> str:
    return str(uuid.uuid4())


def doc(d: dict) -> dict:
    now = datetime.now(timezone.utc).isoformat()
    return {
        "id": uid(),
        "created_at": now,
        "updated_at": now,
        "created_by": None,
        "updated_by": None,
        "deleted_at": None,
        **d,
    }


def days_ago(n: int) -> datetime:
    return datetime.now(timezone.utc) - timedelta(days=n)


def jakiso(dt: datetime) -> str:
    return dt.strftime("%Y-%m-%d")


async def seed_transactions():
    await init_db()
    db = get_db()

    outlets = await db.outlets.find({"deleted_at": None}).to_list(100)
    items = await db.items.find({"deleted_at": None}).to_list(100)
    users = await db.users.find({"deleted_at": None}).to_list(100)
    if not outlets:
        print("ERROR: No outlets found. Run seed_demo.py first.")
        await close_db()
        return
    item_ids = [i["id"] for i in items[:10]]  # use first 10 items

    # ── KDO / BDO / FDO orders per outlet ────────────────────────────────────
    # Disimpan seperti yang ditulis layanan KDO (kdo_bdo_service.create → procurement_service.create_pr):
    # purchase_requests dengan `source` kdo/bdo/fdo. Dulu ke `kdo_bdo_orders` (koleksi lama yang tidak dibaca
    # layar KDO, sehingga laporan & dataset AI hanya melihat data demo — audit B2).
    print("Seeding KDO/BDO/FDO orders (purchase_requests, source=kdo/bdo/fdo)…")
    # Idempotent: hapus order demo dari run sebelumnya (nomor PR-SEED-<KIND>-…), order buatan pengguna tidak disentuh.
    await db.purchase_requests.delete_many({"source": {"$in": ["kdo", "bdo", "fdo"]},
                                            "doc_no": {"$regex": "^PR-SEED-(KDO|BDO|FDO)-"}})
    kdo_count = 0
    kdo_docs = []
    statuses = ["draft", "submitted", "approved", "approved", "rejected"]   # L-53: tanpa "converted" tanpa PO
    item_by_id = {i["id"]: i for i in items}
    admin_user = next((u for u in users if "*" in (u.get("outlet_ids") or [])), None)
    for outlet in outlets:
        oid = outlet["id"]
        requester = next((u for u in users if oid in (u.get("outlet_ids") or [])), admin_user)
        requester_id = requester["id"] if requester else None
        for i in range(6):
            day = random.randint(0, 45)
            dt = days_ago(day)
            status = random.choice(statuses)
            lines = []
            for item_id in random.sample(item_ids or [uid()], min(3, len(item_ids or [uid()]))):
                qty = random.randint(2, 20)
                price = float(random.randint(15_000, 120_000))
                item = item_by_id.get(item_id, {})
                lines.append({
                    "item_id": item_id,
                    "name": item.get("name") or "Item",
                    "qty": qty,
                    "unit": item.get("unit_default") or "pcs",
                    "unit_cost": price,
                    "est_cost": price,
                    "note": None,
                })
            kind = random.choice(["kdo", "bdo", "fdo"])
            doc_no = f"PR-SEED-{kind.upper()}-{outlet.get('code') or oid[:8]}-{dt.strftime('%y%m%d')}-{i+1:02d}"
            approved = status == "approved"
            kdo_docs.append(doc({
                "doc_no": doc_no,
                "requester_user_id": requester_id,
                "outlet_id": oid,
                "brand_id": outlet.get("brand_id"),
                "request_date": jakiso(dt),
                "needed_by": jakiso(dt + timedelta(days=1)),
                "source": kind,
                "lines": lines,
                "notes": None,
                "status": status,
                "approval_chain": [],
                "submitted_at": None if status == "draft" else dt.isoformat(),
                "approved_at": dt.isoformat() if approved else None,
                "converted_to_po_ids": [],
                "created_by": requester_id,
            }))
            kdo_count += 1

    if kdo_docs:
        await db.purchase_requests.insert_many(kdo_docs)
    print(f"  → {kdo_count} KDO/BDO/FDO orders seeded.")
    await close_db()


main = seed_transactions   # seed_master memanggil `main()`


if __name__ == "__main__":
    asyncio.run(seed_transactions())
