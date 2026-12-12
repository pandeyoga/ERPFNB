"""Diagnosa skema baca-saja (scripts/schema_diagnose.py; audit skema 11 Des 2026 §1A "Celah metode", tahap P0).

Tanpa jaringan (mongomock): tipe campur & field ganda terdeteksi, referensi yatim terhitung (penanda `system*` boleh
tampil, nilai lain tidak), laporan markdown/JSON TIDAK memuat nilai dokumen (email, telepon, nama, nominal, id), DB
tidak berubah, dan perintah yang tidak didukung mongomock ($indexStats, collStats) menjadi "n/a" alih-alih error.
"""
import datetime as dt
import json
import types
from collections import Counter

import mongomock
import pytest

from scripts import schema_diagnose as sd

EMAIL = "budi.santoso@contoh.co.id"
PHONE = "+62 812-3456-7890"
NAME = "Budi Santoso"
AMOUNT = 987654.32
SECRET_VALUES = (EMAIL, PHONE, NAME, "987654", "1.250.000", "Toko Pusat Kemang", "o-404-hilang", "inv-0001",
                 "u-owner-1", "Jl. Kenanga")


def _seed(d):
    d.outlets.insert_many([
        {"id": "o-1", "name": "Toko Pusat Kemang", "address": "Jl. Kenanga 1", "active": True, "deleted_at": None},
        {"id": "o-2", "name": "Toko Tutup", "active": False, "deleted_at": "2026-11-01T00:00:00+00:00"},
    ])
    d.outlets.create_index("id", unique=True)
    d.users.insert_many([
        {"id": "u-owner-1", "email": EMAIL, "phone": PHONE, "full_name": NAME, "active": True, "is_active": True,
         "role_ids": ["r-1", "r-hilang"], "outlet_ids": ["*"],
         "prefs": {EMAIL: {"theme": "dark"}, "2026-12": 1}},           # kunci berupa data → <key>
        {"id": "u-2", "email": "kasir@contoh.co.id", "active": True},
    ])
    d.roles.insert_one({"id": "r-1", "code": "OWNER"})
    d.ar_invoices.insert_many([
        {"id": "inv-0001", "outlet_id": "o-1", "customer_name": NAME, "grand_total": AMOUNT,
         "created_at": "2026-12-01T01:02:03+00:00", "created_by": "u-owner-1"},
        {"id": "inv-0002", "outlet_id": "o-404-hilang", "grand_total": "1.250.000",
         "created_at": dt.datetime(2026, 12, 2, 3, 4, 5), "created_by": EMAIL},
        {"id": "inv-0003", "outlet_id": "o-2", "grand_total": 125000, "created_at": "2026-12-03T00:00:00+00:00",
         "created_by": "system-seed"},
    ])
    d.ar_invoices.create_index("received_at")                         # index pada field yang tidak ada (B5)
    d.fixed_assets.insert_one({"id": "fa-1", "acquisition_value": 1_000_000, "purchase_cost": 1_000_000})
    d.foc_logs.insert_one({"id": "foc-1"})                            # koleksi hantu (B9)


@pytest.fixture()
def db():
    d = mongomock.MongoClient()["diag"]
    _seed(d)
    return d


def _state(d):
    return {n: (sorted(map(repr, d[n].find({}))), sorted(d[n].index_information()))
            for n in sorted(d.list_collection_names())}


def _registry():
    Coll = types.SimpleNamespace
    colls = {
        "outlets": Coll(name="outlets", domain="master", backup="master", status="active"),
        "users": Coll(name="users", domain="system", backup="system", status="active"),
        "roles": Coll(name="roles", domain="system", backup="system", status="active"),
        "fixed_assets": Coll(name="fixed_assets", domain="finance", backup="finance", status="active"),
        "credit_notes": Coll(name="credit_notes", domain="finance", backup="finance", status="active"),
        "kdo_bdo_orders": Coll(name="kdo_bdo_orders", domain="sales", backup="sales", status="deprecated"),
    }
    active = {n for n, c in colls.items() if c.status == "active"}
    mod = types.SimpleNamespace(COLLECTIONS=colls, active_names=lambda: active, is_registered=lambda n: n in colls)
    return sd.Registry.from_module(mod)


def _report(d, **kw):
    kw.setdefault("registry", _registry())
    return sd.collect(d, sample=100, **kw)


def _flag(report, coll, field):
    return next((x for x in report["flags"]["mixed_types"] if x["collection"] == coll and x["field"] == field), None)


