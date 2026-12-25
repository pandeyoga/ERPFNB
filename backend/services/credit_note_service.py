"""Nota & Refund (audit 30 Nov F3c, K7 "semua, bertahap") — satu koleksi `credit_notes`, tiga jenis:

- `ar_credit_note` (CN-YYMM-0001) — credit note pelanggan atas AR invoice.
    offset : Dr Retur & Refund Penjualan (DPP) + Dr PPN Keluaran / Cr Piutang  → sisa tagihan berkurang
    refund : Dr Retur & Refund Penjualan + Dr PPN Keluaran / Cr Kas/Bank        → uang dikembalikan (invoice terbayar)
- `ap_debit_note` (DN-YYMM-0001) — retur pembelian / koreksi harga atas tagihan supplier (AP dari GR).
    offset : Dr Hutang / Cr Persediaan (DPP) + Cr PPN Masukan                  → saldo hutang berkurang
    refund : Dr Kas/Bank / Cr Persediaan + Cr PPN Masukan                       → supplier mengembalikan uang
    Baris retur = barang keluar dari stok toko penerima (pergerakan `return_to_vendor`, qty negatif).
- `sales_refund` (RFD-YYMM-0001) — refund penjualan toko (POS/QRIS/kartu/marketplace).
    Dr Retur & Refund Penjualan + Dr PB1/PPN / Cr rekening kas/bank/e-wallet pembayar refund.

Persetujuan memakai aturan voucher Kas & Bank (K6): nominal > ambang (`VOUCHER_APPROVAL_THRESHOLD`, bawaan Rp 5 jt)
butuh `finance.voucher.approve_high`, di bawahnya `finance.voucher.approve`; dokumen masuk Pusat Persetujuan.
Saldo invoice/hutang diklaim atomik sebelum jurnal (gagal jurnal → klaim dikembalikan). Batal (void) dokumen terposting =
jurnal pembalik + saldo & stok dikembalikan, tidak menghapus.

Transisi status memakai klaim atomik `core/claims.py` (audit data 2026-12-12 L-05 / E-10 / R4-03): approve/post/void
bersamaan (klik ganda, dua penyetuju) → hanya satu yang menjalankan efek (saldo, stok, jurnal), sisanya 409.
Status antara: `posting` (draft/submitted → posted) dan `voiding` (posted → void).

P3/F2 (ADR-0012): nominal nota (`total`/`tax_amount`/`net_amount`, baris `net`/`tax`) dan saldo sumber yang diubahnya
(invoice AR `outstanding`/`credited_*`/`refunded_amount`, hutang `balance`/`debit_note_amount`/`refunded_amount`) dalam
integer sen (`*_sen` + cermin rupiah); batas "≤ sisa" tanpa toleransi 0,01; jurnal dari sen (buku pembantu = GL persis).

SoD (P2-5 / L-42, A1-15): pembuat nota tidak boleh menyetujui/memposting notanya sendiri (termasuk `post_now`) — kecuali
izin eksplisit `finance.sod.override`, tercatat di audit log (`approval_service.enforce_sod`).
"""
from __future__ import annotations

import uuid
from typing import Optional

from pymongo import ReturnDocument

from core.audit import log as audit_log
from core.clock import today_str
from core.claims import claim_transition, claimed
from core.db import get_db, serialize
from core.status_labels import moved_on
from core.money import (HALF_UP, MoneyError, apply_rate, cents_to_float, dual, inc_pipeline, legacy_to_cents,
                        prorate, read_cents, round_sen, sen_ready, to_cents)
from services._money.spec import mark
from utils.mongo_regex import prefix_match
from core.exceptions import ConflictError, NotFoundError, ValidationError
from services import cash_bank_service as cb
from utils.number_series import next_doc_no
from core.clock import now_iso as _now
from utils.rupiah import angka

KINDS = {
    "ar_credit_note": {"series": "CN", "label": "Credit note pelanggan"},
    "ap_debit_note": {"series": "DN", "label": "Retur & debit note supplier"},
    "sales_refund": {"series": "RFD", "label": "Refund penjualan"},
}
SETTLEMENTS = {"offset": "Potong tagihan", "refund": "Refund tunai/transfer"}
# dokumen yang masih "memakan" saldo sumber (termasuk status antara klaim posting/voiding)
_OPEN = ("draft", "submitted", "posting", "posted", "voiding")
_AR_OK = ("sent", "partial", "overdue", "paid", "credited")
_SOURCE = "credit_note"


def _r(x) -> float:
    return round(float(x or 0), 2)


def _sen_in(v, field: str = "amount") -> int:
    """Nominal masukan → sen (HALF_UP, seperti `_r` dulu); bukan angka → 400."""
    try:
        return to_cents(v or 0, rounding=HALF_UP)
    except (MoneyError, TypeError, ValueError):
        raise ValidationError("Nominal harus angka", field=field)


def _rp(sen: int) -> str:
    return f"{max(cents_to_float(sen), 0):,.0f}".replace(",", ".")


async def _sum_open(q: dict, field: str = "total") -> int:
    """Σ nota yang masih memakan saldo sumber, dalam sen."""
    tot = 0
    async for d in get_db().credit_notes.find({**q, "status": {"$in": list(_OPEN)}, "deleted_at": None},
                                              {"_id": 0, field: 1, f"{field}_sen": 1}):
        tot += read_cents(d, field)
    return tot


