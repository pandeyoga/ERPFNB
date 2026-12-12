#!/usr/bin/env python3
"""Uji audit_impact.py di harness (mongomock in-process; DB `audit_kueri` + `audit_kueri_scn`, di-drop di akhir).

Jalankan:  python3 scripts/audit_data/kueri_produksi/uji_kueri.py        (tulis $AUDIT_WORK_DIR/kueri_produksi/hasil_uji.json)

Isi:
 A. Keselamatan  — wrapper baca-saja, validasi pipeline, pemindai sumber (AST), proksi DB "ketat" yang menolak metode selain baca.
 B. Operator     — operator agregasi yang TIDAK didukung mongomock (diprobe) dan shim uji yang menirunya; semua operator yang
                   dipakai kueri dicocokkan dengan daftar operator dokumentasi resmi MongoDB 7.0.
 C. Skenario     — untuk SETIAP kueri: DB buatan berisi dokumen rusak (positif) + dokumen sehat di sebelahnya, dan DB hanya
                   dokumen sehat (negatif). Angka harus persis.
 D. Snapshot     — seluruh kueri dijalankan atas seed demo penuh (tidak boleh 'error'), plus uji privasi (data pribadi tanam).
"""
from __future__ import annotations

import asyncio
import collections
import datetime as dt
import decimal
import json
import os
import re
import sys
import tempfile
import time
import traceback
import uuid

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(HERE), "harness"))
from auditpaths import AUDIT_IMPACT, work  # noqa: E402
# audit_impact.py: <repo>/backend/scripts/audit_impact.py, override env AUDIT_IMPACT_PATH
sys.path.insert(0, str(AUDIT_IMPACT.parent))

from boot import App  # noqa: E402
import audit_impact as AI  # noqa: E402

RESULTS: list[dict] = []


def check(name: str, ok: bool, detail=None):
    RESULTS.append({"uji": name, "lulus": bool(ok), "detail": detail})
    if not ok:
        print(f"GAGAL  {name}: {detail}", file=sys.stderr)
    return ok


# ═════════════════════════════════════════ B. operator & shim mongomock ═══════════════════════════════════════════
# Operator agregasi yang dipakai kueri dan ADA di dokumentasi resmi MongoDB 7.0 (aggregation pipeline operators / query
# and projection operators). Pembanding independen terhadap ALLOWED_OPS milik skrip.
MONGO7_DOC_OPS = {
    "$match", "$group", "$project", "$addFields", "$unwind", "$facet", "$count", "$sort", "$limit", "$lookup", "$set", "$skip",
    "$sample", "$sum", "$min", "$max", "$first", "$last", "$push", "$addToSet", "$avg", "$exists", "$type", "$lt", "$lte",
    "$gt", "$gte", "$eq", "$ne", "$in", "$nin", "$or", "$and", "$nor", "$not", "$regex", "$options", "$expr", "$size",
    "$elemMatch", "$cond", "$ifNull", "$switch", "$convert", "$toLower", "$toUpper", "$replaceAll", "$substrCP",
    "$strLenCP", "$concat", "$regexMatch", "$add", "$subtract", "$multiply", "$divide", "$abs", "$setUnion", "$filter",
    "$isArray", "$literal", "$round", "$arrayElemAt", "$not"}

# probe operator → ekspresi minimal yang dievaluasi lewat $project pada satu dokumen {s:"Ab c", n:1.5, a:[1,2]}
PROBES = {
    "$type": {"$type": "$s"}, "$convert": {"$convert": {"input": "$s", "to": "double", "onError": 0, "onNull": 0}},
    "$replaceAll": {"$replaceAll": {"input": "$s", "find": " ", "replacement": ""}},
    "$substrCP": {"$substrCP": ["$s", 0, 2]}, "$strLenCP": {"$strLenCP": "$s"}, "$toLower": {"$toLower": "$s"},
    "$regexMatch": {"$regexMatch": {"input": "$s", "regex": "^A"}}, "$switch": {"$switch": {"branches": [{"case": True, "then": 1}], "default": 0}},
    "$setUnion": {"$setUnion": ["$a", []]}, "$size": {"$size": "$a"}, "$abs": {"$abs": -1}, "$ifNull": {"$ifNull": ["$zz", 1]},
    "$cond": {"$cond": [True, 1, 0]}, "$in": {"$in": [1, "$a"]}, "$multiply": {"$multiply": [2, 3]}, "$divide": {"$divide": [4, 2]},
    "$subtract": {"$subtract": [4, 2]}, "$add": {"$add": [1, 2]}, "$max": {"$max": [1, 2]}, "$sum": {"$sum": "$a"},
    "$not": {"$not": [False]}, "$and": {"$and": [True, True]}, "$or": {"$or": [False, True]},
}


def _bson_type(v):
    import bson
    if v is None:
        return "null"
    if isinstance(v, bool):
        return "bool"
    if isinstance(v, bson.Int64):
        return "long"
    if isinstance(v, int):
        return "int" if -2 ** 31 <= v < 2 ** 31 else "long"
    if isinstance(v, float):
        return "double"
    if isinstance(v, str):
        return "string"
    if isinstance(v, dt.datetime):
        return "date"
    if isinstance(v, dict):
        return "object"
    if isinstance(v, (list, tuple)):
        return "array"
    if isinstance(v, bson.ObjectId):
        return "objectId"
    if isinstance(v, (bson.Decimal128, decimal.Decimal)):
        return "decimal"
    return "other"


def install_shim():
    """Tiru semantik MongoDB 7 untuk operator yang tidak ada di mongomock (hanya untuk uji)."""
    import mongomock.aggregate as ag
    if getattr(ag._Parser, "_shim_installed", False):
        return
    orig = ag._Parser.parse

    def parse(self, expression):
        if isinstance(expression, dict) and len(expression) == 1:
            (k, v), = expression.items()
            if k == "$type":
                try:
                    return _bson_type(self.parse(v))
                except KeyError:
                    return "missing"
            if k == "$convert":
                try:
                    inp = self.parse(v["input"])
                except KeyError:
                    inp = None
                if inp is None:
                    return v.get("onNull")
                try:
                    to = v["to"]
                    assert to == "double", "shim hanya mendukung to=double"
                    if isinstance(inp, bool):
                        return 1.0 if inp else 0.0
                    if isinstance(inp, (int, float)):
                        return float(inp)
                    if isinstance(inp, str):
                        return float(inp)           # MongoDB: string numerik → double; selain itu error → onError
                    if isinstance(inp, dt.datetime):
                        return inp.timestamp() * 1000
                    import bson
                    if isinstance(inp, bson.Decimal128):
                        return float(inp.to_decimal())
                    raise ValueError("tak bisa dikonversi")
                except Exception:  # noqa: BLE001
                    if "onError" in v:
                        return v["onError"]
                    raise
            if k == "$replaceAll":
                try:
                    inp = self.parse(v["input"])
                except KeyError:
                    inp = None
                if inp is None:
                    return None
                if not isinstance(inp, str):
                    raise ag.OperationFailure("$replaceAll requires that 'input' be a string")
                return inp.replace(v["find"], v["replacement"])
            if k == "$substrCP":
                s, a, n = v
                try:
                    s = self.parse(s)
                except KeyError:
                    s = ""
                s = "" if s is None else str(s)
                return s[a:a + n]
            if k == "$strLenCP":
                s = self.parse(v)
                return len(s)
        return orig(self, expression)

    ag._Parser.parse = parse
    ag._Parser._shim_installed = True


def probe_native_operators() -> dict:
    """Operator mana yang gagal di mongomock polos? (dijalankan SEBELUM shim dipasang)"""
    import mongomock
    c = mongomock.MongoClient()["probe"]["p"]
    c.insert_one({"s": "Ab c", "n": 1.5, "a": [1, 2]})
    out = {}
    for op, expr in PROBES.items():
        try:
            list(c.aggregate([{"$project": {"x": expr}}]))
            out[op] = "didukung"
        except Exception as e:  # noqa: BLE001
            out[op] = f"TIDAK didukung ({type(e).__name__})"
    return out


# ═════════════════════════════════════════ proksi DB "ketat" ═══════════════════════════════════════════════════════
SPY_LOG: collections.Counter = collections.Counter()
PIPELINES: list[tuple[str, list]] = []
ALLOWED_COLL_METHODS = {"count_documents", "aggregate", "estimated_document_count", "find", "find_one", "list_indexes"}


class SpyColl:
    def __init__(self, coll):
        object.__setattr__(self, "_c", coll)

    @property
    def name(self):
        return self._c.name

    def __getattr__(self, name):
        if name not in ALLOWED_COLL_METHODS:
            raise AssertionError(f"metode koleksi DI LUAR daftar baca-saja dipanggil: {name}")
        SPY_LOG[name] += 1
        fn = getattr(self._c, name)
        if name in ("count_documents", "find"):
            def wrapped_f(flt=None, *a, **k):
                PIPELINES.append((self._c.name, [{"$match": flt or {}}]))
                return fn(flt, *a, **k) if flt is not None else fn(*a, **k)
            return wrapped_f
        if name == "aggregate":
            def wrapped(pipeline, *a, **k):
                PIPELINES.append((self._c.name, pipeline))
                return fn(pipeline, *a, **k)
            return wrapped
        return fn


class SpyDB:
    def __init__(self, db):
        self._db = db

    @property
    def name(self):
        return self._db.name

    def __getitem__(self, n):
        return SpyColl(self._db[n])

    def list_collection_names(self, *a, **k):
        SPY_LOG["list_collection_names"] += 1
        return self._db.list_collection_names(*a, **k)

    def command(self, name, *a, **k):
        if name not in ("buildInfo", "ping"):
            raise AssertionError(f"command tak diizinkan: {name}")
        SPY_LOG["command:" + name] += 1
        return self._db.command(name, *a, **k)


# ═════════════════════════════════════════ C. skenario per kueri ═══════════════════════════════════════════════════
NOW = dt.datetime(2026, 12, 12, 3, 0, 0, tzinfo=dt.timezone.utc)


def iso(sec: float = 0.0, off: str = "+00:00") -> str:
    return (NOW + dt.timedelta(seconds=sec)).isoformat().replace("+00:00", off)


def D(**kw) -> dict:
    d = {"id": str(uuid.uuid4()), "deleted_at": None, "created_at": iso()}
    d.update(kw)
    return d


def je(lines, *, status="posted", source_type="manual", source_id=None, period="2026-12", total=None, **kw) -> dict:
    dr = sum(float(x.get("dr", 0) or 0) for x in lines if not isinstance(x.get("dr"), str))
    cr = sum(float(x.get("cr", 0) or 0) for x in lines if not isinstance(x.get("cr"), str))
    d = D(status=status, source_type=source_type, source_id=source_id, period=period, entry_date=period + "-10",
          lines=lines, total_dr=total if total is not None else dr, total_cr=total if total is not None else cr,
          posted_at=iso(), doc_no="JAE-" + uuid.uuid4().hex[:8])
    d.update(kw)
    return d


def settings(**mapping):
    docs = [D(key="gl_mapping", value=mapping)] if mapping else []
    return docs


CASES: list[dict] = []


def case(qid, *, bad, clean=None, expect_bad=None, expect_clean=None, extra=None, kw=None, label=""):
    CASES.append(dict(qid=qid, bad=bad, clean=clean or [], expect_bad=expect_bad or {}, expect_clean=expect_clean or {"jumlah": 0},
                      extra=extra, kw=kw or {}, label=label))


# --- E-01 lampiran
def _e01_fs():
    root = tempfile.mkdtemp(prefix="audit_kueri_up_")
    for rel, size in (("app/private/receipts/2026-12/a.pdf", 1000), ("app/private/receipts/2026-12/b.pdf", 2000),
                      ("app/public/x.png", 500)):
        p = os.path.join(root, rel)
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p, "wb") as f:
            f.write(b"x" * size)
    return root


