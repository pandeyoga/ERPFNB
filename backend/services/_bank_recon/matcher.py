"""Bank recon match algorithm and candidate building."""
from __future__ import annotations

from datetime import datetime, timedelta
from typing import Optional

from core.db import get_db
from core.enums import PayCancelStatus
from core.money import HALF_UP, cents_to_float, read_cents, to_cents
from services._bank_recon._common import DEFAULT_DATE_TOL_DAYS, DEFAULT_AMOUNT_TOL


def match_score(
    stmt_row: dict, candidate: dict, *,
    date_tol_days: int = DEFAULT_DATE_TOL_DAYS,
    amount_tol: float = DEFAULT_AMOUNT_TOL,
) -> float:
    """Return 0..1 match score, or -1 if not a candidate. Nominal & toleransi (rupiah) dibandingkan dalam sen."""
    if not stmt_row.get("date") or not candidate.get("date"):
        return -1.0
    try:
        d_stmt = datetime.strptime(stmt_row["date"], "%Y-%m-%d").date()
        d_cand = datetime.strptime(candidate["date"], "%Y-%m-%d").date()
    except Exception:  # noqa: BLE001
        return -1.0
    dd = abs((d_stmt - d_cand).days)
    if dd > date_tol_days:
        return -1.0
    # FIN-15: direction must match (inflow vs outflow); compare signed amounts
    a_stmt = read_cents(stmt_row, "amount")
    a_cand = read_cents(candidate, "amount")
    if a_stmt and a_cand and (a_stmt > 0) != (a_cand > 0):
        return -1.0
    da = abs(a_stmt - a_cand)
    tol = to_cents(amount_tol, rounding=HALF_UP)
    if da > tol:
        return -1.0
    date_score = 1 - (dd / max(date_tol_days, 1)) * 0.4
    amount_score = 1 - (da / max(tol, 100)) * 0.3   # skor (rasio), bukan nominal
    ref_score = 0.0
    desc = (stmt_row.get("description") or "").lower()
    for token in (candidate.get("doc_no"), candidate.get("reference"), candidate.get("payee_name")):
        if token and str(token).lower() in desc:
            ref_score = 0.15
            break
    return max(0.0, min(1.0, date_score * 0.5 + amount_score * 0.5 + ref_score))


def pay_outflow_sen(p: dict) -> int:
    """Uang yang keluar dari bank untuk satu PAY, NETO dari PPh dipotong (negatif, sen)."""
    return -(read_cents(p, "amount") - read_cents(p, "wh_amount"))


def bank_net_sen(je: dict, gl_account_id: str) -> int:
    """Perubahan saldo akun bank `gl_account_id` oleh satu jurnal (masuk positif, sen)."""
    return sum(read_cents(ln, "dr") - read_cents(ln, "cr") for ln in je.get("lines") or [] if ln.get("coa_id") == gl_account_id)


def is_taken(cand: dict, used: set[str]) -> bool:
    """Kandidat sudah dipakai baris lain — untuk payment run juga bila salah satu PAY di dalamnya sudah dipakai."""
    return cand["target_id"] in used or any(m in used for m in cand.get("members") or ())


def take(cand: dict, used: set[str]) -> None:
    used.update([cand["target_id"], *(cand.get("members") or ())])


async def used_targets(rows: list[dict]) -> set[str]:
    """Id semua transaksi yang ditutup baris-baris cocok ini; payment run menutup dirinya dan setiap PAY di dalamnya."""
    from services._finance.payment_runs import pays_of_runs
    hit = [r for r in rows if r.get("matched") and r.get("match_target_id")]
    runs = await pays_of_runs([r["match_target_id"] for r in hit if r.get("match_target_type") == "payment_run"])
    return {r["match_target_id"] for r in hit} | {p for pays in runs.values() for p in pays}