async def assert_refunds_covered(ap: dict, *, less_sen: int) -> None:
    """M-467: membatalkan pembayaran `less_sen` tidak boleh membuat uang yang sudah dikembalikan supplier (nota debit
    refund) melebihi yang masih terbayar."""
    refunded = await _sum_open({"kind": "ap_debit_note", "ref.id": ap["id"], "settlement": "refund"})
    paid = read_cents(ap, "amount") - read_cents(ap, "balance") - read_cents(ap, "debit_note_amount")
    if refunded and refunded > paid - less_sen:
        raise ConflictError(f"Supplier sudah mengembalikan Rp {_rp(refunded)} untuk tagihan ini lewat nota debit. Batalkan "
                            "nota refund itu dulu di Hutang (AP) › Debit Note", code="SUPPLIER_REFUND_EXISTS")


async def _refund_account(payload: dict) -> dict:
    acc = await cb._account(payload.get("refund_account_id"), field="refund_account_id")
    return {"refund_account_id": acc["id"], "refund_account_name": acc.get("name"),
            "refund_gl_account_id": acc["gl_account_id"]}


# ---------------- pembentukan dokumen per jenis ----------------

async def _build_ar(payload: dict) -> dict:
    db = get_db()
    inv = await db.ar_invoices.find_one({"id": payload.get("invoice_id"), "deleted_at": None})
    if not inv:
        raise ValidationError("Pilih AR invoice", field="invoice_id")
    if inv.get("status") not in _AR_OK:
        raise ValidationError(moved_on("Invoice ini", inv.get("status"), "tidak bisa dibuatkan credit note"), field="invoice_id")
    amount = _sen_in(payload.get("amount"))
    if amount <= 0:
        raise ValidationError("Nominal harus > 0", field="amount")
    total = read_cents(inv, "total_amount")
    outstanding = read_cents(inv, "outstanding")
    settlement = payload.get("settlement") or ("offset" if outstanding > 0 else "refund")
    if settlement not in SETTLEMENTS:
        raise ValidationError("settlement: offset (potong tagihan) atau refund", field="settlement")
    credited = await _sum_open({"kind": "ar_credit_note", "ref.id": inv["id"]})
    if amount > total - credited:
        raise ValidationError(f"Melebihi nilai invoice yang belum di-credit (sisa Rp {_rp(total - credited)})",
                              field="amount")
    if settlement == "offset":
        pending = await _sum_open({"kind": "ar_credit_note", "ref.id": inv["id"], "settlement": "offset"})
        if amount > outstanding - (pending - read_cents(inv, "credited_offset")):
            raise ValidationError(f"Melebihi sisa tagihan invoice (Rp {_rp(outstanding)}) — gunakan refund untuk "
                                  f"bagian yang sudah dibayar", field="amount")
    else:
        refunded = await _sum_open({"kind": "ar_credit_note", "ref.id": inv["id"], "settlement": "refund"})
        paid = read_cents(inv, "paid_amount")
        if amount > paid - refunded:
            raise ValidationError(f"Refund melebihi pembayaran yang diterima (Rp {_rp(paid - refunded)})",
                                  field="amount")
    tax = prorate(amount, read_cents(inv, "tax_amount"), total) if total else 0
    from services._ar.journal import invoice_outlet
    out = {"settlement": settlement, **_amounts(amount, tax),
           "tax_type": "ppn", "outlet_id": await invoice_outlet(inv),   # M-475: toko jurnal invoice-nya
           "counterparty": inv.get("customer_name"),
           "ref": {"type": "ar_invoice", "id": inv["id"], "doc_no": inv.get("invoice_no")}}
    if settlement == "refund":
        out.update(await _refund_account(payload))
    return out


def _amounts(total: int, tax: int) -> dict:
    return {**dual("total", total), **dual("tax_amount", tax), **dual("net_amount", total - tax)}


async def active_notes_for_ref(ref_id: str) -> int:
    """Nota debit/kredit hidup yang merujuk dokumen (hutang/piutang) `ref_id` — dipakai rollback impor (L-10)."""
    return await get_db().credit_notes.count_documents({"ref.id": ref_id, "deleted_at": None,
                                                        "status": {"$nin": ["rejected", "void", "cancelled"]}})


async def active_notes_for_gr(gr_id: str) -> int:
    """Jumlah nota debit/kredit yang masih hidup (belum ditolak/void) untuk GR — dipakai pembatalan GR (P1-17)."""
    return await get_db().credit_notes.count_documents({"ref.gr_id": gr_id, "deleted_at": None,
                                                        "status": {"$nin": ["rejected", "void", "cancelled"]}})


async def _returned_qty(gr_id: str) -> dict[int, float]:
    out: dict[int, float] = {}
    async for d in get_db().credit_notes.find({"kind": "ap_debit_note", "ref.gr_id": gr_id,
                                               "status": {"$in": list(_OPEN)}, "deleted_at": None},
                                              {"_id": 0, "lines": 1}):
        for ln in d.get("lines") or []:
            out[ln["line_index"]] = out.get(ln["line_index"], 0.0) + float(ln.get("qty") or 0)
    return out


