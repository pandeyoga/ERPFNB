"""Daily Close Service — Phase 8B.

Represents the end-of-day closing checklist for an outlet on a given date.
Checklist:
  1. Daily Sales validated (status=validated)
  2. Petty Cash transactions for the day are decided (none awaiting approval); balance not negative
  3. KDO/BDO/FDO orders (if any) have been submitted or cancelled (no drafts left for the day)
  4. Deposit slip attachment present — kecuali hari yang penjualannya tervalidasi "tidak ada penjualan"
  5. Uang tunai di laci sudah dihitung; selisihnya beralasan (`cash_count_service`, M-228)

The service computes status idempotently from existing data + records the
close event in `daily_close_records` with notification to finance.
"""
import asyncio
import uuid

from pymongo.errors import DuplicateKeyError
from typing import Optional

from core.audit import log as audit_log
from core.clock import date_label, local_date_str
from core.db import get_db, serialize
from core.money import cents_to_float, dual, read_cents, to_cents
from core.exceptions import ConflictError, ForbiddenError, NotFoundError, ValidationError
from services import cash_count_service, notification_service, outlet_reads, outlet_service, procurement_reads, upload_service
from services._money.spec import mark as money_mark
from core.clock import now_iso as _now_iso
from utils.rupiah import rp


NO_SALES_SLIP = "Tidak ada penjualan, slip setoran tidak diperlukan"

# Kalimat status penjualan untuk checklist toko (langkah End of Day & Penutupan Harian)
_SALES_LABELS = {"draft": "Masih draft, belum diajukan ke Finance", "submitted": "Sudah diajukan, menunggu validasi Finance",
                 "validating": "Sedang divalidasi Finance", "validated": "Tervalidasi Finance",
                 "rejected": "Ditolak Finance, perbaiki lalu ajukan ulang"}


async def _sales_check(outlet_id: str, date_str: str) -> dict:
    s = await outlet_reads.get_sales(outlet=outlet_id, on=date_str)
    if not s:
        return {"ok": False, "status": "missing", "label": "Daily sales belum dibuat",
                "sales_id": None, "sales_status": None}
    sub_status = s.get("status")
    label = _SALES_LABELS.get(sub_status, f"Status: {sub_status}")
    if s.get("reopened_reason") and sub_status in ("draft", "rejected"):      # M-462
        label = "Dibuka kembali Finance, perbaiki lalu ajukan ulang"
    if sub_status != "validated" and s.get("rejected_reason"):
        label += f" (alasan: {s['rejected_reason']})"
    return {
        "ok": sub_status == "validated",
        "status": sub_status,
        "label": label,
        "sales_id": s.get("id"),
        "grand_total": cents_to_float(read_cents(s, "grand_total")),
        "sales_status": sub_status,
        # Pernyataan toko "tidak ada penjualan" yang SUDAH diterima Finance → hari itu tidak punya setoran
        "no_sales": sub_status == "validated" and bool(s.get("no_sales")),
    }


async def _petty_cash_check(outlet_id: str, date_str: str) -> dict:
    """Transaksi hari itu yang menunggu persetujuan menahan tutup harian: menyetujuinya sesudah hari ditutup mengubah saldo
    & jurnal tanggal yang sudah dibekukan. Jalan keluarnya: setujui atau tolak (`outlet_service.reject_petty_cash`).
    Dulu memeriksa status "draft" yang tidak pernah ditulis, sehingga bagian ini selalu lolos (keputusan 2026-12-23)."""
    txns = [t for t in await outlet_reads.find_petty_cash(outlet=outlet_id, on=date_str) if t.get("status") != "rejected"]
    pending = [t for t in txns if t.get("status") in outlet_service.PETTY_CASH_PENDING_STATUSES]
    bal = cents_to_float(await outlet_service.petty_cash_balance_cents(outlet_id))
    return {
        "ok": not pending and bal >= 0,
        "label": (
            f"{len(txns)} transaksi tanggal ini, saldo Rp " + f"{bal:,.0f}".replace(",", ".") +
            ("" if not pending else f" — {len(pending)} menunggu persetujuan (setujui atau tolak dulu)") +
            ("" if bal >= 0 else " — saldo minus")
        ),
        "txn_count": len(txns),
        "balance": bal,
        "pending_count": len(pending),
    }


