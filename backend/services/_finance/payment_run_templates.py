"""Payment Run Template service — store & apply recurring payment configurations.

Workflow:
  1. Admin creates a template: name, bank_account, schedule_day, items (vendor/amount/COA)
  2. Finance team clicks "Apply" on the template each month:
     - Creates N Payment Requests (status='approved' if auto_approve=True)
     - Creates a draft Payment Run referencing those PRs
     - Returns pay_ids + run_id so user can go directly to Payment Run detail
  3. User clicks Confirm → Post on the Payment Run to execute batch payment

Items in template are stored with denormalized payee_name, COA code for display.
"""
from __future__ import annotations

import logging
import uuid
from typing import Optional

from core.audit import log as audit_log
from core.db import get_db, serialize
from core.enums import PayStatus
from core.exceptions import ConflictError, NotFoundError, ValidationError
from core.money import HALF_UP, MoneyError, apply_rate, cents_to_float, dual, read_cents, sum_cents, to_cents
from services._money.spec import mark
from services.master_refs import bank_gl_account, require_ref
from services.payment_service import new_payment_doc
from utils.number_series import next_doc_no
from core.clock import now_iso as _now, period_label, today_str

logger = logging.getLogger("aurora.payment_run_template")


# ====================== QUERY ======================

async def list_templates(
    *,
    page: int = 1,
    per_page: int = 20,
) -> tuple[list[dict], dict]:
    db = get_db()
    q: dict = {"deleted_at": None}
    skip = (page - 1) * per_page
    items = await db.payment_run_templates.find(q).sort(
        [("name", 1)]
    ).skip(skip).limit(per_page).to_list(per_page)
    total = await db.payment_run_templates.count_documents(q)
    enriched = [await _enrich(serialize(d)) for d in items]
    return enriched, {"page": page, "per_page": per_page, "total": total}


async def get_template(tmpl_id: str) -> dict:
    db = get_db()
    doc = await db.payment_run_templates.find_one({"id": tmpl_id, "deleted_at": None})
    if not doc:
        raise NotFoundError("Template tidak ditemukan")
    return await _enrich(serialize(doc))


# ====================== MUTATIONS ======================

def _wh_fraction(rate) -> float:
    """P0-6 (A1-03/R4-25/E-07): item template menyimpan tarif dalam PERSEN 0–100 (seperti yang dikirim UI);
    PAY menyimpan pecahan (SSOT-18). Dulu "≤ 1 = pecahan" → 0,5 % dipotong 50 %, 1 % dipotong 100 %."""
    from services.tax_service import wh_rate_fraction
    return wh_rate_fraction(rate)


def _wh_issue(item: dict, on_date: str) -> Optional[tuple[str, str]]:
    """(field, pesan) bila potongan PPh item (tarif persen) tidak sah untuk pembayaran pada `on_date`; None = sah."""
    from services.tax_service import withholding_issue
    if not item.get("wh_type"):
        return None
    return withholding_issue(item["wh_type"], item.get("wh_subtype"), _wh_fraction(item.get("wh_rate", 0)), on_date)


async def create_template(payload: dict, *, user: dict) -> dict:
    """Create a new payment run template.

    Payload: {
        name: str,
        description?: str,
        bank_account_id: str,
        schedule_day: int (1-28),
        auto_approve: bool (default True),
        items: [{
            payee_id?: str, payee_type: str, payee_name?: str,
            amount: float, description: str, gl_debit_id: str,
            wh_type?: str, wh_subtype?: str, wh_rate?: float, wh_coa_id?: str,
        }],
    }
    """
    db = get_db()
    name = (payload.get("name") or "").strip()
    if not name:
        raise ValidationError("name wajib")

    bank_account_id = (payload.get("bank_account_id") or "").strip()
    if not bank_account_id:
        raise ValidationError("bank_account_id wajib")
    ba = await db.bank_accounts.find_one({"id": bank_account_id, "deleted_at": None})
    if not ba:
        raise ValidationError("bank_account_id tidak valid")
    bank_gl_account(ba)   # M-390

    schedule_day = int(payload.get("schedule_day") or 1)
    if not 1 <= schedule_day <= 28:
        raise ValidationError("schedule_day harus antara 1-28")

    raw_items = payload.get("items") or []
    items = await _validate_and_build_items(raw_items, db)
    total_sen = _items_total(items)

    doc = {
        "id": str(uuid.uuid4()),
        "name": name,
        "description": (payload.get("description") or "").strip() or None,
        "bank_account_id": bank_account_id,
        "schedule_day": schedule_day,
        "auto_approve": False,  # P0-17: templates never bypass the approval engine
        "items": items,
        **dual("total_amount", total_sen),
        **mark("payment_run_templates"),
        "apply_count": 0,
        "last_applied_at": None,
        "last_applied_by": None,
        "created_by": user["id"],
        "created_at": _now(),
        "updated_at": _now(),
        "deleted_at": None,
    }
    await db.payment_run_templates.insert_one(doc)
    await audit_log(user_id=user["id"], entity_type="payment_run_template", entity_id=doc["id"],
                    action="create", after={"name": name, "items": len(items), "total": cents_to_float(total_sen)})
    return await _enrich(serialize(doc))


