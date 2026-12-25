"""Budget increase requests: create / list / approve / reject."""
import logging
import uuid
from typing import Optional

from pymongo.errors import DuplicateKeyError

from core.claims import claim_transition, claimed
from core.money import HALF_UP, MoneyError, cents_to_float, dual, inc_pipeline, read_cents, sen_ready, to_cents
from services._money.spec import mark
from services._outlet_budget._common import (
    _now, audit_log, get_db, serialize, NotFoundError, ValidationError, BUCKETS, BUDGET_LABELS,
)
from utils.rupiah import rp

logger = logging.getLogger("aurora.outlet_budget")


def _sen(value, field: str) -> int:
    """Nominal rupiah dari klien → integer sen, HALF_UP sekali (P3/F6, ADR-0012)."""
    try:
        return to_cents(value, rounding=HALF_UP)
    except (MoneyError, TypeError):
        raise ValidationError(f"{field} harus berupa angka", field=field) from None


def _label(bucket: str) -> str:
    return BUDGET_LABELS.get(bucket) or bucket.upper()


async def create_increase_request(payload: dict, *, user: dict) -> dict:
    db = get_db()
    budget = await db.outlet_budgets.find_one({"id": payload["budget_id"], "deleted_at": None})
    if not budget:
        raise NotFoundError("OutletBudget")
    if payload["outlet_id"] != budget["outlet_id"]:
        raise ValidationError("outlet_id tidak sesuai dengan budget")

    mode = (budget.get("budget_mode") or "per_bucket").lower()
    bucket = payload["bucket"]
    if mode == "combined":
        # In combined mode, force-route any bucket to "combined"
        bucket = "combined"
    else:
        if bucket not in (*BUCKETS, "other"):       # other = batas total toko (M-082)
            raise ValidationError("bucket harus kdo/fdo/bdo/other")
    requested = _sen(payload["requested_amount"], "requested_amount")
    rel = payload.get("related_pr_amount")
    rel_sen = None if rel is None else _sen(rel, "related_pr_amount")
    doc = {
        "id": str(uuid.uuid4()),
        "outlet_id": payload["outlet_id"],
        "brand_id": budget.get("brand_id"),
        "budget_id": payload["budget_id"],
        "bucket": bucket,
        "budget_mode": mode,
        **dual("requested_amount", requested),
        "reason": payload["reason"],
        "related_pr_id": payload.get("related_pr_id"),
        "related_pr_amount": None if rel_sen is None else cents_to_float(rel_sen), "related_pr_amount_sen": rel_sen,
        "status": "pending",
        "requested_by": user["id"],
        "requested_at": _now(),
        "decided_by": None,
        "decided_at": None,
        "decision_note": None,
        "approved_amount": None, "approved_amount_sen": None,
        "created_at": _now(),
        "updated_at": _now(),
        "deleted_at": None,
        **mark("budget_increase_requests"),
    }
    await db.budget_increase_requests.insert_one(doc)
    await audit_log(user_id=user["id"], entity_type="budget_increase_request",
                    entity_id=doc["id"], action="create")
    await _notify_approvers(doc)
    return serialize(doc)


async def _notify_approvers(req: dict) -> int:
    """Notifikasi ke semua pengguna aktif yang boleh menyetujui (izin `outlet_budget.approve_increase`, guard route
    approve). Izin diturunkan dari peran lewat `core.security.users_with_any_perm` — dokumen user tidak menyimpan
    izin (audit B10). Kegagalan notifikasi tidak menggagalkan permintaan, tetapi dicatat."""
    from core.security import users_with_any_perm
    from services import notification_service
    try:
        db = get_db()
        outlet_doc = await db.outlets.find_one({"id": req["outlet_id"]}, {"_id": 0, "name": 1})
        outlet_name = (outlet_doc or {}).get("name", req["outlet_id"])
        label = _label(req["bucket"])
        sent = 0
        for u in await users_with_any_perm(["outlet_budget.approve_increase"], projection={"_id": 0, "id": 1}):
            if u["id"] == req.get("requested_by"):
                continue
            await notification_service.push(
                user_id=u["id"], type="warn",
                title=f"Request Penambahan Budget {label} \u2014 {outlet_name}",
                body=f"{rp(cents_to_float(read_cents(req, 'requested_amount')))} \u2014 {(req.get('reason') or '')[:120]}",
                link="/executive/budget-increase-requests",
                source_type="budget_increase_request", source_id=req["id"])
            sent += 1
        return sent
    except Exception:  # noqa: BLE001
        logger.exception("budget_increase_notify_failed")
        return 0


