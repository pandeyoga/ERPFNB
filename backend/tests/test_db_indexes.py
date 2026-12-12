"""Index integritas (audit skema P3, akar AK2: MongoDB tidak menolak data kembar — find_one diam-diam memilih satu).

- Setiap koleksi aktif di registri punya index unik `id` (dokumen ber-id string), kecuali pengecualian beralasan.
- Dokumen bernomor seri punya index unik `doc_no`; kategori & wilayah punya `code` unik (R4).
- Index yang gagal dibuat (data lama kembar) dicatat, startup tidak berhenti; TTL mati `log_entries.ts_dt` dibuang (B6).
- Produsen asli tetap jalan dengan index terpasang: versi resep (menyalin id resep) & Impor Cerdas kategori.
Offline (mongomock).
"""
import asyncio

import pytest
from mongomock_motor import AsyncMongoMockClient

from core import collections as registry
from core import db as core_db

SUPER = {"id": "u-super", "email": "s@x", "full_name": "Super", "role_ids": ["r-super"], "permissions": ["*"],
         "outlet_ids": ["*"]}


def run(c):
    return asyncio.run(c)


@pytest.fixture()
def mdb(monkeypatch):
    db = AsyncMongoMockClient()["t_db_indexes"]
    monkeypatch.setattr(core_db, "_db", db)
    return db


def _keyed(info: dict, field: str) -> list[dict]:
    return [v for v in info.values() if list(v.get("key", [])) == [(field, 1)]]


def test_exceptions_reference_registered_collections():
    for name in list(core_db._ID_NOT_UNIQUE) + list(core_db._DOC_NO_UNIQUE):
        assert registry.get(name) and registry.get(name).status == "active", name
    assert all(reason.strip() for reason in core_db._ID_NOT_UNIQUE.values())


def test_identity_indexes_on_every_active_collection(mdb):
    run(core_db.ensure_indexes())
    assert core_db.INDEX_FAILURES == []
    for name in sorted(registry.active_names()):
        if registry.get(name).status != "active":
            continue
        info = run(mdb[name].index_information())
        ids = _keyed(info, "id")
        if name in core_db._ID_NOT_UNIQUE:
            assert not any(i.get("unique") for i in ids), name
            continue
        assert ids and ids[0].get("unique"), f"{name}: index unik id tidak ada"
        if name in core_db._DOC_NO_UNIQUE:
            dn = _keyed(info, "doc_no")
            assert dn and dn[0].get("unique") and dn[0]["partialFilterExpression"] == {"doc_no": {"$type": "string"}}, name
    po = run(mdb.purchase_orders.index_information())
    assert po["id_unique"]["partialFilterExpression"] == {"id": {"$type": "string"}}
    users = run(mdb.users.index_information())  # index id lama dipertahankan, tidak digandakan
    assert len(_keyed(users, "id")) == 1
    for col in ("categories", "regions"):
        code = _keyed(run(mdb[col].index_information()), "code")
        assert code and code[0]["unique"], col


def test_dead_ttl_and_stale_indexes_dropped(mdb):
    async def go():
        await mdb.log_entries.create_index("ts_dt", expireAfterSeconds=60)
        await mdb.journal_entries.create_index([("source_type", 1), ("source_id", 1)])
        await core_db.ensure_indexes()
        return await mdb.log_entries.index_information(), await mdb.journal_entries.index_information()
    logs, je = run(go())
    assert not any("ts_dt" in str(v["key"]) for v in logs.values())
    assert "source_type_1_source_id_1" not in je and "je_source_unique_partial" in je


def test_legacy_duplicates_are_reported_not_fatal(mdb):
    async def go():
        await mdb.purchase_orders.insert_many([{"id": "po-1", "doc_no": "PO-1"}, {"id": "po-1", "doc_no": "PO-2"}])
        await mdb.journal_entries.insert_many([{"id": "je-1", "doc_no": "JE-1"}, {"id": "je-2", "doc_no": "JE-1"}])
        await core_db.ensure_indexes()  # tidak boleh melempar
        return await mdb.goods_receipts.index_information()
    gr = run(go())
    failed = {(f["collection"], f["index"]) for f in core_db.INDEX_FAILURES}
    assert ("purchase_orders", "id_unique") in failed and ("journal_entries", "doc_no_unique") in failed
    assert "id_unique" in gr  # index lain tetap dibuat


