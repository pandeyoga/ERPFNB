"""Tax settlement JE generation and preview.

Canonical schema (post-refactor):
  - VAT accounts resolved via `gl_mapping` SSOT (input_vat / output_vat / vat_payable),
    NOT hardcoded COA codes.
  - PPN Keluaran / Masukan = GL period movement of output_vat / input_vat (P0-13, SSOT = GL).
  - JE posted through `_post_journal` (period-lock aware, idempotent, dr/cr canonical lines).
"""
from __future__ import annotations

from typing import Optional

from core.db import get_db, serialize
from core.money import HALF_UP, cents_to_float, read_cents, require_cents, to_cents
from services._period._common import logger


# ── helpers ────────────────────────────────────────────────────────────────────

async def _gl_period_net(db, coa_id: str, period: str, *, credit_normal: bool) -> int:
    """P0-13: SSOT = GL. Net movement of the account in the period, excluding prior settlements (integer sen)."""
    rows = await db.journal_entries.aggregate([
        {"$match": {"deleted_at": None, "status": "posted", "period": period,
                    "source_type": {"$ne": "tax_settlement"}}},
        {"$unwind": "$lines"},
        {"$match": {"lines.coa_id": coa_id}},
        {"$group": {"_id": None, "dr": {"$sum": "$lines.dr_sen"}, "cr": {"$sum": "$lines.cr_sen"}}},   # P3/F1: Σ sen
    ]).to_list(1)
    if not rows:
        return 0
    net = require_cents(rows[0]["cr"] or 0) - require_cents(rows[0]["dr"] or 0)
    return net if credit_normal else -net


async def _ppn_out_for_period(db, period: str) -> int:
    """PPN Keluaran (integer sen) = GL movement of output_vat in the period (validated sales + AR invoices)."""
    acc = await _resolve_vat_accounts()
    return await _gl_period_net(db, acc["output_vat"], period, credit_normal=True) if acc else 0


async def _ppn_in_for_period(db, period: str) -> int:
    """PPN Masukan (integer sen) = GL movement of input_vat in the period (posted GRs)."""
    acc = await _resolve_vat_accounts()
    return await _gl_period_net(db, acc["input_vat"], period, credit_normal=False) if acc else 0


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
#
# L-44 / A1-17 / E-34 (audit data 2026-12-12, P2-5): settlement dulu idempoten per `reference_key` saja — periode dibuka
# ulang, PPN baru diposting, lalu ditutup lagi → close memakai JE settlement LAMA diam-diam; PPN setelah reopen tetap di
# akun PPN Keluaran/Masukan dan tidak dipindah ke Utang PPN periode itu. Sekarang setiap close/kunci menghitung ulang
# mutasi PPN periode: settlement yang masih sesuai dipakai ulang (idempoten); yang basi DIBALIK di periodenya sendiri
# (jurnal pembalik, bukan hapus) dan diganti settlement versi baru (`source_id` `{periode}:v{n}`) — dalam satu transaksi.

_SOURCE = "tax_settlement"
_TOL_SEN = 100   # Rp 1 — selisih settlement vs mutasi PPN yang dianggap basi (dibandingkan dalam sen, ADR-0012)
rp = cents_to_float


def _reference_key(period: str) -> str:
    return f"tax_settlement_{period}"


def _source_id(period: str, version: int) -> str:
    return period if version <= 1 else f"{period}:v{version}"


async def _live_settlement(db, period: str) -> Optional[dict]:
    """Settlement PPN yang berlaku untuk periode (terposting, belum dibalik/diganti, bukan jurnal pembalik)."""
    rows = await db.journal_entries.find(
        {"source_type": _SOURCE, "period": period, "deleted_at": None, "status": "posted",
         "reversed": {"$ne": True}, "is_reversal": {"$ne": True}}).sort("created_at", -1).to_list(5)
    return rows[0] if rows else None


