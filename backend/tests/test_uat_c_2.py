"""UAT paket C — satu aturan "siapa boleh menyetujui dokumen ini" (SEC-4, M-109, M-110).

Antrean, Pusat Persetujuan (quick-action), panel halaman dokumen (`approval_state.viewer`) dan eksekusi memakai
`services/_approval/authority.decide`: yang satu berkata boleh, semuanya boleh — dan sebaliknya.
Tanpa jaringan; peran = peran bawaan instalasi produksi (+ `ensure_rbac_grants`), dokumen lewat fungsi produsen asli.
"""
import asyncio

import mongomock_motor
import pytest

from core import db as core_db
from core.exceptions import ForbiddenError, ValidationError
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
    mdb = mongomock_motor.AsyncMongoMockClient()["uat_c2"]
    monkeypatch.setattr(core_db, "_db", mdb)
    monkeypatch.delenv("IDEMPOTENCY_REQUIRED", raising=False)
    from core import runtime_config
    from services import gl_mapping
    runtime_config.invalidate()
    gl_mapping.invalidate_cache()
    return mdb


async def _setup(db, *, workflows: bool = True) -> dict:
    """Instalasi produksi + satu orang per peran bawaan (dua untuk manajer pembelian) → {kode: user}."""
    from seed import seed_production as sp
    from services import approval_service
    from services.rbac_sync import ensure_owner_role, ensure_rbac_grants
    await sp.init_production(email="admin@contoh.com", password=sp.generate_password())
    await ensure_owner_role()
    await ensure_rbac_grants()
    if workflows:
        await approval_service.seed_defaults()
    await db.outlets.insert_one({"id": "o-1", "code": "TK1", "name": "Toko Uji", "status": "active", "active": True, "deleted_at": None})
    await db.items.insert_one({"id": "it-1", "code": "BRS", "name": "Beras", "unit_default": "kg", "active": True,
                               "deleted_at": None})
    await db.vendors.insert_one({"id": "v-1", "code": "SUP1", "name": "Pemasok Uji", "active": True, "deleted_at": None})
    out = {}
    for key, code in {"staff": "PROCUREMENT_STAFF", "staff2": "PROCUREMENT_STAFF", "pm": "PROCUREMENT_MANAGER",
                      "fm": "FINANCE_MANAGER", "exec": "EXECUTIVE", "gm": "GM", "owner": "OWNER"}.items():
        role = await db.roles.find_one({"code": code, "deleted_at": None})
        assert role, code
        out[key] = await _add_user(db, key, role)
    return out


async def _add_user(db, key: str, role: dict) -> dict:
    u = {"id": f"u-{key}", "email": f"{key}@contoh.com", "full_name": f"Orang {key}", "outlet_ids": ["*"],
         "role_ids": [role["id"]], "status": "active", "deleted_at": None}
    await db.users.insert_one(dict(u))
    return {**u, "permissions": list(role["permissions"])}


async def _custom(db, key: str, perms: list) -> dict:
    role = {"id": f"r-{key}", "code": key.upper(), "permissions": perms, "deleted_at": None}
    await db.roles.insert_one(dict(role))
    return await _add_user(db, key, role)


async def _po(total: int, *, by: dict) -> dict:
    from services import procurement_service as ps
    po = await ps.create_po({"vendor_id": "v-1", "outlet_id": "o-1", "lines": [
        {"item_id": "it-1", "item_name": "Beras", "unit": "kg", "qty": 1, "unit_cost": total}]}, user=by)
    return await ps.submit_po_for_approval(po["id"], user=by)


async def _pr(total: int, *, by: dict) -> dict:
    from services import procurement_service as ps
    return await ps.create_pr({"outlet_id": "o-1", "lines": [
        {"item_id": "it-1", "name": "Beras", "qty": 1, "unit": "kg", "est_cost": total, "unit_cost": total}]}, user=by)


async def _payment(db, amount: int, *, by: dict) -> dict:
    from services import cash_bank_service as cb, payment_service
    coa = (await db.chart_of_accounts.find_one({"code": "5101"}))["id"]
    bank = await db.bank_accounts.find_one({"code": "BCA-1"}) or await cb.save_account(
        {"code": "BCA-1", "name": "BCA Operasional", "type": "bank", "bank": "BCA", "account_number": "123",
         "gl_account_id": (await db.chart_of_accounts.find_one({"code": "1110"}))["id"]}, user=by)
    pay = await payment_service.create_payment({"payee_type": "other", "payee_text": "PLN", "amount": amount,
                                                "description": "Listrik", "gl_debit_id": coa,
                                                "bank_account_id": bank["id"]}, user=by)
    return await payment_service.submit_payment(pay["id"], user=by)


