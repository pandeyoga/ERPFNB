"""Seed demo lama (era company profile) — sekarang hanya sisa yang masih dipakai.

Dipakai: `seed_fixed_assets` dan `seed_reservations`, diimpor oleh `seed/seed_finish_extras.py`
(langkah 17 `scripts/seed_reset.sh`).

Dihapus (audit skema data 2026-12-11 §1A): fungsi yang menulis koleksi yang tidak pernah dibaca aplikasi —
`company_profile`, `cms_pages`, `cms_articles`, `cms_careers`, `ap_invoices`, `loyalty_users`.

Juga dihapus: `seed_finance_journals`, `seed_procurement_cycle`, `seed_hr_data` — mengosongkan koleksi inti
(`journal_entries`, `purchase_*`, `goods_receipts`, `employee_advances`) lalu menulis skema lama (`items`/`number`/`date`,
`journal_lines` terpisah). Data demo transaksi dibuat oleh `seed/seed_production.py` & `seed/seed_transactions.py`.
"""
import asyncio
import sys
import uuid
import random
from datetime import datetime, timezone, timedelta, date
from pathlib import Path

from dotenv import load_dotenv

ROOT_DIR = Path(__file__).parent.parent
sys.path.insert(0, str(ROOT_DIR))
load_dotenv(ROOT_DIR / ".env")

from core.db import init_db, get_db, close_db  # noqa: E402


def now_str() -> str:
    return datetime.now(timezone.utc).isoformat()


def date_ago(n: int) -> str:
    return (date.today() - timedelta(days=n)).isoformat()


def uid() -> str:
    return str(uuid.uuid4())


def doc(extra=None):
    base = {"id": uid(), "created_at": now_str(), "updated_at": now_str(),
            "deleted_at": None, "active": True}
    if extra:
        base.update(extra)
    return base


async def seed_reservations(db):
    print("Seeding reservations...")
    outlets = await db["outlets"].find({"active": True}).to_list(None)
    members = await db["customers"].find({"deleted_at": None}, {"_id": 0}).to_list(20)
    if not outlets:
        print("  ⚠ No outlets, skipping reservations")
        return

    reservations = []
    OCCASIONS = ["Birthday", "Anniversary", "Business Dinner", "Gathering", "Date Night", "Family Dinner"]
    TIMES = ["12:00", "13:00", "18:00", "19:00", "19:30", "20:00"]

    for i in range(30):
        outlet = random.choice(outlets)
        days_offset = random.randint(-7, 14)  # past and future
        res_date = (date.today() + timedelta(days=days_offset)).isoformat()
        user = random.choice(members) if members else None
        status = "confirmed" if days_offset > 0 else "completed"

        reservations.append(doc({
            "number": f"RES-{res_date[:7].replace('-','')}-{str(i+1).zfill(3)}",
            "outlet_id": outlet["id"], "outlet_name": outlet.get("name"),
            "customer_name": (user.get("full_name") or user.get("name")) if user else f"Tamu {i+1}",
            "customer_phone": user.get("phone") if user else f"0812{random.randint(10000000,99999999)}",
            "customer_email": user.get("email") if user else None,
            "member_id": user.get("id") if user else None,
            "reservation_date": res_date, "reservation_time": random.choice(TIMES),
            "pax": random.randint(2, 12),
            "deposit_amount": 0, "deposit_status": "none",
            "occasion": random.choice(OCCASIONS),
            "notes": random.choice(["Tolong siapkan kue ulang tahun", "Meja dekat jendela",
                                    "Vegetarian menu needed", "", "No pork please"]),
            "status": status, "table_number": str(random.randint(1, 20)),
        }))

    await db["reservations"].delete_many({})
    await db["reservations"].insert_many(reservations)
    print(f"  → {len(reservations)} reservations")


async def seed_fixed_assets(db):
    print("Seeding fixed assets...")
    outlets = await db["outlets"].find({"active": True}).to_list(None)
    if not outlets:
        print("  ⚠ No outlets, skipping fixed assets")
        return

    ASSET_TYPES = [
        {"name": "Espresso Machine Nuova Simonelli", "category": "Peralatan Dapur", "value": 45_000_000, "life": 10},
        {"name": "Commercial Oven Rational", "category": "Peralatan Dapur", "value": 85_000_000, "life": 10},
        {"name": "POS System Terminal", "category": "Peralatan IT", "value": 8_500_000, "life": 5},
        {"name": "Showcase Refrigerator", "category": "Peralatan Dapur", "value": 22_000_000, "life": 8},
        {"name": "CCTV System (8 kamera)", "category": "Peralatan Keamanan", "value": 15_000_000, "life": 5},
        {"name": "Furniture Set Meja Kursi", "category": "Inventaris", "value": 35_000_000, "life": 8},
        {"name": "AC Split 2PK (4 unit)", "category": "Peralatan Gedung", "value": 28_000_000, "life": 10},
        {"name": "Signage & Branding", "category": "Inventaris", "value": 18_000_000, "life": 5},
        {"name": "Sound System", "category": "Peralatan Hiburan", "value": 12_000_000, "life": 5},
        {"name": "Laptop & Komputer", "category": "Peralatan IT", "value": 16_000_000, "life": 5},
    ]

    assets = []
    for i, outlet in enumerate(outlets):
        asset_types_for_outlet = random.sample(ASSET_TYPES, min(len(ASSET_TYPES), random.randint(4, 8)))
        for at in asset_types_for_outlet:
            acq_date = date_ago(random.randint(180, 1095))  # 6 months to 3 years ago
            acq_value = at["value"]
            useful_life = at["life"]
            dep_per_year = acq_value / useful_life
            dep_per_month = dep_per_year / 12
            months_elapsed = random.randint(6, min(36, useful_life * 12))
            accum_dep = dep_per_month * months_elapsed
            book_value = max(0, acq_value - accum_dep)

            assets.append(doc({
                "asset_number": f"FA-{outlet.get('name', '')[:3].upper()}-{str(len(assets)+1).zfill(4)}",
                "name": f"{at['name']}",
                "category": at["category"],
                "outlet_id": outlet["id"], "outlet_name": outlet.get("name"),
                "acquisition_date": acq_date,
                "acquisition_value": acq_value,
                "useful_life_years": useful_life,
                "depreciation_method": "straight_line",
                "depreciation_per_month": round(dep_per_month),
                "accumulated_depreciation": round(accum_dep),
                "book_value": round(book_value),
                "status": "active" if book_value > 0 else "fully_depreciated",
                "notes": f"Aset {at['category']} untuk {outlet.get('name')}",
                "condition": random.choice(["excellent", "good", "good", "fair"]),
            }))

    await db["fixed_assets"].delete_many({})
    await db["fixed_assets"].insert_many(assets)
    print(f"  → {len(assets)} fixed assets")


async def main():
    """Jalankan langsung hanya untuk tes lokal; jalur resmi: `seed/seed_finish_extras.py`."""
    await init_db()
    db = get_db()
    await seed_reservations(db)
    await seed_fixed_assets(db)
    await close_db()


if __name__ == "__main__":
    asyncio.run(main())
