#!/usr/bin/env python3
"""Inventaris field uang — masukan rencana integer sen (P2-8 / L-38, KP-14; ADR-0012, docs/money/RENCANA_INTEGER_SEN.md).

Pemakaian (dari akar repo; offline, tanpa data produksi, tanpa impor kode aplikasi selain registri data murni):
    python3 scripts/audit_data/money_fields.py                       # markdown ke stdout
    python3 scripts/audit_data/money_fields.py --format json         # mesin-terbaca (untuk skrip/agen fase berikut)
    python3 scripts/audit_data/money_fields.py --collection ap_ledgers --collection ar_invoices
    python3 scripts/audit_data/money_fields.py --phase F2            # hanya koleksi satu fase
    python3 scripts/audit_data/money_fields.py --g16                 # gerbang G16: situs aritmetika float uang
    python3 scripts/audit_data/gates.py --list G17                   # G16–G18 terpasang di gates.py (detektor di sini:
                                                                     #   g16_sites, load_money_spec, sen_sites)

Sumber: registri `backend/core/collections.py` (domain, legal hold, pemilik) + pemindaian AST/regex kode backend
(`core services routers utils seed scripts models`), dataset AI (`services/ai/agent/datasets.py`) dan teks frontend.

Per (koleksi, field uang) dilaporkan:
- `penulis`  — berkas yang MENULIS field itu (AST: insert_one/insert_many/replace_one/update_* `$set/$inc/...`,
  bulk_write, dict yang dibangun di fungsi yang sama — termasuk closure `_write()` — atau builder `return {...}` di modul
  yang sama). Path bertingkat: `lines[].amount` (array), `totals.net` (sub-dokumen).
- `pembaca`  — berkas lain yang mengakses koleksi (pemindai registri `tests/collection_scan.py`) DAN menyebut nama field
  sebagai literal teks. Perkiraan atas (nama umum seperti `amount` bisa milik koleksi lain di berkas yang sama).
- `$sum` / `$inc` — situs agregasi `$sum` (pipeline koleksi itu) dan update `$inc`/pipeline `$add` yang memakai field.
- `kondisi`  — field dipakai di filter update (saldo bersyarat, mis. `{"balance": {"$gte": x}}`).
- `index`    — field ada di kunci create_index / `_unique_or_warn` / partialFilterExpression.
- penanda kategori dari berkas penulis+pembaca: ekspor, impor, Coretax/e-Faktur, e-Bupot, laporan, AI, invarian
  (rekonsiliasi), seed, migrasi; `ai_dataset` = dataset AI yang mem-whitelist path itu (tepat, dari datasets.py);
  `frontend` = jumlah berkas `frontend/src` yang menyebut nama field (tingkat nama, bukan koleksi).
- `jenis`    — `nominal` (dijumlahkan/diposting → `<field>_sen` int64) atau `harga_satuan` (per unit; harga dokumen
  ketikan → `_sen`, biaya rata-rata turunan → tetap tarif desimal, lihat ADR-0012).
- `fase`     — fase konversi dari peta FASE di bawah (sumber yang sama dengan rencana); koleksi uang tanpa fase = galat.

Keterbatasan (sengaja, demi deterministik & cepat): nama field dinamis (`{key: v}`), koleksi dinamis (`db[var]` tanpa
konstanta), dict dari fungsi modul lain, dan alias `$project` yang lalu di-`$sum` tidak terlacak. Klasifikasi uang
berdasar token nama (MONEY_TOKENS/EXCLUDE_TOKENS) — perbaiki daftar di sini bila ada salah klasifikasi.
"""
from __future__ import annotations

import argparse
import ast
import json
import os
import re
import subprocess
import sys
from collections import defaultdict

REPO = os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", ".."))
BACKEND = os.path.join(REPO, "backend")
FRONTEND_SRC = os.path.join(REPO, "frontend", "src")
SCAN_DIRS = ("core", "services", "routers", "utils", "seed", "scripts", "repositories", "models")
DATASETS_PY = "services/ai/agent/datasets.py"

# ── Klasifikasi nama field ─────────────────────────────────────────────────────────────────────────────────────────
MONEY_TOKENS = {
    "amount", "total", "subtotal", "price", "cost", "value", "balance", "saldo", "paid", "outstanding", "debit", "credit",
    "fee", "fees", "tax", "ppn", "pph", "dpp", "vat", "discount", "diskon", "salary", "gaji", "upah", "wage", "gross",
    "net", "bruto", "neto", "deduction", "deductions", "potongan", "allowance", "allowances", "tunjangan", "bonus",
    "incentive", "insentif", "deposit", "nominal", "budget", "revenue", "omzet", "income", "expense", "expenses", "biaya",
    "harga", "hpp", "cogs", "profit", "loss", "margin", "refund", "refunded", "bpjs", "thr", "charge", "spend", "spent",
    "remaining", "payable", "receivable", "withholding", "wh", "kasbon", "installment", "cicilan", "principal",
    "depreciation", "dep", "accumulated", "residual", "salvage", "acquisition", "commission", "komisi", "payout", "tip",
    "tips", "share", "cash", "pajak", "premi", "take", "pay", "liability", "dpp", "jabatan",
}
MONEY_PREFIX = ("pph", "ppn", "bpjs")
EXCLUDE_TOKENS = {
    "id", "ids", "at", "date", "dates", "by", "status", "type", "types", "method", "methods", "mode", "code", "codes", "name",
    "names", "label", "labels", "pct", "percent", "persen", "rate", "rates", "ratio", "days", "day", "months", "month",
    "count", "qty", "quantity", "points", "point", "policy", "policies", "schema", "url", "filename", "reason", "note",
    "notes", "enabled", "required", "terms", "std", "usd", "rows", "pages", "steps", "items", "vendors", "employees",
    "customers", "outlets", "documents", "docs", "hits", "views", "starts", "completes", "skips", "candidates", "txns",
    "transactions", "covers", "pax", "bytes", "deleted", "baris", "rewards", "sends", "is", "has", "include", "ok",
    "field", "fields", "key", "keys", "map", "maps", "lookup", "structure", "range", "list", "spike", "slip",
    "attachment", "detail", "details", "enrolled", "period", "periods", "profiles", "aturan", "masked", "via", "coa",
    "account", "accounts", "deadline", "multiplier", "tier", "kind", "source", "sources", "stock", "stok", "number",
    "no", "prefix", "terms", "flag", "flags", "level", "tol", "lifetime", "outlier", "focus", "match", "low", "high",
    "deviation", "doc", "json", "path", "file", "hash", "token", "settings", "setting", "pending", "approved_by",
    "subtype", "reference", "refs", "version", "components",
}
MONEY_EXACT = {"dr", "cr", "rounding_adjustment", "credit_limit", "monthly_limit", "opening_gl", "opening_ap",
               "opening_ar", "amount_tol", "total_dr", "total_cr", "period_dr", "period_cr", "opening_dr", "opening_cr",
               "closing_dr", "closing_cr", "cumulative_dr", "cumulative_cr"}
NOT_MONEY_EXACT = {"normal_balance", "declining_balance", "bcrypt_cost", "cash_voucher", "fund_transfer", "petty_cash",
                   "paid_in_payroll", "credit_note", "debit_note", "tax_invoice", "net_flow_label", "value",
                   "cash_flow", "share", "pay", "take", "dep"}
# `value` sendiri terlalu umum (system_settings.value, opsi UI) → hanya dihitung di koleksi yang memang menyimpan nilai uang.
VALUE_COLLECTIONS = {"inventory_cost_balances", "fixed_assets", "asset_events", "vouchers", "rewards"}
# Koleksi tanpa nilai uang walau nama field-nya mirip (penghitung nomor dokumen `current_value`).
NON_MONEY_COLLECTIONS = {"number_series"}
UNIT_TOKENS = {"price", "harga", "unit", "avg", "rata2", "rate"}
EXTENDED_TOKENS = {"total", "amount", "value", "nominal", "subtotal", "sum"}


def kids(n) -> tuple:
    """`ast.iter_child_nodes`, disimpan di simpulnya: pohon yang sama ditelusuri belasan kali oleh gerbang G1..G19."""
    try:
        return n._kids
    except AttributeError:
        n._kids = out = tuple(ast.iter_child_nodes(n))
        return out


def walk(n):
    """`ast.walk` (urutan sama) di atas `kids`."""
    todo = [n]
    for x in todo:              # daftar bertambah selama ditelusuri = antrean BFS
        todo.extend(kids(x))
        yield x


def _leaf(path: str) -> str:
    return path.replace("[]", "").split(".")[-1].lstrip("$")


def norm_path(path: str) -> str:
    """`lines[].amount` / `lines.$.amount` / `lines.$[].amount` / `$lines.amount` → `lines.amount`."""
    parts = [p.replace("[]", "") for p in path.lstrip("$").split(".")]
    return ".".join(p for p in parts if p and not p.startswith("$"))


def is_money(path: str, coll: str = "") -> bool:
    if coll in NON_MONEY_COLLECTIONS:
        return False
    leaf = _leaf(path).lower()
    if not leaf or leaf.endswith("_sen") or leaf.startswith("_"):
        return False
    if leaf == "value":
        return coll in VALUE_COLLECTIONS
    if leaf in MONEY_EXACT:
        return True
    if leaf in NOT_MONEY_EXACT:
        return False
    toks = leaf.split("_")
    if any(t in EXCLUDE_TOKENS for t in toks):
        return False
    return any(t in MONEY_TOKENS or t.startswith(MONEY_PREFIX) for t in toks)


def money_kind(path: str) -> str:
    toks = set(_leaf(path).lower().split("_"))
    return "harga_satuan" if toks & UNIT_TOKENS and not toks & EXTENDED_TOKENS else "nominal"


# ── Peta fase (sumber yang sama dengan docs/money/RENCANA_INTEGER_SEN.md) ──────────────────────────────────────────
PHASES = {
    "F1": "GL/jurnal, periode, anggaran & aset tetap",
    "F2": "AP/AR/payment (+ nota kredit)",
    "F3": "Kas/bank, kas kecil & penerimaan penjualan harian",
    "F4": "Persediaan & pengadaan (PR/PO/GR, mutasi, saldo biaya)",
    "F5": "Payroll, HR & pajak (PPh, PPN keluaran, e-Faktur/e-Bupot)",
    "F6": "Loyalty, voucher, FOC, reservasi & budget toko",
    "F7": "Laporan, ekspor, AI & turunan (pembaca saja)",
    "R": "Referensi harga/master — tetap desimal (bukan ledger), dikonversi di titik pakai",
}
FASE = {
    # F1
    "journal_entries": "F1", "recurring_journals": "F1", "accounting_periods": "F1", "budgets": "F1",
    "fixed_assets": "F1", "depreciation_entries": "F1", "asset_events": "F1", "chart_of_accounts": "F1",
    "manual_journal_requests": "F1",
    # F2
    "ap_ledgers": "F2", "payment_requests": "F2", "payment_runs": "F2", "payment_run_templates": "F2",
    "ar_customers": "F2", "ar_invoices": "F2", "ar_receipts": "F2", "credit_notes": "F2",
    # F3
    "cash_vouchers": "F3", "fund_transfers": "F3", "bank_recon_sessions": "F3", "bank_recon_rules": "F3",
    "bank_recon_row_claims": "F3",
    "cash_accounts": "F3", "bank_accounts": "F3", "petty_cash_transactions": "F3", "petty_cash_balances": "F3",
    "urgent_purchases": "F3", "daily_close_records": "F3", "daily_sales": "F3", "sales_transactions": "F3",
    "sales_lines": "F3", "import_batches": "F3", "payment_methods": "F3",
    # F4
    "inventory_movements": "F4", "inventory_cost_balances": "F4", "transfers": "F4", "adjustments": "F4",
    "opname_sessions": "F4", "purchase_requests": "F4", "purchase_orders": "F4", "goods_receipts": "F4", "rfqs": "F4",
    "stock_locks": "F4", "kdo_bdo_orders": "F4",
    # F5
    "payroll_cycles": "F5", "payroll_employee_periods": "F5", "salary_masters": "F5", "service_charge_periods": "F5",
    "incentive_runs": "F5", "incentive_schemes": "F5", "employee_advances": "F5", "reimbursements": "F5",
    "overtime_requests": "F5", "withholding_transactions": "F5", "tax_invoices": "F5", "efaktur_export_jobs": "F5",
    "ebupot_export_jobs": "F5", "employees": "F5", "tax_codes": "F5",
    # F6
    "customers": "F6", "loyalty_transactions": "F6", "rewards": "F6", "redemptions": "F6", "vouchers": "F6",
    "reservations": "F6", "foc_entries": "F6", "lb_fund_ledger": "F6", "outlet_budgets": "F6",
    "budget_increase_requests": "F6",
    # F7 — turunan/pembaca (hasil hitung, cache, AI, rekonsiliasi)
    "invariant_runs": "F7", "cash_balance_snapshots": "F7", "anomaly_events": "F7", "recon_analyses": "F7",
    "recon_rules": "F7", "categorization_rules": "F7", "ai_actions": "F7", "ai_runs": "F7", "ai_usage": "F7",
    "ai_automations": "F7", "ai_automation_runs": "F7", "ai_inbox_items": "F7", "ai_memories": "F7",
    "ai_research_notes": "F7", "ai_qa_sessions": "F7", "pricelist_analyses": "F7", "forecast_guard_logs": "F7",
    "saved_reports": "F7", "report_schedules": "F7", "report_schedule_runs": "F7", "digest_logs": "F7",
    "notifications": "F7", "audit_log": "F7", "outbox": "F7", "idempotency_keys": "F7", "wa_messages": "F7",
    "ocr_receipt_cache": "F7", "business_rules": "F7", "system_settings": "F7", "system_configs": "F7",
    "ai_sessions": "F7", "ai_files": "F7", "import_recipes": "F7", "_cache_kv": "F7", "user_preferences": "F7",
    # R — referensi harga/master (bukan saldo)
    "items": "R", "vendors": "R", "vendor_items": "R", "supplier_prices": "R", "market_list_prices": "R",
    "market_list_quarters": "R", "price_periods": "R", "vendor_item_price_history": "R", "purchase_history": "R",
    "menu_items": "R", "recipes": "R", "recipe_versions": "R", "job_listings": "R", "outlets": "R", "brands": "R",
    "public_menu_items": "R", "brand_menu_items": "R", "public_brands": "R", "groups": "R", "regions": "R", "categories": "R",
}

