"""Admin › Pengguna, Peran & Log Aktivitas — aturan & akses data (P3 / G8: dipindah apa adanya dari routers/admin.py).

Router `/api/admin` hanya mem-parsing body (model Pydantic), memeriksa izin route, memanggil fungsi di sini, dan membentuk
amplop respons. Aturan keamanan tidak berubah:
- S-10 / E-27: aksi atas akun lain hanya bila hak sasaran LEBIH SEMPIT dari hak pelaku (`guard_target`);
- SEC-09: role/outlet yang diberikan harus ada & tidak melebihi hak/lingkup pelaku (`guard_assignment`, `guard_role_perms`);
- peran yang izinnya melebihi hak pelaku tidak bisa diubah/dihapus/dikembalikan ke bawaan (`guard_role_target`), dan izin
  peran tidak bisa dikurangi untuk "menurunkan" pemegangnya ke bawah pelaku (`guard_role_holders`);
- S-12 / R3-02: nonaktif = semua kanal mati (sesi, WA, otomasi AI, digest) (`deactivate_channels`);
- anti terkunci: selalu tersisa pemegang `admin.role.manage` aktif (`ensure_not_last_admin`);
- KP-05: isi mentah log audit hanya untuk `*` / `admin.audit_log.read_raw`; selain itu ringkasan teredaksi + lingkup toko.
"""
from __future__ import annotations

import re
import uuid
from typing import Optional

from pymongo.errors import DuplicateKeyError

from core.audit import log as audit_log
from core.db import get_db, serialize
from core.exceptions import ConflictError, ForbiddenError, NotFoundError, ValidationError
from core.security import USER_SAFE_PROJECTION, get_user_permissions, hash_password_async, is_active_user, scoped_outlet_ids
from core.validators import validate_password_strength
from repositories.base import Repo
from core.clock import now_iso as _now

roles_repo = Repo("roles")


# ───────────────────────────── pengguna ─────────────────────────────

async def list_users(*, q: Optional[str], status: Optional[str], role_id: Optional[str], page: int,
                     per_page: int) -> tuple[list[dict], int]:
    db = get_db()
    query: dict = {"deleted_at": None}
    if status:
        query["status"] = status
    if role_id:
        query["role_ids"] = role_id
    if q:
        rx = {"$regex": re.escape(q), "$options": "i"}
        query["$or"] = [{"full_name": rx}, {"email": rx}]
    skip = (page - 1) * per_page
    items = await db.users.find(query, USER_SAFE_PROJECTION).sort("created_at", -1).skip(skip).limit(per_page) \
        .to_list(per_page)
    total = await db.users.count_documents(query)
    return [serialize(u) for u in items], total


async def guard_target(actor: dict, target: dict, *, action: str) -> None:
    """S-10 / E-27 (audit data 2026-12-12): aksi atas akun lain (ubah, reset sandi, nonaktifkan) hanya boleh bila hak
    akun sasaran LEBIH SEMPIT dari hak pelaku — dulu pemegang `admin.user.reset_password` bisa mereset sandi
    SUPER_ADMIN lalu login sebagai dia. Aturan (pelaku bukan '*'):
    - sasaran berizin '*' (Super Admin) → ditolak;
    - izin sasaran harus himpunan bagian SEJATI dari izin pelaku (setara = ditolak: tidak ada pengambilalihan akun
      sejawat; untuk akun sendiri pakai Ganti Password / profil);
    - pelaku yang dibatasi per toko hanya boleh mengelola akun yang seluruh tokonya di dalam lingkupnya.
    """
    actor_perms = set(actor.get("permissions") or await get_user_permissions(actor))
    if "*" in actor_perms:
        return
    target_perms = await get_user_permissions(target)
    if "*" in target_perms or not target_perms < actor_perms:
        raise ForbiddenError(f"Tidak boleh {action} akun dengan hak setara atau melebihi hak Anda",
                             code="PRIVILEGE_ESCALATION")
    scope = scoped_outlet_ids(actor)
    if scope is not None:
        t_outlets = {o for o in (target.get("outlet_ids") or []) if o}
        if not t_outlets or "*" in t_outlets or not t_outlets <= set(scope):
            raise ForbiddenError(f"Tidak boleh {action} akun di luar lingkup toko Anda", code="OUTLET_OUT_OF_SCOPE")


