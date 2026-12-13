"""Tes backup & pemulihan LOSSLESS (akar AK7 audit skema) — offline, mongomock.

Dulu Admin › Data Management hanya punya backup JSON: `serialize_doc` mengubah datetime/ObjectId/Decimal128 jadi teks
dan membuang `_id`, lalu `/import/backup` menulis teks itu kembali → query tanggal setelah "pulih" diam-diam kosong.
Sekarang backup = arsip BSON bertata letak mongodump (services/backup_service.py).

Tes kontrak: data dibuat lewat produsen asli (`create_page` CMS) lalu konsumen asli (job publish terjadwal) membaca hasil
pemulihan; dokumen buatan hanya untuk tipe eksotis. Perbandingan memakai byte BSON (tipe, urutan field, `_id`).
"""
import asyncio
import io
import json
import tarfile
import uuid
from datetime import datetime, timedelta, timezone

import httpx
import pytest
from bson import Binary, Decimal128, Int64, ObjectId, Regex, decode_all, encode, json_util
from bson.binary import UuidRepresentation
from bson.codec_options import CodecOptions
from mongomock_motor import AsyncMongoMockClient

from core import db as core_db
from services import backup_service as bs

DB = "fnb_bk_test"
ENC = CodecOptions(uuid_representation=UuidRepresentation.STANDARD)


@pytest.fixture()
def mdb(monkeypatch, tmp_path):
    db = AsyncMongoMockClient()[DB]
    monkeypatch.setattr(core_db, "_db", db)
    monkeypatch.setattr(core_db, "STRICT_COLLECTIONS", True)   # koleksi tak terdaftar → error, bukan diam-diam
    monkeypatch.setenv("BACKUP_DIR", str(tmp_path / "backups"))
    return db


@pytest.fixture(scope="module")
def app():
    import server
    return server.app


def _iso(dt):
    return dt.isoformat().replace("+00:00", "Z")


def _exotic():
    return {
        "_id": ObjectId(),
        "id": "je-exotic",
        "posted_at": datetime(2026, 11, 30, 23, 59, 59, 123000, tzinfo=timezone.utc),   # aware
        "period_start": datetime(2026, 11, 1, 0, 0),                                       # naive
        "amount": Decimal128("1250000.75"),
        "big": Int64(2 ** 40),
        "small64": Int64(7),
        "i32": 42,
        "ratio": 0.125,
        "lines": [{"coa": "1101", "debit": Decimal128("10.10"), "at": datetime(2026, 11, 2, 8, 30)},
                  [1, [2, {"x": None}]]],
        "meta": {"nested": {"deep": {"none": None, "flag": True, "empty": [], "obj": {}}}},
        "blob": Binary(b"\x00\x01\x02", 0),
        "uuid4": Binary(uuid.uuid4().bytes, 4),
        "pattern": Regex("^PO-", "i"),
        "deleted_at": None,
    }


async def _docs(raw, coll):
    return [d async for d in raw[coll].find({}).sort("_id", 1)]


def _bytes(docs):
    return [encode(d, codec_options=ENC) for d in docs]


