"""F8 bertahap (ADR-0015, lanjutan ADR-0012): uang DIBACA dari `<f>_sen`; cermin rupiah tetap ditulis (`money.dual` /
`money.inc_pipeline`) sebagai salinan; selisih cermin ↔ sen DITOLAK saat tulis (dan dialarmkan harian `money_mirror`).

Dipasang `core/db.py`: koleksi `services/_money/spec.MONEY_SPEC` dari `get_db()` dibungkus `MoneyCollection`
(di luar pembungkus sesi transaksi — bekerja di dalam & luar `run_in_transaction`, motor asli & mongomock).

Baca — `hydrate`: hasil `find_one`, `find_one_and_update/replace/delete` dan kursor `find(...)` (`async for`, `to_list`,
`next`; metode berantai `sort/skip/limit/batch_size/...` tetap mengembalikan kursor terbungkus) diberi `<f>` =
`cents_to_float(<f>_sen)` bila `<f>_sen` berupa int (skalar, sub-dokumen bertitik, baris larik termasuk larik
bersarang).
Tanpa `_sen` (dokumen lama / proyeksi tanpa sen) → apa adanya. `<f>` tidak ada + sen 0 (saldo nol F2 yang ditulis
`<f>_sen: 0` tanpa cermin) → tidak ditambahkan, bentuk respons tetap. Tanpa query tambahan. `aggregate`, `distinct`,
`find_raw_batches` TIDAK dihidrasi: pipeline wajib memakai `_sen` (gerbang G18/G19).

Tulis — `check_document` / `check_update` (insert_one/many, replace_one, update_one/many, find_one_and_update/replace,
bulk_write). Ditolak bila:
  (a) cermin ditulis tanpa `<f>_sen` (atau `<f>_sen` tanpa cermin) di operasi yang sama — dokumen utuh boleh tanpa
      keduanya, cermin kosong (None/"") tanpa sen, dan `<f>_sen: 0` tanpa cermin untuk field `zero_default`;
  (b) pasangan ada tetapi cermin ≠ `cents_to_float(sen)`, atau sen bukan int (None hanya bila cermin juga kosong);
  (c) `$inc`/`$mul`/`$min`/`$max`/`$bit`/`$rename`/`$currentDate` pada cermin atau sen (pakai `money.inc_pipeline`);
  (d) `$unset` cermin tanpa sen atau sebaliknya.
Path bertitik/posisional (`lines.$.amount`, `lines.0.amount`, `employees.$[e].allowances`), `$set` larik/baris utuh dan
`$push`/`$addToSet` baris ditangani. Update pipeline: cermin hanya boleh `{"$divide": ["$<f>_sen", 100]}` di tahap
SESUDAH `<f>_sen` dihitung (bentuk `money.inc_pipeline`); nilai literal dicek seperti `$set`.

Mode env `MONEY_MIRROR_GUARD` = `error` (bawaan; `MoneyMirrorError` → HTTP 500 `MONEY_MIRROR_VIOLATION` + log error —
ini bug kode, bukan input pengguna) | `warn` (log error + lanjut) | `off` (darurat; hidrasi tetap jalan). Nilai lain =
`error`.
Penulis/pembaca khusus yang sah (mesin migrasi/repair `_money/migrate.py`, backup & pulih `backup_service`) memakai
`money_guard_bypass("alasan")`: di konteks itu saja (contextvar per task) tanpa hidrasi & tanpa penjaga, dicatat di log.
Pesan galat hanya memuat nama field, tidak pernah nilai uang.
"""
from __future__ import annotations

import logging
import os
import re
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Any, Iterable, Optional

from .money import SEN_PER_RUPIAH, SUFFIX, MoneyError, cents_to_float

logger = logging.getLogger("aurora.money_guard")