async def update_template(tmpl_id: str, payload: dict, *, user: dict) -> dict:
    """Update template name, description, items, schedule_day, auto_approve."""
    db = get_db()
    doc = await db.payment_run_templates.find_one({"id": tmpl_id, "deleted_at": None})
    if not doc:
        raise NotFoundError("Template tidak ditemukan")

    upd: dict = {"updated_at": _now()}
    if "name" in payload:
        n = (payload["name"] or "").strip()
        if not n:
            raise ValidationError("name tidak boleh kosong")
        upd["name"] = n
    if "description" in payload:
        upd["description"] = (payload.get("description") or "").strip() or None
    if "schedule_day" in payload:
        day = int(payload["schedule_day"])
        if not 1 <= day <= 28:
            raise ValidationError("schedule_day harus 1-28")
        upd["schedule_day"] = day
    if "auto_approve" in payload:
        upd["auto_approve"] = False  # P0-17
    if "bank_account_id" in payload:
        ba = await db.bank_accounts.find_one({"id": payload["bank_account_id"], "deleted_at": None})
        if not ba:
            raise ValidationError("bank_account_id tidak valid")
        bank_gl_account(ba)
        upd["bank_account_id"] = payload["bank_account_id"]
    if "items" in payload:
        items = await _validate_and_build_items(payload["items"] or [], db, stored=doc.get("items") or [])
        upd.update({"items": items, **dual("total_amount", _items_total(items))})

    await db.payment_run_templates.update_one({"id": tmpl_id}, {"$set": upd})
    fresh = await db.payment_run_templates.find_one({"id": tmpl_id})
    return await _enrich(serialize(fresh))


async def delete_template(tmpl_id: str, *, user: dict) -> None:
    db = get_db()
    doc = await db.payment_run_templates.find_one({"id": tmpl_id, "deleted_at": None})
    if not doc:
        raise NotFoundError("Template tidak ditemukan")
    await db.payment_run_templates.update_one(
        {"id": tmpl_id},
        {"$set": {"deleted_at": _now(), "updated_at": _now()}}
    )
    await audit_log(user_id=user["id"], entity_type="payment_run_template",
                    entity_id=tmpl_id, action="delete", after={})


async def apply_template(tmpl_id: str, payload: dict, *, user: dict) -> dict:
    """Satu Apply pada satu waktu per template; Payment bulan yang sama dari template ini → 409 `TEMPLATE_ALREADY_APPLIED`
    kecuali `again` (dulu Apply dua kali membuat dua Payment kembar tanpa peringatan)."""
    from core.claims import short_lock
    async with short_lock(f"payment_template:{tmpl_id}", message="Template ini sedang di-Apply pengguna lain. Coba lagi sebentar"):
        if not payload.get("again"):
            await _assert_first_apply(tmpl_id, str(payload.get("payment_date") or "")[:7])
        return await _apply_template(tmpl_id, payload, user=user)


