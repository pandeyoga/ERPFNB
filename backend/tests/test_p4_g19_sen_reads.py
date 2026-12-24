"""P4 / G19 (ADR-0015 F8 bertahap; lanjutan `tests/test_p4_f8_read_from_sen.py`): situs baca sisi-Mongo yang dulu
memakai CERMIN rupiah koleksi `MONEY_SPEC` (filter kesamaan/`$ne`/`$in`, `$avg`/`$max`/`$expr`, proyeksi tanpa `_sen`,
sort) kini membaca `*_sen` — gerbang G19 18 → 0.

Pola tiap tes (kontrak produsen → konsumen): data dibuat lewat produsen asli (impor cerdas, GR + pelunasan, Payment +
payment run, template PPh, Daily Sales draf, seed demo CRM + loyalty), keluaran konsumen dicatat, lalu CERMIN rupiah
dirusak LANGSUNG di mongomock mentah (melewati penjaga `core/money_guard`) → konsumen tetap memberi nilai yang sama
(dibaca dari sen). Di kode lama setiap tes gagal pada langkah "sesudah dirusak"; keluaran normal sebelum = sesudah.

Situs migrasi boot yang sengaja tetap membaca cermin (`# money-ok`, berjalan SEBELUM backfill `money_sen.*`):
`data_migrations.legacy_seed_field_names` (reservasi tanpa field DP) dan filter `total_cost $exists` di
`_inventory/valuation.migrate_inventory_ledger` (mutasi pra-P1-3) — proyeksinya tetap dipindah ke sen (tes 5).
Tanpa jaringan (mongomock).
"""
import asyncio
import secrets
from datetime import date, datetime
from zoneinfo import ZoneInfo

import mongomock_motor
import pytest

from core import db as core_db
from core import money, money_guard

A = {"id": "u-g19-a", "email": "g19-a@contoh.com", "full_name": "Pembuat G19", "outlet_ids": ["*"],
     "role_ids": ["r-g19"], "permissions": ["*"]}
B = {"id": "u-g19-b", "email": "g19-b@contoh.com", "full_name": "Penyetuju G19", "outlet_ids": ["*"],
     "role_ids": ["r-g19"], "permissions": ["*"]}
SUPER = {"id": "u-super", "email": "s@x", "full_name": "Super", "role_ids": ["r-super"], "permissions": ["*"],
         "outlet_ids": ["*"]}
FROZEN = datetime(2026, 12, 13, 10, 0, tzinfo=ZoneInfo("Asia/Jakarta"))


def run(c):
    return asyncio.run(c)


@pytest.fixture()
def mdb(monkeypatch, tmp_path):
    """mongomock MENTAH (tulisan langsung = melewati penjaga cermin); kode aplikasi lewat `get_db()` (terjaga)."""
    m = mongomock_motor.AsyncMongoMockClient()["p4_g19"]
    monkeypatch.setattr(core_db, "_db", m)
    monkeypatch.delenv(money_guard.ENV, raising=False)
    monkeypatch.delenv("IDEMPOTENCY_REQUIRED", raising=False)
    monkeypatch.setenv("UPLOAD_DIR", str(tmp_path))
    monkeypatch.setenv("STORAGE_BACKEND", "local")
    from core import clock, runtime_config
    from services import gl_mapping
    monkeypatch.setattr(clock, "now_local", lambda: FROZEN.astimezone(clock.TZ))
    runtime_config.invalidate()
    gl_mapping.invalidate_cache()
    return m


async def _raw_set(mdb, coll: str, flt: dict, upd: dict) -> None:
    """Rusak cermin LANGSUNG di database (bukan lewat aplikasi)."""
    r = await mdb[coll].update_many(flt, {"$set": upd})
    assert r.matched_count, (coll, flt)