async def deactivate_channels(user_id: str, *, by: Optional[str] = None) -> None:
    """S-12 / R3-02: nonaktif = SEMUA kanal mati — sesi web (token akses+refresh), tautan WA, otomasi AI, digest."""
    from services.ai.automations import disable_for_owner
    from services.auth_service import revoke_user_sessions
    from services.wa_bot.service import revoke_for_user
    db = get_db()
    now = _now()
    await revoke_user_sessions(user_id)
    await revoke_for_user(user_id, reason="user_disabled", by=by)
    await disable_for_owner(user_id, reason="user_disabled")
    await db.digest_subscriptions.update_many({"user_id": user_id, "enabled": True},
                                              {"$set": {"enabled": False, "disabled_reason": "user_disabled",
                                                        "updated_at": now}})


async def guard_assignment(actor: dict, target_id: Optional[str], role_ids: Optional[list],
                           outlet_ids: Optional[list]) -> None:
    """SEC-09: validate role/outlet ids and block privilege escalation."""
    db = get_db()
    actor_perms = set(actor.get("permissions") or await get_user_permissions(actor))
    is_super = "*" in actor_perms
    if role_ids is not None:
        roles = await db.roles.find({"id": {"$in": role_ids}, "deleted_at": None}).to_list(None)
        if len(roles) != len(set(role_ids)):
            raise ValidationError("role_ids berisi role yang tidak ada", field="role_ids")
        if not is_super:
            if target_id == actor["id"]:
                raise ForbiddenError("Tidak boleh mengubah role milik sendiri", code="PRIVILEGE_ESCALATION")
            granted = set().union(*[set(r.get("permissions", [])) for r in roles]) if roles else set()
            if "*" in granted or not granted <= actor_perms:
                raise ForbiddenError("Tidak boleh memberi role dengan hak melebihi hak Anda", code="PRIVILEGE_ESCALATION")
    if outlet_ids:
        valid = await db.outlets.count_documents({"id": {"$in": [o for o in outlet_ids if o != "*"]}, "deleted_at": None})
        if valid != len({o for o in outlet_ids if o != "*"}) or ("*" in outlet_ids and not is_super):
            raise ValidationError("outlet_ids tidak valid", field="outlet_ids")
    if outlet_ids is not None and not is_super:
        # S-10: lingkup toko yang diberikan tidak boleh melebihi lingkup pelaku; akun sendiri tidak boleh diperluas
        scope = scoped_outlet_ids(actor)
        if target_id == actor["id"] and set(outlet_ids) != set(actor.get("outlet_ids") or []):
            raise ForbiddenError("Tidak boleh mengubah lingkup toko milik sendiri", code="PRIVILEGE_ESCALATION")
        if scope is not None and not set(outlet_ids) <= set(scope):
            raise ForbiddenError("Tidak boleh memberi akses toko di luar lingkup Anda", code="OUTLET_OUT_OF_SCOPE")


async def guard_role_perms(actor: dict, perms: Optional[list]) -> None:
    if perms is None:
        return
    actor_perms = set(actor.get("permissions") or await get_user_permissions(actor))
    if "*" in actor_perms:
        return
    if "*" in perms or not set(perms) <= actor_perms:
        raise ForbiddenError("Role tidak boleh berisi permission melebihi hak Anda", code="PRIVILEGE_ESCALATION")


async def guard_role_target(actor: dict, role: dict, *, action: str) -> None:
    """Peran yang memuat izin yang tidak dimiliki pelaku hanya boleh disentuh pelaku yang memegang izin itu (atau `*`).

    Dulu hanya izin yang DITAMBAHKAN yang diperiksa: pemegang `admin.role.manage` bisa mengosongkan peran FINANCE_MANAGER,
    sehingga pemegangnya "lebih sempit" (lolos `guard_target`), mereset sandi + 2FA-nya, lalu memegang akun itu begitu
    perannya dipulihkan."""
    actor_perms = set(actor.get("permissions") or await get_user_permissions(actor))
    if "*" not in actor_perms and not set(role.get("permissions") or []) <= actor_perms:
        raise ForbiddenError(f"Tidak boleh {action} peran yang izinnya melebihi hak Anda", code="PRIVILEGE_ESCALATION")


