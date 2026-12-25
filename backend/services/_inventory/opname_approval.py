"""Pengesahan selisih opname (keputusan pemilik M-187, M-188).

Tim toko menghitung; selisih yang nilai mutlaknya (lebih + kurang, tidak saling menghapus) di atas `opname_approval_idr`
menunggu manajer gudang, atau manajer keuangan sebagai cadangan (`inventory.opname.approve`), yang tidak ikut menghitung.
Selama menunggu, selisih tiap barang DIBEKUKAN terhadap stok saat diajukan: barang keluar-masuk sesudah itu tetap berjalan, lalu pengesahan menambah/mengurangi
stok sebesar selisih beku itu (stok akhir = stok kini + selisih), jadi tidak ada mutasi yang hilang atau dihitung dua kali.
Barang yang selisihnya sedang menunggu tidak bisa diajukan lagi di opname lain.
"""
from __future__ import annotations

from typing import Iterable, Optional

from core.audit import log as audit_log
from core.claims import claim_transition, claimed
from core.clock import business_day_bounds, date_label, local_date_str, now_iso as _now
from core.db import get_db, serialize
from core.enums import OpnameStatus as St
from core.exceptions import ConflictError, NotFoundError, ValidationError
from core.money import cents_to_float, read_cents, to_cents
from services._inventory import movement_types as MT
from services._inventory import notices, opname_booking

ENTITY = "stock_opname"
LINK = "/inventory/opname/{}"


async def limit_idr(outlet_id: str) -> float:
    from services.control_limits import get_limits
    return float((await get_limits(outlet_id=outlet_id))["opname_approval_idr"])


def needs_approval(abs_sen: int, limit: float) -> bool:
    """Di atas batas → menunggu; tepat di batas → langsung dibukukan. Batas 0 = semua opname menunggu."""
    return limit <= 0 or abs_sen > to_cents(limit)


def counters(sess: dict, user: Optional[dict] = None) -> list[str]:
    """Yang memulai, menghitung, atau mengajukan opname ini (tidak boleh mengesahkannya)."""
    return sorted({i for i in (sess.get("created_by"), sess.get("submitted_by"), (user or {}).get("id"),
                               *(sess.get("counted_by_user_ids") or [])) if i})


def plain(sess: dict) -> dict:
    """Dokumen untuk layar. Data sebelum M-187: `submitted` = sudah dibukukan saat diajukan → tampil `posted`."""
    d = serialize(sess)
    # hari menghitung; sesi lama: hari hitungan terakhir disimpan, atau hari sesinya dibuat (tanggal opname waktu itu)
    d["counted_on"] = d.get("counted_on") or local_date_str(max((ln.get("counted_at") or "" for ln in d.get("lines") or []),
                                                               default="") or d.get("created_at")) or d.get("opname_date")
    if d.get("status") == St.SUBMITTED:
        d.update({"status": St.POSTED, "posted_at": d.get("posted_at") or d.get("submitted_at"),
                  "posted_by": d.get("posted_by") or d.get("submitted_by")})
    return d


async def view(sess: dict, user: Optional[dict] = None) -> dict:
    d = plain(sess)
    names = await notices.user_names([d.get("created_by"), d.get("submitted_by"), d.get("approved_by"), d.get("rejected_by"),
                                      *(d.get("counted_by_user_ids") or [])])
    d["people"] = {"started_by": names.get(d.get("created_by")), "submitted_by": names.get(d.get("submitted_by")),
                   "counted_by": [names[i] for i in d.get("counted_by_user_ids") or [] if i in names],
                   "approved_by": names.get(d.get("approved_by")), "rejected_by": names.get(d.get("rejected_by"))}
    if d["status"] == St.IN_PROGRESS or d.get("approval_limit_idr") is None:
        d["approval_limit_idr"] = await limit_idr(d["outlet_id"])
    if d["status"] in (St.IN_PROGRESS, St.AWAITING_APPROVAL):
        d["booking"] = await opname_booking.state(d)
    if user is not None and d["status"] == St.AWAITING_APPROVAL:
        from services._approval.authority import decide
        d["viewer"] = await decide(ENTITY, d, user, warn=False)
    return d


# ───────────────────────────── cek sebelum mengajukan / membukukan ─────────────────────────────