def _settled_sen(je: dict, acc: dict) -> tuple[int, int]:
    """(PPN Keluaran, PPN Masukan) yang di-settle JE ini — integer sen."""
    lines = je.get("lines") or []
    out_ = sum(read_cents(ln, "dr") - read_cents(ln, "cr") for ln in lines if ln.get("coa_id") == acc["output_vat"])
    in_ = sum(read_cents(ln, "cr") - read_cents(ln, "dr") for ln in lines if ln.get("coa_id") == acc["input_vat"])
    return out_, in_


def _settled_amounts(je: dict, acc: dict) -> tuple[float, float]:
    s_out, s_in = _settled_sen(je, acc)
    return rp(s_out), rp(s_in)


def _is_stale(je: dict, acc: dict, ppn_out: int, ppn_in: int, tol: int = _TOL_SEN) -> bool:
    s_out, s_in = _settled_sen(je, acc)
    return abs(ppn_out - s_out) > tol or abs(ppn_in - s_in) > tol


def _settlement_lines(period: str, acc: dict, ppn_out: int, ppn_in: int) -> list[dict]:
    # Dr Output VAT (clear liability collected), Cr Input VAT (clear asset), net to VAT Payable (Cr owed / Dr overpaid).
    # Baris ber-sen (P3/F7a): `_post_journal` menolak residu — Dr = Cr eksak dalam sen.
    ppn_payable = ppn_out - ppn_in
    lines = []
    if ppn_out > 0:
        lines.append({"coa_id": acc["output_vat"], "dr_sen": ppn_out, "cr_sen": 0,
                      "memo": f"Settlement PPN Keluaran {period}"})
    if ppn_in > 0:
        lines.append({"coa_id": acc["input_vat"], "dr_sen": 0, "cr_sen": ppn_in, "memo": f"Settlement PPN Masukan {period}"})
    if ppn_payable > 0:
        lines.append({"coa_id": acc["vat_payable"], "dr_sen": 0, "cr_sen": ppn_payable,
                      "memo": f"PPN yang harus dibayar {period}"})
    elif ppn_payable < 0:
        lines.append({"coa_id": acc["vat_payable"], "dr_sen": abs(ppn_payable), "cr_sen": 0,
                      "memo": f"Lebih bayar PPN {period}"})
    return lines


async def _next_version(db, period: str) -> int:
    best = 0
    async for je in db.journal_entries.find({"source_type": _SOURCE, "period": period, "is_reversal": {"$ne": True}},
                                            {"_id": 0, "settlement_version": 1}):
        best = max(best, int(je.get("settlement_version") or 1))
    return best + 1


async def _supersede(db, old: dict, *, user: dict, reason: str) -> dict:
    """Balik settlement basi DI PERIODENYA SENDIRI (tanggal sama, sumber `tax_settlement` → tidak ikut dihitung sebagai
    mutasi PPN). Klaim `reversed` atomik dulu: dua close bersamaan → satu pembalik, sisanya 409."""
    from core.exceptions import ConflictError
    from core.tx import tx_active
    from services._journal._common import _post_journal
    from datetime import datetime, timezone
    now = datetime.now(timezone.utc).isoformat()
    period = old["period"]
    claim = await db.journal_entries.update_one(
        {"id": old["id"], "reversed": {"$ne": True}, "deleted_at": None},
        {"$set": {"reversed": True, "superseded_at": now, "reference_key": f"{_reference_key(period)}:superseded",
                  "updated_at": now}})
    if not claim.modified_count:
        raise ConflictError(f"Settlement PPN {period} sedang dihitung ulang pengguna lain — muat ulang",
                            code="TAX_SETTLEMENT_BUSY")
    try:
        rev = await _post_journal(
            entry_date=old["entry_date"], description=f"Pembalik settlement PPN {old.get('doc_no')} — {reason}",
            source_type=_SOURCE, source_id=f"{period}:rev:{old['id']}", user_id=user["id"],
            lines=[{"coa_id": ln["coa_id"], "dr_sen": read_cents(ln, "cr"), "cr_sen": read_cents(ln, "dr"),
                    "memo": f"Pembalik: {ln.get('memo') or ''}"} for ln in old.get("lines") or []])
        await db.journal_entries.update_one({"id": rev["id"]}, {"$set": {"is_reversal": True, "reversal_of": old["id"]}})
        await db.journal_entries.update_one({"id": old["id"]}, {"$set": {"reversal_je_id": rev["id"]}})
    except BaseException:
        if not tx_active():
            await db.journal_entries.update_one({"id": old["id"], "superseded_at": now}, {
                "$set": {"reversed": False, "reference_key": _reference_key(period)},
                "$unset": {"superseded_at": ""}})
        raise
    return rev


