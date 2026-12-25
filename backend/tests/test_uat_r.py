"""Uji lapangan IJ — HR, data induk, pelanggan, dan reservasi (paket R), tanpa jaringan.

Data lewat produsen asli (penjualan harian, service charge, payroll, `/me`, impor, reservasi, poin, voucher) dan HTTP
dengan aplikasi FastAPI asli; balapan memakai `tests/race.py`.
"""
import datetime as dt
import io

import pytest

from services import hr_service
from tests.test_p3_hr_races import A, B, STAFF, _base, _code, app, call, db, run  # noqa: F401 (fixture)
from tests.race import race, yield_db_ops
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
        await db.employees.update_one({"id": "e-1"}, {"$set": {"join_date": "2026-12-01"}})      # M-369: payroll pertama Desember
        await hr_service.set_salary_master("e-1", {"prior_income": "none"}, user=A)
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
        await _base(db)
        await db.employees.update_one({"id": "e-1"}, {"$set": {"join_date": "2026-12-01"}})      # M-369: payroll pertama Desember
        await hr_service.set_salary_master("e-1", {"prior_income": "none"}, user=A)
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
        await db.employees.update_one({"id": "e-1"}, {"$set": {"join_date": "2026-12-01"}})      # M-369: payroll pertama Desember
        await hr_service.set_salary_master("e-1", {"prior_income": "none"}, user=A)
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


# ───────────────────────────── 4: lembur kembar atau jamnya bertumpuk ─────────────────────────────

OT = "/api/me/overtime"


def _ot(date: str, start: str, end: str) -> dict:
    return {"date": date, "start_time": start, "end_time": end, "reason": "Stok opname"}


def test_r4_lembur_bertumpuk_ditolak_yang_bersebelahan_atau_sudah_batal_boleh(app, db):
    async def go():
        await _base(db)
        async def ajukan(*a):
            return await call(app, "POST", OT, _ot(*a), user=STAFF)
        satu = await ajukan("2026-12-10", "18:00", "20:00")
        out = {"kembar": await ajukan("2026-12-10", "18:00", "20:00"), "iris": await ajukan("2026-12-10", "19:00", "21:00"),
               "sambung": await ajukan("2026-12-10", "20:00", "22:00"),
               "malam": await ajukan("2026-12-11", "22:00", "02:00"), "besok": await ajukan("2026-12-12", "01:00", "03:00")}
        out["ganti"] = await ajukan("2026-12-13", "18:00", "20:00")
        await call(app, "POST", f"{OT}/{out['ganti'].json()['data']['id']}/cancel", user=STAFF)
        out["ulang"] = await ajukan("2026-12-13", "18:00", "20:00")
        out["satu"] = satu.json()["data"]
        out["n"] = await db.overtime_requests.count_documents({"date": "2026-12-10"})
        return out

    o = run(go())
    for k in ("kembar", "iris", "besok"):
        assert o[k].status_code == 409 and _code(o[k]) == "OVERTIME_OVERLAP", (k, o[k].text)
    assert o["satu"]["doc_no"] in _msg(o["iris"]) and "18:00" in _msg(o["iris"]) and "20:00" in _msg(o["iris"])
    assert "22:00" in _msg(o["besok"])                                        # lembur lewat tengah malam ikut dihitung
    assert [o[k].status_code for k in ("sambung", "malam", "ulang")] == [200] * 3 and o["n"] == 2


def test_r4_klik_ganda_bersamaan_hanya_menyimpan_satu(app, db, monkeypatch):
    async def go():
        await _base(db)
        yield_db_ops(monkeypatch)
        ok, errs = await race(*(call(app, "POST", OT, _ot("2026-12-10", "18:00", "20:00"), user=STAFF) for _ in range(3)))
        live = await db.overtime_requests.count_documents({"deleted_at": None, "status": "submitted"})
        return ok, errs, live

    ok, errs, live = run(go())
    assert not errs and live == 1 and sorted(r.status_code for r in ok) == [200, 409, 409]


