"""Regresi keamanan (T1): S-13/R3-07, S-14/R3-08, S-16/R3-10, S-22/R6-04, S-32/R6-10."""
import asyncio
import io
import threading

import pytest

from .conftest import run


def _user_doc(email="k@contoh.com", **kw):
    from core.security import hash_password
    return {"id": "u-k", "email": email, "full_name": "K", "status": "active", "deleted_at": None,
            "password_hash": hash_password("Benar#12345"), "role_ids": [], "outlet_ids": [],
            "failed_login_count": 0, "locked_until": None, **kw}


@pytest.mark.xfail(strict=True, reason="S-13 / R3-07 — hitung gagal login tidak atomik: 8 percobaan salah paralel hanya terhitung 1, lockout 5× tak terpicu")
def test_lockout_login_paralel_atomik(db, monkeypatch):
    from core.exceptions import UnauthorizedError
    from services import auth_service
    from tests.race import yield_db_ops
    yield_db_ops(monkeypatch)

    async def go():
        await db.users.insert_one(_user_doc())
        res = await asyncio.gather(*[auth_service.login("k@contoh.com", "salah") for _ in range(8)],
                                   return_exceptions=True)
        assert all(isinstance(r, UnauthorizedError) for r in res)
        u = await db.users.find_one({"id": "u-k"})
        assert u["failed_login_count"] >= 5 and u["locked_until"], "lockout harus terpicu setelah >= 5 gagal"
    run(go())


@pytest.mark.xfail(strict=True, reason="S-14 / R3-08 — bcrypt dijalankan sinkron di thread event loop (membekukan seluruh API)")
def test_verifikasi_bcrypt_tidak_di_thread_event_loop(db, monkeypatch):
    from services import auth_service
    loop_thread = {}
    seen = {}

    def spy(plain, hashed):
        seen["tid"] = threading.get_ident()
        return False
    monkeypatch.setattr(auth_service, "verify_password", spy)

    async def go():
        loop_thread["tid"] = threading.get_ident()
        await db.users.insert_one(_user_doc())
        with pytest.raises(Exception):
            await auth_service.login("k@contoh.com", "x")
        assert seen["tid"] != loop_thread["tid"], "verify_password harus lewat thread pool (run_in_threadpool)"
    run(go())


@pytest.mark.xfail(strict=True, reason="S-16 / R3-10 — ekspor XLSX dataset: teks berawalan '=' menjadi sel formula aktif")
def test_ekspor_xlsx_dataset_tanpa_formula_aktif():
    import openpyxl
    from services.ai.agent import datasets
    payload = '=HYPERLINK("https://contoh.invalid/x","Klik")'
    result = {"dataset": "reservations", "label": "Reservasi", "columns": ["customer_name"],
              "rows": [{"customer_name": payload}], "filters": {}}
    data, _name, _ct = datasets.to_file(result, "xlsx", "uji")
    ws = openpyxl.load_workbook(io.BytesIO(data)).active
    formulas = [c.coordinate for row in ws.iter_rows() for c in row if c.data_type == "f"]
    assert formulas == [], f"sel formula aktif dari input pengguna: {formulas}"


@pytest.mark.xfail(strict=True, reason="S-16 / R3-10 — ekspor CSV dataset: nilai berawalan '=' tidak diberi prefiks pengaman")
def test_ekspor_csv_dataset_prefiks_pengaman():
    from services.ai.agent import datasets
    result = {"dataset": "reservations", "label": "Reservasi", "columns": ["customer_name"],
              "rows": [{"customer_name": "=cmd|' /C calc'!A0"}, {"customer_name": "+1+1"}], "filters": {}}
    data, _n, _c = datasets.to_file(result, "csv", "uji")
    lines = data.decode("utf-8-sig").splitlines()[1:]
    assert all(not ln.lstrip('"').startswith(("=", "+", "-", "@")) for ln in lines), lines


@pytest.mark.xfail(strict=True, reason="S-22 / R6-04 — nama baris KDO/BDO dipakai sebagai regex mentah: nama berisi '(' → galat (500)")
def test_kdo_bdo_nama_dengan_karakter_regex(db):
    from services import kdo_bdo_service as k

    async def go():
        await db.items.insert_one({"id": "i1", "name": "Ayam (potong)", "unit_default": "kg", "deleted_at": None})
        out = await k._enrich_lines_with_market_list([{"name": "Ayam (potong", "qty": 1}], user={"id": "u"}, outlet_id=None)
        assert out and out[0].get("item_id") != "i1"      # tidak salah cocok ke item lain
    run(go())


@pytest.mark.xfail(strict=True, reason="S-22 / R6-04 — nama '.*' mencocokkan item mana pun (regex tak di-escape)")
def test_kdo_bdo_nama_wildcard_tidak_cocok_item_lain(db):
    from services import kdo_bdo_service as k

    async def go():
        await db.items.insert_one({"id": "i1", "name": "Beras", "unit_default": "kg", "deleted_at": None})
        out = await k._enrich_lines_with_market_list([{"name": ".*", "qty": 1}], user={"id": "u"}, outlet_id=None)
        assert out[0].get("item_id") != "i1"
    run(go())


@pytest.mark.xfail(strict=True, reason="S-32 / R6-10 — kode referral & voucher memakai random (PRNG non-kripto) dan referral hanya 4 karakter acak")
def test_kode_referral_dan_voucher_memakai_csprng(monkeypatch):
    import random
    from services import customer_service, reward_service

    def boom(*a, **k):
        raise AssertionError("random dipakai untuk kode rahasia")
    monkeypatch.setattr(random, "choices", boom)
    monkeypatch.setattr(random, "choice", boom)
    monkeypatch.setattr(random, "randint", boom)
    customer_service.generate_referral_code()
    reward_service.generate_voucher_code()
