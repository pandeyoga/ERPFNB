"""Payment Request (PAY) service — money-out workflow.

Flow:
  draft -> submit -> (multi-tier approval) -> approved -> mark_paid -> paid (or cancelled)

Multi-tier approval handled via `services/approval_service.py`
(entity_type='payment_request').

On mark_paid:
  - Post JE: Dr AP/Expense, Cr Bank/Cash
  - Reduce AP balance on linked GR (if any)
  - Notify creator + next approver removed
  - Idempotent via source_type='payment_request' + source_id=pay_id

L-40 (audit data 2026-12-12; E-40 / A1-24): koleksi `payment_requests` dulu berisi dua bentuk dokumen (PR mingguan lama
`items[]`/`period_week` dan PAY) tanpa diskriminator — PR mingguan `approved` lolos validasi payment run lalu gagal di
jurnal. Kini SATU bentuk tulis (`new_payment_doc`, `kind="payment"`, status `core.enums.PayStatus`); semua pembaca alur
Payment memakai `core.enums.payment_only` (dokumen mingguan lama = hanya-baca di /api/finance/payment-requests).
Dokumen lama dilengkapi/ditandai idempoten oleh `services.data_migrations.payment_request_schema`.

P3/F2 (ADR-0012): `amount`/`wh_amount` ditulis ganda integer sen (`new_payment_doc`, `update_payment`); "nominal ≤ sisa
hutang" (GR/AP dikurangi Payment terbuka lain) dihitung dalam sen TANPA toleransi 0,01 (R6-06); jurnal & KPI dari sen.
"""
import re
import logging
import uuid
from core.clock import period_now as _biz_period, today_str as _biz_today  # SSOT-11: WIB business date
from typing import Optional

from core.audit import log as audit_log
from core.claims import claim_transition
from core.db import get_db, serialize
from core.enums import GrPaymentStatus, GrStatus, PayCancelStatus, PayKind, PayStatus, payment_only
from utils.mongo_regex import prefix_match
from core.exceptions import ConflictError, NotFoundError, ValidationError
from core.money import (HALF_UP, MoneyError, apply_rate, cents_to_float, dual, legacy_to_cents, read_cents, require_cents,
                        to_cents)
from core import outbox
from core.status_labels import moved_on, status_label
from core.tx import run_in_transaction, tx_active
from services import approval_service, journal_service
from services.master_refs import bank_gl_account, vendor_bank_no
from utils.number_series import next_doc_no
from core.clock import now_iso as _now
from utils.rupiah import persen, rp

logger = logging.getLogger("aurora.payment")


# ---------------- PAY TYPES ----------------
# vendor: pay a vendor (may link to GR/KB for AP reduction)
# employee: pay an employee (advance, incentive, travel, etc.)
# other: ad-hoc (utilities, tax, one-off expenses)
ALLOWED_PAYEE_TYPES = ("vendor", "employee", "other")

# L-40 (E-40 / A1-24): bentuk dokumen Payment saat dibuat — SATU-SATUNYA bentuk tulis `payment_requests`. Produsen
# (form Payment `create_payment`, template payment run `_finance/payment_run_templates.apply_template`) membangun dokumen
# lewat `new_payment_doc`; migrasi `data_migrations.payment_request_schema` melengkapi dokumen lama dengan nilai ini.
# Field siklus hidup lain (cancelled_*, payment_run_id, reconciled_*) ditambahkan transisinya.
PAY_DEFAULTS: dict = {
    "kind": PayKind.PAYMENT,
    "request_date": None, "payee_type": None, "payee_id": None, "payee_text": None, "description": None,
    "amount": 0.0, "gl_debit_id": None, "payment_method_id": None, "bank_account_id": None,
    "invoice_no": None, "invoice_date": None, "gr_id": None, "ap_ledger_id": None, "tax_detail_id": None,
    "wh_type": None, "wh_subtype": None, "wh_rate": 0.0, "wh_amount": 0.0, "wh_coa_id": None,
    "notes": None, "attachments": [], "template_id": None,
    "status": PayStatus.DRAFT, "approval_chain": [], "submitted_at": None, "submitted_by": None,
    "approved_at": None, "approved_by": None, "paid_at": None, "paid_by": None,
    "payment_date": None, "payment_ref": None, "journal_entry_id": None,
    "outlet_id": None,   # M-018: toko yang menanggung biaya (None = Pusat); hutang → toko dokumennya
    "created_by": None, "created_at": None, "updated_at": None, "deleted_at": None,
}


def new_payment_doc(*, doc_no: str, created_by: str, **fields) -> dict:
    """Dokumen Payment baru dalam bentuk kanonis (`PAY_DEFAULTS` + `id`/`doc_no`). Field di luar bentuk = galat
    pemrograman (bukan input pengguna) — produsen baru wajib menambah field di `PAY_DEFAULTS` dulu."""
    unknown = sorted(set(fields) - set(PAY_DEFAULTS))
    if unknown:
        raise ValueError(f"Field Payment di luar bentuk kanonis: {unknown}")
    if fields.get("status", PayStatus.DRAFT) not in PayStatus.ALL:
        raise ValueError(f"Status Payment tidak dikenal: {fields.get('status')!r}")
    from services._money.spec import mark
    now = _now()
    base = {k: (list(v) if isinstance(v, list) else v) for k, v in PAY_DEFAULTS.items()}
    doc = {"id": str(uuid.uuid4()), "doc_no": doc_no, **base, "created_at": now, "updated_at": now, **fields,
           "kind": PayKind.PAYMENT, "created_by": created_by}
    # F2: nominal ditulis ganda (sen + cermin rupiah dari sen) — satu pembangun untuk form & template payment run
    return {**doc, **dual("amount", _sen(doc["amount"])), **dual("wh_amount", _sen(doc["wh_amount"])),
            **mark("payment_requests")}


def _sen(v, field: str = "amount") -> int:
    """Nominal rupiah (masukan/tersimpan) → integer sen HALF_UP; bukan angka → 400."""
    try:
        return to_cents(v or 0, rounding=HALF_UP)
    except (MoneyError, TypeError, ValueError):
        raise ValidationError(f"{field} harus angka", field=field)


# ====================== QUERY / DETAIL ======================