async def _in_queue(user: dict, doc: dict) -> bool:
    from services import approval_service
    return doc["id"] in {q["entity_id"] for q in await approval_service.build_queue(user)}


_PATH = {"purchase_order": "/api/procurement/pos/{}", "purchase_request": "/api/procurement/prs/{}",
         "payment_request": "/api/finance/payments/{}"}


async def _viewer(app, et: str, doc: dict, user: dict) -> dict:
    """Keputusan yang dibaca halaman dokumen, lewat HTTP seperti layarnya."""
    path = _PATH[et].format(doc["id"])
    r = await call(app, "GET", path, user=user)
    assert r.status_code == 200, (user["id"], r.text)
    if et == "payment_request":
        return r.json()["data"]["approval_state"]["viewer"]
    r = await call(app, "GET", path + "/approval-state", user=user)
    assert r.status_code == 200, (user["id"], r.text)
    return r.json()["data"]["viewer"]


async def _quick(app, et: str, doc: dict, user: dict, action: str = "approve"):
    return await call(app, "POST", "/api/approvals/quick-action",
                      {"entity_type": et, "entity_id": doc["id"], "action": action, "reason": "Uji"}, user=user)


# ───────────────────────────── SEC-4 ─────────────────────────────

def test_sec4_procurement_staff_cannot_approve_the_manager_step(app, db):
    """Staf pembelian (izin membuat & mengirim PO) tidak bisa menyetujui tahap manajer PO staf lain, dari pintu mana pun."""
    from services import procurement_service as ps

    async def go():
        u = await _setup(db)
        for total in (900_000, 9_000_000, 90_000_000):          # ketiga tingkat nominal
            po = await _po(total, by=u["staff"])
            assert not await _in_queue(u["staff2"], po)
            assert (await _quick(app, "purchase_order", po, u["staff2"])).status_code == 403
            assert (await call(app, "POST", f"/api/procurement/pos/{po['id']}/approve", {}, user=u["staff2"])).status_code == 403
            with pytest.raises(ForbiddenError):                 # langsung ke service (agen AI, WhatsApp, job)
                await ps.approve_po(po["id"], user=u["staff2"])
            assert not (await _viewer(app, "purchase_order", po, u["staff2"]))["can_approve"]
            # Manajer pembelian: semua pintu berkata boleh, dan memang boleh
            assert await _in_queue(u["pm"], po)
            assert (await _viewer(app, "purchase_order", po, u["pm"]))["can_approve"]
            assert (await _quick(app, "purchase_order", po, u["pm"])).status_code == 200
            assert not (await db.purchase_orders.find_one({"id": po["id"]}))["status"] == "awaiting_approval" or total > 900_000
    run(go())


def test_sec4_default_steps_use_approval_permissions_held_by_builtin_roles(db):
    """Semua jenis dokumen: tahap bawaan bukan izin membuat/mengirim/melihat, dan ada peran bawaan yang memegangnya."""
    from services._approval.constants import DEFAULT_WORKFLOWS
    from services._approval.queue import default_required_perms
    from services._approval.step_perms import step_issues

    async def go():
        await _setup(db)
        roles = [set(r["permissions"]) async for r in db.roles.find({"deleted_at": None, "code": {"$ne": "SUPER_ADMIN"}})]
        for et, wf in DEFAULT_WORKFLOWS.items():
            assert step_issues(et, wf["tiers"]) == [], et
            for tier in wf["tiers"]:
                for step in tier["steps"]:
                    perms = set(step["any_of_perms"])
                    assert all(".approve" in p for p in perms), (et, step)
                    assert any(perms & r for r in roles), (et, step)          # tidak ada tahap yatim
            assert step_issues(et, [{"steps": [{"any_of_perms": default_required_perms(et)}]}]) == [], et
    run(go())


