"""P1-19 dependensi & lockfile (audit data 2026-12-12: S-25 / R6-08).

Tanpa jaringan. Yang diperiksa adalah BERKAS di repo (bukan paket terpasang — venv pengembang boleh berbeda):
- `backend/requirements.lock` = `pip-compile --generate-hashes` dari `requirements.txt`: pin selaras, semua ber-hash;
- versi yang dilaporkan rentan (starlette 0.37.2, pypdf 5.1.0, pillow 12.2.0, python-multipart 0.0.29, pymongo 4.5.0,
  dst.) sudah dinaikkan; `python-jose`/`ecdsa` (tidak diimpor, advisori tanpa perbaikan) dihapus;
- `frontend/yarn.lock` ada, selaras dengan package.json (+ `resolutions`), hanya dari registry publik, ber-integrity;
- CI & Dockerfile memasang dari lockfile; gerbang `scripts/deps_audit.py` menilai keluaran pip-audit / yarn audit.
Di kode lama: lockfile tidak ada, versi lama → tes gagal.
"""
from __future__ import annotations

import importlib.util
import json
import re
from pathlib import Path

import pytest
from packaging.version import Version

REPO = Path(__file__).resolve().parents[2]
BACKEND = REPO / "backend"
FRONTEND = REPO / "frontend"


