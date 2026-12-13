"""P3 (ADR-0012 integer sen, docs/money/RENCANA_INTEGER_SEN.md §7): detektor gerbang ratchet G16–G18.

G16 = float()/round(, 2) pada field uang; G17 = tulis-ganda rupiah/`_sen` tidak lengkap di koleksi sen (kunci
`MONEY_SPEC` di services/_money/spec.py); G18 = `$sum`/perbandingan pada field rupiah lama + konversi sen manual.
Setiap detektor diuji di repo palsu dengan spesifikasi fixture (contoh positif & negatif) supaya gerbang tidak "hijau"
karena pemindai rusak. Offline, tanpa DB.
"""
import importlib.util
import os
import textwrap

import pytest

_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "scripts", "audit_data")


@pytest.fixture(scope="module")
def gates_mod():
    spec = importlib.util.spec_from_file_location("audit_gates_p3_money", os.path.join(_DIR, "gates.py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _w(root, rel, txt):
    p = root / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(textwrap.dedent(txt), encoding="utf-8")
    return p


@pytest.fixture
def repo(gates_mod, tmp_path, monkeypatch):
    for sub in ("core", "services", "routers", "utils", "repositories", "seed", "tests"):
        (tmp_path / "backend" / sub).mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(gates_mod, "REPO", str(tmp_path))
    monkeypatch.setattr(gates_mod, "BACKEND", str(tmp_path / "backend"))
    monkeypatch.setattr(gates_mod, "_CACHE", {})
    return tmp_path


# Spesifikasi fixture: kontrak U1 — MONEY_SPEC: dict[str, CollSpec(version, scalars, arrays, zero_default)]
_SPEC = '''
from dataclasses import dataclass, field


@dataclass(frozen=True)
class CollSpec:
    version: int
    scalars: tuple = ()
    arrays: dict = field(default_factory=dict)
    zero_default: bool = True


_ORDERS = CollSpec(1, ("total", "paid"), {"lines": ("amount",)}, True)
MONEY_SPEC: dict = {"orders": _ORDERS}
'''


def _flagged(entries):
    return {e.split(":", 1)[0] for e in entries}


# ── daftar gerbang & konfigurasi ─────────────────────────────────────────────────────────────────────────────────
def test_gerbang_p3_terdaftar_dan_modul_inti(gates_mod):
    assert [k for k in gates_mod.GATES if k in ("G16", "G17", "G18")] == ["G16", "G17", "G18"]
    base = gates_mod.load_baseline()
    assert {"G16", "G17", "G18"} <= set(base)
    assert "backend/core/money.py" in gates_mod.PR_UANG_PATHS and "backend/core/money.py" in gates_mod.MODUL_INTI_UANG
    assert "backend/services/_money/" in gates_mod.PR_UANG_PATHS
    assert "backend/services/_money/*.py" in gates_mod.MODUL_INTI_UANG


# ── G16 ──────────────────────────────────────────────────────────────────────────────────────────────────────────
def test_g16_float_dan_round2_pada_uang(gates_mod, repo):
    _w(repo, "backend/services/inv.py", '''
        def f(inv, qty, x):
            a = float(inv["total"])
            b = round(inv.get("amount"), 2)
            doc = {"subtotal": float(x)}
            discount = float(x)
            c = float(qty)                      # bukan uang
            d = round(inv["total"])             # bukan round(, 2)
            e = float(inv["total"])  # money-ok: kurs tampilan grafik, tidak disimpan
            # money-ok: rasio persentase untuk tampilan, tidak dijumlahkan
            g = {
                "ratio": float(inv["total"]) / 3,
            }
            h = float(inv["total"])  # money-ok:
            return a, b, doc, discount, c, d, e, g, h
    ''')
    _w(repo, "backend/routers/r.py", '''
        def r(body):
            return float(body.amount)
    ''')
    _w(repo, "backend/core/money.py", "def cents_to_float(c):\n    return float(c_total) / 100\n")
    _w(repo, "backend/tests/test_x.py", "def t(total):\n    return float(total)\n")
    got = gates_mod.g16()
    lines = sorted(int(s.split(":")[1].split()[0]) for s in got if s.startswith("services/inv.py"))
    # baris 3 (float total), 4 (round amount, 2), 5 (dict key subtotal), 6 (target discount), 14 (money-ok tanpa alasan)
    assert lines == [3, 4, 5, 6, 14], got
    assert any(s.startswith("routers/r.py:3") for s in got)
    assert not any(s.startswith(("core/", "tests/")) for s in got)


# ── spesifikasi koleksi sen ──────────────────────────────────────────────────────────────────────────────────────
def test_spec_tidak_ada_berarti_nol(gates_mod, repo):
    _w(repo, "backend/services/a.py", '''
        async def f(db):
            await db.orders.insert_one({"total": 1})
            return await db.orders.find({"total": {"$gt": 0}}).to_list(None)
    ''')
    mf = gates_mod.money_fields_mod()
    assert mf.load_money_spec(gates_mod.BACKEND) == ({}, [])
    assert gates_mod.g17() == [] and gates_mod.g18() == []


@pytest.mark.parametrize("src,expected", [
    (_SPEC, {"orders": {"total", "paid", "lines.amount"}}),
    # kata kunci, Name konstanta, gabungan **, MappingProxyType, nama ber-sufiks _sen dinormalkan
    ('''
from types import MappingProxyType
from services._money.types import CollSpec
_F1 = {"journal_entries": CollSpec(version=1, scalars=("total_dr", "total_cr"), arrays={"lines": ("dr_sen", "cr")},
                                   zero_default=True)}
_SCALARS = ("amount",)
MONEY_SPEC = MappingProxyType({**_F1, "recurring_journals": CollSpec(1, _SCALARS + ("fee",), None, False)})
''', {"journal_entries": {"total_dr", "total_cr", "lines.dr", "lines.cr"}, "recurring_journals": {"amount", "fee"}}),
    # urutan field kelas CollSpec di modul menentukan argumen posisional
    ('''
from typing import NamedTuple
class CollSpec(NamedTuple):
    scalars: tuple
    version: int
    arrays: dict
    zero_default: bool
MONEY_SPEC = {"fixed_assets": CollSpec(("book_value",), 2, dict(events=("amount",)), True)}
''', {"fixed_assets": {"book_value", "events.amount"}}),
])
def test_spec_dibaca_statis(gates_mod, src, expected):
    mf = gates_mod.money_fields_mod()
    assert mf.spec_static(textwrap.dedent(src)) == expected


def test_spec_dinamis_lewat_impor_dan_tak_terbaca_gagal_tertutup(gates_mod, repo):
    mf = gates_mod.money_fields_mod()
    _w(repo, "backend/services/__init__.py", "")
    _w(repo, "backend/services/_money/__init__.py", "")
    _w(repo, "backend/services/_money/spec.py", _SPEC + '''
MONEY_SPEC = {c: CollSpec(1, ("total",), {}, True) for c in ("orders", "invoices")}
''')
    with pytest.raises(mf.SpecDynamic):
        mf.spec_static((repo / "backend/services/_money/spec.py").read_text())
    assert mf.load_money_spec(gates_mod.BACKEND) == ({"orders": {"total"}, "invoices": {"total"}}, [])

    _w(repo, "backend/services/_money/spec.py", "MONEY_SPEC = build_spec()\n")
    spec, errors = mf.load_money_spec(gates_mod.BACKEND)
    assert spec == {} and len(errors) == 1 and "MONEY_SPEC tidak terbaca" in errors[0]
    gates_mod._CACHE.clear()
    assert gates_mod.g17() == errors, "spesifikasi tak terbaca = pelanggaran G17 (bukan 0 diam-diam)"


# ── G17 ──────────────────────────────────────────────────────────────────────────────────────────────────────────
_G17_POS = {
    "rupiah_tanpa_sen": '''
        async def f(db, c):
            await db.orders.insert_one({"id": "1", "total": c / 100, "total_sen": c, "paid": 0})
    ''',
    "sen_tanpa_cermin": '''
        async def f(db, c):
            await db.orders.insert_one({"id": "1", "total_sen": c})
    ''',
    "set_rupiah": '''
        async def f(db, x):
            await db.orders.update_one({"id": "1"}, {"$set": {"paid": x, "status": "paid"}})
    ''',
    "inc_rupiah": '''
        async def f(db, x):
            await db.orders.update_one({"id": "1"}, {"$inc": {"paid": x}})
    ''',
    "inc_keduanya": '''
        async def f(db, x, c):
            await db.orders.update_one({"id": "1"}, {"$inc": {"paid": x, "paid_sen": c}})
    ''',
    "spread_parameter": '''
        async def f(db, doc):
            await db.orders.insert_one({**doc, "status": "draft"})
    ''',
    "spread_opsional": '''
        from core import money
        async def f(db, c, extra=None):
            await db.orders.insert_one({**money.dual("total", c), **money.dual("paid", 0), **(extra or {})})
    ''',
    "builder_modul_lain": '''
        from services.order_builder import build_order
        async def f(db, body):
            await db.orders.insert_one(build_order(body))
    ''',
    "push_tak_terlacak": '''
        async def f(db, line):
            await db.orders.update_one({"id": "1"}, {"$push": {"lines": line}})
    ''',
    "array_tanpa_sen": '''
        from core import money
        async def f(db, c):
            await db.orders.insert_one({**money.dual("total", c), **money.dual("paid", 0),
                                        "lines": [{"sku": "A", "amount": c / 100}]})
    ''',
    "set_posisional": '''
        async def f(db, x):
            await db.orders.update_one({"id": "1", "lines.sku": "A"}, {"$set": {"lines.$.amount": x}})
    ''',
    "bulk": '''
        from pymongo import UpdateOne
        async def f(db, rows):
            await db.orders.bulk_write([UpdateOne({"id": r["id"]}, {"$set": {"total": r["t"]}}) for r in rows])
    ''',
    "pipeline_add": '''
        async def f(db, x):
            await db.orders.update_one({"id": "1"}, [{"$set": {"total": {"$add": ["$total", x]}}}])
    ''',
    "set_parameter": '''
        async def f(db, patch):
            await db.orders.update_one({"id": "1"}, {"$set": patch})
    ''',
    "seed_ikut": '''
        async def seed(db):
            await db.orders.insert_many([{"id": "1", "total": 10, "paid": 0, "lines": []}])
    ''',
}

_G17_NEG = {
    "dual_lengkap": '''
        from core import money
        async def f(db, c):
            await db.orders.insert_one({"id": "1", **money.dual("total", c), **money.dual("paid", 0), "lines": []})
    ''',
    "literal_lengkap": '''
        async def f(db, c):
            await db.orders.insert_one({"id": "1", "total": c / 100, "total_sen": c, "paid": 0, "paid_sen": 0,
                                        "lines": [{"sku": "A", "amount": c / 100, "amount_sen": c}]})
    ''',
    "inc_pipeline": '''
        from core import money
        async def f(db, d):
            await db.orders.update_one({"id": "1"}, money.inc_pipeline("paid", d))
    ''',
    "inc_pipeline_bintang": '''
        from core.money import inc_pipeline
        async def f(db, d):
            await db.orders.update_one({"id": "1"}, [*inc_pipeline("paid", d), {"$set": {"status": "paid"}}])
    ''',
    "set_dual": '''
        from core import money
        async def f(db, c):
            await db.orders.update_one({"id": "1"}, {"$set": money.dual("total", c), "$unset": {"x": ""}})
    ''',
    "status_saja": '''
        async def f(db):
            await db.orders.update_one({"id": "1", "status": "draft"}, {"$set": {"status": "posted"}})
    ''',
    "pembungkus_tepercaya": '''
        from services._money import write as money_write
        async def f(db, doc):
            await db.orders.insert_one(money_write.with_sen("orders", doc))
    ''',
    "koleksi_lain": '''
        async def f(db, x):
            await db.invoices.insert_one({"total": x})
            await db.invoices.update_one({"id": "1"}, {"$inc": {"paid": x}})
    ''',
    "salinan_tersimpan": '''
        async def f(db, i):
            doc = await db.orders.find_one({"id": i})
            doc["status"] = "archived"
            await db.orders.replace_one({"id": i}, doc)
    ''',
    "money_ok": '''
        async def f(db, x):
            # money-ok: migrasi satu kali menulis cermin rupiah dari _sen yang sudah ada (data_migrations)
            await db.orders.update_one({"id": "1"}, {"$set": {"total": x}})
    ''',
}


def test_g17_tulis_ganda_tidak_lengkap(gates_mod, repo):
    _w(repo, "backend/services/_money/spec.py", _SPEC)
    for name, src in _G17_POS.items():
        _w(repo, f"backend/{'seed' if name.startswith('seed') else 'services'}/p_{name}.py", src)
    for name, src in _G17_NEG.items():
        _w(repo, f"backend/services/n_{name}.py", src)
    _w(repo, "backend/core/money.py", '''
        async def f(db, x):
            await db.orders.update_one({"id": "1"}, {"$inc": {"paid": x}})
    ''')
    got = gates_mod.g17()
    flagged = _flagged(got)
    expected = {f"{'seed' if n.startswith('seed') else 'services'}/p_{n}.py" for n in _G17_POS}
    assert flagged == expected, (sorted(flagged ^ expected), got)
    text = "\n".join(got)
    assert "total_sen tanpa cermin total" in text and "paid tanpa paid_sen" in text
    assert "$inc pada paid (pakai money.inc_pipeline)" in text and "$inc pada paid_sen" in text
    assert "isi array lines tak terlacak" in text and "lines.amount tanpa lines.amount_sen" in text
    assert "dokumen tak terlacak (build_order)" in text and "update tak terlacak ($set)" in text
    assert all(" orders: " in e for e in got)


# ── G18 ──────────────────────────────────────────────────────────────────────────────────────────────────────────
_G18_POS = {
    "sum_rupiah": '''
        async def f(db):
            return await db.orders.aggregate([{"$group": {"_id": None, "t": {"$sum": "$total"}}}]).to_list(1)
    ''',
    "sum_array": '''
        async def f(db):
            pipe = [{"$unwind": "$lines"}]
            pipe.append({"$group": {"_id": "$lines.sku", "t": {"$sum": "$lines.amount"}}})
            return await db.orders.aggregate(pipe).to_list(None)
    ''',
    "find_gt": '''
        async def f(db):
            return await db.orders.find({"status": "open", "total": {"$gt": 0}}).to_list(None)
    ''',
    "expr_lt": '''
        async def f(db):
            return await db.orders.count_documents({"$expr": {"$lt": ["$paid", "$total_sen"]}})
    ''',
    "filter_update_gte": '''
        from core import money
        async def f(db, c):
            await db.orders.update_one({"id": "1", "paid": {"$gte": 5}}, money.inc_pipeline("paid", c))
    ''',
    "match_array": '''
        async def f(db):
            return await db.orders.aggregate([{"$unwind": "$lines"},
                                              {"$match": {"lines.amount": {"$lte": 0}}}]).to_list(None)
    ''',
    "konversi_bagi": '''
        def f(doc):
            return doc["total_sen"] / 100
    ''',
    "konversi_kali": '''
        def f(total):
            total_sen = total * 100
            return total_sen
    ''',
    "int_round": '''
        def f(amount):
            return int(round(amount * 100))
    ''',
}

_G18_NEG = {
    "sum_sen": '''
        async def f(db):
            return await db.orders.aggregate([{"$group": {"_id": None, "t": {"$sum": "$total_sen"}}}]).to_list(1)
    ''',
    "find_sen": '''
        async def f(db):
            return await db.orders.find({"total_sen": {"$gt": 0}, "qty": {"$lt": 3}}).to_list(None)
    ''',
    "koleksi_lain": '''
        async def f(db):
            return await db.invoices.find({"total": {"$gt": 0}}).to_list(None)
    ''',
    "persentase": '''
        def f(amount, rate):
            return amount * rate / 100
    ''',
    "money_ok": '''
        def f(doc):
            return doc["total_sen"] / 100  # money-ok: teks log diagnostik, bukan nilai yang disimpan
    ''',
}


def test_g18_baca_rupiah_lama_dan_konversi_manual(gates_mod, repo):
    _w(repo, "backend/services/_money/spec.py", _SPEC)
    for name, src in _G18_POS.items():
        _w(repo, f"backend/{'utils' if name == 'int_round' else 'services'}/p_{name}.py", src)
    for name, src in _G18_NEG.items():
        _w(repo, f"backend/services/n_{name}.py", src)
    _w(repo, "backend/core/money.py", "def from_cents(total_sen):\n    return total_sen / 100\n")
    got = gates_mod.g18()
    expected = {f"{'utils' if n == 'int_round' else 'services'}/p_{n}.py" for n in _G18_POS}
    assert _flagged(got) == expected, (sorted(_flagged(got) ^ expected), got)
    text = "\n".join(got)
    assert "$sum $total (pakai total_sen)" in text and "$sum $lines.amount" in text
    assert "perbandingan $gt pada total" in text and "perbandingan $lt pada $paid" in text
    assert "perbandingan $lte pada lines.amount" in text and "int(round(uang * 100))" in text
    # $inc pada rupiah dihitung di G17 saja — tidak ganda di G18
    _w(repo, "backend/services/p_inc.py", '''
        async def f(db, x):
            await db.orders.update_one({"id": "1"}, {"$inc": {"paid": x}})
    ''')
    gates_mod._CACHE.clear()
    assert "services/p_inc.py" in _flagged(gates_mod.g17()) and "services/p_inc.py" not in _flagged(gates_mod.g18())


def test_g18_tanpa_spesifikasi_hanya_konversi_manual(gates_mod, repo):
    _w(repo, "backend/services/a.py", '''
        async def f(db, doc):
            await db.orders.find({"total": {"$gt": 0}}).to_list(None)
            return doc["paid_sen"] // 100
    ''')
    assert [s.split(" ")[0] for s in gates_mod.g18()] == ["services/a.py:4"]
    assert gates_mod.g17() == []


def test_money_ok_wajib_beralasan(gates_mod):
    mf = gates_mod.money_fields_mod()
    src = "a = 1  # money-ok: tampilan\nb = 2  # money-ok:\nc = 3  # money-ok\n"
    assert mf.ok_lines(src) == {1}