def test_r4_dua_pengajuan_lama_yang_bertumpuk_tidak_bisa_disetujui_dua_duanya(app, db):
    async def go():
        await _base(db)
        a = (await call(app, "POST", OT, _ot("2026-12-10", "18:00", "20:00"), user=STAFF)).json()["data"]
        b = (await call(app, "POST", OT, _ot("2026-12-11", "18:00", "20:00"), user=STAFF)).json()["data"]
        await db.overtime_requests.update_one({"id": b["id"]}, {"$set": {"date": "2026-12-10"}})   # keadaan sebelum perbaikan
        rs = [await call(app, "POST", f"/api/hr/overtime/{x['id']}/approve", user=B) for x in (a, b)]
        q = (await call(app, "GET", "/api/approvals/queue?entity_type=overtime", user=B)).json()["data"]
        tolak = await call(app, "POST", f"/api/hr/overtime/{b['id']}/reject", {"note": "Kembar"}, user=B)
        return a, rs, q, tolak

    a, (r1, r2), q, tolak = run(go())
    assert r1.status_code == 200 and r2.status_code == 409 and _code(r2) == "OVERTIME_OVERLAP" and a["doc_no"] in _msg(r2)
    assert "18:00" in str(q) and "20:00" in str(q)                                   # penyetuju melihat jamnya
    assert tolak.status_code == 200


# ───────────────────────────── 8: kabar ke karyawan ─────────────────────────────

def test_r8_putusan_pengajuan_dikabarkan_ke_karyawan_dan_membuka_pengajuan_saya(app, db):
    async def go():
        await _base(db)
        async def kasbon():
            r = await call(app, "POST", "/api/me/advances", {"principal": 500_000, "terms_months": 2, "reason": "Berobat"},
                           user=STAFF)
            assert r.status_code == 200, r.text
            return r.json()["data"]["id"]
        k1, k2 = await kasbon(), await kasbon()
        rs = [await call(app, "POST", f"/api/hr/advances/{k1}/approve", {}, user=B),
              await call(app, "POST", f"/api/hr/advances/{k2}/reject", {"reason": "Masih ada cicilan"}, user=B)]
        o1 = (await call(app, "POST", OT, _ot("2026-12-10", "18:00", "20:00"), user=STAFF)).json()["data"]
        o2 = (await call(app, "POST", OT, _ot("2026-12-11", "18:00", "20:00"), user=STAFF)).json()["data"]
        rs += [await call(app, "POST", f"/api/hr/overtime/{o1['id']}/approve", {}, user=B),
               await call(app, "POST", f"/api/hr/overtime/{o2['id']}/reject", {"note": "Tidak dijadwalkan"}, user=B)]
        rb = await call(app, "POST", "/api/me/reimbursements", {"date": "2026-12-10", "category": "transport",
                                                               "amount": 50_000, "description": "Parkir"}, user=STAFF)
        rs.append(await call(app, "POST", f"/api/hr/reimbursements/{rb.json()['data']['id']}/approve", {}, user=B))
        rows = await db.notifications.find({"user_id": STAFF["id"]}).to_list(None)
        return [r.status_code for r in rs], {(n["source_id"]): n for n in rows}, len(rows), (k1, k2, o1["id"], o2["id"])

    codes, by, n, (k1, k2, o1, o2) = run(go())
    assert codes == [200] * 5 and n == 5                                         # satu kabar per putusan, tidak ganda
    assert by[k1]["link"] == by[k2]["link"] == "/me?tab=kasbon" and by[o1]["link"] == by[o2]["link"] == "/me?tab=lembur"
    assert "disetujui" in by[k1]["title"].lower() and "ditolak" in by[k2]["title"].lower()
    assert "Masih ada cicilan" in by[k2]["body"] and "Tidak dijadwalkan" in by[o2]["body"]
    assert "18:00" in by[o1]["body"]


