"""P0-2 (audit data 2026-12-12): jejak audit tidak pernah menyimpan rahasia. Temuan S-02 / E-04 / A3-05 —
`POST /api/admin/users` menulis `audit_log.after = serialize(doc)` sebelum `password_hash` dibuang, sehingga hash
terbaca EXECUTIVE/FINANCE_MANAGER di layar Audit Log. Perbaikan di sumber (`core/audit.py`, rekursif, berlaku untuk
semua pemanggil) + migrasi idempoten `$unset` hash yang sudah tersimpan. Tanpa jaringan (mongomock, aplikasi in-process).
"""
import secrets

from tests.inprocess_api import client, fresh_db, make_user, run


def _pw() -> str:
    return "Aa1#" + secrets.token_urlsafe(12)   # acak per tes, tidak pernah dicetak


def test_create_user_audit_entry_has_no_password_hash(monkeypatch):
    """S-02 / E-04: entri audit 'create user' tidak memuat password_hash (kode lama: hash bcrypt tersimpan)."""
    db = fresh_db(monkeypatch, "auditredact")

    async def go():
        admin = await make_user(db, ["*"])
        async with client() as c:
            r = await c.post("/api/admin/users", headers=admin, json={
                "email": "baru@contoh.com", "full_name": "Pegawai Baru", "password": _pw(), "role_ids": []})
            assert r.status_code == 200, r.text
            uid = r.json()["data"]["id"]
            assert "password_hash" not in r.json()["data"]
            view = await c.get("/api/admin/audit-log", headers=admin, params={"entity_type": "user"})
        stored_hash = (await db.users.find_one({"id": uid}))["password_hash"]
        entry = await db.audit_log.find_one({"entity_type": "user", "entity_id": uid, "action": "create"}, {"_id": 0})
        return stored_hash, entry, view

    stored_hash, entry, view = run(go())
    assert entry and entry["after"]["email"] == "baru@contoh.com"          # jejak tetap berguna
    assert entry["after"].get("password_hash") in (None, "[REDACTED]")
    assert stored_hash not in repr(entry)
    if view.status_code == 200:                                              # layar Audit Log juga bersih
        assert stored_hash not in view.text


def test_audit_log_redacts_sensitive_keys_recursively(monkeypatch):
    """S-02: daftar kunci sensitif disaring rekursif (dict/list bersarang); kunci biasa & boolean tetap."""
    db = fresh_db(monkeypatch, "auditredact2")

    async def go():
        from core.audit import log
        before = {"pin_hash": "abc", "nested": [{"refresh_token": "t1", "ok": 1}], "is_secret": True}
        after = {
            "password": "p", "new_password": "p2", "api_key": "k", "EVOLUTION_API_KEY": "k2", "client_secret": "s",
            "webhook_secret": "w", "otp": "123456", "pin": "1234", "code_hash": "h", "access_token": "a",
            "Authorization": "Bearer x", "settings": {"S3_SECRET_ACCESS_KEY": "zz", "bot_token": "bt"},
            "status": "active", "input_tokens": 120, "pinned": True, "sha256": "d" * 64, "email": "a@b.c",
            "phone_key": "62811", "token_count": None,
        }
        await log(user_id="u1", entity_type="x", entity_id="1", action="update", before=before, after=after)
        return await db.audit_log.find_one({"entity_id": "1"}, {"_id": 0})

    e = run(go())
    a, b = e["after"], e["before"]
    for k in ("password", "new_password", "api_key", "EVOLUTION_API_KEY", "client_secret", "webhook_secret", "otp", "pin",
              "code_hash", "access_token", "Authorization"):
        assert a[k] == "[REDACTED]", k
    assert a["settings"] == {"S3_SECRET_ACCESS_KEY": "[REDACTED]", "bot_token": "[REDACTED]"}
    assert b["pin_hash"] == "[REDACTED]" and b["nested"] == [{"refresh_token": "[REDACTED]", "ok": 1}]
    assert b["is_secret"] is True                                            # boolean bukan rahasia
    assert (a["status"], a["input_tokens"], a["pinned"], a["sha256"], a["email"], a["phone_key"], a["token_count"]) == \
        ("active", 120, True, "d" * 64, "a@b.c", "62811", None)


def test_migration_unsets_stored_hashes_idempotently(monkeypatch):
    """S-02: entri lama (ditulis kode lama lewat `core.audit.log` tanpa redaksi) dibersihkan; jalan kedua = 0 ubahan."""
    db = fresh_db(monkeypatch, "auditredact3")

    async def go():
        # bentuk entri lama persis seperti yang ditulis create_user versi lama (after = dokumen user utuh)
        await db.audit_log.insert_one({"id": "a1", "entity_type": "user", "entity_id": "u9", "action": "create",
                                       "before": None, "after": {"email": "x@y.z", "password_hash": "$2b$12$abc"}})
        await db.audit_log.insert_one({"id": "a2", "entity_type": "wa_link", "entity_id": "l1", "action": "update",
                                       "before": {"pin_hash": "zz", "status": "active"}, "after": {"status": "revoked"}})
        await db.audit_log.insert_one({"id": "a3", "entity_type": "user", "entity_id": "u8", "action": "update",
                                       "before": {"email": "q@y.z"}, "after": {"full_name": "Q"}})
        from services.data_migrations import redact_audit_log_secrets
        first = await redact_audit_log_secrets()
        second = await redact_audit_log_secrets()
        docs = {d["id"]: d async for d in db.audit_log.find({}, {"_id": 0})}
        return first, second, docs

    first, second, docs = run(go())
    assert "password_hash" not in docs["a1"]["after"] and docs["a1"]["after"]["email"] == "x@y.z"
    assert "pin_hash" not in docs["a2"]["before"] and docs["a2"]["before"]["status"] == "active"
    assert docs["a3"]["before"] == {"email": "q@y.z"}
    assert first["modified"] == 2 and second["modified"] == 0