async def _build_ap(payload: dict) -> dict:
    db = get_db()
    ap = None
    if payload.get("ap_id"):
        ap = await db.ap_ledgers.find_one({"id": payload["ap_id"], "deleted_at": None})
    elif payload.get("gr_id"):
        ap = await db.ap_ledgers.find_one({"gr_id": payload["gr_id"], "deleted_at": None})
    if not ap:
        raise ValidationError("Pilih tagihan supplier (AP)", field="ap_id")
    gr = await db.goods_receipts.find_one({"id": ap.get("gr_id")}) if ap.get("gr_id") else None
    returned = await _returned_qty(gr["id"]) if gr else {}
    lines, net, tax = [], 0, 0
    for raw in payload.get("lines") or []:
        qty = float(raw.get("qty") or 0)
        if qty <= 0:
            continue
        if not gr:
            raise ValidationError("Tagihan ini tidak berasal dari GR — buat debit note tanpa baris barang", field="lines")
        idx = int(raw.get("line_index", -1))
        if not 0 <= idx < len(gr.get("lines") or []):
            raise ValidationError("Baris GR tidak dikenal", field="lines")
        gl = gr["lines"][idx]
        received = float(gl.get("qty_received") or 0)
        left = received - returned.get(idx, 0.0)
        if qty > left + 1e-6:
            raise ValidationError(f"Retur {gl.get('item_name')}: maksimal {angka(left, 3)} {gl.get('unit') or ''}".strip(),
                                  field="lines")
        # money-ok: harga bersih per satuan (ADR-0004), bukan nominal
        unit_net = float(gl.get("total_cost") or 0) / received if received else float(gl.get("unit_cost") or 0)
        if received:   # nilai retur = bagian sebanding nilai terima (tepat nilai baris bila semua diretur)
            ln_net = prorate(legacy_to_cents(gl.get("total_cost")) or 0, repr(qty), repr(received))
        else:
            from decimal import Decimal
            ln_net = round_sen(Decimal(repr(unit_net)) * Decimal(repr(qty)) * 100)
        ln_tax = apply_rate(ln_net, repr(float(gl.get("tax_rate") or 0)))
        lines.append({"line_index": idx, "item_id": gl.get("item_id"), "item_name": gl.get("item_name"),
                      "unit": gl.get("unit"), "qty": qty, "unit_cost": _r(unit_net), **dual("net", ln_net),
                      **dual("tax", ln_tax),
                      # L-48 / ADR-0013: retur diambil dari batch yang diterima GR itu
                      **{k: gl[k] for k in ("batch_no", "expiry_date") if gl.get(k)}})
        net += ln_net
        tax += ln_tax
    grand = read_cents(ap, "amount")
    if lines:
        amount = net + tax
    else:  # koreksi harga / potongan tanpa barang kembali
        amount = _sen_in(payload.get("amount"))
        if amount <= 0:
            raise ValidationError("Isi baris barang yang diretur atau nominal koreksi", field="amount")
        tax = prorate(amount, read_cents(ap, "ppn_amount"), grand) if grand else 0
    balance = read_cents(ap, "balance")
    settlement = payload.get("settlement") or ("offset" if balance > 0 else "refund")
    if settlement not in SETTLEMENTS:
        raise ValidationError("settlement: offset (potong hutang) atau refund", field="settlement")
    noted = await _sum_open({"kind": "ap_debit_note", "ref.id": ap["id"]})
    if amount > grand - noted:
        raise ValidationError(f"Melebihi nilai tagihan yang belum di-debit note (sisa Rp {_rp(grand - noted)})",
                              field="amount")
    if settlement == "offset":
        pending = await _sum_open({"kind": "ap_debit_note", "ref.id": ap["id"], "settlement": "offset"})
        if amount > balance - (pending - read_cents(ap, "debit_note_amount")):
            raise ValidationError(f"Melebihi saldo hutang (Rp {_rp(balance)}) — pilih refund bila tagihan sudah "
                                  f"dibayar", field="amount")
    else:
        refunded = await _sum_open({"kind": "ap_debit_note", "ref.id": ap["id"], "settlement": "refund"})
        paid = grand - balance - read_cents(ap, "debit_note_amount")
        if amount > paid - refunded:
            raise ValidationError(f"Refund melebihi yang sudah dibayar ke supplier (Rp {_rp(paid - refunded)})",
                                  field="amount")
    vendor = await db.vendors.find_one({"id": ap.get("vendor_id")}, {"_id": 0, "name": 1}) or {}
    out = {"settlement": settlement, **_amounts(amount, tax), "tax_type": "ppn",
           "lines": lines, "outlet_id": ap.get("outlet_id") or (gr or {}).get("outlet_id"),
           "vendor_id": ap.get("vendor_id"), "counterparty": vendor.get("name"),
           "ref": {"type": "ap_ledger", "id": ap["id"], "gr_id": ap.get("gr_id"),
                   "doc_no": (gr or {}).get("doc_no") or ap.get("invoice_no")}}
    if (gr or {}).get("input_vat_capitalized"):  # L-48: PPN GR non-PKP ada di nilai persediaan, bukan PPN Masukan
        out["input_vat_capitalized"] = True
    if settlement == "refund":
        out.update(await _refund_account(payload))
    return out


def _assert_sale_final(ds: dict) -> None:
    """Refund hanya atas penjualan yang sudah disahkan: yang dibuka kembali (M-462) angkanya masih bisa berubah."""
    if ds.get("status") != "validated":
        why = "sedang dibuka kembali untuk diperbaiki" if ds.get("reopen_history") else "belum disahkan keuangan"
        raise ValidationError(f"Penjualan ini {why}. Refundnya bisa diproses sesudah penjualan itu "
                              f"disahkan{' lagi' if ds.get('reopen_history') else ''}.", field="daily_sales_id")


