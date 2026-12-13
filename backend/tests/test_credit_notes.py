"""Nota & Refund (audit 30 Nov F3c): credit note pelanggan (potong tagihan & refund), retur/debit note supplier (stok
keluar, potong hutang, refund dari supplier, koreksi harga), refund penjualan toko, ambang persetujuan, batal dengan
jurnal pembalik + saldo/stok kembali, dan antrean Pusat Persetujuan. Tanpa jaringan (mongomock)."""
import asyncio

import mongomock_motor
import pytest

from core import db as core_db


def run(c):
    return asyncio.run(c)


@pytest.fixture()
def db(monkeypatch):
    mdb = mongomock_motor.AsyncMongoMockClient()["creditnotes"]
    monkeypatch.setattr(core_db, "_db", mdb)
    from core import runtime_config
    runtime_config.invalidate()
    from services import gl_mapping
    gl_mapping.invalidate_cache()
    return mdb


STAFF = {"id": "u-staff", "email": "staff@contoh.com", "outlet_ids": ["*"], "role_ids": ["r-staff-cn"],
         "permissions": ["finance.refund.read", "finance.refund.create", "finance.voucher.approve"]}
FM = {"id": "u-fm", "email": "fm@contoh.com", "outlet_ids": ["*"], "role_ids": [],
      "permissions": ["finance.refund.read", "finance.refund.create", "finance.voucher.approve",
                      "finance.voucher.approve_high", "finance.cash_bank.manage"]}
# P2-5 / L-42 (SoD): pembuat ≠ penyetuju — STAFF2 (peran sama) menyetujui dokumen STAFF; posting langsung (`post_now`) /
# terbit langsung oleh pembuat hanya dengan izin eksplisit finance.sod.override (usaha kecil)
STAFF2 = {**STAFF, "id": "u-staff2", "email": "staff2@contoh.com"}
SOLO = {**STAFF, "id": "u-solo", "email": "solo@contoh.com", "permissions": [*STAFF["permissions"], "finance.sod.override"]}
FM_SOLO = {**FM, "permissions": [*FM["permissions"], "finance.sod.override"]}


async def _setup(db):
    from seed import seed_production as sp
    from services import cash_bank_service as cb, gl_mapping
    await sp.init_production(email="owner@contoh.com", password="Rahasia#12345")
    await gl_mapping.ensure_default_accounts()
    gl_mapping.invalidate_cache()
    await db.roles.insert_one({"id": "r-staff-cn", "code": "FS_CN", "permissions": STAFF["permissions"],
                               "deleted_at": None})
    coa = {c["code"]: c["id"] async for c in db.chart_of_accounts.find({"deleted_at": None}, {"code": 1, "id": 1})}
    await db.outlets.insert_one({"id": "o-1", "name": "Toko Satu", "deleted_at": None})
    await db.vendors.insert_one({"id": "v-1", "name": "PT Sayur Segar", "deleted_at": None})
    bank = await cb.save_account({"code": "BCA-1", "name": "BCA Operasional", "type": "bank", "bank": "BCA",
                                  "account_number": "123", "gl_account_id": coa["1110"]}, user=FM)
    kas = await cb.save_account({"code": "KAS-T1", "name": "Kas Toko Satu", "type": "cash", "outlet_id": "o-1",
                                 "gl_account_id": coa["1101"]}, user=FM)
    return coa, bank, kas


def _balanced(je):
    return round(sum(float(x.get("dr") or 0) for x in je["lines"]), 2) == round(sum(float(x.get("cr") or 0) for x in je["lines"]), 2)


def _amt(je, coa_id, side):
    return round(sum(float(x.get(side) or 0) for x in je["lines"] if x["coa_id"] == coa_id), 2)


