"""Tax Service — Sprint 1 Indonesian Compliance 2026.

Handles:
1. PPN (PPN 12%) configuration & calculation
2. PPh 21 (progressive employee withholding)
3. PPh 23 (vendor service withholding — 2% default)
4. PPh 4(2) (final tax on rent/constructions — 10% default)
5. Withholding transaction CRUD
6. Monthly summary reports

All tax behaviour is TOGGLED via system settings (TAX_*_ENABLED).
When disabled, returns 0 withholding and no JE is created.
"""
from __future__ import annotations

import logging
from typing import Optional

from core.constants import PPN_DEFAULT_RATE
from core.db import get_db, serialize
from core.money import cents_to_float, dual, read_cents
from services._money.spec import mark as money_mark
from utils.mongo_regex import prefix_match
from models.tax import (
    PPH21_BRACKETS, PPH23_SERVICE_TYPES, PPH42_SERVICE_TYPES,
    PPH_TYPES, PTKP_BY_STATUS, PTKP_DEFAULT,
)
from services.system_settings_service import get_value

logger = logging.getLogger("aurora.tax")
WH_MONEY = ("gross_amount", "wh_amount", "net_amount")   # nominal `withholding_transactions` (MONEY_SPEC, ADR-0012)


# ─────────────────────────────────────────
# 1. RUNTIME CONFIG HELPERS
# ─────────────────────────────────────────

async def get_tax_config() -> dict:
    """Return all tax configuration from system settings."""
    raw_ppn_rate = await get_value("TAX_PPN_RATE") or str(PPN_DEFAULT_RATE)
    raw_pph23_rate = await get_value("TAX_PPH23_RATE") or "0.02"
    raw_pph42_rate = await get_value("TAX_PPH42_RATE") or "0.10"
    return {
        "ppn": {
            "enabled": (await get_value("TAX_PPN_ENABLED") or "true").lower() in ("true", "1", "yes"),
            "rate": float(raw_ppn_rate),
            "rate_pct": round(float(raw_ppn_rate) * 100, 4),
            "label": f"PPN {round(float(raw_ppn_rate)*100)}%",
        },
        "pph21": {
            # P1-2 (L-03): kosong = aktif — sama dengan payroll (`_hr_payroll/cycle._pph21_settings`, metode TER)
            "enabled": (await get_value("TAX_PPH21_ENABLED") or "true").lower() in ("true", "1", "yes"),
            "method": await get_value("TAX_PPH21_METHOD") or "gross",
            "brackets": [
                {"lower": b[0], "upper": None if b[1] == float("inf") else b[1], "rate": b[2], "rate_pct": round(b[2]*100, 0)}
                for b in PPH21_BRACKETS
            ],
        },
        "pph23": {
            "enabled": (await get_value("TAX_PPH23_ENABLED") or "false").lower() in ("true", "1", "yes"),
            "rate": float(raw_pph23_rate),
            "rate_pct": round(float(raw_pph23_rate) * 100, 4),
            "service_types": PPH23_SERVICE_TYPES,
        },
        "pph42": {
            "enabled": (await get_value("TAX_PPH42_ENABLED") or "false").lower() in ("true", "1", "yes"),
            "rate": float(raw_pph42_rate),
            "rate_pct": round(float(raw_pph42_rate) * 100, 4),
            "service_types": PPH42_SERVICE_TYPES,
        },
    }


async def is_ppn_enabled() -> bool:
    v = await get_value("TAX_PPN_ENABLED")
    return (v or "true").lower() in ("true", "1", "yes")


async def get_ppn_rate() -> float:
    """SSOT-06: single PPN rate source (setting TAX_PPN_RATE, fraction). Legacy percent values are normalised."""
    v = await get_value("TAX_PPN_RATE")
    try:
        rate = float(v or str(PPN_DEFAULT_RATE))
    except (ValueError, TypeError):
        return PPN_DEFAULT_RATE
    return rate / 100 if rate > 1 else rate