async def list_payments(
    *,
    status: Optional[str] = None,
    payee_type: Optional[str] = None,
    date_from: Optional[str] = None,
    date_to: Optional[str] = None,
    search: Optional[str] = None,
    page: int = 1, per_page: int = 20,
):
    db = get_db()
    q: dict = payment_only({"deleted_at": None})   # L-40: PR mingguan lama tidak ikut daftar Payment
    if status:
        # "a,b" = salah satu dari beberapa status (tab "Menunggu Approval" = submitted + awaiting_approval)
        statuses = [x.strip() for x in status.split(",") if x.strip()]
        q["status"] = statuses[0] if len(statuses) == 1 else {"$in": statuses}
    if payee_type:
        q["payee_type"] = payee_type
    if date_from:
        q.setdefault("request_date", {})["$gte"] = date_from
    if date_to:
        q.setdefault("request_date", {})["$lte"] = date_to
    if search:
        q["$or"] = [
            {"doc_no": {"$regex": re.escape(search), "$options": "i"}},
            {"description": {"$regex": re.escape(search), "$options": "i"}},
            {"payee_text": {"$regex": re.escape(search), "$options": "i"}},
            {"invoice_no": {"$regex": re.escape(search), "$options": "i"}},
        ]
    skip = (page - 1) * per_page
    items = await db.payment_requests.find(q).sort([("request_date", -1), ("created_at", -1)]).skip(skip).limit(per_page).to_list(per_page)
    total = await db.payment_requests.count_documents(q)
    enriched = [await _enrich(serialize(d)) for d in items]
    return enriched, {"page": page, "per_page": per_page, "total": total}


async def get_payment(pay_id: str, *, user: Optional[dict] = None) -> dict:
    db = get_db()
    doc = await db.payment_requests.find_one(payment_only({"id": pay_id, "deleted_at": None}))
    if not doc:
        raise NotFoundError("Payment request tidak ditemukan")
    if doc.get("status") != PayStatus.PAID:   # Payment lama tanpa toko: tampilkan toko yang akan dipakai jurnalnya (M-018)
        doc["outlet_id"] = await payment_outlet(doc)
    out = await _enrich(serialize(doc))
    if out.get("gr_id"):
        from services import procurement_reads
        out["gr_doc_no"] = (await procurement_reads.get_gr(gr_id=out["gr_id"]) or {}).get("doc_no")
    # Attach approval state for UI
    out["approval_state"] = await approval_service.with_viewer("payment_request", out, user)
    if user and out["status"] in (PayStatus.SUBMITTED, PayStatus.AWAITING_APPROVAL, PayStatus.APPROVED):
        from services.cash_bank_service import funds_statuses      # M-019: saldo kurang terlihat sebelum disetujui/dibayar
        out["funds"] = (await funds_statuses([funds_source(out)], user=user))[0]
    if out.get("cancellation_status"):         # M-467: siapa mengajukan & memutus, dan apakah pembaca ini boleh memutus
        for f in ("cancellation_requested_by", "cancellation_decided_by"):
            u = await db.users.find_one({"id": out.get(f)}, {"_id": 0, "full_name": 1}) if out.get(f) else None
            out[f"{f}_name"] = (u or {}).get("full_name")
        if user and out["cancellation_status"] == PayCancelStatus.SUBMITTED:
            out["cancellation_viewer"] = await approval_service.decide("payment_cancellation", out, user, warn=False)
    return out


def funds_source(doc: dict) -> dict:
    """Uang yang keluar bila Payment ini dibayar (sesudah dipotong PPh) dan rekeningnya → `cash_bank_service.funds_*`."""
    return {"account_id": doc.get("bank_account_id"), "exclude_payments": [doc["id"]],
            "promises": doc.get("status") != PayStatus.APPROVED,       # sudah disetujui → tinggal dibayar: saldo nyata saja
            "amount": cents_to_float(read_cents(doc, "amount") - read_cents(doc, "wh_amount"))}


async def approved_unpaid(bank_account_ids: list[str]) -> list[dict]:
    """[{id, bank_account_id, sen}] Payment yang sudah disetujui tetapi uangnya belum keluar dari rekening-rekening itu."""
    if not bank_account_ids:
        return []
    q = payment_only({"deleted_at": None, "status": {"$in": [PayStatus.APPROVED, PayStatus.PAYING]},
                      "bank_account_id": {"$in": bank_account_ids}})
    return [{"id": p["id"], "bank_account_id": p["bank_account_id"],
             "sen": read_cents(p, "amount") - read_cents(p, "wh_amount")}
            async for p in get_db().payment_requests.find(q, {"_id": 0, "id": 1, "bank_account_id": 1, "amount": 1,
                                                              "amount_sen": 1, "wh_amount": 1, "wh_amount_sen": 1})]


async def _enrich(d: dict) -> dict:
    db = get_db()
    # Resolve payee name
    if d.get("payee_type") == "vendor" and d.get("payee_id"):
        v = await db.vendors.find_one({"id": d["payee_id"]})
        # ID mentah tidak pernah tampil di UI: vendor yang sudah dihapus diberi label yang bisa dibaca
        d["payee_name"] = (v or {}).get("name") or d.get("payee_text") or "(vendor tidak ditemukan)"
        if v and vendor_bank_no(v):      # M-389: rekening tujuan (beda dari `bank_account_name` = rekening sumber)
            holder = v.get("bank_account_name")
            d["payee_bank"] = f"{v.get('bank_name') or ''} {vendor_bank_no(v)}".strip() + (f" a.n. {holder}" if holder else "")
    elif d.get("payee_type") == "employee" and d.get("payee_id"):
        e = await db.employees.find_one({"id": d["payee_id"]})
        d["payee_name"] = (e or {}).get("full_name") or d.get("payee_text") or "(karyawan tidak ditemukan)"
    else:
        d["payee_name"] = d.get("payee_text") or "-"
    # Resolve bank account name
    if d.get("bank_account_id"):
        b = await db.bank_accounts.find_one({"id": d["bank_account_id"]})
        if b:
            d["bank_account_name"] = f"{b.get('bank', '')} {b.get('account_number', '')} — {b.get('name', '')}".strip()
    # Resolve GL debit account name
    if d.get("gl_debit_id"):
        coa = await db.chart_of_accounts.find_one({"id": d["gl_debit_id"]})
        if coa:
            d["gl_debit_code"] = coa.get("code")
            d["gl_debit_name"] = coa.get("name")
    if d.get("outlet_id"):
        d["outlet_name"] = (await db.outlets.find_one({"id": d["outlet_id"]}) or {}).get("name") or "(toko tidak ditemukan)"
    return d


async def payment_outlet(doc: dict) -> Optional[str]:
    """Toko yang menanggung Payment (M-018): toko dokumen hutangnya (GR/AP) bila ada — juga untuk Payment lama yang belum
    menyimpan toko — selain itu pilihan pengguna. None = Pusat."""
    from services import procurement_reads
    from services._finance.ap_settlement import get_ap
    src = None
    if doc.get("gr_id"):
        src = await procurement_reads.get_gr(gr_id=doc["gr_id"])
    elif doc.get("ap_ledger_id"):
        src = await get_ap(get_db(), doc["ap_ledger_id"])
    return (src or {}).get("outlet_id") or doc.get("outlet_id") or None


# ====================== CREATE / SUBMIT ======================