async def _assert_first_apply(tmpl_id: str, month: str) -> None:
    from utils.mongo_regex import prefix_match
    made = [p["doc_no"] async for p in get_db().payment_requests.find(
        {"template_id": tmpl_id, "deleted_at": None, "request_date": prefix_match(month),
         "status": {"$nin": [PayStatus.REJECTED, PayStatus.CANCELLED]}}, {"_id": 0, "doc_no": 1}).sort("doc_no", 1)]
    if made:
        raise ConflictError(f"Template ini sudah di-Apply untuk {period_label(month)}: {', '.join(made[:5])}"
                            f"{f' dan {len(made) - 5} lainnya' if len(made) > 5 else ''}. Buat lagi hanya bila memang ada "
                            "pembayaran kedua di bulan ini.", code="TEMPLATE_ALREADY_APPLIED")


async def _apply_template(tmpl_id: str, payload: dict, *, user: dict) -> dict:
    """Apply template: create Payment Requests + draft Payment Run.

    Payload: {
        payment_date: "YYYY-MM-DD",
        notes?: str,
    }

    Returns: {
        template_id, payment_date,
        pr_ids: [str], pr_doc_nos: [str],
        run_id: str?, run_doc_no: str?,
    }
    """
    db = get_db()
    tmpl = await db.payment_run_templates.find_one({"id": tmpl_id, "deleted_at": None})
    if not tmpl:
        raise NotFoundError("Template tidak ditemukan")

    payment_date = (payload.get("payment_date") or "").strip()
    if not payment_date:
        raise ValidationError("payment_date wajib")

    items: list[dict] = tmpl.get("items") or []
    if not items:
        raise ValidationError("Template tidak memiliki items")

    auto_approve = False  # P0-17: PAYs are created "submitted" and go through the approval engine
    bank_account_id = tmpl["bank_account_id"]
    notes = (payload.get("notes") or "").strip() or None
    now = _now()

    # P0-6 (E-08): tarif & akun Utang PPh semua item dicek SEBELUM PAY pertama dibuat (tidak ada apply setengah jadi);
    # item tanpa akun memakai Pemetaan Akun withholding_<jenis> (kosong → 409).
    from services import tax_service
    wh_plan: list[tuple[float, int, Optional[str]]] = []
    for n, item in enumerate(items, 1):
        # kode PPh yang tidak berlaku pada tanggal bayar / tarif 0 % → seluruh apply ditolak dengan nomor item & kode
        # padanannya (dulu PAY terbentuk dengan kode kedaluwarsa, baru ketahuan di e-Bupot)
        issue = _wh_issue(item, payment_date)
        if issue:
            raise ValidationError(f"Item {n} ({item.get('description') or item.get('payee_name') or '-'}): {issue[1]}. "
                                  "Perbaiki item di template lalu apply ulang", field=issue[0])
        frac = _wh_fraction(item.get("wh_rate", 0)) if item.get("wh_type") else 0.0
        wh_amount = apply_rate(read_cents(item, "amount"), repr(frac))   # sen (F2)
        coa = None
        if wh_amount > 0:
            coa = (await tax_service.check_wh_account(item["wh_coa_id"]) if item.get("wh_coa_id")
                   else await tax_service.resolve_wh_coa_id(item["wh_type"]))
        wh_plan.append((frac, wh_amount, coa))

    # ── 1. Create Payment Requests ─────────────────────────────────────────────
    pr_ids: list[str] = []
    pr_doc_nos: list[str] = []
    request_date = payment_date

    for item, (wh_frac, wh_amount, wh_coa_id) in zip(items, wh_plan):

        doc_no = await next_doc_no("PAY")
        # L-40 (E-40 / A1-24): bentuk dokumen = Payment dari form (satu pembangun `payment_service.new_payment_doc`)
        pr_doc = new_payment_doc(
            doc_no=doc_no, created_by=user["id"],
            request_date=request_date,
            payee_type=item["payee_type"],
            payee_id=item.get("payee_id") or None,
            payee_text=item.get("payee_name") or None,
            description=item["description"],
            amount=cents_to_float(read_cents(item, "amount")),
            gl_debit_id=item["gl_debit_id"],
            bank_account_id=bank_account_id,
            outlet_id=item.get("outlet_id") or None,   # M-018
            # WHT fields
            wh_type=item.get("wh_type") or None,
            wh_subtype=item.get("wh_subtype") or None,
            wh_rate=wh_frac,
            wh_amount=cents_to_float(wh_amount),
            wh_coa_id=wh_coa_id,
            # Status
            status=PayStatus.APPROVED if auto_approve else PayStatus.SUBMITTED,
            submitted_at=now,
            submitted_by=user["id"],
            approved_at=now if auto_approve else None,
            approved_by=user["id"] if auto_approve else None,
            template_id=tmpl_id,  # link back
        )
        await db.payment_requests.insert_one(pr_doc)  # money-ok: payment_service.new_payment_doc (dual + mark)
        pr_ids.append(pr_doc["id"])
        pr_doc_nos.append(doc_no)
        logger.info("Created PR %s from template %s", doc_no, tmpl_id)

    # ── 2. Create draft Payment Run (only if auto_approve=True) ───────────────
    run_id: Optional[str] = None
    run_doc_no: Optional[str] = None

    if auto_approve and pr_ids:
        total_sen = _items_total(items)
        wht_sen = sum_cents(wh_amount for _f, wh_amount, _c in wh_plan)
        run_doc_no_val = await next_doc_no("PRN")
        run_doc = {
            "id": str(uuid.uuid4()),
            "doc_no": run_doc_no_val,
            "status": "draft",
            "payment_date": payment_date,
            "bank_account_id": bank_account_id,
            "pay_ids": pr_ids,
            **dual("total_amount", total_sen),
            **dual("net_amount", total_sen - wht_sen),
            **dual("total_wht", wht_sen),
            **mark("payment_runs"),
            "notes": notes or f"Dari template: {tmpl['name']}",
            "je_id": None,
            "je_ids": [],
            "template_id": tmpl_id,
            "created_by": user["id"],
            "created_at": now,
            "updated_at": now,
            "confirmed_at": None, "confirmed_by": None,
            "posted_at": None, "posted_by": None,
            "cancelled_at": None, "cancelled_by": None,
            "cancel_reason": None,
            "deleted_at": None,
        }
        await db.payment_runs.insert_one(run_doc)
        run_id = run_doc["id"]
        run_doc_no = run_doc_no_val

    # ── 3. Update template apply metadata ─────────────────────────────────────
    await db.payment_run_templates.update_one({"id": tmpl_id}, {"$set": {
        "last_applied_at": now,
        "last_applied_by": user["id"],
        "apply_count": (tmpl.get("apply_count") or 0) + 1,
        "updated_at": now,
    }})
    await audit_log(user_id=user["id"], entity_type="payment_run_template", entity_id=tmpl_id,
                    action="apply", after={"payment_date": payment_date, "pr_count": len(pr_ids),
                                           "run_id": run_id, "auto_approve": auto_approve})

    return {
        "template_id": tmpl_id,
        "template_name": tmpl["name"],
        "payment_date": payment_date,
        "auto_approve": auto_approve,
        "pr_ids": pr_ids,
        "pr_doc_nos": pr_doc_nos,
        "run_id": run_id,
        "run_doc_no": run_doc_no,
    }