# ── round-trip ────────────────────────────────────────────────────────────────────────────────────────────────────
def test_roundtrip_preserves_types_ids_and_consumer_queries(mdb, tmp_path):
    from models.cms_in import CmsPageIn   # P3 / G9: body route = model (dulu dict)
    from routers._cms_advanced.pages import create_page
    from services._scheduler.jobs import job_cms_schedule_publish

    db = core_db.get_db()
    past = datetime.now(timezone.utc) - timedelta(minutes=5)
    archive = tmp_path / "full.tar.gz"

    async def go():
        # produsen asli: halaman CMS terjadwal (publish_at disimpan sebagai datetime)
        await create_page(payload=CmsPageIn(title="Promo", slug="promo", status="draft", publish_at=_iso(past),
                                            blocks=[{"type": "hero", "props": {"title": "Hai"}}]), user={"email": "cms@test"})
        await mdb.journal_entries.insert_one(_exotic())
        before = {c: await _docs(mdb, c) for c in ("custom_pages", "journal_entries")}
        manifest = await bs.create_backup(db, archive)

        # data rusak/berubah setelah backup
        await mdb.custom_pages.update_many({}, {"$set": {"publish_at": "kemarin", "title": "Diubah"}})
        await mdb.journal_entries.delete_many({})
        await mdb.journal_entries.insert_one({"id": "je-baru"})

        result = await bs.restore_backup(db, archive, pre_backup_dir=bs.pre_restore_dir())
        after = {c: await _docs(mdb, c) for c in ("custom_pages", "journal_entries")}
        published = await job_cms_schedule_publish()   # konsumen asli: query tanggal pada data hasil pemulihan
        return before, after, manifest, result, published

    before, after, manifest, result, published = asyncio.run(go())

    for coll in before:
        assert before[coll], coll
        assert _bytes(after[coll]) == _bytes(before[coll]), f"{coll}: isi BSON berubah setelah pemulihan"
    je = after["journal_entries"][0]
    assert type(je["_id"]) is ObjectId and je["_id"] == before["journal_entries"][0]["_id"]
    assert isinstance(je["posted_at"], datetime) and isinstance(je["period_start"], datetime)
    assert type(je["amount"]) is Decimal128 and je["amount"] == Decimal128("1250000.75")
    assert type(je["big"]) is Int64 and type(je["small64"]) is Int64 and type(je["i32"]) is int
    assert type(je["lines"][0]["debit"]) is Decimal128 and je["lines"][1] == [1, [2, {"x": None}]]
    assert je["meta"]["nested"]["deep"] == {"none": None, "flag": True, "empty": [], "obj": {}}
    assert je["uuid4"].subtype == 4 and je["deleted_at"] is None
    page = after["custom_pages"][0]
    assert isinstance(page["publish_at"], datetime) and isinstance(page["created_at"], datetime)

    assert manifest["collections"]["custom_pages"] == 1 and manifest["collections"]["journal_entries"] == 1
    assert result["restored"]["custom_pages"] == 1 and result["restored"]["journal_entries"] == 1
    assert result["errors"] == {} and result["skipped"] == []
    assert result["pre_backup"].startswith("pre-restore-")
    assert published["custom_pages"]["published"] == 1


def test_json_export_import_turns_datetime_into_text(mdb, app):
    """Dokumentasi alasan perubahan: jalur JSON (ekspor → impor) mengubah tipe & `_id` — tidak layak jadi backup."""
    from models.cms_in import CmsPageIn
    from routers._cms_advanced.pages import create_page
    from services._scheduler.jobs import job_cms_schedule_publish

    past = datetime.now(timezone.utc) - timedelta(minutes=5)

    async def go():
        headers = await _admin(mdb)
        await create_page(payload=CmsPageIn(title="Promo", slug="promo", status="draft", publish_at=_iso(past)),
                          user={"email": "cms@test"})
        original = await mdb.custom_pages.find_one({"slug": "promo"})
        async with _client(app) as c:
            r = await c.post("/api/admin/data/export", headers=headers,
                             json={"collections": ["custom_pages"], "format": "json"})
            assert r.status_code == 200, r.text
            exported = r.content
            assert "BUKAN backup" in r.json()["_meta"]["purpose"]
            r = await c.post("/api/admin/data/import", headers=headers,
                             files={"file": ("ekspor.json", exported, "application/json")},
                             data={"collection": "custom_pages", "mode": "replace"})
            assert r.status_code == 200, r.text
        reimported = await mdb.custom_pages.find_one({"slug": "promo"})
        return original, reimported, await job_cms_schedule_publish()

    original, reimported, published = asyncio.run(go())
    assert isinstance(original["publish_at"], datetime)
    assert isinstance(reimported["publish_at"], str)          # datetime → teks
    assert reimported["_id"] != original["_id"]               # _id dibuang
    assert published["custom_pages"]["published"] == 0       # query tanggal diam-diam kosong


