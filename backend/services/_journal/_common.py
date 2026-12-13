"""_journal/_common.py — shared helpers for journal_service sub-modules."""
import logging
import uuid
from datetime import datetime, timezone
from typing import Optional

from pymongo.errors import DuplicateKeyError

from core.audit import log as audit_log
from core.db import get_db, serialize
from core.exceptions import AuroraException, ConflictError, ValidationError
from core.tx import tx_active
from services import gl_mapping
from utils.number_series import next_doc_no

logger = logging.getLogger("aurora.journal")
JE_BALANCE_TOLERANCE = 0.01  # A7/SSOT-15: single tolerance


async def _ensure_period_open(period: str) -> None:
    """Periode harus terbuka untuk posting; periode yang belum ada dibuat `open` — KECUALI lebih lama dari periode
    tertutup terakhir (L-31 / R4-23 / E-18: dulu posting ke 2026-07 setelah 2026-11 ditutup membuat 2026-07 `open`).
    Locked/closed → 409 PERIOD_LOCKED."""
    from services._period._common import implicit_status, new_period_doc
    db = get_db()
    p = await db.accounting_periods.find_one({"period": period})
    if not p:
        status, last = await implicit_status(period, db)
        if status != "open":
            raise AuroraException(
                f"Periode {period} belum terdaftar dan lebih lama dari periode tertutup terakhir ({last}) — "
                "posting ditolak (kunci periode tanpa celah). Bukukan koreksi di periode berjalan.",
                code="PERIOD_LOCKED", status_code=409,
            )
        # upsert: dua posting pertama bersamaan ke periode baru tidak bentrok di index unik `period`
        await db.accounting_periods.update_one({"period": period}, {"$setOnInsert": new_period_doc(period, "open")},
                                               upsert=True)
        p = await db.accounting_periods.find_one({"period": period}) or {"status": "open"}
    if p["status"] in ("locked", "closed"):
        raise AuroraException(
            f"Period {period} sudah {p['status']}, tidak bisa post journal",
            code="PERIOD_LOCKED", status_code=409,
        )


def _period_of(date_str: str) -> str:
    return date_str[:7]  # YYYY-MM


MAX_FUTURE_MONTHS = 1  # accrual/payroll entries may be dated up to the end of next month


def normalize_entry_date(entry_date) -> str:
    """FIN-10/FIN-22: entry dates must be real calendar dates (YYYY-MM-DD, optionally with a time part)
    and not far in the future — malformed dates used to slip past period locks ("2019-1-15" → "2019-1-")."""
    from datetime import date as _date
    from core.clock import today_local
    raw = str(entry_date or "").strip()
    try:
        d = _date.fromisoformat(raw[:10])
    except ValueError:
        raise ValidationError("Tanggal jurnal harus berformat YYYY-MM-DD", field="entry_date")
    if len(raw) > 10 and raw[10] not in "T ":
        raise ValidationError("Tanggal jurnal harus berformat YYYY-MM-DD", field="entry_date")
    if len(raw) > 10:
        # L-37: timestamp ber-zona (UTC dari server) → tanggal bisnis WIB, bukan 10 karakter pertama versi UTC
        from core.clock import local_date_of
        d = local_date_of(raw) or d
    t = today_local()
    if (d.year - t.year) * 12 + (d.month - t.month) > MAX_FUTURE_MONTHS:
        raise ValidationError(f"Tanggal jurnal {d.isoformat()} terlalu jauh di masa depan", field="entry_date")
    return d.isoformat()


def _to_sen(value) -> int:
    """Money → integer sen with HALF_UP rounding (no binary-float drift)."""
    from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
    try:
        return int((Decimal(str(value or 0)) * 100).quantize(Decimal("1"), rounding=ROUND_HALF_UP))
    except (InvalidOperation, ValueError):
        raise ValidationError("Nilai debit/kredit jurnal tidak valid")


async def _assert_postable_accounts(coa_ids: set) -> dict:
    """FIN-11: every line must hit an existing, active, postable (non-header) account. Mengembalikan {coa_id: akun}."""
    docs = await get_db().chart_of_accounts.find(
        {"id": {"$in": list(coa_ids)}},
        {"_id": 0, "id": 1, "code": 1, "name": 1, "is_postable": 1, "active": 1, "deleted_at": 1},
    ).to_list(len(coa_ids) + 1)
    found = {d["id"]: d for d in docs}
    for cid in coa_ids:
        d = found.get(cid)
        if not d or d.get("deleted_at"):
            raise ValidationError(f"Akun jurnal tidak ditemukan: {cid}", code="COA_INVALID")
        if d.get("is_postable") is False:
            raise ValidationError(f"Akun {d.get('code')} adalah akun header (tidak bisa diposting)",
                                  code="COA_NOT_POSTABLE")
        if d.get("active") is False:
            raise ValidationError(f"Akun {d.get('code')} tidak aktif", code="COA_INACTIVE")
    return found


