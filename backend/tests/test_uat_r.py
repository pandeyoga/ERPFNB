"""Uji lapangan IJ — HR, data induk, pelanggan, dan reservasi (paket R), tanpa jaringan.

Data lewat produsen asli (penjualan harian, service charge, payroll, `/me`, impor, reservasi, poin, voucher) dan HTTP
dengan aplikasi FastAPI asli; balapan memakai `tests/race.py`.
"""
import datetime as dt

import pytest

from tests.test_p3_hr_races import A, B, STAFF, _base, _code, app, call, db, run  # noqa: F401 (fixture)
from tests.test_uat_i_2 import SC, _approved, _sales, today  # noqa: F401 (fixture)

PR = "/api/hr/payroll"
P = {"period": "2026-12", "outlet_id": "o-1"}


def _msg(r) -> str:
    return ((r.json().get("errors") or [{}])[0]).get("message") or ""


async def _payroll(app) -> dict:
    r = await call(app, "POST", PR, P)
    assert r.status_code == 200, r.text
    return r.json()["data"]


# ───────────────────────────── 1: service charge yang tidak ikut payroll ─────────────────────────────

def test_r1_payroll_dengan_service_charge_belum_diposting_ditolak_sampai_dikonfirmasi(app, db, today):
    async def go():
        await _base(db)
        await _sales(db, "2026-12-10", 100_000)
        s = await _approved(app)
        p = await _payroll(app)
        out = {"create": p, "tolak": await call(app, "POST", f"{PR}/{p['id']}/approve", user=B)}
        out["status"] = (await db.payroll_cycles.find_one({"id": p["id"]}))["status"]
        yakin = {"confirm_unposted_variable": True}
        out["setuju"] = await call(app, "POST", f"{PR}/{p['id']}/approve", yakin, user=B)
        out["sc_a"] = await call(app, "POST", f"{SC}/{s['id']}/post", {"confirm_incomplete": True}, user=B)
        out["tolak2"] = await call(app, "POST", f"{PR}/{p['id']}/post", user=B)
        out["je"] = await db.journal_entries.count_documents({"source_type": "payroll"})
        out["posting"] = await call(app, "POST", f"{PR}/{p['id']}/post", yakin, user=B)
        out["sc_b"] = await call(app, "POST", f"{SC}/{s['id']}/post", {"confirm_incomplete": True}, user=B)
        out["sc"] = (await call(app, "GET", f"{SC}/{s['id']}")).json()["data"]
        out["audit"] = {a["action"]: a.get("reason") async for a in db.audit_log.find({"entity_type": "payroll_cycle"})}
        out["doc"] = await db.payroll_cycles.find_one({"id": p["id"]})
        return out

    o = run(go())
    [row] = o["create"]["unposted_variable"]
    assert (row["kind"], row["status"], row["amount"]) == ("service_charge", "approved", 95_000)     # 5% L&B dipotong
    assert o["tolak"].status_code == 409 and _code(o["tolak"]) == "VARIABLE_PAY_NOT_POSTED" and o["status"] == "draft"
    assert "Toko Satu" in _msg(o["tolak"]) and "Rp 95.000" in _msg(o["tolak"]) and "buat ulang" in _msg(o["tolak"])
    assert o["setuju"].status_code == 200, o["setuju"].text
    assert "Batalkan payroll itu" in _msg(o["sc_a"])                              # masih ada jalan: batal lalu buat ulang
    assert o["tolak2"].status_code == 409 and o["je"] == 0
    assert o["posting"].status_code == 200 and "unposted_variable" not in o["posting"].json()["data"]
    assert "Payment" in _msg(o["sc_b"]) and "belum bisa memindahkannya" in _msg(o["sc_b"])           # jalan keluarnya
    assert o["sc"]["post_blocked"] == _msg(o["sc_b"])
    assert "Rp 95.000" in o["audit"]["approve"] and "Rp 95.000" in o["audit"]["post"] and not o["audit"]["create"]
    assert [o["doc"][f"{k}_unposted_confirm"]["by"] for k in ("approve", "post")] == [B["id"], B["id"]]


def test_r1_service_charge_yang_belum_dihitung_dan_insentif_ikut_diperingatkan(app, db, today):
    async def go():
        from services import hr_service
        await _base(db)
        p0 = await _payroll(app)                                     # belum ada penjualan → tidak ada yang tertinggal
        await call(app, "POST", f"{PR}/{p0['id']}/cancel", {"reason": "Buat ulang"})
        await _sales(db, "2026-12-10", 100_000)
        sch = await hr_service.create_scheme({"code": "BONUS", "name": "Bonus Toko", "scope_type": "outlet",
                                              "scope_id": "o-1", "rule_type": "pct_of_sales", "rule_data": {"pct": 0.01},
                                              "employee_ids": ["e-1"]}, user=A)
        await hr_service.calculate_incentive({"scheme_id": sch["id"], "period": "2026-12", "outlet_id": "o-1"}, user=A)
        return p0, await _payroll(app)

    p0, p = run(go())
    assert p0["unposted_variable"] == []
    assert [(r["kind"], r["status"], r["amount"]) for r in p["unposted_variable"]] == [
        ("service_charge", "not_calculated", 100_000), ("incentive", "calculated", 10_000)]
    assert "belum dihitung" in p["unposted_variable"][0]["message"] and "Bonus Toko" in p["unposted_variable"][1]["message"]


