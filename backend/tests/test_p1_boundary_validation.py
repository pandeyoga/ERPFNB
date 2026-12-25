"""P1-10 — validasi di batas route uang (audit data 2026-12-12: L-36, L-37, L-38, L-39, S-21, S-22 sisa).

Dulu 25 route uang menerima `payload: dict` mentah: qty 0/negatif/1e12 (L-39), nominal teks/NaN/Infinity (L-38),
tanggal "2026-13-45"/"1-1-2026" (L-37) dan field tak dikenal (S-21) lolos ke service/`$set`; nomor invoice AR dari klien
boleh kembar (L-36). Kini body dimodelkan di `models/money_in.py` → 422 berformat amplop standar (`field` + pesan
Bahasa Indonesia, `core.exceptions.pydantic_errors`); body sah dari halaman frontend tetap lolos.

Tanpa jaringan (mongomock + aplikasi FastAPI in-process).
"""
import json
import secrets
from datetime import datetime, timezone

import pytest

from core import db as core_db
from tests.ar_draft import seen
from tests.inprocess_api import client, fresh_db, make_user, run
from tests.kasbon import no_advance_cap

# ───────────────────────────── body sah per route (bentuk payload frontend) ─────────────────────────────

AR_LINE = {"description": "Katering rapat", "qty": 2, "unit_price": 150_000, "discount": 0, "include_ppn": False,
           "ppn_rate": 0.11}
