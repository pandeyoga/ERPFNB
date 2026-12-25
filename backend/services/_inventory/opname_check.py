"""Hitungan opname yang menyimpang jauh dari stok sistem (M-189): salah letak koma (445 padahal 44,5) dibukukan jutaan
rupiah tanpa peringatan.

Satu aturan untuk layar dan server: layar memberi tanda saat mengetik (angka batas dikirim di `large_variance_rule`),
server menahan pengajuan sampai tiap barang itu dikonfirmasi benar. Aturan ini tidak menghalangi hitungan yang memang
benar: cukup dikonfirmasi. "Jauh" bila salah satu terpenuhi:

1. hitungan minimal `times` kali stok sistem, atau paling banyak sepersekian `times` darinya (pola koma tergeser), dan
   nilai selisihnya minimal `times_min_value` rupiah (atau harganya belum diketahui);
2. selisih minimal `share` bagian dari stok sistem dan nilainya minimal `share_min_value` rupiah.

Hitungan 0 (habis) hanya dinilai dengan aturan 2 karena bukan pola salah koma.

Barang ber-batch yang baru sebagian batchnya diisi belum terhitung selesai (`partial_lines`): sisanya dianggap sama dengan
catatan, jadi pengajuannya juga ditahan sampai dipastikan memang tidak dihitung.
"""
from __future__ import annotations

from typing import Iterable, Mapping, Optional

from core.money import cents_to_float, to_cents
from services._inventory.valuation import amount_sen

RULE = {"times": 5, "times_min_value": 100_000, "share": 0.5, "share_min_value": 1_000_000}
EPS = 1e-6


def is_large(system_qty, counted_qty, unit_cost) -> bool:
    system, counted = float(system_qty or 0), float(counted_qty or 0)
    diff = abs(counted - system)
    if diff <= EPS:
        return False
    value = abs(amount_sen(diff, unit_cost))
    shifted = system > EPS and counted > EPS and max(counted / system, system / counted) >= RULE["times"] - EPS
    if shifted and (value >= to_cents(RULE["times_min_value"]) or not unit_cost):
        return True
    return diff >= RULE["share"] * abs(system) - EPS and value >= to_cents(RULE["share_min_value"])


def _system(row: dict) -> float:
    """Stok pembanding: stok saat diajukan bila sudah dihitung, selain itu stok saat sesi dimulai."""
    now = row.get("system_qty_at_submit")
    return float((row.get("system_qty") if now is None else now) or 0)


def _missing(ln: dict) -> list[dict]:
    """Batch yang menurut catatan masih ada isinya tetapi belum dihitung, padahal batch lain barang itu sudah."""
    if ln.get("counted_qty") is None:
        return []
    return [b for b in ln.get("batches") or [] if b.get("counted_qty") is None and float(b.get("system_qty") or 0) > EPS]


def counted_items(lines: Iterable[dict]) -> int:
    """Barang yang selesai dihitung; barang ber-batch baru selesai bila semua batchnya yang masih ada isinya sudah diisi."""
    return sum(1 for ln in lines if ln.get("counted_qty") is not None and not _missing(ln))


def partial_lines(lines: Iterable[dict]) -> list[dict]:
    """Barang yang baru sebagian batchnya dihitung + batch yang tertinggal."""
    out = []
    for ln in lines:
        left = _missing(ln)
        if left:
            done = sum(1 for b in ln["batches"] if b.get("counted_qty") is not None)
            out.append({"item_id": ln["item_id"], "item_name": ln.get("item_name") or ln["item_id"], "unit": ln.get("unit"),
                        "missing": len(left), "total": len(left) + done,
                        "batches": [{k: b.get(k) for k in ("batch_no", "expiry_date", "system_qty")} for b in left]})
    return out


def large_lines(lines: Iterable[dict], costs: Optional[Mapping[str, float]] = None) -> list[dict]:
    """Barang terhitung yang menyimpang jauh, nilai terbesar dulu. Barang ber-batch juga diperiksa per batch supaya salah
    ketik di satu batch tidak tertutup batch lain. `costs` = harga rata-rata terkini per barang."""
    out = []
    for ln in lines:
        if ln.get("counted_qty") is None:
            continue
        cost = (costs or {}).get(ln["item_id"], ln.get("unit_cost")) or 0
        system, counted = _system(ln), float(ln["counted_qty"])
        batches = [b for b in ln.get("batches") or [] if b.get("counted_qty") is not None]
        if not (is_large(system, counted, cost) or any(is_large(_system(b), b["counted_qty"], cost) for b in batches)):
            continue
        variance = round(counted - system, 4)
        out.append({"item_id": ln["item_id"], "item_name": ln.get("item_name") or ln["item_id"], "unit": ln.get("unit"),
                    "system_qty": round(system, 4), "counted_qty": round(counted, 4), "variance": variance,
                    "variance_value": cents_to_float(amount_sen(variance, cost))})
    out.sort(key=lambda r: -abs(r["variance_value"]))
    return out
