"""P1-18 (audit data 2026-12-12, L-22..L-24, L-26, KP-13): detektor gerbang ratchet G5–G15 + pemeriksa ukuran PR.

Setiap detektor diuji dengan repo palsu kecil (contoh positif & negatif) supaya gerbang tidak "hijau" karena pemindai
rusak. Offline, tanpa DB; tes git memakai repo sementara.
"""
import importlib.util
import os
import shutil
import subprocess
import textwrap

import pytest

_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "scripts", "audit_data")


def _load(name, fname):
    spec = importlib.util.spec_from_file_location(name, os.path.join(_DIR, fname))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


@pytest.fixture(scope="module")
def gates_mod():
    return _load("audit_gates_p1_18", "gates.py")


@pytest.fixture(scope="module")
def pr():
    return _load("audit_pr_size_p1_18", "pr_size.py")


_REGISTRY = '''
from dataclasses import dataclass


@dataclass(frozen=True)
class Coll:
    name: str
    shared: bool = False
    owners: tuple = ()


TOOLING_PATHS = ("core/db.py",)
_ALL = [
    Coll("invoices", owners=("services/inv_service.py",)),
    Coll("orders", owners=("services/order_service.py",)),
    Coll("settings", shared=True),
]
COLLECTIONS = {c.name: c for c in _ALL}
LEGAL_HOLD = {"invoices": "pajak", "orders": "uang"}
'''


def _w(root, rel, txt):
    p = root / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(textwrap.dedent(txt), encoding="utf-8")
    return p


@pytest.fixture
def repo(gates_mod, tmp_path, monkeypatch):
    """Repo palsu: tmp/backend/core/collections.py (registri) + kosong lainnya; gates diarahkan ke sini."""
    _w(tmp_path, "backend/core/collections.py", _REGISTRY)
    for sub in ("services", "routers", "utils", "repositories", "tests"):
        (tmp_path / "backend" / sub).mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(gates_mod, "REPO", str(tmp_path))
    monkeypatch.setattr(gates_mod, "BACKEND", str(tmp_path / "backend"))
    monkeypatch.setattr(gates_mod, "_CACHE", {})
    return tmp_path


# ── G5 ───────────────────────────────────────────────────────────────────────────────────────────────────────────
def test_g5_koleksi_legal_hold_tanpa_kunci_bisnis(gates_mod, repo):
    _w(repo, "backend/core/db.py", '''
        async def ensure_indexes(db):
            await db.invoices.create_index([("vendor_id", 1), ("invoice_no", 1)], unique=True)
            await db.orders.create_index("id", unique=True)          # identitas saja: bukan kunci bisnis
    ''')
    out = gates_mod.g5()
    assert len(out) == 1 and out[0].startswith("orders:")


def test_g5_unique_or_warn_dan_pengecualian(gates_mod, repo, monkeypatch):
    _w(repo, "backend/core/db.py", '''
        async def ensure_indexes(db):
            await _unique_or_warn(db.orders, [("source_id", 1)], "uq_orders_source", {"deleted_at": None})
            await db.invoices.create_index([("ref", 1)])              # tidak unik
    ''')
    assert [x.split(":")[0] for x in gates_mod.g5()] == ["invoices"]
    monkeypatch.setattr(gates_mod, "G5_TANPA_KUNCI_BISNIS", {"invoices": "alasan tertulis"})
    assert gates_mod.g5() == []


