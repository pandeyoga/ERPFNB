"""Mongo client + collection helpers."""
import asyncio
import logging
import re
from contextvars import ContextVar
from typing import Any, Optional

from motor.motor_asyncio import AsyncIOMotorClient, AsyncIOMotorDatabase

from .config import settings
from .money import MoneyError, cents_to_float
from .money_guard import wrap as _money_wrap

logger = logging.getLogger("aurora.db")

_client: AsyncIOMotorClient | None = None
_db: AsyncIOMotorDatabase | None = None


async def init_db() -> None:
    global _client, _db
    # Optimized connection pool configuration (Tier 2.2)
    _client = AsyncIOMotorClient(
        settings.mongo_url,
        uuidRepresentation="standard",
        # Connection pool optimization
        maxPoolSize=50,          # Reduced from default 100 (current usage ~5-10)
        minPoolSize=10,          # Keep 10 warm connections ready
        maxIdleTimeMS=45000,     # Close idle connections after 45s
        waitQueueTimeoutMS=5000, # Fail fast if pool exhausted (5s timeout)
        # Connection behavior
        serverSelectionTimeoutMS=5000,  # 5s server selection timeout
        connectTimeoutMS=10000,  # 10s connection timeout
        socketTimeoutMS=30000,   # 30s socket timeout (matches FastAPI)
        # Retry behavior
        retryWrites=True,        # Retry write operations on transient errors
        retryReads=True,         # Retry read operations on transient errors
    )
    _db = _client[settings.db_name]
    await ensure_indexes()
    logger.info(f"DB ready: {settings.db_name} (optimized connection pool: min=10, max=50)")


async def close_db() -> None:
    global _client
    if _client is not None:
        _client.close()
        _client = None


# Registri koleksi (core/collections.py): nama koleksi yang tidak terdaftar adalah salah ketik/koleksi hantu — MongoDB
# tidak error, hasilnya kosong. Tes menyalakan STRICT_COLLECTIONS (→ error); produksi mencatat peringatan sekali per nama.
STRICT_COLLECTIONS = False
_warned: set[str] = set()


class UnregisteredCollectionError(RuntimeError):
    pass


def check_collection(name: str) -> None:
    from .collections import is_registered
    if is_registered(name):
        return
    msg = f"Koleksi '{name}' tidak terdaftar di core/collections.py (salah ketik atau koleksi hantu?)"
    if STRICT_COLLECTIONS:
        raise UnregisteredCollectionError(msg)
    if name not in _warned:
        _warned.add(name)
        logger.warning(msg)


# ── Transaksi multi-dokumen (core/tx.py; audit data 2026-12-12 L-19/L-20) ─────────────────────────────────────────
# Sesi transaksi aktif disimpan per task di contextvar (diisi core.tx). Selama transaksi, koleksi dari get_db()
# menyuntikkan `session=` ke setiap operasi baca/tulis → kode layanan tidak perlu meneruskan sesi satu per satu, dan
# bacaan di dalam transaksi melihat tulisan transaksi itu sendiri. Di luar transaksi (hampir semua kode) koleksi
# dikembalikan apa adanya — perilaku tidak berubah. `session=` eksplisit (termasuk `session=None` = sengaja di luar
# transaksi) selalu dihormati.
_TX_SESSION: ContextVar[Optional[tuple]] = ContextVar("aurora_tx_session", default=None)

# Operasi koleksi yang menerima `session=`. _CURSOR_OPS mengembalikan cursor (sinkron); sisanya coroutine.
_CURSOR_OPS = frozenset({"find", "find_raw_batches", "aggregate", "aggregate_raw_batches", "watch"})
_SESSION_OPS = _CURSOR_OPS | frozenset({
    "find_one", "find_one_and_update", "find_one_and_replace", "find_one_and_delete",
    "insert_one", "insert_many", "update_one", "update_many", "replace_one", "delete_one", "delete_many",
    "bulk_write", "count_documents", "distinct",
})


def current_session():
    """Sesi transaksi aktif untuk task INI, atau None. Task anak (create_task/gather) tidak mewarisi sesi: satu sesi
    MongoDB tidak boleh dipakai bersamaan, dan tugas latar yang hidup lebih lama dari transaksi tidak boleh memakainya."""
    v = _TX_SESSION.get()
    if v is None:
        return None
    try:
        task = asyncio.current_task()
    except RuntimeError:  # di luar event loop
        task = None
    return v[0] if task is v[1] else None


class _SessionCollection:
    """Koleksi yang terikat sesi transaksi: `session=` disisipkan bila pemanggil tidak memberikannya."""
    __slots__ = ("_col", "_session", "_owner")

    def __init__(self, col, session, owner):
        self._col, self._session, self._owner = col, session, owner

    def __getattr__(self, name: str):
        attr = getattr(self._col, name)
        if name not in _SESSION_OPS:
            return attr
        session, owner = self._session, self._owner

        if name in _CURSOR_OPS:
            def bound_cursor(*a, **k):
                k.setdefault("session", session)
                return attr(*a, **k)
            return bound_cursor

        def bound(*a, **k):
            if "session" in k:
                return attr(*a, **k)

            async def run():  # dikirim saat di-await, di task pemilik (motor mengirim operasi saat dipanggil)
                if asyncio.current_task() is not owner:
                    raise RuntimeError(
                        f"Operasi {self._col.name}.{name} di dalam transaksi dijalankan di task lain "
                        "(asyncio.gather/create_task) — operasi DB dalam transaksi harus di-await berurutan")
                return await attr(*a, session=session, **k)
            return run()
        return bound

    @property
    def name(self) -> str:
        return self._col.name

    def __eq__(self, other):
        return self._col == (other._col if isinstance(other, _SessionCollection) else other)

    def __hash__(self):
        return hash(self._col)

    def __repr__(self) -> str:
        return f"<{self._col!r} dalam transaksi>"


