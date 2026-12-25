"""Keputusan pemilik 2026-12-25, paket U: M-473 (staf membuat tagihan, manajer mengirim) dan M-019 (saldo kurang =
peringatan + alasan wajib). Pembatalan payment yang sudah dibayar (M-467) → `test_keputusan_u_2.py`.

Tanpa jaringan; peran = peran bawaan instalasi produksi (+ `ensure_rbac_grants`), dokumen lewat fungsi produsen asli.
"""
import asyncio

import mongomock_motor
import pytest

from core import db as core_db
from tests.ar_draft import seen
from tests.race import race, yield_db_ops
from tests.test_p3_journal_asset_controls import _code, call

pytestmark = pytest.mark.real_funds
SOD = "APPROVAL_SOD_VIOLATION"
SHORT = "INSUFFICIENT_FUNDS"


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


async def coa(db, code: str) -> str:
    return (await db.chart_of_accounts.find_one({"code": code, "deleted_at": None}))["id"]


async def bank(db, u: dict, balance: int = 0, *, code: str = "BCA-1", gl: str = "1110") -> dict:
    """Rekening bank dengan saldo buku `balance` (jurnal saldo awal sungguhan)."""
    from services import cash_bank_service as cb
    from services._journal._common import _post_journal
    acc = await cb.save_account({"code": code, "name": f"Bank {code}", "type": "bank", "bank": "BCA",
                                 "account_number": f"123-{code}", "gl_account_id": await coa(db, gl)}, user=u["fm"])
    if balance:
        from core.clock import today_str
        await _post_journal(entry_date=today_str(), description="Saldo awal", source_type="opening_balance",
                            source_id=f"ob-{code}", user_id=u["fm"]["id"],
                            lines=[{"coa_id": acc["gl_account_id"], "dr": balance},
                                   {"coa_id": await coa(db, "3001"), "cr": balance}])
    return acc


async def payment(db, u: dict, acc: dict, amount: int, *, by: str = "staff", **extra) -> dict:
    """Payment biaya listrik yang sudah diajukan."""
    from services import payment_service
    pay = await payment_service.create_payment({"payee_type": "other", "payee_text": "PLN", "amount": amount,
                                                "description": "Listrik", "gl_debit_id": await coa(db, "5101"),
                                                "bank_account_id": acc["id"], **extra}, user=u[by])
    return await payment_service.submit_payment(pay["id"], user=u[by])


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
        assert (await call(app, "POST", f"/api/ar/invoices/{inv['id']}/send", await seen(db, inv["id"]),
                           user=u["staff"])).status_code == 403
        assert await _queue(app, u["staff"], "ar_invoice_send") == []
        assert await notes_for(db, u["fm"], inv["invoice_no"]), "manajer diberi tahu ada draf menunggu dikirim"
        assert not await notes_for(db, u["staff"], inv["invoice_no"])

        [row] = await _queue(app, u["fm"], "ar_invoice_send")
        assert (row["entity_id"], row["amount"], row["reject_label"]) == (inv["id"], 2_500_000, "Kembalikan")
        assert row["link"].endswith(f"invoice={inv['id']}") and row["approve_label"] == "Kirim invoice" and row["requested_by_name"] == "Orang staff"
        r = await call(app, "POST", "/api/approvals/quick-action",
                       {"entity_type": "ar_invoice_send", "entity_id": inv["id"], "action": "approve",
                        "version": row["version"], "total_amount": row["amount"]}, user=u["fm"])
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
        shown = await seen(db, inv["id"])
        quick = {"entity_type": "ar_invoice_send", "entity_id": inv["id"], "action": "approve", **shown}
        for r in (await call(app, "POST", f"/api/ar/invoices/{inv['id']}/send", shown, user=u["fm"]),
                  await call(app, "POST", "/api/approvals/quick-action", quick, user=u["fm"])):
            assert r.status_code == 403 and _code(r) == SOD, r.text
        assert [x["entity_id"] for x in await _queue(app, u["fm2"], "ar_invoice_send")] == [inv["id"]]
        r = await call(app, "POST", "/api/approvals/quick-action", {**quick, "action": "reject", "reason": "x"}, user=u["fm"])
        assert r.status_code == 403 and "Ubah atau batalkan" in msg(r)        # draf sendiri tidak "dikembalikan"
        assert (await db.ar_invoices.find_one({"id": inv["id"]}))["status"] == "draft"
        assert (await call(app, "POST", f"/api/ar/invoices/{inv['id']}/send", shown, user=u["fm2"])).status_code == 200
    run(go())


def test_m473_two_managers_send_at_once(app, db, monkeypatch):
    async def go():
        from services import _ar
        u = await setup(db)
        inv = await _draft(app, u["staff"])
        shown = await seen(db, inv["id"])
        yield_db_ops(monkeypatch)
        ok, bad = await race(_ar.send_invoice(inv["id"], user_id=u["fm"]["id"], user=u["fm"], **shown),
                             _ar.send_invoice(inv["id"], user_id=u["fm2"]["id"], user=u["fm2"], **shown))
        assert (len(ok), len(bad)) == (1, 1), bad
        assert await db.journal_entries.count_documents({"source_type": "ar_invoice", "source_id": inv["id"]}) == 1
    run(go())


def _lines(price: int, text: str = "Katering") -> dict:
    return {"lines": [{"description": text, "qty": 1, "unit_price": price}]}


