"""Gerbang ratchet audit data (T2): metrik statis G1..G4 tidak boleh NAIK dibanding backend/tests/audit_gates_baseline.json.

Skrip: scripts/audit_data/gates.py (`--list G1` untuk daftar situs, `--update-baseline` setelah angka TURUN).
Offline, deterministik, beberapa detik.
"""
import importlib.util
import os
import textwrap

import pytest

_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "scripts", "audit_data", "gates.py")


@pytest.fixture(scope="module")
def gates():
    spec = importlib.util.spec_from_file_location("audit_gates", _PATH)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


@pytest.fixture(scope="module")
def hasil(gates):
    return gates.compute()


@pytest.mark.parametrize("gate", ["G1", "G2", "G3", "G4"])
def test_gerbang_tidak_naik(gates, hasil, gate):
    base = gates.load_baseline()
    n, b = len(hasil[gate]), base[gate]
    assert n <= b, (
        f"{gate} ({gates.GATES[gate][0]}) NAIK {b} -> {n}. Perbaiki pelanggaran baru: "
        f"`python3 scripts/audit_data/gates.py --list {gate}` (jangan menaikkan baseline tanpa keputusan tertulis).")


@pytest.mark.parametrize("gate", ["G1", "G2", "G3", "G4"])
def test_baseline_tidak_basi(gates, hasil, gate):
    """Bila angka turun, baseline harus ikut diturunkan supaya perbaikan terkunci (ratchet)."""
    base = gates.load_baseline()
    assert len(hasil[gate]) >= base[gate], (
        f"{gate} turun {base[gate]} -> {len(hasil[gate])}: jalankan `python3 scripts/audit_data/gates.py "
        "--update-baseline` dan commit backend/tests/audit_gates_baseline.json.")


def test_compare_mendeteksi_kenaikan(gates):
    res = {k: ["x"] * 3 for k in gates.GATES}
    naik, turun = gates.compare(res, {"G1": 2, "G2": 3, "G3": 4, "G4": 3})
    assert len(naik) == 1 and naik[0].startswith("G1") and len(turun) == 1 and turun[0].startswith("G3")


def test_pemindai_mendeteksi_pola(gates, tmp_path, monkeypatch):
    """Pemindai benar-benar menangkap pola yang dilarang (cegah gerbang 'hijau' karena pemindai rusak)."""
    (tmp_path / "services").mkdir()
    (tmp_path / "routers").mkdir()
    (tmp_path / "services" / "a.py").write_text(textwrap.dedent('''
        async def f(db, je):
            await db.pos.update_one({"id": 1}, {"$set": {"status": "approved"}})            # G1
            await db.pos.update_one({"id": 1, "status": "draft"}, {"$set": {"status": "x"}})  # CAS: bukan pelanggaran
            try:
                await journal_service._post_journal(je)
            except Exception:                                                                # G2
                pass
            try:
                await journal_service._post_journal(je)
            except Exception:
                raise
            return {"code": "1101"}                                                          # G4
    '''))
    (tmp_path / "routers" / "r.py").write_text(textwrap.dedent('''
        from fastapi import APIRouter, Depends
        router = APIRouter()
        @router.get("/x/{id}")
        async def a(id: str, user=Depends(current_user)): ...                                # G3
        @router.get("/y/{id}")
        async def b(id: str, user=Depends(require_perm("a.b"))): ...
    '''))
    monkeypatch.setattr(gates, "BACKEND", str(tmp_path))
    assert len(gates.g1()) == 1 and len(gates.g2()) == 1 and len(gates.g3()) == 1 and len(gates.g4()) == 1