ENV = "MONEY_MIRROR_GUARD"
MODES = ("error", "warn", "off")
CODE = "MONEY_MIRROR_VIOLATION"
_NO_DELTA = ("$inc", "$mul", "$min", "$max", "$bit", "$rename", "$currentDate")
_POS = re.compile(r"^(\$|\$\[[A-Za-z0-9_]*\]|\d+)$")      # segmen posisional: $, $[], $[id], indeks


class MoneyMirrorError(RuntimeError):
    """Tulisan ke koleksi sen melanggar pasangan cermin ↔ `_sen` — bug kode penulis (pakai `money.dual` /
    `money.inc_pipeline`), bukan input pengguna. Dipetakan ke HTTP 500 `MONEY_MIRROR_VIOLATION` (`server.py`).
    Bukan turunan ValueError (yang dipetakan ke 400)."""
    code = CODE

    def __init__(self, coll: str, op: str, issues: list[str]):
        self.coll, self.op, self.issues = coll, op, list(issues)
        more = f" (+{len(self.issues) - 5} lagi)" if len(self.issues) > 5 else ""
        super().__init__(f"{coll}.{op}: {'; '.join(self.issues[:5])}{more}")


# ───────────────────────────── bypass eksplisit & mode ─────────────────────────────
_BYPASS: ContextVar[Optional[str]] = ContextVar("aurora_money_guard_bypass", default=None)


@contextmanager
def money_guard_bypass(reason: str):
    """Akses MENTAH ke koleksi sen di konteks ini saja (tanpa hidrasi baca & tanpa penjaga tulis) untuk penulis khusus
    yang sah: mesin migrasi/repair (menulis `_sen` dari cermin lama apa adanya), backup & pulih (dokumen apa adanya).
    Alasan wajib dan dicatat. Bukan untuk kode domain — pakai `money.dual` / `money.inc_pipeline`."""
    if not isinstance(reason, str) or not reason.strip():
        raise ValueError("money_guard_bypass butuh alasan")
    logger.info("money_guard_bypass: %s", reason.strip())
    tok = _BYPASS.set(reason.strip())
    try:
        yield
    finally:
        _BYPASS.reset(tok)


def bypass_reason() -> Optional[str]:
    return _BYPASS.get()


def mode() -> str:
    m = (os.environ.get(ENV) or "error").strip().lower()
    return m if m in MODES else "error"


# ───────────────────────────── pohon spesifikasi per koleksi ─────────────────────────────
class _Node:
    """Satu tingkat dokumen: field cermin (`money`), yang berawal 0 (`zero`), sub-dokumen & larik baris."""
    __slots__ = ("money", "zero", "children", "arrays")

    def __init__(self):
        self.money: set[str] = set()
        self.zero: set[str] = set()
        self.children: dict[str, _Node] = {}
        self.arrays: dict[str, _Node] = {}


def build_tree(spec) -> _Node:
    """`CollSpec` → pohon: skalar bertitik = sub-dokumen, kunci `arrays` bertitik = larik bersarang (F5)."""
    root = _Node()
    for f in spec.scalars:
        *parents, leaf = f.split(".")
        n = root
        for p in parents:
            n = n.children.setdefault(p, _Node())
        n.money.add(leaf)
        if f in spec.zero_default:
            n.zero.add(leaf)
    for arr, fs in spec.arrays.items():
        n = root
        for p in arr.split("."):
            n = n.arrays.setdefault(p, _Node())
        for f in fs:
            n.money.add(f)
            if f"{arr}.{f}" in spec.zero_default:
                n.zero.add(f)
    return root


_TREES: Optional[dict[str, _Node]] = None


def tree(coll: str) -> Optional[_Node]:
    global _TREES
    if _TREES is None:
        from services._money.spec import MONEY_SPEC   # modul data murni (tanpa impor aplikasi)
        _TREES = {c: build_tree(s) for c, s in MONEY_SPEC.items()}
    return _TREES.get(coll)


# ───────────────────────────── baca: hidrasi dari sen ─────────────────────────────
def _is_int(v: Any) -> bool:
    return isinstance(v, int) and not isinstance(v, bool)