async def guard_role_holders(actor: dict, role: dict, new_perms: list) -> None:
    """Mengurangi izin peran tidak boleh membuat pemegangnya yang semula setara/melebihi pelaku menjadi lebih sempit.

    Melengkapi `guard_role_target` untuk hak SETARA: peran sejawat bisa dikurangi lalu dikembalikan sendiri oleh pelaku
    (ia memegang izinnya), dan di antaranya sandi/2FA sejawat bisa direset (S-10: sejawat tidak boleh diambil alih)."""
    actor_perms = set(actor.get("permissions") or await get_user_permissions(actor))
    if "*" in actor_perms:
        return
    db = get_db()
    holders = await db.users.find({"role_ids": role["id"], "deleted_at": None, "id": {"$ne": actor["id"]}},
                                  {"_id": 0, "id": 1, "role_ids": 1}).to_list(None)
    others = {rid for u in holders for rid in u.get("role_ids") or [] if rid != role["id"]}
    perms_of = {r["id"]: set(r.get("permissions") or []) async for r in db.roles.find(
        {"id": {"$in": list(others)}, "deleted_at": None}, {"_id": 0, "id": 1, "permissions": 1})}
    for u in holders:
        rest = set().union(*(perms_of.get(rid, set()) for rid in u.get("role_ids") or []))
        before, after = rest | set(role.get("permissions") or []), rest | set(new_perms)
        if not before < actor_perms and after < actor_perms:
            raise ForbiddenError("Tidak boleh mengurangi izin peran yang dipegang akun dengan hak setara atau melebihi "
                                 "hak Anda", code="PRIVILEGE_ESCALATION")


async def create_user(data: dict, *, actor: dict) -> dict:
    """`data` = field `UserCreateIn` (email, full_name, password, role_ids, outlet_ids, brand_ids, phone, default_portal,
    default_outlet_id, status). Mengembalikan dokumen tanpa `password_hash`."""
    db = get_db()
    await guard_assignment(actor, None, data["role_ids"], data["outlet_ids"])
    # A10 fix: SEC-006 — Validasi kekuatan password sebelum create
    validate_password_strength(data["password"], field="password")
    email = data["email"].lower().strip()
    if await db.users.find_one({"email": email}):
        raise ConflictError(f"Email '{email}' sudah terdaftar", field="email")
    doc = {
        "id": str(uuid.uuid4()),
        "email": email,
        "password_hash": await hash_password_async(data["password"]),
        "full_name": data["full_name"],
        "phone": data.get("phone"),
        "avatar_url": None,
        "status": data["status"],
        "role_ids": data["role_ids"],
        "outlet_ids": data["outlet_ids"],
        "brand_ids": data["brand_ids"],
        "default_portal": data.get("default_portal"),
        "default_outlet_id": data.get("default_outlet_id"),
        "last_login_at": None,
        "failed_login_count": 0,
        "locked_until": None,
        "mfa_enabled": False,
        "created_at": _now(),
        "updated_at": _now(),
        "deleted_at": None,
        "created_by": actor["id"],
    }
    try:
        await db.users.insert_one(doc)
    except DuplicateKeyError as e:
        raise ConflictError(
            f"Email atau ID sudah ada: {e.details.get('keyValue', {})}",
            field="email",
        )
    await audit_log(user_id=actor["id"], entity_type="user", entity_id=doc["id"], action="create", after=serialize(doc))
    res = serialize(doc)
    res.pop("password_hash", None)
    return res


async def get_user(user_id: str) -> dict:
    u = await get_db().users.find_one({"id": user_id, "deleted_at": None}, USER_SAFE_PROJECTION)
    if not u:
        raise NotFoundError("User")
    return serialize(u)


_NULLABLE_USER_FIELDS = ("default_outlet_id", "default_portal", "avatar_url")


