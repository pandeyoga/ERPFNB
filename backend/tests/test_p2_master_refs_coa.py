"""P2-3 — rujukan master, klasifikasi COA, JE manual & jurnal berulang, katalog harga vendor (audit data 2026-12-12:
L-42, L-47, lanjutan S-21; kueri/rincian E-32, A1-15, E-33, A1-16, E-36, A1-19, E-51, A2-21, R6-03).

- Rujukan (E-32 / A1-15 / R6-03): dokumen & master hanya boleh merujuk master yang ADA dan AKTIF (PO → vendor/toko/item,
  Payment → metode bayar/rekening); master yang masih dirujuk dokumen/master aktif tidak bisa dihapus (RESTRICT).
- COA (A1-19): akun wajib berjenis sah & bersaldo normal Dr/Cr; induk harus akun header satu kelompok; migrasi akun lama
  hanya dari kode standar/induk, sisanya dilaporkan; akun neraca tidak pernah masuk laba rugi.
- JE manual (E-33 / A1-16): seimbang persis dalam sen, akun aktif/postable/berjenis sah, akun kontrol buku pembantu hanya
  dengan izin khusus, auto-reverse divalidasi sebelum menulis, tercatat di audit_log.
- Jurnal berulang (E-36): satu jurnal per (template, periode) lewat kunci unik `source_id`, bukan cek-lalu-tulis.
- Katalog harga vendor (L-47 / E-51 / A2-21): satu baris per (vendor, item, satuan); PO batal tidak meninggalkan harga.

Data dibuat lewat produsen asli (seed produksi + pemetaan akun, router Master Data, `procurement_service`,
`payment_service`, `recurring_journal_service`, `vendor_item_service`). Tanpa jaringan (mongomock).
"""
import asyncio
import secrets
from datetime import date

import mongomock_motor
import pytest

from core import db as core_db
from core.exceptions import ConflictError, ValidationError
from tests.race import race, yield_db_ops

ADMIN = {"id": "u-adm", "email": "adm@contoh.com", "full_name": "Admin Uji", "outlet_ids": ["*"], "role_ids": ["r-uji"],
         "permissions": ["*"]}
AKT = {"id": "u-akt", "email": "akt@contoh.com", "full_name": "Akuntan", "outlet_ids": ["*"], "role_ids": [],
       "permissions": ["finance.journal_entry.create"]}
KEDUA = {**ADMIN, "id": "u-kedua", "email": "kedua@contoh.com", "full_name": "Orang Kedua"}


def run(c):
    return asyncio.run(c)


@pytest.fixture()
def db(monkeypatch):
    mdb = mongomock_motor.AsyncMongoMockClient()["p2_master_refs"]
    monkeypatch.setattr(core_db, "_db", mdb)
    from core import runtime_config
    runtime_config.invalidate()
    from services import gl_mapping
    gl_mapping.invalidate_cache()
    return mdb


async def _seed(db) -> dict:
    """COA & pemetaan akun produksi + pengguna admin + toko/vendor/item aktif. Mengembalikan {kode COA: id}."""
    from seed import seed_production as sp
    from services import gl_mapping
    await sp.init_production(email="owner@contoh.com", password="Aa1#" + secrets.token_urlsafe(12))
    await gl_mapping.ensure_default_accounts()
    gl_mapping.invalidate_cache()
    await db.roles.insert_one({"id": "r-uji", "code": "UJI_SEMUA", "permissions": ["*"], "deleted_at": None})
    await db.users.insert_one({**{k: v for k, v in ADMIN.items() if k != "permissions"}, "status": "active",
                               "is_active": True, "deleted_at": None})
    await db.outlets.insert_one({"id": "o-1", "code": "T1", "name": "Toko Satu", "active": True, "deleted_at": None})
    await db.vendors.insert_many([
        {"id": "v-1", "code": "V1", "name": "PT Sayur Segar", "active": True, "deleted_at": None},
        {"id": "v-off", "code": "V9", "name": "CV Tutup", "active": False, "deleted_at": None}])
    await db.items.insert_one({"id": "i-1", "code": "TPG", "name": "Tepung Terigu", "unit_default": "kg",
                               "active": True, "deleted_at": None})
    return {c["code"]: c["id"] async for c in db.chart_of_accounts.find({"deleted_at": None}, {"code": 1, "id": 1})}