def _bind(col):
    """Koleksi dari get_db(): diikat ke sesi transaksi aktif (bila ada), lalu — untuk koleksi uang `MONEY_SPEC` —
    dibungkus `core.money_guard.MoneyCollection` (F8 bertahap, ADR-0015: baca dari `_sen`, tulis cermin ↔ sen dicek).
    Pembungkus uang di LUAR sesi: operasi tetap dikirim lewat sesi transaksi yang sama."""
    v = _TX_SESSION.get()
    if v is not None:
        session = current_session()
        if session is not None:
            col = _SessionCollection(col, session, v[1])
    return _money_wrap(col)


class _CheckedDb:
    """Pembungkus tipis database: setiap akses koleksi dicek ke registri (dan diikat ke sesi transaksi aktif, bila
    ada); atribut lain diteruskan apa adanya."""
    __slots__ = ("_inner",)

    def __init__(self, inner):
        object.__setattr__(self, "_inner", inner)

    def __getattr__(self, name: str):
        attr = getattr(self._inner, name)
        if not name.startswith("_") and hasattr(attr, "find_one") and hasattr(attr, "insert_one"):
            check_collection(name)
            return _bind(attr)
        return attr

    def __getitem__(self, name: str):
        check_collection(name)
        return _bind(self._inner[name])

    def get_collection(self, name: str, *a, **k):
        check_collection(name)
        return _bind(self._inner.get_collection(name, *a, **k))

    def __eq__(self, other):
        return self._inner == (other._inner if isinstance(other, _CheckedDb) else other)

    def __hash__(self):
        return hash(self._inner)


_wrapped: tuple = (None, None)


def get_db() -> AsyncIOMotorDatabase:
    global _wrapped
    if _db is None:
        raise RuntimeError("DB not initialized; call init_db() in lifespan")
    if _wrapped[0] is not _db:  # tes mengganti _db langsung → bungkus ulang
        _wrapped = (_db, _CheckedDb(_db))
    return _wrapped[1]


async def db_ping() -> bool:
    try:
        await get_db().command("ping")
        return True
    except Exception as e:  # noqa: BLE001
        logger.error(f"DB ping failed: {e}")
        return False


async def _unique_or_warn(col, keys: list, name: str, partial: dict | None = None) -> None:
    """Create a unique index; when legacy duplicate data blocks it, log loudly instead of crashing startup."""
    try:
        kw = {"partialFilterExpression": partial} if partial else {}
        await col.create_index(keys, unique=True, name=name, **kw)
    except Exception as e:  # noqa: BLE001 — duplicates must be cleaned before the guard can exist
        # L-36 / R1-07: dipanggil di luar ensure_indexes juga harus terlihat di /api/health & Admin › Monitoring
        if not any(f["collection"] == col.name and f["index"] == name for f in INDEX_FAILURES):
            INDEX_FAILURES.append({"collection": col.name, "index": name, "error": str(e)[:300]})
        logger.error("unique index %s on %s NOT created (clean duplicates first): %s", name, col.name, e)


_DS_RANK = {"validated": 3, "validating": 3, "submitted": 2, "draft": 1, "rejected": 1}


async def _dedupe_daily_sales(db) -> dict:
    """Soft-delete duplicate *draft/rejected* daily_sales per outlet+date, keeping the most advanced
    record. Duplicates that are both submitted/validated need a finance decision → only logged."""
    from datetime import datetime, timezone
    pipeline = [
        {"$match": {"deleted_at": None}},
        {"$group": {"_id": {"o": "$outlet_id", "d": "$sales_date"}, "n": {"$sum": 1},
                    "docs": {"$push": {"id": "$id", "status": "$status", "u": "$updated_at"}}}},
        {"$match": {"n": {"$gt": 1}}},
    ]
    now = datetime.now(timezone.utc).isoformat()
    res = {"soft_deleted": 0, "needs_review_groups": 0}
    async for g in db.daily_sales.aggregate(pipeline):
        docs = sorted(g["docs"], key=lambda d: (_DS_RANK.get(d.get("status"), 0), str(d.get("u") or "")),
                      reverse=True)
        keep, rest = docs[0], docs[1:]
        locked = [d for d in rest if _DS_RANK.get(d.get("status"), 0) >= 2]
        if locked:
            res["needs_review_groups"] += 1
            logger.error("daily_sales duplicates need manual review outlet=%s date=%s ids=%s",
                         g["_id"]["o"], g["_id"]["d"], [keep["id"]] + [d["id"] for d in locked])
        drop = [d["id"] for d in rest if _DS_RANK.get(d.get("status"), 0) < 2]
        if drop:
            r = await db.daily_sales.update_many(
                {"id": {"$in": drop}},
                {"$set": {"deleted_at": now, "deleted_reason": f"duplicate of {keep['id']}"}})
            res["soft_deleted"] += r.modified_count
    return res


# Index yang dulu dibuat pada field/koleksi yang salah (audit skema 11 Des 2026). Dibuang agar tidak membebani tulis.
_STALE_INDEXES = {
    "goods_receipts": ("po_id_1_received_at_-1", "outlet_id_1_received_at_-1"),
    "anomaly_events": ("status_1_detected_at_-1", "type_1_severity_1_detected_at_-1", "outlet_id_1_detected_at_-1",
                       "event_type_1_severity_1_created_at_-1"),  # field event_type tidak pernah ditulis (R3)
    # TTL pada ts_dt tidak pernah jalan (log menulis `ts`, audit B6) — retensi log lewat kebijakan retensi registri.
    "log_entries": ("ts_dt_1",),
    # Index lama non-unik; digantikan je_source_unique_partial (dulu dibuang manual oleh seed/patch_indexes_phase4_perf).
    "journal_entries": ("source_type_1_source_id_1",),
    # Duplikat dari index unik id (dulu seed/patch_indexes_sprint_b_perf).
    "purchase_orders": ("id_1_deleted_at_1",),
    # Field started_at tidak pernah ditulis; riwayat job memakai ran_at (ditemukan saat menyatukan retensi).
    "scheduler_runs": ("started_at_-1", "job_id_1_started_at_-1"),
    # Unik parsial pada status yang tidak pernah ditulis (in_progress/draft) → dekoratif; diganti index status nyata
    # (audit data 2026-12-12 L-07 / R1-07). Nama baru dipakai karena opsi index bernama sama tidak bisa diubah.
    "service_charge_periods": ("sc_period_outlet_inprogress_unique",),
    # Tanpa status "posting" → selama posting siklus lain untuk periode+toko yang sama bisa dibuat (L-08).
    "payroll_cycles": ("payroll_period_outlet_active_unique",),
}