async def generate_tax_settlement_je(period: str, *, user: dict) -> Optional[dict]:
    """Settlement PPN periode (dipanggil saat close/kunci). Idempoten bila settlement yang ada masih sesuai mutasi PPN;
    basi (mis. posting setelah periode dibuka ulang) → dibalik + versi baru (L-44)."""
    from core.audit import log as audit_log
    from core.tx import run_in_transaction
    from services._journal._common import _post_journal
    db = get_db()
    reference_key = _reference_key(period)
    current = await _live_settlement(db, period)

    try:
        from services import tax_service
        config = await tax_service.get_tax_config()
        if not config.get("ppn", {}).get("enabled"):
            logger.info(f"PPN not enabled, skipping tax settlement for period {period}")
            return serialize(current) if current else None
    except Exception as e:
        logger.error(f"Failed to get tax config: {e}")
        return serialize(current) if current else None

    acc = await _resolve_vat_accounts()
    if not acc:
        logger.error(f"Tax settlement skipped for {period}: VAT GL mapping incomplete")
        return serialize(current) if current else None

    ppn_out = await _ppn_out_for_period(db, period)
    ppn_in = await _ppn_in_for_period(db, period)
    ppn_payable = ppn_out - ppn_in
    if current and not _is_stale(current, acc, ppn_out, ppn_in):
        logger.info(f"Tax settlement JE already exists for period {period}: {current.get('doc_no')}")
        return serialize(current)
    post_new = abs(ppn_payable) >= 100   # ≥ Rp 1
    if not current and not post_new:
        logger.info(f"PPN payable too small for period {period}: Rp {rp(ppn_payable):.2f}, skipping")
        return None
    version = await _next_version(db, period)

    async def _write() -> Optional[dict]:
        rev = None
        if current:
            rev = await _supersede(db, current, user=user, reason="mutasi PPN berubah setelah periode dibuka ulang")
        je = None
        if post_new:
            je = await _post_journal(entry_date=f"{period}-28", description=f"Tax Settlement PPN periode {period}"
                                     + (f" (versi {version})" if version > 1 else ""),
                                     source_type=_SOURCE, source_id=_source_id(period, version),
                                     lines=_settlement_lines(period, acc, ppn_out, ppn_in), user_id=user["id"])
            # reference_key: dicari layar tutup periode (GET /periods/{p}/tax-settlement)
            extra = {"reference_key": reference_key, "settlement_version": version}
            if current:
                extra["supersedes"] = current["id"]
            await db.journal_entries.update_one({"id": je["id"]}, {"$set": extra})
            je.update(extra)
        return {"je": je, "rev": rev}

    res = await run_in_transaction(_write)
    je = res["je"]
    if current:
        await audit_log(user_id=user["id"], entity_type="tax_settlement", entity_id=current["id"], action="resettle",
                        before={"doc_no": current.get("doc_no"), "settled": _settled_amounts(current, acc)},
                        after={"reversal": (res["rev"] or {}).get("doc_no"), "new": (je or {}).get("doc_no"),
                               "ppn_out": rp(ppn_out), "ppn_in": rp(ppn_in)},
                        reason=f"Settlement PPN {period} basi (mutasi PPN berubah) — dibalik & dihitung ulang")
    if je:
        logger.info(f"Tax settlement JE {je.get('doc_no')} created for {period}: "
                    f"Out=Rp{rp(ppn_out):.0f} In=Rp{rp(ppn_in):.0f} Payable=Rp{rp(ppn_payable):.0f}")
    return je


