"""AR Customer CRUD."""
from __future__ import annotations

import logging
from datetime import datetime, timezone
from typing import Optional

from core.db import get_db, serialize
from core.money import cents_to_float
from models.ar import make_ar_customer
from services._ar.aging import outstanding_by_customer

logger = logging.getLogger("aurora.ar")
_TAX_ID_FIELDS = ("nik", "passport", "nitku")


async def create_customer(payload: dict, *, user_id: str) -> dict:
    from core.exceptions import ValidationError as ValidationErr
    db = get_db()
    if not payload.get("name"):
        raise ValidationErr("name wajib diisi")
    doc = make_ar_customer(
        name=payload["name"],
        channel=payload.get("channel", "b2b"),
        npwp=payload.get("npwp"),
        address=payload.get("address"),
        contact_person=payload.get("contact_person"),
        phone=payload.get("phone"),
        email=payload.get("email"),
        credit_terms_days=int(payload.get("credit_terms_days", 30) or 30),
        notes=payload.get("notes"),
        created_by=user_id,
    )
    # P1-1 (L-14): identitas Faktur Pajak bila pelanggan tanpa NPWP (NIK/paspor) + NITKU cabang
    doc.update({k: payload.get(k) for k in _TAX_ID_FIELDS if payload.get(k)})
    await db.ar_customers.insert_one(doc)
    return serialize(doc)


async def list_customers() -> list[dict]:
    db = get_db()
    items = await db.ar_customers.find({"deleted_at": None, "is_active": True}).sort("name", 1).to_list(200)
    # M-012: `total_outstanding` di dokumen pelanggan tidak pernah diperbarui (selalu 0) → dihitung dari invoice terbuka
    owed = await outstanding_by_customer([i["id"] for i in items])
    return [{**serialize(i), "total_outstanding": cents_to_float(owed.get(i["id"], 0))} for i in items]


async def get_customer_detail(customer_id: str) -> Optional[dict]:
    """Pelanggan + invoice yang masih terbuka (GET /api/ar/customers/{id}); None bila tidak ada (P3/G8: dulu query
    langsung di router)."""
    from core.enums import ArStatus
    db = get_db()
    cust = await db.ar_customers.find_one({"id": customer_id})
    if not cust:
        return None
    invoices = await db.ar_invoices.find({
        "customer_id": customer_id,
        "status": {"$in": list(ArStatus.RECEIVABLE)},
        "deleted_at": None,
    }).sort("invoice_date", -1).to_list(100)
    return {"customer": serialize(cust), "outstanding_invoices": [serialize(i) for i in invoices]}


async def update_customer(customer_id: str, payload: dict, *, user_id: str) -> Optional[dict]:
    db = get_db()
    allowed = ["name", "channel", "npwp", "address", "contact_person", "phone", "email", "credit_terms_days", "notes",
               *_TAX_ID_FIELDS]
    upd = {k: v for k, v in payload.items() if k in allowed}
    upd["updated_at"] = datetime.now(timezone.utc).isoformat()
    await db.ar_customers.update_one({"id": customer_id}, {"$set": upd})
    doc = await db.ar_customers.find_one({"id": customer_id})
    return serialize(doc) if doc else None
