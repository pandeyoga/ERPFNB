"""Tax settlement JE generation and preview.

Canonical schema (post-refactor):
  - VAT accounts resolved via `gl_mapping` SSOT (input_vat / output_vat / vat_payable),
    NOT hardcoded COA codes.
  - PPN Keluaran / Masukan = GL period movement of output_vat / input_vat (P0-13, SSOT = GL).
  - JE posted through `_post_journal` (period-lock aware, idempotent, dr/cr canonical lines).
"""
from __future__ import annotations

from typing import Optional

from core.db import get_db
from services._period._common import logger


# ── helpers ────────────────────────────────────────────────────────────────────

async def _gl_period_net(db, coa_id: str, period: str, *, credit_normal: bool) -> float:
    """P0-13: SSOT = GL. Net movement of the account in the period, excluding prior settlements."""
    rows = await db.journal_entries.aggregate([
        {"$match": {"deleted_at": None, "status": "posted", "period": period,
                    "source_type": {"$ne": "tax_settlement"}}},
        {"$unwind": "$lines"},
        {"$match": {"lines.coa_id": coa_id}},
        {"$group": {"_id": None, "dr": {"$sum": "$lines.dr"}, "cr": {"$sum": "$lines.cr"}}},
    ]).to_list(1)
    if not rows:
        return 0.0
    net = float(rows[0]["cr"]) - float(rows[0]["dr"])
    return round(net if credit_normal else -net, 2)


async def _ppn_out_for_period(db, period: str) -> float:
    """PPN Keluaran = GL movement of output_vat in the period (validated sales + AR invoices)."""
    acc = await _resolve_vat_accounts()
    return await _gl_period_net(db, acc["output_vat"], period, credit_normal=True) if acc else 0.0


async def _ppn_in_for_period(db, period: str) -> float:
    """PPN Masukan = GL movement of input_vat in the period (posted GRs)."""
    acc = await _resolve_vat_accounts()
    return await _gl_period_net(db, acc["input_vat"], period, credit_normal=False) if acc else 0.0


async def _resolve_vat_accounts() -> Optional[dict]:
    """Resolve VAT coa_ids via gl_mapping SSOT. Returns None if any mapping missing."""
    from services import gl_mapping
    try:
        return {
            "input_vat": await gl_mapping.resolve("input_vat"),
            "output_vat": await gl_mapping.resolve("output_vat"),
            "vat_payable": await gl_mapping.resolve("vat_payable"),
        }
    except Exception as e:
        logger.warning(f"VAT GL mapping incomplete: {e}")
        return None


# ── public API ─────────────────────────────────────────────────────────────────

async def generate_tax_settlement_je(period: str, *, user: dict) -> Optional[dict]:
    """Auto-generate tax settlement JE for the period. Idempotent (by reference_key)."""
    from services._journal._common import _post_journal
    from core.db import serialize
    db = get_db()
    reference_key = f"tax_settlement_{period}"

    existing = await db.journal_entries.find_one({"reference_key": reference_key, "deleted_at": None})
    if existing:
        logger.info(f"Tax settlement JE already exists for period {period}: {existing.get('doc_no')}")
        return serialize(existing)

    try:
        from services import tax_service
        config = await tax_service.get_tax_config()
        if not config.get("ppn", {}).get("enabled"):
            logger.info(f"PPN not enabled, skipping tax settlement for period {period}")
            return None
    except Exception as e:
        logger.error(f"Failed to get tax config: {e}")
        return None

    ppn_out = await _ppn_out_for_period(db, period)
    ppn_in = await _ppn_in_for_period(db, period)
    ppn_payable = ppn_out - ppn_in
    if abs(ppn_payable) < 1:
        logger.info(f"PPN payable too small for period {period}: Rp {ppn_payable:.2f}, skipping")
        return None

    acc = await _resolve_vat_accounts()
    if not acc:
        logger.error(f"Tax settlement skipped for {period}: VAT GL mapping incomplete")
        return None

    # Dr Output VAT (clear liability collected), Cr Input VAT (clear asset),
    # net to VAT Payable (Cr if owed, Dr if overpaid).
    lines = []
    if ppn_out > 0:
        lines.append({"coa_id": acc["output_vat"], "dr": ppn_out, "cr": 0,
                      "memo": f"Settlement PPN Keluaran {period}"})
    if ppn_in > 0:
        lines.append({"coa_id": acc["input_vat"], "dr": 0, "cr": ppn_in,
                      "memo": f"Settlement PPN Masukan {period}"})
    if ppn_payable > 0:
        lines.append({"coa_id": acc["vat_payable"], "dr": 0, "cr": ppn_payable,
                      "memo": f"PPN yang harus dibayar {period}"})
    elif ppn_payable < 0:
        lines.append({"coa_id": acc["vat_payable"], "dr": abs(ppn_payable), "cr": 0,
                      "memo": f"Lebih bayar PPN {period}"})

    je = await _post_journal(
        entry_date=f"{period}-28",
        description=f"Tax Settlement PPN periode {period}",
        source_type="tax_settlement",
        source_id=period,
        lines=lines,
        user_id=user["id"],
    )
    # Tag with reference_key so the period-close lookup can find it.
    await db.journal_entries.update_one({"id": je["id"]}, {"$set": {"reference_key": reference_key}})
    je["reference_key"] = reference_key
    logger.info(f"Tax settlement JE {je.get('doc_no')} created for {period}: "
                f"Out=Rp{ppn_out:.0f} In=Rp{ppn_in:.0f} Payable=Rp{ppn_payable:.0f}")
    return je


