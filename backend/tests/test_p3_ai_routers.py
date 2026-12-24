"""P3 / U5 — router AI & analitik (gerbang audit G8, G9, G12; audit data 2026-12-12).

- G8: `routers/ai*.py`, `smart_import`, `whatsapp_bot`, `telegram`, `anomalies`, `crm_analytics`, `forecasting`, `owner`
  tidak lagi mengakses DB langsung — pembacaan/penulisan lewat service pemilik (`services/ai/{prefs,pins,library,stats}`,
  `_anomaly/queries.py`, `_anomaly/thresholds.py`, `crm_analytics_service`, `telegram_service.first_delivery`,
  `owner_digest_service`). Tes kontrak: data dibuat lewat produsen asli, konsumen (route) menampilkannya.
- G9: body route tulis = model Pydantic (`models/ai_in.py`, `models/analytics_in.py`): field asing → 422, payload lama
  frontend tetap diterima; webhook Telegram (bentuk milik provider) membuang field tak dipakai, token rahasia tetap dicek.
- G12: `POST /api/imports/{batch_id}/rollback` (dan commit batch yang sama) dipanggil N kali bersamaan → tepat 1 efek.

Tanpa jaringan & tanpa API berbayar.
"""
from __future__ import annotations

import importlib.util
import os
import secrets
import typing

import mongomock_motor
import pytest

from core import db as core_db
from core import tx
from core.exceptions import ConflictError, ValidationError
from tests import smart_import_samples as smp
from tests.inprocess_api import client, fresh_db, make_user, run
from tests.race import race, yield_db_ops

ROUTERS_U5 = ("ai_agent", "ai", "ai_finance", "ai_ops", "ai_knowledge", "ai_automations", "smart_import", "whatsapp_bot",
              "telegram", "anomalies", "crm_analytics", "forecasting", "owner")
_FILES = tuple(f"routers/{m}.py" for m in ROUTERS_U5)
_GATES = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "scripts", "audit_data", "gates.py")


@pytest.fixture(scope="module")
def gates():
    spec = importlib.util.spec_from_file_location("audit_gates_p3_u5", _GATES)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


# ── G8 / G9 / G12: gerbang untuk router cakupan U5 ───────────────────────────────────────────────────────────────

def test_g8_router_ai_analitik_tanpa_akses_db_langsung(gates):
    """G8: 58 situs `db.<koleksi>.<op>(` di 13 router ini → 0 (kode lama: get_db() di router)."""
    hits = [h for h in gates.g8() if h.split(":", 1)[0] in _FILES]
    assert hits == []


def test_g9_body_route_tulis_bermodel(gates):
    """G9: 44 route tulis ber-body dict/Any → 0; tiap body = BaseModel (Optional[Model] = body opsional)."""
    from pydantic import BaseModel
    from fastapi.routing import APIRoute
    import server

    assert [h for h in gates.g9() if h.split(":", 1)[0] in _FILES] == []
    checked = 0
    for r in server.app.routes:
        if not isinstance(r, APIRoute) or r.endpoint.__module__ not in {f"routers.{m}" for m in ROUTERS_U5}:
            continue
        if not ({"POST", "PUT", "PATCH"} & r.methods) or r.body_field is None:
            continue
        ann = r.body_field.field_info.annotation
        args = [a for a in typing.get_args(ann) if a is not type(None)]
        model = args[0] if len(args) == 1 else ann
        assert isinstance(model, type) and issubclass(model, BaseModel), f"{r.path}: {ann}"
        checked += 1
    assert checked >= 40


def test_g12_rollback_impor_tercakup_tes_konkurensi(gates):
    """G12: route rollback impor (rute uang) kini punya tes balapan (tes di bawah)."""
    assert not [h for h in gates.g12() if "/api/imports/" in h]


# ── G12: commit/rollback impor bersamaan → 1 efek ────────────────────────────────────────────────────────────────

SUPER = {"id": "u-super", "email": "s@contoh.com", "full_name": "Super", "role_ids": ["r-super"], "permissions": ["*"],
         "outlet_ids": ["*"]}


