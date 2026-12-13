"""Invarian data keuangan — rekonsiliasi otomatis buku pembantu vs buku besar (audit data 2026-12-12: P1-9 / L-25,
L-44, KP-15; kueri produksi pembanding E-35, E-37, E-02, KTR-JE-SEIMBANG di scripts/audit_impact.py).

Masalah yang ditutup: selisih subledger vs GL (piutang, hutang, persediaan, aset) dan jurnal tak seimbang hanya terlihat
bila seseorang kebetulan membandingkan laporan; tidak ada kontrol berkala dan tidak ada penerima alarm. Job harian
`data_invariants` (dan tombol "Jalankan sekarang" → POST /api/finance/invariants/run) menjalankan semua cek di bawah,
menyimpan hasilnya di koleksi `invariant_runs`, lalu mengirim alarm ke pemilik (Finance Lead → peran FINANCE_MANAGER,
KP-15; `services/ops_alerts.py`). Status terakhir tampil di checklist tutup buku & Admin › Monitoring, dan membuat
`/api/health` berstatus `degraded`.

Setiap angka dibaca lewat fungsi modul pemiliknya (satu angka, satu fungsi):
- `tb_balanced`      — Trial Balance kumulatif Dr = Cr (`finance_service.trial_balance`);
- `je_balanced`      — tiap jurnal posted seimbang & ≥ 2 baris (`_finance.balances.unbalanced_journals`, KTR-JE-SEIMBANG);
- `ar_control`       — Σ outstanding invoice AR = saldo akun kontrol `ar_receivable` (`_ar.aging.ar_subledger_balance`, E-35);
- `ap_control`       — Σ balance ap_ledgers = saldo kredit akun `accounts_payable` (`_finance.ap.ap_subledger_balance`, E-37);
- `inventory_control`— nilai buku persediaan (Σ `total_cost_sen` seluruh mutasi aktif, `_inventory.valuation.total_value_sen`)
                       = saldo akun `inventory` (semua toko), dalam sen, toleransi 0 (P3/F4, ADR-0012);
- `fixed_asset_dep`  — register penyusutan = Σ jurnal `fixed_asset_dep`, tanpa entri tak berjurnal (E-02 / R4-17);
- `vat_settlement`   — settlement PPN tidak basi (`_period.tax_settlement.settlement_drift`, L-44 / E-34).
- `money_mirror`     — P3/F1 (ADR-0012): `<field>_sen` = cermin rupiah, semua dokumen bertanda, JE seimbang dalam sen
                       (toleransi 0) di koleksi `services/_money/spec.MONEY_SPEC` (`_money.migrate.mirror_report`).
Status per cek: ok | fail | skip (prasyarat tidak ada, mis. pemetaan akun kosong) | error (cek gagal dihitung).
Toleransi selisih: env `INVARIANT_TOLERANCE` (Rp, bawaan 1). `inventory_control` tanpa toleransi (dulu
`INVARIANT_INVENTORY_TOLERANCE` Rp 1.000 untuk pembulatan float per item; sejak nilai stok & jurnal persediaan sama-sama
integer sen, selisih 1 sen pun berarti ada jurnal persediaan tanpa mutasi stok atau sebaliknya).
"""
from __future__ import annotations

import logging
import os
import time
import uuid
from datetime import datetime, timezone
from typing import Any, Awaitable, Callable, Optional

from core.db import get_db, serialize
from core.money import HALF_UP, cents_to_float, to_cents

logger = logging.getLogger("aurora.data_invariants")

COLLECTION = "invariant_runs"
CLOSE_LINK = "/finance/period-closing"


def _tol(env: str, default: float) -> float:
    try:
        return float(os.environ.get(env) or default)
    except ValueError:
        return default


def _rp(v: float) -> str:
    return "Rp " + f"{v:,.0f}".replace(",", ".")