_UP = _e01_fs()
case("E-01",
     bad=[("attachments", [D(storage="object", storage_path="app/private/receipts/2026-12/a.pdf", size_bytes=1000, category="receipts"),
                          D(storage="object", storage_path="app/private/receipts/2026-12/b.pdf", size_bytes=2000, category="receipts"),
                          D(storage="object", storage_path="app/public/x.png", size_bytes=500, category="logo"),
                          D(storage="object", storage_path="app/private/z.pdf", size_bytes=1, deleted_at=iso())]),
          ("system_settings", settings() + [D(key="STORAGE_BACKEND", value="local")])],
     clean=[("attachments", [D(storage="object", storage_path="app/private/receipts/2026-12/a.pdf", size_bytes=1000)]),
            ("system_settings", [D(key="STORAGE_BACKEND", value="s3")])],
     expect_bad={"jumlah": 2},
     extra=lambda r: [("E-01 filesystem: 3 berkas, per_folder private/receipts",
                       r.get("rincian", {}).get("filesystem", {}).get("jumlah_berkas") == 3
                       and any("private" in k for k in r["rincian"]["filesystem"].get("per_folder", {}))),
                      ("E-01 tanpa nama berkas di keluaran", "a.pdf" not in json.dumps(r) and "b.pdf" not in json.dumps(r))],
     kw={"upload_dir": _UP})

# --- E-02 aset
case("E-02",
     bad=[("fixed_assets", [D(asset_code="FA1", purchase_cost=10000, accumulated_dep=100, coa_asset_id="x", coa_accum_dep_id=None, coa_dep_exp_id=None),
                          D(asset_code="FA2", purchase_cost=5000, accumulated_dep=0, coa_asset_id="x", coa_accum_dep_id="y", coa_dep_exp_id="z")]),
          ("depreciation_entries", [D(asset_id="a1", period="2026-11", dep_amount=50, je_id=None),
                                    D(asset_id="a1", period="2026-11", dep_amount=50, je_id=None),
                                    D(asset_id="a2", period="2026-11", dep_amount=60, je_id="je1")]),
          ("journal_entries", [])],
     clean=[("fixed_assets", [D(asset_code="FA2", purchase_cost=5000, accumulated_dep=0, coa_asset_id="x", coa_accum_dep_id="y", coa_dep_exp_id="z")]),
            ("depreciation_entries", [D(asset_id="a2", period="2026-11", dep_amount=60, je_id="je1")]),
            ("journal_entries", [je([], source_type="fixed_asset_dep", source_id="a2:2026-11")])],
     expect_bad={"jumlah": 2, "nominal": 100.0},
     extra=lambda r: [("E-02 entri kembar (aset,periode) terdeteksi", r["rincian"]["entri_kembar_aset_periode_kelompok"] == 1),
                      ("E-02 aset tanpa akun penyusutan = 1", r["rincian"]["aset_tanpa_akun_penyusutan"] == 1)])

# --- E-03 payroll
case("E-03",
     bad=[("payroll_cycles", [D(status="posted", total_gross=17000000, total_pph21=100000, pph21_enabled=True,
                                employees=[{"employee_id": "e1", "gross": 6000000, "pph21": 0},
                                           {"employee_id": "e2", "gross": 8000000, "pph21": 100000},
                                           {"employee_id": "e3", "gross": 3000000, "pph21": 0}]),
                              D(status="void", total_gross=1, total_pph21=0, pph21_enabled=False,
                                employees=[{"employee_id": "e9", "gross": 9000000, "pph21": 0}])])],
     clean=[("payroll_cycles", [D(status="posted", total_gross=8000000, total_pph21=100000, pph21_enabled=True,
                                  employees=[{"employee_id": "e2", "gross": 8000000, "pph21": 100000}])])],
     expect_bad={"jumlah": 1, "nominal": 6000000.0},
     extra=lambda r: [("E-03 baris pph21=0 total 2 (void diabaikan)", r["rincian"]["baris_pph21_nol"] == 2)])

# --- E-04 password_hash
case("E-04",
     bad=[("audit_log", [D(after={"password_hash": "x", "email": "a@b.c"}, entity_type="user"), D(after={"password_hash": "y"}, entity_type="user"),
                         D(before={"password_hash": "z"}, entity_type="user"), D(after={"role": "x"}, entity_type="user")])],
     clean=[("audit_log", [D(after={"role": "x"}, entity_type="user")])], expect_bad={"jumlah": 3},
     extra=lambda r: [("E-04 hash TIDAK ada di keluaran", '"x"' not in json.dumps(r.get("contoh_id", [])) and "password_hash\": \"" not in json.dumps(r))])

# --- E-05 indikator
case("E-05",
     bad=[("audit_log", [D(timestamp="2026-12-01T00:00:00+00:00")]), ("journal_entries", [je([], created_at="2026-06-01T00:00:00+00:00")]),
          ("audit_log_archive", [D(), D()])],
     clean=[("audit_log", [D(timestamp="2026-06-01T00:00:00+00:00")]), ("journal_entries", [je([], created_at="2026-06-01T00:00:00+00:00")])],
     expect_bad={}, expect_clean={"_x": 1},
     extra=lambda r: [("E-05 selisih hari ≈183", abs((r["rincian"]["selisih_hari_audit_vs_jurnal"] or 0) - 183) < 1),
                      ("E-05 arsip = 2", r["rincian"]["audit_log_archive_dokumen"] == 2)])

# --- E-06 write-off
case("E-06",
     bad=[("ar_invoices", [D(status="written_off", total_amount=1000, paid_amount=0, write_off_je_id=None),
                           D(status="written_off", total_amount=2000, paid_amount=500, credited_amount=0, write_off_je_id=None),
                           D(status="written_off", total_amount=3000, paid_amount=0, write_off_je_id="je1"),
                           D(status="sent", total_amount=999, write_off_je_id=None)])],
     clean=[("ar_invoices", [D(status="written_off", total_amount=3000, paid_amount=0, write_off_je_id="je1"), D(status="sent", total_amount=5, write_off_je_id=None)])],
     expect_bad={"jumlah": 2, "nominal": 2500.0}, extra=lambda r: [("E-06 total write-off 3", r["rincian"]["write_off_total"] == 3)])

# --- E-07 tarif PPh
case("E-07",
     bad=[("payment_requests", [D(wh_type="pph23", wh_rate=0.5, amount=10000000, wh_amount=5000000, status="paid"),
                                D(wh_type="pph42", wh_rate=1, amount=1000000, wh_amount=1000000, status="approved"),
                                D(wh_type="pph23", wh_rate=0.02, amount=10000000, wh_amount=200000),
                                D(wh_type="pph42", wh_rate=0.005, amount=10000000, wh_amount=50000),
                                D(wh_type=None, wh_rate=0.5, amount=100, wh_amount=0)]),
          ("payment_run_templates", [D(items=[{"wh_type": "pph23", "wh_rate": 0.5}, {"wh_type": "pph23", "wh_rate": 2}])])],
     clean=[("payment_requests", [D(wh_type="pph23", wh_rate=0.02, amount=10000000, wh_amount=200000), D(wh_type="pph42", wh_rate=0.005, amount=10000000, wh_amount=50000)])],
     expect_bad={"jumlah": 2, "nominal": 5940000.0},
     extra=lambda r: [("E-07 template tarif 0,5 = 1", r["rincian"]["item_template_tarif_0_2_sampai_1"] == 1),
                      ("E-07 1 sudah paid", r["rincian"]["di_antaranya_status_paid"] == 1)])

# --- E-08 tanpa akun PPh
case("E-08",
     bad=[("payment_requests", [D(wh_type="pph23", wh_amount=200000, wh_coa_id=None, status="paid"),
                                D(wh_type="pph23", wh_amount=200000, wh_coa_id="", status="approved"),
                                D(wh_type="pph23", wh_amount=200000, wh_coa_id="coa1", status="paid"),
                                D(wh_type=None, wh_amount=0, wh_coa_id=None, status="paid")]),
          ("withholding_transactions", [])],
     clean=[("payment_requests", [D(wh_type="pph23", wh_amount=200000, wh_coa_id="coa1", status="paid", id="p-ok")]),
            ("withholding_transactions", [D(source_id="p-ok")])],
     expect_bad={"jumlah": 2, "nominal": 400000.0},
     extra=lambda r: [("E-08 paid tanpa akun = 1", r["rincian"]["paid_tanpa_akun_pph"]["n"] == 1),
                      ("E-08 paid ber-PPh tanpa withholding_transactions = 2", r["rincian"]["paid_ber_pph_tanpa_withholding_transactions"]["n"] == 2)])

# --- E-09 payment run
case("E-09",
     bad=[("payment_runs", [D(id="runA", status="posted", pay_ids=["p1", "p1", "p2"], total_amount=100),
                            D(id="runB", status="posted", pay_ids=["p3", "p4"], total_amount=50),
                            D(id="runC", status="confirmed", pay_ids=["p4"], total_amount=10)]),
          ("journal_entries", [je([], source_type="payment_run", source_id="runD"), je([], source_type="payment_run", source_id="runD"),
                               je([], source_type="payment_run", source_id="runB")])],
     clean=[("payment_runs", [D(id="runB", status="posted", pay_ids=["p3", "p4"], total_amount=50)]),
            ("journal_entries", [je([], source_type="payment_run", source_id="runB")])],
     expect_bad={"jumlah": 3, "nominal": 100.0},
     extra=lambda r: [("E-09 rincian: 1 run kembar, 1 payment lintas run, 1 run dgn 2 JE",
                       (r["rincian"]["run_pay_ids_kembar"], r["rincian"]["payment_di_lebih_dari_satu_run"], r["rincian"]["run_dengan_lebih_dari_satu_JE"]) == (1, 1, 1))])

# --- E-10 credit note
case("E-10",
     bad=[("credit_notes", [D(kind="ar_credit_note", status="posted", settlement="offset", total=500, **{"ref": {"id": "inv1"}}),
                            D(kind="ap_debit_note", status="posted", settlement="offset", total=100, **{"ref": {"id": "ap1"}}),
                            D(kind="ar_credit_note", status="posted", settlement="offset", total=300, **{"ref": {"id": "inv2"}})]),
          ("ar_invoices", [D(id="inv1", credited_offset=1000), D(id="inv2", credited_offset=300)]),
          ("ap_ledgers", [D(id="ap1", debit_note_amount=200)]),
          ("audit_log", [D(entity_type="credit_note", entity_id="n1", action="post"), D(entity_type="credit_note", entity_id="n1", action="post"),
                         D(entity_type="credit_note", entity_id="n2", action="post")])],
     clean=[("credit_notes", [D(kind="ar_credit_note", status="posted", settlement="offset", total=300, **{"ref": {"id": "inv2"}})]),
            ("ar_invoices", [D(id="inv2", credited_offset=300)]), ("audit_log", [D(entity_type="credit_note", entity_id="n2", action="post")])],
     expect_bad={"jumlah": 3, "nominal": 600.0})

# --- E-11 urgent purchase
case("E-11",
     bad=[("petty_cash_transactions", [D(ref_type="urgent_purchase", ref_id="u1", amount=100000), D(ref_type="urgent_purchase", ref_id="u1", amount=100000),
                                       D(ref_type="urgent_purchase", ref_id="u2", amount=70000), D(ref_type="other", ref_id="u3", amount=5),
                                       D(ref_type="other", ref_id="u3", amount=5)]),
          ("audit_log", [D(entity_type="urgent_purchase", entity_id="u1", action="approve"), D(entity_type="urgent_purchase", entity_id="u1", action="approve")])],
     clean=[("petty_cash_transactions", [D(ref_type="urgent_purchase", ref_id="u2", amount=70000)])],
     expect_bad={"jumlah": 1, "nominal": 100000.0}, extra=lambda r: [("E-11 approve ganda audit_log = 1", r["rincian"]["approve_ganda_di_audit_log"] == 1)])

# --- E-12 adjustment
case("E-12",
     bad=[("inventory_movements", [D(ref_type="adjustment", ref_id="adj1", item_id="i1", total_cost=-500), D(ref_type="adjustment", ref_id="adj1", item_id="i1", total_cost=-500),
                                   D(ref_type="adjustment", ref_id="adj2", item_id="i1", total_cost=-500), D(ref_type="transfer", ref_id="t1", item_id="i1", total_cost=1),
                                   D(ref_type="transfer", ref_id="t1", item_id="i1", total_cost=1)]),
          ("adjustments", [D(status="approved", movement_ids=["m1", "m2"], lines=[{"item_id": "i1"}]), D(status="approved", movement_ids=["m3"], lines=[{"item_id": "i1"}])])],
     clean=[("inventory_movements", [D(ref_type="adjustment", ref_id="adj2", item_id="i1", total_cost=-500)]),
            ("adjustments", [D(status="approved", movement_ids=["m3"], lines=[{"item_id": "i1"}])])],
     expect_bad={"jumlah": 2, "nominal": 500.0})