async def tell_store_held(outlet_id: str, *, title: str, body: str, key: str, user: dict) -> int:
    """Pembelian atas nama toko (PO bagian pembelian) ditahan anggaran, dan pengajunya tidak boleh meminta tambahan → beri tahu
    pemegang `outlet_budget.request_increase` toko itu. `key` = satu kabar per dokumen per hari, bukan per klik."""
    from core.security import outlet_in_scope, users_with_any_perm
    from services import notification_service
    try:
        holders = await users_with_any_perm(["outlet_budget.request_increase"],
                                            projection={"_id": 0, "id": 1, "outlet_ids": 1, "role_ids": 1})
        if any(u["id"] == user["id"] for u in holders):
            return 0
        sent = 0
        for u in holders:
            if not outlet_in_scope(u, outlet_id):
                continue
            try:
                await notification_service.push(user_id=u["id"], type="warn", title=title, body=body, link="/outlet/budget",
                                                source_type="outlet_budget", source_id=outlet_id, notif_id=f"budget-held:{key}:{u['id']}")
                sent += 1
            except DuplicateKeyError:
                continue
        return sent
    except Exception:  # noqa: BLE001 — kabar tidak boleh mengganti pesan penolakannya
        logger.exception("budget_held_notify_failed")
        return 0


async def list_increase_requests(
    *, status: Optional[str] = None,
    outlet_ids: Optional[list[str]] = None,
) -> list[dict]:
    db = get_db()
    q: dict = {"deleted_at": None}
    if status:
        q["status"] = status
    if outlet_ids is not None:
        q["outlet_id"] = {"$in": outlet_ids}
    docs = await db.budget_increase_requests.find(q).sort([("requested_at", -1)]).to_list(500)
    # Nama pengaju/pemutus ikut di respons — layar approval tidak perlu /admin/users (yang butuh admin.user.read)
    uids = {d.get(k) for d in docs for k in ("requested_by", "decided_by") if d.get(k)}
    names = {}
    if uids:
        async for u in db.users.find({"id": {"$in": list(uids)}}, {"_id": 0, "id": 1, "full_name": 1, "email": 1}):
            names[u["id"]] = u.get("full_name") or u.get("email")
    out = []
    for d in docs:
        row = serialize(d)
        row["requested_by_name"] = names.get(d.get("requested_by"))
        row["decided_by_name"] = names.get(d.get("decided_by"))
        out.append(row)
    return out