# Gagal membuat index (mis. data lama duplikat menghalangi index unik) dicatat di sini & di log — startup tidak boleh
# berhenti karena satu index. Terlihat di /api/health (`status: "degraded"`, L-36 / R1-07 — dulu hanya di-log), Admin ›
# Monitoring › Metrics, dan scripts/schema_diagnose.py (cek duplikat id & doc_no).
INDEX_FAILURES: list[dict] = []


class _SafeIndexCollection:
    """Koleksi untuk ensure_indexes: create_index yang gagal dicatat (INDEX_FAILURES), bukan menghentikan startup."""

    def __init__(self, col):
        self._col = col

    async def create_index(self, keys, **kw):
        try:
            return await self._col.create_index(keys, **kw)
        except Exception as e:  # noqa: BLE001 — data lama (duplikat) harus dibersihkan dulu; index lain tetap dibuat
            name = kw.get("name") or str(keys)
            INDEX_FAILURES.append({"collection": self._col.name, "index": name, "error": str(e)[:300]})
            logger.error("index %s on %s NOT created: %s", name, self._col.name, e)
            return None

    def __getattr__(self, name: str):
        return getattr(self._col, name)


class _SafeIndexDb:
    def __init__(self, inner):
        self._inner = inner

    def __getattr__(self, name: str):
        return _SafeIndexCollection(getattr(self._inner, name))

    def __getitem__(self, name: str):
        return _SafeIndexCollection(self._inner[name])


# ── Kunci identitas (audit skema P3, akar AK2) ─────────────────────────────────────────────────────────────────
# MongoDB tidak menolak dua dokumen ber-`id` sama; find_one({"id": x}) lalu diam-diam memakai salah satunya. Setiap
# koleksi aktif di registri mendapat index unik `id` (hanya dokumen yang `id`-nya string). Pengecualian WAJIB beralasan:
_ID_NOT_UNIQUE = {
    "recipe_versions": "arsip versi menyalin dokumen resep beserta id resepnya (services/menu_recipe_service.py)",
}
# Koleksi dokumen bernomor seri (utils/number_series.next_doc_no): nomor dokumen tidak boleh kembar.
_DOC_NO_UNIQUE = (
    "journal_entries", "purchase_requests", "purchase_orders", "goods_receipts", "foc_entries", "employee_advances",
    "leave_requests", "reimbursements", "overtime_requests", "credit_notes", "payment_runs", "payment_requests",
    "transfers", "adjustments", "opname_sessions", "payroll_cycles", "urgent_purchases", "cash_vouchers",
    "fund_transfers",
    "tax_invoices",  # P1-1 (L-14): rujukan internal Faktur Pajak FK-YYYY-NNNNN
)


def _has_index_on(info: dict, field: str) -> bool:
    return any(list(v.get("key", [])) == [(field, 1)] for v in info.values())


async def _ensure_retention_indexes(db) -> None:
    """Index pada field umur tiap kebijakan retensi, kecuali sudah ada index yang diawali field itu."""
    from core import collections as registry
    for name, pol in registry.RETENTION.items():
        col = db[name]
        try:
            info = await col.index_information()
        except Exception:  # noqa: BLE001
            info = {}
        if any(list(v.get("key", []))[:1] and list(v["key"])[0][0] == pol.age_field for v in info.values()):
            continue
        await col.create_index([(pol.age_field, 1)], name=f"retention_{pol.age_field}")


async def _ensure_identity_indexes(db) -> None:
    from core import collections as registry
    for name in sorted(registry.active_names()):
        meta = registry.get(name)
        if meta.status != "active" or name in _ID_NOT_UNIQUE:
            continue
        col = db[name]
        try:
            info = await col.index_information()
        except Exception:  # noqa: BLE001
            info = {}
        if not _has_index_on(info, "id"):  # index id lama (unik/non-unik) dibiarkan — sama kuncinya
            await col.create_index([("id", 1)], unique=True, name="id_unique",
                                   partialFilterExpression={"id": {"$type": "string"}})
        if name in _DOC_NO_UNIQUE and not _has_index_on(info, "doc_no"):
            await col.create_index([("doc_no", 1)], unique=True, name="doc_no_unique",
                                   partialFilterExpression={"doc_no": {"$type": "string"}})


async def _drop_stale_indexes(db) -> None:
    for col, names in _STALE_INDEXES.items():
        try:
            existing = await db[col].index_information()
        except Exception:  # noqa: BLE001
            continue
        for n in names:
            if n in existing:
                try:
                    await db[col].drop_index(n)
                    logger.info("dropped stale index %s.%s", col, n)
                except Exception as e:  # noqa: BLE001
                    logger.warning("drop stale index %s.%s failed: %s", col, n, e)


