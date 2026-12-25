"""P1-7 (audit data 2026-12-12): transisi status operasional/SDM yang tersisa lewat klaim atomik (`core/claims.py`), G1 = 0.

Temuan: L-27 (kasbon dicairkan ganda, reimburse diputuskan ∥ dibatalkan, kenaikan budget outlet disetujui ganda,
A2-10 RFQ diterima 2× → 2 PO, A3-12 konten CMS disetujui ∥ ditolak) dan situs G1 lain (kuartal market list aktif ganda,
jurnal berulang yang dijeda dihidupkan lagi oleh job, satu kode tautan WhatsApp dipakai dua nomor).

Data dibuat lewat produsen asli (seed produksi, service create/submit, rute CMS, set_budget, create_rfq/upsert_quote,
start_link), lalu aksi yang sama dijalankan paralel dengan `tests/race.yield_db_ops`. Tanpa jaringan (mongomock).
"""
import asyncio
import uuid

import mongomock_motor
import pytest

from core import db as core_db
from core.exceptions import ConflictError
from tests.kasbon import cash_account, no_advance_cap, pay_advance
from tests.race import race, yield_db_ops


def run(c):
    return asyncio.run(c)


@pytest.fixture()
def db(monkeypatch):
    mdb = mongomock_motor.AsyncMongoMockClient()["p1statusops"]
    monkeypatch.setattr(core_db, "_db", mdb)
    from core import runtime_config
    runtime_config.invalidate()
    from services import gl_mapping
    gl_mapping.invalidate_cache()
    return mdb


def _user(code: str) -> dict:
    return {"id": f"u-{code}", "email": f"{code}@contoh.com", "full_name": f"Pengguna {code.upper()}",
            "outlet_ids": ["*"], "role_ids": ["r-uji"], "permissions": ["*"]}


A, B, C = _user("a"), _user("b"), _user("c")


def _is409(e) -> bool:
    return isinstance(e, ConflictError) and e.status_code == 409


async def _base(db) -> dict:
    from seed import seed_production as sp
    from services import gl_mapping
    await sp.init_production(email="owner@contoh.com", password=f"Uji-{uuid.uuid4().hex}")
    await gl_mapping.ensure_default_accounts()
    gl_mapping.invalidate_cache()
    await core_db.ensure_indexes()
    await db.roles.insert_one({"id": "r-uji", "code": "UJI_SEMUA", "permissions": ["*"], "deleted_at": None})
    for u in (A, B, C):
        await db.users.insert_one({**u, "status": "active", "is_active": True, "deleted_at": None})
    await db.outlets.insert_one({"id": "o-1", "code": "T1", "name": "Toko Satu", "brand_id": "b-1", "active": True,
                                 "deleted_at": None})
    await db.vendors.insert_many([
        {"id": "v-1", "code": "V1", "name": "PT Sayur Segar", "active": True, "deleted_at": None},
        {"id": "v-2", "code": "V2", "name": "CV Tepung Jaya", "active": True, "deleted_at": None}])
    await db.items.insert_one({"id": "i-1", "code": "TPG", "name": "Tepung Terigu", "unit_default": "kg",
                               "active": True, "deleted_at": None})
    await db.employees.insert_one({"id": "e-1", "code": "E1", "full_name": "Karyawan Satu", "outlet_id": "o-1",
                                   "status": "active", "user_id": C["id"], "deleted_at": None})
    return {c["code"]: c["id"] async for c in db.chart_of_accounts.find({"deleted_at": None}, {"code": 1, "id": 1})}


# ───────────────────────────── SDM ─────────────────────────────