def test_sec4_stored_default_matrix_is_migrated_and_custom_steps_are_kept(db):
    """Matriks bawaan yang sudah tersimpan diperbaiki saat boot; tahap buatan pengguna tidak disentuh."""
    from services._approval.step_perms import migrate_stored_steps

    async def go():
        old = {"id": "wf-po", "rule_type": "approval_workflow", "active": True, "version": 1, "deleted_at": None, "rule_data": {
            "entity_type": "purchase_order", "amount_field": "grand_total", "tiers": [
                {"label": "Tier 1", "min_amount": 0, "max_amount": 5_000_000, "steps": [
                    {"label": "Procurement Manager", "any_of_perms": ["procurement.po.send", "procurement.po.create"]}]},
                {"label": "Tier 2", "min_amount": 5_000_001, "max_amount": None, "steps": [
                    {"label": "Procurement Manager", "any_of_perms": ["procurement.po.send"], "deadline_hours": 24},
                    {"label": "Executive / GM", "any_of_perms": ["executive.dashboard.read", "*"]},
                    {"label": "Kepala Toko", "match_mode": "role", "any_of_role_ids": ["r-x"]},
                    {"label": "Pemeriksa", "any_of_perms": ["procurement.po.send"]}]}]}}
        await db.business_rules.insert_one(old)
        assert await migrate_stored_steps() == 1
        t1, t2 = (await db.business_rules.find_one({"id": "wf-po"}))["rule_data"]["tiers"]
        assert t1["steps"][0]["any_of_perms"] == ["procurement.po.approve"]
        assert t2["steps"][0] == {"label": "Procurement Manager", "any_of_perms": ["procurement.po.approve"], "deadline_hours": 24}
        assert t2["steps"][1]["any_of_perms"] == ["executive.document.approve"]
        assert t2["steps"][2]["any_of_role_ids"] == ["r-x"]
        assert t2["steps"][3]["any_of_perms"] == ["procurement.po.send"]          # buatan pengguna: ditandai, tidak diubah
        assert await migrate_stored_steps() == 0
        assert await db.audit_log.count_documents({"entity_type": "approval_workflow", "entity_id": "wf-po"}) == 1
    run(go())


def test_sec4_matrix_with_maker_permission_is_refused_and_flagged(app, db):
    """Matriks baru dengan izin membuat/mengirim ditolak dengan kalimat jelas; yang lama ditandai di layar matriks."""
    from services import approval_service

    async def go():
        await _setup(db)
        admin = await _custom(db, "admin", ["*"])
        tiers = [{"label": "Semua", "min_amount": 0, "steps": [
            {"label": "Pembelian", "match_mode": "permission", "any_of_perms": ["procurement.po.send"]}]}]
        body = {"entity_type": "purchase_order", "tiers": tiers}
        r = await call(app, "POST", "/api/admin/approval-matrix/workflows", body, user=admin)
        assert r.status_code == 400 and "membuat/mengirim" in r.text
        with pytest.raises(ValidationError):                    # jalur Business Rules
            await approval_service.create_workflow({"rule_data": body}, user=admin)
        wf = await approval_service.get_workflow("purchase_order")
        assert wf["rule_data"]["tiers"][0]["steps"][0]["any_of_perms"] == ["procurement.po.approve"]      # tetap yang lama
        await db.business_rules.update_one({"id": wf["id"]}, {"$set": {"rule_data.tiers": tiers}})
        r = await call(app, "GET", "/api/admin/approval-matrix/workflows/purchase_order", user=admin)
        assert len(r.json()["data"]["issues"]) == 1 and "Pembelian" in r.json()["data"]["issues"][0]
    run(go())


def test_sec4_custom_matrix_still_decides(app, db):
    """Matriks buatan pengguna (mode peran) tetap berlaku, juga bagi peran tanpa izin approve sama sekali."""
    from services._approval import matrix

    async def go():
        u = await _setup(db)
        chef = await _custom(db, "chef", ["inventory.movement.read"])
        await matrix.create_workflow_version({"entity_type": "purchase_order", "tiers": [
            {"label": "Semua", "min_amount": 0, "steps": [
                {"label": "Head Chef", "match_mode": "role", "any_of_role_ids": ["r-chef"]}]}]}, user=u["owner"])
        po = await _po(900_000, by=u["staff"])
        assert await _in_queue(chef, po) and not await _in_queue(u["pm"], po)
        v = await _viewer(app, "purchase_order", po, u["pm"])
        assert not v["can_approve"] and "peran yang ditunjuk" in v["reason"]
        assert (await _quick(app, "purchase_order", po, u["pm"])).status_code == 403
        assert (await _viewer(app, "purchase_order", po, chef))["can_approve"]
        assert (await _quick(app, "purchase_order", po, chef)).status_code == 200
    run(go())


