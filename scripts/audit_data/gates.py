#!/usr/bin/env python3
"""Gerbang CI "ratchet" audit data (T2) — metrik statis G1..G4 vs baseline ter-commit.

Pemakaian (dari akar repo):
    python3 scripts/audit_data/gates.py                    # cetak metrik + banding baseline (exit 1 bila ada yang NAIK)
    python3 scripts/audit_data/gates.py --update-baseline  # tulis ulang backend/tests/audit_gates_baseline.json
    python3 scripts/audit_data/gates.py --list G1          # daftar situs pelanggaran (untuk memperbaiki)

Metrik (semua dihitung dengan AST/regex lokal, tanpa impor kode produksi; < 5 detik):
  G1  situs tulis transisi `status` tanpa CAS: update_one/update_many/find_one_and_update dengan `$set.status`
      (literal) yang filternya hanya id/_id/deleted_at/doc_no (tanpa kondisi status/qty/saldo). Pakai
      core.claims.claim_transition / `$inc` bersyarat sebagai gantinya.  [services/ + routers/]
  G2  `except Exception` (atau bare) yang MENELAN galat posting jurnal: blok try memanggil fungsi posting jurnal
      (`*post*journal*`, `post_for_*`, `_post_*je*`) dan handler tidak me-raise (pola R1-08).  [services/]
  G3  route ber-path-param yang hanya `Depends(current_user)` tanpa require_perm/require_any_perm (di dekorator,
      argumen, atau APIRouter), selain DAFTAR_PUTIH_G3.  [routers/]
  G4  kode akun COA literal 4 digit di services/ (nilai kunci *code*, argumen fungsi *coa*/*account*, perbandingan
      `.code ==`). Pakai gl_mapping / resolve_*.  [services/]

Aturan ratchet: angka NAIK = gagal. Angka TURUN = lulus tetapi baseline harus diperbarui (jalankan --update-baseline
lalu commit) supaya perbaikan tidak bisa mundur lagi.
"""
from __future__ import annotations

import argparse
import ast
import json
import os
import re
import sys

REPO = os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", ".."))
BACKEND = os.path.join(REPO, "backend")
BASELINE = os.path.join(BACKEND, "tests", "audit_gates_baseline.json")

# Route login-saja yang disengaja (path-param, hanya butuh sesi): "<berkas router>::<fungsi>" + alasan.
DAFTAR_PUTIH_G3: dict[str, str] = {
    # P1-16 / S-33 (B2): rute pribadi — pemiliknya diperiksa di service (bukan izin peran)
    "approvals.py::revoke_delegation": "hanya delegator (delegations.revoke_delegation)",
    "leave.py::leave_summary": "karyawan sendiri / HR dalam lingkup (_assert_can_view_employee_leave)",
    "leave.py::get_leave": "karyawan sendiri / HR dalam lingkup (_assert_can_view_employee_leave)",
    "leave.py::update_leave": "pemilik / HR dalam lingkup (leave_service._assert_can_manage_leave)",
    "leave.py::delete_leave": "pemilik / HR dalam lingkup (leave_service._assert_can_manage_leave)",
    "leave.py::submit_leave": "pemilik / HR dalam lingkup (leave_service._assert_can_manage_leave)",
    "leave.py::cancel_leave": "pemilik / HR dalam lingkup (leave_service._assert_can_manage_leave)",
    "me.py::me_payslip": "slip gaji milik sendiri (self_service.my_payslip)",
    "me.py::me_cancel_reimbursement": "pengajuan milik sendiri (self_service.cancel_my)",
    "me.py::me_cancel_overtime": "pengajuan milik sendiri (self_service.cancel_my)",
    "notifications.py::mark_read": "notifikasi milik sendiri (filter user_id)",
    "uploads.py::get_meta": "pengunggah / izin domain entitas sumber (_assert_can_access_attachment)",
    "uploads.py::link": "pengunggah / izin domain entitas sumber (upload_service.link_attachment)",
    "uploads.py::delete_file": "pengunggah / super (upload_service.delete_attachment)",
    "uploads.py::serve_file": "pengunggah / izin domain entitas sumber (_assert_can_access_attachment)",
    "user_preferences.py::list_presets": "katalog preset dasbor statis (tanpa data)",
    "master.py::list_entity": "master referensi untuk semua modul; karyawan dilingkup toko + disamarkan",
    "master.py::get_entity": "master referensi untuk semua modul; karyawan dilingkup toko + disamarkan",
}