def test_m473_sends_only_what_the_manager_saw(app, db, monkeypatch):
    """S1: staf mengubah draf sesudah manajer membuka dialog → 409 dan tidak ada jurnal, di layar Piutang, Pusat
    Persetujuan, dan usulan agen AI/WhatsApp. Total sama tetapi isi lain juga ditolak; tanpa menyebut versi ditolak."""
    async def go():
        from services.ai.agent import actions, catalog, executor
        u = await setup(db)
        inv = await _draft(app, u["staff"])
        [row] = await _queue(app, u["fm"], "ar_invoice_send")
        quick = {"entity_type": "ar_invoice_send", "entity_id": inv["id"], "action": "approve"}
        old = {"version": row["version"], "total_amount": row["amount"]}
        assert old == await seen(db, inv["id"])
        executor.set_app(app)
        catalog.reset()
        catalog.catalog(app)
        ops = [o for o in catalog.catalog() if o.path in ("/api/ar/invoices/{invoice_id}/send", "/api/approvals/quick-action")]
        batch = await actions.propose(user=u["fm"], session_id="s-1", run_id=None, summary="Kirim", items=[
            {"op_id": o.id, "path_params": {"invoice_id": inv["id"]} if "{" in o.path else {},
             "body": old if "{" in o.path else {**quick, **old}, "title": "Kirim invoice"} for o in ops])
        assert len(batch["actions"]) == 2, batch

        for change in (_lines(2_500_000, "Katering rapat"), _lines(5_550_000)):       # total tetap, lalu total lain
            assert (await call(app, "PUT", f"/api/ar/invoices/{inv['id']}", change, user=u["staff"])).status_code == 200
            for r in (await call(app, "POST", f"/api/ar/invoices/{inv['id']}/send", old, user=u["fm"]),
                      await call(app, "POST", "/api/approvals/quick-action", {**quick, **old}, user=u["fm"])):
                assert r.status_code == 409 and _code(r) == "INVOICE_DRAFT_CHANGED" and "Muat ulang" in msg(r), r.text
        assert "5.550.000" in msg(r)
        for a in batch["actions"]:
            done = await actions.approve(a["id"], u["fm"])
            assert done["status"] == "failed" and "berubah sejak" in done["error"], done
        for r in (await call(app, "POST", f"/api/ar/invoices/{inv['id']}/send", user=u["fm"]),
                  await call(app, "POST", "/api/approvals/quick-action", quick, user=u["fm"])):
            assert r.status_code == 400 and "Muat ulang" in msg(r), r.text
        assert await db.journal_entries.count_documents({"source_type": "ar_invoice"}) == 0

        now = await seen(db, inv["id"])
        assert (await call(app, "POST", f"/api/ar/invoices/{inv['id']}/send", now, user=u["fm"])).status_code == 200
        je = await db.journal_entries.find_one({"source_type": "ar_invoice", "source_id": inv["id"]})
        assert je["total_dr"] == 5_550_000

        other = await _draft(app, u["staff"])                           # ubah dan kirim tepat bersamaan
        shown = await seen(db, other["id"])
        yield_db_ops(monkeypatch)
        await race(call(app, "PUT", f"/api/ar/invoices/{other['id']}", _lines(9_000_000), user=u["staff"]),
                   call(app, "POST", f"/api/ar/invoices/{other['id']}/send", shown, user=u["fm"]))
        saved = await db.ar_invoices.find_one({"id": other["id"]})
        je = await db.journal_entries.find_one({"source_type": "ar_invoice", "source_id": other["id"]})
        assert (saved["status"], saved["total_amount"], (je or {}).get("total_dr")) in (
            ("sent", 2_500_000, 2_500_000), ("draft", 9_000_000, None))
    run(go())


def test_m473_whoever_changed_the_draft_cannot_send_it(app, db):
    """S2: manajer yang mengubah nominal draf staf tidak bisa mengirimnya (dua jalan, tidak ada di antreannya); manajer lain
    bisa. Siapa mengubah apa terbaca di audit log dengan nilai lama → baru. Izin pengecualian tetap berlaku dan dicatat."""
    async def go():
        u = await setup(db)
        inv = await _draft(app, u["staff"])
        url = f"/api/ar/invoices/{inv['id']}"
        r = await call(app, "PUT", url, {**_lines(9_990_000), "customer_nik": "3171000000000001"}, user=u["fm"])
        assert r.status_code == 200, r.text
        shown = await seen(db, inv["id"])
        quick = {"entity_type": "ar_invoice_send", "entity_id": inv["id"], "action": "approve", **shown}
        assert await _queue(app, u["fm"], "ar_invoice_send") == []
        for r in (await call(app, "POST", f"{url}/send", shown, user=u["fm"]),
                  await call(app, "POST", "/api/approvals/quick-action", quick, user=u["fm"])):
            assert r.status_code == 403 and _code(r) == SOD and "membuat atau mengubah" in msg(r), r.text
        assert len(await _queue(app, u["fm2"], "ar_invoice_send")) == 1
        assert (await call(app, "POST", f"{url}/send", shown, user=u["fm2"])).status_code == 200

        logs = {a["action"]: a async for a in db.audit_log.find({"entity_type": "ar_invoice", "entity_id": inv["id"]})}
        assert {k: a["user_id"] for k, a in logs.items()} == {"create": "u-staff", "update": "u-fm", "send": "u-fm2"}
        assert logs["create"]["after"]["total_amount"] == 2_500_000
        up = logs["update"]
        assert (up["before"]["total_amount"], up["after"]["total_amount"]) == (2_500_000, 9_990_000)
        assert (up["before"]["lines"][0]["unit_price"], up["after"]["lines"][0]["unit_price"]) == (2_500_000, 9_990_000)
        assert "customer_name" not in up["after"] and "3171" not in str(up)
        assert logs["send"]["after"]["total_amount"] == 9_990_000

        await db.roles.update_one({"code": "FINANCE_MANAGER"}, {"$push": {"permissions": "finance.sod.override"}})
        own = await _draft(app, u["staff"])
        await call(app, "PUT", f"/api/ar/invoices/{own['id']}", _lines(100_000), user=u["fm"])
        r = await call(app, "POST", f"/api/ar/invoices/{own['id']}/send", await seen(db, own["id"]),
                       user={**u["fm"], "permissions": [*u["fm"]["permissions"], "finance.sod.override"]})
        assert r.status_code == 200, r.text
        assert await db.audit_log.count_documents({"entity_id": own["id"], "action": "sod_override"}) == 1
    run(go())


def test_m473_draft_must_be_billable(app, db):
    """S3: Rp 0 atau baris tanpa deskripsi ditolak saat dibuat, diubah, dan (draf lama) dikirim."""
    async def go():
        u = await setup(db)
        inv = await _draft(app, u["staff"])
        for bad, text in ((_lines(0), "Rp 0"), (_lines(100_000, "  "), "Baris 1: deskripsi")):
            for r in (await call(app, "POST", "/api/ar/invoices", {**INVOICE, **bad}, user=u["staff"]),
                      await call(app, "PUT", f"/api/ar/invoices/{inv['id']}", bad, user=u["staff"])):
                assert r.status_code == 400 and text in msg(r), r.text
        assert await db.ar_invoices.count_documents({}) == 1
        await db.ar_invoices.update_one({"id": inv["id"]}, {"$set": {"lines.0.description": ""}, "$unset": {"draft_version": ""}})
        r = await call(app, "POST", f"/api/ar/invoices/{inv['id']}/send", await seen(db, inv["id"]), user=u["fm"])
        assert r.status_code == 400 and "deskripsi" in msg(r), r.text
    run(go())


