"""Inventory portal services: balance, movements, transfer, adjustment, opname.

Audit data 2026-12-12 (P1-3, P1-17): nilai stok, biaya keluar, dan satuan diambil dari SATU modul
`services/_inventory/` (rata-rata tertimbang bergerak, satuan dasar item, kosakata `movement_type`). Semua mutasi stok
ditulis lewat `valuation.record_movements`; transisi status lewat `core/claims.py`; mutasi + jurnal dalam satu transaksi
(`core/tx.py`).
"""
import re
import uuid
from core.clock import today_str as _biz_today  # SSOT-11: WIB business date
from datetime import datetime, timezone
from typing import Iterable, Optional

from core.audit import log as audit_log
from core.claims import claim_transition, claimed
from core.db import get_db, serialize
from core.enums import OpnameStatus
from core.exceptions import ConflictError, NotFoundError, ValidationError, require_fields
from core.money import cents_to_float, dual, prorate, read_cents
from core.status_labels import moved_on
from core.tx import run_in_transaction, tx_active
from services import approval_service, journal_service
from services._inventory import batches as inv_batches
from services._inventory import movement_types as MT
from services._inventory import opname_approval, opname_booking, opname_check
from services._inventory import transfer_shortage
from services._inventory import valuation as inv_val
from services._inventory.units import fmt_qty, load_items, to_base
from services._money.spec import mark
from utils.number_series import next_doc_no
from utils.rupiah import angka
from core.clock import now_iso as _now

EPS = 1e-6


async def _on_hand_qty(db, outlet_id: str, item_id: str) -> float:
    """Current net on-hand qty for (outlet, item), summed from inventory_movements."""
    pipeline = [
        {"$match": {"deleted_at": None, "outlet_id": outlet_id, "item_id": item_id}},
        {"$group": {"_id": None, "qty": {"$sum": "$qty"}}},
    ]
    async for r in db.inventory_movements.aggregate(pipeline):
        return float(r.get("qty") or 0)
    return 0.0


class stock_lock:
    """INV-01: per (outlet,item) mutex so check-then-insert of stock-out cannot race (no replica-set txn needed)."""

    def __init__(self, db, outlet_id: str, item_ids: list):
        self.db, self.keys = db, sorted({f"{outlet_id}:{i}" for i in item_ids})
        self.held: list = []

    async def __aenter__(self):
        import asyncio
        from pymongo.errors import DuplicateKeyError
        now = datetime.now(timezone.utc)
        await self.db.stock_locks.delete_many({"expires_at": {"$lt": now}})
        for key in self.keys:
            for _ in range(100):
                try:
                    await self.db.stock_locks.insert_one({"_id": key, "expires_at": datetime.now(timezone.utc).replace(microsecond=0) + __import__("datetime").timedelta(seconds=30)})
                    self.held.append(key)
                    break
                except DuplicateKeyError:
                    await asyncio.sleep(0.05)
            else:
                await self.__aexit__(None, None, None)
                raise ValidationError("Stok item sedang diproses transaksi lain, coba lagi")
        return self

    async def __aexit__(self, *exc):
        if self.held:
            await self.db.stock_locks.delete_many({"_id": {"$in": self.held}})
        self.held = []


async def _assert_can_decrement(db, outlet_id: str, needs: list) -> None:
    """Negative-stock guard. `needs` = list of (item_id, item_name, qty_out) where
    qty_out is the POSITIVE quantity leaving stock (satuan dasar item). Raises ValidationError if any
    line would drive on-hand below zero (you cannot move/remove more than you have)."""
    shortages = []
    for item_id, item_name, qty_out in needs:
        qty_out = float(qty_out or 0)
        if qty_out <= 0:
            continue
        have = await _on_hand_qty(db, outlet_id, item_id)
        if qty_out > have + 1e-6:
            label = item_name
            if not label:
                it = await db.items.find_one({"id": item_id}, {"name": 1})
                label = (it or {}).get("name") or item_id
            shortages.append(f"{label} (minta {angka(qty_out, 3)}, tersedia {angka(have, 3)})")
    if shortages:
        raise ValidationError(
            "Stok tidak mencukupi — transaksi akan membuat stok negatif: " + "; ".join(shortages)
        )


async def _base_lines(lines: list[dict], *, qty_field: str, allow_negative: bool = False) -> list[dict]:
    """L-16: qty baris dokumen persediaan → satuan dasar item (`unit` = unit_default). Satuan tak terkonversi → 400."""
    items = await load_items(ln.get("item_id") for ln in lines)
    out = []
    for idx, ln in enumerate(lines):
        ln = dict(ln)
        if not ln.get("item_id"):
            raise ValidationError(f"Baris {idx + 1}: item wajib dipilih", field="item_id")
        try:
            qty_in = float(ln.get(qty_field) or 0)
        except (TypeError, ValueError):
            raise ValidationError(f"Baris {idx + 1}: qty harus angka", field=qty_field)
        if (qty_in <= 0 and not allow_negative) or abs(qty_in) <= EPS:
            raise ValidationError(f"Baris {idx + 1}: qty harus {'≠ 0' if allow_negative else '> 0'}", field=qty_field)
        it = items.get(ln["item_id"])
        qty, factor, base = to_base(it, qty_in, ln.get("unit"))
        if ln.get("unit") and base and (abs(factor - 1) > 1e-12 or ln["unit"] != base):
            ln.update({"qty_input": qty_in, "unit_input": ln["unit"], "unit_factor": factor})
        ln[qty_field] = qty
        ln["unit"] = base or ln.get("unit")
        if it and not ln.get("item_name"):
            ln["item_name"] = it.get("name")
        ln.pop("total_value", None)
        out.append(ln)
    return out


# =================== BALANCE & MOVEMENT ===================

async def stock_balance(
    *, outlet_id: Optional[str] = None, item_id: Optional[str] = None,
    outlet_ids: Optional[list[str]] = None, search: Optional[str] = None,
    page: int = 1, per_page: int = 100,
) -> tuple[list[dict], dict]:
    """Posisi stok per (item, outlet): qty satuan dasar + nilai rata-rata tertimbang bergerak (L-15: dulu qty × biaya
    mutasi terakhir). `last_unit_cost` dipertahankan untuk klien lama = biaya rata-rata."""
    db = get_db()
    vrows = await inv_val.stock_rows(outlet_id=outlet_id, outlet_ids=outlet_ids, item_id=item_id)
    items_map = {d["id"]: d async for d in db.items.find(
        {"id": {"$in": list({r["item_id"] for r in vrows if r["item_id"]})}},
        {"_id": 0, "id": 1, "name": 1, "unit_default": 1, "deleted_at": 1})}
    rows = []
    for r in vrows:
        it = items_map.get(r["item_id"]) or {}
        rows.append({
            "item_id": r["item_id"],
            "outlet_id": r["outlet_id"],
            "qty": r["qty"],
            "total_value": r["value"],
            "avg_cost": r["avg_cost"],
            "last_unit_cost": r["avg_cost"],
            "last_movement_at": r.get("last_movement_at"),
            "item_name": it.get("name", "(Unknown Item)"),
            "unit": it.get("unit_default") or "pcs",   # L-16: satuan dasar master (dulu field `unit` yang tak ada → "pcs")
            "item_deleted": bool(it.get("deleted_at")),
        })
    if search:
        s = search.strip().lower()
        rows = [r for r in rows if s in r["item_name"].lower()]
    # Manual pagination (search applied above, before paging)
    total = len(rows)
    skip = (page - 1) * per_page
    return rows[skip:skip + per_page], {"page": page, "per_page": per_page, "total": total}


# Pergerakan keluar/pemakaian (Usage Log outlet): pemakaian & transfer keluar, plus penyesuaian/opname yang mengurangi.
USAGE_MOVEMENT_TYPES = MT.USAGE_TYPES


def _usage_query() -> dict:
    return {"$or": [{"movement_type": {"$in": [MT.ISSUE, MT.TRANSFER_OUT, *[k for k, v in MT.LEGACY_MAP.items() if v[0] == MT.ISSUE]]}},
                    {"movement_type": {"$in": [MT.ADJUSTMENT, MT.OPNAME_DIFF, "wastage"]}, "qty": {"$lt": 0}}]}


def _is_waste(m: dict) -> bool:
    return m.get("movement_type") in ("wastage", "waste") or (
        m.get("movement_type") == MT.ADJUSTMENT and m.get("reason") in MT.WASTE_REASONS)