def test_r8_kasbon_yang_dibuatkan_hr_juga_dikabarkan_ke_karyawannya(app, db):
    async def go():
        await _base(db)
        r = await call(app, "POST", "/api/hr/advances", {"employee_id": "e-1", "principal": 300_000, "terms_months": 1,
                                                        "reason": "Berobat"})
        k = r.json()["data"]["id"]
        await call(app, "POST", f"/api/hr/advances/{k}/submit", {})
        ok = await call(app, "POST", f"/api/hr/advances/{k}/approve", {}, user=B)
        assert ok.status_code == 200, ok.text
        return {n["user_id"]: n["link"] async for n in db.notifications.find({"source_id": k, "type": "done"})}

    assert run(go()) == {A["id"]: "/hr/compensation?tab=advances", STAFF["id"]: "/me?tab=kasbon"}


def test_r8_kasbon_bisa_dibatalkan_pemiliknya_selama_belum_diputuskan(app, db):
    async def go():
        await _base(db)
        async def kasbon():
            return (await call(app, "POST", "/api/me/advances", {"principal": 500_000, "terms_months": 2,
                                                                "reason": "Berobat"}, user=STAFF)).json()["data"]["id"]
        k1, k2 = await kasbon(), await kasbon()
        out = [await call(app, "POST", f"/api/me/advances/{k1}/cancel", user=A),          # bukan miliknya
               await call(app, "POST", f"/api/me/advances/{k1}/cancel", user=STAFF),
               await call(app, "POST", f"/api/hr/advances/{k1}/approve", {}, user=B)]
        await call(app, "POST", f"/api/hr/advances/{k2}/approve", {}, user=B)
        out.append(await call(app, "POST", f"/api/me/advances/{k2}/cancel", user=STAFF))
        return out, [d["status"] async for d in db.employee_advances.find({"id": {"$in": [k1, k2]}}).sort("doc_no", 1)]

    (lain, ok, setuju, telat), st = run(go())
    assert lain.status_code in (400, 404) and ok.status_code == 200 and st == ["cancelled", "approved"]
    assert setuju.status_code in (400, 409) and telat.status_code == 409 and "sudah" in _msg(telat)


def test_r8_batal_bersamaan_dengan_persetujuan_hr_satu_yang_menang(app, db, monkeypatch):
    """Karyawan membatalkan tepat saat HR menyetujui: satu putusan yang tersimpan, dan uangnya belum keluar."""
    async def go():
        await _base(db)
        k = (await call(app, "POST", "/api/me/advances", {"principal": 500_000, "terms_months": 2, "reason": "Berobat"},
                        user=STAFF)).json()["data"]["id"]
        yield_db_ops(monkeypatch)
        ok, errs = await race(call(app, "POST", f"/api/hr/advances/{k}/approve", {}, user=B),
                              call(app, "POST", f"/api/me/advances/{k}/cancel", user=STAFF, key="batal-1"),
                              call(app, "POST", f"/api/me/advances/{k}/cancel", user=STAFF, key="batal-2"))
        d = await db.employee_advances.find_one({"id": k})
        return ok, errs, d["status"], await db.journal_entries.count_documents({"source_id": k})

    ok, errs, st, jurnal = run(go())
    assert not errs and [r.status_code for r in ok].count(200) == 1, [(r.status_code, r.text[:200]) for r in ok]
    assert all(r.status_code in (200, 400, 409) for r in ok)
    assert (st, jurnal) in (("cancelled", 0), ("approved", 0)), (st, jurnal)


# ───────────────────────────── 5, 6, 7: impor Excel ─────────────────────────────