def test_m473_return_fix_resubmit_and_cancel(app, db, monkeypatch):
    """S3: manajer mengembalikan dengan alasan → keluar dari antrean, tidak bisa dikirim, pembuat diberi tahu; pembuat
    memperbaiki & mengajukan lagi → antre lagi. Pembuat membatalkan draf yang salah; orang lain tanpa izin kirim tidak."""
    async def go():
        u = await setup(db)
        inv = await _draft(app, u["staff"])
        url = f"/api/ar/invoices/{inv['id']}"
        quick = {"entity_type": "ar_invoice_send", "entity_id": inv["id"], "action": "reject"}
        assert (await call(app, "POST", "/api/approvals/quick-action", quick, user=u["fm"])).status_code == 400    # tanpa alasan
        r = await call(app, "POST", "/api/approvals/quick-action", {**quick, "reason": "Harga salah"}, user=u["fm"])
        assert r.status_code == 200, r.text
        saved = await db.ar_invoices.find_one({"id": inv["id"]})
        assert (saved["status"], saved["return_reason"], saved["returned_by"]) == ("draft", "Harga salah", "u-fm")
        assert await notes_for(db, u["staff"], "dikembalikan")
        assert await _queue(app, u["fm2"], "ar_invoice_send") == []
        for r in (await call(app, "POST", f"{url}/send", await seen(db, inv["id"]), user=u["fm2"]),
                  await call(app, "POST", f"{url}/return", {"reason": "Lagi"}, user=u["fm2"])):
            assert r.status_code == 409 and "sudah dikembalikan" in msg(r), r.text

        assert (await call(app, "PUT", url, _lines(3_000_000), user=u["staff"])).status_code == 200
        assert (await call(app, "POST", f"{url}/resubmit", user=u["staff"])).status_code == 200
        assert (await call(app, "POST", f"{url}/resubmit", user=u["staff"])).status_code == 409
        assert len(await notes_for(db, u["fm"], "menunggu Anda kirim")) == 2
        # nominalnya bisa berubah sesudah pemberitahuan terkirim, jadi tidak ditulis di sana
        assert not [n async for n in db.notifications.find({"title": {"$regex": "menunggu Anda kirim"}, "body": {"$regex": "Rp"}})]
        [row] = await _queue(app, u["fm"], "ar_invoice_send")
        assert row["amount"] == 3_000_000

        r = await call(app, "POST", f"{url}/cancel", {"reason": "x"}, user=u["staff2"])
        assert r.status_code == 403 and "pembuat" in msg(r)
        shown = await seen(db, inv["id"])
        yield_db_ops(monkeypatch)                                   # batal dan kirim bersamaan: satu yang menang
        await race(call(app, "POST", f"{url}/cancel", {"reason": "Pelanggan batal"}, user=u["staff"]),
                   call(app, "POST", f"{url}/send", shown, user=u["fm"]))
        saved = await db.ar_invoices.find_one({"id": inv["id"]})
        jes = await db.journal_entries.count_documents({"source_type": "ar_invoice", "source_id": inv["id"]})
        assert (saved["status"], jes) in (("cancelled", 0), ("sent", 1))

        twin = await _draft(app, u["staff"])
        r = await call(app, "POST", f"/api/ar/invoices/{twin['id']}/cancel", {"reason": "Ganda"}, user=u["staff"])
        assert r.status_code == 200 and (r.json()["data"]["status"], r.json()["data"]["outstanding"]) == ("cancelled", 0)
        r = await call(app, "POST", f"/api/ar/invoices/{twin['id']}/send", await seen(db, twin["id"]), user=u["fm"])
        assert r.status_code == 400 and "bukan draf lagi" in msg(r)
        assert twin["id"] not in [x["entity_id"] for x in await _queue(app, u["fm"], "ar_invoice_send")]
        log = await db.audit_log.find_one({"entity_type": "ar_invoice", "entity_id": twin["id"], "action": "cancel"})
        assert (log["user_id"], log["reason"], log["before"]["status"]) == ("u-staff", "Ganda", "draft")
        left = await _draft(app, u["staff"])                        # pembuatnya sudah keluar → manajer yang membatalkan
        r = await call(app, "POST", f"/api/ar/invoices/{left['id']}/cancel", {"reason": "Tidak jadi"}, user=u["fm"])
        assert r.status_code == 200 and await notes_for(db, u["staff"], "dibatalkan")
    run(go())


def test_m473_ppn_recount_is_shown_before_sending(app, db):
    """Draf dibuat sebelum Profil Pajak diisi: total berubah saat dihitung ulang → manajer melihat angka baru dulu."""
    async def go():
        u = await setup(db)
        r = await call(app, "POST", "/api/ar/invoices", {**INVOICE, "lines": [{**INVOICE["lines"][0], "include_ppn": True}]},
                       user=u["staff"])
        inv = r.json()["data"]
        await db.ar_invoices.update_one({"id": inv["id"]}, {"$set": {"tax_amount_sen": 1_00, "tax_amount": 1.0,
                                                                     "total_amount_sen": 2_500_001_00, "total_amount": 2_500_001.0}})
        url, old = f"/api/ar/invoices/{inv['id']}/send", await seen(db, inv["id"])
        r = await call(app, "POST", url, old, user=u["fm"])
        assert r.status_code == 409 and _code(r) == "INVOICE_DRAFT_CHANGED", r.text
        saved = await db.ar_invoices.find_one({"id": inv["id"]})
        assert saved["status"] == "draft" and saved["total_amount"] == inv["total_amount"]
        assert (await call(app, "POST", url, await seen(db, inv["id"]), user=u["fm"])).status_code == 200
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


# ───────────────────────────── M-019: saldo kurang = peringatan, alasan wajib ─────────────────────────────

async def _balance(db, acc: dict) -> float:
    from services.cash_bank_service import gl_balances
    return (await gl_balances([acc["gl_account_id"]]))[acc["gl_account_id"]]


