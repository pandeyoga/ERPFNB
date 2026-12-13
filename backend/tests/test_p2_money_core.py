"""Fondasi uang integer sen `core/money.py` — ADR-0012 (P2-8 / L-38, KP-14; E-61, B-11, R1-14, R6-06). Tanpa jaringan/DB.

Uji properti memakai `random.Random` berbenih tetap (hypothesis tidak ada di lockfile): deterministik, ribuan kasus.
Properti utama: alokasi selalu berjumlah tepat, round-trip sen ↔ rupiah, batas int64, dan kesesuaian dengan aturan
pembulatan yang SUDAH ada (buku besar `_to_sen`, batas API `money_in._sen`, pajak `round_rupiah` / `_allocate`) —
supaya konversi per fase nanti tidak mengubah angka.
"""
import ast
import os
import random
from decimal import Decimal, localcontext
from fractions import Fraction

import mongomock_motor
import pytest

from core import money as M
from core.money import MoneyError

RNG_SEED = 20261212
CORE_MONEY = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "core", "money.py")


def _rng():
    return random.Random(RNG_SEED)


def _rand_decimal(r, max_int=10 ** 9, max_places=6):
    places = r.randint(0, max_places)
    n = r.randint(-max_int * 10 ** places, max_int * 10 ** places)
    return Decimal(n).scaleb(-places)


# ───────────────────────────── to_cents / from_cents ─────────────────────────────

@pytest.mark.parametrize("value,cents", [
    (0, 0), (1, 100), (250000, 25_000_000), (-7, -700),
    ("250000", 25_000_000), ("1250.5", 125_050), (" 1250.50 ", 125_050), ("-0.01", -1), ("+3", 300), ("007.10", 710),
    (Decimal("1000.05"), 100_005), (Decimal("-12.30"), -1230),
    (0.1, 10), (1000.05, 100_005), (224000.01, 22_400_001), (-0.0, 0), (1e13, 10 ** 15),
])
def test_to_cents_valid(value, cents):
    assert M.to_cents(value) == cents
    assert type(M.to_cents(value)) is int


@pytest.mark.parametrize("value", [
    float("nan"), float("inf"), float("-inf"), Decimal("NaN"), Decimal("Infinity"), Decimal("-Infinity"), "NaN",
    "Infinity", "inf", True, False, None, [], {}, "", "   ", "abc", "1,5", "1.250.000", "1.250.000,50", "Rp 1000",
    "1e3", "1_000", "--1", "1.", ".5", b"100", complex(1, 0),
])
def test_to_cents_rejects_non_numeric(value):
    with pytest.raises(MoneyError):
        M.to_cents(value)


@pytest.mark.parametrize("value,half_up", [
    (0.1 + 0.2, 30),                       # float bergeser 0.30000000000000004
    (1000.005, 100_001), ("1000.005", 100_001), (Decimal("-0.005"), -1), ("12.344", 1234), (2.675, 268),
])
def test_to_cents_more_than_two_decimals_needs_explicit_rounding(value, half_up):
    with pytest.raises(MoneyError, match="eksplisit"):
        M.to_cents(value)
    assert M.to_cents(value, rounding=M.HALF_UP) == half_up


def test_to_cents_unknown_rounding_mode():
    with pytest.raises(MoneyError):
        M.to_cents("1.005", rounding="ROUND_SOMETIMES")


def test_int64_bounds():
    top = Decimal(M.INT64_MAX).scaleb(-2)
    bottom = Decimal(M.INT64_MIN).scaleb(-2)
    assert M.to_cents(top) == M.INT64_MAX and M.to_cents(bottom) == M.INT64_MIN
    assert M.from_cents(M.INT64_MAX) == top and M.from_cents(M.INT64_MIN) == bottom
    for bad in (Decimal(M.INT64_MAX + 1).scaleb(-2), Decimal(M.INT64_MIN - 1).scaleb(-2), 10 ** 17, str(10 ** 18)):
        with pytest.raises(MoneyError, match="int64"):
            M.to_cents(bad)
    for bad in (M.INT64_MAX + 1, M.INT64_MIN - 1):
        with pytest.raises(MoneyError):
            M.from_cents(bad)
        with pytest.raises(MoneyError):
            M.require_cents(bad)
    with pytest.raises(MoneyError):
        M.sum_cents([M.INT64_MAX, 1])
    assert M.sum_cents([M.INT64_MAX, 1, -1]) == M.INT64_MAX          # yang dicek hasil akhir
    with pytest.raises(MoneyError):
        M.mul_qty(2, M.INT64_MAX)
    assert M.allocate(M.INT64_MAX, [1, 1, 1]) == [3074457345618258603, 3074457345618258602, 3074457345618258602]
    assert sum(M.allocate(M.INT64_MIN, [3, 1, 7])) == M.INT64_MIN