def _isi_template(jenis: str, rows: list[dict], *, contoh: bool) -> bytes:
    """Berkas dari template asli yang diunduh, contohnya dibiarkan atau dihapus/diganti seperti petunjuk di layar."""
    from openpyxl import load_workbook
    from services import excel_import_service as x
    wb = load_workbook(io.BytesIO(x.generate_template(jenis)))
    ws = wb.active
    if not contoh:
        ws.delete_rows(2)
    for r in rows:
        ws.append([r.get(k) for k, _l, _e in x.ENTITY_CONFIGS[jenis]["template_columns"]])
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


async def _unggah(app, aksi: str, jenis: str, isi: bytes):
    import httpx
    from tests.test_p3_hr_races import _token
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://erp.test") as c:
        return await c.post(f"/api/admin/bulk-import/{aksi}/{jenis}", headers={"Authorization": f"Bearer {_token(A)}"},
                            files={"file": ("data.xlsx", isi)})


def _staf(n: int, **kw) -> dict:
    return {"code": f"S{n}", "full_name": f"Staf {n}", "outlet_code": "T1", "status": "active", **kw}


@pytest.mark.parametrize("jenis", ["items", "vendors", "employees", "coa", "customers"])
def test_r5_baris_contoh_dikenali_dari_isinya(jenis):
    from services import excel_import_service as x
    cols = x.ENTITY_CONFIGS[jenis]["template_columns"]
    data = {**{k: ex for k, _l, ex in cols}, "code": "9911", "name": "Data Saya", "full_name": "Data Saya", "category": "Bar",
            "unit": "pcs", "cost_method": "avg", "type": "asset", "normal_balance": "Dr", "outlet_code": "T1"}
    for contoh in (True, False):
        out = x.parse_excel(jenis, _isi_template(jenis, [data, {**data, "code": "9912"}], contoh=contoh))
        assert [r["code"] for r in out["valid_rows"]] == ["9911", "9912"], (contoh, out)
        assert out["total_rows"] == 2 and out["sample_skipped"] is contoh


def test_r6_alasan_per_baris_dan_peringatan_email_tanpa_akun_ikut_dikirim(app, db):
    async def go():
        await _base(db)
        rows = [_staf(1, email="belum-ada@contoh.com"), _staf(2, outlet_code="TIDAK-ADA"), _staf(3, email=STAFF["email"]),
                _staf(4, full_name=None)]
        r = await _unggah(app, "commit", "employees", _isi_template("employees", rows, contoh=False))
        assert r.status_code == 200, r.text
        return r.json()["data"]

    d = run(go())
    res = d["import_result"]
    assert (res["created"], res["skipped"]) == (1, 2)
    assert [(e["row_num"], e["data"]["code"]) for e in res["errors"]] == [(3, "S2"), (4, "S3")]     # nomor baris di Excel
    assert "TIDAK-ADA" in res["errors"][0]["error"] and "karyawan lain" in res["errors"][1]["error"]
    assert res["warnings"][0]["row_num"] == 2 and "belum-ada@contoh.com" in res["warnings"][0]["message"]
    assert d["invalid_rows"][0]["row_num"] == 5 and "Full Name wajib diisi" in d["invalid_rows"][0]["errors"]