async def create_payment(payload: dict, *, user: dict) -> dict:
    db = get_db()
    payee_type = payload.get("payee_type")
    if payee_type not in ALLOWED_PAYEE_TYPES:
        raise ValidationError(f"payee_type harus salah satu dari {ALLOWED_PAYEE_TYPES}")

    amount_sen = _sen(payload.get("amount"))
    if amount_sen <= 0:
        raise ValidationError("amount harus > 0")
    amount = cents_to_float(amount_sen)

    description = (payload.get("description") or "").strip()
    if not description:
        raise ValidationError("description wajib")

    gl_debit_id = payload.get("gl_debit_id")
    if not gl_debit_id:
        raise ValidationError("gl_debit_id (COA debit) wajib")
    coa_dbt = await db.chart_of_accounts.find_one({"id": gl_debit_id, "deleted_at": None})
    if not coa_dbt or not coa_dbt.get("is_postable"):
        raise ValidationError("gl_debit_id tidak valid (harus postable COA)")

    payment_method_id = payload.get("payment_method_id")
    bank_account_id = payload.get("bank_account_id")
    if not bank_account_id and not payment_method_id:
        raise ValidationError("bank_account_id atau payment_method_id wajib")
    await _check_refs(payload)

    request_date = payload.get("request_date") or _biz_today()
    payee_id = payload.get("payee_id") or None
    payee_text = (payload.get("payee_text") or "").strip() or None
    if payee_type in ("vendor", "employee") and not payee_id and not payee_text:
        raise ValidationError("payee_id atau payee_text wajib")

    # Validate linked GR (optional) — used to reduce AP on mark_paid
    gr_id = payload.get("gr_id") or None
    ap_ledger_id = payload.get("ap_ledger_id") or None
    await _validate_gr_link(db, gr_id=gr_id, amount_sen=amount_sen, gl_debit_id=gl_debit_id,
                            payee_type=payee_type, payee_id=payee_id)
    # L-11: hutang tanpa GR (saldo awal hutang) bisa dilunasi lewat Payment, seperti hutang GR
    await _validate_ap_link(db, ap_ledger_id=ap_ledger_id, gr_id=gr_id, amount_sen=amount_sen,
                            gl_debit_id=gl_debit_id, payee_type=payee_type, payee_id=payee_id)

    wh = await _withholding_fields(payload, amount_sen, on_date=request_date)

    doc = new_payment_doc(
        doc_no=await next_doc_no("PAY"), created_by=user["id"],
        request_date=request_date, payee_type=payee_type, payee_id=payee_id, payee_text=payee_text,
        description=description, amount=amount, gl_debit_id=gl_debit_id,
        payment_method_id=payment_method_id, bank_account_id=bank_account_id,
        invoice_no=payload.get("invoice_no") or None, invoice_date=payload.get("invoice_date") or None,
        gr_id=gr_id, ap_ledger_id=ap_ledger_id, tax_detail_id=payload.get("tax_detail_id"),
        outlet_id=await payment_outlet(payload),
        **wh,  # Sprint 1 / P0-6: wh_type, wh_subtype, wh_rate (pecahan), wh_amount, wh_coa_id
        notes=payload.get("notes") or None, attachments=payload.get("attachments") or [],
    )
    await db.payment_requests.insert_one(doc)
    await audit_log(user_id=user["id"], entity_type="payment_request",
                    entity_id=doc["id"], action="create", after=serialize(doc))
    return await _enrich(serialize(doc))


async def _withholding_fields(payload: dict, amount_sen: int, *, on_date: str) -> dict:
    """P0-6 (L-04; E-07/E-08/A1-03): field PPh potong Payment Request.

    - `wh_rate` di API = PERSEN 0–100 (`tax_service.wh_rate_fraction`), disimpan sebagai pecahan (SSOT-18) — tidak ada lagi
      tebakan "≤ 1 berarti pecahan".
    - `wh_amount` boleh diisi (DPP ≠ nominal), tapi tidak boleh melebihi tarif × nominal (+Rp 1 pembulatan) → klien yang
      masih mengirim pecahan (0,02) dengan nominal 2 % ditolak, bukan dipotong salah.
    - PPh dipotong (> 0) wajib punya jenis PPh dan akun Utang PPh: pilihan pengguna (harus akun kewajiban) atau bawaan
      `gl_mapping.withholding_<jenis>`; kosong → 409 (dulu jurnal bruto & utang PPh hilang).
    - Jenis objek & tarif harus sah pada tanggal pembayaran `on_date` (`tax_service.withholding_issue`).
    """
    from services import tax_service
    wh_in = _sen(payload.get("wh_amount"), "wh_amount")
    if wh_in < 0 or wh_in >= amount_sen:
        raise ValidationError("wh_amount harus ≥ 0 dan < amount", field="wh_amount")
    wh_type = payload.get("wh_type") or None        # pph23 | pph42 | None
    wh_subtype = payload.get("wh_subtype") or None  # e.g. jasa, sewa_bangunan
    frac = tax_service.wh_rate_fraction(payload.get("wh_rate"))
    if not wh_type:
        if wh_in > 0 or frac > 0:
            raise ValidationError("Jenis PPh (wh_type) wajib bila ada PPh dipotong", field="wh_type")
        return {"wh_type": None, "wh_subtype": None, "wh_rate": 0.0, "wh_amount": 0.0, "wh_coa_id": None}
    if wh_type not in tax_service.WH_TYPES:
        raise ValidationError(f"Jenis PPh tidak dikenal: {wh_type!r}", field="wh_type")
    issue = tax_service.withholding_issue(wh_type, wh_subtype, frac, on_date)
    if issue:
        raise ValidationError(issue[1], field=issue[0])
    by_rate = apply_rate(amount_sen, repr(frac))
    if wh_in > by_rate + 100:   # + Rp 1 pembulatan
        raise ValidationError(f"Nominal PPh {rp(cents_to_float(wh_in))} melebihi tarif {persen(frac * 100, 4)} × "
                              f"{rp(cents_to_float(amount_sen))} — tarif dikirim dalam persen (2 = 2%)",
                              field="wh_amount")
    wh_sen = wh_in or by_rate
    if wh_sen >= amount_sen:
        raise ValidationError("PPh dipotong harus < nominal", field="wh_amount")
    wh_amount = cents_to_float(wh_sen)
    wh_coa_id = None
    if wh_sen > 0:
        wh_coa_id = (await tax_service.check_wh_account(payload["wh_coa_id"]) if payload.get("wh_coa_id")
                     else await tax_service.resolve_wh_coa_id(wh_type))
    return {"wh_type": wh_type, "wh_subtype": wh_subtype, "wh_rate": frac, "wh_amount": wh_amount,
            "wh_coa_id": wh_coa_id}