# ── G6 ───────────────────────────────────────────────────────────────────────────────────────────────────────────
def test_g6_penulis_status_di_luar_pemilik(gates_mod, repo):
    _w(repo, "backend/services/inv_service.py", '''
        async def pay(db, i):
            await db.invoices.update_one({"id": i, "status": "open"}, {"$set": {"status": "paid"}})   # pemilik: OK
    ''')
    _w(repo, "backend/services/other.py", '''
        async def meddle(db, i, name):
            await db.invoices.update_one({"id": i}, {"$set": {"status": "void"}})       # bukan pemilik
            await db.settings.update_one({"id": i}, {"$set": {"status": "x"}})          # koleksi shared: OK
            await db.invoices.update_one({"id": i}, {"$set": {"note": "x"}})            # bukan field status: OK
            await db[name].update_one({"id": i}, {"$set": {"approval_status": "ok"}})   # dinamis
            await claim_transition("orders", i, "draft", "approved")                   # klaim di luar pemilik
    ''')
    _w(repo, "backend/core/db.py", '''
        async def migrate(db):
            await db.orders.update_many({}, {"$set": {"status": "draft"}})              # tooling: OK
    ''')
    out = gates_mod.g6()
    assert len(out) == 3, out
    assert any("invoices.status" in x and "other.py" in x for x in out)
    assert any("<dinamis>.approval_status" in x for x in out)
    assert any("orders.status" in x and "claim_transition" in x for x in out)


def test_g6_variabel_loop_dan_alias(gates_mod, repo):
    _w(repo, "backend/services/other.py", '''
        async def f(db, i):
            for c in ("invoices", "settings"):
                await db[c].update_one({"id": i}, {"$set": {"status": "x"}})
            col = db.orders
            await col.update_one({"id": i}, {"$set": {"status": "y"}})
    ''')
    out = gates_mod.g6()
    assert sorted(x.split()[1].split(".")[0] for x in out) == ["invoices", "orders"], out


def test_g6_peta_konstanta_terselesaikan_dan_delegasi(gates_mod, repo, monkeypatch):
    """P3 (U2): nama koleksi dari peta konstanta (impor/lokal), fungsi modul, atau atribut dataclass terselesaikan statis
    lalu diperiksa pemilik / STATUS_DELEGATES. Tetap dinamis bila ada bagian tak literal (fail-closed)."""
    _w(repo, "backend/services/maps.py", '''
        ENTITY = {"inv": "invoices", "ord": "orders"}
    ''')
    _w(repo, "backend/services/engine.py", '''
        from dataclasses import dataclass
        from services.maps import ENTITY

        LOCAL = {"a": "orders"}


        def _coll_for(t):
            col = ENTITY.get(t)
            return col


        @dataclass(frozen=True)
        class Spec:
            coll: str
            via: str


        SPECS = (Spec("invoices", "posting"), Spec(coll="orders", via="paying"))


        async def decide(t, i):
            await claim_transition(_coll_for(t), i, "submitted", "approved")      # fungsi → peta impor


        async def cms(t, i):
            await claim_transition(ENTITY[t], i, "draft", "published")             # subscript peta impor


        async def sweep(spec: Spec, i):
            await claim_transition(spec.coll, i, spec.via, "posted")                # atribut dataclass


        async def local(t, i):
            c = LOCAL.get(t)
            await claim_transition(c, i, "x", "y")                                  # variabel lokal dari .get


        async def free(name, i):
            await claim_transition(name, i, "x", "y")                               # parameter bebas: dinamis
    ''')
    out = gates_mod.g6()
    dyn = [x for x in out if "<dinamis>" in x]
    assert len(dyn) == 1, out
    resolved = sorted({x.split()[1].split(".")[0] for x in out if "<dinamis>" not in x})
    assert resolved == ["invoices", "orders"], out                                 # bukan pemilik keduanya
    assert sum("engine.py" in x for x in out) == 1 + 2 + 2 + 2 + 1, out   # dinamis + decide/cms/sweep (2) + local

    # delegasi: hanya koleksi yang terdaftar untuk berkas itu; entri yang tidak dipakai = basi
    reg_txt = (repo / "backend/core/collections.py").read_text()
    _w(repo, "backend/core/collections.py", reg_txt + '''
STATUS_DELEGATES = {"services/engine.py": ("invoices", "orders"), "services/maps.py": ("orders",)}
''')
    monkeypatch.setattr(gates_mod, "_CACHE", {})
    out = gates_mod.g6()
    assert [x for x in out if "<dinamis>" not in x and "basi" not in x] == [], out
    assert any("delegasi basi" in x and "services/maps.py" in x for x in out), out
    assert len([x for x in out if "<dinamis>" in x]) == 1


