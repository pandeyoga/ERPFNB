"""
seed_missing_demo.py — Seed 5 koleksi yang masih kosong setelah seed utama
==========================================================================
Koleksi yang di-seed:
  - purchase_requests  (PR-XXXX dari number_series)
  - leave_requests     (cuti karyawan)
  - anomaly_events     (event deteksi anomali)

L-53 / B-18 (audit data 2026-12-12): `ap_ledgers` & `payroll_cycles` tidak lagi ditulis langsung di sini (dulu AP tanpa
jurnal → ditambal `backfill_ap_opening`, payroll "posted" tanpa JE). Keduanya kini dibuat lewat produsen asli
(`post_gr`, `create/approve/post_payroll`) di `seed/seed_ledger_demo.py`. PR tidak lagi berstatus `converted` tanpa PO.

GUARDRAILS yang diikuti:
  - RC-1: Gunakan nama koleksi kanonik (payroll_cycles bukan payroll_runs, ap_ledgers bukan ap_invoices)
  - RC-5: Sync number_series setelah insert dokumen bernomor
  - RC-8: Tanggal dinamis — datetime.now(), bukan literal
  - Idempoten: upsert by natural key

Run: cd backend && python3 -m seed.seed_missing_demo
"""
from __future__ import annotations

import asyncio
import random
import sys
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

from dotenv import load_dotenv

ROOT_DIR = Path(__file__).parent.parent
sys.path.insert(0, str(ROOT_DIR))
load_dotenv(ROOT_DIR / ".env")

from core.db import init_db, get_db, close_db  # noqa: E402

random.seed(99)

TODAY = datetime.now(timezone.utc).date()
PERIOD_NOW = TODAY.strftime("%Y-%m")


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def date_str(days_ago: int = 0) -> str:
    return (TODAY - timedelta(days=days_ago)).isoformat()


def uid() -> str:
    return str(uuid.uuid4())


def base_doc(extra: dict) -> dict:
    now = now_iso()
    return {"id": uid(), "created_at": now, "updated_at": now, "deleted_at": None, **extra}


# ── Nomor sederhana tanpa pakai number_series (agar tidak perlu await di seed) ──
def pr_no(i: int) -> str:
    return f"PR-SEED-{i:04d}"


def lv_no(emp_code: str, i: int) -> str:
    return f"LV-{emp_code}-{i:04d}"


async def seed_purchase_requests(db, outlets, vendors, items, admin_id: str) -> int:
    """Seed purchase_requests — 3-4 per outlet, berbagai status."""
    print("\n[1/3] Seeding purchase_requests…")
    statuses = ["submitted", "submitted", "approved", "approved", "rejected"]   # L-53: tanpa "converted" tanpa PO
    count = 0
    pr_docs = []

    for i, outlet in enumerate(outlets):
        for j in range(4):
            idx = i * 4 + j
            day = random.randint(1, 45)
            req_date = date_str(day)
            status = random.choice(statuses)

            lines = []
            for item in random.sample(items, k=random.randint(2, 4)):
                qty = random.randint(5, 50)
                # Harga estimasi baris PR = `est_cost` (field yang ditulis PRForm & dibaca PR detail/konsolidasi).
                # Dulu `estimated_price` → total estimasi PR demo tampil Rp 0 (UI_UX_AUDIT procurement.7).
                est = float(random.randint(10, 100) * 1_000)
                lines.append({
                    "item_id": item["id"],
                    "item_name": item.get("name", "Item"),
                    "qty": qty,
                    "unit": item.get("unit_default", "pcs"),
                    "est_cost": est,
                    "notes": "",
                })

            pr_docs.append(base_doc({
                "doc_no": pr_no(idx + 1),
                "requester_user_id": admin_id,
                "outlet_id": outlet["id"],
                "brand_id": outlet.get("brand_id"),
                "request_date": req_date,
                "needed_by": date_str(day - 7),
                "source": "manual",
                "lines": lines,
                "notes": f"Kebutuhan operasional {outlet.get('name', 'outlet')}",
                "status": status,
                "approval_chain": [],
                "submitted_at": req_date + "T08:00:00+00:00" if status != "draft" else None,
                "converted_to_po_ids": [],
                "created_by": admin_id,
            }))
            count += 1

    inserted = 0
    for d in pr_docs:
        result = await db.purchase_requests.update_one(
            {"doc_no": d["doc_no"]},
            {"$setOnInsert": d},
            upsert=True,
        )
        if result.upserted_id:
            inserted += 1

    print(f"  ✓ {count} PRs dibuat ({inserted} baru, {count - inserted} sudah ada)")
    return count