# ── Kategori berkas (penanda ekspor/impor/pajak/laporan/AI) ─────────────────────────────────────────────────────────
CATEGORIES = (
    ("ekspor", re.compile(r"export|excel|xlsx|csv|_pdf|pdf_")),
    ("impor", re.compile(r"smart_import/|import")),
    ("coretax_efaktur", re.compile(r"efaktur|coretax|tax_invoice")),
    ("ebupot", re.compile(r"ebupot")),
    ("laporan", re.compile(r"report|balance_sheet|cashflow|profit|executive|dashboard|home_service|digest|briefing|"
                           r"metrics|forecast|trial|analytics|drilldown|kpi|variance|cash_position")),
    ("ai", re.compile(r"(^|/)ai[_/]|/ai_|ai_service|anomaly")),
    ("invarian", re.compile(r"data_invariants|audit_impact|schema_diagnose")),
    ("seed", re.compile(r"^seed/")),
    ("migrasi", re.compile(r"data_migrations|migrat")),
)
TOOLING = ("scripts/", "core/db.py", "routers/data_management.py", "services/archival_service.py",
           "services/backup_service.py", "services/metrics_service.py")

_DB_NAME = re.compile(r"^(_?db|database|mdb|db_ref|\w+_db)$")
_NOT_COLL = {"command", "client", "name", "list_collection_names", "get_collection", "create_collection",
             "drop_collection", "aggregate", "watch", "with_options", "codec_options"}
WRITE_DOC_OPS = {"insert_one": 0, "replace_one": 1, "find_one_and_replace": 1}
UPDATE_OPS = {"update_one", "update_many", "find_one_and_update"}
UPD_KEYS = ("$set", "$inc", "$setOnInsert", "$push", "$addToSet", "$max", "$min", "$mul")
BULK_CTORS = {"UpdateOne": "update", "UpdateMany": "update", "InsertOne": "doc", "ReplaceOne": "replace"}


def _rel(path: str) -> str:
    return os.path.relpath(path, BACKEND).replace(os.sep, "/")


def _py_files():
    for d in SCAN_DIRS:
        for dp, _dn, fn in os.walk(os.path.join(BACKEND, d)):
            if "__pycache__" in dp:
                continue
            for f in sorted(fn):
                if f.endswith(".py"):
                    yield os.path.join(dp, f)


def _registry():
    import importlib.util
    path = os.path.join(BACKEND, "core", "collections.py")
    spec = importlib.util.spec_from_file_location("_money_fields_registry", path)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    try:
        spec.loader.exec_module(mod)
    finally:
        sys.modules.pop(spec.name, None)
    return mod


def _collection_access() -> dict:
    """Pemindai registri yang sama dengan tes registri koleksi (satu definisi 'berkas mengakses koleksi')."""
    sys.path.insert(0, BACKEND)
    try:
        from tests.collection_scan import scan
    finally:
        sys.path.pop(0)
    return scan()


# ── Analisis AST per berkas ────────────────────────────────────────────────────────────────────────────────────────
class TupleItem(ast.AST):
    """Penanda `a, b = f(...)`: nama ke-`index` dari tuple yang dikembalikan fungsi modul `f` (dibaca saat resolusi)."""
    _fields = ("call", "index")


def _call_of(value):
    v = value.value if isinstance(value, ast.Await) else value
    return v if isinstance(v, ast.Call) and isinstance(v.func, ast.Name) else None


class Scope:
    """Satu fungsi tingkat atas (termasuk closure di dalamnya) atau badan modul: peta penugasan nama → nilai."""

    def __init__(self, nodes, parent=None, func=None):
        self.parent = parent
        self.func = func          # FunctionDef pemilik scope (untuk resolusi parameter lewat situs panggil)
        self.assigns: dict[str, list] = defaultdict(list)
        self.subkeys: dict[str, list] = defaultdict(list)
        self.updates: dict[str, list] = defaultdict(list)
        self.appends: dict[str, list] = defaultdict(list)
        for root in nodes:
            for n in walk(root):
                if isinstance(n, ast.Assign):
                    for t in n.targets:
                        self._target(t, n.value)
                elif isinstance(n, ast.AnnAssign) and n.value is not None:
                    self._target(n.target, n.value)
                elif isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute) and isinstance(n.func.value, ast.Name):
                    var, attr = n.func.value.id, n.func.attr
                    if attr == "update":
                        self.updates[var].extend(n.args)
                        if n.keywords:
                            self.updates[var].append(ast.Call(func=ast.Name("dict", ast.Load()), args=[],
                                                              keywords=n.keywords))
                    elif attr == "setdefault" and n.args and _str(n.args[0]) and len(n.args) > 1:
                        self.subkeys[var].append((_str(n.args[0]), n.args[1]))
                    elif attr in ("append", "extend", "insert") and n.args:
                        self.appends[var].append((attr, n.args[-1]))

    def _target(self, t, value):
        if isinstance(t, ast.Name):
            self.assigns[t.id].append(value)
        elif isinstance(t, (ast.Tuple, ast.List)) and isinstance(value, (ast.Tuple, ast.List)) and \
                len(t.elts) == len(value.elts):
            for tt, vv in zip(t.elts, value.elts):
                self._target(tt, vv)
        elif isinstance(t, (ast.Tuple, ast.List)) and _call_of(value) is not None:
            for i, tt in enumerate(t.elts):
                if isinstance(tt, ast.Name):
                    self.assigns[tt.id].append(TupleItem(call=_call_of(value), index=i))
        elif isinstance(t, ast.Subscript) and isinstance(t.value, ast.Name) and _str(t.slice):
            self.subkeys[t.value.id].append((_str(t.slice), value))
        elif isinstance(t, ast.Subscript) and isinstance(t.value, ast.Subscript) and \
                isinstance(t.value.value, ast.Name) and _str(t.value.slice) and _str(t.slice):
            self.subkeys[t.value.value.id].append((f"{_str(t.value.slice)}.{_str(t.slice)}", value))

    def lookup(self, attr: str, name: str) -> list:
        s, out = self, []
        while s is not None:
            got = getattr(s, attr).get(name)
            if got:
                out.extend(got)
                if attr == "assigns":
                    break
            s = s.parent
        return out


def _str(node):
    return node.value if isinstance(node, ast.Constant) and isinstance(node.value, str) else None


SEN_SUFFIX = "_sen"


def _helper_arg(node, name: str):
    """`name("f", ...)` / `money.name("f", ...)` (pembantu core/money) → "f"; selain itu None."""
    if isinstance(node, ast.Call) and node.args and (
            (isinstance(node.func, ast.Name) and node.func.id == name)
            or (isinstance(node.func, ast.Attribute) and node.func.attr == name)):
        return _str(node.args[0])
    return None