# ====================== ENRICH ======================

async def _enrich(doc: dict) -> dict:
    db = get_db()
    if doc.get("bank_account_id"):
        ba = await db.bank_accounts.find_one({"id": doc["bank_account_id"]})
        if ba:
            doc["bank_account_name"] = f"{ba.get('bank', '')} {ba.get('account_number', '')} — {ba.get('name', '')}".strip(" —")
    if doc.get("created_by"):
        u = await db.users.find_one({"id": doc["created_by"]})
        doc["created_by_name"] = (u or {}).get("full_name") or (u or {}).get("email") or "(user tidak ditemukan)"
    if doc.get("last_applied_by"):
        u = await db.users.find_one({"id": doc["last_applied_by"]})
        doc["last_applied_by_name"] = (u or {}).get("full_name") or (u or {}).get("email") or doc["last_applied_by"]
    doc["item_count"] = len(doc.get("items") or [])
    # item yang akan ditolak saat apply hari ini (kode PPh lama/tarif 0 %) — ditampilkan di kartu & halaman template
    doc["wh_warnings"] = [{"item_id": it.get("id"), "item_no": n, "description": it.get("description"), "message": w[1]}
                          for n, it in enumerate(doc.get("items") or [], 1) if (w := _wh_issue(it, today_str()))]
    return doc


