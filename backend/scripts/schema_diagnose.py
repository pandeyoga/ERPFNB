#!/usr/bin/env python3
"""Diagnosa skema data MongoDB — BACA-SAJA.

Menutup "celah metode" audit `docs/audit/AUDIT_DATA_SCHEMA_2026-12-11.md` §1A (tahap P0): audit hanya memprofil data
demo; skrip ini mengukur database produksi. Isi laporan:

1. per koleksi: jumlah dokumen, ukuran (`collStats`), jumlah index, status di registri koleksi (`core/collections.py`);
2. profil tipe field BSON pada sampel dokumen terbaru (tipe campur, field ganda untuk konsep yang sama);
3. referensi yatim (`outlet_id` → outlets, `created_by` → users, …) pada sampel;
4. pemakaian index (`$indexStats`), index tak pernah dipakai, koleksi besar tanpa index selain `_id`;
5. format timestamp `created_at`/`updated_at` (string ISO vs BSON date);
6. koleksi lama/hantu dari audit beserta jumlah dokumennya.

PRIVASI: laporan hanya berisi NAMA (koleksi, field, index), TIPE dan ANGKA — tidak pernah nilai dokumen (email,
telepon, nama, nominal, id). Satu-satunya nilai yang ditampilkan: id yatim yang berupa penanda sistem (`^system`,
`^seed`). Kunci objek yang tampak seperti data (email, angka, slug, peta dinamis) ditulis sebagai `<key>`.
Pesan galat hanya ditulis sebagai nama kelas + kode.

BACA-SAJA: semua akses DB lewat `ReadOnlyDB` yang hanya punya metode baca; pipeline dengan `$out`/`$merge` ditolak;
tanpa `allowDiskUse`. Setiap query dibatasi `maxTimeMS`, sampel dibatasi jumlah & byte, seluruh run dibatasi waktu.

Pakai — VPS (Docker Compose, dari folder instalasi mis. /opt/fnb-erp):
    sudo docker compose exec -T backend python scripts/schema_diagnose.py > schema-report.md
    sudo docker compose exec -T backend python scripts/schema_diagnose.py --out - > schema-report.json
Lokal (folder backend, venv aktif; koneksi dari backend/.env):
    python scripts/schema_diagnose.py [--sample 500] [--out laporan.json]
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import re
import sys
import time
import uuid
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any, Callable, Iterable, Optional

# `python scripts/schema_diagnose.py` (sys.path[0] = scripts/) dan `python - < schema_diagnose.py` (cwd = backend)
# harus sama-sama bisa mengimpor `core.*`.
_HERE = Path(globals().get("__file__") or "")
if _HERE.suffix == ".py" and _HERE.is_file():
    _BACKEND_DIR = _HERE.resolve().parent.parent
else:  # dari stdin: cwd = folder backend (WORKDIR container) atau root repo
    _BACKEND_DIR = Path.cwd() / "backend" if (Path.cwd() / "backend" / "core").is_dir() else Path.cwd()
if str(_BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(_BACKEND_DIR))

try:  # pymongo membawa paket bson
    from bson import Binary, Decimal128, Int64, ObjectId, Timestamp
except Exception:  # noqa: BLE001 — tipe tetap dikenali sebagai nama kelas
    Binary = Decimal128 = Int64 = ObjectId = Timestamp = ()  # type: ignore[assignment,misc]

TOOL_VERSION = 1
DEFAULT_SAMPLE = 500
MAX_SAMPLE = 5000                      # batas keras --sample
DEFAULT_MAX_TIME_MS = 30_000           # per query
DEFAULT_TIME_BUDGET_S = 900            # seluruh run
SAMPLE_BYTES_BUDGET = 64 * 1024 * 1024  # per koleksi (dari avgObjSize)
MAX_FIELDS_PER_COLL = 400
MAX_DEPTH = 4
ARRAY_CAP = 100                        # elemen array yang diperiksa per array
MAP_KEYS = 50                          # objek bertingkat dengan > 50 kunci dianggap peta dinamis
MAX_DISTINCT_REFS = 5000               # nilai referensi berbeda per relasi
ID_SET_MAX_DOCS = 300_000              # target tanpa index `id`: muat semua id bila ≤ ini
FULL_SCAN_MAX_DOCS = 1_000_000         # hitung tipe timestamp seluruh koleksi bila ≤ ini
LARGE_COLL_DOCS = 1000
IN_CHUNK = 500

COA = "chart_of_accounts"
NUMERIC = frozenset({"int", "long", "double"})


# ── akses DB baca-saja ───────────────────────────────────────────────────────
class ReadOnlyError(RuntimeError):
    pass


_FORBIDDEN_STAGES = frozenset({"$out", "$merge"})
_ALLOWED_COMMANDS = frozenset({"collStats", "dbStats", "buildInfo", "ping"})


def check_pipeline(pipeline: list) -> list:
    """Tolak tahap yang menulis. Dipanggil untuk SETIAP aggregate."""
    for stage in pipeline:
        bad = _FORBIDDEN_STAGES.intersection(stage)
        if bad:
            raise ReadOnlyError(f"tahap tulis ditolak: {sorted(bad)}")
    return pipeline


class ReadOnlyCollection:
    """Pembungkus koleksi yang HANYA punya metode baca (tidak ada insert/update/delete/drop/create_index)."""

    __slots__ = ("_c", "name")

    def __init__(self, coll: Any):
        self._c = coll
        self.name = coll.name

    def find(self, flt: Optional[dict] = None, projection: Optional[dict] = None, *, max_time_ms: int):
        return self._c.find(flt or {}, projection, max_time_ms=max_time_ms)

    def aggregate(self, pipeline: list, *, max_time_ms: int) -> list:
        return list(self._c.aggregate(check_pipeline(pipeline), maxTimeMS=max_time_ms))

    def estimated_document_count(self, *, max_time_ms: int) -> int:
        return int(self._c.estimated_document_count(maxTimeMS=max_time_ms))

    def list_indexes(self) -> list[dict]:
        return [dict(x) for x in self._c.list_indexes()]


class ReadOnlyDB:
    __slots__ = ("_db", "name")

    def __init__(self, db: Any):
        self._db = db
        self.name = db.name

    def __getitem__(self, name: str) -> ReadOnlyCollection:
        return ReadOnlyCollection(self._db[name])

    def collection_names(self) -> list[str]:
        try:
            names = self._db.list_collection_names(filter={"type": "collection"})
        except Exception:  # noqa: BLE001 — mongomock / server lama: tanpa filter (view ikut, jarang ada)
            names = self._db.list_collection_names()
        return sorted(n for n in names if not n.startswith("system."))

    def command(self, name: str, value: Any = 1) -> dict:
        if name not in _ALLOWED_COMMANDS:
            raise ReadOnlyError(f"perintah tidak diizinkan: {name}")
        return self._db.command(name, value)

    def server_version(self) -> Optional[str]:
        try:
            return str(self.command("buildInfo").get("version"))
        except Exception:  # noqa: BLE001
            try:
                return str(self._db.client.server_info().get("version"))
            except Exception:  # noqa: BLE001
                return None


def _err(e: BaseException) -> str:
    """Nama kelas + kode saja — pesan galat MongoDB bisa memuat nilai query."""
    code = getattr(e, "code", None)
    return f"{type(e).__name__}{f' code {code}' if code is not None else ''}"


class _Budget:
    def __init__(self, seconds: float):
        self.start = time.monotonic()
        self.end = self.start + max(1.0, float(seconds))

    def over(self) -> bool:
        return time.monotonic() >= self.end

    def elapsed(self) -> float:
        return round(time.monotonic() - self.start, 1)


# ── registri koleksi (core/collections.py) ───────────────────────────────────
class Registry:
    def __init__(self, *, available: bool, error: Optional[str] = None, entries: Optional[dict] = None,
                 active: Optional[set] = None, is_registered: Optional[Callable[[str], bool]] = None):
        self.available = available
        self.error = error
        self.entries: dict[str, dict] = entries or {}
        self.active: set[str] = set(active or ())
        self._is_registered = is_registered

    @classmethod
    def empty(cls, error: str) -> "Registry":
        return cls(available=False, error=error)

    @classmethod
    def from_module(cls, mod: Any) -> "Registry":
        colls = dict(getattr(mod, "COLLECTIONS", None) or {})
        entries = {}
        for name, c in colls.items():
            entries[str(getattr(c, "name", None) or name)] = {
                "domain": str(getattr(c, "domain", "") or ""),
                "status": str(getattr(c, "status", "") or ""),
                "backup": str(getattr(c, "backup", "") or ""),
            }
        try:
            active = set(mod.active_names())
        except Exception:  # noqa: BLE001
            active = {n for n, e in entries.items() if e["status"] in ("", "active")}
        fn = getattr(mod, "is_registered", None)
        return cls(available=True, entries=entries, active=active, is_registered=fn if callable(fn) else None)

    def is_registered(self, name: str) -> Optional[bool]:
        if not self.available:
            return None
        if self._is_registered is not None:
            try:
                return bool(self._is_registered(name))
            except Exception:  # noqa: BLE001
                pass
        return name in self.entries

    def summary(self) -> dict:
        return {"available": self.available, "error": self.error, "registered": len(self.entries),
                "active": len(self.active),
                "by_status": dict(Counter(e["status"] or "?" for e in self.entries.values()))}


def load_registry() -> Registry:
    try:
        from core import collections as reg  # type: ignore[attr-defined]
    except Exception as e:  # noqa: BLE001 — registri belum ada → laporan tetap jalan
        return Registry.empty(_err(e))
    try:
        return Registry.from_module(reg)
    except Exception as e:  # noqa: BLE001
        return Registry.empty(_err(e))


# ── klasifikasi nama & tipe (tanpa nilai) ────────────────────────────────────
_IDENT = re.compile(r"^[a-z_][A-Za-z0-9_]{0,63}$")
_LONG_DIGITS = re.compile(r"\d{4,}")


def safe_key(k: Any) -> str:
    """Nama field apa adanya bila tampak seperti nama field; selain itu `<key>` (kunci peta bisa berupa data)."""
    if isinstance(k, str) and _IDENT.match(k) and not _LONG_DIGITS.search(k):
        return k
    return "<key>"


def bson_type(v: Any) -> str:
    if v is None:
        return "null"
    if isinstance(v, bool):
        return "bool"
    if Int64 and isinstance(v, Int64):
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
    if ObjectId and isinstance(v, ObjectId):
        return "objectId"
    if Decimal128 and isinstance(v, Decimal128):
        return "decimal"
    if isinstance(v, (bytes, uuid.UUID)) or (Binary and isinstance(v, Binary)):
        return "binData"
    if Timestamp and isinstance(v, Timestamp):
        return "timestamp"
    return type(v).__name__


_ISO_DT = re.compile(r"^\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}")
_DATE_ONLY = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_TZ_SUFFIX = re.compile(r"[+-]\d{2}:?\d{2}$")


def ts_format(s: str) -> str:
    if _ISO_DT.match(s):
        if s.endswith("Z") or s.endswith("+00:00"):
            return "iso_utc"
        return "iso_offset" if _TZ_SUFFIX.search(s) else "iso_naive"
    if _DATE_ONLY.match(s):
        return "date_only"
    return "empty" if not s.strip() else "other"


_UUID = re.compile(r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$")
_OID = re.compile(r"^[0-9a-fA-F]{24}$")
_PHONE = re.compile(r"^\+?[\d\s\-().]{8,}$")
_SLUG = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_\-:.]*$")
_SENTINEL = re.compile(r"^(system|seed)", re.I)
_SENTINEL_SAFE = re.compile(r"^[A-Za-z0-9_\-:.]{1,40}$")


def value_shape(v: str) -> str:
    """Bentuk nilai (bukan nilainya): dipakai untuk menjelaskan referensi yatim."""
    if _UUID.match(v):
        return "uuid"
    if _OID.match(v):
        return "objectid_hex"
    if "@" in v:
        return "email_like"
    if _PHONE.match(v) and sum(ch.isdigit() for ch in v) >= 8:
        return "phone_like"
    if v.isdigit():
        return "numeric"
    if " " in v.strip():
        return "text_with_spaces"
    if _SLUG.match(v):
        return "slug_or_code"
    return "other"


def is_sentinel(v: str) -> bool:
    return bool(_SENTINEL.match(v) and _SENTINEL_SAFE.match(v))


_MONEY = re.compile(r"(^|_)(amount|amt|total|subtotal|price|cost|balance|nominal|paid|debit|credit|dr|cr|tax|ppn|"
                    r"pph|discount|fee|charge|salary|wage|hpp|revenue|payable|receivable|outstanding|budget)s?$"
                    r"|_value$")
_NUMERIC_STR = re.compile(r"^\s*(rp\.?\s*)?[-+]?\d[\d.,\s]*$", re.I)   # "1250000", "1.250.000", "Rp 25.000"
_DATE_LEAF = re.compile(r"(_at|_date|^date)$")


def classify_types(path: str, types: dict, numeric_strings: int = 0) -> Optional[str]:
    """Jenis masalah tipe sebuah field, atau None bila wajar (int/double campur = wajar; null = opsional).
    `numeric_strings` = jumlah nilai string berbentuk angka pada field nominal (dihitung, nilainya tidak disimpan)."""
    leaf = path.rsplit(".", 1)[-1].replace("[]", "")
    t = {k for k, n in types.items() if n and k != "null"}
    if len(t) <= 1:
        if t == {"string"} and numeric_strings and _MONEY.search(leaf):
            return "money_as_string"
        return None
    if t <= NUMERIC:
        return None
    if _DATE_LEAF.search(leaf) and {"string", "date"} <= t:
        return "date_string_vs_bson_date"
    if _MONEY.search(leaf) and "string" in t and t & (NUMERIC | {"decimal"}):
        return "money_string_vs_number"
    if t <= NUMERIC | {"decimal"}:
        return "decimal_vs_double"
    return "mixed"


# Field yang memang menampung tipe apa saja (nilai pengaturan) — tidak ditandai, tetap ada di profil JSON.
POLYMORPHIC_PREFIXES = {"system_settings": ("value",), "system_configs": ("value",), "audit_log": ("before", "after")}

_KIND_ORDER = {"date_string_vs_bson_date": 0, "money_string_vs_number": 1, "mixed": 2, "decimal_vs_double": 3,
               "money_as_string": 4}

# Pasangan nama untuk konsep yang sama (audit §3 "Penanda aktif" & "Field ganda").
DUPLICATE_PAIRS = [
    ("active", "is_active"), ("active", "enabled"), ("is_active", "enabled"),
    ("acquisition_value", "purchase_cost"), ("acquisition_date", "purchase_date"),
    ("depreciation_method", "dep_method"), ("accumulated_depreciation", "accumulated_dep"),
    ("asset_number", "asset_code"),
]

# ── peta relasi (audit §2/§7, refcheck data demo) ────────────────────────────
USER_REF_FIELDS = frozenset({
    "created_by", "updated_by", "posted_by", "submitted_by", "validated_by", "approved_by", "rejected_by",
    "acknowledged_by", "resolved_by", "decided_by", "calculated_by", "received_by", "requested_by",
    "last_updated_by", "set_by", "uploaded_by", "deleted_by", "voided_by", "cancelled_by", "closed_by",
    "reviewed_by", "requester_user_id", "user_id",
})
REF_FIELDS = {
    "outlet_id": "outlets", "default_outlet_id": "outlets", "from_outlet_id": "outlets", "to_outlet_id": "outlets",
    "brand_id": "brands", "group_id": "groups", "region_id": "regions",
    "vendor_id": "vendors", "item_id": "items", "category_id": "categories", "employee_id": "employees",
    "po_id": "purchase_orders", "gr_id": "goods_receipts", "pr_id": "purchase_requests",
    "related_pr_id": "purchase_requests",
    "coa_id": COA, "gl_account_id": COA, "linked_coa_id": COA, "gl_account_payable_id": COA,
    "gl_account_receivable_id": COA, "from_gl_account_id": COA, "to_gl_account_id": COA,
    "bank_account_id": "bank_accounts", "from_account_id": "bank_accounts", "to_account_id": "bank_accounts",
    "cash_account_id": "cash_accounts", "je_id": "journal_entries", "journal_entry_id": "journal_entries",
    "reward_id": "rewards", "payment_method_id": "payment_methods", "payment_request_id": "payment_requests",
    "asset_id": "fixed_assets", "recipe_id": "recipes", "role_id": "roles",
}
ARRAY_REF_FIELDS = {
    "role_ids": "roles", "outlet_ids": "outlets", "brand_ids": "brands", "converted_to_po_ids": "purchase_orders",
    "movement_in_ids": "inventory_movements", "movement_out_ids": "inventory_movements",
}
COLL_REF_OVERRIDES = {
    ("cash_vouchers", "account_id"): "bank_accounts",
    ("chart_of_accounts", "parent_id"): COA,
    ("budget_increase_requests", "budget_id"): "outlet_budgets",
}
REF_WILDCARDS = frozenset({"*", "all", "ALL"})
# Koleksi "kembaran" yang dicek untuk id yatim (audit §3 created_by = id karyawan; D1/D3/D4 master ganda).
ALT_TARGETS = {
    "users": ("employees",), "employees": ("users",), "brands": ("public_brands",), "public_brands": ("brands",),
    "outlets": ("public_outlets",), "customers": ("ar_customers",), "ar_customers": ("customers",),
    "bank_accounts": ("cash_accounts", COA), "cash_accounts": ("bank_accounts",),
}


def _is_public_coll(coll: str) -> bool:
    return coll.startswith(("public_", "brand_menu_")) or coll == "brand_instagram_posts"


def ref_target(coll: str, key: str) -> Optional[str]:
    """Koleksi target untuk field `key` di koleksi `coll` (dicocokkan lewat field `id` target), atau None."""
    hit = COLL_REF_OVERRIDES.get((coll, key))
    if hit:
        return hit
    if key in USER_REF_FIELDS:
        return "users"
    if key == "customer_id":
        return "ar_customers" if coll.startswith("ar_") or coll == "credit_notes" else "customers"
    if key == "invoice_id":
        return "ar_invoices" if coll.startswith("ar_") or coll == "credit_notes" else None
    if key == "brand_id" and _is_public_coll(coll):
        return "public_brands"                       # e-menu/website memakai public_brands (audit D1)
    if key == "menu_item_id":
        return None if _is_public_coll(coll) else "menu_items"
    return REF_FIELDS.get(key)


# Koleksi lama / hantu (audit Lampiran A, B2, B9, R3).
LEGACY = {
    "kdo_bdo_orders": "B2: order asli di purchase_requests (source=KDO/BDO/FDO); hanya diisi seed",
    "approval_steps": "B4: hantu — persetujuan tersimpan di approval_chain tiap dokumen",
    "foc_logs": "B9: hantu — modul FOC menulis foc_entries",
    "incentives": "B8: hantu — data di incentive_runs",
    "jobs": "B7: hantu — lowongan di job_listings",
    "item_price_history": "hantu (R3 patch index)", "vendor_scorecards": "hantu", "forecast_snapshots": "hantu",
    "report_templates": "hantu", "ai_categorize_history": "hantu", "journal_lines": "hantu (baris di journal_entries)",
    "ap_invoices": "hantu (R3 patch index)", "loyalty_users": "hantu (D4)", "company_profile": "hantu",
    "cms_pages": "hantu", "cms_articles": "hantu", "cms_careers": "hantu", "petty_cash": "hantu",
    "stock_transfers": "hantu (transfers)",
    "payments": "nama fiktif Data Management", "rfq_sessions": "nama fiktif Data Management",
    "stock_balances": "nama fiktif Data Management", "stock_movements": "nama fiktif Data Management",
    "stock_adjustments": "nama fiktif Data Management", "periods": "nama fiktif Data Management",
    "payroll_runs": "nama fiktif Data Management", "service_charge_runs": "nama fiktif Data Management",
    "cms_media": "nama fiktif Data Management",
    "audit_logs": "R3 patch index (yang dipakai: audit_log)",
    "reward_redemptions": "R3 patch index (yang dipakai: redemptions)",
}


# ── profil sampel ────────────────────────────────────────────────────────────
class _RefStat:
    __slots__ = ("target", "refs", "values", "empty", "bad_type", "wildcard", "unchecked")

    def __init__(self, target: str):
        self.target = target
        self.refs = 0
        self.values: Counter = Counter()   # hanya di memori, TIDAK PERNAH masuk laporan
        self.empty = 0
        self.bad_type = 0
        self.wildcard = 0
        self.unchecked = 0


class _Profile:
    def __init__(self, coll: str):
        self.coll = coll
        self.sampled = 0
        self.truncated = False
        self.error: Optional[str] = None
        self.types: dict[str, Counter] = {}
        self.present: Counter = Counter()           # field level atas → jumlah dokumen
        self.refs: dict[tuple[str, str], _RefStat] = {}
        self.ts_formats: dict[str, Counter] = {"created_at": Counter(), "updated_at": Counter()}
        self.pair_both: Counter = Counter()
        self.numeric_strings: Counter = Counter()   # path → nilai string berbentuk angka di field nominal

    def _add(self, path: str, t: str) -> None:
        c = self.types.get(path)
        if c is None:
            if len(self.types) >= MAX_FIELDS_PER_COLL:
                self.truncated = True
                return
            c = self.types[path] = Counter()
        c[t] += 1

    def _ref(self, path: str, target: str, v: Any) -> None:
        st = self.refs.get((path, target))
        if st is None:
            st = self.refs[(path, target)] = _RefStat(target)
        st.refs += 1
        if isinstance(v, str):
            if not v.strip():
                st.empty += 1
            elif v in REF_WILDCARDS:
                st.wildcard += 1
            elif v in st.values or len(st.values) < MAX_DISTINCT_REFS:
                st.values[v] += 1
            else:
                st.unchecked += 1
        else:
            st.bad_type += 1

    def add_doc(self, doc: dict) -> None:
        self.sampled += 1
        for k in doc:
            self.present[safe_key(k)] += 1
        for a, b in DUPLICATE_PAIRS:
            if a in doc and b in doc:
                self.pair_both[(a, b)] += 1
        for f in ("created_at", "updated_at"):
            v = doc.get(f)
            if isinstance(v, str):
                self.ts_formats[f][ts_format(v)] += 1
        self._walk(doc, "", 0)

    def _walk(self, d: dict, prefix: str, depth: int) -> None:
        is_map = depth > 0 and len(d) > MAP_KEYS
        for k, v in d.items():
            sk = "<key>" if is_map else safe_key(k)
            path = prefix + sk
            self._add(path, bson_type(v))
            if isinstance(v, str) and _MONEY.search(sk) and _NUMERIC_STR.match(v):
                self.numeric_strings[path] += 1
            if sk == k and v is not None:
                if isinstance(v, list):
                    tgt = ARRAY_REF_FIELDS.get(k)
                    if tgt:
                        for x in v[:ARRAY_CAP]:
                            self._ref(path, tgt, x)
                else:
                    tgt = ref_target(self.coll, k)
                    if tgt:
                        self._ref(path, tgt, v)
            if depth >= MAX_DEPTH:
                continue
            if isinstance(v, dict):
                self._walk(v, path + ".", depth + 1)
            elif isinstance(v, list):
                for x in v[:ARRAY_CAP]:
                    self._add(path + "[]", bson_type(x))
                    if isinstance(x, dict):
                        self._walk(x, path + "[].", depth + 1)


def _sample_profile(c: ReadOnlyCollection, n: int, max_time_ms: int) -> _Profile:
    p = _Profile(c.name)
    if n <= 0:
        return p
    try:
        cur = c.find({}, None, max_time_ms=max_time_ms).sort("_id", -1).limit(n).batch_size(min(100, n))
        for doc in cur:
            p.add_doc(doc)
    except Exception as e:  # noqa: BLE001 — sampel parsial tetap dilaporkan
        p.error = _err(e)
    return p


# ── statistik koleksi & index ────────────────────────────────────────────────
def _coll_stats(rdb: ReadOnlyDB, name: str, max_time_ms: int) -> tuple[dict, Optional[str]]:
    keys = ("size", "storageSize", "totalIndexSize", "avgObjSize", "nindexes")
    try:
        rows = rdb[name].aggregate([{"$collStats": {"storageStats": {}}}], max_time_ms=max_time_ms)
        ss: dict = {}
        for r in rows:                                    # sharded: satu baris per shard → dijumlahkan
            for k, v in (r.get("storageStats") or {}).items():
                if k in keys and isinstance(v, (int, float)):
                    ss[k] = ss.get(k, 0) + v
        if ss:
            return ss, None
    except Exception:  # noqa: BLE001 — coba perintah lama
        pass
    try:
        r = rdb.command("collStats", name)
        return {k: r.get(k) for k in keys if isinstance(r.get(k), (int, float))}, None
    except Exception as e:  # noqa: BLE001
        return {}, _err(e)


def _index_field(f: Any) -> str:
    f = str(f)
    if f.startswith(("_fts", "$**")):
        return f
    return ".".join(safe_key(seg) for seg in f.split("."))


def _indexes(c: ReadOnlyCollection, max_time_ms: int) -> tuple[list[dict], bool, Optional[str]]:
    out: list[dict] = []
    try:
        specs = c.list_indexes()
    except Exception as e:  # noqa: BLE001
        return [], False, _err(e)
    for s in specs:
        out.append({
            "name": str(s.get("name")),
            "keys": [[_index_field(f), d if isinstance(d, (int, float, str)) else str(d)]
                     for f, d in dict(s.get("key") or {}).items()],
            "unique": bool(s.get("unique")),
            "ttl_seconds": s.get("expireAfterSeconds"),
            "partial": "partialFilterExpression" in s,
            "sparse": bool(s.get("sparse")),
            "ops": None,
            "since": None,
        })
    try:
        stats = c.aggregate([{"$indexStats": {}}], max_time_ms=max_time_ms)
    except Exception as e:  # noqa: BLE001 — mongomock / tanpa hak indexStats
        return out, False, _err(e)
    by_name = {i["name"]: i for i in out}
    for r in stats:
        i = by_name.get(str(r.get("name")))
        if i is None:
            continue
        acc = r.get("accesses") or {}
        i["ops"] = int(acc.get("ops") or 0)
        since = acc.get("since")
        i["since"] = since.strftime("%Y-%m-%dT%H:%MZ") if isinstance(since, dt.datetime) else None
    return out, True, None


def _id_index(indexes: list[dict]) -> bool:
    return any(i["keys"] and i["keys"][0][0] == "id" for i in indexes)


# ── referensi yatim ──────────────────────────────────────────────────────────
def _resolve_ids(c: ReadOnlyCollection, values: set[str], *, indexed: bool, count: Optional[int],
                 max_time_ms: int) -> tuple[Optional[dict[str, bool]], Optional[str]]:
    """{id: soft_deleted} untuk id yang ADA di target, atau (None, alasan) bila tidak bisa dicek."""
    found: dict[str, bool] = {}
    proj = {"_id": 0, "id": 1, "deleted_at": 1}
    vals = sorted(values)
    try:
        if not indexed and (count or 0) <= ID_SET_MAX_DOCS and len(vals) > IN_CHUNK:
            for d in c.find({"id": {"$exists": True}}, proj, max_time_ms=max_time_ms).batch_size(1000):
                v = d.get("id")
                if isinstance(v, str) and v in values:
                    found[v] = d.get("deleted_at") not in (None, "")
            return found, None
        if not indexed and len(vals) > 4 * IN_CHUNK:
            return None, "target besar tanpa index id"
        for i in range(0, len(vals), IN_CHUNK):
            for d in c.find({"id": {"$in": vals[i:i + IN_CHUNK]}}, proj, max_time_ms=max_time_ms):
                v = d.get("id")
                if isinstance(v, str):
                    found[v] = d.get("deleted_at") not in (None, "")
        return found, None
    except Exception as e:  # noqa: BLE001
        return None, _err(e)


def _resolve_many(rdb: ReadOnlyDB, wanted: dict[str, set[str]], colls: dict[str, dict], budget: _Budget,
                  max_time_ms: int) -> dict[str, tuple[Optional[dict[str, bool]], Optional[str]]]:
    out: dict[str, tuple[Optional[dict[str, bool]], Optional[str]]] = {}
    for target, vals in sorted(wanted.items()):
        if target not in colls or not vals:
            out[target] = ({}, None)                          # target tidak ada → semua yatim
        elif budget.over():
            out[target] = (None, "anggaran waktu habis")
        else:
            info = colls[target]
            out[target] = _resolve_ids(rdb[target], vals, indexed=_id_index(info.get("indexes") or []),
                                       count=info.get("count"), max_time_ms=max_time_ms)
    return out


def _check_refs(rdb: ReadOnlyDB, profiles: dict[str, _Profile], colls: dict[str, dict], budget: _Budget,
                max_time_ms: int) -> list[dict]:
    wanted: dict[str, set[str]] = defaultdict(set)
    for p in profiles.values():
        for st in p.refs.values():
            wanted[st.target].update(st.values)
    resolved = _resolve_many(rdb, wanted, colls, budget, max_time_ms)

    rows: list[dict] = []
    orphan_vals: list[Counter] = []          # sejajar dengan rows; hanya di memori
    for coll, p in sorted(profiles.items()):
        for (path, target), st in sorted(p.refs.items()):
            found, why = resolved.get(target, ({}, None))
            row: dict[str, Any] = {
                "collection": coll, "field": path, "target": target, "target_exists": target in colls,
                "refs": st.refs, "distinct": len(st.values), "empty": st.empty, "non_string": st.bad_type,
                "wildcard": st.wildcard, "unchecked": st.unchecked,
                "orphans": None, "orphan_distinct": None, "soft_deleted_target": None,
                "orphan_shapes": {}, "sentinels": {}, "orphans_found_in": {}, "note": why,
            }
            orphans: Counter = Counter()
            if found is not None:
                orphans = Counter({v: n for v, n in st.values.items() if v not in found})
                row["orphans"] = sum(orphans.values())
                row["orphan_distinct"] = len(orphans)
                row["soft_deleted_target"] = sum(n for v, n in st.values.items() if found.get(v))
                shapes: Counter = Counter()
                sentinels: Counter = Counter()
                for v, n in orphans.items():
                    shapes[value_shape(v)] += n
                    if is_sentinel(v):
                        sentinels[v] += n                     # satu-satunya nilai yang boleh tampil
                row["orphan_shapes"] = dict(shapes.most_common())
                row["sentinels"] = dict(sentinels.most_common(5))
            rows.append(row)
            orphan_vals.append(orphans)

    # Petunjuk: id yatim yang ternyata ada di koleksi "kembaran" (mis. created_by berisi id karyawan).
    alt_wanted: dict[str, set[str]] = defaultdict(set)
    for row, orphans in zip(rows, orphan_vals):
        for alt in ALT_TARGETS.get(row["target"], ()):
            alt_wanted[alt].update(v for v in orphans if not is_sentinel(v))
    alt_resolved = _resolve_many(rdb, {k: v for k, v in alt_wanted.items() if k in colls}, colls, budget,
                                 max_time_ms)
    for row, orphans in zip(rows, orphan_vals):
        for alt in ALT_TARGETS.get(row["target"], ()):
            found, _ = alt_resolved.get(alt, (None, None))
            if found:
                n = sum(c for v, c in orphans.items() if v in found)
                if n:
                    row["orphans_found_in"][alt] = n
    return rows


# ── timestamp ────────────────────────────────────────────────────────────────
def _ts_full(c: ReadOnlyCollection, max_time_ms: int) -> tuple[Optional[dict], Optional[str]]:
    pipe = [{"$project": {"_id": 0, "c": {"$type": "$created_at"}, "u": {"$type": "$updated_at"}}},
            {"$group": {"_id": {"c": "$c", "u": "$u"}, "n": {"$sum": 1}}}]
    try:
        rows = c.aggregate(pipe, max_time_ms=max_time_ms)
    except Exception as e:  # noqa: BLE001
        return None, _err(e)
    out = {"created_at": Counter(), "updated_at": Counter()}
    for r in rows:
        key = r.get("_id") or {}
        n = int(r.get("n") or 0)
        out["created_at"][str(key.get("c") or "missing")] += n
        out["updated_at"][str(key.get("u") or "missing")] += n
    return {k: dict(v) for k, v in out.items()}, None


def _ts_from_sample(p: _Profile) -> dict:
    out = {}
    for f in ("created_at", "updated_at"):
        c = Counter(p.types.get(f) or {})
        missing = p.sampled - sum(c.values())
        if missing > 0:
            c["missing"] += missing
        out[f] = dict(c)
    return out


# ── pengumpulan laporan ──────────────────────────────────────────────────────
KEY_FIELDS = ("id", "doc_no", "code")  # kunci identitas yang dijaga index unik (core/db.py) — dicek kembarnya


def _dup_keys(c: ReadOnlyCollection, field: str, max_time_ms: int) -> tuple[Optional[dict], Optional[str]]:
    """Jumlah kelompok & dokumen ber-`field` (string) kembar — HANYA angka, tanpa nilai kuncinya."""
    pipe = [{"$match": {field: {"$type": "string"}}},
            {"$group": {"_id": f"${field}", "n": {"$sum": 1}}},
            {"$match": {"n": {"$gt": 1}}},
            {"$group": {"_id": None, "groups": {"$sum": 1}, "docs": {"$sum": "$n"}}}]
    try:
        rows = c.aggregate(pipe, max_time_ms=max_time_ms)
    except Exception as e:  # noqa: BLE001
        return None, _err(e)
    r = rows[0] if rows else {}
    return {"groups": int(r.get("groups") or 0), "docs": int(r.get("docs") or 0)}, None


def collect(db: Any, *, sample: int = DEFAULT_SAMPLE, registry: Optional[Registry] = None,
            max_time_ms: int = DEFAULT_MAX_TIME_MS, time_budget_s: float = DEFAULT_TIME_BUDGET_S,
            full_scan: bool = True, only: Optional[Iterable[str]] = None,
            large_threshold: int = LARGE_COLL_DOCS) -> dict:
    """Kumpulkan data laporan (dict JSON-able: hanya nama, tipe, angka). `db` = Database pymongo/mongomock."""
    rdb = db if isinstance(db, ReadOnlyDB) else ReadOnlyDB(db)
    reg = registry if registry is not None else load_registry()
    sample = max(0, min(int(sample), MAX_SAMPLE))
    budget = _Budget(time_budget_s)
    notes: list[str] = []
    errors: Counter = Counter()

    names = rdb.collection_names()
    if only:
        keep = set(only)
        names = [n for n in names if n in keep]

    # 1. koleksi, ukuran, index
    colls: dict[str, dict] = {}
    idx_stats_ok = False
    for name in names:
        c = rdb[name]
        info: dict[str, Any] = {"count": None, "storage_bytes": None, "size_bytes": None, "index_bytes": None,
                                "avg_obj_bytes": None, "n_indexes": None, "registry": None, "registered": None}
        try:
            info["count"] = c.estimated_document_count(max_time_ms=max_time_ms)
        except Exception as e:  # noqa: BLE001
            errors[f"count: {_err(e)}"] += 1
        st, e = _coll_stats(rdb, name, max_time_ms)
        if e:
            errors[f"collStats: {e}"] += 1
        info["storage_bytes"] = st.get("storageSize")
        info["size_bytes"] = st.get("size")
        info["index_bytes"] = st.get("totalIndexSize")
        info["avg_obj_bytes"] = st.get("avgObjSize")
        idx, ok, e = _indexes(c, max_time_ms)
        idx_stats_ok = idx_stats_ok or ok
        if e:
            errors[f"indexStats: {e}"] += 1
        info["indexes"] = idx
        info["n_indexes"] = len(idx) if idx else st.get("nindexes")
        info["registered"] = reg.is_registered(name)
        info["registry"] = reg.entries.get(name)
        colls[name] = info

    # 2. profil sampel
    profiles: dict[str, _Profile] = {}
    skipped: list[str] = []
    for name in names:
        if budget.over():
            skipped.append(name)
            continue
        info = colls[name]
        n = sample
        avg = info.get("avg_obj_bytes")
        if n and avg and avg * n > SAMPLE_BYTES_BUDGET:
            n = max(10, int(SAMPLE_BYTES_BUDGET // avg))
        if info.get("count") == 0:
            n = 0
        p = _sample_profile(rdb[name], n, max_time_ms)
        if p.error:
            errors[f"sample: {p.error}"] += 1
        profiles[name] = p
    if skipped:
        notes.append(f"anggaran waktu habis: {len(skipped)} koleksi tidak diprofil")

    fields = {}
    mixed: list[dict] = []
    dup_pairs: list[dict] = []
    for name, p in profiles.items():
        fields[name] = {"sampled": p.sampled, "truncated": p.truncated, "error": p.error,
                        "fields": {path: dict(c) for path, c in sorted(p.types.items())},
                        "numeric_like_strings": dict(p.numeric_strings)}
        skip = POLYMORPHIC_PREFIXES.get(name, ())
        for path, c in p.types.items():
            if skip and path.split(".", 1)[0].replace("[]", "") in skip:
                continue
            if path.rsplit(".", 1)[-1].startswith("<key>"):        # nilai peta dinamis: tipe beragam wajar
                continue
            kind = classify_types(path, c, p.numeric_strings.get(path, 0))
            if kind:
                mixed.append({"collection": name, "field": path, "kind": kind, "types": dict(c.most_common()),
                              "numeric_like_strings": p.numeric_strings.get(path, 0)})
        for a, b in DUPLICATE_PAIRS:
            if p.present.get(a) and p.present.get(b):
                both = p.pair_both[(a, b)]
                dup_pairs.append({"collection": name, "a": a, "b": b, "only_a": p.present[a] - both,
                                  "only_b": p.present[b] - both, "both": both, "sampled": p.sampled})
    mixed.sort(key=lambda r: (_KIND_ORDER.get(r["kind"], 9), r["collection"], r["field"]))

    # 3. referensi yatim
    relations = _check_refs(rdb, profiles, colls, budget, max_time_ms)

    # 4. index
    never_used, no_index_large, absent_field = [], [], []
    since_all = sorted({i["since"] for c in colls.values() for i in c["indexes"] if i.get("since")})
    for name, info in colls.items():
        idx = info["indexes"]
        if (info.get("count") or 0) >= large_threshold and len(idx) <= 1:
            no_index_large.append({"collection": name, "count": info["count"]})
        p = profiles.get(name)
        present_paths = {k.replace("[]", "") for k in (p.types if p else {})}
        for i in idx:
            if i["name"] == "_id_":
                continue
            if i["ops"] == 0:
                never_used.append({"collection": name, "index": i["name"], "keys": i["keys"],
                                   "keep_reason": "unique" if i["unique"] else ("ttl" if i["ttl_seconds"] is not None
                                                                                else None)})
            first = i["keys"][0][0] if i["keys"] else ""
            if p and p.sampled and first and not first.startswith(("_fts", "$**", "<")) and first not in present_paths:
                absent_field.append({"collection": name, "index": i["name"], "field": first, "sampled": p.sampled})

    # 5. timestamp
    timestamps: dict[str, dict] = {}
    for name, p in profiles.items():
        if not (p.types.get("created_at") or p.types.get("updated_at")):
            continue
        row: dict[str, Any] = {"source": "sample", "sampled": p.sampled,
                               "string_formats": {f: dict(c) for f, c in p.ts_formats.items() if c}}
        cnt = colls[name].get("count") or 0
        full = None
        if full_scan and cnt <= FULL_SCAN_MAX_DOCS and not budget.over():
            full, e = _ts_full(rdb[name], max_time_ms)
            if e:
                errors[f"timestamp $type: {e}"] += 1
        if full is not None:
            row.update(full)
            row["source"] = "full"
        else:
            row.update(_ts_from_sample(p))
        timestamps[name] = row

    # 5b. kunci kembar (id / doc_no / code) — menghalangi index unik di core/db.py & membuat find_one ambigu
    duplicate_keys: dict[str, dict] = {}
    for name, p in profiles.items():
        cnt = colls[name].get("count") or 0
        if not full_scan or cnt > FULL_SCAN_MAX_DOCS or budget.over():
            continue
        for f in KEY_FIELDS:
            if not p.types.get(f):
                continue
            d, e = _dup_keys(rdb[name], f, max_time_ms)
            if e:
                errors[f"kunci kembar: {e}"] += 1
            elif d and d["groups"]:
                duplicate_keys.setdefault(name, {})[f] = d

    # 6. legacy
    legacy_names = dict(LEGACY)
    for n, e in reg.entries.items():
        if e.get("status") == "deprecated":
            legacy_names.setdefault(n, "registri: deprecated")
    legacy = [{"name": n, "exists": n in colls, "count": (colls.get(n) or {}).get("count"), "note": note}
              for n, note in sorted(legacy_names.items())]

    registry_check: dict[str, Any] = {"available": reg.available}
    if reg.available:
        registry_check["unregistered_in_db"] = [n for n in names if colls[n]["registered"] is False]
        registry_check["registered_missing_in_db"] = sorted(n for n in reg.entries if n not in colls
                                                            and (not only or n in set(only)))
        registry_check["active_missing_in_db"] = sorted(n for n in reg.active if n not in colls
                                                        and (not only or n in set(only)))
    totals = {"collections": len(names), "empty": sum(1 for c in colls.values() if c.get("count") == 0),
              "documents": sum(c.get("count") or 0 for c in colls.values()),
              "storage_bytes": sum(c.get("storage_bytes") or 0 for c in colls.values()) or None,
              "index_bytes": sum(c.get("index_bytes") or 0 for c in colls.values()) or None}
    try:
        ds = rdb.command("dbStats")
        totals.update({"db_storage_bytes": ds.get("storageSize"), "db_index_bytes": ds.get("indexSize")})
    except Exception:  # noqa: BLE001
        pass
    if not idx_stats_ok and names:
        notes.append("$indexStats tidak didukung server/izin ini — pemakaian index n/a")

    return {
        "meta": {
            "tool": "schema_diagnose", "version": TOOL_VERSION,
            "generated_at": dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "db_name": rdb.name, "server_version": rdb.server_version(), "sample": sample,
            "max_time_ms": max_time_ms, "time_budget_s": time_budget_s, "elapsed_s": budget.elapsed(),
            "registry": reg.summary(), "index_stats_available": idx_stats_ok,
            "index_stats_since": [since_all[0], since_all[-1]] if since_all else None,
            "notes": notes, "errors": dict(errors),
        },
        "totals": totals,
        "collections": {n: {k: v for k, v in c.items() if k != "indexes"} for n, c in colls.items()},
        "registry_check": registry_check,
        "fields": fields,
        "flags": {"mixed_types": mixed, "duplicate_concepts": dup_pairs},
        "orphans": relations,
        "indexes": {n: c["indexes"] for n, c in colls.items()},
        "index_findings": {"never_used": never_used, "no_index_large": no_index_large,
                           "index_on_absent_field": absent_field},
        "timestamps": timestamps,
        "duplicate_keys": duplicate_keys,
        "legacy": legacy,
    }


# ── markdown ─────────────────────────────────────────────────────────────────
def _n(v: Any) -> str:
    if v is None:
        return "n/a"
    if isinstance(v, (int, float)):
        return f"{int(v):,}".replace(",", ".")
    return str(v)


def _bytes(v: Any) -> str:
    if not isinstance(v, (int, float)):
        return "n/a"
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if v < 1024 or unit == "TB":
            return f"{v:.0f} {unit}" if unit == "B" else f"{v:.1f} {unit}"
        v /= 1024
    return "n/a"


def _types(d: dict) -> str:
    return ", ".join(f"{k} {_n(v)}" for k, v in sorted(d.items(), key=lambda kv: -kv[1]))


def _md_escape(s: str) -> str:
    return s.replace("|", "\\|")


def render_markdown(r: dict) -> str:
    m, t = r["meta"], r["totals"]
    reg = m["registry"]
    L: list[str] = []
    a = L.append
    a("# Diagnosa skema data (baca-saja)")
    a("")
    a(f"- Database `{m['db_name']}` · MongoDB {m['server_version'] or 'n/a'} · {m['generated_at']} · "
      f"{m['elapsed_s']} dtk")
    a(f"- Sampel: {m['sample']} dokumen terbaru per koleksi (urut `_id`) · maxTimeMS {m['max_time_ms']}")
    if reg["available"]:
        a(f"- Registri koleksi `core/collections.py`: {reg['registered']} terdaftar ({_types(reg['by_status'])})")
    else:
        a(f"- Registri koleksi `core/collections.py`: **tidak tersedia** ({reg['error']}) — cek registri dilewati")
    a("- Isi laporan hanya nama, tipe dan angka; tanpa isi dokumen.")
    for note in m["notes"]:
        a(f"- Catatan: {note}")
    if m["errors"]:
        a(f"- Galat (n/a): {_types(m['errors'])}")
    a("")

    mixed = r["flags"]["mixed_types"]
    dups = r["flags"]["duplicate_concepts"]
    rel = r["orphans"]
    broken = [x for x in rel if x["orphans"]]
    unknown = [x for x in rel if x["orphans"] is None]
    nf = r["index_findings"]
    rc = r["registry_check"]
    legacy_data = [x for x in r["legacy"] if x["exists"] and x["count"]]
    a("## Ringkasan")
    a("")
    a("| Cek | Hasil |")
    a("|---|---|")
    a(f"| Koleksi | {_n(t['collections'])} ({_n(t['empty'])} kosong) · {_n(t['documents'])} dokumen · "
      f"storage {_bytes(t.get('storage_bytes'))} · index {_bytes(t.get('index_bytes'))} |")
    if rc["available"]:
        a(f"| Tidak terdaftar di registri / terdaftar tapi tidak ada | {len(rc['unregistered_in_db'])} / "
          f"{len(rc['registered_missing_in_db'])} |")
    else:
        a("| Registri koleksi | n/a |")
    kinds = Counter(x["kind"] for x in mixed)
    a(f"| Field bermasalah tipe | {len(mixed)}{f' ({_types(dict(kinds))})' if kinds else ''} |")
    a(f"| Pasangan field ganda | {len(dups)} |")
    a(f"| Relasi dengan referensi yatim | {len(broken)} dari {len(rel)} relasi "
      f"({_n(sum(x['orphans'] for x in broken))} referensi){f'; {len(unknown)} n/a' if unknown else ''} |")
    if m["index_stats_available"]:
        cand = [x for x in nf["never_used"] if not x["keep_reason"]]
        a(f"| Index tidak pernah dipakai | {len(nf['never_used'])} ({len(cand)} kandidat hapus) |")
    else:
        a("| Index tidak pernah dipakai | n/a |")
    a(f"| Koleksi ≥ {LARGE_COLL_DOCS} dokumen tanpa index selain `_id` | {len(nf['no_index_large'])} |")
    a(f"| Index pada field yang tidak ada di sampel | {len(nf['index_on_absent_field'])} |")
    ts_mixed = [n for n, x in r["timestamps"].items() if _ts_is_mixed(x)]
    a(f"| Koleksi dengan timestamp campur / BSON date | {len(ts_mixed)} / "
      f"{sum(1 for x in r['timestamps'].values() if _ts_has(x, 'date'))} |")
    a(f"| Koleksi lama/hantu berisi data | {len(legacy_data)} |")
    a("")

    # 1
    a("## 1. Koleksi")
    a("")
    a("| Koleksi | Docs | Storage | Index | Registri |")
    a("|---|---:|---:|---:|---|")
    for name, c in sorted(r["collections"].items()):
        if c["registered"] is None:
            regc = "?"
        elif c["registered"]:
            e = c.get("registry") or {}
            regc = "/".join(x for x in (e.get("domain"), e.get("status")) if x) or "terdaftar"
        else:
            regc = "**TIDAK TERDAFTAR**"
        a(f"| `{name}` | {_n(c['count'])} | {_bytes(c['storage_bytes'])} | {_n(c['n_indexes'])} | {regc} |")
    a("")
    if rc["available"]:
        a(f"- Ada di DB, tidak di registri ({len(rc['unregistered_in_db'])}): "
          f"{', '.join(f'`{x}`' for x in rc['unregistered_in_db']) or '—'}")
        a(f"- Aktif di registri, belum ada di DB ({len(rc['active_missing_in_db'])}): "
          f"{', '.join(f'`{x}`' for x in rc['active_missing_in_db']) or '—'}")
        a("")

    # 2
    a("## 2. Tipe field (sampel)")
    a("")
    if mixed:
        a("| Koleksi | Field | Masalah | Tipe (jumlah nilai) |")
        a("|---|---|---|---|")
        for x in mixed:
            ns = f" (string berbentuk angka {_n(x['numeric_like_strings'])})" if x.get("numeric_like_strings") else ""
            a(f"| `{x['collection']}` | `{_md_escape(x['field'])}` | {x['kind']} | {_types(x['types'])}{ns} |")
    else:
        a("Tidak ada field bertipe campur.")
    a("")
    if dups:
        a("Field ganda (konsep sama, nama berbeda):")
        a("")
        a("| Koleksi | A + B | Hanya A | Hanya B | Keduanya | Sampel |")
        a("|---|---|---:|---:|---:|---:|")
        for x in dups:
            a(f"| `{x['collection']}` | `{x['a']}` + `{x['b']}` | {_n(x['only_a'])} | {_n(x['only_b'])} | "
              f"{_n(x['both'])} | {_n(x['sampled'])} |")
        a("")
    trunc = [n for n, f in r["fields"].items() if f["truncated"]]
    if trunc:
        a(f"Profil dipotong (> {MAX_FIELDS_PER_COLL} path field): {', '.join(f'`{x}`' for x in trunc)}")
        a("")

    # 3
    a("## 3. Referensi yatim (sampel)")
    a("")
    if broken or unknown:
        a("| Relasi | Target | Ref | Yatim | Target soft-deleted | Bentuk nilai yatim | Penanda sistem | Ada di |")
        a("|---|---|---:|---:|---:|---|---|---|")
        for x in broken + unknown:
            tgt = f"`{x['target']}`" + ("" if x["target_exists"] else " (tidak ada)")
            orph = _n(x["orphans"]) if x["orphans"] is not None else f"n/a ({x['note']})"
            sent = ", ".join(f"`{k}` {_n(v)}" for k, v in x["sentinels"].items()) or "—"
            alt = ", ".join(f"`{k}` {_n(v)}" for k, v in x["orphans_found_in"].items()) or "—"
            a(f"| `{x['collection']}.{_md_escape(x['field'])}` | {tgt} | {_n(x['refs'])} | {orph} | "
              f"{_n(x['soft_deleted_target'])} | {_types(x['orphan_shapes']) or '—'} | {sent} | {alt} |")
        a("")
    ok_rel = [x for x in rel if x["orphans"] == 0]
    a(f"{len(ok_rel)} relasi lain tanpa yatim. Nilai lain (`empty`/non-string/wildcard `*`) tidak dihitung yatim; "
      "rinciannya di JSON.")
    soft = [x for x in rel if x["soft_deleted_target"]]
    if soft:
        a("")
        a("Merujuk dokumen yang sudah dihapus (soft delete): " +
          ", ".join(f"`{x['collection']}.{_md_escape(x['field'])}` {_n(x['soft_deleted_target'])}" for x in soft))
    a("")

    # 4
    a("## 4. Index")
    a("")
    if m["index_stats_available"]:
        since = m.get("index_stats_since")
        a(f"Hitungan `$indexStats` sejak {since[0] if since else 'n/a'}"
          f"{f' – {since[1]}' if since and since[1] != since[0] else ''} (direset saat MongoDB restart).")
        a("")
        a("Tidak pernah dipakai (selain `_id_`):")
        a("")
        if nf["never_used"]:
            a("| Koleksi | Index | Kunci | Catatan |")
            a("|---|---|---|---|")
            for x in nf["never_used"]:
                keys = ", ".join(f"{k}:{d}" for k, d in x["keys"])
                note = {"unique": "unique — penjaga integritas, pertahankan",
                        "ttl": "TTL — dipakai monitor TTL, bukan query"}.get(x["keep_reason"] or "", "kandidat hapus")
                a(f"| `{x['collection']}` | `{x['index']}` | {keys} | {note} |")
        else:
            a("—")
    else:
        a("Pemakaian index (`$indexStats`): n/a di server ini.")
    a("")
    a(f"Koleksi ≥ {LARGE_COLL_DOCS} dokumen tanpa index selain `_id`: " +
      (", ".join(f"`{x['collection']}` ({_n(x['count'])})" for x in nf["no_index_large"]) or "—"))
    a("")
    a("Index pada field yang tidak muncul di sampel (salah nama field?): " +
      (", ".join(f"`{x['collection']}.{x['index']}` → `{x['field']}`" for x in nf["index_on_absent_field"]) or "—"))
    a("")

    # 5
    a("## 5. Format timestamp `created_at` / `updated_at`")
    a("")
    rows = [(n, x) for n, x in sorted(r["timestamps"].items()) if _ts_is_mixed(x) or _ts_has(x, "date")]
    uniform = len(r["timestamps"]) - len(rows)
    if rows:
        a("| Koleksi | created_at | updated_at | Format string (sampel) | Sumber |")
        a("|---|---|---|---|---|")
        for n, x in rows:
            fm = "; ".join(f"{f}: {_types(c)}" for f, c in x.get("string_formats", {}).items()) or "—"
            a(f"| `{n}` | {_types(x.get('created_at') or {})} | {_types(x.get('updated_at') or {})} | {fm} | "
              f"{x['source']} |")
        a("")
    a(f"{uniform} koleksi lain: semua string (tanpa BSON date).")
    fmt_total: Counter = Counter()
    for x in r["timestamps"].values():
        for c in x.get("string_formats", {}).values():
            fmt_total.update(c)
    if fmt_total:
        a(f"Format string seluruh sampel: {_types(dict(fmt_total))}.")
    a("")

    # 5b
    a("## 5b. Kunci kembar (`id` / `doc_no` / `code`)")
    a("")
    dk = r.get("duplicate_keys") or {}
    if dk:
        a("Kunci yang seharusnya unik tetapi kembar — index unik di `core/db.py` tidak bisa dibuat sampai dibersihkan "
          "(lihat log `index ... NOT created`). Hanya jumlah, tanpa nilai.")
        a("")
        a("| Koleksi | Field | Kelompok kembar | Dokumen terlibat |")
        a("|---|---|---|---|")
        for coll, fs in sorted(dk.items()):
            for f, d in fs.items():
                a(f"| `{coll}` | `{f}` | {_n(d['groups'])} | {_n(d['docs'])} |")
    else:
        a("— (tidak ada, atau koleksi terlalu besar untuk dihitung penuh)")
    a("")

    # 6
    a("## 6. Koleksi lama / hantu (audit)")
    a("")
    a("| Koleksi | Ada | Docs | Catatan |")
    a("|---|---|---:|---|")
    for x in r["legacy"]:
        if x["exists"]:
            a(f"| `{x['name']}` | ya | {_n(x['count'])} | {x['note']} |")
    absent = [x["name"] for x in r["legacy"] if not x["exists"]]
    a("")
    a(f"Tidak ada di DB ({len(absent)}): {', '.join(f'`{x}`' for x in absent) or '—'}")
    a("")

    # lampiran
    if m["index_stats_available"]:
        a("## Lampiran — pemakaian per index (ops)")
        a("")
        common = (m.get("index_stats_since") or [None])[0]
        for name, idx in sorted(r["indexes"].items()):
            if not idx:
                continue
            parts = []
            for i in idx:
                s = f"{i['name']} {_n(i['ops'])}"
                if i.get("since") and i["since"] != common:
                    s += f" (sejak {i['since']})"
                parts.append(s)
            a(f"- `{name}`: " + " · ".join(parts))
        a("")
    return "\n".join(L)


def _ts_has(x: dict, t: str) -> bool:
    return any((x.get(f) or {}).get(t) for f in ("created_at", "updated_at"))


def _ts_is_mixed(x: dict) -> bool:
    for f in ("created_at", "updated_at"):
        kinds = {k for k, v in (x.get(f) or {}).items() if v and k not in ("missing", "null")}
        if len(kinds) > 1:
            return True
    return False


# ── CLI ──────────────────────────────────────────────────────────────────────
def resolve_connection(mongo_url: Optional[str], db_name: Optional[str]) -> tuple[str, str, str]:
    """(url, db, sumber). Utamakan pengaturan backend (`core.config.settings`), lalu env MONGO_URL/DB_NAME."""
    if mongo_url and db_name:
        return mongo_url, db_name, "cli"
    try:
        from core.config import settings  # memuat backend/.env juga
        return mongo_url or settings.mongo_url, db_name or settings.db_name, "core.config"
    except Exception:  # noqa: BLE001 — mis. JWT_SECRET kosong di laptop; .env sudah dimuat saat impor
        return (mongo_url or os.environ.get("MONGO_URL", "mongodb://localhost:27017"),
                db_name or os.environ.get("DB_NAME", "aurora_fnb"), "env")


def _connect(url: str, db_name: str) -> Any:
    from pymongo import MongoClient
    client = MongoClient(url, appname="schema-diagnose", serverSelectionTimeoutMS=10_000,
                         connectTimeoutMS=10_000, socketTimeoutMS=300_000)
    client.admin.command("ping")
    return client[db_name]


def main(argv: Optional[list[str]] = None) -> int:
    ap = argparse.ArgumentParser(description="Diagnosa skema MongoDB baca-saja (hanya nama, tipe, angka).")
    ap.add_argument("--sample", type=int, default=DEFAULT_SAMPLE,
                    help=f"dokumen terbaru per koleksi (default {DEFAULT_SAMPLE}, maks. {MAX_SAMPLE})")
    ap.add_argument("--out", help="tulis laporan JSON ke path ini ('-' = JSON ke stdout, tanpa markdown)")
    ap.add_argument("--max-time-ms", type=int, default=DEFAULT_MAX_TIME_MS, help="batas waktu per query")
    ap.add_argument("--time-budget", type=float, default=DEFAULT_TIME_BUDGET_S, help="batas waktu total (detik)")
    ap.add_argument("--no-full-scan", action="store_true",
                    help="timestamp dihitung dari sampel saja (tanpa scan seluruh koleksi)")
    ap.add_argument("--only", help="daftar koleksi dipisah koma (default semua)")
    ap.add_argument("--mongo-url", help="override MONGO_URL (default: pengaturan backend)")
    ap.add_argument("--db", help="override DB_NAME (default: pengaturan backend)")
    args = ap.parse_args(argv)

    url, db_name, source = resolve_connection(args.mongo_url, args.db)
    try:
        db = _connect(url, db_name)
    except Exception as e:  # noqa: BLE001
        print(f"Gagal terhubung ke MongoDB (db '{db_name}', sumber pengaturan: {source}): {_err(e)}",
              file=sys.stderr)
        return 2
    report = collect(db, sample=args.sample, max_time_ms=args.max_time_ms, time_budget_s=args.time_budget,
                     full_scan=not args.no_full_scan,
                     only=[x.strip() for x in args.only.split(",") if x.strip()] if args.only else None)
    report["meta"]["settings_source"] = source
    js = json.dumps(report, indent=1, ensure_ascii=False, default=str)
    if args.out == "-":
        sys.stdout.write(js + "\n")
        return 0
    if args.out:
        Path(args.out).write_text(js + "\n", encoding="utf-8")
        print(f"JSON ditulis ke {args.out}", file=sys.stderr)
    sys.stdout.write(render_markdown(report) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