async def _finance_base(mdb) -> dict:
    """COA + pemetaan GL + pengguna (SoD) + toko/vendor/item + rekening bank — sama dengan fixture F2/F4."""
    from seed import seed_production as sp
    from services import cash_bank_service as cb, gl_mapping
    await sp.init_production(email="owner@contoh.com", password="Aa1#" + secrets.token_urlsafe(12))
    await gl_mapping.ensure_default_accounts()
    gl_mapping.invalidate_cache()
    for c in ("PO", "GR"):
        if not await mdb.number_series.find_one({"code": c}):
            await mdb.number_series.insert_one({"id": "ns-" + c, "code": c, "format": c + "-{0000}", "padding": 4,
                                                "current_value": 0, "reset": "never", "deleted_at": None})
    await core_db.ensure_indexes()
    await mdb.roles.insert_one({"id": "r-g19", "code": "UJI_G19", "permissions": ["*"], "deleted_at": None})
    # pengguna fixture F2 (`f2._approved_pay`): izin menyetujui dinilai server dari peran (SEC-4)
    await mdb.roles.insert_one({"id": "r-mf2", "code": "UJI_MF2", "permissions": ["*"], "deleted_at": None})
    for u in (A, B):
        await mdb.users.insert_one({**u, "status": "active", "is_active": True, "deleted_at": None})
    await mdb.outlets.insert_one({"id": "o-1", "code": "T1", "name": "Toko Satu", "brand_id": "b-1", "active": True,
                                  "deleted_at": None})
    await mdb.vendors.insert_one({"id": "v-1", "code": "V1", "name": "PT Sayur Segar", "active": True,
                                  "deleted_at": None})
    await mdb.items.insert_one({"id": "beras", "code": "BRS", "name": "Beras", "unit_default": "kg", "active": True,
                                "deleted_at": None})
    coa = {c["code"]: c["id"] async for c in mdb.chart_of_accounts.find({"deleted_at": None}, {"code": 1, "id": 1})}
    bank = await cb.save_account({"code": "BCA-1", "name": "BCA Operasional", "type": "bank", "bank": "BCA",
                                  "account_number": "123", "gl_account_id": coa["1110"]}, user=A)
    return {"coa": coa, "bank": bank}


# ── 1. analitik CRM (crm_analytics_service: $avg/$max/proyeksi/sort cermin → sen) ──────────────────────────────────
def test_crm_analytics_reads_total_spend_and_amount_from_sen(mdb, monkeypatch):
    from seed import seed_crm_demo
    from services import crm_analytics_service as crm
    from tests import test_p3_money_f6 as f6
    monkeypatch.setattr(crm, "NOW", lambda: f6.FROZEN.astimezone(ZoneInfo("UTC")))
    monkeypatch.setattr(seed_crm_demo, "NOW", f6.FROZEN.astimezone(ZoneInfo("UTC")))
    monkeypatch.setattr(seed_crm_demo.pwd_context, "hash", lambda pw: "bcrypt-dinonaktifkan-di-tes")

    async def readers() -> dict:
        return {"crm_overview": await crm.overview(), "crm_top": await crm.top_customers(),
                "crm_top_visits": await crm.top_customers(sort_by="visit_count"), "crm_clv": await crm.clv(),
                "crm_rfm": await crm.rfm()}

    async def go():
        await f6._crm(mdb)          # produsen asli: seed demo CRM (build_demo) + create_customer + loyalty earn
        before = await readers()
        # keluaran normal = sidik angka dari kode SEBELUM konversi sen (golden F6)
        assert {k: f6._fingerprint(v) for k, v in before.items()} == {k: f6.GOLDEN[k] for k in before}
        # cermin dibalik urutannya (nilai & urutan berubah) — sen tetap
        async for c in mdb.customers.find({"total_spend_sen": {"$gt": 0}}):
            await _raw_set(mdb, "customers", {"_id": c["_id"]}, {"total_spend": 99_999_999.0 - c["total_spend"]})
        async for t in mdb.loyalty_transactions.find({"amount_sen": {"$gt": 0}}):
            await _raw_set(mdb, "loyalty_transactions", {"_id": t["_id"]}, {"amount": t["amount"] * 3 + 7.77})
        after = await readers()
        assert after == before
        assert [c["total_spend"] for c in after["crm_top"]] == sorted((c["total_spend"] for c in after["crm_top"]),
                                                                       reverse=True)
    run(go())


def test_crm_analytics_without_spend_returns_zero(mdb):
    """Tanpa belanja (pelanggan baru): `$group` kosong (mongomock mengembalikan baris `n=0`, `$max` None) → 0, bukan 400."""
    from services import crm_analytics_service as crm

    async def go():
        await mdb.customers.insert_one({"id": "c-0", "full_name": "Baru", "email": "b@x", "loyalty_tier": "bronze",
                                        **money.dual("total_spend", 0), "visit_count": 0})
        ov = await crm.overview()
        assert (ov["avg_clv"], ov["max_clv"], ov["avg_order_value"]) == (0, 0, 0)
        assert (await crm.clv())["histogram"] == []
    run(go())


