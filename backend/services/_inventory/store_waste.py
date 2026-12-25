"""Bahan terbuang dari toko (keputusan pemilik M-194): semua staf toko mencatat, stok berkurang setelah orang lain mengesahkan.

Dokumennya penyesuaian stok biasa (`adjustments`, `waste_report: True`) dengan alasan wastage, jadi mutasi, jurnal, batch,
dan laporan waste memakai jalur yang sama. Diputus manajer toko atau manajer gudang (`outlet.waste.approve`) yang bukan
pencatatnya, tanpa matriks persetujuan. Nilai rupiah hanya tampil bagi yang mengesahkan.
"""
from __future__ import annotations

from typing import Optional

from core.audit import log as audit_log
from core.claims import claim_transition
from core.clock import now_iso as _now
from core.db import get_db
from core.exceptions import ConflictError, NotFoundError, ValidationError
from core.money import cents_to_float, read_cents
from services._inventory import movement_types as MT
from services._inventory import notices, opname_approval, units
from services._inventory.valuation import stock_rows

ENTITY = "stock_waste"
LINK = "/outlet/inventory/waste?id={}"
CREATE, APPROVE = "outlet.waste.create", "outlet.waste.approve"
# sebab di layar → (label, alasan penyesuaian baku)
CAUSES = {"rusak": ("Rusak", "damage"), "tumpah": ("Tumpah", "waste"), "kedaluwarsa": ("Kedaluwarsa", MT.EXPIRED_REASON),
          "salah_masak": ("Salah masak", "waste"), "lainnya": ("Lainnya", "waste")}
_DECIDED = "Catatan ini sudah diputus orang lain. Muat ulang halaman."


async def _rows(docs: list[dict], user: dict) -> list[dict]:
    """Baris untuk layar (isi yang boleh dilihat pencatat). `value` hanya untuk yang mengesahkan atau boleh melihat nilai stok."""
    from core.security import get_user_permissions
    from services._approval.authority import attach_viewer
    perms = await get_user_permissions(user)
    money = bool({"*", APPROVE, "inventory.valuation.read"} & set(perms))
    names = await notices.user_names(d.get(f) for d in docs for f in ("created_by", "approved_by", "rejected_by"))
    keep = ("id", "doc_no", "outlet_id", "adjustment_date", "reason", "waste_cause", "notes", "photo_url", "status", "created_at",
            "created_by", "approved_at", "rejected_at", "rejected_reason")
    await attach_viewer(ENTITY, docs, user)
    return [{**{k: d.get(k) for k in keep}, "cause_label": CAUSES.get(d.get("waste_cause"), (MT.reason_label(d.get("reason")),))[0],
             "created_by_name": names.get(d.get("created_by")), "approved_by_name": names.get(d.get("approved_by")),
             "rejected_by_name": names.get(d.get("rejected_by")), "viewer": d.get("viewer"),
             "lines": [{"item_id": ln["item_id"], "item_name": ln.get("item_name"), "unit": ln.get("unit_input") or ln.get("unit"),
                        "qty": abs(float(ln.get("qty_input") or ln.get("qty_delta") or 0))} for ln in d["lines"]],
             **({"value": cents_to_float(abs(read_cents(d, "loss_value") or 0))} if money else {})} for d in docs]


async def list_waste(user: dict, *, outlet_ids: Optional[list[str]], status: Optional[str] = None, page: int = 1,
                     per_page: int = 20) -> tuple[list[dict], dict]:
    q: dict = {"waste_report": True, "deleted_at": None, **({"outlet_id": {"$in": outlet_ids}} if outlet_ids is not None else {}),
               **({"status": status} if status else {})}
    coll = get_db().adjustments
    docs = await coll.find(q, {"_id": 0}).sort([("created_at", -1)]).skip((page - 1) * per_page).limit(per_page).to_list(per_page)
    return await _rows(docs, user), {"page": page, "per_page": per_page, "total": await coll.count_documents(q)}


async def get_waste(id_: str, user: dict) -> dict:
    doc = await get_db().adjustments.find_one({"id": id_, "waste_report": True, "deleted_at": None}, {"_id": 0})
    if not doc:
        raise NotFoundError("Catatan bahan terbuang")
    return (await _rows([doc], user))[0]


async def _warn_over_stock(outlet_id: str, lines: list[dict], confirmed: list[str]) -> None:
    """Lebih banyak dari stok tercatat → tanya dulu (salah ketik/satuan); sesudah dipastikan (`confirmed_item_ids`) tetap dicatat.
    Angka stoknya tidak disebut: pencatat belum tentu boleh melihat stok."""
    items = await units.load_items(ln["item_id"] for ln in lines)
    stock = {r["item_id"]: float(r["qty"]) for r in await stock_rows(outlet_id=outlet_id, item_ids=list(items))}
    over = [f"{items[ln['item_id']]['name']} {units.fmt_qty(ln['qty'])} {ln.get('unit') or items[ln['item_id']].get('unit_default') or ''}".strip()
            for ln in lines if ln["item_id"] not in confirmed
            and units.to_base(items[ln["item_id"]], ln["qty"], ln.get("unit"))[0] > stock.get(ln["item_id"], 0.0) + 1e-6]
    if over:
        raise ConflictError(f"{', '.join(over)}: lebih banyak daripada stok yang tercatat di toko ini. Periksa jumlah dan satuannya.",
                            code="WASTE_OVER_STOCK", field="confirmed_item_ids")


