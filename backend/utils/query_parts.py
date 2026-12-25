"""Potongan filter MongoDB untuk fungsi baca modul pemilik ("satu angka, satu fungsi", audit skema AK1–AK3).

Modul pemilik (mis. `services/outlet_reads.py`, `services/procurement_reads.py`) menerima kriteria bertipe dari
konsumen lintas domain lalu menyusun filter dengan nama field miliknya sendiri. Modul ini tidak menyentuh koleksi.
"""
from __future__ import annotations

from typing import Any, Optional

from utils.mongo_regex import prefix_match

_SEQ = (list, tuple, set, frozenset)


def split_csv(v: Optional[str]) -> Optional[list[str]]:
    """Parameter query "a,b" → ["a", "b"]; kosong → None (tanpa filter)."""
    return [x.strip() for x in (v or "").split(",") if x.strip()] or None


def one_or_in(value: Any) -> Any:
    """Nilai tunggal → kesamaan; list/tuple/set → `{"$in": [...]}` (list kosong tetap `$in: []` = tidak cocok)."""
    return {"$in": list(value)} if isinstance(value, _SEQ) else value


def put(q: dict, field: str, value: Any) -> dict:
    """`q[field] = one_or_in(value)` bila value bukan None."""
    if value is not None:
        q[field] = one_or_in(value)
    return q


def put_not(q: dict, field: str, value: Any) -> dict:
    """Pengecualian: nilai tunggal → `$ne`, list → `$nin` (None = tanpa filter)."""
    if value is not None:
        q[field] = {"$nin": list(value)} if isinstance(value, _SEQ) else {"$ne": value}
    return q


def put_budget_range(q: dict, field: str, gte: Any, lte: Any) -> dict:
    """Rentang hari anggaran toko (M-082): `budget_date` yang dicatat saat diajukan; dokumen lama tanpa itu = `field`."""
    if gte is not None or lte is not None:
        q["$or"] = [put_range({}, "budget_date", gte=gte, lte=lte), put_range({"budget_date": None}, field, gte=gte, lte=lte)]
    return q


def put_range(q: dict, field: str, *, on: Any = None, gte: Any = None, gt: Any = None, lte: Any = None,
              lt: Any = None, in_: Optional[list] = None, prefix: Optional[str] = None,
              month: Optional[str] = None) -> dict:
    """Filter rentang/tanggal satu field. `month="YYYY-MM"` = `{"$gte": "YYYY-MM-01", "$lte": "YYYY-MM-31"}` (pola
    periode lama atas teks tanggal); `prefix` = diawali (regex di-escape); `on` = kesamaan; `in_` = `$in`."""
    if on is not None:
        q[field] = on
        return q
    if in_ is not None:
        q[field] = {"$in": list(in_)}
        return q
    if prefix is not None:
        q[field] = prefix_match(prefix)
        return q
    rng: dict = {}
    if month is not None:
        rng.update({"$gte": f"{month}-01", "$lte": f"{month}-31"})
    for op, v in (("$gte", gte), ("$gt", gt), ("$lte", lte), ("$lt", lt)):
        if v is not None:
            rng[op] = v
    if rng:
        q[field] = rng
    return q