@pytest.fixture()
def sales(monkeypatch, tmp_path):
    """Toko + metode bayar (bentuk sama dengan tests/test_p1_import_idempotent.py::sales)."""
    mdb = mongomock_motor.AsyncMongoMockClient()["p3_u5_import"]
    monkeypatch.setattr(core_db, "_db", mdb)
    monkeypatch.setattr(tx, "_support", (None, False))
    monkeypatch.setenv("UPLOAD_DIR", str(tmp_path))
    monkeypatch.setenv("STORAGE_BACKEND", "local")
    from core import runtime_config
    from services import gl_mapping
    runtime_config.invalidate()
    gl_mapping.invalidate_cache()

    async def seed():
        await core_db.ensure_indexes()
        await mdb.roles.insert_one({"id": "r-super", "permissions": ["*"]})
        await mdb.users.insert_one({**SUPER, "status": "active", "deleted_at": None})
        await mdb.outlets.insert_many([
            {"id": "o-lounge", "name": "The Lounge", "code": "LNG", "brand_id": "b1", "deleted_at": None},
            {"id": "o-bistro", "name": "The Bistro", "code": "BST", "brand_id": "b1", "deleted_at": None}])
        await mdb.payment_methods.insert_many([
            {"id": "pm-cash", "code": "CASH", "name": "Tunai", "type": "cash", "deleted_at": None},
            {"id": "pm-qris", "code": "QRIS", "name": "QRIS", "type": "qris", "deleted_at": None},
            {"id": "pm-card", "code": "CARD", "name": "Debit/Kredit", "type": "card", "deleted_at": None}])
    run(seed())
    return mdb


async def _sales_batch() -> dict:
    from services import upload_service
    from services.smart_import import service
    name, data, _ = smp.moka_transactions()
    att = await upload_service.save_upload(file_bytes=data, filename=name, content_type="text/csv", user=SUPER,
                                           category="import")
    return await service.create_batch(SUPER, attachment_id=att["id"], use_ai=False)


def test_g12_commit_dan_rollback_impor_ganda_tepat_satu_efek(sales, monkeypatch):
    """G12 (POST /api/imports/{batch_id}/commit & /rollback): 5 klik bersamaan pada batch yang sama → 1 commit
    (4 transaksi, 1 jejak audit), lalu 5 rollback bersamaan → 1 rollback (transaksi terhapus sekali, 1 jejak audit);
    sisanya ditolak 409/400 tanpa efek."""
    from services.smart_import import service

    async def go():
        b = await _sales_batch()
        yield_db_ops(monkeypatch)
        ok, errs = await race(*(service.commit(b["id"], SUPER) for _ in range(5)))
        assert len(ok) == 1 and len(errs) == 4
        assert all(isinstance(e, (ConflictError, ValidationError)) for e in errs), errs
        assert await sales.sales_transactions.count_documents({"deleted_at": None}) == 4
        assert await sales.audit_log.count_documents({"entity_id": b["id"], "action": "commit"}) == 1

        ok, errs = await race(*(service.rollback(b["id"], SUPER) for _ in range(5)))
        assert len(ok) == 1 and len(errs) == 4
        assert all(isinstance(e, (ConflictError, ValidationError)) for e in errs), errs
        assert ok[0]["status"] == "rolled_back"
        assert await sales.sales_transactions.count_documents({"deleted_at": None}) == 0
        assert await sales.sales_transactions.count_documents({"batch_id": b["id"]}) == 4
        assert await sales.audit_log.count_documents({"entity_id": b["id"], "action": "rollback"}) == 1
        assert (await sales.import_batches.find_one({"id": b["id"]}))["status"] == "rolled_back"
    run(go())


# ── G9: body bermodel lewat API in-process ───────────────────────────────────────────────────────────────────────

@pytest.fixture()
def api(monkeypatch):
    db = fresh_db(monkeypatch, "p3_u5_api")
    hdr = run(make_user(db, ["*"]))
    return db, hdr


