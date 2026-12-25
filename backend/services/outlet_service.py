"""Outlet portal services: daily_sales, petty_cash, urgent_purchase."""
import uuid
from core.clock import period_now as _biz_period, today_str as _biz_today  # SSOT-11: WIB business date
from core.clock import date_label, today_local
from datetime import datetime, timezone
from typing import Optional

from core import idempotency, outbox
from core.audit import log as audit_log
from core.claims import claim_transition, claimed
from core.db import get_db, serialize
from core.money import HALF_UP, apply_rate, cents_to_float, dual, inc_pipeline, pct, read_cents, sen_ready, to_cents
from core.tx import run_in_transaction, tx_active
from services._money.spec import mark as money_mark
from pymongo.errors import DuplicateKeyError

from core.exceptions import (
    ConflictError, ForbiddenError, NotFoundError, ValidationError,
)
from services import journal_service, outlet_reads, petty_cash_rules, upload_service, urgent_purchase_accounts
from services._finance import cash_balances
from utils.rupiah import rp
from core.clock import now_iso as _now


def _c(value) -> int:
    """Nominal input yang sudah lolos `_num` (angka ≥ 0, kosong = 0) → integer sen HALF_UP (P3/F3, ADR-0012)."""
    return to_cents(value or 0, rounding=HALF_UP)


def _rp(sen: int) -> str:
    """Nominal untuk kalimat pesan: 10000050 → "Rp 100.000,50" (tanpa ",00")."""
    n, frac = divmod(abs(int(sen)), 100)
    return f"{'-' if sen < 0 else ''}Rp {n:,}".replace(",", ".") + (f",{frac:02d}" if frac else "")


# =================== DAILY SALES ===================

async def list_daily_sales(
    *, outlet_ids: Optional[list[str]], date_from: Optional[str] = None, date_to: Optional[str] = None,
    status: Optional[str] = None, page: int = 1, per_page: int = 20,
):
    db = get_db()
    q: dict = {"deleted_at": None}
    if outlet_ids is not None and len(outlet_ids) > 0:
        q["outlet_id"] = {"$in": outlet_ids}
    elif outlet_ids is not None and len(outlet_ids) == 0:
        # Empty list means no accessible outlets → return empty
        return [], {"page": page, "per_page": per_page, "total": 0}
    # outlet_ids=None means no restriction (superadmin)
    if date_from:
        q.setdefault("sales_date", {})["$gte"] = date_from
    if date_to:
        q.setdefault("sales_date", {})["$lte"] = date_to
    if status:
        q["status"] = status
    skip = (page - 1) * per_page
    items = await db.daily_sales.find(q).sort([("sales_date", -1), ("created_at", -1)]).skip(skip).limit(per_page).to_list(per_page)
    total = await db.daily_sales.count_documents(q)
    
    # Build outlet lookup map for enrichment. L-59 / E-67 / A2-23: outlet menyimpan `brand_id` (field `brand` tidak
    # pernah ditulis — dulu kolom brand selalu kosong); nama brand dibaca dari master `brands`, `brand` lama tetap
    # dihormati bila ada (pembaca toleran, tanpa migrasi).
    outlets_map = {}
    brand_names = {b.get("id"): b.get("name") or "" async for b in db.brands.find({}, {"_id": 0, "id": 1, "name": 1})}
    async for outlet_doc in db.outlets.find({"deleted_at": None}, {"id": 1, "name": 1, "brand_id": 1, "brand": 1}):
        outlets_map[outlet_doc["id"]] = {
            "name": outlet_doc.get("name", "(Unknown Outlet)"),
            "brand": brand_names.get(outlet_doc.get("brand_id")) or outlet_doc.get("brand") or "",
            "brand_id": outlet_doc.get("brand_id"),
        }
    
    # Enrich each daily sales entry with outlet_name
    enriched_items = []
    for d in items:
        item = serialize(d)
        outlet_id = item.get("outlet_id")
        if outlet_id and outlet_id in outlets_map:
            item["outlet_name"] = outlets_map[outlet_id]["name"]
            item["outlet_brand"] = outlets_map[outlet_id]["brand"]
            item.setdefault("brand_id", outlets_map[outlet_id]["brand_id"])
        else:
            item["outlet_name"] = "(Unknown Outlet)"
            item["outlet_brand"] = ""
        enriched_items.append(item)
    
    return enriched_items, {"page": page, "per_page": per_page, "total": total}


def _num(value, field: str) -> float:
    """Parse a non-negative money/qty value from client input (400 instead of a 500 on junk)."""
    try:
        v = float(value or 0)
    except (TypeError, ValueError):
        raise ValidationError(f"{field} harus berupa angka", field=field)
    if v != v or v in (float("inf"), float("-inf")):
        raise ValidationError(f"{field} harus berupa angka", field=field)
    if v < 0:
        raise ValidationError(f"{field} tidak boleh negatif", field=field)
    return v


async def _validate_draft_payload(payload: dict) -> None:
    """POS-12: reject malformed daily-sales input up front with a 400 (never a 500 at validate time)."""
    sales_date = payload.get("sales_date")
    try:
        datetime.strptime(str(sales_date), "%Y-%m-%d")
    except ValueError:
        raise ValidationError("sales_date harus berformat YYYY-MM-DD", field="sales_date")
    if str(sales_date) > _biz_today():
        raise ValidationError("sales_date tidak boleh di masa depan", field="sales_date")
    for fld in ("channels", "payment_breakdown", "revenue_buckets"):
        rows = payload.get(fld)
        if rows is None:
            continue
        if not isinstance(rows, list) or not all(isinstance(r, dict) for r in rows):
            raise ValidationError(f"{fld} harus berupa list objek", field=fld)
        for i, r in enumerate(rows):
            # B-11: angka-teks dari form ("250000") disimpan sebagai ANGKA — dulu tersimpan teks & `$sum` mengabaikannya
            for k in ("amount", "gross", "discount", "net"):
                if r.get(k) is not None:
                    r[k] = _num(r[k], f"{fld}[{i}].{k}")
    for fld in ("service_charge", "tax_amount"):
        if payload.get(fld) is not None:
            payload[fld] = _num(payload[fld], fld)
    try:
        if int(payload.get("transaction_count") or 0) < 0:
            raise ValueError
    except (TypeError, ValueError):
        raise ValidationError("transaction_count harus bilangan bulat >= 0", field="transaction_count")
    pm_ids = {p.get("payment_method_id") for p in payload.get("payment_breakdown") or []
              if _num(p.get("amount"), "payment_breakdown.amount")}
    if None in pm_ids or "" in pm_ids:
        raise ValidationError("payment_method_id wajib diisi untuk setiap pembayaran",
                              field="payment_breakdown")
    if pm_ids:
        found = await get_db().payment_methods.count_documents(
            {"id": {"$in": list(pm_ids)}, "deleted_at": None})
        if found != len(pm_ids):
            raise ValidationError("payment_method_id tidak dikenal", field="payment_breakdown")


def _sales_tax_type(outlet: dict) -> str:
    """POS-02: restaurant F&B is taxed with PB1/PBJT (regional tax), not PPN — PPN only when the
    outlet is explicitly configured with sales_tax_type='ppn'."""
    return "ppn" if (outlet or {}).get("sales_tax_type") == "ppn" else "pb1"


def _already_submitted(sales_date: str) -> ValidationError:
    return ValidationError(f"Penjualan {date_label(sales_date)} toko ini sudah diajukan ke Finance, jadi tidak bisa diubah lagi. "
                           "Isian terakhir di layar Anda tidak tersimpan. Buka laporannya untuk melihat isinya.",
                           code="DAILY_SALES_SUBMITTED")


def _check_draft_version(row: dict, payload: dict) -> None:
    """Laporan yang sama dibuka di dua perangkat (uji layar 2026-12): simpan kedua dulu menimpa isian pertama tanpa peringatan.
    Kini ditolak bila penulis terakhir bukan formulir ini dan versinya bukan yang sedang diubah. Pemanggil tanpa `draft_ref`
    (Asisten AI, impor) tidak diperiksa: isinya memang dimaksudkan menggantikan."""
    ref = payload.get("draft_ref")
    if ref and row.get("draft_ref") != ref and row.get("updated_at") != payload.get("base_version"):
        raise ConflictError("Laporan toko ini untuk tanggal itu sudah diisi atau diubah di perangkat lain. "
                            "Isian di layar Anda belum disimpan.", code="DRAFT_CHANGED")