async def _post_journal(
    *,
    entry_date: str,
    description: str,
    source_type: str,
    source_id: str,
    lines: list[dict],
    user_id: Optional[str] = None,
    dim_outlet: Optional[str] = None,
    dim_brand: Optional[str] = None,
) -> dict:
    """Generic JE poster. Validates Dr=Cr, opens period, idempotent."""
    db = get_db()
    entry_date = normalize_entry_date(entry_date)
    period = _period_of(entry_date)

    # Idempotency: if a posted JE already exists for this source, skip
    existing = await db.journal_entries.find_one({
        "source_type": source_type, "source_id": source_id,
        "status": "posted", "deleted_at": None,
    })
    if existing:
        return serialize(existing)

    # Filter zero-amount lines, total — amounts are handled in integer sen (FIN-09: float sums of
    # individually rounded lines produced rejected or 1-sen-unbalanced JEs that blocked period close)
    filtered = []
    for ln in lines:
        dr = _to_sen(ln.get("dr"))
        cr = _to_sen(ln.get("cr"))
        if dr == 0 and cr == 0:
            continue
        if dr < 0 or cr < 0 or (dr and cr):
            raise ValidationError("Baris jurnal tidak valid: dr/cr negatif atau terisi keduanya")
        if not ln.get("coa_id"):
            raise ValidationError("Baris jurnal tanpa akun (coa_id)")
        filtered.append({
            "coa_id": ln["coa_id"],
            "coa_code": ln.get("coa_code"),
            "coa_name": ln.get("coa_name"),
            "dr": dr,
            "cr": cr,
            "memo": ln.get("memo"),
            "dim_outlet": ln.get("dim_outlet") or dim_outlet,
            "dim_brand": ln.get("dim_brand") or dim_brand,
            "dim_employee": ln.get("dim_employee"),
            "dim_vendor": ln.get("dim_vendor"),
        })
    if not filtered:
        # Nothing of value to post (e.g. zero-cost movement): don't persist an empty ledger entry.
        logger.info("journal skipped (no non-zero lines) source=%s:%s", source_type, source_id)
        return {"id": None, "doc_no": None, "entry_date": entry_date, "period": period,
                "source_type": source_type, "source_id": source_id, "lines": [],
                "total_dr": 0.0, "total_cr": 0.0, "skipped": "no_amount"}
    accounts = await _assert_postable_accounts({ln["coa_id"] for ln in filtered})
    # L-40 / E-74 (B-19): baris jurnal otomatis selalu membawa kode & nama akun (dulu None bila pemanggil hanya mengirim
    # coa_id → laporan/ekspor per kode akun kehilangan baris itu). Data lama: data_migrations.backfill_journal_coa_codes.
    for ln in filtered:
        acc = accounts.get(ln["coa_id"]) or {}
        ln["coa_code"] = ln["coa_code"] or acc.get("code")
        ln["coa_name"] = ln["coa_name"] or acc.get("name")

    diff = sum(ln["dr"] for ln in filtered) - sum(ln["cr"] for ln in filtered)
    if diff:
        # Each caller-side rounding can leave at most half a sen per line; absorb that residue on the
        # largest line of the lighter side. Anything bigger is a real imbalance.
        if abs(diff) > max(1, (len(filtered) + 1) // 2):
            raise ValidationError(
                f"Journal tidak balance: Dr={sum(ln['dr'] for ln in filtered) / 100}, "
                f"Cr={sum(ln['cr'] for ln in filtered) / 100} (diff={diff / 100})")
        side = "cr" if diff > 0 else "dr"
        target = max((ln for ln in filtered if ln[side]), key=lambda ln: ln[side])
        target[side] += abs(diff)
        target["rounding_adjustment"] = abs(diff) / 100
    for ln in filtered:
        ln["dr"] = ln["dr"] / 100
        ln["cr"] = ln["cr"] / 100
    total_dr = sum(ln["dr"] for ln in filtered)
    total_cr = total_dr

    # FIN-22: only open/create the period once the entry itself is known to be valid
    await _ensure_period_open(period)
    doc_no = await next_doc_no("JAE")
    now = datetime.now(timezone.utc).isoformat()
    doc = {
        "id": str(uuid.uuid4()),
        "doc_no": doc_no,
        "entry_date": entry_date,
        "period": period,
        "source_type": source_type,
        "source_id": source_id,
        "outlet_id": dim_outlet,
        "brand_id": dim_brand,
        "description": description,
        "status": "posted",
        "lines": filtered,
        "total_dr": round(total_dr, 2),
        "total_cr": round(total_cr, 2),
        "posted_by": user_id,
        "posted_at": now,
        "reversal_of": None,
        "created_at": now, "updated_at": now, "deleted_at": None,
    }
    try:
        await db.journal_entries.insert_one(doc)
    except DuplicateKeyError:
        if tx_active():
            # L-20 (audit data 2026-12-12): di dalam transaksi galat tulis sudah membatalkan transaksi di server —
            # membaca entri pemenang di sini gagal (NoSuchTransaction). Seluruh alur dibatalkan dengan 409 yang jelas.
            raise ConflictError(
                f"Jurnal untuk {source_type} {source_id} sudah diposting oleh proses lain secara bersamaan — "
                "muat ulang data lalu periksa sebelum mengulang", code="JOURNAL_ALREADY_POSTED")
        # FIN-28/POS-03: a concurrent request posted this source first (je_source_unique_partial) —
        # posting is idempotent, so hand back that entry instead of failing with a 500.
        existing = await db.journal_entries.find_one({
            "source_type": source_type, "source_id": source_id, "deleted_at": None})
        if existing:
            return serialize(existing)
        raise
    await audit_log(
        user_id=user_id, entity_type="journal_entry", entity_id=doc["id"],
        action="post", after={"source_type": source_type, "source_id": source_id, "doc_no": doc_no},
    )
    return serialize(doc)


async def resolve_payment_target(pm: dict | None, outlet_id: str | None, ba: dict | None = None) -> str:
    """DUP-06: one rule for 'which GL account does this payment method hit'."""
    from services import gl_mapping
    if pm and pm.get("code") == "PETTY":
        return await gl_mapping.resolve("petty_cash", scope_outlet_id=outlet_id)
    if pm and pm.get("bank_account_id"):
        ba = ba or await get_db().bank_accounts.find_one({"id": pm["bank_account_id"]})
        if ba and ba.get("gl_account_id"):
            return ba["gl_account_id"]
    if pm and pm.get("type") == "card":
        return await gl_mapping.resolve("cards_receivable")
    return await gl_mapping.resolve("cash_on_hand")


async def resolve_receipt_target(pm: dict | None, outlet_id: str | None, ba: dict | None = None) -> str:
    """Akun DEBIT untuk penerimaan PENJUALAN per metode bayar (jurnal Daily Sales).

    Berbeda dari pembayaran keluar: uang non-tunai belum ada di kas — QRIS/e-wallet/kartu masuk piutang kartu (cair
    ke bank T+1/T+2 dikurangi MDR), penjualan aplikasi delivery (GoFood/Grab/Shopee) masuk piutang marketplace (cair
    sebagai payout setelah komisi). Sebelumnya QRIS jatuh ke Kas di Tangan sehingga kas fisik & setoran selisih.
    """
    from services import gl_mapping
    if pm and pm.get("code") == "PETTY":
        return await gl_mapping.resolve("petty_cash", scope_outlet_id=outlet_id)
    if pm and pm.get("bank_account_id"):
        ba = ba or await get_db().bank_accounts.find_one({"id": pm["bank_account_id"]})
        if ba and ba.get("gl_account_id"):
            return ba["gl_account_id"]
    kind = (pm or {}).get("type")
    if kind == "deposit":
        # P1-5 (L-18): porsi tagihan yang dibayar dengan DP reservasi melepas Uang Muka Pelanggan (bukan kas masuk)
        return await gl_mapping.resolve("customer_deposit")
    if kind == "marketplace":
        return await gl_mapping.resolve_or("marketplace_receivable", "cards_receivable")
    if kind in ("card", "qris", "ewallet", "e-wallet", "edc"):
        return await gl_mapping.resolve("cards_receivable")
    if kind == "transfer":
        return await gl_mapping.resolve_or("bank_default", "cash_on_hand")
    return await gl_mapping.resolve("cash_on_hand")