# ───────────────────────────── M-110 ─────────────────────────────

@pytest.mark.parametrize("et,make,first", [("purchase_order", _po, "pm"), ("purchase_request", _pr, "pm")])
def test_m110_every_step_can_be_opened_and_decided_by_its_approver(app, db, et, make, first):
    """Finance Manager (tahap 2) dan pimpinan (tahap 3) PR/PO: melihatnya di antrean, membuka dokumennya, dan berhasil."""
    async def go():
        u = await _setup(db)
        doc = await make(90_000_000, by=u["staff"] if et == "purchase_order" else await _custom(
            db, "peminta", ["procurement.pr.create", "procurement.pr.read"]))
        for who, last in ((first, False), ("fm", False), ("exec", True)):
            assert await _in_queue(u[who], doc), who
            v = await _viewer(app, et, doc, u[who])
            assert v["can_approve"] and v["reason"] is None, (who, v)
            r = await _quick(app, et, doc, u[who])
            assert r.status_code == 200, (who, r.text)
            assert not await _in_queue(u[who], doc)
        coll = "purchase_orders" if et == "purchase_order" else "purchase_requests"
        assert (await db[coll].find_one({"id": doc["id"]}))["status"] == "approved"
    run(go())


def test_m110_payment_steps_for_executive_and_owner(app, db):
    """Payment > 50 jt: Finance Manager → GM → Owner; ketiganya bisa membuka dan menyetujui, urutan lain ditolak."""
    async def go():
        u = await _setup(db)
        maker = await _custom(db, "fstaf", ["finance.payment.create", "finance.ap.read"])
        pay = await _payment(db, 80_000_000, by=maker)
        assert (await _quick(app, "payment_request", pay, u["exec"])).status_code == 403        # belum gilirannya
        assert not await _in_queue(u["exec"], pay)
        assert not (await _viewer(app, "payment_request", pay, u["exec"]))["can_approve"]
        for who in ("fm", "gm", "owner"):
            assert await _in_queue(u[who], pay), who
            assert (await _viewer(app, "payment_request", pay, u[who]))["can_approve"], who
            r = await _quick(app, "payment_request", pay, u[who])
            assert r.status_code == 200, (who, r.text)
        assert (await db.payment_requests.find_one({"id": pay["id"]}))["status"] == "approved"
    run(go())


def test_m110_reading_for_approval_does_not_open_the_door_to_everyone(app, db):
    """Yang bukan pembaca dan bukan penyetuju tetap 403; dokumen toko di luar lingkup tetap 404."""
    async def go():
        u = await _setup(db)
        po = await _po(9_000_000, by=u["staff"])
        crew = await _custom(db, "crew", ["outlet.view"])
        assert (await call(app, "GET", f"/api/procurement/pos/{po['id']}", user=crew)).status_code == 403
        await db.users.update_one({"id": u["fm"]["id"]}, {"$set": {"outlet_ids": ["o-lain"]}})
        await db.outlets.insert_one({"id": "o-lain", "code": "TK2", "name": "Toko Lain", "status": "active", "active": True, "deleted_at": None})
        assert (await call(app, "GET", f"/api/procurement/pos/{po['id']}", user=u["fm"])).status_code == 404
    run(go())


# ───────────────────────────── M-109 ─────────────────────────────