def _short(r) -> str:
    assert r.status_code == 409 and _code(r) == SHORT, r.text
    return msg(r)


@pytest.mark.parametrize("amount, short", [(4_999_999, False), (5_000_000, False), (5_000_001, True)])
def test_m019_payment_below_at_above_balance(app, db, amount, short):
    """Di bawah & tepat sama dengan saldo buku: lolos tanpa alasan. Di atas: ditolak dengan saldo & kekurangannya."""
    async def go():
        u = await setup(db)
        acc = await bank(db, u, 5_000_000)
        pay = await payment(db, u, acc, amount)
        r = await call(app, "POST", f"/api/finance/payments/{pay['id']}/approve", {}, user=u["fm"])
        if not short:
            assert r.status_code == 200, r.text
            return
        text = _short(r)
        assert "Bank BCA-1 Rp 5.000.000" in text and "kurang Rp 1." in text and "alasan" in text
        assert (await db.payment_requests.find_one({"id": pay["id"]}))["status"] == "submitted"
    run(go())


def test_m019_payment_reason_is_kept_on_document_and_audit(app, db):
    """Dengan alasan: jalan, alasannya tersimpan di dokumen & audit; saat ditandai dibayar ditanya lagi."""
    async def go():
        u = await setup(db)
        acc = await bank(db, u, 1_000_000)
        pay = await payment(db, u, acc, 3_000_000)
        r = await call(app, "GET", f"/api/finance/payments/{pay['id']}", user=u["fm"])
        assert r.json()["data"]["funds"]["shortfall"] == 2_000_000          # terlihat sebelum menekan Setujui
        [row] = await _queue(app, u["fm"], "payment_request")
        assert "kurang Rp 2.000.000" in row["funds"]["message"]
        quick = {"entity_type": "payment_request", "entity_id": pay["id"], "action": "approve"}
        _short(await call(app, "POST", "/api/approvals/quick-action", quick, user=u["fm"]))
        _short(await call(app, "POST", "/api/approvals/quick-action", {**quick, "low_funds_reason": "   "}, user=u["fm"]))
        r = await call(app, "POST", "/api/approvals/quick-action", {**quick, "low_funds_reason": "Setoran masuk sore ini"},
                       user=u["fm"])
        assert r.status_code == 200, r.text

        path = f"/api/finance/payments/{pay['id']}/mark-paid"
        _short(await call(app, "POST", path, {}, user=u["staff"]))
        r = await call(app, "POST", path, {"low_funds_reason": "Sudah disetujui"}, user=u["staff"])
        assert r.status_code == 200, r.text
        notes = (await db.payment_requests.find_one({"id": pay["id"]}))["low_funds_notes"]
        assert [(n["reason"], n["action"], n["by"]) for n in notes] == [
            ("Setoran masuk sore ini", "setujui", "u-fm"), ("Sudah disetujui", "bayar", "u-staff")]
        logs = [a["reason"] async for a in db.audit_log.find({"entity_id": pay["id"], "action": "low_funds_override"})]
        assert sorted(logs) == ["Setoran masuk sore ini", "Sudah disetujui"]
        assert await _balance(db, acc) == -2_000_000
    run(go())


def test_m019_counts_other_approved_payments_net_of_wht(app, db):
    """Payment lain yang sudah disetujui mengurangi saldo tersedia sebesar uang yang benar-benar keluar (sesudah PPh)."""
    async def go():
        from services.cash_bank_service import funds_status, list_accounts
        u = await setup(db)
        acc = await bank(db, u, 5_000_000)
        first = await payment(db, u, acc, 2_000_000, payee_type="vendor", payee_id="v-1", wh_type="pph23", wh_rate=2)
        r = await call(app, "POST", f"/api/finance/payments/{first['id']}/approve", {}, user=u["fm"])
        assert r.status_code == 200, r.text
        assert next(a for a in await list_accounts() if a["id"] == acc["id"])["committed"] == 1_960_000
        assert (await funds_status(acc["id"], 3_040_000, user=u["fm"]))["short"] is False
        second = await payment(db, u, acc, 3_040_001)
        text = _short(await call(app, "POST", f"/api/finance/payments/{second['id']}/approve", {}, user=u["fm"]))
        assert "sudah disetujui dan belum dibayar Rp 1.960.000" in text and "kurang Rp 1." in text
    run(go())


def test_m019_paying_an_approved_payment_compares_with_the_real_balance(app, db):
    """R3: Payment lain yang sudah disetujui tidak membuat pembayaran yang uangnya cukup ditanyai alasan — satu per satu
    maupun lewat Payment Run. Menyetujui, voucher, dan pemindahan tetap menghitung janji itu."""
    async def go():
        from core.clock import today_str
        from services import cash_bank_service as cb, payment_runs_service as runs
        u = await setup(db)
        acc, other = await bank(db, u, 5_000_000), await bank(db, u, 0, code="KAS-1", gl="1101")
        big = await payment(db, u, acc, 4_000_000)
        assert (await call(app, "POST", f"/api/finance/payments/{big['id']}/approve", {}, user=u["fm"])).status_code == 200
        small, batch = await payment(db, u, acc, 2_000_000), await payment(db, u, acc, 1_000_000)
        for p in (small, batch):
            _short(await call(app, "POST", f"/api/finance/payments/{p['id']}/approve", {}, user=u["fm"]))
            r = await call(app, "POST", f"/api/finance/payments/{p['id']}/approve", {"low_funds_reason": "Setoran besok"}, user=u["fm"])
            assert r.status_code == 200, r.text
        t = await cb.create_transfer({"from_account_id": acc["id"], "to_account_id": other["id"], "amount": 1}, user=u["staff"])
        _short(await call(app, "POST", f"/api/finance/cash-bank/transfers/{t['id']}/approve", {}, user=u["fm"]))

        r = await call(app, "GET", f"/api/finance/payments/{small['id']}", user=u["staff"])
        assert r.json()["data"]["funds"]["short"] is False
        r = await call(app, "POST", f"/api/finance/payments/{small['id']}/mark-paid", {}, user=u["staff"])
        assert r.status_code == 200, r.text
        run_ = await runs.create_payment_run({"payment_date": today_str(), "bank_account_id": acc["id"], "pay_ids": [batch["id"]]},
                                             user=u["staff"])
        await runs.confirm_payment_run(run_["id"], user=u["staff"])
        r = await call(app, "POST", f"/api/finance/payment-runs/{run_['id']}/post", {}, user=u["fm"])
        assert r.status_code == 200 and await _balance(db, acc) == 2_000_000, r.text
        text = _short(await call(app, "POST", f"/api/finance/payments/{big['id']}/mark-paid", {}, user=u["staff"]))
        assert "kurang Rp 2.000.000" in text and "belum dibayar" not in text           # uangnya memang tidak ada
    run(go())