async def get_tax_settlement(period: str) -> Optional[dict]:
    """JE settlement PPN yang berlaku untuk periode (dicari layar tutup periode lewat `reference_key`), atau None —
    GET /api/finance/periods/{p}/tax-settlement (G8: dulu query di router)."""
    je = await get_db().journal_entries.find_one({"reference_key": _reference_key(period), "deleted_at": None})
    return serialize(je) if je else None


async def preview_tax_settlement(period: str) -> dict:
    """Preview tax settlement without creating JE. Settlement yang ada tapi basi (L-44) → `stale` + angka baru."""
    db = get_db()
    existing = await _live_settlement(db, period)

    try:
        from services import tax_service
        config = await tax_service.get_tax_config()
        ppn_config = config.get("ppn", {})
        ppn_enabled = ppn_config.get("enabled", False)
        ppn_rate = ppn_config.get("rate")
    except Exception:
        ppn_enabled = False
        ppn_rate = None

    acc = await _resolve_vat_accounts()
    if existing and not (ppn_enabled and acc):
        return {"already_exists": True, "doc_no": existing.get("doc_no"), "status": existing.get("status"),
                "stale": False, "will_create": False, "ppn_out": None, "ppn_in": None, "ppn_payable": None}
    if not ppn_enabled:
        return {"already_exists": False, "ppn_enabled": False, "ppn_out": 0, "ppn_in": 0,
                "ppn_payable": 0, "will_create": False, "reason": "PPN tidak aktif"}

    ppn_out = await _ppn_out_for_period(db, period)
    ppn_in = await _ppn_in_for_period(db, period)
    ppn_payable = ppn_out - ppn_in

    if existing:
        stale = _is_stale(existing, acc, ppn_out, ppn_in)
        s_out, s_in = _settled_amounts(existing, acc)
        return {
            "already_exists": True, "doc_no": existing.get("doc_no"), "status": existing.get("status"),
            "stale": stale, "ppn_enabled": True, "ppn_rate": ppn_rate, "coa_complete": True,
            "ppn_out": rp(ppn_out), "ppn_in": rp(ppn_in), "ppn_payable": rp(ppn_payable),
            "ppn_out_settled": s_out, "ppn_in_settled": s_in, "will_create": stale,
            "reason": (f"Settlement {existing.get('doc_no')} basi (mutasi PPN berubah setelah periode dibuka ulang) — "
                       "saat periode ditutup, settlement lama dibalik dan dihitung ulang" if stale
                       else f"Settlement {existing.get('doc_no')} sudah sesuai mutasi PPN periode ini"),
        }

    coa_complete = acc is not None
    will_create = abs(ppn_payable) >= 100 and coa_complete   # ≥ Rp 1

    return {
        "already_exists": False,
        "ppn_enabled": True,
        "ppn_out": rp(ppn_out),
        "ppn_in": rp(ppn_in),
        "ppn_payable": rp(ppn_payable),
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
    tol_c = to_cents(tolerance, rounding=HALF_UP)   # toleransi rupiah (setelan) → sen
    # hanya settlement yang berlaku (versi lama yang sudah dibalik & jurnal pembaliknya bukan settlement aktif — L-44)
    async for je in db.journal_entries.find({"source_type": _SOURCE, "deleted_at": None, "status": "posted",
                                             "reversed": {"$ne": True}, "is_reversal": {"$ne": True}},
                                            {"_id": 0, "id": 1, "doc_no": 1, "source_id": 1, "period": 1, "lines": 1}):
        period = je.get("period") or (je.get("source_id") or "")[:7]
        if not period:
            continue
        checked += 1
        settled_out, settled_in = _settled_sen(je, acc)
        cur_out, cur_in = await _ppn_out_for_period(db, period), await _ppn_in_for_period(db, period)
        if abs(cur_out - settled_out) > tol_c or abs(cur_in - settled_in) > tol_c:
            stale.append({"period": period, "settlement": je.get("doc_no") or je.get("id"),
                          "ppn_out_now": rp(cur_out), "ppn_out_settled": rp(settled_out),
                          "ppn_in_now": rp(cur_in), "ppn_in_settled": rp(settled_in)})
    return {"checked": checked, "stale": stale}
