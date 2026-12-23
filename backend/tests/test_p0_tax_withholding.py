"""P0-6 (audit data 2026-12-12; L-04 / E-07 / E-08 / A1-03 / A1-07 / R4-25) PPh potong, dan P0-9 (L-03 / E-03) ekspor SPT.

PPh potong dulu: tarif ditebak dari besarnya angka (≤ 1 = pecahan, > 1 = persen) → template 0,5 % dipotong 50 %, 1 %
dipotong 100 %; pembayaran ber-PPh tanpa `wh_coa_id` (UI mencari kode 2113 yang tidak ada di COA produksi) mengkredit
bank BRUTO dan utang PPh hilang; gagal mencatat `withholding_transactions` ditelan. Kini: SATU satuan di API = persen
0–100 (disimpan di dokumen sebagai pecahan), akun PPh wajib (bawaan dari `gl_mapping.withholding_<jenis>`), jurnal
Cr bank NETO + Cr utang PPh, gagal mencatat withholding = galat tanpa perubahan.
Ekspor SPT PPh 21: dibekukan (409) sampai metode TER (PP 58/2023) selesai.
Tes kontrak: COA/mapping installer produksi asli, PAY lewat create → submit → approve → mark-paid / payment run.
"""
import asyncio

import mongomock_motor
import pytest

from core import db as core_db

CREATOR = {"id": "u-staff", "email": "staff@contoh.com", "full_name": "Staf", "outlet_ids": ["*"], "role_ids": [],
           "permissions": ["*"]}


def run(c):
    return asyncio.run(c)


@pytest.fixture()
def db(monkeypatch):
    mdb = mongomock_motor.AsyncMongoMockClient()["p0_tax_withholding"]
    monkeypatch.setattr(core_db, "_db", mdb)
    from core import runtime_config
    runtime_config.invalidate()
    from services import gl_mapping
    gl_mapping.invalidate_cache()
    return mdb


def _today() -> str:
    from core.clock import today_str
    return today_str()


async def _setup(db):
    from seed import seed_production as sp
    from services import cash_bank_service as cb, gl_mapping
    await sp.init_production(email="owner@contoh.com", password=sp.generate_password())
    await gl_mapping.ensure_default_accounts()
    gl_mapping.invalidate_cache()
    coa = {c["code"]: c["id"] async for c in db.chart_of_accounts.find({"deleted_at": None}, {"code": 1, "id": 1})}
    await db.vendors.insert_one({"id": "v-1", "name": "CV Jasa Kebersihan", "deleted_at": None})
    bank = await cb.save_account({"code": "BCA-1", "name": "BCA Operasional", "type": "bank", "bank": "BCA",
                                  "account_number": "123", "gl_account_id": coa["1110"]}, user=CREATOR)
    admin = await db.users.find_one({})
    return coa, bank, admin


def _pay_payload(coa, bank, **wh):
    # seperti PaymentForm.jsx (wh_coa_id kosong bila kode 2113 tidak ditemukan di COA)
    return {"payee_type": "vendor", "payee_id": "v-1", "amount": 10_000_000, "description": "Jasa kebersihan Nov",
            "gl_debit_id": coa["5304"], "bank_account_id": bank["id"], "request_date": _today(), **wh}


async def _approve(pay_id, admin):
    from services import approval_service, payment_service as ps
    doc = await ps.submit_payment(pay_id, user=CREATOR)
    if doc["status"] != "approved":
        await approval_service.approve("payment_request", pay_id, user=admin)


def _amt(je, coa_id, side):
    return round(sum(float(x.get(side) or 0) for x in je["lines"] if x["coa_id"] == coa_id), 2)


async def _visible_wh(db, **flt):
    return await db.withholding_transactions.count_documents({"deleted_at": None, **flt})