VALID = {
    # ARInvoiceDialogs (buat / edit / catat pembayaran / hapus buku)
    "ar_invoice": ("POST", "/api/ar/invoices", {
        "customer_id": "", "customer_name": "PT Katering Jaya", "customer_npwp": "", "customer_address": "",
        "channel": "b2b", "invoice_date": "2026-12-05", "credit_terms_days": 30, "notes": "", "outlet_id": "",
        "auto_post": False, "lines": [AR_LINE]}),
    "ar_invoice_update": ("PUT", "/api/ar/invoices/{inv}", {
        "customer_name": "PT Katering Jaya", "customer_npwp": "", "customer_address": "", "channel": "b2b",
        "invoice_date": "2026-12-05", "due_date": "2027-01-04", "notes": "edit", "outlet_id": "", "lines": [AR_LINE]}),
    "ar_receipt": ("POST", "/api/ar/invoices/{inv}/receipt", {
        "receipt_date": "2026-12-06", "amount": 100_000, "payment_method": "bank_transfer", "reference": "",
        "notes": ""}),
    "ar_write_off": ("POST", "/api/ar/invoices/{inv}/write-off", {"reason": "Pelanggan pailit"}),
    # CreditNotes.jsx
    "credit_note": ("POST", "/api/finance/credit-notes", {
        "kind": "ar_credit_note", "reason": "Salah harga", "date": "2026-12-06", "settlement": "offset",
        "post_now": False, "refund_account_id": "", "invoice_id": "{inv}", "amount": 10_000}),
    # GRForm
    "gr": ("POST", "/api/procurement/grs", {
        "po_id": "{po}", "vendor_id": "v-1", "outlet_id": "o-1", "receive_date": "2026-12-05", "invoice_no": "SJ-77",
        "invoice_date": None, "tax_rate": 0.11, "payment_terms_days": 30, "notes": "",
        "lines": [{"po_line_index": 0, "item_id": "i-1", "item_name": "Tepung Terigu", "qty_ordered": 10,
                   "qty_received": 10, "unit": "kg", "unit_cost": 12_000, "condition_note": "", "qty_rejected": 0,
                   "reject_reason": None, "photo_id": None}]}),
    # PaymentForm / PaymentDetail / PaymentRunList
    "payment": ("POST", "/api/finance/payments", {
        "payee_type": "vendor", "payee_id": "v-1", "payee_text": "", "amount": 250_000, "description": "Bayar sayur",
        "gl_debit_id": "{coa:5101}", "bank_account_id": "{bank}", "invoice_no": "", "invoice_date": "", "gr_id": "",
        "ap_ledger_id": "", "request_date": "2026-12-05", "notes": ""}),
    "payment_update": ("PATCH", "/api/finance/payments/{pay}", {"amount": 260_000, "notes": "revisi"}),
    "payment_mark_paid": ("POST", "/api/finance/payments/{pay}/mark-paid", {
        "payment_date": "2026-12-07", "payment_ref": "TRX-1", "bank_account_id": ""}),
    "payment_run": ("POST", "/api/finance/payment-runs", {
        "payment_date": "2026-12-08", "bank_account_id": "{bank}", "notes": "", "pay_ids": ["{pay}"]}),
    "payment_run_update": ("PATCH", "/api/finance/payment-runs/{run}", {"notes": "revisi"}),
    # ManualJournalForm
    "journal": ("POST", "/api/finance/journals/manual", {
        "entry_date": "2026-12-05", "description": "Koreksi", "auto_reverse": False,
        "lines": [{"coa_id": "{coa:5101}", "dr": 50_000, "cr": 0, "memo": "", "dim_outlet": "", "dim_brand": ""},
                  {"coa_id": "{coa:1101}", "dr": 0, "cr": 50_000, "memo": "", "dim_outlet": "", "dim_brand": ""}]}),
    # CashVouchers / FundTransfers / UpdateBalanceModal
    "cash_voucher": ("POST", "/api/finance/cash-bank/vouchers", {
        "direction": "out", "account_id": "{kas}", "date": "2026-12-05", "counterparty": "Toko Plastik",
        "description": "Beli plastik", "source": None, "post_now": False,
        "lines": [{"coa_id": "{coa:5101}", "amount": 15_000, "memo": None}]}),
    "fund_transfer": ("POST", "/api/finance/cash-bank/transfers", {
        "from_account_id": "{bank}", "to_account_id": "{kas}", "amount": 500_000, "fee": 0, "date": "2026-12-05",
        "description": "Isi kas", "reference": "", "post_now": False}),
    "cash_balance": ("POST", "/api/finance/cash/accounts/{kas}/balance", {
        "balance": 1_250_000, "source": "manual", "notes": ""}),
    # PettyCashList / UrgentPurchaseList
    "petty_cash": ("POST", "/api/outlet/petty-cash", {
        "outlet_id": "o-1", "txn_date": "2026-12-02", "type": "replenish", "amount": 70_000, "description": "Isi kas",
        "item_text": "", "item_id": None, "vendor_text": "", "vendor_id": None, "gl_account_id": None,
        "receipt_url": None, "notes": ""}),
    "urgent": ("POST", "/api/outlet/urgent-purchases", {
        "outlet_id": "o-1", "purchase_date": "2026-12-02", "vendor_id": None, "vendor_text": "Pasar",
        "items": [{"name": "Es batu", "qty": 2, "unit": "kg", "cost": 15_000, "total": 30_000}],
        "payment_method_id": None, "paid_by": None, "receipt_url": None, "notes": "",
        "forecast_guard_reason": None, "suggested_gl_id": None, "suggested_gl_code": None,
        "suggested_cost_center_outlet_id": None}),
    # AdvancesList / MyRequests / VoucherList
    "hr_advance": ("POST", "/api/hr/advances", {
        "employee_id": "e-1", "outlet_id": "o-1", "principal": 600_000, "terms_months": 3,
        "advance_date": "2026-12-05", "payment_method_id": "", "reason": "Biaya sekolah"}),
    "me_advance": ("POST", "/api/me/advances", {"principal": 300_000, "terms_months": 2, "reason": "Biaya berobat"}),
    "me_reimburse": ("POST", "/api/me/reimbursements", {
        "date": "2026-12-01", "category": "transport", "amount": 50_000, "description": "Parkir rapat",
        "attachment_ids": []}),
    "voucher_issue": ("POST", "/api/hr/vouchers/issue", {
        "qty": 2, "value": 50_000, "purpose": "marketing", "prefix": "PROMO", "expire_date": "2027-06-30",
        "outlet_id": "", "post_journal": False, "notes": ""}),
    "voucher_redeem": ("POST", "/api/hr/vouchers/{voucher}/redeem", {"amount": 50_000, "outlet_id": "o-1",
                                                                      "ref": "BILL-9"}),
    # StockTransfers / TransferDetail
    "transfer": ("POST", "/api/inventory/transfers", {
        "from_outlet_id": "o-1", "to_outlet_id": "o-2", "transfer_date": "2026-12-05", "notes": "",
        "lines": [{"item_id": "i-1", "item_name": "Tepung Terigu", "qty": 2, "unit": "kg"}]}),
    "transfer_receive": ("POST", "/api/inventory/transfers/{trf}/receive", {
        "lines": [{"line_index": 0, "qty_received": 2}]}),
    # DepositPanel
    "deposit": ("PATCH", "/api/reservations/{rsv}/deposit", {
        "deposit_status": "pending", "deposit_amount": 200_000, "dp_payment_method": "", "dp_reference": "",
        "dp_deadline": ""}),
}

assert len(VALID) == 25      # = jumlah route bermodel (lihat test_semua_route_uang_bermodel)


def _with(key: str, **patch) -> dict:
    return {**VALID[key][2], **patch}


def _line(key: str, list_key: str = "lines", **patch) -> dict:
    body = VALID[key][2]
    return {**body, list_key: [{**body[list_key][0], **patch}, *body[list_key][1:]]}


NAN, INF = float("nan"), float("inf")

