"""Temuan uji layar paket C dan F: jurnal, persetujuan, aset, tutup buku.

- Pemberitahuan "menunggu posting" sampai ke orang keuangan yang daftar tokonya berisi semua toko (bukan '*').
- Pengajuan jurnal yang ditolak dikabarkan ke pembuatnya beserta alasannya.
- Jatah jurnal rekonsiliasi kecil dibatasi per orang per hari: nominal besar yang dipecah tetap diposting orang lain.
- Jurnal perolehan aset ("dibayar dari bank") diposting orang lain, dengan sumber jurnal yang sama.
- Nominal persetujuan budget = beban saja; pengajuan jurnal yang tersisa ikut dicek saat tutup buku.
Tanpa jaringan; data lewat produsen asli.
"""
import pytest

from core.exceptions import ConflictError, ValidationError
from tests.inprocess_api import client, make_user
from tests.test_uat_c import MGR, STAFF, _n_je, _recon, _row, db, run  # noqa: F401 — fixture
from tests.test_uat_f import A, _aset, _base as _base_f, _je, _outlets_of

JE = "finance.journal_entry"


async def _notif(db, uid: str) -> list[dict]:  # noqa: F811
    return await db.notifications.find({"user_id": uid}).to_list(None)


# ───────────── penerima pemberitahuan & penolakan ─────────────

def test_pemosting_dengan_daftar_semua_toko_ikut_dikabari(db):  # noqa: F811
    """Dulu: hanya pengguna '*' yang dikabari; orang keuangan yang tokonya ditulis satu per satu tidak pernah tahu."""
    from core.security import users_with_any_perm

    async def go():
        coa = (await _base_f(db))["coa"]
        maker = await make_user(db, [f"{JE}.create", f"{JE}.read"])
        semua = await make_user(db, [f"{JE}.post", f"{JE}.read"], outlet_ids=["o-1", "o-2"])
        satu = await make_user(db, [f"{JE}.post", f"{JE}.read"], outlet_ids=["o-1"])
        async with client() as c:
            r = await c.post("/api/finance/journals/manual", headers=maker, json={
                "submit": True, "entry_date": "2026-12-01", "description": "Koreksi kantor", "lines": [
                    {"coa_id": coa["5304"], "dr": 750_000}, {"coa_id": coa["1110"], "cr": 750_000}]})
            assert r.status_code == 200, r.text
            rid = r.json()["data"]["id"]
            assert len(await _notif(db, semua["X-Test-User"])) == 1
            assert await _notif(db, satu["X-Test-User"]) == []            # dokumen pusat: bukan urusan orang satu toko
            assert await _notif(db, maker["X-Test-User"]) == []
            # toko ketiga dibuka → daftar lama tidak lagi mencakup semuanya
            await db.outlets.insert_one({"id": "o-3", "code": "T3", "name": "Toko 3", "active": True, "deleted_at": None})
            scoped = {u["id"]: u["_outlet_scope_all"] for u in await users_with_any_perm([f"{JE}.post"])}
            assert scoped[semua["X-Test-User"]] is False and scoped[A["id"]] is True
            await db.outlets.delete_one({"id": "o-3"})

            # ditolak → pembuat dikabari beserta alasannya, dan bisa melihat pengajuannya
            r = await c.post(f"/api/finance/journals/requests/{rid}/reject", json={"reason": "akunnya salah"}, headers=semua)
            assert r.status_code == 200, r.text
            kabar = await _notif(db, maker["X-Test-User"])
            assert len(kabar) == 1 and "akunnya salah" in kabar[0]["body"] and "Rp 750.000" in kabar[0]["body"]
            mine = (await c.get("/api/finance/journals/requests", params={"status": "rejected", "mine": True}, headers=maker)).json()["data"]
            assert [(x["id"], x["rejected_reason"]) for x in mine] == [(rid, "akunnya salah")]
            assert (await c.get("/api/finance/journals/requests", params={"status": "rejected", "mine": True},
                                headers=semua)).json()["data"] == []

            # menarik pengajuan sendiri tidak mengirim kabar ke diri sendiri
            r = await c.post("/api/finance/journals/manual", headers=maker, json={
                "submit": True, "entry_date": "2026-12-01", "description": "Ditarik", "lines": [
                    {"coa_id": coa["5304"], "dr": 1_000}, {"coa_id": coa["1110"], "cr": 1_000}]})
            await c.post(f"/api/finance/journals/requests/{r.json()['data']['id']}/reject", json={"reason": "batal"}, headers=maker)
            assert len(await _notif(db, maker["X-Test-User"])) == 1
    run(go())


