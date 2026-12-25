"""Effective-range overlap detection for business rules."""
from __future__ import annotations

from datetime import date, timedelta
from typing import Optional

from core.db import get_db, serialize


def _ranges_overlap(
    a_from: Optional[str],
    a_to: Optional[str],
    b_from: Optional[str],
    b_to: Optional[str],
) -> bool:
    """Treat None on a_from as -inf, None on a_to as +inf (same for b)."""
    a1 = a_from or "0000-01-01"
    a2 = a_to or "9999-12-31"
    b1 = b_from or "0000-01-01"
    b2 = b_to or "9999-12-31"
    return a1 <= b2 and b1 <= a2


def covers(rule: dict, on_date: str) -> bool:
    return _ranges_overlap(rule.get("effective_from"), rule.get("effective_to"), on_date, on_date)


def _shift(day: str, days: int) -> str:
    return (date.fromisoformat(day[:10]) + timedelta(days=days)).isoformat()


def left_over(old: dict, new_from: Optional[str], new_to: Optional[str]) -> list[tuple[Optional[str], Optional[str]]]:
    """Masa berlaku `old` yang tidak tertutup aturan baru: sebelum dan/atau sesudahnya. Kosong = tertutup seluruhnya."""
    start, end = old.get("effective_from") or None, old.get("effective_to") or None
    out = []
    if new_from and (not start or start < new_from):
        out.append((start, _shift(new_from, -1)))
    if new_to and (not end or end > new_to):
        out.append((_shift(new_to, 1), end))
    return out


async def detect_overlaps(
    *,
    rule_type: str,
    scope_type: str,
    scope_id: str,
    effective_from: Optional[str],
    effective_to: Optional[str],
    exclude_id: Optional[str] = None,
) -> list[dict]:
    """Return list of existing rules that overlap with the given range."""
    db = get_db()
    q: dict = {
        "deleted_at": None,
        "active": True,
        "rule_type": rule_type,
        "scope_type": scope_type,
        "scope_id": scope_id,
    }
    if exclude_id:
        q["id"] = {"$ne": exclude_id}
    docs = await db.business_rules.find(q).to_list(200)
    return [
        serialize(d)
        for d in docs
        if _ranges_overlap(effective_from, effective_to, d.get("effective_from"), d.get("effective_to"))
    ]