def _items_total(items: list[dict]) -> int:
    return sum_cents(read_cents(it, "amount") for it in items)


async def _validate_and_build_items(raw_items: list, db, *, stored: Optional[list] = None) -> list[dict]:
    """Validate + denormalize payee_name and COA info for each item.

    Potongan PPh item baru/diubah harus sah hari ini; item tersimpan (`stored`) yang potongannya tidak diubah dibiarkan
    agar template lama tetap bisa diperbaiki satu per satu (apply-nya tetap ditolak, lihat `wh_warnings`)."""
    if not raw_items:
        return []

    def wh_key(x: dict) -> tuple:
        return x.get("wh_type") or None, x.get("wh_subtype") or None, float(x.get("wh_rate") or 0)
    kept = {x.get("id"): wh_key(x) for x in stored or [] if x.get("id")}
    items = []
    for i, it in enumerate(raw_items):
        payee_type = it.get("payee_type", "vendor")
        try:
            amount = to_cents(it.get("amount", 0) or 0, rounding=HALF_UP)   # F2: sen
        except (MoneyError, TypeError, ValueError):
            raise ValidationError(f"Item {i+1}: amount harus angka", field="items")
        if amount <= 0:
            raise ValidationError(f"Item {i+1}: amount harus > 0")
        description = (it.get("description") or "").strip()
        if not description:
            raise ValidationError(f"Item {i+1}: description wajib")
        gl_debit_id = it.get("gl_debit_id")
        if not gl_debit_id:
            raise ValidationError(f"Item {i+1}: gl_debit_id wajib")
        coa = await db.chart_of_accounts.find_one({"id": gl_debit_id})
        if not coa:
            raise ValidationError(f"Item {i+1}: gl_debit_id '{gl_debit_id}' tidak ditemukan")

        # M-018: toko yang menanggung (kosong = Pusat)
        outlet = await require_ref("outlets", it.get("outlet_id"), field="items") or {}

        # Denormalize payee_name
        payee_name = (it.get("payee_name") or "").strip()
        payee_id = it.get("payee_id") or None
        if payee_id and not payee_name:
            if payee_type == "vendor":
                v = await db.vendors.find_one({"id": payee_id})
                payee_name = (v or {}).get("name") or ""
            elif payee_type == "employee":
                e = await db.employees.find_one({"id": payee_id})
                payee_name = (e or {}).get("full_name") or ""

        try:  # P0-6: persen 0–100, divalidasi (bukan ditebak)
            _wh_fraction(it.get("wh_rate", 0))
        except ValidationError as e:
            raise ValidationError(f"Item {i+1}: {e.message}", field="wh_rate")
        wh_rate = float(it.get("wh_rate", 0) or 0) if it.get("wh_type") else 0.0
        if it.get("wh_type") and it["wh_type"] not in ("pph21", "pph23", "pph42"):
            raise ValidationError(f"Item {i+1}: jenis PPh tidak dikenal", field="wh_type")
        if kept.get(it.get("id")) != wh_key(it):
            issue = _wh_issue(it, today_str())
            if issue:
                raise ValidationError(f"Item {i+1}: {issue[1]}", field=issue[0])
        if wh_rate > 0 and it.get("wh_coa_id"):
            from services.tax_service import check_wh_account
            await check_wh_account(it["wh_coa_id"])
        items.append({
            "id": it.get("id") or str(uuid.uuid4()),
            "payee_type": payee_type,
            "payee_id": payee_id,
            "payee_name": payee_name,
            **dual("amount", amount),
            "description": description,
            "outlet_id": it.get("outlet_id") or None,
            "outlet_name": outlet.get("name"),
            "gl_debit_id": gl_debit_id,
            "gl_debit_code": coa.get("code"),
            "gl_debit_name": coa.get("name"),
            "wh_type": it.get("wh_type") or None,
            "wh_subtype": it.get("wh_subtype") or None,
            "wh_rate": wh_rate,
            "wh_rate_unit": "percent",          # P0-6: satuan eksplisit (migrasi data lama melewati item ini)
            "wh_coa_id": it.get("wh_coa_id") or None,
        })
    return items