async def _daily_orders_check(outlet_id: str, date_str: str) -> dict:
    """Draf pesanan dapur/bar/floor hari itu menahan tutup harian. Drafnya disebut satu per satu (`drafts`) supaya bisa dibuka,
    diajukan, atau dibatalkan langsung dari checklist (M-127: dulu hanya jumlahnya, tanpa jalan keluar)."""
    orders = [p for p in await procurement_reads.find_prs(outlet=outlet_id, on=date_str, source=["kdo", "bdo", "fdo"])
              if p.get("status") != "cancelled"]
    drafts = [p for p in orders if p.get("status") == "draft"]
    if drafts:
        label = f"{len(drafts)} dari {len(orders)} pesanan masih draft. Buka, lalu ajukan atau batalkan."
    else:
        label = f"{len(orders)} pesanan tanggal ini, semua sudah diajukan" if orders else "Tidak ada pesanan tanggal ini"
    return {
        "ok": not drafts,  # any non-draft (including "none") is OK
        "label": label,
        "pr_count": len(orders),
        "draft_count": len(drafts),
        "drafts": [{"id": p["id"], "doc_no": p.get("doc_no"), "kind": p.get("source"), "items_count": len(p.get("lines") or [])}
                   for p in drafts],
    }


async def _deposit_slip_check(outlet_id: str, date_str: str, attachment_id: Optional[str] = None, *,
                              no_sales: bool = False) -> dict:
    db = get_db()
    out = {"required": not no_sales}
    if attachment_id:
        att = await db.attachments.find_one({"id": attachment_id, "deleted_at": None})
        if att:
            return {**out, "ok": True, "label": f"Slip terlampir: {att.get('filename')}", "attachment_id": attachment_id}
    # Look up any existing record for this date (perhaps already closed)
    rec = await db.daily_close_records.find_one({
        "outlet_id": outlet_id, "close_date": date_str, "deleted_at": None, "status": {"$ne": "reopened"},
    })
    if rec and rec.get("deposit_slip_attachment_id"):
        return {**out, "ok": True, "label": "Slip sudah pernah diunggah", "attachment_id": rec["deposit_slip_attachment_id"]}
    if no_sales:
        return {**out, "ok": True, "label": NO_SALES_SLIP, "attachment_id": None}
    return {**out, "ok": False, "label": "Belum upload slip setoran bank", "attachment_id": None}


async def get_status(outlet_id: str, date_str: str, *, user: dict,
                    deposit_slip_attachment_id: Optional[str] = None) -> dict:
    """Compute the full daily-close checklist + summary for outlet+date."""
    db = get_db()
    if not outlet_id:
        raise ValidationError("outlet_id wajib", field="outlet_id")
    if not date_str:
        raise ValidationError("date wajib", field="date")
    # Scope guard
    from core.security import enforce_outlet_scope  # DUP-03
    enforce_outlet_scope({**user, "permissions": sorted(await _user_perms(user))}, outlet_id or "__missing__")

    sales = await _sales_check(outlet_id, date_str)
    pc = await _petty_cash_check(outlet_id, date_str)
    orders = await _daily_orders_check(outlet_id, date_str)
    deposit = await _deposit_slip_check(outlet_id, date_str, deposit_slip_attachment_id, no_sales=bool(sales.get("no_sales")))

    laci = await cash_count_service.state(outlet_id, date_str, await outlet_reads.get_sales(outlet=outlet_id, on=date_str))

    items = [
        {"key": "sales", "title": "Daily Sales tervalidasi", **sales},
        {"key": "petty_cash", "title": "Petty Cash beres", **pc},
        {"key": "kdo_bdo", "title": "Pesanan dapur, bar, dan floor beres", **orders},
        {"key": "deposit_slip", "title": "Slip setoran bank terlampir" if deposit["required"] else "Slip setoran bank", **deposit},
        {"key": "cash_count", "title": "Uang tunai di laci dihitung", **laci},
    ]
    overall_ok = all(it.get("ok") for it in items)
    rec = await db.daily_close_records.find_one({
        "outlet_id": outlet_id, "close_date": date_str, "deleted_at": None, "status": {"$ne": "reopened"},
    })
    return {
        "outlet_id": outlet_id,
        "date": date_str,
        "items": items,
        "can_close": overall_ok,
        "closed": bool(rec),
        "record": serialize(rec) if rec else None,
    }


