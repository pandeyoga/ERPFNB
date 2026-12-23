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


def _importable_money() -> list[str]:
    from services._money.spec import MONEY_SPEC
    return sorted(c for c in MONEY_SPEC if not reg.is_legal_hold(c))


def _money_docs(coll: str) -> list[dict]:
    """Dua dokumen bentuk tersimpan: semua nominal terisi, dan semua nominal kosong (zero_default = 0, lainnya null)."""
    from core.money import dual
    from services._money.spec import MONEY_SPEC, mark
    spec = MONEY_SPEC[coll]

    def rows(fs, arr, filled):
        return [{"nama": "baris", **{k: v for f in fs for k, v in (
            dual(f, 12_345) if filled else dual(f, 0) if f"{arr}.{f}" in spec.zero_default else {f: None}).items()}}]

    docs = []
    for filled in (True, False):
        d = {"id": f"{coll}-{'isi' if filled else 'kosong'}", "catatan": "lama", **mark(coll)}
        for n, f in enumerate(spec.scalars):
            d.update(dual(f, 1_000_050 + n) if filled else dual(f, 0) if f in spec.zero_default else {f: None})
        for arr, fs in spec.arrays.items():
            assert "." not in arr, "larik bersarang: perluas pembuat data tes ini"
            d[arr] = rows(fs, arr, filled)
        docs.append(d)
    return docs


@pytest.mark.parametrize("coll", _importable_money())
def test_export_edit_import_merge_every_importable_money_collection(db, coll):
    """Ekspor → ubah satu field non-uang → impor merge lewat router, untuk SETIAP koleksi sen yang boleh diimpor. Dulu
    nominal null (mis. `approved_amount` permintaan yang belum disetujui) masuk `$set` tanpa `_sen` → penjaga cermin
    menolak: 500 `MONEY_MIRROR_VIOLATION`. Sekarang `_sen: None` berpasangan; nominal lain & tanda versi tetap."""
    from core.money import sen_field
    from routers import data_management as dm
    from services._money.migrate import mirror_report
    from services._money.spec import MONEY_SPEC
    spec = MONEY_SPEC[coll]

    async def imp(records):
        res = await dm.import_data(file=_upload(records), collection=coll, mode="merge", db=core_db.get_db(),
                                   current_user=USER)
        return res["data"]["imported"]

    async def go():
        before = {d["id"]: d for d in _money_docs(coll)}
        await db[coll].insert_many([dict(d) for d in before.values()])
        resp = await dm.export_data(dm.ExportRequest(collections=[coll], format="json"), db=core_db.get_db(),
                                    current_user=USER)
        records = json.loads(_body(resp))[coll]
        assert await imp(records) == 0                                    # round-trip tanpa ubahan = 0 perubahan
        for r in records:
            r["catatan"] = "diperbaiki"
        assert await imp(records) == 2
        for d in await db[coll].find({}, {"_id": 0}).to_list(None):
            old = before[d["id"]]
            assert d["catatan"] == "diperbaiki" and all(d[k] == v for k, v in old.items() if k != "catatan"), d
            for f in spec.scalars:
                if f not in spec.zero_default and d["id"].endswith("kosong"):
                    assert d[f] is None and sen_field(f) in d and d[sen_field(f)] is None, f
        assert not (await mirror_report())[coll]

        # nominal yang tadinya terisi dikosongkan lewat impor: sen lama tidak tertinggal (hidrasi tidak memunculkannya)
        opt = [f for f in spec.scalars if f not in spec.zero_default]
        if opt:
            assert await imp([{"id": f"{coll}-isi", opt[0]: None}]) == 1
            got = await core_db.get_db()[coll].find_one({"id": f"{coll}-isi"})
            assert got[opt[0]] is None and got[sen_field(opt[0])] is None
            assert not (await mirror_report())[coll]

    run(go())


def test_import_merge_pending_budget_increase_request_from_real_producer(db):
    """Permintaan kenaikan budget `pending` dari produsen asli (nominal disetujui & PR terkait masih null): perbaiki
    alasannya lewat ekspor → impor merge."""
    from routers import data_management as dm
    from services._outlet_budget import increase

    async def go():
        await db.outlet_budgets.insert_one({"id": "b1", "outlet_id": "o1", "deleted_at": None, "budget_mode": "per_bucket"})
        req = await increase.create_increase_request({"budget_id": "b1", "outlet_id": "o1", "bucket": "kdo",
                                                      "requested_amount": 1_000.5, "reason": "salah ketik"}, user={"id": "u1"})
        resp = await dm.export_data(dm.ExportRequest(collections=["budget_increase_requests"], format="json"),
                                    db=core_db.get_db(), current_user=USER)
        rec = json.loads(_body(resp))["budget_increase_requests"][0]
        res = await dm.import_data(file=_upload([{**rec, "reason": "acara besar"}]), collection="budget_increase_requests",
                                   mode="merge", db=core_db.get_db(), current_user=USER)
        assert res["data"]["imported"] == 1
        got = await db.budget_increase_requests.find_one({"id": req["id"]})
        assert (got["reason"], got["requested_amount_sen"], got["approved_amount"]) == ("acara besar", 100_050, None)

    run(go())