# (route, body buruk, field galat yang diharapkan, id kasus)
BAD = [
    # L-39: qty 0 / negatif / raksasa
    ("ar_invoice", _line("ar_invoice", qty=0), "lines.0.qty", "ar-qty-nol"),
    ("ar_invoice", _line("ar_invoice", qty=-3), "lines.0.qty", "ar-qty-negatif"),
    ("ar_invoice", _line("ar_invoice", qty=1e12), "lines.0.qty", "ar-qty-1e12"),
    ("ar_invoice_update", _line("ar_invoice_update", qty=-1), "lines.0.qty", "ar-edit-qty-negatif"),
    ("credit_note", _with("credit_note", kind="ap_debit_note", lines=[{"line_index": 0, "qty": 0}]), "lines.0.qty",
     "debit-note-qty-nol"),
    ("gr", _line("gr", qty_received=0, qty_rejected=0), "lines", "gr-qty-nol"),
    ("gr", _line("gr", qty_received=-5), "lines.0.qty_received", "gr-qty-negatif"),
    ("urgent", _line("urgent", "items", qty=0), "items.0.qty", "urgent-qty-nol"),
    ("urgent", _line("urgent", "items", total=-30_000), "items.0.total", "urgent-total-negatif"),
    ("transfer", _line("transfer", qty=-2), "lines.0.qty", "transfer-qty-negatif"),
    ("transfer_receive", {"lines": [{"line_index": 0, "qty_received": -1}]}, "lines.0.qty_received",
     "terima-transfer-negatif"),
    ("voucher_issue", _with("voucher_issue", qty=0), "qty", "voucher-qty-nol"),
    # L-38: nominal teks / NaN / Infinity / negatif / boolean
    ("ar_invoice", _line("ar_invoice", unit_price="150000"), "lines.0.unit_price", "ar-harga-teks"),
    ("ar_receipt", _with("ar_receipt", amount="100000"), "amount", "receipt-teks"),
    ("ar_receipt", _with("ar_receipt", amount=NAN), "amount", "receipt-nan"),
    ("ar_receipt", _with("ar_receipt", amount=0), "amount", "receipt-nol"),
    ("credit_note", _with("credit_note", amount=INF), "amount", "credit-note-inf"),
    ("payment", _with("payment", amount="250.000"), "amount", "payment-teks"),
    ("payment", _with("payment", wh_type="pph23", wh_rate=150), "wh_rate", "payment-tarif-pph-150"),
    ("payment_update", {"amount": -1}, "amount", "payment-edit-negatif"),
    ("journal", _line("journal", dr="50000"), "lines.0.dr", "jurnal-debit-teks"),
    ("journal", _line("journal", dr=NAN), "lines.0.dr", "jurnal-debit-nan"),
    ("journal", _line("journal", cr=50_000), "lines.0", "jurnal-debit-dan-kredit"),
    ("cash_voucher", _line("cash_voucher", amount=0), "lines.0.amount", "voucher-kas-nol"),
    ("fund_transfer", _with("fund_transfer", amount=True), "amount", "transfer-dana-boolean"),
    ("fund_transfer", _with("fund_transfer", fee=-5_000), "fee", "transfer-dana-biaya-negatif"),
    ("cash_balance", _with("cash_balance", balance="1jt"), "balance", "saldo-kas-teks"),
    ("petty_cash", _with("petty_cash", amount=INF), "amount", "kas-kecil-inf"),
    ("petty_cash", _with("petty_cash", amount=-70_000), "amount", "kas-kecil-negatif"),
    ("hr_advance", _with("hr_advance", principal="600000"), "principal", "kasbon-teks"),
    ("hr_advance", _with("hr_advance", terms_months=0), "terms_months", "kasbon-tenor-nol"),
    ("me_advance", _with("me_advance", principal="300000"), "principal", "kasbon-saya-teks"),
    ("me_reimburse", _with("me_reimburse", amount=NAN), "amount", "reimburse-nan"),
    ("voucher_issue", _with("voucher_issue", value="50000"), "value", "voucher-nilai-teks"),
    ("voucher_redeem", {"amount": "50000"}, "amount", "redeem-teks"),
    ("deposit", _with("deposit", deposit_amount="200000"), "deposit_amount", "dp-teks"),
    # L-37: tanggal tidak valid / bukan ISO
    ("ar_invoice", _with("ar_invoice", invoice_date="2026-13-45"), "invoice_date", "ar-tanggal-tak-ada"),
    ("ar_invoice", _with("ar_invoice", invoice_date="1-1-2026"), "invoice_date", "ar-tanggal-bukan-iso"),
    ("ar_receipt", _with("ar_receipt", receipt_date="2026-02-30"), "receipt_date", "receipt-30-feb"),
    ("ar_write_off", _with("ar_write_off", write_off_date="31/12/2026"), "write_off_date", "write-off-tanggal"),
    ("credit_note", _with("credit_note", date="2026-12-5"), "date", "credit-note-tanggal"),
    ("gr", _with("gr", receive_date="kemarin"), "receive_date", "gr-tanggal"),
    ("payment", _with("payment", request_date="2026/12/05"), "request_date", "payment-tanggal"),
    ("payment_mark_paid", {"payment_date": "2026-12-32"}, "payment_date", "bayar-tanggal"),
    ("payment_run", _with("payment_run", payment_date=""), "payment_date", "payment-run-tanpa-tanggal"),
    ("journal", _with("journal", entry_date="1999-12-31"), "entry_date", "jurnal-tahun-di-luar-rentang"),
    ("cash_voucher", _with("cash_voucher", date="2026-12-05T25:00"), "date", "voucher-kas-tanggal"),
    ("petty_cash", _with("petty_cash", txn_date="2026-12-02 08:00"), "txn_date", "kas-kecil-tanggal"),
    ("urgent", _with("urgent", purchase_date=20261202), "purchase_date", "urgent-tanggal-angka"),
    ("me_reimburse", _with("me_reimburse", date="01-12-2026"), "date", "reimburse-tanggal"),
    ("voucher_issue", _with("voucher_issue", expire_date="2027-02-29"), "expire_date", "voucher-kedaluwarsa"),
    ("transfer", _with("transfer", transfer_date="2026-00-10"), "transfer_date", "transfer-tanggal"),
    ("deposit", _with("deposit", dp_deadline="besok"), "dp_deadline", "dp-tenggat"),
    # enum dari kosakata yang ada
    ("ar_receipt", _with("ar_receipt", payment_method="bitcoin"), "payment_method", "receipt-metode"),
    ("credit_note", _with("credit_note", kind="hadiah"), "kind", "credit-note-jenis"),
    ("credit_note", _with("credit_note", settlement="tunai"), "settlement", "credit-note-penyelesaian"),
    ("payment", _with("payment", payee_type="teman"), "payee_type", "payment-penerima"),
    ("cash_voucher", _with("cash_voucher", direction="sideways"), "direction", "voucher-kas-arah"),
    ("petty_cash", _with("petty_cash", type="hadiah"), "type", "kas-kecil-jenis"),
    ("voucher_issue", _with("voucher_issue", purpose="arisan"), "purpose", "voucher-tujuan"),
    ("deposit", _with("deposit", deposit_status="lunas_sekali"), "deposit_status", "dp-status"),
    ("deposit", _with("deposit", dp_payment_method="bitcoin"), "dp_payment_method", "dp-metode"),
    # S-21: field tak dikenal (mass assignment) & S-22 sisa: objek operator di field id/teks
    ("ar_invoice", _with("ar_invoice", status="paid"), "status", "ar-status-dari-klien"),
    ("ar_invoice_update", _with("ar_invoice_update", paid_amount=999), "paid_amount", "ar-edit-paid-amount"),
    ("ar_receipt", _with("ar_receipt", posted=True), "posted", "receipt-field-asing"),
    ("credit_note", _with("credit_note", status="posted"), "status", "credit-note-status"),
    ("gr", _line("gr", unit_cost_override=1), "lines.0.unit_cost_override", "gr-baris-field-asing"),
    ("payment", _with("payment", status="paid"), "status", "payment-status"),
    ("payment_run", _with("payment_run", status="executed"), "status", "payment-run-status"),
    ("payment_run_update", {"status": "executed"}, "status", "payment-run-edit-status"),
    ("journal", _with("journal", status="posted"), "status", "jurnal-status"),
    ("cash_voucher", _with("cash_voucher", approved_by="u-1"), "approved_by", "voucher-kas-disetujui"),
    ("fund_transfer", _with("fund_transfer", status="posted"), "status", "transfer-dana-status"),
    ("petty_cash", _with("petty_cash", outlet_id={"$ne": None}), "outlet_id", "kas-kecil-operator-mongo"),
    ("urgent", _with("urgent", status="approved"), "status", "urgent-status"),
    ("hr_advance", _with("hr_advance", status="approved"), "status", "kasbon-status"),
    ("me_advance", _with("me_advance", employee_id="e-lain"), "employee_id", "kasbon-saya-karyawan-lain"),
    ("me_reimburse", _with("me_reimburse", status="approved"), "status", "reimburse-status"),
    ("voucher_redeem", {"amount": 1, "status": "active"}, "status", "redeem-status"),
    ("transfer", _with("transfer", status="received"), "status", "transfer-status"),
    ("deposit", _with("deposit", deposit_journal_id="je-1"), "deposit_journal_id", "dp-field-asing"),
    ("cash_balance", _with("cash_balance", account_id="lain"), "account_id", "saldo-kas-field-asing"),
    ("ar_write_off", {"reason": "x", "amount": 5}, "amount", "write-off-nominal-klien"),
    ("ar_write_off", {}, "reason", "write-off-tanpa-alasan"),
]