def test_require_cents_rejects_float_and_bool():
    for bad in (100.0, True, "100", Decimal(100), None):
        with pytest.raises(MoneyError):
            M.require_cents(bad)
    assert M.require_cents(5) == 5


def test_round_trip_property():
    r = _rng()
    for _ in range(5000):
        c = r.randint(M.INT64_MIN, M.INT64_MAX)
        d = M.from_cents(c)
        assert d.as_tuple().exponent == -2
        assert M.to_cents(d) == c and M.to_cents(str(d)) == c
        f = r.randint(-M.FLOAT_EXACT_SEN, M.FLOAT_EXACT_SEN)
        assert M.to_cents(M.cents_to_float(f)) == f                  # cermin float/JSON tepat ≤ Rp 10 T
    for edge in (0, 1, -1, 99, 100, M.FLOAT_EXACT_SEN, -M.FLOAT_EXACT_SEN, M.FLOAT_EXACT_SEN - 1):
        assert M.to_cents(M.cents_to_float(edge)) == edge
    with pytest.raises(MoneyError, match="presisi float"):
        M.cents_to_float(M.FLOAT_EXACT_SEN + 1)
    assert repr(M.cents_to_float(0)) == "0.0" and M.cents_to_float(12345) == 123.45


# ───────────────────────────── pembulatan ─────────────────────────────

@pytest.mark.parametrize("mode", M.ROUNDINGS)
def test_rounding_matches_decimal_quantize(mode):
    r = _rng()
    ties = [Decimal(x) for x in ("0.5", "1.5", "2.5", "-0.5", "-1.5", "-2.5", "0.4999", "-0.5001", "7", "-7")]
    for d in ties + [_rand_decimal(r) for _ in range(3000)]:
        assert M.round_sen(d, mode) == int(d.quantize(Decimal(1), rounding=mode)), (d, mode)


def test_round_to_unit_matches_tax_round_rupiah():
    """Padanan sen untuk pembulatan rupiah penuh pajak (PER-11/PJ/2025 Pasal 129, `tax_rules_id.round_rupiah`)."""
    from services.tax_rules_id import round_rupiah
    r = _rng()
    for _ in range(3000):
        d = _rand_decimal(r, max_int=10 ** 10, max_places=2)
        assert M.round_to_unit(M.to_cents(d), 100) == int(round_rupiah(d)) * 100, d
    assert M.round_to_unit(123_450, 1000) == 123_000 and M.round_to_unit(123_500, 1000) == 124_000
    assert M.round_to_unit(-150, 100) == -200
    with pytest.raises(MoneyError):
        M.round_to_unit(100, 0)


def test_compatible_with_ledger_and_api_rounding():
    """`to_cents(x, HALF_UP)` = `_journal._common._to_sen(x)` (gerbang JE) dan nilai yang lolos `money_in.Money`
    (sudah dibulatkan ke sen) dikonversi TANPA pembulatan tambahan — batas API tetap rupiah desimal 2 digit."""
    from models.money_in import MONEY_MAX, _sen
    from services._journal._common import _to_sen
    assert int(MONEY_MAX) * 100 == M.FLOAT_EXACT_SEN
    r = _rng()
    for _ in range(4000):
        x = round(r.uniform(-1e9, 1e9), r.randint(0, 4))
        assert M.to_cents(x, rounding=M.HALF_UP) == _to_sen(x), x
        y = abs(x)
        assert M.to_cents(_sen(y)) == M.to_cents(y, rounding=M.HALF_UP), y


# ───────────────────────────── aritmetika ─────────────────────────────

def test_sum_cents_rejects_non_int():
    assert M.sum_cents([]) == 0 and M.sum_cents([1, 2, -3, 10 ** 15]) == 10 ** 15
    assert M.sum_cents(x for x in (5, 6)) == 11
    for bad in ([1, 2.0], [1, "250000"], [1, None], [True]):           # B-11: tidak ada nilai yang diam-diam diabaikan
        with pytest.raises(MoneyError):
            M.sum_cents(bad)


