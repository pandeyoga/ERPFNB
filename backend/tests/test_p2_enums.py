"""P2-2 (audit data 2026-12-12) — kosakata pusat `core/enums.py` (L-40: E-64, A1-28; E-43 sudah P1-3).

Status dokumen uang dulu literal tersebar: pembaca mencari nilai yang tidak pernah ditulis (AP `overdue`, GR
`completed`/`received`, AR `void`, JE `reversed`, periode `closing`) → hasil kosong diam-diam. Tes registri memindai
semua query/update/klaim langsung pada koleksi di `STATUS_VOCAB` (services/ + routers/) dan menolak literal di luar
kosakata. Tanpa jaringan/DB.
"""
import ast
import os
import typing

BACKEND = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
_CLAIM_FUNCS = ("claim_transition", "claimed", "release_claim")
_MAX_DEPTH = 4


class _Resolver:
    """Aliran data minimal satu berkas: nama → nilai terakhir yang di-assign (fungsi terdalam dulu, lalu modul) dan
    `Kelas.KONSTANTA` dari `core.enums` — supaya `q = {...}; db.x.find(q)`, `STATUSES = (...)` dan konstanta enum ikut
    terperiksa, bukan hanya literal langsung di argumen."""

    def __init__(self, tree):
        import core.enums as enums
        self.enums = enums
        self.module: dict = {}
        for st in tree.body:
            for name, value in self._assigns(st):
                self.module[name] = value
        self.funcs: list = []
        for fn in ast.walk(tree):
            if isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef)):
                local: dict = {}
                for st in ast.walk(fn):
                    for name, value in self._assigns(st):
                        local.setdefault(name, []).append((st.lineno, value))
                self.funcs.append((fn.lineno, fn.end_lineno, local))

    @staticmethod
    def _assigns(st):
        if isinstance(st, ast.Assign) and len(st.targets) == 1 and isinstance(st.targets[0], ast.Name):
            yield st.targets[0].id, st.value
        elif isinstance(st, ast.AnnAssign) and isinstance(st.target, ast.Name) and st.value is not None:
            yield st.target.id, st.value

    def name(self, name: str, lineno: int):
        scope = None
        for s, e, local in self.funcs:
            if s <= lineno <= e and (scope is None or s > scope[0]):
                scope = (s, e, local)
        if scope and name in scope[2]:
            cands = [v for ln, v in scope[2][name] if ln <= lineno]
            if cands:
                return cands[-1]
        return self.module.get(name)

    def enum_values(self, node):
        """`PayStatus.OPEN` / `ApStatus.PAID` → nilai string-nya (None bila bukan konstanta core.enums)."""
        if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name):
            cls = getattr(self.enums, node.value.id, None)
            val = getattr(cls, node.attr, None) if isinstance(cls, type) else None
            if isinstance(val, str):
                return [val]
            if isinstance(val, (tuple, list, set, frozenset)):
                return [v for v in val if isinstance(v, str)]
        return None


def _lits(node, res, lineno, depth=0):
    """Literal string di sebuah nilai filter/update: "x", ["a","b"], {"$in": [...]}, cond ? "a" : "b", nama variabel,
    list(X), konstanta core.enums."""
    if depth > _MAX_DEPTH:
        return
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        yield node.value
    elif isinstance(node, (ast.List, ast.Tuple, ast.Set)):
        for e in node.elts:
            yield from _lits(e.value if isinstance(e, ast.Starred) else e, res, lineno, depth + 1)
    elif isinstance(node, ast.IfExp):
        yield from _lits(node.body, res, lineno, depth + 1)
        yield from _lits(node.orelse, res, lineno, depth + 1)
    elif isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
        yield from _lits(node.left, res, lineno, depth + 1)
        yield from _lits(node.right, res, lineno, depth + 1)
    elif isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id in (
            "list", "tuple", "set", "frozenset") and len(node.args) == 1:
        yield from _lits(node.args[0], res, lineno, depth + 1)
    elif isinstance(node, ast.Name):
        target = res.name(node.id, lineno)
        if target is not None:
            yield from _lits(target, res, lineno, depth + 1)
    elif isinstance(node, ast.Attribute):
        yield from (res.enum_values(node) or [])
    elif isinstance(node, ast.Dict):
        for k, v in zip(node.keys, node.values):
            if isinstance(k, ast.Constant) and k.value in ("$in", "$nin", "$ne", "$eq"):
                yield from _lits(v, res, lineno, depth + 1)


def _scan_dict(d, fields, hit, res, lineno, depth=0):
    if depth > _MAX_DEPTH:
        return
    if isinstance(d, ast.Name):
        d = res.name(d.id, lineno)
    if not isinstance(d, ast.Dict):
        return
    for k, v in zip(d.keys, d.values):
        if k is None:                                   # {**base, ...}
            _scan_dict(v, fields, hit, res, lineno, depth + 1)
            continue
        if not isinstance(k, ast.Constant) or not isinstance(k.value, str):
            continue
        if k.value in fields:
            for s in _lits(v, res, lineno):
                hit(k.value, s)
        elif k.value.startswith("$"):
            if isinstance(v, (ast.Dict, ast.Name)):
                _scan_dict(v, fields, hit, res, lineno, depth + 1)
            elif isinstance(v, ast.List):
                for e in v.elts:
                    _scan_dict(e, fields, hit, res, lineno, depth + 1)


