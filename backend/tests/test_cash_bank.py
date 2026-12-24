"""Kas & Bank (audit 30 Nov F3a): rekening tertaut akun GL, voucher BKM/BKK/BBM/BBK bernomor per bulan + jurnal
seimbang, ambang persetujuan (> Rp 5 jt perlu Finance Manager), bayar reimburse lewat voucher lalu batal (jurnal
pembalik, reimburse kembali 'approved'), pemindahan dana + biaya transfer, dan antrean Pusat Persetujuan.
Tanpa jaringan (mongomock)."""
import asyncio

import mongomock_motor
import pytest

from core import db as core_db


def run(c):
    return asyncio.run(c)


@pytest.fixture()
def db(monkeypatch):
    mdb = mongomock_motor.AsyncMongoMockClient()["cashbank"]
    monkeypatch.setattr(core_db, "_db", mdb)
    from core import runtime_config
    runtime_config.invalidate()
    from services import gl_mapping
    gl_mapping.invalidate_cache()
    return mdb


STAFF = {"id": "u-staff", "email": "staff@contoh.com", "outlet_ids": ["*"], "role_ids": ["r-staff-test"],
         "permissions": ["finance.cash_bank.read", "finance.voucher.create", "finance.voucher.approve"]}
FM = {"id": "u-fm", "email": "fm@contoh.com", "outlet_ids": ["*"], "role_ids": [],
      "permissions": ["finance.cash_bank.read", "finance.cash_bank.manage", "finance.voucher.create",
                      "finance.voucher.approve", "finance.voucher.approve_high"]}
# P2-5 / L-42 (SoD): pembuat ≠ penyetuju — STAFF2 (peran sama) menyetujui dokumen STAFF; `post_now` oleh pembuat hanya
# untuk pemegang izin eksplisit finance.sod.override (usaha kecil)
STAFF2 = {**STAFF, "id": "u-staff2", "email": "staff2@contoh.com"}
SOLO = {**STAFF, "id": "u-solo", "email": "solo@contoh.com", "permissions": [*STAFF["permissions"], "finance.sod.override"]}


async def _setup(db):
    from seed import seed_production as sp
    from services import gl_mapping
    await sp.init_production(email="owner@contoh.com", password="Rahasia#12345")
    await gl_mapping.ensure_default_accounts()
    gl_mapping.invalidate_cache()
    await db.roles.insert_one({"id": "r-staff-test", "code": "FS_TEST", "permissions": STAFF["permissions"],
                               "deleted_at": None})
    coa = {c["code"]: c["id"] async for c in db.chart_of_accounts.find({"deleted_at": None}, {"code": 1, "id": 1})}
    return coa


def _balanced(je):
    return round(sum(float(x.get("dr") or 0) for x in je["lines"]), 2) == round(sum(float(x.get("cr") or 0) for x in je["lines"]), 2)


def test_accounts_and_vouchers(db):
    from core.exceptions import ForbiddenError, ValidationError
    from services import cash_bank_service as cb

    async def go():
        coa = await _setup(db)
        with pytest.raises(ValidationError):                                    # akun GL wajib
            await cb.save_account({"code": "KAS-1", "name": "Kas Toko", "type": "cash"}, user=FM)
        with pytest.raises(ValidationError):                                    # akun GL harus aset
            await cb.save_account({"code": "KAS-1", "name": "Kas Toko", "type": "cash", "gl_account_id": coa["5101"]},
                                  user=FM)
        kas = await cb.save_account({"code": "KAS-1", "name": "Kas Toko", "type": "cash", "gl_account_id": coa["1101"]},
                                    user=FM)
        bank = await cb.save_account({"code": "BCA-1", "name": "BCA Operasional", "type": "bank", "bank": "BCA",
                                      "account_number": "123", "gl_account_id": coa["1110"]}, user=FM)
        assert {a["code"] for a in await cb.list_accounts()} >= {"KAS-1", "BCA-1"}

        # BKM: kas masuk (setoran modal) — Dr kas / Cr akun lawan
        bkm = await cb.create_voucher({"direction": "in", "account_id": kas["id"], "date": "2026-12-03",
                                       "counterparty": "Owner", "lines": [{"coa_id": coa["1110"], "amount": 2_000_000}],
                                       "post_now": True}, user=SOLO)
        assert bkm["kind"] == "BKM" and bkm["doc_no"].startswith("BKM-") and bkm["status"] == "posted"
        je = await db.journal_entries.find_one({"id": bkm["journal_entry_id"]})
        assert _balanced(je) and any(x["coa_id"] == coa["1101"] and x.get("dr") == 2_000_000 for x in je["lines"])

        # BBK di atas ambang: staf boleh membuat, tidak boleh menyetujui
        big = await cb.create_voucher({"direction": "out", "account_id": bank["id"], "date": "2026-12-04",
                                       "counterparty": "PLN", "lines": [{"coa_id": coa["5101"], "amount": 4_000_000},
                                                                        {"coa_id": coa["5102"], "amount": 2_500_000}]},
                                      user=STAFF)
        assert big["kind"] == "BBK" and big["status"] == "submitted" and big["total"] == 6_500_000
        assert big["required_perms"] == ["finance.voucher.approve_high"]
        with pytest.raises(ForbiddenError):
            await cb.approve_voucher(big["id"], user=STAFF)
        with pytest.raises(ValidationError):                                    # tolak tanpa alasan
            await cb.reject_voucher(big["id"], user=FM, reason="")
        posted = await cb.approve_voucher(big["id"], user=FM)
        je = await db.journal_entries.find_one({"id": posted["journal_entry_id"]})
        assert _balanced(je) and any(x["coa_id"] == coa["1110"] and x.get("cr") == 6_500_000 for x in je["lines"])

        small = await cb.create_voucher({"direction": "out", "account_id": kas["id"], "date": "2026-12-04",
                                         "lines": [{"coa_id": coa["5101"], "amount": 150_000}]}, user=STAFF)
        assert small["kind"] == "BKK" and small["doc_no"].endswith("-0001")
        assert (await cb.approve_voucher(small["id"], user=STAFF2))["status"] == "posted"  # di bawah ambang

        with pytest.raises(ValidationError):                                    # baris tanpa nominal
            await cb.create_voucher({"direction": "out", "account_id": kas["id"], "lines": []}, user=STAFF)
        bal = {a["code"]: a["balance"] for a in await cb.list_accounts()}
        assert bal["KAS-1"] == 2_000_000 - 150_000
    run(go())