def _counted(sess: dict) -> dict[str, dict]:
    return {ln["item_id"]: ln for ln in sess.get("lines") or [] if ln.get("counted_qty") is not None}


def _frozen(ln: dict) -> bool:
    return ln.get("frozen_system_qty") is not None or any(b.get("frozen_system_qty") is not None for b in ln.get("batches") or [])


def unfreeze(ln: dict, batch: Optional[dict] = None) -> None:
    """Barang dihitung ulang → selisihnya kembali dibandingkan dengan stok terkini."""
    if batch is not None:
        batch.pop("frozen_system_qty", None)
    ln.pop("frozen_system_qty", None)


async def _others(sess: dict, statuses: Iterable[str], items: Iterable[str]) -> list[dict]:
    return await get_db().opname_sessions.find(
        {"outlet_id": sess["outlet_id"], "deleted_at": None, "id": {"$ne": sess["id"]}, "status": {"$in": list(statuses)},
         "lines": {"$elemMatch": {"item_id": {"$in": list(items)}, "counted_qty": {"$ne": None}}}},
        {"_id": 0, "doc_no": 1, "lines": 1, "posted_at": 1}).to_list(200)


async def assert_not_counted_elsewhere(sess: dict) -> None:
    """Selisih barang yang sama tidak boleh dibukukan dua kali: tolak bila opname lain toko ini masih menunggu disahkan,
    atau sudah membukukan barang yang hitungannya di sini dibekukan sejak pengajuan yang ditolak."""
    mine = _counted(sess)
    if not mine:
        return
    for o in await _others(sess, St.WAITING, mine):
        same = [ln.get("item_name") or i for i, ln in _counted(o).items() if i in mine]
        raise ConflictError(f"{', '.join(same[:3])}{f' dan {len(same) - 3} barang lain' if len(same) > 3 else ''} sudah dihitung "
                            f"di opname {o.get('doc_no')} yang masih menunggu disahkan. Tunggu sampai opname itu disahkan "
                            "atau ditolak, lalu ajukan lagi.", code="OPNAME_ITEM_WAITING")
    old = {i for i, ln in mine.items() if _frozen(ln)}
    since = sess.get("rejected_at") or ""
    for o in (await _others(sess, St.BOOKED, old)) if old else []:
        same = [ln.get("item_name") or i for i, ln in _counted(o).items() if i in old]
        if same and (o.get("posted_at") or "") > since:
            raise ConflictError(f"{', '.join(same[:3])} sudah disesuaikan opname {o.get('doc_no')}. Hitung ulang barang itu, "
                                "simpan, lalu ajukan lagi.", code="OPNAME_RECOUNT")


async def assert_fits_stock(sess: dict, specs: list[tuple[str, dict]]) -> None:
    """Stok bisa berkurang sejak hitungan dibekukan (terjual, dikirim). Hasil di bawah nol = hitungannya sudah tidak cocok."""
    from services.inventory_service import _assert_can_decrement
    need: dict[str, list] = {}
    for iid, sp in specs:
        row = need.setdefault(iid, [sp.get("item_name"), 0.0])
        row[1] -= float(sp["qty"])
    try:
        await _assert_can_decrement(get_db(), sess["outlet_id"], [(i, n, round(q, 6)) for i, (n, q) in need.items()])
    except ValidationError as e:
        raise ConflictError(f"Stok sudah berubah banyak sejak barangnya dihitung. {e.message}. Hitung ulang barang itu dulu.",
                            code="OPNAME_RECOUNT")