def test_m019_reservation_deposit_refund(app, db):
    """R1: DP reservasi yang dikembalikan melebihi saldo kas/bank asalnya: alasan wajib, tersimpan di reservasi & audit."""
    async def go():
        from datetime import date, timedelta
        from core.clock import today_str
        from services._reservation.crud import create_reservation
        from services._reservation.deposit import receive_deposit
        from services._reservation.status import update_status
        u = await setup(db)
        await db.roles.update_one({"code": "FINANCE_MANAGER"}, {"$push": {"permissions": "reservations.manage"}})
        cash, bca = await bank(db, u, 0, code="KAS-1", gl="1101"), await bank(db, u, 99_999)
        later = (date.fromisoformat(today_str()) + timedelta(days=3)).isoformat()

        async def held(time: str) -> str:
            r = await create_reservation({"outlet_id": "o-1", "reservation_date": later, "reservation_time": time, "pax": 2,
                                          "customer_name": "Tamu Uji", "customer_phone": f"0813{time[:2]}000222",
                                          "deposit_amount": 100_000, "deposit_status": "pending"},
                                         created_by=u["staff"]["id"], auto_link_member=False)
            await receive_deposit(r["id"], user_id=u["staff"]["id"], amount=100_000, method="cash")
            await update_status(r["id"], "cancelled", user_id=u["staff"]["id"], reason="Tamu batal")
            return r["id"]
        one, two = await held("18:00"), await held("19:00")
        assert await _balance(db, cash) == 200_000
        body = {"deposit_status": "refunded", "dp_payment_method": "transfer_bank", "bank_account_id": bca["id"]}
        text = _short(await call(app, "PATCH", f"/api/reservations/{one}/deposit", body, user=u["fm"]))
        assert "Bank BCA-1 Rp 99.999" in text and "kurang Rp 1." in text
        assert (await db.reservations.find_one({"id": one}))["deposit_status"] == "refund_pending"
        r = await call(app, "PATCH", f"/api/reservations/{one}/deposit", {**body, "low_funds_reason": "Setoran menyusul"}, user=u["fm"])
        assert r.status_code == 200 and r.json()["data"]["low_funds_notes"][0]["reason"] == "Setoran menyusul", r.text
        assert await _balance(db, bca) == -1
        assert await db.audit_log.count_documents({"entity_id": one, "action": "low_funds_override"}) == 1
        cash_body = {"deposit_status": "refunded", "dp_payment_method": "cash"}            # tunai & cukup → tanpa pertanyaan
        r = await call(app, "PATCH", f"/api/reservations/{two}/deposit", cash_body, user=u["fm"])
        assert r.status_code == 200 and await _balance(db, cash) == 100_000, r.text
        three = await held("20:00")
        await _voucher_posted(app, db, u, cash, 150_000)                                   # laci tinggal 50.000
        assert "Bank KAS-1" in _short(await call(app, "PATCH", f"/api/reservations/{three}/deposit", cash_body, user=u["fm"]))
    run(go())


async def _voucher(db, u, acc, amount, direction="out", **extra):
    from services import cash_bank_service as cb
    return await cb.create_voucher({"direction": direction, "account_id": acc["id"], "description": "Uji",
                                    "lines": [{"coa_id": await coa(db, "5101"), "amount": amount}], **extra}, user=u["staff"])


def test_m019_voucher_transfer_refund(app, db):
    """Voucher keluar, pemindahan dana (nominal + biaya) dan refund penjualan: aturan yang sama. Uang masuk tidak dicek."""
    async def go():
        from services import cash_bank_service as cb, credit_note_service as cns
        u = await setup(db)
        acc, other = await bank(db, u, 1_000_000), await bank(db, u, 0, code="KAS-1", gl="1101")
        v = await _voucher(db, u, acc, 1_000_001)
        t = await cb.create_transfer({"from_account_id": acc["id"], "to_account_id": other["id"], "amount": 1_000_000,
                                      "fee": 1}, user=u["staff"])
        n = await cns.create_note({"kind": "sales_refund", "reason": "Pesanan batal", "amount": 1_000_001, "outlet_id": "o-1",
                                   "refund_account_id": acc["id"]}, user=u["staff"])
        docs = [("cash_voucher", v["id"], f"/api/finance/cash-bank/vouchers/{v['id']}/approve", "cash_vouchers"),
                ("fund_transfer", t["id"], f"/api/finance/cash-bank/transfers/{t['id']}/approve", "fund_transfers"),
                ("credit_note", n["id"], f"/api/finance/credit-notes/{n['id']}/approve", "credit_notes")]
        for et, id_, path, coll in docs:
            [row] = await _queue(app, u["fm"], et)
            assert row["funds"]["shortfall"] == 1, et
            assert "kurang Rp 1." in _short(await call(app, "POST", path, {}, user=u["fm"]))
            _short(await call(app, "POST", "/api/approvals/quick-action",
                              {"entity_type": et, "entity_id": id_, "action": "approve"}, user=u["fm"]))
            assert (await db[coll].find_one({"id": id_}))["status"] == "submitted"
        assert await _balance(db, acc) == 1_000_000
        r = await call(app, "POST", docs[0][2], {"low_funds_reason": "Darurat"}, user=u["fm"])
        assert r.status_code == 200, r.text
        saved = await db.cash_vouchers.find_one({"id": v["id"]})
        assert saved["status"] == "posted" and saved["low_funds_notes"][0]["reason"] == "Darurat"
        r = await call(app, "POST", "/api/approvals/quick-action", {"entity_type": "credit_note", "entity_id": n["id"],
                                                                    "action": "approve", "low_funds_reason": "Janji ke tamu"},
                       user=u["fm"])
        assert r.status_code == 200, r.text
        r = await call(app, "POST", docs[1][2], {"low_funds_reason": "Isi kas toko"}, user=u["fm"])
        assert r.status_code == 200, r.text
        for path, why in (("transfers", "Isi kas toko"), ("vouchers", "Darurat")):            # daftar di layar memuat alasannya
            [shown] = (await call(app, "GET", f"/api/finance/cash-bank/{path}?status=posted", user=u["fm"])).json()["data"]
            assert (shown["low_funds_notes"][0]["reason"], shown["low_funds_notes"][0]["by_name"]) == (why, "Orang fm")
        [shown] = (await call(app, "GET", "/api/finance/credit-notes?kind=sales_refund", user=u["fm"])).json()["data"]
        assert shown["low_funds_notes"][0]["reason"] == "Janji ke tamu"
        income = await _voucher(db, u, acc, 9_000_000, direction="in")
        r = await call(app, "POST", f"/api/finance/cash-bank/vouchers/{income['id']}/approve", {}, user=u["fm"])
        assert r.status_code == 200, r.text
    run(go())


