"""hr_constants — Shared constants and pure utility functions for HR services.

Extracted from hr_service.py to avoid circular imports when split into sub-modules.
"""
from core.clock import period_now as _biz_period, today_str as _biz_today  # SSOT-11: WIB business date
from datetime import datetime, timezone
from fractions import Fraction

from core.money import cents_to_float, legacy_to_cents, require_cents, round_sen, to_cents
from services._pph21 import rules as _pph21_rules

# ── Sprint G: BPJS & PTKP ──────────────────────────────────────────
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

# PTKP setahun per status (tampilan & validasi Salary Master) — DITURUNKAN dari data PPh 21 `services/_pph21/rules.py`
# (UU HPP Pasal 7 ayat (1); ADR-0006), bukan angka sendiri. K/I/n = penghasilan istri digabung (SPT Tahunan suami);
# pemotongan bulanan memakai K/n (`_pph21.engine.withholding_status`). Kalkulator PPh 21 lama metode disetahunkan
# (`_calc_pph21`, `_compute_progressive_tax`, tabel tarif sendiri) dihapus — kode mati tanpa pemanggil; PPh 21 hanya
# lewat mesin TER `services/_pph21/` (DUP-06).
def _ptkp(kawin: bool, istri_digabung: bool, tanggungan: int) -> int:
    r = _pph21_rules
    return (r.PTKP_DIRI + (r.PTKP_KAWIN if kawin else 0) + (r.PTKP_ISTRI_DIGABUNG if istri_digabung else 0)
            + min(tanggungan, r.PTKP_MAX_TANGGUNGAN) * r.PTKP_TANGGUNGAN)


PTKP_BY_STATUS = {
    **{f"TK/{n}": _ptkp(False, False, n) for n in range(4)},
    **{f"K/{n}": _ptkp(True, False, n) for n in range(4)},
    **{f"K/I/{n}": _ptkp(True, True, n) for n in range(4)},
}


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


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _today() -> str:
    return _biz_today()


def _period_now() -> str:
    return _biz_period()