# --- E-22 adjustment nilai nol
case("E-22",
     bad=[("adjustments", [D(status="approved", total_value=0, lines=[{"unit_cost": 0, "qty_delta": 5}]),
                           D(status="approved", total_value=100, lines=[{"unit_cost": 10, "qty_delta": 10}]),
                           D(status="draft", total_value=0, lines=[{"unit_cost": 0, "qty_delta": 1}])])],
     clean=[("adjustments", [D(status="approved", total_value=100, lines=[{"unit_cost": 10, "qty_delta": 10}])])],
     expect_bad={"jumlah": 1}, extra=lambda r: [("E-22 baris harga 0 = 1, qty 5", r["rincian"]["baris_harga_0"] == 1 and r["rincian"]["qty_terdampak_harga_0"] == 5.0)])

# --- E-13 service charge / insentif
case("E-13",
     bad=[("service_charge_periods", [D(period="2026-11", outlet_id="o1", status="calculated", distributable=100),
                                      D(period="2026-11", outlet_id="o1", status="approved", distributable=300),
                                      D(period="2026-11", outlet_id="o1", status="void", distributable=999),
                                      D(period="2026-11", outlet_id="o2", status="calculated", distributable=50)]),
          ("incentive_runs", [D(period="2026-11", outlet_id="o1", scheme_id="s1", status="calculated", total_amount=50),
                              D(period="2026-11", outlet_id="o1", scheme_id="s1", status="approved", total_amount=70),
                              D(period="2026-11", outlet_id="o1", scheme_id="s2", status="calculated", total_amount=10)])],
     clean=[("service_charge_periods", [D(period="2026-11", outlet_id="o1", status="calculated", distributable=100), D(period="2026-11", outlet_id="o1", status="void", distributable=9)]),
            ("incentive_runs", [D(period="2026-11", outlet_id="o1", scheme_id="s1", status="calculated", total_amount=50)])],
     expect_bad={"jumlah": 2, "nominal": 150.0})

# --- E-14 voucher
case("E-14",
     bad=[("vouchers", [D(status="redeemed", redeemed_amount=100, journal_entry_redeem_id=None), D(status="redeemed", redeemed_amount=200, journal_entry_redeem_id=""),
                        D(status="redeemed", redeemed_amount=300, journal_entry_redeem_id="je1"), D(status="issued", journal_entry_redeem_id=None)]),
          ("audit_log", [D(entity_type="voucher", entity_id="v1", action="redeem"), D(entity_type="voucher", entity_id="v1", action="redeem"),
                         D(entity_type="voucher", entity_id="v2", action="redeem")])],
     clean=[("vouchers", [D(status="redeemed", redeemed_amount=300, journal_entry_redeem_id="je1")]), ("audit_log", [D(entity_type="voucher", entity_id="v2", action="redeem")])],
     expect_bad={"jumlah": 3, "nominal": 300.0})

# --- E-15 invoice kembar
case("E-15",
     bad=[("ap_ledgers", [D(vendor_id="v1", invoice_no="INV-001", amount=100, gr_id="g1"), D(vendor_id="v1", invoice_no="inv 001", amount=100, gr_id="g2"),
                          D(vendor_id="v2", invoice_no="INV-001", amount=100, gr_id="g3"), D(vendor_id="v1", invoice_no="INV-002", amount=50, gr_id="g4")]),
          ("goods_receipts", [D(vendor_id="v1", invoice_no="A/1", grand_total=200, po_id="p1", status="posted"),
                              D(vendor_id="v1", invoice_no="a.1", grand_total=200, po_id="p2", status="posted"),
                              D(vendor_id="v1", invoice_no="A/1", grand_total=200, po_id="p3", status="void")])],
     clean=[("ap_ledgers", [D(vendor_id="v1", invoice_no="INV-001", amount=100, gr_id="g1"), D(vendor_id="v2", invoice_no="INV-001", amount=100, gr_id="g3")]),
            ("goods_receipts", [D(vendor_id="v1", invoice_no="A/1", grand_total=200, po_id="p1", status="posted")])],
     expect_bad={"jumlah": 2, "nominal": 300.0},
     extra=lambda r: [("E-15 beda huruf/spasi terdeteksi", r["rincian"]["ap_ledgers"]["kelompok_beda_huruf_atau_spasi"] == 1),
                      ("E-15 lintas PO terdeteksi", r["rincian"]["goods_receipts"]["kelompok_lintas_po_id"] == 1),
                      ("E-15 nomor invoice TIDAK di keluaran", "INV-001" not in json.dumps(r) and "inv 001" not in json.dumps(r))])

# --- E-18 periode
case("E-18",
     bad=[("accounting_periods", [D(period="2026-09", status="closed", closed_at="2026-10-05T00:00:00+00:00"), D(period="2026-10", status="open"),
                                  D(period="2026-11", status="locked", locked_at="2026-12-01T00:00:00+00:00")]),
          ("journal_entries", [je([], period="2026-09", posted_at="2026-10-10T00:00:00+00:00", total=100), je([], period="2026-09", posted_at="2026-10-01T00:00:00+00:00", total=7),
                               je([], period="2026-11", posted_at="2026-12-05T00:00:00+00:00", total=200), je([], period="2026-08", total=50),
                               je([], period="2027-01", total=9), je([], period="31/12/2", total=3)])],
     clean=[("accounting_periods", [D(period="2026-09", status="closed", closed_at="2026-10-05T00:00:00+00:00"), D(period="2026-10", status="open")]),
            ("journal_entries", [je([], period="2026-09", posted_at="2026-10-01T00:00:00+00:00"), je([], period="2026-10", posted_at="2026-10-20T00:00:00+00:00")])],
     expect_bad={"jumlah": 3, "nominal": 350.0},
     extra=lambda r: [("E-18 periode format tidak valid = 1", r["rincian"]["jurnal_periode_format_tidak_valid"] == 1)])

# --- E-20 hutang tanpa GR
case("E-20", bad=[("ap_ledgers", [D(gr_id=None, balance=500), D(gr_id="g", balance=300), D(gr_id=None, balance=0)])],
     clean=[("ap_ledgers", [D(gr_id="g", balance=300), D(gr_id=None, balance=0)])], expect_bad={"jumlah": 1, "nominal": 500.0})

# --- E-21 stok vs GL
case("E-21",
     bad=[("inventory_movements", [D(item_id="i1", outlet_id="o1", qty=10, unit_cost=100, movement_date="2026-12-01", created_at=iso(1)),
                                   D(item_id="i1", outlet_id="o1", qty=5, unit_cost=120, movement_date="2026-12-02", created_at=iso(2)),
                                   D(item_id="i2", outlet_id="o1", qty=-3, unit_cost=50, movement_date="2026-12-01", created_at=iso(3)),
                                   D(item_id="i3", outlet_id="o1", qty=4, unit_cost=0, movement_date="2026-12-01", created_at=iso(4))]),
          ("system_settings", settings(inventory="coaInv", ar_receivable="coaAR", accounts_payable="coaAP")),
          ("journal_entries", [je([{"coa_id": "coaInv", "dr": 1500.0, "cr": 0.0}, {"coa_id": "cash", "dr": 0.0, "cr": 1500.0}])])],
     clean=[("inventory_movements", [D(item_id="i1", outlet_id="o1", qty=15, unit_cost=100, movement_date="2026-12-01")]),
            ("system_settings", settings(inventory="coaInv")),
            ("journal_entries", [je([{"coa_id": "coaInv", "dr": 1500.0, "cr": 0.0}, {"coa_id": "cash", "dr": 0.0, "cr": 1500.0}])])],
     expect_bad={"jumlah": 2, "nominal": 100.0},
     extra=lambda r: [("E-21 nilai laporan (rata-rata tertimbang, Σ nilai) 1600 & GL 1500",
                       r["rincian"]["nilai_laporan_aplikasi"] == 1600.0 and r["rincian"]["saldo_gl_persediaan"] == 1500.0),
                      ("E-21 cara lama (qty × biaya terakhir) 1800 sebagai pembanding", r["rincian"]["nilai_cara_lama_biaya_terakhir"] == 1800.0)])

# E-21 sesudah P1-3: total_cost bertanda dipakai (bukan qty × unit_cost); saldo biaya menyimpang dari buku besar dihitung
case("E-21",
     bad=[("inventory_movements", [D(item_id="i1", outlet_id="o1", qty=10, unit_cost=100, total_cost=1000, movement_date="2026-12-01"),
                                   D(item_id="i1", outlet_id="o1", qty=-4, unit_cost=1, total_cost=-400, movement_date="2026-12-02")]),
          ("inventory_cost_balances", [D(id="o1:i1", outlet_id="o1", item_id="i1", qty=6, value=900)]),
          ("system_settings", settings(inventory="coaInv")),
          ("journal_entries", [je([{"coa_id": "coaInv", "dr": 600.0, "cr": 0.0}, {"coa_id": "cash", "dr": 0.0, "cr": 600.0}])])],
     clean=[("inventory_movements", [D(item_id="i1", outlet_id="o1", qty=10, unit_cost=100, total_cost=1000, movement_date="2026-12-01"),
                                     D(item_id="i1", outlet_id="o1", qty=-4, unit_cost=1, total_cost=-400, movement_date="2026-12-02")]),
            ("inventory_cost_balances", [D(id="o1:i1", outlet_id="o1", item_id="i1", qty=6, value=600)]),
            ("system_settings", settings(inventory="coaInv")),
            ("journal_entries", [je([{"coa_id": "coaInv", "dr": 600.0, "cr": 0.0}, {"coa_id": "cash", "dr": 0.0, "cr": 600.0}])])],
     expect_bad={"jumlah": 1, "nominal": 0.0}, expect_clean={"jumlah": 0, "nominal": 0.0}, label="total_cost & saldo biaya",
     extra=lambda r: [("E-21 saldo biaya menyimpang 1 (300)", r["rincian"]["saldo_biaya_menyimpang"] == 1
                       and r["rincian"]["nilai_saldo_biaya_menyimpang"] == 300.0)])

case("E-21",
     bad=[("inventory_movements", [D(item_id="i1", outlet_id="o1", qty=10, unit_cost=100, movement_date="2026-12-01", created_at=iso(1))]),
          ("system_settings", [D(key="gl_mapping", value={"inventory": {"default": "coaInvD", "o1": "coaInvO1"}})]),
          ("journal_entries", [je([{"coa_id": "coaInvO1", "dr": 600.0, "cr": 0.0}, {"coa_id": "cash", "dr": 0.0, "cr": 600.0}]),
                               je([{"coa_id": "coaInvD", "dr": 300.0, "cr": 0.0}, {"coa_id": "cash", "dr": 0.0, "cr": 300.0}])])],
     clean=[("inventory_movements", [D(item_id="i1", outlet_id="o1", qty=9, unit_cost=100, movement_date="2026-12-01")]),
            ("system_settings", [D(key="gl_mapping", value={"inventory": {"default": "coaInvD", "o1": "coaInvO1"}})]),
            ("journal_entries", [je([{"coa_id": "coaInvO1", "dr": 900.0, "cr": 0.0}, {"coa_id": "cash", "dr": 0.0, "cr": 900.0}])])],
     expect_bad={"jumlah": 0, "nominal": 100.0}, expect_clean={"jumlah": 0, "nominal": 0.0}, label="peta per toko (dict)")

# --- E-23 satuan, E-43 kosakata
case("E-23", bad=[("inventory_movements", [D(item_id="i1", unit="kg"), D(item_id="i1", unit="PCS"), D(item_id="i2", unit="kg"), D(item_id="i2", unit="KG")]),
                  ("items", [D(unit="kg"), D(unit="pcs")])],
     clean=[("inventory_movements", [D(item_id="i2", unit="kg"), D(item_id="i2", unit="KG")])], expect_bad={"jumlah": 1})
case("E-23", bad=[("inventory_movements", [D(item_id="i1", unit="g"), D(item_id="i1", unit="g"),
                                           D(item_id="i2", unit="kg", unit_input="g", qty_input=500, unit_factor=0.001)]),
                  ("items", [D(id="i1", unit_default="kg"), D(id="i2", unit_default="kg")])],
     clean=[("inventory_movements", [D(item_id="i2", unit="kg", unit_input="g", qty_input=500, unit_factor=0.001)]),
            ("items", [D(id="i2", unit_default="kg")])], expect_bad={"jumlah": 0}, label="satuan dasar master",
     extra=lambda r: [("E-23 mutasi bersatuan ≠ satuan dasar tanpa konversi 2; hasil konversi 1",
                       r["rincian"]["mutasi_satuan_beda_master_tanpa_konversi"] == 2 and r["rincian"]["mutasi_hasil_konversi_satuan"] == 1)])
