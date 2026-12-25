"""Kiriman antar toko: siapa menerima, dan barang yang kurang di jalan (keputusan pemilik M-196, M-197).

Penerima bukan pembuat/pengirimnya. Barang kurang wajib beralasan berapa pun nilainya; sampai `transfer_loss_approval_idr`
langsung dibukukan rugi, di atasnya barang yang diterima masuk stok toko tujuan sedangkan yang kurang TETAP dalam perjalanan
(`shortage_status`, stok kedua toko tidak menghitungnya) sampai manajer gudang memutus:

    awaiting_approval → (setujui) approved: rugi dibukukan
                      → (tolak)   rejected → (perbaiki) ketemu di tujuan / masih di toko asal → masuk stok toko itu;
                                  sisanya diputus lagi oleh manajer gudang, atau `resolved` bila tidak ada sisa.
"""
from __future__ import annotations

from typing import Optional

from core.audit import log as audit_log
from core.claims import claim_transition, claimed
from core.clock import now_iso as _now, today_str
from core.db import get_db, serialize
from core.enums import ShortageStatus as St
from core.exceptions import ConflictError, ForbiddenError, NotFoundError, ValidationError
from core.money import dual, prorate, read_cents, to_cents
from core.tx import run_in_transaction, tx_active
from services import journal_service
from services._inventory import batches as inv_batches
from services._inventory import movement_types as MT
from services._inventory import notices
from services._inventory import valuation as inv_val
from utils.rupiah import angka

ENTITY = "transfer_shortage"
LINK = "/inventory/transfers/{}"
EPS = 1e-6
SIDES = {"destination": "to_outlet_id", "origin": "from_outlet_id"}


async def limit_idr(outlet_id: str) -> float:
    from services.control_limits import get_limits
    return (await get_limits(outlet_id=outlet_id))["transfer_loss_approval_idr"]


def assert_receiver(t: dict, user: dict) -> None:
    """M-196: yang membuat atau mengirim tidak menerima kirimannya sendiri — juga tim gudang, tanpa pengecualian."""
    if user["id"] in {t.get("created_by"), t.get("sent_by")} - {None}:
        raise ForbiddenError("Anda yang membuat atau mengirim kiriman ini, jadi penerimanya harus orang lain. Minta manajer "
                             "toko tujuan menghitung dan menerimanya.", code="APPROVAL_SOD_VIOLATION")


async def view(t: dict, user: Optional[dict] = None) -> dict:
    """Kiriman untuk layar: nama toko & orangnya, batas barang kurang, dan apa yang boleh dilakukan `user`."""
    from core.security import get_user_permissions, outlet_in_scope
    d = serialize(t)
    roles = ("created_by", "sent_by", "received_by", "shortage_decided_by")
    names = await notices.user_names(d.get(r) for r in roles)
    d["people"] = {r: names.get(d.get(r)) for r in roles}
    d["from_outlet_name"], d["to_outlet_name"] = [await notices.outlet_name(d.get(f)) for f in ("from_outlet_id", "to_outlet_id")]
    if d["status"] in ("draft", "in_transit", "sent"):
        d["shortage_limit_idr"] = await limit_idr(d["to_outlet_id"])
    if user is None:
        return d
    perms = await get_user_permissions(user)

    def may(perm: str, side: str) -> bool:
        return ("*" in perms or perm in perms) and outlet_in_scope(user, d.get(side))
    moving, own = d["status"] in ("in_transit", "sent"), user["id"] in {d.get("created_by"), d.get("sent_by")}
    receive = moving and may("inventory.transfer.receive", "to_outlet_id")
    back = d.get("shortage_status") == St.REJECTED
    d["viewer"] = {
        "can_send": d["status"] == "draft" and may("inventory.transfer.send", "from_outlet_id"),
        "can_receive": receive and not own,
        "receive_reason": "Anda yang mengirim, jadi harus diterima orang lain di toko tujuan." if receive and own else None,
        "can_cancel": (moving or d["status"] == "draft") and any(may(f"inventory.transfer.{p}", "from_outlet_id")
                                                                for p in ("create", "send")),
        "can_fix": [s for s, perm in (("destination", "receive"), ("origin", "send")) if back and _may_fix(d, user, s)
                    and may(f"inventory.transfer.{perm}", SIDES[s])]}
    if d.get("shortage_status") == St.AWAITING_APPROVAL:
        from services._approval.authority import decide
        d["viewer"]["shortage"] = await decide(ENTITY, d, user, warn=False)
    return d


