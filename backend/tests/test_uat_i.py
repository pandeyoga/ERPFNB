"""Uji lapangan paket I — data induk HR & toko (aplikasi in-process, mongomock, tanpa jaringan).

- M-339: HR menautkan akun pengguna ke karyawan dari layar: daftar akun yang bisa dipilih, status tautan di daftar
  karyawan, satu akun = satu karyawan, kolom email akun di impor Excel, dan pesan "belum tertaut" menyebut orang HR.
- M-341: karyawan yang masih punya kasbon / riwayat payroll tidak bisa dihapus; menonaktifkannya minta konfirmasi sadar.
- M-387: toko baru wajib punya brand; brand toko tidak bisa dikosongkan lagi.
Data dibuat lewat route & layanan aslinya.
"""
import io

import pytest
from openpyxl import Workbook

from tests.inprocess_api import client, fresh_db, make_user, run
from tests.kasbon import no_advance_cap, pay_advance

HR = ["hr.read", "hr.write", "hr.employee.read", "hr.payroll.read"]


@pytest.fixture()
def db(monkeypatch):
    mdb = fresh_db(monkeypatch, "uat_i")
    import server  # noqa: F401
    return mdb


async def _store(c, admin, code="T1") -> dict:
    b = await c.post("/api/master/brands", headers=admin, json={"code": f"B{code}", "name": f"Brand {code}"})
    o = await c.post("/api/master/outlets", headers=admin,
                     json={"code": code, "name": f"Toko {code}", "brand_id": b.json()["data"]["id"]})
    assert o.status_code == 200, o.text
    return o.json()["data"]


async def _emp(c, hdr, outlet_id, code, **kw) -> dict:
    r = await c.post("/api/master/employees", headers=hdr,
                     json={"code": code, "full_name": f"Karyawan {code}", "outlet_id": outlet_id, **kw})
    assert r.status_code == 200, r.text
    return r.json()["data"]


def _err(r) -> dict:
    return r.json()["errors"][0]


# ───────────────────────────── M-339 ─────────────────────────────

def test_m339_hr_links_account_and_one_account_one_employee(db):
    """HR (tanpa izin admin) melihat akun yang bebas, menautkannya, lalu karyawan itu bisa mengajukan; akun yang sama
    tidak bisa dipakai karyawan kedua dan pesannya menyebut siapa pemakainya."""
    async def go():
        admin = await make_user(db, ["*"], uid="u-adm")
        hr = await make_user(db, HR, uid="u-hr", email="hr@contoh.com")
        staff = await make_user(db, [], uid="u-staf", email="staf@contoh.com", outlet_ids=[])
        await make_user(db, [], uid="u-off", email="off@contoh.com", status="disabled")
        async with client() as c:
            o = await _store(c, admin)
            e1, e2 = await _emp(c, hr, o["id"], "E1"), await _emp(c, hr, o["id"], "E2")
            before = (await c.get("/api/me/profile", headers=staff)).json()["data"]
            acc0 = (await c.get("/api/hr/employee-accounts", headers=hr)).json()["data"]
            link = await c.patch(f"/api/master/employees/{e1['id']}", headers=hr, json={"user_id": "u-staf"})
            again = await c.patch(f"/api/master/employees/{e2['id']}", headers=hr, json={"user_id": "u-staf"})
            acc1 = (await c.get("/api/hr/employee-accounts", headers=hr)).json()["data"]
            after = (await c.get("/api/me/profile", headers=staff)).json()["data"]
            rows = (await c.get("/api/master/employees", headers=hr)).json()["data"]
            forbidden = await c.get("/api/hr/employee-accounts", headers=staff)
        return before, acc0, link, again, acc1, after, rows, forbidden

    before, acc0, link, again, acc1, after, rows, forbidden = run(go())
    assert before["tertaut"] is False and before["hubungi"] == ["u-hr"]      # nama orang HR, bukan admin `*`
    by = {a["id"]: a for a in acc0}
    assert "u-staf" in by and by["u-staf"]["employee"] is None and "u-off" not in by
    assert link.status_code == 200, link.text
    assert again.status_code == 409 and "E1" in _err(again)["message"]
    linked = {a["id"]: a for a in acc1}["u-staf"]
    assert linked["employee"]["code"] == "E1"
    assert after["tertaut"] is True
    acct = {r["code"]: r["account_summary"] for r in rows}
    assert acct["E1"]["email"] == "staf@contoh.com" and acct["E1"]["via"] == "akun" and acct["E2"] is None
    assert forbidden.status_code == 403