def test_g9_prefs_feedback_owner_import_field_asing_422_payload_lama_diterima(api):
    """G9: payload yang dikirim frontend tetap diterima; field asing / nilai di luar pilihan → 422 (dulu `dict`:
    field asing diam-diam diabaikan, rating salah → 400 manual, channel/target hilang → 400 manual)."""
    db, hdr = api

    async def go():
        async with client() as c:
            assert (await c.put("/api/ai/agent/prefs", json={"practice": True}, headers=hdr)).status_code == 200
            r = await c.get("/api/ai/agent/prefs", headers=hdr)
            assert r.status_code == 200 and r.json()["data"]["practice"] is True
            assert (await c.put("/api/ai/agent/prefs", json={"practice": True, "admin": True},
                                headers=hdr)).status_code == 422
            assert (await c.post("/api/ai/agent/feedback", json={"run_id": "r-x", "rating": "meh"},
                                 headers=hdr)).status_code == 422
            r = await c.post("/api/owner/digest/subscriptions", json={"channel": "telegram", "target": 123456789},
                             headers=hdr)
            assert r.status_code == 200, r.text
            assert r.json()["data"]["target"] == "123456789"                  # angka chat_id → teks
            assert (await c.post("/api/owner/digest/subscriptions", json={"channel": "telegram"},
                                 headers=hdr)).status_code == 422
            assert (await c.post("/api/imports/b-tidak-ada/commit", json={"paksa": True},
                                 headers=hdr)).status_code == 422
            assert (await c.post("/api/imports/b-tidak-ada/commit", headers=hdr)).status_code == 404
            assert (await c.post("/api/ai/agent/actions/batch", json={"ids": ["a1"], "decision": "hapus"},
                                 headers=hdr)).status_code == 422
    run(go())


def test_g9_scan_anomali_days_null_tidak_500_dan_last_scan_dari_queries(api):
    """G9 + G8: `{"days": null}` dulu `int(None)` → 500; kini default 7. Kontrak: scan (produsen asli `scan_all`)
    tercatat → GET /last-scan & /summary membaca catatan yang SAMA (`_anomaly/queries._last_scan_doc`);
    /assignees memuat pengguna aktif ber-izin (`queries.list_assignees`)."""
    db, hdr = api

    async def go():
        async with client() as c:
            assert (await c.get("/api/anomalies/last-scan", headers=hdr)).json()["data"] is None
            r = await c.post("/api/anomalies/scan", json={"days": None}, headers=hdr)
            assert r.status_code == 200, r.text
            last = (await c.get("/api/anomalies/last-scan", headers=hdr)).json()["data"]
            assert last and last["last_scan_at"]
            summ = (await c.get("/api/anomalies/summary", headers=hdr)).json()["data"]
            assert summ["last_scan"]["counts"] == last["counts"]
            who = (await c.get("/api/anomalies/assignees", headers=hdr)).json()["data"]
            assert hdr["X-Test-User"] in [u["id"] for u in who]
            assert (await c.post("/api/anomalies/scan", json={"days": 7, "x": 1}, headers=hdr)).status_code == 422
    run(go())


