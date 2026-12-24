"""KDO/BDO/FDO Service — Phase 8B + Smart Procurement.

Thin wrapper around `procurement_service.create_pr` that:
- Enforces source = 'kdo', 'bdo', or 'fdo'
- Enforces outlet_id is in the user's scope
- Provides helpers: list_kdo_bdo (filtered to source), favorite items per outlet.
- New items not in market list are auto-created as pending_review.

Kepemilikan data (audit skema 11 Des 2026, AK1/AK5): order KDO/BDO/FDO disimpan di `purchase_requests` dengan
`source` = kdo/bdo/fdo — BUKAN di `kdo_bdo_orders` (koleksi seed lama, dimigrasi oleh
`data_migrations.kdo_bdo_orders_to_purchase_requests`). Modul lain (laporan, dataset AI, drilldown) membaca lewat
fungsi baca resmi di sini: `iter_orders` / `count_orders` / `storage_filter`, bukan query sendiri.

Favorites are computed dynamically from the last 30 days of KDO/BDO/FDO submissions
for the outlet (most-frequent items, latest unit cost, latest unit) so that
repeat-orders can be one-tap on the mobile form.

FDO = Floor Daily Order (for floor/service staff).
"""
from typing import AsyncIterator, Iterable, Optional

from core.clock import days_ago_str
from core.db import get_db, serialize
from core.enums import PoStatus
from core.money import cents_to_float
from utils.mongo_regex import exact_ci
from core.exceptions import ForbiddenError, NotFoundError, ValidationError
from services import procurement_reads, procurement_service
from services._inventory.units import convert_price
from services._outlet_budget._common import pr_estimate_sen

KINDS: tuple[str, ...] = ("kdo", "bdo", "fdo")
STORAGE = "purchase_requests"  # order KDO/BDO/FDO = purchase request dengan field `source`
_SORT = [("request_date", -1), ("created_at", -1)]


def storage_filter(kinds: Optional[Iterable[str]] = None) -> dict:
    """Filter dasar dokumen order KDO/BDO/FDO di `STORAGE` (dipakai juga oleh dataset AI `kitchen_orders`)."""
    ks = _kinds(kinds)
    return {"deleted_at": None, "source": ks[0] if len(ks) == 1 else {"$in": list(ks)}}


def _kinds(kinds: Optional[Iterable[str]]) -> tuple[str, ...]:
    ks = tuple(KINDS if kinds is None else kinds)
    if not ks or any(k not in KINDS for k in ks):
        raise ValidationError("kind harus kdo, bdo, atau fdo")
    return ks


def _order_query(*, kinds: Optional[Iterable[str]] = None, outlet_ids: Optional[list[str]] = None,
                 status: Optional[str] = None, date_from: Optional[str] = None,
                 date_to: Optional[str] = None) -> dict:
    q = storage_filter(kinds)
    if outlet_ids is not None:  # CTL-12: [] means "no outlets", not "all outlets"
        q["outlet_id"] = {"$in": list(outlet_ids)}
    if status:
        q["status"] = status
    if date_from:
        q.setdefault("request_date", {})["$gte"] = date_from
    if date_to:
        q.setdefault("request_date", {})["$lte"] = date_to
    return q


def normalize(doc: dict) -> dict:
    """Baris order baku untuk konsumen (laporan, ekspor): penyetuju diambil dari `approval_chain` mesin persetujuan."""
    lines = doc.get("lines") or []
    approved = [c for c in (doc.get("approval_chain") or []) if c.get("action") == "approved"]
    last = approved[-1] if approved else {}
    return {
        "id": doc.get("id"), "doc_no": doc.get("doc_no"), "kind": doc.get("source"),
        "outlet_id": doc.get("outlet_id"), "brand_id": doc.get("brand_id"),
        "request_date": doc.get("request_date"), "needed_by": doc.get("needed_by"),
        "status": doc.get("status"), "legacy_status": doc.get("legacy_status"),
        "requester_user_id": doc.get("requester_user_id"), "notes": doc.get("notes"),
        "lines": lines, "items_count": len(lines),
        "est_total": cents_to_float(pr_estimate_sen(lines)),  # SSOT-07, Σ eksak → sen sekali (ADR-0012)
        "approved_by": doc.get("approved_by") or last.get("approver_id"),
        "approved_at": doc.get("approved_at") or last.get("at"),
        "created_at": doc.get("created_at"),
    }


async def iter_orders(*, kinds: Optional[Iterable[str]] = None, outlet_ids: Optional[list[str]] = None,
                      status: Optional[str] = None, date_from: Optional[str] = None,
                      date_to: Optional[str] = None) -> AsyncIterator[dict]:
    """Fungsi baca resmi order KDO/BDO/FDO (terbaru dulu) → baris `normalize`. outlet_ids None = semua toko,
    [] = tidak ada toko (CTL-12)."""
    q = _order_query(kinds=kinds, outlet_ids=outlet_ids, status=status, date_from=date_from, date_to=date_to)
    async for d in get_db()[STORAGE].find(q).sort(_SORT):
        yield normalize(d)


