"""P2-1 (audit data 2026-12-12): helper stempel waktu + migrasi format lama (L-37 sisa / E-59, KTR-TANGGAL; L-40 / E-74)
dan buku migrasi `schema_migrations` (L-58 / R1-18). Tanpa jaringan.

Dulu: stempel waktu ditulis naif/BSON/ber-Z bercampur dengan teks UTC ber-offset (perbandingan & urutan teks salah),
tanggal bisnis diturunkan dari UTC (dashboard, tanggal jurnal voucher/kasbon), baris jurnal otomatis tanpa `coa_code`,
dan migrasi boot mengubah buku besar tanpa catatan.
"""
import asyncio
from datetime import date, datetime, timedelta, timezone

import mongomock_motor
import pytest

from core import clock
from core import db as core_db

# 1 Desember 2026 00:30 WIB = 30 November 2026 17:30 UTC
WIB_0030 = datetime(2026, 11, 30, 17, 30, tzinfo=timezone.utc)
CANON = r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(\.\d{1,6})?\+00:00$"


def run(c):
    return asyncio.run(c)


@pytest.fixture()
def db(monkeypatch):
    mdb = mongomock_motor.AsyncMongoMockClient()["p2_time"]
    monkeypatch.setattr(core_db, "_db", mdb)
    from core import runtime_config
    runtime_config.invalidate()
    from services import gl_mapping
    gl_mapping.invalidate_cache()
    return mdb


@pytest.fixture()
def frozen(monkeypatch):
    """Jam bisnis dibekukan di 1 Des 2026 00:30 WIB (sumber jam tunggal core.clock)."""
    def fake_now():
        return WIB_0030.astimezone(clock.TZ)
    monkeypatch.setattr(clock, "now_local", fake_now)
    from utils import number_series
    monkeypatch.setattr(number_series, "now_local", fake_now)
    return fake_now


# ── helper stempel waktu (core/clock.py) ────────────────────────────────────────────────────────────────────────
@pytest.mark.parametrize("value,expected", [
    ("2026-11-30T17:30:00+00:00", "2026-11-30T17:30:00+00:00"),
    ("2026-11-30T17:30:00Z", "2026-11-30T17:30:00+00:00"),
    ("2026-12-01T00:30:00+07:00", "2026-11-30T17:30:00+00:00"),        # offset lain → UTC (instan sama)
    ("2026-11-30T17:30:00.250000", "2026-11-30T17:30:00.250000+00:00"),  # naif (jam server) = UTC
    ("2026-11-30 17:30:00", "2026-11-30T17:30:00+00:00"),
    (datetime(2026, 11, 30, 17, 30), "2026-11-30T17:30:00+00:00"),       # BSON Date dari pymongo (naif UTC)
    ("2026-11-30", None), ("bukan", None), (None, None), ("", None),
])
def test_to_utc_iso(value, expected):
    assert clock.to_utc_iso(value) == expected


def test_now_iso_kanonik_dan_batas_hari_bisnis():
    import re
    assert re.match(CANON, clock.now_iso())
    assert clock.now_utc().tzinfo is not None
    assert clock.business_day_bounds("2026-12-01") == ("2026-11-30T17:00:00+00:00", "2026-12-01T17:00:00+00:00")
    assert clock.local_date_str(clock.as_utc(datetime(2026, 11, 30, 18, 0))) == "2026-12-01"
    assert clock.local_date_str("2026-11-30T18:00:00Z") == "2026-12-01"


def test_serialize_bson_date_naif_ber_offset_utc():
    """Dulu `2026-11-30T17:30:00` (tanpa zona) → browser menganggapnya waktu lokal (bergeser 7 jam di WIB)."""
    assert core_db.serialize({"_id": 1, "at": datetime(2026, 11, 30, 17, 30)}) == {"at": "2026-11-30T17:30:00+00:00"}
    assert core_db.serialize({"at": WIB_0030}) == {"at": "2026-11-30T17:30:00+00:00"}