class FileScan:
    def __init__(self, path: str, rel: str | None = None, src: str | None = None, tree=None):
        """`src`/`tree` opsional: pemanggil yang sudah mem-parse berkas (gates.py) memakai ulang hasilnya."""
        self.rel = rel or _rel(path)
        self.src = src if src is not None else open(path, encoding="utf-8", errors="replace").read()
        try:
            self.tree = tree if tree is not None else ast.parse(self.src)
        except SyntaxError:
            self.tree = ast.Module(body=[], type_ignores=[])
        self.consts = {}
        for n in self.tree.body:
            if isinstance(n, ast.Assign) and len(n.targets) == 1 and isinstance(n.targets[0], ast.Name) and _str(n.value):
                self.consts[n.targets[0].id] = _str(n.value)
        top = [n for n in self.tree.body if not isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))]
        self.module = Scope(top)
        self.funcs: dict[str, ast.AST] = {}
        self.scopes: list[tuple[ast.AST, Scope]] = [(ast.Module(body=top, type_ignores=[]), self.module)]
        for n in self.tree.body:
            defs = [n] if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) else \
                [m for m in n.body if isinstance(m, (ast.FunctionDef, ast.AsyncFunctionDef))] \
                if isinstance(n, ast.ClassDef) else []
            for f in defs:
                self.funcs.setdefault(f.name, f)
                self.scopes.append((f, Scope([f], self.module, f)))
        self._fscope = {id(f): sc for f, sc in self.scopes}
        self.miss = False
        # situs panggil fungsi modul: nama → [(Call, scope pemanggil)] (parameter dokumen diselesaikan dari argumennya)
        self.calls_to: dict[str, list] = defaultdict(list)
        for fn, sc in self.scopes:
            for n in walk(fn):
                if isinstance(n, ast.Call) and isinstance(n.func, ast.Name) and n.func.id in self.funcs:
                    self.calls_to[n.func.id].append((n, sc))

    def _param_args(self, name: str, sc: Scope):
        """Argumen yang diberikan untuk parameter `name` dari fungsi scope ini di situs panggil dalam modul yang sama."""
        f = sc.func
        if f is None:
            return
        pos = [a.arg for a in f.args.posonlyargs + f.args.args]
        kwo = [a.arg for a in f.args.kwonlyargs]
        if name not in pos and name not in kwo:
            return
        for call, csc in self.calls_to.get(f.name, [])[:20]:
            if name in pos and pos.index(name) < len(call.args):
                yield call.args[pos.index(name)], csc
            for kw in call.keywords:
                if kw.arg == name:
                    yield kw.value, csc

    # koleksi dari ekspresi penerima operasi
    def coll_of(self, e, sc: Scope, depth=0):
        if depth > 3:
            return None
        if isinstance(e, ast.Attribute) and self._is_db(e.value) and e.attr not in _NOT_COLL:
            return e.attr
        if isinstance(e, ast.Subscript) and self._is_db(e.value):
            s = _str(e.slice)
            if s:
                return s
            if isinstance(e.slice, ast.Name) and e.slice.id in self.consts:
                return self.consts[e.slice.id]
        if isinstance(e, ast.Name):
            for v in sc.lookup("assigns", e.id)[:3]:
                c = self.coll_of(v, sc, depth + 1)
                if c:
                    return c
        if isinstance(e, ast.Await):
            return self.coll_of(e.value, sc, depth + 1)
        return None

    @staticmethod
    def _is_db(e) -> bool:
        if isinstance(e, ast.Name):
            return bool(_DB_NAME.match(e.id))
        if isinstance(e, ast.Attribute):
            return e.attr in ("db", "_db")
        if isinstance(e, ast.Call):
            f = e.func
            return (isinstance(f, ast.Name) and f.id == "get_db") or (isinstance(f, ast.Attribute) and f.attr == "get_db")
        return False

    # field dari ekspresi dokumen
    def _bind(self, fn, call: ast.Call, csc: Scope, cenv) -> dict:
        """Parameter builder → argumen panggilan INI (bukan gabungan semua situs panggil: `doc(extra)` di seed)."""
        pos = [a.arg for a in fn.args.posonlyargs + fn.args.args]
        env = {}
        for i, a in enumerate(call.args):
            if i < len(pos) and not isinstance(a, ast.Starred):
                env[pos[i]] = (a, csc, cenv)
        for kw in call.keywords:
            if kw.arg:
                env[kw.arg] = (kw.value, csc, cenv)
        return env

    def _returns(self, fn, call, sc, env, prefix, depth, seen):
        fsc = self._fscope.get(id(fn), sc)
        benv = self._bind(fn, call, sc, env)
        for r in (n for n in walk(fn) if isinstance(n, ast.Return) and n.value is not None):
            yield from self.fields(r.value, fsc, prefix, depth + 1, seen, benv)

    def _tuple_elts(self, item: TupleItem, sc, env):
        fn = self.funcs.get(item.call.func.id)
        if fn is None:
            return
        fsc = self._fscope.get(id(fn), sc)
        benv = self._bind(fn, item.call, sc, env)
        for r in (n for n in walk(fn) if isinstance(n, ast.Return) and isinstance(n.value, ast.Tuple)):
            if len(r.value.elts) > item.index:
                yield r.value.elts[item.index], fsc, benv

    def fields(self, e, sc: Scope, prefix="", depth=0, seen=None, env=None):
        seen = set() if seen is None else seen
        key = (id(e), id(env))
        if depth > 7 or e is None or key in seen:
            return
        seen.add(key)
        if isinstance(e, ast.Dict):
            for k, v in zip(e.keys, e.values):
                if k is None:
                    yield from self.fields(v, sc, prefix, depth + 1, seen, env)
                elif _str(k) is not None:
                    name = prefix + _str(k)
                    yield name, v
                    yield from self._nested(v, sc, name, depth + 1, seen, env)
                elif _helper_arg(k, "sen_field") is not None:          # {money.sen_field("total"): c}
                    yield prefix + _helper_arg(k, "sen_field") + SEN_SUFFIX, v
        elif isinstance(e, ast.DictComp):
            g = e.generators[0] if e.generators else None
            if g and isinstance(e.key, ast.Name) and isinstance(g.target, ast.Name) and e.key.id == g.target.id and \
                    isinstance(g.iter, (ast.Tuple, ast.List)):
                for elt in g.iter.elts:
                    if _str(elt):
                        yield prefix + _str(elt), e.value
        elif isinstance(e, ast.Name):
            if env is not None and e.id in env:
                arg, csc, cenv = env[e.id]
                yield from self.fields(arg, csc, prefix, depth + 1, seen, cenv)
                return
            assigned = sc.lookup("assigns", e.id)
            for v in assigned:
                yield from self.fields(v, sc, prefix, depth + 1, seen, env)
            subkeys, updates = sc.lookup("subkeys", e.id), sc.lookup("updates", e.id)
            for k, v in subkeys:
                yield prefix + k, v
                yield from self._nested(v, sc, prefix + k, depth + 1, seen, env)
            for v in updates:
                yield from self.fields(v, sc, prefix, depth + 1, seen, env)
            if not assigned and env is None:
                found = False
                for arg, csc in self._param_args(e.id, sc):
                    found = True
                    yield from self.fields(arg, csc, prefix, depth + 1, seen)
                if not found and not subkeys and not updates:
                    self.miss = True      # dokumen/spread dari luar modul (parameter, impor) — tidak terlacak
        elif isinstance(e, ast.Call):
            f = e.func
            if _helper_arg(e, "dual") is not None:                      # money.dual("total", c) → {total_sen, total}
                yield prefix + _helper_arg(e, "dual") + SEN_SUFFIX, e
                yield prefix + _helper_arg(e, "dual"), e
            elif isinstance(f, ast.Name) and f.id == "dict":
                for kw in e.keywords:
                    if kw.arg:
                        yield prefix + kw.arg, kw.value
                        yield from self._nested(kw.value, sc, prefix + kw.arg, depth + 1, seen, env)
                    else:
                        yield from self.fields(kw.value, sc, prefix, depth + 1, seen, env)
                for a in e.args:
                    yield from self.fields(a, sc, prefix, depth + 1, seen, env)
            elif (getattr(f, "id", None) == "dual" or getattr(f, "attr", None) == "dual") and e.args and _str(e.args[0]):
                # P3/F1 (ADR-0012): `money.dual("f", sen)` menulis `f_sen` + cermin rupiah `f`
                yield prefix + _str(e.args[0]), e
                yield prefix + _str(e.args[0]) + "_sen", e
            elif isinstance(f, ast.Name) and f.id in self.funcs:
                yield from self._returns(self.funcs[f.id], e, sc, env, prefix, depth, seen)
            elif isinstance(f, ast.Attribute) and f.attr in ("copy", "model_dump", "dict"):
                yield from self.fields(f.value, sc, prefix, depth + 1, seen, env)
            elif isinstance(f, ast.Subscript) and isinstance(f.value, ast.Name):
                # tabel builder: `_BUILDERS[kind](payload)` dengan `_BUILDERS = {"a": _build_a, ...}` di modul
                for tbl in self.module.assigns.get(f.value.id, []):
                    if isinstance(tbl, ast.Dict):
                        for v in tbl.values:
                            if isinstance(v, ast.Name) and v.id in self.funcs:
                                yield from self._returns(self.funcs[v.id], e, sc, env, prefix, depth, seen)
        elif isinstance(e, TupleItem):
            for elt, fsc, benv in self._tuple_elts(e, sc, env):
                yield from self.fields(elt, fsc, prefix, depth + 1, seen, benv)
        elif isinstance(e, ast.IfExp):
            yield from self.fields(e.body, sc, prefix, depth + 1, seen, env)
            yield from self.fields(e.orelse, sc, prefix, depth + 1, seen, env)
        elif isinstance(e, ast.BoolOp):
            for v in e.values:
                yield from self.fields(v, sc, prefix, depth + 1, seen, env)
        elif isinstance(e, ast.Await):
            yield from self.fields(e.value, sc, prefix, depth + 1, seen, env)

    def _nested(self, v, sc, name, depth, seen, env=None):
        if isinstance(v, ast.Dict):
            yield from self.fields(v, sc, name + ".", depth, seen, env)
        elif isinstance(v, (ast.List, ast.Tuple)):
            for elt in v.elts:
                yield from self.fields(elt, sc, name + "[].", depth, seen, env)
        elif isinstance(v, (ast.ListComp, ast.GeneratorExp)):
            yield from self.fields(v.elt, sc, name + "[].", depth, seen, env)
        elif isinstance(v, ast.Call) and isinstance(v.func, ast.Name) and v.func.id in ("list", "sorted") and v.args:
            yield from self._nested(v.args[0], sc, name, depth, seen, env)
        elif isinstance(v, ast.Name) and depth < 7:
            if env is not None and v.id in env:
                arg, csc, cenv = env[v.id]
                yield from self._nested(arg, csc, name, depth + 1, seen, cenv)
                return
            for a in sc.lookup("assigns", v.id):
                if isinstance(a, TupleItem):
                    for elt, fsc, benv in self._tuple_elts(a, sc, env):
                        yield from self._nested(elt, fsc, name, depth + 1, seen, benv)
                elif isinstance(a, ast.Dict):
                    yield from self.fields(a, sc, name + ".", depth + 1, seen, env)
                elif isinstance(a, (ast.List, ast.Tuple, ast.ListComp, ast.GeneratorExp)):
                    yield from self._nested(a, sc, name, depth + 1, seen, env)
            for _kind, a in sc.lookup("appends", v.id):
                if _kind == "extend":
                    yield from self._nested(a, sc, name, depth + 1, seen, env)
                else:
                    yield from self.fields(a, sc, name + "[].", depth + 1, seen, env)

    def docs_of(self, e, sc, depth=0):
        """Elemen list dokumen untuk insert_many / bulk."""
        if depth > 4:
            return
        if isinstance(e, (ast.List, ast.Tuple)):
            yield from e.elts
        elif isinstance(e, (ast.ListComp, ast.GeneratorExp)):
            yield e.elt
        elif isinstance(e, ast.Name):
            for a in sc.lookup("assigns", e.id):
                yield from self.docs_of(a, sc, depth + 1)
            for _kind, a in sc.lookup("appends", e.id):
                if _kind == "extend":
                    yield from self.docs_of(a, sc, depth + 1)
                else:
                    yield a
        elif isinstance(e, ast.Call) and isinstance(e.func, ast.Name) and e.func.id in ("list", "sorted") and e.args:
            yield from self.docs_of(e.args[0], sc, depth + 1)

    def resolve(self, e, sc, depth=0):
        """Ekspresi + nilai yang ditugaskan ke nama di dalamnya (untuk pipeline agregasi yang dibangun bertahap)."""
        out = [e]
        if depth > 3:
            return out
        for n in walk(e):
            if isinstance(n, ast.Name):
                for a in sc.lookup("assigns", n.id) + [x for _k, x in sc.lookup("appends", n.id)] + \
                        [x for _k, x in sc.lookup("subkeys", n.id)] + sc.lookup("updates", n.id):
                    if a is not e and not isinstance(a, TupleItem):
                        out.extend(self.resolve(a, sc, depth + 1))
        return out


def _arg(call: ast.Call, idx: int, kw: str):
    if len(call.args) > idx:
        return call.args[idx]
    for k in call.keywords:
        if k.arg == kw:
            return k.value
    return None


def _refs(node) -> set[str]:
    """Referensi field `"$x.y"` di dalam ekspresi agregasi (nilai, bukan kunci operator)."""
    out = set()
    for n in walk(node):
        s = _str(n)
        if s and s.startswith("$") and not s.startswith("$$") and re.match(r"^\$[A-Za-z_][\w.]*$", s):
            out.add(norm_path(s))
    return out


def analyze(files):
    """→ writes[coll][path] = {berkas: set(op)}, inc_sites, sum_sites, cond[coll][path] = set(berkas), index, unknown."""
    writes = defaultdict(lambda: defaultdict(lambda: defaultdict(set)))
    cond = defaultdict(lambda: defaultdict(set))
    index = defaultdict(lambda: defaultdict(set))
    inc_sites, sum_sites, unknown = [], [], []
    unresolved = defaultdict(list)
    for fs in files:
        for fn, sc in fs.scopes:
            bulk_colls = set()
            calls = [n for n in walk(fn) if isinstance(n, ast.Call)]
            for c in calls:
                if not isinstance(c.func, ast.Attribute):
                    continue
                op = c.func.attr
                if op not in WRITE_DOC_OPS and op not in UPDATE_OPS and op not in (
                        "insert_many", "bulk_write", "aggregate", "create_index"):
                    continue
                coll = fs.coll_of(c.func.value, sc)
                if coll is None:
                    if op != "aggregate" and op != "create_index" and fs.rel.startswith(("services/", "routers/")):
                        unknown.append(f"{fs.rel}:{c.lineno} {op}")
                    continue
                if op in WRITE_DOC_OPS or op == "insert_many":
                    fs.miss = False
                    docs = [_arg(c, WRITE_DOC_OPS[op], "document" if op == "insert_one" else "replacement")] \
                        if op in WRITE_DOC_OPS else list(fs.docs_of(_arg(c, 0, "documents"), sc))
                    got = 0
                    for d in docs:
                        for path, _v in fs.fields(d, sc):
                            writes[coll][path][fs.rel].add(op)
                            got += 1
                    if fs.miss or not got:
                        unresolved[coll].append(f"{fs.rel}:{c.lineno} {op}")
                elif op in UPDATE_OPS:
                    _update(fs, sc, coll, c.lineno, _arg(c, 0, "filter"), _arg(c, 1, "update"), writes, cond,
                            inc_sites, op)
                elif op == "bulk_write":
                    bulk_colls.add(coll)
                elif op == "aggregate":
                    for part in fs.resolve(_arg(c, 0, "pipeline") or c, sc):
                        for d in (n for n in walk(part) if isinstance(n, ast.Dict)):
                            for k, v in zip(d.keys, d.values):
                                if _str(k) == "$sum":
                                    refs = _refs(v)
                                    if refs:
                                        sum_sites.append({"file": fs.rel, "line": d.lineno, "collection": coll,
                                                          "fields": sorted(refs)})
                elif op == "create_index":
                    _index_keys(fs, coll, c, index)
            for c in calls:
                if isinstance(c.func, ast.Name) and c.func.id == "_unique_or_warn" and c.args:
                    coll = fs.coll_of(c.args[0], sc)
                    if coll:
                        _index_keys(fs, coll, c, index, keys_idx=1)
                if bulk_colls and isinstance(c.func, ast.Name) and c.func.id in BULK_CTORS:
                    for coll in bulk_colls:
                        if BULK_CTORS[c.func.id] == "update":
                            _update(fs, sc, coll, c.lineno, _arg(c, 0, "filter"), _arg(c, 1, "update"), writes, cond,
                                    inc_sites, c.func.id)
                        else:
                            d = _arg(c, 0 if BULK_CTORS[c.func.id] == "doc" else 1, "document")
                            for path, _v in fs.fields(d, sc):
                                writes[coll][path][fs.rel].add(c.func.id)
    return writes, cond, index, inc_sites, sum_sites, unknown, unresolved


