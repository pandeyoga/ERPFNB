"""Seed demo lama (era company profile) — sekarang hanya sisa yang masih dipakai.

Dipakai: `seed_fixed_assets` dan `seed_reservations`, diimpor oleh `seed/seed_finish_extras.py`
(langkah 17 `scripts/seed_reset.sh`). Aset tetap dibuat lewat `fixed_asset_service.create_asset` (P3: jurnal perolehan).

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
from core.money import dual  # noqa: E402
from services._money.spec import mark  # noqa: E402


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
            **dual("deposit_amount", 0), **mark("reservations"), "deposit_status": "none",
            "occasion": random.choice(OCCASIONS),
            "notes": random.choice(["Tolong siapkan kue ulang tahun", "Meja dekat jendela",
                                    "Vegetarian menu needed", "", "No pork please"]),
            "status": status, "table_number": str(random.randint(1, 20)),
        }))

    await db["reservations"].delete_many({})
    await db["reservations"].insert_many(reservations)
    print(f"  → {len(reservations)} reservations")


# Kategori demo lama → kode kategori aset (`models.fixed_asset.ASSET_CATEGORIES`, akun aset per kategori)
_DEMO_ASSET_CATEGORY = {"Peralatan Dapur": "MACH", "Peralatan IT": "IT", "Peralatan Keamanan": "OTHER",
                        "Inventaris": "FURN", "Peralatan Gedung": "MACH", "Peralatan Hiburan": "OTHER"}
SEED_USER = "seed"


def _prev_period() -> str:
    first = date.today().replace(day=1)
    return (first - timedelta(days=1)).strftime("%Y-%m")


async def seed_fixed_assets(db):
    """Aset tetap demo lewat produsen asli (P3, sisa E-02 / L-01): `fixed_asset_service.create_asset` dengan jurnal
    perolehan (Dr akun aset kategori / Cr laba ditahan = saldo awal demo), lalu penyusutan bulan lalu lewat
    `post_all_depreciation` — dulu `delete_many` + `insert_many` dokumen skema lama TANPA jurnal sehingga register aset
    ≠ buku besar dan akumulasi penyusutan hanya angka karangan. Idempoten: bila aset demo sudah ada, tidak dibuat
    ulang (aset & jurnalnya berstatus legal hold — tidak dihapus)."""
    from core.exceptions import AuroraException
    from services import fixed_asset_service, gl_mapping

    print("Seeding fixed assets...")
    outlets = await db["outlets"].find({"active": True}).to_list(None)
    if not outlets:
        print("  ⚠ No outlets, skipping fixed assets")
        return
    if await db["fixed_assets"].count_documents({"created_by": SEED_USER, "deleted_at": None}):
        print("  → aset demo sudah ada, dilewati")
        return
    try:
        opening_equity = await gl_mapping.resolve("retained_earnings")
    except AuroraException as e:
        print(f"  ⚠ Akun laba ditahan belum dipetakan ({e}) — aset demo tidak dibuat")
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

    created = skipped = 0
    for outlet in outlets:
        for at in random.sample(ASSET_TYPES, min(len(ASSET_TYPES), random.randint(4, 8))):
            payload = {
                "name": at["name"], "category": _DEMO_ASSET_CATEGORY.get(at["category"], "OTHER"),
                "purchase_date": date_ago(random.randint(180, 1095)),  # 6 bulan – 3 tahun lalu
                "purchase_cost": at["value"], "useful_life_years": at["life"], "dep_method": "straight_line",
                "outlet_id": outlet["id"], "location": outlet.get("name"),
                "notes": f"Aset {at['category']} untuk {outlet.get('name')} (saldo awal demo)",
                "acquisition_credit_id": opening_equity,
            }
            try:
                await fixed_asset_service.create_asset(payload, user_id=SEED_USER)
                created += 1
            except AuroraException as e:   # periode ditutup / akun belum dipetakan → lewati, jangan sisipkan mentah
                skipped += 1
                print(f"    ⚠ skip {at['name']} ({outlet.get('name')}): {e}")
    print(f"  → {created} fixed assets (jurnal perolehan), {skipped} dilewati")
    try:
        dep = await fixed_asset_service.post_all_depreciation(_prev_period(), user_id=SEED_USER)
        print(f"  → penyusutan {dep['period']}: {dep['posted']} aset")
    except AuroraException as e:
        print(f"    ⚠ penyusutan demo dilewati: {e}")


async def main():
    """Jalankan langsung hanya untuk tes lokal; jalur resmi: `seed/seed_finish_extras.py`."""
    await init_db()
    db = get_db()
    await seed_reservations(db)
    await seed_fixed_assets(db)
    await close_db()


if __name__ == "__main__":
    asyncio.run(main())