async def _usage_summary(db, base_q: dict) -> dict:
    """KPI Usage Log atas seluruh hasil (bukan hanya halaman): jumlah, nilai, waste, per tipe (Σ sen → rupiah)."""
    value = {"$abs": inv_val.VALUE_SEN}
    rows = await db.inventory_movements.aggregate([
        {"$match": base_q},
        {"$group": {"_id": {"t": "$movement_type", "r": "$reason"}, "count": {"$sum": 1}, "value": {"$sum": value}}},
    ]).to_list(200)
    types: dict = {}
    for r in rows:
        t = (r["_id"] or {}).get("t")
        if t:
            types[t] = types.get(t, 0) + r["count"]
    return {
        "count": sum(r["count"] for r in rows),
        "usage_value": cents_to_float(sum(int(r["value"] or 0) for r in rows)),
        "waste_value": cents_to_float(sum(int(r["value"] or 0) for r in rows
                                          if _is_waste({"movement_type": (r["_id"] or {}).get("t"),
                                                        "reason": (r["_id"] or {}).get("r")}))),
        "type_counts": types,
    }


async def list_movements(
    *, outlet_ids: Optional[list[str]] = None, item_id: Optional[str] = None,
    movement_type: Optional[str] = None, date_from: Optional[str] = None,
    usage_only: bool = False, search: Optional[str] = None,
    page: int = 1, per_page: int = 50,
):
    db = get_db()
    q: dict = {"deleted_at": None}
    if outlet_ids is not None:
        q["outlet_id"] = {"$in": outlet_ids}
    if item_id:
        q["item_id"] = item_id
    if date_from:
        q["movement_date"] = {"$gte": date_from}
    if usage_only:
        q.update(_usage_query())
    summary = await _usage_summary(db, dict(q)) if usage_only else None
    if movement_type:
        try:
            q["movement_type"] = MT.normalize(movement_type)
        except ValueError:
            raise ValidationError(f"movement_type tidak dikenal (pilih: {MT.describe_for_ai()})", field="movement_type")
    if search and not item_id:
        rx = {"$regex": re.escape(search.strip()), "$options": "i"}
        q["item_id"] = {"$in": [i["id"] async for i in db.items.find({"name": rx}, {"id": 1})]}
    skip = (page - 1) * per_page
    items = await db.inventory_movements.find(q).sort([("movement_date", -1), ("created_at", -1)]).skip(skip).limit(per_page).to_list(per_page)
    total = await db.inventory_movements.count_documents(q)
    # Enrich item & outlet names — movements store only IDs
    item_ids = list({d.get("item_id") for d in items if d.get("item_id")})
    outlet_ids_ = list({d.get("outlet_id") for d in items if d.get("outlet_id")})
    items_map = {i["id"]: i async for i in db.items.find({"id": {"$in": item_ids}}, {"id": 1, "name": 1, "unit_default": 1})}
    outlets_map = {o["id"]: o.get("name") async for o in db.outlets.find({"id": {"$in": outlet_ids_}}, {"id": 1, "name": 1})}
    out = []
    for d in items:
        rec = serialize(d)
        it = items_map.get(d.get("item_id"), {})
        rec["item_name"] = it.get("name", "(Unknown Item)")
        rec["unit"] = rec.get("unit") or it.get("unit_default") or "pcs"
        rec["outlet_name"] = outlets_map.get(d.get("outlet_id"), "(Unknown Outlet)")
        out.append(rec)
    meta = {"page": page, "per_page": per_page, "total": total}
    if summary is not None:
        meta["summary"] = summary
    return out, meta


async def valuation(*, outlet_id: Optional[str] = None, outlet_ids: Optional[list[str]] = None) -> dict:
    """Nilai persediaan (rata-rata tertimbang bergerak; Σ `value_sen` baris stok positif) — dipakai /valuation,
    eksekutif, laporan."""
    rows = [r for r in await inv_val.stock_rows(outlet_id=outlet_id, outlet_ids=outlet_ids) if r["qty"] > 0]
    by_outlet: dict[str, int] = {}
    for r in rows:
        by_outlet[r["outlet_id"]] = by_outlet.get(r["outlet_id"], 0) + r["value_sen"]
    return {
        "as_of": datetime.now(timezone.utc).isoformat(),
        "method": "moving_weighted_average",
        "total_value": cents_to_float(sum(r["value_sen"] for r in rows)),
        "item_count": len(rows),
        "by_outlet": {k: cents_to_float(v) for k, v in by_outlet.items()},
    }


# =================== TRANSFER ===================
# L-35 / R2-15: draft → (kirim) in_transit → (terima, selisih dicatat) received; batal: draft → cancelled, atau
# in_transit → cancelled (barang kembali ke toko asal). Nilai = biaya rata-rata toko asal saat kirim.

async def get_transfer(id_: str, *, user: Optional[dict] = None) -> dict:
    """Satu transfer + nama toko/orang dan apa yang boleh dilakukan `user` (`_inventory/transfer_shortage.view`)."""
    db = get_db()
    t = await db.transfers.find_one({"id": id_, "deleted_at": None})
    if not t:
        raise NotFoundError("Transfer")
    return await transfer_shortage.view(t, user)


async def list_transfers(
    *, outlet_ids: Optional[list[str]] = None, status: Optional[str] = None,
    page: int = 1, per_page: int = 20,
):
    db = get_db()
    q: dict = {"deleted_at": None}
    if outlet_ids is not None:
        q["$or"] = [
            {"from_outlet_id": {"$in": outlet_ids}},
            {"to_outlet_id": {"$in": outlet_ids}},
        ]
    if status:
        q["status"] = {"$in": ["in_transit", "sent"]} if status in ("in_transit", "sent") else status
    skip = (page - 1) * per_page
    items = await db.transfers.find(q).sort([("created_at", -1)]).skip(skip).limit(per_page).to_list(per_page)
    total = await db.transfers.count_documents(q)
    return [serialize(d) for d in items], {"page": page, "per_page": per_page, "total": total}


async def create_transfer(payload: dict, *, user: dict) -> dict:
    db = get_db()
    require_fields(payload, "from_outlet_id", "to_outlet_id")
    if not payload.get("lines"):
        raise ValidationError("Minimal 1 item")
    if payload.get("from_outlet_id") == payload.get("to_outlet_id"):
        raise ValidationError("From dan To outlet harus berbeda")
    lines = await _base_lines(payload["lines"], qty_field="qty")
    for ln in lines:
        # P0-08/L-15: nilai dari server (estimasi = rata-rata toko asal); nilai final ditetapkan saat kirim
        ln["unit_cost"] = await inv_val.unit_cost(payload["from_outlet_id"], ln["item_id"])
        ln.update(dual("total_cost", inv_val.amount_sen(ln["qty"], ln["unit_cost"])))
    doc_no = await next_doc_no("TRF")
    doc = {
        "id": str(uuid.uuid4()), "doc_no": doc_no,
        "from_outlet_id": payload["from_outlet_id"],
        "to_outlet_id": payload["to_outlet_id"],
        "transfer_date": payload.get("transfer_date")
            or _biz_today(),
        "lines": lines,
        **dual("total_value", sum(ln["total_cost_sen"] for ln in lines)),
        "notes": payload.get("notes"),
        "status": "draft",
        "movement_out_ids": [], "movement_in_ids": [],
        "created_at": _now(), "updated_at": _now(), "deleted_at": None,
        "created_by": user["id"], **mark("transfers"),
    }
    await db.transfers.insert_one(doc)
    await audit_log(user_id=user["id"], entity_type="transfer",
                    entity_id=doc["id"], action="create")
    return serialize(doc)


async def send_transfer(id_: str, *, user: dict) -> dict:
    db = get_db()
    t = await db.transfers.find_one({"id": id_, "deleted_at": None})
    if not t:
        raise NotFoundError("Transfer")
    async with stock_lock(db, t.get("from_outlet_id", ""), [ln["item_id"] for ln in t.get("lines", [])]):
        sent = await _send_transfer_locked(id_, user=user)
    await transfer_shortage.notify_sent(sent, user)
    return sent


