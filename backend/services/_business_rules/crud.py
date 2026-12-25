"""Create/update/duplicate/archive/activate/delete for business rules."""
from __future__ import annotations

import uuid
from contextlib import asynccontextmanager
from typing import Optional

from core.audit import log as audit_log
from core.claims import short_lock
from core.clock import date_label
from core.db import get_db, serialize
from core.exceptions import ConflictError, NotFoundError
from core.tx import run_in_transaction

from services._business_rules import changes
from services._business_rules._common import RULE_TYPE_LABELS, _now
from services._business_rules.overlaps import detect_overlaps, left_over
from services._business_rules.query import get_rule
from services._business_rules.validation import (
    _validate_dates,
    _validate_rule_data,
    _validate_rule_type,
    _validate_scope,
)


async def _next_version(*, scope_type: str, scope_id: str, rule_type: str) -> int:
    db = get_db()
    doc = await db.business_rules.find_one(
        {
            "deleted_at": None,
            "scope_type": scope_type,
            "scope_id": scope_id,
            "rule_type": rule_type,
        },
        sort=[("version", -1)],
    )
    return int((doc or {}).get("version", 0)) + 1


def _q(rule: dict) -> str:
    return f'"{rule.get("name") or RULE_TYPE_LABELS.get(rule.get("rule_type"), "tanpa nama")}"'


def _replace_warning(clash: list[dict], new: dict) -> str:
    """Kalimat untuk ditanyakan ke pengguna sebelum aturan yang sedang aktif digantikan."""
    fates = []
    for old in clash:
        rest = left_over(old, new["effective_from"], new["effective_to"])
        if not rest:
            fates.append(f"{_q(old)} tidak berlaku lagi")
        elif len(rest) == 2:
            fates.append(f"{_q(old)} berhenti mulai {date_label(new['effective_from'])}, lalu berlaku lagi mulai {date_label(rest[1][0])}")
        elif rest[0][1] and new["effective_from"] and rest[0][1] < new["effective_from"]:
            fates.append(f"{_q(old)} berakhir {date_label(rest[0][1])}")
        else:
            fates.append(f"{_q(old)} baru berlaku mulai {date_label(rest[0][0])}")
    dropped = {k for old in clash for k in changes.flat(old.get("rule_data"))} - set(changes.flat(new["rule_data"]))
    return (f"Sudah ada aturan aktif untuk lingkup dan tanggal yang sama. Bila aturan ini berlaku: {'; '.join(fates)}."
            + (f" {len(dropped)} isian aturan lama tidak diisi di aturan ini, jadi mengikuti aturan di atasnya." if dropped else ""))


@asynccontextmanager
async def _room_for(rule: dict, *, replace: bool, exclude_id: Optional[str] = None):
    """Satu aturan aktif per lingkup & tanggal: bergiliran per lingkup, lalu → aturan aktif yang bentrok dengan `rule`. Tanpa `replace`
    ditolak 409 `RULE_OVERLAP` berisi akibatnya, supaya pengguna tahu dulu."""
    key = ":".join(("business_rule", rule["rule_type"], rule["scope_type"], rule["scope_id"]))
    async with short_lock(key, message="Aturan untuk lingkup ini sedang disimpan orang lain. Coba lagi."):
        clash = [] if not rule["active"] else await detect_overlaps(
            rule_type=rule["rule_type"], scope_type=rule["scope_type"], scope_id=rule["scope_id"],
            effective_from=rule["effective_from"], effective_to=rule["effective_to"], exclude_id=exclude_id)
        if clash and not replace:
            raise ConflictError(_replace_warning(clash, rule), code="RULE_OVERLAP")
        yield clash


async def _give_way(clash: list[dict], new: dict, *, user: dict) -> None:
    """Akhiri aturan lama di tanggal yang diambil aturan baru; sisanya tetap berlaku. Tercatat di riwayat aturan lama."""
    for old in clash:
        rest = left_over(old, new["effective_from"], new["effective_to"])
        note = f"Digantikan aturan {_q(new)}"
        patch = {"effective_from": rest[0][0], "effective_to": rest[0][1]} if rest else {"active": False}
        after = await changes.save(old, patch, user=user, note=note)
        await audit_log(user_id=user["id"], entity_type="business_rule", entity_id=old["id"], action="replaced", reason=note,
                        before=serialize(changes.snapshot(old)), after=serialize(changes.snapshot(after)))
        if len(rest) == 2:          # aturan baru hanya sementara: aturan lama berlaku lagi sesudahnya
            await _insert({**old, "effective_from": rest[1][0], "effective_to": rest[1][1]}, user=user,
                          note=f"Lanjutan aturan {_q(old)} sesudah {_q(new)} berakhir")


async def _insert(fields: dict, *, user: dict, note: Optional[str] = None) -> dict:
    now, scope = _now(), {k: fields[k] for k in ("rule_type", "scope_type", "scope_id")}
    doc = {
        "id": str(uuid.uuid4()), **scope, "rule_data": fields["rule_data"], "active": fields["active"],
        "version": int(fields.get("new_version") or await _next_version(**scope)),
        "effective_from": fields["effective_from"], "effective_to": fields["effective_to"],
        "name": fields.get("name") or RULE_TYPE_LABELS.get(fields["rule_type"], fields["rule_type"]),
        "description": fields.get("description"),
        "created_at": now, "updated_at": now, "deleted_at": None, "created_by": user["id"], "updated_by": user["id"],
    }
    doc["change_log"] = [changes.created(doc, note=note)]
    await get_db().business_rules.insert_one(doc)
    await audit_log(user_id=user["id"], entity_type="business_rule", entity_id=doc["id"], action="create",
                    after=serialize(changes.snapshot(doc)))
    return serialize(doc)


