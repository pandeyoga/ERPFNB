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