async def assert_not_counted(doc: dict) -> None:
    """Penyesuaian (gudang, maupun catatan bahan terbuang toko) yang kejadiannya sebelum barangnya dihitung opname sudah
    tercermin di jumlah fisik itu, apa pun alasannya dan ke arah mana pun. Selisihnya sudah/akan dibukukan opname, jadi
    pengesahannya ditahan supaya tidak dihitung dua kali. Panggil di dalam `stock_lock` barangnya.
    Sebelum dihitung = tanggal kejadiannya sebelum hari menghitung, atau hari itu juga dan dicatat lebih dulu. Baris yang
    menunjuk batch hanya tertahan bila batch itu ikut dihitung."""
    lines = [ln for ln in doc["lines"] if float(ln.get("qty_delta") or 0)]
    day, noted = str(doc["adjustment_date"])[:10], doc["created_at"]

    def counted_on(row: dict, batch_id: Optional[str]) -> Optional[str]:
        at = row.get("counted_at") or ""
        if batch_id and row.get("batches"):
            b = next((b for b in row["batches"] if b.get("batch_id") == batch_id and b.get("counted_qty") is not None), None)
            at = b and (b.get("counted_at") or at)
        on = local_date_str(at)
        return on if on and (on > day or (on == day and at > noted)) else None
    hits: dict[int, tuple[str, str, str]] = {}
    async for o in get_db().opname_sessions.find(
            {"outlet_id": doc["outlet_id"], "deleted_at": None, "status": {"$ne": St.CANCELLED},
             "lines": {"$elemMatch": {"item_id": {"$in": [ln["item_id"] for ln in lines]},
                                      "counted_at": {"$gte": business_day_bounds(day)[0]}}}},
            {"_id": 0, "doc_no": 1, "status": 1, "lines": 1}):
        rows = _counted(o)
        for n, ln in enumerate(lines):
            row = rows.get(ln["item_id"])
            on = row and (o["status"] != St.IN_PROGRESS or _frozen(row)) and counted_on(row, ln.get("batch_id"))
            if on:
                hits[n] = (row.get("item_name") or ln["item_id"], o.get("doc_no"), on)
    if not hits:
        return
    name, doc_no, on = next(iter(hits.values()))
    names = {h[0] for h in hits.values()}
    signs = {float(lines[n]["qty_delta"]) > 0 for n in hits}
    verb = "mengubah" if len(signs) > 1 else "menambah" if signs == {True} else "mengurangi"
    again = ", lalu buat lagi tanpa barang itu" if len(hits) < len(lines) else ""
    wrong = "" if MT.normalize_reason(doc.get("reason")) in MT.WASTE_REASONS else \
        " Bila hitungan opnamenya yang salah, buat koreksi baru bertanggal hari ini."
    raise ConflictError(f"{name}{f' dan {len(names) - 1} barang lain' if len(names) > 1 else ''} sudah dihitung di opname {doc_no} "
                        f"pada {date_label(on)}, jadi stoknya mengikuti jumlah fisik itu. Catatan bertanggal {date_label(day)} ini "
                        f"akan {verb} stoknya sekali lagi. Tolak catatan ini{again}.{wrong}", code="WASTE_ALREADY_COUNTED")


async def pending_waste(outlet_id: str, item_ids: Iterable[str]) -> list[str]:
    """Barang terhitung yang punya catatan terbuang (toko) atau penyesuaian rusak/terbuang/kedaluwarsa (gudang) yang belum
    disahkan: selisihnya akan ikut tampak kurang."""
    want, out = set(item_ids), {}
    async for d in get_db().adjustments.find({"outlet_id": outlet_id, "deleted_at": None, "reason": {"$in": list(MT.WASTE_REASONS)},
                                              "status": {"$in": ["submitted", "awaiting_approval"]}}, {"_id": 0, "lines": 1}):
        out.update({ln["item_id"]: ln.get("item_name") or ln["item_id"] for ln in d["lines"] if ln["item_id"] in want})
    return sorted(out.values())


# ───────────────────────────── menunggu → disahkan / ditolak ─────────────────────────────

async def _waiting(id_: str) -> dict:
    sess = await get_db().opname_sessions.find_one({"id": id_, "deleted_at": None})
    if not sess:
        raise NotFoundError("Opname")
    if sess["status"] != St.AWAITING_APPROVAL:
        raise ConflictError("Opname ini tidak sedang menunggu disahkan. Muat ulang halaman.")
    return sess


async def ask_approvers(sess: dict, user: dict) -> None:
    from services._approval.queue import default_required_perms
    who = await notices.people(default_required_perms(ENTITY), sess["outlet_id"], exclude=counters(sess))
    await notices.flush(await notices.enqueue(
        who, event=f"ask:{sess['submitted_at']}", title=f"Opname {sess['doc_no']} menunggu disahkan",
        body=f"{await notices.outlet_name(sess['outlet_id'])}: selisih {notices.rp(read_cents(sess, 'variance_abs_value'))}, "
             f"{notices.why_waiting(sess['approval_limit_idr'])}. Dicatat per {date_label(sess['opname_date'])} setelah "
             "disahkan; stok belum berubah.",
        link=LINK.format(sess["id"]), source_type=ENTITY, source_id=sess["id"]))