def _update(fs, sc, coll, line, flt, upd, writes, cond, inc_sites, op):
    if flt is not None:
        for path, v in fs.fields(flt, sc):
            if not path.startswith("$") and isinstance(v, ast.Dict) and any((_str(k) or "").startswith("$")
                                                                             for k in v.keys):
                cond[coll][norm_path(path)].add(fs.rel)
    if upd is None:
        return
    stages = []
    for u in ([upd] + (fs.resolve(upd, sc)[1:] if isinstance(upd, ast.Name) else [])):
        if isinstance(u, ast.Dict):
            stages.append(("doc", u))
        elif isinstance(u, (ast.List, ast.Tuple)):
            stages.extend(("pipe", s) for s in u.elts if isinstance(s, ast.Dict))
    for kind, d in stages:
        for k, v in zip(d.keys, d.values):
            key = _str(k)
            if key not in UPD_KEYS and not (kind == "pipe" and key in ("$set", "$addFields")):
                continue
            inc_fields = []
            for path, val in fs.fields(v, sc):
                if key in ("$push", "$addToSet") and "." not in path:
                    for sub, _vv in fs.fields(val, sc, path + "[]."):
                        writes[coll][sub][fs.rel].add(f"{op}:{key}")
                writes[coll][path][fs.rel].add(f"{op}:{key}")
                if key == "$inc" or (kind == "pipe" and isinstance(val, ast.Dict) and
                                     any(_str(kk) in ("$add", "$subtract") for kk in val.keys)):
                    inc_fields.append(path)
            if inc_fields:
                inc_sites.append({"file": fs.rel, "line": line, "collection": coll, "op": f"{op}:{key}",
                                  "fields": sorted(set(inc_fields))})


def _index_keys(fs, coll, call, index, keys_idx=0):
    keys = _arg(call, keys_idx, "keys")
    if keys is None:
        return
    names = [_str(keys)] if _str(keys) else [_str(t.elts[0]) for t in getattr(keys, "elts", [])
                                             if isinstance(t, ast.Tuple) and t.elts and _str(t.elts[0])]
    for kw in call.keywords:
        if kw.arg == "partialFilterExpression" and isinstance(kw.value, ast.Dict):
            names.extend(_str(k) for k in kw.value.keys if _str(k))
    if keys_idx == 1 and len(call.args) > 3 and isinstance(call.args[3], ast.Dict):
        names.extend(_str(k) for k in call.args[3].keys if _str(k))
    for n in names:
        if n and not n.startswith("$"):
            index[coll][norm_path(n)].add(f"{fs.rel}:{call.lineno}")


# ── Dataset AI (whitelist field per koleksi) ───────────────────────────────────────────────────────────────────────
def ai_datasets() -> dict:
    """→ {koleksi: {path_normal: [dataset_id, ...]}} untuk field bertipe num/money di services/ai/agent/datasets.py
    (F7b: field MONEY_SPEC bertipe "money" = dibaca dari `*_sen`)."""
    out = defaultdict(lambda: defaultdict(list))
    path = os.path.join(BACKEND, DATASETS_PY)
    if not os.path.exists(path):
        return out
    tree = ast.parse(open(path, encoding="utf-8").read())
    for n in walk(tree):
        if not (isinstance(n, ast.Call) and isinstance(n.func, ast.Name) and n.func.id == "Dataset" and len(n.args) >= 5):
            continue
        ds, coll, spec = _str(n.args[0]), _str(n.args[2]), n.args[4]
        if not (ds and coll and isinstance(spec, ast.Dict)):
            continue
        for v in spec.values:
            if isinstance(v, ast.Call) and isinstance(v.func, ast.Name) and v.func.id == "F" and v.args:
                fpath = _str(v.args[0])
                ftype = _str(v.args[1]) if len(v.args) > 1 else None
                for kw in v.keywords:
                    if kw.arg == "type":
                        ftype = _str(kw.value)
                if fpath and ftype in ("num", "money"):
                    out[coll][norm_path(fpath)].append(ds)
    return out


# ── Gerbang G16–G18 (dipasang di scripts/audit_data/gates.py; rencana §7) ─────────────────────────────────────────
MONEY_CORE = "core/money.py"     # satu-satunya tempat konversi rupiah↔sen & aritmetika uang mentah (tidak dihitung)
MONEY_OK = re.compile(r"#\s*money-ok\s*:\s*\S")
SPEC_REL = "services/_money/spec.py"
SEN_SCAN = ("core", "services", "routers", "utils", "repositories", "seed")


def ok_lines(src: str, tree=None) -> set[int]:
    """Baris yang dikecualikan `# money-ok: alasan` (alasan wajib): baris yang memuat komentar itu; komentar-saja
    di atas pernyataan → seluruh pernyataan sederhana itu (pernyataan majemuk: hanya baris kepalanya)."""
    lines = src.splitlines()
    out: set[int] = set()
    above: set[int] = set()
    for i, ln in enumerate(lines, 1):
        if not MONEY_OK.search(ln):
            continue
        out.add(i)
        if ln.lstrip().startswith("#"):
            j = i + 1
            while j <= len(lines) and (not lines[j - 1].strip() or lines[j - 1].lstrip().startswith("#")):
                j += 1
            out.add(j)
            above.add(j)
    if above and tree is not None:
        for n in walk(tree):
            if isinstance(n, ast.stmt) and n.lineno in above:
                body = getattr(n, "body", None)
                end = (body[0].lineno - 1) if isinstance(body, list) and body and isinstance(body[0], ast.AST) \
                    else (n.end_lineno or n.lineno)
                out.update(range(n.lineno, max(end, n.lineno) + 1))
    return out


def _excused(node, ok: set[int]) -> bool:
    a = getattr(node, "lineno", 0)
    return any(x in ok for x in range(a, (getattr(node, "end_lineno", None) or a) + 1))


def _parents(tree) -> dict:
    parent = {}
    for p in walk(tree):
        for ch in kids(p):
            parent[id(ch)] = p
    return parent


# ── G16: aritmetika float pada field uang ────────────────────────────────────────────────────────────────────────
def _money_ref(node) -> bool:
    return any(is_money(s) for s in _names(node))


def _names(node):
    """Nama field/variabel yang disentuh ekspresi: `x`, `o.x`, `d["x"]`, `d.get("x")`."""
    for n in walk(node):
        s = None
        if isinstance(n, ast.Subscript):
            s = _str(n.slice)
        elif isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute) and n.func.attr == "get" and n.args:
            s = _str(n.args[0])
        elif isinstance(n, ast.Attribute) and isinstance(n.ctx, ast.Load):
            s = n.attr
        elif isinstance(n, ast.Name):
            s = n.id
        if s:
            yield s


def _target_names(node, parent) -> list[str]:
    """Kunci dict / nama variabel yang menerima hasil `node` (`{"total": node}`, `total = node`)."""
    p = parent.get(id(node))
    if isinstance(p, ast.Dict):
        i = next((j for j, v in enumerate(p.values) if v is node), None)
        return [_str(p.keys[i])] if i is not None and _str(p.keys[i]) is not None else []
    if isinstance(p, (ast.Assign, ast.AnnAssign, ast.AugAssign)):
        tg = p.targets if isinstance(p, ast.Assign) else [p.target]
        return [s for t in tg for s in _names(t)]
    return []


def g16_sites(files) -> list[str]:
    """G16: `float(...)` atau `round(..., 2)` yang argumennya menyentuh field/variabel uang, atau hasilnya ditaruh di
    kunci/variabel uang. [services/ + routers/]. `core/money.py` & tes tidak dihitung; `# money-ok: alasan`
    mengecualikan.
    `files`: objek ber-atribut `rel`, `tree`, `src` (FileScan atau hasil parse gates.py)."""
    out = []
    for fs in files:
        if not fs.rel.startswith(("services/", "routers/")) or fs.rel == MONEY_CORE:
            continue
        parent: dict | None = None
        ok = ok_lines(fs.src, fs.tree) if "money-ok" in fs.src else set()
        for n in walk(fs.tree):
            if not (isinstance(n, ast.Call) and isinstance(n.func, ast.Name)):
                continue
            is_float = n.func.id == "float" and len(n.args) == 1
            is_round2 = n.func.id == "round" and len(n.args) == 2 and isinstance(n.args[1], ast.Constant) and \
                n.args[1].value == 2
            if not (is_float or is_round2):
                continue
            hit = _money_ref(n.args[0])
            if not hit:
                parent = _parents(fs.tree) if parent is None else parent
                p = parent.get(id(n))
                if isinstance(p, ast.Dict):
                    hit = any(is_money(t) for t in _target_names(n, parent))
                elif isinstance(p, ast.Assign):
                    hit = any(isinstance(t, ast.Name) and is_money(t.id) for t in p.targets)
            if hit and not _excused(n, ok):
                out.append(f"{fs.rel}:{n.lineno} {'float(' if is_float else 'round(, 2)'}")
    return out


# ── Spesifikasi koleksi sen (services/_money/spec.py → MONEY_SPEC: {koleksi: CollSpec}) ─────────────────────────
_SPEC_ORDER = ("version", "scalars", "arrays", "zero_default")


class SpecDynamic(Exception):
    """MONEY_SPEC tidak bisa dibaca statis (dibangun dinamis) → coba impor."""


def _callee(f) -> str:
    return f.attr if isinstance(f, ast.Attribute) else (f.id if isinstance(f, ast.Name) else "")


def _base_field(name: str) -> str:
    return name[:-len(SEN_SUFFIX)] if name.endswith(SEN_SUFFIX) else name