def test_m019_post_now_leaves_nothing_behind(app, db):
    """Simpan & posting langsung (pemegang pengecualian): saldo kurang → tidak ada dokumen yatim, tidak ada jurnal."""
    async def go():
        u = await setup(db)
        await db.roles.update_one({"code": "FINANCE_MANAGER"}, {"$push": {"permissions": "finance.sod.override"}})
        acc, other = await bank(db, u, 100_000), await bank(db, u, 0, code="KAS-1", gl="1101")
        body = {"from_account_id": acc["id"], "to_account_id": other["id"], "amount": 100_001, "post_now": True}
        _short(await call(app, "POST", "/api/finance/cash-bank/transfers", body, user=u["fm"]))
        assert await db.fund_transfers.count_documents({}) == 0
        r = await call(app, "POST", "/api/finance/cash-bank/transfers", {**body, "low_funds_reason": "Isi kas toko"}, user=u["fm"])
        assert r.status_code == 200 and r.json()["data"]["status"] == "posted", r.text
        voucher = {"direction": "out", "account_id": acc["id"], "post_now": True,
                   "lines": [{"coa_id": await coa(db, "5101"), "amount": 5}]}
        _short(await call(app, "POST", "/api/finance/cash-bank/vouchers", voucher, user=u["fm"]))
        assert await db.cash_vouchers.count_documents({"deleted_at": None}) == 0
    run(go())


def test_m019_payment_run(app, db):
    """Payment run: total bersih run dibanding saldo; anggota run sendiri tidak dihitung dua kali."""
    async def go():
        from services import payment_runs_service as runs
        u = await setup(db)
        acc = await bank(db, u, 5_000_000)
        pays = [await payment(db, u, acc, 2_500_000), await payment(db, u, acc, 2_500_000)]
        for p in pays:
            r = await call(app, "POST", f"/api/finance/payments/{p['id']}/approve", {}, user=u["fm"])
            assert r.status_code == 200, r.text                   # 2,5 jt + 2,5 jt = tepat saldo
        await _voucher_posted(app, db, u, acc, 1)                 # sesudah disetujui, Rp 1 keluar lewat voucher
        from core.clock import today_str
        doc = await runs.create_payment_run({"payment_date": today_str(), "bank_account_id": acc["id"],
                                             "pay_ids": [p["id"] for p in pays]}, user=u["staff"])
        await runs.confirm_payment_run(doc["id"], user=u["staff"])
        r = await call(app, "GET", f"/api/finance/payment-runs/{doc['id']}", user=u["fm"])
        assert r.json()["data"]["funds"]["shortfall"] == 1
        path = f"/api/finance/payment-runs/{doc['id']}/post"
        _short(await call(app, "POST", path, {}, user=u["fm"]))
        assert (await db.payment_runs.find_one({"id": doc["id"]}))["status"] == "confirmed"
        r = await call(app, "POST", path, {"low_funds_reason": "Kurang seribu ditutup besok"}, user=u["fm"])
        assert r.status_code == 200, r.text
        assert (await db.payment_runs.find_one({"id": doc["id"]}))["low_funds_notes"][0]["action"] == "eksekusi"
    run(go())


async def _voucher_posted(app, db, u, acc, amount):
    v = await _voucher(db, u, acc, amount)
    r = await call(app, "POST", f"/api/finance/cash-bank/vouchers/{v['id']}/approve", {"low_funds_reason": "Uji"}, user=u["fm"])
    assert r.status_code == 200, r.text


def test_m019_whatsapp_and_ai_must_open_the_app(app, db):
    """Lewat Asisten AI/WhatsApp (token `via`): alasan apa pun ditolak dengan petunjuk membuka aplikasi; cukup saldo → jalan."""
    async def go():
        from services.ai.agent import catalog, executor
        executor.set_app(app)
        u = await setup(db)
        acc = await bank(db, u, 1_000_000)
        op = next(o for o in catalog.build(app) if (o.method, o.path) == ("POST", "/api/approvals/quick-action"))
        big, small = await payment(db, u, acc, 1_000_001), await payment(db, u, acc, 1_000_000)
        body = {"entity_type": "payment_request", "action": "approve", "low_funds_reason": "karangan model"}
        res = await executor.call(op, u["fm"], body={**body, "entity_id": big["id"]})
        assert res["status"] == 409 and "di aplikasi" in res["error"], res
        assert (await db.payment_requests.find_one({"id": big["id"]}))["status"] == "submitted"
        await executor.call(op, u["fm"], body={**body, "entity_id": small["id"]})
        assert (await db.payment_requests.find_one({"id": small["id"]}))["status"] == "approved"
    run(go())


def test_m019_two_vouchers_at_once(app, db, monkeypatch):
    """Dua uang keluar bersamaan yang masing-masing cukup, tetapi bersama tidak: hanya satu yang lolos tanpa alasan."""
    async def go():
        from services import cash_bank_service as cb
        u = await setup(db)
        acc = await bank(db, u, 1_000_000)
        a, b = await _voucher(db, u, acc, 600_000), await _voucher(db, u, acc, 600_000)
        yield_db_ops(monkeypatch)
        ok, bad = await race(cb.approve_voucher(a["id"], user=u["fm"]), cb.approve_voucher(b["id"], user=u["fm2"]))
        assert (len(ok), len(bad)) == (1, 1) and bad[0].code == SHORT, bad
        assert await _balance(db, acc) == 400_000
    run(go())