def test_ar_credit_note_offset_refund_and_void(db):
    from core.exceptions import ForbiddenError, ValidationError
    from services import credit_note_service as cn, gl_mapping
    from services._ar.invoice import create_invoice
    from services._ar.receipt import record_receipt

    async def go():
        coa, bank, _kas = await _setup(db)
        await db.system_settings.update_one({"key": "PPN_RATE"}, {"$set": {"value": 0.11}}, upsert=True)
        inv = await create_invoice({"customer_name": "PT Katering", "invoice_date": "2026-12-01", "auto_post": True,
                                    "lines": [{"description": "Katering", "qty": 1, "unit_price": 10_000_000,
                                               "include_ppn": True}]}, user_id="u-fm", user=FM_SOLO)
        total = inv["total_amount"]
        assert inv["status"] == "sent" and total > 10_000_000
        tax_ratio = inv["tax_amount"] / total

        with pytest.raises(ValidationError):                                    # alasan wajib
            await cn.create_note({"kind": "ar_credit_note", "invoice_id": inv["id"], "amount": 1_000_000}, user=STAFF)
        with pytest.raises(ValidationError):                                    # refund tanpa pembayaran
            await cn.create_note({"kind": "ar_credit_note", "invoice_id": inv["id"], "amount": 1_000_000,
                                  "settlement": "refund", "refund_account_id": bank["id"], "reason": "x"}, user=STAFF)

        # CN potong tagihan 1.11 jt (kecil) → staf berizin pengecualian SoD boleh posting langsung
        c1 = await cn.create_note({"kind": "ar_credit_note", "invoice_id": inv["id"], "amount": 1_110_000,
                                   "reason": "Porsi kurang", "date": "2026-12-05", "post_now": True}, user=SOLO)
        assert c1["doc_no"].startswith("CN-") and c1["status"] == "posted" and c1["settlement"] == "offset"
        je = await db.journal_entries.find_one({"id": c1["journal_entry_id"]})
        ar_id = await gl_mapping.resolve("ar_receivable")
        ret_id = await gl_mapping.resolve("sales_returns")
        assert _balanced(je) and _amt(je, ar_id, "cr") == 1_110_000
        assert _amt(je, ret_id, "dr") == round(1_110_000 - round(1_110_000 * tax_ratio, 2), 2)
        fresh = await db.ar_invoices.find_one({"id": inv["id"]})
        assert round(fresh["outstanding"], 2) == round(total - 1_110_000, 2) and fresh["status"] == "sent"

        # dibayar penuh sisa tagihan → invoice paid; lalu refund sebagian lewat bank (di atas ambang → FM)
        await record_receipt(inv["id"], receipt_date="2026-12-06", amount=round(total - 1_110_000, 2),
                             user_id="u-fm")
        assert (await db.ar_invoices.find_one({"id": inv["id"]}))["status"] == "paid"
        with pytest.raises(ValidationError):                                    # offset tak bisa: sisa tagihan 0
            await cn.create_note({"kind": "ar_credit_note", "invoice_id": inv["id"], "amount": 500_000,
                                  "settlement": "offset", "reason": "x"}, user=STAFF)
        c2 = await cn.create_note({"kind": "ar_credit_note", "invoice_id": inv["id"], "amount": 6_000_000,
                                   "refund_account_id": bank["id"], "reason": "Acara batal sebagian"}, user=STAFF)
        assert c2["settlement"] == "refund" and c2["status"] == "submitted"
        assert c2["required_perms"] == ["finance.voucher.approve_high"]
        with pytest.raises(ForbiddenError):
            await cn.approve_note(c2["id"], user=STAFF)
        c2 = await cn.approve_note(c2["id"], user=FM)
        je = await db.journal_entries.find_one({"id": c2["journal_entry_id"]})
        assert _balanced(je) and _amt(je, coa["1110"], "cr") == 6_000_000
        assert (await db.ar_invoices.find_one({"id": inv["id"]}))["refunded_amount"] == 6_000_000
        # total credit tak boleh melebihi nilai invoice
        with pytest.raises(ValidationError):
            await cn.create_note({"kind": "ar_credit_note", "invoice_id": inv["id"], "amount": total,
                                  "refund_account_id": bank["id"], "reason": "x"}, user=STAFF)

        # batal CN pertama → jurnal pembalik, sisa tagihan kembali, status partial (sudah ada pembayaran)
        with pytest.raises(ValidationError):
            await cn.void_note(c1["id"], user=FM, reason="")
        v = await cn.void_note(c1["id"], user=FM, reason="Salah input")
        assert v["status"] == "void" and v["reversal_je_id"]
        fresh = await db.ar_invoices.find_one({"id": inv["id"]})
        assert round(fresh["outstanding"], 2) == 1_110_000 and fresh["status"] == "partial"
        rev = await db.journal_entries.find_one({"id": v["reversal_je_id"]})
        assert _amt(rev, ar_id, "dr") == 1_110_000

    run(go())