async def ensure_indexes() -> None:
    from core.migrations import run_migration
    db = _SafeIndexDb(get_db())
    INDEX_FAILURES.clear()
    await _drop_stale_indexes(db)
    # L-58 / R1-18: buku migrasi (core/migrations.py) — satu dokumen per migrasi; sebelum migrasi/backfill di bawah
    await _unique_or_warn(db.schema_migrations, [("migration_id", 1)], "schema_migrations_id_unique")
    # Partial filter so soft-deleted docs don't trigger unique violation
    not_deleted = {"deleted_at": None}

    async def unique_partial(col_name: str, field: str):
        col = db[col_name]
        # Drop legacy non-partial index if exists, then create partial
        try:
            existing = await col.index_information()
            for name, info in existing.items():
                keys = info.get("key", [])
                if keys and len(keys) == 1 and keys[0][0] == field and info.get("unique"):
                    if "partialFilterExpression" not in info:
                        await col.drop_index(name)
                        break
        except Exception:  # noqa: BLE001
            pass
        await col.create_index(
            field, unique=True, partialFilterExpression=not_deleted, name=f"{field}_unique_partial",
        )

    # Users
    await unique_partial("users", "email")
    await db.users.create_index("id", unique=True)
    # Roles
    await unique_partial("roles", "code")
    await db.roles.create_index("id", unique=True)
    # Master collections (non-unique id index for fast lookup)
    for col in (
        "groups", "brands", "outlets", "items", "categories", "vendors",
        "employees", "chart_of_accounts", "tax_codes", "payment_methods",
        "bank_accounts", "number_series", "business_rules",
    ):
        await db[col].create_index("id", unique=True)
    # Code uniques (partial)
    for col, field in [
        ("brands", "code"), ("outlets", "code"), ("items", "code"),
        ("vendors", "code"), ("employees", "code"),
        ("chart_of_accounts", "code"), ("tax_codes", "code"),
        ("payment_methods", "code"), ("bank_accounts", "code"),
        ("number_series", "code"),
    ]:
        await unique_partial(col, field)
    # R4: kategori & wilayah juga berkode unik (Master Data menolak kode kembar; Impor Cerdas memakai ulang kodenya)
    for col in ("categories", "regions"):
        await db[col].create_index([("code", 1)], unique=True, name="code_unique_partial",
                                   partialFilterExpression={"code": {"$type": "string"}, "deleted_at": None})
    # Audit, notifications
    await db.audit_log.create_index([("entity_type", 1), ("entity_id", 1), ("timestamp", -1)])
    await db.audit_log.create_index([("user_id", 1), ("timestamp", -1)])
    await db.notifications.create_index([("user_id", 1), ("read_at", 1), ("created_at", -1)])
    # Refresh tokens
    await db.refresh_tokens.create_index("jti", unique=True)
    await db.refresh_tokens.create_index("expires_at", expireAfterSeconds=0)

    # Phase 7E hot-path indexes -------------------------------------------------
    # Outlet operations (date + status are dominant filters)
    await db.daily_sales.create_index([("outlet_id", 1), ("sales_date", -1)])
    await db.daily_sales.create_index([("status", 1), ("sales_date", -1)])
    await db.daily_sales.create_index([("brand_id", 1), ("sales_date", -1)])
    # Phase 4-Perf: 3-field compound for finance validation queue (outlet × status × date)
    await db.daily_sales.create_index(
        [("outlet_id", 1), ("status", 1), ("sales_date", -1)],
        name="ds_outlet_status_date",
    )
    # POS-01: exactly one live daily_sales per outlet+date (concurrent draft saves used to duplicate revenue)
    await run_migration("dedupe_daily_sales", lambda: _dedupe_daily_sales(db),
                        title="POS-01: daily_sales kembar (draft/rejected) per toko+tanggal → soft delete")
    await _unique_or_warn(db.daily_sales, [("outlet_id", 1), ("sales_date", 1)], "ds_outlet_date_unique",
                          {"deleted_at": None})
    # L-10 (audit 2026-12-12): Impor Cerdas — satu commit per target sekaligus (services/smart_import/service.commit)
    await _unique_or_warn(db.import_batches, [("commit_lock", 1)], "import_commit_lock_unique",
                          {"commit_lock": {"$type": "string"}})
    # R2-02: transaksi impor yang sama (sidik jari per toko) hanya sekali aktif — komit paralel tumpang-tindih ditolak DB
    await _unique_or_warn(db.sales_transactions, [("outlet_id", 1), ("fingerprint", 1)], "sales_tx_fingerprint_unique",
                          {"fingerprint": {"$type": "string"}, "deleted_at": None})
    # POS-04/DB-01: a loyalty award/redeem is recorded once per business reference (receipt, redemption)
    await _unique_or_warn(db.loyalty_transactions, [("reference_type", 1), ("reference_id", 1)],
                          "loyalty_ref_unique", {"reference_id": {"$type": "string"}})
    await db.loyalty_transactions.create_index([("customer_id", 1), ("created_at", -1)])
    # S-32 / R6-10: kode referral & voucher unik (CSPRNG; tabrakan dibuat ulang oleh utils.codes saat insert).
    # Kode 4 karakter lama yang kembar → INDEX_FAILURES (tidak fatal); kode yang sudah dibagikan tidak diganti.
    await _unique_or_warn(db.customers, [("referral_code", 1)], "customers_referral_code_unique",
                          {"referral_code": {"$type": "string"}})
    await _unique_or_warn(db.redemptions, [("voucher_code", 1)], "redemptions_voucher_code_unique",
                          {"voucher_code": {"$type": "string"}})
    # POS-10: one live (non-reopened) daily close per outlet+day
    await _unique_or_warn(db.daily_close_records, [("outlet_id", 1), ("close_date", 1)],
                          "dc_outlet_date_closed_unique", {"status": "closed", "deleted_at": None})
    await db.petty_cash_transactions.create_index([("outlet_id", 1), ("txn_date", -1)])
    # L-06 / R4-04: satu baris kas kecil per dokumen sumber (urgent purchase) — lapis DB di belakang klaim status
    await db.petty_cash_transactions.create_index(
        [("ref_type", 1), ("ref_id", 1)], unique=True,
        partialFilterExpression={"ref_id": {"$type": "string"}, "deleted_at": None}, name="pc_ref_unique")
    await db.urgent_purchases.create_index([("outlet_id", 1), ("purchase_date", -1)])
    await db.urgent_purchases.create_index([("status", 1), ("purchase_date", -1)])
    # Procurement
    await db.purchase_requests.create_index([("status", 1), ("created_at", -1)])
    await db.purchase_requests.create_index([("outlet_id", 1), ("status", 1)])
    await db.purchase_orders.create_index([("status", 1), ("created_at", -1)])
    await db.purchase_orders.create_index([("vendor_id", 1), ("created_at", -1)])
    # L-47 / A2-21 (E-51): satu baris katalog harga per (vendor, item, satuan) — upsert atomik di vendor_item_service;
    # baris kembar lama → INDEX_FAILURES (tidak fatal), rapikan dulu
    await _unique_or_warn(db.vendor_items, [("vendor_id", 1), ("item_id", 1), ("unit", 1)], "vendor_items_key_unique",
                          {"vendor_id": {"$type": "string"}, "item_id": {"$type": "string"}})
    # Field tanggal GR = receive_date (index lama memakai received_at yang tidak pernah ditulis — audit B5)
    await db.goods_receipts.create_index([("po_id", 1), ("receive_date", -1)])
    await db.goods_receipts.create_index([("outlet_id", 1), ("receive_date", -1)])
    # L-12/E-15: invoice vendor yang sama (varian huruf/spasi/tanda baca/zero-width) hanya boleh tercatat sekali per
    # vendor. Aturan: isi `invoice_no_norm` data lama DULU, lalu index unik parsial; duplikat lama dilaporkan, tidak fatal.
    from utils import invoice_no as _inv
    from services import data_migrations as _mig
    try:
        await run_migration("backfill_invoice_no_norm", lambda: _mig.backfill_invoice_no_norm(db),
                            title="L-12/E-15: invoice_no_norm goods_receipts & ap_ledgers")
    except Exception:  # noqa: BLE001
        logger.exception("backfill invoice_no_norm gagal")
    for _coll, _stat, _name in (("goods_receipts", _inv.GR_ACTIVE_STATUSES, _inv.INDEX_GR),
                                ("ap_ledgers", _inv.AP_ACTIVE_STATUSES, _inv.INDEX_AP)):
        await db[_coll].create_index([("vendor_id", 1), ("invoice_no_norm", 1)], unique=True, name=_name,
                                     partialFilterExpression=_inv.active_partial(_stat))
        for _g in await _mig.duplicate_groups(db, _coll, _stat):
            logger.error("invoice vendor kembar di %s (index %s tidak terpasang sampai dirapikan): vendor=%s ids=%s",
                         _coll, _name, _g["vendor_id"], _g["ids"])
    # L-36 / A1-23 (E-39): nomor invoice AR unik (ternormalisasi seperti invoice vendor; nomor invoice batal tidak dipakai
    # ulang). `invoice_no_norm` data lama diisi dulu (backfill); kembar lama → INDEX_FAILURES (health degraded), tidak fatal.
    try:
        await run_migration("backfill_ar_invoice_no_norm", lambda: _mig.backfill_ar_invoice_no_norm(db),
                            title="L-36/E-39: invoice_no_norm ar_invoices")
    except Exception:  # noqa: BLE001
        logger.exception("backfill ar_invoices.invoice_no_norm gagal")
    await _unique_or_warn(db.ar_invoices, [("invoice_no_norm", 1)], "ar_invoice_no_norm_unique",
                          {"invoice_no_norm": {"$type": "string"}, "deleted_at": None})
    # Inventory
    # Inventory movements — canonical collection is `inventory_movements`
    await db.inventory_movements.create_index([("outlet_id", 1), ("item_id", 1), ("movement_date", -1)])
    await db.inventory_movements.create_index([("movement_date", -1)])
    await db.inventory_movements.create_index([("batches.batch_id", 1)], sparse=True)
    # Batch & kedaluwarsa (ADR-0013 / L-48): satu dokumen per (toko, item, nomor batch|tanggal kedaluwarsa); FEFO & daftar
    # hampir kedaluwarsa
    await _unique_or_warn(db.inventory_batches, [("outlet_id", 1), ("item_id", 1), ("batch_key", 1)],
                          "inv_batch_key_unique")
    await db.inventory_batches.create_index([("outlet_id", 1), ("item_id", 1), ("expiry_sort", 1), ("first_in_date", 1)])
    await db.inventory_batches.create_index([("status", 1), ("expiry_date", 1)])
    await db.inventory_batches.create_index([("batch_no_key", 1)])
    await db.transfers.create_index([("status", 1), ("created_at", -1)])
    await db.adjustments.create_index([("outlet_id", 1), ("created_at", -1)])
    await db.opname_sessions.create_index([("outlet_id", 1), ("status", 1), ("started_at", -1)])
    # Finance
    await db.journal_entries.create_index([("period", -1), ("posted_at", -1)])
    # Phase 4-Perf: idempotency hardening — unique partial on (source_type, source_id)
    # so duplicate auto-postings (e.g. on retries) fail at DB level instead of creating
    # phantom entries. Only enforces uniqueness on entries with both fields populated
    # (manual JEs typically have no source_id and are exempted).
    await db.journal_entries.create_index(
        [("source_type", 1), ("source_id", 1)],
        unique=True,
        partialFilterExpression={
            "source_type": {"$exists": True, "$type": "string"},
            "source_id": {"$exists": True, "$type": "string"},
            "deleted_at": None,
        },
        name="je_source_unique_partial",
    )
    await db.journal_entries.create_index([("outlet_id", 1), ("period", -1)])
    # AP ledger — canonical collection is `ap_ledgers` (journal lines are embedded in journal_entries)
    await db.ap_ledgers.create_index([("vendor_id", 1), ("status", 1)])
    await db.ap_ledgers.create_index([("due_date", 1), ("status", 1)])
    await db.payment_runs.create_index([("status", 1), ("created_at", -1)])
    # L-27 / R4-01: satu voucher hidup per dokumen sumber (reimburse) — dua klik "Bayar" bersamaan tidak lagi membayar 2×
    await db.cash_vouchers.create_index(
        [("source.type", 1), ("source.id", 1)], unique=True,
        partialFilterExpression={"source.id": {"$type": "string"}, "deleted_at": None,
                                 "status": {"$in": ["draft", "submitted", "posting", "posted", "voiding"]}},
        name="cv_source_live_unique")
    # P2-5 / L-43: satu baris mutasi bank fisik hanya terekonsiliasi di satu sesi (rekening koran tumpang tindih)
    await _unique_or_warn(db.bank_recon_row_claims, [("bank_account_id", 1), ("row_key", 1)],
                          "recon_row_claim_unique")
    await db.bank_recon_row_claims.create_index([("session_id", 1)])
    # P3 / L-42 (A1-15): satu pengajuan JE manual → paling banyak satu jurnal
    await _unique_or_warn(db.manual_journal_requests, [("journal_entry_id", 1)], "mjr_journal_unique",
                          {"journal_entry_id": {"$type": "string"}})
    # P0-4 (R4-17/E-02): satu penyusutan per aset per periode — penyusutan bersamaan/ulang tidak dobel di register
    await _unique_or_warn(db.depreciation_entries, [("asset_id", 1), ("period", 1)], "dep_asset_period_unique",
                          {"asset_id": {"$type": "string"}, "period": {"$type": "string"}})
    # P1-1 (L-14 / E-19): satu Faktur Pajak per dokumen sumber; NSFP (dari Coretax) tidak boleh kembar
    await _unique_or_warn(db.tax_invoices, [("source_type", 1), ("source_id", 1)], "ti_source_unique",
                          {"source_id": {"$type": "string"}, "deleted_at": None})
    await _unique_or_warn(db.tax_invoices, [("nsfp", 1)], "ti_nsfp_unique", {"nsfp": {"$type": "string"}})
    await db.tax_invoices.create_index([("period", 1), ("status", 1)])
    # Periods — canonical collection is `accounting_periods`; unique on period prevents duplicates
    await db.accounting_periods.create_index([("period", 1)], unique=True)
    # HR
    await db.employee_advances.create_index([("employee_id", 1), ("status", 1)])
    await db.employee_advances.create_index([("status", 1), ("created_at", -1)])
    # Canonical collection is `service_charge_periods` (read by services/_hr/service_charge.py).
    # Indexes were previously built on the dead `service_charge_runs` collection — RC-1 drift.
    await db.service_charge_periods.create_index([("period", -1), ("status", 1)])
    # Audit data 2026-12-12 L-07 / E-13 / R4-07: satu dokumen SC hidup per (periode, toko) — status NYATA yang ditulis
    # services/_hr/service_charge.py (index lama memakai in_progress/draft yang tak pernah ditulis → 5 hitung bersamaan
    # = 5 dokumen, payroll membayar service_share 2×). Duplikat lama → INDEX_FAILURES (dibersihkan dulu, tidak fatal).
    _live_variable_pay = {"status": {"$in": ["calculated", "approved", "posting", "posted"]}, "deleted_at": None}
    await db.service_charge_periods.create_index(
        [("period", 1), ("outlet_id", 1)], unique=True, partialFilterExpression=_live_variable_pay,
        name="sc_period_outlet_live_unique")
    # Satu lembar hari kerja per (periode, toko) — services/_hr/workdays.py
    await db.service_charge_workdays.create_index([("period", 1), ("outlet_id", 1)], unique=True, name="scw_period_outlet_unique")
    await db.incentive_runs.create_index([("period", -1), ("status", 1)])
    # Pola sama untuk insentif: satu run hidup per (skema, periode, toko) — services/_hr/incentive.py
    await db.incentive_runs.create_index(
        [("scheme_id", 1), ("period", 1), ("outlet_id", 1)], unique=True, partialFilterExpression=_live_variable_pay,
        name="inc_scheme_period_outlet_live_unique")
    # P0-03: canonical payroll collection is payroll_cycles (payroll_runs is dead)
    await db.payroll_cycles.create_index([("period", -1), ("status", 1)])
    # L-08: status "posting" ikut (dulu terlewat). ALL (outlet_id None) ∥ per-outlet & karyawan pindah outlet dijaga
    # per karyawan oleh payroll_employee_periods di bawah.
    await db.payroll_cycles.create_index(
        [("period", 1), ("outlet_id", 1)], unique=True,
        partialFilterExpression={"status": {"$in": ["draft", "approved", "posting", "posted"]}, "deleted_at": None},
        name="payroll_period_outlet_live_unique")
    # L-08 / E-25 / R4-08: satu karyawan maksimal satu payroll aktif per periode (services/_hr_payroll/cycle.py)
    await db.payroll_employee_periods.create_index(
        [("period", 1), ("employee_id", 1)], unique=True, partialFilterExpression={"deleted_at": None},
        name="payroll_employee_period_unique")
    await db.payroll_employee_periods.create_index([("cycle_id", 1)])
    await db.vouchers.create_index([("employee_id", 1), ("status", 1)])
    await db.foc_entries.create_index([("outlet_id", 1), ("foc_date", -1)])  # dulu foc_logs (koleksi hantu, audit B9)
    # AI / anomaly (Phase 6, 7C, 7D)
    # anomaly_events — indexes aligned with list_events() sort key (created_at)
    # (index lama pada detected_at dihapus: field itu tidak pernah ditulis — audit B3)
    # Additional indexes for list_events() sort + filter patterns
    await db.anomaly_events.create_index([("status", 1), ("created_at", -1)], name="ae_status_created")
    await db.anomaly_events.create_index([("type", 1), ("severity", 1), ("created_at", -1)], name="ae_type_sev_created")
    await db.anomaly_events.create_index([("outlet_id", 1), ("created_at", -1)], name="ae_outlet_created")
    await db.anomaly_events.create_index([("scan_date", -1), ("status", 1)], name="ae_scandate_status")
    await db.anomaly_events.create_index([("vendor_id", 1), ("created_at", -1)], name="ae_vendor_created")
    # (index untuk koleksi hantu ai_categorize_history, approval_steps, report_templates dihapus — audit 11 Des 2026;
    #  persetujuan tersimpan sebagai approval_chain di tiap dokumen)

    # Phase 8B \u2014 file uploads & daily close
    await db.attachments.create_index("id", unique=True)
    await db.attachments.create_index([("source_type", 1), ("source_id", 1)])
    await db.attachments.create_index([("category", 1), ("created_at", -1)])
    await db.attachments.create_index([("uploaded_by", 1), ("created_at", -1)])
    await db.daily_close_records.create_index("id", unique=True)
    await db.daily_close_records.create_index([("outlet_id", 1), ("close_date", -1)])
    await db.daily_close_records.create_index([("close_date", -1)])
    # KDO/BDO are stored as purchase_requests with source field; ensure index
    await db.purchase_requests.create_index([("source", 1), ("outlet_id", 1), ("request_date", -1)])

    # Phase 14 — Outlet Operational Budget (KDO/FDO/BDO cost control)
    await db.outlet_budgets.create_index("id", unique=True)
    await db.outlet_budgets.create_index(
        [("outlet_id", 1), ("period_type", 1), ("period_key", 1)],
        unique=True,
        partialFilterExpression={"deleted_at": None},
        name="ob_outlet_period_unique",
    )
    await db.outlet_budgets.create_index([("period_type", 1), ("period_key", 1)])
    await db.outlet_budgets.create_index([("outlet_id", 1), ("period_start", 1), ("period_end", 1)])
    await db.outlet_budgets.create_index([("brand_id", 1), ("period_type", 1), ("period_key", 1)])
    await db.budget_increase_requests.create_index("id", unique=True)
    await db.budget_increase_requests.create_index([("status", 1), ("requested_at", -1)])
    await db.budget_increase_requests.create_index([("outlet_id", 1), ("status", 1)])
    await db.budget_increase_requests.create_index([("budget_id", 1)])

    # Phase 8C — OCR receipt cache
    await db.ocr_receipt_cache.create_index("image_hash", unique=True)
    await db.ocr_receipt_cache.create_index([("updated_at", -1)])

    # Phase 11 — Cash Position (cash_accounts, snapshots) + Owner digest
    await db.cash_accounts.create_index("id", unique=True)
    await db.cash_accounts.create_index("code", unique=True, partialFilterExpression={"deleted_at": None})
    await db.cash_accounts.create_index([("type", 1), ("is_active", 1)])
    await db.cash_accounts.create_index([("outlet_id", 1), ("type", 1)])
    await db.cash_balance_snapshots.create_index("id", unique=True)
    await db.cash_balance_snapshots.create_index([("cash_account_id", 1), ("recorded_at", -1)])
    await db.cash_balance_snapshots.create_index([("recorded_at", -1)])
    await db.digest_subscriptions.create_index("id", unique=True)
    await db.digest_subscriptions.create_index([("user_id", 1), ("channel", 1)], unique=True, partialFilterExpression={"deleted_at": None})
    await db.digest_subscriptions.create_index([("enabled", 1), ("schedule_cron", 1)])
    await db.digest_logs.create_index([("user_id", 1), ("sent_at", -1)])
    await db.digest_logs.create_index([("sent_at", -1)])

    # Phase 10 — Productionization (logs, scheduler runs)
    await db.log_entries.create_index([("ts", -1)])
    await db.log_entries.create_index([("level", 1), ("ts", -1)])
    await db.log_entries.create_index([("request_id", 1)])
    await db.log_entries.create_index([("user_id", 1), ("ts", -1)])
    # (TTL lama pada ts_dt dibuang — field itu tidak pernah ditulis; umur log diatur kebijakan retensi registri)
    # Riwayat job ditulis dengan `ran_at` (services/_scheduler/_state.py) — index lama pada started_at tidak terpakai
    await db.scheduler_runs.create_index([("ran_at", -1)])
    await db.scheduler_runs.create_index([("job_id", 1), ("ran_at", -1)])
    # Kunci per tick job terjadwal (multi worker/instance → sekali jalan); dibuang otomatis setelah 2 hari
    await db.scheduler_locks.create_index("at", expireAfterSeconds=60 * 60 * 24 * 2)
    # Transactional outbox (core/outbox.py; audit data 2026-12-12 P1-13 / L-33): kunci idempotensi unik + antrean
    from core import outbox as _outbox
    await _outbox.ensure_indexes(db)
    # Riwayat data_invariants (services/data_invariants.py; P1-9 / L-25): hasil terbaru dibaca checklist & health
    await db.invariant_runs.create_index([("ran_at", -1)], name="inv_ran_at")

    # Reservations — Booking Management
    await db.reservations.create_index("id", unique=True)
    await db.reservations.create_index([("outlet_id", 1), ("reservation_date", 1), ("status", 1)])
    await db.reservations.create_index([("customer_phone", 1)])
    await db.reservations.create_index([("member_id", 1)])
    await db.reservations.create_index([("reservation_date", 1), ("status", 1)])
    await db.reservations.create_index([("deleted_at", 1)])

    # Dulu seed/patch_indexes_sprint_b_perf.py (jalan manual, sebagian menarget koleksi/field hantu — audit R3).
    # Hanya yang field-nya benar-benar ditulis & belum tercakup index lain yang dipindah ke sini.
    await db.loyalty_transactions.create_index([("customer_id", 1), ("transaction_type", 1)])
    await db.notifications.create_index([("user_id", 1), ("type", 1), ("created_at", -1)])
    await db.journal_entries.create_index([("period", 1), ("status", 1), ("deleted_at", 1)])
    await db.journal_entries.create_index([("outlet_id", 1), ("period", 1), ("status", 1)])
    await db.ar_invoices.create_index([("status", 1), ("due_date", 1), ("deleted_at", 1)])
    await db.market_list_prices.create_index([("item_id", 1), ("deleted_at", 1), ("created_at", -1)])
    await db.market_list_prices.create_index([("item_id", 1), ("unit", 1), ("deleted_at", 1)])
    await db.refresh_tokens.create_index([("user_id", 1), ("revoked_at", 1)])
    # S-15: pencabutan satu sesi (keluarga refresh token) saat logout / pemakaian ulang token
    await db.refresh_tokens.create_index([("family", 1), ("revoked_at", 1)])
    # S-18 / E-70: tiap update Telegram diproses sekali (retry webhook)
    await _unique_or_warn(db.telegram_webhook_updates, [("update_id", 1)], "tg_update_id_unique")

    # G5 (P3 / L-36, R1-07): kunci bisnis unik koleksi legal hold — tiap kunci SELALU ditulis produsennya (lihat
    # tests/test_p3_gate_debt.py); kembar lama → INDEX_FAILURES (health degraded), tidak fatal. Koleksi tanpa kunci bisnis
    # alami: pengecualian beralasan G5_TANPA_KUNCI_BISNIS di scripts/audit_data/gates.py.
    # Saldo biaya per (toko, item) — _inventory/valuation._ensure_balance (id = "toko:item", upsert $setOnInsert)
    await _unique_or_warn(db.inventory_cost_balances, [("outlet_id", 1), ("item_id", 1)], "icb_outlet_item_unique")
    # Saldo kas kecil satu dokumen per toko — outlet_service._ensure_pc_balance (_id = "pcb:toko")
    await _unique_or_warn(db.petty_cash_balances, [("outlet_id", 1)], "pcb_outlet_unique")
    # Satu bukti potong PPh resmi per dokumen sumber (payment) — tax_service.record/finalize_withholding; catatan sementara
    # (`deleted_at` terisi, provisional) tidak ikut
    await _unique_or_warn(db.withholding_transactions, [("source_type", 1), ("source_id", 1)], "wh_source_live_unique",
                          {"source_id": {"$type": "string"}, "deleted_at": None})
    # Buku pembantu = cermin satu jurnal: satu peristiwa aset / satu penerimaan AR per JE (fixed_asset_service, _ar/receipt)
    await _unique_or_warn(db.asset_events, [("je_id", 1)], "asset_event_je_unique", {"je_id": {"$type": "string"}})
    await _unique_or_warn(db.ar_receipts, [("je_id", 1)], "ar_receipt_je_unique", {"je_id": {"$type": "string"}})
    # Kode aset (tag register aset) unik di antara aset hidup — fixed_asset_service.create_asset
    await _unique_or_warn(db.fixed_assets, [("asset_code", 1)], "fa_asset_code_unique",
                          {"asset_code": {"$type": "string"}, "deleted_at": None})

    # Field umur kebijakan retensi (core.collections.RETENTION) — job harian data_retention memfilter field ini
    await _ensure_retention_indexes(db)
    # Terakhir: index unik id & doc_no (melewati koleksi yang sudah punya index pada field itu)
    await _ensure_identity_indexes(db)

    if INDEX_FAILURES:
        logger.error("ensure_indexes: %d index gagal dibuat — lihat log di atas / scripts/schema_diagnose.py",
                     len(INDEX_FAILURES))
    logger.info("Indexes ensured (with Phase 7E hot-path indexes)")


