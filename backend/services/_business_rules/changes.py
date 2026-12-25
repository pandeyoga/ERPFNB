"""Jejak perubahan aturan bisnis: siapa mengubah nilai apa, dari berapa ke berapa, kapan (tampil di "Riwayat Aturan").

Disimpan di dokumen aturannya (`change_log`) dalam tulisan yang sama dengan nilai barunya, jadi tidak bisa terlewat dan
tidak ikut masa simpan `audit_log`; `audit_log` tetap mencatat dokumen lengkap sebelum/sesudah. Nomor `version` sengaja
tidak dinaikkan: aturan dengan versi tertinggi yang menang (`query.get_active_rule`), jadi mengedit aturan lama akan
mengalahkan aturan yang sudah dijadwalkan sesudahnya.
"""
from __future__ import annotations

from typing import Any, Optional

from pymongo import ReturnDocument

from core.db import get_db
from core.exceptions import ConflictError
from services._business_rules._common import _now

KEEP = 200  # perubahan terakhir per aturan; yang lebih lama tetap ada di audit_log
_FIELDS = ("name", "description", "active", "effective_from", "effective_to", "scope_type", "scope_id")
_EMPTY = (None, "")


def flat(data: Any, prefix: str = "") -> dict[str, Any]:
    """{"a": {"b": 1}} → {"a.b": 1}, supaya yang tercatat hanya angka yang berubah."""
    out: dict[str, Any] = {}
    for key, val in (data or {}).items():
        path = f"{prefix}{key}"
        out.update(flat(val, f"{path}.") if isinstance(val, dict) and val else {path: val})
    return out


def diff(before: dict, after: dict) -> list[dict]:
    """Nilai yang berbeda. Kunci `before`/`after` tidak ada bila nilainya memang belum pernah diisi/dihapus."""
    out = [{"field": f, "before": before.get(f), "after": after.get(f)} for f in _FIELDS
           if before.get(f) != after.get(f) and not (before.get(f) in _EMPTY and after.get(f) in _EMPTY)]
    old, new = flat(before.get("rule_data")), flat(after.get("rule_data"))
    for key in [*old, *(k for k in new if k not in old)]:
        if key in old and key in new and old[key] == new[key]:
            continue
        out.append({"field": f"rule_data.{key}", **({"before": old[key]} if key in old else {}),
                    **({"after": new[key]} if key in new else {})})
    return out


def created(doc: dict, *, note: Optional[str] = None) -> dict:
    """Jejak pertama aturan: siapa membuatnya, kapan, dengan nilai apa. `note` = aturan yang digantikannya."""
    first = {k: doc.get(k) for k in ("rule_data", "effective_from", "effective_to")}
    return {"at": doc["created_at"], "by": doc["created_by"], "action": "create", "changes": diff({}, first),
            **({"note": note} if note else {})}


async def save(before: dict, update: dict, *, user: dict, note: Optional[str] = None) -> dict:
    """Simpan `update` beserta jejaknya; → dokumen sesudahnya. 409 bila aturan berubah di antara dibaca dan disimpan,
    supaya nilai lama di jejak selalu benar."""
    now = _now()
    op: dict[str, Any] = {"$set": {**update, "updated_at": now, "updated_by": user["id"]}}
    changes = diff(before, {**before, **update})
    if changes:
        entry = {"at": now, "by": user["id"], "changes": changes, **({"note": note} if note else {})}
        op["$push"] = {"change_log": {"$each": [entry], "$slice": -KEEP}}
    after = await get_db().business_rules.find_one_and_update(
        {"id": before["id"], "deleted_at": None, "updated_at": before.get("updated_at")}, op,
        return_document=ReturnDocument.AFTER)
    if not after:
        raise ConflictError("Aturan ini baru saja diubah orang lain. Muat ulang halaman, lalu simpan lagi.")
    return after


def snapshot(doc: dict) -> dict:
    """Dokumen untuk audit_log tanpa jejaknya sendiri (supaya entri audit tidak membesar tiap perubahan)."""
    return {k: v for k, v in doc.items() if k != "change_log"}


async def with_names(rows: list[dict]) -> list[dict]:
    """Tambahkan `by_name` ke tiap jejak untuk ditampilkan; urutan terbaru di atas. Aturan dari sebelum pembuatannya dicatat tetap
    menyebut kapan dan oleh siapa ia dibuat (tanpa nilai: nilainya bisa sudah berubah)."""
    for r in rows:
        log = r.get("change_log") or []
        if r.get("created_at") and not any(c.get("action") == "create" for c in log):
            r["change_log"] = [{"at": r["created_at"], "by": r.get("created_by"), "action": "create", "changes": []}, *log]
    ids = sorted({c["by"] for r in rows for c in r.get("change_log") or [] if c.get("by")})
    names = {u["id"]: u.get("full_name") async for u in get_db().users.find(
        {"id": {"$in": ids}}, {"_id": 0, "id": 1, "full_name": 1})} if ids else {}
    for r in rows:
        if r.get("change_log"):
            r["change_log"] = [{**c, "by_name": names.get(c.get("by"))} for c in reversed(r["change_log"])]
    return rows
