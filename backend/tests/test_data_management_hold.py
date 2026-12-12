"""P0-3 / S-03 / E-05 / L-49 / R4-34: Data Management — legal hold, audit semua aksi, ekspor tanpa batas + manifest/checksum,
impor memverifikasi checksum, round-trip ekspor→impor = 0 perubahan. Tanpa jaringan (mongomock)."""
import asyncio
import io
import json
import zipfile
from datetime import datetime, timezone

import mongomock_motor
import pytest
from starlette.datastructures import UploadFile

from core import collections as reg
from core import db as core_db
from core.exceptions import ForbiddenError, ValidationError

USER = {"id": "u-super", "email": "owner@contoh.com", "role_ids": [], "permissions": ["*"]}


def run(c):
    return asyncio.run(c)


@pytest.fixture()
def db(monkeypatch):
    mdb = mongomock_motor.AsyncMongoMockClient()["dmhold"]
    monkeypatch.setattr(core_db, "_db", mdb)
    return mdb


def _upload(payload, name="x.json"):
    raw = payload if isinstance(payload, bytes) else json.dumps(payload).encode()
    return UploadFile(file=io.BytesIO(raw), filename=name)


def _body(resp) -> bytes:
    with open(resp.path, "rb") as f:
        return f.read()


def _audit(db, action):
    return db.audit_log.find({"action": action, "entity_type": "data_management"}).to_list(50)


def test_registry_legal_hold_covers_money_tax_audit():
    must = ["journal_entries", "accounting_periods", "ap_ledgers", "ar_invoices", "payment_requests", "payroll_cycles",
            "salary_masters", "withholding_transactions", "efaktur_export_jobs", "cash_vouchers", "goods_receipts",
            "purchase_orders", "inventory_movements", "audit_log", "fixed_assets", "credit_notes"]
    for n in must:
        assert reg.is_legal_hold(n) and reg.legal_hold_reason(n).strip(), n
    assert reg.is_legal_hold("audit_log_archive") and reg.is_legal_hold("journal_entries_archive")
    for n in ("items", "customers", "vendors", "menu_items", "ai_sessions", "notifications"):
        assert not reg.is_legal_hold(n), n
    assert set(reg.LEGAL_HOLD) <= set(reg.COLLECTIONS)


def test_delete_legal_hold_collection_403_and_audited(db):
    from routers import data_management as dm

    async def go():
        await db.journal_entries.insert_one({"id": "je-1", "doc_no": "JE-1", "lines": []})
        await db.audit_log.insert_one({"id": "a-1", "action": "x"})
        with pytest.raises(ForbiddenError) as e:  # yang ada di DB hanya koleksi terkunci → 403 jelas
            await dm.delete_data(dm.DeleteRequest(categories=["ALL"], confirm_phrase="HAPUS SEMUA DATA"),
                                 db=db, current_user=USER)
        assert "legal hold" in str(e.value) and "journal_entries" in str(e.value)
        assert await db.journal_entries.count_documents({}) == 1 and await db.audit_log.count_documents({"id": "a-1"}) == 1
        assert len(await _audit(db, "data_delete_denied")) == 1

    run(go())


def test_delete_all_skips_locked_and_audits(db):
    from routers import data_management as dm

    async def go():
        await db.journal_entries.insert_one({"id": "je-1", "doc_no": "JE-1"})
        await db.audit_log.insert_one({"id": "a-1", "action": "x"})
        await db.ap_ledgers.insert_one({"id": "ap-1"})
        await db.journal_entries_archive.insert_one({"id": "jea-1"})
        await db.customers.insert_many([{"id": "c-1"}, {"id": "c-2"}])
        await db.items.insert_one({"id": "i-1"})
        res = await dm.delete_data(dm.DeleteRequest(categories=["ALL"], confirm_phrase="HAPUS SEMUA DATA"),
                                   db=db, current_user=USER)
        d = res["data"]
        assert d["deleted"]["customers"] == 2 and d["deleted"]["items"] == 1
        assert {"journal_entries", "ap_ledgers", "audit_log", "journal_entries_archive"} <= set(d["skipped_locked"])
        for c in ("journal_entries", "ap_ledgers", "journal_entries_archive"):
            assert await db[c].count_documents({}) == 1, c
        assert await db.customers.count_documents({}) == 0
        logs = await _audit(db, "data_delete")
        assert len(logs) == 1 and logs[0]["after"]["total_deleted"] == 3 and logs[0]["user_id"] == "u-super"

    run(go())


def test_import_legal_hold_blocked_merge_and_replace(db):
    from routers import data_management as dm

    async def go():
        await db.journal_entries.insert_many([{"id": "je-1", "v": 1}, {"id": "je-2", "v": 1}])
        for mode in ("merge", "replace"):
            with pytest.raises(ForbiddenError):
                await dm.import_data(file=_upload([{"id": "je-1", "v": 99}]), collection="journal_entries", mode=mode,
                                     db=db, current_user=USER)
        assert [d["v"] async for d in db.journal_entries.find({})] == [1, 1]
        assert len(await _audit(db, "data_import_denied")) == 2

    run(go())