def serialize(doc: Any) -> Any:
    """Recursively strip Mongo's _id and convert datetime to ISO.

    P2-1 (L-37): pymongo mengembalikan BSON Date sebagai datetime NAIF ber-UTC → ditulis dengan offset `+00:00`
    (dulu tanpa offset: browser membacanya sebagai waktu lokal, tampilan bergeser 7 jam di WIB).
    P3/F1 (ADR-0012, RENCANA_INTEGER_SEN §6): `<field>_sen` & `_money_v` internal — tidak dikirim ke respons.
    F8 bertahap (ADR-0015): sebelum `<k>_sen` (int) dibuang, cermin `<k>` di dict yang sama diganti
    `cents_to_float(<k>_sen)` — respons selalu dari sen, juga untuk dokumen in-memory sebelum insert. Hanya bila `<k>`
    ADA dan berupa angka/kosong/teks angka (bentuk respons tetap; kunci non-uang yang kebetulan bernama sama tidak
    tersentuh — di kode saat ini semua kunci `*_sen` adalah uang)."""
    from datetime import datetime, timezone
    if doc is None:
        return None
    if isinstance(doc, list):
        return [serialize(d) for d in doc]
    if isinstance(doc, dict):
        out = {}
        sen: list = []
        for k, v in doc.items():
            if k == "_id" or (isinstance(k, str) and (k.endswith("_sen") or k == "_money_v")):
                if k != "_id" and k != "_money_v" and isinstance(v, int) and not isinstance(v, bool):
                    sen.append((k[:-4], v))
                continue
            out[k] = serialize(v)
        for base, v in sen:
            if base in out and _mirror_like(out[base]):
                try:
                    out[base] = cents_to_float(v)
                except MoneyError:      # > Rp 10 triliun: cermin apa adanya
                    pass
        return out
    if isinstance(doc, datetime):
        return (doc if doc.tzinfo else doc.replace(tzinfo=timezone.utc)).isoformat()
    return doc


_NUMERIC_TEXT = re.compile(r"^\s*[+-]?\d+(\.\d+)?\s*$")


def _mirror_like(v: Any) -> bool:
    """Nilai yang boleh diganti nilai sen di `serialize`: angka (bukan bool), kosong, atau teks angka kanonik lama."""
    if v is None or (isinstance(v, (int, float)) and not isinstance(v, bool)):
        return True
    return isinstance(v, str) and (not v.strip() or bool(_NUMERIC_TEXT.match(v)))