async def upsert_daily_sales_draft(payload: dict, *, user: dict) -> dict:
    """Create or update DRAFT daily_sales (one per outlet+date)."""
    db = get_db()
    if not payload.get("outlet_id"):
        raise ValidationError("outlet_id wajib diisi")
    if not payload.get("sales_date"):
        raise ValidationError("sales_date wajib diisi")
    outlet_id = payload["outlet_id"]
    sales_date = payload["sales_date"]
    from core.security import enforce_outlet_scope
    enforce_outlet_scope({**user, "permissions": sorted(await _user_perms(user))}, outlet_id or "__missing__")  # DUP-03
    await _validate_draft_payload(payload)
    outlet = await db.outlets.find_one({"id": outlet_id, "deleted_at": None})
    if not outlet:
        raise ValidationError("Outlet tidak ditemukan", field="outlet_id")

    from services.daily_close_service import assert_day_open
    await assert_day_open(outlet_id, sales_date)
    # FIN-04: one daily sales per outlet+date — no new draft once submitted/validated exists
    if await db.daily_sales.find_one({"outlet_id": outlet_id, "sales_date": sales_date,
                                      "status": {"$in": ["submitted", "validating", "validated"]},
                                      "deleted_at": None}):
        raise _already_submitted(sales_date)
    existing = await db.daily_sales.find_one({
        "outlet_id": outlet_id, "sales_date": sales_date,
        "status": {"$in": ["draft", "rejected"]},
        "deleted_at": None,
    })
    if existing:
        _check_draft_version(existing, payload)

    # FIN-03: voucher discount is computed server-side (never trusted from client)
    payload["voucher_discount_amount"] = await _server_voucher_discount(payload, outlet_id, sales_date,
                                                                        exclude_id=(existing or {}).get("id"))
    # P3/F3 (ADR-0012): semua nominal → sen dulu; grand total & selisih SC dihitung dalam sen, cermin rupiah = turunan
    sc_c, tax_c, vd_c = _c(payload.get("service_charge")), _c(payload.get("tax_amount")), \
        _c(payload.get("voucher_discount_amount"))
    buckets = [{**b, **dual("amount", _c(b.get("amount")))} for b in payload.get("revenue_buckets") or []]
    net_rev_c = sum(b["amount_sen"] for b in buckets)
    grand_c = net_rev_c + sc_c + tax_c - vd_c
    # SSOT-22: SC policy (business rule) is the reference; manual SC input is kept but its variance is recorded
    from services import business_rules_service
    pol = await business_rules_service.resolve_rule(rule_type="service_charge_policy", outlet_id=outlet_id,
                                                    brand_id=outlet.get("brand_id"), on_date=sales_date)
    sc_pct = ((pol or {}).get("rule_data") or {}).get("service_charge_pct") or 0
    exp_c = apply_rate(net_rev_c, sc_pct) if sc_pct else None
    common = {
        **(dual("service_charge_expected", exp_c) if exp_c is not None else
           {"service_charge_expected": None, "service_charge_expected_sen": None}),
        **(dual("service_charge_variance", sc_c - exp_c) if exp_c is not None else
           {"service_charge_variance": None, "service_charge_variance_sen": None}),
        # POS-26: brand comes from the outlet master, never from the client
        "outlet_id": outlet_id, "brand_id": outlet.get("brand_id"),
        "tax_type": _sales_tax_type(outlet),
        "sales_date": sales_date,
        "channels": [{**r, **dual("gross", _c(r.get("gross"))), **dual("discount", _c(r.get("discount"))),
                      **dual("net", _c(r.get("net")))} for r in payload.get("channels") or []],
        "payment_breakdown": [{**p, **dual("amount", _c(p.get("amount")))}
                              for p in payload.get("payment_breakdown") or []],
        "revenue_buckets": buckets,
        **dual("service_charge", sc_c), **dual("tax_amount", tax_c), **dual("grand_total", grand_c),
        **money_mark("daily_sales"),
        "transaction_count": int(payload.get("transaction_count", 0) or 0),
        "notes": payload.get("notes"),
        # Loyalty customer phone (optional — used for auto-award on validation)
        "customer_phone": (payload.get("customer_phone") or "").strip() or None,
        # Sprint C — Voucher fields
        "voucher_code": (payload.get("voucher_code") or "").strip().upper() or None,
        "voucher_type": payload["voucher_type"],     # member | company (M-277), ditentukan server
        **dual("voucher_discount_amount", vd_c),
        "voucher_meta": payload.get("voucher_meta") or None,
        # M-461: pernyataan "tidak ada penjualan" hanya berlaku untuk pengajuan yang menyatakannya — isian berubah → ulang
        "no_sales": False, "no_sales_reason": None,
        "updated_at": _now(), "updated_by": user["id"], "draft_ref": payload.get("draft_ref"),
    }
    async def _update_existing(row: dict) -> dict:
        _check_draft_version(row, payload)
        # Kembali ke draft saat diubah. `rejected_reason` TETAP sampai diajukan ulang (M-236): simpan otomatis tidak boleh
        # menghapus alasan penolakan yang sedang diperbaiki pengguna.
        upd = {**common, "status": "draft"}
        result = await db.daily_sales.find_one_and_update(
            {"id": row["id"], "status": {"$in": ["draft", "rejected"]}, "deleted_at": None,
             **({"updated_at": row.get("updated_at")} if payload.get("draft_ref") else {})},
            {"$set": upd}, return_document=True)
        if not result:
            raise ConflictError("Laporan ini baru saja diajukan atau diubah di tempat lain. Muat ulang halaman, lalu periksa "
                                "isinya.", code="DRAFT_CHANGED")
        await audit_log(user_id=user["id"], entity_type="daily_sales",
                        entity_id=row["id"], action="update")
        if row.get("voucher_code") and row["voucher_code"] != common["voucher_code"]:
            from services.voucher_service import expire_if_due
            await expire_if_due(row["voucher_code"])
        return serialize(result)

    if existing:
        return await _update_existing(existing)
    # Create new
    doc = {
        "id": str(uuid.uuid4()), "status": "draft", "schema_version": 1,
        "created_at": _now(), "deleted_at": None,
        "created_by": user["id"],
        "submitted_at": None, "submitted_by": None,
        "validated_at": None, "validated_by": None,
        "journal_entry_id": None, "rejected_reason": None,
        **common,   # Sprint C — voucher (kode, diskon, meta) ikut `common`
    }
    try:
        await db.daily_sales.insert_one(doc)
    except DuplicateKeyError:
        # POS-01: a concurrent request created the outlet+date record first (unique index
        # ds_outlet_date_unique) — fold this save into that record instead of duplicating revenue.
        row = await db.daily_sales.find_one({"outlet_id": outlet_id, "sales_date": sales_date,
                                             "deleted_at": None})
        if not row or row.get("status") not in ("draft", "rejected"):
            raise _already_submitted(sales_date)
        return await _update_existing(row)
    await audit_log(user_id=user["id"], entity_type="daily_sales", entity_id=doc["id"],
                    action="create")
    return serialize(doc)


async def load_sales_in_scope(id_: str, user: Optional[dict]) -> dict:
    """Fetch a daily_sales record and enforce the caller's outlet scope (no cross-outlet IDOR)."""
    db = get_db()
    s = await db.daily_sales.find_one({"id": id_, "deleted_at": None})
    if not s:
        raise NotFoundError("Daily sales")
    if user is not None:
        from core.security import enforce_outlet_scope
        enforce_outlet_scope(user, s.get("outlet_id") or "__missing__")
    return s


def _sales_revenue_sen(s: dict) -> int:
    return sum(read_cents(b, "amount") for b in s.get("revenue_buckets") or [])


def _is_zero_sales(s: dict) -> bool:
    """Tanpa nominal sama sekali: pendapatan, channel, service charge, pajak, dan pembayaran semuanya 0."""
    return not (_sales_revenue_sen(s) or read_cents(s, "service_charge") or read_cents(s, "tax_amount")
                or any(read_cents(c, f) for c in s.get("channels") or [] for f in ("gross", "discount", "net"))
                or any(read_cents(p, "amount") for p in s.get("payment_breakdown") or []))