# ── 2. status bayar GR (ap_settlement.refresh_gr_payment_status: $grand_total di $expr → grand_total_sen) ────────
def test_gr_payment_status_compares_against_grand_total_sen(mdb):
    from services import procurement_service as ps
    from services._finance.ap_settlement import apply_gr_payment, refresh_gr_payment_status

    async def status(gr_id):
        return (await mdb.goods_receipts.find_one({"id": gr_id}))["payment_status"]

    async def go():
        await _finance_base(mdb)
        gr = await ps.post_gr({"vendor_id": "v-1", "outlet_id": "o-1", "invoice_no": "INV-G19-1", "lines": [
            {"item_id": "beras", "item_name": "Beras", "qty_received": 3.3, "unit": "kg", "unit_cost": 14_100.07}]},
            user=A)
        db = core_db.get_db()
        doc = await mdb.goods_receipts.find_one({"id": gr["id"]})
        total_sen = doc["grand_total_sen"]
        assert doc["grand_total"] == money.cents_to_float(total_sen)
        await apply_gr_payment(db, gr_id=gr["id"], amount=money.cents_to_float(total_sen - 10_000),
                               payment_id="pay-g19-1")
        assert await status(gr["id"]) == "partial"
        # cermin grand_total dirusak jadi kecil: kode lama menganggap GR lunas; sen → tetap partial
        await _raw_set(mdb, "goods_receipts", {"id": gr["id"]}, {"grand_total": 1.0})
        await refresh_gr_payment_status(db, gr["id"], now="2026-12-13T03:00:00+00:00")
        assert await status(gr["id"]) == "partial"
        # cermin dirusak jadi besar: pelunasan tepat sisa sen → paid (kode lama: tetap partial)
        await _raw_set(mdb, "goods_receipts", {"id": gr["id"]}, {"grand_total": 9_999_999.0})
        await apply_gr_payment(db, gr_id=gr["id"], amount=100.0, payment_id="pay-g19-2")
        assert await status(gr["id"]) == "paid"
    run(go())


# ── 3. PAY yang diklaim payment run (payment_runs.run_claimed_pays: proyeksi wh_amount tanpa sen) ─────────────────
def test_run_claimed_pays_wh_amount_hydrated_from_sen(mdb):
    from services._finance import payment_runs as pr
    from tests import test_p3_money_f2 as f2

    async def go():
        ctx = await _finance_base(mdb)
        pays = [await f2._approved_pay(ctx, 500_000.55, wh_type="pph23", wh_rate=2),
                await f2._approved_pay(ctx, 250_000.1)]
        run_ = await pr.create_payment_run({"payment_date": "2026-12-05", "bank_account_id": ctx["bank"]["id"],
                                            "pay_ids": [p["id"] for p in pays]}, user=A)
        await pr.confirm_payment_run(run_["id"], user=A)
        await pr.post_payment_run(run_["id"], {}, user=B)
        before = sorted((await pr.run_claimed_pays(run_["id"])), key=lambda p: p["id"])
        assert sorted(p["wh_amount"] for p in before) == [0.0, 10_000.01]
        assert not any(k.endswith("_sen") for p in before for k in p), "bentuk keluaran tetap (tanpa *_sen)"
        await _raw_set(mdb, "payment_requests", {"payment_run_id": run_["id"]}, {"wh_amount": 7.77})
        after = sorted((await pr.run_claimed_pays(run_["id"])), key=lambda p: p["id"])
        assert after == before
    run(go())