# ── P0-6: satuan tarif ─────────────────────────────────────────────────────────────────────────────────────────
def test_template_rate_is_percent_half_and_one_percent(db):
    """A1-03 / R4-25 / E-07: template 0,5 % atas 10 jt → PPh 50 rb (dulu 5 jt); 1 % → 100 rb (dulu 10 jt)."""
    from services._finance import payment_run_templates as prt

    async def go():
        coa, bank, _admin = await _setup(db)
        tmpl = await prt.create_template({"name": "Sewa & UMKM", "bank_account_id": bank["id"], "schedule_day": 5,
                                          "items": [
                                              {"payee_type": "vendor", "payee_id": "v-1", "amount": 10_000_000,
                                               "description": "PPh final UMKM", "gl_debit_id": coa["5304"],
                                               "wh_type": "pph42", "wh_subtype": "konstruksi_sbu_kecil", "wh_rate": 0.5},
                                              {"payee_type": "vendor", "payee_id": "v-1", "amount": 10_000_000,
                                               "description": "Jasa 1%", "gl_debit_id": coa["5304"],
                                               "wh_type": "pph23", "wh_subtype": "jasa", "wh_rate": 1},
                                          ]}, user=CREATOR)
        out = await prt.apply_template(tmpl["id"], {"payment_date": _today()}, user=CREATOR)
        pays = {p["description"]: p async for p in db.payment_requests.find({"id": {"$in": out["pr_ids"]}})}
        assert pays["PPh final UMKM"]["wh_amount"] == 50_000 and pays["PPh final UMKM"]["wh_rate"] == 0.005
        assert pays["Jasa 1%"]["wh_amount"] == 100_000 and pays["Jasa 1%"]["wh_rate"] == 0.01
        # akun PPh bawaan dari mapping bila item tidak memilih akun
        assert pays["PPh final UMKM"]["wh_coa_id"] == coa["2114"] and pays["Jasa 1%"]["wh_coa_id"] == coa["2113"]
    run(go())


def test_rate_outside_0_100_and_unit_mismatch_rejected(db):
    from core.exceptions import ValidationError
    from services import payment_service as ps
    from services._finance import payment_run_templates as prt

    async def go():
        coa, bank, _admin = await _setup(db)
        item = {"payee_type": "vendor", "payee_id": "v-1", "amount": 1_000_000, "description": "x",
                "gl_debit_id": coa["5304"], "wh_type": "pph23"}
        for bad in (150, -1, "abc"):
            with pytest.raises(ValidationError):
                await prt.create_template({"name": f"T{bad}", "bank_account_id": bank["id"], "schedule_day": 1,
                                           "items": [{**item, "wh_rate": bad}]}, user=CREATOR)
        with pytest.raises(ValidationError):
            await ps.create_payment(_pay_payload(coa, bank, wh_type="pph23", wh_rate=101), user=CREATOR)
        with pytest.raises(ValidationError):                       # PPh dipotong tanpa jenis PPh
            await ps.create_payment(_pay_payload(coa, bank, wh_amount=200_000), user=CREATOR)
        # klien lama mengirim pecahan (0,02) + nominal 2 % → nominal melebihi tarif × DPP → ditolak, bukan ditebak
        with pytest.raises(ValidationError):
            await ps.create_payment(_pay_payload(coa, bank, wh_type="pph23", wh_rate=0.02, wh_amount=200_000),
                                    user=CREATOR)
        pay = await ps.create_payment(_pay_payload(coa, bank, wh_type="pph42", wh_rate=0.5), user=CREATOR)
        assert pay["wh_amount"] == 50_000 and pay["wh_rate"] == 0.005          # 0,5 % (dulu 50 %)
        # DPP lebih kecil dari nominal (mis. tanpa PPN) tetap boleh: nominal PPh ≤ tarif × nominal
        pay2 = await ps.create_payment(_pay_payload(coa, bank, wh_type="pph23", wh_rate=2, wh_amount=180_180),
                                       user=CREATOR)
        assert pay2["wh_amount"] == 180_180
    run(go())


