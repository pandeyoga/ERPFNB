#!/usr/bin/env python3
"""Gerbang CI "ratchet" audit data (T2) — metrik statis G1..G19 vs baseline ter-commit.

Pemakaian (dari akar repo):
    python3 scripts/audit_data/gates.py                    # cetak metrik + banding baseline (exit 1 bila ada yang NAIK)
    python3 scripts/audit_data/gates.py --update-baseline  # tulis ulang backend/tests/audit_gates_baseline.json
    python3 scripts/audit_data/gates.py --list G1          # daftar situs pelanggaran (untuk memperbaiki)

Metrik (semua dihitung dengan AST/regex lokal, tanpa impor kode aplikasi — kecuali registri data murni
`core/collections.py`; offline, deterministik, < 10 detik total):
  G1  situs tulis transisi `status` tanpa CAS: update_one/update_many/find_one_and_update dengan `$set.status`
      (literal) yang filternya hanya id/_id/deleted_at/doc_no (tanpa kondisi status/qty/saldo). Pakai
      core.claims.claim_transition / `$inc` bersyarat sebagai gantinya. Arsip `{deleted_at: None}` + `$set.deleted_at`
      dihitung CAS (klaim hapus atomik).  [services/ + routers/]
  G2  `except Exception` (atau bare) yang MENELAN galat posting jurnal: blok try memanggil fungsi posting jurnal
      (`*post*journal*`, `post_for_*`, `_post_*je*`) dan handler tidak me-raise (pola R1-08).  [services/]
  G3  route ber-path-param yang hanya `Depends(current_user)` tanpa require_perm/require_any_perm (di dekorator,
      argumen, atau APIRouter), selain DAFTAR_PUTIH_G3.  [routers/]
  G4  kode akun COA literal 4 digit di services/ (nilai kunci *code*, argumen fungsi *coa*/*account*, perbandingan
      `.code ==`). Pakai gl_mapping / resolve_*.  [services/]
  --- P1-18 (L-22..L-24, L-26; KP-13) — penomoran mengikuti tabel T2 laporan 2026-12-12-audit-data-lanjutan.md ---
  G5  koleksi uang/pajak/audit (registri `LEGAL_HOLD`) tanpa index UNIK kunci bisnis (selain id/_id/doc_no) di
      create_index/_unique_or_warn/unique_partial. Pengecualian beralasan: G5_TANPA_KUNCI_BISNIS. (L-36, R1-07)
  G6  penulis status di luar pemilik: `$set` status/`*_status` (update_*/find_one_and_update) atau
      claim_transition/claimed/release_claim pada koleksi ber-`owners` dari berkas di luar owners/TOOLING_PATHS;
      tulisan status ke koleksi DINAMIS (`db[var]` tak terselesaikan) juga dihitung. (L-24, R1-03)
  G7  index unik parsial dekoratif: nilai literal di partialFilterExpression (mis. status) yang tidak pernah muncul
      sebagai literal di berkas penulis/pemilik koleksi itu → constraint tidak berlaku. (L-07, R1-07)
  G8  router mengakses DB langsung (`db.<koleksi>.<op>(` / `get_db()[..]` di routers/) — bukan lewat service. (De3)
  G9  route tulis (POST/PUT/PATCH) dengan body mentah dict/Any (bukan model Pydantic) — pintu mass-assignment
      body → `$set`. (L-39, R1-16; diturunkan P1-10)
  G10 berkas tes offline (tanpa server/MongoDB nyata) yang TIDAK dijalankan job "Tes offline" di
      .github/workflows/ci.yml. Tes live dikenali dari fixture http/BASE_URL/MongoClient. (L-22, R1-02)
  G11 route POST uang tanpa idempotensi (handler tidak memakai core.idempotency / middleware). (L-09, R1-04)
  G12 route POST uang tanpa tes konkurensi (tidak ada berkas tes ber-`race(`/`yield_db_ops`/`asyncio.gather(` yang
      memanggil fungsi layanannya atau path-nya). (L-05..L-08)
      Daftar route uang G11/G12: `backend/core/money_routes.py::MONEY_ROUTES` bila ada (literal: "POST /api/x",
      ("POST", "/api/x"), atau pola fnmatch), selain itu heuristik izin tulis uang (G11_PERM_UANG) / kata kunci path.
  G13 ADR: modul inti uang (MODUL_INTI_UANG) yang tidak tercakup baris `Kode:` ADR mana pun di docs/adr/, rujukan
      Kode ke berkas yang tidak ada, ADR tanpa bagian wajib/terlalu panjang/tidak terdaftar di README. Perubahan
      modul inti di PR → peringatan bila deskripsi PR tidak menyebut ADR-nya (scripts/audit_data/pr_size.py). (L-26)
  G14 ukuran PR jalur uang: pemeriksaan PR (scripts/audit_data/pr_size.py, CI pull_request) terpasang & daftar path
      uangnya (PR_UANG_PATHS) tidak basi. Angka = masalah konfigurasi. Batas: PR_BATAS_BERKAS / PR_BATAS_BARIS. (L-23)
  G15 CLAUDE.md: semua path/berkas yang disebut ada, dan aturan data inti (ATURAN_INTI_CLAUDE) tercantum. (L-23, Pr1)
  --- P3 (ADR-0012 integer sen, docs/money/RENCANA_INTEGER_SEN.md §7; detektor di scripts/audit_data/money_fields.py) ---
  G16 aritmetika float pada uang: `float(` / `round(…, 2)` yang argumennya atau targetnya nama field uang
      (`money_fields.is_money`) [services/ + routers/]; `core/money.py` dikecualikan. (money_fields.g16_sites)
  G17 tulis-ganda tidak lengkap di koleksi sen (kunci `MONEY_SPEC` di backend/services/_money/spec.py; berkas tidak ada
      = belum ada koleksi sen = 0; tidak terbaca = pelanggaran): situs tulis yang mengisi `f` tanpa `f_sen` atau
      sebaliknya (insert/replace/`$set`/`$setOnInsert`/`$push`/pipeline/bulk), `$inc`/`$mul` pada field uang (pakai
      money.inc_pipeline), dokumen/update/isi array tak terlacak (spread parameter, fungsi modul lain). Pembungkus dari
      core.money / services._money dipercaya. [core services routers utils repositories seed]
  G18 baca rupiah lama di koleksi sen: `$sum` dan perbandingan `$gt/$gte/$lt/$lte` (filter, `$match`, `$expr`/`$cond`)
      pada `f` tanpa sufiks `_sen`; plus konversi sen manual di luar core/money.py (`x_sen / 100`, `… * 100` ke
      `*_sen`, `int(round(uang * 100))`). `$inc` pada field rupiah dihitung di G17 saja (tidak ganda). Persentase
      `nominal * tarif / 100` bukan konversi sen (G16/money.pct). (money_fields.sen_sites)
  --- P4 (F8 bertahap, ADR-0015: uang dibaca dari `_sen`, cermin tetap ditulis) ---
  G19 referensi sisi-Mongo ke CERMIN rupiah koleksi sen di luar G18 (server membaca cermin tersimpan; hidrasi
      `core/money_guard` hanya untuk dokumen hasil baca): filter kesamaan/`$in`/`$nin`/`$ne`/`$exists`/... pada cermin,
      kunci sort (kursor `.sort`, `sort=`, `$sort`), proyeksi yang menyertakan cermin tanpa `_sen`-nya, `distinct`
      cermin, dan `"$<cermin>"` di tahap aggregate/`$expr` selain `$sum`/perbandingan G18 (`$project/$group/$first/
      $max/$avg/$addFields/$cond/$eq`...). Tahap sesudah `$group/$project/$replaceRoot` = field hasil hitung (tidak
      dihitung). (money_fields.sen_sites with_g19)
      Pengecualian G16–G19 beralasan: komentar `# money-ok: alasan` di baris itu / tepat di atas pernyataannya.

Aturan ratchet: angka NAIK = gagal. Angka TURUN = lulus tetapi baseline harus diperbarui (jalankan --update-baseline
lalu commit) supaya perbaikan tidak bisa mundur lagi. Mengubah DEFINISI gerbang (mis. core/money_routes.py baru)
= keputusan tertulis: perbarui baseline sekali dan sebut di pesan commit.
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
    "me.py::me_cancel_advance": "kasbon milik sendiri (advances.cancel_own_advance: 404 bila bukan karyawannya; uji test_uat_r.py r8)",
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


_CACHE: dict = {}


def _src(path: str) -> str:
    """Isi berkas (cache per path+mtime+ukuran — satu jalan gates membaca tiap berkas sekali)."""
    try:
        st = os.stat(path)
    except OSError:
        return ""
    key = ("src", path, st.st_mtime_ns, st.st_size)
    if key not in _CACHE:
        with open(path, encoding="utf-8", errors="replace") as fh:
            _CACHE[key] = fh.read()
    return _CACHE[key]


def _kids(n) -> tuple:
    """`ast.iter_child_nodes`, disimpan di simpulnya: pohon yang sama ditelusuri belasan kali oleh gerbang G1..G19."""
    try:
        return n._kids
    except AttributeError:
        n._kids = out = tuple(ast.iter_child_nodes(n))
        return out


def _walk(n):
    """`ast.walk` (urutan sama) di atas `_kids`."""
    todo = [n]
    for x in todo:              # daftar bertambah selama ditelusuri = antrean BFS
        todo.extend(_kids(x))
        yield x


def _parse(path: str):
    try:
        st = os.stat(path)
    except OSError:
        return None
    key = ("ast", path, st.st_mtime_ns, st.st_size)
    if key not in _CACHE:
        try:
            _CACHE[key] = ast.parse(_src(path), filename=path)
        except SyntaxError:
            _CACHE[key] = None
    return _CACHE[key]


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


def _soft_delete_cas(flt, upd) -> bool:
    """Filter `deleted_at: None` + `$set.deleted_at` = klaim arsip atomik (hanya satu penghapus yang cocok), bukan
    transisi status tanpa CAS — status ikut ditulis hanya sebagai label arsip (P1-7: perbaikan sempit positif palsu G1)."""
    if not isinstance(flt, ast.Dict) or not isinstance(upd, ast.Dict):
        return False
    pinned = any(isinstance(k, ast.Constant) and k.value == "deleted_at" and isinstance(v, ast.Constant) and v.value is None
                 for k, v in zip(flt.keys, flt.values))
    if not pinned:
        return False
    return any(isinstance(k, ast.Constant) and k.value == "$set" and "deleted_at" in (_dict_keys(v) or set())
               for k, v in zip(upd.keys, upd.values))


def g1() -> list[str]:
    out = []
    for sub in ("services", "routers"):
        for p in _files(sub):
            tree = _parse(p)
            if not tree:
                continue
            for n in _walk(tree):
                if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute) and n.func.attr in _UPD_OPS and len(n.args) >= 2:
                    keys = _dict_keys(n.args[0])
                    if keys is None or not keys or not keys <= _NON_CAS_KEYS:
                        continue
                    if _sets_status(n.args[1]) and not _soft_delete_cas(n.args[0], n.args[1]):
                        out.append(f"{_rel(p)}:{n.lineno}")
    return sorted(out)


def _calls_post(body) -> bool:
    for stmt in body:
        for n in _walk(stmt):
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
        for n in _walk(tree):
            if not isinstance(n, ast.Try):
                continue
            if not _calls_post(n.body):
                continue
            for h in n.handlers:
                broad = h.type is None or (isinstance(h.type, ast.Name) and h.type.id in ("Exception", "BaseException"))
                if broad and not any(isinstance(x, ast.Raise) for s in h.body for x in _walk(s)):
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
            for n in _walk(tree))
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
        for n in _walk(tree):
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


# ══ P1-18: G5–G15 ═══════════════════════════════════════════════════════════════════════════════════════════════
# Infrastruktur bersama: resolusi nama koleksi statis (db.x / db["x"] / db[KONST] / db[var loop literal]), index unik,
# situs tulis, dan route FastAPI. Semua heuristik sengaja sederhana & deterministik; daftar situs (`--list Gn`) adalah
# alat kerja, bukan bukti formal.

_DB_NAMES = {"db", "_db", "database", "mdb", "db_ref"}
_NOT_COLL = {"command", "client", "name", "list_collection_names", "get_collection", "create_collection",
             "drop_collection", "aggregate", "watch", "with_options", "codec_options"}
_WRITE_OPS = {"insert_one", "insert_many", "update_one", "update_many", "replace_one", "find_one_and_update",
              "find_one_and_replace", "find_one_and_delete", "delete_one", "delete_many", "bulk_write"}
_STATUS_UPD_OPS = {"update_one", "update_many", "find_one_and_update"}
_CLAIM_FUNCS = {"claim_transition", "claimed", "release_claim"}
# Operasi koleksi yang dihitung G8 (selaras semgrep r6-a-router-direct-db)
_G8_OPS = {"find", "find_one", "insert_one", "insert_many", "update_one", "update_many", "delete_one", "delete_many",
           "replace_one", "aggregate", "count_documents", "distinct", "find_one_and_update", "find_one_and_delete",
           "bulk_write", "create_index"}
_IDENTITY_FIELDS = {"id", "_id", "doc_no"}


def _fn_name(f) -> str:
    return f.attr if isinstance(f, ast.Attribute) else (f.id if isinstance(f, ast.Name) else "")


def _rel_b(path: str) -> str:
    return os.path.relpath(path, BACKEND).replace(os.sep, "/")


def _rel_r(path: str) -> str:
    return os.path.relpath(path, REPO).replace(os.sep, "/")


def _plit(node, consts: dict | None = None):
    """Evaluasi literal parsial: Constant/Tuple/List/Set/Dict; Name → konstanta modul; bagian lain → None."""
    if isinstance(node, ast.Constant):
        return node.value
    if isinstance(node, (ast.Tuple, ast.List, ast.Set)):
        return tuple(_plit(e, consts) for e in node.elts)
    if isinstance(node, ast.Dict):
        return {(_plit(k, consts) if k is not None else None): _plit(v, consts) for k, v in zip(node.keys, node.values)}
    if isinstance(node, ast.Name) and consts is not None:
        return consts.get(node.id)
    if isinstance(node, ast.Call) and _fn_name(node.func) in ("frozenset", "set", "tuple", "list") and node.args:
        return _plit(node.args[0], consts)
    return None


def _module_consts(tree) -> dict:
    out: dict = {}
    for n in tree.body:
        if isinstance(n, ast.Assign) and len(n.targets) == 1 and isinstance(n.targets[0], ast.Name):
            out[n.targets[0].id] = _plit(n.value, out)
        elif isinstance(n, ast.AnnAssign) and isinstance(n.target, ast.Name) and n.value is not None:
            out[n.target.id] = _plit(n.value, out)
    return out


def _own_nodes(scope):
    """Node milik lingkup ini (modul/fungsi) tanpa masuk ke fungsi bersarang (fungsi itu lingkup sendiri)."""
    stack = list(_kids(scope))
    while stack:
        n = stack.pop()
        yield n
        if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        stack.extend(_kids(n))


def _walk_env(scope, env: dict, consts: dict):
    """(node, env) milik lingkup ini; di dalam badan `for x in <literal>` nama x hanya bernilai elemen loop itu
    (bukan gabungan semua loop di fungsi)."""
    stack = [(c, env) for c in _kids(scope)]
    while stack:
        n, e = stack.pop()
        yield n, e
        if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        if isinstance(n, (ast.For, ast.AsyncFor)):
            items = _plit(n.iter, consts)
            b: dict = {}
            if isinstance(items, tuple):
                _bind(n.target, items, b)
            if b:
                inner = {**e, **b}
                stack.extend((c, inner) for c in n.body)
                stack.extend((c, e) for c in [n.target, n.iter] + n.orelse)
                continue
        stack.extend((c, e) for c in _kids(n))


def _bind(target, items, env) -> None:
    if isinstance(target, ast.Name):
        for it in items:
            if isinstance(it, str):
                env.setdefault(target.id, set()).add(it)
    elif isinstance(target, (ast.Tuple, ast.List)):
        for i, el in enumerate(target.elts):
            if isinstance(el, ast.Name):
                for it in items:
                    if isinstance(it, tuple) and len(it) > i and isinstance(it[i], str):
                        env.setdefault(el.id, set()).add(it[i])


def _scope_env(scope, consts: dict) -> dict:
    """Nilai string yang mungkin untuk tiap nama: konstanta modul + variabel loop atas literal + `x = "str"`.

    Lingkup modul hanya melihat pernyataan tingkat modul; lingkup fungsi melihat seluruh badannya."""
    env = {k: {v} for k, v in consts.items() if isinstance(v, str)}
    is_mod = isinstance(scope, ast.Module)
    for n in (_own_nodes(scope) if is_mod else _walk(scope)):
        if isinstance(n, (ast.For, ast.AsyncFor)):
            items = _plit(n.iter, consts)
            if isinstance(items, tuple):
                _bind(n.target, items, env)
        elif not is_mod and isinstance(n, ast.Assign) and len(n.targets) == 1 and isinstance(n.targets[0], ast.Name) \
                and isinstance(n.value, ast.Constant) and isinstance(n.value.value, str):
            env.setdefault(n.targets[0].id, set()).add(n.value.value)
    return env


def _scopes(tree):
    """[(lingkup, env, dict_assigns, sub_keys, alias_koleksi, konstanta)] untuk modul + setiap fungsi (sekali per pohon)."""
    key = ("scopes", id(tree))
    hit = _CACHE.get(key)
    if hit is not None and hit[0] is tree:
        return hit[1]
    consts = _module_consts(tree)
    menv = _scope_env(tree, consts)
    mdict = _dict_assigns(tree)
    out = [(tree, menv, mdict, _sub_keys(tree), _coll_aliases(tree, menv), consts)]
    for fn in _walk(tree):
        if isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef)):
            env = {k: set(v) for k, v in menv.items()}
            for k, v in _scope_env(fn, consts).items():
                env.setdefault(k, set()).update(v)
            out.append((fn, env, _dict_assigns(fn, mdict), _sub_keys(fn), _coll_aliases(fn, env), consts))
    _CACHE[key] = (tree, out)
    return out


def _dict_assigns(scope, base: dict | None = None) -> dict:
    """nama → daftar ast.Dict yang pernah di-assign ke nama itu di lingkup ini (+ dasar modul)."""
    out = {k: list(v) for k, v in (base or {}).items()}
    for n in _own_nodes(scope):
        tgt, val = None, None
        if isinstance(n, ast.Assign) and len(n.targets) == 1 and isinstance(n.targets[0], ast.Name):
            tgt, val = n.targets[0].id, n.value
        elif isinstance(n, ast.AnnAssign) and isinstance(n.target, ast.Name):
            tgt, val = n.target.id, n.value
        if tgt and isinstance(val, ast.Dict):
            out.setdefault(tgt, []).append(val)
    return out


def _sub_keys(scope) -> dict:
    """nama → kunci string yang ditulis lewat `x["k"] = ...` atau `x.update({...}/k=...)` di lingkup ini."""
    out: dict = {}
    for n in _own_nodes(scope):
        if isinstance(n, ast.Assign):
            for t in n.targets:
                if isinstance(t, ast.Subscript) and isinstance(t.value, ast.Name) and isinstance(t.slice, ast.Constant) \
                        and isinstance(t.slice.value, str):
                    out.setdefault(t.value.id, set()).add(t.slice.value)
        elif isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute) and n.func.attr in ("update", "setdefault") \
                and isinstance(n.func.value, ast.Name):
            keys = out.setdefault(n.func.value.id, set())
            if n.func.attr == "setdefault" and n.args and isinstance(n.args[0], ast.Constant):
                keys.add(n.args[0].value)
            for a in n.args if n.func.attr == "update" else ():
                if isinstance(a, ast.Dict):
                    keys |= {k.value for k in a.keys if isinstance(k, ast.Constant) and isinstance(k.value, str)}
            keys |= {kw.arg for kw in n.keywords if kw.arg}
    return out


def _is_db(e) -> bool:
    if isinstance(e, ast.Name):
        return e.id in _DB_NAMES
    if isinstance(e, ast.Call):
        return _fn_name(e.func) == "get_db"
    if isinstance(e, ast.Attribute):
        return isinstance(e.value, ast.Name) and e.value.id == "self" and e.attr in ("db", "_db")
    return False


def _str_values(node, env) -> list[str]:
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return [node.value]
    if isinstance(node, ast.Name):
        return sorted(env.get(node.id, ()))
    return []


def _coll_aliases(scope, env) -> dict:
    """`col = db.x` / `col = db[nama]` di lingkup ini → nama variabel → ekspresi koleksinya."""
    out = {}
    for n in _own_nodes(scope):
        if isinstance(n, ast.Assign) and len(n.targets) == 1 and isinstance(n.targets[0], ast.Name) \
                and _coll_names(n.value, env) is not None:
            out[n.targets[0].id] = n.value
    return out


def _coll_names(recv, env, aliases: dict | None = None) -> list[str] | None:
    """None = bukan ekspresi koleksi; [] = koleksi DINAMIS (nama tidak bisa diselesaikan statis)."""
    if aliases and isinstance(recv, ast.Name) and recv.id in aliases:
        return _coll_names(aliases[recv.id], env)
    if isinstance(recv, ast.Attribute) and _is_db(recv.value) and recv.attr not in _NOT_COLL:
        return [recv.attr]
    if isinstance(recv, ast.Subscript) and _is_db(recv.value):
        return _str_values(recv.slice, env)
    if isinstance(recv, ast.Call) and isinstance(recv.func, ast.Attribute) and recv.func.attr == "get_collection" \
            and _is_db(recv.func.value) and recv.args:
        return _str_values(recv.args[0], env)
    return None


def _kw(call) -> dict:
    return {k.arg: k.value for k in call.keywords if k.arg}


def _key_fields(node, env) -> tuple:
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return (node.value,)
    if isinstance(node, ast.Name):
        return tuple(sorted(env.get(node.id, ())))
    if isinstance(node, (ast.List, ast.Tuple)):
        out = []
        for e in node.elts:
            if isinstance(e, ast.Tuple) and e.elts and isinstance(e.elts[0], ast.Constant) and isinstance(e.elts[0].value, str):
                out.append(e.elts[0].value)
            elif isinstance(e, ast.Constant) and isinstance(e.value, str):
                out.append(e.value)
        return tuple(out)
    return ()


def _resolve_dict(node, dict_assigns) -> list:
    if isinstance(node, ast.Dict):
        return [node]
    if isinstance(node, ast.Name):
        return list(dict_assigns.get(node.id, ()))
    return []


_SCAN_APP = ("core", "services", "routers", "utils", "repositories")


def _app_files():
    for sub in _SCAN_APP:
        yield from _files(sub)


def _registry():
    """Registri koleksi (`backend/core/collections.py`, modul data murni tanpa impor aplikasi) dimuat per path."""
    import importlib.util
    path = os.path.join(BACKEND, "core", "collections.py")
    st = os.stat(path)
    key = ("reg", path, st.st_mtime_ns, st.st_size)
    if key not in _CACHE:
        spec = importlib.util.spec_from_file_location(f"_gates_registry_{abs(hash(path))}", path)
        mod = importlib.util.module_from_spec(spec)
        sys.modules[spec.name] = mod  # dataclass butuh modulnya terdaftar saat dieksekusi
        try:
            spec.loader.exec_module(mod)
        finally:
            sys.modules.pop(spec.name, None)
        _CACHE[key] = mod
    return _CACHE[key]


def _app_fingerprint() -> tuple:
    out = []
    for p in _app_files():
        try:
            st = os.stat(p)
        except OSError:
            continue
        out.append((p, st.st_mtime_ns, st.st_size))
    return tuple(out)


def _memo(name: str, fn):
    key = (name, BACKEND, _app_fingerprint())
    if key not in _CACHE:
        _CACHE[key] = fn()
    return _CACHE[key]


def _unique_indexes() -> list[dict]:
    """Index UNIK yang dideklarasikan di kode aplikasi: {coll, fields, partial (ast.Dict|None|'dinamis'), file, line}."""
    return _memo("uidx", _unique_indexes_scan)


def _unique_indexes_scan() -> list[dict]:
    out = []
    synthetic_not_deleted = ast.parse('{"deleted_at": None}', mode="eval").body
    for p in _app_files():
        tree = _parse(p)
        if not tree:
            continue
        for scope, env0, dassign, _sk, calias, consts in _scopes(tree):
            for n, env in _walk_env(scope, env0, consts):
                if not isinstance(n, ast.Call):
                    continue
                name, kw = _fn_name(n.func), _kw(n)
                if name == "create_index" and isinstance(n.func, ast.Attribute):
                    if not (isinstance(kw.get("unique"), ast.Constant) and kw["unique"].value is True):
                        continue
                    colls = _coll_names(n.func.value, env, calias)
                    fields = _key_fields(n.args[0] if n.args else kw.get("keys"), env)
                    partial = kw.get("partialFilterExpression")
                elif name == "_unique_or_warn" and n.args:
                    colls = _coll_names(n.args[0], env, calias)
                    fields = _key_fields(n.args[1] if len(n.args) > 1 else kw.get("keys"), env)
                    partial = n.args[3] if len(n.args) > 3 else kw.get("partial")
                elif name == "unique_partial" and len(n.args) >= 2:  # helper lokal core/db.ensure_indexes
                    colls = _str_values(n.args[0], env)
                    fields = tuple(_str_values(n.args[1], env))
                    partial = synthetic_not_deleted
                else:
                    continue
                if not colls:
                    continue
                if partial is not None:
                    dicts = _resolve_dict(partial, dassign)
                    partial = dicts[-1] if dicts else "dinamis"
                for c in colls:
                    out.append({"coll": c, "fields": fields, "partial": partial, "file": _rel_b(p), "line": n.lineno})
    return out


def _write_sites() -> list[dict]:
    """Situs tulis di kode aplikasi: {file, line, colls (list; [] = dinamis), op, status_fields, values}.

    `values` = literal string yang ditulis ke field status (untuk claim_transition/claimed: asal/antara/tujuan)."""
    return _memo("wsites", _write_sites_scan)


# ── Resolusi nama koleksi lewat peta konstanta (P3 / G6) ─────────────────────────────────────────────────────────
# Nama koleksi yang dibangun dari PETA KONSTANTA tetap bisa diperiksa statis: `MAP[x]` / `MAP.get(x)` (MAP = dict literal
# di modul ini atau diimpor dari modul backend), variabel lokal yang di-assign dari ekspresi itu, fungsi modul yang
# me-return-nya, dan atribut dataclass/NamedTuple (`spec.coll` dengan `spec: Spec`) = semua literal field itu di
# konstruktor `Spec(...)` modul yang sama. Hasilnya SEMUA nilai peta (asumsi konservatif). Satu bagian tak literal →
# tetap dinamis (fail-closed).
_RESOLVE_DEPTH = 4


def _module_file(mod: str, rel_from: str = "", level: int = 0) -> str | None:
    if level:
        base = os.path.dirname(os.path.join(BACKEND, rel_from))
        for _ in range(level - 1):
            base = os.path.dirname(base)
        parts = [base] + (mod.split(".") if mod else [])
    else:
        parts = [BACKEND] + mod.split(".")
    p = os.path.join(*parts)
    for cand in (p + ".py", os.path.join(p, "__init__.py")):
        if os.path.isfile(cand):
            return cand
    return None


def _resolve_ctx(tree, rel: str) -> dict:
    key = ("rctx", id(tree))
    hit = _CACHE.get(key)
    if hit is not None and hit[0] is tree:
        return hit[1]
    consts = dict(_module_consts(tree))
    mods: dict = {}
    for n in tree.body:
        if isinstance(n, ast.ImportFrom):
            src = _module_file(n.module or "", rel, n.level)
            for a in n.names:
                sub = _module_file(f"{n.module}.{a.name}" if n.module else a.name, rel, n.level)
                if sub:                              # `from services import modul` → modul
                    mods[a.asname or a.name] = sub
                elif src and (t := _parse(src)) is not None:
                    v = _module_consts(t).get(a.name)
                    if v is not None and (a.asname or a.name) not in consts:
                        consts[a.asname or a.name] = v
        elif isinstance(n, ast.Import):
            for a in n.names:
                sub = _module_file(a.name)
                if sub and a.asname:
                    mods[a.asname] = sub
    ctx = {"consts": consts, "mods": mods, "tree": tree,
           "funcs": {n.name: n for n in tree.body if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))},
           "classes": {n.name: n for n in tree.body if isinstance(n, ast.ClassDef)}}
    _CACHE[key] = (tree, ctx)
    return ctx


def _dict_of(node, ctx) -> dict | None:
    if isinstance(node, ast.Name):
        v = ctx["consts"].get(node.id)
        return v if isinstance(v, dict) else None
    if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name) and node.value.id in ctx["mods"]:
        t = _parse(ctx["mods"][node.value.id])
        v = _module_consts(t).get(node.attr) if t is not None else None
        return v if isinstance(v, dict) else None
    return None


def _dict_str_values(d: dict) -> set | None:
    vals = set(d.values())
    return vals if vals and all(isinstance(v, str) for v in vals) else None


def _field_literals(cls, field: str, ctx) -> set | None:
    """Literal field `field` di semua konstruktor `Cls(...)` modul (dataclass/NamedTuple: urutan field = urutan anotasi)."""
    order = [s.target.id for s in cls.body if isinstance(s, ast.AnnAssign) and isinstance(s.target, ast.Name)]
    if field not in order:
        return None
    idx, out = order.index(field), set()
    for n in _walk(ctx["tree"]):
        if isinstance(n, ast.Call) and isinstance(n.func, ast.Name) and n.func.id == cls.name:
            arg = next((k.value for k in n.keywords if k.arg == field), n.args[idx] if len(n.args) > idx else None)
            if not (isinstance(arg, ast.Constant) and isinstance(arg.value, str)):
                return None
            out.add(arg.value)
    return out or None


def _param_annotation(scope, name: str) -> str | None:
    if not isinstance(scope, (ast.FunctionDef, ast.AsyncFunctionDef)):
        return None
    a = scope.args
    for arg in a.posonlyargs + a.args + a.kwonlyargs:
        if arg.arg == name and arg.annotation is not None:
            ann = arg.annotation
            if isinstance(ann, ast.Constant) and isinstance(ann.value, str):
                return ann.value
            return ann.id if isinstance(ann, ast.Name) else None
    return None


def _resolve_strs(node, scope, ctx, depth: int = 0) -> set | None:
    """Himpunan nilai string yang mungkin untuk `node`; None = tidak bisa dipastikan statis."""
    if depth > _RESOLVE_DEPTH or node is None:
        return None
    if isinstance(node, ast.Constant):
        return {node.value} if isinstance(node.value, str) else None
    if isinstance(node, ast.IfExp):
        a, b = _resolve_strs(node.body, scope, ctx, depth + 1), _resolve_strs(node.orelse, scope, ctx, depth + 1)
        return a | b if a is not None and b is not None else None
    if isinstance(node, ast.Subscript):
        d = _dict_of(node.value, ctx)
        return _dict_str_values(d) if d is not None else None
    if isinstance(node, ast.Call):
        f = node.func
        if isinstance(f, ast.Attribute) and f.attr == "get" and (d := _dict_of(f.value, ctx)) is not None:
            vals = _dict_str_values(d)
            default = node.args[1] if len(node.args) > 1 else None
            if default is not None and not (isinstance(default, ast.Constant) and default.value is None):
                extra = _resolve_strs(default, scope, ctx, depth + 1)
                return vals | extra if vals is not None and extra is not None else None
            return vals
        if isinstance(f, ast.Name) and f.id in ctx["funcs"]:
            fn = ctx["funcs"][f.id]
            rets = [r.value for r in _own_nodes(fn) if isinstance(r, ast.Return) and r.value is not None]
            out: set = set()
            for r in rets:
                got = _resolve_strs(r, fn, ctx, depth + 1)
                if got is None:
                    return None
                out |= got
            return out or None
        return None
    if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name):
        cls = ctx["classes"].get(_param_annotation(scope, node.value.id) or "")
        return _field_literals(cls, node.attr, ctx) if cls is not None else None
    if isinstance(node, ast.Name):
        v = ctx["consts"].get(node.id)
        if isinstance(v, str):
            return {v}
        vals = [n.value for n in _own_nodes(scope) if isinstance(n, ast.Assign) and len(n.targets) == 1
                and isinstance(n.targets[0], ast.Name) and n.targets[0].id == node.id] if scope is not None else []
        if not vals:
            return None
        out = set()
        for v in vals:
            got = _resolve_strs(v, scope, ctx, depth + 1)
            if got is None:
                return None
            out |= got
        return out
    return None


def _write_sites_scan() -> list[dict]:
    out = []
    for p in _app_files():
        rel = _rel_b(p)
        if rel == "core/claims.py":  # mekanisme klaim generik — pemanggilnya yang dihitung
            continue
        tree = _parse(p)
        if not tree:
            continue
        rctx = _resolve_ctx(tree, rel)
        for scope, env0, dassign, subk, calias, consts in _scopes(tree):
            for n, env in _walk_env(scope, env0, consts):
                if not isinstance(n, ast.Call):
                    continue
                name = _fn_name(n.func)
                if name in _CLAIM_FUNCS and n.args:
                    kw = _kw(n)
                    field = kw["field"].value if isinstance(kw.get("field"), ast.Constant) else "status"
                    vals = set()
                    for a in n.args[2:]:
                        v = _plit(a)
                        vals |= {x for x in (v if isinstance(v, tuple) else (v,)) if isinstance(x, str)}
                    colls = _str_values(n.args[0], env) or sorted(_resolve_strs(n.args[0], scope, rctx) or ())
                    out.append({"file": rel, "line": n.lineno, "colls": colls, "op": name,
                                "status_fields": {field}, "values": vals})
                elif name in _WRITE_OPS and isinstance(n.func, ast.Attribute):
                    colls = _coll_names(n.func.value, env, calias)
                    if colls is None:
                        continue
                    if not colls and isinstance(n.func.value, ast.Subscript) and _is_db(n.func.value.value):
                        colls = sorted(_resolve_strs(n.func.value.slice, scope, rctx) or ())
                    sfields: set = set()
                    if name in _STATUS_UPD_OPS and len(n.args) >= 2:
                        for d in _resolve_dict(n.args[1], dassign):
                            for k, v in zip(d.keys, d.values):
                                if isinstance(k, ast.Constant) and k.value == "$set":
                                    sfields |= {f for f in _dict_keys_deep(v, dassign, subk) if _is_status_field(f)}
                    out.append({"file": rel, "line": n.lineno, "colls": colls, "op": name, "status_fields": sfields,
                                "values": set()})
    return out


def _dict_keys_deep(node, dassign, subk, depth: int = 0) -> set:
    keys: set = set()
    if depth > 3:
        return keys
    if isinstance(node, ast.Name):
        for d in dassign.get(node.id, ()):
            keys |= _dict_keys_deep(d, dassign, subk, depth + 1)
        keys |= subk.get(node.id, set())
    elif isinstance(node, ast.Dict):
        for k, v in zip(node.keys, node.values):
            if k is None:
                keys |= _dict_keys_deep(v, dassign, subk, depth + 1)
            elif isinstance(k, ast.Constant) and isinstance(k.value, str):
                keys.add(k.value)
    return keys


def _is_status_field(f: str) -> bool:
    last = f.rsplit(".", 1)[-1]
    return last == "status" or last.endswith("_status")


def _owned(rel: str, meta, reg) -> bool:
    return rel.startswith(tuple(meta.owners)) or rel.startswith(tuple(getattr(reg, "TOOLING_PATHS", ())))


# ── G5 ───────────────────────────────────────────────────────────────────────────────────────────────────────────
# Koleksi legal-hold yang SENGAJA tanpa kunci bisnis unik: "<koleksi>": "alasan" (ditinjau manusia; jangan diisi untuk
# menurunkan angka tanpa analisis — dokumen sama yang tercatat dua kali adalah akar L-07/L-12/L-36).
_G5_DOK_MANUAL = ("dokumen yang dibuat pengguna, bernomor seri (doc_no unik otomatis core/db._ensure_identity_indexes); "
                  "tidak ada nomor eksternal/kunci alami — dua pengajuan bernilai sama sah. Anti-ganda: Idempotency-Key "
                  "(route uang, core/idempotency.py) + klaim status atomik core/claims.py (P3 analisis penulis 2026-12-13)")
G5_TANPA_KUNCI_BISNIS: dict[str, str] = {
    "consent_ledger": "ledger peristiwa append-only (KP-23): tiap baris = satu peristiwa grant/withdraw/erase, unik oleh id; tidak ada kunci bisnis — peristiwa terbaru per subjek+tujuan yang berlaku (keputusan 2026-12-12)",
    # ── P3 (U2): analisis penulis tiap koleksi legal hold — kunci alami yang ada SUDAH di-index (core/db.py, G5 P3) ──
    "audit_log": "jejak audit append-only (core/audit.log): tiap baris = satu peristiwa; peristiwa sama boleh berulang "
                 "(dua edit identik), unik oleh id; dedup alarm memakai after.stamp di claim_sweeper",
    "inventory_movements": "buku besar mutasi stok (satu jalur tulis _inventory/valuation.record_movements, ADR-0004): satu "
                           "dokumen sumber menghasilkan banyak baris (item sama di beberapa baris, keluar+masuk transfer) "
                           "tanpa nomor baris; keunikan dijaga dokumen sumber (klaim status) + reverse_movements",
    "cash_balance_snapshots": "riwayat saldo kas append-only (cash_position_service._snapshot): tiap unggahan/rekonsiliasi "
                              "= satu titik riwayat; saldo berlaku = snapshot terbaru per akun, bukan kunci unik",
    "efaktur_export_jobs": "riwayat ekspor e-Faktur per masa (efaktur_service.create_export_job): ekspor ulang setelah koreksi sah & "
                           "dicatat; keunikan faktur dijaga tax_invoices (ti_source_unique, ti_nsfp_unique)",
    "ebupot_export_jobs": "riwayat ekspor e-Bupot per masa (ebupot_service.export_ebupot): ekspor ulang sah & dicatat; "
                          "nomor bukti potong persisten per withholding (tax_service.assign_bupot_ref, bupot_ref sekali)",
    "bank_recon_sessions": "sesi kerja rekonsiliasi per unggahan rekening koran; baris mutasi fisik yang sama dijaga unik "
                           "di bank_recon_row_claims (bank_account_id,row_key) P2-5/L-43, bukan di sesi",
    "budgets": "versi anggaran per cakupan+periode (draft/revisi/impor) sah berdampingan; laporan memakai satu dokumen "
               "approved/locked terbaru (CTL-07, _budget/vs_actual) — bukan buku besar uang",
    "recurring_journals": "templat jurnal berulang (definisi, nama bebas); keunikan hasil dijaga journal_entries "
                          "source_id unik per (templat, bulan) — je_source_unique_partial",
    "opname_sessions": "sesi hitung stok (inventory_service.start_opname / Impor Cerdas _commit_opname) = peristiwa kerja; "
                       "sesi ulang/impor per toko sah, varians diposting sekali lewat klaim status submitting→submitted",
    "payment_requests": "Payment manual/dari templat (payment_service.new_payment_doc): satu tagihan boleh dibayar "
                        "bertahap (beberapa Payment), templat boleh diterapkan berulang; " + _G5_DOK_MANUAL,
    "payment_runs": "batch pembayaran manual/dari templat (apply berulang sah, apply_count); PAY yang sama tidak bisa "
                    "masuk dua run hidup (klaim payment_run_id) — " + _G5_DOK_MANUAL,
    "purchase_orders": "PO manual; satu PR boleh dipecah ke beberapa PO/vendor (pr_ids) — " + _G5_DOK_MANUAL,
    "adjustments": "penyesuaian stok manual (inventory_service.create_adjustment) — " + _G5_DOK_MANUAL,
    "transfers": "transfer stok antar toko manual (inventory_service.create_transfer) — " + _G5_DOK_MANUAL,
    "fund_transfers": "pemindahan dana antar rekening manual (cash_bank_service.create_transfer) — " + _G5_DOK_MANUAL,
    "reimbursements": "pengajuan reimburse karyawan (self_service) — " + _G5_DOK_MANUAL,
    "employee_advances": "pengajuan kasbon karyawan (_hr/advances.create_advance) — " + _G5_DOK_MANUAL,
    "credit_notes": "nota kredit/debit/refund manual (credit_note_service.create_note); beberapa nota per invoice sah "
                    "(parsial) — " + _G5_DOK_MANUAL,
    "reservations": "reservasi tamu (_reservation/crud): tamu sama boleh memesan beberapa kali/slot; DP lewat "
                    "_reservation/deposit (klaim) — " + _G5_DOK_MANUAL,
}


def g5() -> list[str]:
    reg = _registry()
    business = {ix["coll"] for ix in _unique_indexes() if ix["fields"] and not set(ix["fields"]) <= _IDENTITY_FIELDS}
    hold = sorted(getattr(reg, "LEGAL_HOLD", {}))
    return [f"{c}: koleksi legal hold tanpa index unik kunci bisnis" for c in hold
            if c not in business and c not in G5_TANPA_KUNCI_BISNIS]


# ── G6 ───────────────────────────────────────────────────────────────────────────────────────────────────────────
# Delegasi status (registri `STATUS_DELEGATES` di core/collections.py): berkas mesin status lintas domain → koleksi yang
# transisi status-nya SAH ia tulis walau bukan pemilik (mesin persetujuan, penyapu klaim, alur kerja CMS). Hanya berlaku
# untuk koleksi yang TERSELESAIKAN statis (nama dinamis tetap pelanggaran) dan entri yang tidak lagi dipakai = pelanggaran
# ("delegasi basi") — registri tidak bisa menjadi daftar putih yang melebar diam-diam.
def _delegates(reg) -> dict:
    return {f: set(cs) for f, cs in (getattr(reg, "STATUS_DELEGATES", None) or {}).items()}


def g6() -> list[str]:
    reg = _registry()
    deleg = _delegates(reg)
    used: set = set()
    out = []
    for s in _write_sites():
        if not s["status_fields"]:
            continue
        if s["file"].startswith(tuple(getattr(reg, "TOOLING_PATHS", ()))):
            continue
        fields = ",".join(sorted(s["status_fields"]))
        if not s["colls"]:
            out.append(f"{s['file']}:{s['line']} <dinamis>.{fields} ({s['op']}; nama koleksi tidak bisa dipastikan statis)")
            continue
        for c in s["colls"]:
            meta = reg.COLLECTIONS.get(c)
            if meta is None or meta.shared or not meta.owners or _owned(s["file"], meta, reg):
                continue
            if c in deleg.get(s["file"], ()):
                used.add((s["file"], c))
                continue
            out.append(f"{s['file']}:{s['line']} {c}.{fields} ({s['op']}; pemilik: {', '.join(meta.owners)})")
    for f, cs in sorted(deleg.items()):
        for c in sorted(cs - {u[1] for u in used if u[0] == f}):
            out.append(f"core/collections.py STATUS_DELEGATES[{f!r}] {c}: delegasi basi (berkas tidak menulis status "
                       "koleksi itu / bukan koleksi milik modul lain) — hapus entri")
    return sorted(set(out))


# ── G7 ───────────────────────────────────────────────────────────────────────────────────────────────────────────
def _partial_literals(d) -> list[tuple[str, str]]:
    """(field, nilai) literal di partialFilterExpression — kondisi $type/$exists/None diabaikan."""
    out = []
    if not isinstance(d, ast.Dict):
        return out
    for k, v in zip(d.keys, d.values):
        if not (isinstance(k, ast.Constant) and isinstance(k.value, str)) or k.value in ("deleted_at", "id", "_id"):
            continue
        val = _plit(v)
        if isinstance(val, str):
            out.append((k.value, val))
        elif isinstance(val, dict):
            for op in ("$in", "$eq"):
                vs = val.get(op)
                for x in (vs if isinstance(vs, tuple) else (vs,)):
                    if isinstance(x, str):
                        out.append((k.value, x))
    return out


def _owner_files(owners) -> set[str]:
    out = set()
    for o in owners:
        full = os.path.join(BACKEND, o)
        if o.endswith("/") and os.path.isdir(full):
            for d, _ds, fs in os.walk(full):
                out |= {_rel_b(os.path.join(d, f)) for f in fs if f.endswith(".py")}
        elif os.path.isfile(full):
            out.add(o)
    return out


def _str_consts(rel: str) -> set[str]:
    tree = _parse(os.path.join(BACKEND, rel))
    if not tree:
        return set()
    key = ("strs", id(tree))
    hit = _CACHE.get(key)
    if hit is None or hit[0] is not tree:
        hit = (tree, {n.value for n in _walk(tree) if isinstance(n, ast.Constant) and isinstance(n.value, str)})
        _CACHE[key] = hit
    return hit[1]


def g7() -> list[str]:
    reg = _registry()
    tooling = tuple(getattr(reg, "TOOLING_PATHS", ()))
    writers: dict[str, set] = {}
    for s in _write_sites():
        for c in s["colls"]:
            writers.setdefault(c, set()).add(s["file"])
    out = []
    for ix in _unique_indexes():
        lits = _partial_literals(ix["partial"])
        if not lits:
            continue
        meta = reg.COLLECTIONS.get(ix["coll"])
        files = (writers.get(ix["coll"], set()) | _owner_files(meta.owners if meta else ())) - {ix["file"]}
        files = {f for f in files if not f.startswith(tooling)}
        seen: set = set()
        for f in files:
            seen |= _str_consts(f)
        for field, val in lits:
            if val not in seen:
                out.append(f"{ix['file']}:{ix['line']} {ix['coll']}.{field}={val!r} tidak pernah ditulis penulis/pemilik "
                           f"({len(files)} berkas) — filter index unik tidak berlaku untuk dokumen nyata")
    return sorted(set(out))


# ── G8 ───────────────────────────────────────────────────────────────────────────────────────────────────────────
def g8() -> list[str]:
    out = []
    for p in _files("routers"):
        tree = _parse(p)
        if not tree:
            continue
        for scope, env0, _d, _s, calias, consts in _scopes(tree):
            for n, env in _walk_env(scope, env0, consts):
                if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute) and n.func.attr in _G8_OPS:
                    colls = _coll_names(n.func.value, env, calias)
                    if colls is not None:
                        out.append(f"{_rel_b(p)}:{n.lineno} {'|'.join(colls) or '<dinamis>'}.{n.func.attr}")
    return sorted(out)


# ── Route FastAPI (G9, G11, G12) ─────────────────────────────────────────────────────────────────────────────────
_ROUTE_DECOS = {"get", "post", "put", "patch", "delete"}
_PARAM_SOURCES = {"Depends", "Query", "Path", "Header", "Cookie", "File", "Form", "Security"}
_NON_BODY_ANN = re.compile(r"^(Optional\[)?\s*(Request|Response|BackgroundTasks|UploadFile|WebSocket|HTTPConnection"
                           r"|str|int|float|bool|date|datetime)\b")
_RAW_BODY_ANN = re.compile(r"^(Optional\[)?\s*(dict|Dict|Any|typing\.Any|Mapping|list\[dict|list\[Dict|List\[dict"
                           r"|List\[Dict|list\[Any|List\[Any)\b")


def _router_prefixes(tree, rel: str) -> dict:
    pref = {}
    for n in tree.body:
        if isinstance(n, ast.Assign) and len(n.targets) == 1 and isinstance(n.targets[0], ast.Name) \
                and isinstance(n.value, ast.Call) and _fn_name(n.value.func) == "APIRouter":
            v = _kw(n.value).get("prefix")
            pref[n.targets[0].id] = v.value if isinstance(v, ast.Constant) else ""
    parts = rel.split("/")
    if len(parts) == 3 and parts[1].startswith("_"):  # routers/_pkg/x.py di-include router routers/pkg.py
        parent = os.path.join(BACKEND, "routers", parts[1][1:] + ".py")
        ptree = _parse(parent) if os.path.exists(parent) else None
        if ptree:
            pp = _router_prefixes(ptree, "routers/" + parts[1][1:] + ".py").get("router", "")
            pref = {k: pp + v for k, v in pref.items()}
    return pref


def _perm_strings(node, aliases: dict) -> set:
    out: set = set()
    for n in _walk(node):
        if isinstance(n, ast.Call) and _fn_name(n.func) in ("require_perm", "require_any_perm", "require_all_perms"):
            out |= {a.value for a in _walk(n) if isinstance(a, ast.Constant) and isinstance(a.value, str)}
        elif isinstance(n, ast.Name) and n.id in aliases:
            out |= aliases[n.id]
    return out


def _imports(tree) -> dict:
    """alias → modul ("services.x") atau (modul, nama) untuk `from services.x import f`."""
    out: dict = {}
    for n in _walk(tree):
        if isinstance(n, ast.Import):
            for a in n.names:
                out[a.asname or a.name.split(".")[0]] = a.name if a.asname else a.name.split(".")[0]
        elif isinstance(n, ast.ImportFrom) and n.module:
            for a in n.names:
                full = f"{n.module}.{a.name}"
                mod_path = os.path.join(BACKEND, *full.split("."))
                if os.path.exists(mod_path + ".py") or os.path.isdir(mod_path):
                    out[a.asname or a.name] = full
                else:
                    out[a.asname or a.name] = (n.module, a.name)
    return out


def _routes() -> list[dict]:
    out = []
    for p in _files("routers"):
        tree = _parse(p)
        if not tree:
            continue
        rel = _rel_b(p)
        src = _src(p)
        prefixes = _router_prefixes(tree, rel)
        aliases: dict = {}
        for n in tree.body:
            if isinstance(n, ast.Assign) and len(n.targets) == 1 and isinstance(n.targets[0], ast.Name):
                perms = _perm_strings(n.value, aliases)
                if perms:
                    aliases[n.targets[0].id] = perms
        router_perms: set = set()
        for n in tree.body:
            if isinstance(n, ast.Assign) and isinstance(n.value, ast.Call) and _fn_name(n.value.func) == "APIRouter":
                router_perms |= _perm_strings(n.value, aliases)
        imports = _imports(tree)
        for fn in tree.body:
            if not isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            for d in fn.decorator_list:
                if not (isinstance(d, ast.Call) and isinstance(d.func, ast.Attribute) and d.func.attr in _ROUTE_DECOS
                        and d.args and isinstance(d.args[0], ast.Constant) and isinstance(d.args[0].value, str)):
                    continue
                var = d.func.value.id if isinstance(d.func.value, ast.Name) else ""
                path = prefixes.get(var, "") + d.args[0].value
                defaults = [x for x in fn.args.defaults + fn.args.kw_defaults if x is not None]
                perms = router_perms | _perm_strings(d, aliases)
                for x in defaults:
                    perms |= _perm_strings(x, aliases)
                out.append({"file": rel, "line": fn.lineno, "func": fn.name, "method": d.func.attr.upper(),
                            "path": path, "perms": perms, "node": fn, "src": src, "imports": imports})
    return out


def _raw_body_param(r) -> str | None:
    fn, src = r["node"], r["src"]
    path_params = set(re.findall(r"\{(\w+)", r["path"]))
    pos = fn.args.posonlyargs + fn.args.args
    pairs = list(zip(pos, [None] * (len(pos) - len(fn.args.defaults)) + list(fn.args.defaults)))
    pairs += list(zip(fn.args.kwonlyargs, fn.args.kw_defaults))
    for a, default in pairs:
        if a.arg in path_params or a.arg == "self":
            continue
        dname = _fn_name(default.func) if isinstance(default, ast.Call) else ""
        if dname in _PARAM_SOURCES:
            continue
        ann = (ast.get_source_segment(src, a.annotation) or "") if a.annotation is not None else ""
        if ann and _NON_BODY_ANN.match(ann):
            continue
        if (not ann and dname == "Body") or (ann and _RAW_BODY_ANN.match(ann)):
            return a.arg
    return None


def g9() -> list[str]:
    out = []
    for r in _routes():
        if r["method"] in ("POST", "PUT", "PATCH"):
            param = _raw_body_param(r)
            if param:
                out.append(f"{r['file']}:{r['line']} {r['method']} {r['path']} ({r['func']}: body `{param}` dict/Any)")
    return sorted(out)


# ── G10 ──────────────────────────────────────────────────────────────────────────────────────────────────────────
_LIVE_TEST = re.compile(r"\bhttp_client\b|\badmin_token\b|\bapi_(?:get|post|put|patch|delete)\b|\bBASE_URL\b"
                        r"|REACT_APP_BACKEND_URL|\brequests\.(?:get|post|put|patch|delete)\b|\bMongoClient\(|"
                        r"\bAsyncIOMotorClient\(|from tests\.conftest import [^\n]*\bAPI\b|pytest\.mark\.live\b")
G10_DIR_LUAR = ("tests/ai_evals/",)  # evaluasi agen berbiaya (memanggil API Claude) — sengaja di luar CI


def _ci_text() -> str:
    p = os.path.join(REPO, ".github", "workflows", "ci.yml")
    return _src(p) if os.path.exists(p) else ""


def _ci_test_targets() -> set[str]:
    txt = _ci_text()
    m = re.search(r"name:\s*Tes offline(.*?)(?:\n\s*-\s*name:|\n  [a-z_-]+:\n|\Z)", txt, re.S)
    body = m.group(1) if m else ""
    return {t.rstrip("/") for t in re.findall(r"\btests/[A-Za-z0-9_./-]+", body)}


def g10() -> list[str]:
    targets = _ci_test_targets()
    out = []
    base = os.path.join(BACKEND, "tests")
    for d, _ds, fs in os.walk(base):
        if "__pycache__" in d:
            continue
        for f in sorted(fs):
            if not (f.startswith("test_") and f.endswith(".py")):
                continue
            rel = _rel_b(os.path.join(d, f))
            if rel.startswith(G10_DIR_LUAR) or _LIVE_TEST.search(_src(os.path.join(d, f))):
                continue
            parts = rel.split("/")
            if any("/".join(parts[:i]) in targets for i in range(2, len(parts) + 1)):
                continue
            out.append(f"{rel}: tes offline tidak dijalankan CI (tambahkan ke job 'Tes offline' atau tandai live)")
    return sorted(out)


# ── G11 / G12: route uang ────────────────────────────────────────────────────────────────────────────────────────
# Heuristik bila backend/core/money_routes.py belum ada: route POST dengan izin TULIS berawalan berikut, atau (route
# login-saja tanpa izin) path ber-kata-kunci uang; aksi non-uang G11_BUKAN_UANG dikecualikan.
G11_PERM_UANG = ("finance.ap", "finance.ar", "finance.asset", "finance.bank_reconciliation", "finance.cash",
                 "finance.journal_entry", "finance.payment", "finance.period", "finance.refund", "finance.sales",
                 "finance.tax", "finance.voucher", "hr.advance", "hr.foc", "hr.incentive", "hr.lb_fund", "hr.overtime",
                 "hr.payroll", "hr.reimburse", "hr.service_charge", "hr.voucher", "inventory.adjustment",
                 "inventory.opname", "inventory.transfer", "loyalty.redemption", "loyalty.transaction",
                 "outlet.daily_close", "outlet.daily_sales", "outlet.petty_cash", "outlet.urgent_purchase",
                 "procurement.gr", "reservations.", "tax.", "vouchers.redeem")
_PERM_BACA = (".read", ".view", ".report", ".reports", ".monitor", ".export")
G11_PATH_UANG = re.compile(r"payment|payroll|petty-cash|voucher|receipt|journal|invoice|refund|write-off|deposit"
                           r"|reimburse|advance|kasbon|cash-bank|credit-note|efaktur|ebupot|withholding", re.I)
# Aksi yang tidak memindahkan uang (dokumen/berkas/analisis/notifikasi) — dikecualikan dari heuristik.
G11_BUKAN_UANG = re.compile(r"/(pdf|export|preview|analy[sz]e|simulate|remind|send|search|summary|reports?|download"
                            r"|templates?|suggest[\w-]*|ocr|extract[\w-]*)$", re.I)
_IDEM_RE = re.compile(r"idempoten|Idempotency", re.I)
_RACE_RE = re.compile(r"\byield_db_ops\b|\brace\(|asyncio\.gather\(")


def _money_routes_spec():
    """Pola route uang dari backend/core/money_routes.py (`MONEY_ROUTES`), atau None (pakai heuristik)."""
    p = os.path.join(BACKEND, "core", "money_routes.py")
    if not os.path.exists(p):
        return None
    tree = _parse(p)
    if not tree:
        return None
    consts = _module_consts(tree)
    raw = consts.get("MONEY_ROUTES")
    if isinstance(raw, dict):
        raw = tuple(raw)
    if not isinstance(raw, tuple):
        return None
    pats = []
    for e in raw:
        if isinstance(e, tuple) and len(e) >= 2 and all(isinstance(x, str) for x in e[:2]):
            pats.append(f"{e[0].upper()} {e[1]}")
        elif isinstance(e, str):
            pats.append(e if " " in e else f"POST {e}")
    return pats or None


def _middleware_idempotent() -> bool:
    """Middleware umum (P1-15) yang membaca core/money_routes.py dan menegakkan Idempotency-Key → semua route uang."""
    if not os.path.exists(os.path.join(BACKEND, "core", "money_routes.py")):
        return False
    cands = [os.path.join(BACKEND, "server.py")] + list(_files("core"))
    for p in cands:
        if os.path.basename(p) == "money_routes.py" or not os.path.exists(p):
            continue
        t = _src(p)
        if "money_routes" in t and _IDEM_RE.search(t) and ("add_middleware" in t or "Middleware" in t
                                                           or "middleware" in os.path.basename(p)):
            return True
    return False


def _money_routes() -> tuple[list[dict], str]:
    import fnmatch
    routes = _routes()
    spec = _money_routes_spec()
    if spec is not None:
        sel = [r for r in routes if any(fnmatch.fnmatchcase(f"{r['method']} {r['path']}", pat) for pat in spec)]
        return sel, "core/money_routes.py"
    sel = []
    for r in routes:
        if r["method"] != "POST" or G11_BUKAN_UANG.search(r["path"]):
            continue
        write_perms = [p for p in r["perms"] if not p.endswith(_PERM_BACA)]
        if any(p.startswith(G11_PERM_UANG) for p in write_perms) or (not r["perms"] and G11_PATH_UANG.search(r["path"])):
            sel.append(r)
    return sel, "heuristik izin/path"


def _route_label(r) -> str:
    return f"{r['method']} {r['path']} ({r['file']}:{r['line']} {r['func']})"


def g11() -> list[str]:
    routes, _src_name = _money_routes()
    if _middleware_idempotent():
        return []
    out = []
    for r in routes:
        seg = ast.get_source_segment(r["src"], r["node"]) or ""
        if not _IDEM_RE.search(seg):
            out.append(_route_label(r) + ": tanpa Idempotency-Key")
    return sorted(out)


def _service_calls(r) -> list[tuple[str, str]]:
    """(nama modul layanan, fungsi) yang dipanggil handler — hanya modul `services.*`."""
    out = []
    for n in _walk(r["node"]):
        if not isinstance(n, ast.Call):
            continue
        f = n.func
        if isinstance(f, ast.Attribute) and isinstance(f.value, ast.Name):
            mod = r["imports"].get(f.value.id)
            if isinstance(mod, str) and mod.startswith("services"):
                out.append((mod.rsplit(".", 1)[-1], f.attr))
        elif isinstance(f, ast.Name):
            mod = r["imports"].get(f.id)
            if isinstance(mod, tuple) and mod[0].startswith("services"):
                out.append((mod[0].rsplit(".", 1)[-1], mod[1]))
    return out


def _path_regex(path: str) -> re.Pattern:
    """Path route → regex teks tes (parameter `{x}` cocok dengan nilai/f-string; awalan /api opsional)."""
    p = path[4:] if path.startswith("/api/") else path
    parts = re.split(r"\{[^}]*\}", p)
    body = r"(?:\{[^}]*\}|[^/\"'\s]+)".join(re.escape(x) for x in parts)
    return re.compile(r"(?:/api)?" + body + r"(?![\w/-])")


_RACE_CALL = re.compile(r"\brace\(|asyncio\.gather\(|\bgather\(")
G12_JENDELA = (15, 8)  # baris sebelum/sesudah panggilan race/gather yang dianggap "isi balapan"


def _race_test_texts() -> list[tuple[str, str]]:
    """[(isi berkas, wilayah balapan)] untuk berkas tes yang memakai race()/asyncio.gather()/yield_db_ops.

    Wilayah balapan = baris di sekitar setiap panggilan race/gather (fungsi yang diuji biasanya dipanggil atau
    dibungkus closure di situ)."""
    out = []
    base = os.path.join(BACKEND, "tests")
    for d, _ds, fs in os.walk(base):
        if "__pycache__" in d:
            continue
        for f in sorted(fs):
            if not (f.startswith("test_") and f.endswith(".py")):
                continue
            t = _src(os.path.join(d, f))
            if not _RACE_RE.search(t):
                continue
            lines = t.splitlines()
            keep: set = set()
            for i, ln in enumerate(lines):
                if _RACE_CALL.search(ln):
                    keep.update(range(max(0, i - G12_JENDELA[0]), min(len(lines), i + G12_JENDELA[1] + 1)))
            out.append((t, "\n".join(lines[i] for i in sorted(keep))))
    return out


def g12() -> list[str]:
    routes, _src_name = _money_routes()
    texts = _race_test_texts()
    out = []
    for r in routes:
        calls = _service_calls(r)
        rx = _path_regex(r["path"])
        covered = False
        for whole, region in texts:
            if rx.search(region) or any(mod in whole and re.search(rf"\b{re.escape(fn)}\b", region)
                                        for mod, fn in calls):
                covered = True
                break
        if not covered:
            out.append(_route_label(r) + ": tanpa tes konkurensi")
    return sorted(out)


# ── G13: ADR ─────────────────────────────────────────────────────────────────────────────────────────────────────
# Modul inti uang (path/glob dari akar repo) — setiap berkas yang cocok WAJIB tercakup baris `Kode:` sebuah ADR.
MODUL_INTI_UANG = (
    "docker-compose.yml", "deploy/install.sh", "deploy/restore-drill.sh",
    "backend/core/tx.py", "backend/core/claims.py", "backend/core/outbox.py", "backend/core/idempotency.py",
    "backend/core/security.py", "backend/core/clock.py", "backend/core/collections.py", "backend/core/db.py",
    "backend/services/_inventory/valuation.py", "backend/services/tax_profile_service.py",
    "backend/services/tax_rules_id.py", "backend/services/_pph21/*.py", "backend/services/backup_service.py",
    "backend/scripts/restore_drill.py", "backend/core/money.py", "backend/services/_money/*.py",
    "backend/core/money_guard.py",
)
ADR_DIR = ("docs", "adr")
ADR_MAKS_BARIS = 60
_ADR_FILE = re.compile(r"^(\d{4})-[a-z0-9-]+\.md$")
_ADR_WAJIB = ("## Konteks", "## Keputusan", "## Konsekuensi")
_ADR_META = (("Status", re.compile(r"^\s*[-*]\s*\**Status\**\s*:", re.M)),
             ("Tanggal", re.compile(r"^\s*[-*]\s*\**Tanggal\**\s*:", re.M)))
_ADR_KODE = re.compile(r"^\s*[-*]\s*\**Kode\**\s*:(.*)$", re.M)


def _glob_repo(pat: str) -> list[str]:
    import glob
    return sorted(_rel_r(p) for p in glob.glob(os.path.join(REPO, pat), recursive=True) if os.path.isfile(p))


def adr_files() -> list[tuple[str, str]]:
    """[(ADR-NNNN, path relatif repo)] urut nomor."""
    d = os.path.join(REPO, *ADR_DIR)
    if not os.path.isdir(d):
        return []
    out = []
    for f in sorted(os.listdir(d)):
        m = _ADR_FILE.match(f)
        if m and m.group(1) != "0000":
            out.append((f"ADR-{m.group(1)}", _rel_r(os.path.join(d, f))))
    return out


def adr_kode(path_rel: str) -> list[str]:
    m = _ADR_KODE.search(_src(os.path.join(REPO, path_rel)))
    return re.findall(r"`([^`]+)`", m.group(1)) if m else []


def adr_index() -> dict[str, list[str]]:
    """berkas (relatif repo) → [ADR-NNNN] yang mengaturnya (dari baris `Kode:` tiap ADR)."""
    idx: dict[str, list[str]] = {}
    for adr, p in adr_files():
        for pat in adr_kode(p):
            for f in _glob_repo(pat):
                idx.setdefault(f, []).append(adr)
    return idx


def g13() -> list[str]:
    out = []
    readme = os.path.join(REPO, *ADR_DIR, "README.md")
    readme_txt = _src(readme) if os.path.exists(readme) else ""
    adrs = adr_files()
    if adrs and not readme_txt:
        out.append("docs/adr/README.md: tidak ada (cara menulis + templat + indeks ADR)")
    for adr, p in adrs:
        txt = _src(os.path.join(REPO, p))
        for h in _ADR_WAJIB:
            if not re.search(rf"^{re.escape(h)}\b", txt, re.M):
                out.append(f"{p}: bagian wajib '{h}' tidak ada")
        for label, rx in _ADR_META:
            if not rx.search(txt):
                out.append(f"{p}: baris meta wajib '- {label}:' tidak ada")
        kode = adr_kode(p)
        if not kode:
            out.append(f"{p}: baris '- Kode: `path`' tidak ada (modul yang diatur ADR ini)")
        for pat in kode:
            if not _glob_repo(pat):
                out.append(f"{p}: Kode menunjuk path yang tidak ada: {pat}")
        n = txt.count("\n")
        if n > ADR_MAKS_BARIS:
            out.append(f"{p}: {n} baris (> {ADR_MAKS_BARIS}; ADR maksimal ±1 halaman)")
        if readme_txt and adr not in readme_txt:
            out.append(f"{p}: {adr} tidak tercantum di docs/adr/README.md")
    idx = adr_index()
    for pat in MODUL_INTI_UANG:
        for f in _glob_repo(pat):
            if f not in idx:
                out.append(f"{f}: modul inti uang tanpa ADR (tambahkan ke baris Kode ADR yang mengaturnya)")
    return sorted(set(out))


# ── G14: ukuran PR jalur uang ────────────────────────────────────────────────────────────────────────────────────
# Path uang (relatif repo; prefiks direktori diakhiri "/", atau berkas/glob). Tes & dokumen tidak dihitung.
PR_UANG_PATHS = (
    "backend/services/_journal/", "backend/services/_finance/", "backend/services/_ar/", "backend/services/_bank_recon/",
    "backend/services/_period/", "backend/services/_hr_payroll/", "backend/services/_pph21/",
    "backend/services/_inventory/", "backend/services/_approval/",
    "backend/services/payment_service.py", "backend/services/payment_request_service.py",
    "backend/services/cash_bank_service.py", "backend/services/credit_note_service.py",
    "backend/services/procurement_service.py", "backend/services/fixed_asset_service.py",
    "backend/services/tax_service.py", "backend/services/tax_profile_service.py", "backend/services/tax_rules_id.py",
    "backend/services/efaktur_service.py", "backend/services/ebupot_service.py", "backend/services/outlet_service.py",
    "backend/services/recurring_journal_service.py", "backend/services/journal_service.py",
    "backend/core/tx.py", "backend/core/claims.py", "backend/core/idempotency.py", "backend/core/outbox.py",
    "backend/core/money.py", "backend/core/money_guard.py", "backend/services/_money/",
    "backend/routers/payments.py", "backend/routers/payment_runs.py", "backend/routers/payment_requests.py",
    "backend/routers/cash_bank.py", "backend/routers/ar.py", "backend/routers/finance.py", "backend/routers/tax.py",
    "backend/routers/credit_notes.py", "backend/routers/fixed_asset.py",
)
PR_BATAS_BERKAS = 50
PR_BATAS_BARIS = 2000
PR_LABEL_PENGECUALIAN = "ukuran-pr-disetujui"
PR_PENANDA_ADR = "Pengecualian ukuran PR:"


def _path_exists_repo(pat: str) -> bool:
    if pat.endswith("/"):
        return os.path.isdir(os.path.join(REPO, pat))
    return bool(_glob_repo(pat))


def g14() -> list[str]:
    out = []
    script = os.path.join(REPO, "scripts", "audit_data", "pr_size.py")
    if not os.path.exists(script):
        out.append("scripts/audit_data/pr_size.py: tidak ada (pemeriksa ukuran PR jalur uang)")
    ci = _ci_text()
    i = ci.find("scripts/audit_data/pr_size.py")
    if i < 0:
        out.append(".github/workflows/ci.yml: tidak ada langkah yang menjalankan scripts/audit_data/pr_size.py")
    else:
        step = ci[ci.rfind("- name:", 0, i):i]
        if "pull_request" not in step:
            out.append(".github/workflows/ci.yml: langkah pr_size.py tidak dibatasi `if: github.event_name == "
                       "'pull_request'`")
    for pat in PR_UANG_PATHS:
        if not _path_exists_repo(pat):
            out.append(f"PR_UANG_PATHS: {pat} tidak ada (path uang basi → PR tidak terhitung)")
    return sorted(out)


# ── G15: CLAUDE.md ───────────────────────────────────────────────────────────────────────────────────────────────
# Aturan data inti yang WAJIB tercantum di CLAUDE.md (dimuat otomatis ke setiap sesi agen — akar Pr1/L-23).
ATURAN_INTI_CLAUDE = (
    ("registri koleksi", r"core/collections\.py"),
    ("klaim atomik transisi status", r"core/claims\.py"),
    ("transaksi multi-dokumen", r"run_in_transaction"),
    ("outbox efek samping", r"core/outbox"),
    ("idempotensi uang", r"Idempotency-Key"),
    ("lingkup outlet fail-closed", r"load_scoped"),
    ("legal hold", r"LEGAL_HOLD"),
    ("valuasi rata-rata bergerak", r"_inventory/valuation\.py"),
    ("profil pajak PKP/non-PKP", r"tax_profile_service"),
    ("PPh 21 TER", r"PPh ?21"),
    ("waktu bisnis WIB", r"core/clock\.py"),
    ("backup BSON", r"backup_service\.py"),
    ("gerbang ratchet G1–G15", r"G1[–-]G15"),
    ("skrip gerbang", r"scripts/audit_data/gates\.py"),
    ("ADR", r"docs/adr/"),
    ("ukuran PR jalur uang", r"pr_size\.py"),
)
# Path yang disebut CLAUDE.md tetapi sengaja tidak ada di repo.
G15_PATH_ABAIKAN = {"backend/.env": "berkas lokal berisi rahasia — tidak pernah di-commit"}
_G15_BASES = ("", "backend", "backend/services", "backend/services/ai", "frontend/src", "frontend")
_G15_EXT = re.compile(r"\.(py|md|json|jsx?|tsx?|sh|ya?ml|txt|ini|cfg)$")


def _repo_basenames() -> set[str]:
    key = ("basenames", REPO)
    if key not in _CACHE:
        names: set = set()
        for d, ds, fs in os.walk(REPO):
            ds[:] = [x for x in ds if x not in (".git", "node_modules", "__pycache__", "build", ".claude")]
            names.update(fs)
        _CACHE[key] = names
    return _CACHE[key]


def _claude_path_ok(tok: str) -> bool:
    if "/" not in tok:  # nama berkas saja (mis. `DESIGN_SYSTEM.md` §…, `mapping.py`) → cukup ada di repo
        return tok in _repo_basenames()
    cands = [tok]
    stem = re.sub(r"\.[A-Za-z_]\w*$", "", tok)  # modul.fungsi → modul
    if stem != tok:
        cands.append(stem)
    for c in list(cands):
        if not c.endswith("/") and not _G15_EXT.search(c) and "*" not in c:
            cands.append(c + ".py")
    for base in _G15_BASES:
        for c in cands:
            full = os.path.join(REPO, base, c.rstrip("/"))
            if "*" in c:
                import glob
                if glob.glob(full):
                    return True
            elif os.path.exists(full):
                return True
    return False


def claude_md_paths(txt: str) -> list[str]:
    """Token mirip path di blok kode (```) dan span `kode` (boleh lintas baris) CLAUDE.md."""
    out = []
    fences = re.findall(r"```[^\n]*\n(.*?)```", txt, re.S)
    rest = re.sub(r"```[^\n]*\n.*?```", " ", txt, flags=re.S)
    for span in fences + re.findall(r"`([^`]+)`", rest):
        for piece in span.split():
            tok = piece.strip("()[],;:'\"").rstrip(".")
            if not tok or tok.startswith(("/", "-", "http", "$", "@")) or any(ch in tok for ch in "<>{}‹›=|"):
                continue
            if "/" in tok or _G15_EXT.search(tok):
                if re.fullmatch(r"[\w./*-]+", tok):
                    out.append(tok)
    return list(dict.fromkeys(out))


def g15() -> list[str]:
    p = os.path.join(REPO, "CLAUDE.md")
    if not os.path.exists(p):
        return ["CLAUDE.md: tidak ada"]
    txt = _src(p)
    out = []
    for tok in claude_md_paths(txt):
        if tok in G15_PATH_ABAIKAN or _claude_path_ok(tok):
            continue
        out.append(f"CLAUDE.md: path tidak ada: {tok}")
    for label, rx in ATURAN_INTI_CLAUDE:
        if not re.search(rx, txt):
            out.append(f"CLAUDE.md: aturan inti tidak tercantum: {label} (/{rx}/)")
    return sorted(out)


# ── G16–G18: uang integer sen (detektor di money_fields.py, dimuat per path — skrip audit, bukan kode aplikasi) ──
_MF = None
_SEN_SCAN = _SCAN_APP + ("seed",)


def money_fields_mod():
    global _MF
    if _MF is None:
        import importlib.util
        path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "money_fields.py")
        spec = importlib.util.spec_from_file_location("_gates_money_fields", path)
        mod = importlib.util.module_from_spec(spec)
        sys.modules[spec.name] = mod
        spec.loader.exec_module(mod)
        _MF = mod
    return _MF


def _parsed(subs) -> list:
    """Berkas ter-parse (cache gates) sebagai objek ber-atribut path/rel/src/tree untuk detektor money_fields."""
    from types import SimpleNamespace
    out = []
    for sub in subs:
        for p in _files(sub):
            tree = _parse(p)
            if tree is not None:
                out.append(SimpleNamespace(path=p, rel=_rel_b(p), src=_src(p), tree=tree))
    return out


def g16() -> list[str]:
    return sorted(money_fields_mod().g16_sites(_parsed(("services", "routers"))))


def _sen_scan() -> tuple[list[str], list[str]]:
    mf = money_fields_mod()
    spec_path = os.path.join(BACKEND, *mf.SPEC_REL.split("/"))
    fp = []
    for sub in _SEN_SCAN:
        for p in _files(sub):
            st = os.stat(p)
            fp.append((p, st.st_mtime_ns, st.st_size))
    if os.path.exists(spec_path):
        st = os.stat(spec_path)
        fp.append((spec_path, st.st_mtime_ns, st.st_size))
    key = ("sen", BACKEND, tuple(fp))
    if key not in _CACHE:
        spec, errors = mf.load_money_spec(BACKEND)
        _CACHE[key] = mf.sen_sites(_parsed(_SEN_SCAN), spec, errors, with_g19=True)
    return _CACHE[key]


def g17() -> list[str]:
    return _sen_scan()[0]


def g18() -> list[str]:
    return _sen_scan()[1]


def g19() -> list[str]:
    return _sen_scan()[2]


GATES = {
    "G1": ("transisi status tanpa CAS", g1),
    "G2": ("except Exception menelan galat posting jurnal", g2),
    "G3": ("route path-param hanya current_user (tanpa require_perm)", g3),
    "G4": ("kode akun COA literal di services/", g4),
    "G5": ("koleksi legal hold tanpa index unik kunci bisnis", g5),
    "G6": ("penulis status di luar pemilik koleksi (termasuk koleksi dinamis)", g6),
    "G7": ("nilai filter index unik parsial yang tak pernah ditulis (index dekoratif)", g7),
    "G8": ("router mengakses DB langsung", g8),
    "G9": ("route tulis dengan body mentah dict/Any", g9),
    "G10": ("tes offline yang tidak dijalankan CI", g10),
    "G11": ("route POST uang tanpa idempotensi", g11),
    "G12": ("route POST uang tanpa tes konkurensi", g12),
    "G13": ("ADR: modul inti uang tanpa ADR / ADR tidak lengkap", g13),
    "G14": ("pemeriksa ukuran PR jalur uang tidak terpasang / path basi", g14),
    "G15": ("CLAUDE.md: path tidak ada / aturan data inti hilang", g15),
    "G16": ("aritmetika float (float/round 2) pada field uang", g16),
    "G17": ("tulis-ganda rupiah/_sen tidak lengkap di koleksi sen", g17),
    "G18": ("$sum/perbandingan rupiah lama di koleksi sen + konversi sen manual", g18),
    "G19": ("filter/sort/proyeksi/referensi aggregate pada cermin rupiah koleksi sen (baca dari _sen)", g19),
}


def compute(only: list[str] | None = None) -> dict:
    return {k: fn() for k, (_d, fn) in GATES.items() if only is None or k in only}


def load_baseline() -> dict:
    with open(BASELINE, encoding="utf-8") as fh:
        return json.load(fh)["metrics"]


def write_baseline(res: dict) -> None:
    data = {
        "_catatan": "Ratchet audit data (T2). Angka hanya boleh turun. Perbarui: python3 scripts/audit_data/gates.py "
                    "--update-baseline. G5–G15 dari P1-18 (baseline awal 2026-12-12); G11/G12 memakai "
                    "core/money_routes.py bila ada (perubahan sumber = perbarui baseline sekali). G16–G18 dari P3 "
                    "(ADR-0012 integer sen; G17/G18 berlaku per koleksi di services/_money/spec.py MONEY_SPEC). "
                    "G19 dari P4 (ADR-0015 F8 bertahap; baseline awal = situs domain yang belum pindah ke _sen).",
        "metrics": {k: len(v) for k, v in res.items()},
        "deskripsi": {k: GATES[k][0] for k in GATES},
    }
    with open(BASELINE, "w", encoding="utf-8") as fh:
        json.dump(data, fh, indent=2, ensure_ascii=False)
        fh.write("\n")


def compare(res: dict, base: dict) -> tuple[list[str], list[str]]:
    naik, turun = [], []
    for k in GATES:
        if k not in res:
            continue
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
    ap.add_argument("--list", metavar="G", help="cetak daftar situs untuk satu gerbang (G1..G19)")
    a = ap.parse_args()
    if a.list:
        g = a.list.upper()
        if g not in GATES:
            print(f"gerbang tidak dikenal: {a.list} (pilih {', '.join(GATES)})", file=sys.stderr)
            return 2
        if g in ("G11", "G12"):
            print(f"# sumber daftar route uang: {_money_routes()[1]}", file=sys.stderr)
        print("\n".join(compute([g])[g]))
        return 0
    res = compute()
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