def test_g6_peta_dengan_nilai_tak_literal_tetap_dinamis(gates_mod, repo):
    _w(repo, "backend/services/other.py", '''
        import os
        MAP = {"a": "orders", "b": os.environ.get("X")}


        async def f(t, i):
            await claim_transition(MAP[t], i, "x", "y")
    ''')
    out = gates_mod.g6()
    assert len(out) == 1 and "<dinamis>" in out[0], out


# ── G7 ───────────────────────────────────────────────────────────────────────────────────────────────────────────
def test_g7_index_unik_parsial_dekoratif(gates_mod, repo):
    _w(repo, "backend/core/db.py", '''
        async def ensure_indexes(db):
            await db.orders.create_index([("order_no", 1)], unique=True, partialFilterExpression={"status": "posted"})
            await db.invoices.create_index([("ref", 1)], unique=True,
                                           partialFilterExpression={"state": {"$in": ["final", "open"]}})
    ''')
    _w(repo, "backend/services/order_service.py", '''
        async def post(db, i):
            await db.orders.update_one({"id": i, "status": "draft"}, {"$set": {"status": "posted"}})
    ''')
    _w(repo, "backend/services/inv_service.py", '''
        async def open_(db, i):
            await db.invoices.insert_one({"id": i, "state": "open"})
    ''')
    out = gates_mod.g7()
    assert len(out) == 1 and "invoices.state='final'" in out[0], out


# ── G8 ───────────────────────────────────────────────────────────────────────────────────────────────────────────
def test_g8_router_akses_db_langsung(gates_mod, repo):
    _w(repo, "backend/routers/r.py", '''
        from core.db import get_db
        async def a(id):
            return await get_db().orders.find_one({"id": id})
        async def b(id, db):
            return await order_service.get(id)
        async def c(db):
            return await db.client.admin.command("ping")
    ''')
    out = gates_mod.g8()
    assert len(out) == 1 and out[0].endswith("orders.find_one"), out


# ── G9 ───────────────────────────────────────────────────────────────────────────────────────────────────────────
def test_g9_body_mentah(gates_mod, repo):
    _w(repo, "backend/routers/r.py", '''
        from typing import Any, Dict
        from fastapi import APIRouter, Body, Depends, Request
        router = APIRouter(prefix="/api/x")

        @router.post("/a")
        async def a(body: dict, user=Depends(require_perm("x.y"))): ...

        @router.put("/{id}")
        async def b(id: str, payload: Dict[str, Any] = Body(...), user=Depends(current_user)): ...

        @router.post("/c")
        async def c(body: OrderIn, request: Request, q: str = None, user=Depends(current_user)): ...

        @router.get("/d")
        async def d(filters: dict = None): ...
    ''')
    out = gates_mod.g9()
    assert len(out) == 2, out
    assert any("POST /api/x/a" in x for x in out) and any("PUT /api/x/{id}" in x for x in out)


# ── G10 ──────────────────────────────────────────────────────────────────────────────────────────────────────────
def test_g10_tes_offline_di_luar_ci(gates_mod, repo):
    _w(repo, ".github/workflows/ci.yml", '''
        jobs:
          backend:
            steps:
              - name: Tes offline
                run: |
                  python -m pytest -q tests/test_a.py
                  tests/sub
              - name: Lain
                run: python -m pytest tests/test_b.py
    ''')
    _w(repo, "backend/tests/test_a.py", "def test_x():\n    assert 1\n")
    _w(repo, "backend/tests/test_b.py", "def test_x():\n    assert 1\n")
    _w(repo, "backend/tests/test_live.py", "def test_x(http_client):\n    assert http_client\n")
    _w(repo, "backend/tests/sub/test_c.py", "def test_x():\n    assert 1\n")
    _w(repo, "backend/tests/ai_evals/test_eval.py", "def test_x():\n    assert 1\n")
    out = gates_mod.g10()
    assert [x.split(":")[0] for x in out] == ["tests/test_b.py"], out