def _hydrate(node: _Node, obj: dict) -> None:
    for f in node.money:
        s = obj.get(f + SUFFIX)
        if not _is_int(s) or (s == 0 and f not in obj):
            continue
        try:
            obj[f] = cents_to_float(s)
        except MoneyError:       # > Rp 10 triliun: cermin dibiarkan (pembaca memakai from_cents)
            continue
    for name, ch in node.children.items():
        v = obj.get(name)
        if isinstance(v, dict):
            _hydrate(ch, v)
    for name, ch in node.arrays.items():
        v = obj.get(name)
        if isinstance(v, list):
            for r in v:
                if isinstance(r, dict):
                    _hydrate(ch, r)


def hydrate(coll: str, doc: Any) -> Any:
    """Cermin rupiah dokumen hasil baca diturunkan dari `_sen` (di tempat; dokumen dikembalikan)."""
    if isinstance(doc, dict) and _BYPASS.get() is None:
        n = tree(coll)
        if n is not None:
            _hydrate(n, doc)
    return doc


# ───────────────────────────── tulis: pemeriksaan pasangan ─────────────────────────────
def _blank(v: Any) -> bool:
    return v is None or (isinstance(v, str) and not v.strip())


def _same(m: Any, s: int) -> bool:
    if isinstance(m, bool) or not isinstance(m, (int, float)):
        return False
    try:
        return m == cents_to_float(s)
    except MoneyError:
        return False


def _pair(out: list, f: str, has_m: bool, m: Any, has_s: bool, s: Any, zero: bool, *, whole: bool) -> None:
    """Satu pasangan `f` / `f_sen` dalam SATU operasi. `whole` = dokumen/baris utuh (insert/replace/`$set` larik)."""
    sf = f + SUFFIX
    if has_s and s is not None:
        if not _is_int(s):
            out.append(f"{sf} bukan integer sen ({type(s).__name__})")
        elif has_m:
            if not _same(m, s) and not (s == 0 and zero and _blank(m)):    # kosong = 0 untuk zero_default
                out.append(f"{f} ≠ {sf}/100 (cermin harus money.cents_to_float(sen) — pakai money.dual)")
        elif not (whole and s == 0 and zero):
            out.append(f"{sf} tanpa cermin {f}")
    elif has_s:                                  # sen None = kosong: cermin juga harus kosong
        if has_m and not _blank(m):
            out.append(f"{f} berisi tetapi {sf} kosong")
        elif not has_m and not whole:
            out.append(f"{sf} tanpa cermin {f}")
    elif has_m and (not whole or not _blank(m)):
        out.append(f"{f} tanpa {sf} (pakai money.dual)")


def _check_obj(node: _Node, obj: dict, where: str, out: list) -> None:
    for f in node.money:
        sf = f + SUFFIX
        n0 = len(out)
        _pair(out, f, f in obj, obj.get(f), sf in obj, obj.get(sf), f in node.zero, whole=True)
        for i in range(n0, len(out)):
            out[i] = where + out[i]
    for name, ch in node.children.items():
        v = obj.get(name)
        if isinstance(v, dict):
            _check_obj(ch, v, f"{where}{name}.", out)
    for name, ch in node.arrays.items():
        v = obj.get(name)
        if isinstance(v, list):
            for r in v:
                if isinstance(r, dict):
                    _check_obj(ch, r, f"{where}{name}[].", out)


def _resolve(root: _Node, key: str) -> tuple[Optional[str], Optional[_Node], Optional[str]]:
    """Path update → (jenis, node, field): mirror | sen | rows (larik utuh) | row (satu baris) | obj (sub-dokumen)."""
    node, rows = root, False
    parts = key.split(".")
    for i, p in enumerate(parts):
        last = i == len(parts) - 1
        if rows:
            rows = False
            if _POS.match(p):
                if last:
                    return "row", node, None
                continue
        if p in node.money:
            return ("mirror", node, p) if last else (None, None, None)
        if p.endswith(SUFFIX) and p[:-len(SUFFIX)] in node.money:
            return ("sen", node, p[:-len(SUFFIX)]) if last else (None, None, None)
        if p in node.arrays:
            node, rows = node.arrays[p], True
            if last:
                return "rows", node, None
            continue
        if p in node.children:
            node = node.children[p]
            if last:
                return "obj", node, None
            continue
        return None, None, None
    return None, None, None