def _check_submittable(s: dict, *, grand_total: Optional[float], no_sales: bool, no_sales_reason: str) -> None:
    """Syarat pengajuan: nominal = yang dilihat pengguna (M-460); channel = bucket = pembayaran dan lebih dari 0, kecuali
    toko menyatakan tidak ada penjualan beserta alasannya (M-461)."""
    grand_c = read_cents(s, "grand_total")
    if grand_total is not None and _c(grand_total) != grand_c:
        raise ConflictError(f"Nominal yang tersimpan ({_rp(grand_c)}) berbeda dengan yang tampil di layar Anda "
                            f"({_rp(_c(grand_total))}). Simpan dulu atau muat ulang laporan, periksa, lalu ajukan lagi.",
                            code="TOTAL_MISMATCH", field="grand_total")
    if no_sales:
        if not _is_zero_sales(s):
            raise ValidationError("Laporan ini berisi nominal, jadi tidak bisa diajukan sebagai \"tidak ada penjualan\". "
                                  "Kosongkan semua nominal, atau ajukan seperti biasa.", field="no_sales")
        if not no_sales_reason:
            raise ValidationError("Alasan tidak ada penjualan wajib diisi (mis. toko tutup, listrik padam)",
                                  field="no_sales_reason")
        return
    rev_c = _sales_revenue_sen(s)
    if rev_c <= 0:
        raise ValidationError("Penjualan masih Rp 0, belum bisa diajukan. Isi channel, revenue bucket, dan pembayaran; atau "
                              "pakai tombol \"Toko tutup / tidak ada penjualan\" bila memang tidak ada penjualan.",
                              field="revenue_buckets")
    net_c = sum(read_cents(c, "net") for c in s.get("channels") or [])
    if net_c and abs(net_c - rev_c) >= 100:      # channel opsional (impor/klien lama); selisih < Rp 1 = pembulatan
        raise ValidationError(f"Net channel ({_rp(net_c)}) tidak sama dengan total revenue bucket ({_rp(rev_c)}). "
                              "Samakan dulu di langkah Channel atau Revenue.", field="revenue_buckets")
    # Validate payment vs grand total balance — P3/F3: persis dalam sen (dulu toleransi Rp 1 → kas harian bisa selisih)
    pay_c = sum(read_cents(p, "amount") for p in s.get("payment_breakdown") or [])
    if pay_c != grand_c:
        raise ValidationError(f"Total pembayaran ({_rp(pay_c)}) tidak cocok dengan total diterima ({_rp(grand_c)})")


async def submit_daily_sales(id_: str, *, user: dict, grand_total: Optional[float] = None, no_sales: bool = False,
                             no_sales_reason: Optional[str] = None) -> dict:
    """Ajukan ke Finance. `grand_total` = nominal yang tampil di layar pengaju (opsional untuk klien lama)."""
    db = get_db()
    s = await load_sales_in_scope(id_, user)
    if s["status"] not in ("draft", "rejected"):
        raise ValidationError(f"Status saat ini: {s['status']}, tidak bisa submit")
    from services.daily_close_service import assert_day_open
    await assert_day_open(s["outlet_id"], s["sales_date"])
    reason = (no_sales_reason or "").strip()
    _check_submittable(s, grand_total=grand_total, no_sales=no_sales, no_sales_reason=reason)
    # `updated_at` = versi yang baru diperiksa: simpan otomatis yang menyelip tidak ikut terkirim tanpa diperiksa (M-460)
    res = await db.daily_sales.update_one(
        {"id": id_, "status": {"$in": ["draft", "rejected"]}, "deleted_at": None, "updated_at": s.get("updated_at")},
        {"$set": {"status": "submitted", "submitted_at": _now(), "submitted_by": user["id"], "updated_at": _now(),
                  "rejected_reason": None, "reopened_reason": None, "no_sales": bool(no_sales), "no_sales_reason": reason if no_sales else None}},
    )
    if not res.modified_count:
        raise ConflictError("Daily sales berubah atau sudah disubmit oleh proses lain. Muat ulang, periksa, lalu ajukan lagi.")
    await audit_log(user_id=user["id"], entity_type="daily_sales", entity_id=id_, action="submit",
                    **({"reason": f"Tidak ada penjualan: {reason}"} if no_sales else {}))
    return await get_daily_sales(id_)


_VALIDATING_STALE_SEC = 300  # a crashed validation releases its claim after 5 minutes


async def validate_daily_sales(id_: str, *, user: dict) -> dict:
    db = get_db()
    s = await load_sales_in_scope(id_, user)
    if s["status"] == "validated":
        raise ConflictError("Daily sales sudah divalidasi")
    if s["status"] not in ("submitted", "validating"):
        raise ValidationError(f"Status saat ini: {s['status']}, tidak bisa validate")
    if user["id"] in (s.get("submitted_by"), s.get("created_by")) and "*" not in (user.get("permissions") or []):
        raise ForbiddenError("Pembuat/pengirim daily sales tidak boleh memvalidasi sendiri (SoD)",
                             code="APPROVAL_SOD_VIOLATION")
    # M-461: Rp 0 tidak membuat jurnal — hanya sah bila toko menyatakan tidak ada penjualan
    if _sales_revenue_sen(s) <= 0 and not s.get("no_sales"):
        raise ValidationError("Penjualan ini Rp 0, jadi tidak ada jurnal yang bisa dibuat. Tolak laporan ini dengan alasan agar "
                              "toko mengisi nominalnya, atau mengajukan ulang sebagai \"tidak ada penjualan\".")
    # Phase 3 hardening — block if target period locked
    from services._period import derive_period_from_date, assert_period_unlocked
    target_period = derive_period_from_date(s.get("sales_date"))
    if target_period:
        await assert_period_unlocked(target_period, action="validate Daily Sales")
    # POS-03: claim the record atomically so a double click / retry can never post twice
    stale = datetime.fromtimestamp(datetime.now(timezone.utc).timestamp() - _VALIDATING_STALE_SEC,
                                   timezone.utc).isoformat()
    claim = await db.daily_sales.find_one_and_update(
        {"id": id_, "deleted_at": None,
         "$or": [{"status": "submitted"},
                 {"status": "validating", "validating_at": {"$lt": stale}}]},
        {"$set": {"status": "validating", "validating_at": _now(), "validating_by": user["id"]}},
        return_document=True)
    if not claim:
        raise ConflictError("Daily sales sedang/sudah divalidasi oleh proses lain")
    s = claim
    # FIN-03: claim the voucher atomically BEFORE posting (one voucher = one daily sales)
    claimed = False
    try:
        if s.get("reopen_history"):
            await _release_dropped_vouchers(db, s, user=user)

        async def post():
            return await journal_service.post_for_daily_sales(s, user_id=user["id"])
        if s.get("voucher_type") == "company":      # M-277: voucher perusahaan terpakai + jurnalnya terbit bersama penjualan
            from services._hr.voucher import redeem_in_sales
            je = await redeem_in_sales(s, post, user=user)
        else:
            if s.get("voucher_code"):
                claimed = await _claim_voucher(db, s)
            je = await post()
    except Exception:
        # Release only what this request took, and only when no JE exists for the record.
        posted = await db.journal_entries.find_one(
            {"source_type": "sales", "source_id": journal_service.sales_source_id(s), "deleted_at": None}, {"_id": 1})
        if claimed and not posted:
            await db.redemptions.update_one(
                {"voucher_code": s["voucher_code"], "claimed_reference_id": id_},
                {"$set": {"status": "pending", "claimed_reference_id": None, "claimed_at": None, "claimed_outlet_id": None}})
        if not posted:
            await db.daily_sales.update_one({"id": id_, "status": "validating"},
                                            {"$set": {"status": "submitted", "validating_at": None}})
        raise
    # P1-7 (G1): selesaikan klaim MILIK permintaan ini (`validating` + cap waktu klaimnya) — klaim basi yang diambil alih
    # proses lain tidak ditimpa diam-diam
    await claim_transition("daily_sales", id_, "validating", "validated", set_fields={
        "validated_at": _now(), "validated_by": user["id"], "validating_at": None,
        "journal_entry_id": je["id"]}, extra_filter={"validating_at": s["validating_at"]},
        message="Daily sales sedang divalidasi proses lain (klaim diambil alih) — muat ulang lalu periksa")
    await audit_log(user_id=user["id"], entity_type="daily_sales", entity_id=id_, action="validate")
    await cash_balances.refresh_screens()
    # Phase 7D — Real-time sales anomaly check (best-effort, non-blocking)
    try:
        from services import anomaly_service
        fresh = await db.daily_sales.find_one({"id": id_, "deleted_at": None})
        if fresh:
            await anomaly_service.check_sales_live(fresh, user_id=user["id"])
    except Exception as e:  # noqa: BLE001
        import logging as _logging
        _logging.getLogger("aurora.outlet").warning("sales anomaly check failed: %s", e)
    # Loyalty points are now handled by the Cashier Points Entry screen.
    # Daily Sales no longer auto-awards loyalty points.
    # (Disconnected in Sprint Loyalty-Cashier, May 2026)

    return await get_daily_sales(id_)