async def seed_leave_requests(db, employees, outlets, admin_id: str) -> int:
    """Seed leave_requests — 2-4 per karyawan, berbagai status dan tipe."""
    print("\n[2/3] Seeding leave_requests…")

    leave_types = ["annual", "sick", "personal", "emergency"]
    statuses = ["submitted", "submitted", "approved", "approved", "rejected"]
    count = 0
    lv_docs = []
    k = 0

    for emp in employees:
        emp_id = emp["id"]
        emp_code = emp.get("code") or emp.get("id")[:6].upper()
        outlet_id = emp.get("outlet_id") or (outlets[0]["id"] if outlets else None)

        for j in range(random.randint(1, 3)):
            k += 1
            day_start = random.randint(1, 60)
            days_count = random.randint(1, 5)
            start = date_str(day_start)
            end = (TODAY - timedelta(days=day_start) + timedelta(days=days_count - 1)).isoformat()
            ltype = random.choice(leave_types)
            status = random.choice(statuses)
            period = start[:7]  # YYYY-MM

            lv_docs.append(base_doc({
                "doc_no": lv_no(emp_code, k),
                "employee_id": emp_id,
                "outlet_id": outlet_id,
                "leave_type": ltype,
                "start_date": start,
                "end_date": end,
                "days_count": days_count,
                "reason": {
                    "annual": "Liburan keluarga",
                    "sick": "Demam dan istirahat",
                    "personal": "Keperluan pribadi",
                    "emergency": "Keperluan mendesak",
                }.get(ltype, "Cuti"),
                "status": status,
                "period": period,
                "approved_by": admin_id if status == "approved" else None,
                "approved_at": now_iso() if status == "approved" else None,
                "rejected_by": admin_id if status == "rejected" else None,
                "rejected_at": now_iso() if status == "rejected" else None,
                "rejection_reason": "Tidak sesuai kebutuhan operasional" if status == "rejected" else None,
                "attachment_url": None,
                "created_by": emp_id,
            }))
            count += 1

    inserted = 0
    for d in lv_docs:
        result = await db.leave_requests.update_one(
            {"doc_no": d["doc_no"]},
            {"$setOnInsert": d},
            upsert=True,
        )
        if result.upserted_id:
            inserted += 1

    print(f"  ✓ {count} leave requests dibuat ({inserted} baru)")
    return count


async def seed_anomaly_events(db, outlets, vendors, admin_id: str) -> int:
    """Seed anomaly_events — berbagai tipe anomali realistis."""
    print("\n[3/3] Seeding anomaly_events…")

    anomaly_templates = [
        # sales_deviation
        {
            "type": "sales_deviation",
            "source_type": "daily_sales",
            "severity": "severe",
            "title": "Penjualan turun signifikan",
            "description": "Penjualan harian 42% di bawah rata-rata 30 hari.",
            "details": {"actual": 4_200_000, "expected": 7_250_000, "deviation_pct": -42},
            "recommended_action": "Cek operasional outlet — apakah ada insiden?",
        },
        {
            "type": "sales_deviation",
            "source_type": "daily_sales",
            "severity": "mild",
            "title": "Penjualan naik tidak biasa",
            "description": "Penjualan 35% di atas rata-rata — verifikasi event/promo.",
            "details": {"actual": 18_500_000, "expected": 13_700_000, "deviation_pct": 35},
            "recommended_action": "Konfirmasi ke outlet — pastikan tidak ada input ganda.",
        },
        # vendor_price_spike
        {
            "type": "vendor_price_spike",
            "source_type": "goods_receipt",
            "severity": "severe",
            "title": "Lonjakan harga bahan baku",
            "description": "Harga daging sapi naik 28% dari pembelian terakhir.",
            "details": {"item": "Daging Sapi", "prev_price": 130_000, "curr_price": 166_400, "spike_pct": 28},
            "recommended_action": "Cek harga pasar — negosiasi ulang dengan vendor atau ganti.",
        },
        {
            "type": "vendor_price_spike",
            "source_type": "goods_receipt",
            "severity": "mild",
            "title": "Harga kemasan naik",
            "description": "Harga bahan kemasan naik 15% dari PO terakhir.",
            "details": {"item": "Packaging", "prev_price": 8_500, "curr_price": 9_775, "spike_pct": 15},
            "recommended_action": "Cari supplier alternatif atau negosiasi diskon volume.",
        },
        # vendor_leadtime
        {
            "type": "vendor_leadtime",
            "source_type": "goods_receipt",
            "severity": "mild",
            "title": "Lead time vendor memburuk",
            "description": "Rata-rata lead time naik dari 3 hari ke 8 hari bulan ini.",
            "details": {"vendor": "CV Sejahtera", "prev_lt": 3, "curr_lt": 8, "delta_days": 5},
            "recommended_action": "Hubungi vendor — pastikan kapasitas, pertimbangkan pengganti.",
        },
        # ap_cash_spike
        {
            "type": "ap_cash_spike",
            "source_type": "ap_ledger",
            "severity": "severe",
            "title": "Lonjakan pengeluaran AP tidak biasa",
            "description": "Total AP bulan ini Rp 185jt vs rata-rata 3 bulan Rp 90jt.",
            "details": {"this_month": 185_000_000, "avg_3m": 90_000_000, "spike_pct": 106},
            "recommended_action": "Audit invoice bulan ini — pastikan semua terotorisasi.",
        },
        {
            "type": "ap_cash_spike",
            "source_type": "ap_ledger",
            "severity": "mild",
            "title": "Invoice vendor duplikat terdeteksi",
            "description": "2 invoice dengan nomor INV-2026-0142 dari vendor yang sama.",
            "details": {"invoice_no": "INV-2026-0142", "count": 2},
            "recommended_action": "Hapus satu invoice — konfirmasi ke vendor.",
        },
    ]

    statuses = ["open", "open", "open", "acknowledged", "investigating", "resolved"]
    count = 0
    ev_docs = []

    for i, template in enumerate(anomaly_templates):
        for outlet in random.sample(outlets, k=min(2, len(outlets))):
            day = random.randint(1, 30)
            status = random.choice(statuses)
            vendor = random.choice(vendors) if vendors else {"id": uid(), "name": "Vendor"}

            source_id = uid()
            ev_docs.append({
                "id": uid(),
                "type": template["type"],
                "source_type": template["source_type"],
                "source_id": source_id,
                "outlet_id": outlet["id"],
                "vendor_id": vendor["id"] if template["type"] in ("vendor_price_spike", "vendor_leadtime") else None,
                "period": PERIOD_NOW,
                "scan_date": date_str(day),
                "severity": template["severity"],
                "title": template["title"],
                "description": template["description"],
                "details": template.get("details", {}),
                "recommended_action": template.get("recommended_action"),
                "status": status,
                "assigned_to": None,
                "acknowledged_by": admin_id if status in ("acknowledged", "investigating", "resolved") else None,
                "acknowledged_at": now_iso() if status in ("acknowledged", "investigating", "resolved") else None,
                "acknowledged_note": "Sedang investigasi" if status == "investigating" else None,
                "resolved_by": admin_id if status == "resolved" else None,
                "resolved_at": now_iso() if status == "resolved" else None,
                "resolution_note": "Sudah dikoreksi dan dikonfirmasi." if status == "resolved" else None,
                "created_at": now_iso(), "updated_at": now_iso(), "deleted_at": None,
                "created_by": admin_id,
            })
            count += 1

    inserted = 0
    for d in ev_docs:
        result = await db.anomaly_events.update_one(
            {"type": d["type"], "source_type": d["source_type"], "source_id": d["source_id"]},
            {"$setOnInsert": d},
            upsert=True,
        )
        if result.upserted_id:
            inserted += 1

    print(f"  ✓ {count} anomaly events dibuat ({inserted} baru)")
    return count


