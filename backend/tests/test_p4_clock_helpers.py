"""Penjaga helper waktu (ADR-0009, ADR-0014 sisa utang) — tanpa jaringan/DB nyata (mongomock).

- Tidak ada lagi helper jam lokal (`def _now()`, `_now_iso()`, `NOW()`, `now()` … yang isinya hanya jam UTC) di luar
  `core/clock.py`:
  modul memakai `from core.clock import now_iso as _now` (stempel teks UTC kanonik koleksi lama) atau `now_utc` (BSON
  Date, koleksi yang sejak awal BSON). Dulu 93 salinan; bentuk nilai tidak berubah (fungsi identik).
- Jendela "N hari terakhir" atas field TANGGAL bisnis tidak lagi dihitung dari tanggal UTC
  (`(datetime.now(timezone.utc) - timedelta(days=N)).date()/strftime("%Y-%m-%d")`) — pakai `core.clock.days_ago_str`.
  00:00–06:59 WIB batasnya dulu mundur sehari.
- Tanggal bisnis tidak dari jam server naif (`datetime.now()` / `date.today()`).
"""
import asyncio
import os
import re
from datetime import datetime, timedelta, timezone

import mongomock_motor
import pytest

from core import clock
from core import db as core_db

BACKEND = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCAN_DIRS = ("core", "services", "routers", "utils", "models", "repositories", "seed")
ALLOWED = {"core/clock.py"}

_LOCAL_NOW = re.compile(r"^\s*def (_now|_now_iso|now_iso|now_utc|_now_utc|_utcnow|utcnow|_iso_now)\(\s*\)", re.M)
# Helper bernama lain yang isinya hanya jam UTC (mis. `def NOW(): return datetime.now(timezone.utc)`).
_LOCAL_NOW_BODY = re.compile(r"^\s*def (\w+)\(\s*\)[^:\n]*:\n(?:\s*(?:#.*|\"\"\".*\"\"\")\n)*"
                             r"\s*return datetime\.now\((?:timezone\.utc|UTC|tz=timezone\.utc)\)(?:\.isoformat\(\))?\s*\n", re.M)
_UTC_DAY_WINDOW = re.compile(
    r"now\((?:timezone\.)?(?:utc|UTC)\)\s*-\s*timedelta\([^)]*\)\s*\)\s*\.(?:date\(\)|strftime\(\s*[\"']%Y-%m-%d[\"'])")
_NAIVE_NOW = re.compile(r"\bdatetime\.now\(\)|\bdate\.today\(\)|\bdatetime\.utcnow\(\)")
# Pemakaian naif yang sah: durasi relatif (selisih dua bacaan), bukan tanggal/stempel yang disimpan.
NAIVE_OK = {"services/_scheduler/_state.py"}


def _sources():
    for d in SCAN_DIRS:
        for dp, _dn, fn in os.walk(os.path.join(BACKEND, d)):
            if "__pycache__" in dp:
                continue
            for f in fn:
                if f.endswith(".py"):
                    p = os.path.join(dp, f)
                    rel = os.path.relpath(p, BACKEND).replace(os.sep, "/")
                    with open(p, encoding="utf-8") as fh:
                        yield rel, fh.read()


def _code_only(src: str) -> str:
    """Buang komentar baris (`# …`) supaya catatan sejarah ("dulu datetime.now()") tidak terhitung."""
    return "\n".join(line.split("#", 1)[0] if "#" in line else line for line in src.splitlines())


def test_no_local_clock_helpers_outside_core_clock():
    bad = sorted({f"{rel}: def {m.group(1)}()" for rel, src in _sources() if rel not in ALLOWED
                  for rx in (_LOCAL_NOW, _LOCAL_NOW_BODY) for m in rx.finditer(src)})
    assert not bad, ("Helper jam lokal baru — pakai core.clock (`from core.clock import now_iso as _now` untuk stempel "
                     "teks UTC, `now_utc` untuk BSON Date; ADR-0014):\n  " + "\n  ".join(bad))


def test_no_business_day_window_from_utc_date():
    bad = sorted(rel for rel, src in _sources() if _UTC_DAY_WINDOW.search(_code_only(src)))
    assert not bad, ("Batas 'N hari terakhir' atas tanggal bisnis dihitung dari tanggal UTC — pakai "
                     "core.clock.days_ago_str(N) (WIB):\n  " + "\n  ".join(bad))