def _check_rows(node: _Node, value: Any, where: str, out: list) -> None:
    for r in value if isinstance(value, list) else ():
        if isinstance(r, dict):
            _check_obj(node, r, where, out)


def _check_set(root: _Node, op: str, body: dict, out: list) -> None:
    for k, v in body.items():
        if not isinstance(k, str):
            continue
        kind, node, f = _resolve(root, k)
        if kind == "mirror":
            sk = k + SUFFIX
            n0 = len(out)
            _pair(out, k, True, v, sk in body, body.get(sk), f in node.zero, whole=False)
            out[n0:] = [f"{op} {x}" for x in out[n0:]]
        elif kind == "sen" and k[:-len(SUFFIX)] not in body:
            out.append(f"{op} {k} tanpa cermin {k[:-len(SUFFIX)]} (pakai money.dual)")
        elif kind == "rows":
            _check_rows(node, v, f"{op} {k}[].", out)
        elif kind in ("row", "obj") and isinstance(v, dict):
            _check_obj(node, v, f"{op} {k}.", out)


def _check_unset(root: _Node, names: Iterable[str], out: list, op: str = "$unset") -> None:
    names = [n for n in names if isinstance(n, str)]
    for k in names:
        kind, _node, _f = _resolve(root, k)
        if kind == "mirror" and k + SUFFIX not in names:
            out.append(f"{op} {k} tanpa {k}{SUFFIX}")
        elif kind == "sen" and k[:-len(SUFFIX)] not in names:
            out.append(f"{op} {k} tanpa cermin {k[:-len(SUFFIX)]}")


def _is_expr(v: Any) -> bool:
    return isinstance(v, (dict, list)) or (isinstance(v, str) and v.startswith("$"))


def _check_pipeline(root: _Node, stages: list, out: list) -> None:
    """Update pipeline: `_sen` yang dihitung (ekspresi) wajib diikuti — di tahap BERIKUTNYA (satu tahap `$set` membaca
    dokumen masukan yang sama) — cermin `{"$divide": ["$<f>_sen", 100]}`; cermin hanya boleh bentuk itu atau literal
    berpasangan (dicek seperti `$set`)."""
    pending: set[str] = set()
    for st in stages:
        if not isinstance(st, dict):
            continue
        for op, body in st.items():
            if op in ("$set", "$addFields") and isinstance(body, dict):
                computed: set[str] = set()
                for k, v in body.items():
                    kind, node, f = _resolve(root, k) if isinstance(k, str) else (None, None, None)
                    if kind == "sen":
                        mirror_v = body.get(k[:-len(SUFFIX)])
                        if _is_expr(v) or k[:-len(SUFFIX)] not in body or _is_expr(mirror_v):
                            computed.add(k)           # cermin wajib `$divide` di tahap berikutnya
                    elif kind == "mirror" and v == {"$divide": [f"${k}{SUFFIX}", SEN_PER_RUPIAH]}:
                        if k + SUFFIX in body:
                            out.append(f"pipeline {k} diturunkan dari {k}{SUFFIX} lama (tahap yang sama) — "
                                       "pakai money.inc_pipeline")
                        pending.discard(k + SUFFIX)
                    elif kind == "mirror" and _is_expr(v):
                        out.append(f"pipeline {k} dihitung bukan dari {k}{SUFFIX} (pakai money.inc_pipeline)")
                    elif kind == "mirror":            # literal: pasangan literal di tahap yang sama
                        sk = k + SUFFIX
                        sv = body.get(sk)
                        n0 = len(out)
                        _pair(out, k, True, v, sk in body and not _is_expr(sv), sv, f in node.zero, whole=False)
                        out[n0:] = [f"pipeline $set {x}" for x in out[n0:]]
                pending |= computed
            elif op == "$unset":
                _check_unset(root, [body] if isinstance(body, str) else body if isinstance(body, list) else [], out,
                             "pipeline $unset")
    for k in sorted(pending):
        out.append(f"pipeline {k} dihitung tanpa cermin {k[:-len(SUFFIX)]} = {k}/100 di tahap berikutnya "
                   "(pakai money.inc_pipeline)")