def _replaces(clash: list[dict]) -> Optional[str]:
    return f"Menggantikan aturan {', '.join(_q(o) for o in clash)}" if clash else None


async def create_rule(payload: dict, *, user: dict, replace: bool = False) -> dict:
    """Aturan baru. `replace` = pengguna sudah tahu aturan aktif di lingkup & tanggal yang sama akan berakhir."""
    rule = {
        "rule_type": payload.get("rule_type"),
        "scope_type": payload.get("scope_type") or "group", "scope_id": payload.get("scope_id") or "*",
        "rule_data": payload.get("rule_data") or {}, "active": bool(payload.get("active", True)),
        "effective_from": payload.get("effective_from") or None, "effective_to": payload.get("effective_to") or None,
        "name": payload.get("name"), "description": payload.get("description"), "new_version": payload.get("version"),
    }
    _validate_rule_type(rule["rule_type"])
    _validate_scope(rule["scope_type"], rule["scope_id"])
    _validate_dates(rule["effective_from"], rule["effective_to"])
    _validate_rule_data(rule["rule_type"], rule["rule_data"])
    async with _room_for(rule, replace=replace) as clash:
        async def _write() -> dict:
            await _give_way(clash, rule, user=user)
            return await _insert(rule, user=user, note=_replaces(clash))
        return await run_in_transaction(_write)


async def update_rule(rule_id: str, patch: dict, *, user: dict, replace: bool = False, action: str = "update") -> dict:
    before = await get_db().business_rules.find_one({"id": rule_id, "deleted_at": None})
    if not before:
        raise NotFoundError("Rule")
    rule = {k: patch.get(k, before.get(k)) for k in ("rule_type", "scope_type", "scope_id", "effective_from", "effective_to")}
    rule = {**rule, "effective_from": rule["effective_from"] or None, "effective_to": rule["effective_to"] or None,
            "rule_data": patch.get("rule_data", before.get("rule_data") or {}),
            "active": bool(patch.get("active", before.get("active", True)))}
    if patch != {"active": False}:          # aturan lama yang isinya tidak sah tetap bisa diarsipkan
        _validate_rule_type(rule["rule_type"])
        _validate_scope(rule["scope_type"], rule["scope_id"])
        _validate_dates(rule["effective_from"], rule["effective_to"])
        _validate_rule_data(rule["rule_type"], rule["rule_data"])
    update = {**rule, **{k: patch[k] for k in ("name", "description") if k in patch}}

    async with _room_for(rule, replace=replace, exclude_id=rule_id) as clash:
        async def _write() -> dict:
            await _give_way(clash, {**before, **update}, user=user)
            after = await changes.save(before, update, user=user, note=_replaces(clash))
            await audit_log(user_id=user["id"], entity_type="business_rule", entity_id=rule_id, action=action,
                            before=serialize(changes.snapshot(before)), after=serialize(changes.snapshot(after)))
            return after
        return serialize(await run_in_transaction(_write))


async def duplicate_rule(rule_id: str, overrides: dict, *, user: dict) -> dict:
    """Create a new draft version cloned from an existing rule.
    Caller can override scope, effective dates, or rule_data. By default new copy
    starts as active=False (draft) so it can be reviewed before scheduling.
    """
    src = await get_rule(rule_id)
    payload = {
        "rule_type": overrides.get("rule_type", src["rule_type"]),
        "scope_type": overrides.get("scope_type", src.get("scope_type")),
        "scope_id": overrides.get("scope_id", src.get("scope_id")),
        "rule_data": overrides.get("rule_data", src.get("rule_data") or {}),
        "effective_from": overrides.get("effective_from"),
        "effective_to": overrides.get("effective_to"),
        "active": bool(overrides.get("active", False)),
        "name": overrides.get("name") or (src.get("name") or "") + " (Salinan)",
        "description": overrides.get("description") or src.get("description"),
    }
    return await create_rule(payload, user=user)


async def archive_rule(rule_id: str, *, user: dict) -> dict:
    return await update_rule(rule_id, {"active": False}, user=user, action="archive")


async def activate_rule(rule_id: str, *, user: dict, replace: bool = False) -> dict:
    return await update_rule(rule_id, {"active": True}, user=user, replace=replace, action="activate")


async def delete_rule(rule_id: str, *, user: dict) -> None:
    db = get_db()
    before = await db.business_rules.find_one({"id": rule_id, "deleted_at": None})
    if not before:
        raise NotFoundError("Rule")
    await db.business_rules.update_one(
        {"id": rule_id},
        {"$set": {"deleted_at": _now(), "active": False, "updated_at": _now()}},
    )
    await audit_log(
        user_id=user["id"],
        entity_type="business_rule",
        entity_id=rule_id,
        action="delete",
        before=serialize(changes.snapshot(before)),
    )