async def update_user(user_id: str, sent: dict, *, actor: dict) -> dict:
    """`sent` = field `UserUpdateIn` yang DIKIRIM klien (`exclude_unset`). Null = abaikan, kecuali field nullable
    (`default_outlet_id`, `default_portal`, `avatar_url`) yang boleh dikosongkan."""
    db = get_db()
    before = await db.users.find_one({"id": user_id, "deleted_at": None}, USER_SAFE_PROJECTION)
    if not before:
        raise NotFoundError("User")
    patch = {k: v for k, v in sent.items() if v is not None}
    if user_id == actor["id"]:
        if "status" in patch and patch["status"] != before.get("status"):
            raise ForbiddenError("Tidak boleh mengubah status akun sendiri", code="PRIVILEGE_ESCALATION")
    else:
        await guard_target(actor, before, action="mengubah")   # S-10
    await guard_assignment(actor, user_id, patch.get("role_ids"), patch.get("outlet_ids"))
    # Special handling: allow clearing nullable fields
    for nullable_field in _NULLABLE_USER_FIELDS:
        if nullable_field in sent and sent[nullable_field] is None:
            patch[nullable_field] = None
    if not patch:
        return serialize(before)
    patch["updated_at"] = _now()
    patch["updated_by"] = actor["id"]
    after = await db.users.find_one_and_update(
        {"id": user_id}, {"$set": patch},
        return_document=True, projection=USER_SAFE_PROJECTION,
    )
    await audit_log(user_id=actor["id"], entity_type="user", entity_id=user_id,
                    action="update", before=serialize(before), after=serialize(after))
    if "status" in patch and patch["status"] != "active":
        # S-12 / R3-02: nonaktif lewat dialog Edit = sama dengan DELETE — semua sesi & kanal (WA, otomasi, digest) mati
        await deactivate_channels(user_id, by=actor["id"])
    return serialize(after)


async def outlet_access_review(outlet_id: str, *, actor: dict) -> Optional[dict]:
    """Pengguna aktif yang aksesnya mencakup semua toko LAIN tetapi belum toko ini (toko baru / diaktifkan lagi).

    Status Group dihitung dari daftar toko (`core/security.attach_outlet_scope`), jadi begitu ada toko baru mereka tidak
    lagi bisa melihat angka gabungan. Akses tidak diberikan otomatis: di usaha satu toko, kasir pun "mencakup semua toko".
    Pelaku yang boleh memberi akses mendapat daftarnya dan memutuskan (lewat `update_user`, aturan & audit yang sama
    dengan layar Pengguna); yang lain hanya mendapat jumlahnya dan nama yang bisa dimintai tolong. None = tidak ada."""
    db = get_db()
    others = {o["id"] async for o in db.outlets.find({"deleted_at": None, "id": {"$ne": outlet_id}}, {"_id": 0, "id": 1})}
    if not others:
        return None
    roles = {r["id"]: r async for r in db.roles.find({"deleted_at": None}, {"_id": 0, "id": 1, "name": 1, "permissions": 1})}

    def perms(u: dict) -> set:
        return {p for rid in u.get("role_ids") or [] for p in (roles.get(rid) or {}).get("permissions") or []}

    affected, granters = [], []
    async for u in db.users.find({"deleted_at": None, "status": "active"}, USER_SAFE_PROJECTION).sort("full_name", 1):
        if not is_active_user(u):
            continue
        ids, own = set(u.get("outlet_ids") or []), perms(u)
        if "*" in own:
            granters.append(u.get("full_name") or u.get("email"))
        elif "*" not in ids and outlet_id not in ids and others <= ids:
            affected.append({"id": u["id"], "full_name": u.get("full_name") or u.get("email"),
                             "roles": [roles[rid]["name"] for rid in u.get("role_ids") or [] if rid in roles]})
    if not affected:
        return None
    # sama dengan `guard_assignment`: toko baru belum ada di lingkup pelaku yang daftar tokonya ditulis satu per satu
    mine = set(actor.get("permissions") or [])
    if "*" in mine or ("admin.user.update" in mine and "*" in (actor.get("outlet_ids") or [])):
        return {"outlet_id": outlet_id, "count": len(affected), "can_grant": True, "users": affected}
    return {"outlet_id": outlet_id, "count": len(affected), "can_grant": False, "ask": granters[:5]}


