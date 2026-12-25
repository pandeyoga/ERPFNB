"""Perkiraan harga baris permintaan barang (PR, KDO/BDO/FDO) yang dibuat tanpa harga — M-126.

Keputusan pemilik: harga terisi otomatis dari pembelian TERAKHIR. Urutannya: barang datang (GR) terakhir di toko itu →
pembelian terakhir di mana pun (GR atau PO, yang terbaru) → harga acuan → penawaran supplier → harga katalog vendor.
Selalu dikonversi ke satuan baris. Baris yang tetap tanpa harga ditandai `unknown`: nilai dokumennya tidak diketahui, jadi
mesin persetujuan (`_approval/evaluator`) menaikkannya ke jenjang tertinggi — tidak pernah dianggap Rp 0.

`price_source` di baris PR: kosong = harga diketik pembuatnya; nilai lain = perkiraan server."""
from typing import Optional

from core.exceptions import ValidationError
from services import procurement_reads
from services._inventory.units import convert_price, load_items

LAST_PURCHASE, REFERENCE, OFFER, ESTIMATE, UNKNOWN = "last_purchase", "reference", "offer", "estimate", "unknown"
AUTO_SOURCES = (LAST_PURCHASE, REFERENCE, OFFER)     # dihitung ulang tiap kali disimpan/diajukan, supaya tetap terbaru


def typed_price(ln: dict) -> float:
    """Harga satuan yang tercatat di baris (0 = belum ada)."""
    # money-ok: harga per satuan (tarif ADR-0004), bukan nominal
    return float(ln.get("unit_cost") or ln.get("est_cost") or 0)


def require_po_prices(lines: list[dict], *, saved: bool = False) -> None:
    """PO dikirim ke supplier, jadi harganya harus sudah pasti (M-126: harga yang belum diketahui bukan Rp 0). Dulu PR tanpa
    harga menjadi PO Rp 0 yang cukup disetujui jenjang terendah dan lolos anggaran. `saved` = PO yang sudah tersimpan."""
    missing = [(i, ln) for i, ln in enumerate(lines or []) if not typed_price(ln)]
    if not missing:
        return
    names = [ln.get("item_name") or ln.get("name") or f"baris {i + 1}" for i, ln in missing]
    which = ", ".join(names[:3]) + (f", dan {len(names) - 3} barang lain" if len(names) > 3 else "")
    fix = ("Batalkan PO ini, lalu buat lagi dengan harga dari supplier." if saved
           else "Isi harga dari supplier, atau hapus barisnya. Barang bonus cukup ditulis di catatan PO.")
    raise ValidationError(f"Harga {which} belum diisi, jadi PO ini belum bisa {'diajukan atau dikirim' if saved else 'disimpan'}. {fix}",
                          field=f"lines[{missing[0][0]}].unit_cost", code="PO_PRICE_MISSING")


async def _estimate(item: dict, unit: Optional[str], *, own: dict, last: dict, ordered: dict, known: dict,
                    region_id: Optional[str]) -> tuple[float, str]:
    from services import sourcing_service
    anywhere = sorted((last, ordered), key=lambda r: str(r.get("received_date") or r.get("order_date") or "")[:10], reverse=True)
    for bought in (own, *anywhere):
        if found := convert_price(item, bought.get("unit_cost") or 0, bought.get("unit"), unit):
            return found, LAST_PURCHASE
    for u in dict.fromkeys((unit, item.get("unit_default"))):
        bm = await sourcing_service.benchmark_for(item, u, region_id)
        if found := bm and convert_price(item, bm.get("ref_price") or 0, u, unit):
            return found, REFERENCE
    offers = [p for o in await sourcing_service.active_offers([item["id"]], region_id)
              if (p := convert_price(item, o.get("price") or 0, o.get("unit") or o.get("unit_norm"), unit))]
    if offers:
        return min(offers), OFFER
    if found := convert_price(item, known.get("price") or 0, known.get("unit"), unit):
        return found, REFERENCE
    return 0.0, UNKNOWN


async def estimate_prices(pairs: list[tuple[str, str]], *, outlet_id: Optional[str]) -> list[dict]:
    """[(item_id, satuan)] → harga perkiraan tiap pasangan untuk ditampilkan di form, sebelum PR disimpan."""
    lines = await fill_prices([{"item_id": i, "unit": u} for i, u in pairs], outlet_id=outlet_id)
    return [{k: ln[k] for k in ("item_id", "unit", "unit_cost", "price_source")} for ln in lines]


async def fill_prices(lines: list[dict], *, outlet_id: Optional[str]) -> list[dict]:
    """Baris dengan harga: yang diketik pembuat dipertahankan, yang kosong (atau perkiraan lama) diisi harga terakhir."""
    need = [ln for ln in lines if not typed_price(ln) or ln.get("price_source") in AUTO_SOURCES]
    ids = list(dict.fromkeys(ln["item_id"] for ln in need if ln.get("item_id")))
    items = {i: it for i, it in (await load_items(ids)).items() if not it.get("deleted_at")}
    own, last, ordered, known, region_id = {}, {}, {}, {}, None
    if items:
        from services import sourcing_service, vendor_item_service
        region_id = await sourcing_service.region_of_outlet(outlet_id)
        own = await procurement_reads.last_posted_gr_line_by_item(ids, outlet=outlet_id) if outlet_id else {}
        last = await procurement_reads.last_posted_gr_line_by_item(ids)
        ordered = await procurement_reads.last_sent_po_line_by_item(ids)
        known = await vendor_item_service.latest_prices(ids)
    out = []
    for ln in lines:
        price = typed_price(ln)
        if price and ln.get("price_source") not in AUTO_SOURCES:
            keep = {"price_source": ESTIMATE} if ln.get("price_source") == ESTIMATE else {}
            out.append({**{k: v for k, v in ln.items() if k != "price_source"}, "unit_cost": price, "est_cost": price, **keep})
            continue
        item, source = items.get(ln.get("item_id")), UNKNOWN
        found = 0.0
        if item:
            found, source = await _estimate(item, ln.get("unit") or item.get("unit_default"), region_id=region_id,
                                            own=own.get(item["id"]) or {}, last=last.get(item["id"]) or {},
                                            ordered=ordered.get(item["id"]) or {}, known=known.get(item["id"]) or {})
        if not found:       # tak ada riwayat: perkiraan yang dibawa pemanggil (saran restock AI) atau harga lama di draf
            found = price or float(ln.get("estimated_price") or 0)      # money-ok: harga per satuan (tarif)
            source = ESTIMATE if found else UNKNOWN
        out.append({**ln, "unit_cost": found, "est_cost": found, "price_source": source})
    return out
