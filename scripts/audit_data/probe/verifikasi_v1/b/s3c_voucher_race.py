"""E1g — redeem voucher ganda bersamaan (services/_hr/voucher.py:107-139: baca status → update tanpa kondisi).
Pemakaian: AUDIT_WORKDIR=<dir> python s3c_voucher_race.py"""
import asyncio, json, time
from common import HERE
import boot  # noqa: E402
import s3_experiments as S


async def main():
    async with boot.App(db_name="audit_verifikasi_1", seed="snapshot", env={"RATE_LIMIT_LOGIN": "1000"}) as app:
        C = {"admin": await app.client("admin@fnbgroup.id"), "admin2": await app.client("admin@fnbgroup.id")}
        db = app.db
        out = {"hipotesis": "redeem voucher baca→tulis tanpa kondisi status → dua redeem bersamaan sama-sama sukses."}
        cfs = (await db.outlets.find_one({"deleted_at": None}, {"_id": 0, "id": 1}))["id"]
        s, j, ok = await S.call(C["admin"], "POST", "/api/hr/vouchers/issue", json={
            "qty": 1, "value": 50000, "purpose": "marketing", "outlet_id": cfs, "notes": "AUDIT-B E1g"})
        v = (S.data(j) or {}).get("vouchers", [{}])[0]
        out["issue"] = (s, ok, v.get("code"))
        res = await asyncio.gather(
            S.call(C["admin"], "POST", f"/api/hr/vouchers/{v['code']}/redeem", json={"outlet_id": cfs, "ref": "KASIR-1"}),
            S.call(C["admin2"], "POST", f"/api/hr/vouchers/{v['code']}/redeem", json={"outlet_id": cfs, "ref": "KASIR-2"}))
        out["redeem_bersamaan"] = [(s, ok, None if ok else S.err(j)) for s, j, ok in res]
        out["je_redeem"] = await db.journal_entries.count_documents({"source_type": "voucher_redeem", "source_id": v["id"]})
        out["audit_redeem"] = await db.audit_log.count_documents({"entity_type": "voucher", "entity_id": v["id"], "action": "redeem"})
        out["voucher_akhir"] = await db.vouchers.find_one({"id": v["id"]}, {"_id": 0, "status": 1, "redeemed_ref": 1})
        # kontrol berurutan
        s2, j2, ok2 = await S.call(C["admin"], "POST", f"/api/hr/vouchers/{v['code']}/redeem", json={"outlet_id": cfs, "ref": "KASIR-3"})
        out["redeem_ketiga_berurutan"] = (s2, ok2, None if ok2 else S.err(j2))
    json.dump(out, open(f"{HERE}/s3c_voucher_race.json", "w"), indent=1, default=str, ensure_ascii=False)
    print(json.dumps(out, indent=1, default=str, ensure_ascii=False))

asyncio.run(main())
