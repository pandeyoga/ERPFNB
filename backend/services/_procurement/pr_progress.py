"""Kemajuan PR → PO per baris (M-135) — murni, tanpa akses database.

PR menyimpan `po_allocations: [{po_id, line_index, qty}]` (qty dalam satuan baris PR). Sisa per baris dihitung dari situ,
sehingga baris yang dicoret atau dikurangi saat membuat PO tetap terlihat belum dipesan. Dulu PR ditandai "converted"
per dokumen dan barang sisanya hilang dari daftar kerja.

Status PR tetap memakai kosakata lama: masih ada sisa → `approved` (bisa dibuat PO lagi), habis → `converted`.
`order_progress` (dihitung saat dibaca): none | partial | full | closed (sisa ditutup dengan alasan).
PR `converted` tanpa `po_allocations` = dikonversi versi lama → dianggap habis.
"""
from __future__ import annotations

from typing import Optional

from core.exceptions import ConflictError, ValidationError
from services._inventory.units import factor_to_base, same_unit

_EPS = 1e-6


def line_name(ln: dict) -> str:
    return ln.get("item_name") or ln.get("name") or ""     # KDO/BDO/FDO lama menyimpan `name`


def _key(ln: dict) -> str:
    return " ".join(line_name(ln).split()).casefold()


def _qty(ln: dict) -> float:
    return float(ln.get("qty") or 0)


def _is_legacy_full(pr: dict) -> bool:
    return pr.get("status") == "converted" and "po_allocations" not in pr


def ordered(pr: dict) -> list[float]:
    """Qty yang sudah dipesan per baris PR (tidak melebihi qty baris)."""
    lines = pr.get("lines") or []
    if _is_legacy_full(pr):
        return [_qty(ln) for ln in lines]
    out = [0.0] * len(lines)
    for a in pr.get("po_allocations") or []:
        if 0 <= a["line_index"] < len(out):
            out[a["line_index"]] += float(a["qty"])
    return [min(o, _qty(ln)) for o, ln in zip(out, lines)]


def remaining(pr: dict) -> list[float]:
    """Sisa yang belum dipesan per baris (0 bila sisanya sudah ditutup)."""
    if pr.get("remainder_closed_at"):
        return [0.0] * len(pr.get("lines") or [])
    out = [round(_qty(ln) - o, 6) for ln, o in zip(pr.get("lines") or [], ordered(pr))]
    return [r if r > _EPS else 0.0 for r in out]


def committed_lines(pr: dict) -> list[dict]:
    """Baris PR yang masih memakai anggaran toko: sisa yang ditutup (tidak jadi dibeli) tidak dihitung lagi."""
    lines = pr.get("lines") or []
    if not pr.get("remainder_closed_at"):
        return lines
    return [{**ln, "qty": o} for ln, o in zip(lines, ordered(pr))]


def is_full(pr: dict) -> bool:
    return not any(remaining(pr))


def with_progress(pr: Optional[dict]) -> Optional[dict]:
    """PR siap baca: `qty_ordered`/`qty_remaining` per baris + `order_progress`."""
    if not pr:
        return pr
    done, left = ordered(pr), remaining(pr)
    progress = ("closed" if pr.get("remainder_closed_at") else "full" if done and not any(left)
                else "partial" if any(done) else "none")
    return {**pr, "order_progress": progress,
            "lines": [{**ln, "qty_ordered": round(o, 6), "qty_remaining": r}
                      for ln, o, r in zip(pr.get("lines") or [], done, left)]}


def _factor(unit_from: Optional[str], unit_to: Optional[str], item: Optional[dict]) -> Optional[float]:
    """Faktor qty `unit_from` → `unit_to`; None bila tidak bisa dibandingkan."""
    if not unit_from or not unit_to or same_unit(unit_from, unit_to):
        return 1.0
    try:
        base = item or {"unit_default": unit_to}
        return factor_to_base(base, unit_from)[0] / factor_to_base(base, unit_to)[0]
    except (ValidationError, ZeroDivisionError):
        return None


def _candidates(po_line: dict, prs: list[dict], left: dict[str, list[float]]) -> list[tuple[dict, int]]:
    """Baris PR yang dipenuhi baris PO ini: rujukan eksplisit dari layar, selain itu item/nama yang sama."""
    refs = po_line.get("pr_refs") or []
    if refs:
        by_id, out = {p["id"]: p for p in prs}, []
        for r in refs:
            pr, i = by_id.get(r.get("pr_id")), r.get("line_index")
            if not pr or not isinstance(i, int) or not 0 <= i < len(pr.get("lines") or []):
                raise ValidationError("Rujukan baris PR tidak dikenal — muat ulang form PO", field="lines.pr_refs")
            if left[pr["id"]][i] <= 0:
                raise ConflictError(f"{line_name(pr['lines'][i])} pada {pr.get('doc_no')} sudah dipesan di PO lain — "
                                    "muat ulang form PO", code="PR_LINE_ALREADY_ORDERED")
            out.append((pr, i))
        return out
    item_id, name = po_line.get("item_id"), _key(po_line)
    return [(p, i) for p in prs for i, ln in enumerate(p.get("lines") or [])
            if (ln.get("item_id") == item_id if item_id and ln.get("item_id") else name and _key(ln) == name)]


def allocate(prs: list[dict], po_lines: list[dict], items: dict[str, dict]) -> dict[str, list[dict]]:
    """{pr_id: [{line_index, qty}]} — bagian tiap baris PR yang dipenuhi PO ini. PR tanpa bagian tidak masuk hasil."""
    left = {p["id"]: remaining(p) for p in prs}
    out: dict[str, list[dict]] = {}
    for pl in po_lines:
        cands = _candidates(pl, prs, left)
        budget: Optional[float] = _qty(pl)      # sisa qty baris PO, dalam satuan baris PO
        for pr, i in cands:
            need = left[pr["id"]][i]
            if need <= 0 or budget <= _EPS:
                continue
            f = _factor(pl.get("unit"), pr["lines"][i].get("unit"), items.get(pl.get("item_id") or ""))
            # satuan tidak sebanding (mis. "dus" vs "pcs" tanpa konversi) → pembeli sudah menghitungnya: baris dianggap terpenuhi
            take = need if f is None else min(need, budget * f)
            if f is not None:
                budget -= take / f
            left[pr["id"]][i] = round(need - take, 6)
            out.setdefault(pr["id"], []).append({"line_index": i, "qty": round(take, 6)})
    return out
