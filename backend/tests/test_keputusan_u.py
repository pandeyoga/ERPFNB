"""Keputusan pemilik 2026-12-25, paket U: M-473 (staf keuangan membuat tagihan pelanggan, manajer keuangan mengirim).

Tanpa jaringan; peran = peran bawaan instalasi produksi (+ `ensure_rbac_grants`), dokumen lewat fungsi produsen asli.
"""
import asyncio

import mongomock_motor
import pytest

from core import db as core_db
from tests.race import race, yield_db_ops
from tests.test_p3_journal_asset_controls import _code, call

SOD = "APPROVAL_SOD_VIOLATION"


def run(c):
    return asyncio.run(c)


@pytest.fixture(scope="module")
def app():
    import server
    return server.app


@pytest.fixture()
def db(monkeypatch):
    mdb = mongomock_motor.AsyncMongoMockClient()["keputusan_u"]
    monkeypatch.setattr(core_db, "_db", mdb)
    monkeypatch.delenv("IDEMPOTENCY_REQUIRED", raising=False)
    from core import runtime_config
    from services import gl_mapping
    runtime_config.invalidate()
    gl_mapping.invalidate_cache()
    return mdb


PEOPLE = {"staff": "FINANCE_STAFF", "staff2": "FINANCE_STAFF", "fm": "FINANCE_MANAGER", "fm2": "FINANCE_MANAGER",
          "owner": "OWNER"}


async def setup(db) -> dict:
    """Instalasi produksi + orang keuangan berperan bawaan → {kunci: user}. Tanpa matriks: satu tahap persetujuan."""
    from seed import seed_production as sp
    from services import gl_mapping
    from services.rbac_sync import ensure_owner_role, ensure_rbac_grants
    await sp.init_production(email="admin@contoh.com", password=sp.generate_password())
    await gl_mapping.ensure_default_accounts()
    gl_mapping.invalidate_cache()
    await ensure_owner_role()
    await ensure_rbac_grants()
    await core_db.ensure_indexes()
    await db.outlets.insert_one({"id": "o-1", "code": "TK1", "name": "Toko Uji", "status": "active", "active": True,
                                 "deleted_at": None})
    await db.vendors.insert_one({"id": "v-1", "code": "SUP1", "name": "Pemasok Uji", "active": True, "deleted_at": None})
    out = {}
    for key, code in PEOPLE.items():
        role = await db.roles.find_one({"code": code, "deleted_at": None})
        u = {"id": f"u-{key}", "email": f"{key}@contoh.com", "full_name": f"Orang {key}", "outlet_ids": ["*"],
             "role_ids": [role["id"]], "status": "active", "deleted_at": None}
        await db.users.insert_one(dict(u))
        out[key] = {**u, "permissions": list(role["permissions"])}
    return out


async def notes_for(db, user: dict, text: str = "") -> list:
    return [n["title"] async for n in db.notifications.find({"user_id": user["id"]}) if text in n["title"]]


def msg(r) -> str:
    return r.json()["errors"][0]["message"]


# ───────────────────────────── M-473: staf membuat, manajer keuangan mengirim ─────────────────────────────

INVOICE = {"customer_name": "PT Katering Uji", "channel": "b2b",
           "lines": [{"description": "Katering", "qty": 1, "unit_price": 2_500_000}]}


async def _draft(app, user) -> dict:
    r = await call(app, "POST", "/api/ar/invoices", INVOICE, user=user)
    assert r.status_code == 200, r.text
    return r.json()["data"]


async def _queue(app, user, et: str) -> list:
    r = await call(app, "GET", f"/api/approvals/queue?entity_type={et}", user=user)
    assert r.status_code == 200, r.text
    return r.json()["data"]