async def _server_voucher_discount(payload: dict, outlet_id: str, sales_date: str, *, exclude_id: Optional[str]) -> float:
    code = (payload.get("voucher_code") or "").strip().upper()
    payload["voucher_type"] = None
    if not code:
        return 0.0
    from services.voucher_service import COMPANY, validate_voucher, get_voucher_rules
    v = await validate_voucher(code, outlet_id=outlet_id, sales_date=sales_date,
                               customer_phone=payload.get("customer_phone"), for_discount=True, held_by=exclude_id)
    if not v.get("valid"):
        raise ValidationError(f"Voucher tidak bisa dipakai: {v.get('message')}", field="voucher_code")
    payload["voucher_type"] = v["voucher_type"]
    db = get_db()
    other = await db.daily_sales.find_one({"voucher_code": code, "deleted_at": None,
                                           "status": {"$in": ["draft", "submitted", "validated"]},
                                           "id": {"$ne": exclude_id}})
    if other:
        raise ValidationError(f"Voucher {code} sudah dipakai di daily sales lain ({other.get('sales_date')})",
                              field="voucher_code")
    # ADR-0012: pendapatan, diskon & batas dalam integer sen (HALF_UP); persen voucher lewat money.pct
    revenue = sum(read_cents(b, "amount") for b in payload.get("revenue_buckets", []))
    if v.get("discount_type") == "percentage":
        amount = pct(revenue, v.get("discount_value") or 0)
    else:
        amount = to_cents(v.get("discount_value") or 0, rounding=HALF_UP)
    cap = (await get_voucher_rules()).get("max_discount_amount")
    if cap and v["voucher_type"] != COMPANY:
        amount = min(amount, to_cents(cap, rounding=HALF_UP))
    return cents_to_float(min(amount, revenue))


async def _claim_voucher(db, s: dict) -> bool:
    """Voucher member terpakai oleh laporan `s`; False bila sudah dipakai laporan ini juga (validasi diulang). Berlaku atau
    tidaknya dinilai pada tanggal penjualan, bukan tanggal validasi."""
    from services.voucher_service import member_problem
    code = s["voucher_code"]
    r = await db.redemptions.find_one({"voucher_code": code}) or {}
    if r.get("status") == "claimed" and r.get("claimed_reference_id") == s["id"]:
        return False
    problem = member_problem(r, on=s["sales_date"]) if r else f"Voucher {code} tidak ditemukan."
    if not problem and r["status"] in ("pending", "expired"):
        res = await db.redemptions.update_one(
            {"id": r["id"], "status": r["status"]},
            {"$set": {"status": "claimed", "claimed_at": _now(), "claimed_reference_type": "daily_sales",
                      "claimed_reference_id": s["id"], "claimed_outlet_id": s["outlet_id"], "updated_at": _now()}})
        if res.modified_count:
            return True
    raise ValidationError(f"{problem or f'Voucher {code} sudah dipakai.'} Tolak laporan ini agar toko menghapus vouchernya.")


async def _release_dropped_vouchers(db, s: dict, *, user: dict) -> None:
    """M-462: laporan yang dibuka kembali tetap memegang vouchernya sampai disahkan lagi. Kode yang dihapus atau diganti saat
    diperbaiki baru dilepas di sini, supaya pelanggan bisa memakainya lagi bila masa berlakunya belum lewat."""
    from services.voucher_service import expire_if_due
    dropped = {"claimed_reference_type": "daily_sales", "claimed_reference_id": s["id"], "status": "claimed",
               "voucher_code": {"$ne": s.get("voucher_code")}}
    codes = await db.redemptions.distinct("voucher_code", dropped)
    await db.redemptions.update_many(
        dropped, {"$set": {"status": "pending", "claimed_reference_id": None, "claimed_at": None, "claimed_outlet_id": None,
                           "updated_at": _now()}})
    for code in codes:
        await expire_if_due(code)
    from services._hr.voucher import release_from_sales
    await release_from_sales(s, user=user)


async def sales_notice_recipients(s: dict, *, exclude: str) -> list[str]:
    """Penerima kabar untuk toko (M-236): pengisi & pengaju laporan + pengguna berizin mengajukan yang ditugaskan di toko
    itu. Tidak ada yang ditugaskan khusus → siapa pun yang lingkupnya mencakup toko itu (kabar tidak boleh hilang)."""
    from core.security import outlet_in_scope, users_with_any_perm
    users = await users_with_any_perm(["outlet.daily_sales.submit", "outlet.daily_sales.create"],
                                      projection={"_id": 0, "id": 1, "outlet_ids": 1, "permissions": 1})
    senders = {s.get("submitted_by"), s.get("created_by")}
    ids = {u["id"] for u in users if u["id"] in senders or s.get("outlet_id") in (u.get("outlet_ids") or [])}
    ids = ids or {u["id"] for u in users if outlet_in_scope(u, s.get("outlet_id"))}
    return sorted(ids - {exclude})


async def reject_daily_sales(id_: str, *, user: dict, reason: str) -> dict:
    db = get_db()
    s = await load_sales_in_scope(id_, user)
    reason = (reason or "").strip()
    if not reason:
        raise ValidationError("Alasan penolakan wajib diisi", field="reason")
    outlet = await db.outlets.find_one({"id": s.get("outlet_id")}, {"_id": 0, "name": 1}) or {}
    notice = {"type": "warn", "title": f"Penjualan {date_label(s.get('sales_date'))} ditolak Finance: {outlet.get('name') or 'toko'}",
              "body": f"Alasan: {reason}. Nominal {_rp(read_cents(s, 'grand_total'))}. Perbaiki lalu ajukan ulang.",
              "link": f"/outlet/daily-sales/{id_}/edit", "source_type": "daily_sales", "source_id": id_}
    recipients = await sales_notice_recipients(s, exclude=user["id"])

    async def _write() -> list[str]:
        res = await db.daily_sales.update_one(
            {"id": id_, "status": "submitted", "deleted_at": None},
            {"$set": {"status": "rejected", "rejected_reason": reason, "updated_at": _now()}},
        )
        if not res.modified_count:
            raise ValidationError("Hanya daily sales berstatus submitted yang bisa ditolak")
        return [await outbox.enqueue("notification.push", {"user_id": uid, **notice},
                                     key=f"daily_sales:{id_}:rejected:{s.get('submitted_at')}:{uid}",
                                     source_type="daily_sales", source_id=id_) for uid in recipients]
    keys = await run_in_transaction(_write)
    await audit_log(user_id=user["id"], entity_type="daily_sales", entity_id=id_,
                    action="reject", reason=reason)
    await outbox.flush(keys)
    return await get_daily_sales(id_)


async def get_daily_sales(id_: str, *, user: Optional[dict] = None) -> dict:
    return serialize(await load_sales_in_scope(id_, user))


async def daily_sales_detail(id_: str, *, user: dict) -> dict:
    """Rincian untuk layar toko & layar pemeriksa Finance (M-235): nama toko dan nama metode bayar ikut dikirim, supaya
    pemeriksa tidak perlu izin Master Data (entri lama hanya menyimpan payment_method_id)."""
    d = await get_daily_sales(id_, user=user)
    db = get_db()
    d["outlet_name"] = ((await db.outlets.find_one({"id": d.get("outlet_id")}, {"_id": 0, "name": 1})) or {}).get("name")
    rows = d.get("payment_breakdown") or []
    ids = [p["payment_method_id"] for p in rows if p.get("payment_method_id") and not p.get("payment_method_name")]
    if ids:
        names = {m["id"]: m.get("name") async for m in db.payment_methods.find({"id": {"$in": ids}}, {"_id": 0, "id": 1, "name": 1})}
        for p in rows:
            p["payment_method_name"] = p.get("payment_method_name") or names.get(p.get("payment_method_id"))
    from services import daily_close_service as closing   # siklus impor: daily_close_service memakai modul ini
    d["daily_close"] = await closing.close_summary(d.get("outlet_id"), d.get("sales_date"))   # slip setoran hari itu, bila sudah ditutup
    d["cash_count"] = await closing.cash_count_of(d)                                          # hitungan uang laci (M-228)
    return d


# =================== PETTY CASH ===================

async def list_petty_cash(
    *, outlet_ids: Optional[list[str]], date_from: Optional[str] = None, date_to: Optional[str] = None,
    page: int = 1, per_page: int = 20,
):
    db = get_db()
    q: dict = {"deleted_at": None}
    if outlet_ids is not None and len(outlet_ids) > 0:
        q["outlet_id"] = {"$in": outlet_ids}
    elif outlet_ids is not None and len(outlet_ids) == 0:
        return [], {"page": page, "per_page": per_page, "total": 0}
    if date_from:
        q.setdefault("txn_date", {})["$gte"] = date_from
    if date_to:
        q.setdefault("txn_date", {})["$lte"] = date_to
    skip = (page - 1) * per_page
    items = await db.petty_cash_transactions.find(q).sort([("txn_date", -1), ("created_at", -1)]).skip(skip).limit(per_page).to_list(per_page)
    total = await db.petty_cash_transactions.count_documents(q)
    # Compute current balance per outlet (simple sum of all postings)
    return [serialize(d) for d in items], {"page": page, "per_page": per_page, "total": total}