def test_ap_debit_note_return_offset_refund(db):
    from core.exceptions import ValidationError
    from services import credit_note_service as cn, gl_mapping, payment_service

    async def go():
        coa, bank, _kas = await _setup(db)
        lines = [{"item_id": "it-1", "item_name": "Tomat", "unit": "kg", "qty_received": 10, "unit_cost": 20_000,
                  "total_cost": 200_000, "tax_rate": 0.11, "tax_amount": 22_000},
                 {"item_id": "it-2", "item_name": "Cabai", "unit": "kg", "qty_received": 5, "unit_cost": 60_000,
                  "total_cost": 300_000, "tax_rate": 0.11, "tax_amount": 33_000}]
        await db.goods_receipts.insert_one({"id": "gr-1", "doc_no": "GR-2612-0001", "vendor_id": "v-1",
                                            "outlet_id": "o-1", "receive_date": "2026-12-02", "lines": lines,
                                            "subtotal": 500_000, "tax_total": 55_000, "grand_total": 555_000,
                                            "status": "posted", "paid_amount": 0, "deleted_at": None})
        await db.ap_ledgers.insert_one({"id": "ap-1", "vendor_id": "v-1", "gr_id": "gr-1", "outlet_id": "o-1",
                                        "invoice_no": "INV-SS-77", "invoice_date": "2026-12-02", "amount": 555_000,
                                        "ppn_amount": 55_000, "balance": 555_000, "status": "open", "payments": [],
                                        "deleted_at": None})
        from services._money.migrate import migrate_all
        await migrate_all()   # P3/F2: hutang berbentuk lama → integer sen, seperti saat boot produksi (ADR-0012)
        await db.inventory_movements.insert_many([
            {"id": f"m-{ln['item_id']}", "item_id": ln["item_id"], "outlet_id": "o-1", "movement_date": "2026-12-02",
             "movement_type": "receipt", "qty": ln["qty_received"], "unit_cost": ln["unit_cost"], "deleted_at": None}
            for ln in lines])

        src = await cn.sources("ap_debit_note")
        assert src and src[0]["party"] == "PT Sayur Segar" and src[0]["lines"][0]["returnable"] == 10

        with pytest.raises(ValidationError):                                    # retur melebihi yang diterima
            await cn.create_note({"kind": "ap_debit_note", "ap_id": "ap-1", "reason": "Busuk",
                                  "lines": [{"line_index": 0, "qty": 11}]}, user=STAFF)
        dn = await cn.create_note({"kind": "ap_debit_note", "ap_id": "ap-1", "reason": "Tomat busuk",
                                   "date": "2026-12-03", "lines": [{"line_index": 0, "qty": 4}], "post_now": True},
                                  user=SOLO)
        assert dn["doc_no"].startswith("DN-") and dn["status"] == "posted" and dn["settlement"] == "offset"
        assert dn["net_amount"] == 80_000 and dn["tax_amount"] == 8_800 and dn["total"] == 88_800
        je = await db.journal_entries.find_one({"id": dn["journal_entry_id"]})
        ap_acc = await gl_mapping.resolve("accounts_payable")
        inv_acc = await gl_mapping.resolve("inventory", scope_outlet_id="o-1")
        assert _balanced(je) and _amt(je, ap_acc, "dr") == 88_800 and _amt(je, inv_acc, "cr") == 80_000
        ap = await db.ap_ledgers.find_one({"id": "ap-1"})
        assert ap["balance"] == 466_200 and ap["debit_note_amount"] == 88_800
        stock = [m async for m in db.inventory_movements.find({"item_id": "it-1", "deleted_at": None})]
        assert round(sum(m["qty"] for m in stock), 4) == 6
        # sisa hutang GR untuk pembayaran ikut berkurang
        outs = {o["gr_id"]: o["outstanding"] for o in await payment_service.list_unpaid_grs()}
        assert outs["gr-1"] == 466_200
        assert (await cn.sources("ap_debit_note"))[0]["lines"][0]["returnable"] == 6

        # supplier sudah dibayar penuh sisanya → refund dari supplier (koreksi harga tanpa barang) ke bank
        from services._finance.ap_settlement import apply_gr_payment   # P3/F2: lewat produsen asli (saldo sen)
        await apply_gr_payment(db, gr_id="gr-1", amount=466_200, payment_ref="PAY-T", payment_id="pay-t")
        with pytest.raises(ValidationError):                                    # refund wajib rekening
            await cn.create_note({"kind": "ap_debit_note", "ap_id": "ap-1", "reason": "Selisih harga",
                                  "amount": 111_000, "settlement": "refund"}, user=STAFF)
        rf = await cn.create_note({"kind": "ap_debit_note", "ap_id": "ap-1", "reason": "Selisih harga cabai",
                                   "amount": 111_000, "refund_account_id": bank["id"], "post_now": True}, user=SOLO)
        assert rf["settlement"] == "refund" and rf["lines"] == [] and rf["tax_amount"] == 11_000
        je = await db.journal_entries.find_one({"id": rf["journal_entry_id"]})
        assert _balanced(je) and _amt(je, coa["1110"], "dr") == 111_000

        # batal DN retur → stok kembali & saldo hutang dikembalikan
        await cn.void_note(dn["id"], user=FM, reason="Supplier menolak retur")
        stock = [m async for m in db.inventory_movements.find({"item_id": "it-1", "deleted_at": None})]
        assert round(sum(m["qty"] for m in stock), 4) == 10
        ap = await db.ap_ledgers.find_one({"id": "ap-1"})
        assert ap["balance"] == 88_800 and ap["debit_note_amount"] == 0

    run(go())