# ── tata letak arsip ──────────────────────────────────────────────────────────────────────────────────────────────
def test_archive_layout_matches_mongodump(mdb, tmp_path):
    db = core_db.get_db()
    archive = tmp_path / "layout.tar.gz"

    async def go():
        await mdb.custom_pages.insert_many([{"id": f"p{i}", "slug": f"s{i}", "n": i} for i in range(3)])
        await mdb.custom_pages.create_index([("slug", 1)], unique=True, name="slug_1")
        await mdb.notifications_archive.insert_one({"id": "n-old", "created_at": datetime(2025, 1, 1)})
        await mdb._cache_kv.insert_one({"key": "x", "value": 1})           # cache → tidak ikut
        await mdb.petty_cash.insert_one({"id": "lama"})                     # deprecated → tidak ikut
        manifest = await bs.create_backup(db, archive)
        docs = await _docs(mdb, "custom_pages")
        return manifest, docs

    manifest, docs = asyncio.run(go())
    with tarfile.open(archive, "r:gz") as tar:
        names = tar.getnames()
        files = {m.name: tar.extractfile(m).read() for m in tar.getmembers() if m.isfile()}
        assert all(m.isfile() or m.isdir() for m in tar.getmembers())

    prefix = f"dump/{DB}/"
    assert "manifest.json" in names and not any(n.startswith("dump/") and n.endswith("manifest.json") for n in names)
    assert all(n in ("manifest.json", "dump", f"dump/{DB}") or n.startswith(prefix) for n in names)
    for coll, count in manifest["collections"].items():
        assert f"{prefix}{coll}.bson" in files and f"{prefix}{coll}.metadata.json" in files
        assert len(decode_all(files[f"{prefix}{coll}.bson"])) == count
    assert f"{prefix}notifications_archive.bson" in files
    assert f"{prefix}_cache_kv.bson" not in files and f"{prefix}petty_cash.bson" not in files

    assert _bytes(decode_all(files[f"{prefix}custom_pages.bson"])) == _bytes(docs)

    raw_meta = files[f"{prefix}custom_pages.metadata.json"].decode()
    assert '"$numberInt"' in raw_meta                      # extended JSON kanonik, seperti mongodump
    meta = json_util.loads(raw_meta)
    assert set(meta) == {"options", "indexes", "uuid", "collectionName", "type"}
    assert meta["collectionName"] == "custom_pages" and meta["type"] == "collection"
    idx = {i["name"]: i for i in meta["indexes"]}
    assert set(idx) >= {"_id_", "slug_1"} and idx["slug_1"]["unique"] is True
    assert dict(idx["slug_1"]["key"]) == {"slug": 1}

    m = json.loads(files["manifest.json"])
    assert m["format"] == bs.FORMAT and m["format_version"] == 1 and m["db_name"] == DB
    assert m["collections"]["custom_pages"] == 3 and m["total_documents"] == sum(m["collections"].values())
    datetime.fromisoformat(m["created_at"])
    assert "mongorestore --drop --dir dump/" in m["restore"]["mongorestore"]


# ── arsip buatan tangan ───────────────────────────────────────────────────────────────────────────────────────────
def _ti(name, data=b"", type_=tarfile.REGTYPE, linkname=""):
    ti = tarfile.TarInfo(name)
    ti.type = type_
    ti.linkname = linkname
    if type_ in (tarfile.REGTYPE, tarfile.AREGTYPE):
        ti.size = len(data)
    return ti


def _make_archive(path, members):
    """members: list of (TarInfo, bytes)."""
    with tarfile.open(path, "w:gz") as tar:
        for ti, data in members:
            tar.addfile(ti, io.BytesIO(data) if ti.isreg() else None)
    return path


def _bson_member(db, coll, docs):
    data = b"".join(encode(d) for d in docs)
    return (_ti(f"dump/{db}/{coll}.bson", data), data)


def test_unregistered_cache_and_deprecated_collections_are_skipped(mdb, tmp_path):
    db = core_db.get_db()
    page = {"_id": ObjectId(), "id": "p-arsip", "slug": "arsip", "publish_at": datetime(2026, 1, 1)}
    archive = _make_archive(tmp_path / "mixed.tar.gz", [
        _bson_member("lama", "custom_pages", [page]),
        _bson_member("lama", "ghost_things", [{"x": 1}]),
        _bson_member("lama", "_cache_kv", [{"k": 1}]),
        _bson_member("lama", "petty_cash", [{"id": "old"}]),
    ])

    async def go():
        await mdb.custom_pages.insert_one({"id": "sekarang"})
        res = await bs.restore_backup(db, archive, pre_backup_dir=bs.pre_restore_dir())
        return res, await mdb.list_collection_names(), await _docs(mdb, "custom_pages")

    res, colls, pages = asyncio.run(go())
    assert res["skipped"] == ["_cache_kv", "ghost_things", "petty_cash"]
    assert res["restored"] == {"custom_pages": 1} and res["source"]["db_name"] == "lama"
    assert "ghost_things" not in colls and "petty_cash" not in colls
    assert _bytes(pages) == _bytes([page])
    # backup pra-pemulihan hanya berisi koleksi yang diganti
    with tarfile.open(bs.pre_restore_dir() / res["pre_backup"], "r:gz") as tar:
        bson_files = [n for n in tar.getnames() if n.endswith(".bson")]
    assert bson_files == [f"dump/{DB}/custom_pages.bson"]


def _valid():
    return _bson_member("x", "custom_pages", [{"id": "dari-arsip"}])