def test_m109_owner_who_took_a_lower_step_no_longer_sees_the_document(app, db):
    """Owner menyetujui tahap 1 → dokumen hilang dari antreannya; panel & quick-action memberi alasan yang sama."""
    async def go():
        u = await _setup(db)
        maker = await _custom(db, "fstaf", ["finance.payment.create", "finance.ap.read"])
        pay = await _payment(db, 80_000_000, by=maker)
        # Sebelum menyetujui: diberi tahu akibatnya — tahap Executive masih bisa orang lain, tahap Owner tidak ada orang lain
        before = await _viewer(app, "payment_request", pay, u["owner"])
        assert before["can_approve"] and before["step_label"] == "Finance Manager" and before["next_step_label"] == "Executive / GM"
        assert "harus disetujui orang lain" in before["warning"]
        assert (await _quick(app, "payment_request", pay, u["owner"])).status_code == 200
        assert not await _in_queue(u["owner"], pay)
        v = await _viewer(app, "payment_request", pay, u["owner"])
        assert not v["can_approve"] and v["code"] == SOD and "sudah menyetujui tahap Finance Manager" in v["reason"]
        r = await _quick(app, "payment_request", pay, u["owner"])
        assert r.status_code == 403 and _code(r) == SOD
        assert await _in_queue(u["gm"], pay)
    run(go())


def test_m109_warning_when_nobody_else_can_take_the_later_step(app, db):
    """Tahap Owner hanya dipegang satu orang: peringatannya menyebut dokumen akan berhenti di sana."""
    from services import approval_service

    async def go():
        u = await _setup(db)
        await db.users.update_one({"email": "admin@contoh.com"}, {"$set": {"status": "inactive"}})      # Super Admin juga berwenang
        maker = await _custom(db, "fstaf", ["finance.payment.create", "finance.ap.read"])
        pay = await _payment(db, 80_000_000, by=maker)
        assert (await _quick(app, "payment_request", pay, u["fm"])).status_code == 200
        row = next(q for q in await approval_service.build_queue(u["owner"]) if q["entity_id"] == pay["id"])
        assert row["current_step_label"] == "Executive / GM" and row["next_step_label"] == "Owner"
        assert "tidak ada orang lain yang berwenang di tahap Owner" in row["approve_warning"]
        gm = next(q for q in await approval_service.build_queue(u["gm"]) if q["entity_id"] == pay["id"])
        assert gm["approve_warning"] is None                    # GM tidak memegang tahap Owner
    run(go())


def test_m109_own_documents_are_not_in_own_queue(app, db):
    """PO/PR/Payment buatan sendiri: tidak di antrean, panel berkata mengapa, semua pintu menolak; boleh menolaknya."""
    async def go():
        u = await _setup(db)
        for et, doc in (("purchase_order", await _po(900_000, by=u["pm"])), ("purchase_request", await _pr(900_000, by=u["pm"])),
                        ("payment_request", await _payment(db, 900_000, by=u["fm"]))):
            maker = u["fm"] if et == "payment_request" else u["pm"]
            assert not await _in_queue(maker, doc), et
            v = await _viewer(app, et, doc, maker)
            assert not v["can_approve"] and v["code"] == SOD and v["can_reject"], (et, v)
            r = await _quick(app, et, doc, maker)
            assert r.status_code == 403 and _code(r) == SOD, et
    run(go())


def test_m109_queue_and_execution_never_disagree(app, db):
    """Semua peran × beberapa dokumen: ada di antrean ⇔ panel berkata boleh ⇔ quick-action tidak ditolak izin."""
    async def go():
        u = await _setup(db)
        docs = [("purchase_order", await _po(9_000_000, by=u["staff"])), ("purchase_order", await _po(900_000, by=u["pm"])),
                ("purchase_request", await _pr(9_000_000, by=u["gm"])), ("payment_request", await _payment(db, 9_000_000, by=u["fm"]))]
        from services import approval_service
        from core.db import serialize
        colls = approval_service.ENTITY_QUERY_PROFILES
        for et, doc in docs:
            for key, user in u.items():
                fresh = serialize(await db[colls[et]["collection"]].find_one({"id": doc["id"]}))
                says = (await approval_service.decide(et, fresh, user))["can_approve"]
                assert says == await _in_queue(user, doc), (et, key)
                if not says:
                    r = await _quick(app, et, doc, user)
                    assert r.status_code == 403, (et, key, r.text)
                    assert not await db[colls[et]["collection"]].find_one({"id": doc["id"], "approval_chain.approver_id": user["id"]})
    run(go())