def test_m339_email_match_counts_as_linked_and_summary_not_writable(db):
    """Tautan lama lewat email login tetap diakui di daftar; field ringkasan akun yang digemakan form tidak ditulis."""
    async def go():
        admin = await make_user(db, ["*"], uid="u-adm")
        await make_user(db, [], uid="u-staf", email="staf@contoh.com")
        async with client() as c:
            o = await _store(c, admin)
            e = await _emp(c, admin, o["id"], "E1", email="Staf@contoh.com")
            row = (await c.get(f"/api/master/employees/{e['id']}", headers=admin)).json()["data"]
            r = await c.patch(f"/api/master/employees/{e['id']}", headers=admin,
                              json={"position": "Kasir", "account_summary": {"email": "x"}})
            acc = (await c.get("/api/hr/employee-accounts", headers=admin)).json()["data"]
        return row, r, await db.employees.find_one({"id": e["id"]}), acc

    row, r, doc, acc = run(go())
    assert row["account_summary"]["via"] == "email" and row["account_summary"]["user_id"] == "u-staf"
    assert r.status_code == 200 and "account_summary" not in doc and doc["position"] == "Kasir"
    assert {a["id"]: a for a in acc}["u-staf"]["employee"]["code"] == "E1"


def _xlsx(rows, *, with_email=True) -> bytes:
    from services import excel_import_service as x
    cols = [c for c in x.ENTITY_CONFIGS["employees"]["template_columns"] if with_email or c[0] != "email"]
    wb = Workbook()
    ws = wb.active
    ws.append([label for _k, label, _e in cols])
    ws.append([ex for _k, _l, ex in cols])
    for r in rows:
        ws.append([r.get(k) for k, _l, _e in cols])
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def test_m339_excel_import_links_account_by_email(db):
    """Kolom "Email Akun Login": akun yang ada langsung ditautkan; akun milik karyawan lain ditolak per baris; berkas
    lama tanpa kolom itu tidak menghapus tautan."""
    from services import excel_import_service as x

    async def go():
        admin = await make_user(db, ["*"], uid="u-adm")
        await make_user(db, [], uid="u-1", email="satu@contoh.com")
        await make_user(db, [], uid="u-2", email="dua@contoh.com")
        async with client() as c:
            await _store(c, admin)
        base = {"outlet_code": "T1", "status": "active"}
        parsed = x.parse_excel("employees", _xlsx([
            {**base, "code": "E1", "full_name": "Satu", "email": "Satu@contoh.com"},
            {**base, "code": "E2", "full_name": "Dua", "email": "satu@contoh.com"},
            {**base, "code": "E3", "full_name": "Tiga", "email": "belum-ada@contoh.com"},
            {**base, "code": "E4", "full_name": "Empat", "email": "bukan email"},
            {**base, "code": "E5", "full_name": "Lima"}]))
        res = await x.commit_import("employees", parsed["valid_rows"], "u-adm")
        old = x.parse_excel("employees", _xlsx([{**base, "code": "E1", "full_name": "Satu Baru"}], with_email=False))
        res2 = await x.commit_import("employees", old["valid_rows"], "u-adm")
        return parsed, res, res2, {e["code"]: e async for e in db.employees.find({"deleted_at": None})}

    parsed, res, res2, emps = run(go())
    assert [r["data"]["code"] for r in parsed["invalid_rows"]] == ["E4"]
    assert res["created"] == 3 and [e["data"]["code"] for e in res["errors"]] == ["E2"], res
    assert "karyawan lain" in res["errors"][0]["error"]
    assert res2["updated"] == 1 and emps["E1"]["full_name"] == "Satu Baru"
    assert emps["E1"]["user_id"] == "u-1" and emps["E1"]["email"] == "satu@contoh.com"
    assert emps["E3"]["email"] == "belum-ada@contoh.com" and not emps["E3"].get("user_id")
    assert "E2" not in emps and "email" not in emps["E5"]


