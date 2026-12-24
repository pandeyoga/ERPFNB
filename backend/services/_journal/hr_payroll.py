"""_journal/hr_payroll.py — HR payroll & compensation journal postings."""
from core.clock import period_now as _biz_period, today_str as _biz_today  # SSOT-11: WIB business date
from core.clock import local_date_str
from datetime import datetime, timezone
from typing import Optional

from core.db import get_db
from core.money import read_cents
from services import gl_mapping
from services._journal._common import _post_journal, resolve_payment_target


def _period_end(period: Optional[str]) -> str:
    """FIN-11: accrual JEs dated at the END of the period they belong to (not 'today')."""
    import calendar
    try:
        y, m = int(period[:4]), int(period[5:7])
        return f"{y:04d}-{m:02d}-{calendar.monthrange(y, m)[1]:02d}"
    except Exception:  # noqa: BLE001
        return _biz_today()


async def post_for_employee_advance(adv: dict, *, user_id: str) -> Optional[dict]:
    """Disbursement kasbon: Dr Employee Advance Receivable (1210), Cr Cash/Petty/Bank.

    Idempotent — keyed by (source_type=employee_advance, source_id=adv.id). P3/F5: baris dalam integer sen.
    """
    db = get_db()
    amount = read_cents(adv, "principal")
    if amount <= 0:
        return None
    ar_acc = await gl_mapping.resolve("employee_advance_receivable")
    pm_id = adv.get("payment_method_id")
    pm = await db.payment_methods.find_one({"id": pm_id}) if pm_id else None
    target = await resolve_payment_target(pm, adv.get("outlet_id"))

    return await _post_journal(
        entry_date=local_date_str(adv.get("disbursed_at")) or adv.get("advance_date"),  # L-37: WIB, bukan UTC[:10]
        description=f"EA disbursement {adv.get('doc_no','')}",
        source_type="employee_advance",
        source_id=adv["id"],
        lines=[
            {"coa_id": ar_acc, "dr_sen": amount, "cr_sen": 0,
             "memo": f"EA {adv.get('doc_no','')}", "dim_employee": adv.get("employee_id")},
            {"coa_id": target, "dr_sen": 0, "cr_sen": amount, "memo": "EA cash out"},
        ],
        user_id=user_id,
        dim_outlet=adv.get("outlet_id"),
    )


async def post_for_service_charge(sc: dict, *, user_id: str) -> Optional[dict]:
    """Service Charge posting:
    Dr Service Charge Liability (2120) for distributable + LB amount + LD amount
    Cr Salary Payable (2130) for distributable
    Cr LB Fund Liability (2121) for lb_amount
    Cr LD Fund Liability (2122) for ld_amount
    P3/F5: baris dalam integer sen.
    """
    distributable = read_cents(sc, "distributable")
    lb_amount = read_cents(sc, "lb_amount")
    ld_amount = read_cents(sc, "ld_amount")
    total = distributable + lb_amount + ld_amount
    if total <= 0:
        return None
    sc_liab = await gl_mapping.resolve("service_charge_liability")
    salary_payable = await gl_mapping.resolve("salary_payable")
    lines: list[dict] = [
        {"coa_id": sc_liab, "dr_sen": total, "cr_sen": 0,
         "memo": f"Service charge release {sc.get('period')}"},
    ]
    if distributable > 0:
        lines.append({"coa_id": salary_payable, "dr_sen": 0, "cr_sen": distributable,
                      "memo": "Service share to employees"})
    if lb_amount > 0:
        lb_fund = await gl_mapping.resolve("lb_fund_liability")
        lines.append({"coa_id": lb_fund, "dr_sen": 0, "cr_sen": lb_amount,
                      "memo": "L&B fund deduction"})
    if ld_amount > 0:
        ld_fund = await gl_mapping.resolve("ld_fund_liability")
        lines.append({"coa_id": ld_fund, "dr_sen": 0, "cr_sen": ld_amount,
                      "memo": "L&D fund deduction"})
    return await _post_journal(
        entry_date=_period_end(sc.get("period")),
        description=f"Service Charge {sc.get('period')} - {sc.get('outlet_id')}",
        source_type="service_charge",
        source_id=sc["id"],
        lines=lines,
        user_id=user_id,
        dim_outlet=sc.get("outlet_id"),
        dim_brand=sc.get("brand_id"),
    )