async def reset_password(user_id: str, new_password: str, *, actor: dict) -> None:
    db = get_db()
    u = await db.users.find_one({"id": user_id, "deleted_at": None})
    if not u:
        raise NotFoundError("User")
    if user_id == actor["id"]:
        raise ForbiddenError("Untuk akun sendiri pakai Ganti Password (butuh password lama)", code="PRIVILEGE_ESCALATION")
    await guard_target(actor, u, action="mereset password")   # S-10 / E-27
    # A10 fix: SEC-006 — Validasi kekuatan password saat reset
    validate_password_strength(new_password, field="new_password")
    await db.users.update_one(
        {"id": user_id},
        {"$set": {"password_hash": await hash_password_async(new_password),
                  "failed_login_count": 0, "locked_until": None,
                  "updated_at": _now()}},
    )
    from services.auth_service import revoke_user_sessions
    await revoke_user_sessions(user_id)   # S-15: token akses lama ikut dicabut (dulu hidup s.d. 24 jam)
    await audit_log(user_id=actor["id"], entity_type="user", entity_id=user_id,
                    action="reset_password")


async def reset_mfa(user_id: str, *, actor: dict, reason: Optional[str] = None) -> dict:
    """Reset 2FA akun LAIN (HP hilang / kode pemulihan habis): data 2FA dihapus, semua sesi sasaran berakhir.

    Akun sendiri ditolak (pakai Keamanan Akun — butuh sandi/kode; jalur admin tidak boleh menjadi jalan pintas melewati
    faktor kedua sendiri). Sasaran harus berhak lebih sempit dari pelaku (S-10 `guard_target`) — pemegang izin ini tidak
    bisa mereset 2FA Super Admin/sejawat lalu masuk hanya dengan sandi curian. Bila peran sasaran wajib 2FA, login
    berikutnya langsung diarahkan ke enrol ulang."""
    from services import mfa_service
    from services.auth_service import revoke_user_sessions
    if user_id == actor["id"]:
        raise ForbiddenError("Untuk akun sendiri pakai Keamanan Akun (butuh password atau kode 2FA)",
                             code="PRIVILEGE_ESCALATION")
    u = await get_db().users.find_one({"id": user_id, "deleted_at": None})
    if not u:
        raise NotFoundError("User")
    await guard_target(actor, u, action="mereset 2FA")   # S-10 / E-27
    was_enabled = await mfa_service.clear(user_id)
    await revoke_user_sessions(user_id)
    await audit_log(user_id=actor["id"], entity_type="user", entity_id=user_id, action="mfa_reset",
                    after={"was_enabled": was_enabled}, reason=reason or None)
    return {"was_enabled": was_enabled}


async def disable_user(user_id: str, *, actor: dict) -> None:
    db = get_db()
    if user_id == actor["id"]:
        raise ValidationError("Tidak dapat menonaktifkan diri sendiri")
    target = await db.users.find_one({"id": user_id, "deleted_at": None})
    if not target:
        raise NotFoundError("User")
    await guard_target(actor, target, action="menonaktifkan")   # S-10
    res = await db.users.update_one(
        {"id": user_id, "deleted_at": None},
        {"$set": {"deleted_at": _now(),
                  "status": "disabled",
                  "updated_at": _now()}},
    )
    if not res.matched_count:
        raise NotFoundError("User")
    await deactivate_channels(user_id, by=actor["id"])   # S-12: sesi + WA + otomasi + digest
    await audit_log(user_id=actor["id"], entity_type="user", entity_id=user_id, action="disable")


async def user_effective_permissions(user_id: str) -> dict:
    """Izin efektif user = gabungan semua perannya, dengan asal peran per izin."""
    db = get_db()
    target = await db.users.find_one({"id": user_id, "deleted_at": None})
    if not target:
        raise NotFoundError("User")
    roles = await db.roles.find({"id": {"$in": target.get("role_ids") or []}, "deleted_at": None},
                                {"_id": 0, "id": 1, "name": 1, "permissions": 1}).to_list(50)
    src: dict[str, list[str]] = {}
    for r in roles:
        for p in r.get("permissions") or []:
            src.setdefault(p, []).append(r["name"])
    return {"user_id": user_id, "roles": [{"id": r["id"], "name": r["name"]} for r in roles],
            "permissions": [{"code": k, "roles": v} for k, v in sorted(src.items())],
            "full_access": "*" in src}