def check_document(coll: str, doc: Any) -> list[str]:
    """Dokumen utuh (insert / replace / bulk InsertOne-ReplaceOne) → daftar pelanggaran ([] = sah)."""
    n = tree(coll)
    out: list[str] = []
    if n is not None and isinstance(doc, dict):
        _check_obj(n, doc, "", out)
    return out


def check_update(coll: str, update: Any) -> list[str]:
    """Dokumen operator update atau pipeline (list) → daftar pelanggaran ([] = sah)."""
    n = tree(coll)
    out: list[str] = []
    if n is None or update is None:
        return out
    if isinstance(update, (list, tuple)):
        _check_pipeline(n, list(update), out)
        return out
    if not isinstance(update, dict):
        return out
    for op, body in update.items():
        if not isinstance(body, dict):
            continue
        if op in ("$set", "$setOnInsert"):
            _check_set(n, op, body, out)
        elif op == "$unset":
            _check_unset(n, list(body), out)
        elif op in _NO_DELTA:
            for k, v in body.items():
                kinds = {_resolve(n, k)[0] if isinstance(k, str) else None,
                         _resolve(n, v)[0] if op == "$rename" and isinstance(v, str) else None}
                if kinds & {"mirror", "sen"}:
                    out.append(f"{op} pada {k} (cermin/sen hanya lewat money.inc_pipeline / money.dual)")
        elif op in ("$push", "$addToSet"):
            for k, v in body.items():
                kind, node, _f = _resolve(n, k) if isinstance(k, str) else (None, None, None)
                if kind == "rows":
                    rows = v.get("$each") if isinstance(v, dict) and "$each" in v else [v]
                    _check_rows(node, rows, f"{op} {k}[].", out)
    return out


def _bulk_issues(coll: str, requests: list) -> list[str]:
    out: list[str] = []
    for r in requests:
        cls = type(r).__name__
        body = getattr(r, "_doc", None)
        if cls in ("InsertOne", "ReplaceOne"):
            out += check_document(coll, body)
        elif cls in ("UpdateOne", "UpdateMany"):
            out += check_update(coll, body)
    return out


def enforce(coll: str, op: str, issues: list[str]) -> None:
    """Pelanggaran → `error`: log + MoneyMirrorError; `warn`: log + lanjut."""
    if not issues:
        return
    m = mode()
    logger.error("MONEY_MIRROR_VIOLATION %s.%s (%s): %s", coll, op, m, "; ".join(issues[:10]))
    if m == "error":
        raise MoneyMirrorError(coll, op, issues)


def _active() -> bool:
    return _BYPASS.get() is None and mode() != "off"


def _arg(a: tuple, k: dict, i: int, name: str) -> Any:
    return a[i] if len(a) > i else k.get(name)