# ── G11 / G12 ────────────────────────────────────────────────────────────────────────────────────────────────────
_PAY_ROUTER = '''
    from fastapi import APIRouter, Depends, Request
    from core import idempotency
    from services import pay_service
    router = APIRouter(prefix="/api/pay")

    @router.post("/{pid}/approve")
    async def approve(pid: str, user=Depends(require_perm("finance.payment.approve"))):
        return await pay_service.approve(pid, user)

    @router.post("/create")
    async def create(body: PayIn, request: Request, user=Depends(require_perm("finance.payment.create"))):
        key = idempotency.key_from(None, request)
        return await idempotency.run_once("pay", key, user_id=user["id"], payload=body, run=None, load=None)

    @router.post("/{pid}/pdf")
    async def pdf(pid: str, user=Depends(require_perm("finance.payment.create"))): ...

    @router.post("/note")
    async def note(user=Depends(require_perm("crm.note.create"))): ...

    @router.post("/report", dependencies=[Depends(require_perm("finance.payment.read"))])
    async def report(): ...
'''


@pytest.fixture
def pay_repo(repo):
    _w(repo, "backend/routers/pay.py", _PAY_ROUTER)
    _w(repo, "backend/services/pay_service.py", "async def approve(pid, user):\n    return pid\n")
    return repo


def test_g11_heuristik_route_uang_tanpa_idempotensi(gates_mod, pay_repo):
    out = gates_mod.g11()
    assert len(out) == 1 and out[0].startswith("POST /api/pay/{pid}/approve"), out
    assert gates_mod._money_routes()[1] == "heuristik izin/path"


def test_g11_money_routes_dan_middleware(gates_mod, pay_repo):
    _w(pay_repo, "backend/core/money_routes.py", 'MONEY_ROUTES = ("/api/pay/*",)\n')
    routes, src = gates_mod._money_routes()
    assert src == "core/money_routes.py"
    assert {r["func"] for r in routes} == {"approve", "create", "pdf", "note", "report"}
    assert len(gates_mod.g11()) == 4  # semua kecuali create
    _w(pay_repo, "backend/core/idem_middleware.py", '''
        from core.money_routes import MONEY_ROUTES
        class IdempotencyMiddleware:  # menegakkan Idempotency-Key untuk MONEY_ROUTES
            pass
    ''')
    assert gates_mod.g11() == []


def test_g12_tes_konkurensi(gates_mod, pay_repo):
    assert len(gates_mod.g12()) == 2  # approve + create belum punya tes balapan
    _w(pay_repo, "backend/tests/test_pay_race.py", '''
        from services import pay_service
        from tests.race import race, yield_db_ops

        async def test_approve_ganda(user):
            res = await race(lambda: pay_service.approve("p1", user), lambda: pay_service.approve("p1", user))
            assert res
    ''')
    _w(pay_repo, "backend/tests/test_pay_nonrace.py", '''
        from services import pay_service

        async def test_create(client):
            await client.post("/api/pay/create", json={})
    ''')
    out = gates_mod.g12()
    assert len(out) == 1 and out[0].startswith("POST /api/pay/create"), out
    _w(pay_repo, "backend/tests/test_pay_race2.py", '''
        import asyncio

        async def test_create_ganda(client):
            await asyncio.gather(client.post("/api/pay/create", json={}), client.post("/api/pay/create", json={}))
    ''')
    assert gates_mod.g12() == []


# ── G13 ──────────────────────────────────────────────────────────────────────────────────────────────────────────
_ADR_OK = '''\
# ADR-0001: Transaksi

- Status: Diterima
- Tanggal: 2026-12-12
- Kode: `backend/core/tx.py`

## Konteks
x

## Keputusan
y

## Konsekuensi
z
'''