def test_r1_service_charge_terposting_tidak_menahan_payroll(app, db, today):
    async def go():
        await _base(db)
        await _sales(db, "2026-12-10", 100_000)
        s = await _approved(app)
        await call(app, "POST", f"{SC}/{s['id']}/post", {"confirm_incomplete": True}, user=B)
        p = await _payroll(app)
        return p, [await call(app, "POST", f"{PR}/{p['id']}/{a}", user=B) for a in ("approve", "post")]

    p, rs = run(go())
    assert p["unposted_variable"] == [] and p["total_gross"] == 4_095_000
    assert [r.status_code for r in rs] == [200, 200], [r.text for r in rs]


# ───────────────────────────── 2: toko baru & pengguna yang aksesnya mencakup semua toko ─────────────────────────────

def test_r2_toko_baru_menyebut_siapa_yang_kehilangan_angka_gabungan(app, db):
    """Tanpa akses otomatis; pemberian akses lewat PATCH pengguna yang sama dengan layar Pengguna (izin & audit)."""
    async def go():
        from tests.inprocess_api import client, make_user
        adm = await make_user(db, ["*"], uid="u-adm")
        master = await make_user(db, ["admin.master_data.manage"], uid="u-data", outlet_ids=["*"])
        async with client() as c:
            brand = (await c.post("/api/master/brands", headers=adm, json={"code": "B", "name": "Brand"})).json()["data"]["id"]

            async def toko(code, hdr=adm):
                r = await c.post("/api/master/outlets", headers=hdr, json={"code": code, "name": f"Toko {code}", "brand_id": brand})
                assert r.status_code == 200, r.text
                return r.json()["data"]["id"], (r.json().get("meta") or {}).get("access_review")

            t1, r1 = await toko("T1")
            t2, _ = await toko("T2")
            fin = await make_user(db, ["finance.report.profit_loss"], uid="u-fin", outlet_ids=[t1, t2])
            await make_user(db, ["outlet.daily_sales.create"], uid="u-kasir", outlet_ids=[t1])
            await make_user(db, [], uid="u-off", outlet_ids=[t1, t2], status="disabled")
            t3, r3 = await toko("T3")
            _, r4 = await toko("T4", master)
            u = (await c.get("/api/admin/users/u-fin", headers=adm)).json()["data"]
            grant = await c.patch("/api/admin/users/u-fin", headers=adm, json={"outlet_ids": [*u["outlet_ids"], t3]})
            tolak = await c.patch("/api/admin/users/u-fin", headers=master, json={"outlet_ids": [t1, t2, t3]})
            await c.patch(f"/api/master/outlets/{t2}", headers=adm, json={"active": False})
            biasa = await c.patch(f"/api/master/outlets/{t2}", headers=adm, json={"phone": "021"})
            await db.outlets.delete_many({"code": "T4"})
            await c.patch("/api/admin/users/u-fin", headers=adm, json={"outlet_ids": [t1, t3]})
            buka = await c.patch(f"/api/master/outlets/{t2}", headers=adm, json={"active": True})
            audit = await db.audit_log.count_documents({"entity_type": "user", "entity_id": "u-fin", "action": "update"})
        return r1, t3, r3, r4, grant, tolak, biasa, buka, audit, fin

    r1, t3, r3, r4, grant, tolak, biasa, buka, audit, _ = run(go())
    assert r1 is None                                                    # toko pertama: tidak ada yang "mencakup semua"
    assert (r3["outlet_id"], r3["can_grant"], [u["id"] for u in r3["users"]]) == (t3, True, ["u-fin"])
    assert r3["users"][0]["full_name"] and r3["users"][0]["roles"]
    assert r4 is None or "users" not in r4                               # tanpa izin pengguna: nama orang tidak disebut
    assert grant.status_code == 200 and tolak.status_code == 403 and audit == 2
    assert not biasa.json().get("meta")
    assert [u["id"] for u in buka.json()["meta"]["access_review"]["users"]] == ["u-fin"]


def test_r2_tanpa_izin_pengguna_hanya_mendapat_jumlah_dan_siapa_yang_diminta(app, db):
    async def go():
        from tests.inprocess_api import client, make_user
        adm = await make_user(db, ["*"], uid="u-adm")
        # admin data yang daftar tokonya ditulis satu per satu ikut kehilangan Group → tidak bisa memberi akses toko baru
        async with client() as c:
            brand = (await c.post("/api/master/brands", headers=adm, json={"code": "B", "name": "Brand"})).json()["data"]["id"]
            t1 = (await c.post("/api/master/outlets", headers=adm, json={"code": "T1", "name": "T1", "brand_id": brand})).json()["data"]["id"]
            data = await make_user(db, ["admin.master_data.manage", "admin.user.update"], uid="u-data", outlet_ids=[t1])
            r = await c.post("/api/master/outlets", headers=data, json={"code": "T2", "name": "T2", "brand_id": brand})
        return r

    rev = run(go()).json()["meta"]["access_review"]
    assert (rev["can_grant"], rev["count"]) == (False, 1) and len(rev["ask"]) == 1 and "users" not in rev