def test_r7_sel_kosong_tidak_menghapus_data_tersimpan(app, db):
    lama = {"vendors": ("vendors", {"code": "V1", "name": "PT Lama", "phone": "021-555", "bank_account": "1234567890",
                                    "payment_terms_days": "45"}),
            "customers": ("ar_customers", {"code": "C1", "name": "PT Lama", "email": "a@contoh.com", "credit_limit": "5000000",
                                           "payment_terms_days": "21"}),
            "items": ("items", {"code": "I1", "name": "Gula", "category": "Bar", "unit": "kg", "std_cost": "15000",
                                "cost_method": "fifo", "min_stock": "7"}),
            "employees": ("employees", {**_staf(1), "npwp": "012345678901000", "position": "Kasir", "status": "leave"}),
            "coa": ("chart_of_accounts", {"code": "1199", "name": "Kas Uji", "type": "asset", "normal_balance": "Dr",
                                          "parent_code": "1000", "is_header": "TRUE"})}
    wajib = {"items": ("category", "unit"), "employees": ("full_name", "outlet_code"), "coa": ("type", "normal_balance")}

    async def go():
        await _base(db)
        out = {}
        for jenis, (coll, row) in lama.items():
            await _unggah(app, "commit", jenis, _isi_template(jenis, [row], contoh=True))
            before = await db[coll].find_one({"code": row["code"], "deleted_at": None}, {"_id": 0, "updated_at": 0})
            sisa = {"code": row["code"], "name": row.get("name"), **{k: row[k] for k in wajib.get(jenis, ())}}
            r = await _unggah(app, "commit", jenis, _isi_template(jenis, [sisa], contoh=True))
            assert r.json()["data"]["import_result"]["updated"] == 1, r.text
            out[jenis] = (before, await db[coll].find_one({"code": row["code"], "deleted_at": None}, {"_id": 0, "updated_at": 0}))
        return out

    for jenis, (before, after) in run(go()).items():
        assert before == after, jenis


def test_r5_berkas_lebih_dari_batas_ditolak_bukan_dipotong_diam_diam():
    from core.exceptions import ValidationError
    from services import excel_import_service as x
    with pytest.raises(ValidationError, match=r"1\.001 baris, paling banyak 1\.000 per"):
        x.parse_excel("vendors", _isi_template("vendors", [{"code": f"V{i}", "name": "X"} for i in range(1001)], contoh=True))


def test_r5_berkas_dengan_judul_kolom_asing_tidak_dianggap_baris_contoh():
    import io
    import pandas as pd
    from services import excel_import_service as x
    buf = io.BytesIO()
    pd.DataFrame([{"Kolom A": "1", "Kolom B": "2"}]).to_excel(buf, index=False)
    out = x.parse_excel("vendors", buf.getvalue())
    assert not out["sample_skipped"] and out["summary"] == {"valid": 0, "invalid": 1}


def test_r5_angka_dan_tanggal_dari_excel_terbaca_utuh():
    """Kolom angka yang sebagian kosong dulu terbaca desimal ("1234567890.0"); sel tanggal membawa jam."""
    from services import excel_import_service as x
    out = x.parse_excel("employees", _isi_template("employees", [
        _staf(1, npwp=123456789012345, join_date=dt.datetime(2026, 1, 15)), _staf(2)], contoh=False))
    assert out["valid_rows"][0]["npwp"] == "123456789012345" and out["valid_rows"][0]["join_date"] == "2026-01-15"


# ───────────────────────────── 10, 11, 15: reservasi ─────────────────────────────

RS = "/api/reservations"


def _rsv(hari: int, **over) -> dict:
    from core.clock import days_ago_str
    return {"outlet_id": "o-1", "reservation_date": days_ago_str(-hari), "reservation_time": "19:00", "pax": 2,
            "customer_name": "Tamu Satu", "customer_phone": "0812 7777 0001", **over}


def test_r10_tidak_hadir_baru_bisa_pada_harinya(app, db):
    async def go():
        await _base(db)
        async def terkonfirmasi(hari, hp):
            r = (await call(app, "POST", RS, _rsv(hari, customer_phone=hp))).json()["data"]
            await call(app, "POST", f"{RS}/{r['id']}/status", {"status": "confirmed"})
            return r["id"]
        besok, kini = await terkonfirmasi(1, "081277770001"), await terkonfirmasi(0, "081277770002")
        rs = [await call(app, "POST", f"{RS}/{x}/status", {"status": "no_show"}) for x in (besok, kini)]
        return rs, (await db.reservations.find_one({"id": besok}))["status"]

    (belum, bisa), st = run(go())
    assert belum.status_code == 400 and "Tidak Hadir" in _msg(belum) and st == "confirmed"
    assert bisa.status_code == 200, bisa.text