async def _validate_gr_link(db, *, gr_id, amount_sen: int, gl_debit_id, payee_type, payee_id,
                            exclude_pay_id: Optional[str] = None) -> None:
    """FIN-04: one validator for create AND update — a PATCH used to attach any GR / any amount."""
    if not gr_id:
        return
    from services import procurement_reads
    gr = await procurement_reads.get_gr(gr_id=gr_id)
    if not gr:
        raise ValidationError("gr_id tidak ditemukan")
    if gr.get("payment_status") == GrPaymentStatus.PAID or gr.get("paid_at"):
        raise ConflictError("GR sudah dibayar")
    if gr.get("status") not in (None, GrStatus.POSTED):  # P1-17: GR dibatalkan (reversed) tidak punya hutang lagi
        raise ConflictError(moved_on("GR ini", gr.get("status"), "tidak bisa dibayar"))
    from services._finance.ap_settlement import assert_payable
    assert_payable(gr)  # P1-17: selisih three-way match belum disetujui → belum bisa dibayar
    # FIN-09: GR must belong to the payee; amount ≤ outstanding (net of other open PAYs); GL = AP
    if payee_type != "vendor" or (payee_id and payee_id != gr.get("vendor_id")):
        raise ValidationError("gr_id bukan milik vendor/payee ini", field="gr_id")
    q = {"gr_id": gr_id, "deleted_at": None, "status": {"$in": list(PayStatus.OPEN)}}
    if exclude_pay_id:
        q["id"] = {"$ne": exclude_pay_id}
    open_pays = await db.payment_requests.find(q).to_list(None)
    # R6-06 (F2): sisa dalam sen, tanpa toleransi 0,01 (GR masih rupiah sampai F4 → dibaca HALF_UP)
    outstanding = sum((legacy_to_cents(gr.get(f)) or 0) * sign for f, sign in
                      (("grand_total", 1), ("paid_amount", -1), ("credited_amount", -1))) \
        - sum(read_cents(p, "amount") for p in open_pays)
    if amount_sen > outstanding:
        raise ValidationError(_over_message("tagihan GR ini", outstanding, open_pays),
                              field="amount")
    from services import gl_mapping as _glm
    ap_id = await _glm.resolve("accounts_payable")
    if gl_debit_id != ap_id:
        raise ValidationError("Pembayaran GR harus mendebit akun Hutang Usaha (accounts_payable)", field="gl_debit_id")


OPEN_PAY_STATUSES = list(PayStatus.OPEN)


async def _check_refs(fields: dict, *, payee_type: Optional[str] = None) -> None:
    """P2-3 (audit data 2026-12-12): akun debit aktif & berjenis sah, metode bayar/rekening/vendor penerima ada & aktif
    (dulu hanya `is_postable` akun yang dicek; id lain disimpan apa adanya)."""
    from services import master_refs
    await master_refs.require_ref("chart_of_accounts", fields.get("gl_debit_id"), field="gl_debit_id", postable=True)
    await master_refs.require_ref("payment_methods", fields.get("payment_method_id"), field="payment_method_id")
    await master_refs.require_ref("outlets", fields.get("outlet_id"), field="outlet_id")
    ba = await master_refs.require_ref("bank_accounts", fields.get("bank_account_id"), field="bank_account_id")
    if ba:
        bank_gl_account(ba)   # M-390: ditolak saat dibuat, bukan baru saat dibayar
    if (payee_type or fields.get("payee_type")) == "vendor":
        await master_refs.require_ref("vendors", fields.get("payee_id"), field="payee_id")


async def open_payments_using(*, payment_method_id: Optional[str] = None, bank_account_id: Optional[str] = None,
                              gl_account_id: Optional[str] = None) -> int:
    """P2-3 (RESTRICT hapus master): jumlah payment terbuka yang memakai metode bayar / rekening / akun debit ini."""
    q: dict = {"deleted_at": None, "status": {"$in": OPEN_PAY_STATUSES}}
    for f, v in (("payment_method_id", payment_method_id), ("bank_account_id", bank_account_id),
                 ("gl_debit_id", gl_account_id)):
        if v:
            q[f] = v
    if len(q) == 2:
        return 0
    return await get_db().payment_requests.count_documents(q)


async def open_payments_for(*, gr_id: Optional[str] = None, ap_ledger_id: Optional[str] = None,
                            exclude_pay_id: Optional[str] = None) -> list[dict]:
    """Payment Request yang masih terbuka (belum paid/rejected/cancelled) untuk satu GR atau satu hutang."""
    q: dict = {"deleted_at": None, "status": {"$in": OPEN_PAY_STATUSES}}
    if gr_id:
        q["gr_id"] = gr_id
    elif ap_ledger_id:
        q["ap_ledger_id"] = ap_ledger_id
    else:
        return []
    if exclude_pay_id:
        q["id"] = {"$ne": exclude_pay_id}
    return await get_db().payment_requests.find(q, {"_id": 0, "id": 1, "amount": 1, "amount_sen": 1, "doc_no": 1,
                                                    "status": 1}).to_list(None)


async def open_payments_by_debt() -> dict[str, dict]:
    """{gr_id atau ap_ledger_id: {"sen", "docs"}} semua Payment yang belum diposting/ditolak untuk suatu hutang."""
    out: dict[str, dict] = {}
    async for p in get_db().payment_requests.find(
            {"deleted_at": None, "status": {"$in": list(PayStatus.OPEN)},
             "$or": [{"gr_id": {"$nin": [None, ""]}}, {"ap_ledger_id": {"$nin": [None, ""]}}]},
            {"_id": 0, "amount": 1, "amount_sen": 1, "doc_no": 1, "gr_id": 1, "ap_ledger_id": 1}):
        row = out.setdefault(p.get("gr_id") or p.get("ap_ledger_id"), {"sen": 0, "docs": []})
        row["sen"] += read_cents(p, "amount")
        row["docs"].append(p.get("doc_no") or "")
    return out


def _over_message(what: str, outstanding: int, open_pays: list[dict]) -> str:
    """Dulu "melebihi sisa hutang GR (Rp 0,00)" untuk tagihan yang sedang dibayar — tidak menyebut sebabnya."""
    docs = ", ".join(p["doc_no"] for p in open_pays if p.get("doc_no"))
    waiting = f" {docs} untuk tagihan yang sama belum selesai diproses." if docs else ""
    left = max(outstanding, 0)
    if not left:
        return f"Tidak ada sisa yang bisa dibayar untuk {what}.{waiting}"
    return f"Nominal melebihi sisa {what} yang belum dibayar ({rp(cents_to_float(left), 2 if left % 100 else 0)}).{waiting}"