async def last_close_date(outlet_id: str) -> Optional[str]:
    """Tanggal tutup harian terakhir satu toko (None bila belum pernah) — drilldown eksekutif."""
    rec = await get_db().daily_close_records.find_one({"outlet_id": outlet_id, "deleted_at": None},
                                                      sort=[("close_date", -1)])
    return (rec or {}).get("close_date")


async def slip_outlet_id(attachment: dict) -> Optional[str]:
    """Toko pemilik slip setoran (`upload_service`: siapa yang boleh membukanya); None bila tidak dikenal. Slip yang belum
    dipakai menyimpan `source_id` = "<toko>_<tanggal>"; sesudah hari ditutup = id catatan tutup harian."""
    sid = attachment.get("source_id") or ""
    if attachment.get("source_type") == "daily_close_pending":
        return sid.rpartition("_")[0] or None
    q = {"id": sid} if sid else {"deposit_slip_attachment_id": attachment["id"]}
    rec = await get_db().daily_close_records.find_one({**q, "deleted_at": None}, {"_id": 0, "outlet_id": 1})
    return (rec or {}).get("outlet_id")


async def close_summary(outlet_id: str, date_str: str) -> Optional[dict]:
    """Catatan tutup harian yang berlaku untuk rincian penjualan (pemeriksa Finance melihat slip setorannya di sana)."""
    rec = await get_db().daily_close_records.find_one(
        {"outlet_id": outlet_id, "close_date": date_str, "deleted_at": None, "status": {"$ne": "reopened"}},
        {"_id": 0, "status": 1, "closed_at": 1, "closed_by_name": 1, "notes": 1, "deposit_slip_url": 1, "deposit_slip_filename": 1})
    return serialize(rec) if rec else None


async def cash_counts_of(rows: list[dict]) -> dict[str, dict]:
    """{id penjualan: hitungan uang laci} untuk daftar & rincian penjualan: yang dibekukan saat hari ditutup, atau keadaan sekarang
    bila belum ditutup. Yang belum/tidak dihitung tidak ada di hasilnya."""
    rows = [s for s in rows if s.get("cash_counted") is not None]
    if not rows:
        return {}
    where = {"$or": [{"outlet_id": s.get("outlet_id"), "close_date": s.get("sales_date")} for s in rows],
             "deleted_at": None, "status": {"$ne": "reopened"}}
    closed = {(r["outlet_id"], r["close_date"]): r async for r in get_db().daily_close_records.find(where)}

    async def one(s: dict) -> Optional[dict]:
        rec = closed.get((s.get("outlet_id"), s.get("sales_date")))
        if rec:
            frozen = cash_count_service.view(rec)
            return frozen and {**frozen, "history": serialize(s.get("cash_count_history") or [])}
        return (await cash_count_service.state(s.get("outlet_id"), s.get("sales_date"), s))["count"]
    counts = await asyncio.gather(*(one(s) for s in rows))
    return {s["id"]: c for s, c in zip(rows, counts) if c}