def spec_static(src: str) -> dict[str, set[str]]:
    """MONEY_SPEC dibaca dari AST: dict literal (boleh `**` gabungan & nama konstanta modul) berisi
    `CollSpec(version, scalars, arrays, zero_default)` (posisional mengikuti urutan field kelas CollSpec bila
    didefinisikan di modul, atau kata kunci). → {koleksi: {path rupiah}} — skalar `f`, array `arr.f`."""
    tree = ast.parse(src)
    top: dict[str, ast.AST] = {}
    order = list(_SPEC_ORDER)
    for n in tree.body:
        if isinstance(n, ast.Assign) and len(n.targets) == 1 and isinstance(n.targets[0], ast.Name):
            top[n.targets[0].id] = n.value
        elif isinstance(n, ast.AnnAssign) and isinstance(n.target, ast.Name) and n.value is not None:
            top[n.target.id] = n.value
        elif isinstance(n, ast.ClassDef) and n.name == "CollSpec":
            got = [s.target.id for s in n.body if isinstance(s, ast.AnnAssign) and isinstance(s.target, ast.Name)]
            order = got or order
    if "MONEY_SPEC" not in top:
        raise SpecDynamic("MONEY_SPEC bukan penugasan tingkat modul")

    def val(node, depth=0):
        while isinstance(node, ast.Name) and node.id in top and depth < 8:
            node, depth = top[node.id], depth + 1
        return node

    def strs(node, depth=0) -> tuple:
        node = val(node)
        if depth > 8:
            raise SpecDynamic("terlalu dalam")
        if isinstance(node, ast.Constant) and node.value is None:
            return ()
        if isinstance(node, (ast.Tuple, ast.List, ast.Set)):
            out = []
            for e in node.elts:
                if isinstance(e, ast.Starred):
                    out.extend(strs(e.value, depth + 1))
                elif _str(val(e)) is not None:
                    out.append(_str(val(e)))
                else:
                    raise SpecDynamic(f"nama field tak literal (baris {e.lineno})")
            return tuple(out)
        if isinstance(node, ast.BinOp) and isinstance(node.op, (ast.Add, ast.BitOr)):
            return strs(node.left, depth + 1) + strs(node.right, depth + 1)
        if isinstance(node, ast.Call) and _callee(node.func) in ("tuple", "list", "set", "frozenset") and \
                len(node.args) <= 1 and not node.keywords:
            return strs(node.args[0], depth + 1) if node.args else ()
        raise SpecDynamic(f"daftar field tak literal (baris {getattr(node, 'lineno', '?')})")

    def arrays(node, depth=0) -> dict:
        node = val(node)
        if depth > 8:
            raise SpecDynamic("terlalu dalam")
        if isinstance(node, ast.Constant) and node.value is None:
            return {}
        if isinstance(node, ast.Dict):
            out = {}
            for k, v in zip(node.keys, node.values):
                if k is None:
                    out.update(arrays(v, depth + 1))
                elif _str(val(k)) is not None:
                    out[_str(val(k))] = strs(v)
                else:
                    raise SpecDynamic(f"nama array tak literal (baris {k.lineno})")
            return out
        if isinstance(node, ast.Call) and _callee(node.func) in ("dict", "MappingProxyType") and \
                all(kw.arg for kw in node.keywords) and len(node.args) <= 1:
            out = arrays(node.args[0], depth + 1) if node.args else {}
            out.update({kw.arg: strs(kw.value) for kw in node.keywords})
            return out
        raise SpecDynamic(f"arrays tak literal (baris {getattr(node, 'lineno', '?')})")

    def coll_spec(node) -> set[str]:
        node = val(node)
        if not (isinstance(node, ast.Call) and _callee(node.func) == "CollSpec"):
            raise SpecDynamic(f"nilai MONEY_SPEC bukan CollSpec(...) (baris {getattr(node, 'lineno', '?')})")
        args = {}
        for i, a in enumerate(node.args):
            if isinstance(a, ast.Starred) or i >= len(order):
                raise SpecDynamic("argumen CollSpec tak dikenali")
            args[order[i]] = a
        for kw in node.keywords:
            if kw.arg is None:
                raise SpecDynamic("argumen CollSpec **dinamis")
            args[kw.arg] = kw.value
        paths = {_base_field(f) for f in (strs(args["scalars"]) if "scalars" in args else ())}
        for arr, subs in (arrays(args["arrays"]) if "arrays" in args else {}).items():
            paths |= {f"{arr}.{_base_field(s)}" for s in subs}
        return paths

    def spec_dict(node, depth=0) -> dict:
        node = val(node)
        if depth > 8:
            raise SpecDynamic("terlalu dalam")
        if isinstance(node, ast.Dict):
            out = {}
            for k, v in zip(node.keys, node.values):
                if k is None:
                    out.update(spec_dict(v, depth + 1))
                elif _str(val(k)) is not None:
                    out[_str(val(k))] = coll_spec(v)
                else:
                    raise SpecDynamic(f"nama koleksi tak literal (baris {k.lineno})")
            return out
        if isinstance(node, ast.Call) and _callee(node.func) in ("dict", "MappingProxyType") and \
                len(node.args) <= 1 and all(kw.arg for kw in node.keywords):
            out = spec_dict(node.args[0], depth + 1) if node.args else {}
            out.update({kw.arg: coll_spec(kw.value) for kw in node.keywords})
            return out
        raise SpecDynamic(f"MONEY_SPEC tak literal (baris {getattr(node, 'lineno', '?')})")

    return spec_dict(top["MONEY_SPEC"])


_SPEC_IMPORT = """import json, sys
sys.path.insert(0, sys.argv[1])
from services._money.spec import MONEY_SPEC
out = {}
for coll, s in dict(MONEY_SPEC).items():
    p = set(getattr(s, "scalars", ()) or ())
    for arr, subs in dict(getattr(s, "arrays", {}) or {}).items():
        p |= {arr + "." + x for x in subs}
    out[coll] = sorted(p)
print(json.dumps(out))
"""


def spec_import(backend: str) -> dict[str, set[str]]:
    """Cadangan bila MONEY_SPEC dibangun dinamis: impor modulnya di proses terpisah (efek samping impor terisolasi)."""
    env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1")
    env.pop("PYTHONPATH", None)          # hanya backend yang diperiksa (bukan paket `services` lain di path)
    r = subprocess.run([sys.executable, "-c", _SPEC_IMPORT, backend], cwd=backend, capture_output=True, text=True,
                       timeout=60, env=env)
    if r.returncode != 0:
        raise RuntimeError((r.stderr.strip().splitlines() or ["impor gagal"])[-1][:200])
    raw = json.loads(r.stdout.strip().splitlines()[-1])
    return {c: {".".join(_base_field(x) for x in p.split(".")) for p in ps} for c, ps in raw.items()}


def load_money_spec(backend: str | None = None) -> tuple[dict[str, set[str]], list[str]]:
    """→ ({koleksi sen: {path rupiah}}, galat). Berkas tidak ada → ({}, []) (belum ada koleksi sen → G17/G18 = 0).
    Berkas ada tetapi tidak terbaca (statis maupun impor) → galat dilaporkan sebagai pelanggaran (fail-closed)."""
    backend = backend or BACKEND
    path = os.path.join(backend, *SPEC_REL.split("/"))
    if not os.path.exists(path):
        return {}, []
    try:
        src = open(path, encoding="utf-8", errors="replace").read()
        return spec_static(src), []
    except (SpecDynamic, SyntaxError) as e:
        why = str(e)
    try:
        return spec_import(backend), []
    except Exception as e:  # noqa: BLE001 — galat apa pun = spesifikasi tak terbaca → pelanggaran, bukan 0 diam-diam
        return {}, [f"{SPEC_REL}: MONEY_SPEC tidak terbaca (statis: {why}; impor: {e})"]


# ── G17 / G18: situs tulis & baca koleksi sen ────────────────────────────────────────────────────────────────────
_CMP = ("$gt", "$gte", "$lt", "$lte")
_SEN_WRITE_KEYS = ("$set", "$setOnInsert", "$max", "$min", "$push", "$addToSet")
_SEN_INC_KEYS = ("$inc", "$mul")
_READ_OPS = {"find", "find_one", "count_documents", "distinct", "delete_one", "delete_many", "find_one_and_delete"}
_PRECISE_HELPERS = {"dual", "sen_field", "inc_pipeline"}   # dilacak tepat oleh pemindai (bukan pembungkus tepercaya)
_DOC_PASS = {"dict", "copy", "deepcopy", "model_dump", "list", "sorted"}   # dokumen diteruskan dari argumennya
_DB_READS = {"find_one", "find_one_and_update", "find_one_and_replace", "find_one_and_delete", "to_list", "find",
             "load_scoped"}       # dokumen tersimpan (sudah berpasangan) yang dimodifikasi lalu ditulis ulang


def _np(path: str) -> str:
    """Path normal tanpa operator posisional/indeks: `lines.$.dr` / `lines.0.dr` / `lines[].dr` → `lines.dr`."""
    return ".".join(p for p in norm_path(path).split(".") if p and not p.isdigit())


def _money_imports(tree) -> tuple[set[str], set[str]]:
    """Nama yang diimpor dari `core.money` / `services._money*` (fungsi) dan alias modulnya."""
    funcs, mods = set(), set()
    for n in walk(tree):
        if isinstance(n, ast.ImportFrom) and n.module and not n.level:
            if n.module == "core.money" or n.module.startswith("services._money"):
                funcs |= {a.asname or a.name for a in n.names}
            elif n.module == "core":
                mods |= {a.asname or a.name for a in n.names if a.name == "money"}
            elif n.module == "services":
                mods |= {a.asname or a.name for a in n.names if a.name == "_money"}
        elif isinstance(n, ast.Import):
            for a in n.names:
                if a.asname and (a.name == "core.money" or a.name.startswith("services._money")):
                    mods.add(a.asname)       # `import core.money` tanpa alias → dikenali dari nama bertitik
    return funcs, mods


def _dotted(f) -> str:
    parts = []
    while isinstance(f, ast.Attribute):
        parts.append(f.attr)
        f = f.value
    if isinstance(f, ast.Name):
        parts.append(f.id)
        return ".".join(reversed(parts))
    return ""


class _SenFile:
    """Satu berkas yang menyentuh koleksi sen: FileScan + konteks pembantu uang & pengecualian."""

    def __init__(self, fs):
        self.fs = fs
        self.funcs, self.mods = _money_imports(fs.tree)
        self.ok = ok_lines(fs.src, fs.tree) if "money-ok" in fs.src else set()

    def trusted(self, call) -> bool:
        """Panggilan pembungkus tulis-ganda dari core.money / services._money (selain pembantu yang dilacak tepat)."""
        f = call.func
        name = _callee(f)
        if name in _PRECISE_HELPERS:
            return False
        if isinstance(f, ast.Name):
            return f.id in self.funcs
        dotted = _dotted(f)
        return bool(dotted) and (dotted.startswith(("core.money.", "services._money.")) or
                                 dotted.split(".")[0] in self.mods | self.funcs)

    def doc_calls(self, e, sc, depth=0):
        """Panggilan di POSISI DOKUMEN (dokumen itu sendiri, `**spread`, nilai operator update, elemen pipeline/list,
        nilai yang ditugaskan ke variabel dokumen) — bukan nilai field."""
        if e is None or depth > 6:
            return
        if isinstance(e, ast.Await):
            yield from self.doc_calls(e.value, sc, depth + 1)
        elif isinstance(e, ast.Call):
            yield e
            if _callee(e.func) in _DOC_PASS:
                for a in list(e.args) + [kw.value for kw in e.keywords if kw.arg is None]:
                    yield from self.doc_calls(a, sc, depth + 1)
                if isinstance(e.func, ast.Attribute):
                    yield from self.doc_calls(e.func.value, sc, depth + 1)
        elif isinstance(e, ast.Dict):
            for k, v in zip(e.keys, e.values):
                if k is None or (_str(k) or "").startswith("$"):
                    yield from self.doc_calls(v, sc, depth + 1)
        elif isinstance(e, (ast.List, ast.Tuple)):
            for x in e.elts:
                yield from self.doc_calls(x.value if isinstance(x, ast.Starred) else x, sc, depth + 1)
        elif isinstance(e, (ast.ListComp, ast.GeneratorExp)):
            yield from self.doc_calls(e.elt, sc, depth + 1)
        elif isinstance(e, ast.BinOp):
            yield from self.doc_calls(e.left, sc, depth + 1)
            yield from self.doc_calls(e.right, sc, depth + 1)
        elif isinstance(e, ast.IfExp):
            yield from self.doc_calls(e.body, sc, depth + 1)
            yield from self.doc_calls(e.orelse, sc, depth + 1)
        elif isinstance(e, ast.BoolOp):                # `**(extra or {})`
            for v in e.values:
                yield from self.doc_calls(v, sc, depth + 1)
        elif isinstance(e, ast.Name):
            assigned = sc.lookup("assigns", e.id)
            vals = [v for v in assigned + sc.lookup("updates", e.id) if not isinstance(v, TupleItem)]
            for v in vals:
                yield from self.doc_calls(v, sc, depth + 1)
            if not assigned and not vals and not sc.lookup("subkeys", e.id):
                args = list(self.fs._param_args(e.id, sc))
                for a, csc in args:
                    yield from self.doc_calls(a, csc, depth + 1)
                if not args:
                    yield e           # parameter/impor/variabel loop: isi dokumen tak terlacak

    def opaque(self, e, sc) -> tuple[bool, list[str]]:
        """(ada pembungkus tepercaya, [fungsi luar modul / nama tak terlacak di posisi dokumen])."""
        trusted, outside = False, []
        for c in self.doc_calls(e, sc):
            if isinstance(c, ast.Name):
                outside.append(c.id)
                continue
            name = _callee(c.func)
            if self.trusted(c):
                trusted = True
            elif name in _PRECISE_HELPERS or name in _DOC_PASS or name in _DB_READS or \
                    (isinstance(c.func, ast.Name) and c.func.id in self.fs.funcs) or \
                    (isinstance(c.func, ast.Subscript)):
                continue      # dilacak fields() / salinan dokumen tersimpan (pasangan f & f_sen ikut tersalin)
            else:
                outside.append(name or "?")
        return trusted, outside