def test_r11_tanggal_lampau_dan_nomor_hp_asal_ditolak_di_form_staf_dan_tamu(app, db):
    async def go():
        await _base(db)
        out = {"lampau": await call(app, "POST", RS, _rsv(-1)), "hari_ini": await call(app, "POST", RS, _rsv(0))}
        for n, hp in enumerate(("12ab", "081234", "0812 7777 00ab", "abc")):
            out[f"hp{n}"] = await call(app, "POST", RS, _rsv(2, customer_phone=hp))
            out[f"tamu{n}"] = await call(app, "POST", "/api/public/reservations", _rsv(2, customer_phone=hp))
        out["tamu_lampau"] = await call(app, "POST", "/api/public/reservations", _rsv(-1))
        r = (await call(app, "POST", RS, _rsv(3))).json()["data"]
        out["pindah_lampau"] = await call(app, "POST", f"{RS}/{r['id']}/reschedule",
                                          {"new_date": _rsv(-1)["reservation_date"], "new_time": "18:00"})
        out["ubah_lampau"] = await call(app, "PUT", f"{RS}/{r['id']}", {"reservation_date": _rsv(-2)["reservation_date"]})
        out["ubah_hp"] = await call(app, "PUT", f"{RS}/{r['id']}", {"customer_phone": "12"})
        # reservasi lama yang tanggalnya sudah lewat dan nomornya pendek tetap bisa dilengkapi catatannya
        lama = {"reservation_date": "2026-01-05", "customer_phone": "123"}
        await db.reservations.update_one({"id": r["id"]}, {"$set": lama})
        out["catatan"] = await call(app, "PUT", f"{RS}/{r['id']}", {**lama, "outlet_notes": "Sudah dihubungi"})
        return out, await db.reservations.count_documents({})

    o, n = run(go())
    assert o["hari_ini"].status_code == 200 and o["catatan"].status_code == 200, o["catatan"].text
    for k in ("lampau", "tamu_lampau", "pindah_lampau", "ubah_lampau"):
        assert o[k].status_code == 400 and "sudah lewat" in _msg(o[k]), (k, o[k].text)
    for k in [f"hp{i}" for i in range(4)] + [f"tamu{i}" for i in range(4)] + ["ubah_hp"]:
        assert o[k].status_code in (400, 422) and "Nomor HP" in _msg(o[k]), (k, o[k].text)
    assert n == 2


def test_r15_situs_hanya_menjanjikan_whatsapp_bila_aktif():
    """M-258: kalimat WhatsApp di formulir tamu bergantung pada jawaban server, bukan janji tetap."""
    import pathlib
    akar = pathlib.Path(__file__).resolve().parents[2]
    form = (akar / "frontend/src/pages/public/Reservation.jsx").read_text(encoding="utf-8")
    assert "akan dikirim ke nomor ini" not in form and "akan menghubungi nomor" not in form
    assert "/api/public/contact-channels" in form and "submitted.whatsapp_sent" in form


# ═════════════════════════════ IJ-12 / IJ-13 — struk & voucher di kasir ═════════════════════════════

HP = "081234567890"


async def _poin(app, struk: str, toko: str = "o-1", **over):
    return await call(app, "POST", "/api/outlet/loyalty/cashier/add-points", {
        "phone": HP, "amount_idr": 50_000, "order_ref": struk, "outlet_id": toko, "consent_membership": True, **over})