async def _send_transfer_locked(id_: str, *, user: dict) -> dict:
    db = get_db()
    t = await db.transfers.find_one({"id": id_, "deleted_at": None})
    if not t:
        raise NotFoundError("Transfer")
    if t["status"] != "draft":
        raise ConflictError(moved_on("Kiriman ini", t["status"], "tidak bisa dikirim lagi"))
    # Negative-stock guard: cannot send more than on-hand at the source outlet.
    await _assert_can_decrement(
        db, t["from_outlet_id"],
        [(ln["item_id"], ln.get("item_name"), float(ln.get("qty", 0) or 0)) for ln in t["lines"]],
    )
    done: dict = {}
    async with claimed("transfers", id_, "draft", "sending", "in_transit", done_fields=done,
                       message="Transfer sedang/sudah dikirim — muat ulang halaman") as cur:
        async def _write():
            movs = await inv_val.record_movements([{
                "item_id": ln["item_id"], "item_name": ln.get("item_name"), "outlet_id": cur["from_outlet_id"],
                "movement_date": cur["transfer_date"], "movement_type": MT.TRANSFER_OUT,
                "qty": -float(ln.get("qty", 0)), "unit": ln.get("unit"),
                "ref_type": "transfer", "ref_id": id_, "created_by": user["id"]} for ln in cur["lines"]])
            lines = []
            for ln, m in zip(cur["lines"], movs):
                # ADR-0013: alokasi batch FEFO toko asal dibawa ke tujuan saat diterima / ke asal saat batal
                lines.append({**ln, "unit_cost": m["unit_cost"], **dual("total_cost", -m["total_cost_sen"]),
                              **({"batches": m["batches"]} if m.get("batches") else {})})
            sent = {**cur, "lines": lines, **dual("total_value", sum(ln["total_cost_sen"] for ln in lines))}
            try:
                je = await journal_service.post_for_transfer(sent, stage="send", user_id=user["id"])
            except BaseException:
                if not tx_active():
                    await inv_val.reverse_movements(ids=[m["id"] for m in movs], hard=True)
                raise
            await inv_val.link_journal([m["id"] for m in movs], (je or {}).get("id"))
            return movs, sent, je
        movs, sent, je = await run_in_transaction(_write)
        done.update({"sent_at": _now(), "sent_by": user["id"], "lines": sent["lines"],
                     **dual("total_value", sent["total_value_sen"]),
                     "journal_entry_send_id": (je or {}).get("id"), "movement_out_ids": [m["id"] for m in movs]})
    await audit_log(user_id=user["id"], entity_type="transfer", entity_id=id_, action="send")
    return serialize(await db.transfers.find_one({"id": id_}))


def _received_qty(t: dict, payload_lines: Optional[list[dict]]) -> list[float]:
    """Qty diterima per baris (satuan dasar). Tanpa rincian = diterima penuh."""
    sent = [float(ln.get("qty") or 0) for ln in t["lines"]]
    if not payload_lines:
        return sent
    got = list(sent)
    seen: set[int] = set()
    for p in payload_lines:
        idx = p.get("line_index")
        if idx is None:
            idx = next((i for i, ln in enumerate(t["lines"]) if ln.get("item_id") == p.get("item_id") and i not in seen), None)
        try:
            idx = int(idx)
        except (TypeError, ValueError):
            raise ValidationError(f"Item {p.get('item_id')} tidak ada di transfer", field="lines")
        if not 0 <= idx < len(sent):
            raise ValidationError("Baris transfer tidak dikenal", field="lines")
        try:
            q = float(p.get("qty_received"))
        except (TypeError, ValueError):
            raise ValidationError("qty_received harus angka", field="qty_received")
        if q < 0 or q > sent[idx] + EPS:
            raise ValidationError(f"Qty diterima baris {idx + 1} harus 0–{angka(sent[idx], 3)}", field="qty_received")
        got[idx] = q
        seen.add(idx)
    return got


async def receive_transfer(id_: str, *, user: dict, lines: Optional[list[dict]] = None,
                           notes: Optional[str] = None, reason: Optional[str] = None) -> dict:
    """Terima transfer dalam perjalanan, bukan oleh pembuat/pengirimnya (M-196). `lines` opsional [{line_index|item_id,
    qty_received}] — kurang dari qty kirim = alasan wajib (`reason`, atau `notes`). Sampai batas: Dr loss_breakage / Cr dalam
    perjalanan; di atasnya menunggu manajer gudang (M-197, `_inventory/transfer_shortage.py`)."""
    db = get_db()
    t = await db.transfers.find_one({"id": id_, "deleted_at": None})
    if not t:
        raise NotFoundError("Transfer")
    if t["status"] not in ("in_transit", "sent"):
        raise ConflictError("Kiriman ini belum dikirim toko asalnya, jadi belum bisa diterima." if t["status"] == "draft"
                            else moved_on("Kiriman ini", t["status"], "tidak bisa diterima lagi"))
    transfer_shortage.assert_receiver(t, user)
    got = _received_qty(t, lines)
    done: dict = {}
    async with claimed("transfers", id_, ("in_transit", "sent"), "receiving", "received", done_fields=done,
                       message="Transfer sedang/sudah diterima — muat ulang halaman") as cur:
        new_lines = []
        for ln, q in zip(cur["lines"], got):
            sent_val = read_cents(ln, "total_cost")
            sent_qty = float(ln.get("qty") or 0)
            recv_val = sent_val if abs(q - sent_qty) <= EPS else prorate(sent_val, q, sent_qty) if sent_qty else 0
            new_lines.append({**ln, "qty_received": q, "qty_short": round(sent_qty - q, 6),
                              **dual("received_value", recv_val), **dual("short_value", sent_val - recv_val)})
        shortage = await transfer_shortage.assess(cur, new_lines, user, reason or notes)
        recv = {**cur, "lines": new_lines, **shortage}

        async def _write():
            movs = await inv_val.record_movements([{
                "item_id": ln["item_id"], "item_name": ln.get("item_name"), "outlet_id": cur["to_outlet_id"],
                "movement_date": cur["transfer_date"], "movement_type": MT.TRANSFER_IN,
                "qty": ln["qty_received"], "unit": ln.get("unit"), "total_cost_sen": ln["received_value_sen"],
                "ref_type": "transfer", "ref_id": id_, "created_by": user["id"],
                **inv_batches.carry_spec(ln.get("batches"), ln["qty_received"])}
                for ln in new_lines if ln["qty_received"] > EPS])
            try:
                je = await journal_service.post_for_transfer(recv, stage="receive", user_id=user["id"])
            except BaseException:
                if not tx_active():
                    await inv_val.reverse_movements(ids=[m["id"] for m in movs], hard=True)
                raise
            await inv_val.link_journal([m["id"] for m in movs], (je or {}).get("id"))
            return movs, je
        movs, je = await run_in_transaction(_write)
        done.update({"received_at": _now(), "received_by": user["id"], "lines": new_lines,
                     **dual("shortage_value", sum(ln["short_value_sen"] for ln in new_lines)),
                     "journal_entry_receive_id": (je or {}).get("id"), "movement_in_ids": [m["id"] for m in movs],
                     **shortage, **({"receive_notes": notes} if notes else {})})
    await audit_log(user_id=user["id"], entity_type="transfer", entity_id=id_, action="receive")
    after = await db.transfers.find_one({"id": id_})
    if shortage.get("shortage_status") == "awaiting_approval":
        await transfer_shortage.ask_approvers(after)
    return await transfer_shortage.view(after, user)


async def cancel_transfer(id_: str, *, user: dict, reason: Optional[str] = None) -> dict:
    """Batal transfer: draft → cancelled (tanpa efek); in_transit → cancelled, barang kembali ke toko asal pada nilai
    kirim (Dr persediaan asal / Cr dalam perjalanan)."""
    db = get_db()
    t = await db.transfers.find_one({"id": id_, "deleted_at": None})
    if not t:
        raise NotFoundError("Transfer")
    if not (reason or "").strip():
        raise ValidationError("Alasan pembatalan wajib diisi", field="reason")
    base = {"cancelled_at": _now(), "cancelled_by": user["id"], "cancel_reason": reason.strip()}
    if t["status"] == "draft":
        await claim_transition("transfers", id_, "draft", "cancelled", set_fields=base,
                               message="Transfer sudah berubah status — muat ulang halaman")
    elif t["status"] in ("in_transit", "sent"):
        done: dict = dict(base)
        async with claimed("transfers", id_, ("in_transit", "sent"), "cancelling", "cancelled", done_fields=done,
                           message="Transfer sedang diproses — muat ulang halaman") as cur:
            async def _write():
                movs = await inv_val.record_movements([{
                    "item_id": ln["item_id"], "item_name": ln.get("item_name"), "outlet_id": cur["from_outlet_id"],
                    "movement_date": _biz_today(), "movement_type": MT.TRANSFER_IN, "qty": float(ln.get("qty") or 0),
                    "unit": ln.get("unit"), "total_cost_sen": read_cents(ln, "total_cost"), "note": "Batal transfer",
                    "ref_type": "transfer", "ref_id": id_, "created_by": user["id"],
                    **inv_batches.carry_spec(ln.get("batches"), float(ln.get("qty") or 0))} for ln in cur["lines"]])
                try:
                    je = await journal_service.post_for_transfer({**cur, "transfer_date": _biz_today()}, stage="cancel",
                                                                 user_id=user["id"])
                except BaseException:
                    if not tx_active():
                        await inv_val.reverse_movements(ids=[m["id"] for m in movs], hard=True)
                    raise
                await inv_val.link_journal([m["id"] for m in movs], (je or {}).get("id"))
                return movs, je
            movs, je = await run_in_transaction(_write)
            done.update({"journal_entry_cancel_id": (je or {}).get("id"), "movement_return_ids": [m["id"] for m in movs]})
    else:
        raise ConflictError("Transfer ini sudah diterima atau dibatalkan, jadi tidak bisa dibatalkan lagi. Muat ulang halaman.")
    await audit_log(user_id=user["id"], entity_type="transfer", entity_id=id_, action="cancel")
    return serialize(await db.transfers.find_one({"id": id_}))