# ───────────── jatah rekonsiliasi per hari ─────────────

def test_rekonsiliasi_dipecah_kecil_tetap_butuh_orang_kedua(db):  # noqa: F811
    from services._bank_recon import journal_link, rules
    from services.ai_finance import recon

    async def go():
        coa, s, _an = await _recon(db, [("POTONGAN A", -90_000)] * 4 + [("BIAYA ADM", -90_000)] * 4)
        await rules.save_rule({"name": "Potongan", "keywords": "potongan", "direction": "out", "coa_id": coa["5304"]}, user=STAFF)
        res = await rules.apply_rules(s["id"], user=STAFF)                              # 360 rb dari jatah 500 rb
        assert (res["applied"], res["submitted"]) == (4, 0)
        an = await recon.analyze(s["id"], STAFF, use_ai=False)
        assert an["batas_langsung"] == {"per_jurnal": 100_000, "per_hari": 500_000, "sisa_hari_ini": 140_000}
        ids = [r["row_id"] for r in an["rows"] if r["status"] == "usulan"]
        out = await recon.apply(s["id"], row_ids=ids, user=STAFF, analysis_id=an["analysis_id"])
        assert (len(out["posted"]), len(out["submitted"]), out["failed"]) == (1, 3, [])     # sisanya menunggu orang lain
        assert await _n_je(db) == 5
        # jatah tiap orang sendiri-sendiri, dan jurnal yang sudah diperiksa orang kedua tidak dihitung
        from services._finance import journal_requests as jr
        for x in out["submitted"]:
            await jr.post_request(x["request_id"], user=MGR)
        assert (await journal_link.small_allowance(MGR)).room == journal_link.SMALL_DAY_LIMIT_SEN
        assert (await journal_link.small_allowance(STAFF)).room == 50_000 * 100
        assert all([(await _row(db, s["id"], r))["matched"] for r in ids])
    run(go())


# ───────────── perolehan aset butuh orang kedua ─────────────

def test_aset_dibayar_bank_diposting_orang_lain(db):  # noqa: F811
    from services import fixed_asset_service as fa

    async def go():
        coa = (await _base_f(db))["coa"]
        staf = await make_user(db, ["finance.asset.create", "finance.asset.read", "finance.asset.delete", f"{JE}.read"])
        bos = await make_user(db, [f"{JE}.post", f"{JE}.read"])
        body = _aset(outlet_id="o-1", acquisition_method="paid", acquisition_credit_id=coa["1111"])
        async with client() as c:
            r = await c.post("/api/assets", json=body, headers=staf)
            a = r.json()["data"]
            assert r.status_code == 200 and a["acquisition_request_id"] and not a.get("acquisition_je_id"), r.text
            assert await _n_je(db) == 0                                              # belum menyentuh buku besar
            assert len(await _notif(db, bos["X-Test-User"])) == 1
            url = f"/api/finance/journals/requests/{a['acquisition_request_id']}"
            # selama menunggu: tidak bisa dicatat dua kali atau dihapus
            again = await c.post(f"/api/assets/{a['id']}/acquisition", json={"acquisition_method": "recorded"}, headers=staf)
            assert again.json()["errors"][0]["code"] == "ASSET_ACQUISITION_SUBMITTED", again.text
            assert (await c.delete(f"/api/assets/{a['id']}", headers=staf)).status_code == 409
            assert (await c.post(f"{url}/post", json={}, headers=staf)).status_code == 403
            r = await c.post(f"{url}/post", json={}, headers=bos)
            assert r.status_code == 200, r.text
            je = await _je(db, fa.SOURCE_ACQUISITION, a["id"])                       # sumber jurnal sama dengan posting langsung
            assert je["posted_by"] == bos["X-Test-User"] and je["created_by"] == staf["X-Test-User"]
            assert _outlets_of(je) == {"o-1"} and {ln["coa_id"]: (ln["dr"], ln["cr"]) for ln in je["lines"]} == \
                {coa["1513"]: (24_000_000, 0), coa["1111"]: (0, 24_000_000)}
            saved = await fa.get_asset(a["id"])
            assert saved["acquisition_je_id"] == je["id"] and saved["status"] == "active"

            # ditolak → aset kembali "belum ada jurnal" dan bisa dicatat ulang
            b = (await c.post("/api/assets", json={**body, "name": "Kulkas"}, headers=staf)).json()["data"]
            r = await c.post(f"/api/finance/journals/requests/{b['acquisition_request_id']}/reject", json={"reason": "salah rekening"},
                             headers=bos)
            assert r.status_code == 200, r.text
            b2 = await fa.get_asset(b["id"])
            assert not b2["acquisition_request_id"] and not b2["acquisition_method"]
            r = await c.post(f"/api/assets/{b['id']}/acquisition", json={
                "acquisition_method": "opening", "acquisition_credit_id": coa["3001"]}, headers=staf)
            b3 = r.json()["data"]
            assert r.status_code == 200 and b3["acquisition_request_id"] not in (None, b["acquisition_request_id"]), r.text
            assert (await c.post(f"/api/finance/journals/requests/{b3['acquisition_request_id']}/post", json={},
                                 headers=bos)).status_code == 200
            assert await db.journal_entries.count_documents({"source_type": fa.SOURCE_ACQUISITION}) == 2

            # pemegang izin melewati dua orang: langsung, tetapi tercatat
            pemilik = await make_user(db, ["finance.asset.create", "finance.asset.read", "finance.sod.override"])
            d = (await c.post("/api/assets", json={**body, "name": "Oven"}, headers=pemilik)).json()["data"]
            assert d["acquisition_je_id"] and await db.audit_log.count_documents(
                {"action": "sod_override", "user_id": pemilik["X-Test-User"], "entity_type": "fixed_asset"}) == 1
    run(go())


