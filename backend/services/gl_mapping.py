"""GL Mapping resolver — logical account name → actual coa_id.
Mapping stored in `system_settings` doc with key='gl_mapping'.
Missing keys raise so the issue is loud-and-early at journal time — as a 4xx (P0-12: the transaction is rejected and
nothing is written; the fix is in Keuangan › Buku Besar › Pemetaan Akun, not a server crash).
"""
import logging
from typing import Optional

from core.db import get_db
from core.exceptions import AuroraException

logger = logging.getLogger("aurora.gl_mapping")

_cache: dict | None = None
_cache_at: float = 0.0
_CACHE_TTL_S = 30  # SSOT-14: other workers pick up mapping changes within 30s


async def get_mapping() -> dict:
    """Returns flat dict logical_name → coa_id (cached)."""
    global _cache, _cache_at
    import time as _t
    if _cache is not None and _t.monotonic() - _cache_at < _CACHE_TTL_S:
        return _cache
    db = get_db()
    s = await db.system_settings.find_one({"key": "gl_mapping"})
    if not s or not s.get("value"):
        raise AuroraException(
            "Pemetaan akun (GL mapping) belum dikonfigurasi — isi di Keuangan › Buku Besar › Pemetaan Akun "
            "(tombol Isi Otomatis).",
            code="GL_MAPPING_MISSING", status_code=409,
        )
    _cache = s["value"]
    _cache_at = _t.monotonic()
    return _cache


async def resolve(logical: str, *, scope_outlet_id: Optional[str] = None) -> str:
    """Get coa_id for logical name. Supports per-outlet maps like inventory.{outlet_id}."""
    m = await get_mapping()
    # Check scoped first
    if scope_outlet_id:
        scoped = m.get(f"{logical}.{scope_outlet_id}")
        if scoped:
            return scoped
    # Check direct
    val = m.get(logical)
    if isinstance(val, dict):  # peta per toko; tanpa toko / toko belum dipetakan → "default"
        val = (val.get(scope_outlet_id) if scope_outlet_id else None) or val.get("default")
    if not val:
        raise AuroraException(
            f"Pemetaan akun '{_label(logical)}' ({logical}) belum diisi — transaksi ditolak. Lengkapi di "
            "Keuangan › Buku Besar › Pemetaan Akun.",
            code="GL_MAPPING_MISSING", status_code=409, field=logical,
        )
    return val


def _label(logical: str) -> str:
    try:
        from services.gl_mapping_admin import _BY_KEY
        return _BY_KEY[logical][1]
    except Exception:  # noqa: BLE001 — label hanya untuk pesan
        return logical


async def resolve_or(logical: str, fallback: str, *, scope_outlet_id: Optional[str] = None) -> str:
    """Resolve `logical`; if unmapped, resolve `fallback` (still raises if both missing)."""
    m = await get_mapping()
    if m.get(logical) or (scope_outlet_id and m.get(f"{logical}.{scope_outlet_id}")):
        return await resolve(logical, scope_outlet_id=scope_outlet_id)
    return await resolve(fallback, scope_outlet_id=scope_outlet_id)


_PAYROLL_ACCOUNTS = [
    # (logical, code, name, type, normal_balance, parent_code)
    ("bpjs_payable", "2115", "Utang BPJS", "liability", "Cr", "2100"),
    # POS-02: restaurant tax (PB1/PBJT) is a regional tax liability, separate from PPN Keluaran (2110)
    ("pb1_payable", "2116", "Utang Pajak Restoran (PB1/PBJT)", "liability", "Cr", "2100"),
    ("bpjs_employer_expense", "5413", "Beban BPJS Perusahaan", "expense", "Dr", "5400"),
    # Penjualan aplikasi delivery & rekonsiliasi bank (AI Finance, R3)
    ("marketplace_receivable", "1121", "Piutang Marketplace (GoFood/Grab/Shopee)", "asset", "Dr", "1100"),
    ("platform_commission", "5431", "Komisi Platform Delivery", "expense", "Dr", "5400"),
    ("bank_charges", "5432", "Biaya Administrasi Bank", "expense", "Dr", "5400"),
    ("interest_income", "4031", "Pendapatan Bunga Bank", "revenue", "Cr", "4000"),
    # F3c: retur/refund penjualan & credit note pelanggan (kontra-pendapatan, saldo normal debit)
    ("sales_returns", "4091", "Retur & Refund Penjualan", "revenue", "Dr", "4000"),
]