# =================== ADJUSTMENT ===================

def _gain_loss(values_sen) -> tuple[int, int]:
    """(Σ nilai positif, Σ |nilai negatif|) dalam sen — dasar jurnal per arah & tier persetujuan."""
    vals = list(values_sen)
    return sum(v for v in vals if v > 0), -sum(v for v in vals if v < 0)


async def list_adjustments(
    *, outlet_ids: Optional[list[str]] = None, status: Optional[str] = None,
    page: int = 1, per_page: int = 20,
):
    db = get_db()
    q: dict = {"deleted_at": None}
    if outlet_ids is not None:
        q["outlet_id"] = {"$in": outlet_ids}
    if status:
        q["status"] = status
    skip = (page - 1) * per_page
    items = await db.adjustments.find(q).sort([("created_at", -1)]).skip(skip).limit(per_page).to_list(per_page)
    total = await db.adjustments.count_documents(q)
    return [serialize(d) for d in items], {"page": page, "per_page": per_page, "total": total}


def _check_direction(reason: str, direction: Optional[str], lines: list[dict]) -> None:
    """M-193: bahan terbuang/rusak/kedaluwarsa selalu mengurangi stok; `direction` ("in"/"out", opsional) harus searah
    dengan tanda jumlah. Dulu tanda minus yang lupa diketik membuat bahan yang dibuang menambah stok."""
    waste = reason in MT.WASTE_REASONS
    if waste and direction == "in":
        raise ValidationError(f"Alasan {MT.reason_label(reason)} selalu mengurangi stok. Pilih alasan Koreksi (correction) "
                              "bila stok memang harus ditambah.", field="direction")
    want = "out" if waste else direction
    for idx, ln in enumerate(lines):
        qty = float(ln["qty_delta"])
        if want == "out" and qty > 0:
            why = f"Alasan {MT.reason_label(reason)} selalu mengurangi stok" if waste else "Jenis yang dipilih mengurangi stok"
            raise ValidationError(f"Baris {idx + 1}: {why}, jadi jumlah {ln.get('item_name') or 'barang'} harus minus "
                                  f"(-{angka(qty, 3)}). Pilih koreksi tambah bila stok memang harus ditambah.", field="qty_delta")
        if want == "in" and qty < 0:
            raise ValidationError(f"Baris {idx + 1}: jenis yang dipilih menambah stok, tetapi jumlah "
                                  f"{ln.get('item_name') or 'barang'} minus ({angka(qty, 3)}).", field="qty_delta")


async def create_adjustment(payload: dict, *, user: dict, auto_approve: bool = False, waste: Optional[dict] = None) -> dict:
    """L-15 / E-22 (A2-04): harga dari klien DIABAIKAN — tiap baris dinilai rata-rata tertimbang toko; `total_value`
    = Σ |nilai baris| (dasar tier persetujuan; dulu nilai bersih sehingga baris −/+ saling menghapus → Tier 1).
    Arah jumlah diperiksa terhadap alasan (`_check_direction`, M-193). `waste` = field catatan bahan terbuang dari toko
    (M-194): diputus `_inventory/store_waste.py`, bukan matriks persetujuan."""
    db = get_db()
    require_fields(payload, "outlet_id")
    if not payload.get("lines"):
        raise ValidationError("Minimal 1 line")
    reason = MT.normalize_reason(payload.get("reason"))
    if not reason:
        raise ValidationError("Alasan wajib diisi", field="reason")
    lines = await _base_lines(payload["lines"], qty_field="qty_delta", allow_negative=True)
    _check_direction(reason, payload.get("direction"), lines)
    await inv_batches.check_lines(payload["outlet_id"], lines)  # L-48: batch yang ditunjuk (mis. buang kedaluwarsa)
    for ln in lines:
        ln["unit_cost"] = await inv_val.unit_cost(payload["outlet_id"], ln["item_id"])  # estimasi; final saat posting
        ln.update(dual("total_cost", inv_val.amount_sen(ln["qty_delta"], ln["unit_cost"])))
    doc_no = await next_doc_no("ADJ")
    gain, loss = _gain_loss(ln["total_cost_sen"] for ln in lines)
    doc = {
        "id": str(uuid.uuid4()), "doc_no": doc_no,
        "outlet_id": payload["outlet_id"],
        "adjustment_date": payload.get("adjustment_date")
            or _biz_today(),
        "reason": reason,
        "lines": lines,
        **dual("total_value", gain + loss),
        **dual("net_value", gain - loss),
        **dual("gain_value", gain), **dual("loss_value", loss),
        "valuation_method": "moving_weighted_average",
        "notes": payload.get("notes"),
        "status": "approved" if auto_approve else "submitted",
        "approved_by": user["id"] if auto_approve else None,
        "approved_at": _now() if auto_approve else None,
        "journal_entry_id": None, "movement_ids": [], "posted_at": None,
        "created_at": _now(), "updated_at": _now(), "deleted_at": None,
        "created_by": user["id"], **mark("adjustments"), **(waste or {}),
    }
    await db.adjustments.insert_one(doc)
    if auto_approve:
        doc = await _post_adjustment_movements(doc, user=user)
    await audit_log(user_id=user["id"], entity_type="adjustment",
                    entity_id=doc["id"], action="create")
    if doc.get("status") in ("submitted", "awaiting_approval") and not waste:
        try:
            state = await approval_service.evaluate("stock_adjustment", serialize(doc))
            await approval_service.notify_pending_approvers(
                "stock_adjustment", serialize(doc), state=state, triggered_by=user,
            )
        except Exception:  # noqa: BLE001
            pass
    return serialize(doc)


async def approve_adjustment(id_: str, *, user: dict, note: str | None = None) -> dict:
    """Approve via multi-tier engine. When engine completes, post movements & JE."""
    db = get_db()
    adj = await db.adjustments.find_one({"id": id_, "deleted_at": None})
    if not adj:
        raise NotFoundError("Adjustment")
    if adj["status"] not in ("submitted", "awaiting_approval", "draft"):
        raise ValidationError(moved_on("Dokumen ini", adj["status"], "tidak bisa disetujui lagi"))
    wrong = next((ln for ln in adj["lines"] if MT.normalize_reason(adj.get("reason")) in MT.WASTE_REASONS
                  and float(ln.get("qty_delta") or 0) > 0), None)
    if wrong:      # pengajuan sebelum M-193: bahan terbuang yang menambah stok
        raise ValidationError(f"Pengajuan ini terbalik: {MT.reason_label(adj['reason'])} tetapi menambah stok "
                              f"{wrong.get('item_name') or 'barang'}. Tolak, lalu buat ulang.", field="qty_delta")
    async with stock_lock(db, adj["outlet_id"], _reduced_items(adj)):    # opname tidak bisa membukukan barangnya di tengah-tengah
        await opname_approval.assert_not_counted(adj)
        res = await approval_service.approve("stock_adjustment", id_, user=user, note=note)
        entity = res["entity"]
        # If engine just completed (status == approved), post side-effects (sekali — klaim atomik di _post_*)
        if entity.get("status") == "approved" and not entity.get("journal_entry_id") and not entity.get("posted_at"):
            entity = await _post_adjustment_movements_locked(entity, user=user)
    await audit_log(user_id=user["id"], entity_type="adjustment", entity_id=id_, action="approve_step")
    return serialize(entity)


async def reject_adjustment(id_: str, *, user: dict, reason: str) -> dict:
    res = await approval_service.reject("stock_adjustment", id_, user=user, reason=reason)
    return res["entity"]


async def get_adjustment_approval_state(id_: str, *, user: dict | None = None) -> dict:
    db = get_db()
    adj = await db.adjustments.find_one({"id": id_, "deleted_at": None})
    if not adj:
        raise NotFoundError("Adjustment")
    return await approval_service.with_viewer("stock_adjustment", serialize(adj), user)