async def _validate_ap_link(db, *, ap_ledger_id, gr_id, amount_sen: int, gl_debit_id, payee_type, payee_id,
                            exclude_pay_id: Optional[str] = None) -> None:
    """L-11 (audit 2026-12-12): Payment untuk hutang TANPA GR (saldo awal hutang dari impor / AP manual).
    Aturan sama dengan `_validate_gr_link`: milik vendor payee, nominal ≤ saldo dikurangi Payment terbuka lain,
    akun debit = Hutang Usaha. Hutang dari GR tetap lewat gr_id (satu jalur per hutang)."""
    if not ap_ledger_id:
        return
    if gr_id:
        raise ValidationError("Pilih salah satu: gr_id atau ap_ledger_id", field="ap_ledger_id")
    from services._finance.ap_settlement import get_ap
    ap = await get_ap(db, ap_ledger_id)
    if not ap:
        raise ValidationError("ap_ledger_id tidak ditemukan", field="ap_ledger_id")
    if ap.get("gr_id"):
        raise ValidationError("Hutang ini berasal dari GR — bayar lewat gr_id", field="ap_ledger_id")
    if ap.get("status") not in ("open", "partial"):
        raise ConflictError(moved_on("Hutang ini", ap.get("status"), "tidak bisa dibayar"))
    if payee_type != "vendor" or (payee_id and payee_id != ap.get("vendor_id")):
        raise ValidationError("Hutang bukan milik vendor/payee ini", field="ap_ledger_id")
    open_pays = await open_payments_for(ap_ledger_id=ap_ledger_id, exclude_pay_id=exclude_pay_id)
    outstanding = read_cents(ap, "balance") - sum(read_cents(p, "amount") for p in open_pays)   # R6-06: sen, tanpa toleransi
    if amount_sen > outstanding:
        raise ValidationError(_over_message("hutang ini", outstanding, open_pays),
                              field="amount")
    from services import gl_mapping as _glm
    if gl_debit_id != await _glm.resolve("accounts_payable"):
        raise ValidationError("Pembayaran hutang harus mendebit akun Hutang Usaha (accounts_payable)",
                              field="gl_debit_id")


async def update_payment(pay_id: str, patch: dict, *, user: dict) -> dict:
    db = get_db()
    before = await db.payment_requests.find_one(payment_only({"id": pay_id, "deleted_at": None}))
    if not before:
        raise NotFoundError("Payment request tidak ditemukan")
    if before["status"] != PayStatus.DRAFT:
        raise ConflictError(f"Payment ini sekarang berstatus {status_label(before['status'])}. Hanya yang masih Draft yang bisa diubah")
    allowed = {"request_date", "description", "amount", "gl_debit_id",
               "payment_method_id", "bank_account_id", "invoice_no", "invoice_date",
               "payee_id", "payee_text", "notes", "gr_id", "ap_ledger_id", "attachments", "outlet_id"}
    update: dict = {k: v for k, v in patch.items() if k in allowed}
    if not update:
        return serialize(before)
    if "amount" in update:
        amt = _sen(update.pop("amount"))
        if amt <= 0:
            raise ValidationError("amount harus > 0")
        update.update(dual("amount", amt))
    merged = {**before, **update}
    if merged.get("wh_type"):
        # kode PPh yang tidak berlaku pada tanggal pembayaran (draft lama, atau tanggalnya digeser): PPh tidak bisa diubah
        # lewat PATCH → buat ulang. Dokumen yang sudah diajukan tetap bisa diproses (e-Bupot menahan barisnya).
        from services.tax_rules_id import withholding_date_issue
        issue = withholding_date_issue(merged["wh_type"], merged.get("wh_subtype"), merged.get("request_date") or _biz_today())
        if issue:
            raise ValidationError(f"{issue}. Batalkan Payment ini lalu buat ulang dengan jenis PPh yang berlaku",
                                  field="wh_subtype")
    await _check_refs({k: v for k, v in update.items() if v != before.get(k)}, payee_type=merged.get("payee_type"))
    if "gl_debit_id" in update:
        coa = await db.chart_of_accounts.find_one({"id": merged["gl_debit_id"], "deleted_at": None})
        if not coa or not coa.get("is_postable"):
            raise ValidationError("gl_debit_id tidak valid (harus postable COA)")
    if update.keys() & {"gr_id", "ap_ledger_id", "amount", "gl_debit_id", "payee_id"}:
        await _validate_gr_link(db, gr_id=merged.get("gr_id"), amount_sen=read_cents(merged, "amount"),
                                gl_debit_id=merged.get("gl_debit_id"), payee_type=merged.get("payee_type"),
                                payee_id=merged.get("payee_id"), exclude_pay_id=pay_id)
        await _validate_ap_link(db, ap_ledger_id=merged.get("ap_ledger_id"), gr_id=merged.get("gr_id"),
                                amount_sen=read_cents(merged, "amount"), gl_debit_id=merged.get("gl_debit_id"),
                                payee_type=merged.get("payee_type"), payee_id=merged.get("payee_id"),
                                exclude_pay_id=pay_id)
        if read_cents(merged, "wh_amount") >= read_cents(merged, "amount"):
            raise ValidationError("wh_amount harus < amount", field="wh_amount")
    if update.keys() & {"gr_id", "ap_ledger_id", "outlet_id"}:
        update["outlet_id"] = await payment_outlet(merged)
    update["updated_at"] = _now()
    # P3/G12: tulis hanya selama masih draft — ubah ∥ submit tidak mengganti nominal/akun Payment yang sudah masuk
    # persetujuan (dulu `{"id"}` saja: penyetuju menyetujui nominal lama, yang dibayar nominal baru)
    # money-ok: `amount` di `update` ditulis lewat dual (di atas)
    res = await db.payment_requests.update_one({"id": pay_id, "status": PayStatus.DRAFT, "deleted_at": None},
                                               {"$set": update})
    if not res.matched_count:
        raise ConflictError("Payment sudah di-submit/berubah oleh pengguna lain — muat ulang halaman")
    after = await db.payment_requests.find_one({"id": pay_id})
    await audit_log(user_id=user["id"], entity_type="payment_request",
                    entity_id=pay_id, action="update",
                    before=serialize(before), after=serialize(after))
    return await _enrich(serialize(after))


