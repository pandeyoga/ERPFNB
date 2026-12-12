"""Penjaga `scripts/audit_impact.py` — skrip ukur-dampak audit data (12 Des 2026) yang dijalankan pemilik di produksi.

Skrip itu menyentuh MongoDB produksi, jadi jaminannya dikunci tes: sumber tanpa metode tulis, pipeline tanpa `$out`/
`$merge`/operator asing, field pribadi tidak boleh keluar lewat akumulator/proyeksi, dan pembungkus koleksi tidak
punya API tulis. Validasi kueri terhadap data (butuh shim operator) ada di `scripts/audit_data/kueri_produksi/`.
"""
from __future__ import annotations

import importlib.util
import os

import mongomock
import pytest

PATH = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "scripts", "audit_impact.py")


@pytest.fixture(scope="module")
def ai():
    spec = importlib.util.spec_from_file_location("audit_impact_under_test", PATH)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_source_has_no_write_methods(ai):
    assert ai.selfcheck_source(PATH) == []


def test_selfcheck_catches_a_planted_write(ai, tmp_path):
    bad = tmp_path / "bad.py"
    bad.write_text("def f(db):\n    db.journal_entries.update_one({}, {})\n", encoding="utf-8")
    assert ai.selfcheck_source(str(bad))


@pytest.mark.parametrize("pipeline", [
    [{"$out": "salinan"}],
    [{"$match": {}}, {"$merge": {"into": "salinan"}}],
    [{"$match": {"$where": "true"}}],
    [{"$group": {"_id": None, "x": {"$push": "$email"}}}],
    [{"$group": {"_id": None, "x": {"$addToSet": "$customer_phone"}}}],
    [{"$project": {"nik": 1}}],
    [{"$group": {"_id": "$phone", "n": {"$sum": 1}}}, {"$sort": {"n": -1}}],
    [],
])
def test_pipeline_guard_rejects(ai, pipeline):
    with pytest.raises(ai.ReadOnlyError):
        ai.check_pipeline(pipeline)


def test_pipeline_guard_allows_counting_pii_groups(ai):
    ai.check_pipeline([{"$group": {"_id": "$phone", "n": {"$sum": 1}}}, {"$match": {"n": {"$gt": 1}}}, {"$count": "dup"}])


def test_filter_guard_rejects_unknown_operator(ai):
    with pytest.raises(ai.ReadOnlyError):
        ai.check_filter({"$where": "this.amount > 0"})


def test_readonly_wrappers_have_no_write_api(ai):
    ro_db = ai.ReadOnlyDB(mongomock.MongoClient().audit_impact_guard)
    ro = ro_db["journal_entries"]
    for name in (*ai.WRITE_METHOD_NAMES, *ai.GENERIC_WRITE_NAMES):
        assert not hasattr(ro, name), name
        assert not hasattr(ro_db, name), name
    with pytest.raises(ai.ReadOnlyError):
        ro_db.setting("JWT_SECRET", max_time_ms=1000)


def test_query_registry_is_well_formed(ai):
    assert len(ai.QUERIES) >= 80
    for qid, q in ai.QUERIES.items():
        assert q.id == qid and q.judul and callable(q.fn), qid
        assert q.biaya, qid