def _reduced_items(adj: dict) -> list[str]:
    return [ln["item_id"] for ln in adj["lines"] if float(ln.get("qty_delta", 0) or 0) < 0]


async def _post_adjustment_movements(adj: dict, *, user: dict) -> dict:
    async with stock_lock(get_db(), adj["outlet_id"], _reduced_items(adj)):
        return await _post_adjustment_movements_locked(adj, user=user)


async def _post_adjustment_movements_locked(adj: dict, *, user: dict, waiting: str = "approved",
                                            extra: Optional[dict] = None) -> dict:
    """A2-02/L-15: klaim approved(belum terposting) → posting → approved; mutasi dinilai rata-rata berjalan & JE per arah
    (untung: Dr persediaan / Cr variance; rugi: Dr loss_breakage / Cr persediaan) dalam satu transaksi. `waiting` = status
    asal (bahan terbuang M-194: langsung dari `submitted`, jadi bila gagal catatannya tetap menunggu)."""
    db = get_db()
    # Phase 3 hardening — block if target period locked
    from services._period import derive_period_from_date, assert_period_unlocked
    target_period = derive_period_from_date(adj.get("adjustment_date"))
    if target_period:
        await assert_period_unlocked(target_period, action="post Adjustment")
    # Negative-stock guard: a downward adjustment cannot exceed on-hand (no negative physical stock).
    neg_needs = [
        (ln["item_id"], ln.get("item_name"), -float(ln.get("qty_delta", 0) or 0))
        for ln in adj["lines"] if float(ln.get("qty_delta", 0) or 0) < 0
    ]
    if neg_needs:
        await _assert_can_decrement(db, adj["outlet_id"], neg_needs)
    done: dict = {}
    try:
        async with claimed("adjustments", adj["id"], waiting, "posting", "approved", done_fields=done,
                           extra_filter={"journal_entry_id": None, "posted_at": None},
                           message="Penyesuaian sedang/sudah diposting — muat ulang halaman") as cur:
            async def _write():
                movs = await inv_val.record_movements([{
                    "item_id": ln["item_id"], "item_name": ln.get("item_name"), "outlet_id": cur["outlet_id"],
                    "movement_date": cur["adjustment_date"], "movement_type": MT.ADJUSTMENT,
                    "qty": float(ln.get("qty_delta", 0) or 0), "unit": ln.get("unit"), "reason": cur.get("reason"),
                    "ref_type": "adjustment", "ref_id": cur["id"], "created_by": user["id"],
                    **inv_batches.line_fields(ln)} for ln in cur["lines"]])  # ADR-0013: baris boleh menunjuk batch
                by_item = iter(movs)
                lines = []
                for ln in cur["lines"]:
                    if abs(float(ln.get("qty_delta", 0) or 0)) <= EPS:
                        lines.append(ln)
                        continue
                    m = next(by_item)
                    lines.append({**ln, "unit_cost": m["unit_cost"], **dual("total_cost", m["total_cost_sen"])})
                gain, loss = _gain_loss(read_cents(ln, "total_cost") for ln in lines)
                posted = {**cur, "lines": lines, **dual("gain_value", gain), **dual("loss_value", loss),
                          **dual("net_value", gain - loss)}
                try:
                    je = await journal_service.post_for_adjustment(posted, user_id=user["id"])
                except BaseException:
                    if not tx_active():
                        await inv_val.reverse_movements(ids=[m["id"] for m in movs], hard=True)
                    raise
                await inv_val.link_journal([m["id"] for m in movs], (je or {}).get("id"))
                return movs, posted, je
            movs, posted, je = await run_in_transaction(_write)
            done.update({"approved_by": cur.get("approved_by") or user["id"], "approved_at": cur.get("approved_at") or _now(),
                         "movement_ids": [m["id"] for m in movs], "lines": posted["lines"],
                         **dual("gain_value", posted["gain_value_sen"]), **dual("loss_value", posted["loss_value_sen"]),
                         **dual("net_value", posted["net_value_sen"]),
                         **dual("posted_value", posted["gain_value_sen"] + posted["loss_value_sen"]),
                         "journal_entry_id": (je or {}).get("id"), "posted_at": _now(), **(extra or {})})
    except ConflictError:
        cur = await db.adjustments.find_one({"id": adj["id"]})
        if cur and cur.get("posted_at") and waiting == "approved":
            return cur  # klik ganda/persetujuan paralel: sudah diposting oleh permintaan lain
        raise
    return await db.adjustments.find_one({"id": adj["id"]})


# =================== OPNAME ===================

_OPNAME_CLOSED = "Sesi opname ini sudah diajukan atau dibatalkan, jadi hitungannya tidak bisa diubah lagi. Muat ulang halaman."


async def list_opname(*, outlet_ids: Optional[list[str]] = None,
                       status: Optional[str] = None,
                       page: int = 1, per_page: int = 20):
    db = get_db()
    q: dict = {"deleted_at": None}
    if outlet_ids is not None:
        q["outlet_id"] = {"$in": outlet_ids}
    if status:
        q["status"] = {"$in": list(OpnameStatus.BOOKED)} if status in OpnameStatus.BOOKED else status
    skip = (page - 1) * per_page
    items = await db.opname_sessions.find(q).sort([("created_at", -1)]).skip(skip).limit(per_page).to_list(per_page)
    total = await db.opname_sessions.count_documents(q)
    return [opname_approval.plain(d) for d in items], {"page": page, "per_page": per_page, "total": total}


async def get_opname(id_: str, *, user: Optional[dict] = None) -> dict:
    db = get_db()
    sess = await db.opname_sessions.find_one({"id": id_, "deleted_at": None})
    if not sess:
        raise NotFoundError("Opname session")
    return await _opname_view(sess, user)


async def _opname_view(sess: dict, user: Optional[dict] = None) -> dict:
    """Sesi opname untuk layar hitung + batas "selisih besar" yang juga dipakai server (`_inventory/opname_check.py`),
    siapa mengerjakan apa, batas pengesahan, dan keputusan yang boleh diambil `user` (`_inventory/opname_approval.py`)."""
    return {**await opname_approval.view(sess, user), "large_variance_rule": dict(opname_check.RULE)}


async def start_opname(payload: dict, *, user: dict) -> dict:
    require_fields(payload, "outlet_id")
    db = get_db()
    outlet_id = payload["outlet_id"]
    today = _biz_today()
    period = payload.get("period") or today[:7]
    await opname_booking.assert_choosable(period)
    # Snapshot system stock for this outlet
    rows, _ = await stock_balance(outlet_id=outlet_id, per_page=10 ** 7)
    rows = [r for r in rows if r["item_id"]]
    # ADR-0013 (F4-B): item terlacak dihitung per batch — snapshot qty sisa tiap batch toko ini
    snap = await inv_batches.opname_snapshot(outlet_id, [r["item_id"] for r in rows])
    lines = []
    for r in rows:
        lines.append({
            "item_id": r["item_id"], "item_name": r.get("item_name"),
            "system_qty": r["qty"], "counted_qty": None,
            "variance": 0, "unit": r.get("unit"),
            "unit_cost": r.get("avg_cost") or 0,
            **dual("variance_value", 0), "notes": None, "counted_at": None,
            **({"batches": snap[r["item_id"]]} if r["item_id"] in snap else {}),
        })
    doc_no = await next_doc_no("OPN")
    doc = {
        "id": str(uuid.uuid4()), "doc_no": doc_no,
        "outlet_id": outlet_id, "period": period,
        # tanggal pembukuan (bulan lalu = hari terakhirnya, diperbarui saat diajukan); hari menghitungnya terpisah
        "opname_date": opname_booking.booking_date(period), "counted_on": today,
        "status": "in_progress",
        "counted_by_user_ids": [user["id"]],
        "lines": lines,
        **dual("total_variance_value", 0),
        "total_items": len(lines), "counted_items": 0,
        "notes": payload.get("notes"),
        "submitted_at": None, "submitted_by": None,
        "approved_at": None, "approved_by": None,
        "journal_entry_id": None, "movement_ids": [],
        "created_at": _now(), "updated_at": _now(), "deleted_at": None,
        "created_by": user["id"], **mark("opname_sessions"),
    }
    await db.opname_sessions.insert_one(doc)
    await audit_log(user_id=user["id"], entity_type="opname",
                    entity_id=doc["id"], action="start")
    return serialize(doc)