async def _build_sales(payload: dict) -> dict:
    db = get_db()
    amount = _sen_in(payload.get("amount"))
    if amount <= 0:
        raise ValidationError("Nominal refund harus > 0", field="amount")
    ref, tax_type = None, payload.get("tax_type") or "pb1"
    outlet_id, sales_date = payload.get("outlet_id"), payload.get("sales_date")
    if payload.get("daily_sales_id"):
        from services import outlet_reads
        ds = await outlet_reads.get_sales(sales_id=payload["daily_sales_id"])
        if not ds:
            raise ValidationError("Penjualan harian tidak ditemukan", field="daily_sales_id")
        _assert_sale_final(ds)
        outlet_id, sales_date, tax_type = ds["outlet_id"], ds.get("sales_date"), ds.get("tax_type") or "pb1"
        done = await _sum_open({"kind": "sales_refund", "ref.id": ds["id"]})
        gt = legacy_to_cents(ds.get("grand_total")) or 0
        if amount > gt - done:
            raise ValidationError(f"Melebihi total penjualan hari itu yang belum di-refund (Rp {_rp(gt - done)})",
                                  field="amount")
        tax = prorate(amount, legacy_to_cents(ds.get("tax_amount")) or 0, gt) if gt else 0
        outlet = await db.outlets.find_one({"id": outlet_id}, {"_id": 0, "name": 1}) or {}
        ref = {"type": "daily_sales", "id": ds["id"], "doc_no": f"{outlet.get('name') or 'Penjualan'} {sales_date}"}
    else:
        tax = _sen_in(payload.get("tax_amount"), "tax_amount")
    if not outlet_id or not await db.outlets.find_one({"id": outlet_id}, {"_id": 1}):
        raise ValidationError("Pilih toko", field="outlet_id")
    if tax < 0 or tax >= amount:
        raise ValidationError("Pajak harus ≥ 0 dan lebih kecil dari nominal refund", field="tax_amount")
    if tax_type not in ("pb1", "ppn"):
        raise ValidationError("tax_type: pb1 atau ppn", field="tax_type")
    return {"settlement": "refund", **_amounts(amount, tax),
            "tax_type": tax_type, "outlet_id": outlet_id, "sales_date": sales_date,
            "counterparty": (payload.get("counterparty") or "").strip() or None,
            "payment_channel": (payload.get("payment_channel") or "").strip() or None, "ref": ref,
            **(await _refund_account(payload))}


_BUILDERS = {"ar_credit_note": _build_ar, "ap_debit_note": _build_ap, "sales_refund": _build_sales}


async def create_note(payload: dict, *, user: dict) -> dict:
    kind = payload.get("kind")
    if kind not in KINDS:
        raise ValidationError(f"kind: {', '.join(KINDS)}", field="kind")
    reason = (payload.get("reason") or "").strip()
    if not reason:
        raise ValidationError("Alasan wajib diisi", field="reason")
    from services._journal._common import normalize_entry_date
    date = normalize_entry_date(payload.get("date") or today_str())
    body = await _BUILDERS[kind](payload)
    doc = {
        "id": str(uuid.uuid4()), "doc_no": None, "kind": kind, "date": date,
        "reason": reason[:300], "lines": [], **body,
        "attachment_ids": [a for a in (payload.get("attachment_ids") or []) if isinstance(a, str)][:10],
        "status": "draft", "required_perms": [await cb.required_perm(body["total"])],
        "created_by": user["id"], "created_by_name": user.get("full_name") or user.get("name") or user.get("email"),
        "created_at": _now(), "updated_at": _now(), "deleted_at": None, **mark("credit_notes"),
    }
    db = get_db()
    if payload.get("post_now"):   # sebelum insert: tanpa hak / SoD → tidak meninggalkan draft yatim
        await cb._assert_can_approve(user, doc["total"])
        await cb._sod("credit_note", doc, user, action="post_now")
        await cb.require_funds(refund_out(doc), doc["total"], user=user, reason=payload.get("low_funds_reason"))
    doc["doc_no"] = await next_doc_no(KINDS[kind]["series"])      # paling akhir: yang ditahan di atas tidak memakan nomor
    await db.credit_notes.insert_one(doc)
    await audit_log(user_id=user["id"], entity_type="credit_note", entity_id=doc["id"], action="create",
                    after={"doc_no": doc["doc_no"], "kind": kind, "total": doc["total"]})
    if payload.get("post_now"):
        out = await _post(doc["id"], user=user, from_status="draft", low_funds_reason=payload.get("low_funds_reason"))
        await cb._sod_log("credit_note", doc, user, action="post_now")
        return out
    if payload.get("submit", True):
        await claim_transition("credit_notes", doc["id"], "draft", "submitted", set_fields={"submitted_at": _now()})
    return serialize(await db.credit_notes.find_one({"id": doc["id"]}, {"_id": 0}))


async def _get(nid: str) -> dict:
    d = await get_db().credit_notes.find_one({"id": nid, "deleted_at": None})
    if not d:
        raise NotFoundError("Nota")
    return d


# ---------------- posting ----------------

_AR_OPEN = ("sent", "partial", "overdue", "paid", "credited")