def test_mul_qty_examples():
    assert M.mul_qty(3, 1_550_000) == 4_650_000
    assert M.mul_qty("1.5", 33_333) == 50_000                 # 49.999,5 → HALF_UP
    assert M.mul_qty("1.5", 33_333, rounding=M.FLOOR) == 49_999
    assert M.mul_qty("0.5", 5, rounding=M.HALF_EVEN) == 2     # 2,5 → genap
    assert M.mul_qty(0.1, 30) == 3                            # bukan 3.0000000000000004
    assert M.mul_qty("-1.5", 33_333) == -50_000               # retur: simetris
    assert M.mul_qty(Decimal("0.125"), 1_000) == 125
    assert M.mul_qty(Fraction(1, 3), 100) == 33
    assert M.mul_qty(1_000_000_000, 1_000_000) == 10 ** 15    # QTY_MAX × harga Rp 10.000
    for bad_qty in (float("nan"), "1,5", None, True):
        with pytest.raises(MoneyError):
            M.mul_qty(bad_qty, 100)
    for bad_price in (100.0, "100", Decimal(100)):
        with pytest.raises(MoneyError):
            M.mul_qty(1, bad_price)


def test_mul_qty_property_exact():
    r = _rng()
    with localcontext() as ctx:
        ctx.prec = 80
        for _ in range(3000):
            q = _rand_decimal(r, max_int=10 ** 6, max_places=6)
            p = r.randint(-10 ** 12, 10 ** 12)
            assert M.mul_qty(q, p) == int((q * p).quantize(Decimal(1), rounding=M.HALF_UP)), (q, p)


def test_pct_and_apply_rate():
    assert M.pct(1_000_000, 11) == 110_000 == M.apply_rate(1_000_000, Decimal("0.11")) == M.apply_rate(1_000_000, 0.11)
    assert M.pct(12_345, "2.5") == 309                        # 308,625 → 309
    assert M.pct(12_345, "2.5", rounding=M.DOWN) == 308
    assert M.pct(-12_345, 2) == -247                          # -246,9 → -247
    assert M.apply_rate(999, Fraction(11, 12)) == 916         # DPP nilai lain 11/12
    with pytest.raises(MoneyError):
        M.pct(100, float("inf"))
    with pytest.raises(MoneyError):
        M.apply_rate(100.5, "0.1")


def test_prorate_and_moving_average_has_no_residue():
    """Rata-rata bergerak: nilai keluar = prorate(nilai_sisa, qty_keluar, qty_sisa). Bila seluruh stok habis lewat
    berapa pun pengeluaran sebagian, Σ nilai keluar = nilai awal PERSIS (tidak ada sen yatim di saldo)."""
    assert M.prorate(1_000, 1, 3) == 333 and M.prorate(1_000, 3, 3) == 1_000 and M.prorate(0, 1, 2) == 0
    assert M.prorate(1_000, "0.5", "1.5") == 333 and M.prorate(-1_000, 2, 3) == -667
    with pytest.raises(MoneyError):
        M.prorate(100, 1, 0)
    r = _rng()
    for _ in range(1500):
        value = r.randint(0, 10 ** 12)
        qty = Decimal(r.randint(1, 10 ** 9)).scaleb(-r.randint(0, 6))
        rem_v, rem_q, out = value, qty, []
        while rem_q > 0:
            take = min(rem_q, Decimal(r.randint(1, 10 ** 9)).scaleb(-r.randint(0, 6)))
            if r.random() < 0.2:
                take = rem_q
            v = M.prorate(rem_v, take, rem_q)
            out.append(v)
            rem_v, rem_q = rem_v - v, rem_q - take
        assert sum(out) == value and rem_v == 0


def test_per_unit():
    assert M.per_unit(1_000_000, 3) == Decimal("3333.333333")
    assert M.per_unit(1_550_000, "1000", places=4) == Decimal("15.5000")
    with pytest.raises(MoneyError):
        M.per_unit(100, 0)


# ───────────────────────────── alokasi ─────────────────────────────