def test_g9_webhook_telegram_token_tetap_dicek_field_provider_dibuang(api, monkeypatch):
    """G9 (webhook pihak ketiga): Update Telegram berisi field yang tidak dipakai (date, entities, edited_message…)
    tetap diterima (`extra="ignore"`), tetapi tanpa/ salah token rahasia → 403 seperti sebelumnya; update_id ulang →
    duplicate (G8: dedup kini `telegram_service.first_delivery`)."""
    from services import telegram_service
    db, _hdr = api
    secret = secrets.token_hex(16)
    monkeypatch.setenv("TELEGRAM_WEBHOOK_SECRET", secret)
    sent: list = []

    async def fake_send(chat_id, text, **_k):
        sent.append((chat_id, text))
        return True
    monkeypatch.setattr(telegram_service, "send_message", fake_send)
    upd = {"update_id": 9001, "edited_message": {"x": 1},
           "message": {"message_id": 5, "date": 1700000000, "text": "/help", "entities": [{"type": "bot_command"}],
                       "chat": {"id": 4242, "type": "private"}, "from": {"id": 4242, "is_bot": False}}}

    async def go():
        await core_db._unique_or_warn(db.telegram_webhook_updates, [("update_id", 1)], "tg_update_id_unique")
        async with client() as c:
            assert (await c.post("/api/telegram/webhook", json=upd)).status_code == 403
            assert (await c.post("/api/telegram/webhook", json=upd,
                                 headers={"X-Telegram-Bot-Api-Secret-Token": "salah"})).status_code == 403
            assert sent == [] and await db.telegram_webhook_updates.count_documents({}) == 0
            ok_hdr = {"X-Telegram-Bot-Api-Secret-Token": secret}
            r = await c.post("/api/telegram/webhook", json=upd, headers=ok_hdr)
            assert r.status_code == 200, r.text
            assert len(sent) == 1 and str(sent[0][0]) == "4242" and "/digest" in sent[0][1]   # balasan /help
            r = await c.post("/api/telegram/webhook", json=upd, headers=ok_hdr)
            assert r.json()["data"] == {"duplicate": True} and len(sent) == 1
    run(go())


# ── G8: kontrak service baru (produsen asli → konsumen) ──────────────────────────────────────────────────────────

def test_g8_prefs_pins_dan_crm_lewat_service_pemilik(api):
    """G8: preferensi latihan (ditulis `services/ai/prefs`) dibaca `agent.actions.practice_on`; grafik tersemat lewat
    `services/ai/pins`; pelanggan dari `customer_service.create_customer` muncul di /api/admin/crm/analytics/overview
    (`crm_analytics_service`)."""
    from models.customer import CustomerCreate
    from services import customer_service
    from services.ai import pins, prefs
    from services.ai.agent import actions
    db, hdr = api
    user = {"id": hdr["X-Test-User"], "permissions": ["*"], "outlet_ids": ["*"]}

    async def go():
        assert await actions.practice_on(user["id"]) is False
        await prefs.set_prefs(user, practice=True)
        assert await actions.practice_on(user["id"]) is True

        pin = await pins.create_pin(user, spec={"type": "bar", "title": "Omzet", "data": [{"x": "A", "y": 1}],
                                                "x_key": "x", "series": [{"key": "y"}]})
        assert [p["id"] for p in await pins.list_pins(user)] == [pin["id"]]
        await pins.delete_pin(user, pin["id"])
        assert await pins.list_pins(user) == []

        for i in range(2):
            await customer_service.create_customer(db, CustomerCreate(
                email=f"pelanggan{i}@contoh.com", full_name=f"Pelanggan {i}", password=f"Uji-{secrets.token_hex(8)}9"))
        async with client() as c:
            r = await c.get("/api/admin/crm/analytics/overview", headers=hdr)
        assert r.status_code == 200, r.text
        assert r.json()["data"]["total_customers"] == 2 and r.json()["data"]["new_customers_30d"] == 2
    run(go())


def test_g8_explain_variance_sesi_tidak_ada_tanpa_panggil_ai(api, monkeypatch):
    """G8: explain-variance membaca sesi opname lewat `inventory_service.get_opname` (lingkup & soft-delete) —
    sesi tak dikenal → bentuk respons lama `{error}` (non-blocking, 200) sebelum Claude dipanggil."""
    from services.ai import client as ai_client
    db, hdr = api

    async def boom(*_a, **_k):  # pragma: no cover - tidak boleh terpanggil
        raise AssertionError("Claude dipanggil")
    monkeypatch.setattr(ai_client, "ask", boom)

    async def go():
        async with client() as c:
            r = await c.post("/api/ai/opname/sesi-tidak-ada/explain-variance", json={}, headers=hdr)
        assert r.status_code == 200 and r.json()["data"] == {"error": "Sesi opname tidak ditemukan"}, r.text
    run(go())