def _month(offset: int) -> str:
    from core.clock import today_local
    t = today_local()
    idx = t.year * 12 + (t.month - 1) + offset
    return date(idx // 12, idx % 12 + 1, 1).isoformat()


def _je(lines, **kw) -> dict:
    return {"entry_date": kw.pop("entry_date", None) or _month(0), "description": "Uji", "lines": lines, **kw}


async def _code(fn) -> str:
    try:
        await fn
    except (ValidationError, ConflictError) as e:
        return e.code
    return "OK"


# ── JE manual (E-33 / A1-16) ──────────────────────────────────────────────────────────────────────────────────────────
def test_manual_journal_rules(db):
    """Dulu: selisih 1 sen lolos (toleransi float ± 0,01), akun nonaktif/berjenis bebas lolos, akun kontrol hutang bisa
    digeser tanpa dokumen pembantu, tidak ada jejak audit."""
    from services import gl_mapping
    from services._finance.journals import post_manual_journal

    async def go():
        coa = await _seed(db)
        bank, listrik, gas, bbm = coa["1110"], coa["5302"], coa["5303"], coa["5304"]
        ok = [{"coa_id": listrik, "dr": 100_000, "cr": 0}, {"coa_id": bank, "dr": 0, "cr": 100_000}]

        one_cent_off = [{"coa_id": listrik, "dr": 10, "cr": 0}, {"coa_id": bank, "dr": 0, "cr": 5},
                        {"coa_id": bank, "dr": 0, "cr": 4.99}]
        assert await _code(post_manual_journal(_je(one_cent_off), user=AKT, sod_exempt="data uji")) == "JE_UNBALANCED"

        await db.chart_of_accounts.update_one({"id": gas}, {"$set": {"active": False}})
        assert await _code(post_manual_journal(_je([{**ok[0], "coa_id": gas}, ok[1]]), user=AKT, sod_exempt="data uji")) == "REF_INACTIVE"
        await db.chart_of_accounts.update_one({"id": bbm}, {"$set": {"type": "lainnya"}})
        assert await _code(post_manual_journal(_je([{**ok[0], "coa_id": bbm}, ok[1]]), user=AKT, sod_exempt="data uji")) == "COA_UNCLASSIFIED"
        assert await _code(post_manual_journal(_je([{**ok[0], "coa_id": coa["5300"]}, ok[1]]), user=AKT, sod_exempt="data uji")) \
            == "COA_NOT_POSTABLE"

        ap = await gl_mapping.resolve("accounts_payable")
        to_ap = [{"coa_id": ap, "dr": 50_000, "cr": 0}, {"coa_id": bank, "dr": 0, "cr": 50_000}]
        assert await _code(post_manual_journal(_je(to_ap), user=AKT, sod_exempt="data uji")) == "COA_CONTROL_ACCOUNT"
        assert await db.journal_entries.count_documents({}) == 0
        koreksi = {**AKT, "permissions": [*AKT["permissions"], "finance.journal_entry.control_account"]}
        je_ap = await post_manual_journal(_je(to_ap), user=koreksi, sod_exempt="data uji")

        je = await post_manual_journal(_je(ok), user=AKT, sod_exempt="data uji")
        assert je["total_dr"] == je["total_cr"] == 100_000
        logs = {a["entity_id"]: a["action"] async for a in db.audit_log.find({"entity_type": "journal_entry"})}
        assert logs == {je_ap["id"]: "post_manual", je["id"]: "post_manual"}

    run(go())


def test_auto_reverse_validated_before_writing(db):
    """A1-16: jurnal bulan depan + auto-reverse (pembalik 2 bulan ke depan, di luar batas tanggal) dulu menyimpan jurnal
    asli lalu gagal membuat pembalik → akrual tanpa pembalik. Kini ditolak tanpa satu jurnal pun tersimpan."""
    from services._finance.journals import post_manual_journal

    async def go():
        coa = await _seed(db)
        lines = [{"coa_id": coa["5302"], "dr": 75_000, "cr": 0}, {"coa_id": coa["2150"], "dr": 0, "cr": 75_000}]
        with pytest.raises(ValidationError):
            await post_manual_journal(_je(lines, entry_date=_month(1), auto_reverse=True), user=AKT, sod_exempt="data uji")
        assert await db.journal_entries.count_documents({}) == 0
        je = await post_manual_journal(_je(lines, auto_reverse=True), user=AKT, sod_exempt="data uji")   # bulan ini → pembalik bulan depan
        rev = await db.journal_entries.find_one({"id": je["reversal_je_id"]})
        assert je["reversed"] and rev["entry_date"] == _month(1)
        assert await db.audit_log.count_documents({"entity_id": je["id"], "action": "reverse"}) == 1

    run(go())


# ── Jurnal berulang (E-36) ────────────────────────────────────────────────────────────────────────────────────────────
async def _template(coa: dict, **kw) -> dict:
    from services import recurring_journal_service as rj
    return await _setujui(await rj.save_template({"name": "Sewa toko", "frequency": "monthly", "day": 5, "start_date": _month(-1),
                                   "lines": [{"coa_id": coa["5304"], "dr": 2_000_000, "cr": 0},
                                             {"coa_id": coa["2150"], "dr": 0, "cr": 2_000_000}], **kw}, user=ADMIN))


async def _setujui(t: dict) -> dict:
    """SEC-1: templat baru/diubah diposting sesudah disetujui orang kedua."""
    from services import recurring_journal_service as rj
    return await rj.approve_template(t["id"], user=KEDUA, rev=t["content_rev"])


def test_recurring_one_journal_per_period_after_schedule_change(db):
    """E-36: tanggal posting diganti (5 → 20) setelah periode itu terposting dulu memposting bulan yang sama dua kali.
    Kini kunci `recurring:<template>:<YYYY-MM>` → jurnal yang sudah ada dikembalikan, jadwal maju ke bulan berikut."""
    from services import recurring_journal_service as rj

    async def go():
        coa = await _seed(db)
        t = await _template(coa)
        first = await rj.run_now(t["id"], user=ADMIN)
        assert first["date"] == _month(-1)[:8] + "05"
        await _setujui(await rj.save_template({"day": 20}, user=ADMIN, tid=t["id"]))
        again = await rj.run_now(t["id"], user=ADMIN)
        assert again["je_id"] == first["je_id"] and again["replayed"]
        assert await db.journal_entries.count_documents({"recurring_id": t["id"]}) == 1
        tpl = again["template"]
        assert tpl["next_run_date"] == _month(0)[:8] + "20" and tpl["run_count"] == 1

    run(go())


def test_recurring_failed_post_leaves_no_journal_and_retries_once(db):
    """E-36: galat SETELAH jurnal tersimpan (dulu: auto-reverse di luar batas tanggal) mengembalikan jadwal → run
    berikutnya memposting lagi → jurnal ganda. Kini tidak ada jurnal setengah jadi; galat dicatat, jadwal tidak maju."""
    from services import recurring_journal_service as rj

    async def go():
        coa = await _seed(db)
        t = await _template(coa, start_date=_month(1), day=1, auto_reverse=True)
        for _ in range(2):     # lewat job harian: tombol "Posting sekarang" menolak jadwal bulan depan (tests/test_uat_o.py)
            assert (await rj.run_due(today=_month(1))) == {"posted": 0, "failed": 1}
        with pytest.raises(ValidationError, match="belum tiba"):
            await rj.run_now(t["id"], user=ADMIN)
        assert await db.journal_entries.count_documents({}) == 0
        tpl = await rj.get_template(t["id"])
        assert tpl["next_run_date"] == _month(1) and tpl["last_error"] and tpl["run_count"] == 0

    run(go())


def test_recurring_key_is_unique_under_concurrency(db, monkeypatch):
    """E-36: dua posting bersamaan untuk (template, periode) yang sama → satu jurnal (index unik `je_source_unique_partial`),
    yang kalah mendapat jurnal pemenang (`replayed`)."""
    from services._finance.journals import post_manual_journal

    async def go():
        coa = await _seed(db)
        await core_db.ensure_indexes()
        lines = [{"coa_id": coa["5304"], "dr": 10_000, "cr": 0}, {"coa_id": coa["2150"], "dr": 0, "cr": 10_000}]
        yield_db_ops(monkeypatch)
        ok, errs = await race(*(post_manual_journal(_je(lines), user=AKT, source_key="recurring:t-1:2026-11",
                                                    sod_exempt="data uji")
                                for _ in range(3)))
        assert not errs and len({r["id"] for r in ok}) == 1
        assert await db.journal_entries.count_documents({"source_id": "recurring:t-1:2026-11"}) == 1

    run(go())


# ── COA (A1-19) ───────────────────────────────────────────────────────────────────────────────────────────────────────
def test_coa_master_requires_classification(db):
    """A1-19: akun baru dulu boleh tanpa jenis / jenis bebas / saldo normal bebas / induk akun postable lain kelompok."""
    from routers import master

    async def go():
        coa = await _seed(db)
        new = {"code": "5399", "name": "Beban Lain Toko"}

        async def create(**kw):
            return await _code(master.create_entity("chart-of-accounts", {**new, **kw}, user=ADMIN))

        assert await create() == "COA_TYPE_INVALID"
        assert await create(type="misc") == "COA_TYPE_INVALID"
        assert await create(type="expense", normal_balance="kiri") == "COA_NORMAL_BALANCE_INVALID"
        assert await create(type="expense", parent_id=coa["5301"]) == "COA_PARENT_NOT_HEADER"
        assert await create(type="expense", parent_id=coa["1100"]) == "COA_PARENT_GROUP"
        assert await create(type="Beban", parent_id=coa["5300"]) == "OK"
        acc = await db.chart_of_accounts.find_one({"code": "5399"})
        assert (acc["type"], acc["normal_balance"], acc["is_postable"]) == ("expense", "Dr", True)

    run(go())


def test_legacy_accounts_classified_from_standard_codes_only(db):
    """A1-19: migrasi idempoten — jenis dinormalkan / diambil dari kode standar / diwarisi dari induk; akun yang tidak
    bisa dipastikan DILAPORKAN, tidak ditebak dari nama."""
    from services.coa_classification import classify_legacy_accounts

    async def go():
        await db.chart_of_accounts.insert_many([
            {"id": "a", "code": "1101", "name": "Kas", "type": "Asset", "normal_balance": "debit", "deleted_at": None},
            {"id": "b", "code": "5302", "name": "Listrik", "type": None, "deleted_at": None},
            {"id": "h", "code": "9000", "name": "Header Custom", "type": "beban", "is_postable": False,
             "deleted_at": None},
            {"id": "c", "code": "9100", "name": "Custom", "type": "", "parent_id": "h", "deleted_at": None},
            {"id": "d", "code": "8888", "name": "Beban Misterius", "type": "lainnya", "deleted_at": None}])
        r = await classify_legacy_accounts()
        got = {d["id"]: (d.get("type"), d.get("normal_balance")) async for d in db.chart_of_accounts.find({})}
        assert got == {"a": ("asset", "Dr"), "b": ("expense", "Dr"), "h": ("expense", "Dr"), "c": ("expense", "Dr"),
                       "d": ("lainnya", None)}
        assert r["updated"] == 4 and [u["code"] for u in r["unresolved"]] == ["8888"]
        assert (await classify_legacy_accounts())["updated"] == 0

    run(go())


def test_balance_sheet_accounts_never_in_profit_and_loss():
    """A1-19: akun aset berkategori "Biaya dibayar di muka" dulu masuk beban laba rugi (dicocokkan dari kategori)."""
    from services._finance.reports import pl_section
    assert pl_section({"type": "asset", "category": "Biaya Dibayar di Muka"}) is None
    assert pl_section({"type": "liability", "category": "Pendapatan diterima di muka"}) is None
    assert pl_section({"type": "expense", "category": "Operasional"}) == "expense"
    assert pl_section({"type": "revenue"}) == "revenue"


# ── Rujukan master (E-32 / A1-15 / R6-03) ────────────────────────────────────────────────────────────────────────────
def test_documents_must_reference_active_masters(db):
    """E-32: PO ke vendor nonaktif / item tak dikenal & Payment ke metode bayar tak dikenal dulu tersimpan."""
    from services import gl_mapping, payment_service, procurement_service as ps

    async def go():
        await _seed(db)
        line = {"item_id": "i-1", "item_name": "Tepung", "unit": "kg", "qty": 5, "unit_cost": 12_000}
        po = {"vendor_id": "v-1", "outlet_id": "o-1", "lines": [line]}
        assert await _code(ps.create_po({**po, "vendor_id": "v-off"}, user=ADMIN)) == "REF_INACTIVE"
        assert await _code(ps.create_po({**po, "lines": [{**line, "item_id": "i-x"}]}, user=ADMIN)) == "REF_NOT_FOUND"
        assert await _code(ps.create_po({**po, "outlet_id": "o-x"}, user=ADMIN)) == "REF_NOT_FOUND"
        assert await db.purchase_orders.count_documents({}) == 0
        pay = {"payee_type": "vendor", "payee_id": "v-1", "amount": 10_000, "description": "Bayar",
               "gl_debit_id": await gl_mapping.resolve("accounts_payable"), "payment_method_id": "pm-x"}
        assert await _code(payment_service.create_payment(pay, user=ADMIN)) == "REF_NOT_FOUND"
        assert await db.payment_requests.count_documents({}) == 0

    run(go())


def test_master_in_use_cannot_be_deleted(db):
    """R6-03 / A1-15: hapus akun yang dipetakan (piutang usaha), toko dengan PO aktif, kategori yang masih punya item
    dulu berhasil → jurnal otomatis/PO/item merujuk master yang hilang. Kini 409 MASTER_IN_USE; master bebas tetap bisa."""
    from routers import master
    from services import gl_mapping, procurement_service as ps

    async def go():
        await _seed(db)
        ar = await gl_mapping.resolve("ar_receivable")
        await ps.create_po({"vendor_id": "v-1", "outlet_id": "o-1", "lines": [
            {"item_id": "i-1", "item_name": "Tepung", "unit": "kg", "qty": 5, "unit_cost": 12_000}]}, user=ADMIN)
        await db.categories.insert_many([{"id": "k-1", "code": "BB", "name": "Bahan Baku", "deleted_at": None},
                                         {"id": "k-2", "code": "LN", "name": "Lain", "deleted_at": None}])
        await db.items.update_one({"id": "i-1"}, {"$set": {"category_id": "k-1"}})
        for entity, id_ in (("chart-of-accounts", ar), ("outlets", "o-1"), ("categories", "k-1")):
            assert await _code(master.delete_entity(entity, id_, user=ADMIN)) == "MASTER_IN_USE", entity
        assert await _code(master.delete_entity("categories", "k-2", user=ADMIN)) == "OK"

    run(go())


# ── Katalog harga vendor (L-47 / E-51 / A2-21) ───────────────────────────────────────────────────────────────────────
def test_vendor_item_upsert_is_atomic(db, monkeypatch):
    """E-51: cari-lalu-sisip bersamaan dulu membuat dua baris katalog untuk (vendor, item, satuan) yang sama."""
    from services import vendor_item_service as vis

    async def go():
        await core_db.ensure_indexes()
        yield_db_ops(monkeypatch)
        ok, errs = await race(*(vis.upsert_vendor_item("v-1", "i-1", "kg", 12_000 + n, source="gr", qty=1)
                                for n in range(3)))
        assert not errs
        rows = await db.vendor_items.find({}).to_list(None)
        assert len(rows) == 1 and rows[0]["total_gr_qty"] == 3

    run(go())


def test_cancelled_po_leaves_no_price_in_vendor_catalog(db):
    """L-47: PO terkirim lalu dibatalkan dulu meninggalkan harga PO sebagai "harga terakhir" vendor (dan baris katalog
    yang lahir dari PO itu). Kini harga dikembalikan, riwayatnya `voided`, baris yang lahir dari PO itu dihapus."""
    from services import procurement_service as ps, vendor_item_service as vis

    async def go():
        await _seed(db)
        await db.items.insert_one({"id": "i-2", "code": "GLA", "name": "Gula", "unit_default": "kg", "active": True,
                                   "deleted_at": None})
        await vis.upsert_vendor_item("v-1", "i-1", "kg", 10_000, source="manual", user_id=ADMIN["id"])
        po = await ps.create_po({"vendor_id": "v-1", "outlet_id": "o-1", "lines": [
            {"item_id": "i-1", "item_name": "Tepung", "unit": "kg", "qty": 5, "unit_cost": 15_000},
            {"item_id": "i-2", "item_name": "Gula", "unit": "kg", "qty": 2, "unit_cost": 18_000}]}, user=ADMIN)
        await ps.send_po(po["id"], user=ADMIN)
        assert (await vis.latest_prices(["i-1", "i-2"]))["i-1"]["price"] == 15_000
        await ps.cancel_po(po["id"], user=ADMIN, reason="Salah harga")
        row = await db.vendor_items.find_one({"vendor_id": "v-1", "item_id": "i-1"})
        assert (row["current_price"], row["price_source"], row["total_po_qty"]) == (10_000, "manual", 0)
        assert await db.vendor_items.count_documents({"item_id": "i-2"}) == 0
        latest = await vis.latest_prices(["i-1", "i-2"])
        assert latest["i-1"]["price"] == 10_000 and "i-2" not in latest

    run(go())


def test_mark_unavailable_applies_to_every_unit(db):
    """A2-21: tandai tidak tersedia tanpa satuan dulu hanya mengubah SATU baris acak (kg) — baris satuan lain (sak)
    tetap "tersedia" dan tetap disarankan."""
    from services import vendor_item_service as vis

    async def go():
        await vis.upsert_vendor_item("v-1", "i-1", "kg", 12_000, source="gr", qty=1)
        await vis.upsert_vendor_item("v-1", "i-1", "sak", 300_000, source="gr", qty=1)
        await vis.mark_unavailable("v-1", "i-1", user=ADMIN)
        assert {r["availability_status"] async for r in db.vendor_items.find({})} == {"unavailable"}
        await vis.mark_available("v-1", "i-1", user=ADMIN, unit="sak")
        got = {r["unit"]: r["availability_status"] async for r in db.vendor_items.find({})}
        assert got == {"kg": "unavailable", "sak": "available"}

    run(go())