def _rel(report, coll, field):
    return next(x for x in report["orphans"] if x["collection"] == coll and x["field"] == field)


def test_profile_detects_mixed_types_and_duplicates(db):
    r = _report(db)
    ts = _flag(r, "ar_invoices", "created_at")
    assert ts and ts["kind"] == "date_string_vs_bson_date" and ts["types"] == {"string": 2, "date": 1}
    money = _flag(r, "ar_invoices", "grand_total")
    assert money and money["kind"] == "money_string_vs_number" and money["numeric_like_strings"] == 1
    assert set(money["types"]) == {"double", "string", "int"}
    pairs = {(x["collection"], x["a"], x["b"]): x for x in r["flags"]["duplicate_concepts"]}
    assert pairs[("users", "active", "is_active")]["both"] == 1
    assert pairs[("fixed_assets", "acquisition_value", "purchase_cost")]["both"] == 1
    # kunci peta yang berupa data tidak menjadi nama field
    paths = r["fields"]["users"]["fields"]
    assert "prefs.<key>" in paths and not any(EMAIL in p or "2026-12" in p for p in paths)


def test_orphan_counts_and_sentinels(db):
    r = _report(db)
    out = _rel(r, "ar_invoices", "outlet_id")
    assert (out["target"], out["refs"], out["orphans"], out["soft_deleted_target"]) == ("outlets", 3, 1, 1)
    assert out["orphan_shapes"] == {"slug_or_code": 1} and out["sentinels"] == {}
    by = _rel(r, "ar_invoices", "created_by")
    assert by["target"] == "users" and by["orphans"] == 2
    assert by["orphan_shapes"] == {"email_like": 1, "slug_or_code": 1}
    assert by["sentinels"] == {"system-seed": 1}                       # penanda sistem boleh tampil
    roles = _rel(r, "users", "role_ids")
    assert roles["orphans"] == 1
    assert _rel(r, "users", "outlet_ids")["wildcard"] == 1            # "*" bukan yatim


def test_report_contains_no_document_values(db):
    r = _report(db)
    md = sd.render_markdown(r)
    js = json.dumps(r, default=str, ensure_ascii=False)
    for secret in SECRET_VALUES:
        assert secret not in md, secret
        assert secret not in js, secret
    assert "system-seed" in md                                        # satu-satunya nilai yang diizinkan


def test_read_only_and_degrades_without_server_commands(db):
    before = _state(db)
    r = _report(db)
    assert _state(db) == before                                       # tidak ada yang ditulis
    # mongomock tidak punya $indexStats / collStats / $type → n/a, bukan error
    assert r["meta"]["index_stats_available"] is False
    assert r["collections"]["ar_invoices"]["storage_bytes"] is None
    assert r["timestamps"]["ar_invoices"]["source"] == "sample"
    assert r["timestamps"]["ar_invoices"]["created_at"] == {"string": 2, "date": 1}
    md = sd.render_markdown(r)
    assert "n/a" in md and "# Diagnosa skema data (baca-saja)" in md
    absent = r["index_findings"]["index_on_absent_field"]
    assert {"collection": "ar_invoices", "index": "received_at_1", "field": "received_at", "sampled": 3} in absent

    with pytest.raises(sd.ReadOnlyError):
        sd.check_pipeline([{"$match": {}}, {"$out": "x"}])
    with pytest.raises(sd.ReadOnlyError):
        sd.ReadOnlyDB(db)["ar_invoices"].aggregate([{"$merge": {"into": "x"}}], max_time_ms=1000)
    with pytest.raises(sd.ReadOnlyError):
        sd.ReadOnlyDB(db).command("dropDatabase")
    rc = sd.ReadOnlyDB(db)["ar_invoices"]
    for write in ("insert_one", "update_one", "delete_many", "drop", "create_index", "replace_one", "bulk_write"):
        assert not hasattr(rc, write)


def test_registry_check_and_legacy(db):
    r = _report(db)
    rc = r["registry_check"]
    assert rc["available"] is True
    assert "ar_invoices" in rc["unregistered_in_db"] and "foc_logs" in rc["unregistered_in_db"]
    assert "credit_notes" in rc["active_missing_in_db"]
    legacy = {x["name"]: x for x in r["legacy"]}
    assert legacy["foc_logs"]["exists"] and legacy["foc_logs"]["count"] == 1
    assert not legacy["approval_steps"]["exists"]
    assert "kdo_bdo_orders" in legacy                                 # status deprecated dari registri ikut
    md = sd.render_markdown(r)
    assert "**TIDAK TERDAFTAR**" in md