# ───────────────────────────── M-341 ─────────────────────────────

async def _advance_world(c) -> dict:
    """Karyawan E1 berkasbon Rp1.500.000 (3 cicilan, sudah cair) lewat alur asli; E2 tanpa kasbon."""
    from core.db import get_db
    from seed import seed_production as sp
    from services import gl_mapping, hr_service
    await sp.init_production(email="owner@contoh.com", password=sp.generate_password())
    await gl_mapping.ensure_default_accounts()
    gl_mapping.invalidate_cache()
    a = await make_user(get_db(), ["*"], uid="u-a")
    await make_user(get_db(), ["*"], uid="u-b")
    ua = {"id": "u-a", "role_ids": ["r-u-a"], "outlet_ids": ["*"], "permissions": ["*"]}
    ub = {**ua, "id": "u-b", "role_ids": ["r-u-b"]}
    o = await _store(c, a)
    e1, e2 = await _emp(c, a, o["id"], "E1"), await _emp(c, a, o["id"], "E2")
    await no_advance_cap()
    adv = await hr_service.create_advance({"employee_id": e1["id"], "principal": 1_500_000, "terms_months": 3,
                                           "advance_date": "2026-10-05", "reason": "Biaya sekolah"}, user=ua)
    await hr_service.submit_advance_for_approval(adv["id"], user=ua)
    await hr_service.approve_advance(adv["id"], user=ub)
    await pay_advance(get_db(), adv["id"])
    return {"a": a, "ua": ua, "ub": ub, "o": o, "e1": e1, "e2": e2, "adv": adv}


def test_m341_employee_with_open_advance_cannot_be_deleted_or_silently_deactivated(db):
    async def go():
        from services import hr_service
        async with client() as c:
            w = await _advance_world(c)
            url = f"/api/master/employees/{w['e1']['id']}"
            dele = await c.delete(url, headers=w["a"])
            term = await c.patch(url, headers=w["a"], json={"status": "terminated"})
            off = await c.patch(url, headers=w["a"], json={"active": False})
            other = await c.patch(url, headers=w["a"], json={"position": "Kasir"})          # ubah lain tidak terganggu
            await hr_service.mark_advance_installment_paid(w["adv"]["id"], "2026-11", user=w["ua"])
            term2 = await c.patch(url, headers=w["a"], json={"status": "terminated"})
            still = await db.employees.find_one({"id": w["e1"]["id"]})
            sure = await c.patch(url, headers=w["a"], json={"status": "terminated", "confirm_open_advance": True})
            log = await db.audit_log.find_one({"entity_type": "employees", "entity_id": w["e1"]["id"],
                                               "reason": {"$ne": None}})
            free = await c.delete(f"/api/master/employees/{w['e2']['id']}", headers=w["a"])
            doc = await db.employees.find_one({"id": w["e1"]["id"]})
        return dele, term, off, other, term2, still, sure, log, free, doc

    dele, term, off, other, term2, still, sure, log, free, doc = run(go())
    assert dele.status_code == 409 and _err(dele)["code"] == "MASTER_IN_USE"
    assert "kasbon" in _err(dele)["message"] and "Rp1.500.000" in _err(dele)["message"]
    for r in (term, off):
        assert r.status_code == 409 and _err(r)["code"] == "EMPLOYEE_HAS_ADVANCE", r.text
        assert "Rp1.500.000" in _err(r)["message"]
    assert other.status_code == 200, other.text
    assert "Rp1.000.000" in _err(term2)["message"]                          # sisa sesudah satu cicilan dibayar
    assert still["status"] == "active" and still["deleted_at"] is None
    assert sure.status_code == 200 and doc["status"] == "terminated" and "confirm_open_advance" not in doc
    assert "Rp1.000.000" in log["reason"]                                    # keputusan sadar tercatat
    assert free.status_code == 200, free.text