# ── 4. migrasi satuan tarif PPh (data_migrations.withholding_rate_units: proyeksi amount/wh_amount tanpa sen) ─────
def test_withholding_rate_units_migration_reads_amounts_from_sen(mdb):
    from services._finance import payment_run_templates as prt
    from services.data_migrations import withholding_rate_units

    async def go():
        ctx = await _finance_base(mdb)
        tmpl = await prt.create_template({"name": "Sewa", "bank_account_id": ctx["bank"]["id"], "schedule_day": 5,
                                          "items": [{"payee_type": "vendor", "payee_id": "v-1", "amount": 250_000.1,
                                                     "description": f"Sewa {i}", "gl_debit_id": ctx["coa"]["5304"],
                                                     "wh_type": "pph23", "wh_rate": 2} for i in (1, 2)]}, user=A)
        applied = await prt.apply_template(tmpl["id"], {"payment_date": "2026-12-05"}, user=A)
        p1, p2 = applied["pr_ids"]
        # bentuk LAMA hasil tebakan satuan (P0-6 / L-04): tarif 0,5 % tersimpan sebagai pecahan 0,5 → PPh 50 %
        amount_sen = (await mdb.payment_requests.find_one({"id": p1}))["amount_sen"]
        assert amount_sen == 25_000_010
        legacy = {"wh_rate": 0.5, **money.dual("wh_amount", money.apply_rate(amount_sen, "0.5"))}
        for pid in (p1, p2):
            await _raw_set(mdb, "payment_requests", {"id": pid}, legacy)
        await _raw_set(mdb, "payment_requests", {"id": p2}, {"amount": 250_007.87})   # cermin basi (sen benar)
        res = await withholding_rate_units()
        assert res["payment_requests_fixed"] == 2, res        # kode lama: p2 dilewati (cermin ≠ tebakan)
        for pid in (p1, p2):
            d = await mdb.payment_requests.find_one({"id": pid})
            assert (d["wh_rate"], d["wh_rate_legacy"], d["wh_amount_sen"], d["wh_amount"]) == \
                (0.005, 0.5, 125_000, 1_250.0), pid          # 0,5 % × Rp 250.000,10 (dari sen) = Rp 1.250,00
    run(go())


# ── 5. migrasi buku persediaan (valuation.migrate_inventory_ledger: proyeksi total_value tanpa sen) ───────────────
def test_inventory_ledger_migration_legacy_value_from_total_value_sen(mdb):
    from services._inventory.valuation import migrate_inventory_ledger
    from services._money.spec import MARK, MONEY_SPEC

    async def go():
        # mutasi yang sudah ditandai backfill sen tetapi tanpa `total_cost` (pra-P1-3); cermin total_value basi
        mark = {MARK: MONEY_SPEC["inventory_movements"].version}
        await mdb.inventory_movements.insert_many([
            {"id": "m-in", "item_id": "beras", "outlet_id": "o-1", "movement_type": "receipt", "movement_date":
             "2026-12-01", "qty": 2, "unit_cost": 1.0, **money.dual("total_value", 123_456), "deleted_at": None, **mark},
            {"id": "m-out", "item_id": "beras", "outlet_id": "o-1", "movement_type": "issue", "movement_date":
             "2026-12-02", "qty": -1, "unit_cost": 1.0, **money.dual("total_value", 61_728), "deleted_at": None,
             **mark}])
        await _raw_set(mdb, "inventory_movements", {"id": "m-in"}, {"total_value": 5.0})
        res = await migrate_inventory_ledger()
        assert res["total_cost_filled"] == 2
        got = {d["id"]: (d["total_cost_sen"], d["total_cost"]) async for d in mdb.inventory_movements.find({})}
        assert got == {"m-in": (123_456, 1_234.56), "m-out": (-61_728, -617.28)}   # kode lama: m-in = 500 sen
        # idempoten: dokumen sudah ber-total_cost tidak disentuh lagi (filter money-ok `$exists`)
        assert (await migrate_inventory_ledger())["total_cost_filled"] == 0
    run(go())


# ── fixture impor cerdas (sama dengan tests/test_smart_import.py) ──────────────────────────────────────────────────
async def _si_seed(mdb) -> None:
    await mdb.roles.insert_one({"id": "r-super", "permissions": ["*"]})
    await mdb.outlets.insert_many([
        {"id": "o-lounge", "name": "The Lounge", "code": "LNG", "brand_id": "b1", "deleted_at": None},
        {"id": "o-bistro", "name": "The Bistro", "code": "BST", "brand_id": "b1", "deleted_at": None}])
    await mdb.payment_methods.insert_many([
        {"id": "pm-cash", "code": "CASH", "name": "Tunai", "type": "cash", "deleted_at": None},
        {"id": "pm-qris", "code": "QRIS", "name": "QRIS", "type": "qris", "deleted_at": None},
        {"id": "pm-card", "code": "CARD", "name": "Debit/Kredit", "type": "card", "deleted_at": None}])