async def submit_payment(pay_id: str, *, user: dict) -> dict:
    """Transition draft -> submitted/awaiting_approval + kick off notifications."""
    db = get_db()
    doc = await db.payment_requests.find_one(payment_only({"id": pay_id, "deleted_at": None}))
    if not doc:
        raise NotFoundError("Payment request tidak ditemukan")
    if doc["status"] != PayStatus.DRAFT:
        raise ConflictError(moved_on("Payment ini", doc["status"], "tidak bisa diajukan lagi"))

    # Resolve workflow state for this amount
    state = await approval_service.evaluate("payment_request", doc)
    if state.get("is_complete"):
        # Edge-case — no workflow yet & already complete → go to approved directly
        new_status = PayStatus.APPROVED
    else:
        new_status = PayStatus.AWAITING_APPROVAL if state.get("has_workflow") else PayStatus.SUBMITTED

    # Audit 2026-12-12 R2-01/P0-7: transisi atomik draft → status baru (submit ganda = 409, bukan notifikasi 2×).
    after = await claim_transition("payment_requests", pay_id, PayStatus.DRAFT, new_status,
                                   set_fields={"submitted_at": _now(), "submitted_by": user["id"]},
                                   message="Payment sudah di-submit (mungkin klik ganda) — muat ulang halaman")
    after_s = serialize(after)

    # Notify first-step approvers
    try:
        await approval_service.notify_pending_approvers(
            "payment_request", after_s, state=state, triggered_by=user,
        )
    except Exception:  # noqa: BLE001
        logger.exception("submit notify failed")

    await audit_log(user_id=user["id"], entity_type="payment_request",
                    entity_id=pay_id, action="submit", after={"status": new_status})
    return await _enrich(after_s)


# Status yang boleh dibatalkan. `paying` (mark-paid sedang berjalan: AP & jurnal bank sedang dibuat), `paid`,
# `cancelled` TIDAK — audit 2026-12-12 R2-01: dulu batal saat `paying` lolos lalu mark-paid tetap memosting kas keluar,
# hasilnya Payment `paid` yang pernah `cancelled` (atau sebaliknya) tergantung urutan tulis.
CANCELLABLE = PayStatus.CANCELLABLE


async def cancel_payment(pay_id: str, *, user: dict, reason: str) -> dict:
    """Batalkan Payment secara atomik (`core/claims.claim_transition`, audit R2-01/P0-7).

    Transisi hanya dari `CANCELLABLE`; bila mark-paid sudah mengklaim dokumen (`paying`) atau dokumen sudah
    `paid`/`cancelled`, batal ditolak 409 — siapa pun yang menulis duluan menang, tidak ada keadaan campuran."""
    if not reason or not reason.strip():
        raise ValidationError("Alasan cancel wajib")
    db = get_db()
    doc = await db.payment_requests.find_one(payment_only({"id": pay_id, "deleted_at": None}))
    if not doc:
        raise NotFoundError("Payment request tidak ditemukan")
    if doc["status"] == PayStatus.PAID:      # M-467
        raise ConflictError("Payment ini sudah dibayar. Buka halamannya lalu pilih Ajukan pembatalan; orang lain yang "
                            "berwenang mengesahkannya")
    if doc["status"] not in CANCELLABLE:
        raise ConflictError(moved_on("Payment ini", doc["status"], "tidak bisa dibatalkan"))
    after = await claim_transition(
        "payment_requests", pay_id, CANCELLABLE, PayStatus.CANCELLED,
        set_fields={"cancelled_reason": reason.strip(), "cancelled_at": _now(), "cancelled_by": user["id"]},
        message="Payment sedang/sudah diproses (mark-paid) — tidak bisa dibatalkan; muat ulang halaman")
    await audit_log(user_id=user["id"], entity_type="payment_request",
                    entity_id=pay_id, action="cancel", reason=reason.strip())
    return await _enrich(serialize(after))


# ====================== MARK PAID (journal + AP reduce) ======================

async def mark_paid(pay_id: str, payload: dict, *, user: dict) -> dict:
    """Post the payment. Requires approval complete.

    Payload: {payment_date, payment_ref, bank_account_id?}
    """
    db = get_db()
    doc = await db.payment_requests.find_one(payment_only({"id": pay_id, "deleted_at": None}))
    if not doc:
        raise NotFoundError("Payment request tidak ditemukan")
    if doc["status"] != PayStatus.APPROVED:
        raise ConflictError(moved_on("Payment ini", doc["status"], "tidak bisa ditandai dibayar"))

    payment_date = payload.get("payment_date") or _biz_today()
    payment_ref = (payload.get("payment_ref") or "").strip() or None
    bank_account_id = payload.get("bank_account_id") or doc.get("bank_account_id")
    if not bank_account_id:
        raise ValidationError("bank_account_id wajib")

    # Phase 3 hardening — block if target period locked
    from services._period import derive_period_from_date, assert_period_unlocked
    target_period = derive_period_from_date(payment_date)
    if target_period:
        await assert_period_unlocked(target_period, action="mark Payment paid")

    ba = await db.bank_accounts.find_one({"id": bank_account_id, "deleted_at": None})
    if not ba:
        raise ValidationError("bank_account_id tidak valid")
    cr_coa_id = bank_gl_account(ba)   # M-390: tanpa akun → ditolak sebelum klaim, tidak jatuh ke bank utama
    doc["outlet_id"] = await payment_outlet(doc)

    amount = cents_to_float(read_cents(doc, "amount"))   # rupiah persis dari sen (penyelesaian AP/GR & jurnal)
    description = doc.get("description") or f"Payment {doc['doc_no']}"
    # P0-6 (E-08): PAY ber-PPh tanpa akun Utang PPh (dibuat sebelum perbaikan) → akun dari mapping; kosong → 409
    # SEBELUM klaim (status tetap approved). Dulu jatuh ke jurnal bruto dan utang PPh hilang.
    if read_cents(doc, "wh_amount") > 0 and not doc.get("wh_coa_id"):
        from services import tax_service
        if not doc.get("wh_type"):
            raise ValidationError("Payment ber-PPh tanpa jenis PPh (wh_type) — perbaiki data Payment dulu",
                                  field="wh_type")
        doc["wh_coa_id"] = await tax_service.resolve_wh_coa_id(doc["wh_type"])
        await db.payment_requests.update_one({"id": pay_id, "status": PayStatus.APPROVED},
                                             {"$set": {"wh_coa_id": doc["wh_coa_id"], "updated_at": _now()}})

    from services import cash_bank_service as cb
    src = funds_source(doc)
    async with cb.funds_guard(bank_account_id, src["amount"], user=user, entity=("payment_request", pay_id),
                              reason=payload.get("low_funds_reason"), promises=False) as low:              # M-019
        doc.update(cb.low_funds_fields(doc, low))
        # FIN-08: claim the doc atomically so a double-click cannot settle AP twice
        claim = await db.payment_requests.update_one(
            {"id": pay_id, "status": PayStatus.APPROVED}, {"$set": {"status": PayStatus.PAYING, "updated_at": _now()}})
        if claim.modified_count == 0:
            raise ConflictError("Payment sedang/sudah diproses")
        # L-20 (audit data 2026-12-12): AP → PPh potong → jurnal → status paid → audit = SATU transaksi (core/tx.py).
        # Replica set: galat atau proses mati di tengah → tidak ada yang tersimpan. Klaim `paying` di luar transaksi
        # (terlihat permintaan lain), dikembalikan ke `approved` bila transaksi gagal. Fallback standalone: kompensasi lama.
        try:
            await run_in_transaction(_finish_mark_paid, db, doc, pay_id, payment_date, payment_ref, bank_account_id,
                                     ba, cr_coa_id, amount, description, user)
        except Exception:
            await db.payment_requests.update_one({"id": pay_id, "status": PayStatus.PAYING},
                                                 {"$set": {"status": PayStatus.APPROVED}})
            raise

    after = await db.payment_requests.find_one({"id": pay_id})
    # Setelah commit: notifikasi "payment paid" (outbox, dicatat di transaksi — L-33)
    await outbox.flush([_paid_notice_key(pay_id, after.get("journal_entry_id"))])
    return await _enrich(serialize(after))