async def post_for_incentive(run: dict, *, user_id: str) -> Optional[dict]:
    """Incentive posting: Dr Incentive Expense (5411), Cr Salary Payable (2130). P3/F5: baris dalam integer sen."""
    total = read_cents(run, "total_amount")
    if total <= 0:
        return None
    inc_acc = await gl_mapping.resolve("incentive_expense")
    payable = await gl_mapping.resolve("salary_payable")
    return await _post_journal(
        entry_date=_period_end(run.get("period")),
        description=f"Incentive {run.get('period')} - scheme {run.get('scheme_name','')}",
        source_type="incentive",
        source_id=run["id"],
        lines=[
            {"coa_id": inc_acc, "dr_sen": total, "cr_sen": 0,
             "memo": f"Incentive {run.get('period')}"},
            {"coa_id": payable, "dr_sen": 0, "cr_sen": total,
             "memo": "Incentive payable to employees"},
        ],
        user_id=user_id,
        dim_outlet=run.get("outlet_id"),
        dim_brand=run.get("brand_id"),
    )


async def post_for_payroll(payroll: dict, *, user_id: str) -> Optional[dict]:
    """Payroll posting (P0-01/P0-02).
    SC & incentive shares were already credited to Salary Payable by their own JEs,
    so only the base (basic + allowances) is expensed here.
      Dr Salary Expense (base) · Dr BPJS Employer Expense
      Cr Salary Payable (take_home − variable) · Cr Utang PPh21 · Cr Utang BPJS (emp+er) · Cr EA Receivable
    P3/F5 (ADR-0012): semua baris dalam integer sen → JE seimbang tepat (tanpa penyerapan residu).
    """
    total_gross = read_cents(payroll, "total_gross")
    advance_repay = read_cents(payroll, "total_advance_repayment")
    take_home = read_cents(payroll, "total_take_home")
    total_pph21 = read_cents(payroll, "total_pph21")
    bpjs_emp = read_cents(payroll, "total_bpjs_employee")
    bpjs_er = read_cents(payroll, "total_bpjs_employer")
    variable = sum(read_cents(e, "variable_pay") for e in payroll.get("employees", []))
    if total_gross <= 0:
        return None
    salary_expense = await gl_mapping.resolve("salary_expense")
    salary_payable = await gl_mapping.resolve("salary_payable")

    base_expense = total_gross - variable
    net_payable = take_home - variable
    lines: list[dict] = [
        {"coa_id": salary_expense, "dr_sen": base_expense, "cr_sen": 0,
         "memo": f"Payroll {payroll.get('period')}"},
        {"coa_id": salary_payable, "dr_sen": max(-net_payable, 0), "cr_sen": max(net_payable, 0),
         "memo": "Net payable to employees (SC/incentive already accrued)"},
    ]
    if bpjs_er > 0:
        bpjs_exp = await gl_mapping.resolve_or("bpjs_employer_expense", "salary_expense")
        lines.append({"coa_id": bpjs_exp, "dr_sen": bpjs_er, "cr_sen": 0, "memo": "BPJS porsi perusahaan"})
    if bpjs_emp + bpjs_er > 0:
        bpjs_pay = await gl_mapping.resolve_or("bpjs_payable", "accrued_expenses")
        lines.append({"coa_id": bpjs_pay, "dr_sen": 0, "cr_sen": bpjs_emp + bpjs_er,
                      "memo": "Utang BPJS (karyawan + perusahaan)"})
    if total_pph21:
        # P1-2 (L-03): masa pajak terakhir (Desember/keluar) bisa NEGATIF = lebih potong dikembalikan ke karyawan
        # (PMK 168/2023 Lampiran I.2) → mengurangi Utang PPh 21 (Dr) dan menambah gaji bersih.
        pph21_acc = await gl_mapping.resolve("withholding_pph21")
        lines.append({"coa_id": pph21_acc, "dr_sen": max(-total_pph21, 0), "cr_sen": max(total_pph21, 0),
                      "memo": "PPh 21 withheld \u2014 payable ke DJP" if total_pph21 > 0
                      else "PPh 21 lebih potong dikembalikan ke karyawan (masa pajak terakhir)"})
    if advance_repay > 0:
        ea_acc = await gl_mapping.resolve("employee_advance_receivable")
        lines.append({
            "coa_id": ea_acc, "dr_sen": 0, "cr_sen": advance_repay,
            "memo": "Advance repayment offset",
        })
    return await _post_journal(
        entry_date=payroll.get("payroll_date") or _biz_today(),
        description=f"Payroll {payroll.get('period')} {payroll.get('doc_no','')}",
        source_type="payroll",
        source_id=payroll["id"],
        lines=lines,
        user_id=user_id,
        dim_outlet=payroll.get("outlet_id"),
    )


