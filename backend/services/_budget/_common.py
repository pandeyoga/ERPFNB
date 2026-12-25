"""Shared helpers, constants, and guards for budget service."""
from __future__ import annotations

from decimal import Decimal, InvalidOperation

from core.db import get_db
from core.money import HALF_UP, cents_to_float, legacy_to_cents, to_cents
from core.status_labels import status_label
from core.clock import now_iso as _now  # noqa: F401 — re-ekspor untuk modul paket ini

# ─────────────────────────────────────────────────────────────
# Constants
# ─────────────────────────────────────────────────────────────

MONTH_COLS = ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"]
MONTH_IDX = {m: f"{i+1:02d}" for i, m in enumerate(MONTH_COLS)}


# ─────────────────────────────────────────────────────────────
# Nominal anggaran (ADR-0012): `budgets` adalah dokumen perencanaan (kunci `monthly_amounts` dinamis) — disimpan
# rupiah 2 desimal; aritmetika (Σ, selisih) di integer sen lewat `budget_sen`.
# ─────────────────────────────────────────────────────────────

def budget_sen(value) -> int:
    """Nominal anggaran tersimpan (float/int/teks lama) → integer sen (HALF_UP); kosong → 0."""
    return legacy_to_cents(value) or 0


def norm_rp(value) -> float:
    """Normalisasi nominal anggaran ke rupiah 2 desimal (HALF_UP) — pengganti `round(float(x), 2)`."""
    return cents_to_float(budget_sen(value))


def parse_rp(text) -> float:
    """Teks nominal dari CSV/Excel impor ("1,250,000" / 1250000.5) → rupiah 2 desimal (HALF_UP).

    ValueError (termasuk MoneyError) bila bukan angka hingga — baris impor dilaporkan, tidak diam-diam dipakai."""
    raw = str(text).replace(",", "").strip()
    try:
        dec = Decimal(raw)
    except InvalidOperation as e:
        raise ValueError(f"bukan angka: {raw[:40]!r}") from e
    return cents_to_float(to_cents(dec, rounding=HALF_UP))


# ─────────────────────────────────────────────────────────────
# Category helpers
# ─────────────────────────────────────────────────────────────

_PL_TYPES_REV = ("revenue", "income", "other_income", "pendapatan")
_PL_TYPES_COGS = ("cogs", "hpp")
_PL_TYPES_EXP = ("expense", "beban", "other_expense")


def pl_category(coa: dict) -> str | None:
    """Budget category from the CoA master (type first, code/name only to refine expenses).

    Returns None for balance-sheet accounts (asset/liability/equity) — they are not P&L lines
    (UI-01/FIN-17: cash and payables used to be counted as OPEX because of the code-prefix guess).
    """
    typ = str(coa.get("type") or coa.get("category") or "").lower()
    code = str(coa.get("code") or "")
    name = str(coa.get("name") or "").lower()
    if any(typ.startswith(t) for t in _PL_TYPES_REV):
        return "REV"
    if any(typ.startswith(t) for t in _PL_TYPES_COGS):
        return "COGS"
    if not any(typ.startswith(t) for t in _PL_TYPES_EXP):
        return None if typ else guess_category(code)
    if code.startswith("541") or "salary" in name or "gaji" in name or "bpjs" in name or "incentive" in name:
        return "PAYROLL"
    if "marketing" in name or "promosi" in name:
        return "MKTG"
    if "penyusutan" in name or "depreciation" in name or "amortis" in name:
        return "DEP"
    if "pajak penghasilan" in name or "income tax" in name:
        return "TAX"
    return "OPEX"


def guess_category(coa_code: str) -> str:
    code = str(coa_code)
    if code.startswith("4"):
        return "REV"
    if code.startswith("54"):
        return "PAYROLL"
    if code.startswith("55"):
        return "MKTG"
    if code.startswith("57") or code.startswith("61"):
        return "DEP"
    if code.startswith("58"):
        return "TAX"
    if code.startswith("5"):
        return "COGS"
    if code.startswith("6"):
        return "OPEX"
    return "OPEX"


# ─────────────────────────────────────────────────────────────
# Line enrichment
# ─────────────────────────────────────────────────────────────

async def _enrich_lines(raw_lines: list) -> list:
    """B3 fix: Batch-lookup COA for all lines (was N+1 find_one per line)."""
    db = get_db()
    coa_ids = list({ln.get("coa_id") for ln in raw_lines if ln.get("coa_id")})
    if coa_ids:
        coa_docs = await db.chart_of_accounts.find(
            {"id": {"$in": coa_ids}, "deleted_at": None},
            {"id": 1, "code": 1, "name": 1, "type": 1, "_id": 0}
        ).to_list(len(coa_ids) + 1)
        coa_map = {c["id"]: c for c in coa_docs}
    else:
        coa_map = {}
    lines = []
    for line in raw_lines:
        coa = coa_map.get(line.get("coa_id") or "")
        entry = {
            "coa_id": line.get("coa_id"),
            "coa_code": (coa or {}).get("code"),
            "coa_name": (coa or {}).get("name"),
            "category": line.get("category") or pl_category(coa or {}) or guess_category((coa or {}).get("code", "")),
            "amount": norm_rp(line.get("amount", 0)),
        }
        # annual_monthly support: monthly_amounts dict {YYYY-MM: amount}
        if "monthly_amounts" in line:
            entry["monthly_amounts"] = {k: norm_rp(v) for k, v in (line["monthly_amounts"] or {}).items()}
        lines.append(entry)
    return lines


# ─────────────────────────────────────────────────────────────
# Guard: locked/approved budgets cannot be edited
# ─────────────────────────────────────────────────────────────

async def _check_editable(budget_id: str) -> dict:
    db = get_db()
    doc = await db.budgets.find_one({"id": budget_id, "deleted_at": None})
    if not doc:
        raise ValueError("Budget not found")
    if doc.get("approval_status") in ("locked", "approved"):
        raise PermissionError(
            f"Budget ini berstatus {status_label(doc['approval_status'])}, jadi tidak bisa diubah. Hubungi Executive untuk membuka kuncinya."
        )
    return doc