def test_export_not_truncated_manifest_and_audit(db):
    """L-49/R4-34: 10.001+ baris diekspor utuh; manifest memuat total & sha256; audit mencatat hash berkas."""
    from routers import data_management as dm

    async def go():
        await db.customers.insert_many([{"id": f"c-{i}", "name": f"N{i}"} for i in range(10_250)])
        await db.journal_entries.insert_one({"id": "je-1"})
        resp = await dm.export_data(dm.ExportRequest(collections=["customers", "journal_entries"], format="json"),
                                    db=db, current_user=USER)
        raw = _body(resp)
        data = json.loads(raw)
        assert len(data["customers"]) == 10_250
        m = data["_manifest"]
        assert m["total_rows"] == 10_251 and m["collections"]["customers"]["rows"] == 10_250
        assert m["collections"]["customers"]["sha256"] == dm.records_checksum(data["customers"])
        log = (await _audit(db, "data_export"))[0]
        import hashlib
        assert log["after"]["file_sha256"] == hashlib.sha256(raw).hexdigest()
        assert log["after"]["total_rows"] == 10_251 and "journal_entries" in log["after"]["legal_hold_included"]

        z = await dm.export_data(dm.ExportRequest(collections=["customers"], format="zip_json"), db=db,
                                 current_user=USER)
        zf = zipfile.ZipFile(io.BytesIO(_body(z)))
        assert len(json.loads(zf.read("customers.json"))) == 10_250
        assert json.loads(zf.read("_manifest.json"))["total_rows"] == 10_250

        x = await dm.export_data(dm.ExportRequest(collections=["customers"], format="xlsx"), db=db, current_user=USER)
        import openpyxl
        wb = openpyxl.load_workbook(io.BytesIO(_body(x)))
        assert wb["customers"].max_row == 10_251
        assert wb["_Summary"]["B6"].value == 10_250

    run(go())


def test_round_trip_export_import_zero_changes(db):
    from routers import data_management as dm

    async def go():
        dt = datetime(2026, 12, 1, 3, 4, 5, tzinfo=timezone.utc).replace(tzinfo=None)
        await db.customers.insert_many([
            {"id": "c-1", "name": "Ani", "created_at": dt, "meta": {"seen": dt, "tag": "x"}, "pts": 5},
            {"id": "c-2", "name": "Budi", "created_at": "2026-12-02T00:00:00+00:00", "pts": 0.5}])
        before = [{k: v for k, v in d.items() if k != "_id"} async for d in db.customers.find({}).sort("id")]
        raw = _body(await dm.export_data(dm.ExportRequest(collections=["customers"], format="json"), db=db,
                                         current_user=USER))
        res = await dm.import_data(file=_upload(raw), collection="customers", mode="merge", db=db, current_user=USER)
        assert res["data"]["checksum_verified"] is True and res["data"]["imported"] == 0       # 0 perubahan
        after = [{k: v for k, v in d.items() if k != "_id"} async for d in db.customers.find({}).sort("id")]
        assert after == before                                                 # termasuk tipe datetime tetap utuh
        # replace memuat ulang dari teks (ekspor bukan backup — datetime menjadi teks) tetapi jumlah & id sama
        res = await dm.import_data(file=_upload(raw), collection="customers", mode="replace", db=db, current_user=USER)
        assert res["data"]["checksum_verified"] is True and res["data"]["imported"] == 2
        assert [d["id"] async for d in db.customers.find({}).sort("id")] == ["c-1", "c-2"]
        assert len(await _audit(db, "data_import")) == 2

    run(go())


def test_import_checksum_mismatch_rejected_without_changes(db):
    from routers import data_management as dm

    async def go():
        await db.customers.insert_many([{"id": "c-1", "name": "Ani"}, {"id": "c-2", "name": "Budi"}])
        data = json.loads(_body(await dm.export_data(dm.ExportRequest(collections=["customers"], format="json"),
                                                     db=db, current_user=USER)))
        data["customers"][0]["name"] = "Dimodifikasi"
        with pytest.raises(ValidationError):
            await dm.import_data(file=_upload(data), collection="customers", mode="replace", db=db, current_user=USER)
        data2 = json.loads(_body(await dm.export_data(dm.ExportRequest(collections=["customers"], format="json"),
                                                      db=db, current_user=USER)))
        data2["customers"].pop()                                               # berkas terpotong
        with pytest.raises(ValidationError):
            await dm.import_data(file=_upload(data2), collection="customers", mode="replace", db=db, current_user=USER)
        assert sorted([d["name"] async for d in db.customers.find({})]) == ["Ani", "Budi"]

    run(go())


def test_list_collections_marks_locked(db):
    from routers import data_management as dm

    async def go():
        res = await dm.list_collections(db=db, current_user=USER)
        fin = {c["name"]: c for c in res["data"]["categories"]["finance"]["collections"]}
        assert fin["journal_entries"]["locked"] is True and fin["journal_entries"]["locked_reason"]
        master = {c["name"]: c for c in res["data"]["categories"]["master"]["collections"]}
        assert master["items"]["locked"] is False

    run(go())