async def approve_opname(id_: str, *, user: dict, note: Optional[str] = None) -> dict:
    """Sahkan selisih yang menunggu: stok & jurnal disesuaikan sebesar selisih saat diajukan, bertanggal di bulan opnamenya
    walaupun disahkan bulan berikutnya."""
    from services import inventory_service as inv
    from services._approval.permissions import enforce_sod
    sess = await _waiting(id_)
    await enforce_sod(ENTITY, sess, user)
    await opname_booking.assert_approvable(sess)
    keys: list[str] = []
    async with inv.stock_lock(get_db(), sess["outlet_id"], list(_counted(sess))):
        done: dict = {}
        async with claimed("opname_sessions", id_, St.AWAITING_APPROVAL, "posting", St.POSTED, done_fields=done,
                           message="Opname ini sedang/sudah diputus orang lain. Muat ulang halaman.") as cur:
            cur = {**cur, "opname_date": opname_booking.approval_date(cur)}
            specs = await inv._dated_specs(cur, cur["lines"], user)
            await assert_fits_stock(cur, specs)

            async def tell():
                keys.extend(await notices.enqueue(
                    set(counters(cur)) - {user["id"]}, event=f"approved:{cur['submitted_at']}", type_="done",
                    title=f"Opname {cur['doc_no']} disahkan", link=LINK.format(id_), source_type=ENTITY, source_id=id_,
                    body=f"Disahkan {user.get('full_name') or 'manajer gudang'}. Stok disesuaikan per "
                         f"{date_label(cur['opname_date'])}."))
            now = _now()
            done.update(await inv.book_opname(cur, cur["lines"], specs, user=user, extra=tell))
            done.update({"opname_date": cur["opname_date"], "approved_at": now, "approved_by": user["id"],
                         "approval_note": (note or "").strip() or None,
                         "approval_chain": [{"action": "approved", "approver_id": user["id"],
                                             "approver_name": user.get("full_name"), "at": now, "note": note}]})
    await notices.flush(keys)
    await audit_log(user_id=user["id"], entity_type="opname", entity_id=id_, action="approve", reason=note,
                    after={"variance_abs_value": cents_to_float(read_cents(sess, "variance_abs_value"))})
    return await view(await get_db().opname_sessions.find_one({"id": id_}), user)


async def reject_opname(id_: str, *, user: dict, reason: Optional[str]) -> dict:
    """Tolak → kembali ke hitungan dengan alasan. Hitungan yang tidak diubah tetap dibandingkan dengan stok saat diajukan."""
    reason = (reason or "").strip()
    if not reason:
        raise ValidationError("Alasan menolak wajib diisi supaya tim toko tahu apa yang harus dihitung ulang", field="reason")
    sess = await _waiting(id_)

    def freeze(row: dict) -> dict:
        at = row.get("system_qty_at_submit")
        return {**row, "frozen_system_qty": at} if row.get("counted_qty") is not None and at is not None else row
    lines = [freeze({**ln, **({"batches": [freeze(b) for b in ln["batches"]]} if ln.get("batches") else {})})
             for ln in sess["lines"]]
    now = _now()
    after = await claim_transition(
        "opname_sessions", id_, St.AWAITING_APPROVAL, St.IN_PROGRESS, extra_filter={"submitted_at": sess["submitted_at"]},
        set_fields={"lines": lines, "rejected_at": now, "rejected_by": user["id"], "rejected_reason": reason},
        push={"approval_history": {"action": "rejected", "approver_id": user["id"], "at": now, "reason": reason}},
        message="Opname ini sedang/sudah diputus orang lain. Muat ulang halaman.")
    await audit_log(user_id=user["id"], entity_type="opname", entity_id=id_, action="reject", reason=reason)
    await notices.flush(await notices.enqueue(
        set(counters(sess)) - {user["id"]}, event=f"rejected:{sess['submitted_at']}", title=f"Opname {sess['doc_no']} ditolak",
        body=f"{reason}. Periksa lagi hitungannya, lalu ajukan ulang. Stok belum berubah.", type_="urgent",
        link=LINK.format(id_), source_type=ENTITY, source_id=id_))
    return await view(after, user)