async def _finish_mark_paid(db, doc, pay_id, payment_date, payment_ref, bank_account_id,
                            ba, cr_coa_id, amount, description, user) -> None:
    """Semua tulisan mark-paid; dijalankan di dalam `run_in_transaction` (bisa diulang utuh saat WriteConflict)."""
    # FIN-04: settle AP FIRST (atomic, rejects overpayment) — the bank JE is only posted once AP
    # accepted the amount, and AP is reverted if the JE fails. Previously the JE was posted and the
    # payment marked paid before AP rejected the amount, leaving money out of the bank behind a 400.
    from services._finance import ap_settlement as _aps
    if doc.get("gr_id"):
        await _aps.apply_gr_payment(
            db, gr_id=doc["gr_id"], amount=amount, payment_ref=payment_ref,
            payment_id=pay_id, payment_date=payment_date,
        )
    elif doc.get("ap_ledger_id"):  # L-11: hutang saldo awal / tanpa GR
        await _aps.apply_ap_payment(db, ap_ledger_id=doc["ap_ledger_id"], amount=amount, payment_ref=payment_ref,
                                    payment_id=pay_id, payment_date=payment_date)
    try:
        await _post_payment_je_and_finish(db, doc, pay_id, payment_date, payment_ref,
                                          bank_account_id, ba, cr_coa_id, amount, description, user)
    except Exception:
        if tx_active():
            raise  # transaksi dibatalkan utuh oleh run_in_transaction — kompensasi tidak perlu
        if doc.get("gr_id"):
            await _aps.revert_gr_payment(db, gr_id=doc["gr_id"], amount=amount, payment_id=pay_id)
        elif doc.get("ap_ledger_id"):
            await _aps.revert_ap_payment(db, ap_ledger_id=doc["ap_ledger_id"], amount=amount, payment_id=pay_id)
        raise


async def _post_payment_je_and_finish(db, doc, pay_id, payment_date, payment_ref, bank_account_id,
                                      ba, cr_coa_id, amount, description, user) -> None:
    # Sprint 1: PPh Withholding support
    wh_type = doc.get("wh_type")   # pph23 | pph42 | None
    wh_rate = float(doc.get("wh_rate", 0) or 0)
    wh_amount = cents_to_float(read_cents(doc, "wh_amount"))   # rupiah persis dari sen (dokumen PPh)
    wh_coa_id = doc.get("wh_coa_id")

    # P0-6: SATU predikat "ber-PPh" = wh_amount > 0 (dulu juga butuh wh_coa_id → tanpa akun jatuh ke jurnal bruto).
    if wh_amount > 0:
        if not wh_type or not wh_coa_id:
            raise ValidationError("Payment ber-PPh wajib punya jenis PPh dan akun Utang PPh", field="wh_coa_id")
        from models.tax import make_withholding_doc
        from services import tax_service
        vendor_name = None
        if doc.get("payee_id"):
            vendor = await db.vendors.find_one({"id": doc["payee_id"]})
            vendor_name = vendor["name"] if vendor else None
        # catat dulu (sementara/tersembunyi) — gagal = galat sebelum ada jurnal; lalu jurnal; lalu diresmikan
        wh_rec = await tax_service.record_withholding(make_withholding_doc(
            source_type="payment_request",
            source_id=pay_id,
            wh_type=wh_type,
            wh_subtype=doc.get("wh_subtype"),
            gross_amount=amount,
            wh_rate=wh_rate,
            wh_amount=wh_amount,
            period=payment_date[:7],
            payee_type=doc.get("payee_type", "vendor"),
            payee_id=doc.get("payee_id"),
            payee_name=vendor_name or doc.get("payee_text"),
            gl_withholding_id=wh_coa_id,
            journal_entry_id=None,
            created_by=user["id"],
            wh_date=payment_date, source_no=doc.get("doc_no"),
        ))
        try:
            je = await journal_service.post_for_withholding_payment(
                {**serialize(doc), "payment_date": payment_date, "wh_coa_id": wh_coa_id},
                cr_coa_id=cr_coa_id,
                user_id=user["id"],
            )
            if not je or not je.get("id"):
                raise ValidationError("Jurnal pembayaran ber-PPh tidak terbentuk")
            await tax_service.finalize_withholding(wh_rec["id"], journal_entry_id=je["id"])
        except BaseException:
            if tx_active():
                raise  # catatan sementara ikut dibatalkan bersama transaksi
            await tax_service.discard_withholding(wh_rec["id"])
            raise
    else:
        # Standard payment journal: Dr gl_debit (amount), Cr Bank (amount)
        coa_dbt = await db.chart_of_accounts.find_one({"id": doc["gl_debit_id"]})
        coa_crt = await db.chart_of_accounts.find_one({"id": cr_coa_id})
        lines = [
            {
                "coa_id": doc["gl_debit_id"],
                "coa_code": (coa_dbt or {}).get("code"),
                "coa_name": (coa_dbt or {}).get("name"),
                "dr_sen": read_cents(doc, "amount"), "cr_sen": 0,
                "memo": description,
                "dim_vendor": doc["payee_id"] if doc["payee_type"] == "vendor" else None,
                "dim_employee": doc["payee_id"] if doc["payee_type"] == "employee" else None,
            },
            {
                "coa_id": cr_coa_id,
                "coa_code": (coa_crt or {}).get("code"),
                "coa_name": (coa_crt or {}).get("name"),
                "dr_sen": 0, "cr_sen": read_cents(doc, "amount"),
                "memo": f"via {ba.get('bank', '')} {ba.get('account_number', '')}",
            },
        ]
        je = await journal_service._post_journal(  # type: ignore[attr-defined]
            entry_date=payment_date,
            description=f"Payment {doc['doc_no']}: {description}",
            source_type="payment_request",
            source_id=pay_id,
            lines=lines,
            user_id=user["id"],
            dim_outlet=doc.get("outlet_id"),
        )

    # Update payment doc
    update = {
        "status": PayStatus.PAID,
        "paid_at": _now(),
        "paid_by": user["id"],
        "payment_date": payment_date,
        "payment_ref": payment_ref,
        "bank_account_id": bank_account_id,
        "outlet_id": doc.get("outlet_id"),
        "journal_entry_id": je["id"],
        "updated_at": _now(),
        **({"low_funds_notes": doc["low_funds_notes"]} if doc.get("low_funds_notes") else {}),     # M-019
    }
    # P1-7 / L-27: status akhir hanya dari klaim `paying` milik alur ini (penyapu klaim yang sudah melepas klaim basi →
    # 409, transaksi dibatalkan utuh) — dulu `{"id"}` saja menimpa status apa pun menjadi `paid`
    res = await db.payment_requests.update_one({"id": pay_id, "status": PayStatus.PAYING}, {"$set": update})
    if not res.modified_count:
        raise ConflictError("Payment ini baru saja diproses di tempat lain, jadi pembayarannya tidak dicatat. Muat ulang halaman")
    # (AP on the linked GR was already settled in _finish_mark_paid, before the JE)

    await audit_log(user_id=user["id"], entity_type="payment_request",
                    entity_id=pay_id, action="mark_paid",
                    after={"journal_entry_id": je["id"], "payment_ref": payment_ref})
    # L-33 / P1-13: notifikasi "payment paid" ke pembuat dicatat ATOMIK bersama status paid (outbox); dikirim mark_paid
    # setelah commit, atau job outbox_dispatch bila proses mati/galat
    await outbox.enqueue("notification.push", {
        "user_id": doc.get("created_by") or user["id"], "type": "done",
        "title": f"Payment paid: {doc['doc_no']}",
        "body": f"{rp(amount)} · ref {payment_ref or '-'}",
        "link": f"/finance/payments/{pay_id}", "source_type": "payment_request", "source_id": pay_id,
    }, key=_paid_notice_key(pay_id, je["id"]), source_type="payment_request", source_id=pay_id)