def test_no_naive_server_clock_for_business_values():
    bad = sorted(rel for rel, src in _sources() if rel not in NAIVE_OK and _NAIVE_NOW.search(_code_only(src)))
    assert not bad, ("datetime.now()/date.today() naif = jam server (UTC di kontainer) — pakai core.clock "
                     "(today_local/now_local/now_iso; ADR-0009):\n  " + "\n  ".join(bad))


def test_aliases_are_the_canonical_helpers():
    """Re-ekspor paket (`from services.hr_constants import _now`) = fungsi core.clock itu sendiri (bentuk nilai sama)."""
    from core import claims, outbox
    from services import hr_constants, procurement_service
    from services._approval import constants as approval_constants
    from services._bank_recon import _common as recon_common
    assert hr_constants._now is clock.now_iso and approval_constants._now is clock.now_iso
    assert recon_common._now is clock.now_iso and procurement_service._now is clock.now_iso
    assert claims._now is clock.now_iso and outbox._now is clock.now_utc
    s = clock.now_iso()
    assert s.endswith("+00:00") and isinstance(clock.now_utc(), datetime) and clock.now_utc().tzinfo is not None


# 22 Des 2026 01:00 WIB = 21 Des 2026 18:00 UTC: tanggal UTC masih kemarin.
FROZEN_UTC = datetime(2026, 12, 21, 18, 0, tzinfo=timezone.utc)


class _FrozenDT(datetime):
    @classmethod
    def now(cls, tz=None):
        return FROZEN_UTC.astimezone(tz) if tz else FROZEN_UTC.replace(tzinfo=None)


@pytest.fixture()
def frozen(monkeypatch):
    monkeypatch.setattr(clock, "now_local", lambda: FROZEN_UTC.astimezone(clock.TZ))
    monkeypatch.setattr(clock, "datetime", _FrozenDT)
    return FROZEN_UTC


def test_days_ago_str_counts_business_days_wib(frozen):
    assert clock.today_str() == "2026-12-22"
    assert clock.days_ago_str(0) == "2026-12-22"
    assert clock.days_ago_str(30) == "2026-11-22"   # dulu: (UTC 21 Des − 30) = 2026-11-21
    assert clock.days_ago_str(1) == (clock.today_local() - timedelta(days=1)).isoformat()


def test_par_window_uses_wib_days_regression(frozen, monkeypatch):
    """Regresi: par dari keluaran 30 hari (`inventory_matrix_service`) pada 01:00 WIB. Mutasi keluar bertanggal 31 hari
    lalu (WIB) dulu ikut terhitung karena batas dihitung dari tanggal UTC (kemarin). Data lewat produsen asli
    (`_inventory.valuation.record_movements`)."""
    from services import inventory_matrix_service as ims
    from services._inventory import movement_types as MT
    from services._inventory.valuation import record_movements

    mdb = mongomock_motor.AsyncMongoMockClient()["p4_clock"]
    monkeypatch.setattr(core_db, "_db", mdb)
    # kode lama membaca `datetime` modul itu sendiri; dibekukan juga agar tes ini gagal deterministik di kode lama
    monkeypatch.setattr(ims, "datetime", _FrozenDT, raising=False)

    async def go():
        await mdb.outlets.insert_one({"id": "o1", "code": "O1", "name": "Toko 1", "active": True, "deleted_at": None})
        await mdb.items.insert_one({"id": "beras", "code": "BRS", "name": "Beras", "unit_default": "kg", "active": True,
                                    "deleted_at": None})
        await record_movements([{"outlet_id": "o1", "item_id": "beras", "movement_type": MT.RECEIPT,
                                 "movement_date": "2026-11-01", "qty": 100, "total_cost": 1_000_000,
                                 "ref_type": "test", "ref_id": "t0"}])
        await record_movements([
            {"outlet_id": "o1", "item_id": "beras", "movement_type": MT.ISSUE, "movement_date": "2026-11-21", "qty": -30,
             "ref_type": "test", "ref_id": "t1"},   # 31 hari bisnis lalu → di luar jendela
            {"outlet_id": "o1", "item_id": "beras", "movement_type": MT.ISSUE, "movement_date": "2026-11-22", "qty": -6,
             "ref_type": "test", "ref_id": "t2"},   # tepat 30 hari lalu → di dalam jendela
        ])
        par = await ims._compute_par_from_outflow("beras", "o1", days=30, buffer_days=7)
        assert par == round(6 / 30 * 7, 2), par   # kode lama: (30 + 6) / 30 × 7 = 8.4

    asyncio.run(go())