def _pair_issues(written: dict[str, list], paths: set[str]) -> list[str]:
    out = []
    containers = {p.rsplit(".", 1)[0] for p in paths if "." in p}
    for p in sorted(paths):
        s = p + SEN_SUFFIX
        if p in written and s not in written:
            out.append(f"{p} tanpa {s}")
        elif s in written and p not in written:
            out.append(f"{s} tanpa cermin {p}")
    for c in sorted(containers):
        if c in written and not any(w.startswith(c + ".") for w in written):
            vals = written[c]
            if not all(isinstance(v, (ast.List, ast.Tuple)) and not v.elts for v in vals):
                out.append(f"isi array {c} tak terlacak")
    return out


# G19 (F8 bertahap, ADR-0015): referensi sisi-Mongo ke CERMIN rupiah koleksi sen di luar G18 — server MongoDB membaca
# cermin tersimpan (hidrasi `core/money_guard` hanya berlaku pada dokumen hasil baca di aplikasi).
_STAGE_RESHAPE = {"$group", "$project", "$replaceRoot", "$replaceWith", "$facet", "$bucket", "$bucketAuto",
                  "$sortByCount", "$count", "$unionWith"}
_CURSOR_CHAIN = {"sort", "skip", "limit", "batch_size", "hint", "max_time_ms", "allow_disk_use", "collation",
                 "comment", "where", "max", "min"}


def _g19_base(path: str) -> str:
    """`paid.$in` / `$and[].paid` / `lines.$elemMatch.dr` / `lines.0.dr` → path field tanpa operator/indeks."""
    return ".".join(s.replace("[]", "") for s in path.split(".")
                    if s and not s.startswith("$") and not s.replace("[]", "").isdigit())


def _cmp_field(path: str) -> str | None:
    """`total.$gte` / `$and[].total.$lt` / `lines.$elemMatch.dr.$gt` → field yang dibandingkan (None bila bukan)."""
    segs = path.split(".")
    idx = next((i for i, s in enumerate(segs) if s in _CMP), None)
    if idx is None:
        return None
    return ".".join(s.replace("[]", "") for s in segs[:idx] if s and not s.startswith("$") and not s.isdigit()) or None


class SenScan:
    """Pemindai G17/G18 untuk koleksi di MONEY_SPEC."""

    def __init__(self, spec: dict[str, set[str]]):
        self.spec = spec
        self.g17: dict[str, list[str]] = {}
        self.g18: dict[str, list[str]] = {}
        self.g19: dict[str, list[str]] = {}

    def _add(self, gate: dict, sf: _SenFile, node, coll: str, issue: str):
        if _excused(node, sf.ok):
            return
        key = f"{sf.fs.rel}:{node.lineno} {coll}"
        if issue not in gate.setdefault(key, []):
            gate[key].append(issue)

    # tulis dokumen utuh (insert/replace/bulk InsertOne/ReplaceOne)
    def doc_site(self, sf: _SenFile, sc, node, coll, docs):
        fs, paths = sf.fs, self.spec[coll]
        written: dict[str, list] = defaultdict(list)
        issues = []
        for d in docs:
            if d is None:
                issues.append("dokumen tak terlacak")
                continue
            trusted, outside = sf.opaque(d, sc)
            if trusted:
                return
            got = 0
            for p, v in fs.fields(d, sc):
                written[_np(p)].append(v)
                got += 1
            if outside or not got:
                issues.append("dokumen tak terlacak" + (f" ({', '.join(sorted(set(outside)))})" if outside else ""))
        for i in issues + _pair_issues(written, paths):
            self._add(self.g17, sf, node, coll, i)

    # update (dokumen operator atau pipeline)
    def update_site(self, sf: _SenFile, sc, node, coll, upd):
        fs, paths = sf.fs, self.spec[coll]
        if upd is None:
            return
        trusted, outside = sf.opaque(upd, sc)
        if trusted:
            return
        written: dict[str, list] = defaultdict(list)
        issues = [f"update tak terlacak ({', '.join(sorted(set(outside)))})"] if outside else []
        sen_paths = paths | {p + SEN_SUFFIX for p in paths}
        parts = [upd.value if isinstance(upd, ast.Await) else upd]
        if isinstance(upd, ast.Name):
            assigned = [v for v in sc.lookup("assigns", upd.id) if not isinstance(v, TupleItem)]
            if any(isinstance(v, (ast.List, ast.Tuple, ast.BinOp)) or _helper_arg(v, "inc_pipeline") is not None
                   for v in assigned):
                parts = assigned          # pipeline update yang dibangun di variabel
        for part in parts:
            for kind, item in self._update_items(part):
                if kind == "helper":           # inc_pipeline("f", d) → menulis f & f_sen bersamaan
                    f = _np(_helper_arg(item, "inc_pipeline") or "")
                    written[f].append(item)
                    written[f + SEN_SUFFIX].append(item)
                    continue
                ops: dict[str, ast.AST] = {}
                subs: list[tuple[str, str, ast.AST]] = []
                for p, v in fs.fields(item, sc):
                    op, _, rest = p.partition(".")
                    if not op.startswith("$"):
                        continue
                    if rest:
                        subs.append((op, rest, v))
                    else:
                        ops[op] = v
                for op, v in ops.items():      # nilai operator berupa panggilan (`{"$set": money.dual(...)}`)
                    if not any(o == op for o, _r, _v in subs) and isinstance(v, (ast.Call, ast.Await)):
                        subs.extend((op, p2, v2) for p2, v2 in fs.fields(v, sc))
                for op, rest, v in subs:
                    f = _np(rest)
                    if op in _SEN_INC_KEYS and f in sen_paths:
                        issues.append(f"{op} pada {f} (pakai money.inc_pipeline)")
                    elif op in _SEN_WRITE_KEYS or (kind == "pipe" and op == "$addFields"):
                        written[f].append(v)
                for op, v in ops.items():
                    if any(o == op for o, _r, _v in subs) or op not in _SEN_WRITE_KEYS + _SEN_INC_KEYS + ("$addFields",):
                        continue
                    if not (isinstance(v, ast.Dict) and not v.keys):
                        issues.append(f"update tak terlacak ({op})")
        for i in issues + _pair_issues(written, paths):
            self._add(self.g17, sf, node, coll, i)

    @staticmethod
    def _update_items(part):
        if isinstance(part, (ast.List, ast.Tuple)):
            for s in part.elts:
                s = s.value if isinstance(s, ast.Starred) else s
                if _helper_arg(s, "inc_pipeline") is not None:
                    yield "helper", s
                elif isinstance(s, (ast.List, ast.Tuple, ast.BinOp)):
                    yield from SenScan._update_items(s)
                else:
                    yield "pipe", s
        elif isinstance(part, ast.BinOp) and isinstance(part.op, ast.Add):
            yield from SenScan._update_items(part.left)
            yield from SenScan._update_items(part.right)
        elif _helper_arg(part, "inc_pipeline") is not None:
            yield "helper", part
        else:
            yield "doc", part

    # G18: perbandingan pada field rupiah di filter/$match (+ G19: kesamaan/$in/$exists/$ne/... pada cermin)
    def filter_site(self, sf: _SenFile, sc, node, coll, flt):
        if flt is None:
            return
        paths = self.spec[coll]
        for p, v in sf.fs.fields(flt, sc):
            f = _cmp_field(p)
            if f in paths:
                self._add(self.g18, sf, node, coll, f"perbandingan {p.rsplit('.', 1)[-1]} pada {f} (pakai {f}_sen)")
                continue
            base = _g19_base(p)
            if base not in paths:
                continue
            last = p.rsplit(".", 1)[-1]
            if last.startswith("$"):
                if last not in _CMP:
                    self._add(self.g19, sf, node, coll, f"filter {last} pada {base} (pakai {base}_sen)")
            elif not (isinstance(v, ast.Dict) and any((_str(k) or "").startswith("$") for k in v.keys)):
                self._add(self.g19, sf, node, coll, f"filter kesamaan pada {base} (pakai {base}_sen)")
        for part in sf.fs.resolve(flt, sc):
            self._expr_cmp(sf, node, coll, part)

    def _expr_cmp(self, sf, node, coll, part, where: str = "$expr", *, g19: bool = True):
        """G18: `$sum`/perbandingan `$gt/$gte/$lt/$lte` pada `$<cermin>`. G19 (bila `g19`): referensi `$<cermin>` lain
        di ekspresi yang sama (`$eq`, `$cond`, `$in`, ...)."""
        paths = self.spec[coll]
        for d in (n for n in walk(part) if isinstance(n, ast.Dict)):
            for k, v in zip(d.keys, d.values):
                key = _str(k)
                if key in _CMP and isinstance(v, (ast.List, ast.Tuple)):
                    for r in sorted(_refs(v) & paths):
                        self._add(self.g18, sf, node, coll, f"perbandingan {key} pada ${r} (pakai {r}_sen)")
                elif key == "$sum":
                    for r in sorted(_refs(v) & paths):
                        self._add(self.g18, sf, node, coll, f"$sum ${r} (pakai {r}_sen)")
        if g19:
            self._g19_refs(sf, node, coll, part, where)

    def _g19_refs(self, sf, node, coll, part, where: str, shadow: frozenset = frozenset()):
        """G19: `"$<cermin>"` di luar konteks G18 (`$sum`, `$gt/$gte/$lt/$lte` — sudah dihitung G18)."""
        paths = self.spec[coll]
        skip: set[int] = set()
        for d in (n for n in walk(part) if isinstance(n, ast.Dict)):
            for k, v in zip(d.keys, d.values):
                key = _str(k)
                if (key in _CMP and isinstance(v, (ast.List, ast.Tuple))) or key == "$sum":
                    skip |= {id(x) for x in walk(v)}
        for n in walk(part):
            if isinstance(n, ast.Constant) and id(n) not in skip:
                for x in sorted((_refs(n) & paths) - shadow):
                    self._add(self.g19, sf, node, coll, f"referensi ${x} di {where} (pakai {x}_sen)")

    def aggregate_site(self, sf: _SenFile, sc, node, coll, pipeline):
        for part in sf.fs.resolve(pipeline if pipeline is not None else node, sc):
            self._expr_cmp(sf, node, coll, part, g19=False)
            if isinstance(part, (ast.List, ast.Tuple)):
                self._stages(sf, node, coll, part.elts)
            elif isinstance(part, ast.Dict):
                self._stages(sf, node, coll, [part])
            for d in (n for n in walk(part) if isinstance(n, ast.Dict)):
                for k, v in zip(d.keys, d.values):
                    if _str(k) == "$match":
                        self.filter_site(sf, sc, node, coll, v)

    def _stages(self, sf, node, coll, stages):
        """G19 per tahap pipeline, berurutan. Setelah tahap pembentuk ulang (`$group/$project/$replaceRoot/...`) nama
        field adalah hasil hitung (bukan cermin tersimpan) → G19 berhenti. `$addFields/$set` mendefinisikan ulang nama
        (mis. cermin dari `$divide` sen) → tahap sesudahnya tidak dihitung untuk nama itu. `$match` → filter_site."""
        paths = self.spec[coll]
        shadow: set[str] = set()
        for st in stages:
            st = st.value if isinstance(st, ast.Starred) else st
            if not isinstance(st, ast.Dict):
                continue
            reshaped = False
            for k, v in zip(st.keys, st.values):
                op = _str(k) or "pipeline"
                if op == "$match":
                    continue
                if op == "$sort" and isinstance(v, ast.Dict):
                    for kk in v.keys:
                        f = _g19_base(_str(kk) or "")
                        if f in paths and f not in shadow:
                            self._add(self.g19, sf, node, coll, f"$sort pada {f} (pakai {f}_sen)")
                if op == "$project" and isinstance(v, (ast.Dict, ast.List)):
                    self._projection(sf, node, coll, v, "$project", frozenset(shadow))
                self._g19_refs(sf, node, coll, v, op, frozenset(shadow))
                if op in ("$addFields", "$set") and isinstance(v, ast.Dict):
                    shadow |= {_g19_base(_str(kk)) for kk in v.keys if _str(kk)}
                reshaped = reshaped or op in _STAGE_RESHAPE
            if reshaped:
                return

    # G19: proyeksi yang menyertakan cermin tanpa `_sen`-nya (hidrasi tidak bisa jalan) & sort pada cermin
    def _projection(self, sf, node, coll, proj, where: str = "proyeksi", shadow=frozenset()):
        paths = self.spec[coll]
        if isinstance(proj, (ast.List, ast.Tuple)):
            keys = {_g19_base(_str(e)) for e in proj.elts if _str(e)}
        elif isinstance(proj, ast.Dict):
            keys, inclusion = set(), False
            for k, v in zip(proj.keys, proj.values):
                key = _str(k)
                if not key or key == "_id":
                    continue
                if isinstance(v, ast.Constant):
                    if v.value not in (0, False):
                        inclusion = True
                        keys.add(_g19_base(key))
                else:                       # $project: nilai hitung = field BARU (referensinya dihitung _g19_refs);
                    inclusion = True        # find: {"lines": {"$elemMatch"/"$slice": ..}} = baris utuh (sen ikut)
                    if where != "$project":
                        keys.add(_g19_base(key))
            if not inclusion:
                return                                         # proyeksi pengecualian: pasangan ikut utuh
        else:
            return

        def covered(p: str) -> bool:
            parts = p.split(".")
            return any(".".join(parts[:i]) in keys for i in range(1, len(parts))) or (p + SEN_SUFFIX) in keys
        for p in sorted(keys & paths - set(shadow)):
            if not covered(p):
                self._add(self.g19, sf, node, coll, f"{where} {p} tanpa {p}{SEN_SUFFIX} (hidrasi dari sen tidak jalan)")

    def _sort_keys(self, sf, node, coll, arg):
        paths = self.spec[coll]
        if arg is None:
            return
        keys = []
        if _str(arg):
            keys = [_str(arg)]
        elif isinstance(arg, (ast.List, ast.Tuple)):
            for e in arg.elts:
                if isinstance(e, (ast.Tuple, ast.List)) and e.elts and _str(e.elts[0]):
                    keys.append(_str(e.elts[0]))
                elif _str(e):
                    keys.append(_str(e))
        for k in keys:
            f = _g19_base(k)
            if f in paths:
                self._add(self.g19, sf, node, coll, f"sort pada {f} (pakai {f}_sen)")

    def _cursor_coll(self, fs, e, sc, depth=0):
        """Koleksi asal kursor: `db.x.find(...).sort(...)`, `cur = db.x.find(...); cur.sort(...)`."""
        if depth > 6 or e is None:
            return None
        if isinstance(e, ast.Call) and isinstance(e.func, ast.Attribute):
            if e.func.attr == "find":
                return fs.coll_of(e.func.value, sc)
            if e.func.attr in _CURSOR_CHAIN:
                return self._cursor_coll(fs, e.func.value, sc, depth + 1)
            return None
        if isinstance(e, ast.Name):
            for v in sc.lookup("assigns", e.id)[:3]:
                if not isinstance(v, TupleItem):
                    c = self._cursor_coll(fs, v, sc, depth + 1)
                    if c:
                        return c
        return None

    def scan(self, fs):
        if not any(c in fs.src for c in self.spec):
            return
        sf = _SenFile(fs)
        for fn, sc in fs.scopes:
            calls = [n for n in walk(fn) if isinstance(n, ast.Call)]
            bulk = set()
            for c in calls:
                if not isinstance(c.func, ast.Attribute):
                    continue
                op = c.func.attr
                if op == "sort":                                  # G19: kursor.sort("<cermin>")
                    coll = self._cursor_coll(fs, c.func.value, sc)
                    if coll in self.spec:
                        self._sort_keys(sf, c, coll, _arg(c, 0, "key_or_list"))
                    continue
                if op not in WRITE_DOC_OPS and op not in UPDATE_OPS and op not in _READ_OPS and \
                        op not in ("insert_many", "bulk_write", "aggregate"):
                    continue
                coll = fs.coll_of(c.func.value, sc)
                if coll not in self.spec:
                    continue
                if op in ("find", "find_one", "find_one_and_delete", "find_one_and_update", "find_one_and_replace"):
                    pi = 1 if op in ("find", "find_one", "find_one_and_delete") else 2
                    proj = _arg(c, pi, "projection")
                    if proj is not None:
                        self._projection(sf, c, coll, proj)
                    self._sort_keys(sf, c, coll, _arg(c, 99 if op in ("find", "find_one") else pi + 1, "sort"))
                if op == "distinct":
                    key = _str(_arg(c, 0, "key"))
                    if key and _g19_base(key) in self.spec[coll]:
                        self._add(self.g19, sf, c, coll, f"distinct pada {_g19_base(key)} (pakai {_g19_base(key)}_sen)")
                if op in WRITE_DOC_OPS:
                    self.doc_site(sf, sc, c, coll,
                                  [_arg(c, WRITE_DOC_OPS[op], "document" if op == "insert_one" else "replacement")])
                elif op == "insert_many":
                    docs = list(fs.docs_of(_arg(c, 0, "documents"), sc))
                    self.doc_site(sf, sc, c, coll, docs or [None])
                elif op in UPDATE_OPS:
                    self.filter_site(sf, sc, c, coll, _arg(c, 0, "filter"))
                    self.update_site(sf, sc, c, coll, _arg(c, 1, "update"))
                elif op == "bulk_write":
                    bulk.add(coll)
                elif op == "aggregate":
                    self.aggregate_site(sf, sc, c, coll, _arg(c, 0, "pipeline"))
                else:
                    self.filter_site(sf, sc, c, coll, _arg(c, 1, "filter") if op == "distinct" else _arg(c, 0, "filter"))
            for c in calls:
                if not (bulk and isinstance(c.func, ast.Name) and c.func.id in BULK_CTORS):
                    continue
                for coll in sorted(bulk):
                    if BULK_CTORS[c.func.id] == "update":
                        self.filter_site(sf, sc, c, coll, _arg(c, 0, "filter"))
                        self.update_site(sf, sc, c, coll, _arg(c, 1, "update"))
                    else:
                        self.doc_site(sf, sc, c, coll,
                                      [_arg(c, 0 if BULK_CTORS[c.func.id] == "doc" else 1, "document")])

    def lists(self) -> tuple[list[str], list[str]]:
        return ([f"{k}: {'; '.join(v)}" for k, v in sorted(self.g17.items())],
                [f"{k}: {'; '.join(v)}" for k, v in sorted(self.g18.items())])

    def list19(self) -> list[str]:
        return [f"{k}: {'; '.join(v)}" for k, v in sorted(self.g19.items())]