case("E-43", bad=[("inventory_movements", [D(movement_type="receipt"), D(movement_type="receipt"), D(movement_type="adjustment")])],
     clean=[], expect_bad={"jumlah": 2}, expect_clean={"jumlah": 0, "_skip": True},
     extra=lambda r: [("E-43 pembaca mencari purchase_receive/sale: 0", r["rincian"]["pembaca_AI_mencari_tapi_adakah"] == 0)])

# --- E-24 cuti
case("E-24",
     bad=[("employees", [D(id="e1")]), ("users", [D(id="u1"), D(id="u2")]),
          ("leave_requests", [D(employee_id="e1", outlet_id="o1", days_count=1), D(employee_id="u1", outlet_id=None, days_count=2), D(employee_id="u1", outlet_id=None, days_count=1),
                              D(employee_id="ghost", outlet_id="o1", days_count=1)])],
     clean=[("employees", [D(id="e1")]), ("users", [D(id="u1")]), ("leave_requests", [D(employee_id="e1", outlet_id="o1", days_count=1)])],
     expect_bad={"jumlah": 3}, extra=lambda r: [("E-24 as_user 2, yatim 1, tanpa outlet 2",
                                                 (r["rincian"]["employee_id_adalah_users_id"], r["rincian"]["employee_id_yatim"], r["rincian"]["cuti_tanpa_outlet"]) == (2, 1, 2))])

# --- E-25 payroll ganda
case("E-25",
     bad=[("payroll_cycles", [D(id="c1", period="2026-11", status="posted", employees=[{"employee_id": "e1", "take_home": 100}, {"employee_id": "e2", "take_home": 200}]),
                              D(id="c2", period="2026-11", status="draft", employees=[{"employee_id": "e1", "take_home": 150}]),
                              D(id="c3", period="2026-11", status="void", employees=[{"employee_id": "e2", "take_home": 200}])])],
     clean=[("payroll_cycles", [D(id="c1", period="2026-11", status="posted", employees=[{"employee_id": "e1", "take_home": 100}, {"employee_id": "e2", "take_home": 200}]),
                                D(id="c3", period="2026-11", status="void", employees=[{"employee_id": "e2", "take_home": 200}])])],
     expect_bad={"jumlah": 1, "nominal": 150.0})

# --- E-26 deposit
case("E-26", bad=[("reservations", [D(deposit_amount=100000, deposit_status="paid"), D(deposit_amount=50000, deposit_status="refunded"), D(deposit_amount=0, deposit_status="none")]),
                  ("journal_entries", [])],
     clean=[("reservations", [D(deposit_amount=0, deposit_status="none")])], expect_bad={"jumlah": 2, "nominal": 150000.0})

# --- E-28 / E-54 kasbon
case("E-28", bad=[("employee_advances", [D(principal=1000), D(principal=2000, amount=2000), D(principal=0)])],
     clean=[("employee_advances", [D(principal=2000, amount=2000)])], expect_bad={"jumlah": 1, "nominal": 1000.0})
case("E-54", bad=[("employee_advances", [D(status="repaying", schedule=[{"period": "2020-01", "paid": False, "amount": 100}, {"period": "2020-02", "paid": True, "amount": 100},
                                                                         {"period": "2999-01", "paid": False, "amount": 100}]),
                                         D(status="settled", schedule=[{"period": "2020-01", "paid": False, "amount": 999}])])],
     clean=[("employee_advances", [D(status="repaying", schedule=[{"period": "2020-02", "paid": True, "amount": 100}])])], expect_bad={"jumlah": 1, "nominal": 100.0})

# --- E-31
case("E-31",
     bad=[("purchase_orders", [D(status="sent", pr_ids=["pr1"]), D(status="sent", pr_ids=["pr1", "pr2"]), D(status="cancelled", pr_ids=["pr2"]), D(status="sent", pr_ids=["pr9"])]),
          ("cash_vouchers", [D(status="posted", total=100, source={"type": "reimbursement", "id": "r1"}), D(status="posted", total=100, source={"type": "reimbursement", "id": "r1"}),
                             D(status="void", total=100, source={"type": "reimbursement", "id": "r1"}), D(status="posted", total=5, source=None)])],
     clean=[("purchase_orders", [D(status="sent", pr_ids=["pr1"]), D(status="cancelled", pr_ids=["pr1"])]),
            ("cash_vouchers", [D(status="posted", total=100, source={"type": "reimbursement", "id": "r1"}), D(status="void", total=100, source={"type": "reimbursement", "id": "r1"})])],
     expect_bad={"jumlah": 2, "nominal": 100.0})

# --- E-32 SoD
case("E-32", bad=[("cash_vouchers", [D(created_by="u1", approved_by="u1", total=100), D(created_by="u1", approved_by="u2", total=100)]),
                  ("credit_notes", [D(created_by="u1", approved_by="u1", total=50)])],
     clean=[("cash_vouchers", [D(created_by="u1", approved_by="u2", total=100)])], expect_bad={"jumlah": 2, "nominal": 150.0})

# --- E-36 COA
case("E-36", bad=[("chart_of_accounts", [D(type="asset"), D(type="asset"), D(type="liability"), D(type="aset", category="x")])], clean=[("chart_of_accounts", [D(type="asset")])],
     expect_bad={"jumlah": 5}, expect_clean={"jumlah": 2, "_skip": True})

# --- E-35 / E-37
case("E-35",
     bad=[("ar_invoices", [D(status="sent", outstanding=1000), D(status="partial", outstanding=500), D(status="draft", outstanding=9999), D(status="written_off", outstanding=0, total_amount=700)]),
          ("system_settings", settings(ar_receivable="coaAR")),
          ("journal_entries", [je([{"coa_id": "coaAR", "dr": 2200.0, "cr": 0.0}, {"coa_id": "rev", "dr": 0.0, "cr": 2200.0}])])],
     clean=[("ar_invoices", [D(status="sent", outstanding=1500)]), ("system_settings", settings(ar_receivable="coaAR")),
            ("journal_entries", [je([{"coa_id": "coaAR", "dr": 1500.0, "cr": 0.0}, {"coa_id": "rev", "dr": 0.0, "cr": 1500.0}])])],
     expect_bad={"jumlah": 3, "nominal": 700.0}, expect_clean={"nominal": 0.0})
case("E-37",
     bad=[("ap_ledgers", [D(balance=700), D(balance=300), D(balance=-50)]), ("system_settings", settings(accounts_payable="coaAP")),
          ("journal_entries", [je([{"coa_id": "coaAP", "dr": 0.0, "cr": 1200.0}, {"coa_id": "x", "dr": 1200.0, "cr": 0.0}])])],
     clean=[("ap_ledgers", [D(balance=1000)]), ("system_settings", settings(accounts_payable="coaAP")),
            ("journal_entries", [je([{"coa_id": "coaAP", "dr": 0.0, "cr": 1000.0}, {"coa_id": "x", "dr": 1000.0, "cr": 0.0}])])],
     expect_bad={"jumlah": 1, "nominal": 250.0}, expect_clean={"jumlah": 0, "nominal": 0.0})

# --- E-39 nomor kembar
case("E-39",
     bad=[("purchase_orders", [D(doc_no="PO-1"), D(doc_no="PO-1"), D(doc_no="PO-2")]), ("ar_invoices", [D(invoice_no="X"), D(invoice_no="X"), D(invoice_no="X"), D(invoice_no="Y")]),
          ("depreciation_entries", [D(asset_id="a", period="2026-11"), D(asset_id="a", period="2026-11")])],
     clean=[("purchase_orders", [D(doc_no="PO-1"), D(doc_no="PO-2")]), ("ar_invoices", [D(invoice_no="X"), D(invoice_no="Y")]), ("depreciation_entries", [D(asset_id="a", period="2026-11")])],
     expect_bad={"jumlah": 3}, extra=lambda r: [("E-39 ar_invoices lebih 2", r["rincian"]["per_koleksi_field"]["ar_invoices.invoice_no"]["dokumen_berlebih"] == 2),
                                                 ("E-39 nomor TIDAK di keluaran", "PO-1" not in json.dumps(r))])

# --- E-44..E-47
case("E-44", bad=[("opname_sessions", [D(lines=[{"counted_qty": -5, "unit_cost": 10}, {"counted_qty": 3, "unit_cost": 10}])])],
     clean=[("opname_sessions", [D(lines=[{"counted_qty": 3, "unit_cost": 10}])])], expect_bad={"jumlah": 1, "nominal": 50.0})
case("E-45", bad=[("petty_cash_transactions", [D(outlet_id="o1", balance_after=-100), D(outlet_id="o1", balance_after=50), D(outlet_id="o2", balance_after=-300)])],
     clean=[("petty_cash_transactions", [D(outlet_id="o1", balance_after=50)])], expect_bad={"jumlah": 2, "nominal": -300.0})
case("E-46", bad=[("urgent_purchases", [D(total=-75000, purchase_date="2026-12-01"), D(total=0, purchase_date="2026-12-01"), D(total=10, purchase_date=None), D(total=10, purchase_date="2026-12-01")])],
     clean=[("urgent_purchases", [D(total=10, purchase_date="2026-12-01")])], expect_bad={"jumlah": 3})
case("E-47", bad=[("vendors", [D(name="PT Maju Jaya"), D(name="pt maju-jaya"), D(name="Lain")]), ("items", [D(name="Gula")])],
     clean=[("vendors", [D(name="PT Maju Jaya"), D(name="Lain")])], expect_bad={"jumlah": 1})
case("E-52", bad=[("users", [D(email="A@x.com"), D(email="a@x.com"), D(email="b@x.com")]), ("employees", [D(user_id="u1", status="active"), D(user_id="u1", status="active"), D(user_id=None, status="active")])],
     clean=[("users", [D(email="a@x.com"), D(email="b@x.com")]), ("employees", [D(user_id="u1", status="active")])], expect_bad={"jumlah": 2},
     extra=lambda r: [("E-52 email TIDAK di keluaran", "a@x.com" not in json.dumps(r).lower())])
case("E-55", bad=[("payroll_cycles", [D(status="posted", journal_entry_id=None, total_take_home=1000), D(status="posted", journal_entry_id="je", total_take_home=500), D(status="draft", journal_entry_id=None)])],
     clean=[("payroll_cycles", [D(status="posted", journal_entry_id="je", total_take_home=500)])], expect_bad={"jumlah": 1, "nominal": 1000.0})
case("E-57", bad=[("system_settings", [D(key="k", value=1), D(key="k", value=2), D(key="z", value=3)])], clean=[("system_settings", [D(key="k", value=1), D(key="z", value=3)])], expect_bad={"jumlah": 1})
case("E-58", bad=[("audit_log_archive", [D(), D(), D()]), ("x_archive", [D(), D()]), ("job_applications", [D()])], clean=[("audit_log", [D()])], expect_bad={"jumlah": 5})
case("E-63", bad=[("ar_invoices", [D(total_amount=-100), D(total_amount=100)]), ("payment_requests", [D(amount=-50)])],
     clean=[("ar_invoices", [D(total_amount=100)]), ("payment_requests", [D(amount=50)])], expect_bad={"jumlah": 2, "nominal": -150.0})
case("E-64", bad=[("ar_invoices", [D(status="sent"), D(status="paid"), D(status="canceled")]), ("journal_entries", [je([], status="posted")])],
     clean=[], expect_bad={"jumlah": 4}, expect_clean={"jumlah": 0, "_skip": True})
case("E-66", bad=[("journal_entries", [je([], status="void", source_type="goods_receipt", total=100), je([], status="void", source_type="goods_receipt", total=100), je([], status="posted")])],
     clean=[("journal_entries", [je([], status="posted")])], expect_bad={"jumlah": 2, "nominal": 200.0})
case("E-74", bad=[("journal_entries", [je([{"coa_id": "a", "coa_code": None, "dr": 1, "cr": 0}]), je([{"coa_id": "a", "coa_code": "1101", "dr": 1, "cr": 0}])])],
     clean=[("journal_entries", [je([{"coa_id": "a", "coa_code": "1101", "dr": 1, "cr": 0}])])], expect_bad={"jumlah": 1})