async def is_pph_enabled(pph_type: str) -> bool:
    key = {"pph21": "TAX_PPH21_ENABLED", "pph23": "TAX_PPH23_ENABLED", "pph42": "TAX_PPH42_ENABLED"}.get(pph_type)
    if not key:
        return False
    v = await get_value(key)
    default = "true" if pph_type == "pph21" else "false"   # P1-2 (L-03): PPh 21 bawaan aktif, sama dengan payroll
    return (v or default).lower() in ("true", "1", "yes")


# ─────────────────────────────────────────
# 2. PPN CALCULATION
# ─────────────────────────────────────────

async def calc_ppn(gross_amount: float, on_date: Optional[str] = None) -> dict:
    """Kalkulator PPN — SATU fungsi hitung yang sama dengan AR invoice & e-Faktur (P1-1; L-13 / A1-25):
    ketentuan dari Profil Pajak pada tanggal (tarif, DPP nilai lain 11/12), dibulatkan rupiah penuh."""
    from core.clock import today_str
    from services import tax_profile_service as tps, tax_rules_id as rules
    d = str(on_date or today_str())[:10]
    profile = await tps.resolve(d)
    if not await is_ppn_enabled() or (profile and not profile.get("is_pkp")):
        return {"enabled": False, "is_pkp": (profile or {}).get("is_pkp"), "rate": 0, "ppn_amount": 0,
                "gross_amount": gross_amount, "total_with_ppn": gross_amount,
                "reason": "Entitas bukan PKP" if profile else "PPN dinonaktifkan"}
    terms = tps.terms(d, profile)
    try:
        calc = rules.compute_ppn_document([gross_amount], terms)
    except ValueError as e:
        from core.exceptions import ValidationError
        raise ValidationError(str(e), field="gross_amount")
    # money-ok: kalkulator pajak, golden F5
    ppn_amount = float(calc["ppn"])
    return {
        "enabled": True,
        "is_pkp": (profile or {}).get("is_pkp"),
        "profile_configured": bool(profile),
        "date": d,
        "rate": float(terms["rate"]),
        "rate_pct": round(float(terms["rate"]) * 100, 2),
        "dpp_method": terms["dpp_method"],
        "kode_transaksi": terms["kode_transaksi"],
        "gross_amount": gross_amount,
        # money-ok: kalkulator pajak, golden F5
        "dpp": float(calc["dpp"]),
        # money-ok: kalkulator pajak, golden F5
        "dpp_nilai_lain": float(calc["dpp_nilai_lain"]),
        "ppn_amount": ppn_amount,
        # money-ok: kalkulator pajak, golden F5
        "total_with_ppn": round(float(calc["dpp"]) + ppn_amount, 2),
    }


# ─────────────────────────────────────────
# 3. PPh 21 ENGINE
# ─────────────────────────────────────────

def calc_pph21_annual(annual_pkp: float) -> float:
    """Calculate annual PPh 21 on PKP using progressive brackets (UU HPP 7/2021).

    annual_pkp = annual gross income - PTKP
    Returns annual tax amount.
    """
    if annual_pkp <= 0:
        return 0.0
    tax = 0.0
    for lower, upper, rate in PPH21_BRACKETS:
        if annual_pkp <= lower:
            break
        taxable_in_bracket = min(annual_pkp, upper) - lower
        tax += taxable_in_bracket * rate
    # money-ok: kalkulator pajak, golden F5
    return round(tax, 2)


def calc_pph21_monthly(
    monthly_gross: float,
    ptkp_status: str = "TK/0",
    months_worked: int = 12,
) -> dict:
    """Calculate monthly PPh 21 withholding.

    Uses annual projection method:
    1. Project annual income = monthly_gross * months_remaining
    2. Subtract PTKP
    3. Apply progressive brackets
    4. Divide by 12 to get monthly amount
    """
    ptkp = PTKP_BY_STATUS.get(ptkp_status, PTKP_DEFAULT)
    annual_gross = monthly_gross * 12
    annual_pkp = max(0.0, annual_gross - ptkp)
    annual_tax = calc_pph21_annual(annual_pkp)
    # money-ok: kalkulator pajak, golden F5
    monthly_tax = round(annual_tax / 12, 2)
    return {
        "monthly_gross": monthly_gross,
        "ptkp_status": ptkp_status,
        "ptkp_annual": ptkp,
        "annual_gross": annual_gross,
        "annual_pkp": annual_pkp,
        "annual_tax": annual_tax,
        "monthly_tax": monthly_tax,
        # money-ok: kalkulator pajak, golden F5
        "effective_rate": round(monthly_tax / monthly_gross * 100, 2) if monthly_gross else 0,
    }