def test_r12_nomor_struk_sama_walau_beda_huruf_dan_spasi(app, db):
    async def go():
        await _base(db)
        rs = [await _poin(app, s) for s in ("UJI-001", "uji-001", " Uji - 001 ", "UJI-002")]
        rs.append(await _poin(app, "uji-001", "o-2"))                       # toko lain mencetak nomor yang sama
        # baris lama tersimpan persis seperti diketik (sebelum disamakan), termasuk bentuk tanpa toko
        await db.loyalty_transactions.update_one({"reference_id": "o-1:UJI-002"}, {"$set": {"reference_id": "o-1:uji 0(02"}})
        lama = [await _poin(app, "UJI 0(02")]
        await db.loyalty_transactions.update_one({"reference_id": "o-1:uji 0(02"}, {"$set": {"reference_id": "uji-003"}})
        lama += [await _poin(app, s) for s in ("uji-003", "UJI-00")]
        return rs, lama, await db.loyalty_transactions.count_documents({"reference_type": "cashier_entry"})

    rs, lama, n = run(go())
    assert [r.status_code for r in rs] == [200, 409, 409, 200, 200], [r.text for r in rs]
    assert "uji-001" in _msg(rs[1]) and "sudah pernah" in _msg(rs[1])
    assert [r.status_code for r in lama] == [409, 409, 200] and n == 4


def test_r12_nomor_hp_salah_ditolak_saat_dicari_bukan_di_akhir(app, db):
    async def go():
        await _base(db)
        return [await call(app, "GET", f"/api/outlet/loyalty/cashier/lookup?phone={p}") for p in ("12ab", HP)]

    salah, baru = run(go())
    assert salah.status_code == 400 and "Nomor HP tidak valid" in _msg(salah)
    assert baru.status_code == 200 and baru.json()["data"] is None


async def _voucher(db, app) -> str:
    """Penukaran hadiah lewat produsennya; → kode voucher."""
    from models.reward import RewardCreate
    from services import reward_service
    await _poin(app, "MODAL-1")
    c = await db.customers.find_one({})
    await db.customers.update_one({"id": c["id"]}, {"$set": {"total_points": 5000}})
    rw = await reward_service.create_reward(db, RewardCreate(name="Potongan", description="d", category="voucher", points_required=10,
                                                             discount_type="fixed", discount_value=10_000))
    return (await reward_service.redeem_reward(db, c["id"], rw.id)).voucher_code


def test_r13_voucher_di_laporan_penjualan_yang_diajukan_tidak_bisa_diklaim_kasir(app, db):
    from core.clock import date_label, today_local
    from services import outlet_service
    hari = today_local().isoformat()

    async def go():
        await _base(db)
        kode = await _voucher(db, app)
        toko = {"id": "u-toko", "full_name": "Toko", "permissions": ["outlet.daily_sales.create"], "outlet_ids": ["o-1"]}
        d = await outlet_service.upsert_daily_sales_draft({
            "outlet_id": "o-1", "sales_date": hari, "voucher_code": kode,
            "channels": [{"channel": "dine_in", "label": "Dine-in", "gross": 200_000, "discount": 0, "net": 200_000}],
            "revenue_buckets": [{"bucket": "food", "label": "Food", "amount": 200_000}], "payment_breakdown": []}, user=toko)
        await db.daily_sales.update_one({"id": d["id"]}, {"$set": {"status": "submitted"}})
        cek = await call(app, "GET", f"/api/outlet/vouchers/verify/{kode}")
        klaim = await call(app, "POST", "/api/outlet/vouchers/claim", {"code": kode, "outlet_id": "o-1"})
        tersimpan = (await db.redemptions.find_one({"voucher_code": kode}))["status"]
        await db.daily_sales.update_one({"id": d["id"]}, {"$set": {"status": "rejected"}})   # ditolak → laporan melepas kodenya
        return d, cek.json()["data"], klaim.json()["data"], tersimpan, (
            await call(app, "POST", "/api/outlet/vouchers/claim", {"code": kode, "outlet_id": "o-1"})).json()["data"]

    d, cek, klaim, tersimpan, lagi = run(go())
    assert klaim["success"] is False and klaim["status"] == "in_daily_sales" and tersimpan == "pending"
    assert date_label(hari) in klaim["message"] and "laporan penjualan" in klaim["message"].lower()
    assert cek["valid"] is False and cek["message"] == klaim["message"]
    assert lagi["success"] is True, lagi