# ── buku migrasi (core/migrations.py) ───────────────────────────────────────────────────────────────────────────
def test_boot_dua_kali_satu_entri_hitungan_nol_kedua_kalinya(db):
    """R1-18: unify_journal_schema (update_many atas journal_entries tiap boot) kini tercatat — kapan & berapa."""
    from core.migrations import run_migration
    from services.data_migrations import unify_journal_schema

    async def go():
        await db.journal_entries.insert_many([{"id": "j1", "je_number": "JE-1", "doc_no": None},
                                              {"id": "j2", "doc_no": "JAE-2", "je_number": ""}])
        r1 = await run_migration("unify_journal_schema", unify_journal_schema)
        assert r1 == {"doc_no": 1, "je_number": 1, "outlet_id": 0}
        r2 = await run_migration("unify_journal_schema", unify_journal_schema)
        assert r2 == {"doc_no": 0, "je_number": 0, "outlet_id": 0}
        docs = await db.schema_migrations.find({}).to_list(None)
        assert len(docs) == 1
        d = docs[0]
        assert d["_id"] == d["migration_id"] == "unify_journal_schema" and d["runs"] == 2
        assert d["status"] == "applied" and d["last_changed"] == 0 and d["lock_owner"] is None
        assert isinstance(d["last_finished_at"], datetime)          # koleksi baru: BSON Date (KP-27)
        assert [h["changed"] for h in d["history"]] == [2]           # hanya run yang mengubah data masuk riwayat
    run(go())


def test_hitungan_berubah_mengabaikan_kunci_laporan():
    """Laporan berulang (dilewati, kembar, galat) bukan "dokumen berubah" — boot kedua tetap 0."""
    from core.migrations import changed_count
    assert changed_count({"encrypted": 0, "skipped": 4, "errors": 0}) == 0
    assert changed_count({"phone_key_backfilled": 2, "duplicate_phone_groups": 1}) == 2
    assert changed_count({"changed": 3, "skipped_period": 9, "per_collection": {"x": {"docs": 3}}}) == 3
    assert (changed_count(5), changed_count(None), changed_count(["a", "b"]), changed_count(True)) == (5, 0, 2, 0)


def test_galat_dicatat_lalu_dilempar_ulang(db):
    from core.migrations import run_migration

    async def boom():
        raise RuntimeError("rusak")

    async def go():
        with pytest.raises(RuntimeError):
            await run_migration("m_gagal", boom)
        d = await db.schema_migrations.find_one({"_id": "m_gagal"})
        assert d["status"] == "failed" and "rusak" in d["last_error"] and d["lock_owner"] is None
        assert d["history"][-1]["status"] == "failed"
    run(go())


def test_mode_once_per_versi(db):
    from core.migrations import ONCE, run_migration
    calls = []

    async def mig():
        calls.append(1)
        return {"changed": 3}

    async def go():
        assert await run_migration("m_once", mig, mode=ONCE, version=1) == {"changed": 3}
        assert await run_migration("m_once", mig, mode=ONCE, version=1) is None   # sudah diterapkan → dilewati
        assert await run_migration("m_once", mig, mode=ONCE, version=2) == {"changed": 3}
        d = await db.schema_migrations.find_one({"_id": "m_once"})
        assert len(calls) == 2 and d["applied_version"] == 2 and d["runs"] == 2
    run(go())


def test_dua_proses_start_bersamaan_migrasi_sekali(db):
    """Dua worker start bersamaan: yang kedua menunggu kunci lalu melewati migrasi (tidak jalan berbarengan)."""
    from core.migrations import run_migration
    calls, active = [], []

    async def slow():
        active.append(1)
        assert len(active) == 1, "migrasi berjalan berbarengan"
        calls.append(1)
        await asyncio.sleep(0.05)
        active.pop()
        return {"changed": 1}

    async def go():
        a, b = await asyncio.gather(run_migration("m_lock", slow, poll_s=0.01),
                                    run_migration("m_lock", slow, poll_s=0.01))
        assert len(calls) == 1 and sorted([a is None, b is None]) == [False, True]
        d = await db.schema_migrations.find_one({"_id": "m_lock"})
        assert d["runs"] == 1 and d["lock_owner"] is None
    run(go())