async def role_codes_of(user: dict) -> list[str]:
    """Kode peran milik pengguna (dibaca dari `roles` menurut `role_ids`) — dipakai gerbang peran Data Management."""
    db = get_db()
    return [r.get("code", "") async for r in db.roles.find({"id": {"$in": user.get("role_ids", [])}})]


# ───────────────────────────── peran ─────────────────────────────
# Peran dapat dikonfigurasi penuh: peran bawaan (is_system) boleh diubah dan dikembalikan ke `default_permissions`;
# hanya peran Super Admin (berisi "*") yang terkunci. Tidak ada izin di luar katalog, tidak ada eskalasi melebihi hak
# pengubah, dan sistem tidak boleh kehilangan pemegang admin.role.manage terakhir (anti terkunci).
ROLE_CODE_RE = re.compile(r"^[A-Z][A-Z0-9_]{1,39}$")


def is_locked(role: dict) -> bool:
    return "*" in (role.get("permissions") or [])


def clean_perms(perms: list[str]) -> list[str]:
    from core.perms_registry import known_codes
    known = known_codes()
    out: list[str] = []
    bad = []
    for p in perms or []:
        p = str(p).strip()
        if not p or p in out:
            continue
        if p not in known:
            bad.append(p)
            continue
        out.append(p)
    if bad:
        raise ValidationError(f"Izin tidak dikenal: {', '.join(bad[:5])}", field="permissions")
    return out


async def role_view(doc: dict, counts: Optional[dict] = None) -> dict:
    d = serialize(doc)
    if counts is None:
        d["user_count"] = await get_db().users.count_documents({"role_ids": d["id"], "deleted_at": None})
    else:
        d["user_count"] = counts.get(d["id"], 0)
    d["locked"] = is_locked(d)
    default = d.get("default_permissions")
    d["has_default"] = default is not None
    d["modified"] = bool(default is not None and set(default) != set(d.get("permissions") or []))
    return d


async def ensure_not_last_admin(role_id: str, new_perms: list[str]) -> None:
    """Tolak perubahan yang membuat tidak ada user aktif tersisa dengan admin.role.manage (atau *)."""
    if "admin.role.manage" in new_perms or "*" in new_perms:
        return
    db = get_db()
    holders = {r["id"] async for r in db.roles.find(
        {"deleted_at": None, "id": {"$ne": role_id}, "permissions": {"$in": ["admin.role.manage", "*"]}}, {"id": 1})}
    if holders and await db.users.count_documents({"role_ids": {"$in": list(holders)}, "deleted_at": None,
                                                   "status": {"$ne": "disabled"}}):
        return
    raise ValidationError("Perubahan ini membuat tidak ada lagi user yang bisa mengelola peran (admin.role.manage).",
                          code="LAST_ROLE_ADMIN", field="permissions")


async def list_roles() -> list[dict]:
    items, _ = await roles_repo.list({}, page=1, per_page=200, sort=[("name", 1)])
    counts = {}
    async for row in get_db().users.aggregate([{"$match": {"deleted_at": None}}, {"$unwind": "$role_ids"},
                                               {"$group": {"_id": "$role_ids", "n": {"$sum": 1}}}]):
        counts[row["_id"]] = row["n"]
    return [await role_view(r, counts) for r in items]


async def create_role(*, code: str, name: str, description: Optional[str], permissions: list[str],
                      actor: dict) -> dict:
    db = get_db()
    code = code.strip().upper()
    if not ROLE_CODE_RE.match(code):
        raise ValidationError("Kode peran: huruf besar/angka/underscore, diawali huruf (mis. AREA_MANAGER)", field="code")
    perms = clean_perms(permissions)
    await guard_role_perms(actor, perms)
    if await db.roles.find_one({"code": code, "deleted_at": None}):
        raise ConflictError(f"Role code '{code}' sudah ada", field="code")
    now = _now()
    doc = {
        "id": str(uuid.uuid4()), "code": code, "name": name.strip(), "description": description,
        "permissions": perms, "is_system": False, "created_at": now, "updated_at": now, "deleted_at": None,
        "created_by": actor["id"],
    }
    try:
        await db.roles.insert_one(doc)
    except DuplicateKeyError as e:
        raise ConflictError(f"Role code sudah ada: {e.details.get('keyValue', {})}", field="code")
    await audit_log(user_id=actor["id"], entity_type="role", entity_id=doc["id"], action="create", after=serialize(doc))
    return await role_view(doc)