async def _refresh_ar_status(db, inv_id: str, *, now: str) -> None:
    """Status invoice AR dari `outstanding`/`paid_amount` TERKINI dengan update bersyarat (P1-7 / L-32) — dulu
    `$set {"outstanding": <snapshot>, "status": ...}` hanya berfilter `id` menimpa receipt yang berjalan bersamaan.
    Aturan: lunas → paid (ada pembayaran) / credited; sisa → partial (ada pembayaran) / overdue (lewat jatuh tempo) / sent."""
    base = {"id": inv_id, "deleted_at": None}
    paid = {"paid_amount_sen": {"$gt": 0}}
    unpaid = {"paid_amount_sen": {"$not": {"$gt": 0}}}
    others = lambda st: {"$in": [x for x in _AR_OPEN if x != st]}  # noqa: E731
    await db.ar_invoices.update_one({**base, **paid, "status": others("paid"), "outstanding_sen": {"$lte": 0}},
                                    {"$set": {"status": "paid", "updated_at": now}})
    await db.ar_invoices.update_one({**base, **unpaid, "status": others("credited"), "outstanding_sen": {"$lte": 0}},
                                    {"$set": {"status": "credited", "updated_at": now}})
    await db.ar_invoices.update_one({**base, **paid, "status": others("partial"), "outstanding_sen": {"$gt": 0}},
                                    {"$set": {"status": "partial", "updated_at": now}})
    today = today_str()
    await db.ar_invoices.update_one({**base, **unpaid, "status": others("overdue"), "outstanding_sen": {"$gt": 0},
                                     "due_date": {"$lt": today}}, {"$set": {"status": "overdue", "updated_at": now}})
    await db.ar_invoices.update_one({**base, **unpaid, "status": others("sent"), "outstanding_sen": {"$gt": 0},
                                     "$or": [{"due_date": None}, {"due_date": {"$gte": today}}]},
                                    {"$set": {"status": "sent", "updated_at": now}})


async def _claim(n: dict, sign: int) -> None:
    """Terapkan (sign=+1) atau kembalikan (sign=-1) dampak nota ke saldo invoice/hutang secara atomik."""
    db = get_db()
    amt = read_cents(n, "total") * sign
    now = _now()

    if n["kind"] == "ar_credit_note":
        if n["settlement"] == "offset":   # sisa tagihan cukup (sen, tanpa toleransi) diperiksa di filter yang sama
            cond = {"outstanding_sen": {"$gte": amt}} if sign > 0 else {}
            inv = await db.ar_invoices.find_one_and_update(
                {"id": n["ref"]["id"], "deleted_at": None, **cond, **sen_ready("outstanding"),
                 **sen_ready("credited_amount"), **sen_ready("credited_offset")},
                [*inc_pipeline("outstanding", -amt), *inc_pipeline("credited_amount", amt),
                 *inc_pipeline("credited_offset", amt), {"$set": {"updated_at": now}}],
                return_document=ReturnDocument.AFTER)
            if not inv:
                raise ConflictError("Sisa tagihan invoice berubah — muat ulang lalu cek nominal credit note")
            await _refresh_ar_status(db, inv["id"], now=now)
        else:
            res = await db.ar_invoices.update_one(
                {"id": n["ref"]["id"], **sen_ready("credited_amount"), **sen_ready("refunded_amount")},
                [*inc_pipeline("credited_amount", amt), *inc_pipeline("refunded_amount", amt),
                 {"$set": {"updated_at": now}}])
            if not res.matched_count:
                raise ConflictError("Invoice sumber tidak ditemukan / belum dimigrasi ke sen")
    elif n["kind"] == "ap_debit_note":
        if n["settlement"] == "offset":
            cond = {"balance_sen": {"$gte": amt}} if sign > 0 else {}
            ap = await db.ap_ledgers.find_one_and_update(
                {"id": n["ref"]["id"], "deleted_at": None, **cond, **sen_ready("balance"),
                 **sen_ready("debit_note_amount")},
                [*inc_pipeline("balance", -amt), *inc_pipeline("debit_note_amount", amt),
                 {"$set": {"updated_at": now}}], return_document=ReturnDocument.AFTER)
            if not ap:
                raise ConflictError("Saldo hutang berubah (ada pembayaran) — muat ulang lalu cek nominal debit note")
            from services._finance.ap_settlement import refresh_ap_status
            await refresh_ap_status(db, ap["id"], now=now)
        else:
            res = await db.ap_ledgers.update_one(
                {"id": n["ref"]["id"], **sen_ready("refunded_amount")},
                [*inc_pipeline("refunded_amount", amt), {"$set": {"updated_at": now}}])
            if not res.matched_count:
                raise ConflictError("Hutang sumber tidak ditemukan / belum dimigrasi ke sen")
        gr_id = n["ref"].get("gr_id")
        if gr_id and n["settlement"] == "offset":
            # Sisa hutang GR (pembayaran/payment run) = grand_total − paid_amount − credited_amount (GR = F4, rupiah)
            res = await db.goods_receipts.update_one({"id": gr_id}, {"$inc": {"credited_amount": cents_to_float(amt)}})
            if res.matched_count:
                from services._finance.ap_settlement import refresh_gr_payment_status
                await refresh_gr_payment_status(db, gr_id, now=now)