def test_kunci_proses_mati_kedaluwarsa_diambil_alih(db):
    from core.migrations import run_migration

    async def mig():
        return {"changed": 0}

    async def go():
        await db.schema_migrations.insert_one({"_id": "m_mati", "migration_id": "m_mati", "history": [], "runs": 0,
                                               "lock_owner": "host:1:dead", "lock_until": clock.now_utc() - timedelta(minutes=1)})
        assert await run_migration("m_mati", mig, wait_s=0) == {"changed": 0}
        await db.schema_migrations.update_one({"_id": "m_mati"}, {"$set": {
            "lock_owner": "host:2:hidup", "lock_until": clock.now_utc() + timedelta(minutes=5)}})
        assert await run_migration("m_mati", mig, wait_s=0) is None      # masih dikunci → dilewati, tidak berbarengan
    run(go())


def test_ensure_indexes_mencatat_migrasi_boot(db):
    """Kontrak: migrasi boot di core/db.ensure_indexes (backfill nomor invoice, daily_sales kembar) masuk buku."""
    async def go():
        await db.ar_invoices.insert_one({"id": "i1", "invoice_no": " inv-001 ", "deleted_at": None})
        await core_db.ensure_indexes()
        ids = {d["_id"] async for d in db.schema_migrations.find({})}
        assert {"dedupe_daily_sales", "backfill_invoice_no_norm", "backfill_ar_invoice_no_norm"} <= ids
        ar = await db.schema_migrations.find_one({"_id": "backfill_ar_invoice_no_norm"})
        assert ar["last_changed"] == 1
        await core_db.ensure_indexes()
        ar = await db.schema_migrations.find_one({"_id": "backfill_ar_invoice_no_norm"})
        assert ar["runs"] == 2 and ar["last_changed"] == 0
    run(go())