# Nominal bertanda transaksi kas kecil posted: isi ulang & penyesuaian masuk = +, lainnya (belanja, penyesuaian keluar) = −.
# Satu rumus untuk saldo per toko (`petty_cash_balance`) dan ringkasan beranda toko (`petty_cash_balance_by_outlet`).
# P3/F3: dijumlah dalam sen (`amount_sen`, integer) — tanpa geseran float.
_PC_SIGNED_AMOUNT = {"$cond": [
    {"$or": [{"$eq": ["$type", "replenish"]},
             {"$and": [{"$eq": ["$type", "adjustment"]}, {"$ne": ["$direction", "out"]}]}]},
    "$amount_sen",
    {"$multiply": ["$amount_sen", -1]},
]}


async def petty_cash_balance_cents(outlet_id: str) -> int:
    cursor = get_db().petty_cash_transactions.aggregate([
        {"$match": {"outlet_id": outlet_id, "deleted_at": None, "status": "posted"}},
        {"$group": {"_id": None, "total": {"$sum": _PC_SIGNED_AMOUNT}}},
    ])
    res = await cursor.to_list(1)
    return int(res[0]["total"] or 0) if res else 0


async def petty_cash_balance(outlet_id: str) -> float:
    return cents_to_float(await petty_cash_balance_cents(outlet_id))


async def petty_cash_balance_by_outlet(scope_filter: dict) -> dict[str, float]:
    """Saldo kas kecil per toko {outlet_id: saldo} untuk filter lingkup `scope_filter` ({} = semua toko).

    P3 / G8: dulu agregat sendiri di `routers/outlet.py` (/outlet/home) dengan rumus yang berbeda — penyesuaian KELUAR
    dihitung sebagai tambahan saldo, sehingga beranda toko tidak sama dengan halaman Kas Kecil. Kini satu rumus."""
    cursor = get_db().petty_cash_transactions.aggregate([
        {"$match": {**scope_filter, "deleted_at": None, "status": "posted"}},
        {"$group": {"_id": "$outlet_id", "balance": {"$sum": _PC_SIGNED_AMOUNT}}},
    ])
    return {d["_id"]: cents_to_float(int(d["balance"] or 0)) for d in await cursor.to_list(50) if d.get("_id")}


# ── Saldo kas kecil atomik (L-29 / A2-13 / R4-05, audit data 2026-12-12) ─────────────────────────────────────────
# Dulu: saldo = agregat Σ transaksi, dicek lalu baris disisipkan → dua pembelian bersamaan (masing-masing ≤ saldo)
# sama-sama lolos dan saldo jadi minus. Sekarang setiap mutasi yang mengubah saldo memesan/menambah saldo di SATU dokumen
# per toko (`petty_cash_balances`) dengan `$inc` bersyarat (`balance >= nominal`) — hanya satu pemanggil yang menang.
# Dokumen saldo dibuat malas dari Σ transaksi posted (instalasi lama), `_id` = kunci toko sehingga pembuatan bersamaan
# tidak menghasilkan dua dokumen. Σ transaksi tetap sumber kebenaran laporan (`petty_cash_balance`).
# P3/F3: saldo = `balance_sen` (integer) lewat `money.inc_pipeline`; syarat saldo cukup dalam sen (dulu toleransi 0,005).


def _pc_key(outlet_id: str) -> str:
    return f"pcb:{outlet_id}"


async def _ensure_pc_balance(outlet_id: str) -> None:
    db = get_db()
    key = _pc_key(outlet_id)
    if await db.petty_cash_balances.find_one({"_id": key}, {"_id": 1}):
        return
    bal_c = await petty_cash_balance_cents(outlet_id)
    try:
        await db.petty_cash_balances.update_one(
            {"_id": key},
            {"$setOnInsert": {"id": key, "outlet_id": outlet_id, **dual("balance", bal_c),
                              "initialized_from_sum": cents_to_float(bal_c), **money_mark("petty_cash_balances"),
                              "created_at": _now(), "deleted_at": None}},
            upsert=True)
    except DuplicateKeyError:  # dibuat permintaan lain bersamaan — dokumen yang ada dipakai
        pass


async def _pc_take(outlet_id: str, cents: int) -> int:
    """Kurangi saldo kas kecil (sen) secara atomik; saldo tidak cukup → ValidationError (tidak ada yang berubah).
    → saldo baru (sen). Dokumen saldo lama yang belum dimigrasi (`sen_ready`) tidak cocok → gagal tertutup."""
    from pymongo import ReturnDocument
    await _ensure_pc_balance(outlet_id)
    doc = await get_db().petty_cash_balances.find_one_and_update(
        {"_id": _pc_key(outlet_id), **sen_ready("balance"), "balance_sen": {"$gte": cents}},
        inc_pipeline("balance", -cents) + [{"$set": {"updated_at": _now()}}], return_document=ReturnDocument.AFTER)
    if not doc:
        cur = await get_db().petty_cash_balances.find_one({"_id": _pc_key(outlet_id)}, {"_id": 0})
        if cur is not None and cur.get("balance_sen") is None:
            raise ConflictError("Saldo kas kecil belum dimigrasi ke sen (money_sen.petty_cash_balances) — hubungi admin")
        raise _pc_short(cur or {}, cents)
    return doc["balance_sen"]


async def _pc_assert_enough(outlet_id: str, cents: int) -> None:
    """Belanja yang masih menunggu persetujuan tidak memesan saldo; saldo dicek lagi secara atomik saat disetujui."""
    await _ensure_pc_balance(outlet_id)
    cur = await get_db().petty_cash_balances.find_one({"_id": _pc_key(outlet_id)}, {"_id": 0}) or {}
    if read_cents(cur, "balance") < cents:
        raise _pc_short(cur, cents)


def _pc_short(cur: dict, cents: int) -> ValidationError:
    return ValidationError(f"Saldo kas kecil tidak cukup. Saldo sekarang {rp(cents_to_float(read_cents(cur, 'balance')))}, "
                           f"butuh {rp(cents_to_float(cents))}.", field="amount")


async def _pc_give(outlet_id: str, cents: int) -> int:
    """Tambah saldo kas kecil (replenish/penyesuaian masuk, atau mengembalikan pesanan saldo yang batal). → saldo (sen)."""
    from pymongo import ReturnDocument
    await _ensure_pc_balance(outlet_id)
    doc = await get_db().petty_cash_balances.find_one_and_update(
        {"_id": _pc_key(outlet_id), **sen_ready("balance")},
        inc_pipeline("balance", cents) + [{"$set": {"updated_at": _now()}}], return_document=ReturnDocument.AFTER)
    if not doc:
        raise ConflictError("Saldo kas kecil belum dimigrasi ke sen (money_sen.petty_cash_balances) — hubungi admin")
    return doc["balance_sen"]


# Status petty cash yang menunggu keputusan. Akhir: "posted" (berjurnal) atau "rejected" (tidak ada "draft").
PETTY_CASH_PENDING_STATUSES = ("pending_approval", "approving")


async def petty_cash_pending_count(outlet_id: str) -> int:
    """Jumlah transaksi petty cash yang menunggu persetujuan — fungsi baca resmi untuk konsumen lain."""
    return await get_db().petty_cash_transactions.count_documents(
        {"outlet_id": outlet_id, "deleted_at": None, "status": {"$in": list(PETTY_CASH_PENDING_STATUSES)}})


async def _load_petty_cash(txn_id: str) -> dict:
    return serialize(await get_db().petty_cash_transactions.find_one({"id": txn_id}, {"_id": 0}))


async def add_petty_cash(payload: dict, *, user: dict) -> dict:
    """Catat transaksi kas kecil. Idempoten per `Idempotency-Key`/`idempotency_key` (audit P0-15 / L-09): POST
    yang diulang dengan kunci sama mengembalikan transaksi pertama, tidak membuat baris kedua."""
    return await idempotency.run_once("petty_cash.create", idempotency.key_from(payload), user_id=user["id"],
                                      payload=payload, run=lambda: _add_petty_cash(payload, user=user),
                                      load=_load_petty_cash)