def test_m109_notification_skips_maker_and_earlier_approver(db):
    """"Menunggu persetujuan Anda" tidak dikirim ke pembuat atau yang sudah menyetujui tahap sebelumnya."""
    from services import procurement_service as ps

    async def go():
        u = await _setup(db)
        await _po(900_000, by=u["pm"])                          # pembuatnya juga penyetuju tahap 1
        assert await db.notifications.count_documents({"user_id": u["pm"]["id"]}) == 0
        assert await db.notifications.count_documents({"user_id": u["gm"]["id"]}) == 1
        await db.notifications.delete_many({})
        pr = await _pr(9_000_000, by=await _custom(db, "peminta", ["procurement.pr.create"]))
        await db.notifications.delete_many({})
        await ps.approve_pr(pr["id"], user=u["gm"])             # GM juga cocok di tahap Finance Manager
        assert await db.notifications.count_documents({"user_id": u["gm"]["id"], "type": {"$regex": "approval"}}) == 0
        assert await db.notifications.count_documents({"user_id": u["fm"]["id"]}) == 1
        assert not await _in_queue(u["gm"], pr) and await _in_queue(u["fm"], pr)
    run(go())


def test_budget_first_step_is_open_to_finance_manager(app, db):
    """Budget: tahap Finance Manager dulu tertutup route yang hanya menerima izin pimpinan."""
    from services._approval.permissions import may_approve_type

    async def go():
        u = await _setup(db)
        assert await may_approve_type(u["fm"], "budget") and await may_approve_type(u["exec"], "budget")
        assert not await may_approve_type(u["staff"], "budget")
        assert (await call(app, "POST", "/api/budget/budgets/x/approve", {}, user=u["staff"])).status_code == 403
    run(go())


def test_step_without_any_requirement_is_not_open_to_everyone(app, db):
    """Tahap matriks tanpa izin/peran/pengguna (data lama): hanya penyetuju bawaan jenis itu, di semua pintu."""
    async def go():
        u = await _setup(db)
        await db.business_rules.update_one({"rule_data.entity_type": "purchase_order"}, {"$set": {"rule_data.tiers": [
            {"label": "Semua", "min_amount": 0, "steps": [{"label": "Setujui"}]}]}})
        po = await _po(900_000, by=u["staff"])
        assert not await _in_queue(u["staff2"], po) and await _in_queue(u["pm"], po)
        assert (await _quick(app, "purchase_order", po, u["staff2"])).status_code == 403
        assert (await _quick(app, "purchase_order", po, u["pm"])).status_code == 200
    run(go())


# ───────────────────────────── M-100 (data dialog) & daftar dokumen ─────────────────────────────

def test_m100_queue_rows_name_the_party_requester_and_amount(app, db):
    """Dialog konfirmasi butuh nominal, pihak, pengaju, dan jenis dokumen — semuanya ada di baris antrean."""
    from services import approval_service

    async def go():
        u = await _setup(db)
        po = await _po(900_000, by=u["staff"])
        pay = await _payment(db, 900_000, by=await _custom(db, "fstaf", ["finance.payment.create"]))
        rows = {q["entity_id"]: q for q in await approval_service.build_queue(u["gm"])}
        assert rows[po["id"]]["party"] == "Pemasok Uji" and rows[po["id"]]["requested_by_name"] == "Orang staff"
        assert rows[po["id"]]["label"] == "Purchase Order" and rows[po["id"]]["amount"] == 900_000
        assert rows[pay["id"]]["party"] == "PLN" and rows[pay["id"]]["requested_by_name"] == "Orang fstaf"
    run(go())


def test_s7_po_diskon_penuh_menyebut_rp_0_dan_diskonnya(app, db):
    """Dulu penyetuju membaca "Nominal: tidak tercatat di dokumen" untuk PO yang gratis karena diskon 100%."""
    from services import approval_service, procurement_service as ps

    async def go():
        u = await _setup(db)
        biasa = await _po(900_000, by=u["staff"])
        gratis = await ps.create_po({"vendor_id": "v-1", "outlet_id": "o-1", "lines": [
            {"item_id": "it-1", "item_name": "Beras", "unit": "kg", "qty": 10, "unit_cost": 60_000, "discount": 600_000}]}, user=u["staff"])
        await ps.submit_po_for_approval(gratis["id"], user=u["staff"])
        rows = {q["entity_id"]: q for q in await approval_service.build_queue(None)}
        assert (rows[gratis["id"]]["amount"], rows[gratis["id"]]["summary"]) == (0, "Sudah dipotong diskon Rp 600.000")
        assert (rows[biasa["id"]]["amount"], rows[biasa["id"]]["summary"]) == (900_000, None)
        sebab = [(await approval_service.evaluate("purchase_order", await db.purchase_orders.find_one({"id": p["id"]})))["highest_reason"]
                 for p in (gratis, biasa)]
        assert sebab == ["Totalnya Rp 0, jadi memakai jenjang persetujuan tertinggi.", None]
    run(go())


