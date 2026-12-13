"""Payment Request lama (`/api/finance/payment-requests`) — hanya BACA.

Modul alur Payment Request mingguan lama sudah dipensiunkan (P0-04/SSOT-02: semua route tulisnya 410
`ENDPOINT_RETIRED`); satu-satunya mesin status Payment ada di `services/payment_service.py` (+ mesin approval).
Fungsi tulis lama (buat/ajukan/setujui/tolak/tandai lunas) dihapus pada P1-7 (audit data 2026-12-12, G1): tidak ada
pemanggil, dan semuanya menulis status koleksi `payment_requests` yang sama TANPA syarat status asal — termasuk
"tandai lunas" tanpa jurnal & tanpa pelunasan hutang yang bisa menimpa Payment yang sedang dibayar.

L-40 (audit data 2026-12-12; E-40 / A1-24): koleksi yang sama juga berisi Payment (PAY). Endpoint lama ini kini hanya
membaca dokumen mingguan lama (`core.enums.legacy_weekly_only`); Payment dibaca lewat /api/finance/payments.
"""
from typing import Optional

from core.db import get_db, serialize
from core.enums import legacy_weekly_only
from core.exceptions import NotFoundError


async def get_payment_request(pr_id: str) -> dict:
    """Get PR detail by ID."""
    db = get_db()
    pr = await db.payment_requests.find_one(legacy_weekly_only({"id": pr_id, "deleted_at": None}))
    if not pr:
        raise NotFoundError("Payment Request mingguan tidak ditemukan — Payment dibaca di /api/finance/payments")
    return serialize(pr)


async def list_payment_requests(
    *,
    status: Optional[str] = None,
    period_week: Optional[str] = None,
    brand_id: Optional[str] = None,
    outlet_id: Optional[str] = None,
    date_from: Optional[str] = None,
    date_to: Optional[str] = None,
    page: int = 1,
    per_page: int = 20,
    outlet_ids: Optional[list[str]] = None,
):
    """List PRs with filters. `outlet_ids` = lingkup toko pemanggil (None = Group; P1-16)."""
    db = get_db()
    q = legacy_weekly_only({"deleted_at": None})   # L-40: Payment (PAY) tidak ikut daftar lama
    if outlet_ids is not None:
        q["$and"] = [{"outlet_id": {"$in": list(outlet_ids)}}]
    
    if status:
        q["status"] = status
    if period_week:
        q["period_week"] = period_week
    if brand_id:
        q["brand_id"] = brand_id
    if outlet_id:
        q["outlet_id"] = outlet_id
    if date_from:
        q.setdefault("request_date", {})["$gte"] = date_from
    if date_to:
        q.setdefault("request_date", {})["$lte"] = date_to
    
    skip = (page - 1) * per_page
    cursor = db.payment_requests.find(q).sort([("request_date", -1), ("created_at", -1)])
    items = await cursor.skip(skip).limit(per_page).to_list(per_page)
    total = await db.payment_requests.count_documents(q)
    
    return [serialize(d) for d in items], {"page": page, "per_page": per_page, "total": total}