def _is_100(n) -> bool:
    return isinstance(n, ast.Constant) and type(n.value) in (int, float) and n.value == 100


def sen_arith_sites(files) -> list[str]:
    """G18 (konversi manual): `x_sen / 100`, `x * 100` ke `*_sen`, `int(round(uang * 100))` di luar core/money.py —
    pakai money.from_cents / to_cents / cents_to_float. Persentase `nominal * tarif / 100` bukan konversi sen (G16 /
    money.pct). Satu entri per baris."""
    out = {}
    for fs in files:
        if fs.rel == MONEY_CORE or not fs.rel.startswith(tuple(d + "/" for d in SEN_SCAN)) or "100" not in fs.src:
            continue
        parent: dict | None = None
        ok = ok_lines(fs.src, fs.tree) if "money-ok" in fs.src else set()
        for n in walk(fs.tree):
            why = None
            if isinstance(n, ast.BinOp) and isinstance(n.op, (ast.Mult, ast.Div, ast.FloorDiv)):
                other = n.left if _is_100(n.right) else (n.right if isinstance(n.op, ast.Mult) and _is_100(n.left)
                                                         else None)
                if other is not None:
                    parent = _parents(fs.tree) if parent is None else parent
                if other is not None and any(s.endswith(SEN_SUFFIX) for s in list(_names(other)) +
                                             _target_names(n, parent)):
                    why = "konversi sen manual (pakai money.from_cents/to_cents)"
            elif isinstance(n, ast.Call) and isinstance(n.func, ast.Name) and n.func.id == "int" and n.args and \
                    isinstance(n.args[0], ast.Call) and _callee(n.args[0].func) == "round":
                inner = n.args[0]
                if any(isinstance(x, ast.BinOp) and isinstance(x.op, ast.Mult) and (_is_100(x.left) or _is_100(x.right))
                       for x in walk(inner)) and _money_ref(inner):
                    why = "int(round(uang * 100)) (pakai money.to_cents)"
            if why and not _excused(n, ok):
                out.setdefault(f"{fs.rel}:{n.lineno}", why)
    return [f"{k} {v}" for k, v in sorted(out.items())]


def sen_sites(files, spec: dict[str, set[str]], errors: list[str] | None = None,
              *, with_g19: bool = False) -> tuple[list[str], ...]:
    """→ (G17, G18) — atau (G17, G18, G19) bila `with_g19`. `files`: objek ber-atribut `rel`, `tree`, `src` (+ `path`)
    di SEN_SCAN.
    G17 = situs tulis koleksi sen yang tidak menulis-ganda lengkap (f tanpa f_sen, f_sen tanpa cermin f, `$inc`/`$mul`
    pada field uang tanpa money.inc_pipeline, dokumen/update/isi array tak terlacak) + galat spesifikasi.
    G18 = `$sum`/perbandingan `$gt/$gte/$lt/$lte` pada field rupiah lama koleksi sen + konversi sen manual.
    G19 = referensi sisi-Mongo lain ke cermin rupiah koleksi sen (F8 bertahap, ADR-0015): filter kesamaan/`$in`/`$ne`/
    `$exists`/..., `sort` (kursor, `sort=`, `$sort`), proyeksi yang menyertakan cermin tanpa `_sen`-nya, `distinct`,
    dan `"$<cermin>"` di tahap aggregate/`$expr` selain `$sum`/perbandingan G18."""
    scan = SenScan(spec)
    files = [f for f in files if f.rel != MONEY_CORE and f.rel.startswith(tuple(d + "/" for d in SEN_SCAN))]
    if spec:
        for f in files:
            if any(c in f.src for c in spec):
                scan.scan(f if isinstance(f, FileScan) else FileScan(getattr(f, "path", f.rel), f.rel, f.src, f.tree))
    g17, g18 = scan.lists()
    out = (sorted(list(errors or []) + g17), sorted(g18 + sen_arith_sites(files)))
    return out + (scan.list19(),) if with_g19 else out


# ── Gabungan ───────────────────────────────────────────────────────────────────────────────────────────────────────
def _git_head() -> str:
    try:
        return subprocess.run(["git", "rev-parse", "--short", "HEAD"], cwd=REPO, capture_output=True, text=True,
                              timeout=5).stdout.strip() or "?"
    except Exception:  # noqa: BLE001 — git opsional
        return "?"


def _categories(files: set[str], srcs: dict[str, str]) -> set[str]:
    out = set()
    for f in files:
        for label, rx in CATEGORIES:
            if rx.search(f):
                out.add(label)
        if "export_safe" in srcs.get(f, "") and not f.startswith("core/"):
            out.add("ekspor")
    return out


_IDENT = re.compile(r"[A-Za-z_$][\w$]*")


def _frontend_index() -> list[set[str]]:
    """Himpunan identifier/kunci per berkas frontend (nama field dicocokkan utuh, bukan substring)."""
    out = []
    for dp, _dn, fn in os.walk(FRONTEND_SRC):
        if "node_modules" in dp:
            continue
        for f in fn:
            if f.endswith((".js", ".jsx", ".ts", ".tsx")):
                with open(os.path.join(dp, f), encoding="utf-8", errors="replace") as fh:
                    out.append(set(_IDENT.findall(fh.read())))
    return out