async def _journal_lines(n: dict) -> list[dict]:
    from services import gl_mapping
    tax_key = "output_vat" if n.get("tax_type") == "ppn" else "pb1_payable"
    memo = f"{n['doc_no']} {n.get('counterparty') or ''}".strip()
    outlet = n.get("outlet_id")
    total, tax, net = read_cents(n, "total"), read_cents(n, "tax_amount"), read_cents(n, "net_amount")
    dr = lambda v: {"dr_sen": v, "cr_sen": 0}  # noqa: E731 — baris jurnal dalam sen (F2)
    cr = lambda v: {"dr_sen": 0, "cr_sen": v}  # noqa: E731
    if n["kind"] in ("ar_credit_note", "sales_refund"):
        ret = await gl_mapping.resolve_or("sales_returns", "ar_revenue" if n["kind"] == "ar_credit_note" else "revenue_other")
        lines = [{"coa_id": ret, **dr(net), "memo": f"Retur/refund {memo}", "dim_outlet": outlet}]
        if tax:
            lines.append({"coa_id": await gl_mapping.resolve(tax_key), **dr(tax),
                          "memo": "PPN Keluaran" if tax_key == "output_vat" else "PB1/PBJT"})
        if n["settlement"] == "offset":
            from services._ar.journal import resolve_ar_accounts
            ar_id, _rev, _ppn = await resolve_ar_accounts()
            lines.append({"coa_id": ar_id, **cr(total), "memo": f"Credit note {n['ref'].get('doc_no')}"})
        else:
            lines.append({"coa_id": n["refund_gl_account_id"], **cr(total), "memo": f"Refund {memo}",
                          "dim_outlet": outlet})
        return lines
    # ap_debit_note
    if n["settlement"] == "offset":
        first = {"coa_id": await gl_mapping.resolve("accounts_payable"), **dr(total),
                 "memo": f"Debit note {n['ref'].get('doc_no')}", "dim_vendor": n.get("vendor_id")}
    else:
        first = {"coa_id": n["refund_gl_account_id"], **dr(total), "memo": f"Refund supplier {memo}"}
    cap = bool(n.get("input_vat_capitalized"))   # L-48: PPN GR non-PKP dikapitalisasi → kembali dari persediaan
    inv_cr = net + tax if cap else net
    lines = [first, {"coa_id": await gl_mapping.resolve("inventory", scope_outlet_id=outlet), **cr(inv_cr),
                     "memo": "Retur pembelian" if n.get("lines") else "Koreksi harga pembelian", "dim_outlet": outlet}]
    if tax and not cap:
        lines.append({"coa_id": await gl_mapping.resolve("input_vat"), **cr(tax), "memo": "PPN Masukan"})
    return lines


async def _stock_out(n: dict, *, user: dict) -> list[str]:
    """Retur ke vendor: stok keluar dinilai harga retur (= kredit persediaan di jurnal DN), qty dikonversi ke satuan dasar
    item — lewat satu pintu valuasi persediaan (L-15/L-16, services/_inventory/valuation.py)."""
    if n["kind"] != "ap_debit_note" or not n.get("lines"):
        return []
    from services._inventory import movement_types as MT
    from services._inventory.units import load_items, to_base
    from services._inventory.valuation import record_movements
    from services.inventory_service import _assert_can_decrement
    db = get_db()
    items = await load_items(ln["item_id"] for ln in n["lines"])
    await _assert_can_decrement(db, n["outlet_id"], [
        (ln["item_id"], ln["item_name"], to_base(items.get(ln["item_id"]), float(ln["qty"]), ln.get("unit"))[0])
        for ln in n["lines"]])
    cap = bool(n.get("input_vat_capitalized"))
    movs = await record_movements([
        {"item_id": ln["item_id"], "item_name": ln["item_name"], "outlet_id": n["outlet_id"], "movement_date": n["date"],
         "movement_type": MT.RETURN_TO_VENDOR, "qty": -float(ln["qty"]), "unit": ln.get("unit"),
         "total_cost": -cents_to_float(read_cents(ln, "net") + (read_cents(ln, "tax") if cap else 0)),
         "ref_type": "debit_note", "ref_id": n["id"],
         "created_by": user["id"], **{k: ln[k] for k in ("batch_no", "expiry_date") if ln.get(k)}}
        for ln in n["lines"]])
    return [m["id"] for m in movs]


def refund_out(n: dict) -> Optional[str]:
    """Rekening yang MENGELUARKAN uang refund (None = potong saldo, atau refund dari supplier = uang masuk). M-019"""
    return n.get("refund_account_id") if n["kind"] != "ap_debit_note" and n.get("settlement") == "refund" else None


async def _post(nid: str, *, user: dict, from_status, note: Optional[str] = None,
                low_funds_reason: Optional[str] = None) -> dict:
    """Jaga saldo rekening refund (M-019), lalu posting."""
    n = await _get(nid)
    if n["kind"] == "sales_refund" and n.get("ref"):     # penjualannya dibuka kembali tepat saat notanya dibuat
        from services import outlet_reads
        _assert_sale_final(await outlet_reads.get_sales(sales_id=n["ref"]["id"]) or {})
    async with cb.funds_guard(refund_out(n), n["total"], user=user, entity=("credit_note", nid),
                              reason=low_funds_reason) as low:
        return await _post_claimed(nid, user=user, from_status=from_status, note=note, extra=cb.low_funds_fields(n, low))