def _collection(call, colls):
    f = call.func
    if isinstance(f, ast.Attribute):
        v = f.value
        if isinstance(v, ast.Attribute) and v.attr in colls:
            return v.attr
        if isinstance(v, ast.Subscript) and isinstance(v.slice, ast.Constant) and v.slice.value in colls:
            return v.slice.value
    name = f.attr if isinstance(f, ast.Attribute) else getattr(f, "id", None)
    if name in _CLAIM_FUNCS and call.args and isinstance(call.args[0], ast.Constant) and call.args[0].value in colls:
        return call.args[0].value
    return None


def scan_status_literals(vocab: dict) -> list[str]:
    """Pelanggaran `berkas:baris koleksi.field='nilai'` untuk literal di luar `vocab[(koleksi, field)]`."""
    colls = {c for c, _f in vocab}
    fields_of: dict[str, set] = {}
    for c, f in vocab:
        fields_of.setdefault(c, set()).add(f)
    bad: set[str] = set()
    for sub in ("services", "routers"):
        for dp, _dn, fns in os.walk(os.path.join(BACKEND, sub)):
            for fn in fns:
                if not fn.endswith(".py"):
                    continue
                path = os.path.join(dp, fn)
                rel = os.path.relpath(path, BACKEND)
                tree = ast.parse(open(path, encoding="utf-8").read())
                res = _Resolver(tree)
                for node in ast.walk(tree):
                    if not isinstance(node, ast.Call):
                        continue
                    coll = _collection(node, colls)
                    if not coll:
                        continue

                    def hit(field, value, _c=coll, _n=node):
                        if value not in vocab[(_c, field)]:
                            bad.add(f"{rel}:{_n.lineno} {_c}.{field}={value!r}")
                    name = node.func.attr if isinstance(node.func, ast.Attribute) else node.func.id
                    if name in _CLAIM_FUNCS:
                        field = next((kw.value.value for kw in node.keywords
                                      if kw.arg == "field" and isinstance(kw.value, ast.Constant)), "status")
                        if field in fields_of[coll]:
                            for a in node.args[2:5]:
                                for s in _lits(a, res, node.lineno):
                                    hit(field, s)
                        continue
                    for a in node.args[:2]:
                        _scan_dict(a, fields_of[coll], hit, res, node.lineno)
    return sorted(bad)


def test_status_literals_are_in_central_vocabulary():
    """E-64 / A1-28 (L-40): setiap literal status pada query/update/klaim koleksi uang ada di kosakata pusat — pembaca
    tidak boleh mencari status yang tidak pernah ditulis (dulu: AP `overdue` di posisi kas/briefing/digest/jadwal
    laporan, GR `completed`/`received` di perbandingan vendor, AR `void` di subledger/rollback impor)."""
    from core.enums import STATUS_VOCAB
    bad = scan_status_literals(STATUS_VOCAB)
    assert not bad, "Status di luar core/enums.STATUS_VOCAB:\n" + "\n".join(bad)


def test_scanner_detects_stale_literal(tmp_path, monkeypatch):
    """Detektor sendiri diuji: literal basi di filter `$in`, `$set`, klaim, dan cabang IfExp tertangkap."""
    import tests.test_p2_enums as me
    root = tmp_path / "b"
    (root / "services").mkdir(parents=True)
    (root / "routers").mkdir()
    (root / "services" / "x.py").write_text(
        "async def f(db, ok):\n"
        "    await db.ap_ledgers.find({'status': {'$in': ['open', 'overdue']}})\n"
        "    await db.ap_ledgers.update_one({'id': 1}, {'$set': {'status': 'paid' if ok else 'lunas'}})\n"
        "    await claim_transition('ap_ledgers', 'i', 'open', 'closing')\n"
        "    q = {'deleted_at': None, 'status': {'$nin': list(_DONE)}}\n"
        "    await db.ap_ledgers.count_documents(q)\n"
        "    await db.ap_ledgers.find({'status': {'$in': ArStatus.RECEIVABLE}})\n"
        "_DONE = ('paid', 'void')\n")
    monkeypatch.setattr(me, "BACKEND", str(root))
    bad = me.scan_status_literals({("ap_ledgers", "status"): frozenset({"open", "partial", "paid"})})
    assert {b.split(" ", 1)[1] for b in bad} == {"ap_ledgers.status='closing'", "ap_ledgers.status='lunas'",
                                                  "ap_ledgers.status='overdue'", "ap_ledgers.status='void'",
                                                  "ap_ledgers.status='sent'"}


def test_journal_and_period_models_match_vocabulary():
    """A1-28: model JE mendokumentasikan `draft/posted/reversed` padahal yang ditulis `posted`/`void` + flag `reversed`;
    periode `closing` tidak pernah ditulis. Model kini = kosakata pusat."""
    from core.enums import JournalStatus, PeriodStatus
    from models.journal import AccountingPeriod, JournalEntry
    assert set(typing.get_args(JournalEntry.model_fields["status"].annotation)) == JournalStatus.ALL
    assert set(typing.get_args(AccountingPeriod.model_fields["status"].annotation)) == PeriodStatus.ALL
    assert JournalEntry(entry_date="2026-12-01", period="2026-12", source_type="manual", description="x").status \
        == JournalStatus.POSTED


def test_frontend_reads_reversed_flag_not_status():
    """A1-28: halaman detail jurnal dulu menampilkan banner 'JE ini di-reverse' bila `status === "reversed"` — status
    itu tidak pernah ditulis (jurnal dibalik tetap `posted` + `reversed: true`), banner tidak pernah tampil."""
    src = open(os.path.join(BACKEND, "..", "frontend", "src", "portals", "finance", "JournalDetail.jsx"),
               encoding="utf-8").read()
    assert 'status === "reversed"' not in src and "je.reversed &&" in src