async def _mapped_ids(logical: str) -> list[str]:
    """Semua coa_id yang dipetakan ke kunci `logical` (nilai tunggal, peta per toko, atau kunci `logical.<toko>`),
    sama dengan `Ctx.gl_net` audit_impact. Pemetaan belum ada → [] (cek di-skip)."""
    from core.exceptions import AuroraException
    from services import gl_mapping
    try:
        m = await gl_mapping.get_mapping()
    except AuroraException:
        return []
    ids: set[str] = set()
    for k, v in (m or {}).items():
        if k == logical or str(k).startswith(logical + "."):
            if isinstance(v, str) and v:
                ids.add(v)
            elif isinstance(v, dict):
                ids.update(x for x in v.values() if isinstance(x, str) and x)
    return sorted(ids)


def _result(status: str, detail: str, **values: Any) -> dict:
    return {"status": status, "detail": detail, "values": values}


# ── cek ──────────────────────────────────────────────────────────────────────────────────────────────────────────
async def _check_tb() -> dict:
    from core.clock import period_now
    from services import finance_service
    tb = await finance_service.trial_balance(period=period_now())
    t = tb.get("totals") or {}
    diff_c = (to_cents(t.get("cumulative_dr") or 0, rounding=HALF_UP)
              - to_cents(t.get("cumulative_cr") or 0, rounding=HALF_UP))   # selisih dalam sen (ADR-0012)
    diff = cents_to_float(diff_c)
    if t.get("is_balanced_cumul", diff_c == 0):
        return _result("ok", "Trial Balance kumulatif seimbang (Dr = Cr)", diff=diff)
    return _result("fail", f"Trial Balance kumulatif tidak seimbang: selisih Dr − Cr {_rp(diff)}", diff=diff,
                   dr=t.get("cumulative_dr"), cr=t.get("cumulative_cr"))


async def _check_je() -> dict:
    from services._finance.balances import unbalanced_journals
    r = await unbalanced_journals()
    if not r["unbalanced"]:
        return _result("ok", f"{r['journals']} jurnal posted seimbang", **r)
    return _result("fail", f"{r['unbalanced']} jurnal tidak seimbang / < 2 baris (total selisih {_rp(r['diff_total'])}); "
                           f"contoh: {', '.join(map(str, r['examples']))}", **r)


async def _check_ar() -> dict:
    from services._ar.aging import ar_subledger_balance
    from services._finance.balances import gl_net
    ids = await _mapped_ids("ar_receivable")
    if not ids:
        return _result("skip", "Pemetaan akun 'ar_receivable' belum diisi")
    sub, gl = await ar_subledger_balance(), await gl_net(ids)
    # P3/F2 (ADR-0012): buku pembantu & jurnal AR dalam integer sen → harus sama PERSIS (dulu toleransi Rp 1)
    diff_sen = to_cents(gl, rounding=HALF_UP) - sub["balance_sen"]
    diff = cents_to_float(diff_sen)
    status = "ok" if diff_sen == 0 else "fail"
    return _result(status, f"GL piutang {_rp(gl)} vs Σ outstanding invoice {_rp(sub['balance'])} (selisih {_rp(diff)})",
                   gl=gl, subledger=sub["balance"], diff=diff, documents=sub["documents"], accounts=len(ids))


async def _check_ap() -> dict:
    from services._finance.ap import ap_subledger_balance
    from services._finance.balances import gl_net
    ids = await _mapped_ids("accounts_payable")
    if not ids:
        return _result("skip", "Pemetaan akun 'accounts_payable' belum diisi")
    sub, gl_dr_cr = await ap_subledger_balance(), await gl_net(ids)
    gl = round(-gl_dr_cr, 2)                     # hutang bersaldo kredit
    diff_sen = to_cents(gl, rounding=HALF_UP) - sub["balance_sen"]   # P3/F2: persis (dulu toleransi Rp 1)
    diff = cents_to_float(diff_sen)
    status = "ok" if diff_sen == 0 and not sub["negative"] else "fail"
    extra = f"; {sub['negative']} ledger bersaldo negatif" if sub["negative"] else ""
    return _result(status, f"GL hutang {_rp(gl)} vs Σ saldo AP ledger {_rp(sub['balance'])} (selisih {_rp(diff)}){extra}",
                   gl=gl, subledger=sub["balance"], diff=diff, documents=sub["documents"], negative=sub["negative"],
                   accounts=len(ids))


def _rp_sen(cents: int) -> str:
    from core.money import from_cents
    return "Rp " + f"{from_cents(cents):,.2f}".replace(",", "_").replace(".", ",").replace("_", ".")