def _norm(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


def _pins(path: Path) -> dict[str, str]:
    out = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        m = re.match(r"^([A-Za-z0-9_.\-]+)==([^\s\\;]+)", line)
        if m:
            out[_norm(m.group(1))] = m.group(2)
    return out


def _lock_blocks(path: Path) -> dict[str, list[str]]:
    """Paket → baris `--hash=` di requirements.lock."""
    blocks: dict[str, list[str]] = {}
    cur = None
    for line in path.read_text(encoding="utf-8").splitlines():
        m = re.match(r"^([A-Za-z0-9_.\-]+)==", line)
        if m:
            cur = _norm(m.group(1))
            blocks[cur] = []
        elif cur and line.strip().startswith("--hash=sha256:"):
            blocks[cur].append(line.strip())
        elif line and not line.startswith(" "):
            cur = None
    return blocks


# ───────────────────────────── backend ─────────────────────────────

def test_requirements_lock_in_sync_and_fully_hashed():
    req, lock = _pins(BACKEND / "requirements.txt"), _pins(BACKEND / "requirements.lock")
    assert req and lock
    assert [n for n in req if n not in lock] == [], "pin requirements.txt hilang dari lock — jalankan pip-compile"
    assert {n: (req[n], lock[n]) for n in req if req[n] != lock[n]} == {}, "versi lock ≠ requirements.txt"
    blocks = _lock_blocks(BACKEND / "requirements.lock")
    assert set(blocks) == set(lock)
    assert [n for n, h in blocks.items() if not h] == [], "paket tanpa hash → pip --require-hashes menolak"
    text = (BACKEND / "requirements.lock").read_text(encoding="utf-8")
    assert "--index-url" not in text and "--extra-index-url" not in text   # tanpa indeks privat/proxy lokal
    for line in (BACKEND / "requirements.txt").read_text(encoding="utf-8").splitlines():
        assert not line.strip() or line.startswith("#") or "==" in line, f"pin tidak eksak: {line}"


# Versi minimum = versi perbaikan tertinggi dari pip-audit saat P1-19 (337 advisori di 24 paket, R6 §2.6)
SECURITY_FLOORS = {
    "starlette": "1.3.1", "pypdf": "6.21.4", "pillow": "13.0.0", "python-multipart": "0.0.31", "pymongo": "4.18.3",
    "aiohttp": "3.14.4", "anyio": "4.14.2", "bleach": "6.4.0", "certifi": "2026.10.18", "cryptography": "50.0.0",
    "dnspython": "2.9.2", "filelock": "4.3.0", "fsspec": "2026.6.0", "httplib2": "0.32.0", "multidict": "6.9.1",
    "oauthlib": "4.0.1", "pyasn1": "0.6.5", "pyjwt": "2.15.0", "urllib3": "2.8.0", "black": "26.10.1",
    "httpx2": "2.12.0", "httpcore2": "2.10.0",
}


@pytest.mark.parametrize("path", ["requirements.txt", "requirements.lock"])
def test_vulnerable_versions_raised_and_unused_crypto_removed(path):
    pins = _pins(BACKEND / path)
    low = {n: (pins.get(n), floor) for n, floor in SECURITY_FLOORS.items()
           if n in pins and Version(pins[n]) < Version(floor)}
    assert low == {}, f"masih di bawah versi perbaikan: {low}"
    assert "python-jose" not in pins and "ecdsa" not in pins
    # motor 3.7 butuh pymongo ≥ 4.9; FastAPI tetap < 0.137 (route tersertakan masih rata di app.routes —
    # katalog Agen AI, matriks izin & skrip audit membacanya)
    assert Version(pins["motor"]) >= Version("3.7.0") and Version(pins["fastapi"]) < Version("0.137")


# ───────────────────────────── frontend ─────────────────────────────

def _yarn_lock() -> dict[str, dict]:
    """Kunci (`nama@rentang`) → {version, resolved, integrity} dari yarn.lock v1."""
    entries: dict[str, dict] = {}
    keys: list[str] = []
    for line in (FRONTEND / "yarn.lock").read_text(encoding="utf-8").splitlines():
        if line and not line.startswith((" ", "#")):
            keys = [k.strip().strip('"') for k in line.rstrip(":").split(", ")]
            for k in keys:
                entries[k] = {}
        elif keys and line.startswith("  ") and not line.startswith("    "):
            m = re.match(r'^  (version|resolved|integrity) "?([^"]+)"?$', line)
            if m:
                for k in keys:
                    entries[k][m.group(1)] = m.group(2)
    return entries


def _name(key: str) -> str:
    return key.rsplit("@", 1)[0] if not key.startswith("@") else "@" + key[1:].rsplit("@", 1)[0]


def test_frontend_yarn_lock_present_and_in_sync():
    pkg = json.loads((FRONTEND / "package.json").read_text(encoding="utf-8"))
    lock = _yarn_lock()
    deps = {**pkg["dependencies"], **pkg["devDependencies"]}
    missing = [f"{n}@{r}" for n, r in deps.items() if f"{n}@{r}" not in lock]
    assert missing == [], f"package.json berubah tanpa yarn install (yarn.lock basi): {missing[:10]}"
    bad = sorted(k for k, e in lock.items()
                 if not e.get("resolved", "").startswith("https://registry.yarnpkg.com/") or not e.get("integrity"))
    assert bad == [], f"entri yarn.lock tanpa integrity / dari registry lain: {bad[:10]}"
    # resolutions (rantai build react-scripts): websocket-driver (critical), serialize-javascript & underscore (high)
    res = pkg["resolutions"]
    for name, rng in res.items():
        floor = Version(rng.lstrip("^~>="))
        vers = {e["version"] for k, e in lock.items() if _name(k) == name}
        assert vers and all(Version(v) >= floor for v in vers), (name, vers)


# ───────────────────────────── CI & image ─────────────────────────────

def test_ci_and_images_install_from_lockfiles():
    ci = (REPO / ".github/workflows/ci.yml").read_text(encoding="utf-8")
    assert "pip install --require-hashes -r requirements.lock" in ci
    assert "yarn install --frozen-lockfile" in ci and re.search(r"yarn install(?! --frozen-lockfile)", ci) is None
    assert "scripts/deps_audit.py pip" in ci and "scripts/deps_audit.py yarn" in ci
    be = (REPO / "deploy/backend.Dockerfile").read_text(encoding="utf-8")
    assert "COPY backend/requirements.lock" in be and "pip install --require-hashes -r requirements.lock" in be
    assert "requirements.txt" not in be.split("COPY backend/ ./")[0].replace("pip-compile dari requirements.txt", "")
    web = (REPO / "deploy/web.Dockerfile").read_text(encoding="utf-8")
    assert "frontend/yarn.lock" in web and "yarn install --frozen-lockfile" in web


# ───────────────────────────── gerbang audit ─────────────────────────────

@pytest.fixture(scope="module")
def gate():
    spec = importlib.util.spec_from_file_location("deps_audit", REPO / "scripts/deps_audit.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _pip_report(*vulns):
    return {"dependencies": [{"name": "aman", "version": "1.0", "vulns": []},
                             *({"name": n, "version": v, "vulns": [{"id": vid, "aliases": [], "fix_versions": fx}]}
                               for n, v, vid, fx in vulns)], "fixes": []}


def test_gate_pip_fails_only_on_fixable_advisories(gate):
    assert gate.check_pip(_pip_report()) == ([], [])
    errs, warns = gate.check_pip(_pip_report(("starlette", "0.37.2", "GHSA-f96h-pmfr-66vw", ["0.40.0"])))
    assert len(errs) == 1 and "starlette" in errs[0]
    errs, warns = gate.check_pip(_pip_report(("ecdsa", "0.19.2", "PYSEC-2026-1325", [])))
    assert errs == [] and "belum ada" in warns[0]                      # tanpa perbaikan → dilaporkan saja
    with pytest.raises(gate.BadInput):
        gate.check_pip({})                                             # audit gagal berjalan ≠ lolos


def _yarn_lines(*advs, summary=True):
    out = []
    for gid, mod, sev, path in advs:
        out.append(json.dumps({"type": "auditAdvisory", "data": {
            "resolution": {"id": 1, "path": path, "dev": False, "optional": False, "bundled": False},
            "advisory": {"id": 1, "github_advisory_id": gid, "module_name": mod, "severity": sev,
                         "patched_versions": ">=9", "title": "uji"}}}))
    if summary:
        out.append(json.dumps({"type": "auditSummary", "data": {"vulnerabilities": {"high": len(advs)}}}))
    return out


def test_gate_yarn_blocks_high_critical_outside_reasoned_exceptions(gate):
    errs, warns = gate.check_yarn(_yarn_lines())
    assert errs == [] and all("tidak muncul lagi" in w for w in warns)  # pengecualian basi → diminta dibersihkan
    errs, _ = gate.check_yarn(_yarn_lines(("GHSA-xxxx-runtime", "axios", "critical", "axios")))
    assert len(errs) == 1                                              # runtime high/critical → gagal
    errs, warns = gate.check_yarn(_yarn_lines(("GHSA-xxxx-mod", "uuid", "moderate", "react-scripts>x>uuid")))
    assert errs == [] and any(w.startswith("moderate uuid") for w in warns)   # moderate → dilaporkan
    ok = _yarn_lines(("GHSA-g84c-rxfj-3j2c", "webpack-dev-middleware", "high",
                      "react-scripts>webpack-dev-server>webpack-dev-middleware"))
    errs, warns = gate.check_yarn(ok)
    assert errs == [] and any("GHSA-g84c-rxfj-3j2c" in w and "DIKECUALIKAN" in w for w in warns)
    # GHSA yang sama lewat jalur lain (mis. masuk bundel) tidak ikut dikecualikan
    leak = _yarn_lines(("GHSA-g84c-rxfj-3j2c", "webpack-dev-middleware", "high", "some-runtime-lib>webpack-dev-middleware"))
    assert len(gate.check_yarn(leak)[0]) == 1
    with pytest.raises(gate.BadInput):
        gate.check_yarn(_yarn_lines(summary=False))                    # registry tak terjangkau ≠ lolos
    for gid, exc in gate.YARN_EXCEPTIONS.items():
        assert gid.startswith("GHSA-") and exc["module"] and exc["path"].endswith(">") and len(exc["reason"]) > 40
    for vid, (pkg, reason) in gate.PIP_EXCEPTIONS.items():
        assert pkg and len(reason) > 40


def test_mongomock_bulk_shim_rejects_unsupported_sort():
    """PyMongo ≥ 4.11 memberi `sort=` ke builder bulk; shim tes membuang `sort=None` tapi menolak sort berisi."""
    import mongomock
    from pymongo import UpdateOne
    coll = mongomock.MongoClient().db.c
    coll.bulk_write([UpdateOne({"id": "a"}, {"$set": {"v": 1}}, upsert=True)])
    assert coll.find_one({"id": "a"})["v"] == 1
    try:
        op = UpdateOne({"id": "a"}, {"$set": {"v": 2}}, sort={"v": 1})
    except TypeError:
        pytest.skip("PyMongo < 4.11 tanpa argumen sort")
    with pytest.raises(NotImplementedError):
        coll.bulk_write([op])