async def list_records(
    *, outlet_ids: list[str], date_from: Optional[str] = None,
    date_to: Optional[str] = None, page: int = 1, per_page: int = 30,
):
    db = get_db()
    q: dict = {"deleted_at": None}
    if outlet_ids:
        q["outlet_id"] = {"$in": outlet_ids}
    if date_from:
        q.setdefault("close_date", {})["$gte"] = date_from
    if date_to:
        q.setdefault("close_date", {})["$lte"] = date_to
    skip = max(0, (page - 1) * per_page)
    items = await db.daily_close_records.find(q).sort("close_date", -1).skip(skip).limit(per_page).to_list(per_page)
    total = await db.daily_close_records.count_documents(q)
    return [serialize(it) for it in items], {"page": page, "per_page": per_page, "total": total}


async def _assert_slip_available(att: dict, outlet_id: str, date_str: str) -> None:
    """DUP-14: slip harus baru untuk toko + tanggal ini. Layar Penutupan Harian mengunggahnya sebagai `daily_close_pending`
    dengan `source_id` = "<toko>_<tanggal>" (M-223: dulu selalu ditolak sebagai "sudah terpakai"). Slip milik penutupan yang
    sudah DIBUKA LAGI untuk toko + tanggal yang sama boleh dipakai ulang."""
    src, sid = att.get("source_type"), att.get("source_id")
    if src is None or (src in ("daily_close", "daily_close_pending") and not sid):
        return
    if src == "daily_close_pending":
        if sid == f"{outlet_id}_{date_str}":
            return
        raise ValidationError("Slip ini diunggah untuk toko atau tanggal lain. Hapus slip ini, lalu unggah slip untuk toko dan "
                              "tanggal yang sedang ditutup.", field="deposit_slip_attachment_id")
    if src == "daily_close":
        rec = await get_db().daily_close_records.find_one({"id": sid, "deleted_at": None})
        if rec and rec.get("status") == "reopened" and (rec.get("outlet_id"), rec.get("close_date")) == (outlet_id, date_str):
            return
    raise ValidationError("Slip setoran ini sudah terpakai di dokumen lain. Unggah slip setoran yang baru.",
                          field="deposit_slip_attachment_id")


async def _usable_slip(attachment_id: str, outlet_id: str, date_str: str) -> dict:
    """Lampiran slip yang ada, milik toko + tanggal ini, belum dipakai, dan tidak lebih tua dari tanggal penjualan (DUP-14)."""
    db = get_db()
    att = await db.attachments.find_one({"id": attachment_id, "deleted_at": None})
    if not att:
        raise NotFoundError("Attachment slip setoran tidak ditemukan")
    await _assert_slip_available(att, outlet_id, date_str)
    if await db.daily_close_records.find_one({"deposit_slip_attachment_id": attachment_id,
                                              "status": {"$ne": "reopened"}, "deleted_at": None}):
        raise ValidationError("Slip setoran ini sudah dipakai daily close lain", field="deposit_slip_attachment_id")
    # L-37: tanggal unggah = tanggal bisnis WIB (slip yang diunggah 00:30 WIB dulu dianggap "kemarin" → ditolak)
    if (local_date_str(att.get("created_at")) or "") < date_str:
        raise ValidationError("Slip setoran harus diunggah pada atau sesudah tanggal penjualan", field="deposit_slip_attachment_id")
    return att