# ── migrasi format waktu (services/data_migrations.normalize_time_formats) ──────────────────────────────────────
def test_normalisasi_format_waktu(db, frozen):
    """E-59 / KTR-TANGGAL: data lama berformat campur. Bentuk dokumen = kategori yang diukur KTR-TANGGAL di produksi
    (iso_naive, iso_Z, offset lain, bson_datetime, non_iso, bulan_saja) — data lama tidak punya produsen di kode kini."""
    from services.data_migrations import normalize_time_formats

    async def go():
        await db.accounting_periods.insert_one({"period": "2026-10", "status": "closed"})
        await db.journal_entries.insert_many([
            {"id": "naif", "created_at": "2026-11-05T10:00:00.5", "updated_at": "2026-11-05T10:00:00Z",
             "reconciled_at": "2026-11-05T17:00:00+07:00", "entry_date": "2026-11-05", "period": "2026-11"},
            {"id": "bson", "created_at": datetime(2026, 11, 5, 10, 0), "entry_date": "2026-11-05", "period": "2026-11"},
            # tanggal berupa timestamp UTC: hari WIB berbeda di bulan sama → diganti; pindah bulan → dibiarkan
            {"id": "ts", "created_at": "2026-11-15T20:00:00+00:00", "entry_date": "2026-11-15T20:00:00+00:00",
             "period": "2026-11"},
            {"id": "lintas", "created_at": "2026-11-30T20:00:00+00:00", "entry_date": "2026-11-30T20:00:00+00:00",
             "period": "2026-11"},
            {"id": "tutup", "created_at": "2026-10-05T01:00:00+00:00", "entry_date": "05/10/2026", "period": "2026-10"},
            {"id": "ok", "created_at": "2026-11-05T10:00:00+00:00", "entry_date": "2026-11-05", "period": "2026-11"},
        ])
        await db.daily_sales.insert_many([
            {"id": "ds1", "outlet_id": "o1", "sales_date": "05/11/2026", "created_at": "2026-11-05T10:00:00+00:00"},
            {"id": "ds2", "outlet_id": "o2", "sales_date": "2026-11-5"},
            {"id": "ds5", "outlet_id": "o2", "sales_date": "2026-1-5"},   # Jan < periode tertutup terakhir → dilewati
            {"id": "ds3", "outlet_id": "o1", "sales_date": "2026-11"},                           # bulan saja: ambigu
            {"id": "ds4", "outlet_id": "o1", "sales_date": datetime(2026, 11, 6, 17, 30)},     # BSON = 7 Nov WIB
        ])
        dry = await normalize_time_formats(dry_run=True)
        assert dry["changed"] == 6 and await db.journal_entries.find_one({"id": "naif", "created_at": "2026-11-05T10:00:00.5"})
        res = await normalize_time_formats()
        assert res["changed"] == 6
        assert res["skipped_period"] == 3 and res["unparsed"] == 1 and res["conflicts"] == 0
        je = {d["id"]: d async for d in db.journal_entries.find({})}
        assert je["naif"]["created_at"] == "2026-11-05T10:00:00.500000+00:00"
        assert je["naif"]["updated_at"] == "2026-11-05T10:00:00+00:00"
        assert je["naif"]["reconciled_at"] == "2026-11-05T10:00:00+00:00"
        assert je["bson"]["created_at"] == "2026-11-05T10:00:00+00:00"
        assert je["ts"]["entry_date"] == "2026-11-16"                      # 20:00 UTC = 03:00 WIB keesokan hari
        assert je["lintas"]["entry_date"] == "2026-11-30T20:00:00+00:00"   # pindah periode → tidak diubah
        assert je["tutup"]["entry_date"] == "05/10/2026"                   # periode tertutup → tidak diubah
        ds = {d["id"]: d["sales_date"] async for d in db.daily_sales.find({})}
        assert ds == {"ds1": "2026-11-05", "ds2": "2026-11-05", "ds3": "2026-11", "ds4": "2026-11-07", "ds5": "2026-1-5"}
        # setelah migrasi, rentang teks memuat semua stempel 5 Nov (dulu BSON Date & naif tidak cocok/terurut salah)
        n = await db.journal_entries.count_documents({"created_at": {"$gte": "2026-11-05T00:00:00+00:00",
                                                                     "$lt": "2026-11-06T00:00:00+00:00"}})
        assert n == 3
        again = await normalize_time_formats()
        assert again["changed"] == 0                                        # idempoten
    run(go())


def test_normalisasi_bentrok_index_unik_dilaporkan(db):
    from services.data_migrations import normalize_time_formats

    async def go():
        await db.daily_sales.create_index([("outlet_id", 1), ("sales_date", 1)], unique=True)
        await db.daily_sales.insert_many([{"id": "a", "outlet_id": "o1", "sales_date": "2026-11-05"},
                                          {"id": "b", "outlet_id": "o1", "sales_date": "05/11/2026"}])
        res = await normalize_time_formats()
        assert res["conflicts"] == 1 and res["changed"] == 0
        assert (await db.daily_sales.find_one({"id": "b"}))["sales_date"] == "05/11/2026"
    run(go())


# ── E-74: kode akun baris jurnal ─────────────────────────────────────────────────────────────────────────────────
async def _setup_ledger(db):
    from seed import seed_production as sp
    from services import gl_mapping
    await sp.init_production(email="owner@contoh.com", password=sp.generate_password())
    await gl_mapping.ensure_default_accounts()
    gl_mapping.invalidate_cache()
    return {c["code"]: c async for c in db.chart_of_accounts.find({"deleted_at": None})}