async def notify_sent(t: dict, user: dict) -> None:
    """Toko tujuan diberi tahu ada barang di jalan yang harus dihitung & diterima."""
    who = await notices.people(["inventory.transfer.receive"], t["to_outlet_id"], local=True,
                               exclude=[t.get("created_by"), t.get("sent_by")])
    await notices.flush(await notices.enqueue(
        who, event="sent", title=f"Barang dalam perjalanan: {t['doc_no']}", link=LINK.format(t["id"]), source_type="stock_transfer",
        source_id=t["id"], body=f"{await notices.outlet_name(t['from_outlet_id'])} mengirim {len(t['lines'])} jenis barang ke "
                                f"{await notices.outlet_name(t['to_outlet_id'])}. Hitung, lalu terima saat barangnya datang."))


async def incoming_count(outlet_ids: Optional[list[str]]) -> int:
    """Kiriman yang sedang menuju toko-toko ini dan belum diterima (beranda toko: "Barang dalam perjalanan")."""
    return await get_db().transfers.count_documents({
        "deleted_at": None, "status": {"$in": ["in_transit", "sent"]},
        **({"to_outlet_id": {"$in": outlet_ids}} if outlet_ids is not None else {})})


async def assess(t: dict, lines: list[dict], user: dict, reason: Optional[str]) -> dict:
    """Barang kurang pada penerimaan → field dokumen (kosong bila lengkap). Alasan wajib berapa pun nilainya."""
    if not any(float(ln["qty_short"]) > EPS for ln in lines):
        return {}
    reason = (reason or "").strip()
    if not reason:
        names = ", ".join(ln.get("item_name") or ln["item_id"] for ln in lines if float(ln["qty_short"]) > EPS)
        raise ValidationError(f"Barang yang diterima kurang dari yang dikirim ({names}). Isi alasannya dulu.",
                              field="shortage_reason", code="SHORTAGE_REASON_REQUIRED")
    limit = await limit_idr(t["to_outlet_id"])
    waits = limit <= 0 or sum(ln["short_value_sen"] for ln in lines) > to_cents(limit)
    return {"shortage_reason": reason, "shortage_limit_idr": limit, "shortage_at": _now(),
            "shortage_status": St.AWAITING_APPROVAL if waits else St.BOOKED,
            "sod_user_ids": sorted({i for i in (t.get("created_by"), t.get("sent_by"), user["id"]) if i})}


async def ask_approvers(t: dict) -> None:
    from services._approval.queue import default_required_perms
    who = await notices.people(default_required_perms(ENTITY), t["to_outlet_id"], exclude=t.get("sod_user_ids") or [])
    value = notices.rp(read_cents(t, "shortage_value"))
    # sisa sesudah sebagian ketemu diputus berapa pun nilainya, jadi bukan karena batasnya
    what = (f"Sebagian sudah ketemu. Sisanya masih kurang {value}" if t.get("shortage_fixes")
            else f"Kurang {value}, {notices.why_waiting(t['shortage_limit_idr'])}")
    await notices.flush(await notices.enqueue(
        who, event=f"ask:{t['shortage_at']}", title=f"Kiriman {t['doc_no']} kurang, perlu keputusan", link=LINK.format(t["id"]),
        source_type=ENTITY, source_id=t["id"], body=f"{what}. Alasan: {t['shortage_reason']}"))


async def _load(id_: str, status: str, message: str) -> dict:
    t = await get_db().transfers.find_one({"id": id_, "deleted_at": None})
    if not t:
        raise NotFoundError("Transfer")
    if t.get("shortage_status") != status:
        raise ConflictError(message)
    return t


_DECIDED = "Barang kurang pada kiriman ini tidak sedang menunggu keputusan. Muat ulang halaman."