async def ensure_default_accounts() -> list[str]:
    """Idempotent migration: COA + gl_mapping for BPJS (P0-01) and AR (SSOT-14). Returns keys added."""
    import uuid
    from datetime import datetime, timezone
    db = get_db()
    s = await db.system_settings.find_one({"key": "gl_mapping"})
    if not s or not isinstance(s.get("value"), dict):
        return []
    mapping = dict(s["value"])
    added: list[str] = []
    now = datetime.now(timezone.utc).isoformat()
    for logical, code, name, typ, nb, parent_code in _PAYROLL_ACCOUNTS:
        if mapping.get(logical):
            continue
        coa = await db.chart_of_accounts.find_one({"code": code, "deleted_at": None})
        if not coa:
            parent = await db.chart_of_accounts.find_one({"code": parent_code, "deleted_at": None})
            coa = {"id": str(uuid.uuid4()), "code": code, "name": name, "type": typ, "normal_balance": nb,
                   "is_postable": True, "active": True, "parent_id": (parent or {}).get("id"), "level": 1,
                   "created_at": now, "updated_at": now, "deleted_at": None}
            await db.chart_of_accounts.insert_one(coa)
        mapping[logical] = coa["id"]
        added.append(logical)
    for logical, codes in (("ar_receivable", ("1201",)), ("ar_revenue", ("4101", "4003", "4001"))):
        if mapping.get(logical):
            cur = await db.chart_of_accounts.find_one({"id": mapping[logical]})
            if cur and cur.get("is_postable") is not False and not cur.get("deleted_at"):
                continue
            # FIN-11: an earlier fallback mapped AR revenue to header account 4000 — remap to a postable one
        for c in codes:
            coa = await db.chart_of_accounts.find_one({"code": c, "deleted_at": None, "is_postable": {"$ne": False}})
            if coa:
                mapping[logical] = coa["id"]
                added.append(logical)
                break
    applied = set(s.get("defaults_applied") or [])
    newly_applied = await _ensure_standard_keys(db, mapping, applied, added, now)
    if added or newly_applied:
        upd = {"value": mapping, "updated_at": now}
        if newly_applied:
            upd["defaults_applied"] = sorted(applied | newly_applied)
        await db.system_settings.update_one({"key": "gl_mapping"}, {"$set": upd})
        invalidate_cache()
    return added


# P0-12 (audit data 2026-12-12; L-01 / L-02 / L-04): kunci yang dulu tidak ada di COA/gl_mapping produksi sehingga
# penyusutan, pelepasan/revaluasi aset, write-off piutang, PPh potong & PPh 21 payroll selalu gagal mencari akun.
# Akun & kode bawaannya bersumber dari COA standar (seed.seed_demo COA_TREE + build_gl_mapping) — satu sumber dengan
# installer produksi; migrasi di bawah menyusulkannya ke instalasi lama.
STANDARD_KEYS: tuple[str, ...] = (
    "fixed_asset", "accumulated_depreciation", "depreciation_expense", "asset_disposal_gain", "asset_disposal_loss",
    "revaluation_surplus", "bad_debt_expense", "withholding_pph21", "withholding_pph23", "withholding_pph42",
    # P1-5 (L-18): DP reservasi dicatat sebagai uang muka pelanggan (kewajiban), bukan pendapatan
    "customer_deposit",
)


async def _ensure_standard_keys(db, mapping: dict, applied: set, added: list, now: str) -> set:
    """Isi kunci STANDARD_KEYS yang kosong dengan akun kode bawaan (dibuat bila belum ada, beserta induknya).

    Aman untuk instalasi lama: kunci yang sudah diisi pengguna tidak disentuh; akun berkode sama yang jenisnya lain /
    header / nonaktif TIDAK dipakai dan tidak diubah (kunci dibiarkan kosong → terlihat di pemeriksaan kelengkapan
    `missing_required`); kunci yang pernah diisi migrasi lalu sengaja dikosongkan pengguna tidak diisi ulang
    (`defaults_applied`). Mengembalikan kunci yang diisi kali ini."""
    import uuid
    from seed.seed_demo import COA_TREE, build_gl_mapping
    from services.gl_mapping_admin import _BY_KEY, _problem

    class _Echo(dict):
        def __missing__(self, code):
            return code

    codes = build_gl_mapping(_Echo(), [])
    tree = {row[0]: row for row in COA_TREE}

    async def ensure_coa(code: str) -> dict | None:
        cur = await db.chart_of_accounts.find_one({"code": code, "deleted_at": None})
        if cur:
            return cur
        spec = tree.get(code)
        if not spec:
            return None
        _code, name, typ, nb, postable, parent_code = spec
        parent = await ensure_coa(parent_code) if parent_code else None
        doc = {"id": str(uuid.uuid4()), "code": code, "name": name, "type": typ, "normal_balance": nb,
               "is_postable": postable, "active": True, "parent_id": (parent or {}).get("id"), "level": 1,
               "description": "Akun standar ditambahkan otomatis (audit 2026-12-12 P0-12)",
               "created_at": now, "updated_at": now, "deleted_at": None}
        await db.chart_of_accounts.insert_one(doc)
        return doc

    done: set = set()
    for logical in STANDARD_KEYS:
        if mapping.get(logical) or logical in applied:
            continue
        code = codes.get(logical)
        types = _BY_KEY[logical][3] if logical in _BY_KEY else ()
        existing = await db.chart_of_accounts.find_one({"code": code, "deleted_at": None})
        if existing and _problem(existing, types):
            logger.warning("gl_mapping %s: akun %s sudah ada tetapi tidak cocok (%s) — pilih manual di Pemetaan Akun",
                           logical, code, _problem(existing, types))
            continue
        coa = existing or await ensure_coa(code)
        if not coa:
            continue
        mapping[logical] = coa["id"]
        added.append(logical)
        done.add(logical)
    return done


def invalidate_cache():
    global _cache
    _cache = None
