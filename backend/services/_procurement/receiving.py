"""PO yang barangnya ditunggu — bacaan sempit untuk penerima barang di lokasi (M-160).

Gudang & manajer toko tidak memegang izin baca PO: mereka hanya melihat PO lokasinya yang masih menunggu barang, tanpa
nominal di daftar. Harga satuan ada di rincian karena formulir penerimaan membandingkannya dengan faktur."""
from __future__ import annotations

from typing import Optional

from core.db import get_db
from core.enums import GrStatus, PoStatus
from core.exceptions import ConflictError
from core.money import cents_to_float, read_cents
from services import procurement_reads
from services._inventory.units import load_items

RECEIVABLE = (PoStatus.APPROVED, PoStatus.SENT, PoStatus.PARTIAL)
_EPS = 0.01         # sama dengan batas "sudah diterima semua" di `post_gr`


async def _received(po_ids: list[str]) -> dict[str, dict[int, float]]:
    """{po_id: {baris PO: jumlah yang sudah datang}} dari GR yang berlaku."""
    out: dict[str, dict[int, float]] = {i: {} for i in po_ids}
    grs = await procurement_reads.find_grs(po=po_ids, status=GrStatus.POSTED) if po_ids else []
    for g in grs:
        for ln in g.get("lines") or []:
            if (i := ln.get("po_line_index")) is not None:
                got = out[g["po_id"]]
                got[int(i)] = got.get(int(i), 0.0) + float(ln.get("qty_received") or 0)
    return out


async def _names(coll: str, ids) -> dict[str, str]:
    cur = get_db()[coll].find({"id": {"$in": list({i for i in ids if i})}}, {"_id": 0, "id": 1, "name": 1})
    return {d["id"]: d.get("name") async for d in cur}


def _left(po: dict, got: dict[int, float]) -> list[tuple[int, dict, float]]:
    """(nomor baris, baris PO, sisa) yang masih ditunggu."""
    rows = [(i, ln, round(float(ln.get("qty") or 0) - got.get(i, 0.0), 6)) for i, ln in enumerate(po.get("lines") or [])]
    return [r for r in rows if r[2] > _EPS]


def _head(po: dict, vendors: dict, outlets: dict) -> dict:
    return {"id": po["id"], "doc_no": po.get("doc_no"), "status": po.get("status"), "order_date": po.get("order_date"),
            "expected_delivery_date": po.get("expected_delivery_date"),
            "vendor_id": po.get("vendor_id"), "vendor_name": vendors.get(po.get("vendor_id")),
            "outlet_id": po.get("outlet_id"), "outlet_name": outlets.get(po.get("outlet_id"))}


async def list_receivable(*, outlet_ids: Optional[list[str]], search: Optional[str] = None, page: int = 1,
                          per_page: int = 20) -> tuple[list[dict], dict]:
    """PO yang barangnya belum lengkap, yang dijanjikan paling awal dulu. `outlet_ids` None = semua lokasi. `search` = nomor
    PO, nama supplier, atau nama barang."""
    pos = await procurement_reads.find_pos(status=RECEIVABLE, **({} if outlet_ids is None else {"outlet": outlet_ids}))
    vendors = await _names("vendors", (p.get("vendor_id") for p in pos))
    outlets = await _names("outlets", (p.get("outlet_id") for p in pos))
    received = await _received([p["id"] for p in pos])
    rows, needle = [], (search or "").strip().casefold()
    for po in pos:
        left = _left(po, received[po["id"]])
        head = _head(po, vendors, outlets)
        items = [{"name": ln.get("item_name"), "qty": qty, "unit": ln.get("unit")} for _, ln, qty in left]
        text = " ".join(str(v or "") for v in (head["doc_no"], head["vendor_name"], *(i["name"] for i in items))).casefold()
        if left and needle in text:
            rows.append({**head, "items": items[:3], "item_count": len(items)})
    rows.sort(key=lambda r: (r["expected_delivery_date"] or "9999", r["order_date"] or "", r["doc_no"] or ""))
    skip = (page - 1) * per_page
    return rows[skip:skip + per_page], {"page": page, "per_page": per_page, "total": len(rows)}


async def receivable_detail(po: dict) -> dict:
    """Isi formulir penerimaan satu PO: hanya baris yang masih ditunggu, dengan sisanya."""
    if po.get("status") not in RECEIVABLE:
        waiting = po.get("status") in (PoStatus.DRAFT, PoStatus.AWAITING_APPROVAL)
        raise ConflictError(f"{po.get('doc_no')} " + ("belum disetujui, jadi barangnya belum bisa diterima. Hubungi bagian pembelian."
                                                      if waiting else "sudah diterima semua, ditutup, atau dibatalkan."),
                            code="PO_NOT_RECEIVABLE")
    left = _left(po, (await _received([po["id"]]))[po["id"]])
    items = await load_items(ln.get("item_id") for _, ln, _ in left)
    head = _head(po, await _names("vendors", [po.get("vendor_id")]), await _names("outlets", [po.get("outlet_id")]))
    return {**head, "payment_terms_days": po.get("payment_terms_days"), "lines": [{
        "po_line_index": i, "item_id": ln.get("item_id"), "item_name": ln.get("item_name"), "unit": ln.get("unit"),
        "qty": ln.get("qty"), "qty_remaining": qty, "tax_rate": ln.get("tax_rate") or 0,
        # money-ok: harga satuan (tarif ADR-0004), bukan nominal
        "unit_cost": ln.get("unit_cost") or 0, "discount": cents_to_float(read_cents(ln, "discount")),
        "track_batch": bool((items.get(ln.get("item_id")) or {}).get("track_batch")),
        "track_expiry": bool((items.get(ln.get("item_id")) or {}).get("track_expiry")),
    } for i, ln, qty in left]}