def test_g13_adr(gates_mod, repo, monkeypatch):
    monkeypatch.setattr(gates_mod, "MODUL_INTI_UANG", ("backend/core/tx.py", "backend/core/claims.py"))
    _w(repo, "backend/core/tx.py", "x = 1\n")
    _w(repo, "backend/core/claims.py", "x = 1\n")
    assert len(gates_mod.g13()) == 2  # belum ada ADR: kedua modul inti tidak tercakup
    _w(repo, "docs/adr/README.md", "# ADR\n\n| ADR-0001 | Transaksi |\n")
    _w(repo, "docs/adr/0000-template.md", "# templat (tidak dihitung)\n")
    _w(repo, "docs/adr/0001-transaksi.md", _ADR_OK)
    out = gates_mod.g13()
    assert out == ["backend/core/claims.py: modul inti uang tanpa ADR (tambahkan ke baris Kode ADR yang mengaturnya)"]
    assert gates_mod.adr_index() == {"backend/core/tx.py": ["ADR-0001"]}
    bad = _ADR_OK.replace("- Status: Diterima\n", "").replace("## Konsekuensi\nz\n", "") \
        .replace("`backend/core/tx.py`", "`backend/core/claims.py`, `backend/core/hilang.py`") + "\n" * 70
    _w(repo, "docs/adr/0002-klaim.md", bad)
    out = "\n".join(gates_mod.g13())
    for frag in ("'## Konsekuensi' tidak ada", "'- Status:' tidak ada", "path yang tidak ada: backend/core/hilang.py",
                 "(> 60", "ADR-0002 tidak tercantum di docs/adr/README.md"):
        assert frag in out, (frag, out)
    assert "claims.py: modul inti uang tanpa ADR" not in out


# ── G14 ──────────────────────────────────────────────────────────────────────────────────────────────────────────
def test_g14_pemeriksa_ukuran_pr(gates_mod, repo, monkeypatch):
    monkeypatch.setattr(gates_mod, "PR_UANG_PATHS", ("backend/services/pay_service.py", "backend/services/_gone/"))
    _w(repo, "backend/services/pay_service.py", "x = 1\n")
    out = gates_mod.g14()
    assert len(out) == 3, out  # skrip tidak ada, langkah CI tidak ada, path basi
    _w(repo, "scripts/audit_data/pr_size.py", "# stub\n")
    _w(repo, ".github/workflows/ci.yml", '''
        jobs:
          audit:
            steps:
              - name: Ukuran PR
                run: python3 scripts/audit_data/pr_size.py --base x
    ''')
    out = gates_mod.g14()
    assert len(out) == 2 and any("pull_request" in x for x in out), out
    _w(repo, ".github/workflows/ci.yml", '''
        jobs:
          audit:
            steps:
              - name: Ukuran PR
                if: github.event_name == 'pull_request'
                run: python3 scripts/audit_data/pr_size.py --base x
    ''')
    (repo / "backend/services/_gone").mkdir()
    assert gates_mod.g14() == []


# ── G15 ──────────────────────────────────────────────────────────────────────────────────────────────────────────
def test_g15_claude_md(gates_mod, repo, monkeypatch):
    monkeypatch.setattr(gates_mod, "ATURAN_INTI_CLAUDE", (("klaim", r"core/claims\.py"), ("ADR", r"docs/adr/")))
    _w(repo, "backend/core/claims.py", "x = 1\n")
    _w(repo, "docs/DESIGN.md", "x\n")
    _w(repo, "CLAUDE.md", '''
        # Instruksi
        - Klaim lewat `core/claims.py` (`claim_transition`), desain `DESIGN.md` §10, rahasia di `backend/.env`.
        - Modul `services/hilang_service.py` dan `ghost.md`.

        ```bash
        python3 scripts/tidak_ada.py --strict
        ```
    ''')
    out = gates_mod.g15()
    assert sorted(out) == sorted([
        "CLAUDE.md: path tidak ada: services/hilang_service.py",
        "CLAUDE.md: path tidak ada: ghost.md",
        "CLAUDE.md: path tidak ada: scripts/tidak_ada.py",
        "CLAUDE.md: aturan inti tidak tercantum: ADR (/docs/adr//)",
    ]), out


def test_g15_paths_dari_span_lintas_baris(gates_mod):
    txt = "a `tests/test_x.py\n  tests/test_y.py` b `Button` `size=\"sm\"` `core/x.fn` <`/api/x`>"
    assert gates_mod.claude_md_paths(txt) == ["tests/test_x.py", "tests/test_y.py", "core/x.fn"]


# ── G14: pr_size.evaluate (logika murni) ─────────────────────────────────────────────────────────────────────────
_J = "backend/services/_journal/posting.py"