async def preview_tax_settlement(period: str) -> dict:
    """Preview tax settlement without creating JE."""
    db = get_db()
    reference_key = f"tax_settlement_{period}"

    existing = await db.journal_entries.find_one({"reference_key": reference_key, "deleted_at": None})
    if existing:
        return {"already_exists": True, "doc_no": existing.get("doc_no"),
                "status": existing.get("status"), "ppn_out": None, "ppn_in": None, "ppn_payable": None}

    try:
        from services import tax_service
        config = await tax_service.get_tax_config()
        ppn_config = config.get("ppn", {})
        ppn_enabled = ppn_config.get("enabled", False)
        ppn_rate = ppn_config.get("rate")
    except Exception:
        ppn_enabled = False
        ppn_rate = None

    if not ppn_enabled:
        return {"already_exists": False, "ppn_enabled": False, "ppn_out": 0, "ppn_in": 0,
                "ppn_payable": 0, "will_create": False, "reason": "PPN tidak aktif"}

    ppn_out = await _ppn_out_for_period(db, period)
    ppn_in = await _ppn_in_for_period(db, period)
    ppn_payable = ppn_out - ppn_in

    coa_complete = await _resolve_vat_accounts() is not None
    will_create = abs(ppn_payable) >= 1 and coa_complete

    return {
        "already_exists": False,
        "ppn_enabled": True,
        "ppn_out": ppn_out,
        "ppn_in": ppn_in,
        "ppn_payable": ppn_payable,
        "ppn_rate": ppn_rate,
        "will_create": will_create,
        "coa_complete": coa_complete,
        "reason": (
            "JE settlement akan dibuat otomatis saat period di-close" if will_create
            else ("GL mapping VAT (input_vat/output_vat/vat_payable) belum lengkap" if not coa_complete
                  else "Tidak ada PPN to settle (nilai terlalu kecil)")
        ),
    }


async def settlement_drift(*, tolerance: float = 1.0) -> dict:
    """L-44 / E-34 (A1-17): settlement PPN yang sudah basi — mutasi PPN Keluaran/Masukan periode itu (di luar settlement)
    berbeda dari nominal yang di-settle, mis. jurnal diposting setelah periode dibuka ulang lalu ditutup lagi (close
    memakai JE settlement lama). Dibaca job data_invariants (P1-9); perbaikannya tetap lewat modul periode/pajak."""
    db = get_db()
    acc = await _resolve_vat_accounts()
    if not acc:
        return {"checked": 0, "stale": [], "note": "pemetaan akun PPN belum lengkap"}
    stale: list[dict] = []
    checked = 0
    async for je in db.journal_entries.find({"source_type": "tax_settlement", "deleted_at": None, "status": "posted"},
                                            {"_id": 0, "id": 1, "doc_no": 1, "source_id": 1, "period": 1, "lines": 1}):
        period = je.get("source_id") or je.get("period")
        if not period:
            continue
        checked += 1
        settled_out = sum(float(ln.get("dr") or 0) for ln in je.get("lines") or [] if ln.get("coa_id") == acc["output_vat"])
        settled_in = sum(float(ln.get("cr") or 0) for ln in je.get("lines") or [] if ln.get("coa_id") == acc["input_vat"])
        cur_out, cur_in = await _ppn_out_for_period(db, period), await _ppn_in_for_period(db, period)
        if abs(cur_out - settled_out) > tolerance or abs(cur_in - settled_in) > tolerance:
            stale.append({"period": period, "settlement": je.get("doc_no") or je.get("id"),
                          "ppn_out_now": round(cur_out, 2), "ppn_out_settled": round(settled_out, 2),
                          "ppn_in_now": round(cur_in, 2), "ppn_in_settled": round(settled_in, 2)})
    return {"checked": checked, "stale": stale}