def _check_allocation(total, weights, shares):
    assert len(shares) == len(weights)
    assert sum(shares) == total                               # PERSIS
    ws = [Fraction(Decimal(str(w))) if not isinstance(w, int) else Fraction(w) for w in weights]
    wsum = sum(ws)
    for w, s in zip(ws, shares):
        exact = Fraction(total) * w / wsum
        assert abs(Fraction(s) - exact) < 1, (total, weights, shares)          # lantai atau atap bagian eksak
    for i in range(len(ws)):
        for j in range(len(ws)):
            if ws[i] > ws[j]:
                assert abs(shares[i]) >= abs(shares[j])                       # monoton terhadap bobot


def test_allocate_property_sums_exactly():
    r = _rng()
    for _ in range(4000):
        n = r.randint(1, 12)
        kind = r.random()
        if kind < 0.4:
            weights = [r.randint(0, 10 ** 9) for _ in range(n)]
        elif kind < 0.8:
            weights = [_rand_decimal(r, max_int=10 ** 6, max_places=4).copy_abs() for _ in range(n)]
        else:
            weights = [r.choice([0, 1, 1, 2, 3]) for _ in range(n)]
        if not any(weights):
            weights[r.randrange(n)] = 1
        total = r.choice([r.randint(-10 ** 15, 10 ** 15), r.randint(-n * 2, n * 2), 0, M.INT64_MAX, M.INT64_MIN])
        shares = M.allocate(total, weights)
        _check_allocation(total, weights, shares)
        assert shares == M.allocate(total, list(weights))                   # deterministik
        if total != M.INT64_MIN:
            assert M.allocate(-total, weights) == [-s for s in shares]      # simetris


def test_allocate_matches_tax_allocate():
    """Sama persis dengan `tax_rules_id._allocate` (alokasi PPN ke baris) → bisa menggantikannya tanpa beda angka."""
    from services.tax_rules_id import _allocate
    r = _rng()
    for _ in range(2000):
        n = r.randint(1, 10)
        weights = [Decimal(r.randint(0, 10 ** 8)) for _ in range(n)]
        if not any(weights):
            weights[0] = Decimal(1)
        total = r.randint(0, 10 ** 10)
        assert M.allocate(total, weights) == [int(x) for x in _allocate(Decimal(total), weights)], (total, weights)


def test_allocate_examples_and_errors():
    assert M.allocate(100, [1, 1, 1]) == [34, 33, 33]
    assert M.allocate(-100, [1, 1, 1]) == [-34, -33, -33]
    assert M.allocate(10, [0, 1, 0]) == [0, 10, 0]
    assert M.allocate(0, [0, 0]) == [0, 0] and M.allocate(0, []) == []
    assert M.allocate(5, [Decimal("0.5"), "0.25", 0.25]) == [3, 1, 1]
    assert M.split_even(1_000, 3) == [334, 333, 333] and M.split_even(2, 5) == [1, 1, 0, 0, 0]
    for total, weights in ((1, []), (1, [0, 0]), (1, [1, -1]), (1, [float("nan")]), (1.0, [1]), (1, ["x"])):
        with pytest.raises(MoneyError):
            M.allocate(total, weights)
    for n in (0, -1, 1.0, True):
        with pytest.raises(MoneyError):
            M.split_even(10, n)


def test_document_lines_discount_and_tax_always_sum():
    """R1-14: Σ baris = total untuk ribuan kombinasi qty × harga, diskon header (dialokasikan) dan pajak per baris."""
    r = _rng()
    for _ in range(3000):
        lines = [M.mul_qty(_rand_decimal(r, max_int=500, max_places=3).copy_abs() + Decimal("0.001"),
                           r.randint(1, 5_000_000)) for _ in range(r.randint(1, 8))]
        gross = M.sum_cents(lines)
        discount = r.randint(0, gross)
        line_disc = M.allocate(discount, lines)
        net_lines = [a - d for a, d in zip(lines, line_disc)]
        assert min(net_lines) >= 0 and M.sum_cents(net_lines) == gross - discount
        tax = M.round_to_unit(M.pct(gross - discount, 11), 100)
        line_tax = M.allocate(tax, net_lines) if any(net_lines) else [0] * len(net_lines)
        assert M.sum_cents(line_tax) == (tax if any(net_lines) else 0)


# ───────────────────────────── masa campuran (field `_sen` + cermin rupiah) ─────────────────────────────