async def _post_claimed(nid: str, *, user: dict, from_status, note: Optional[str], extra: dict) -> dict:
    """Klaim `from_status` → `posting` lalu efek (saldo sumber, stok retur, jurnal) → `posted`.

    Hanya pemenang klaim yang menyentuh saldo/stok/jurnal (L-05). Efek gagal → saldo & stok dikembalikan dan status
    kembali ke asal (oleh `claimed`)."""
    from services._journal._common import _post_journal
    db = get_db()
    done: dict = {}
    async with claimed("credit_notes", nid, from_status, "posting", "posted", done_fields=done,
                       message="Nota sedang/sudah diproses pengguna lain — muat ulang halaman") as n:
        if n["kind"] == "ar_credit_note":   # M-475: nota lama bisa membawa id toko yang tidak ada → Pusat
            from services.master_refs import known_id
            done["outlet_id"] = n["outlet_id"] = await known_id("outlets", n.get("outlet_id"))
        lines = await _journal_lines(n)    # akun belum dipetakan → gagal sebelum saldo disentuh
        await _claim(n, +1)
        mov_ids: list[str] = []
        try:
            mov_ids = await _stock_out(n, user=user)
            je = await _post_journal(entry_date=n["date"],
                                     description=f"{KINDS[n['kind']]['label']} {n['doc_no']} — {n['reason'][:80]}",
                                     source_type=_SOURCE, source_id=n["id"], lines=lines, user_id=user["id"],
                                     dim_outlet=n.get("outlet_id"))
        except BaseException:
            await _claim(n, -1)
            if mov_ids:
                from services._inventory.valuation import reverse_movements
                await reverse_movements(ids=mov_ids, hard=True)
            raise
        done.update({"journal_entry_id": je.get("id"), "journal_doc_no": je.get("doc_no"), "movement_ids": mov_ids,
                     "approved_by": user["id"], "approved_at": _now(), **({"approval_note": note} if note else {}),
                     **extra})
    await audit_log(user_id=user["id"], entity_type="credit_note", entity_id=nid, action="post",
                    after={"journal": done.get("journal_doc_no")})
    return serialize(await db.credit_notes.find_one({"id": nid}, {"_id": 0}))


async def submit_note(nid: str, *, user: dict) -> dict:
    n = await _get(nid)
    if n["status"] != "draft":
        raise ConflictError(moved_on("Nota ini", n["status"], "tidak bisa diajukan lagi"))
    await claim_transition("credit_notes", nid, "draft", "submitted", set_fields={"submitted_at": _now()})
    return serialize(await get_db().credit_notes.find_one({"id": nid}, {"_id": 0}))


async def approve_note(nid: str, *, user: dict, note: Optional[str] = None,
                       low_funds_reason: Optional[str] = None) -> dict:
    n = await _get(nid)
    if n["status"] not in ("submitted", "draft"):
        raise ConflictError(moved_on("Nota ini", n["status"], "tidak bisa disetujui"))
    await cb._assert_can_approve(user, n["total"])
    override = await cb._sod("credit_note", n, user)   # P2-5: pembuat ≠ penyetuju
    out = await _post(nid, user=user, from_status=("submitted", "draft"), note=note, low_funds_reason=low_funds_reason)
    if override:
        await cb._sod_log("credit_note", n, user, action="approve")
    return out


async def reject_note(nid: str, *, user: dict, reason: Optional[str]) -> dict:
    n = await _get(nid)
    if n["status"] != "submitted":
        raise ConflictError(moved_on("Nota ini", n["status"], "tidak bisa ditolak"))
    if not (reason or "").strip():
        raise ValidationError("Alasan penolakan wajib diisi", field="reason")
    await cb._assert_can_approve(user, n["total"])
    await claim_transition("credit_notes", nid, "submitted", "rejected",
                           set_fields={"rejected_by": user["id"], "rejection_reason": reason.strip()})
    return serialize(await get_db().credit_notes.find_one({"id": nid}, {"_id": 0}))


async def void_note(nid: str, *, user: dict, reason: Optional[str]) -> dict:
    db = get_db()
    n = await _get(nid)
    if n["status"] in ("void", "rejected"):
        raise ConflictError(moved_on("Nota ini", n["status"], "tidak bisa dibatalkan"))
    if not (reason or "").strip():
        raise ValidationError("Alasan pembatalan wajib diisi", field="reason")
    base = {"void_reason": reason.strip(), "voided_by": user["id"]}
    if n["status"] in ("posted", "posting", "voiding"):
        await cb._assert_can_approve(user, n["total"])
        done: dict = {**base}
        # Klaim posted → voiding: pembalik jurnal & pengembalian saldo/stok hanya sekali (L-05)
        async with claimed("credit_notes", nid, "posted", "voiding", "void", done_fields=done,
                           message="Nota sedang/sudah diproses pengguna lain — muat ulang halaman") as cur:
            rev_id = None
            from services._finance.journals import reverse_journal
            if cur.get("journal_entry_id"):
                rev = await reverse_journal(cur["journal_entry_id"], user=user, reason=f"Batal {cur['doc_no']}: {reason}",
                                            allow_sources=(_SOURCE,))
                rev_id = rev.get("id")
            await _claim(cur, -1)
            if cur.get("movement_ids"):
                from services._inventory.valuation import reverse_movements
                await reverse_movements(ids=cur["movement_ids"])
            done["reversal_je_id"] = rev_id
    else:
        if n["created_by"] != user["id"]:
            await cb._assert_can_approve(user, n["total"])
        await claim_transition("credit_notes", nid, ("draft", "submitted"), "void",
                               set_fields={**base, "reversal_je_id": None},
                               message="Nota sedang/sudah diproses pengguna lain — muat ulang halaman")
    return serialize(await db.credit_notes.find_one({"id": nid}, {"_id": 0}))


# ---------------- baca ----------------