def test_l27_advance_double_approve_then_double_pay_once(db, monkeypatch):
    """L-27 / A3-19: approve kasbon ganda / dua penyetuju dulu sama-sama "mencairkan" (status & jejak saling timpa).
    Sekarang 1 persetujuan tanpa uang keluar (M-357), lalu 1 pencairan `approved → disbursing → repaying` + 1 jurnal."""
    from services._hr import advances

    async def go():
        await _base(db)
        await no_advance_cap()
        await cash_account(db)
        adv = await advances.create_advance({"employee_id": "e-1", "principal": 900_000, "terms_months": 3,
                                             "advance_date": "2026-12-01", "reason": "Biaya sekolah"}, user=A)
        await advances.submit_advance_for_approval(adv["id"], user=A)
        yield_db_ops(monkeypatch)
        ok, errs = await race(advances.approve_advance(adv["id"], user=B), advances.approve_advance(adv["id"], user=C))
        assert len(ok) == 1 and len(errs) == 1, errs
        assert await db.journal_entries.count_documents({"source_id": adv["id"]}) == 0
        paid, perrs = await race(pay_advance(db, adv["id"]), pay_advance(db, adv["id"], user={"id": "u-kas-2"}))
        doc = await db.employee_advances.find_one({"id": adv["id"]})
        jes = await db.journal_entries.count_documents({"source_id": adv["id"], "deleted_at": None})
        audits = await db.audit_log.count_documents({"entity_id": adv["id"], "action": {"$in": ["approve", "disburse"]}})
        return ok, paid, perrs, doc, jes, audits

    ok, paid, errs, doc, jes, audits = run(go())
    assert len(paid) == 1 and len(errs) == 1 and _is409(errs[0]), errs
    assert doc["status"] == "repaying" and doc["journal_entry_id"] and "claim_from" not in doc
    assert jes == 1 and audits == 2 and doc["approved_by"] == ok[0]["approved_by"] and doc["paid_by"] == paid[0]["paid_by"]


def test_l27_reimbursement_decide_vs_cancel_one_wins(db, monkeypatch):
    """L-27 / A3-19 (R4-01): setujui reimburse ∥ karyawan membatalkan dulu sama-sama lolos → status akhir = penulis
    terakhir (reimburse "dibatalkan" setelah disetujui untuk dibayar, atau sebaliknya). Sekarang satu menang, 409."""
    from services import self_service as ss

    async def go():
        await _base(db)
        rb = await ss.request_reimbursement(C, date="2026-12-01", category="transport", amount=75_000,
                                            description="Parkir & tol")
        yield_db_ops(monkeypatch)
        ok, errs = await race(ss.decide_reimbursement(rb["id"], user=B, approve=True),
                              ss.cancel_my("reimbursements", rb["id"], user=C))
        return ok, errs, await db.reimbursements.find_one({"id": rb["id"]})

    ok, errs, doc = run(go())
    assert len(ok) == 1 and len(errs) == 1 and _is409(errs[0]), errs
    assert doc["status"] == ok[0]["status"] and doc["status"] in ("approved", "cancelled")
    assert bool(doc.get("decided_by")) == (doc["status"] == "approved")


# ───────────────────────────── budget outlet ─────────────────────────────

def test_l27_budget_increase_double_approve_adds_once(db, monkeypatch):
    """L-27 (G1): approve kenaikan budget ganda dulu menambah budget 2× (angka dihitung dari snapshot lalu `$set`).
    Sekarang klaim `pending → approving → approved` + `$inc`: budget naik tepat sekali, sisanya 409."""
    from services._outlet_budget import crud, increase

    async def go():
        await _base(db)
        bud = await crud.set_budget({"outlet_id": "o-1", "period_type": "monthly", "period_key": "2026-12",
                                     "period_start": "2026-12-01", "period_end": "2026-12-31",
                                     "kdo_budget": 10_000_000, "fdo_budget": 5_000_000, "bdo_budget": 0}, user=A)
        req = await increase.create_increase_request({"budget_id": bud["id"], "outlet_id": "o-1", "bucket": "kdo",
                                                      "requested_amount": 2_000_000, "reason": "Event akhir tahun"},
                                                     user=C)
        yield_db_ops(monkeypatch)
        ok, errs = await race(*(increase.approve_increase_request(req["id"], user=u) for u in (A, B, A)))
        return ok, errs, await db.outlet_budgets.find_one({"id": bud["id"]}), \
            await db.budget_increase_requests.find_one({"id": req["id"]})

    ok, errs, bud, req = run(go())
    assert len(ok) == 1 and len(errs) == 2 and all(_is409(e) for e in errs), errs
    assert (bud["kdo_budget"], bud["total_budget"]) == (12_000_000, 17_000_000)
    assert req["status"] == "approved" and req["approved_amount"] == 2_000_000 and "claim_from" not in req


# ───────────────────────────── procurement ─────────────────────────────