async def count_orders(*, kinds: Optional[Iterable[str]] = None, outlet_ids: Optional[list[str]] = None,
                       status: Optional[str] = None, date_from: Optional[str] = None,
                       date_to: Optional[str] = None) -> int:
    q = _order_query(kinds=kinds, outlet_ids=outlet_ids, status=status, date_from=date_from, date_to=date_to)
    return await get_db()[STORAGE].count_documents(q)


async def list_kdo_bdo(
    *, kind: str, outlet_ids: list[str],
    status: Optional[str] = None,
    date_from: Optional[str] = None,
    date_to: Optional[str] = None,
    page: int = 1, per_page: int = 20,
):
    db = get_db()
    q = _order_query(kinds=[kind], outlet_ids=outlet_ids, status=status, date_from=date_from, date_to=date_to)
    skip = max(0, (page - 1) * per_page)
    items = await db[STORAGE].find(q).sort(_SORT).skip(skip).limit(per_page).to_list(per_page)
    total = await db[STORAGE].count_documents(q)
    items = await _with_supply(await procurement_reads.with_item_names([serialize(d) for d in items]))
    return items, {"page": page, "per_page": per_page, "total": total}


def supply_stage(po_statuses: Iterable[Optional[str]]) -> Optional[str]:
    """Sampai mana barangnya, dari status PO yang memuat pesanan ini: preparing (PO belum dikirim ke supplier) → ordered →
    partly_received → received. None = belum ada PO. S-2: dulu "sudah dipesankan" tampil saat PO masih draf."""
    st = {s for s in po_statuses if s and s not in (PoStatus.CANCELLED, PoStatus.REJECTED)}
    if not st:
        return None
    came = st & {PoStatus.PARTIAL, PoStatus.RECEIVED, PoStatus.CLOSED}
    if came:
        return "received" if st <= {PoStatus.RECEIVED, PoStatus.CLOSED} else "partly_received"
    return "ordered" if st == {PoStatus.SENT} else "preparing"


async def _with_supply(orders: list[dict]) -> list[dict]:
    pos = await procurement_reads.po_map({i for o in orders for i in o.get("converted_to_po_ids") or []},
                                         {"_id": 0, "id": 1, "status": 1}, include_deleted=False)
    return [{**o, "supply_stage": supply_stage((pos.get(i) or {}).get("status") for i in o.get("converted_to_po_ids") or [])}
            for o in orders]


# ───────────── satu pesanan: buka, ubah draf, ajukan, batalkan (M-127, M-217) ─────────────

_KIND_LABEL = {"kdo": "dapur (Kitchen)", "bdo": "bar (Bar)", "fdo": "floor (Floor)"}


async def _own_order(id_: str, user: dict) -> dict:
    """Pesanan dalam lingkup toko pengguna (di luar lingkup / bukan pesanan harian = 404) yang jenisnya boleh ia buat."""
    from core.security import load_scoped
    perms = await _user_perms(user)
    doc = await load_scoped(STORAGE, id_, {**user, "permissions": sorted(perms)}, label="Pesanan")
    kind = doc.get("source")
    if kind not in KINDS:
        raise NotFoundError("Pesanan")
    if not perms & {"*", f"outlet.{kind}.create"}:
        raise ForbiddenError(f"Ini pesanan {_KIND_LABEL[kind]}. Akun Anda tidak punya izin untuk pesanan bagian itu.")
    return doc


async def get_order(id_: str, *, user: dict) -> dict:
    """Isi satu pesanan untuk staf dapur/bar/floor (tidak punya izin halaman PR): barang, pemohon, persetujuan, alasan tolak."""
    doc = await _own_order(id_, user)
    db = get_db()
    out = (await _with_supply(await procurement_reads.with_item_names([serialize(doc)])))[0]
    names = {u["id"]: u.get("full_name") async for u in db.users.find(
        {"id": {"$in": [doc.get("requester_user_id"), doc.get("cancelled_by")]}}, {"_id": 0, "id": 1, "full_name": 1})}
    outlet = await db.outlets.find_one({"id": doc.get("outlet_id")}, {"_id": 0, "name": 1})
    return {**out, "kind": doc["source"], "requester_name": names.get(doc.get("requester_user_id")),
            "cancelled_by_name": names.get(doc.get("cancelled_by")),
            "outlet_name": (outlet or {}).get("name"),
            "est_total": cents_to_float(pr_estimate_sen(out.get("lines") or []))}