async def set_opname_period(id_: str, period: str, *, user: dict) -> dict:
    """Ganti periode sesi yang masih dihitung (salah pilih, atau buku bulannya keburu ditutup). Hitungannya tetap."""
    db = get_db()
    await opname_booking.assert_choosable(period)
    cur = await db.opname_sessions.find_one({"id": id_, "deleted_at": None}, {"_id": 0, "period": 1})
    if not cur:
        raise NotFoundError("Opname")
    res = await db.opname_sessions.update_one({"id": id_, "status": "in_progress", "deleted_at": None}, {"$set": {
        "period": period, "opname_date": opname_booking.booking_date(period), "updated_at": _now()}})
    if not res.matched_count:
        raise ConflictError(_OPNAME_CLOSED)
    await audit_log(user_id=user["id"], entity_type="opname_session", entity_id=id_, action="change_period",
                    before={"period": cur["period"]}, after={"period": period})
    return await _opname_view(await db.opname_sessions.find_one({"id": id_}))


def _counted(upd: dict) -> Optional[float]:
    """L-39 / A2-12 (E-44): hitungan fisik wajib angka ≥ 0 (dulu −5 diterima → selisih palsu & jurnal HPP)."""
    v = upd.get("counted_qty")
    if v is None or v == "":
        return None
    try:
        q = float(v)
    except (TypeError, ValueError):
        raise ValidationError("Hitungan fisik harus angka", field="counted_qty")
    if q != q or q < 0:
        raise ValidationError("Hitungan fisik tidak boleh negatif", field="counted_qty")
    return q


def _batch_row(cur: dict, upd: dict, item: Optional[dict]) -> dict:
    """Baris batch sesi opname yang ditunjuk `upd` (`batch_id`, atau nomor batch + kedaluwarsa). Batch yang baru
    ditemukan saat hitung (belum ada di snapshot) ditambahkan dengan qty sistem 0 — wajib nomor/tanggal sesuai flag
    pelacakan item (seperti GR)."""
    if not inv_batches.is_tracked(item):
        raise ValidationError(f"Item {cur.get('item_name') or cur['item_id']} tidak dilacak per batch — "
                              "hitung per item (tanpa batch)", field="batch_id")
    rows = cur.setdefault("batches", [])
    bid = inv_batches.norm_batch_id(upd.get("batch_id"))
    bno, exp = inv_batches.norm_batch_no(upd.get("batch_no")), inv_batches.norm_expiry(upd.get("expiry_date"))
    if bid:
        hit = next((b for b in rows if b.get("batch_id") == bid), None)
        if not hit:
            raise ValidationError("Batch tidak ada di sesi opname ini", field="batch_id")
        return hit
    key = inv_batches.batch_key(bno, exp)
    hit = next((b for b in rows if inv_batches.batch_key(b.get("batch_no"), b.get("expiry_date")) == key), None)
    if hit:
        return hit
    name = item.get("name") or item["id"]
    if item.get("track_batch") and not bno:
        raise ValidationError(f"Nomor batch {name} wajib diisi (item dilacak per batch)", field="batch_no")
    if item.get("track_expiry") and not exp:
        raise ValidationError(f"Tanggal kedaluwarsa {name} wajib diisi (item dilacak kedaluwarsa)", field="expiry_date")
    hit = {"batch_id": None, "batch_no": bno, "expiry_date": exp, "system_qty": 0.0, "counted_qty": None, "variance": 0}
    rows.append(hit)
    return hit


def _roll_up_batches(cur: dict) -> None:
    """Hitungan item terlacak = Σ batch (batch belum dihitung dianggap sama dengan sistem); selisih = Σ selisih batch."""
    rows = cur.get("batches") or []
    if not any(b.get("counted_qty") is not None for b in rows):
        cur.update({"counted_qty": None, "variance": 0})
        return
    for b in rows:
        b["variance"] = round(float(b["counted_qty"]) - float(b.get("system_qty") or 0), 6) \
            if b.get("counted_qty") is not None else 0
    cur["variance"] = round(sum(float(b["variance"]) for b in rows), 6)
    cur["counted_qty"] = round(float(cur.get("system_qty") or 0) + cur["variance"], 6)


async def update_opname_lines(id_: str, lines: list[dict], *, user: dict) -> dict:
    """Simpan progres hitung. Item terlacak (ADR-0013): baris membawa `batch_id` (dari snapshot) atau `batch_no`
    [+ `expiry_date`] (batch yang baru ditemukan) — qty per batch; hitungan item = Σ batch. Hitungan tingkat item
    untuk item yang punya baris batch ditolak (selisih harus jatuh ke batch yang dihitung, bukan FEFO buta)."""
    db = get_db()
    if not isinstance(lines, list):
        raise ValidationError("lines harus berupa daftar", field="lines")
    counted_in = [_counted(u) if isinstance(u, dict) else None for u in lines]  # validasi dulu, sebelum menulis
    sess = await db.opname_sessions.find_one({"id": id_, "deleted_at": None})
    if not sess:
        raise NotFoundError("Opname")
    if sess["status"] != "in_progress":
        raise ConflictError(_OPNAME_CLOSED)
    by_item = {ln["item_id"]: ln for ln in sess["lines"]}
    upd_ids = {u.get("item_id") for u in lines if isinstance(u, dict) and u.get("item_id")}
    items = {d["id"]: d async for d in db.items.find(
        {"id": {"$in": list(upd_ids)}, "deleted_at": None},
        {"_id": 0, "id": 1, "name": 1, "unit_default": 1, "track_batch": 1, "track_expiry": 1})} if upd_ids else {}
    # pembanding hitungan = stok saat dihitung, bukan saat sesi dimulai
    now_counted = {u["item_id"] for u, q in zip(lines, counted_in) if q is not None and u.get("item_id")}
    on_hand = {r["item_id"]: r["qty"] for r in await inv_val.stock_rows(
        outlet_id=sess["outlet_id"], item_ids=sorted(now_counted))} if now_counted else {}
    for upd, counted in zip(lines, counted_in):
        if not isinstance(upd, dict) or not upd.get("item_id"):
            continue
        if upd["item_id"] not in by_item:
            it = items.get(upd["item_id"])
            if not it:
                continue
            by_item[upd["item_id"]] = {
                "item_id": it["id"], "item_name": it.get("name"), "system_qty": 0.0,
                "counted_qty": None, "variance": 0, "unit": it.get("unit_default"),
                "unit_cost": await inv_val.unit_cost(sess["outlet_id"], it["id"]),
                **dual("variance_value", 0), "notes": None, "counted_at": None,
            }
        cur = by_item[upd["item_id"]]
        if counted is not None:
            cur["system_qty"] = on_hand.get(upd["item_id"], 0.0)
        if any(upd.get(f) for f in inv_batches.LINE_FIELDS):
            row = _batch_row(cur, upd, items.get(upd["item_id"]))
            if "counted_qty" in upd:
                row.update({"counted_qty": counted, "counted_at": _now()})
                if counted is not None:
                    row["system_qty"] = (await inv_batches.opname_current(sess["outlet_id"], cur["item_id"], row))[1]
                opname_approval.unfreeze(cur, row)
                _roll_up_batches(cur)
                cur["counted_at"] = _now()
        elif counted is not None:
            if cur.get("batches"):
                raise ValidationError(f"Item {cur.get('item_name') or cur['item_id']} dilacak per batch — isi "
                                      "hitungan per batch", field="batch_id")
            cur["counted_qty"] = counted
            cur["variance"] = cur["counted_qty"] - float(cur["system_qty"])
            cur["counted_at"] = _now()
            opname_approval.unfreeze(cur)
        elif "counted_qty" in upd and not cur.get("batches"):   # dikosongkan lagi = belum dihitung (salah isi baris)
            cur.update({"counted_qty": None, "variance": 0, "counted_at": None})
            opname_approval.unfreeze(cur)
        if "notes" in upd:
            cur["notes"] = upd["notes"]
    new_lines = [{**ln, **dual("variance_value", inv_val.amount_sen(ln.get("variance") or 0, ln.get("unit_cost")))}
                 for ln in by_item.values()]
    counted = opname_check.counted_items(new_lines)
    total_var_value = sum(ln["variance_value_sen"] for ln in new_lines)
    res = await db.opname_sessions.update_one(
        {"id": id_, "status": "in_progress", "deleted_at": None},   # A2-12: tidak menimpa sesi yang sudah disubmit
        {"$set": {"lines": new_lines, "counted_items": counted, **({"counted_on": _biz_today()} if now_counted else {}),
                  **dual("total_variance_value", total_var_value), "updated_at": _now()},
         # M-188: semua yang mengisi hitungan tercatat — tidak satu pun boleh mengesahkan opname ini
         **({"$addToSet": {"counted_by_user_ids": user["id"]}} if now_counted else {})},
    )
    if not res.matched_count:
        raise ConflictError("Sesi opname sudah disubmit/berubah — muat ulang halaman")
    return await _opname_view(await db.opname_sessions.find_one({"id": id_}))