BAD_ARCHIVES = {
    "absolute": [_valid(), (_ti("/etc/cron.d/evil", b"x"), b"x")],
    "dotdot": [_valid(), (_ti("dump/x/../../evil.bson", b"x"), b"x")],
    "dotdot-root": [(_ti("../dump/x/custom_pages.bson", b"x"), b"x")],
    "symlink": [_valid(), (_ti("dump/x/users.bson", type_=tarfile.SYMTYPE, linkname="/etc/passwd"), b"")],
    "hardlink": [_valid(), (_ti("dump/x/users.bson", type_=tarfile.LNKTYPE, linkname="dump/x/custom_pages.bson"), b"")],
    "chardev": [_valid(), (_ti("dump/x/dev.bson", type_=tarfile.CHRTYPE), b"")],
    "fifo": [_valid(), (_ti("dump/x/pipe.bson", type_=tarfile.FIFOTYPE), b"")],
    "unexpected-file": [_valid(), (_ti("dump/x/run.sh", b"rm -rf /"), b"rm -rf /")],
    "unexpected-root": [_valid(), (_ti("evil.py", b"x"), b"x")],
    "two-databases": [_valid(), _bson_member("y", "users", [{"id": "u"}])],
    "corrupt-bson": [_valid(), (_ti("dump/x/users.bson", b"\xff\xff\xff\x7fjunk"), b"\xff\xff\xff\x7fjunk")],
    "truncated-bson": [(_ti("dump/x/users.bson", encode({"a": 1})[:-3]), encode({"a": 1})[:-3])],
    "duplicate": [_valid(), _valid()],
    "no-dump": [(_ti("manifest.json", b"{}"), b"{}")],
}


@pytest.mark.parametrize("case", sorted(BAD_ARCHIVES))
def test_unsafe_or_invalid_archive_is_rejected_before_touching_data(mdb, tmp_path, case):
    db = core_db.get_db()
    archive = _make_archive(tmp_path / f"{case}.tar.gz", BAD_ARCHIVES[case])

    async def go():
        await mdb.custom_pages.insert_one({"id": "tetap"})
        with pytest.raises(bs.BackupFormatError):
            await bs.restore_backup(db, archive, pre_backup_dir=bs.pre_restore_dir())
        return [d["id"] async for d in mdb.custom_pages.find({})]

    assert asyncio.run(go()) == ["tetap"]
    assert bs.list_pre_restore_backups() == []          # ditolak sebelum backup pra-pemulihan / penghapusan


def test_not_a_gzip_file_is_rejected(mdb, tmp_path):
    bad = tmp_path / "bukan.tar.gz"
    bad.write_bytes(b"PK\x03\x04 ini zip, bukan tar.gz")
    with pytest.raises(bs.BackupFormatError):
        asyncio.run(bs.restore_backup(core_db.get_db(), bad, pre_backup_dir=bs.pre_restore_dir()))


# ── backup pra-pemulihan ──────────────────────────────────────────────────────────────────────────────────────────
def test_pre_restore_backup_created_and_only_newest_three_kept(mdb, tmp_path):
    db = core_db.get_db()
    archive = _make_archive(tmp_path / "small.tar.gz", [_valid()])
    pre_dir = bs.pre_restore_dir()

    async def go():
        names = []
        for i in range(4):
            await mdb.custom_pages.insert_one({"id": f"sebelum-{i}"})
            res = await bs.restore_backup(db, archive, pre_backup_dir=pre_dir)
            names.append(res["pre_backup"])
        return names, [d["id"] async for d in mdb.custom_pages.find({})]

    names, now = asyncio.run(go())
    assert now == ["dari-arsip"]
    assert len(set(names)) == 4
    on_disk = sorted(p.name for p in pre_dir.iterdir())
    assert on_disk == sorted(names[1:])                        # yang tertua dihapus, tidak ada .partial/.work
    listed = bs.list_pre_restore_backups()
    assert [x["name"] for x in listed] == names[:0:-1] and all(x["size"] > 0 for x in listed)
    # isi backup pra-pemulihan = keadaan tepat sebelum pemulihan terakhir
    with tarfile.open(pre_dir / names[-1], "r:gz") as tar:
        docs = decode_all(tar.extractfile(f"dump/{DB}/custom_pages.bson").read())
    assert [d["id"] for d in docs] == ["dari-arsip", "sebelum-3"]