async def sync_number_series(db) -> None:
    """RC-5: Pastikan number_series SSOT tidak bentrok dengan dokumen yang di-seed."""
    print("\n[RC-5 GUARD] Sinkronisasi number_series SSOT…")
    pr_count = await db.purchase_requests.count_documents({"doc_no": {"$regex": "^PR-SEED"}})

    # Nomor seed menggunakan prefix "SEED" sehingga tidak bentrok dengan generated numbers
    # Namun kita tetap ensure current_value >= N untuk safety
    series_updates = [
        ("PR", max(pr_count, 10)),
    ]
    for code, min_val in series_updates:
        await db.number_series.update_one(
            {"code": code},
            {"$max": {"current_value": min_val}},
        )
    print("  ✓ number_series synced.")


async def main():
    await init_db()
    db = get_db()

    # Load master data
    outlets = await db.outlets.find({"deleted_at": None}).to_list(20)
    vendors = await db.vendors.find({"deleted_at": None}).to_list(20)
    items = await db.items.find({"deleted_at": None}).to_list(50)
    employees = await db.employees.find({"deleted_at": None}).to_list(50)
    admin = await db.users.find_one({"email": "admin@fnbgroup.id"})
    admin_id = admin["id"] if admin else "system"

    if not outlets:
        print("ERROR: Master data kosong. Jalankan seed_demo.py terlebih dahulu.")
        await close_db()
        return

    print(f"\nMaster data ditemukan: {len(outlets)} outlets, {len(vendors)} vendors, "
          f"{len(items)} items, {len(employees)} employees")

    # Seed semua koleksi yang masih kosong
    pr_count = await seed_purchase_requests(db, outlets, vendors, items, admin_id)
    lv_count = await seed_leave_requests(db, employees, outlets, admin_id)
    an_count = await seed_anomaly_events(db, outlets, vendors, admin_id)

    # RC-5: Sync number series
    await sync_number_series(db)

    # Ringkasan
    print("\n" + "=" * 60)
    print("SEED SELESAI")
    print("=" * 60)
    print(f"  purchase_requests : {pr_count}")
    print(f"  leave_requests    : {lv_count}")
    print(f"  anomaly_events    : {an_count}")
    print()
    print("Jalankan: python scripts/health_check.py untuk verifikasi.")

    await close_db()


if __name__ == "__main__":
    asyncio.run(main())