def test_pengajuan_aset_yang_macet_diposting_ulang_tanpa_jurnal_kedua(db):  # noqa: F811
    """Proses mati sesudah jurnal aset terposting tetapi sebelum pengajuannya selesai → posting ulang memakai jurnal itu."""
    from services import fixed_asset_requests, fixed_asset_service as fa
    from services._finance import journal_requests as jr

    async def go():
        coa = (await _base_f(db))["coa"]
        staf = await make_user(db, ["finance.asset.create"])
        maker = await db.users.find_one({"id": staf["X-Test-User"]})
        a = await fa.create_asset(_aset(acquisition_method="paid", acquisition_credit_id=coa["1111"]), user_id=maker["id"], user=maker)
        req = await db.manual_journal_requests.find_one({"id": a["acquisition_request_id"]})
        poster = {**A, "permissions": ["*"], "_outlet_scope_all": True}
        first = await fixed_asset_requests.post(req["link"], req, user=poster)           # lalu "mati" sebelum status posted
        out = await jr.post_request(req["id"], user=poster)
        assert out["status"] == "posted" and out["journal"]["id"] == first["id"]
        assert await db.journal_entries.count_documents({"source_type": fa.SOURCE_ACQUISITION}) == 1
        with pytest.raises(ConflictError):
            await jr.post_request(req["id"], user=poster)
    run(go())


# ───────────── budget, tutup buku, jadwal masa depan ─────────────

def test_nominal_persetujuan_budget_hanya_beban():
    from services._approval.queue import _total
    budget = {"lines": [{"category": "REV", "amount": 100_000_000}, {"category": "OPEX", "amount": 30_000_000},
                        {"category": "PAYROLL", "amount": 20_000_000}]}
    assert _total("budget", budget, {}) == 50_000_000


def test_tutup_buku_menyebut_pengajuan_jurnal_yang_belum_diposting(db):  # noqa: F811
    from services._finance import journal_requests as jr
    from services._period import assert_period_unlocked, close_period
    from services._period.checks import closing_checks

    async def go():
        coa = (await _base_f(db))["coa"]
        maker = {**A, "permissions": ["*"], "_outlet_scope_all": True}
        req = await jr.submit_request({"entry_date": "2026-11-20", "description": "Sewa", "lines": [
            {"coa_id": coa["5304"], "dr": 5_000}, {"coa_id": coa["1110"], "cr": 5_000}]}, user=maker)

        async def cek() -> dict:
            return next(c for c in (await closing_checks("2026-11"))["checks"] if c["id"] == "journal_requests")
        assert (await cek())["status"] == "warn" and (await cek())["count"] == 1
        await jr.reject_request(req["id"], user=maker, reason="tidak jadi")
        assert (await cek())["status"] == "ok"
        await close_period("2026-11", user=maker, reason="selesai")
        with pytest.raises(ValidationError, match=r"Periode Nov 2026 \(2026-11\) sudah ditutup.*Alasan: selesai\."):
            await assert_period_unlocked("2026-11")
    run(go())