async def _check_inventory() -> dict:
    from core.money import HALF_UP, cents_to_float, to_cents
    from services._finance.balances import gl_net
    from services._inventory.valuation import total_value_sen
    ids = await _mapped_ids("inventory")
    if not ids:
        return _result("skip", "Pemetaan akun 'inventory' belum diisi")
    stock = await total_value_sen()
    gl = to_cents(await gl_net(ids), rounding=HALF_UP)
    diff = gl - stock
    return _result("ok" if diff == 0 else "fail",
                   f"GL persediaan {_rp_sen(gl)} vs nilai stok {_rp_sen(stock)} (selisih {_rp_sen(diff)})",
                   gl=cents_to_float(gl), subledger=cents_to_float(stock), diff=cents_to_float(diff), accounts=len(ids))


async def _check_fixed_asset() -> dict:
    from services._finance.balances import journal_total_by_source
    from services.fixed_asset_service import depreciation_register_summary
    reg = await depreciation_register_summary()
    je = await journal_total_by_source(reg["source_type"])
    diff_c = to_cents(je["amount"], rounding=HALF_UP) - to_cents(reg["amount_with_je"], rounding=HALF_UP)   # sen
    diff = cents_to_float(diff_c)
    ok = abs(diff_c) <= to_cents(_tol("INVARIANT_TOLERANCE", 1.0), rounding=HALF_UP) and not reg["entries_without_je"]
    detail = (f"Register penyusutan {_rp(reg['amount_with_je'])} vs jurnal {reg['source_type']} {_rp(je['amount'])} "
              f"(selisih {_rp(diff)})")
    if reg["entries_without_je"]:
        detail += f"; {reg['entries_without_je']} entri penyusutan tanpa jurnal ({_rp(reg['amount_without_je'])})"
    return _result("ok" if ok else "fail", detail, gl=je["amount"], subledger=reg["amount_with_je"], diff=diff,
                   journals=je["journals"], entries_without_je=reg["entries_without_je"],
                   amount_without_je=reg["amount_without_je"])


async def _check_vat_settlement() -> dict:
    from services._period.tax_settlement import settlement_drift
    r = await settlement_drift(tolerance=_tol("INVARIANT_TOLERANCE", 1.0))
    if r.get("note"):
        return _result("skip", r["note"])
    if not r["stale"]:
        return _result("ok", f"{r['checked']} settlement PPN sesuai mutasi periodenya", checked=r["checked"])
    periods = ", ".join(s["period"] for s in r["stale"][:6])
    return _result("fail", f"{len(r['stale'])} settlement PPN basi (mutasi PPN berubah setelah settlement): {periods}",
                   checked=r["checked"], stale=r["stale"][:20])


async def _check_money_mirror() -> dict:
    from services._money.migrate import mirror_report
    r = await mirror_report()
    bad = {c: v for c, v in r.items() if v}
    if not bad:
        return _result("ok", f"Nilai sen = cermin rupiah di {len(r)} koleksi", collections=sorted(r))
    detail = "; ".join(f"{c}: " + ", ".join(f"{k} {v[k]}" for k in ("unmarked", "mismatch", "unbalanced") if v.get(k))
                       + f" (contoh {', '.join(map(str, v['ids']))})" for c, v in bad.items())
    return _result("fail", f"Nilai sen ≠ cermin rupiah — {detail}. Sejak ADR-0015 aplikasi membaca *_sen (cermin hanya "
                           "salinan; penulis aplikasi dijaga MONEY_MIRROR_GUARD) → selisih berarti ada penulis di luar "
                           "aplikasi atau kode lama tanpa *_sen (rollback). Perbaiki: setelah rollback → boot dengan env "
                           "MONEY_SEN_REPAIR=1 atau `python -m services._money.migrate --repair` saat backend berhenti "
                           "(*_sen dihitung ulang DARI cermin); cermin diubah di luar aplikasi → kembalikan cermin = "
                           "*_sen/100 (jangan repair)", **bad)


