"""_journal/hr_expenses.py — HR expense & voucher journal postings."""
from typing import Optional
from core.clock import local_date_str, today_str
from core.money import read_cents

from services import gl_mapping
from services._journal._common import _post_journal


async def post_for_voucher_issue(voucher: dict, *, user_id: str) -> Optional[dict]:
    """Voucher issuance (marketing/comp use):
    Dr Marketing Expense (or Customer Compensation), Cr Voucher Liability
    """
    value = read_cents(voucher, "value")   # integer sen (ADR-0012); baris jurnal ber-sen
    if value <= 0:
        return None
    purpose = (voucher.get("purpose") or "marketing").lower()
    if purpose == "customer_comp":
        exp_acc = await gl_mapping.resolve("customer_compensation")
    elif purpose == "staff":
        exp_acc = await gl_mapping.resolve("staff_meal_expense")
    else:
        exp_acc = await gl_mapping.resolve("marketing_expense")
    voucher_liab = await gl_mapping.resolve("voucher_liability")
    return await _post_journal(
        entry_date=voucher.get("issue_date"),
        description=f"Voucher issue {voucher.get('code')} ({purpose})",
        source_type="voucher_issue",
        source_id=voucher["id"],
        lines=[
            {"coa_id": exp_acc, "dr_sen": value, "cr_sen": 0,
             "memo": f"Voucher {voucher.get('code')}"},
            {"coa_id": voucher_liab, "dr_sen": 0, "cr_sen": value,
             "memo": "Voucher liability"},
        ],
        user_id=user_id,
        dim_outlet=voucher.get("outlet_id"),
    )


async def post_for_voucher_redeem(voucher: dict, *, user_id: str) -> Optional[dict]:
    """Voucher redemption: Dr Voucher Liability, Cr Voucher Breakage Income. Voucher yang pernah dilepas dari laporan
    penjualan (M-462) memakai kunci sumber baru: jurnal lamanya sudah dibalik tetapi tetap ada."""
    released = len(voucher.get("release_history") or [])
    amount = read_cents(voucher, "redeemed_amount")   # integer sen
    if amount <= 0:
        return None
    voucher_liab = await gl_mapping.resolve("voucher_liability")
    breakage = await gl_mapping.resolve("voucher_breakage_income")
    return await _post_journal(
        # L-37: tanggal bisnis WIB dari stempel redeem (UTC dipotong 10 karakter = hari sebelumnya 00:00–06:59 WIB)
        entry_date=local_date_str(voucher.get("redeemed_at")) or today_str(),
        description=f"Voucher redeem {voucher.get('code')}",
        source_type="voucher_redeem",
        source_id=f"{voucher['id']}:{released + 1}" if released else voucher["id"],
        lines=[
            {"coa_id": voucher_liab, "dr_sen": amount, "cr_sen": 0,
             "memo": f"Redeem voucher {voucher.get('code')}"},
            {"coa_id": breakage, "dr_sen": 0, "cr_sen": amount,
             "memo": "Voucher cleared"},
        ],
        user_id=user_id,
        dim_outlet=voucher.get("redeemed_outlet_id") or voucher.get("outlet_id"),
    )


async def post_for_foc(foc: dict, *, user_id: str) -> Optional[dict]:
    """FOC entry: Dr expense by type, Cr Inventory.

    foc_type → expense GL:
      staff_meal     → 5402 staff_meal_expense
      marketing      → 5401 marketing_expense
      customer_comp  → 5421 customer_compensation
      other          → use foc.gl_account_id if provided, else marketing_expense
    """
    amount = read_cents(foc, "amount")   # integer sen
    if amount <= 0:
        return None
    foc_type = (foc.get("foc_type") or "").lower()
    type_map = {
        "staff_meal": "staff_meal_expense",
        "marketing": "marketing_expense",
        "customer_comp": "customer_compensation",
    }
    if foc.get("gl_account_id"):
        exp_acc = foc["gl_account_id"]
    else:
        logical = type_map.get(foc_type, "marketing_expense")
        exp_acc = await gl_mapping.resolve(logical)
    inv_acc = await gl_mapping.resolve("inventory", scope_outlet_id=foc.get("outlet_id"))
    return await _post_journal(
        entry_date=foc.get("foc_date"),
        description=f"FOC {foc_type} {foc.get('doc_no','')}",
        source_type="foc",
        source_id=foc["id"],
        lines=[
            {"coa_id": exp_acc, "dr_sen": amount, "cr_sen": 0,
             "memo": foc.get("notes") or foc_type},
            {"coa_id": inv_acc, "dr_sen": 0, "cr_sen": amount,
             "memo": "FOC inventory release"},
        ],
        user_id=user_id,
        dim_outlet=foc.get("outlet_id"),
        dim_brand=foc.get("brand_id"),
    )