async def create_waste(payload: dict, *, user: dict) -> dict:
    """Catat bahan terbuang: barang, jumlah, satuan, sebab, foto opsional. Stok belum berubah."""
    from services import inventory_service, upload_service
    label, reason = CAUSES[payload["cause"]]
    notes = (payload.get("notes") or "").strip()
    if payload["cause"] == "lainnya" and not notes:
        raise ValidationError("Tulis keterangannya bila sebabnya Lainnya", field="notes")
    ids = [ln["item_id"] for ln in payload["lines"]]
    if len(set(ids)) < len(ids):
        raise ValidationError("Barang yang sama dicatat dua kali. Gabungkan jumlahnya di satu baris.", field="lines")
    known = {i["id"] async for i in get_db().items.find({"id": {"$in": ids}, "deleted_at": None}, {"_id": 0, "id": 1})}
    if set(ids) - known:
        raise ValidationError("Pilih barang dari daftar yang muncul saat mengetik namanya", field="item_id")
    await _warn_over_stock(payload["outlet_id"], payload["lines"], payload.get("confirmed_item_ids") or [])
    photo = await upload_service.own_photo(payload["photo_id"], user=user) if payload.get("photo_id") else None
    doc = await inventory_service.create_adjustment(
        {"outlet_id": payload["outlet_id"], "reason": reason, "notes": notes or None, "direction": "out",
         "lines": [{"item_id": ln["item_id"], "unit": ln.get("unit"), "qty_delta": -float(ln["qty"])} for ln in payload["lines"]]},
        user=user, waste={"waste_report": True, "waste_cause": payload["cause"], "photo_url": (photo or {}).get("url")})
    if photo:
        await upload_service.link_receipt(photo["url"], source_type=ENTITY, source_id=doc["id"], user=user)
    what = ", ".join(ln.get("item_name") or "" for ln in doc["lines"][:3])
    who = await notices.people([APPROVE], doc["outlet_id"], local=True, exclude=[user["id"]])
    await notices.flush(await notices.enqueue(
        who, event="ask", title=f"Bahan terbuang menunggu disahkan: {what}", link=LINK.format(doc["id"]), source_type=ENTITY,
        source_id=doc["id"], body=f"{await notices.outlet_name(doc['outlet_id'])}, {label.lower()}, dicatat "
                                  f"{user.get('full_name') or 'staf toko'}. Stok berkurang setelah Anda sahkan."))
    return await get_waste(doc["id"], user)


async def _waiting(id_: str) -> dict:
    doc = await get_db().adjustments.find_one({"id": id_, "waste_report": True, "deleted_at": None})
    if not doc:
        raise NotFoundError("Catatan bahan terbuang")
    if doc["status"] != "submitted":
        raise ConflictError(_DECIDED)
    return doc


async def _tell(doc: dict, user: dict, event: str, title: str, body: str, type_: str) -> list[str]:
    return await notices.enqueue({doc["created_by"]} - {user["id"]}, event=event, title=title, body=body, type_=type_,
                                 link=LINK.format(doc["id"]), source_type=ENTITY, source_id=doc["id"])


async def approve_waste(id_: str, *, user: dict, note: Optional[str] = None) -> dict:
    """Sahkan: stok berkurang & kerugian dijurnal. Gagal (stok kurang, periode terkunci) = catatannya tetap menunggu."""
    from services import inventory_service as inv
    from services._approval.permissions import enforce_sod
    doc = await _waiting(id_)
    await enforce_sod(ENTITY, doc, user)
    items = [ln["item_id"] for ln in doc["lines"]]
    async with inv.stock_lock(get_db(), doc["outlet_id"], items):
        hit = await opname_approval.counted_since(doc["outlet_id"], items, doc["created_at"])
        if hit:
            raise ConflictError(f"{hit['item_name']} sudah dihitung di opname {hit['doc_no']} sesudah catatan ini dibuat, jadi "
                                "stoknya sudah disesuaikan di sana. Tolak catatan ini supaya tidak dikurangi dua kali.",
                                code="WASTE_ALREADY_COUNTED")
        await inv._post_adjustment_movements_locked(doc, user=user, waiting="submitted", extra={
            "approval_note": (note or "").strip() or None,
            "approval_chain": [{"action": "approved", "approver_id": user["id"], "approver_name": user.get("full_name"),
                                "at": _now(), "note": note}]})
    await notices.flush(await _tell(doc, user, "approved", f"Bahan terbuang {doc['doc_no']} disahkan",
                                    f"Disahkan {user.get('full_name') or 'manajer'}. Stok sudah dikurangi.", "done"))
    await audit_log(user_id=user["id"], entity_type="adjustment", entity_id=id_, action="approve", reason=note)
    return await get_waste(id_, user)


async def reject_waste(id_: str, *, user: dict, reason: Optional[str]) -> dict:
    """Tolak dengan alasan (mis. salah jumlah): stok tidak berubah, pencatat membuat catatan baru bila perlu."""
    reason = (reason or "").strip()
    if not reason:
        raise ValidationError("Alasan menolak wajib diisi supaya pencatat tahu apa yang salah", field="reason")
    doc = await _waiting(id_)
    now = _now()
    await claim_transition("adjustments", id_, "submitted", "rejected", message=_DECIDED, set_fields={
        "rejected_at": now, "rejected_by": user["id"], "rejected_reason": reason,
        "approval_chain": [{"action": "rejected", "approver_id": user["id"], "approver_name": user.get("full_name"),
                            "at": now, "reason": reason}]})
    await notices.flush(await _tell(doc, user, "rejected", f"Bahan terbuang {doc['doc_no']} ditolak",
                                    f"{reason}. Catat ulang bila perlu. Stok tidak berubah.", "urgent"))
    await audit_log(user_id=user["id"], entity_type="adjustment", entity_id=id_, action="reject", reason=reason)
    return await get_waste(id_, user)