_NON_CAS_KEYS = {"id", "_id", "deleted_at", "doc_no"}
_UPD_OPS = {"update_one", "update_many", "find_one_and_update"}
_POST_RE = re.compile(r"(post\w*journal|journal\w*post|post_for_|_post_\w*je\b|post_je|post_.*_je\b)", re.I)
_CODE4 = re.compile(r"^[1-9]\d{3}$")


def _files(sub: str):
    base = os.path.join(BACKEND, sub)
    for d, _dirs, fs in os.walk(base):
        if "__pycache__" in d:
            continue
        for f in sorted(fs):
            if f.endswith(".py"):
                yield os.path.join(d, f)


def _parse(path: str):
    try:
        with open(path, encoding="utf-8") as fh:
            return ast.parse(fh.read(), filename=path)
    except SyntaxError:
        return None


def _rel(p: str) -> str:
    return os.path.relpath(p, BACKEND)


def _dict_keys(node) -> set | None:
    if not isinstance(node, ast.Dict):
        return None
    return {k.value for k in node.keys if isinstance(k, ast.Constant) and isinstance(k.value, str)}


def _sets_status(upd) -> bool:
    if not isinstance(upd, ast.Dict):
        return False
    for k, v in zip(upd.keys, upd.values):
        if isinstance(k, ast.Constant) and k.value == "$set":
            keys = _dict_keys(v)
            if keys and "status" in keys:
                return True
    return False


def g1() -> list[str]:
    out = []
    for sub in ("services", "routers"):
        for p in _files(sub):
            tree = _parse(p)
            if not tree:
                continue
            for n in ast.walk(tree):
                if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute) and n.func.attr in _UPD_OPS and len(n.args) >= 2:
                    keys = _dict_keys(n.args[0])
                    if keys is None or not keys or not keys <= _NON_CAS_KEYS:
                        continue
                    if _sets_status(n.args[1]):
                        out.append(f"{_rel(p)}:{n.lineno}")
    return sorted(out)


def _calls_post(body) -> bool:
    for stmt in body:
        for n in ast.walk(stmt):
            if isinstance(n, ast.Call):
                f = n.func
                name = f.attr if isinstance(f, ast.Attribute) else getattr(f, "id", "")
                if name and _POST_RE.search(name):
                    return True
    return False


def g2() -> list[str]:
    out = []
    for p in _files("services"):
        tree = _parse(p)
        if not tree:
            continue
        for n in ast.walk(tree):
            if not isinstance(n, ast.Try):
                continue
            if not _calls_post(n.body):
                continue
            for h in n.handlers:
                broad = h.type is None or (isinstance(h.type, ast.Name) and h.type.id in ("Exception", "BaseException"))
                if broad and not any(isinstance(x, ast.Raise) for s in h.body for x in ast.walk(s)):
                    out.append(f"{_rel(p)}:{h.lineno}")
    return sorted(out)


_ROUTE_METHODS = {"get", "post", "put", "patch", "delete"}


def g3() -> list[str]:
    out = []
    for p in _files("routers"):
        with open(p, encoding="utf-8") as fh:
            src = fh.read()
        tree = _parse(p)
        if not tree:
            continue
        # APIRouter(..., dependencies=[...require_...]) melindungi seluruh berkas
        router_guarded = any(
            isinstance(n, ast.Call) and getattr(n.func, "id", getattr(n.func, "attr", "")) == "APIRouter"
            and "require_" in (ast.get_source_segment(src, n) or "")
            for n in ast.walk(tree))
        if router_guarded:
            continue
        for n in tree.body:
            if not isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            path = None
            deco_txt = ""
            for d in n.decorator_list:
                if isinstance(d, ast.Call) and isinstance(d.func, ast.Attribute) and d.func.attr in _ROUTE_METHODS and d.args \
                        and isinstance(d.args[0], ast.Constant) and isinstance(d.args[0].value, str):
                    path = d.args[0].value
                    deco_txt = ast.get_source_segment(src, d) or ""
            if path is None or "{" not in path:
                continue
            args_txt = " ".join(ast.get_source_segment(src, d) or "" for d in (n.args.defaults + n.args.kw_defaults) if d is not None)
            txt = deco_txt + " " + args_txt
            if "require_" in txt:
                continue
            if "Depends(current_user" not in txt and "Depends(get_current_user" not in txt:
                continue
            key = f"{os.path.basename(p)}::{n.name}"
            if key in DAFTAR_PUTIH_G3:
                continue
            out.append(f"{_rel(p)}:{n.lineno} {n.name} {path}")
    return sorted(out)