# ── 6. rekonsiliasi AI payout (recon._sales_series: filter `payout $ne None` → payout_sen) ──────────────────────────
def test_recon_payout_series_reads_payout_sen(mdb):
    from services.ai_finance import recon
    from services.smart_import import service
    from tests import test_smart_import as si

    async def go():
        await _si_seed(mdb)
        b = await service.create_batch(SUPER, attachment_id=await si._attach(si._gofood_matching_moka), use_ai=False)
        await service.commit(b["id"], SUPER)
        txs = await mdb.sales_transactions.find({"channel": "GoFood"}).to_list(None)
        assert len(txs) == 2 and all(isinstance(t["payout_sen"], int) for t in txs)
        rng = (date(2026, 11, 15), date(2026, 11, 30))
        before = await recon._sales_series("payout", "GoFood", *rng)
        assert before["2026-11-21"]["payout"] == 76_000 + 96_000
        await _raw_set(mdb, "sales_transactions", {"channel": "GoFood"}, {"payout": None})
        after = await recon._sales_series("payout", "GoFood", *rng)
        assert after == before                     # kode lama: payout 0 (semua transaksi tersaring keluar)
    run(go())


# ── 7. impor cerdas: deteksi ganda delivery (proyeksi net/total) + bobot bucket item (proyeksi sales_lines.amount) ─
def test_smart_import_delivery_dedupe_and_item_buckets_read_sen(mdb):
    from services.smart_import import service
    from tests import smart_import_samples as smp
    from tests import test_smart_import as si

    async def go():
        await _si_seed(mdb)
        moka = await service.create_batch(SUPER, attachment_id=await si._attach(smp.moka_transactions), use_ai=False)
        await service.commit(moka["id"], SUPER)
        # cermin net/total transaksi POS dirusak → pesanan GoFood yang sama tetap dikenali "kemungkinan ganda"
        await _raw_set(mdb, "sales_transactions", {"source": moka["source"]}, {"net": 1.0, "total": 1.0})
        g = await service.create_batch(SUPER, attachment_id=await si._attach(si._gofood_matching_moka), use_ai=False)
        dups = [t for t in g["preview"] if t["dup"]]
        assert len(dups) == 1 and "kemungkinan ganda" in dups[0]["dup"]      # kode lama: 0 (selisih nominal)

        items = await service.create_batch(SUPER, attachment_id=await si._attach(smp.moka_items), use_ai=False,
                                           options={"outlet_id": "o-bistro"})
        await service.commit(items["id"], SUPER)
        db = core_db.get_db()

        async def buckets():
            rows = await db.sales_transactions.find({"batch_id": items["id"], "deleted_at": None},
                                                    {"_id": 0}).to_list(None)
            await service._attach_items(rows)
            return {x["bucket"]: x["amount"] for x in service.build_recap(rows, {})["revenue_buckets"]}
        before = await buckets()
        assert before == {"beverage": 30_000 + 67_500, "food": 90_000 + 40_000}
        await _raw_set(mdb, "sales_lines", {"batch_id": items["id"], "bucket": "beverage"}, {"amount": 0.0})
        assert await buckets() == before            # kode lama: bobot minuman 0 → semua ke food
    run(go())


# ── 8. rollback impor piutang awal (records.rollback: kesamaan paid_amount → paid_amount_sen) ─────────────────────
def test_smart_import_rollback_opening_ar_uses_paid_amount_sen(mdb):
    from services.smart_import import service
    from tests import test_smart_import_records as rec

    async def go():
        await mdb.roles.insert_one({"id": "r-super", "permissions": ["*"]})
        await mdb.users.insert_one({**SUPER, "status": "active", "deleted_at": None})
        await mdb.outlets.insert_one({"id": "o1", "name": "The Lounge", "brand_id": "b1", "deleted_at": None})
        await mdb.ar_customers.insert_one({"id": "c1", "code": "C-1", "name": "PT Mitra Boga", "deleted_at": None})
        coa = [("1101", "Kas", "asset", "cash_on_hand"), ("1130", "Piutang Usaha", "asset", "ar_receivable"),
               ("3100", "Laba Ditahan", "equity", "retained_earnings")]
        await mdb.chart_of_accounts.insert_many([{"id": f"c{c}", "code": c, "name": n, "type": t, "is_postable": True,
                                                  "active": True, "deleted_at": None} for c, n, t, _ in coa])
        await mdb.system_settings.insert_one({"key": "gl_mapping", "value": {lg: f"c{c}" for c, _, _, lg in coa}})
        await mdb.number_series.insert_many([{"code": c, "prefix": c, "padding": 5, "reset": "monthly",
                                              "current_value": 0, "format": c + "-{YY}{MM}-{0000}", "active": True}
                                             for c in ("JE", "JER")])
        ar = await rec._batch("piutang_awal.csv", "Pelanggan;No Invoice;Tanggal;Sisa Piutang\n"
                                                  "PT Mitra Boga;AR-9;2026-10-01;3.000.000\n"
                                                  "PT Mitra Boga;AR-10;2026-10-02;1.000.000\n", target="opening_ar")
        await service.commit(ar["id"], SUPER)
        assert await mdb.ar_invoices.count_documents({"paid_amount_sen": 0, "paid_amount": 0}) == 2
        # AR-9: cermin basi (belum ada pelunasan di sen). Penghalang rollback (`_rollback_blockers`) sudah membaca
        # `paid_amount_sen` → rollback jalan; penghapusan kini memakai kriteria yang sama → kedua piutang dibatalkan.
        # Kode lama (cermin): AR-9 tertinggal hidup padahal rollback dilaporkan sukses.
        await _raw_set(mdb, "ar_invoices", {"invoice_no": "AR-9"}, {"paid_amount": 5.0})
        out = (await service.rollback(ar["id"], SUPER))["rollback"]
        assert out["piutang"] == 2
        assert await mdb.ar_invoices.count_documents({"deleted_at": None}) == 0
    run(go())