def test_jurnal_berulang_bulan_depan_tidak_bisa_diposting_sekarang(db):  # noqa: F811
    from core.clock import period_now, shift_period
    from services import recurring_journal_service as rj

    async def go():
        coa = (await _base_f(db))["coa"]
        user = {**A, "permissions": ["*", "finance.sod.override"], "_outlet_scope_all": True}
        await db.roles.update_one({"id": "r-f"}, {"$set": {"permissions": ["*", "finance.sod.override"]}})
        t = await rj.save_template({"name": "Sewa", "frequency": "monthly", "day": 5, "start_date": f"{shift_period(period_now(), 1)}-01",
                                    "lines": [{"coa_id": coa["5304"], "dr": 1_000}, {"coa_id": coa["1110"], "cr": 1_000}]}, user=user)
        with pytest.raises(ValidationError) as e:
            await rj.run_now(t["id"], user=user)
        assert e.value.code == "RECURRING_NOT_DUE" and await _n_je(db) == 0
    run(go())


def test_budget_semua_toko_menjumlahkan_budget_toko(db):  # noqa: F811
    """Dulu "Semua toko" menulis Budget Rp 0 padahal budget tiap toko sudah disetujui."""
    from services import budget_service as bs

    async def go():
        coa = (await _base_f(db))["coa"]
        for oid, amount in (("o-1", 10_000_000), ("o-2", 5_000_000)):
            b = await bs.create_budget({"name": f"Budget {oid}", "period": "2026-12", "scope": "outlet", "outlet_id": oid,
                                        "lines": [{"coa_id": coa["5304"], "amount": amount}]}, user_id=A["id"])
            await db.budgets.update_one({"id": b["id"]}, {"$set": {"approval_status": "approved", "submitted_by": A["id"]}})
        grup = await bs.vs_actual("2026-12", scope="group")
        assert grup["has_budget"] and (grup["budget_from"], grup["budget_count"]) == ("outlets", 2)
        assert grup["summary"]["expense"]["budget"] == 15_000_000
        merek = await bs.vs_actual("2026-12", scope="brand", brand_id="b-1")
        assert merek["summary"]["expense"]["budget"] == 15_000_000
        satu = await bs.vs_actual("2026-12", scope="outlet", outlet_id="o-1")
        assert satu["budget_from"] == "outlet" and satu["summary"]["expense"]["budget"] == 10_000_000
        # budget tingkat Group yang disetujui menggantikan jumlah toko
        b = await bs.create_budget({"name": "Budget Group", "period": "2026-12", "scope": "group",
                                    "lines": [{"coa_id": coa["5304"], "amount": 20_000_000}]}, user_id=A["id"])
        await db.budgets.update_one({"id": b["id"]}, {"$set": {"approval_status": "approved"}})
        grup = await bs.vs_actual("2026-12", scope="group")
        assert grup["budget_from"] == "group" and grup["summary"]["expense"]["budget"] == 20_000_000
        assert {x["submitted_by_name"] for x in await bs.list_budgets(period="2026-12", scope="outlet")} == {A["full_name"]}
    run(go())


def test_dialog_cuti_menyebut_jenis_dan_tanggal():
    from services._approval.queue import ENTITY_QUERY_PROFILES
    p = ENTITY_QUERY_PROFILES["leave_request"]
    cuti = {"leave_type": "sick", "start_date": "2026-12-28", "end_date": "2026-12-30", "employee_name": "Karyawan Uji"}
    assert p["summary"](cuti) == "Sakit, 28 Des 2026 sampai 30 Des 2026" and p["describe"](cuti) == "Sakit Karyawan Uji"


def test_tagihan_yang_sedang_dibayar_tidak_ditawari_bayar_lagi(db):  # noqa: F811
    """Dulu: tombol Bayar tetap ada, lalu "melebihi sisa hutang GR (Rp 0,00)" tanpa menyebut Payment yang menahannya."""
    from services import gl_mapping, payment_service as ps
    from services._finance.ap import ap_aging
    from tests.test_uat_f import _gr

    async def go():
        bca = (await _base_f(db))["bca"]
        gr = await _gr(db)

        async def item() -> dict:
            return (await ap_aging())["rows"][0]["items"][0]
        assert "in_payment" not in await item()
        body = {"payee_type": "vendor", "payee_id": "v-1", "amount": 120_000, "description": "Tepung", "gr_id": gr["id"],
                "gl_debit_id": await gl_mapping.resolve("accounts_payable"), "bank_account_id": bca["id"], "outlet_id": "o-1"}
        pay = await ps.create_payment(body, user=A)
        assert (await item())["in_payment"] == {"amount": 120_000, "docs": [pay["doc_no"]]}
        with pytest.raises(ValidationError, match=f"Tidak ada sisa yang bisa dibayar.*{pay['doc_no']}"):
            await ps.create_payment({**body, "amount": 1_000}, user=A)
    run(go())