_ENGLISH = ("Input should", "Field required", "Extra inputs", "Value error", "String should", "List should")


def _path(key: str) -> str:
    return VALID[key][1].format(inv="inv-x", po="po-x", pay="pay-x", run="run-x", kas="kas-x", voucher="V-X",
                                trf="trf-x", rsv="rsv-x")


@pytest.fixture()
def hdr(monkeypatch):
    db = fresh_db(monkeypatch, "p1_boundary")
    return run(make_user(db, ["*"]))


@pytest.mark.parametrize("key,body,field", [pytest.param(k, b, f, id=i) for k, b, f, i in BAD])
def test_body_buruk_ditolak_422_dengan_field_dan_pesan_id(hdr, key, body, field):
    """L-37/L-38/L-39/S-21: body buruk → 422 amplop standar, `field` tepat, pesan Bahasa Indonesia; tidak ada tulisan."""
    method = VALID[key][0]

    async def go():
        async with client() as c:
            r = await c.request(method, _path(key), content=json.dumps(body),    # json.dumps: NaN/Infinity apa adanya
                                headers={**hdr, "Content-Type": "application/json"})
        return r

    r = run(go())
    assert r.status_code == 422, (r.status_code, r.text)
    j = r.json()
    assert j["success"] is False and j["data"] is None
    fields = [e["field"] for e in j["errors"]]
    assert field in fields, j["errors"]
    err = j["errors"][fields.index(field)]
    assert err["code"] == "VALIDATION_ERROR" and err["message"]
    assert not err["message"].startswith(_ENGLISH), err