def test_m473_staff_drafts_and_manager_sends(app, db):
    """Jalan yang benar: staf membuat & mengubah draf, tidak bisa mengirim; manajer melihatnya di antrean lalu mengirim."""
    async def go():
        u = await setup(db)
        inv = await _draft(app, u["staff"])
        r = await call(app, "PUT", f"/api/ar/invoices/{inv['id']}", {"notes": "Revisi"}, user=u["staff"])
        assert r.status_code == 200, r.text
        assert (await call(app, "POST", f"/api/ar/invoices/{inv['id']}/send", user=u["staff"])).status_code == 403
        assert await _queue(app, u["staff"], "ar_invoice_send") == []
        assert await notes_for(db, u["fm"], inv["invoice_no"]), "manajer diberi tahu ada draf menunggu dikirim"
        assert not await notes_for(db, u["staff"], inv["invoice_no"])

        [row] = await _queue(app, u["fm"], "ar_invoice_send")
        assert (row["entity_id"], row["amount"], row["can_reject"]) == (inv["id"], 2_500_000, False)
        assert row["approve_label"] == "Kirim invoice" and row["requested_by_name"] == "Orang staff"
        r = await call(app, "POST", "/api/approvals/quick-action",
                       {"entity_type": "ar_invoice_send", "entity_id": inv["id"], "action": "approve"}, user=u["fm"])
        assert r.status_code == 200, r.text
        saved = await db.ar_invoices.find_one({"id": inv["id"]})
        assert saved["status"] == "sent" and saved["je_id"]
        assert await _queue(app, u["fm"], "ar_invoice_send") == []
    run(go())


def test_m473_manager_cannot_send_own_draft(app, db):
    """Manajer yang membuat sendiri: tidak masuk antreannya, ditolak saat mengirim lewat pintu mana pun; manajer lain bisa."""
    async def go():
        u = await setup(db)
        inv = await _draft(app, u["fm"])
        assert await _queue(app, u["fm"], "ar_invoice_send") == []
        assert not await notes_for(db, u["fm"], inv["invoice_no"])
        quick = {"entity_type": "ar_invoice_send", "entity_id": inv["id"], "action": "approve"}
        for r in (await call(app, "POST", f"/api/ar/invoices/{inv['id']}/send", user=u["fm"]),
                  await call(app, "POST", "/api/approvals/quick-action", quick, user=u["fm"])):
            assert r.status_code == 403 and _code(r) == SOD, r.text
        assert [x["entity_id"] for x in await _queue(app, u["fm2"], "ar_invoice_send")] == [inv["id"]]
        r = await call(app, "POST", "/api/approvals/quick-action", {**quick, "action": "reject", "reason": "x"}, user=u["fm2"])
        assert r.status_code == 400 and "memperbaiki" in msg(r)
        assert (await db.ar_invoices.find_one({"id": inv["id"]}))["status"] == "draft"
        assert (await call(app, "POST", f"/api/ar/invoices/{inv['id']}/send", user=u["fm2"])).status_code == 200
    run(go())


def test_m473_two_managers_send_at_once(app, db, monkeypatch):
    async def go():
        from services import _ar
        u = await setup(db)
        inv = await _draft(app, u["staff"])
        yield_db_ops(monkeypatch)
        ok, bad = await race(_ar.send_invoice(inv["id"], user_id=u["fm"]["id"], user=u["fm"]),
                             _ar.send_invoice(inv["id"], user_id=u["fm2"]["id"], user=u["fm2"]))
        assert (len(ok), len(bad)) == (1, 1), bad
        assert await db.journal_entries.count_documents({"source_type": "ar_invoice", "source_id": inv["id"]}) == 1
    run(go())


def test_m473_store_manager_scope_and_old_installs(app, db):
    """Akun keuangan berlingkup toko tidak melihat/mengirim (Piutang = tingkat Group). Instalasi lama: izin staf ikut
    ditambahkan saat boot, dan izin yang sudah dicabut admin tidak dikembalikan."""
    async def go():
        from services.rbac_sync import ensure_rbac_grants, ensure_role_defaults
        u = await setup(db)
        await _draft(app, u["staff"])
        await db.outlets.insert_one({"id": "o-2", "code": "TK2", "name": "Toko Dua", "status": "active", "deleted_at": None})
        await db.users.update_one({"id": "u-fm2"}, {"$set": {"outlet_ids": ["o-1"]}})
        assert await _queue(app, u["fm2"], "ar_invoice_send") == []

        new = ["finance.ar.create", "finance.ar.update"]
        await db.roles.update_one({"code": "FINANCE_STAFF"}, {"$pull": {"permissions": {"$in": new},
                                                                        "default_permissions": {"$in": new}}})
        await ensure_role_defaults()
        await ensure_rbac_grants()
        role = await db.roles.find_one({"code": "FINANCE_STAFF"})
        assert set(new) <= set(role["permissions"]) and "finance.ar.send" not in role["permissions"]
        await db.roles.update_one({"code": "FINANCE_STAFF"}, {"$pull": {"permissions": "finance.ar.create"}})
        await ensure_rbac_grants()
        assert "finance.ar.create" not in (await db.roles.find_one({"code": "FINANCE_STAFF"}))["permissions"]
    run(go())