async def _build_candidates(
    *, start_date: str, end_date: str,
    bank_account_id: Optional[str] = None,
    gl_account_id: Optional[str] = None,
) -> list[dict]:
    """Build match candidates from three sources:

    1. payment_requests  — status='paid', filtered by bank_account_id
    2. payment_runs      — run posted berisi ≥ 2 PAY sebagai satu transfer senilai total bersihnya (`members` = PAY-nya)
    3. journal_entries   — posted entries where a line hits the bank GL account
                           (identified by gl_account_id from bank_accounts.gl_account_id)
    """
    db = get_db()
    d_from = (datetime.strptime(start_date, "%Y-%m-%d") - timedelta(days=7)).strftime("%Y-%m-%d")
    d_to = (datetime.strptime(end_date, "%Y-%m-%d") + timedelta(days=7)).strftime("%Y-%m-%d")

    # ── 1. Payment Requests ────────────────────────────────────────────────
    # M-467: Payment yang dibatalkan setelah dibayar tetap ditawarkan: uangnya memang pernah keluar (kembalinya = jurnal
    # pembalik di bagian 3). Ditaruh paling akhir, jadi pada nilai & tanggal yang sama Payment yang berlaku didahulukan
    q: dict = {"deleted_at": None, "payment_date": {"$gte": d_from, "$lte": d_to}, "$or": [
        {"status": "paid"}, {"status": "cancelled", "cancellation_status": PayCancelStatus.APPROVED}]}
    if bank_account_id:
        q["bank_account_id"] = bank_account_id
    vendors: dict = {}
    async for v in db.vendors.find({}):
        vendors[v["id"]] = v
    cands: list[dict] = []
    cancelled: list[dict] = []
    pays: dict[str, dict] = {}
    pay_je_ids: set[str] = set()
    async for p in db.payment_requests.find(q).sort("payment_date", 1):
        if p.get("journal_entry_id"):
            pay_je_ids.add(p["journal_entry_id"])
        payee_name = None
        if p.get("payee_type") == "vendor" and p.get("payee_id"):
            payee_name = vendors.get(p["payee_id"], {}).get("name")
        elif p.get("payee_text"):
            payee_name = p["payee_text"]
        pays[p["id"]] = {
            "target_type": "payment_request", "target_id": p["id"],
            "doc_no": p.get("doc_no"), "reference": p.get("payment_ref"),
            # outflow, NET of withholding (bank only moves amount − wh_amount)
            "date": p.get("payment_date"),
            "amount": cents_to_float(pay_outflow_sen(p)),
            "payee_name": payee_name, "description": p.get("description"),
            "reconciled": bool(p.get("reconciled_at")),
        }
        if p["status"] == "paid":
            cands.append(pays[p["id"]])
        else:
            cancelled.append({**pays[p["id"]], "description": f"Dibatalkan sesudah dibayar. {p.get('description') or ''}".strip()})

    # ── 2. Payment run yang dibayar bank dengan satu transfer ──────────────
    from services._finance.payment_runs import bank_transfers
    for run in await bank_transfers(bank_account_id=bank_account_id, date_from=d_from, date_to=d_to):
        members = list(dict.fromkeys(run["pay_ids"]))
        if len(members) < 2 or not all(m in pays for m in members):
            continue
        cands.append({
            "target_type": "payment_run", "target_id": run["id"], "members": members,
            "doc_no": run.get("doc_no"), "reference": run.get("doc_no"), "date": run.get("payment_date"),
            "amount": cents_to_float(-read_cents(run, "net_amount")), "payee_name": None,
            "description": f"{len(members)} pembayaran dalam satu transfer: "
                           + ", ".join(str(pays[m]["doc_no"]) for m in members[:6]) + (", …" if len(members) > 6 else ""),
            "reconciled": any(pays[m]["reconciled"] for m in members),
        })

    # ── 3. Journal Entries (bank GL lines) ─────────────────────────────────
    if gl_account_id:
        je_q: dict = {
            "deleted_at": None,
            "status": "posted",
            "entry_date": {"$gte": d_from, "$lte": d_to},
            "lines.coa_id": gl_account_id,
        }
        seen_je_ids: set[str] = set()
        async for je in db.journal_entries.find(je_q).sort("entry_date", 1):
            je_id = je["id"]
            if je_id in seen_je_ids or je_id in pay_je_ids:  # FIN-15: PAY and its JE are one event
                continue
            seen_je_ids.add(je_id)
            net_amount = bank_net_sen(je, gl_account_id)
            if net_amount == 0:
                continue  # zero-net lines don't affect the bank balance
            cands.append({
                "target_type": "journal_entry", "target_id": je_id,
                "doc_no": je.get("doc_no"), "reference": je.get("doc_no"),
                "date": je.get("entry_date"),
                "amount": cents_to_float(net_amount),  # positive=inflow, negative=outflow
                "payee_name": None,
                "description": je.get("description"),
                "reconciled": bool(je.get("reconciled_at")),
            })

    return cands + cancelled
