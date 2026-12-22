"""Regression: daftar Payment menerima beberapa status ("a,b") — dipakai tab gabungan "Menunggu Approval"
(submitted = tanpa workflow approval, awaiting_approval = dengan workflow; tahap yang sama bagi pengguna).

Tanpa jaringan: Payment dibuat & diajukan lewat produsen asli (`payment_service.create_payment` / `submit_payment`,
seed produksi + rekening bank), dibaca lewat GET /api/finance/payments (aplikasi in-process, mongomock).
"""
from tests.inprocess_api import client, fresh_db, make_user, run

USER = {"id": "u-pay-multi", "email": "fin@contoh.test", "full_name": "Finance Uji", "outlet_ids": ["*"],
        "role_ids": [], "permissions": ["*"]}


async def _setup(db):
    from seed import seed_production as sp
    from services import cash_bank_service as cb, gl_mapping
    await sp.init_production(email="owner@contoh.com", password=sp.generate_password())
    await gl_mapping.ensure_default_accounts()
    gl_mapping.invalidate_cache()
    coa = {c["code"]: c["id"] async for c in db.chart_of_accounts.find({"deleted_at": None}, {"code": 1, "id": 1})}
    await db.vendors.insert_one({"id": "v-1", "code": "V1", "name": "CV Jasa Kebersihan", "active": True,
                                 "deleted_at": None})
    bank = await cb.save_account({"code": "BCA-1", "name": "BCA Operasional", "type": "bank", "bank": "BCA",
                                  "account_number": "123", "gl_account_id": coa["1110"]}, user=USER)
    return coa, bank


def test_multi_status_is_union_and_single_status_unchanged(monkeypatch):
    db = fresh_db(monkeypatch, "pay_status_multi")

    async def go():
        from core.clock import today_str
        from services import payment_service as ps
        coa, bank = await _setup(db)
        made = []
        for i in range(3):
            made.append(await ps.create_payment({
                "payee_type": "vendor", "payee_id": "v-1", "amount": 100_000 * (i + 1), "description": f"Jasa {i}",
                "gl_debit_id": coa["5304"], "bank_account_id": bank["id"], "request_date": today_str()}, user=USER))
        submitted = await ps.submit_payment(made[0]["id"], user=USER)
        sub_status = submitted["status"]
        assert sub_status != "draft"

        hdr = await make_user(db, ["finance.ap.read"])
        async with client() as c:
            async def ids(status):
                r = await c.get(f"/api/finance/payments?status={status}&per_page=100", headers=hdr)
                assert r.status_code == 200, r.text
                rows = r.json()["data"]
                return {p["id"] for p in rows}, {p["status"] for p in rows}

            drafts, st_d = await ids("draft")
            subs, st_s = await ids(sub_status)
            both, st_b = await ids(f"draft,{sub_status}")
            spaced, _ = await ids(f" {sub_status} , draft ,")
        assert drafts == {made[1]["id"], made[2]["id"]} and st_d == {"draft"}
        assert subs == {made[0]["id"]} and st_s == {sub_status}       # satu status → perilaku lama (sama persis)
        assert both == drafts | subs and spaced == both              # "a,b" = gabungan; spasi/koma sisa diabaikan

    run(go())
