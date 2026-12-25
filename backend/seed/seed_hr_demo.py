"""seed_hr_demo.py — HR demo data the core seeds previously skipped.

Fills two collections so HR Home KPIs + pages render REAL data:
  • employee_advances  (kasbon)        → /hr/advances, HR Home "Open Advances"
  • service_charge_periods             → /hr/service-charge, HR Home "service charge pending"

Design notes (follows ENGINEERING_GUARDRAILS canonical paths):
  • Advances are produced via the REAL services/_hr/advances flow (create → submit → approve =
    disburse + JE → installment paid + JE; L-53). Mix of statuses so the dashboard, approval
    queue, and outstanding calc all have data.
  • Service charge is produced via the REAL calculate_service_charge() service (not a
    hand-rolled doc) so allocations/policy stay correct. It reads validated
    daily_sales.service_charge — we defensively backfill that field if missing.

Idempotent. Run: cd backend && python3 -m seed.seed_hr_demo
"""
_REPO_ROOT = str(__import__("pathlib").Path(__file__).resolve().parents[2])  # root repo
import asyncio
import random
from datetime import datetime, timezone

try:
    from dotenv import load_dotenv
    load_dotenv((_REPO_ROOT + "/backend/.env"))
except Exception:
    pass

from core.db import init_db, close_db, get_db
from core.money import HALF_UP, apply_rate, dual, read_cents, round_to_unit, to_cents
from services.hr_constants import _period_now


def _months_ago_date(n: int, day: int = 5) -> str:
    today = datetime.now(timezone.utc)
    y, m = today.year, today.month - n
    while m < 1:
        m += 12
        y -= 1
    return f"{y:04d}-{m:02d}-{day:02d}"


# Status mix → how many of each to create (order independent)
ADVANCE_PLAN = (
    ["repaying"] * 6 + ["awaiting_approval"] * 3 + ["draft"] * 2 + ["settled"] * 1
)


async def _demo_users(db) -> dict:
    """Pelaku demo: HR Officer (maker), HR Manager (checker), manajer keuangan (payer)."""
    from core.security import load_active_user
    users = {}
    for key, email in (("maker", "hr.officer@fnbgroup.id"), ("checker", "hr.manager@fnbgroup.id"),
                       ("payer", "finance@fnbgroup.id")):
        u = await db.users.find_one({"email": email, "deleted_at": None}, {"id": 1})
        users[key] = await load_active_user(u["id"]) if u else None
    return users


async def seed_advances(db) -> int:
    """Kasbon lewat produsen asli (L-53 / B-18, audit data 2026-12-12): dibuat HR Officer → diajukan → disetujui HR
    Manager → dicairkan staf keuangan (jurnal; M-357) → cicilan lunas lewat `mark_advance_installment_paid` (jurnal). Dulu dokumen
    `repaying`/`settled` ditulis langsung tanpa jurnal pencairan/pelunasan. Idempoten: dilewati bila kasbon sudah ada
    (seed ulang = `seed_reset.sh`, DB dikosongkan dulu)."""
    from services._hr import advance_payout, advances as adv

    print("Seeding Employee Advances (kasbon)…")
    if await db.employee_advances.count_documents({}):
        print("  ! Kasbon sudah ada — dilewati.")
        return 0
    employees = await db.employees.find({"deleted_at": None, "status": "active"}).to_list(300)
    users = await _demo_users(db)
    bank = await db.bank_accounts.find_one({"code": "BCA-MAIN", "deleted_at": None}, {"id": 1})
    if not employees or not bank or not all(users.values()):
        print("  ! Karyawan / pengguna / rekening demo belum ada — run seed_demo first. Skipping advances.")
        return 0
    random.shuffle(employees)

    count = 0
    for i, status in enumerate(ADVANCE_PLAN):
        if i >= len(employees):
            break
        emp = employees[i]
        terms = random.choice([2, 3, 4, 6])
        # advance_date: older for repaying/settled so installments are due/paid.
        months_back = {"repaying": 2, "settled": 8, "awaiting_approval": 0, "draft": 0}[status]
        a = await adv.create_advance({
            "employee_id": emp["id"], "terms_months": terms, "advance_date": _months_ago_date(months_back),
            "principal": float(random.choice([1_000_000, 1_500_000, 2_000_000, 3_000_000])),   # ≤ gaji pokok demo
            "reason": random.choice(["Biaya pengobatan keluarga", "Renovasi rumah", "Biaya sekolah anak",
                                     "Keperluan mendesak", "Modal usaha sampingan"])}, user=users["maker"])
        if status != "draft":
            await adv.submit_advance_for_approval(a["id"], user=users["maker"])
        if status in ("repaying", "settled"):
            await adv.approve_advance(a["id"], user=users["checker"])
            # kasbon demo dari bulan lampau: disetujui pada hari dibayarnya (tanggal bayar tidak boleh mendahului persetujuan)
            paid_on = _months_ago_date(months_back)
            await db.employee_advances.update_one({"id": a["id"]}, {"$set": {"approved_at": f"{paid_on}T05:00:00+00:00"}})
            await advance_payout.disburse_advance(
                a["id"], {"bank_account_id": bank["id"], "payment_date": paid_on,
                          "low_funds_reason": "Data demo"}, user=users["payer"])
            # repaying: 1..(terms-1) cicilan lunas → sisa outstanding realistis; settled: semua lunas
            paid_n = terms if status == "settled" else random.randint(1, max(1, terms - 1))
            for line in (await adv.get_advance(a["id"]))["schedule"][:paid_n]:
                await adv.mark_advance_installment_paid(a["id"], line["period"], user=users["checker"])
        count += 1

    print(f"  → {count} advances seeded "
          f"(repaying/awaiting_approval/draft/settled).")
    return count