def test_list_rows_carry_the_same_decision(app, db):
    """Daftar budget: baris yang menunggu membawa keputusan yang sama; tahap 2 (awaiting_approval) tetap terlihat."""
    from services import approval_service, budget_service

    async def go():
        u = await _setup(db)
        coa = await db.chart_of_accounts.find_one({"code": "5101"})
        maker = await _custom(db, "penyusun", ["finance.budget.create", "finance.budget.read"])
        b = await budget_service.create_budget({"name": "Budget Uji", "period": "2027-01", "scope": "outlet", "outlet_id": "o-1",
                                                "period_type": "monthly", "lines": [
                                                    {"coa_id": coa["id"], "category": "COGS", "amount": 4_000_000},
                                                    {"coa_id": coa["id"], "category": "COGS", "amount": 1_500_000}]}, user_id=maker["id"])
        await budget_service.submit_for_approval(b["id"], user_id=maker["id"])
        row = next(q for q in await approval_service.build_queue(u["fm"]) if q["entity_id"] == b["id"])
        assert row["amount"] == 5_500_000 and row["next_step_label"] == "Executive / GM"
        url = "/api/budget/budgets?approval_status=submitted,awaiting_approval"
        r = await call(app, "GET", url, user=u["fm"])
        assert r.json()["data"]["items"][0]["viewer"]["can_approve"]
        r = await call(app, "GET", url, user=maker)
        assert r.json()["data"]["items"][0]["viewer"]["code"] == "APPROVAL_PERM_MISSING"
        assert (await call(app, "POST", f"/api/budget/budgets/{b['id']}/approve", {}, user=u["fm"])).status_code == 200
        r = await call(app, "GET", url, user=u["fm"])
        v = r.json()["data"]["items"][0]["viewer"]
        assert not v["can_approve"] and v["step_label"] == "Executive / GM"
        assert (await call(app, "POST", f"/api/budget/budgets/{b['id']}/approve", {}, user=u["exec"])).status_code == 200
        assert (await db.budgets.find_one({"id": b["id"]}))["approval_status"] == "approved"
    run(go())


def test_urgent_purchase_list_and_execution_agree(app, db):
    """Tombol di daftar Urgent Purchase = eksekusi: pembuatnya terhalang (dengan alasan), orang keuangan lain bisa."""
    from services import outlet_service

    async def go():
        u = await _setup(db)
        # pembuat yang sekaligus memegang izin menyetujui
        both = await _custom(db, "rangkap", ["outlet.urgent_purchase.create", "outlet.daily_sales.read", "finance.payment.approve"])
        coa = await db.chart_of_accounts.find_one({"code": "5101"})
        cash = await db.payment_methods.find_one({"code": "CASH"})
        up = await outlet_service.create_urgent_purchase({
            "outlet_id": "o-1", "purchase_date": "2026-12-10", "vendor_text": "Warung Uji", "payment_method_id": cash["id"],
            "items": [{"name": "Es batu", "qty": 2, "unit": "sak", "cost": 25_000, "total": 50_000, "gl_account_id": coa["id"]}]}, user=both)
        url, approve = "/api/outlet/urgent-purchases", f"/api/outlet/urgent-purchases/{up['id']}/approve"

        async def viewer(user):
            r = await call(app, "GET", url, user=user)
            assert r.status_code == 200, r.text
            return next(x for x in r.json()["data"] if x["id"] == up["id"]).get("viewer")
        mine = await viewer(both)
        assert mine["can_reject"] and not mine["can_approve"] and mine["code"] == SOD and mine["reason"]
        r = await call(app, "POST", approve, {}, user=both)
        assert r.status_code == 403 and _code(r) == SOD
        assert (await viewer(u["fm"]))["can_approve"]
        assert (await call(app, "POST", approve, {}, user=u["fm"])).status_code == 200
        assert await viewer(u["fm"]) is None                    # sudah diputuskan: tidak ada tombol
    run(go())