def test_m019_store_scoped_approver_does_not_see_group_balance(app, db):
    """Akun berlingkup toko: diberi tahu saldo tidak cukup, tanpa angka saldo rekening pusat (P1-16)."""
    async def go():
        from core.security import attach_outlet_scope
        from services.cash_bank_service import funds_status
        u = await setup(db)
        acc = await bank(db, u, 777_000)
        await db.outlets.insert_one({"id": "o-2", "code": "TK2", "name": "Toko Dua", "status": "active", "deleted_at": None})
        store = {**u["fm2"], "outlet_ids": ["o-1"]}
        await attach_outlet_scope(store)
        st = await funds_status(acc["id"], 1_000_000, user=store)
        assert st["short"] and "777" not in str(st) and "tidak cukup" in st["message"]
    run(go())


# ───────────────────────────── uji ulang 25 Des: kalimat dan catatan kecil ─────────────────────────────

RAW_CODE = r"\b(draft|submitted|awaiting_approval|approved|rejected|confirmed|posting|posted|paying|paid|sent|void|validated|locked|open)\b"


def test_wrong_status_messages_use_the_words_on_screen(app, db):
    """Dokumen keburu diproses orang lain: pesannya memakai nama status di layar, bukan kodenya."""
    async def go():
        import re

        from core.clock import today_str
        from services import cash_bank_service as cb, credit_note_service as cns
        from services import payment_service as ps
        u = await setup(db)
        acc, other = await bank(db, u, 50_000_000), await bank(db, u, 0, code="KAS-1", gl="1101")

        async def no(path, want, body=None, *, by="fm", method="POST"):
            r = await call(app, method, f"/api{path}", body or {}, user=u[by])
            assert r.status_code in (400, 409), (path, r.text)
            assert want in msg(r) and not re.search(RAW_CODE, msg(r)), (path, msg(r))

        pay = await payment(db, u, acc, 100_000)
        url = f"/finance/payments/{pay['id']}"
        run_body = {"payment_date": today_str(), "bank_account_id": acc["id"], "pay_ids": [pay["id"]]}
        await no("/finance/payment-runs", "Diajukan", run_body, by="staff")
        await no(f"{url}/submit", "Diajukan", by="staff")
        await no(url, "Draft", {"description": "Listrik Des"}, by="staff", method="PATCH")
        await no(f"{url}/mark-paid", "Diajukan", by="staff")
        assert (await call(app, "POST", f"/api{url}/approve", {}, user=u["fm"])).status_code == 200
        doc = (await call(app, "POST", "/api/finance/payment-runs", run_body, user=u["staff"])).json()["data"]
        assert (await call(app, "POST", f"/api/finance/payment-runs/{doc['id']}/confirm", {}, user=u["staff"])).status_code == 200
        await no(f"/finance/payment-runs/{doc['id']}", "Dikonfirmasi", {"notes": "x"}, by="staff", method="PATCH")
        await ps.mark_paid(pay["id"], {}, user=u["staff"])
        await no(f"/finance/payment-runs/{doc['id']}/post", "Dibayar")
        await no(f"{url}/mark-paid", "Dibayar", by="staff")

        v = await _voucher(db, u, acc, 5_000)
        t = await cb.create_transfer({"from_account_id": acc["id"], "to_account_id": other["id"], "amount": 5_000}, user=u["staff"])
        n = await cns.create_note({"kind": "sales_refund", "reason": "Batal", "amount": 5_000, "outlet_id": "o-1",
                                   "refund_account_id": acc["id"]}, user=u["staff"])
        await no(f"/finance/cash-bank/vouchers/{v['id']}/submit", "Diajukan", by="staff")
        await no(f"/finance/credit-notes/{n['id']}/submit", "Diajukan", by="staff")
        for base in (f"/finance/cash-bank/vouchers/{v['id']}", f"/finance/cash-bank/transfers/{t['id']}", f"/finance/credit-notes/{n['id']}"):
            assert (await call(app, "POST", f"/api{base}/approve", {}, user=u["fm"])).status_code == 200
            await no(f"{base}/approve", "Posted")
            await no(f"{base}/reject", "Posted", {"reason": "x"})
            assert (await call(app, "POST", f"/api{base}/void", {"reason": "Salah"}, user=u["fm"])).status_code == 200
            await no(f"{base}/void", "Void", {"reason": "x"})

        inv = await _draft(app, u["staff"])
        await no(f"/ar/invoices/{inv['id']}/receipt", "Draft", {"amount": 1_000, "payment_method": "transfer",
                                                                 "bank_account_id": acc["id"]})
        await no("/finance/credit-notes", "Draft", {"kind": "ar_credit_note", "invoice_id": inv["id"], "amount": 1_000,
                                                    "reason": "x"}, by="staff")

        u["admin"] = await db.users.find_one({"email": "admin@contoh.com"})
        r = await call(app, "POST", "/api/budget/budgets", {
            "name": "Belanja", "period": "2027-01", "period_type": "monthly", "scope": "outlet", "outlet_id": "o-1",
            "lines": [{"coa_id": await coa(db, "5101"), "amount": 1_000_000}]}, user=u["admin"])
        base = f"/budget/budgets/{r.json()['data']['id']}"
        for action, want in (("approve", "Draft"), ("reject", "Draft"), ("lock", "Draft"), ("unlock", "Draft")):
            await no(f"{base}/{action}", want, {"reason": "x"} if action == "reject" else {}, by="admin")
        assert (await call(app, "POST", f"/api{base}/submit", {}, user=u["admin"])).status_code == 200
        await no(f"{base}/submit", "Diajukan", by="admin")
    run(go())


def test_wrong_status_messages_never_print_the_code():
    """Penjaga: berkas uang yang sudah dirapikan tidak menulis kode status lagi di pesannya."""
    import re
    from pathlib import Path
    root = Path(__file__).resolve().parents[1] / "services"
    raw = re.compile(r"""\{[^{}]*(\{\})?[^{}]*(\.get\(["'](\w+_)?status["']\)|\[["'](\w+_)?status["']\])\}|\{current_status\}|'(draft|submitted|approved)' """)
    files = [*(root / "_finance").glob("*.py"), *(root / "_ar").glob("*.py"), *(root / "_budget").glob("*.py"),
             *(root / name for name in ("payment_service.py", "outlet_service.py", "cash_bank_service.py", "credit_note_service.py"))]
    assert [f"{f.name}: {ln.strip()}" for f in files for ln in f.read_text(encoding="utf-8").splitlines()
            if raw.search(ln) and "status_label(" not in ln and ("Error(" in ln or 'f"' in ln)] == []


