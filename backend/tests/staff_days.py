"""Pembantu tes service charge & insentif: hari kerja satu toko diisi & dikirim lewat produsennya (M-362), dan penjualan
harian tervalidasi sebagai dasar insentif (batas M-365 dihitung dari penjualan)."""


async def fill_days(period: str, outlet_id: str = "o-1", days: float = 22) -> None:
    from services._hr import workdays
    rows = (await workdays.get_sheet(period, outlet_id))["rows"]
    await workdays.save_sheet(period, outlet_id, [{"employee_id": r["employee_id"], "days": min(days, r["max_days"])} for r in rows],
                              submit=True, user={"id": "u-hari-kerja"}, by_hr=True)


async def validated_sales(db, day: str, rev: float, sc: float = 0, *, outlet_id: str = "o-1", maker: dict, validator: dict) -> None:
    from services import outlet_service
    pm = await db.payment_methods.find_one({"code": "CASH"})
    ds = await outlet_service.upsert_daily_sales_draft({
        "outlet_id": outlet_id, "sales_date": day, "transaction_count": 10, "service_charge": sc, "tax_amount": 0,
        "revenue_buckets": [{"bucket": "food", "amount": rev}],
        "payment_breakdown": [{"payment_method_id": pm["id"], "amount": rev + sc}]}, user=maker)
    await outlet_service.submit_daily_sales(ds["id"], user=maker)
    await outlet_service.validate_daily_sales(ds["id"], user=validator)