def test_semua_route_uang_bermodel():
    """Daftar route uang yang body-nya bermodel (bukan `dict`) — route baru/ubah tipe terdeteksi di sini."""
    import server
    from fastapi.routing import APIRoute
    from pydantic import BaseModel

    def model_of(route):
        if route.body_field is None:
            return None
        t = route.body_field.field_info.annotation
        for cand in (t, *getattr(t, "__args__", ())):
            if isinstance(cand, type) and issubclass(cand, BaseModel):
                return cand
        return None

    routes = {(m, r.path): model_of(r) for r in server.app.routes if isinstance(r, APIRoute) for m in r.methods}
    for key, (method, path, body) in VALID.items():
        path = path.replace("{inv}", "{invoice_id}").replace("{pay}", "{pay_id}").replace("{run}", "{run_id}") \
            .replace("{kas}", "{account_id}").replace("{voucher}", "{code}").replace("{trf}", "{id_}") \
            .replace("{rsv}", "{reservation_id}")
        model = routes.get((method, path))
        assert model is not None, f"{key}: {method} {path} belum bermodel"
        assert model.model_config.get("extra") == "forbid", key


@pytest.mark.parametrize("key", sorted(VALID))
def test_body_frontend_lolos_model(key):
    """Payload halaman frontend (kosong "" / null untuk field opsional) tetap lolos model; `to_payload` membuang null."""
    import server
    from fastapi.routing import APIRoute
    method, path, body = VALID[key]
    body = json.loads(json.dumps(body).replace('"{inv}"', '"inv-1"').replace('"{po}"', '"po-1"')
                      .replace('"{coa:5101}"', '"c-1"').replace('"{coa:1101}"', '"c-2"').replace('"{pay}"', '"p-1"')
                      .replace('"{bank}"', '"b-1"').replace('"{kas}"', '"k-1"'))
    norm = {"{inv}": "{invoice_id}", "{pay}": "{pay_id}", "{run}": "{run_id}", "{kas}": "{account_id}",
            "{voucher}": "{code}", "{trf}": "{id_}", "{rsv}": "{reservation_id}"}
    for a, b in norm.items():
        path = path.replace(a, b)
    route = next(r for r in server.app.routes if isinstance(r, APIRoute) and r.path == path and method in r.methods)
    t = route.body_field.field_info.annotation
    model = next(c for c in (t, *getattr(t, "__args__", ())) if isinstance(c, type))
    payload = model.model_validate(body)
    out = payload.to_payload() if hasattr(payload, "to_payload") else payload.model_dump()
    assert None not in out.values()


# ───────────────────────────── alur sah lewat HTTP (data dibuat lewat fungsi produsen asli) ─────────────────────────────

def _user(code: str) -> dict:
    return {"id": f"u-{code}", "email": f"{code}@contoh.com", "full_name": f"Pengguna {code.upper()}",
            "outlet_ids": ["*"], "role_ids": ["r-uji"], "permissions": ["*"]}


A = _user("a")