CHECKS: list[tuple[str, str, Callable[[], Awaitable[dict]], str]] = [
    ("tb_balanced", "Trial Balance seimbang", _check_tb, "/finance/reports?tab=trial-balance"),
    ("je_balanced", "Setiap jurnal seimbang", _check_je, "/finance/journals"),
    ("ar_control", "Piutang (AR) = akun kontrol GL", _check_ar, "/finance/ar"),
    ("ap_control", "Hutang (AP) = akun kontrol GL", _check_ap, "/finance/ap"),
    ("inventory_control", "Nilai persediaan = akun persediaan GL", _check_inventory, "/inventory/balance"),
    ("fixed_asset_dep", "Register penyusutan = jurnal penyusutan", _check_fixed_asset, "/finance/assets"),
    ("vat_settlement", "Settlement PPN sesuai mutasi", _check_vat_settlement, CLOSE_LINK),
    ("money_mirror", "Nilai sen = cermin rupiah", _check_money_mirror, "/finance/journals"),
]


async def _run_one(cid: str, label: str, fn, link: str) -> dict:
    t0 = time.monotonic()
    try:
        r = await fn()
    except Exception as e:  # noqa: BLE001 — satu cek gagal dihitung tidak menghentikan cek lain
        logger.exception("invarian %s gagal dihitung", cid)
        r = _result("error", f"Cek gagal dihitung: {type(e).__name__}")
    return {"id": cid, "label": label, "fix_link": link, "ms": int((time.monotonic() - t0) * 1000), **r}


def _overall(checks: list[dict]) -> str:
    sts = {c["status"] for c in checks}
    return "fail" if "fail" in sts else ("error" if "error" in sts else "ok")


async def run_invariants(*, trigger: str = "schedule", user: Optional[dict] = None, alert: bool = True) -> dict:
    """Jalankan semua cek, simpan hasilnya di `invariant_runs`, alarm pemilik bila ada yang gagal.

    Alarm: run terjadwal yang tidak `ok` selalu mengirim alarm (pengingat harian); run manual hanya bila himpunan cek
    yang gagal berbeda dari run sebelumnya (klik berulang tidak membanjiri notifikasi)."""
    db = get_db()
    prev = await latest()
    t0 = time.monotonic()
    checks = [await _run_one(*c) for c in CHECKS]
    failed = [c["id"] for c in checks if c["status"] in ("fail", "error")]
    doc = {"id": str(uuid.uuid4()), "ran_at": datetime.now(timezone.utc).isoformat(), "trigger": trigger,
           "by": (user or {}).get("id"), "status": _overall(checks), "checks": checks, "failed": failed,
           "duration_ms": int((time.monotonic() - t0) * 1000), "alerted": 0}
    changed = sorted(failed) != sorted((prev or {}).get("failed") or [])
    if alert and failed and (trigger == "schedule" or changed):
        from services import ops_alerts
        names = "; ".join(f"{c['label']}: {c['detail']}" for c in checks if c["id"] in failed)
        doc["alerted"] = await ops_alerts.alert(
            f"Kontrol data keuangan: {len(failed)} cek gagal", names[:900], link=CLOSE_LINK,
            source_type="invariant_run", source_id=doc["id"], audience="finance")
    await db[COLLECTION].insert_one(doc)
    doc.pop("_id", None)
    return doc


async def latest() -> Optional[dict]:
    """Run terakhir (atau None bila belum pernah dijalankan)."""
    doc = await get_db()[COLLECTION].find_one({}, {"_id": 0}, sort=[("ran_at", -1)])
    return serialize(doc) if doc else None


async def list_runs(*, limit: int = 30) -> list[dict]:
    limit = max(1, min(int(limit or 30), 200))
    cur = get_db()[COLLECTION].find({}, {"_id": 0, "checks.values": 0}).sort("ran_at", -1).limit(limit)
    return [serialize(d) async for d in cur]


async def latest_summary() -> dict:
    """Ringkasan untuk checklist tutup buku, Monitoring & /api/health (tanpa nilai rinci)."""
    run = await latest()
    if not run:
        return {"status": "never", "ran_at": None, "failed": [], "failed_labels": []}
    labels = {c["id"]: c["label"] for c in run.get("checks") or []}
    return {"status": run.get("status"), "ran_at": run.get("ran_at"), "failed": run.get("failed") or [],
            "failed_labels": [labels.get(f, f) for f in run.get("failed") or []], "id": run.get("id")}