def test_post_now_held_for_low_funds_does_not_use_up_a_number(app, db):
    """R14: posting langsung yang ditahan karena saldo kurang tidak melompati nomor dokumen."""
    async def go():
        u = await setup(db)
        await db.roles.update_one({"code": "FINANCE_MANAGER"}, {"$push": {"permissions": "finance.sod.override"}})
        acc, other = await bank(db, u, 100_000), await bank(db, u, 0, code="KAS-1", gl="1101")
        for path, body in (
                ("cash-bank/transfers", {"from_account_id": acc["id"], "to_account_id": other["id"], "amount": 200_000}),
                ("cash-bank/vouchers", {"direction": "out", "account_id": acc["id"],
                                        "lines": [{"coa_id": await coa(db, "5101"), "amount": 200_000}]}),
                ("credit-notes", {"kind": "sales_refund", "reason": "Batal", "amount": 200_000, "outlet_id": "o-1",
                                  "refund_account_id": acc["id"]})):
            _short(await call(app, "POST", f"/api/finance/{path}", {**body, "post_now": True}, user=u["fm"]))
            r = await call(app, "POST", f"/api/finance/{path}", {**body, "post_now": True, "low_funds_reason": "Mendesak"}, user=u["fm"])
            assert r.status_code == 200 and r.json()["data"]["doc_no"].endswith("-0001"), (path, r.text)
    run(go())


def test_low_funds_reason_of_an_advance_reaches_the_list(app, db):
    """S6: kasbon dicairkan dari rekening yang kurang → alasannya ikut di daftar "Sudah dicairkan"."""
    async def go():
        from core.clock import today_str
        from tests.test_keputusan_p import ask, base, ok
        u = await base(db)
        adv = await ask(app, u, 1_000_000)
        await ok(app, "POST", f"/api/hr/advances/{adv['id']}/approve", user=u["hrm"])
        url, body = f"/api/hr/advances/{adv['id']}/disburse", {"bank_account_id": u["bank"]["id"], "payment_date": today_str()}
        _short(await call(app, "POST", url, body, user=u["fs"]))
        await ok(app, "POST", url, {**body, "low_funds_reason": "Setoran masuk sore ini"}, user=u["fs"])
        [row] = await ok(app, "GET", "/api/hr/advances/to-pay?paid=true", user=u["fs"])
        assert [(n["by_name"], n["reason"]) for n in row["low_funds_notes"]] == [("Orang fs", "Setoran masuk sore ini")]
    run(go())


def test_refund_waits_while_the_sale_is_reopened(app, db):
    """R12 paket D: penjualan yang dibuka kembali belum bisa direfund, dan refund yang terlanjur dibuat tidak bisa dibukukan,
    sampai penjualannya disahkan lagi."""
    async def go():
        from core.clock import today_str
        from services import daily_sales_reopen
        u = await setup(db)
        acc = await bank(db, u, 9_000_000)
        admin = {**await db.users.find_one({"email": "admin@contoh.com"}), "permissions": ["*"]}
        await db.users.insert_one({**{k: v for k, v in admin.items() if k not in ("_id", "permissions")}, "id": "u-admin2",
                                   "email": "admin2@contoh.com"})
        method = await db.payment_methods.find_one({"deleted_at": None, "type": "cash"})
        r = await call(app, "POST", "/api/outlet/daily-sales/draft", {
            "outlet_id": "o-1", "sales_date": today_str(), "service_charge": 0, "tax_amount": 0, "transaction_count": 1,
            "channels": [{"channel": "dine_in", "gross": 100_000, "discount": 0, "net": 100_000}],
            "revenue_buckets": [{"bucket": "food", "amount": 100_000}],
            "payment_breakdown": [{"payment_method_id": method["id"], "amount": 100_000}]}, user=admin)
        assert r.status_code == 200, r.text
        sid = r.json()["data"]["id"]

        async def approve_sale():
            for name, who in (("submit", admin), ("validate", {**admin, "id": "u-admin2", "email": "admin2@contoh.com"})):
                res = await call(app, "POST", f"/api/outlet/daily-sales/{sid}/{name}", user=who)
                assert res.status_code == 200, res.text
        body = {"kind": "sales_refund", "daily_sales_id": sid, "amount": 10_000, "reason": "Salah pesanan",
                "refund_account_id": acc["id"]}
        r = await call(app, "POST", "/api/finance/credit-notes", body, user=u["staff"])
        assert r.status_code == 400 and "belum disahkan" in msg(r), r.text
        await approve_sale()
        note = (await call(app, "POST", "/api/finance/credit-notes", body, user=u["staff"])).json()["data"]
        with pytest.raises(Exception, match="Refund penjualan"):                    # menu, bukan "Credit Notes"
            await daily_sales_reopen.reopen(sid, user=admin, reason="Salah ketik")
        await call(app, "POST", f"/api/finance/credit-notes/{note['id']}/void", {"reason": "Salah"}, user=u["fm"])
        await daily_sales_reopen.reopen(sid, user=admin, reason="Salah ketik")
        r = await call(app, "POST", "/api/finance/credit-notes", body, user=u["staff"])
        assert r.status_code == 400 and "dibuka kembali" in msg(r), r.text
        await approve_sale()
        late = (await call(app, "POST", "/api/finance/credit-notes", body, user=u["staff"])).json()["data"]
        # dibuat bersamaan dengan pembukaan kembali: lolos saat dibuat, tertahan saat dibukukan
        await db.daily_sales.update_one({"id": sid}, {"$set": {"status": "rejected", "reopened_reason": "Salah ketik"}})
        r = await call(app, "POST", f"/api/finance/credit-notes/{late['id']}/approve", {}, user=u["fm"])
        assert r.status_code == 400 and "disahkan lagi" in msg(r), r.text
        assert (await db.credit_notes.find_one({"id": late["id"]}))["status"] == "submitted"
        await db.daily_sales.update_one({"id": sid}, {"$set": {"status": "validated", "reopened_reason": None}})
        assert (await call(app, "POST", f"/api/finance/credit-notes/{late['id']}/approve", {}, user=u["fm"])).status_code == 200
    run(go())