async def _add_petty_cash(payload: dict, *, user: dict) -> dict:
    from core.exceptions import require_fields
    require_fields(payload, "outlet_id")
    db = get_db()
    outlet_id = payload["outlet_id"]
    from core.security import enforce_outlet_scope
    enforce_outlet_scope({**user, "permissions": sorted(await _user_perms(user))}, outlet_id or "__missing__")  # DUP-03
    if payload.get("type") not in ("purchase", "replenish", "adjustment"):
        raise ValidationError("type harus purchase / replenish / adjustment")
    if _num(payload.get("amount"), "amount") <= 0:
        raise ValidationError("Amount harus > 0")
    try:
        datetime.strptime(str(payload.get("txn_date")), "%Y-%m-%d")
    except ValueError:
        raise ValidationError("txn_date harus berformat YYYY-MM-DD", field="txn_date")
    # POS-10: a closed day is frozen for petty cash too (it is part of the day's cash count)
    from services.daily_close_service import assert_day_open
    await assert_day_open(outlet_id, payload["txn_date"])
    # FIN-05: belanja selalu berjurnal; isi ulang/penyesuaian menunggu persetujuan dulu
    direction = "out" if payload.get("direction") == "out" else "in"
    amount_c = _c(payload["amount"])
    is_purchase = payload["type"] == "purchase"
    # M-240: akun beban dari kategori. M-382: struk & batas dari Aturan Bisnis toko itu.
    category = await petty_cash_rules.resolve_category(payload) if is_purchase else \
        {"category_id": None, "category_name": None, "gl_account_id": None}
    policy = await petty_cash_rules.policy_for(outlet_id, payload["txn_date"]) if is_purchase else None
    await petty_cash_rules.assert_receipt(policy, payload.get("receipt_url"))
    doc = {
        "id": str(uuid.uuid4()),
        "outlet_id": outlet_id,
        "txn_date": payload["txn_date"],
        "type": payload["type"],
        "direction": direction if payload["type"] == "adjustment" else None,
        **dual("amount", amount_c),
        "description": payload.get("description", ""),
        "item_text": payload.get("item_text"),
        "item_id": payload.get("item_id"),
        "vendor_text": payload.get("vendor_text"),
        "vendor_id": payload.get("vendor_id"),
        **category,
        "receipt_url": payload.get("receipt_url"),
        "notes": payload.get("notes"),
        "status": "pending_approval", "approval_reasons": [],
        "balance_after": None, "balance_after_sen": None, **money_mark("petty_cash_transactions"),
        "journal_entry_id": None,
        "created_at": _now(), "updated_at": _now(), "deleted_at": None,
        "created_by": user["id"],
    }
    if not is_purchase:
        return await _petty_cash_waiting(doc, user=user)
    async with petty_cash_rules.limit_lock(outlet_id, policy):
        reasons = await petty_cash_rules.approval_reasons(policy, outlet_id=outlet_id, on_date=doc["txn_date"], amount_sen=amount_c)
        if reasons:
            await _pc_assert_enough(outlet_id, amount_c)
            return await _petty_cash_waiting({**doc, "approval_reasons": reasons}, user=user)
        return await _post_petty_cash_purchase({**doc, "status": "posted"}, amount_c, user=user)


async def _petty_cash_waiting(doc: dict, *, user: dict) -> dict:
    """Simpan transaksi yang menunggu persetujuan dan kabari penyetujunya. Belum mengubah saldo & belum berjurnal (FIN-05 —
    keduanya dibukukan saat `approve_petty_cash`). Dulu jurnal sudah diposting saat dibuat → GL ≠ saldo kas kecil."""
    async def _write() -> list[str]:
        await get_db().petty_cash_transactions.insert_one(dict(doc))
        return await petty_cash_rules.enqueue_waiting(doc, user=user)
    keys = await run_in_transaction(_write)
    await outbox.flush(keys)
    await upload_service.link_receipt(doc["receipt_url"], source_type="petty_cash", source_id=doc["id"], user=user)
    await audit_log(user_id=user["id"], entity_type="petty_cash", entity_id=doc["id"], action="create")
    return serialize(doc)


async def _post_petty_cash_purchase(doc: dict, amount_c: int, *, user: dict) -> dict:
    db, outlet_id = get_db(), doc["outlet_id"]
    # L-29 / A2-13 (audit 2026-12-12): saldo dipesan atomik ($inc bersyarat) → pembelian paralel tidak bisa membuat saldo
    # minus; baris + jurnal + saldo = satu transaksi (core/tx.py). Fallback standalone: kompensasi bila jurnal gagal
    # (dulu baris sudah "posted" walau jurnalnya gagal).
    await _ensure_pc_balance(outlet_id)

    async def _write() -> dict:
        row = {**doc, **dual("balance_after", await _pc_take(outlet_id, amount_c))}
        row.pop("_id", None)
        inserted = False
        try:
            await db.petty_cash_transactions.insert_one(row)
            inserted = True
            je = await journal_service.post_for_petty_cash(row, user_id=user["id"])
            if je and je.get("id"):
                await db.petty_cash_transactions.update_one({"id": row["id"]}, {"$set": {"journal_entry_id": je["id"]}})
                row["journal_entry_id"] = je["id"]
        except BaseException:
            if not tx_active():
                if inserted:
                    await db.petty_cash_transactions.delete_one({"id": row["id"], "journal_entry_id": None})
                await _pc_give(outlet_id, amount_c)
            raise
        return row

    out = await run_in_transaction(_write)
    await upload_service.link_receipt(out["receipt_url"], source_type="petty_cash", source_id=out["id"], user=user)
    await audit_log(user_id=user["id"], entity_type="petty_cash", entity_id=out["id"], action="create")
    return serialize(out)


async def approve_petty_cash(id_: str, *, user: dict) -> dict:
    """FIN-05: setujui isi ulang/penyesuaian/belanja di atas batas (M-382) → jurnal, lalu saldo berubah."""
    db = get_db()
    doc = await db.petty_cash_transactions.find_one({"id": id_, "deleted_at": None})
    if not doc:
        raise NotFoundError("Petty cash")
    if doc.get("status") in ("approving", "posted"):
        raise ConflictError(f"Transaksi sudah/sedang disetujui (status {doc.get('status')})")
    if doc.get("status") != "pending_approval":
        raise ValidationError(f"Status saat ini: {doc.get('status')}")
    from services._approval.permissions import enforce_sod
    await enforce_sod("petty_cash", doc, user)          # P2-5: pengecualian hanya izin eksplisit finance.sod.override
    cash_out = doc["type"] == "purchase" or (doc["type"] == "adjustment" and doc.get("direction") == "out")
    amount = read_cents(doc, "amount")
    await _ensure_pc_balance(doc["outlet_id"])
    # Klaim atomik pending_approval → approving → posted (core/claims): setujui ganda/bersamaan = 1 jurnal, sisanya 409
    # (dulu 400 "sedang diproses"; audit 2026-12-12 P0-7 / L-06). L-29: saldo diubah lewat `$inc` (keluar: bersyarat
    # saldo cukup) bersama jurnal dalam satu transaksi; gagal → saldo dikembalikan & status kembali pending_approval.
    done: dict = {"approved_by": user["id"]}

    async def _effects() -> tuple:
        new_bal = await (_pc_take(doc["outlet_id"], amount) if cash_out else _pc_give(doc["outlet_id"], amount))
        try:
            je = await journal_service.post_for_petty_cash(doc, user_id=user["id"])
        except BaseException:
            if not tx_active():
                await (_pc_give(doc["outlet_id"], amount) if cash_out else _pc_take(doc["outlet_id"], amount))
            raise
        return je, new_bal

    async with claimed("petty_cash_transactions", id_, "pending_approval", "approving", "posted", done_fields=done,
                       message="Transaksi kas kecil sedang/sudah disetujui pengguna lain — muat ulang halaman"):
        je, new_bal = await run_in_transaction(_effects)
        done.update({"approved_at": _now(), "journal_entry_id": je["id"] if je else None,
                     **dual("balance_after", new_bal)})
    await outbox.flush(await petty_cash_rules.enqueue_decided(doc, approved=True, user=user))
    await audit_log(user_id=user["id"], entity_type="petty_cash", entity_id=id_, action="approve")
    return serialize(await db.petty_cash_transactions.find_one({"id": id_}))


async def reject_petty_cash(id_: str, *, reason: str, user: dict) -> dict:
    """Tolak transaksi yang menunggu: tanpa jurnal & tanpa perubahan saldo. Jalan keluar wajib sejak transaksi
    yang menunggu menahan tutup harian (`daily_close_service`): salah input tidak boleh membuat hari tidak bisa ditutup."""
    if not (reason or "").strip():
        raise ValidationError("Alasan penolakan wajib diisi", field="reason")
    doc = await claim_transition(
        "petty_cash_transactions", id_, "pending_approval", "rejected",
        set_fields={"rejected_reason": reason.strip(), "rejected_by": user["id"], "rejected_at": _now()},
        message="Transaksi kas kecil sudah diproses — muat ulang halaman")
    await outbox.flush(await petty_cash_rules.enqueue_decided(doc, approved=False, user=user, reason=reason.strip()))
    await audit_log(user_id=user["id"], entity_type="petty_cash", entity_id=id_, action="reject",
                    before={"status": "pending_approval"}, after={"status": "rejected"}, reason=reason.strip())
    return serialize(doc)


# =================== URGENT PURCHASE ===================

async def list_urgent_purchases(
    *, outlet_ids: Optional[list[str]], status: Optional[str] = None,
    page: int = 1, per_page: int = 20,
):
    db = get_db()
    q: dict = {"deleted_at": None}
    if outlet_ids is not None and len(outlet_ids) > 0:
        q["outlet_id"] = {"$in": outlet_ids}
    elif outlet_ids is not None and len(outlet_ids) == 0:
        return [], {"page": page, "per_page": per_page, "total": 0}
    if status:
        q["status"] = status
    skip = (page - 1) * per_page
    items = await db.urgent_purchases.find(q).sort([("purchase_date", -1)]).skip(skip).limit(per_page).to_list(per_page)
    total = await db.urgent_purchases.count_documents(q)
    return [serialize(d) for d in items], {"page": page, "per_page": per_page, "total": total}