def g4() -> list[str]:
    out = []
    for p in _files("services"):
        tree = _parse(p)
        if not tree:
            continue
        hits: set[int] = set()
        for n in ast.walk(tree):
            if isinstance(n, ast.Dict):
                for k, v in zip(n.keys, n.values):
                    if isinstance(k, ast.Constant) and isinstance(k.value, str) and "code" in k.value.lower() \
                            and isinstance(v, ast.Constant) and isinstance(v.value, str) and _CODE4.match(v.value):
                        hits.add(v.lineno)
            elif isinstance(n, ast.Call):
                f = n.func
                name = (f.attr if isinstance(f, ast.Attribute) else getattr(f, "id", "")).lower()
                if "coa" in name or "account" in name:
                    for a in list(n.args) + [kw.value for kw in n.keywords]:
                        if isinstance(a, ast.Constant) and isinstance(a.value, str) and _CODE4.match(a.value):
                            hits.add(a.lineno)
            elif isinstance(n, ast.Compare):
                parts = [n.left] + n.comparators
                has_code = any(isinstance(x, ast.Attribute) and "code" in x.attr.lower()
                               or (isinstance(x, ast.Subscript) and isinstance(x.slice, ast.Constant)
                                   and isinstance(x.slice.value, str) and "code" in x.slice.value.lower()) for x in parts)
                if has_code:
                    for x in parts:
                        if isinstance(x, ast.Constant) and isinstance(x.value, str) and _CODE4.match(x.value):
                            hits.add(x.lineno)
        out += [f"{_rel(p)}:{ln}" for ln in sorted(hits)]
    return sorted(out)


GATES = {
    "G1": ("transisi status tanpa CAS", g1),
    "G2": ("except Exception menelan galat posting jurnal", g2),
    "G3": ("route path-param hanya current_user (tanpa require_perm)", g3),
    "G4": ("kode akun COA literal di services/", g4),
}


def compute() -> dict:
    return {k: fn() for k, (_d, fn) in GATES.items()}


def load_baseline() -> dict:
    with open(BASELINE, encoding="utf-8") as fh:
        return json.load(fh)["metrics"]


def write_baseline(res: dict) -> None:
    data = {
        "_catatan": "Ratchet audit data (T2). Angka hanya boleh turun. Perbarui: python3 scripts/audit_data/gates.py --update-baseline",
        "metrics": {k: len(v) for k, v in res.items()},
        "deskripsi": {k: GATES[k][0] for k in GATES},
    }
    with open(BASELINE, "w", encoding="utf-8") as fh:
        json.dump(data, fh, indent=2, ensure_ascii=False)
        fh.write("\n")


def compare(res: dict, base: dict) -> tuple[list[str], list[str]]:
    naik, turun = [], []
    for k in GATES:
        n, b = len(res[k]), base.get(k)
        if b is None:
            naik.append(f"{k}: tidak ada di baseline (sekarang {n}) — jalankan --update-baseline")
        elif n > b:
            naik.append(f"{k} ({GATES[k][0]}): NAIK {b} -> {n}. Perbaiki pelanggaran baru (lihat: gates.py --list {k}); "
                        "jangan menaikkan baseline kecuali ada keputusan tertulis.")
        elif n < b:
            turun.append(f"{k} ({GATES[k][0]}): turun {b} -> {n}. Kunci perbaikan: python3 scripts/audit_data/gates.py "
                         "--update-baseline lalu commit backend/tests/audit_gates_baseline.json")
    return naik, turun


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--update-baseline", action="store_true")
    ap.add_argument("--list", metavar="G", help="cetak daftar situs untuk satu gerbang (G1..G4)")
    a = ap.parse_args()
    res = compute()
    if a.list:
        print("\n".join(res[a.list.upper()]))
        return 0
    if a.update_baseline:
        write_baseline(res)
        print("baseline ditulis:", {k: len(v) for k, v in res.items()})
        return 0
    naik, turun = compare(res, load_baseline())
    for k in GATES:
        print(f"{k} {GATES[k][0]}: {len(res[k])}")
    for m in turun:
        print("INFO", m)
    for m in naik:
        print("GAGAL", m)
    return 1 if naik else 0


if __name__ == "__main__":
    sys.exit(main())