async def update(id_: str, payload: dict, *, user: dict) -> dict:
    """Simpan perubahan draf (atau simpan + ajukan bila `status: submitted`). Barang & harga diisi seperti pesanan baru."""
    doc = await _own_order(id_, user)
    outlet_id = payload.get("outlet_id") or doc.get("outlet_id")
    from core.security import enforce_outlet_scope
    enforce_outlet_scope({**user, "permissions": sorted(await _user_perms(user))}, outlet_id or "__missing__")
    if doc.get("status") == "draft":  # selain draf ditolak `update_pr` — jangan sampai membuat barang baru dulu
        payload = {**payload, "lines": await _enrich_lines_with_market_list(payload.get("lines") or [], user=user,
                                                                            outlet_id=outlet_id)}
    return await procurement_service.update_pr(id_, payload, user=user)


async def submit(id_: str, *, user: dict) -> dict:
    await _own_order(id_, user)
    return await procurement_service.submit_pr(id_, user=user)


async def cancel(id_: str, *, user: dict, reason: Optional[str] = None) -> dict:
    await _own_order(id_, user)
    return await procurement_service.cancel_pr(id_, user=user, reason=reason)


async def create(payload: dict, *, kind: str, user: dict) -> dict:
    _kinds([kind])
    outlet_id = payload.get("outlet_id")
    if not outlet_id:
        raise ValidationError("outlet_id wajib", field="outlet_id")
    from core.security import enforce_outlet_scope  # DUP-03
    enforce_outlet_scope({**user, "permissions": sorted(await _user_perms(user))}, outlet_id or "__missing__")

    # Auto-create items not in market list as pending_review
    lines = payload.get("lines", [])
    enriched_lines = await _enrich_lines_with_market_list(lines, user=user, outlet_id=outlet_id)

    enriched = {**payload, "source": kind, "lines": enriched_lines}
    return await procurement_service.create_pr(enriched, user=user)