# ── 9. seed demo HR (seed_hr_demo.backfill_daily_sales_service_charge: $in/$exists service_charge → sen) ──────────
def test_seed_service_charge_backfill_reads_service_charge_sen(mdb):
    from seed.seed_hr_demo import backfill_daily_sales_service_charge
    from services import outlet_service

    async def draft(oid: str, sc: float) -> dict:
        return await outlet_service.upsert_daily_sales_draft({
            "outlet_id": oid, "sales_date": "2026-11-01", "transaction_count": 1, "service_charge": sc,
            "tax_amount": 0, "channels": [{"channel": "Dine-in", "gross": 200_000, "discount": 0, "net": 200_000}],
            "revenue_buckets": [{"bucket": "food", "amount": 200_000}],
            "payment_breakdown": [{"payment_method_id": "pm-cash", "amount": 200_000 + sc}]}, user=SUPER)

    async def go():
        await _si_seed(mdb)
        zero, filled = await draft("o-lounge", 0), await draft("o-bistro", 10_000)
        await _raw_set(mdb, "daily_sales", {}, {"status": "validated"})
        assert (await mdb.daily_sales.find_one({"id": zero["id"]}))["service_charge_sen"] == 0
        # cermin basi: SC 0 di sen tetapi cermin terisi; SC terisi di sen tetapi cermin 0
        await _raw_set(mdb, "daily_sales", {"id": zero["id"]}, {"service_charge": 777.0})
        await _raw_set(mdb, "daily_sales", {"id": filled["id"]}, {"service_charge": 0.0})
        assert await backfill_daily_sales_service_charge(core_db.get_db()) == 1      # kode lama: hanya `filled`
        got = {d["id"]: d["service_charge_sen"] async for d in mdb.daily_sales.find({})}
        assert got == {zero["id"]: 1_000_000, filled["id"]: 1_000_000}   # 5 % × Rp 200.000 (dari sen); SC lama utuh
        # dokumen lama TANPA *_sen (belum di-backfill) dengan SC terisi → tidak ditimpa (perilaku filter cermin dulu)
        await mdb.daily_sales.update_one({"id": zero["id"]}, {"$set": {"service_charge": 2_500.0},
                                                              "$unset": {"service_charge_sen": ""}})
        await _raw_set(mdb, "daily_sales", {"id": filled["id"]}, money.dual("service_charge", 0))
        assert await backfill_daily_sales_service_charge(core_db.get_db()) == 1
        legacy = await mdb.daily_sales.find_one({"id": zero["id"]})
        assert legacy["service_charge"] == 2_500.0 and "service_charge_sen" not in legacy
    run(go())


def test_g19_gate_is_zero():
    """Gerbang G19 = 0 (baseline diperbarui) — situs baru yang membaca cermin langsung gagal di CI."""
    import importlib.util
    import os
    path = os.path.join(os.path.dirname(__file__), "..", "..", "scripts", "audit_data", "gates.py")
    spec = importlib.util.spec_from_file_location("gates_g19", path)
    gates = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(gates)
    assert gates.g19() == []