async def post_for_withholding_payment(
    payment: dict,
    *,
    cr_coa_id: str,
    user_id: str,
) -> Optional[dict]:
    """Post JE for vendor payment WITH PPh withholding (pph23 or pph42).

    Normal payment: Dr gl_debit (gross), Cr Bank (gross)
    With withholding: Dr gl_debit (gross), Cr Bank (gross - wh), Cr Utang PPh (wh)
    """
    gross = read_cents(payment, "amount")          # integer sen (ADR-0012); baris jurnal ber-sen, Dr = Cr eksak
    wh_amount = read_cents(payment, "wh_amount")
    wh_coa_id = payment.get("wh_coa_id")
    net_to_bank = gross - wh_amount
    description = payment.get("description") or f"Payment {payment['doc_no']}"

    db = get_db()
    coa_dbt = await db.chart_of_accounts.find_one({"id": payment["gl_debit_id"]})
    coa_crt = await db.chart_of_accounts.find_one({"id": cr_coa_id})

    lines = [
        {
            "coa_id": payment["gl_debit_id"],
            "coa_code": (coa_dbt or {}).get("code"),
            "coa_name": (coa_dbt or {}).get("name"),
            "dr_sen": gross, "cr_sen": 0,
            "memo": description,
            "dim_vendor": payment.get("payee_id") if payment.get("payee_type") == "vendor" else None,
        },
        {
            "coa_id": cr_coa_id,
            "coa_code": (coa_crt or {}).get("code"),
            "coa_name": (coa_crt or {}).get("name"),
            "dr_sen": 0, "cr_sen": net_to_bank,
            "memo": f"Bank transfer (net of PPh {payment.get('wh_type','')})",
        },
    ]
    if wh_amount > 0:
        if not wh_coa_id:  # P0-6: tanpa akun Utang PPh jurnal akan bruto/tidak seimbang → tolak dengan jelas
            from core.exceptions import ValidationError
            raise ValidationError("Akun Utang PPh (wh_coa_id) wajib untuk pembayaran ber-PPh", field="wh_coa_id")
        coa_wh = await db.chart_of_accounts.find_one({"id": wh_coa_id})
        lines.append({
            "coa_id": wh_coa_id,
            "coa_code": (coa_wh or {}).get("code"),
            "coa_name": (coa_wh or {}).get("name"),
            "dr_sen": 0, "cr_sen": wh_amount,
            # wh_rate tersimpan sebagai pecahan (0,005 → "0.5%"; dulu dibulatkan jadi "0%"/"1%")
            "memo": f"Withholding {payment.get('wh_type','')} ({round(float(payment.get('wh_rate') or 0) * 100, 4):g}%)",
        })

    return await _post_journal(
        entry_date=payment.get("payment_date") or _biz_today(),
        description=f"Payment {payment['doc_no']}: {description}",
        source_type="payment_request",
        source_id=payment["id"],
        lines=lines,
        user_id=user_id,
        dim_outlet=payment.get("outlet_id"),      # M-018
    )