async def approve_shortage(id_: str, *, user: dict, note: Optional[str] = None) -> dict:
    """Setujui: yang kurang dibukukan rugi (Dr kerugian / Cr dalam perjalanan) pada tanggal keputusan."""
    from services._approval.permissions import enforce_sod
    t = await _load(id_, St.AWAITING_APPROVAL, _DECIDED)
    await enforce_sod(ENTITY, t, user)
    keys: list[str] = []
    done: dict = {}
    async with claimed("transfers", id_, St.AWAITING_APPROVAL, "posting", St.APPROVED, field="shortage_status",
                       done_fields=done, message=_DECIDED) as cur:
        async def _write():
            je = await journal_service.post_for_transfer_shortage(cur, stage="loss", amount_sen=read_cents(cur, "shortage_value"),
                                                                  outlet_id=cur["to_outlet_id"], user_id=user["id"])
            keys.extend(await _tell(cur, user, "approved", f"Kiriman {cur['doc_no']}: barang kurang disetujui",
                                    "Yang kurang dicatat sebagai kerugian.", "done"))
            return je
        je = await run_in_transaction(_write)
        now = _now()
        done.update({"journal_entry_loss_id": (je or {}).get("id"), "shortage_decided_by": user["id"], "shortage_decided_at": now,
                     "shortage_note": (note or "").strip() or None})
    await notices.flush(keys)
    await audit_log(user_id=user["id"], entity_type="transfer", entity_id=id_, action="shortage_approve", reason=note)
    return await view(await get_db().transfers.find_one({"id": id_}), user)


async def reject_shortage(id_: str, *, user: dict, reason: Optional[str]) -> dict:
    """Tolak: pengirim atau penerima mencari & memperbaiki. Belum ada yang dibukukan."""
    reason = (reason or "").strip()
    if not reason:
        raise ValidationError("Alasan menolak wajib diisi supaya toko tahu apa yang harus diperiksa", field="reason")
    t = await _load(id_, St.AWAITING_APPROVAL, _DECIDED)
    now = _now()
    after = await claim_transition(
        "transfers", id_, St.AWAITING_APPROVAL, St.REJECTED, field="shortage_status", message=_DECIDED,
        extra_filter={"shortage_at": t["shortage_at"]},
        set_fields={"shortage_decided_by": user["id"], "shortage_decided_at": now, "shortage_note": reason})
    await audit_log(user_id=user["id"], entity_type="transfer", entity_id=id_, action="shortage_reject", reason=reason)
    await notices.flush(await _tell(t, user, "rejected", f"Kiriman {t['doc_no']}: barang kurang perlu diperiksa lagi",
                                    f"{reason}. Cari barangnya, lalu perbaiki jumlahnya di halaman kiriman.", "urgent"))
    return await view(after, user)


async def _tell(t: dict, user: dict, event: str, title: str, body: str, type_: str) -> list[str]:
    return await notices.enqueue(set(t.get("sod_user_ids") or []) - {user["id"]}, event=f"{event}:{t['shortage_at']}", title=title,
                                 body=body, type_=type_, link=LINK.format(t["id"]), source_type=ENTITY, source_id=t["id"])


def _may_fix(t: dict, user: dict, side: str) -> bool:
    """Toko tujuan: bukan pembuat/pengirim (M-196). Toko asal: bukan yang menerima."""
    return user["id"] not in ({t.get("created_by"), t.get("sent_by")} if side == "destination" else {t.get("received_by")})


