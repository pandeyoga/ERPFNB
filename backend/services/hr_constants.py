"""hr_constants — Shared constants and pure utility functions for HR services.

Extracted from hr_service.py to avoid circular imports when split into sub-modules.
"""
from core.clock import period_now as _biz_period, today_str as _biz_today  # SSOT-11: WIB business date
from datetime import datetime, timezone
from fractions import Fraction

from core.money import cents_to_float, legacy_to_cents, require_cents, round_sen, to_cents

# ── Sprint G: BPJS & PPh21 constants ──────────────────────────────────────────
BPJS_RATES = {
    "jkk_employer": 0.0054,
    "jkm_employer": 0.0030,
    "jht_employer": 0.0370,
    "jht_employee": 0.0200,
    "jp_employer":  0.0200,
    "jp_employee":  0.0100,
    "jkes_employer": 0.0400,
    "jkes_employee": 0.0100,
    "jp_base_cap":   9_559_600,
    "jkes_base_cap": 12_000_000,
}

PPH21_BRACKETS = [
    (0,            60_000_000,   0.05),
    (60_000_000,   250_000_000,  0.15),
    (250_000_000,  500_000_000,  0.25),
    (500_000_000,  5_000_000_000, 0.30),
    (5_000_000_000, float("inf"), 0.35),
]

PTKP_BY_STATUS = {
    "TK/0": 54_000_000, "TK/1": 58_500_000, "TK/2": 63_000_000, "TK/3": 67_500_000,
    "K/0":  58_500_000, "K/1":  63_000_000, "K/2":  67_500_000, "K/3":  72_000_000,
    "K/I/0": 112_500_000, "K/I/1": 117_000_000, "K/I/2": 121_500_000, "K/I/3": 126_000_000,
}
PTKP_DEFAULT = 54_000_000


def _compute_progressive_tax(pkp: float) -> float:
    tax = 0.0
    remaining = pkp
    for lower, upper, rate in PPH21_BRACKETS:
        if remaining <= 0:
            break
        bracket_size = (upper - lower) if upper != float("inf") else remaining
        taxable = min(remaining, bracket_size)
        if taxable > 0:
            tax += taxable * rate
        remaining -= taxable
    # money-ok: kalkulator pajak, golden F5
    return round(tax, 2)


_BPJS_EMPLOYEE = ("jht_employee", "jp_employee", "jkes_employee")
_BPJS_EMPLOYER = ("jkk_employer", "jkm_employer", "jht_employer", "jp_employer", "jkes_employer")


def bpjs_cents(base_cents: int, enrolled: bool) -> dict:
    """Iuran BPJS sebulan dalam integer sen (ADR-0012; P3/F5). Dasar JP/JKes dibatasi `*_base_cap`. Tiap komponen
    `detail` dibulatkan HALF_UP dari hasil kali eksak; total pegawai/pemberi kerja = pembulatan Σ hasil kali eksak (aturan
    lama `round(Σ, 2)`, bukan Σ komponen yang sudah dibulatkan). Seri ½ sen persis dulu ikut biner float (kadang turun),
    sekarang selalu naik (HALF_UP). Return {"employee_sen", "employer_sen", "detail_sen": {komponen: sen}}."""
    base = require_cents(base_cents, "Dasar BPJS")
    if not enrolled or base <= 0:
        return {"employee_sen": 0, "employer_sen": 0, "detail_sen": {}}
    r = BPJS_RATES
    jp_base = min(base, to_cents(r["jp_base_cap"]))
    jkes_base = min(base, to_cents(r["jkes_base_cap"]))
    basis = {"jp_employee": jp_base, "jp_employer": jp_base, "jkes_employee": jkes_base, "jkes_employer": jkes_base}
    exact = {k: basis.get(k, base) * Fraction(str(r[k])) for k in _BPJS_EMPLOYEE + _BPJS_EMPLOYER}
    return {"employee_sen": round_sen(sum((exact[k] for k in _BPJS_EMPLOYEE), Fraction(0))),
            "employer_sen": round_sen(sum((exact[k] for k in _BPJS_EMPLOYER), Fraction(0))),
            "detail_sen": {k: round_sen(exact[k]) for k in _BPJS_EMPLOYEE + _BPJS_EMPLOYER}}


def bpjs_detail(b: dict) -> dict:
    """`detail_sen` → rincian rupiah (snapshot `bpjs_detail` slip & masukan mesin PPh 21 `services/_pph21`)."""
    return {k: cents_to_float(v) for k, v in b["detail_sen"].items()}


def _calc_bpjs(gross, enrolled: bool) -> dict:
    """Pembungkus rupiah `bpjs_cents` (pratinjau Salary Master, tes lama): {"employee", "employer", "detail"}."""
    b = bpjs_cents(legacy_to_cents(gross) or 0, enrolled)
    return {"employee": cents_to_float(b["employee_sen"]), "employer": cents_to_float(b["employer_sen"]),
            "detail": bpjs_detail(b)}


def _calc_pph21(monthly_gross: float, ptkp_status: str) -> dict:
    if monthly_gross <= 0:
        return {"monthly_tax": 0.0, "annual_gross": 0.0, "annual_pkp": 0.0, "annual_tax": 0.0}
    annual_gross = monthly_gross * 12
    biaya_jabatan = min(annual_gross * 0.05, 6_000_000)
    net_income = annual_gross - biaya_jabatan
    ptkp = PTKP_BY_STATUS.get(ptkp_status, PTKP_DEFAULT)
    annual_pkp = max(net_income - ptkp, 0)
    annual_pkp = int(annual_pkp / 1000) * 1000
    annual_tax = _compute_progressive_tax(annual_pkp)
    # money-ok: kalkulator pajak, golden F5
    monthly_tax = round(annual_tax / 12, 2)
    return {
        "monthly_tax": monthly_tax,
        "annual_gross": annual_gross,
        "biaya_jabatan": biaya_jabatan,
        "ptkp": ptkp,
        "annual_pkp": annual_pkp,
        "annual_tax": annual_tax,
        "ptkp_status": ptkp_status,
    }


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _today() -> str:
    return _biz_today()


def _period_now() -> str:
    return _biz_period()