def test_pr_size_di_bawah_batas(pr):
    res = pr.evaluate([(10, 5, _J), (500, 0, "backend/tests/test_big.py"), (900, 0, "docs/x.md")])
    assert res["files"] == 1 and res["lines"] == 15 and not res["errors"] and not res["warnings"]


def test_pr_size_melebihi_batas_gagal(pr):
    rows = [(30, 0, f"backend/services/_journal/f{i}.py") for i in range(3)]
    res = pr.evaluate(rows, max_files=2, max_lines=1000)
    assert len(res["errors"]) == 1 and "3 berkas" in res["errors"][0]
    res = pr.evaluate(rows, max_files=10, max_lines=50)
    assert len(res["errors"]) == 1 and "90 baris" in res["errors"][0]


def test_pr_size_pengecualian_label_atau_adr(pr):
    rows = [(3000, 0, _J)]
    res = pr.evaluate(rows, labels=["bug", " ukuran-pr-disetujui "])
    assert not res["errors"] and any("diizinkan oleh label" in w for w in res["warnings"])
    res = pr.evaluate(rows, adr_texts={"docs/adr/0012-migrasi.md": "Pengecualian ukuran PR: migrasi mekanis"})
    assert not res["errors"] and any("ADR docs/adr/0012" in w for w in res["warnings"])
    res = pr.evaluate(rows, adr_texts={"docs/adr/0012-lain.md": "tanpa penanda"})
    assert len(res["errors"]) == 1


def test_pr_size_modul_inti_tanpa_rujukan_adr(pr):
    idx = {"backend/core/claims.py": ["ADR-0002"]}
    rows = [(5, 1, "backend/core/claims.py")]
    res = pr.evaluate(rows, adr_index=idx, body="Perbaiki klaim")
    assert not res["errors"] and len(res["warnings"]) == 1 and "ADR-0002" in res["warnings"][0]
    assert pr.evaluate(rows, adr_index=idx, body="Sesuai ADR-2 / adr 0002")["warnings"] == []
    assert pr.evaluate(rows, adr_index=idx, adr_texts={"docs/adr/0002-klaim.md": "x"})["warnings"] == []
    res = pr.evaluate(rows, adr_index={}, body="ADR-0002")
    assert len(res["warnings"]) == 1 and "tanpa ADR" in res["warnings"][0]


@pytest.mark.skipif(shutil.which("git") is None, reason="git tidak tersedia")
def test_pr_size_main_dengan_git(pr, tmp_path, monkeypatch, capsys):
    def git(*a):
        subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid", "-c", "commit.gpgsign=false",
                        *a], cwd=tmp_path, check=True, capture_output=True)

    git("init", "-q")
    _w(tmp_path, "README.md", "x\n")
    git("add", "-A")
    git("commit", "-qm", "awal")
    _w(tmp_path, _J, "".join(f"x{i} = {i}\n" for i in range(30)))
    _w(tmp_path, "backend/tests/test_posting.py", "".join(f"y{i} = {i}\n" for i in range(300)))
    git("add", "-A")
    git("commit", "-qm", "ubah")
    monkeypatch.setattr(pr.G, "REPO", str(tmp_path))
    monkeypatch.setattr(pr.G, "_CACHE", {})
    monkeypatch.setattr(pr.G, "PR_BATAS_BARIS", 20)
    monkeypatch.delenv("PR_BODY", raising=False)
    monkeypatch.delenv("PR_LABELS", raising=False)
    assert pr.main(["--base", "HEAD~1", "--head", "HEAD"]) == 1
    out = capsys.readouterr().out
    assert "1 berkas, 30 baris" in out and "::error::" in out
    assert pr.main(["--base", "HEAD~1", "--labels", "ukuran-pr-disetujui"]) == 0
    assert "::warning::" in capsys.readouterr().out
    monkeypatch.setattr(pr.G, "PR_BATAS_BARIS", 2000)
    assert pr.main(["--base", "HEAD~1"]) == 0
    assert pr.main(["--base", "ref-tidak-ada"]) == 2
