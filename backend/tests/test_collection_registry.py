"""Penjaga registri koleksi (audit skema 11 Des 2026, akar AK1–AK3). Tanpa jaringan.

- Setiap nama koleksi di kode wajib terdaftar di core/collections.py (menangkap salah ketik & koleksi hantu yang di
  MongoDB hanya menghasilkan data kosong).
- Registri tidak boleh berisi entri basi; koleksi deprecated hanya disentuh perkakas (migrasi/seed).
- Ratchet kepemilikan: akses langsung ke koleksi domain lain hanya boleh yang sudah tercatat di
  tests/collection_access_baseline.json (utang lama). Akses baru → panggil fungsi modul pemilik. Bila utang dilunasi,
  hapus entrinya dari baseline (tes juga gagal bila baseline berisi akses yang sudah tidak ada).
- Mode ketat `get_db()` & Data Management membaca registri.
"""
import json
import os

import mongomock_motor
import pytest

from core import collections as reg
from core import db as core_db
from tests.collection_scan import BACKEND, accessors, scan

BASELINE_PATH = os.path.join(os.path.dirname(__file__), "collection_access_baseline.json")


@pytest.fixture(scope="module")
def usage():
    return scan()


def _fmt(d):
    return "\n".join(f"  {k}: {sorted(v)}" for k, v in sorted(d.items()))


def test_every_collection_in_code_is_registered(usage):
    bad = {name: accessors(u) for name, u in usage.items() if not reg.is_registered(name)}
    assert not bad, ("Koleksi dipakai di kode tapi tidak terdaftar di core/collections.py "
                     "(salah ketik/koleksi hantu? daftarkan atau perbaiki):\n" + _fmt(bad))


def test_registry_has_no_stale_entries(usage):
    stale = sorted(c.name for c in reg.COLLECTIONS.values() if c.status != "deprecated" and c.name not in usage)
    assert not stale, f"Terdaftar tapi tidak dipakai kode mana pun (hapus atau tandai deprecated): {stale}"


def test_deprecated_collections_only_touched_by_tooling(usage):
    bad = {}
    for c in reg.COLLECTIONS.values():
        if c.status == "deprecated" and c.name in usage:
            files = {f for f in accessors(usage[c.name]) if not f.startswith(reg.TOOLING_PATHS)}
            if files:
                bad[c.name] = files
    assert not bad, "Koleksi deprecated masih dipakai di luar migrasi/seed:\n" + _fmt(bad)


def test_owner_paths_exist():
    missing = sorted({o for c in reg.COLLECTIONS.values() for o in c.owners
                      if not os.path.exists(os.path.join(BACKEND, o))})
    assert not missing, f"Pemilik di registri menunjuk path yang tidak ada: {missing}"


def test_cross_domain_access_ratchet(usage):
    with open(BASELINE_PATH, encoding="utf-8") as fh:
        baseline = {k: set(v) for k, v in json.load(fh).items()}
    new, fixed = {}, {}
    for c in reg.COLLECTIONS.values():
        if c.shared or c.status != "active" or c.name not in usage:
            continue
        u = usage[c.name]
        outside = {f for f in accessors(u)
                   if not f.startswith(reg.TOOLING_PATHS) and not (c.owners and f.startswith(c.owners))
                   and not (f.startswith(reg.GENERIC_READERS) and f not in u["write"])}
        allowed = baseline.get(c.name, set())
        if outside - allowed:
            new[c.name] = outside - allowed
        if allowed - outside:
            fixed[c.name] = allowed - outside
    assert not new, ("Akses langsung BARU ke koleksi milik domain lain — panggil fungsi modul pemilik "
                     "(lihat owners di core/collections.py):\n" + _fmt(new))
    assert not fixed, ("Utang akses lintas domain sudah lunas — hapus entri ini dari "
                       "tests/collection_access_baseline.json:\n" + _fmt(fixed))


def test_strict_mode_rejects_unregistered(monkeypatch):
    mdb = mongomock_motor.AsyncMongoMockClient()["strict"]
    monkeypatch.setattr(core_db, "_db", mdb)
    monkeypatch.setattr(core_db, "STRICT_COLLECTIONS", True)
    db = core_db.get_db()
    assert db.journal_entries is not None and db["audit_log_archive"] is not None
    with pytest.raises(core_db.UnregisteredCollectionError):
        db.approval_steps  # noqa: B018 — koleksi hantu (dulu membuat jumlah persetujuan selalu 0)
    with pytest.raises(core_db.UnregisteredCollectionError):
        db["jobs"]  # noqa: B018
    monkeypatch.setattr(core_db, "STRICT_COLLECTIONS", False)  # produksi: hanya peringatan
    assert core_db.get_db().approval_steps is not None


def test_data_management_categories_come_from_registry():
    from routers import data_management as dm
    listed = [n for cat in dm.CATEGORIES.values() for n in cat["collections"]]
    assert len(listed) == len(set(listed)), "koleksi muncul di lebih dari satu kategori"
    active = {c.name for c in reg.COLLECTIONS.values() if c.status == "active"}
    assert set(listed) == active, f"kategori tidak mencakup: {sorted(active - set(listed))}"
    assert set(dm.ALL_COLLECTIONS) == active
    assert {"users", "roles", "number_series", "system_settings"} <= dm.PROTECTED
    for critical in ("ap_ledgers", "ar_invoices", "payroll_cycles", "customers", "credit_notes", "foc_entries"):
        assert critical in dm.ALL_COLLECTIONS, critical