async def _load_urgent_purchase(up_id: str) -> dict:
    return serialize(await get_db().urgent_purchases.find_one({"id": up_id}, {"_id": 0}))


async def create_urgent_purchase(payload: dict, *, user: dict) -> dict:
    """Buat urgent purchase. Idempoten per `Idempotency-Key`/`idempotency_key` (audit P0-15 / L-09)."""
    return await idempotency.run_once("urgent_purchase.create", idempotency.key_from(payload), user_id=user["id"],
                                      payload=payload, run=lambda: _create_urgent_purchase(payload, user=user),
                                      load=_load_urgent_purchase)


async def _create_urgent_purchase(payload: dict, *, user: dict) -> dict:
    from core.exceptions import require_fields
    # L-39 / A2-14 (audit 2026-12-12): tanggal wajib & valid (dulu KeyError → 500), nominal per item > 0 dan total > 0
    # (dulu total negatif diterima → jurnal kredit beban / "kas masuk" fiktif saat disetujui).
    require_fields(payload, "outlet_id", "purchase_date")
    db = get_db()
    outlet_id = payload["outlet_id"]
    from core.security import enforce_outlet_scope
    enforce_outlet_scope({**user, "permissions": sorted(await _user_perms(user))}, outlet_id or "__missing__")  # DUP-03
    try:
        datetime.strptime(str(payload.get("purchase_date")), "%Y-%m-%d")
    except ValueError:
        raise ValidationError("purchase_date harus berformat YYYY-MM-DD", field="purchase_date")
    items = payload.get("items", [])
    if not isinstance(items, list) or not items:
        raise ValidationError("Minimal 1 item", field="items")
    clean_items = []
    for i, it in enumerate(items):
        if not isinstance(it, dict):
            raise ValidationError(f"Item {i + 1} tidak valid", field=f"items[{i}]")
        it_total = _num(it.get("total"), f"items[{i}].total")
        if it_total <= 0:
            raise ValidationError(f"Nominal item {i + 1} ({it.get('name') or '-'}) harus > 0", field=f"items[{i}].total")
        clean_items.append({**it, "total": it_total})  # payload tidak diubah (sidik jari Idempotency-Key)
    items = clean_items
    total_c = sum(_c(it["total"]) for it in items)   # P3/F3: Σ dalam sen (dulu round(Σ float, 2))
    total = cents_to_float(total_c)
    if total <= 0:
        raise ValidationError("Total urgent purchase harus > 0", field="items")
    forecast_guard_reason = (payload.get("forecast_guard_reason") or "").strip() or None

    # Pre-check forecast guard (urgent purchase doesn't post a JE on creation, but still
    # captures intent and prevents MTD self-counting later when admin approves)
    pre_check_verdict = None
    try:
        from services import forecast_guard_service
        pre_check_verdict = await forecast_guard_service.check_expense(
            amount=total, outlet_id=outlet_id, kind="expense",
            period=(payload["purchase_date"] or "")[:7] or None,
        )
    except Exception:  # noqa: BLE001
        import logging as _logging
        _logging.getLogger("aurora.forecast_guard").exception("guard pre-check failed for UP")

    from utils.number_series import next_doc_no
    doc = {
        "id": str(uuid.uuid4()),
        "doc_no": None,         # diisi sesudah lolos cek anggaran
        "outlet_id": outlet_id,
        "purchase_date": payload["purchase_date"],
        "vendor_id": payload.get("vendor_id"),
        "vendor_text": payload.get("vendor_text"),
        "items": items,
        **dual("total", total_c), **money_mark("urgent_purchases"),
        "payment_method_id": payload.get("payment_method_id"),
        "paid_by": payload.get("paid_by"),
        "receipt_url": payload.get("receipt_url"),
        "notes": payload.get("notes"),
        "forecast_guard_reason": forecast_guard_reason,
        "suggested_gl_id": payload.get("suggested_gl_id"),      # saran akun yang diterapkan pembuat (M-247)
        "status": "submitted",
        "approved_by": None, "approved_at": None,
        "journal_entry_id": None,
        "created_at": _now(), "updated_at": _now(), "deleted_at": None,
        "created_by": user["id"],
    }
    from services import outlet_budget_service
    async with outlet_budget_service.spend_lock(outlet_id):         # M-082: belanja mendadak ikut memakai anggaran toko
        doc["budget_date"] = outlet_budget_service.budget_day(payload["purchase_date"])
        outlet_budget_service.ensure_allowed(await outlet_budget_service.check_purchase(
            outlet_id=outlet_id, bucket="other", amount_c=total_c, on_date=doc["budget_date"], doc_date=payload["purchase_date"],
            noun="Belanja ini"))
        doc["doc_no"] = await next_doc_no("UP")
        await db.urgent_purchases.insert_one(doc)
    await upload_service.link_receipt(doc["receipt_url"], source_type="urgent_purchase", source_id=doc["id"], user=user)
    await audit_log(user_id=user["id"], entity_type="urgent_purchase",
                    entity_id=doc["id"], action="create")

    # Persist guard log if pre-check produced a verdict
    if pre_check_verdict is not None:
        try:
            from services import forecast_guard_service
            await forecast_guard_service.log_verdict(
                verdict=pre_check_verdict,
                source_type="urgent_purchase",
                source_id=doc["id"],
                source_doc_no=doc["doc_no"],
                reason=forecast_guard_reason,
                user_id=user["id"],
            )
        except Exception:  # noqa: BLE001
            import logging as _logging
            _logging.getLogger("aurora.forecast_guard").exception("guard log failed for UP")

    return serialize(doc)


async def urgent_purchase_detail(up: dict) -> dict:
    """Isi dokumen untuk penyetuju: barang + akun GL yang akan dipakai, toko, metode bayar, pembuat, struk (M-247, M-242).
    `up` sudah lolos cek lingkup di router."""
    db = get_db()
    out = serialize(up)
    accounts = await urgent_purchase_accounts.suggested_accounts(up)
    out["items"] = [{**it, "account": acc} for it, acc in zip(up.get("items") or [], accounts)]
    for key, coll, ref, field in (("outlet_name", "outlets", "outlet_id", "name"), ("vendor_name", "vendors", "vendor_id", "name"),
                                  ("payment_method_name", "payment_methods", "payment_method_id", "name"),
                                  ("created_by_name", "users", "created_by", "full_name")):
        d = await db[coll].find_one({"id": up[ref]}, {"_id": 0, field: 1}) if up.get(ref) else None
        out[key] = (d or {}).get(field)
    return out


async def reject_urgent_purchase(id_: str, *, reason: str, user: dict) -> dict:
    """Tolak urgent purchase yang menunggu: tanpa jurnal & tanpa potong kas kecil. Dulu tidak ada jalan keluar selain
    disetujui, padahal yang menunggu dihitung sebagai penghalang tutup buku (`ai_finance/close`)."""
    if not (reason or "").strip():
        raise ValidationError("Alasan penolakan wajib diisi", field="reason")
    doc = await claim_transition(
        "urgent_purchases", id_, "submitted", "rejected",
        set_fields={"rejected_reason": reason.strip(), "rejected_by": user["id"], "rejected_at": _now()},
        message="Urgent purchase sudah diproses — muat ulang halaman")
    await audit_log(user_id=user["id"], entity_type="urgent_purchase", entity_id=id_, action="reject",
                    before={"status": "submitted"}, after={"status": "rejected"}, reason=reason.strip())
    return serialize(doc)