# L-59 / A3-21: `calc_pph21_for_payroll` dihapus — kode mati yang membaca field `employee_lines[].gross_salary` yang
# tidak pernah ditulis. PPh 21 payroll dihitung `services/_pph21/` (TER PP 58/2023, ADR-0006).


# ─────────────────────────────────────────
# 4. PPh 23 ENGINE
# ─────────────────────────────────────────

async def calc_pph23(gross_amount: float, service_type: str = "jasa") -> dict:
    """Calculate PPh 23 withholding."""
    enabled = await is_pph_enabled("pph23")
    if not enabled:
        return {"enabled": False, "wh_type": "pph23", "wh_amount": 0, "net_amount": gross_amount}

    # Find service type rate (fall back to default from settings)
    st = next((s for s in PPH23_SERVICE_TYPES if s["code"] == service_type), None)
    if st:
        rate = st["rate"]
    else:
        raw = await get_value("TAX_PPH23_RATE") or "0.02"
        rate = float(raw)

    # money-ok: kalkulator pajak, golden F5
    wh_amount = round(gross_amount * rate, 2)
    return {
        "enabled": True,
        "wh_type": "pph23",
        "service_type": service_type,
        "service_label": (st or {}).get("label", service_type),
        "rate": rate,
        "rate_pct": round(rate * 100, 2),
        "gross_amount": gross_amount,
        "wh_amount": wh_amount,
        # money-ok: kalkulator pajak, golden F5
        "net_amount": round(gross_amount - wh_amount, 2),
    }


# ─────────────────────────────────────────
# 5. PPh 4(2) ENGINE
# ─────────────────────────────────────────

async def calc_pph42(gross_amount: float, service_type: str = "sewa_bangunan") -> dict:
    """Calculate PPh 4 ayat 2 withholding."""
    enabled = await is_pph_enabled("pph42")
    if not enabled:
        return {"enabled": False, "wh_type": "pph42", "wh_amount": 0, "net_amount": gross_amount}

    st = next((s for s in PPH42_SERVICE_TYPES if s["code"] == service_type), None)
    if st:
        rate = st["rate"]
    else:
        raw = await get_value("TAX_PPH42_RATE") or "0.10"
        rate = float(raw)

    # money-ok: kalkulator pajak, golden F5
    wh_amount = round(gross_amount * rate, 2)
    return {
        "enabled": True,
        "wh_type": "pph42",
        "service_type": service_type,
        "service_label": (st or {}).get("label", service_type),
        "rate": rate,
        "rate_pct": round(rate * 100, 2),
        "gross_amount": gross_amount,
        "wh_amount": wh_amount,
        # money-ok: kalkulator pajak, golden F5
        "net_amount": round(gross_amount - wh_amount, 2),
    }


# ─────────────────────────────────────────
# 6. WITHHOLDING TRANSACTION CRUD
# ─────────────────────────────────────────

async def record_withholding(doc: dict) -> dict:
    """Catat withholding SEMENTARA (tersembunyi: `deleted_at` terisi, status `pending`) sebelum jurnal diposting.

    P0-6 (L-04/A1-07): dulu dicatat SETELAH jurnal dan galatnya ditelan → bukti potong hilang dari e-Bupot padahal
    jurnal ada. Urutan sekarang: record (gagal → galat, belum ada jurnal) → jurnal (gagal → `discard_withholding`) →
    `finalize_withholding` (terlihat di daftar/e-Bupot, `journal_entry_id` terisi). Catatan sementara lama untuk sumber
    yang sama (sisa percobaan gagal) dibuang dulu agar percobaan ulang tidak menggandakan."""
    db = get_db()
    await db.withholding_transactions.delete_many({"source_type": doc.get("source_type"),
                                                   "source_id": doc.get("source_id"),
                                                   "provisional": True, "status": "pending"})
    # P3/F5 (ADR-0012): nominal ditulis ganda sen + cermin rupiah apa pun bentuk `doc` pemanggil (models.tax)
    pending = {**doc, **{k: v for f in WH_MONEY for k, v in dual(f, read_cents(doc, f)).items()},
               "status": "pending", "provisional": True, "journal_entry_id": None,
               "deleted_at": doc.get("created_at") or "pending", **money_mark("withholding_transactions")}
    await db.withholding_transactions.insert_one(pending)
    return serialize(pending)