def build(collections: list[str] | None = None, phase: str | None = None) -> dict:
    reg = _registry()
    files = [FileScan(p) for p in _py_files()]
    srcs = {fs.rel: fs.src for fs in files}
    writes, cond, index, inc_sites, sum_sites, unknown, unresolved = analyze(files)
    access = _collection_access()
    ai = ai_datasets()
    fe_words = _frontend_index()

    def fe_count(leaf: str) -> int:
        return sum(1 for w in fe_words if leaf in w)

    lit_cache: dict[tuple[str, str], bool] = {}

    def mentions(rel: str, leaf: str) -> bool:
        key = (rel, leaf)
        if key not in lit_cache:
            rx = re.compile(r"[\"'](?:\$?[\w$\[\]]+\.)*\$?" + re.escape(leaf) + r"[\"']")
            lit_cache[key] = bool(rx.search(srcs.get(rel, "")))
        return lit_cache[key]

    names = set(writes) | set(ai) | set(index) | {s["collection"] for s in sum_sites + inc_sites}
    result = {}
    for coll in sorted(names):
        if collections and coll not in collections:
            continue
        meta = reg.get(coll)
        fase = FASE.get(coll)
        if phase and fase != phase:
            continue
        fields: dict[str, dict] = {}

        def ensure(path):
            return fields.setdefault(norm_path(path), {"writers": defaultdict(set), "sum": [], "inc": [], "index": set(),
                                                      "cond": set(), "ai_dataset": []})

        for path, by_file in writes.get(coll, {}).items():
            if path.startswith("$") or not is_money(path, coll):
                continue
            f = ensure(path)
            for rel, ops in by_file.items():
                f["writers"][rel] |= ops
        for s in sum_sites:
            if s["collection"] == coll:
                for p in s["fields"]:
                    if is_money(p, coll):
                        ensure(p)["sum"].append(f"{s['file']}:{s['line']}")
        for s in inc_sites:
            if s["collection"] == coll:
                for p in s["fields"]:
                    if is_money(p, coll):
                        ensure(p)["inc"].append(f"{s['file']}:{s['line']}")
        for p, sites in index.get(coll, {}).items():
            if is_money(p, coll):
                ensure(p)["index"] |= sites
        for p, rels in cond.get(coll, {}).items():
            if is_money(p, coll):
                ensure(p)["cond"] |= rels
        for p, dss in ai.get(coll, {}).items():
            if is_money(p, coll):
                ensure(p)["ai_dataset"] = sorted(set(dss))
        # kontainer (`revenue_buckets`, `employees.allowances`) bukan nilai bila anaknya terdaftar
        for path in [p for p in fields if any(q.startswith(p + ".") for q in fields)]:
            del fields[path]
        if not fields:
            continue
        acc = access.get(coll, {"read": set(), "write": set()})
        accessors = acc["read"] | acc["write"]
        out_fields = {}
        for path in sorted(fields):
            f = fields[path]
            leaf = _leaf(path)
            writers = {r for r in f["writers"]}
            readers = {r for r in accessors if r not in writers and mentions(r, leaf)}
            app_files = {r for r in writers | readers if not r.startswith(TOOLING)} | \
                        {r for r in writers | readers if r.startswith("seed/")}
            cats = _categories(app_files | {s.split(":")[0] for s in f["sum"]}, srcs)
            if f["ai_dataset"]:
                cats.add("ai")
            app_writers = [r for r in f["writers"] if not r.startswith(TOOLING + ("seed/",))]
            sen_writers = {r for p, by in writes.get(coll, {}).items() if norm_path(p) == path + "_sen" for r in by}
            out_fields[path] = {
                "jenis": money_kind(path),
                # hanya ditulis seed demo (bukan kode aplikasi) & tidak dirujuk agregasi/AI/index: cek manual
                "hanya_seed": bool(f["writers"]) and not app_writers and not (f["sum"] or f["inc"] or f["index"]
                                                                              or f["cond"] or f["ai_dataset"]),
                "penulis": {r: sorted(ops) for r, ops in sorted(f["writers"].items())},
                # penulis cermin rupiah yang TIDAK (terlacak) menulis `<field>_sen` — kosong = semua tulis-ganda
                "penulis_tanpa_sen": sorted(set(f["writers"]) - sen_writers),
                "pembaca": sorted(readers),
                "sum": sorted(set(f["sum"])), "inc": sorted(set(f["inc"])), "kondisi": sorted(f["cond"]),
                "index": sorted(f["index"]), "ai_dataset": f["ai_dataset"], "kategori": sorted(cats),
                "frontend_berkas": fe_count(leaf),
            }
        result[coll] = {
            "terdaftar": meta is not None,
            "domain": getattr(meta, "domain", "?"),
            "legal_hold": bool(getattr(meta, "legal_hold", "")),
            "status": getattr(meta, "status", "?"),
            "fase": fase,
            "fields": out_fields,
            "berkas_akses": sorted(accessors),
            "dokumen_tak_terlacak": sorted(set(unresolved.get(coll, []))),
        }
    return {
        "commit": _git_head(),
        "fase": PHASES,
        "collections": result,
        "inc_sites": [s for s in inc_sites if s["collection"] in result and
                      any(is_money(p, s["collection"]) for p in s["fields"])],
        "sum_sites": [s for s in sum_sites if s["collection"] in result and
                      any(is_money(p, s["collection"]) for p in s["fields"])],
        "unknown_write_sites": sorted(set(unknown)),
        "money_collections_without_phase": sorted(c for c, v in result.items() if not v["fase"]),
    }


# ── Keluaran ───────────────────────────────────────────────────────────────────────────────────────────────────────
def _short(files, n=4) -> str:
    files = list(files)
    if not files:
        return "–"
    s = ", ".join(f"`{f}`" for f in files[:n])
    return s + (f" +{len(files) - n}" if len(files) > n else "")


def phase_summary(data: dict) -> dict:
    """Per fase: koleksi, field, berkas aplikasi penulis/pembaca (perkiraan ukuran PR, G14)."""
    out = {}
    for coll, c in data["collections"].items():
        ph = c["fase"] or "?"
        s = out.setdefault(ph, {"koleksi": [], "field": 0, "penulis": set(), "pembaca": set()})
        s["koleksi"].append(coll)
        s["field"] += len(c["fields"])
        for f in c["fields"].values():
            s["penulis"] |= {r for r in f["penulis"] if not r.startswith(TOOLING + ("seed/",))}
            s["pembaca"] |= {r for r in f["pembaca"] if not r.startswith(TOOLING + ("seed/",))}
    return out


def to_markdown(data: dict) -> str:
    cols = data["collections"]
    n_fields = sum(len(c["fields"]) for c in cols.values())
    L = [f"# Inventaris field uang (commit `{data['commit']}`)", "",
         "Dihasilkan `scripts/audit_data/money_fields.py` — jangan disunting tangan. ADR-0012, "
         "`docs/money/RENCANA_INTEGER_SEN.md`.", "",
         f"- Koleksi dengan field uang: **{len(cols)}** · pasangan (koleksi, field): **{n_fields}** · situs `$inc` uang: "
         f"**{len(data['inc_sites'])}** · situs `$sum` uang: **{len(data['sum_sites'])}** · "
         f"tulis ke koleksi tak terselesaikan (services/routers): **{len(data['unknown_write_sites'])}**",
         f"- Koleksi uang tanpa fase: **{len(data['money_collections_without_phase'])}** "
         f"{_short(data['money_collections_without_phase'], 20)}", "",
         "## Ringkasan per fase", "",
         "| Fase | Cakupan | Koleksi | Field | Berkas penulis | Berkas pembaca lain |", "|---|---|---|---|---|---|"]
    for ph, s in sorted(phase_summary(data).items()):
        L.append(f"| {ph} | {data['fase'].get(ph, '?')} | {len(s['koleksi'])} | {s['field']} | {len(s['penulis'])} | "
                 f"{len(s['pembaca'] - s['penulis'])} |")
    L += ["", "## Ringkasan per koleksi", "",
          "| Koleksi | Fase | Domain | Legal hold | Field | Penulis | `$sum` | `$inc` | Kategori |",
          "|---|---|---|---|---|---|---|---|---|"]
    for coll, c in cols.items():
        writers = {w for f in c["fields"].values() for w in f["penulis"]}
        cats = sorted({k for f in c["fields"].values() for k in f["kategori"]})
        L.append(f"| `{coll}` | {c['fase'] or '**?**'} | {c['domain']} | {'ya' if c['legal_hold'] else '–'} | "
                 f"{len(c['fields'])} | {len(writers)} | {sum(len(f['sum']) for f in c['fields'].values())} | "
                 f"{sum(len(f['inc']) for f in c['fields'].values())} | {', '.join(cats) or '–'} |")
    L += ["", "## Rincian per koleksi", ""]
    for coll, c in cols.items():
        L += [f"### `{coll}` — fase {c['fase'] or '?'}{' · legal hold' if c['legal_hold'] else ''}", ""]
        if c["dokumen_tak_terlacak"]:
            L += [f"Dokumen tulis yang isinya tidak terlacak (spread parameter/impor — periksa manual): "
                  f"{_short(c['dokumen_tak_terlacak'], 6)}", ""]
        L += ["| Field | Jenis | Penulis | Penulis tanpa `_sen` | Pembaca lain | `$sum` | `$inc` | Kondisi | Index | "
              "AI dataset | Kategori | FE |", "|---|---|---|---|---|---|---|---|---|---|---|---|"]
        for path, f in c["fields"].items():
            L.append(f"| `{path}`{' (seed)' if f['hanya_seed'] else ''} | {f['jenis']} | {_short(f['penulis'], 3)} | "
                     f"{_short(f['penulis_tanpa_sen'], 3)} | "
                     f"{_short(f['pembaca'], 3)} | "
                     f"{len(f['sum']) or '–'} | {len(f['inc']) or '–'} | {len(f['kondisi']) or '–'} | "
                     f"{len(f['index']) or '–'} | {', '.join(f['ai_dataset']) or '–'} | "
                     f"{', '.join(f['kategori']) or '–'} | {f['frontend_berkas']} |")
        L.append("")
    L += ["## Situs `$inc` / pipeline `$add` pada field uang", "", "| Situs | Koleksi | Operasi | Field |",
          "|---|---|---|---|"]
    for s in data["inc_sites"]:
        L.append(f"| `{s['file']}:{s['line']}` | `{s['collection']}` | {s['op']} | {', '.join(s['fields'])} |")
    L += ["", "## Situs agregasi `$sum` pada field uang", "", "| Situs | Koleksi | Field |", "|---|---|---|"]
    for s in data["sum_sites"]:
        L.append(f"| `{s['file']}:{s['line']}` | `{s['collection']}` | {', '.join(s['fields'])} |")
    if data["unknown_write_sites"]:
        L += ["", "## Tulis ke koleksi yang tidak terselesaikan (periksa manual)", ""]
        L += [f"- `{s}`" for s in data["unknown_write_sites"]]
    return "\n".join(L) + "\n"


def main(argv=None) -> int:
    try:
        return _main(argv)
    except BrokenPipeError:       # `| head`
        return 0


def _main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--format", choices=("md", "json"), default="md")
    ap.add_argument("--collection", action="append", help="batasi ke koleksi (boleh berulang)")
    ap.add_argument("--phase", choices=sorted(PHASES), help="batasi ke satu fase")
    ap.add_argument("--g16", action="store_true", help="gerbang G16: daftar situs aritmetika float uang")
    a = ap.parse_args(argv)
    if a.g16:
        sites = g16_sites([FileScan(p) for p in _py_files()])
        print(f"G16 aritmetika float pada field uang [services/ + routers/]: {len(sites)}")
        for s in sites:
            print("  " + s)
        return 0
    data = build(a.collection, a.phase)
    if a.format == "json":
        json.dump(data, sys.stdout, ensure_ascii=False, indent=1, sort_keys=True)
        print()
    else:
        sys.stdout.write(to_markdown(data))
    return 0


if __name__ == "__main__":
    sys.exit(main())