def test_r_klaim_voucher_wajib_menyebut_toko_bila_akses_lebih_dari_satu(app, db):
    async def go():
        await _base(db)
        kode = await _voucher(db, app)
        tanpa = (await call(app, "POST", "/api/outlet/vouchers/claim", {"code": kode})).json()["data"]
        ada = (await call(app, "POST", "/api/outlet/vouchers/claim", {"code": kode, "outlet_id": "o-2"})).json()["data"]
        return tanpa, ada, (await db.redemptions.find_one({"voucher_code": kode}))["claimed_outlet_id"]

    tanpa, ada, toko = run(go())
    assert tanpa["success"] is False and "Pilih toko" in tanpa["message"]
    assert ada["success"] is True and toko == "o-2"


# ═════════════════════════════ Temuan ringan ═════════════════════════════

def test_r_nik_npwp_email_karyawan_diperiksa_hanya_bila_diubah(app, db):
    M = "/api/master/employees"

    async def go():
        await _base(db)
        dasar = {"full_name": "Sari", "outlet_id": "o-1", "position": "Kasir"}
        salah = [await call(app, "POST", M, {**dasar, "code": f"S{n}", **isi}) for n, isi in enumerate((
            {"nik": "12345"}, {"npwp": "abc"}, {"email": "bukan-email"}, {"nik": "3171abc234567890001"}))]
        baik = await call(app, "POST", M, {**dasar, "code": "S9", "nik": "3171 2345 6789 0001",
                                           "npwp": "01.234.567.8-901.000", "email": "sari@contoh.com"})
        id_ = baik.json()["data"]["id"]
        await db.employees.update_one({"id": id_}, {"$set": {"nik": "12345", "npwp": "abc"}})     # data lama
        ubah = await call(app, "PATCH", f"{M}/{id_}", {"position": "Barista", "nik": "12345", "npwp": "abc"})
        tolak = await call(app, "PATCH", f"{M}/{id_}", {"nik": "999"})
        return salah, baik, ubah, tolak

    salah, baik, ubah, tolak = run(go())
    assert [r.status_code for r in salah] == [400] * 4
    assert ["NIK harus 16" in _msg(salah[0]), "NPWP harus 15" in _msg(salah[1]), "Email" in _msg(salah[2]),
            "NIK harus 16" in _msg(salah[3])] == [True] * 4
    assert baik.status_code == 200 and ubah.status_code == 200, (baik.text, ubah.text)
    assert tolak.status_code == 400


def test_r_daftar_aturan_bisnis_memuat_nama_yang_diisi(app, db):
    async def go():
        await _base(db)
        await call(app, "POST", "/api/admin/business-rules", {
            "rule_type": "service_charge_policy", "scope_type": "group", "scope_id": "*", "name": "SC Bandung 5%",
            "rule_data": {"service_charge_pct": 0.05, "lb_pct": 0.01, "ld_pct": 0, "allocation_method": "equal",
                          "default_working_days": 22}, "active": True})
        return (await call(app, "GET", "/api/admin/business-rules?rule_type=service_charge_policy")).json()["data"]

    assert "SC Bandung 5%" in [r.get("name") for r in run(go())]


def test_r_voucher_yang_isinya_belum_diatur_tidak_memotong_poin(app, db):
    from services import reward_service

    async def go():
        await _base(db)
        await _voucher(db, app)
        c, rw = await db.customers.find_one({}), await db.rewards.find_one({})
        await db.rewards.update_one({"id": rw["id"]}, {"$set": {"discount_type": None, "discount_value": None}})   # data lama
        with pytest.raises(ValueError, match="nilai potongannya belum diatur"):
            await reward_service.redeem_reward(db, c["id"], rw["id"])
        return c["total_points"], (await db.customers.find_one({}))["total_points"], await db.redemptions.count_documents({})

    awal, akhir, n = run(go())
    assert awal == akhir and n == 1