def test_field_naming_dual_write_and_mixed_read():
    assert M.sen_field("total") == "total_sen" and M.sen_field("lines.$.amount") == "lines.$.amount_sen"
    for bad in ("", "total_sen"):
        with pytest.raises(MoneyError):
            M.sen_field(bad)
    assert M.dual("total", 12_345) == {"total_sen": 12_345, "total": 123.45}
    with pytest.raises(MoneyError):
        M.dual("total", 123.45)
    assert M.read_cents({"total_sen": 5, "total": 999.0}, "total") == 5          # sen otoritatif
    assert M.read_cents({"total": 0.1 + 0.2}, "total") == 30                     # float lama bergeser → HALF_UP
    assert M.read_cents({"amount": "250000"}, "amount") == 25_000_000            # B-11: teks numerik lama terbaca
    assert M.read_cents({}, "total") == 0 and M.read_cents({"total": None}, "total", default=None) is None
    with pytest.raises(MoneyError):
        M.read_cents({"amount": "dua ratus"}, "amount")                         # dilaporkan, bukan jadi 0
    with pytest.raises(MoneyError):
        M.read_cents({"total_sen": 5.0}, "total")                               # penulis salah terdeteksi


def test_legacy_to_cents_decimal128_duck_type():
    class D128:                     # bson.Decimal128 tanpa mengimpor bson
        def to_decimal(self):
            return Decimal("1250.505")
    assert M.legacy_to_cents(D128()) == 125_051
    assert M.legacy_to_cents("") is None and M.legacy_to_cents(None) is None
    for bad in (True, float("nan"), "Rp1.000"):
        with pytest.raises(MoneyError):
            M.legacy_to_cents(bad)


async def test_inc_pipeline_is_conditional_and_keeps_mirror_derived():
    """R6-06: tanpa toleransi 1 sen — bayar 224.000,01 atas tagihan 224.000 ditolak oleh perbandingan integer;
    dokumen lama yang belum dimigrasi (tanpa `_sen`) tidak dianggap 0."""
    coll = mongomock_motor.AsyncMongoMockClient()["money_core"]["ar_invoices_t"]
    await coll.insert_one({"id": "a", **M.dual("total", M.to_cents(224000)), **M.dual("paid_amount", 0)})
    await coll.insert_one({"id": "lama", "total": 100.0, "paid_amount": 0.0})

    async def pay(doc_id, rupiah):
        d = M.to_cents(rupiah)
        flt = {"id": doc_id, **M.sen_ready("paid_amount"),
               "$expr": {"$lte": [{"$add": ["$paid_amount_sen", d]}, "$total_sen"]}}
        return (await coll.update_one(flt, M.inc_pipeline("paid_amount", d))).modified_count

    assert await pay("a", 224000.01) == 0
    assert await pay("a", 100000.10) == 1 and await pay("a", 123999.90) == 1 and await pay("a", 0.01) == 0
    doc = await coll.find_one({"id": "a"}, {"_id": 0})
    assert doc["paid_amount_sen"] == doc["total_sen"] == 22_400_000
    assert doc["paid_amount"] == M.cents_to_float(doc["paid_amount_sen"]) == 224000.0
    assert await pay("lama", 1) == 0
    assert (await coll.find_one({"id": "lama"}, {"_id": 0}))["paid_amount"] == 0.0


def test_module_is_pure():
    """core/money.py tanpa impor aplikasi/DB — boleh dipakai models/, migrasi, scripts/ (tidak menimbulkan siklus)."""
    tree = ast.parse(open(CORE_MONEY, encoding="utf-8").read())
    mods = {a.name.split(".")[0] for n in ast.walk(tree) if isinstance(n, ast.Import) for a in n.names}
    mods |= {n.module.split(".")[0] for n in ast.walk(tree) if isinstance(n, ast.ImportFrom) and n.module}
    assert mods <= {"__future__", "math", "re", "decimal", "fractions", "numbers", "typing"}, mods


# ───────────────────────────── inventaris field uang (scripts/audit_data/money_fields.py) ─────────────────────────────

def _inventory_module():
    import importlib.util
    import sys
    path = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))),
                        "scripts", "audit_data", "money_fields.py")
    spec = importlib.util.spec_from_file_location("money_fields_inventory", path)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


@pytest.fixture(scope="module")
def inventory():
    mod = _inventory_module()
    return mod, mod.build()