async def _seed(db) -> dict:
    from seed import seed_production as sp
    from services import cash_bank_service as cb, gl_mapping, procurement_service as ps
    await sp.init_production(email="owner@contoh.com", password="Aa1#" + secrets.token_urlsafe(12))
    await gl_mapping.ensure_default_accounts()
    gl_mapping.invalidate_cache()
    await core_db.ensure_indexes()
    # P2-5 / L-42: `*` tidak mencakup pengecualian SoD — peran uji "semua izin" (satu orang buat & posting) memegangnya
    await db.roles.insert_one({"id": "r-uji", "code": "UJI_SEMUA", "permissions": ["*", "finance.sod.override"],
                               "deleted_at": None})
    await db.users.insert_one({**A, "status": "active", "is_active": True, "deleted_at": None})
    for oid, code in (("o-1", "T1"), ("o-2", "T2")):
        await db.outlets.insert_one({"id": oid, "code": code, "name": f"Toko {code}", "brand_id": "b-1",
                                     "active": True, "deleted_at": None})
    await db.vendors.insert_one({"id": "v-1", "code": "V1", "name": "PT Sayur Segar", "active": True,
                                 "deleted_at": None})
    await db.items.insert_one({"id": "i-1", "code": "TPG", "name": "Tepung Terigu", "unit_default": "kg",
                               "active": True, "deleted_at": None})
    await db.employees.insert_one({"id": "e-1", "code": "E1", "full_name": "Karyawan Satu", "outlet_id": "o-1",
                                   "email": A["email"], "status": "active", "deleted_at": None})
    coa = {c["code"]: c["id"] async for c in db.chart_of_accounts.find({"deleted_at": None}, {"code": 1, "id": 1})}
    kas = await cb.save_account({"code": "KAS-1", "name": "Kas", "type": "cash", "gl_account_id": coa["1101"]}, user=A)
    bank = await cb.save_account({"code": "BANK-1", "name": "Bank", "type": "bank", "account_number": "1234567890",
                                  "gl_account_id": coa["1102"]},
                                 user=A)
    po = await ps.create_po({"vendor_id": "v-1", "outlet_id": "o-1", "lines": [
        {"item_id": "i-1", "item_name": "Tepung Terigu", "unit": "kg", "qty": 10, "unit_cost": 12_000,
         "tax_rate": 0.11}]}, user=A)
    await ps.send_po(po["id"], user=A)
    return {"coa": coa, "kas": kas["id"], "bank": bank["id"], "po": po["id"]}


def _fill(body, ids: dict):
    s = json.dumps(body)
    for k, v in ids.items():
        if k != "_coa":
            s = s.replace("{%s}" % k, v)
    for code, cid in ids.get("_coa", {}).items():
        s = s.replace("{coa:%s}" % code, cid)
    return json.loads(s)


@pytest.fixture()
def seeded(monkeypatch):
    db = fresh_db(monkeypatch, "p1_boundary_flow")
    from services import gl_mapping
    gl_mapping.invalidate_cache()
    return db


def test_body_frontend_sah_berhasil_lewat_http(seeded):
    """Body sah berbentuk payload frontend → 200 di 19 route bermodel (AR buat/edit/receipt/write-off, credit note, GR,
    payment buat/edit, jurnal manual, voucher kas, transfer dana, kas kecil, urgent, kasbon HR & saya, reimburse, voucher
    terbit/redeem, transfer stok, saldo kas) — model tidak memblokir alur yang sudah berjalan. Route sisanya (payment
    run, mark-paid, terima transfer, DP) diuji lolos model di `test_body_frontend_lolos_model`."""
    from core.security import create_access_token
    db = seeded

    async def go():
        ids = await _seed(db)
        await no_advance_cap()
        hdr = {"Authorization": f"Bearer {create_access_token(A['id'], {'email': A['email']})}"}
        ctx = {"kas": ids["kas"], "bank": ids["bank"], "po": ids["po"], "_coa": ids["coa"]}
        out = {}

        async def call(key, **extra):
            method, path, body = VALID[key]
            c_ids = {k: v for k, v in {**ctx, **extra}.items() if k != "_coa"}
            r = await c.request(method, path.format(**{k: c_ids.get(k, "") for k in
                                                       ("inv", "po", "pay", "run", "kas", "voucher", "trf", "rsv")}),
                                json=_fill(body, {**ctx, **extra}), headers=hdr)
            out[key] = r.status_code
            assert r.status_code == 200, (key, r.status_code, r.text)
            return r.json()["data"]

        async with client() as c:
            inv = await call("ar_invoice")
            assert inv["invoice_no"].startswith("INV-2026-") and inv["lines"][0]["qty"] == 2
            ctx["inv"] = inv["id"]
            await call("ar_invoice_update")
            assert (await db.ar_invoices.find_one({"id": inv["id"]}))["notes"] == "edit"
            r = await c.post(f"/api/ar/invoices/{inv['id']}/send", headers=hdr, json=await seen(db, inv["id"]))   # draft → sent (berjurnal)
            assert r.status_code == 200, r.text
            await call("ar_receipt")
            await call("credit_note")
            await call("ar_write_off")
            await call("gr")
            pay = await call("payment")
            ctx["pay"] = pay["id"]
            await call("payment_update")
            assert (await db.payment_requests.find_one({"id": pay["id"]}))["amount"] == 260_000
            await call("journal")
            await call("cash_voucher")
            await call("fund_transfer")
            await call("petty_cash")
            await call("urgent")
            await call("hr_advance")
            vouchers = await call("voucher_issue")
            ctx["voucher"] = (vouchers.get("codes") or [v["code"] for v in vouchers.get("vouchers", [])])[0] \
                if isinstance(vouchers, dict) else vouchers[0]["code"]
            await call("voucher_redeem")
            await call("me_reimburse")
            await call("me_advance")
            trf = await call("transfer")
            assert trf["lines"][0]["qty"] == 2
            r = await c.post("/api/finance/cash/accounts", json={"name": "Kas Toko", "type": "petty_cash",
                                                                 "outlet_id": "o-1"}, headers=hdr)
            assert r.status_code == 200, r.text
            ctx["kas"] = r.json()["data"]["id"]                       # posisi kas (cash_accounts), bukan rekening K&B
            await call("cash_balance")
        return out

    out = run(go())
    assert set(out.values()) == {200}