def test_legacy_rate_data_migration_is_idempotent(db):
    """E-07 / A1-03: data lama — item template pecahan (0,02) → persen 2; PAY dari template belum dibayar bertarif 0,5
    hasil tebakan lama (PPh 50 %) → 0,5 % / 50 rb; PAY sudah dibayar tidak diubah. Dijalankan dua kali = sama."""
    from services import data_migrations
    from services._finance import payment_run_templates as prt

    async def go():
        coa, bank, _admin = await _setup(db)
        tmpl = await prt.create_template({"name": "Lama", "bank_account_id": bank["id"], "schedule_day": 5, "items": [
            {"payee_type": "vendor", "payee_id": "v-1", "amount": 10_000_000, "description": "Jasa",
             "gl_debit_id": coa["5304"], "wh_type": "pph23", "wh_rate": 2},
            {"payee_type": "vendor", "payee_id": "v-1", "amount": 10_000_000, "description": "UMKM",
             "gl_debit_id": coa["5304"], "wh_type": "pph42", "wh_rate": 0.5}]}, user=CREATOR)
        out = await prt.apply_template(tmpl["id"], {"payment_date": _today()}, user=CREATOR)
        # bentuk data sebelum perbaikan: item tanpa satuan (salah satunya pecahan), PAY bertarif tebakan lama
        t = await db.payment_run_templates.find_one({"id": tmpl["id"]})
        legacy_items = [{k: v for k, v in it.items() if k != "wh_rate_unit"} for it in t["items"]]
        legacy_items[0]["wh_rate"] = 0.02
        await db.payment_run_templates.update_one({"id": tmpl["id"]}, {"$set": {"items": legacy_items}})
        umkm, jasa = sorted([p async for p in db.payment_requests.find({"id": {"$in": out["pr_ids"]}})],
                            key=lambda p: p["description"] != "UMKM")
        # PPh tebakan lama ditulis sen + cermin (bentuk sesudah backfill `money_sen.*`; P4/G19 ADR-0015: migrasi membaca
        # `wh_amount_sen` — dulu hanya cermin yang diubah sehingga dokumen uji cermin ≠ sen)
        from core.money import dual
        legacy_wh = dual("wh_amount", 500_000_000)
        await db.payment_requests.update_one({"id": umkm["id"]}, {"$set": {"wh_rate": 0.5, **legacy_wh}})
        await db.payment_requests.update_one({"id": jasa["id"]}, {"$set": {"wh_rate": 0.5, **legacy_wh,
                                                                           "status": "paid"}})
        first = await data_migrations.withholding_rate_units()
        assert first["template_items_converted"] == 1 and first["payment_requests_fixed"] == 1
        again = await data_migrations.withholding_rate_units()
        assert again["template_items_converted"] == 0 and again["payment_requests_fixed"] == 0
        t = await db.payment_run_templates.find_one({"id": tmpl["id"]})
        assert [it["wh_rate"] for it in t["items"]] == [2, 0.5]
        u = await db.payment_requests.find_one({"id": umkm["id"]})
        assert u["wh_rate"] == 0.005 and u["wh_amount"] == 50_000 and u["wh_rate_legacy"] == 0.5
        j = await db.payment_requests.find_one({"id": jasa["id"]})
        assert j["wh_rate"] == 0.5 and j["wh_amount"] == 5_000_000            # sudah dibayar → hanya dilaporkan E-07
    run(go())


# ── P0-6: akun PPh wajib & jurnal neto ─────────────────────────────────────────────────────────────────────────
def test_payment_with_withholding_posts_net_bank_and_tax_payable(db):
    """E-08 / A1-07: PAY PPh 23 2 % seperti PaymentForm (wh_coa_id kosong) → Cr bank 9,8 jt + Cr utang PPh 23 200 rb."""
    from services import payment_service as ps

    async def go():
        coa, bank, admin = await _setup(db)
        pay = await ps.create_payment(_pay_payload(coa, bank, wh_type="pph23", wh_subtype="jasa", wh_rate=2,
                                                   wh_amount=200_000, wh_coa_id=""), user=CREATOR)
        assert pay["wh_coa_id"] == coa["2113"]
        await _approve(pay["id"], admin)
        paid = await ps.mark_paid(pay["id"], {"payment_date": _today(), "payment_ref": "TRF-1"}, user=admin)
        assert paid["status"] == "paid"
        je = await db.journal_entries.find_one({"id": paid["journal_entry_id"]})
        assert _amt(je, coa["5304"], "dr") == 10_000_000
        assert _amt(je, coa["1110"], "cr") == 9_800_000 and _amt(je, coa["2113"], "cr") == 200_000
        wh = await db.withholding_transactions.find_one({"source_id": pay["id"], "deleted_at": None})
        assert wh and wh["journal_entry_id"] == je["id"] and wh["wh_amount"] == 200_000 and wh["status"] == "posted"
    run(go())