async def submit(
    *,
    outlet_id: str,
    date_str: str,
    deposit_slip_attachment_id: Optional[str],
    notes: Optional[str],
    user: dict,
) -> dict:
    """Submit daily close. Validates checklist + persists record. Slip wajib, kecuali hari yang penjualannya tervalidasi
    "tidak ada penjualan" (tidak ada uang yang disetor)."""
    db = get_db()
    from core.security import enforce_outlet_scope  # DUP-03
    enforce_outlet_scope({**user, "permissions": sorted(await _user_perms(user))}, outlet_id or "__missing__")

    att: dict = {}
    if deposit_slip_attachment_id:
        att = await _usable_slip(deposit_slip_attachment_id, outlet_id, date_str)
    elif not (await _sales_check(outlet_id, date_str)).get("no_sales"):
        raise ValidationError("Slip setoran wajib diunggah sebelum hari ditutup", field="deposit_slip_attachment_id")

    # Check existing
    existing = await db.daily_close_records.find_one({
        "outlet_id": outlet_id, "close_date": date_str, "deleted_at": None, "status": {"$ne": "reopened"},
    })
    if existing:
        raise ConflictError("Daily close sudah dilakukan untuk tanggal ini")

    # Run checklist with the slip provided
    status = await get_status(
        outlet_id, date_str, user=user,
        deposit_slip_attachment_id=deposit_slip_attachment_id,
    )
    if not status["can_close"]:
        bad = [it["title"] for it in status["items"] if not it.get("ok")]
        raise ValidationError(
            "Daily close tidak bisa dilakukan: " + "; ".join(bad),
        )

    rec_id = str(uuid.uuid4())
    doc = {
        "id": rec_id,
        "outlet_id": outlet_id,
        "close_date": date_str,
        # P3/F3: nominal butir checklist (penjualan, saldo kas kecil) ditulis-ganda sen + cermin rupiah
        "checklist": [
            {**{k: it.get(k) for k in ("key", "title", "ok", "label", "status", "sales_id", "txn_count",
                                       "pr_count", "draft_count", "pending_count", "attachment_id", "no_sales", "required")
                if k in it},
             **(dual("grand_total", to_cents(it["grand_total"])) if "grand_total" in it else {}),
             **(dual("balance", to_cents(it["balance"])) if "balance" in it else {})}
            for it in status["items"]
        ],
        "sales_id": status["items"][0].get("sales_id"),
        **dual("sales_total", to_cents(status["items"][0].get("grand_total", 0))),
        **dual("petty_cash_balance", to_cents(status["items"][1].get("balance", 0))),
        **cash_count_service.snapshot(status["items"][-1].get("count")),
        **money_mark("daily_close_records"),
        "deposit_slip_attachment_id": deposit_slip_attachment_id or None,
        "deposit_slip_url": att.get("url"),
        "deposit_slip_filename": att.get("filename"),
        "notes": notes,
        "status": "closed",
        "closed_at": _now_iso(),
        "closed_by": user.get("id"),
        "closed_by_name": user.get("full_name") or user.get("email"),
        "created_at": _now_iso(),
        "updated_at": _now_iso(),
        "deleted_at": None,
    }
    try:
        await db.daily_close_records.insert_one(doc)
    except DuplicateKeyError:
        # POS-10: concurrent submit — unique index dc_outlet_date_closed_unique keeps one close per day
        raise ConflictError("Daily close sudah dilakukan untuk tanggal ini")

    # Link attachment to this close record
    if deposit_slip_attachment_id:
        try:
            await upload_service.link_attachment(
                deposit_slip_attachment_id,
                source_type="daily_close",
                source_id=rec_id,
                user=user,
            )
        except Exception:  # noqa: BLE001
            pass

    await audit_log(
        user_id=user.get("id"),
        entity_type="daily_close",
        entity_id=rec_id,
        action="close",
        after={"outlet_id": outlet_id, "close_date": date_str},
    )

    # Notify finance team (anyone with finance.sales.validate)
    try:
        finance_users = await _users_with_perm("finance.sales.validate")
        outlet_name = await _outlet_name(outlet_id)
        cash_line = f" Uang laci {cash_count_service.difference_text(doc['cash_difference_sen'])}." if "cash_difference_sen" in doc else ""
        for fu in finance_users:
            await notification_service.push(
                user_id=fu["id"],
                type="daily_close",
                title=f"Daily Close: {outlet_name} ({date_label(date_str)})",
                body=(
                    f"Sales {rp(doc['sales_total'])} — PC {rp(doc['petty_cash_balance'])}."
                    .replace(",", ".") + cash_line +
                    (" Slip setoran terlampir." if deposit_slip_attachment_id else f" {NO_SALES_SLIP}.")
                ),
                # Finance tidak punya menu Outlet: tautan ke rincian penjualan hari itu di Sales Validation (slip tampil di sana)
                link=f"/finance/validation?status=validated&id={doc['sales_id']}",
                source_type="daily_close",
                source_id=rec_id,
            )
    except Exception:  # noqa: BLE001
        import logging as _logging
        _logging.getLogger("aurora.daily_close").exception("notify finance failed")

    return serialize(doc)