def test_registry_missing_falls_back(db):
    r = _report(db, registry=sd.Registry.empty("ModuleNotFoundError"))
    assert r["registry_check"] == {"available": False}
    assert "tidak tersedia" in sd.render_markdown(r)
    assert isinstance(sd.load_registry(), sd.Registry)               # tidak pernah melempar


def test_cli_writes_json_and_markdown(db, tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(sd, "_connect", lambda url, name: db)
    out = tmp_path / "diag.json"
    assert sd.main(["--sample", "50", "--out", str(out), "--mongo-url", "mongodb://x", "--db", "diag"]) == 0
    md = capsys.readouterr().out
    data = json.loads(out.read_text())
    assert md.startswith("# Diagnosa skema data") and data["meta"]["sample"] == 50
    assert data["meta"]["settings_source"] == "cli"
    assert EMAIL not in md and EMAIL not in out.read_text()
    assert sd.main(["--out", "-", "--mongo-url", "mongodb://x", "--db", "diag", "--only", "users"]) == 0
    only = json.loads(capsys.readouterr().out)
    assert list(only["collections"]) == ["users"]


def test_real_server_stats_paths(db, monkeypatch):
    """Jalur MongoDB asli ($collStats, $indexStats, $type) dengan balasan tiruan — mongomock tidak mendukungnya."""
    since = dt.datetime(2026, 12, 1, 8, 0)
    original = sd.ReadOnlyCollection.aggregate

    def fake(self, pipeline, *, max_time_ms):
        stage = next(iter(pipeline[0]))
        if stage == "$collStats":
            return [{"storageStats": {"size": 1000, "storageSize": 4096, "totalIndexSize": 8192, "avgObjSize": 200,
                                      "nindexes": 2}}]
        if stage == "$indexStats":
            return [{"name": i["name"], "accesses": {"ops": 7 if i["name"] == "_id_" else 0, "since": since}}
                    for i in self.list_indexes()]
        if stage == "$project":                                   # pipeline timestamp $type
            rows = Counter()
            for d in self._c.find({}):
                rows[tuple(sd.bson_type(d[f]) if f in d else "missing" for f in ("created_at", "updated_at"))] += 1
            return [{"_id": {"c": c, "u": u}, "n": n} for (c, u), n in rows.items()]
        return original(self, pipeline, max_time_ms=max_time_ms)

    monkeypatch.setattr(sd.ReadOnlyCollection, "aggregate", fake)
    r = _report(db)
    assert r["meta"]["index_stats_available"] and r["meta"]["index_stats_since"] == ["2026-12-01T08:00Z"] * 2
    assert r["collections"]["ar_invoices"]["storage_bytes"] == 4096
    never = {(x["collection"], x["index"]): x["keep_reason"] for x in r["index_findings"]["never_used"]}
    assert never[("ar_invoices", "received_at_1")] is None and never[("outlets", "id_1")] == "unique"
    ts = r["timestamps"]["ar_invoices"]
    assert ts["source"] == "full" and ts["created_at"] == {"string": 2, "date": 1}
    assert ts["updated_at"] == {"missing": 3}
    md = sd.render_markdown(r)
    assert "kandidat hapus" in md and "Lampiran — pemakaian per index" in md and "4.0 KB" in md
    for secret in SECRET_VALUES:
        assert secret not in md


def test_duplicate_keys_counted_without_values(db):
    """Kunci identitas kembar (id/doc_no/code) menghalangi index unik core/db.py — dilaporkan sebagai angka saja."""
    db.credit_notes.insert_many([
        {"id": "cn-dup-1", "doc_no": "CN-2612-0001"}, {"id": "cn-dup-1", "doc_no": "CN-2612-0002"},
        {"id": "cn-2", "doc_no": "CN-2612-0002"}, {"id": "cn-3", "doc_no": "CN-2612-0003"},
    ])
    before = _state(db)
    r = _report(db)
    assert _state(db) == before
    assert r["duplicate_keys"]["credit_notes"] == {"id": {"groups": 1, "docs": 2}, "doc_no": {"groups": 1, "docs": 2}}
    assert "outlets" not in r["duplicate_keys"]
    md = sd.render_markdown(r)
    assert "Kunci kembar" in md and "| `credit_notes` | `id` | 1 | 2 |" in md
    for v in ("cn-dup-1", "CN-2612-0002"):
        assert v not in md and v not in json.dumps(r, default=str)