async def fix_shortage(id_: str, *, user: dict, side: str, lines: list[dict], reason: Optional[str] = None) -> dict:
    """Perbaiki kekurangan yang ditolak. `side` = "destination" (barangnya ketemu di toko tujuan) atau "origin" (ternyata masih
    di toko asal); `lines` [{line_index, qty}] masuk stok toko itu pada nilai kirim. Sisa kurang wajib beralasan dan kembali
    diputus manajer gudang."""
    t = await _load(id_, St.REJECTED, "Barang kurang pada kiriman ini tidak sedang menunggu diperbaiki. Muat ulang halaman.")
    if not _may_fix(t, user, side):
        raise ForbiddenError("Satu orang tidak boleh mengurus kedua sisi kiriman yang sama. Minta orang lain di toko ini.",
                             code="APPROVAL_SOD_VIOLATION")
    found: dict[int, float] = {}
    for p in lines:
        i = p["line_index"]
        if not 0 <= i < len(t["lines"]) or i in found:
            raise ValidationError("Baris kiriman tidak dikenal", field="lines")
        short = float(t["lines"][i].get("qty_short") or 0)
        if float(p["qty"]) > short + EPS:
            raise ValidationError(f"{t['lines'][i].get('item_name') or 'Barang'}: paling banyak {angka(short, 3)} (yang masih kurang)",
                                  field="lines")
        found[i] = min(float(p["qty"]), short)
    out, moved = [], []
    for i, ln in enumerate(t["lines"]):
        q, short, val = found.get(i, 0.0), float(ln.get("qty_short") or 0), read_cents(ln, "short_value")
        if q > EPS:
            v = val if short - q <= EPS else prorate(val, q, short)
            moved.append((ln, q, v, float(ln.get("qty") or 0) - short))
            ln = {**ln, "qty_short": round(short - q, 6), **dual("short_value", val - v),
                  **({"qty_received": round(float(ln.get("qty_received") or 0) + q, 6),
                      **dual("received_value", read_cents(ln, "received_value") + v)} if side == "destination" else
                     {"qty_returned": round(float(ln.get("qty_returned") or 0) + q, 6)})}
        out.append(ln)
    left = any(float(ln.get("qty_short") or 0) > EPS for ln in out)
    reason = (reason or "").strip()
    if left and not reason:
        raise ValidationError("Masih ada barang yang kurang. Isi alasannya dulu.", field="reason", code="SHORTAGE_REASON_REQUIRED")
    if not (moved or left):
        raise ValidationError("Isi jumlah barang yang ketemu", field="lines")
    outlet, n, now = t[SIDES[side]], len(t.get("shortage_fixes") or []) + 1, _now()
    done: dict = {}
    async with claimed("transfers", id_, St.REJECTED, "posting", St.AWAITING_APPROVAL if left else St.RESOLVED, field="shortage_status",
                       extra_filter={"shortage_decided_at": t["shortage_decided_at"]}, done_fields=done, message=_DECIDED) as cur:
        async def _write():
            movs = await inv_val.record_movements([{
                "item_id": ln["item_id"], "item_name": ln.get("item_name"), "outlet_id": outlet, "movement_date": today_str(),
                "movement_type": MT.TRANSFER_IN, "qty": q, "unit": ln.get("unit"), "total_cost_sen": v,
                "note": "Barang kurang ketemu", "ref_type": "transfer", "ref_id": id_, "created_by": user["id"],
                **inv_batches.carry_spec(ln.get("batches"), q, skip=skip)} for ln, q, v, skip in moved])
            try:
                je = await journal_service.post_for_transfer_shortage(cur, stage=f"found{n}", amount_sen=sum(v for _, _, v, _ in moved),
                                                                      outlet_id=outlet, user_id=user["id"])
            except BaseException:
                if not tx_active():
                    await inv_val.reverse_movements(ids=[m["id"] for m in movs], hard=True)
                raise
            await inv_val.link_journal([m["id"] for m in movs], (je or {}).get("id"))
            return movs, je
        movs, je = await run_in_transaction(_write) if moved else ([], None)
        done.update({"lines": out, **dual("shortage_value", sum(read_cents(ln, "short_value") for ln in out)), "shortage_at": now,
                     # keputusan lama (tolak) selesai; sisanya menunggu keputusan baru. Jejaknya di audit log
                     **({"shortage_reason": reason, "shortage_decided_by": None, "shortage_decided_at": None,
                         "shortage_note": None} if left else {}),
                     "sod_user_ids": sorted({*(t.get("sod_user_ids") or []), user["id"]}),
                     "shortage_fixes": [*(t.get("shortage_fixes") or []), {
                         "at": now, "by": user["id"], "side": side, "reason": reason or None, "movement_ids": [m["id"] for m in movs],
                         "journal_entry_id": (je or {}).get("id"), "lines": [{"line_index": i, "qty": q} for i, q in found.items()]}]})
    await audit_log(user_id=user["id"], entity_type="transfer", entity_id=id_, action="shortage_fix", reason=reason or None)
    after = await get_db().transfers.find_one({"id": id_})
    if left:
        await ask_approvers(after)
    return await view(after, user)