def test_reimbursement_payment_void_and_transfer(db):
    from core.exceptions import ConflictError, ValidationError
    from routers import approvals
    from services import cash_bank_service as cb

    async def go():
        coa = await _setup(db)
        kas = await cb.save_account({"code": "PC-1", "name": "Kas Kecil Toko", "type": "petty_cash",
                                     "gl_account_id": coa["1102"]}, user=FM)
        bank = await cb.save_account({"code": "BCA-1", "name": "BCA", "type": "bank", "account_number": "1",
                                      "gl_account_id": coa["1110"]}, user=FM)
        await db.reimbursements.insert_one({"id": "rb1", "doc_no": "RB-2612-0001", "status": "approved", "amount": 75_000,
                                            "employee_name": "Budi", "date": "2026-12-01", "deleted_at": None})
        assert [r["id"] for r in await cb.payable_reimbursements()] == ["rb1"]
        payload = {"direction": "out", "account_id": kas["id"], "date": "2026-12-05", "counterparty": "Budi",
                   "lines": [{"coa_id": coa["5101"], "amount": 75_000}], "source": {"type": "reimbursement", "id": "rb1"}}
        with pytest.raises(ValidationError):                                    # nominal harus sama
            await cb.create_voucher({**payload, "lines": [{"coa_id": coa["5101"], "amount": 70_000}]}, user=STAFF)
        v = await cb.create_voucher(payload, user=STAFF)
        with pytest.raises(ConflictError):                                      # tidak dobel bayar
            await cb.create_voucher(payload, user=STAFF)
        assert await cb.payable_reimbursements() == []

        queue = await approvals._build_queue_for_user(STAFF2, entity_types=["cash_voucher"])
        assert [q["entity_id"] for q in queue] == [v["id"]] and queue[0]["amount"] == 75_000

        await cb.approve_voucher(v["id"], user=STAFF2)
        assert (await db.reimbursements.find_one({"id": "rb1"}))["status"] == "paid"
        with pytest.raises(ValidationError):
            await cb.void_voucher(v["id"], user=STAFF, reason="")
        voided = await cb.void_voucher(v["id"], user=STAFF, reason="Salah rekening")
        assert voided["status"] == "void" and voided["reversal_je_id"]
        assert (await db.journal_entries.find_one({"id": voided["journal_entry_id"]}))["reversed"] is True
        assert (await db.reimbursements.find_one({"id": "rb1"}))["status"] == "approved"   # bisa dibayar ulang

        # pemindahan dana bank → kas kecil + biaya transfer
        t = await cb.create_transfer({"from_account_id": bank["id"], "to_account_id": kas["id"], "amount": 1_000_000,
                                      "fee": 6_500, "date": "2026-12-06"}, user=STAFF)
        assert t["doc_no"].startswith("TRF-") and t["status"] == "submitted"
        with pytest.raises(ValidationError):
            await cb.create_transfer({"from_account_id": bank["id"], "to_account_id": bank["id"], "amount": 1}, user=STAFF)
        big = await cb.create_transfer({"from_account_id": bank["id"], "to_account_id": kas["id"], "amount": 9_000_000},
                                       user=STAFF)
        q_staff = {x["entity_id"] for x in await approvals._build_queue_for_user(STAFF2, entity_types=["fund_transfer"])}
        assert t["id"] in q_staff and big["id"] not in q_staff                # di atas ambang → hanya FM
        posted = await cb.approve_transfer(t["id"], user=STAFF2)
        je = await db.journal_entries.find_one({"id": posted["journal_entry_id"]})
        assert _balanced(je) and any(x["coa_id"] == coa["1110"] and x.get("cr") == 1_006_500 for x in je["lines"])
        assert (await cb.void_transfer(t["id"], user=STAFF, reason="Dobel input"))["status"] == "void"
    run(go())


def test_manual_journal_auto_reverse(db):
    from services._finance.journals import post_manual_journal

    async def go():
        coa = await _setup(db)
        je = await post_manual_journal({"entry_date": "2026-12-31", "description": "Accrual listrik Desember",
                                        "auto_reverse": True,
                                        "lines": [{"coa_id": coa["5101"], "dr": 900_000},
                                                  {"coa_id": coa["1101"], "cr": 900_000}]}, user=FM, sod_exempt="data uji")
        assert je["auto_reverse"] and je["reversed"] and je["reversal_doc_no"]
        rev = await db.journal_entries.find_one({"id": je["reversal_je_id"]})
        assert rev["entry_date"] == "2027-01-01" and rev["reversal_of"] == je["id"]          # tanggal 1 periode berikut
        assert rev["lines"][0]["cr"] == 900_000
    run(go())