async def _batch_at_submit(outlet_id: str, item_id: str, row: dict, moved: dict[str, float]) -> dict:
    """Baris batch terhitung → selisih terhadap qty sisa batch itu saat dihitung (`moved` = keluar-masuk sesudahnya)."""
    if row.get("counted_qty") is None:
        return row
    bid, now = await inv_batches.opname_current(outlet_id, item_id, row)
    now = round(now - moved.get(bid, 0.0), 6)
    if row.get("frozen_system_qty") is not None:      # hitungan lama sesudah ditolak: pembandingnya tetap stok saat itu
        now = float(row["frozen_system_qty"])
    return {**row, "batch_id": bid, "system_qty_at_submit": now, "variance": round(float(row["counted_qty"]) - now, 4)}


def _opname_specs(sess: dict, lines: list[dict], user: dict) -> list[tuple[str, dict]]:
    """Spesifikasi mutasi `opname_diff`: satu per item (tidak terlacak), atau satu per BATCH terhitung yang berselisih
    dengan `batch_id` (batch baru: nomor + kedaluwarsa) — `record_movements` mengambil/menambah batch itu persis. Bertanggal
    `opname_date`; `_dated_specs` memecah yang tidak mungkin terjadi per tanggal itu."""
    out = []
    for ln in lines:
        if ln.get("counted_qty") is None:
            continue
        base = {"item_id": ln["item_id"], "item_name": ln.get("item_name"), "outlet_id": sess["outlet_id"],
                "movement_date": sess["opname_date"], "movement_type": MT.OPNAME_DIFF, "unit": ln.get("unit"),
                "ref_type": "opname", "ref_id": sess["id"], "created_by": user["id"],
                **({"counted_on": sess["counted_on"]} if sess.get("counted_on") else {})}
        rows = [b for b in ln.get("batches") or [] if b.get("counted_qty") is not None]
        if rows:
            out += [(ln["item_id"], {**base, "qty": b["variance"],
                                     **({"batch_id": b["batch_id"]} if b.get("batch_id") else inv_batches.line_fields(b))})
                    for b in rows if abs(float(b.get("variance") or 0)) >= 0.001]
        elif abs(ln.get("variance", 0)) >= 0.001:
            out.append((ln["item_id"], {**base, "qty": ln["variance"]}))
    return out


async def _dated_specs(sess: dict, lines: list[dict], user: dict) -> list[tuple[str, dict]]:
    return await opname_booking.place(sess["outlet_id"], _opname_specs(sess, lines, user))


async def _lines_at_submit(sess: dict) -> tuple[list[dict], dict[str, float], dict[str, dict]]:
    """(baris sesi dengan selisih terhadap stok SAAT DIHITUNG, harga rata-rata terkini per barang, keluar-masuk sesudah
    dihitung) — satu perhitungan untuk pratinjau dan pengajuan. Stok saat dihitung = stok sekarang − yang keluar-masuk
    sesudahnya, jadi dokumen yang terlambat dicatat tetap ikut. Barang terlacak (ADR-0013, F4-B): per batch vs sisa batch itu.
    Hitungan yang tidak diubah sesudah pengajuannya ditolak tetap dibandingkan dengan stok saat pengajuan itu
    (`frozen_system_qty`, M-187)."""
    db = get_db()
    moved = await opname_booking.moved_since_count(sess)
    outlet_id = sess["outlet_id"]
    counted = [ln["item_id"] for ln in sess["lines"] if ln.get("counted_qty") is not None]
    costs = {r["item_id"]: r["avg_cost"] for r in await inv_val.stock_rows(outlet_id=outlet_id, item_ids=counted)
             if r["avg_cost"]}
    lines = []
    for ln in sess["lines"]:
        ln = dict(ln)
        if ln.get("counted_qty") is not None:
            since = moved.get(ln["item_id"]) or {"qty": 0.0, "batches": {}}
            ln["system_qty_at_submit"] = round(await _on_hand_qty(db, outlet_id, ln["item_id"]) - since["qty"], 6) \
                if ln.get("frozen_system_qty") is None else float(ln["frozen_system_qty"])
            if any(b.get("counted_qty") is not None for b in ln.get("batches") or []):
                ln["batches"] = [await _batch_at_submit(outlet_id, ln["item_id"], b, since["batches"]) for b in ln["batches"]]
                ln["variance"] = round(sum(float(b.get("variance") or 0) for b in ln["batches"]), 4)
            else:
                ln["variance"] = round(float(ln["counted_qty"]) - ln["system_qty_at_submit"], 4)
        lines.append(ln)
    return lines, costs, moved


async def opname_submit_preview(id_: str) -> dict:
    """Yang akan dibukukan bila opname diajukan sekarang: berapa barang sudah dihitung, nilai selisih, dan barang yang
    selisihnya besar (wajib dikonfirmasi satu per satu). Baca saja."""
    sess = await get_opname(id_)
    if sess["status"] != "in_progress":
        raise ConflictError(_OPNAME_CLOSED)
    await opname_booking.assert_submittable(sess)
    day = opname_booking.booking_date(sess["period"])
    lines, costs, moved = await _lines_at_submit(sess)
    counted = [ln for ln in lines if ln.get("counted_qty") is not None]
    specs = await _dated_specs({**sess, "opname_date": day}, lines, {"id": None})
    values = await inv_val.quote(sp for _, sp in specs)
    gain, loss = _gain_loss(values)
    late = [(iid, v) for (iid, sp), v in zip(specs, values) if sp["movement_date"] != day and not sp.get("price_fix")]
    limit = await opname_approval.limit_idr(sess["outlet_id"])
    return {"counted_items": opname_check.counted_items(lines), "total_items": len(lines),
            "partial_batches": opname_check.partial_lines(lines),
            "variance_items": sum(1 for ln in counted if abs(ln["variance"]) >= 0.001),
            "gain_value": cents_to_float(gain), "loss_value": cents_to_float(loss),
            "net_value": cents_to_float(gain - loss), "large": opname_check.large_lines(lines, costs),
            "abs_value": cents_to_float(gain + loss), "approval_limit_idr": limit,
            "needs_approval": opname_approval.needs_approval(gain + loss, limit),
            "unpriced": [ln.get("item_name") or ln["item_id"] for ln in counted
                         if abs(ln["variance"]) >= 0.001 and not (costs.get(ln["item_id"]) or ln.get("unit_cost"))],
            "pending_waste": await opname_approval.pending_waste(sess["outlet_id"], [ln["item_id"] for ln in counted]),
            # per tanggal berapa selisihnya dicatat; `late_*` = kekurangan yang barangnya belum ada per tanggal itu
            "period": sess["period"], "book_date": day, "today": _biz_today(), "counted_on": sess["counted_on"],
            "late_items": len({i for i, _ in late}), "late_value": cents_to_float(-sum(v for _, v in late)),
            "price_fix_value": cents_to_float(-sum(v for (_, sp), v in zip(specs, values) if sp.get("price_fix"))),
            "moved": [{"item_id": ln["item_id"], "item_name": ln.get("item_name") or ln["item_id"], "unit": ln.get("unit"),
                       "qty": moved[ln["item_id"]]["qty"]} for ln in counted
                      if ln.get("frozen_system_qty") is None and abs(moved.get(ln["item_id"], {}).get("qty", 0)) >= 0.001]}


def _listed(rows: list[dict], text) -> str:
    return "; ".join(text(r) for r in rows[:5]) + (f"; dan {len(rows) - 5} barang lain" if len(rows) > 5 else "")


def _require_confirmed(large: list[dict], partial: list[dict], confirmed: set[str]) -> None:
    """M-189: selisih besar dan batch yang tertinggal menahan pengajuan sampai dipastikan (status kembali `in_progress`).
    Keduanya disebut sekaligus: `confirmed_item_ids` berlaku per barang, jadi memastikan satu hal tidak boleh diam-diam
    meloloskan hal lain pada barang yang sama."""
    large = [r for r in large if r["item_id"] not in confirmed]
    partial = [r for r in partial if r["item_id"] not in confirmed]
    text = []
    if large:
        names = _listed(large, lambda r: f"{r['item_name']} (stok sistem {fmt_qty(r['system_qty'])}, hitungan "
                                         f"{fmt_qty(r['counted_qty'])} {r['unit'] or ''}".rstrip() + ")")
        text.append(f"Hitungan {len(large)} barang jauh dari stok sistem: {names}. Periksa letak komanya, lalu betulkan atau "
                    "konfirmasi bahwa hitungannya benar (confirmed_item_ids).")
    if partial:
        names = _listed(partial, lambda r: f"{r['item_name']} ({r['missing']} dari {r['total']} batch)")
        text.append(f"Ada batch yang belum dihitung: {names}. Isi hitungannya (0 bila sudah habis), atau pastikan batch itu memang "
                    "tidak dihitung sekarang (confirmed_item_ids).")
    if text:
        raise ConflictError(" ".join(text), code="OPNAME_LARGE_VARIANCE" if large else "OPNAME_PARTIAL_BATCHES",
                            field="confirmed_item_ids")