async def _enrich_lines_with_market_list(lines: list[dict], *, user: dict, outlet_id: str | None = None) -> list[dict]:
    """For each line without item_id, try to resolve from items master.
    If not found, auto-create as pending_review in market list.

    Additionally, ALWAYS resolve unit_cost from latest market_list_prices entry
    (if missing in payload) so the Outlet Operational Budget guard can compute
    pr_total correctly.
    """
    import uuid as _uuid
    from datetime import datetime as _dt, timezone as _tz
    db = get_db()

    from services import sourcing_service, vendor_item_service
    region_id = await sourcing_service.region_of_outlet(outlet_id)

    async def _latest_unit_cost(item_id: str, unit: str | None) -> float:
        """Estimasi harga per satuan baris: acuan periode berjalan (wilayah toko) → penawaran berlaku termurah → harga
        beli terakhir → 0 (belum pernah dibeli). Harga satuan lain dikonversi. B-3: dulu tanpa acuan & penawaran = Rp 0,
        sehingga 5.000 kg daging lolos anggaran dan cukup satu penyetuju."""
        item = await db.items.find_one({"id": item_id, "deleted_at": None})
        if not item:
            return 0.0
        base = item.get("unit_default")
        unit = unit or base
        for u in dict.fromkeys((unit, base)):
            bm = await sourcing_service.benchmark_for(item, u, region_id)
            price = convert_price(item, bm["ref_price"], u, unit) if bm and bm.get("ref_price") else None
            if price:
                return price
        offers = [p for o in await sourcing_service.active_offers([item_id], region_id)
                  if (p := convert_price(item, o.get("price") or 0, o.get("unit") or o.get("unit_norm"), unit))]
        if offers:
            return min(offers)
        last = (await procurement_reads.last_posted_gr_line_by_item([item_id])).get(item_id) or {}
        known = (await vendor_item_service.latest_prices([item_id])).get(item_id) or {}
        return (convert_price(item, last.get("unit_cost") or 0, last.get("unit"), unit)
                or convert_price(item, known.get("price") or 0, known.get("unit"), unit) or 0.0)

    async def _resolve_unit_cost(ln: dict) -> float:
        # Caller-provided unit_cost wins
        provided = ln.get("unit_cost")
        if provided is not None and float(provided or 0) > 0:
            return float(provided)
        iid = ln.get("item_id")
        if iid:
            return await _latest_unit_cost(iid, ln.get("unit"))
        return 0.0

    enriched = []
    # B4 fix: batch-lookup items by ID (was N+1 find_one per line)
    all_item_ids = list({ln["item_id"] for ln in lines if ln.get("item_id")})
    items_raw = await db.items.find(
        {"id": {"$in": all_item_ids}, "deleted_at": None},
        {"id": 1, "name": 1, "unit_default": 1, "_id": 0}
    ).to_list(len(all_item_ids) + 1) if all_item_ids else []
    items_by_id = {i["id"]: i for i in items_raw}

    for ln in lines:
        item_id = ln.get("item_id")
        name = (ln.get("name") or ln.get("item_name") or "").strip()
        if item_id:
            # Already has item_id — use pre-loaded map
            item = items_by_id.get(item_id) or await db.items.find_one({"id": item_id, "deleted_at": None})
            if item:
                _uc = await _resolve_unit_cost(ln)
                ln_out = {**ln, "unit_cost": _uc, "est_cost": _uc}  # SSOT-07: approval tier sees the price
                enriched.append(ln_out)
                continue
        if not name:
            _uc = await _resolve_unit_cost(ln)
            enriched.append({**ln, "unit_cost": _uc, "est_cost": _uc})
            continue
        # Try to find by name (case insensitive)
        item = await db.items.find_one({
            "name": exact_ci(name),  # S-22: nama dicocokkan sebagai teks, bukan regex
            "deleted_at": None,
        })
        if item:
            ln2 = {**ln, "item_id": item["id"], "name": item["name"]}
            ln2["unit_cost"] = await _resolve_unit_cost(ln2)
            enriched.append(ln2)
        else:
            # Auto-create new item as pending_review
            new_item = {
                "id": str(_uuid.uuid4()),
                "code": f"NEW-{str(_uuid.uuid4())[:8].upper()}",
                "name": name,
                "unit_default": ln.get("unit", "pcs"),
                "category_id": None,
                "ml_status": "pending_review",
                "created_from": "kdo_bdo_fdo",
                "active": True,
                "conversion_units": [],
                "brand_availability": [],
                "is_direct_purchase": False,
                "created_at": _dt.now(_tz.utc).isoformat(),
                "updated_at": _dt.now(_tz.utc).isoformat(),
                "deleted_at": None,
                "created_by": user["id"],
            }
            await db.items.insert_one(new_item)
            # Notify admin/master_data managers about new pending item
            try:
                from services import notification_service
                from core.security import users_with_any_perm
                # Penerima lewat fungsi resmi (izin dari peran, pengguna `status: active`). Dulu memfilter
                # `users.active: True` — field yang tidak dimiliki pengguna, jadi notifikasi tidak sampai (audit B13).
                mgmt_users = await users_with_any_perm(
                    ["admin.master_data.manage", "inventory.market_list.manage"], projection={"_id": 0, "id": 1})
                if mgmt_users:
                    for u in mgmt_users[:10]:
                        await notification_service.push(
                            user_id=u["id"],
                            type="market_list_pending",
                            title="Item baru menunggu approval",
                            body=f"'{name}' otomatis dibuat dari {ln.get('source', 'KDO/BDO/FDO')}. Klik untuk review.",
                            link="/procurement/sourcing?tab=benchmarks",
                            source_type="item",
                            source_id=new_item["id"],
                        )
            except Exception:  # noqa: BLE001
                pass
            new_line = {**ln, "item_id": new_item["id"], "name": name}
            new_line["unit_cost"] = await _resolve_unit_cost(new_line)
            enriched.append(new_line)
    return enriched


async def favorites(*, outlet_id: str, kind: str, limit: int = 12) -> list[dict]:
    """Compute the most-frequent items used in this outlet's KDO/BDO/FDO PRs in the last 30 days."""
    db = get_db()
    cutoff = days_ago_str(30)  # request_date = tanggal bisnis WIB (ADR-0014)
    cursor = db[STORAGE].find(
        {**_order_query(kinds=[kind], outlet_ids=[outlet_id], date_from=cutoff),
         "status": {"$nin": ["draft", "cancelled", "rejected"]}},
    ).sort("request_date", -1).limit(200)

    counts: dict[str, dict] = {}
    async for pr in cursor:
        for ln in pr.get("lines") or []:
            key = ln.get("item_id") or (ln.get("name") or ln.get("item_name") or "").strip().lower()
            if not key:
                continue
            entry = counts.setdefault(key, {
                "key": key,
                "item_id": ln.get("item_id"),
                "name": ln.get("name") or ln.get("item_name") or "",
                "unit": ln.get("unit") or "pcs",
                "count": 0,
                "last_qty": float(ln.get("qty", 0) or 0),
                "last_request_date": pr.get("request_date"),
            })
            entry["count"] += 1
            # keep the most recent qty
            if pr.get("request_date") and pr.get("request_date") >= entry.get("last_request_date", ""):
                entry["last_qty"] = float(ln.get("qty", 0) or entry["last_qty"])
                entry["last_request_date"] = pr.get("request_date")
                entry["unit"] = ln.get("unit") or entry["unit"]
    items = sorted(counts.values(), key=lambda e: (-e["count"], e["name"]))[:limit]
    return items


async def _user_perms(user: dict) -> set:
    from core.security import get_user_permissions
    return await get_user_permissions(user)