async def update_role(role_id: str, sent: dict, *, actor: dict) -> dict:
    """`sent` = field `RoleUpdateIn` yang dikirim (`exclude_unset`); null diabaikan."""
    db = get_db()
    before = await db.roles.find_one({"id": role_id, "deleted_at": None})
    if not before:
        raise NotFoundError("Role")
    if is_locked(before):
        raise ValidationError("Peran Super Admin terkunci (akses penuh) dan tidak bisa diubah", code="ROLE_LOCKED")
    await guard_role_target(actor, before, action="mengubah")
    patch = {k: v for k, v in sent.items() if v is not None}
    if "permissions" in patch:
        perms = clean_perms(patch["permissions"])
        if "*" in perms:
            raise ValidationError("Akses penuh (*) hanya untuk peran Super Admin", field="permissions")
        await guard_role_perms(actor, [p for p in perms if p not in (before.get("permissions") or [])])
        await guard_role_holders(actor, before, perms)
        await ensure_not_last_admin(role_id, perms)
        patch["permissions"] = perms
    if "name" in patch:
        patch["name"] = patch["name"].strip()
        if not patch["name"]:
            raise ValidationError("Nama peran wajib", field="name")
    patch["updated_at"] = _now()
    patch["updated_by"] = actor["id"]
    after = await db.roles.find_one_and_update({"id": role_id}, {"$set": patch}, return_document=True)
    await audit_log(user_id=actor["id"], entity_type="role", entity_id=role_id,
                    action="update", before=serialize(before), after=serialize(after))
    return await role_view(after)


async def reset_role(role_id: str, *, actor: dict) -> dict:
    """Kembalikan peran bawaan ke izin default-nya."""
    db = get_db()
    before = await db.roles.find_one({"id": role_id, "deleted_at": None})
    if not before:
        raise NotFoundError("Role")
    if before.get("default_permissions") is None:
        raise ValidationError("Peran ini tidak punya izin bawaan (peran kustom)", code="NO_DEFAULT")
    if is_locked(before):
        raise ValidationError("Peran Super Admin terkunci", code="ROLE_LOCKED")
    await guard_role_target(actor, before, action="mengembalikan")
    perms = list(before["default_permissions"])
    await guard_role_perms(actor, [p for p in perms if p not in (before.get("permissions") or [])])
    await guard_role_holders(actor, before, perms)
    await ensure_not_last_admin(role_id, perms)
    after = await db.roles.find_one_and_update(
        {"id": role_id}, {"$set": {"permissions": perms, "updated_at": _now(),
                                   "updated_by": actor["id"]}}, return_document=True)
    await audit_log(user_id=actor["id"], entity_type="role", entity_id=role_id, action="reset",
                    before=serialize(before), after=serialize(after))
    return await role_view(after)


async def duplicate_role(role_id: str, *, code: str, name: str, description: Optional[str], actor: dict) -> dict:
    src = await get_db().roles.find_one({"id": role_id, "deleted_at": None})
    if not src:
        raise NotFoundError("Role")
    perms = [p for p in (src.get("permissions") or []) if p != "*"]
    return await create_role(code=code, name=name, description=description or src.get("description"),
                             permissions=perms, actor=actor)


async def role_users(role_id: str) -> list[dict]:
    return await get_db().users.find({"role_ids": role_id, "deleted_at": None},
                                     {"_id": 0, "id": 1, "full_name": 1, "email": 1, "status": 1}) \
        .sort("full_name", 1).to_list(500)


async def _user_names(uids: list, *, empty: str) -> dict:
    return {u["id"]: u.get("full_name") or u.get("email") or empty
            async for u in get_db().users.find({"id": {"$in": uids}}, {"id": 1, "full_name": 1, "email": 1})}