case("E-19", bad=[("ar_invoices", [D(status="sent", tax_amount=120000, customer_npwp=None), D(status="draft", tax_amount=500), D(status="sent", tax_amount=0)]), ("efaktur_export_jobs", [D()])],
     clean=[("ar_invoices", [D(status="sent", tax_amount=0)])], expect_bad={"jumlah": 1, "nominal": 120000.0})
# P1-1 (L-14): bentuk data kode baru — invoice ber-PPN terbit + satu dokumen tax_invoices → bersih; tanpa dokumen → temuan
_INV_FK = D(status="sent", tax_amount=110000, customer_npwp="0012345678901000")
case("E-19", label="tax_invoices",
     bad=[("ar_invoices", [_INV_FK, D(status="sent", tax_amount=1320000, customer_npwp=None, customer_nik=None)]),
          ("tax_invoices", [D(source_type="ar_invoice", source_id=_INV_FK["id"], status="exported")])],
     clean=[("ar_invoices", [_INV_FK]), ("tax_invoices", [D(source_type="ar_invoice", source_id=_INV_FK["id"], status="draft")])],
     expect_bad={"jumlah": 1, "nominal": 1320000.0},
     extra=lambda r: [("E-19 tanpa faktur & tanpa identitas 1", r["rincian"]["tanpa_faktur_dan_tanpa_identitas_pembeli"] == 1)])
case("E-17", bad=[("overtime_requests", [D(status="approved", hours=2, outlet_id="o1"), D(status="approved", hours=3, outlet_id=None), D(status="submitted", hours=1)])],
     clean=[("overtime_requests", [D(status="submitted", hours=1)])], expect_bad={"jumlah": 2},
     extra=lambda r: [("E-17 jam disetujui 5", r["rincian"]["per_status"]["approved"]["jam"] == 5.0)])
case("E-40", bad=[("payment_requests", [D(gl_debit_id=None, payee_type="vendor", request_date="2026-12-01", amount=100), D(gl_debit_id="g", payee_type=None, request_date="2026-12-01", amount=50),
                                         D(gl_debit_id="g", payee_type="vendor", request_date="2026-12-01", amount=70)])],
     clean=[("payment_requests", [D(gl_debit_id="g", payee_type="vendor", request_date="2026-12-01", amount=70)])], expect_bad={"jumlah": 2, "nominal": 150.0})
case("E-41", bad=[("ar_invoices", [D(status="sent", lines=[{"dpp": 1000000, "ppn_rate": 0.12, "ppn": 120000}, {"dpp": 1000, "ppn_rate": 0.11, "ppn": 110}]),
                                   D(status="draft", lines=[{"dpp": 1, "ppn_rate": 0.12, "ppn": 5}])])],
     clean=[("ar_invoices", [D(status="sent", lines=[{"dpp": 1000, "ppn_rate": 0.11, "ppn": 110}])])], expect_bad={"jumlah": 1, "nominal": 10000.0})
# P1-1 (L-13): baris kode baru menyimpan dpp_method (11/12 → PPN 110.000 untuk 1 jt) → bersih
case("E-41", label="dpp_method",
     bad=[("ar_invoices", [D(status="sent", lines=[{"dpp": 1000000, "ppn_rate": 0.12, "ppn": 120000},
                                                   {"dpp": 1000000, "ppn_rate": 0.12, "dpp_method": "nilai_lain_11_12", "ppn": 110000}])])],
     clean=[("ar_invoices", [D(status="sent", lines=[{"dpp": 1000000, "ppn_rate": 0.12, "dpp_method": "nilai_lain_11_12",
                                                      "dpp_nilai_lain": 916667, "ppn": 110000},
                                                     {"dpp": 1000000, "ppn_rate": 0.12, "dpp_method": "harga_jual", "ppn": 120000}])])],
     expect_bad={"jumlah": 1, "nominal": 10000.0})
case("E-71", bad=[("ar_invoices", [D(status="draft", invoice_no="INV-1", created_at="2020-01-01T00:00:00+00:00", je_id=None, total_amount=500),
                                   D(status="draft", invoice_no="INV-2", created_at="2020-01-01T00:00:00+00:00", je_id="je", total_amount=500),
                                   D(status="draft", invoice_no="INV-3", created_at=iso(0, "+00:00").replace("2026", "2999"), je_id=None, total_amount=500),
                                   D(status="sent", invoice_no="INV-4", created_at="2020-01-01T00:00:00+00:00", je_id=None, total_amount=500)])],
     clean=[("ar_invoices", [D(status="sent", invoice_no="INV-4", created_at="2020-01-01T00:00:00+00:00", je_id="je")])], expect_bad={"jumlah": 1, "nominal": 500.0})
case("KTR-METODE-BAYAR", bad=[("payment_methods", [D(type="cash"), D(type="qris", bank_account_id="b"), D(type="other"), D(type="aneh")])],
     clean=[("payment_methods", [D(type="cash"), D(type="QRIS")])], expect_bad={"jumlah": 2})

# --- KONTROL UMUM
case("KTR-JE-SEIMBANG",
     bad=[("journal_entries", [je([{"dr": 100.0, "cr": 0.0}, {"dr": 0.0, "cr": 100.0}]),
                               je([{"dr": 100.0, "cr": 0.0}, {"dr": 0.0, "cr": 90.0}]),
                               je([{"dr": 50.0, "cr": 0.0}, {"dr": 0.0, "cr": 50.0}], total=None, total_dr=50.0, total_cr=40.0),
                               je([{"dr": "100", "cr": 0.0}, {"dr": 0.0, "cr": 100.0}]),
                               je([{"dr": 0.0, "cr": 0.0}]),
                               je([{"dr": 100.0, "cr": 0.0}, {"dr": 0.0, "cr": 10.0}], status="void")])],
     clean=[("journal_entries", [je([{"dr": 100.0, "cr": 0.0}, {"dr": 0.0, "cr": 100.0}]), je([{"dr": 5.0, "cr": 0.0}, {"dr": 0.0, "cr": 5.0}], status="void")])],
     expect_bad={"jumlah": 3, "nominal": 110.0},
     extra=lambda r: [("KTR-JE-SEIMBANG baris 2 + header 3 (gabungan 3)", (r["rincian"]["tak_seimbang_dari_baris"], r["rincian"]["tak_seimbang_header"]) == (2, 3)),
                      ("KTR-JE-SEIMBANG kurang 2 baris = 1", r["rincian"]["kurang_dari_2_baris"] == 1)])
case("KTR-JE-GANDA",
     bad=[("journal_entries", [je([], source_type="ar_receipt", source_id="s1", total=100), je([], source_type="ar_receipt", source_id="s1", total=100),
                               je([], source_type="ar_receipt", source_id="s2", total=100), je([], source_type="ar_receipt", source_id="s2", total=100, status="void"),
                               je([], source_type="manual", source_id=None), je([], source_type="manual", source_id=None)])],
     clean=[("journal_entries", [je([], source_type="ar_receipt", source_id="s2", total=100), je([], source_type="ar_receipt", source_id="s2", total=100, status="void")])],
     expect_bad={"jumlah": 1, "nominal": 100.0})
case("KTR-OUTLET",
     bad=[("outlets", [D(id="o1"), D(id="o2")]), ("brands", [D(id="b1")]),
          ("daily_sales", [D(outlet_id="o1", brand_id="b1"), D(outlet_id=None, brand_id=None), D(outlet_id="ghost", brand_id="bX")]),
          ("journal_entries", [je([], outlet_id=None)])],
     clean=[("outlets", [D(id="o1")]), ("brands", [D(id="b1")]), ("daily_sales", [D(outlet_id="o1", brand_id="b1")])],
     expect_bad={"jumlah": 2}, extra=lambda r: [("KTR-OUTLET brand tak dikenal = 1, tanpa brand = 1",
                                                (r["rincian"]["per_koleksi"]["daily_sales"]["brand_tak_dikenal"], r["rincian"]["per_koleksi"]["daily_sales"]["tanpa_brand"]) == (1, 1)),
                                               ("KTR-OUTLET jurnal grup tak dihitung wajib", r["rincian"]["per_koleksi"]["journal_entries"]["wajib_outlet"] is False)])
case("KTR-TANGGAL",
     bad=[("journal_entries", [je([], entry_date="2026-01-01"), je([], entry_date="2026-01-01T00:00:00Z"), je([], entry_date="2026-01-01T07:00:00+07:00"),
                               je([], entry_date="2026-01-01T07:00:00"), je([], entry_date="31/12/2026"), je([], entry_date=dt.datetime(2026, 1, 1)),
                               je([], entry_date=2026), je([], entry_date=None), je([], entry_date="2026-01", period="31/12/2")])],
     clean=[("journal_entries", [je([], entry_date="2026-01-01", posted_at="2026-01-01T00:00:00+00:00", created_at="2026-01-01T00:00:00+00:00")])],
     expect_bad={"jumlah": 6}, expect_clean={"jumlah": 0},
     extra=lambda r: [("KTR-TANGGAL distribusi entry_date persis",
                       r["rincian"]["distribusi"]["journal_entries"]["entry_date"] == {"date_only": 1, "iso_Z": 1, "iso_offset": 1, "iso_naive": 1, "non_iso": 1,
                                                                                         "bson_datetime": 1, "tipe_lain": 1, "kosong": 1, "bulan_saja": 1}),
                      ("KTR-TANGGAL period tidak valid 1", r["rincian"]["period_tidak_valid"].get("journal_entries") == 1)])
case("E-60",
     bad=[("journal_entries", [je([], source_type="sales", created_at="2026-12-01T18:30:00+00:00", entry_date="2026-12-01", total=100),
                               je([], source_type="sales", created_at="2026-12-01T10:00:00+00:00", entry_date="2026-12-01", total=100),
                               je([], source_type="sales", created_at="2026-12-01T18:30:00+07:00", entry_date="2026-12-01", total=100),
                               je([], source_type="manual", created_at="2026-12-01T18:30:00+00:00", entry_date="2026-12-01", total=100),
                               je([], source_type="sales", created_at="2026-12-01T18:30:00+00:00", entry_date="2026-12-02", total=100)])],
     clean=[("journal_entries", [je([], source_type="sales", created_at="2026-12-01T10:00:00+00:00", entry_date="2026-12-01")])], expect_bad={"jumlah": 1, "nominal": 100.0})
case("KTR-UANG",
     bad=[("payment_requests", [D(amount=100.5), D(amount=100), D(amount="200"), D(amount="abc"), D(amount=None)]), ("journal_entries", [je([{"dr": 1.0, "cr": 0.0}, {"dr": "5", "cr": 1.0}])])],
     clean=[("payment_requests", [D(amount=100.5), D(amount=100)]), ("journal_entries", [je([{"dr": 1.0, "cr": 1.0}])])], expect_bad={"jumlah": 3, "nominal": 200.0},
     extra=lambda r: [("KTR-UANG distribusi amount", r["rincian"]["distribusi_tipe"]["payment_requests"]["amount"] == {"double": 1, "int": 1, "string": 2, "null": 1}),
                      ("KTR-UANG baris jurnal string dr=1", any("dr=string" in k for k in r["rincian"]["baris_jurnal_tipe_dr_cr"]))])
case("KTR-GANDA-5S",
     bad=[("payment_requests", [D(payee_id="p1", amount=1000, created_at=iso(0)), D(payee_id="p1", amount=1000, created_at=iso(2)),
                                D(payee_id="p2", amount=1000, created_at=iso(0)), D(payee_id="p2", amount=1000, created_at=iso(10)),
                                D(payee_id="p3", amount=500, created_at=iso(0)),
                                D(payee_id="p4", amount=700, created_at=iso(0)), D(payee_id="p4", amount=700, created_at=iso(1)), D(payee_id="p4", amount=700, created_at=iso(3))])],
     clean=[("payment_requests", [D(payee_id="p2", amount=1000, created_at=iso(0)), D(payee_id="p2", amount=1000, created_at=iso(10)), D(payee_id="p3", amount=500, created_at=iso(0))])],
     expect_bad={"jumlah": 2, "nominal": 2400.0})
case("KTR-INDEX",
     bad=[("ar_invoices", [D()]), ("purchase_orders", [D()])], clean=[("ar_invoices", [D()])],
     expect_bad={"jumlah": 3}, expect_clean={"jumlah": 0},
     extra=lambda r: [("KTR-INDEX deteksi koleksi tanpa index unik id", "ar_invoices" in r["rincian"]["tanpa_index_unik_id"] and "purchase_orders" in r["rincian"]["tanpa_index_unik_doc_no"])])