async def get_record(record_id: str) -> dict:
    db = get_db()
    rec = await db.daily_close_records.find_one({"id": record_id, "deleted_at": None})
    if not rec:
        raise NotFoundError("Daily close record")
    return serialize(rec)


async def reopen_day(outlet_id: str, date_str: str, *, reason: str, user: dict) -> int:
    """Buka semua tutup hari yang masih berlaku untuk toko + tanggal ini (POS-10: duplikat lama ikut dibuka). → jumlahnya.
    Dipakai admin (`reopen`) dan pembukaan kembali penjualan oleh manajer keuangan (M-462)."""
    res = await get_db().daily_close_records.update_many(
        {"outlet_id": outlet_id, "close_date": date_str, "deleted_at": None, "status": {"$ne": "reopened"}},
        {"$set": {"status": "reopened", "reopened_reason": reason, "reopened_by": user.get("id"),
                  "reopened_at": _now_iso(), "updated_at": _now_iso()}})
    return res.modified_count


async def reopen(record_id: str, *, reason: str, user: dict) -> dict:
    """Reopen a closed daily close (super admin / manager only)."""
    db = get_db()
    rec = await db.daily_close_records.find_one({"id": record_id, "deleted_at": None})
    if not rec:
        raise NotFoundError("Daily close record")
    perms = await _user_perms(user)
    if "*" not in perms and "admin.system_settings.manage" not in perms:
        raise ForbiddenError("Hanya admin yang bisa reopen daily close")
    if not (reason or "").strip():
        raise ValidationError("Alasan reopen wajib diisi", field="reason")
    # DUP-14: reopen keeps the record as history (status), it is not deleted.
    if not await reopen_day(rec.get("outlet_id"), rec.get("close_date"), reason=reason.strip(), user=user):
        raise ValidationError("Daily close ini sudah dibuka kembali sebelumnya")
    await audit_log(
        user_id=user.get("id"), entity_type="daily_close", entity_id=record_id,
        action="reopen", reason=reason,
    )
    return {"id": record_id, "reopened": True}


async def _user_perms(user: dict) -> set:
    from core.security import get_user_permissions
    return await get_user_permissions(user)


async def _users_with_perm(perm: str) -> list[dict]:
    db = get_db()
    role_ids = []
    cursor = db.roles.find({"permissions": {"$in": [perm, "*"]}})
    async for r in cursor:
        role_ids.append(r["id"])
    if not role_ids:
        return []
    users = await db.users.find({
        "role_ids": {"$in": role_ids}, "deleted_at": None, "status": "active",
    }).to_list(200)
    return [serialize(u) for u in users]


async def _outlet_name(outlet_id: str) -> str:
    db = get_db()
    o = await db.outlets.find_one({"id": outlet_id})
    return (o or {}).get("name") or outlet_id


async def assert_day_open(outlet_id: str, date_str: str) -> None:
    """DUP-14: a closed day is frozen — sales for it cannot be created/edited/submitted until reopened."""
    rec = await get_db().daily_close_records.find_one({
        "outlet_id": outlet_id, "close_date": date_str, "deleted_at": None, "status": {"$ne": "reopened"}})
    if rec:
        raise ValidationError(f"Hari {date_str} sudah di-close untuk outlet ini. Minta admin reopen dulu.")
