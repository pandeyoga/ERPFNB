"""Regresi AR & periode (T1): L-39 / R4-24, L-31 / R4-23, L-37 / E-38 (tahun nomor invoice)."""
from datetime import datetime, timezone

import pytest

from .conftest import run


@pytest.mark.xfail(strict=True, reason="L-39 / R4-24 — AR invoice menerima qty negatif/nol (credit note terselubung)")
@pytest.mark.parametrize("qty", [-1, 0])
def test_ar_invoice_qty_harus_positif(seeded, qty):
    from core.exceptions import AuroraException
    from services._ar.invoice import create_invoice

    async def go():
        with pytest.raises(AuroraException):
            await create_invoice({"customer_name": "PT X", "invoice_date": "2026-12-01",
                                  "lines": [{"description": "x", "qty": qty, "unit_price": 100000}]}, user_id="u1")
    run(go())


@pytest.mark.xfail(strict=True, reason="L-31 / R4-23 — periode tak terdaftar yang lebih lama dari periode tertutup dibuat 'open'")
def test_periode_lama_tak_terdaftar_tidak_dibuka_otomatis(db):
    from core.exceptions import AuroraException
    from services._journal._common import _ensure_period_open

    async def go():
        await db.accounting_periods.insert_one({"id": "p1", "period": "2026-11", "status": "closed"})
        with pytest.raises(AuroraException):
            await _ensure_period_open("2026-07")
        p = await db.accounting_periods.find_one({"period": "2026-07"})
        assert p is None or p["status"] != "open"
    run(go())


@pytest.mark.xfail(strict=True, reason="L-37 / E-38 — nomor invoice memakai tahun UTC, bukan WIB (31 Des 17:30Z = 1 Jan WIB)")
def test_nomor_invoice_memakai_tahun_wib(db, monkeypatch):
    from services._ar import invoice as inv

    class FakeDT(datetime):
        @classmethod
        def now(cls, tz=None):
            base = datetime(2026, 12, 31, 17, 30, tzinfo=timezone.utc)
            return base.astimezone(tz) if tz else base.replace(tzinfo=None)
    monkeypatch.setattr(inv, "datetime", FakeDT)

    async def go():
        assert (await inv._next_invoice_no()).startswith("INV-2027-")
    run(go())