# ═══════════════════════════ PUTARAN 2 (R1–R6) ═══════════════════════════════════════════════════════════════════
AI._now_utc = lambda: NOW          # jam deterministik untuk kueri yang membandingkan dengan 'sekarang'

case("R2-01",
     bad=[("payment_requests", [D(id="p1", status="cancelled"), D(id="p2", status="cancelled"), D(status="paid", cancelled_by="u1", amount=500), D(status="paid", amount=10)]),
          ("journal_entries", [je([], source_type="payment_request", source_id="p1", total=300)])],
     clean=[("payment_requests", [D(status="cancelled"), D(status="paid", amount=10)]), ("journal_entries", [je([], source_type="payment_request", source_id="zzz", total=300)])],
     expect_bad={"jumlah": 2, "nominal": 800.0})
case("R2-02",
     bad=[("sales_transactions", [D(outlet_id="o1", fingerprint="F1", total=100, void=False, business_date="2026-12-01", receipt_no="R1"),
                                  D(outlet_id="o1", fingerprint="F1", total=100, void=False, business_date="2026-12-01", receipt_no="R1"),
                                  D(outlet_id="o1", fingerprint="F1", total=100, void=False, business_date="2026-12-01", receipt_no="R3"),
                                  D(outlet_id="o1", fingerprint="F1", total=100, void=True, business_date="2026-12-01", receipt_no="R4"),
                                  D(outlet_id="o1", fingerprint="F2", total=50, void=False, business_date="2026-12-01", receipt_no="R5")])],
     clean=[("sales_transactions", [D(outlet_id="o1", fingerprint="F1", total=100, void=False, business_date="2026-12-01", receipt_no="R1"),
                                    D(outlet_id="o2", fingerprint="F1", total=100, void=False, business_date="2026-12-01", receipt_no="R1")])],
     expect_bad={"jumlah": 2, "nominal": 200.0}, extra=lambda r: [("R2-02 nomor struk kembar lebih 1", r["rincian"]["nomor_struk_kembar_lebih"] == 1)])
case("R2-05",
     bad=[("import_batches", [D(status="committed", result={"days": [{"status": "dibuat"}, {"status": "gagal"}, {"status": "gagal"}]}),
                              D(status="committed", result={"days": [{"status": "dibuat"}]})]),
          ("daily_sales", [D(outlet_id="o1", sales_date="2026-12-01", status="validated", import_managed=True, grand_total=330000),
                           D(outlet_id="o1", sales_date="2026-12-02", status="validated", import_managed=True, grand_total=100),
                           D(outlet_id="o1", sales_date="2026-12-04", status="draft", import_managed=True, grand_total=77)]),
          ("sales_transactions", [D(outlet_id="o1", business_date="2026-12-02", void=False), D(outlet_id="o1", business_date="2026-12-03", void=False)])],
     clean=[("import_batches", [D(status="committed", result={"days": [{"status": "dibuat"}]})]),
            ("daily_sales", [D(outlet_id="o1", sales_date="2026-12-02", status="validated", import_managed=True, grand_total=100)]),
            ("sales_transactions", [D(outlet_id="o1", business_date="2026-12-02", void=False)])],
     expect_bad={"jumlah": 2, "nominal": 330000.0},
     extra=lambda r: [("R2-05 hari gagal 2, transaksi tanpa daily_sales 1", (r["rincian"]["hari_gagal_total"], r["rincian"]["outlet_hari_transaksi_tanpa_daily_sales"]) == (2, 1))])
case("R2-03",
     bad=[("adjustments", [D(status="approved", journal_entry_id=None, movement_ids=[]), D(status="approved", journal_entry_id="j", movement_ids=["m"]), D(status="draft")]),
          ("employee_advances", [D(status="approved", journal_entry_id=None, principal=1000000), D(status="approved", journal_entry_id="j", principal=5)])],
     clean=[("adjustments", [D(status="approved", journal_entry_id="j", movement_ids=["m"])]), ("employee_advances", [D(status="approved", journal_entry_id="j", principal=5)])],
     expect_bad={"jumlah": 2, "nominal": 1000000.0}, extra=lambda r: [("R2-03 tanpa mutasi = 1", r["rincian"]["adjustment_approved"]["tanpa_mutasi"] == 1)])
case("R2-04",
     bad=[("vendors", [D(id="v1"), D(id="v2", deleted_at="2026-01-01T00:00:00+00:00")]),
          ("ap_ledgers", [D(vendor_id="v1", balance=100, status="open"), D(vendor_id="v2", balance=250, status="open"), D(vendor_id="v9", balance=50, status="open"),
                          D(vendor_id="v2", balance=10, status="paid")])],
     clean=[("vendors", [D(id="v1")]), ("ap_ledgers", [D(vendor_id="v1", balance=100, status="open")])],
     expect_bad={"jumlah": 2, "nominal": 300.0})
case("R2-06",
     bad=[("purchase_requests", [D(id="pr1", status="converted"), D(id="pr2", status="converted"), D(id="pr3", status="draft")]),
          ("purchase_orders", [D(status="cancelled", pr_ids=["pr1"]), D(status="open", pr_ids=["pr2"])])],
     clean=[("purchase_requests", [D(id="pr2", status="converted")]), ("purchase_orders", [D(status="open", pr_ids=["pr2"])])], expect_bad={"jumlah": 1})
case("R2-07",
     bad=[("purchase_orders", [D(id="po1", status="cancelled"), D(id="po2", status="open")]),
          ("goods_receipts", [D(id="g1", po_id="po1", status="posted"), D(id="g2", po_id="po2", status="posted")]),
          ("ap_ledgers", [D(gr_id="g1", balance=400, status="open"), D(gr_id="g2", balance=9, status="open")])],
     clean=[("purchase_orders", [D(id="po2", status="open")]), ("goods_receipts", [D(id="g2", po_id="po2", status="posted")]), ("ap_ledgers", [D(gr_id="g2", balance=9, status="open")])],
     expect_bad={"jumlah": 1, "nominal": 400.0})
case("R2-08",
     bad=[("payment_requests", [D(status="paying", updated_at=iso(-7200)), D(status="paying", updated_at=iso(-60)), D(status="paid", updated_at=iso(-99999))]),
          ("transfers", [D(status="sending", updated_at=None)])],
     clean=[("payment_requests", [D(status="paying", updated_at=iso(-60)), D(status="paid", updated_at=iso(-99999))])], expect_bad={"jumlah": 2})
case("R2-14",
     bad=[("foc_entries", [D(status="posted", journal_entry_id=None, amount=70000), D(status="posted", journal_entry_id="j", amount=5)])],
     clean=[("foc_entries", [D(status="posted", journal_entry_id="j", amount=5)])], expect_bad={"jumlah": 1, "nominal": 70000.0})
case("R2-16",
     bad=[("payroll_cycles", [D(status="approved", journal_entry_id="j1"), D(status="approved", journal_entry_id=None)]),
          ("journal_entries", [je([], source_type="payroll", source_id="a", period="2026-11", total=100, outlet_id="o1"),
                               je([], source_type="payroll", source_id="b", period="2026-11", total=100, outlet_id="o1"),
                               je([], source_type="payroll", source_id="c", period="2026-11", total=100, outlet_id="o2")])],
     clean=[("payroll_cycles", [D(status="posted", journal_entry_id="j1")]),
            ("journal_entries", [je([], source_type="payroll", source_id="a", period="2026-11", total=100, outlet_id="o1"),
                                 je([], source_type="payroll", source_id="c", period="2026-11", total=100, outlet_id="o2")])],
     expect_bad={"jumlah": 2, "nominal": 100.0})
case("R2-18",
     bad=[("vouchers", [D(status="issued", expire_date="2026-12-01", value=50000), D(status="issued", expire_date="2026-12-31", value=1),
                        D(status="redeemed", expire_date="2026-01-01", value=7), D(status="issued", expire_date="")])],
     clean=[("vouchers", [D(status="issued", expire_date="2026-12-31", value=1), D(status="redeemed", expire_date="2026-01-01", value=7)])],
     expect_bad={"jumlah": 1, "nominal": 50000.0})
case("R2-20",
     bad=[("number_series", [D(code="A", format="A-{YY}", reset="never"), D(code="B", format="B-{00000}", reset="never"),
                             D(code="C", format="C-{YY}{MM}-{0000}", reset="monthly", reset_key="203001"),
                             D(code="D", format="D-{YY}{MM}-{0000}", reset="monthly", reset_key="202612"), D(code="E", format="E-{0000}", reset="never")])],
     clean=[("number_series", [D(code="D", format="D-{YY}{MM}-{0000}", reset="monthly", reset_key="202612"), D(code="E", format="E-{0000}", reset="never")])],
     expect_bad={"jumlah": 3})
case("R3-02",
     bad=[("users", [D(id="u1", status="disabled"), D(id="u2", status="active"), D(id="u3", status="disabled"), D(id="u4", is_active=False, status="active")]),
          ("wa_links", [D(user_id="u1", status="active"), D(user_id="u2", status="active"), D(user_id="u3", status="revoked")]),
          ("ai_automations", [D(user_id="u1", enabled=True), D(user_id="u4", enabled=True)]),
          ("digest_subscriptions", [D(user_id="u3", enabled=True)])],
     clean=[("users", [D(id="u1", status="active"), D(id="u3", status="disabled")]), ("wa_links", [D(user_id="u1", status="active"), D(user_id="u3", status="revoked")]),
            ("ai_automations", [D(user_id="u3", enabled=False)])],
     expect_bad={"jumlah": 3}, extra=lambda r: [("R3-02 rincian per saluran", (r["rincian"]["wa_links"], r["rincian"]["otomasi_ai"], r["rincian"]["digest"]) == (1, 2, 1))])
case("R3-04",
     bad=[("reservations", [D(created_by=None, deposit_status="paid", deposit_amount=5000000, dp_reference="TRF", outlet_id="o1", source="website"),
                            D(created_by=None, deposit_status="none", member_id="m1", outlet_id="o1"),
                            D(created_by=None, source="pos", outlet_id="o1", deposit_status="none"),
                            D(created_by=None, outlet_id=5, deposit_status="none"),
                            D(created_by="staff", deposit_status="paid", deposit_amount=1, outlet_id="o1", member_id="m2", source="pos")])],
     clean=[("reservations", [D(created_by="u", deposit_status="none", outlet_id="o1", source="website"), D(created_by=None, deposit_status="none", outlet_id="o1")])],
     expect_bad={"jumlah": 4, "nominal": 5000000.0},
     extra=lambda r: [("R3-04 outlet bukan string 1, tanpa bukti 0", (r["rincian"]["outlet_id_bukan_string"], r["rincian"]["tanpa_dp_reference"]) == (1, 0))])
case("R4-38",
     bad=[("reservations", [D(outlet_id="o1", customer_phone="0811", reservation_date="2026-12-20", reservation_time="19:00", status="confirmed"),
                            D(outlet_id="o1", customer_phone="0811", reservation_date="2026-12-20", reservation_time="19:00", status="confirmed"),
                            D(outlet_id="o1", customer_phone="0811", reservation_date="2026-12-20", reservation_time="19:00", status="pending"),
                            D(outlet_id="o1", customer_phone="0822", reservation_date="2026-12-20", reservation_time="19:00", status="confirmed"),
                            D(outlet_id="o1", customer_phone="0811", reservation_date="2026-12-20", reservation_time="19:00", status="cancelled")])],
     clean=[("reservations", [D(outlet_id="o1", customer_phone="0811", reservation_date="2026-12-20", reservation_time="19:00", status="confirmed"),
                              D(outlet_id="o1", customer_phone="0822", reservation_date="2026-12-20", reservation_time="19:00", status="confirmed")])],
     expect_bad={"jumlah": 2}, extra=lambda r: [("R4-38 nomor telepon tidak di keluaran", "0811" not in json.dumps(r) and "0822" not in json.dumps(r))])


def _r305_fs():
    root = tempfile.mkdtemp(prefix="audit_kueri_r305_")
    p = os.path.join(root, "app/private/doc/ada.pdf")
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with open(p, "wb") as f:
        f.write(b"xyz")
    return root