def test_pre_restore_name_is_validated_strictly(mdb):
    assert bs.is_pre_restore_name("pre-restore-fnb_erp-20261212-101010-123456.tar.gz")
    for bad in ("../pre-restore-a-20261212-101010-123456.tar.gz", "pre-restore-a-20261212-101010-123456.tar.gz/..",
                "/etc/passwd", "pre-restore-../../x-20261212-101010-123456.tar.gz", "fnb-backup-x.tar.gz", ""):
        assert not bs.is_pre_restore_name(bad)
        assert bs.pre_restore_path(bad) is None
    assert bs.pre_restore_path("pre-restore-a-20261212-101010-123456.tar.gz") is None   # tidak ada


def test_backup_dir_inside_uploads_is_refused(monkeypatch):
    from core.config import settings
    monkeypatch.setenv("BACKUP_DIR", f"{settings.upload_dir}/backups")
    with pytest.raises(bs.BackupConfigError):
        bs.backup_dir()


# ── endpoint ──────────────────────────────────────────────────────────────────────────────────────────────────────
async def _admin(raw, *, super_admin=True):
    from core.security import create_access_token
    uid = "u-admin" if super_admin else "u-staff"
    await raw.users.insert_one({"id": uid, "email": f"{uid}@test", "full_name": uid, "status": "active",
                                "is_active": True, "deleted_at": None,
                                "role_ids": ["r-super"] if super_admin else []})
    if super_admin:
        await raw.roles.insert_one({"id": "r-super", "code": "SUPER_ADMIN", "permissions": ["*"]})
    return {"Authorization": f"Bearer {create_access_token(uid, {'email': f'{uid}@test'})}"}


def _client(app):
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://erp.internal", timeout=120)


def test_backup_and_restore_endpoints(mdb, app, tmp_path):
    async def go():
        headers = await _admin(mdb)
        staff = await _admin(mdb, super_admin=False)
        await mdb.journal_entries.insert_one(_exotic())
        before = await _docs(mdb, "journal_entries")
        out = {}
        async with _client(app) as c:
            r = await c.post("/api/admin/data/backup", headers=staff)
            out["staff_backup"] = r.status_code
            r = await c.post("/api/admin/data/backup", headers=headers)
            assert r.status_code == 200, r.text
            out["ctype"] = r.headers["content-type"]
            out["disposition"] = r.headers["content-disposition"]
            archive = r.content
            out["tmp_left"] = sorted(p.name for p in (bs.backup_dir() / "tmp").iterdir())

            await mdb.journal_entries.delete_many({})
            up = {"file": ("fnb-backup.tar.gz", archive, "application/gzip")}
            out["no_confirm"] = (await c.post("/api/admin/data/restore", headers=headers, files=up)).status_code
            r = await c.post("/api/admin/data/restore", headers=headers, files=up, data={"confirm": "ya"})
            out["wrong_confirm"] = (r.status_code, r.json()["errors"][0]["field"])
            out["no_file"] = (await c.post("/api/admin/data/restore", headers=headers,
                                           data={"confirm": "PULIHKAN"})).status_code
            out["wrong_ext"] = (await c.post("/api/admin/data/restore", headers=headers, data={"confirm": "PULIHKAN"},
                                             files={"file": ("x.json", b"{}", "application/json")})).status_code
            bad = _make_archive(tmp_path / "evil.tar.gz", [_valid(), (_ti("../../evil.bson", b"x"), b"x")])
            out["evil"] = (await c.post("/api/admin/data/restore", headers=headers, data={"confirm": "PULIHKAN"},
                                        files={"file": ("evil.tar.gz", bad.read_bytes(), "application/gzip")})).status_code
            out["staff_restore"] = (await c.post("/api/admin/data/restore", headers=staff, files=up,
                                                 data={"confirm": "PULIHKAN"})).status_code
            out["after_rejects"] = await mdb.journal_entries.count_documents({})

            r = await c.post("/api/admin/data/restore", headers=headers, files=up, data={"confirm": "PULIHKAN"})
            assert r.status_code == 200, r.text
            out["restore"] = r.json()
            r = await c.get("/api/admin/data/backups", headers=headers)
            out["list"] = r.json()
            name = out["restore"]["data"]["pre_backup"]
            r = await c.get(f"/api/admin/data/backups/{name}", headers=headers)
            out["download"] = (r.status_code, r.content == (bs.pre_restore_dir() / name).read_bytes())
            out["traversal"] = (await c.get("/api/admin/data/backups/..%2F..%2Fetc%2Fpasswd",
                                            headers=headers)).status_code
            out["missing"] = (await c.get("/api/admin/data/backups/pre-restore-x-20260101-000000-000000.tar.gz",
                                          headers=headers)).status_code
            out["old_route"] = (await c.post("/api/admin/data/import/backup", headers=headers,
                                             files={"file": ("b.json", b"{}", "application/json")})).status_code
        out["after"] = await _docs(mdb, "journal_entries")
        out["audit"] = sorted([a["action"] async for a in mdb.audit_log.find({"entity_type": "database"})])
        return before, out

    before, out = asyncio.run(go())
    assert out["staff_backup"] == 403 and out["staff_restore"] == 403
    assert out["ctype"] == "application/gzip"
    assert f"fnb-backup-{DB}-" in out["disposition"] and ".tar.gz" in out["disposition"]
    assert out["tmp_left"] == []                              # file sementara dihapus setelah dikirim
    assert out["no_confirm"] == 400 and out["wrong_confirm"] == (400, "confirm")
    assert out["no_file"] == 400 and out["wrong_ext"] == 400 and out["evil"] == 400
    assert out["after_rejects"] == 0                          # penolakan tidak menyentuh data
    data = out["restore"]["data"]
    assert out["restore"]["success"] is True and data["restored"]["journal_entries"] == 1
    assert _bytes(out["after"]) == _bytes(before)
    assert [x["name"] for x in out["list"]["data"]] == [data["pre_backup"]]
    assert out["download"] == (200, True)
    assert out["traversal"] in (400, 404) and out["missing"] == 404
    assert out["old_route"] in (404, 405)
    assert "restore" in out["audit"]                          # dicatat setelah pemulihan (masuk audit_log hasil pulih)