async def role_history(role_id: str, limit: int) -> list[dict]:
    """Riwayat perubahan peran: izin ditambah/dicabut per perubahan, siapa & kapan."""
    rows = await get_db().audit_log.find({"entity_type": "role", "entity_id": role_id}, {"_id": 0}) \
        .sort("timestamp", -1).limit(limit).to_list(limit)
    names = await _user_names(list({r.get("user_id") for r in rows if r.get("user_id")}), empty=None)
    out = []
    for r in rows:
        b = set(((r.get("before") or {}).get("permissions")) or [])
        a = set(((r.get("after") or {}).get("permissions")) or [])
        out.append({"id": r.get("id"), "action": r.get("action"), "timestamp": r.get("timestamp"),
                    "user_name": names.get(r.get("user_id")) or "(user tidak ditemukan)",
                    "added": sorted(a - b) if r.get("before") is not None else sorted(a),
                    "removed": sorted(b - a),
                    "renamed": (r.get("before") or {}).get("name") != (r.get("after") or {}).get("name")
                    and r.get("before") is not None})
    return out


async def delete_role(role_id: str, *, actor: dict) -> None:
    db = get_db()
    role = await db.roles.find_one({"id": role_id, "deleted_at": None})
    if not role:
        raise NotFoundError("Role")
    if role.get("is_system"):
        raise ValidationError("Peran bawaan tidak dapat dihapus (izinnya bisa diubah atau dikembalikan ke bawaan)")
    await guard_role_target(actor, role, action="menghapus")
    in_use = await db.users.count_documents({"role_ids": role_id, "deleted_at": None})
    if in_use:
        raise ValidationError(f"Role masih dipakai oleh {in_use} user")
    await db.roles.update_one({"id": role_id},
                              {"$set": {"deleted_at": _now()}})
    await audit_log(user_id=actor["id"], entity_type="role", entity_id=role_id, action="delete", before=serialize(role))


# ───────────────────────────── log audit ─────────────────────────────

def audit_summary(d: dict) -> dict:
    """Entri audit tanpa nilai: before/after diganti daftar field yang berubah (KP-05)."""
    before, after = d.get("before") or {}, d.get("after") or {}
    changed: list[str] = []
    if isinstance(before, dict) or isinstance(after, dict):
        b = before if isinstance(before, dict) else {}
        a = after if isinstance(after, dict) else {}
        changed = sorted(k for k in set(b) | set(a) if b.get(k) != a.get(k) and k not in ("updated_at", "_id"))
    out = {k: v for k, v in serialize(d).items() if k not in ("before", "after")}
    out["changed_fields"] = changed[:50]
    out["redacted"] = True
    return out


async def list_audit_log(*, user: dict, entity_type: Optional[str], entity_id: Optional[str],
                         user_id: Optional[str], action: Optional[str], page: int, per_page: int
                         ) -> tuple[list[dict], dict]:
    """→ (baris, meta). KP-05 (audit data 2026-12-12): isi mentah (before/after) hanya SUPER_ADMIN / auditor
    (`admin.audit_log.read_raw`); pembaca lain mendapat ringkasan teredaksi (nama field yang berubah) dan — bila dibatasi
    per toko — hanya jejak pengguna di toko lingkupnya."""
    db = get_db()
    query: dict = {}
    if entity_type:
        query["entity_type"] = entity_type
    if entity_id:
        query["entity_id"] = entity_id
    if user_id:
        query["user_id"] = user_id
    if action:
        query["action"] = action
    perms = set(user.get("permissions") or [])
    raw = "*" in perms or "admin.audit_log.read_raw" in perms
    scope = scoped_outlet_ids(user)
    if not raw and scope is not None:
        actors = [u["id"] async for u in db.users.find({"outlet_ids": {"$in": scope or ["__none__"]}}, {"_id": 0, "id": 1})]
        query["user_id"] = {"$in": [a for a in actors if not user_id or a == user_id]}
    skip = (page - 1) * per_page
    items = await db.audit_log.find(query).sort("timestamp", -1).skip(skip).limit(per_page).to_list(per_page)
    total = await db.audit_log.count_documents(query)
    # Activity log showed only an 8-char user id; resolve names for the page in one query.
    names = await _user_names(list({d.get("user_id") for d in items if d.get("user_id")}), empty="")
    rows = [{**(serialize(d) if raw else audit_summary(d)), "user_name": names.get(d.get("user_id"), "")}
            for d in items]
    return rows, {"page": page, "per_page": per_page, "total": total, "raw": raw}