async def backfill_daily_sales_service_charge(db) -> int:
    """Defensive: ensure validated daily_sales carry a service_charge (5% of revenue)
    so the canonical calculate_service_charge has something to distribute.

    P4 / G19 (ADR-0015): SC kosong dibaca dari `service_charge_sen` (`$in [None, 0]` juga cocok untuk field yang tidak
    ada). Dokumen lama yang belum di-backfill (tanpa `_sen`) diputuskan dari nilainya lewat `read_cents` — SC lama ≠ 0
    tidak ditimpa (sama dengan filter cermin dulu)."""
    updated = 0
    q = {"deleted_at": None, "status": "validated", "service_charge_sen": {"$in": [None, 0]}}
    async for ds in db.daily_sales.find(q, {"id": 1, "grand_total": 1, "grand_total_sen": 1, "total_revenue": 1,
                                            "service_charge": 1, "service_charge_sen": 1}):
        if read_cents(ds, "service_charge"):
            continue
        base_c = read_cents(ds, "grand_total") or to_cents(ds.get("total_revenue") or 0, rounding=HALF_UP)
        if base_c <= 0:
            continue
        sc_c = round_to_unit(apply_rate(base_c, "0.05"))   # 5%, dibulatkan ke rupiah penuh (ADR-0012 F3)
        await db.daily_sales.update_one({"id": ds["id"]}, {"$set": dual("service_charge", sc_c)})
        updated += 1
    if updated:
        print(f"  → backfilled service_charge on {updated} validated daily_sales.")
    return updated


async def seed_service_charge(db) -> int:
    """Lewat produsennya (M-362, M-364): hari kerja diisi & dikirim, HR menghitung, keuangan menyetujui sebagian."""
    from services._hr import service_charge as sc_mod, workdays

    print("Seeding Service Charge periods (calculated from validated daily_sales)…")
    await backfill_daily_sales_service_charge(db)
    # Clear prior demo SC for current period to stay idempotent.
    period = _period_now()
    await db.service_charge_periods.delete_many({"period": period})

    await db.service_charge_workdays.delete_many({"period": period})
    users = await _demo_users(db)
    if not all(users.values()):
        print("  ! Pengguna demo belum ada — run seed_demo first. Skipping service charge.")
        return 0
    outlets = await db.outlets.find({"deleted_at": None}).to_list(100)
    count = 0
    for o in outlets:
        try:
            rows = (await workdays.get_sheet(period, o["id"]))["rows"]
            if rows:
                await workdays.save_sheet(period, o["id"], [
                    {"employee_id": r["employee_id"], "days": min(random.randint(18, 26), r["max_days"])} for r in rows],
                    submit=True, user=users["maker"], by_hr=False)
            res = await sc_mod.calculate_service_charge({"period": period, "outlet_id": o["id"]}, user=users["maker"])
            # Approve roughly half so the demo shows both "calculated" and "approved".
            if random.random() < 0.5 and not res["approve_blocked"]:
                await sc_mod.approve_service_charge(res["id"], user=users["payer"])
            count += 1
        except Exception as e:  # noqa: BLE001
            print(f"  ! {o.get('code')}: {e}")
    print(f"  → {count} service charge periods for {period}.")
    return count


async def main():
    await init_db()
    db = get_db()
    print("=" * 60)
    print("HR DEMO SEED — advances + service charge")
    print("=" * 60)
    await seed_advances(db)
    await seed_service_charge(db)
    print("\nHR demo seed complete.")
    await close_db()


if __name__ == "__main__":
    asyncio.run(main())