async def approve_urgent_purchase(id_: str, *, user: dict, item_accounts: Optional[list[dict]] = None) -> dict:
    """Setujui urgent purchase → jurnal + (bila dibayar kas kecil) satu baris kas kecil.

    Akun GL per barang ditentukan `urgent_purchase_accounts` (kategori barang, atau pilihan penyetuju `item_accounts`) dan
    disimpan di barisnya (M-247).

    Audit data 2026-12-12 L-06 / E-11 / R4-04: dulu status dicek di memori lalu jurnal & baris kas kecil ditulis
    tanpa klaim → 5 approve bersamaan = 5 baris kas kecil. Sekarang klaim atomik `submitted → approving → approved`
    (`core/claims.claimed`); efek hanya untuk pemenang, gagal → kembali `submitted`. Index `pc_ref_unique` = lapis DB."""
    db = get_db()
    up = await db.urgent_purchases.find_one({"id": id_, "deleted_at": None})
    if not up:
        raise NotFoundError("Urgent purchase")
    if up["status"] != "submitted":
        raise ConflictError(f"Urgent purchase sudah diproses (status saat ini: {up['status']})")
    # FIN-06: SoD, full GL coverage, and petty-cash subledger kept in sync
    from services._approval.permissions import enforce_sod
    await enforce_sod("urgent_purchase", up, user)      # P2-5: pengecualian hanya izin eksplisit finance.sod.override
    accounts = await urgent_purchase_accounts.resolve_accounts(up, item_accounts)
    pm = await db.payment_methods.find_one({"id": up.get("payment_method_id")}) if up.get("payment_method_id") else None
    is_petty = bool(pm and pm.get("code") == "PETTY")
    total = read_cents(up, "total")
    if total <= 0:  # L-39: dokumen lama bernominal ≤ 0 tidak boleh disetujui (jurnal terbalik)
        raise ValidationError("Total urgent purchase harus > 0 — perbaiki/ batalkan dokumen ini", field="total")
    if is_petty:
        await _ensure_pc_balance(up["outlet_id"])
    done: dict = {"approved_by": user["id"], **{f"items.{i}.gl_account_id": a for i, a in enumerate(accounts) if a}}

    async def _effects(cur: dict):
        cur = {**cur, "items": [{**it, "gl_account_id": a} for it, a in zip(cur.get("items") or [], accounts)]}
        # L-29: kas kecil dipotong lewat `$inc` bersyarat (saldo cukup) — bersama jurnal & baris kas kecil dalam satu
        # transaksi; fallback standalone: saldo dikembalikan bila langkah berikutnya gagal.
        taken = False
        try:
            new_bal = None
            if is_petty and not await db.petty_cash_transactions.find_one(
                    {"ref_type": "urgent_purchase", "ref_id": id_, "deleted_at": None}, {"_id": 1}):
                new_bal = await _pc_take(cur["outlet_id"], total)
                taken = True
            je = await journal_service.post_for_urgent_purchase(cur, user_id=user["id"])
            if taken:
                await db.petty_cash_transactions.insert_one({
                    "id": str(uuid.uuid4()), "outlet_id": cur["outlet_id"], "txn_date": cur["purchase_date"],
                    "type": "purchase", "direction": None, **dual("amount", total),
                    "description": f"Urgent purchase {cur.get('doc_no', '')}", "vendor_id": cur.get("vendor_id"),
                    "vendor_text": cur.get("vendor_text"), "gl_account_id": None, "status": "posted",
                    "ref_type": "urgent_purchase", "ref_id": id_,
                    **dual("balance_after", new_bal), **money_mark("petty_cash_transactions"),
                    "journal_entry_id": je["id"] if je else None,
                    "created_at": _now(), "updated_at": _now(), "deleted_at": None, "created_by": user["id"],
                })
        except BaseException:
            if taken and not tx_active():
                await _pc_give(cur["outlet_id"], total)
            raise
        return je

    async with claimed("urgent_purchases", id_, "submitted", "approving", "approved", done_fields=done,
                       message="Urgent purchase sedang/sudah disetujui pengguna lain — muat ulang halaman") as cur:
        je = await run_in_transaction(_effects, cur)
        done.update({"approved_at": _now(), "journal_entry_id": je["id"] if je else None})
    await audit_log(user_id=user["id"], entity_type="urgent_purchase", entity_id=id_, action="approve")
    fresh = await db.urgent_purchases.find_one({"id": id_})
    return serialize(fresh)


# =================== HOME / TASKS ===================

_DS_STATUS_RANK = {"draft": 0, "pending_validation": 1, "validated": 2}   # status terburuk = yang terkecil


def _sales_card(docs: list[dict], *, single: bool, with_count: bool) -> Optional[dict]:
    """Kartu penjualan beranda: satu toko → dokumen itu; agregat → jumlah + status terburuk. `net_sales` = penjualan tanpa
    service charge & pajak (M-042), `grand_total` = total diterima dari tamu."""
    if not docs:
        return None
    if single:
        ds = docs[0]
        card = {"id": ds.get("id"), "outlet_id": ds.get("outlet_id"),
                "net_sales": cents_to_float(outlet_reads.net_sales_sen(ds)),
                "grand_total": cents_to_float(read_cents(ds, "grand_total")), "status": ds.get("status") or "draft"}
        if with_count:
            card["transaction_count"] = int(ds.get("transaction_count") or ds.get("covers") or 0)
        return card
    statuses = [d.get("status") for d in docs if d.get("status")]
    card = {"id": None, "outlet_id": None,  # agregat tidak punya satu id
            "net_sales": cents_to_float(sum(outlet_reads.net_sales_sen(d) for d in docs)),
            "grand_total": cents_to_float(sum(read_cents(d, "grand_total") for d in docs)),
            "status": min(statuses, key=lambda s: _DS_STATUS_RANK.get(s, 99)) if statuses else "draft"}
    if with_count:
        card["transaction_count"] = sum(int(d.get("transaction_count") or d.get("covers") or 0) for d in docs)
    card.update({"is_aggregate": True, "outlet_count": len(docs)})
    return card


async def home_summary(scope_filter: dict, *, single: bool, today: str, yesterday: str, with_held: bool = False) -> dict:
    """Angka beranda Portal Outlet (`GET /api/outlet/home`) untuk lingkup `scope_filter` ({} = semua toko,
    `{"outlet_id": x}` satu toko, `{"outlet_id": {"$in": [...]}}`) — lingkup ditentukan router dari akses pengguna.

    P3 / G8 (audit data 2026-12-12, De3): dulu query langsung di `routers/outlet.py`; bentuk respons tidak berubah."""
    db = get_db()
    ds_today = await db.daily_sales.find({"sales_date": today, "deleted_at": None, **scope_filter}).to_list(50)
    ds_yest = await db.daily_sales.find({"sales_date": yesterday, "deleted_at": None, **scope_filter}).to_list(50)
    pending_pr = await db.purchase_requests.count_documents(
        {"status": {"$in": ["draft", "submitted", "pending_approval"]}, "deleted_at": None, **scope_filter})
    urgent = await db.urgent_purchases.count_documents(
        {"status": {"$in": ["open", "submitted", "draft", "pending_approval"]}, "deleted_at": None, **scope_filter})
    from services._reservation.reports import pending_count
    scope = scope_filter.get("outlet_id")                       # {} = semua toko | id | {"$in": [...]}
    outlets = None if scope is None else scope["$in"] if isinstance(scope, dict) else [scope]
    pending_res = await pending_count(outlets)
    from services._inventory.transfer_shortage import incoming_count
    held = []
    if with_held:      # M-006: hanya manajer toko & keuangan (router); yang sudah melewati batas hari
        from services.held_money_service import held_money
        held = [r for r in (await held_money(outlet_ids=outlets))["rows"] if r["late"]]
    return {
        "sales_today": _sales_card(ds_today, single=single, with_count=True),
        "sales_yesterday": _sales_card(ds_yest, single=single, with_count=False),
        "petty_cash_balance": await petty_cash_balance_by_outlet(scope_filter),
        "pending_pr_count": pending_pr,
        "open_urgent_purchase_count": urgent,
        "pending_reservation_count": pending_res,
        "held_money": held,
        "incoming_transfer_count": await incoming_count(outlets),      # M-196: barang dalam perjalanan ke toko ini
    }


async def home_tasks(*, user: dict) -> dict:
    """Return today's tasks for outlet user."""
    db = get_db()
    outlet_ids = user.get("outlet_ids", [])
    today = _biz_today()
    yesterday = (today_local() - __import__("datetime").timedelta(days=1)).isoformat()  # L-37: hari bisnis WIB, bukan tanggal UTC

    # Daily sales status today + yesterday
    sales_today = await db.daily_sales.find_one({
        "outlet_id": {"$in": outlet_ids}, "sales_date": today, "deleted_at": None,
    })
    sales_yesterday = await db.daily_sales.find_one({
        "outlet_id": {"$in": outlet_ids}, "sales_date": yesterday, "deleted_at": None,
    })

    pending_pr = await db.purchase_requests.count_documents({
        "outlet_id": {"$in": outlet_ids}, "status": "submitted", "deleted_at": None,
    })

    pc_balance_per_outlet = {}
    for oid in outlet_ids:
        pc_balance_per_outlet[oid] = await petty_cash_balance(oid)

    open_up = await db.urgent_purchases.count_documents({
        "outlet_id": {"$in": outlet_ids}, "status": "submitted", "deleted_at": None,
    })

    return {
        "today": today,
        "sales_today": serialize(sales_today),
        "sales_yesterday": serialize(sales_yesterday),
        "pending_pr_count": pending_pr,
        "open_urgent_purchase_count": open_up,
        "petty_cash_balance": pc_balance_per_outlet,
        "outlet_ids": outlet_ids,
    }


async def _user_perms(user: dict) -> set:
    from core.security import get_user_permissions
    return await get_user_permissions(user)
