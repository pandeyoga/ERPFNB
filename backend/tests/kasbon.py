"""Pembantu tes: kasbon yang sudah disetujui HR dicairkan keuangan lewat produsen aslinya (M-357)."""
from core.clock import today_str


async def cash_account(db) -> dict:
    """Rekening uji ber-akun Kas (kode 1101) — dibuat sekali. Buat DULU sebelum mencairkan bersamaan."""
    a = await db.bank_accounts.find_one({"code": "KAS-UJI"})
    if a:
        return a
    from services import cash_bank_service, gl_mapping
    return await cash_bank_service.save_account(
        {"code": "KAS-UJI", "name": "Kas Uji", "type": "cash", "gl_account_id": await gl_mapping.resolve("cash_on_hand")},
        user={"id": "u-bendahara", "full_name": "Bendahara"})


async def approved_on(db, adv_id: str, day: str) -> None:
    """Pindahkan stempel persetujuan ke pukul 12.00 WIB `day`: tes bulan lampau menyetujui dengan jam hari ini, padahal
    tanggal bayar tidak boleh sebelum tanggal persetujuan."""
    await db.employee_advances.update_one({"id": adv_id}, {"$set": {"approved_at": f"{day}T05:00:00+00:00"}})


async def pay_advance(db, adv_id: str, *, user: dict | None = None, **kw) -> dict:
    """Cairkan oleh orang keuangan yang bukan pembuat/penyetuju; tanggal bayar bawaan = tanggal kasbonnya."""
    from services import hr_service
    adv = await db.employee_advances.find_one({"id": adv_id})
    day = kw.pop("payment_date", None) or min(adv.get("advance_date") or today_str(), today_str())
    if day < today_str():
        await approved_on(db, adv_id, day)
    body = {"bank_account_id": (await cash_account(db))["id"], "payment_date": day, **kw}
    return await hr_service.disburse_advance(adv_id, body, user=user or {"id": "u-bendahara", "full_name": "Bendahara"})


async def no_advance_cap() -> None:
    """Tes yang tidak menguji batas kasbon: batasnya dikosongkan lewat Control limits (tanpa batas)."""
    from services import business_rules_service as br
    r = await br.create_rule({"rule_type": "control_limits_policy", "scope_type": "group", "scope_id": "*",
                              "rule_data": {"advance_max_salary_multiple": None}, "effective_from": "2020-01-01"},
                             user={"id": "u-admin", "full_name": "Admin"})
    await br.activate_rule(r["id"], user={"id": "u-admin", "full_name": "Admin"})