async def list_notes(*, kind: Optional[str] = None, status: Optional[str] = None, period: Optional[str] = None,
                     ref_id: Optional[str] = None, outlet_ids: Optional[list[str]] = None, limit: int = 300) -> list[dict]:
    q: dict = {"deleted_at": None}
    if kind:
        q["kind"] = {"$in": kind.split(",")}
    if status:
        q["status"] = {"$in": status.split(",")}
    if period:
        q["date"] = prefix_match(period[:7])  # S-22
    if ref_id:
        q["ref.id"] = ref_id
    if outlet_ids is not None:
        q["outlet_id"] = {"$in": outlet_ids}
    rows = await get_db().credit_notes.find(q, {"_id": 0}).sort([("date", -1), ("doc_no", -1)]).to_list(limit)
    return [serialize(r) for r in rows]


async def get_note(nid: str) -> dict:
    return serialize(await _get(nid))


async def sources(kind: str, *, search: Optional[str] = None, outlet_id: Optional[str] = None) -> list[dict]:
    """Dokumen sumber yang masih bisa dibuatkan nota (pemilih di form)."""
    db = get_db()
    s = (search or "").strip().lower()
    out: list[dict] = []
    if kind == "ar_credit_note":
        async for inv in db.ar_invoices.find({"deleted_at": None, "status": {"$in": list(_AR_OK)}}, {"_id": 0}) \
                .sort("invoice_date", -1).limit(300):
            if s and s not in f"{inv.get('invoice_no')} {inv.get('customer_name')}".lower():
                continue
            credited = await _sum_open({"kind": "ar_credit_note", "ref.id": inv["id"]})
            room_sen = read_cents(inv, "total_amount") - credited
            room = cents_to_float(room_sen)
            if room_sen > 0:
                out.append({"id": inv["id"], "doc_no": inv.get("invoice_no"), "party": inv.get("customer_name"),
                            "date": inv.get("invoice_date"), "total": inv.get("total_amount"),
                            "outstanding": inv.get("outstanding"), "paid": inv.get("paid_amount") or 0,
                            "creditable": room, "status": inv.get("status")})
    elif kind == "ap_debit_note":
        vendors = {v["id"]: v.get("name") async for v in db.vendors.find({}, {"_id": 0, "id": 1, "name": 1})}
        async for ap in db.ap_ledgers.find({"deleted_at": None}, {"_id": 0}).sort("invoice_date", -1).limit(300):
            gr = await db.goods_receipts.find_one({"id": ap.get("gr_id")}, {"_id": 0}) if ap.get("gr_id") else None
            label = f"{(gr or {}).get('doc_no') or ''} {ap.get('invoice_no') or ''} {vendors.get(ap.get('vendor_id')) or ''}"
            if s and s not in label.lower():
                continue
            noted = await _sum_open({"kind": "ap_debit_note", "ref.id": ap["id"]})
            room_sen = read_cents(ap, "amount") - noted
            room = cents_to_float(room_sen)
            if room_sen <= 0:
                continue
            returned = await _returned_qty(gr["id"]) if gr else {}
            lines = [{"line_index": i, "item_name": gl.get("item_name"), "unit": gl.get("unit"),
                      "qty_received": gl.get("qty_received"),
                      "returnable": round(float(gl.get("qty_received") or 0) - returned.get(i, 0.0), 4),
                      "unit_cost": gl.get("unit_cost"), "tax_rate": gl.get("tax_rate") or 0}
                     for i, gl in enumerate((gr or {}).get("lines") or []) if float(gl.get("qty_received") or 0) > 0]
            out.append({"id": ap["id"], "doc_no": (gr or {}).get("doc_no") or ap.get("invoice_no"),
                        "invoice_no": ap.get("invoice_no"), "party": vendors.get(ap.get("vendor_id")),
                        "date": ap.get("invoice_date"), "total": ap.get("amount"), "outstanding": ap.get("balance"),
                        "creditable": room, "status": ap.get("status"), "outlet_id": ap.get("outlet_id"),
                        "lines": lines})
    elif kind == "sales_refund":
        from services import outlet_reads
        outlets = {o["id"]: o.get("name") async for o in db.outlets.find({}, {"_id": 0, "id": 1, "name": 1})}
        for ds in await outlet_reads.find_reopened_sales(outlet=outlet_id or None):   # R22: disebut, belum bisa dipilih
            out.append({"id": ds["id"], "doc_no": f"{ds['outlet_name']} {ds['sales_date']}", "party": ds["outlet_name"],
                        "date": ds["sales_date"], "outlet_id": ds["outlet_id"], "creditable": 0,
                        "blocked": "sedang dibuka kembali, tunggu disahkan lagi"})
        for ds in await outlet_reads.find_sales(status=outlet_reads.SALES_VALIDATED, outlet=outlet_id or None,
                                                projection={"_id": 0}, sort=[("sales_date", -1)], limit=120):
            done = await _sum_open({"kind": "sales_refund", "ref.id": ds["id"]})
            out.append({"id": ds["id"], "doc_no": f"{outlets.get(ds['outlet_id']) or ''} {ds.get('sales_date')}".strip(),
                        "party": outlets.get(ds["outlet_id"]), "date": ds.get("sales_date"),
                        "outlet_id": ds["outlet_id"], "total": ds.get("grand_total"), "tax_type": ds.get("tax_type"),
                        "creditable": cents_to_float((legacy_to_cents(ds.get("grand_total")) or 0) - done)})
    else:
        raise ValidationError(f"kind: {', '.join(KINDS)}", field="kind")
    return out[:150]