# ───────────────────────────── pembungkus koleksi & kursor ─────────────────────────────
class _Cursor:
    """Kursor `find` yang menghidrasi setiap dokumen; metode berantai (sort/skip/limit/...) tetap mengembalikan kursor
    terbungkus ini; atribut lain diteruskan apa adanya."""
    __slots__ = ("_cur", "_coll")

    def __init__(self, cur, coll: str):
        self._cur, self._coll = cur, coll

    def __getattr__(self, name: str):
        attr = getattr(self._cur, name)
        if not callable(attr):
            return attr
        cur, me = self._cur, self

        def call(*a, **k):
            r = attr(*a, **k)
            return me if r is cur else r
        return call

    def clone(self):
        return _Cursor(self._cur.clone(), self._coll)

    def __aiter__(self):
        return self

    async def __anext__(self):
        return hydrate(self._coll, await self._cur.__anext__())

    async def next(self):
        return await self.__anext__()

    async def to_list(self, *a, **k):
        docs = await self._cur.to_list(*a, **k)
        if _BYPASS.get() is None:
            for d in docs:
                hydrate(self._coll, d)
        return docs


class MoneyCollection:
    """Koleksi sen: baca dihidrasi dari `_sen`, tulis diperiksa pasangan cermin ↔ sen. Operasi lain diteruskan."""
    __slots__ = ("_col", "_coll")

    def __init__(self, col, coll: str):
        self._col, self._coll = col, coll

    def __getattr__(self, name: str):
        return getattr(self._col, name)

    @property
    def name(self) -> str:
        return self._col.name

    def __eq__(self, other):
        return self._col == (other._col if isinstance(other, MoneyCollection) else other)

    def __hash__(self):
        return hash(self._col)

    def __repr__(self) -> str:
        return f"<{self._col!r} (uang dari _sen)>"

    def _guard_doc(self, op: str, doc) -> None:
        if _active():
            enforce(self._coll, op, check_document(self._coll, doc))

    def _guard_update(self, op: str, update) -> None:
        if _active():
            enforce(self._coll, op, check_update(self._coll, update))

    # baca
    def find(self, *a, **k):
        return _Cursor(self._col.find(*a, **k), self._coll)

    async def find_one(self, *a, **k):
        return hydrate(self._coll, await self._col.find_one(*a, **k))

    async def find_one_and_delete(self, *a, **k):
        return hydrate(self._coll, await self._col.find_one_and_delete(*a, **k))

    # tulis
    async def find_one_and_update(self, *a, **k):
        self._guard_update("find_one_and_update", _arg(a, k, 1, "update"))
        return hydrate(self._coll, await self._col.find_one_and_update(*a, **k))

    async def find_one_and_replace(self, *a, **k):
        self._guard_doc("find_one_and_replace", _arg(a, k, 1, "replacement"))
        return hydrate(self._coll, await self._col.find_one_and_replace(*a, **k))

    async def insert_one(self, *a, **k):
        self._guard_doc("insert_one", _arg(a, k, 0, "document"))
        return await self._col.insert_one(*a, **k)

    async def insert_many(self, documents, *a, **k):
        documents = list(documents)                 # generator → list (diperiksa lalu dikirim apa adanya)
        if _active():
            enforce(self._coll, "insert_many", [x for d in documents for x in check_document(self._coll, d)])
        return await self._col.insert_many(documents, *a, **k)

    async def replace_one(self, *a, **k):
        self._guard_doc("replace_one", _arg(a, k, 1, "replacement"))
        return await self._col.replace_one(*a, **k)

    async def update_one(self, *a, **k):
        self._guard_update("update_one", _arg(a, k, 1, "update"))
        return await self._col.update_one(*a, **k)

    async def update_many(self, *a, **k):
        self._guard_update("update_many", _arg(a, k, 1, "update"))
        return await self._col.update_many(*a, **k)

    async def bulk_write(self, requests, *a, **k):
        requests = list(requests)
        if _active():
            enforce(self._coll, "bulk_write", _bulk_issues(self._coll, requests))
        return await self._col.bulk_write(requests, *a, **k)


def wrap(col):
    """Pembungkus untuk koleksi `MONEY_SPEC` (dipanggil `core.db._bind`); koleksi lain dikembalikan apa adanya."""
    try:
        name = col.name
    except AttributeError:
        return col
    return MoneyCollection(col, name) if tree(name) is not None else col