def test_m341_employee_with_payroll_history_cannot_be_deleted(db):
    async def go():
        from services import hr_service
        async with client() as c:
            w = await _advance_world(c)
            for e in (w["e1"], w["e2"]):
                await hr_service.set_salary_master(e["id"], {"basic_salary": 5_000_000, "bpjs_enrolled": False,
                                                             "ptkp_status": "TK/0"}, user=w["ua"])
            p = await hr_service.create_payroll({"period": "2026-11", "outlet_id": w["o"]["id"]}, user=w["ua"])
            dup = await c.post("/api/hr/payroll", headers=w["a"], json={"period": "2026-11", "outlet_id": w["o"]["id"]})
            blocked = await c.delete(f"/api/master/employees/{w['e2']['id']}", headers=w["a"])
            await hr_service.cancel_payroll(p["id"], "Salah periode", user=w["ua"])
            free = await c.delete(f"/api/master/employees/{w['e2']['id']}", headers=w["a"])
        return dup, blocked, free, w

    dup, blocked, free, w = run(go())
    assert blocked.status_code == 409 and "payroll" in _err(blocked)["message"]
    assert "Terminated" in _err(blocked)["message"]                          # diarahkan ke status keluar
    assert free.status_code == 200                                            # payroll batal bukan riwayat
    assert dup.status_code == 409 and "Toko T1" in _err(dup)["message"] and w["o"]["id"] not in _err(dup)["message"]


def test_m341_excel_import_cannot_terminate_employee_with_advance(db):
    async def go():
        from services import excel_import_service as x
        async with client() as c:
            w = await _advance_world(c)
        rows = [{"code": k, "full_name": k, "outlet_code": "T1", "status": "terminated"} for k in ("E1", "E2")]
        res = await x.commit_import("employees", rows, "u-a")
        return res, {e["code"]: e["status"] async for e in db.employees.find({})}, w

    res, st, _w = run(go())
    assert res["updated"] == 1 and "kasbon" in res["errors"][0]["error"]
    assert st == {"E1": "active", "E2": "terminated"}


# ───────────────────────────── M-387 ─────────────────────────────

def test_m387_new_outlet_needs_brand_and_brand_cannot_be_cleared(db):
    async def go():
        admin = await make_user(db, ["*"], uid="u-adm")
        async with client() as c:
            none = await c.post("/api/master/outlets", headers=admin, json={"code": "T9", "name": "Toko 9"})
            o = await _store(c, admin)
            clear = await c.patch(f"/api/master/outlets/{o['id']}", headers=admin, json={"brand_id": None})
            # toko lama tanpa brand tetap bisa diubah, lalu diberi brand
            await db.outlets.insert_one({"id": "o-lama", "code": "TL", "name": "Toko Lama", "deleted_at": None})
            old = await c.patch("/api/master/outlets/o-lama", headers=admin, json={"phone": "021"})
            give = await c.patch("/api/master/outlets/o-lama", headers=admin, json={"brand_id": o["brand_id"]})
        return none, clear, old, give

    none, clear, old, give = run(go())
    assert none.status_code == 400 and _err(none)["field"] == "brand_id"
    assert clear.status_code == 400 and _err(clear)["field"] == "brand_id"
    assert old.status_code == 200, old.text
    assert give.status_code == 200 and give.json()["data"]["brand_id"]