def test_post_journal_mengisi_kode_akun_dan_backfill_data_lama(db):
    """L-40 / E-74 (B-19): baris jurnal otomatis dulu tersimpan dengan coa_code None bila pemanggil hanya memberi
    coa_id (mis. hr_expenses, gl_mapping.resolve) → laporan/ekspor per kode akun kehilangan baris itu."""
    from services._journal._common import _post_journal
    from services.data_migrations import backfill_journal_coa_codes

    async def go():
        coa = await _setup_ledger(db)
        kas, pendapatan = coa["1101"], coa["1110"]
        je = await _post_journal(entry_date="2026-11-10", description="uji", source_type="uji", source_id="s1",
                                 lines=[{"coa_id": kas["id"], "dr": 1000}, {"coa_id": pendapatan["id"], "cr": 1000}])
        doc = await db.journal_entries.find_one({"id": je["id"]})
        assert [ln["coa_code"] for ln in doc["lines"]] == ["1101", "1110"]
        assert doc["lines"][0]["coa_name"] == kas["name"]
        # data lama (sebelum perbaikan): baris tanpa coa_code; satu di periode tertutup
        await db.accounting_periods.insert_one({"period": "2026-09", "status": "closed"})
        line = {"coa_id": kas["id"], "coa_code": None, "coa_name": None, "dr": 5.0, "cr": 0.0}
        await db.journal_entries.insert_many([
            {"id": "lama", "period": "2026-11", "entry_date": "2026-11-02", "deleted_at": None,
             "lines": [dict(line), {"coa_id": "hilang", "dr": 0.0, "cr": 5.0}]},
            {"id": "tutup", "period": "2026-09", "entry_date": "2026-09-02", "deleted_at": None, "lines": [dict(line)]},
        ])
        res = await backfill_journal_coa_codes()
        assert res["changed"] == 1 and res["lines"] == 1 and res["skipped_period"] == 1 and res["unknown_coa"] == 1
        lama = await db.journal_entries.find_one({"id": "lama"})
        assert lama["lines"][0]["coa_code"] == "1101" and lama["lines"][0]["coa_name"] == kas["name"]
        assert lama["lines"][0]["dr"] == 5.0                                  # nominal tidak berubah
        assert (await db.journal_entries.find_one({"id": "tutup"}))["lines"][0]["coa_code"] is None
        assert (await backfill_journal_coa_codes())["changed"] == 0
    run(go())


# ── tanggal bisnis WIB di jalur yang tersisa (L-37 sisa: A1-21, A1-27, E-60) ────────────────────────────────────
def test_jurnal_redeem_voucher_bertanggal_wib(db):
    """Dulu `redeemed_at[:10]` (UTC dipotong): pukul 00:30 WIB 1 Des → jurnal 30 Nov (periode lalu)."""
    from services._journal.hr_expenses import post_for_voucher_redeem

    async def go():
        await _setup_ledger(db)
        je = await post_for_voucher_redeem({"id": "v1", "code": "V1", "redeemed_amount": 50_000,
                                            "redeemed_at": "2026-11-30T17:30:00+00:00"}, user_id="u")
        assert je["entry_date"] == "2026-12-01" and je["period"] == "2026-12"
    run(go())


@pytest.mark.parametrize("payment_date", [None, "2026-12-01"])
def test_pencairan_kasbon_bertanggal_wib(db, frozen, payment_date):
    """Kasbon dicairkan keuangan (M-357) pukul 00:30 WIB 1 Des: tanpa tanggal → 1 Des (bukan 30 Nov UTC), dan 1 Des yang
    dipilih sendiri tidak ditolak sebagai "sesudah hari ini"."""
    from core.exceptions import ValidationError
    from services import cash_bank_service as cb
    from services._hr.advance_payout import disburse_advance

    async def go():
        coa = await _setup_ledger(db)
        user = {"id": "u-keuangan", "full_name": "Keuangan", "outlet_ids": ["*"], "permissions": ["*"]}
        bank = await cb.save_account({"code": "BCA-1", "name": "BCA", "type": "bank", "bank": "BCA", "account_number": "1",
                                      "gl_account_id": coa["1110"]["id"]}, user=user)
        await db.employee_advances.insert_one({
            "id": "ea1", "doc_no": "EA-1", "employee_id": "e-1", "outlet_id": "o-1", "principal": 100_000.0,
            "principal_sen": 10_000_000, "terms_months": 1, "advance_date": "2026-11-29", "status": "approved",
            "approved_by": "u-hr", "created_by": "u-staf", "deleted_at": None,
            "approved_at": "2026-11-30T17:10:00+00:00"})                       # disetujui 00:10 WIB 1 Des, bukan 30 Nov UTC
        body = {"bank_account_id": bank["id"], "payment_date": payment_date, "low_funds_reason": "Saldo awal belum diisi"}
        for bad in ("2026-12-02", "2026-11-30"):                               # besok; sehari sebelum disetujui
            with pytest.raises(ValidationError):
                await disburse_advance("ea1", {**body, "payment_date": bad}, user=user)
        adv = await disburse_advance("ea1", body, user=user)
        je = await db.journal_entries.find_one({"source_type": "employee_advance", "source_id": "ea1"})
        assert adv["payment_date"] == je["entry_date"] == "2026-12-01" and je["period"] == "2026-12"
    run(go())