def test_a210_rfq_accept_twice_creates_one_po(db, monkeypatch):
    """L-27 / A2-10: terima penawaran RFQ dua kali (klik ganda / dua staf) dulu membuat 2 PO dari 1 RFQ. Sekarang klaim
    `→ accepting → accepted`: 1 PO, sisanya 409; penawaran setelah RFQ diterima ditolak (dulu status kembali)."""
    from services import rfq_service as rs

    async def go():
        await _base(db)
        rfq = await rs.create_rfq({"title": "Tepung Q1", "outlet_id": "o-1", "vendor_ids": ["v-1", "v-2"],
                                   "items": [{"item_id": "i-1", "item_name": "Tepung Terigu", "qty": 20, "uom": "kg"}]},
                                  user=A)
        await rs.update_rfq(rfq["id"], {"status": "sent"})
        for vid, price in (("v-1", 12_000), ("v-2", 11_500)):
            await rs.upsert_quote(rfq["id"], vid, {"lines": [{"item_id": "i-1", "unit_price": price}]})
        yield_db_ops(monkeypatch)
        ok, errs = await race(rs.accept_quote(rfq["id"], "v-2", A), rs.accept_quote(rfq["id"], "v-2", B),
                              rs.accept_quote(rfq["id"], "v-1", A))
        late = None
        try:
            await rs.upsert_quote(rfq["id"], "v-1", {"lines": [{"item_id": "i-1", "unit_price": 10_000}]})
        except Exception as e:  # noqa: BLE001
            late = e
        return ok, errs, late, await db.rfqs.find_one({"id": rfq["id"]}), \
            await db.purchase_orders.count_documents({"deleted_at": None})          # PO hanya dari RFQ ini

    ok, errs, late, rfq, pos = run(go())
    assert len(ok) == 1 and len(errs) == 2 and all(_is409(e) for e in errs), errs
    assert pos == 1 and rfq["status"] == "accepted" and rfq["po_id"] == ok[0]["po"]["id"]
    assert _is409(late) and rfq["accepted_vendor_id"] == ok[0]["rfq"]["accepted_vendor_id"]


def test_a210_rfq_parallel_quotes_are_not_lost(db, monkeypatch):
    """A2-10 / G1: dua supplier menyimpan penawaran bersamaan dulu saling menimpa daftar `quotes` dari snapshot
    (satu penawaran hilang tanpa galat). Sekarang yang kalah 409 — penawaran tersimpan = penawaran yang berhasil."""
    from services import rfq_service as rs

    async def go():
        await _base(db)
        rfq = await rs.create_rfq({"title": "Tepung", "outlet_id": "o-1", "vendor_ids": ["v-1", "v-2"],
                                   "items": [{"item_id": "i-1", "item_name": "Tepung Terigu", "qty": 20, "uom": "kg"}]},
                                  user=A)
        yield_db_ops(monkeypatch)
        ok, errs = await race(*(rs.upsert_quote(rfq["id"], vid, {"lines": [{"item_id": "i-1", "unit_price": p}]})
                                for vid, p in (("v-1", 12_000), ("v-2", 11_500))))
        return ok, errs, await db.rfqs.find_one({"id": rfq["id"]})

    ok, errs, rfq = run(go())
    assert all(_is409(e) for e in errs), errs
    assert len(rfq["quotes"]) == len(ok) >= 1 and rfq["status"] == "quotes_received"


# ───────────────────────────── CMS ─────────────────────────────

def test_l27_cms_approve_vs_reject_one_decision(db, monkeypatch):
    """L-27 / A3-12: setujui ∥ tolak konten CMS dulu sama-sama berhasil (konten "published" lalu ditimpa "rejected",
    riwayat dua keputusan). Sekarang satu keputusan, sisanya 409."""
    from models.cms_in import CmsReviewDecisionIn   # P3 / G9: body keputusan = model (dulu dict)
    from models.public_content import CreateNewsRequest
    from routers._admin_cms.news import admin_create_news
    from routers._cms_advanced import workflow as wf

    async def go():
        await _base(db)
        res = await admin_create_news(CreateNewsRequest(title="Menu baru", excerpt="Ringkas", date="2026-12-01",
                                                        category="promo", image="/img/a.jpg", status="draft"), user=A)
        nid = res["data"]["id"]
        await wf.submit_for_review("news", nid, user=A)
        yield_db_ops(monkeypatch)
        ok, errs = await race(wf.approve_content("news", nid, payload=CmsReviewDecisionIn(), user=B),
                              wf.reject_content("news", nid, payload=CmsReviewDecisionIn(comment="Foto buram"), user=C))
        doc = await db.public_news.find_one({"id": nid})
        return ok, errs, doc

    ok, errs, doc = run(go())
    assert len(ok) == 1 and len(errs) == 1 and _is409(errs[0]), errs
    assert doc["workflow_status"] == ok[0]["data"]["workflow_status"]
    assert (doc.get("status") == "published") == (doc["workflow_status"] == "published")