def test_sales_refund_and_approval_queue(db):
    from core.exceptions import ValidationError
    from services import credit_note_service as cn, gl_mapping

    async def go():
        coa, _bank, kas = await _setup(db)
        await db.daily_sales.insert_one({"id": "ds-1", "outlet_id": "o-1", "sales_date": "2026-12-04",
                                         "status": "validated", "tax_type": "pb1", "grand_total": 1_100_000,
                                         "tax_amount": 100_000, "deleted_at": None})
        with pytest.raises(ValidationError):                                    # melebihi penjualan hari itu
            await cn.create_note({"kind": "sales_refund", "daily_sales_id": "ds-1", "amount": 1_200_000,
                                  "refund_account_id": kas["id"], "reason": "x"}, user=STAFF)
        r = await cn.create_note({"kind": "sales_refund", "daily_sales_id": "ds-1", "amount": 110_000,
                                  "refund_account_id": kas["id"], "payment_channel": "QRIS",
                                  "reason": "Pesanan salah", "date": "2026-12-04"}, user=STAFF)
        assert r["doc_no"].startswith("RFD-") and r["status"] == "submitted" and r["tax_amount"] == 10_000

        # muncul di Pusat Persetujuan (izin approve biasa cukup, di bawah ambang)
        from routers.approvals import _build_queue_for_user
        q = await _build_queue_for_user(STAFF2, entity_types=["credit_note"])
        items = q[0] if isinstance(q, tuple) else q
        assert any(x["entity_id"] == r["id"] for x in items)

        r = await cn.approve_note(r["id"], user=STAFF2)
        je = await db.journal_entries.find_one({"id": r["journal_entry_id"]})
        pb1 = await gl_mapping.resolve("pb1_payable")
        assert _balanced(je) and _amt(je, coa["1101"], "cr") == 110_000 and _amt(je, pb1, "dr") == 10_000
        assert [x["doc_no"] for x in await cn.list_notes(kind="sales_refund")] == [r["doc_no"]]

        # refund tanpa referensi penjualan: toko wajib
        with pytest.raises(ValidationError):
            await cn.create_note({"kind": "sales_refund", "amount": 50_000, "refund_account_id": kas["id"],
                                  "reason": "x"}, user=STAFF)

    run(go())