async def finalize_withholding(wh_id: str, *, journal_entry_id: str) -> None:
    """Jadikan catatan sementara resmi (terlihat) setelah jurnalnya terposting."""
    from datetime import datetime, timezone
    from core.exceptions import ConflictError
    res = await get_db().withholding_transactions.update_one(
        {"id": wh_id, "provisional": True},
        {"$set": {"status": "posted", "journal_entry_id": journal_entry_id, "deleted_at": None,
                  "updated_at": datetime.now(timezone.utc).isoformat()},
         "$unset": {"provisional": ""}})
    if not res.matched_count:
        raise ConflictError("Catatan PPh potong sementara hilang — pembayaran dibatalkan, coba lagi")


async def discard_withholding(wh_id: str) -> None:
    """Buang catatan sementara bila jurnal gagal (tidak pernah terlihat di daftar/e-Bupot)."""
    await get_db().withholding_transactions.delete_one({"id": wh_id, "provisional": True})


async def list_withholding(
    *,
    period: Optional[str] = None,
    wh_type: Optional[str] = None,
    page: int = 1,
    per_page: int = 50,
) -> tuple[list[dict], dict]:
    db = get_db()
    q: dict = {"deleted_at": None}
    if period:
        q["period"] = period
    if wh_type:
        q["wh_type"] = wh_type
    skip = (page - 1) * per_page
    items = await db.withholding_transactions.find(q).sort([("created_at", -1)]).skip(skip).limit(per_page).to_list(per_page)
    total = await db.withholding_transactions.count_documents(q)
    return [serialize(d) for d in items], {"page": page, "per_page": per_page, "total": total}


async def withholding_summary(*, year: Optional[str] = None) -> list[dict]:
    """Monthly summary per wh_type."""
    db = get_db()
    match: dict = {"deleted_at": None}
    if year:
        match["period"] = prefix_match(year)  # S-22

    pipeline = [
        {"$match": match},
        {"$group": {
            "_id": {"period": "$period", "wh_type": "$wh_type"},
            "count": {"$sum": 1},
            "gross_total": {"$sum": "$gross_amount_sen"},      # P3/F5: Σ sen (ADR-0012)
            "wh_total": {"$sum": "$wh_amount_sen"},
            "net_total": {"$sum": "$net_amount_sen"},
        }},
        {"$sort": {"_id.period": -1, "_id.wh_type": 1}},
    ]
    result = []
    async for row in db.withholding_transactions.aggregate(pipeline):
        result.append({
            "period": row["_id"]["period"],
            "wh_type": row["_id"]["wh_type"],
            "wh_type_label": PPH_TYPES.get(row["_id"]["wh_type"], {}).get("name", row["_id"]["wh_type"]),
            "count": row["count"],
            "gross_total": cents_to_float(int(row["gross_total"] or 0)),
            "wh_total": cents_to_float(int(row["wh_total"] or 0)),
            "net_total": cents_to_float(int(row["net_total"] or 0)),
        })
    return result


async def list_withholding_for_bupot(period: str, wh_types: tuple) -> list[dict]:
    """Withholding resmi (jurnal terposting) per masa untuk e-Bupot Unifikasi (dibaca lewat pemilik koleksi)."""
    q = {"period": period, "wh_type": {"$in": list(wh_types)}, "deleted_at": None, "status": "posted"}
    return await get_db().withholding_transactions.find(q).sort([("wh_date", 1), ("created_at", 1)]).to_list(10000)


BP_SERIES = {"code": "BP", "prefix": "BP", "format": "BP-{YYYY}-{0000}", "padding": 5, "reset": "yearly"}