def test_dashboard_eksekutif_hari_ini_wib(db, frozen):
    """A1-21: `today` dashboard dulu tanggal UTC — pukul 00:30 WIB menampilkan penjualan kemarin sebagai "hari ini"."""
    from services import executive_service, profit_walk_service
    from services._money.migrate import backfill
    from services._money.spec import MONEY_SPEC

    async def go():
        await db.daily_sales.insert_many([
            {"id": "d1", "outlet_id": "o1", "sales_date": "2026-12-01", "status": "validated", "grand_total": 700.0,
             "deleted_at": None},
            {"id": "d0", "outlet_id": "o1", "sales_date": "2026-11-30", "status": "validated", "grand_total": 300.0,
             "deleted_at": None}])
        await backfill("daily_sales", MONEY_SPEC["daily_sales"])   # P3/F3: data lama dimigrasi ke sen saat boot
        k = await executive_service.kpis()
        assert k["today_iso"] == "2026-12-01" and k["sales_today"] == 700.0
        walk = await profit_walk_service.compute_profit_walk.__wrapped__("mtd", None)
        assert (walk["period"]["start"], walk["period"]["label"]) == ("2026-12-01", "Des 2026")
    run(go())


def test_penulis_stempel_kanonik(db):
    """Penulis stempel yang dulu non-kanonik: rekonsiliasi bank & riwayat job (naif = jam server), member dari reservasi
    (teks ISO di koleksi customers yang BSON Date → hilang dari hitungan CRM `$gte datetime`)."""
    import re

    from services._bank_recon._common import _now as recon_now
    from services._reservation._common import _get_or_create_member
    from services._scheduler import _state

    async def go():
        assert re.match(CANON, recon_now())
        await _state._record_run("uji_job", status="ok", duration_ms=1)
        run_doc = await db.scheduler_runs.find_one({"job_id": "uji_job"})
        assert re.match(CANON, run_doc["ran_at"])
        mid, created = await _get_or_create_member("Budi Santoso", "081234567890", None, "web")
        assert created
        cust = await db.customers.find_one({"id": mid})
        assert isinstance(cust["created_at"], datetime)
        since = datetime.now(timezone.utc) - timedelta(days=30)
        assert await db.customers.count_documents({"created_at": {"$gte": since}}) == 1
    run(go())


def test_member_lama_ber_stempel_teks_dinormalkan_ke_bson(db):
    from services.data_migrations import normalize_time_formats

    async def go():
        await db.customers.insert_many([{"id": "c1", "created_at": "2026-11-05T10:00:00+00:00",
                                         "updated_at": "2026-11-05T10:00:00"},
                                        {"id": "c2", "created_at": datetime(2026, 11, 6)}])
        res = await normalize_time_formats()
        assert res["per_collection"]["customers"]["stamp"] == 2
        c1 = await db.customers.find_one({"id": "c1"})
        assert c1["created_at"] == datetime(2026, 11, 5, 10, 0) and isinstance(c1["updated_at"], datetime)
        assert await db.customers.count_documents({"created_at": {"$gte": datetime(2026, 11, 1)}}) == 2
    run(go())


def test_tanggal_bisnis_dari_bson_date_lama_dianggap_utc():
    """Datetime naif dari MongoDB = UTC; tanggal bisnisnya lewat as_utc (bukan dianggap WIB)."""
    assert clock.local_date_of(clock.as_utc(datetime(2026, 11, 30, 18, 0))) == date(2026, 12, 1)
