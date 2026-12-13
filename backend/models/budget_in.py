"""Body route Budget vs Actual (anggaran COA) — G9 / P3 (L-38 / L-39, S-21).

Dulu `payload: dict` mentah: nominal teks/NaN masuk `float()`, baris anggaran membawa field apa pun. Pemanggil:
`portals/finance/BudgetMgmtPkg` (buat & ubah: form berisi baris dari server — coa_code/coa_name/category/
monthly_amounts ikut terkirim ulang; nama/kode COA tetap diisi ulang server dari master), `portals/executive/
BudgetApprovals.jsx` (tolak `{reason}`). Nominal bertanda (anggaran koreksi/kontra boleh negatif, seperti dulu),
dibulatkan ke sen. Cakupan (toko/brand/Group) dicek router terhadap akses pengguna (P1-16).
"""
from typing import Annotated, Optional

from pydantic import AfterValidator, Field, StringConstraints

from models.money_in import MONEY_MAX, BodyIn, Id, ReqId, Short, Text, _choice, _sen

SignedMoney = Annotated[float, Field(ge=-MONEY_MAX, le=MONEY_MAX, strict=True, allow_inf_nan=False),
                        AfterValidator(_sen)]
Month = Annotated[str, StringConstraints(strict=True, pattern=r"^\d{4}-(0[1-9]|1[0-2])$")]
# YYYY-MM | YYYY-QN | YYYY (models.budget.make_budget_doc)
Period = Annotated[str, StringConstraints(strict=True, strip_whitespace=True,
                                          pattern=r"^\d{4}(-(0[1-9]|1[0-2])|-Q[1-4])?$")]
PeriodType = _choice("monthly", "quarterly", "annual", "annual_monthly")
Scope = _choice("outlet", "brand", "group")


class BudgetLineIn(BodyIn):
    coa_id: ReqId
    coa_code: Optional[Short] = None             # dikirim ulang form edit — diisi ulang server dari master COA
    coa_name: Optional[Short] = None
    category: Optional[Short] = None             # REV | COGS | OPEX | PAYROLL | MKTG | DEP | TAX (kosong = tebak dari COA)
    amount: SignedMoney = 0.0
    monthly_amounts: Optional[dict[Month, SignedMoney]] = Field(None, max_length=24)


class _BudgetFieldsIn(BodyIn):
    name: Optional[Short] = None
    notes: Optional[Text] = None
    scope: Scope = None
    outlet_id: Optional[Id] = None
    brand_id: Optional[Id] = None
    period_type: PeriodType = None
    lines: Optional[list[BudgetLineIn]] = Field(None, max_length=1000)


class BudgetCreateIn(_BudgetFieldsIn):
    """POST /api/budget/budgets."""
    period: Period


class BudgetUpdateIn(_BudgetFieldsIn):
    """PUT /api/budget/budgets/{id} — yang diubah service hanya name/notes/lines (periode & cakupan tetap)."""
    period: Optional[Period] = None


class BudgetRejectIn(BodyIn):
    """POST /api/budget/budgets/{id}/reject."""
    reason: Optional[Text] = None
