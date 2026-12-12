"""L-37 (audit data 2026-12-12; E-38 / E-60 / R4-22 / R6-05): tanggal, periode & tahun nomor dokumen di zona bisnis WIB.

Dulu: nomor invoice AR memakai tahun UTC (31 Des 17:30Z = 1 Jan WIB → `INV-2026-…`), tanggal default voucher kas &
credit note = tanggal UTC (00:00–06:59 WIB jatuh ke hari/periode sebelumnya), timestamp UTC dipotong 10/7 karakter
menjadi tanggal/periode (`derive_period_from_date`, `normalize_entry_date`). Sekarang semua diturunkan lewat
`core/clock.py` (`local_date_of`, `period_of`, `today_str`, `now_local`). Tanpa jaringan.
"""
import asyncio
from datetime import date, datetime, timezone

import mongomock_motor
import pytest

from core import clock
from core import db as core_db

# 1 Desember 2026 00:30 WIB = 30 November 2026 17:30 UTC
WIB_0030 = datetime(2026, 11, 30, 17, 30, tzinfo=timezone.utc)


def run(c):
    return asyncio.run(c)


@pytest.mark.parametrize("value,expected", [
    ("2026-12-31T17:30:00+00:00", date(2027, 1, 1)),
    ("2026-12-31T17:30:00Z", date(2027, 1, 1)),
    ("2026-11-30T16:59:59+00:00", date(2026, 11, 30)),
    ("2026-12-31", date(2026, 12, 31)),                  # tanggal saja = tanggal bisnis, tidak digeser
    ("2026-12-31T23:00:00", date(2026, 12, 31)),         # naif = waktu bisnis
    (datetime(2026, 12, 31, 18, 0, tzinfo=timezone.utc), date(2027, 1, 1)),
    (date(2026, 5, 2), date(2026, 5, 2)),
    ("bukan-tanggal", None), ("", None), (None, None),
])
def test_local_date_of(value, expected):
    assert clock.local_date_of(value) == expected


def test_period_of_dan_derive_period_from_date_memakai_wib():
    from services._period import derive_period_from_date
    assert clock.period_of("2026-11-30T18:00:00+00:00") == "2026-12"
    assert derive_period_from_date("2026-11-30T18:00:00+00:00") == "2026-12"
    assert derive_period_from_date("2026-12-15") == "2026-12"
    assert derive_period_from_date(None) is None
    # teks tak terbaca TIDAK menjadi None (pemanggil akan melewati cek kunci) → tetap ditolak sebagai PERIOD_INVALID
    assert derive_period_from_date("2019-1-15") == "2019-1-"


def test_period_invalid_tetap_ditolak_oleh_cek_kunci(monkeypatch):
    from core.exceptions import ValidationError
    from services._period import assert_period_unlocked, derive_period_from_date
    with pytest.raises(ValidationError) as ei:
        run(assert_period_unlocked(derive_period_from_date("2019-1-15")))
    assert ei.value.code == "PERIOD_INVALID"


def test_tanggal_jurnal_dari_timestamp_utc_menjadi_tanggal_wib():
    from services._journal._common import normalize_entry_date
    assert normalize_entry_date("2026-11-30T17:30:00+00:00") == "2026-12-01"
    assert normalize_entry_date("2026-11-30T10:00:00+00:00") == "2026-11-30"
    assert normalize_entry_date("2026-11-30") == "2026-11-30"


@pytest.fixture()
def frozen(monkeypatch):
    """Jam bisnis dibekukan di 1 Des 2026 00:30 WIB (sumber jam tunggal core.clock + deret nomor dokumen)."""
    def fake_now():
        return WIB_0030.astimezone(clock.TZ)
    monkeypatch.setattr(clock, "now_local", fake_now)
    from utils import number_series
    monkeypatch.setattr(number_series, "now_local", fake_now)
    return fake_now


@pytest.fixture()
def db(monkeypatch):
    mdb = mongomock_motor.AsyncMongoMockClient()["p1_time_wib"]
    monkeypatch.setattr(core_db, "_db", mdb)
    from core import runtime_config
    runtime_config.invalidate()
    from services import gl_mapping
    gl_mapping.invalidate_cache()
    return mdb


FM = {"id": "u-fm", "email": "fm@contoh.com", "outlet_ids": ["*"], "role_ids": [],
      "permissions": ["finance.cash_bank.read", "finance.cash_bank.manage", "finance.voucher.create",
                      "finance.voucher.approve", "finance.voucher.approve_high"]}


def test_voucher_kas_tanpa_tanggal_pukul_0030_wib_bertanggal_hari_itu(db, frozen):
    from seed import seed_production as sp
    from services import cash_bank_service as cb, gl_mapping

    async def go():
        await sp.init_production(email="owner@contoh.com", password=sp.generate_password())
        await gl_mapping.ensure_default_accounts()
        gl_mapping.invalidate_cache()
        coa = {c["code"]: c["id"] async for c in db.chart_of_accounts.find({"deleted_at": None}, {"code": 1, "id": 1})}
        kas = await cb.save_account({"code": "KAS-1", "name": "Kas Toko", "type": "cash", "gl_account_id": coa["1101"]},
                                    user=FM)
        v = await cb.create_voucher({"direction": "in", "account_id": kas["id"], "counterparty": "Owner",
                                     "lines": [{"coa_id": coa["1110"], "amount": 150_000}], "submit": False}, user=FM)
        assert v["date"] == "2026-12-01"                 # dulu 2026-11-30 (tanggal UTC)
        assert v["doc_no"].startswith("BKM-2612-")
    run(go())


def test_nomor_invoice_ar_tahun_wib_berurutan(db, monkeypatch):
    """Penomoran invoice AR (dipakai `create_invoice` bila nomor kosong) pada 31 Des 17:30 UTC (= 1 Jan WIB) → deret tahun baru."""
    from services._ar import invoice as inv

    class FakeDT(datetime):
        @classmethod
        def now(cls, tz=None):
            base = datetime(2026, 12, 31, 17, 30, tzinfo=timezone.utc)
            return base.astimezone(tz) if tz else base.replace(tzinfo=None)
    monkeypatch.setattr(inv, "datetime", FakeDT)

    async def go():
        assert await inv._next_invoice_no() == "INV-2027-00001"
        assert await inv._next_invoice_no() == "INV-2027-00002"
    run(go())