def test_withholding_without_account_is_rejected_and_nothing_changes(db):
    from core.exceptions import AuroraException
    from services import gl_mapping, payment_service as ps

    async def go():
        coa, bank, admin = await _setup(db)
        # PAY lama (dibuat sebelum perbaikan) tanpa wh_coa_id
        pay = await ps.create_payment(_pay_payload(coa, bank, wh_type="pph23", wh_rate=2), user=CREATOR)
        await _approve(pay["id"], admin)
        await db.payment_requests.update_one({"id": pay["id"]}, {"$set": {"wh_coa_id": None}})
        s = await db.system_settings.find_one({"key": "gl_mapping"})
        await db.system_settings.update_one({"key": "gl_mapping"}, {"$set": {
            "value": {k: v for k, v in s["value"].items() if k != "withholding_pph23"}}})
        await db.chart_of_accounts.delete_one({"code": "2113"})
        gl_mapping.invalidate_cache()
        with pytest.raises(AuroraException) as ei:
            await ps.create_payment(_pay_payload(coa, bank, wh_type="pph23", wh_rate=2), user=CREATOR)
        assert 400 <= ei.value.status_code < 500
        with pytest.raises(AuroraException) as ei:
            await ps.mark_paid(pay["id"], {"payment_date": _today()}, user=admin)
        assert 400 <= ei.value.status_code < 500
        assert (await db.payment_requests.find_one({"id": pay["id"]}))["status"] == "approved"
        assert not await db.journal_entries.count_documents({"source_type": "payment_request"})
        # akun dipetakan lagi → PAY lama memakai akun mapping, jurnal neto
        await db.system_settings.update_one({"key": "gl_mapping"}, {"$set": {"value": s["value"]}})
        await db.chart_of_accounts.insert_one({"id": s["value"]["withholding_pph23"], "code": "2113",
                                               "name": "Utang PPh 23", "type": "liability", "normal_balance": "Cr",
                                               "is_postable": True, "active": True, "deleted_at": None})
        gl_mapping.invalidate_cache()
        paid = await ps.mark_paid(pay["id"], {"payment_date": _today()}, user=admin)
        je = await db.journal_entries.find_one({"id": paid["journal_entry_id"]})
        assert _amt(je, coa["1110"], "cr") == 9_800_000 and _amt(je, s["value"]["withholding_pph23"], "cr") == 200_000
    run(go())


def test_withholding_record_or_je_failure_aborts_mark_paid(db, monkeypatch):
    from services import journal_service, payment_service as ps, tax_service

    async def go():
        coa, bank, admin = await _setup(db)
        pay = await ps.create_payment(_pay_payload(coa, bank, wh_type="pph23", wh_rate=2), user=CREATOR)
        await _approve(pay["id"], admin)

        async def boom(*_a, **_k):
            raise RuntimeError("tulis gagal")
        orig = tax_service.record_withholding
        monkeypatch.setattr(tax_service, "record_withholding", boom)
        with pytest.raises(Exception):
            await ps.mark_paid(pay["id"], {"payment_date": _today()}, user=admin)
        monkeypatch.setattr(tax_service, "record_withholding", orig)
        assert (await db.payment_requests.find_one({"id": pay["id"]}))["status"] == "approved"
        assert not await db.journal_entries.count_documents({"source_type": "payment_request", "status": "posted",
                                                             "deleted_at": None})

        orig_je = journal_service.post_for_withholding_payment
        monkeypatch.setattr(journal_service, "post_for_withholding_payment", boom)
        with pytest.raises(Exception):
            await ps.mark_paid(pay["id"], {"payment_date": _today()}, user=admin)
        monkeypatch.setattr(journal_service, "post_for_withholding_payment", orig_je)
        assert (await db.payment_requests.find_one({"id": pay["id"]}))["status"] == "approved"
        assert await _visible_wh(db) == 0                          # catatan sementara tidak terlihat di e-Bupot

        paid = await ps.mark_paid(pay["id"], {"payment_date": _today()}, user=admin)
        assert paid["status"] == "paid" and await _visible_wh(db, source_id=pay["id"]) == 1
    run(go())