async def cancel_opname(id_: str, *, user: dict, reason: Optional[str] = None) -> dict:
    """S-4: batalkan sesi hitung yang belum diajukan (mis. salah pilih toko). Tidak ada stok atau jurnal yang berubah; sesi
    dan hitungannya tetap tersimpan sebagai riwayat berstatus `cancelled`."""
    reason = (reason or "").strip() or None
    after = await claim_transition(
        "opname_sessions", id_, "in_progress", "cancelled",
        set_fields={"cancelled_at": _now(), "cancelled_by": user["id"], "cancelled_reason": reason},
        message="Sesi opname ini sudah diajukan atau dibatalkan orang lain. Muat ulang halaman.")
    await audit_log(user_id=user["id"], entity_type="opname_session", entity_id=id_, action="cancel",
                    before={"status": "in_progress"}, after={"status": "cancelled"}, reason=reason)
    return await _opname_view(after)


async def book_opname(cur: dict, lines: list[dict], specs: list[tuple[str, dict]], *, user: dict, extra=None) -> dict:
    """Bukukan selisih opname (mutasi + jurnal, satu transaksi) → field dokumen. Dipakai pengajuan di bawah batas dan
    pengesahan. Jurnalnya bertanggal `opname_date`; bagian yang baru terjadi sesudah tanggal itu (`opname_booking.place`)
    dijurnal terpisah pada tanggalnya. `extra()` = tulisan lain dalam transaksi yang sama (mis. pemberitahuan lewat outbox)."""
    async def _write():
        movs = await inv_val.record_movements([sp for _, sp in specs])
        val: dict = {}
        for m in movs:                       # koreksi harga (qty 0) ikut nilainya, bukan harga satuannya
            v, uc = val.get(m["item_id"], (0, 0))
            val[m["item_id"]] = (v + m["total_cost_sen"], m["unit_cost"] if m["qty"] else uc)
        out_lines = []
        for ln in lines:
            if ln["item_id"] in val:
                v, uc = val[ln["item_id"]]
                ln = {**ln, "unit_cost": uc, **dual("variance_value", v)}
            elif ln.get("counted_qty") is not None:
                ln = {**ln, **dual("variance_value", 0)}
            out_lines.append(ln)
        # per mutasi: batch +/− pada item yang sama tetap muncul di dua arah jurnal
        gain, loss = _gain_loss(m["total_cost_sen"] for m in movs)
        posted = {**cur, "lines": out_lines, **dual("total_variance_value", gain - loss),
                  **dual("variance_gain_value", gain), **dual("variance_loss_value", loss)}
        parts = {day: [m for m in movs if m["movement_date"] == day] for day in sorted({m["movement_date"] for m in movs})}
        jes = {}
        try:
            for day, ms in parts.items():
                gain, loss = _gain_loss(m["total_cost_sen"] for m in ms)
                jes[day] = await journal_service.post_for_opname(
                    {**posted, **dual("variance_gain_value", gain), **dual("variance_loss_value", loss)},
                    user_id=user["id"], late_date=day if day != cur["opname_date"] else None)
        except BaseException:
            if not tx_active():
                await inv_val.reverse_movements(ids=[m["id"] for m in movs], hard=True)
            raise
        for day, ms in parts.items():
            await inv_val.link_journal([m["id"] for m in ms], (jes[day] or {}).get("id"))
        if extra:
            await extra()
        return movs, posted, jes
    movs, posted, jes = await run_in_transaction(_write)
    main = jes.pop(cur["opname_date"], None)
    late = next(iter(jes.items()), None)
    return {"lines": posted["lines"], **_variance_fields(posted["variance_gain_value_sen"], posted["variance_loss_value_sen"]),
            "journal_entry_id": (main or {}).get("id"), "movement_ids": [m["id"] for m in movs],
            **({"late_booked_on": late[0], "late_journal_entry_id": (late[1] or {}).get("id")} if late else {}),
            "posted_at": _now(), "posted_by": user["id"]}


def _variance_fields(gain: int, loss: int) -> dict:
    return {**dual("total_variance_value", gain - loss), **dual("variance_gain_value", gain),
            **dual("variance_loss_value", loss), **dual("variance_abs_value", gain + loss)}


async def submit_opname(id_: str, *, user: dict, confirmed_item_ids: Iterable[str] = ()) -> dict:
    """Ajukan hitungan. Nilai mutlak selisih sampai batas (`opname_approval_idr`) langsung dibukukan; di atasnya menunggu
    disahkan manajer gudang (cadangan: keuangan) dan stok belum berubah (M-187). `confirmed_item_ids` = barang berselisih
    besar yang sudah dipastikan benar (M-189), atau yang batchnya memang baru dihitung sebagian. Tanpa satu pun barang terhitung → ditolak: bulan itu tidak boleh tampak sudah
    diopname. Barang yang belum dihitung dianggap sama dengan catatan (stoknya tidak berubah). Tanggal pembukuannya mengikuti
    periode sesi (`opname_booking`) dan tetap itu bila disahkan belakangan."""
    db = get_db()
    confirmed = set(confirmed_item_ids)
    sess = await db.opname_sessions.find_one({"id": id_, "deleted_at": None})
    if not sess:
        raise NotFoundError("Opname")
    if sess["status"] != "in_progress":
        raise ConflictError(_OPNAME_CLOSED)
    await opname_booking.assert_submittable(sess)
    limit = await opname_approval.limit_idr(sess["outlet_id"])
    counted_ids = [ln["item_id"] for ln in sess["lines"] if ln.get("counted_qty") is not None]
    if not counted_ids:
        raise ValidationError("Belum ada barang yang dihitung. Isi jumlah fisik minimal satu barang, lalu ajukan lagi. "
                              "Sesi yang salah dibuka bisa dibatalkan.", code="OPNAME_NOT_COUNTED")
    async with stock_lock(db, sess["outlet_id"], counted_ids):
        done: dict = {}
        async with claimed("opname_sessions", id_, "in_progress", "submitting", OpnameStatus.POSTED, done_fields=done,
                           message="Opname sudah disubmit oleh proses lain") as cur:
            await opname_approval.assert_not_counted_elsewhere(cur)
            cur = {**cur, "opname_date": opname_booking.booking_date(cur["period"])}
            lines, costs, _ = await _lines_at_submit(cur)
            large = opname_check.large_lines(lines, costs)
            _require_confirmed(large, opname_check.partial_lines(lines), confirmed)
            sure = {r["item_id"] for r in large}
            lines = [{**ln, "variance_confirmed_by": user["id"]} if ln["item_id"] in sure else ln for ln in lines]
            specs = await _dated_specs(cur, lines, user)
            values = await inv_val.quote(sp for _, sp in specs)
            gain, loss = _gain_loss(values)
            waits = opname_approval.needs_approval(gain + loss, limit)
            done.update({"submitted_at": _now(), "submitted_by": user["id"], "approval_limit_idr": limit,
                         "opname_date": cur["opname_date"],
                         "rejected_reason": None, "approval_chain": [], "sod_user_ids": opname_approval.counters(cur, user)})
            if waits:
                # status akhir lain dari bawaan `claimed`: selisih dibekukan di baris, stok & jurnal belum disentuh
                by_item: dict[str, int] = {}
                for (iid, _), v in zip(specs, values):
                    by_item[iid] = by_item.get(iid, 0) + v
                done.update({"status": OpnameStatus.AWAITING_APPROVAL, **_variance_fields(gain, loss), "lines": [
                    {**ln, **dual("variance_value", by_item.get(ln["item_id"], 0))}
                    if ln.get("counted_qty") is not None else ln for ln in lines]})
            else:
                await opname_approval.assert_fits_stock(cur, specs)
                done.update(await book_opname(cur, lines, specs, user=user))
    await audit_log(user_id=user["id"], entity_type="opname", entity_id=id_, action="submit",
                    after={"large_variance_confirmed": large} if large else None)
    after = await db.opname_sessions.find_one({"id": id_})
    if waits:
        await opname_approval.ask_approvers(after, user)
    return await _opname_view(after, user)