async def assign_bupot_ref(wh_id: str) -> str:
    """Nomor rujukan bukti potong internal yang PERSISTEN (P1-1 / L-14): dibuat sekali saat pertama diekspor, ekspor
    ulang memakai nomor yang sama (dulu nomor urut ad-hoc per ekspor). Nomor BPPU resmi diberikan Coretax."""
    import uuid as _uuid
    from utils.number_series import next_doc_no
    db = get_db()
    cur = await db.withholding_transactions.find_one({"id": wh_id}, {"bupot_ref": 1})
    if cur and cur.get("bupot_ref"):
        return cur["bupot_ref"]
    await db.number_series.update_one({"code": BP_SERIES["code"]}, {"$setOnInsert": {
        **BP_SERIES, "id": str(_uuid.uuid4()), "current_value": 0, "deleted_at": None}}, upsert=True)
    ref = await next_doc_no(BP_SERIES["code"])
    res = await db.withholding_transactions.update_one({"id": wh_id, "bupot_ref": None}, {"$set": {"bupot_ref": ref}})
    if not res.modified_count:   # ekspor bersamaan sudah memberi nomor — pakai yang tersimpan
        cur = await db.withholding_transactions.find_one({"id": wh_id}, {"bupot_ref": 1})
        return (cur or {}).get("bupot_ref") or ref
    return ref


async def get_withholding_by_source(source_type: str, source_id: str) -> list[dict]:
    """Get withholding records for a specific source document."""
    db = get_db()
    items = await db.withholding_transactions.find({
        "source_type": source_type, "source_id": source_id, "deleted_at": None,
    }).to_list(20)
    return [serialize(d) for d in items]


# ─────────────────────────────────────────
# 7. RESOLVE COA IDS FOR WITHHOLDING
# ─────────────────────────────────────────

WH_TYPES = ("pph21", "pph23", "pph42")


def wh_rate_fraction(rate_pct) -> float:
    """P0-6 (L-04/A1-03/E-07): SATU satuan tarif PPh potong di API = PERSEN 0–100 (2 = 2 %, 0,5 = 0,5 %).

    Disimpan di dokumen sebagai pecahan (SSOT-18: 0,02). Dulu satuan ditebak dari besarnya angka (≤ 1 → pecahan) sehingga
    0,5 % dipotong 50 % dan 1 % dipotong 100 %. Di luar 0–100 / bukan angka → ValidationError (tidak ditebak)."""
    import math
    from core.exceptions import ValidationError
    if rate_pct is None or rate_pct == "":
        return 0.0
    if isinstance(rate_pct, bool):
        raise ValidationError("Tarif PPh harus angka persen 0–100", field="wh_rate")
    try:
        r = float(rate_pct)
    except (TypeError, ValueError):
        raise ValidationError("Tarif PPh harus angka persen 0–100", field="wh_rate")
    if math.isnan(r) or r < 0 or r > 100:
        raise ValidationError("Tarif PPh harus persen 0–100 (contoh: 2 untuk 2 %, 0.5 untuk 0,5 %)", field="wh_rate")
    return round(r / 100, 6)


async def resolve_wh_coa_id(wh_type: str) -> str:
    """Akun Utang PPh untuk jenis potongan — HANYA dari Pemetaan Akun `withholding_<jenis>` (tanpa tebakan kode).

    Kosong → 409 GL_MAPPING_MISSING (pembayaran ber-PPh ditolak; dulu jurnal bruto & utang PPh hilang, E-08)."""
    from core.exceptions import ValidationError
    from services import gl_mapping
    if wh_type not in WH_TYPES:
        raise ValidationError(f"Jenis PPh tidak dikenal: {wh_type!r} (pph21/pph23/pph42)", field="wh_type")
    return await gl_mapping.resolve(f"withholding_{wh_type}")


async def check_wh_account(coa_id: str) -> str:
    """Akun PPh pilihan pengguna harus akun kewajiban aktif yang bisa diposting."""
    from core.exceptions import ValidationError
    c = await get_db().chart_of_accounts.find_one({"id": coa_id, "deleted_at": None})
    if (not c or c.get("is_postable") is False or c.get("active") is False
            or (c.get("type") and c.get("type") != "liability")):
        raise ValidationError("Akun Utang PPh tidak valid (harus akun kewajiban aktif yang bisa diposting)",
                              field="wh_coa_id")
    return coa_id