def test_l36_nomor_invoice_ar_kembar_409_berkode(seeded):
    """L-36 / A1-23 (E-39): nomor invoice AR dari klien wajib unik setelah normalisasi (`INV/77` = `inv-77`) → 409
    `AR_INVOICE_NO_DUPLICATE`; index unik parsial `ar_invoice_no_norm_unique` terpasang."""
    from core.security import create_access_token
    db = seeded

    async def go():
        await _seed(db)
        hdr = {"Authorization": f"Bearer {create_access_token(A['id'], {'email': A['email']})}"}
        body = VALID["ar_invoice"][2]
        async with client() as c:
            r1 = await c.post("/api/ar/invoices", json={**body, "invoice_no": "INV/77"}, headers=hdr)
            r2 = await c.post("/api/ar/invoices", json={**body, "invoice_no": " inv-77 "}, headers=hdr)
            r3 = await c.post("/api/ar/invoices", json={**body, "invoice_no": "INV/78"}, headers=hdr)
        idx = await db.ar_invoices.index_information()
        return r1, r2, r3, idx

    r1, r2, r3, idx = run(go())
    assert r1.status_code == 200 and r1.json()["data"]["invoice_no"] == "INV/77"
    assert r2.status_code == 409 and r2.json()["errors"][0]["code"] == "AR_INVOICE_NO_DUPLICATE"
    assert r2.json()["errors"][0]["field"] == "invoice_no"
    assert r3.status_code == 200
    assert idx["ar_invoice_no_norm_unique"]["unique"] is True


def test_l36_nomor_otomatis_melompati_nomor_manual_yang_sudah_dipakai(seeded):
    """Nomor manual `INV-2026-00001` lalu nomor otomatis berikutnya tidak bentrok (dilompati, bukan 409)."""
    from services._ar import invoice as inv

    async def go():
        await _seed(seeded)
        manual = await inv.create_invoice({**VALID["ar_invoice"][2], "invoice_no": "INV-2026-00001"}, user_id=A["id"])
        auto = await inv.create_invoice(dict(VALID["ar_invoice"][2]), user_id=A["id"])
        return manual["invoice_no"], auto["invoice_no"]

    manual, auto = run(go())
    assert manual == "INV-2026-00001" and auto == "INV-2026-00002"


# ───────────────────────────── L-37: tahun nomor dokumen & tanggal default = WIB ─────────────────────────────

def test_l37_invoice_ar_lewat_http_pukul_0030_wib_1_jan(seeded, monkeypatch):
    """L-37 / E-38 (time_travel kasus 2): 31 Des 17:30Z = 1 Jan 00:30 WIB → tanggal 2027-01-01, nomor `INV-2027-00001`
    (body tanpa tanggal; model tidak mengisi tanggal UTC)."""
    from core.security import create_access_token
    from services._ar import invoice as inv

    class FakeDT(datetime):
        @classmethod
        def now(cls, tz=None):
            base = datetime(2026, 12, 31, 17, 30, tzinfo=timezone.utc)
            return base.astimezone(tz) if tz else base.replace(tzinfo=None)

    async def go():
        await _seed(seeded)
        monkeypatch.setattr(inv, "datetime", FakeDT)
        monkeypatch.setattr(inv, "_biz_today", lambda: "2027-01-01")
        hdr = {"Authorization": f"Bearer {create_access_token(A['id'], {'email': A['email']})}"}
        body = {k: v for k, v in VALID["ar_invoice"][2].items() if k != "invoice_date"}
        async with client() as c:
            r = await c.post("/api/ar/invoices", json=body, headers=hdr)
        return r

    r = run(go())
    assert r.status_code == 200, r.text
    d = r.json()["data"]
    assert d["invoice_no"] == "INV-2027-00001" and d["invoice_date"] == "2027-01-01"