@pytest.mark.parametrize("path,coll,expected", [
    ("amount", "", True), ("lines[].dr", "", True), ("total_dr", "", True), ("employees.pph21", "", True),
    ("ppn_amount", "", True), ("outstanding", "", True), ("revenue_buckets.amount", "", True),
    ("qty", "", False), ("status", "", False), ("tax_rate", "", False), ("amount_label", "", False),
    ("total_points", "", False), ("paid_at", "", False), ("vendor_id", "", False), ("total_sen", "", False),
    ("current_value", "number_series", False), ("value", "system_settings", False), ("value", "inventory_cost_balances", True),
])
def test_inventory_money_name_classification(path, coll, expected):
    mod = _inventory_module()
    assert mod.is_money(path, coll) is expected
    assert mod.norm_path("lines.$[].amount") == mod.norm_path("lines[].amount") == "lines.amount"


def test_inventory_finds_known_money_fields(inventory):
    """Jangkar yang diketahui (penulis asli, situs `$inc`/`$sum`, dataset AI) — inventaris benar-benar membaca kode."""
    mod, data = inventory
    cols = data["collections"]
    je = cols["journal_entries"]["fields"]["lines.dr"]
    assert any(w.startswith("services/_journal/") for w in je["penulis"]) and "journal_lines" in je["ai_dataset"]
    assert not je["sum"], "P3/F1: agregasi GL kini atas lines.dr_sen (integer sen), bukan cermin rupiah lines.dr"
    ar = cols["ar_invoices"]["fields"]
    assert any(w.startswith("services/_ar/") for w in ar["outstanding"]["penulis"])
    assert not ar["paid_amount"]["inc"], "P3/F2: saldo invoice AR hanya lewat money.inc_pipeline (bukan $inc rupiah)"
    assert any(w.startswith("services/_inventory/") for w in cols["inventory_movements"]["fields"]["total_cost"]["penulis"])
    rb = cols["daily_sales"]["fields"]["revenue_buckets.amount"]
    assert not rb["sum"] and "services/outlet_service.py" in rb["penulis"], \
        "P3/F3: insentif menjumlah revenue_buckets.amount_sen (integer sen), bukan cermin rupiah revenue_buckets.amount"
    assert cols["ar_invoices"]["legal_hold"] and cols["ar_invoices"]["fase"] == "F2"
    assert "revenue_buckets" not in cols["daily_sales"]["fields"]          # kontainer, bukan nilai
    md = mod.to_markdown(data)
    assert md.startswith("# Inventaris field uang") and "| F1 |" in md


def test_inventory_every_money_collection_has_a_phase(inventory):
    """Koleksi uang baru wajib dipetakan ke fase konversi (FASE di scripts/audit_data/money_fields.py + rencana
    docs/money/RENCANA_INTEGER_SEN.md) — supaya tidak ada buku pembantu yang tertinggal tetap float."""
    mod, data = inventory
    assert not data["money_collections_without_phase"], data["money_collections_without_phase"]
    assert set(mod.FASE.values()) <= set(mod.PHASES)


def test_g16_proposal_counts_float_money_arithmetic():
    """G16: detektor masih menangkap float/round(, 2) pada uang (contoh sintetis), dan kode backend bersih (P3/F7: 0 situs
    — situs baru gagal di sini dan di gerbang). `core/money.py`, berkas di luar services/routers & `money-ok` tidak
    dihitung."""
    mod = _inventory_module()
    src = ("def f(doc):\n"
           "    total_amount = float(doc['amount'])\n"
           "    paid = round(doc.get('paid_amount'), 2)\n"
           "    unit_price = float(doc['unit_price'])  # money-ok: tarif per satuan (ADR-0004)\n"
           "    return {'outstanding': float(total_amount - paid)}\n")
    hits = mod.g16_sites([mod.FileScan("x.py", rel="services/x.py", src=src)])
    assert [h.split(" ")[0] for h in hits] == ["services/x.py:2", "services/x.py:3", "services/x.py:5"], hits
    for rel in ("core/money.py", "scripts/x.py", "tests/test_x.py"):
        assert mod.g16_sites([mod.FileScan("x.py", rel=rel, src=src)]) == []
    files = [mod.FileScan(p) for p in mod._py_files()]
    assert mod.g16_sites(files) == []