def _paid_notice_key(pay_id: str, je_id: Optional[str]) -> str:
    return f"payment_request:{pay_id}:paid:{je_id}"


# ====================== UNPAID GR LIST (payable candidates) ======================

async def list_unpaid_grs() -> list[dict]:
    """Tagihan yang masih bisa dibuatkan Payment. `outstanding` = sisa hutang DIKURANGI Payment lain yang masih berjalan
    (sama dengan batas `_validate_gr_link`/`_validate_ap_link`); yang sudah diajukan penuh tidak ditawarkan lagi."""
    db = get_db()
    from services import procurement_reads
    waiting = {k: v["sen"] for k, v in (await open_payments_by_debt()).items()}
    grs = await procurement_reads.find_grs(payment_status_not=GrPaymentStatus.PAID,
                                           status_not=list(GrStatus.VOIDED),  # P1-17: GR batal tidak punya hutang
                                           sort=[("receive_date", 1)])
    vendors_by_id: dict = {}
    async for v in db.vendors.find({}):
        vendors_by_id[v["id"]] = v
    outlet_names = {o["id"]: o.get("name") async for o in db.outlets.find({}, {"_id": 0, "id": 1, "name": 1})}

    def store(d: dict) -> dict:      # M-018: toko dokumen → toko Payment
        return {"outlet_id": d.get("outlet_id"), "outlet_name": outlet_names.get(d.get("outlet_id"))}
    out = []
    for g in grs:
        total = read_cents(g, "grand_total")   # integer sen (ADR-0012)
        paid = read_cents(g, "paid_amount")
        out_bal = total - paid - read_cents(g, "credited_amount") - waiting.get(g["id"], 0)  # F3c: debit note potong hutang
        if out_bal <= 0:
            continue
        out.append({
            "gr_id": g["id"],
            "doc_no": g.get("doc_no"),
            "vendor_id": g.get("vendor_id"),
            "vendor_name": vendors_by_id.get(g.get("vendor_id"), {}).get("name") or g.get("vendor_id"),
            "invoice_no": g.get("invoice_no"),
            "receive_date": g.get("receive_date"),
            "grand_total": cents_to_float(total),
            "paid_amount": cents_to_float(paid),
            "outstanding": cents_to_float(out_bal),
            "payment_terms_days": int(g.get("payment_terms_days", 30) or 30),
            "match_status": g.get("match_status"),  # "variance" = belum bisa dibayar (P1-17)
            **store(g),
        })
    # L-11: hutang tanpa GR (saldo awal hutang dari impor) juga bisa dipilih — dibayar lewat ap_ledger_id
    from services._finance.ap_settlement import open_ap_without_gr
    for ap in await open_ap_without_gr(db):
        ap_left = read_cents(ap, "balance") - waiting.get(ap["id"], 0)
        if ap_left <= 0:
            continue
        out.append({
            "gr_id": None,
            "ap_ledger_id": ap["id"],
            "doc_no": f"{'Saldo awal ' if ap.get('opening') else ''}{ap.get('invoice_no') or 'tanpa nomor invoice'}",
            "vendor_id": ap.get("vendor_id"),
            "vendor_name": vendors_by_id.get(ap.get("vendor_id"), {}).get("name") or ap.get("vendor_id"),
            "invoice_no": ap.get("invoice_no"),
            "receive_date": ap.get("invoice_date"),
            "grand_total": cents_to_float(read_cents(ap, "amount")),
            "paid_amount": cents_to_float(read_cents(ap, "amount") - read_cents(ap, "balance")),
            "outstanding": cents_to_float(ap_left),
            "payment_terms_days": 0,
            "opening": bool(ap.get("opening")),
            **store(ap),
        })
    return out


# ====================== KPI ======================

async def payments_kpi() -> dict:
    db = get_db()
    # L-40: hanya Payment — PR mingguan lama (hanya-baca) tidak ikut dihitung
    draft = await db.payment_requests.count_documents(payment_only({"deleted_at": None, "status": PayStatus.DRAFT}))
    await_appr = await db.payment_requests.count_documents(
        payment_only({"deleted_at": None, "status": {"$in": list(PayStatus.AWAITING)}}))
    approved = await db.payment_requests.count_documents(
        payment_only({"deleted_at": None, "status": PayStatus.APPROVED}))
    month = _biz_period()
    paid_this_month_agg = [
        {"$match": payment_only({"deleted_at": None, "status": PayStatus.PAID, "payment_date": prefix_match(month)})},
        {"$group": {"_id": None, "sum": {"$sum": "$amount_sen"}, "cnt": {"$sum": 1}}},
    ]
    paid_sum = 0   # sen
    paid_cnt = 0
    async for d in db.payment_requests.aggregate(paid_this_month_agg):
        paid_sum = require_cents(d["sum"] or 0)
        paid_cnt = int(d["cnt"])
    return {
        "draft": draft,
        "awaiting_approval": await_appr,
        "approved": approved,
        "paid_this_month": {"count": paid_cnt, "amount": cents_to_float(paid_sum)},
        "period": month,
    }