# ───────────────────────────── G1 lainnya ─────────────────────────────

def test_g1_market_list_parallel_activation_keeps_one_active(db, monkeypatch):
    """G1: aktivasi kuartal dulu "tutup semua → aktifkan" tanpa syarat — dua aktivasi bersamaan menyisakan DUA kuartal
    aktif (harga acuan ambigu). Sekarang normalisasi bersyarat: tepat satu aktif (aktivasi terbaru)."""
    from services import market_list_service as ml

    async def go():
        await _base(db)
        q1 = await ml.create_quarter(2027, 1, user=A)
        q2 = await ml.create_quarter(2027, 2, user=A)
        yield_db_ops(monkeypatch)
        ok, errs = await race(ml.activate_quarter(q1["id"], user=A), ml.activate_quarter(q2["id"], user=B))
        return ok, errs, [q["id"] async for q in db.market_list_quarters.find({"status": "active"})]

    ok, errs, actives = run(go())
    assert not errs and len(actives) == 1, (errs, actives)


def test_g1_recurring_journal_pause_survives_running_post(db, monkeypatch):
    """G1: posting jurnal berulang yang sedang berjalan dulu menulis `status: active` di akhir — template yang dijeda
    pengguna saat itu hidup lagi dan diposting terus oleh job. Sekarang status hanya diubah bersyarat (berakhir)."""
    from services import recurring_journal_service as rj

    async def go():
        coa = await _base(db)
        t = await rj.save_template({"name": "Sewa toko", "frequency": "monthly", "day": 5, "start_date": "2026-11-01",
                                    "lines": [{"coa_id": coa["5101"], "dr": 15_000_000},
                                              {"coa_id": coa["1110"], "cr": 15_000_000}]}, user=A)
        await rj.approve_template(t["id"], user=B, rev=t["content_rev"])       # SEC-1: orang kedua
        yield_db_ops(monkeypatch)
        ok, errs = await race(rj.run_now(t["id"], user=A), rj.set_status(t["id"], "paused", user=B))
        doc = await db.recurring_journals.find_one({"id": t["id"]})
        return ok, errs, doc, await db.journal_entries.count_documents({"recurring_id": t["id"]})

    ok, errs, doc, jes = run(go())
    assert not errs, errs
    assert doc["status"] == "paused" and doc["run_count"] == 1 and jes == 1


def test_g1_wa_link_code_used_by_one_number_only(db, monkeypatch):
    """G1: satu kode "LINK 123456" dikirim dari dua nomor bersamaan dulu sama-sama mendapat "Terhubung" (keduanya lolos
    baca `pending`, tautan ditimpa nomor terakhir). Sekarang klaim pending→active atomik: satu nomor saja."""
    from services import whatsapp_service
    from services.wa_bot import service as wa

    sent: list = []

    async def fake_send(to, text, **kw):
        sent.append((to, text))
        return {"sent": True}

    async def fake_cfg():
        return True
    monkeypatch.setattr(whatsapp_service, "send_message", fake_send)
    monkeypatch.setattr(whatsapp_service, "is_configured", fake_cfg)

    async def go():
        await db.users.insert_one({"id": "u-own", "full_name": "Pak Hadi", "email": "o@x", "role_ids": ["r-own"],
                                   "status": "active", "deleted_at": None})
        await db.roles.insert_one({"id": "r-own", "permissions": ["ai.wa.use", "ai.agent.use"]})
        code = (await wa.start_link({"id": "u-own", "permissions": ["ai.wa.use"]}))["code"]
        yield_db_ops(monkeypatch)
        jids = ("62811@s.whatsapp.net", "62822@s.whatsapp.net")
        ok, errs = await race(*(wa._process(None, j, j.split("@")[0], {}, f"LINK {code}", None) for j in jids))
        return errs, [l async for l in db.wa_links.find({"status": "active"})]

    errs, links = run(go())
    linked = [to for to, text in sent if "Terhubung sebagai" in text]
    assert not errs and len(links) == 1 and len(linked) == 1, (errs, sent)
    assert links[0]["jid"].startswith(linked[0].split("@")[0])