def test_duplicate_id_rejected_once_indexed(mdb):
    from pymongo.errors import DuplicateKeyError

    async def go():
        await core_db.ensure_indexes()
        await mdb.goods_receipts.insert_one({"id": "gr-1", "doc_no": "GR-1"})
        with pytest.raises(DuplicateKeyError):
            await mdb.goods_receipts.insert_one({"id": "gr-1", "doc_no": "GR-2"})
        with pytest.raises(DuplicateKeyError):
            await mdb.goods_receipts.insert_one({"id": "gr-2", "doc_no": "GR-1"})
        await mdb.goods_receipts.insert_one({"note": "tanpa id/doc_no tidak terkena index parsial"})
        await mdb.goods_receipts.insert_one({"note": "dua kali"})
    run(go())


def test_recipe_versions_keep_working_with_indexes(mdb):
    """Produsen asli: save_recipe mengarsipkan versi lama dengan menyalin dokumen resep (id resep ikut)."""
    from services.menu_recipe_service import save_recipe

    async def go():
        await core_db.ensure_indexes()
        await mdb.menu_items.insert_one({"id": "m1", "name": "Nasi Goreng", "price": 30000, "deleted_at": None})
        await mdb.items.insert_one({"id": "i1", "code": "I-1", "name": "Beras", "unit_default": "kg", "deleted_at": None})
        for qty in (0.1, 0.12, 0.15):
            await save_recipe("m1", {"lines": [{"item_id": "i1", "qty": qty, "unit": "kg"}], "yield_qty": 1}, user=SUPER)
        return await mdb.recipe_versions.count_documents({}), await mdb.recipes.find_one({"menu_item_id": "m1"})
    n, cur = run(go())
    assert n == 2 and cur["version"] == 3


def test_smart_import_category_codes_stay_unique(mdb, monkeypatch, tmp_path):
    """Produsen asli: Impor Cerdas membuat kategori dari nama; nama panjang berbeda yang terpotong ke kode sama tidak
    boleh bentrok dengan index unik code (dulu: kode kembar diam-diam / setelah index: commit gagal)."""
    monkeypatch.setenv("UPLOAD_DIR", str(tmp_path))
    monkeypatch.setenv("STORAGE_BACKEND", "local")
    from core import runtime_config
    runtime_config.invalidate()
    from services import upload_service
    from services.smart_import import service

    async def go():
        await core_db.ensure_indexes()
        await mdb.roles.insert_one({"id": "r-super", "permissions": ["*"]})
        await mdb.users.insert_one({**SUPER, "status": "active", "deleted_at": None})
        await mdb.categories.insert_one({"id": "cat1", "code": "BAHAN-BAKU-DAPUR-UTA", "name": "Bahan Baku Dapur Utama",
                                         "deleted_at": None})
        csv = ("Nama Barang;Satuan;Kategori\n"
               "Bawang Merah;kg;Bahan Baku Dapur Utama Pusat\n"
               "Bawang Bombay;kg;Bahan Baku Dapur Utama Cabang\n"
               "Garam;kg;Bahan Baku Dapur Utama\n")
        att = await upload_service.save_upload(file_bytes=csv.encode(), filename="barang.csv", content_type="text/csv",
                                               user=SUPER, category="import")
        b = await service.create_batch(SUPER, attachment_id=att["id"], target="items", use_ai=False)
        await service.commit(b["id"], SUPER)
        cats = [c async for c in mdb.categories.find({"deleted_at": None}, {"_id": 0})]
        items = {i["name"]: i async for i in mdb.items.find({}, {"_id": 0})}
        return cats, items
    cats, items = run(go())
    codes = [c["code"] for c in cats]
    assert len(codes) == len(set(codes)) == 3
    by_id = {c["id"]: c["name"] for c in cats}
    assert by_id[items["Bawang Merah"]["category_id"]] == "Bahan Baku Dapur Utama Pusat"
    assert by_id[items["Bawang Bombay"]["category_id"]] == "Bahan Baku Dapur Utama Cabang"
    assert items["Garam"]["category_id"] == "cat1"


def test_retention_age_fields_indexed(mdb):
    """Job data_retention memfilter field umur tiap kebijakan; riwayat job ditulis `ran_at`, bukan started_at."""
    async def go():
        await mdb.scheduler_runs.create_index([("started_at", -1)])
        await core_db.ensure_indexes()
        return {n: await mdb[n].index_information() for n in registry.RETENTION}
    infos = run(go())
    for name, pol in registry.RETENTION.items():
        assert any(list(v["key"])[0][0] == pol.age_field for v in infos[name].values()), f"{name}.{pol.age_field}"
    runs = infos["scheduler_runs"]
    assert "started_at_-1" not in runs and "job_id_1_ran_at_-1" in runs