def test_l37_nomor_rfq_tahun_wib(monkeypatch):
    """L-37: nomor RFQ dulu `date.today()` (jam server/UTC) → RFQ tahun lama pada 00:00–07:00 WIB 1 Januari."""
    import mongomock_motor
    from core import clock
    from services import rfq_service
    monkeypatch.setattr(core_db, "_db", mongomock_motor.AsyncMongoMockClient()["p1_rfq_wib"])
    monkeypatch.setattr(clock, "now_local",
                        lambda: datetime(2026, 12, 31, 17, 30, tzinfo=timezone.utc).astimezone(clock.TZ))
    assert run(rfq_service._next_rfq_no()) == "RFQ-27-0001"


def test_l37_nomor_seri_dokumen_tahun_wib(monkeypatch):
    """`utils.number_series.next_doc_no` (RB/OT/UP/LR/...) memakai tahun WIB."""
    import mongomock_motor
    from core import clock
    from utils import number_series
    monkeypatch.setattr(core_db, "_db", mongomock_motor.AsyncMongoMockClient()["p1_series_wib"])
    monkeypatch.setattr(number_series, "now_local",
                        lambda: datetime(2026, 12, 31, 17, 30, tzinfo=timezone.utc).astimezone(clock.TZ))
    assert run(number_series.next_doc_no("RB")) == "RB-2701-0001"      # format RB-{YY}{MM}: Januari 2027
    assert run(number_series.next_doc_no("LR")) == "LR-2027-0001"


# ───────────────────────────── unit: tipe dasar & terjemahan galat ─────────────────────────────

@pytest.mark.parametrize("raw,expected", [(1000.005, 1000.01), (0.125, 0.13), (2.675, 2.68), (150_000, 150_000.0),
                                          (-0.0, 0.0)])
def test_l38_pembulatan_sen_half_up_sama_dengan_buku_besar(raw, expected):
    from models.money_in import _sen
    assert _sen(raw) == expected


def test_l38_nominal_positif_yang_menjadi_nol_setelah_dibulatkan_ditolak():
    from pydantic import ValidationError
    from models.money_in import ArReceiptIn
    with pytest.raises(ValidationError):
        ArReceiptIn.model_validate({"amount": 0.004})
    assert ArReceiptIn.model_validate({"amount": 0.005}).amount == 0.01


def test_pesan_galat_pydantic_diterjemahkan():
    from pydantic import ValidationError
    from core.exceptions import pydantic_errors
    from models.money_in import PettyCashIn
    with pytest.raises(ValidationError) as e:
        PettyCashIn.model_validate({"outlet_id": "o-1", "txn_date": "2026-12-02", "type": "lain", "amount": "5",
                                    "x": 1})
    errs = {x["field"]: x["message"] for x in pydantic_errors(e.value.errors())}
    assert errs["amount"] == "Harus berupa angka (bukan teks)"
    assert errs["x"] == "Field tidak dikenal — tidak diizinkan"
    assert errs["type"].startswith("Nilai tidak dikenal — pilih salah satu:") and " atau " in errs["type"]


def test_service_ar_menolak_qty_tidak_positif_tanpa_lewat_route(seeded):
    """L-39: jalur non-HTTP (impor/agen) memanggil `create_invoice` langsung → tetap ditolak di service."""
    from core.exceptions import ValidationError
    from services._ar import invoice as inv

    async def go():
        await _seed(seeded)
        for qty in (0, -1, float("nan"), 1e12):
            with pytest.raises(ValidationError) as e:
                await inv.create_invoice({**VALID["ar_invoice"][2], "lines": [{**AR_LINE, "qty": qty}]}, user_id=A["id"])
            assert e.value.field == "lines.0.qty"
        return await seeded.ar_invoices.count_documents({})

    assert run(go()) == 0


def test_payload_tidak_meneruskan_null_dan_memangkas_teks():
    """S-21: `to_payload()` hanya field daftar-putih yang dikirim; null tidak menimpa default service."""
    from models.money_in import CashVoucherIn
    p = CashVoucherIn.model_validate({"direction": "out", "account_id": " k-1 ", "date": "", "source": None,
                                      "lines": [{"coa_id": "c-1", "amount": 10.005, "memo": None}]}).to_payload()
    assert p == {"direction": "out", "account_id": "k-1", "lines": [{"coa_id": "c-1", "amount": 10.01}]}