async def approve_increase_request(
    req_id: str, *, user: dict, approved_amount: Optional[float] = None,
    note: Optional[str] = None,
) -> dict:
    db = get_db()
    req = await db.budget_increase_requests.find_one({"id": req_id, "deleted_at": None})
    if not req:
        raise NotFoundError("BudgetIncreaseRequest")
    if req["status"] != "pending":
        raise ValidationError(f"Request sudah {req['status']}")
    # P3/F6 (ADR-0012): tambahan dalam integer sen
    add_sen = _sen(approved_amount, "approved_amount") if approved_amount is not None else \
        read_cents(req, "requested_amount")
    add_amount = cents_to_float(add_sen)
    bucket = req["bucket"]
    # Top up the budget
    budget = await db.outlet_budgets.find_one({"id": req["budget_id"], "deleted_at": None})
    if not budget:
        raise NotFoundError("OutletBudget")

    mode = (budget.get("budget_mode") or "per_bucket").lower()
    target = "combined_budget" if bucket == "combined" or mode == "combined" else f"{bucket}_budget"
    # P1-7 (audit data 2026-12-12, L-27): klaim `pending → approving → approved` sebelum menambah budget — dulu cek status
    # lalu tulis tanpa syarat: approve ganda / dua approver menambah budget 2× (dan angka budget dihitung dari snapshot,
    # menimpa tambahan lain yang berjalan bersamaan). Tambahan atomik; gagal → permintaan kembali `pending`.
    # P3/F6: `$inc` float → `money.inc_pipeline` (sen + cermin rupiah diturunkan atomik; dokumen belum ber-sen ditolak).
    done = {**dual("approved_amount", add_sen), "decided_by": user["id"], "decided_at": _now(), "decision_note": note}
    async with claimed("budget_increase_requests", req_id, "pending", "approving", "approved", done_fields=done,
                       message="Permintaan sudah diputuskan pengguna lain — muat ulang halaman"):
        if target == "other_budget":        # M-082: batas total toko saja, tidak menambah bagian mana pun
            res = await db.outlet_budgets.update_one(
                {"id": req["budget_id"], "deleted_at": None, **sen_ready("total_budget")},
                inc_pipeline("total_budget", add_sen) + [{"$set": {"updated_at": _now()}}])
        else:
            res = await db.outlet_budgets.update_one(
                {"id": req["budget_id"], "deleted_at": None, **sen_ready(target), **sen_ready("total_budget")},
                inc_pipeline(target, add_sen) + inc_pipeline("total_budget", add_sen) + [{"$set": {"updated_at": _now()}}])
        if not res.modified_count:
            raise NotFoundError("OutletBudget")
    await audit_log(user_id=user["id"], entity_type="budget_increase_request",
                    entity_id=req_id, action="approve")
    # Notify requester
    try:
        label = _label(bucket)
        await db.notifications.insert_one({
            "id": str(uuid.uuid4()),
            "user_id": req["requested_by"],
            "kind": "budget_increase_approved",
            "title": f"Request Penambahan Budget {label} DISETUJUI",
            "body": f"Tambahan {rp(add_amount)} disetujui. Anda bisa lanjutkan PR.",
            "link": "/outlet/budget",
            "created_at": _now(),
            "read_at": None,
        })
    except Exception:
        pass
    return serialize(await db.budget_increase_requests.find_one({"id": req_id}))


async def reject_increase_request(
    req_id: str, *, user: dict, note: Optional[str] = None,
) -> dict:
    db = get_db()
    req = await db.budget_increase_requests.find_one({"id": req_id, "deleted_at": None})
    if not req:
        raise NotFoundError("BudgetIncreaseRequest")
    if req["status"] != "pending":
        raise ValidationError(f"Request sudah {req['status']}")
    # P1-7: approve ∥ reject → satu keputusan yang menang (409 untuk yang kalah)
    await claim_transition("budget_increase_requests", req_id, "pending", "rejected", set_fields={
        "decided_by": user["id"],
        "decided_at": _now(),
        "decision_note": note,
    }, message="Permintaan sudah diputuskan pengguna lain — muat ulang halaman")
    await audit_log(user_id=user["id"], entity_type="budget_increase_request",
                    entity_id=req_id, action="reject")
    try:
        label = _label(req["bucket"])
        await db.notifications.insert_one({
            "id": str(uuid.uuid4()),
            "user_id": req["requested_by"],
            "kind": "budget_increase_rejected",
            "title": f"Request Penambahan Budget {label} DITOLAK",
            "body": (note or "Tidak disetujui oleh Executive.")[:200],
            "link": "/outlet/budget",
            "created_at": _now(),
            "read_at": None,
        })
    except Exception:
        pass
    return serialize(await db.budget_increase_requests.find_one({"id": req_id}))