def test_old_json_full_restore_route_is_gone(app):
    paths = {getattr(r, "path", "") for r in app.routes}
    assert "/api/admin/data/import/backup" not in paths
    assert {"/api/admin/data/backup", "/api/admin/data/restore", "/api/admin/data/backups",
            "/api/admin/data/backups/{name}"} <= paths


def test_admin_data_routes_stay_out_of_ai_agent_catalog():
    from services.ai.agent import catalog
    assert "/api/admin/data/restore".startswith(catalog.EXCLUDED_PREFIXES)


def test_duplicate_ids_against_unique_index_are_reported_not_fatal(mdb, tmp_path):
    """Index unik aplikasi (mis. `id`) tetap ada saat pemulihan; dokumen bentrok dilaporkan, sisanya tetap masuk."""
    db = core_db.get_db()
    docs = [{"_id": ObjectId(), "id": "a"}, {"_id": ObjectId(), "id": "a"}, {"_id": ObjectId(), "id": "b"}]
    archive = _make_archive(tmp_path / "dup.tar.gz", [_bson_member("x", "custom_pages", docs)])

    async def go():
        await mdb.custom_pages.create_index("id", unique=True, name="id_unique")
        res = await bs.restore_backup(db, archive, pre_backup_dir=bs.pre_restore_dir())
        return res, sorted([d["id"] async for d in mdb.custom_pages.find({})])

    res, ids = asyncio.run(go())
    assert ids == ["a", "b"]
    assert res["restored"]["custom_pages"] == 2 and res["expected"]["custom_pages"] == 3
    assert "custom_pages" in res["errors"] and "1 dokumen gagal" in res["errors"]["custom_pages"]


def test_backup_download_not_double_gzipped():
    """Unduhan backup .tar.gz tidak dikompres ulang oleh GZip (CPU + Content-Length); JSON API tetap di-gzip."""
    from starlette.applications import Starlette
    from starlette.responses import PlainTextResponse
    from starlette.routing import Route
    from starlette.testclient import TestClient

    from core.middleware import SelectiveGZipMiddleware

    body = "x" * 5000
    app = Starlette(routes=[Route("/api/admin/data/backup", lambda r: PlainTextResponse(body), methods=["POST"]),
                            Route("/api/admin/data/backups/{n}", lambda r: PlainTextResponse(body)),
                            Route("/api/other", lambda r: PlainTextResponse(body))])
    app.add_middleware(SelectiveGZipMiddleware, minimum_size=1024)
    c = TestClient(app)
    h = {"Accept-Encoding": "gzip"}
    assert "content-encoding" not in c.post("/api/admin/data/backup", headers=h).headers
    r = c.get("/api/admin/data/backups/a.tar.gz", headers=h)
    assert "content-encoding" not in r.headers and r.headers["content-length"] == "5000"
    assert c.get("/api/other", headers=h).headers["content-encoding"] == "gzip"
