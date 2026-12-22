"""SEC-12: setiap kode izin yang dijaga route ada di katalog izin (`core/perms_catalog.py`).

Dulu ±53 route CMS memakai `require_perm("admin", "cms")` — DUA kode literal yang tidak ada di katalog, jadi hanya
pengguna `*` yang lolos dan peran "CMS Editor" yang dibuat lewat layar Peran (yang hanya menerima kode katalog) selalu
403. `budget unlock` memakai `require_perm("admin")` dengan masalah yang sama. Tes ini:
- memindai SEMUA route aplikasi (dependensi `require_perm`/`require_any_perm`, termasuk argumen berupa variabel/tuple);
- memindai literal `require_perm`/`require_any_perm`/`perms_under` di seluruh kode backend (bukan tes);
- tes kontrak: peran CMS non-super bisa GET/PUT halaman CMS; peran tanpa izin 403.
Tanpa jaringan: aplikasi in-process di atas mongomock.
"""
from __future__ import annotations

import ast
import pathlib

from fastapi import Depends, FastAPI

from tests.inprocess_api import client, fresh_db, make_user, run

BACKEND = pathlib.Path(__file__).resolve().parent.parent
_GUARDS = ("require_perm", "require_any_perm")


def _catalog_codes() -> set[str]:
    from core.perms_catalog import PERMISSIONS_CATALOG
    return {p["code"] for p in PERMISSIONS_CATALOG}


def _route_perm_deps(application) -> list[tuple[str, str, tuple[str, ...]]]:
    """(metode, path, perms) untuk setiap dependensi `require_perm`/`require_any_perm` di route aplikasi."""
    out: list[tuple[str, str, tuple[str, ...]]] = []

    def walk(dependant, label):
        for d in dependant.dependencies:
            fn = d.call
            qn = getattr(fn, "__qualname__", "")
            if qn.split(".")[0] in _GUARDS and getattr(fn, "__closure__", None):
                cells = dict(zip(fn.__code__.co_freevars, fn.__closure__))
                if "perms" in cells:
                    out.append((*label, tuple(cells["perms"].cell_contents)))
            walk(d, label)

    for r in application.routes:
        dep = getattr(r, "dependant", None)
        if dep is not None:
            walk(dep, (",".join(sorted(getattr(r, "methods", None) or [])), r.path))
    return out


def _unknown(deps, codes):
    return sorted({f"{m} {p}: {perm}" for m, p, perms in deps for perm in perms if perm not in codes})


def test_detector_catches_unknown_codes():
    """Detektor sendiri diuji: pola lama `require_perm("admin", "cms")` harus tertangkap."""
    from core.security import require_any_perm, require_perm
    dummy = FastAPI()

    @dummy.get("/x")
    async def _x(user=Depends(require_perm("admin", "cms"))):  # noqa: B008
        return {}

    @dummy.get("/y")
    async def _y(user=Depends(require_any_perm("admin.cms.read"))):  # noqa: B008
        return {}

    bad = _unknown(_route_perm_deps(dummy), _catalog_codes())
    assert bad == ["GET /x: admin", "GET /x: cms"]


def test_every_route_permission_is_in_catalog():
    from tests.inprocess_api import app
    deps = _route_perm_deps(app())
    assert len(deps) > 500, "pemindai tidak menemukan dependensi izin — cara deteksi rusak?"
    assert _unknown(deps, _catalog_codes()) == []


def test_every_literal_permission_in_code_is_in_catalog():
    """Literal di luar route (service, helper) juga harus kode katalog; `perms_under` = prefiks kode katalog."""
    codes = _catalog_codes()
    bad = []
    for f in sorted(BACKEND.rglob("*.py")):
        rel = f.relative_to(BACKEND)
        if rel.parts[0] in ("tests", "venv", ".venv") or "site-packages" in rel.parts:
            continue
        tree = ast.parse(f.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            fn = node.func
            name = fn.id if isinstance(fn, ast.Name) else fn.attr if isinstance(fn, ast.Attribute) else None
            if name not in (*_GUARDS, "perms_under"):
                continue
            for a in node.args:
                if not (isinstance(a, ast.Constant) and isinstance(a.value, str)):
                    continue
                v = a.value
                ok = (any(c == v or c.startswith(v + ".") for c in codes) if name == "perms_under" else v in codes)
                if not ok:
                    bad.append(f"{rel}:{node.lineno} {name}({v!r})")
    assert bad == []


def test_cms_routes_use_catalog_codes_by_method():
    """GET → admin.cms.read; mutasi → admin.cms.write (bukan pasangan literal "admin" + "cms")."""
    from tests.inprocess_api import app
    seen = 0
    for m, p, perms in _route_perm_deps(app()):
        if not p.startswith("/api/admin/cms/"):
            continue
        seen += 1
        assert "admin" not in perms and "cms" not in perms, (m, p, perms)
        if m == "GET":
            assert perms in (("admin.cms.read",), ("admin.cms.write",)), (m, p, perms)
        else:
            assert perms == ("admin.cms.write",), (m, p, perms)
    assert seen >= 53


def test_cms_editor_role_can_read_and_write_pages(monkeypatch):
    """Kontrak: produsen asli (POST halaman) → konsumen (GET daftar/detail, PUT) untuk peran CMS non-super."""
    db = fresh_db(monkeypatch, "t_sec_cms_perm")

    async def scenario():
        editor = await make_user(db, ["admin.cms.read", "admin.cms.write"])
        reader = await make_user(db, ["admin.cms.read"])
        stranger = await make_user(db, ["finance.ap.read"])
        async with client() as c:
            r = await c.post("/api/admin/cms/pages", json={"title": "Promo", "slug": "promo"}, headers=editor)
            assert r.status_code == 200, r.text
            pid = r.json()["data"]["id"]

            r = await c.get("/api/admin/cms/pages", headers=editor)
            assert r.status_code == 200, r.text
            assert [p["slug"] for p in r.json()["data"]["items"]] == ["promo"]

            r = await c.put(f"/api/admin/cms/pages/{pid}", json={"title": "Promo Natal"}, headers=editor)
            assert r.status_code == 200, r.text
            r = await c.get(f"/api/admin/cms/pages/{pid}", headers=reader)
            assert r.status_code == 200 and r.json()["data"]["title"] == "Promo Natal"

            # baca saja: GET boleh, mutasi 403
            r = await c.put(f"/api/admin/cms/pages/{pid}", json={"title": "X"}, headers=reader)
            assert r.status_code == 403, r.text
            r = await c.get("/api/admin/cms/news", headers=reader)
            assert r.status_code == 200, r.text

            # tanpa izin CMS: 403 untuk baca maupun tulis
            for method, path, body in (("get", "/api/admin/cms/pages", None),
                                       ("get", "/api/admin/cms/brands", None),
                                       ("put", f"/api/admin/cms/pages/{pid}", {"title": "Y"})):
                kw = {"json": body} if body is not None else {}
                r = await getattr(c, method)(path, headers=stranger, **kw)
                assert r.status_code == 403, (method, path, r.text)

    run(scenario())


def test_budget_unlock_uses_catalog_code():
    from tests.inprocess_api import app
    perms = [perms for m, p, perms in _route_perm_deps(app()) if p == "/api/budget/budgets/{budget_id}/unlock"]
    assert perms == [("finance.budget.unlock",)]