_UP305 = _r305_fs()
_DEL = "2026-12-01T00:00:00+00:00"
case("R3-05",
     bad=[("attachments", [D(deleted_at=_DEL, storage_path="app/private/doc/ada.pdf", size_bytes=3), D(deleted_at=_DEL, storage_path="app/private/doc/hilang.pdf", size_bytes=9),
                          D(deleted_at=None, storage_path="app/private/doc/ada.pdf", size_bytes=3), D(deleted_at=_DEL, storage_path="../../etc/passwd", size_bytes=1)])],
     clean=[("attachments", [D(deleted_at=None, storage_path="app/private/doc/ada.pdf", size_bytes=3)])],
     expect_bad={"jumlah": 1}, kw={"upload_dir": _UP305},
     extra=lambda r: [("R3-05 terhapus di DB 3, berkas ada 1", (r["rincian"]["lampiran_terhapus_di_db"], r["rincian"]["berkas_masih_ada"]) == (3, 1)),
                      ("R3-05 tanpa nama berkas di keluaran", "ada.pdf" not in json.dumps(r) and "hilang" not in json.dumps(r))])
case("R4-11",
     bad=[("payment_runs", [D(id="r1", total_amount=600000), D(id="r2", total_amount=100)]),
          ("journal_entries", [je([], source_type="payment_run", source_id="r1", total=1006000), je([], source_type="payment_run", source_id="r2", total=100)])],
     clean=[("payment_runs", [D(id="r2", total_amount=100)]), ("journal_entries", [je([], source_type="payment_run", source_id="r2", total=100)])],
     expect_bad={"jumlah": 1, "nominal": 406000.0})
case("R4-13",
     bad=[("goods_receipts", [D(id="g1", status="posted", journal_entry_id="j"), D(id="g2", status="posted", journal_entry_id=None), D(id="g3", status="draft")]),
          ("ap_ledgers", [D(gr_id="g1")])],
     clean=[("goods_receipts", [D(id="g1", status="posted", journal_entry_id="j")]), ("ap_ledgers", [D(gr_id="g1")])],
     expect_bad={"jumlah": 1}, extra=lambda r: [("R4-13 GR tanpa JE 1", r["rincian"]["gr_tanpa_je"] == 1)])
case("R4-17",
     bad=[("fixed_assets", [D(status="active", coa_dep_exp_id=None), D(status="active", coa_dep_exp_id="c"), D(status="disposed", coa_dep_exp_id=None)]),
          ("depreciation_entries", [D(je_id=None, dep_amount=150000), D(je_id="j", dep_amount=5)])],
     clean=[("fixed_assets", [D(status="active", coa_dep_exp_id="c")]), ("depreciation_entries", [D(je_id="j", dep_amount=5)])],
     expect_bad={"jumlah": 2, "nominal": 150000.0})
case("R4-22",
     bad=[("cash_vouchers", [D(date="2026-12-10", created_at="2026-12-10T18:30:00+00:00", total=250000), D(date="2026-12-11", created_at="2026-12-10T18:30:00+00:00", total=5),
                             D(date="2026-12-10", created_at="2026-12-10T05:00:00+00:00", total=7), D(date="2026-12-10", created_at="2026-12-10T18:30:00+07:00", total=9)]),
          ("credit_notes", [D(date="2026-12-09", created_at="2026-12-09T23:00:00Z", total=100)])],
     clean=[("cash_vouchers", [D(date="2026-12-10", created_at="2026-12-10T05:00:00+00:00", total=7)])], expect_bad={"jumlah": 2, "nominal": 250100.0})
case("R4-24",
     bad=[("ar_invoices", [D(lines=[{"qty": -1, "dpp": -100000}, {"qty": 2, "dpp": 50}]), D(lines=[{"qty": 1e12, "dpp": 1e9}]), D(lines=[{"qty": 3, "dpp": 10}])])],
     clean=[("ar_invoices", [D(lines=[{"qty": 3, "dpp": 10}])])], expect_bad={"jumlah": 2, "nominal": 999900000.0},
     extra=lambda r: [("R4-24 baris bermasalah 2", r["rincian"]["baris_bermasalah"] == 2)])
case("R4-28",
     bad=[("items", [D(id="i1", unit_default="kg"), D(id="i2", unit_default="pcs")]),
          ("goods_receipts", [D(status="posted", lines=[{"item_id": "i1", "unit": "g", "total_cost": 50000}, {"item_id": "i1", "unit": "kg", "total_cost": 5},
                                                       {"item_id": "i2", "unit": "box", "total_cost": 7}])])],
     clean=[("items", [D(id="i1", unit_default="kg")]), ("goods_receipts", [D(status="posted", lines=[{"item_id": "i1", "unit": "KG", "total_cost": 5}])])],
     expect_bad={"jumlah": 1, "nominal": 50000.0}, extra=lambda r: [("R4-28 satuan beda total 2", r["rincian"]["baris_satuan_beda_total"] == 2)])
case("R4-28",   # P1-3 (L-16): baris g pada item kg yang mutasinya sudah dikonversi (unit_factor) tidak dihitung salah skala
     bad=[("items", [D(id="i1", unit_default="kg")]),
          ("goods_receipts", [D(id="g1", status="posted", lines=[{"item_id": "i1", "unit": "g", "total_cost": 50000}]),
                              D(id="g2", status="posted", lines=[{"item_id": "i1", "unit": "g", "total_cost": 7000}])]),
          ("inventory_movements", [D(item_id="i1", ref_type="goods_receipt", ref_id="g1", unit="kg", qty=2, unit_input="g",
                                     qty_input=2000, unit_factor=0.001)])],
     clean=[("items", [D(id="i1", unit_default="kg")]),
            ("goods_receipts", [D(id="g1", status="posted", lines=[{"item_id": "i1", "unit": "g", "total_cost": 50000}])]),
            ("inventory_movements", [D(item_id="i1", ref_type="goods_receipt", ref_id="g1", unit="kg", qty=2, unit_input="g",
                                       qty_input=2000, unit_factor=0.001)])],
     expect_bad={"jumlah": 1, "nominal": 7000.0}, label="konversi satuan dasar",
     extra=lambda r: [("R4-28 baris sudah dikonversi 1", r["rincian"]["baris_satuan_beda_sudah_dikonversi"] == 1)])
case("R4-31",
     bad=[("employees", [D(id="e1"), D(id="e2", deleted_at="2026-11-01T00:00:00+00:00")]),
          ("payroll_cycles", [D(status="draft", employees=[{"employee_id": "e1", "take_home": 100}, {"employee_id": "e2", "take_home": 4000000}, {"employee_id": "e9", "take_home": 10}])])],
     clean=[("employees", [D(id="e1")]), ("payroll_cycles", [D(status="draft", employees=[{"employee_id": "e1", "take_home": 100}])])],
     expect_bad={"jumlah": 2, "nominal": 4000010.0})
_i37 = D(customer_id="c1", invoice_date="2026-12-01", total_amount=750000, status="sent", invoice_no=None)
_i37b = D(customer_id="c1", invoice_date="2026-12-01", total_amount=750000, status="sent", invoice_no=None)
_i37c = D(customer_id="c2", invoice_date="2026-12-01", total_amount=1, status="sent")
case("R4-37",
     bad=[("ar_invoices", [_i37, _i37b, _i37c]), ("journal_entries", [je([], source_type="ar_invoice", source_id=_i37["id"])])],
     clean=[("ar_invoices", [_i37c]), ("journal_entries", [je([], source_type="ar_invoice", source_id=_i37c["id"])])],
     expect_bad={"jumlah": 1, "nominal": 750000.0},
     extra=lambda r: [("R4-37 kelompok kembar 1 (tanpa nomor), invoice tanpa JE 2", (r["rincian"]["kelompok_kembar"], r["rincian"]["kelompok_kembar_ada_tanpa_nomor"], r["rincian"]["invoice_aktif_tanpa_je"]) == (1, 1, 2))])
case("R6-05",
     bad=[("ar_invoices", [D(invoice_no="INV-2026-00012", invoice_date="2027-01-01", total_amount=500), D(invoice_no="INV-2027-00001", invoice_date="2027-01-01", total_amount=9),
                           D(invoice_no="INV-2026-00001", invoice_date="2026-06-01", total_amount=9), D(invoice_no="MANUAL-1", invoice_date="2027-01-01", total_amount=9)])],
     clean=[("ar_invoices", [D(invoice_no="INV-2027-00001", invoice_date="2027-01-01", total_amount=9), D(invoice_no="MANUAL-1", invoice_date="2027-01-01", total_amount=9)])],
     expect_bad={"jumlah": 1, "nominal": 500.0}, extra=lambda r: [("R6-05 tanggal 1 Januari = 1", r["rincian"]["tanggal_1_januari"] == 1)])


def mk_db(base_db, name, groups, *, indexes=()):
    cli = base_db.client
    cli.drop_database(name)
    db = cli[name]
    for coll, docs in groups:
        if docs:
            db[coll].insert_many([dict(x) for x in docs])
        else:
            db.create_collection(coll) if coll not in db.list_collection_names() else None
    for coll, field in indexes:          # kode UJI (bukan skrip audit) — hanya di DB buatan
        db[coll].create_index(field, unique=True)
    return db


def run_one(db, qid, **kw):
    rep = AI.collect(SpyDB(db), only=[qid], log=None, fs=bool(kw.get("upload_dir")), **kw)
    return rep["hasil"][qid], rep


def verdict(res: dict, exp: dict) -> tuple[bool, str]:
    bad = []
    for k, v in exp.items():
        if k.startswith("_"):
            continue
        got = res.get("nominal_rupiah" if k == "nominal" else k)
        if k == "nominal":
            if got is None or abs(float(got) - float(v)) > 0.01:
                bad.append(f"nominal {got} != {v}")
        elif got != v:
            bad.append(f"{k} {got} != {v}")
    return (not bad), "; ".join(bad)


def run_cases(base_db):
    scn = "audit_kueri_scn"
    for cs in CASES:
        qid = cs["qid"]
        try:
            db = mk_db(base_db, scn, cs["bad"] + [x for x in cs["clean"] if False])
            # skenario POSITIF: dokumen rusak (+ sehat di sebelahnya, sudah termasuk di 'bad')
            res, _ = run_one(db, qid, **cs["kw"])
            ok, det = verdict(res, cs["expect_bad"])
            lab = f" [{cs['label']}]" if cs["label"] else ""
            check(f"{qid}{lab} positif", res["status"] == "ok" and ok, {"hasil": {k: res.get(k) for k in ("status", "jumlah", "nominal_rupiah")}, "salah": det, "catatan": res.get("catatan") if res["status"] != "ok" else None})
            if cs["extra"]:
                for label, cond in cs["extra"](res):
                    check(label, cond, res.get("rincian"))
            # skenario NEGATIF: hanya dokumen sehat
            clean_groups = cs["clean"]
            if clean_groups or cs["expect_clean"].get("_skip") is None:
                db = mk_db(base_db, scn, clean_groups or [(AI.QUERIES[qid].koleksi[0] if AI.QUERIES[qid].koleksi else "x", [])],
                           indexes=[("ar_invoices", "id")] if qid == "KTR-INDEX" else ())
                res, _ = run_one(db, qid, **cs["kw"])
                if cs["expect_clean"].get("_skip"):
                    check(f"{qid} negatif (dilewati: hasil tak nol berarti)", res["status"] in ("ok", "tidak_berlaku"), res.get("status"))
                else:
                    ok, det = verdict(res, cs["expect_clean"])
                    check(f"{qid}{lab} negatif", res["status"] in ("ok", "tidak_berlaku") and ok, {"hasil": {k: res.get(k) for k in ("status", "jumlah", "nominal_rupiah")}, "salah": det})
        except Exception as e:  # noqa: BLE001
            check(f"{qid} skenario", False, "".join(traceback.format_exception(e))[-600:])