def test_payment_run_nets_withholding_even_for_legacy_pay_without_account(db, monkeypatch):
    """E-08 (payment run): PAY ber-PPh tanpa wh_coa_id dulu masuk JE batch bruto (run net 14,8 jt vs GL 15 jt)."""
    from services import payment_service as ps, tax_service
    from services._finance import payment_runs as pr

    async def go():
        coa, bank, admin = await _setup(db)
        plain = await ps.create_payment({**_pay_payload(coa, bank), "amount": 5_000_000, "description": "Tanpa PPh"},
                                        user=CREATOR)
        wh = await ps.create_payment(_pay_payload(coa, bank, wh_type="pph23", wh_rate=2), user=CREATOR)
        for p in (plain, wh):
            await _approve(p["id"], admin)
        await db.payment_requests.update_one({"id": wh["id"]}, {"$set": {"wh_coa_id": None}})   # PAY lama

        run_doc = await pr.create_payment_run({"payment_date": _today(), "bank_account_id": bank["id"],
                                               "pay_ids": [plain["id"], wh["id"]]}, user=CREATOR)   # SoD P2-5
        assert run_doc["net_amount"] == 14_800_000
        await pr.confirm_payment_run(run_doc["id"], user=admin)

        async def boom(*_a, **_k):
            raise RuntimeError("tulis gagal")
        orig = tax_service.record_withholding
        monkeypatch.setattr(tax_service, "record_withholding", boom)
        with pytest.raises(Exception):
            await pr.post_payment_run(run_doc["id"], {}, user=admin)
        monkeypatch.setattr(tax_service, "record_withholding", orig)
        assert (await db.payment_runs.find_one({"id": run_doc["id"]}))["status"] == "confirmed"
        assert {p["status"] async for p in db.payment_requests.find({"id": {"$in": [plain["id"], wh["id"]]}})} == \
            {"approved"}
        assert not await db.journal_entries.count_documents({"status": "posted", "deleted_at": None,
                                                             "source_type": {"$in": ["payment_run", "payment_request"]}})
        assert await _visible_wh(db) == 0

        await pr.post_payment_run(run_doc["id"], {}, user=admin)
        bank_cr = 0.0
        async for je in db.journal_entries.find({"status": "posted", "deleted_at": None,
                                                 "source_type": {"$in": ["payment_run", "payment_request"]}}):
            bank_cr += _amt(je, coa["1110"], "cr")
            assert _amt(je, coa["1110"], "cr") + _amt(je, coa["2113"], "cr") == _amt(je, coa["5304"], "dr")
        assert round(bank_cr, 2) == 14_800_000
        rec = await db.withholding_transactions.find_one({"source_id": wh["id"], "deleted_at": None})
        assert rec and rec["wh_amount"] == 200_000 and rec["journal_entry_id"] and rec["gl_withholding_id"] == coa["2113"]
    run(go())


# ── P0-9: ekspor SPT PPh 21 dibekukan ──────────────────────────────────────────────────────────────────────────
def test_pph21_spt_export_is_frozen_with_clear_message(db):
    """L-03 / E-03: PPh 21 belum memakai TER (PP 58/2023) → ekspor SPT 409 dengan pesan jelas (kode tetap ada)."""
    from core.exceptions import AuroraException
    from routers import tax as tax_router

    async def go():
        await db.payroll_cycles.insert_one({"id": "pc-1", "period": "2026-11", "status": "posted", "deleted_at": None,
                                            "employees": [{"name": "A", "gross": 5_000_000, "pph21": 0}]})
        with pytest.raises(AuroraException) as ei:
            await tax_router.export_pph21_spt(period="2026-11", user={"id": "u"})
        assert ei.value.status_code == 409 and ei.value.code == "SPT_PPH21_FROZEN"
        assert "TER" in ei.value.message and "PP 58/2023" in ei.value.message
        assert "konsultan pajak" in ei.value.message
    run(go())