# ═════════════════════════════════════════ A. keselamatan ══════════════════════════════════════════════════════════
def safety_tests(db):
    ro = AI.ReadOnlyCollection(db["x"])
    for m in AI.WRITE_METHOD_NAMES + AI.GENERIC_WRITE_NAMES:
        check(f"keselamatan: ReadOnlyCollection tidak punya .{m}", not hasattr(ro, m))
    try:
        ro.foo = 1
        check("keselamatan: ReadOnlyCollection tidak bisa disisipi atribut", False)
    except AttributeError:
        check("keselamatan: ReadOnlyCollection tidak bisa disisipi atribut", True)
    rdb = AI.ReadOnlyDB(db)
    for m in AI.WRITE_METHOD_NAMES:
        check(f"keselamatan: ReadOnlyDB tidak punya .{m}", not hasattr(rdb, m))
    for bad, why in (([{"$out": "x"}], "$out"), ([{"$merge": {"into": "x"}}], "$merge"), ([{"$match": {}}, {"$unionWith": "y"}], "$unionWith"),
                     ([{"$match": {"a": {"$where": "1"}}}], "$where"), ([{"$project": {"email": 1}}], "proyeksi PII"),
                     ([{"$group": {"_id": None, "e": {"$push": "$email"}}}], "push PII"),
                     ([{"$group": {"_id": "$email", "n": {"$sum": 1}}}], "kunci PII tanpa agregat akhir"),
                     ([{"$match": {"a": {"$foo": 1}}}], "operator tak dikenal"), ([{"$collStats": {}}], "$collStats")):
        try:
            AI.check_pipeline(bad)
            check(f"keselamatan: pipeline ditolak ({why})", False)
        except AI.ReadOnlyError:
            check(f"keselamatan: pipeline ditolak ({why})", True)
    AI.check_pipeline([{"$match": {"email": {"$exists": True}}}, {"$group": {"_id": {"$toLower": "$email"}, "n": {"$sum": 1}}}, {"$count": "n"}])
    check("keselamatan: kunci PII boleh bila diakhiri $count", True)
    try:
        rdb.setting("JWT_SECRET", max_time_ms=1000)
        check("keselamatan: kunci setting di luar daftar putih ditolak", False)
    except AI.ReadOnlyError:
        check("keselamatan: kunci setting di luar daftar putih ditolak", True)
    import subprocess
    pyx = sys.executable
    rc = subprocess.run([pyx, str(AUDIT_IMPACT), "--selftest"], capture_output=True, text=True)
    check("CLI: --selftest berhasil (rc 0)", rc.returncode == 0, rc.stderr[-200:])
    rl = subprocess.run([pyx, str(AUDIT_IMPACT), "--list"], capture_output=True, text=True)
    check("CLI: --list mencantumkan semua kueri", rl.returncode == 0 and all(q in rl.stdout for q in AI.QUERIES), rl.stdout[-200:])
    check("keselamatan: pemindai sumber audit_impact.py bersih", AI.selfcheck_source() == [], AI.selfcheck_source())
    tmp = os.path.join(tempfile.mkdtemp(prefix="audit_kueri_ast_"), "jahat.py")
    open(tmp, "w").write("db.users.insert_one({})\ncoll.update({}, {})\nx = {}\nx.update({})\n")
    flagged = AI.selfcheck_source(tmp)
    check("keselamatan: pemindai menandai insert_one & coll.update, tidak menandai dict.update", len(flagged) == 2, flagged)
    # AST murni: tak ada akses atribut DB di luar daftar baca pada modul skrip
    import ast
    src = open(AI.__file__, encoding="utf-8").read()
    attrs = {n.attr for n in ast.walk(ast.parse(src)) if isinstance(n, ast.Attribute)}
    leak = sorted(attrs & set(AI.WRITE_METHOD_NAMES))
    check("keselamatan: tidak ada atribut metode tulis di AST skrip", not leak, leak)


def operator_tests():
    native = probe_native_operators()
    install_shim()
    ops_used = set()
    for _coll, pl in PIPELINES:
        for k in AI._walk(pl):
            if isinstance(k, str) and k.startswith("$") and not k.startswith("$$"):
                ops_used.add(k)
    unknown = sorted(ops_used - MONGO7_DOC_OPS)
    check("operator: semua operator yang dipakai ada di dokumentasi MongoDB 7.0", not unknown, unknown)
    notallowed = sorted(ops_used - AI.ALLOWED_OPS)
    check("operator: semua operator terpakai ada di ALLOWED_OPS skrip", not notallowed, notallowed)
    return native, sorted(ops_used)


# ═════════════════════════════════════════ D. snapshot ═════════════════════════════════════════════════════════════
PLANTED_PII = ["secret.planted@example.com", "Budi Rahasia Planted", "081299990000", "INV/PLANTED/0001", "01.234.567.8-901.000", "9988776655"]


def snapshot_tests(base_db):
    t0 = time.time()
    SPY_LOG.clear()
    rep = AI.collect(SpyDB(base_db), log=None, upload_dir=_UP, fs=True)
    dur = round(time.time() - t0, 1)
    errs = {k: v["catatan"] for k, v in rep["hasil"].items() if v["status"] == "error"}
    check("snapshot: semua kueri selesai tanpa 'error'", not errs, errs)
    check("snapshot: jumlah kueri terdaftar", rep["meta"]["jumlah_kueri"] == len(AI.QUERIES), rep["meta"]["jumlah_kueri"])
    check("snapshot: hanya metode baca dipanggil", set(SPY_LOG) <= ALLOWED_COLL_METHODS | {"list_collection_names", "command:buildInfo"}, dict(SPY_LOG))
    js = json.dumps(rep, ensure_ascii=False)
    check("snapshot: keluaran JSON valid & dapat di-parse", json.loads(js) is not None)
    # --skip-heavy
    rep2 = AI.collect(SpyDB(base_db), skip_heavy=True, log=None, fs=False)
    skipped = [k for k, v in rep2["hasil"].items() if v["status"] == "dilewati"]
    check("snapshot: --skip-heavy melewati kueri berat", set(skipped) == {q for q, v in AI.QUERIES.items() if v.heavy}, skipped)
    # --only dengan ID asal
    rep3 = AI.collect(SpyDB(base_db), only=["A1-05"], log=None, fs=False)
    check("snapshot: --only memetakan ID asal A1-05 → E-06", "E-06" in rep3["hasil"], list(rep3["hasil"]))
    # timeout: maxTimeMS dihormati → simulasikan ExecutionTimeout lewat db yang melempar
    from pymongo.errors import ExecutionTimeout

    class Boom(SpyDB):
        def __getitem__(self, n):
            c = super().__getitem__(n)
            if n == "ar_invoices":
                class B:
                    name = n

                    def __getattr__(s, a):
                        def f(*x, **k):
                            raise ExecutionTimeout("time limit", 50)
                        return f
                return B()
            return c
    rep4 = AI.collect(Boom(base_db), only=["E-06"], log=None, fs=False)
    check("snapshot: ExecutionTimeout → status 'timeout' (tanpa menghentikan run)", rep4["hasil"]["E-06"]["status"] == "timeout", rep4["hasil"]["E-06"])
    # anggaran total habis
    rep5 = AI.collect(SpyDB(base_db), only=["E-06"], time_budget_s=0.0, log=None, fs=False)
    check("snapshot: anggaran waktu habis → timeout, bukan crash", rep5["hasil"]["E-06"]["status"] in ("timeout", "ok"), rep5["hasil"]["E-06"]["status"])
    return rep, dur


def privacy_test(base_db):
    scn = "audit_kueri_scn"
    pii = PLANTED_PII
    groups = [
        ("users", [D(email=pii[0], full_name=pii[1], phone=pii[2], password_hash="$2b$12$planted")]),
        ("employees", [D(full_name=pii[1], phone=pii[2], npwp=pii[4], bank_account_no=pii[5], user_id="u1", status="active"), D(full_name=pii[1], user_id="u1", status="active")]),
        ("ap_ledgers", [D(vendor_id="v1", invoice_no=pii[3], amount=100, gr_id="g1", description=pii[1]), D(vendor_id="v1", invoice_no=pii[3], amount=100, gr_id="g2")]),
        ("ar_invoices", [D(invoice_no=pii[3], customer_name=pii[1], customer_npwp=pii[4], status="written_off", total_amount=10, write_off_je_id=None, tax_amount=5)]),
        ("payment_requests", [D(payee_text=pii[1], wh_type="pph23", wh_rate=0.5, amount=1000, wh_amount=500, wh_coa_id=None, status="paid")]),
        ("audit_log", [D(entity_type="user", after={"password_hash": "$2b$12$planted", "email": pii[0]})]),
        ("customers", [D(name=pii[1], phone=pii[2], email=pii[0])]),
        ("vendors", [D(name=pii[1]), D(name=pii[1].lower())]),
    ]
    db = mk_db(base_db, scn, groups)
    rep = AI.collect(SpyDB(db), log=None, fs=False)
    js = json.dumps(rep, ensure_ascii=False)
    leaked = [p for p in pii + ["$2b$12$planted"] if p.lower() in js.lower()]
    check("privasi: data pribadi tanam (email, nama, telepon, NPWP, rekening, nomor invoice, hash) TIDAK muncul di keluaran", not leaked, leaked)
    ids_ok = all(len(v.get("contoh_id", [])) <= 5 for v in rep["hasil"].values())
    check("privasi: contoh_id ≤ 5 per kueri", ids_ok)
    rep_no = AI.collect(SpyDB(db), examples=False, log=None, fs=False)
    check("privasi: --no-examples menghilangkan contoh_id", not any("contoh_id" in v for v in rep_no["hasil"].values()))
    uuid_re = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")
    check("privasi: contoh_id hanya UUID internal", all(uuid_re.match(i) for v in rep["hasil"].values() for i in v.get("contoh_id", [])))


# ═════════════════════════════════════════ main ════════════════════════════════════════════════════════════════════
async def main():
    t0 = time.time()
    native = probe_native_operators()          # sebelum shim
    install_shim()
    async with App(db_name="audit_kueri", seed="snapshot") as app:
        base_db = app.sync
        try:
            safety_tests(base_db)
            run_cases(base_db)
            rep, dur_snapshot = snapshot_tests(base_db)
            privacy_test(base_db)
            ops_used = set()
            for _c, pl in PIPELINES:
                for k in AI._walk(pl):
                    if isinstance(k, str) and k.startswith("$") and not k.startswith("$$"):
                        ops_used.add(k)
            check("operator: semua operator yang dipakai ada di dokumentasi MongoDB 7.0", ops_used <= MONGO7_DOC_OPS, sorted(ops_used - MONGO7_DOC_OPS))
            check("operator: semua operator terpakai ada di ALLOWED_OPS skrip", ops_used <= AI.ALLOWED_OPS, sorted(ops_used - AI.ALLOWED_OPS))
            unused_allowed = sorted(AI.ALLOWED_OPS - ops_used)
        finally:
            base_db.client.drop_database("audit_kueri_scn")
    # DB audit_kueri di-drop oleh App.__aexit__
    pos = [r for r in RESULTS if r["uji"].endswith("positif")]
    neg = [r for r in RESULTS if r["uji"].endswith("negatif") or "negatif" in r["uji"]]
    queries_tested = {c["qid"] for c in CASES}
    out = {
        "waktu_utc": dt.datetime.now(dt.timezone.utc).isoformat(), "durasi_uji_s": round(time.time() - t0, 1),
        "ringkas": {"total_uji": len(RESULTS), "lulus": sum(1 for r in RESULTS if r["lulus"]), "gagal": sum(1 for r in RESULTS if not r["lulus"]),
                    "skenario_positif": f"{sum(1 for r in pos if r['lulus'])}/{len(pos)}", "skenario_negatif": f"{sum(1 for r in neg if r['lulus'])}/{len(neg)}",
                    "kueri_terdaftar": len(AI.QUERIES), "kueri_punya_skenario": len(queries_tested & set(AI.QUERIES)),
                    "kueri_tanpa_skenario": sorted(set(AI.QUERIES) - queries_tested)},
        "operator_mongomock": {"dukungan_native": native,
                               "shim_uji": ["$type", "$convert(to=double)", "$replaceAll", "$substrCP", "$strLenCP"],
                               "catatan": "mongomock polos tidak mendukung operator bertanda TIDAK didukung; uji memasang shim yang meniru semantik "
                                          "dokumentasi MongoDB 7 (hanya di uji). Sintaks operator diverifikasi terhadap daftar dokumentasi resmi, "
                                          "bukan dengan menjalankannya di mongod.",
                               "operator_dipakai_kueri": sorted(ops_used), "operator_diizinkan_tak_terpakai": unused_allowed},
        "baseline_snapshot": {"durasi_s": dur_snapshot, "ringkas_status": rep["meta"]["status_ringkas"],
                              "per_kueri": {k: {"status": v["status"], "jumlah": v.get("jumlah"), "nominal_rupiah": v.get("nominal_rupiah"), "durasi_s": v["durasi_s"]}
                                            for k, v in rep["hasil"].items()}},
        "uji": RESULTS,
    }
    with open(os.path.join(work("kueri_produksi"), "hasil_uji.json"), "w", encoding="utf-8") as f:
        json.dump(out, f, indent=1, ensure_ascii=False, default=str)
    print(json.dumps(out["ringkas"], indent=1, ensure_ascii=False))
    return 0 if out["ringkas"]["gagal"] == 0 else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
