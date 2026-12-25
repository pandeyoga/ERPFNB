"""Bank recon session CRUD (upload, auto_match, manual_match, commit).

Konkurensi (audit data 2026-12-12, P1-7 / L-43 / A1-12):
- `rows` ditulis ulang utuh dari salinan yang dibaca → setiap tulis memakai optimistic lock `rev` (`save_rows`): aksi
  paralel (auto-match ∥ cocok manual ∥ aturan) tidak lagi saling menimpa diam-diam; yang kalah 409
  `RECON_SESSION_CHANGED`.
- commit/batal commit = klaim status atomik (`core/claims.claimed`); target (Payment/JE) ditandai terekonsiliasi dengan
  syarat `reconciled_at` kosong atau milik sesi ini → satu Payment/JE tidak bisa menutup dua mutasi (409
  `RECON_TARGET_USED`), juga lintas sesi.
- P2-5 / L-43: BARIS mutasi fisik yang sama (rekening koran tumpang tindih diunggah dua kali) hanya bisa direkonsiliasi
  di satu sesi — klaim `row_key` unik di transaksi commit (`row_keys.py`, 409 `RECON_ROW_USED`); jurnal milik Payment
  bukan target tersendiri (Payment & jurnalnya satu kejadian, FIN-15) → tidak bisa menutup dua mutasi lewat dua pintu.
- Payment run yang ditransfer bank sekaligus = target `payment_run`: commit menandai SEMUA PAY di dalamnya, dan run maupun
  PAY satuannya tidak bisa menutup mutasi lain lagi.
"""
from __future__ import annotations

import uuid
from typing import Optional

from core.audit import log as audit_log
from core.claims import claimed
from core.clock import date_label
from core.db import get_db, serialize
from core.enums import PayCancelStatus, PayStatus
from core.exceptions import ConflictError, NotFoundError, ValidationError
from core.money import HALF_UP, cents_to_float, dual, from_cents, read_cents, to_cents
from core.tx import run_in_transaction, tx_active
from services._bank_recon._common import DEFAULT_DATE_TOL_DAYS, DEFAULT_AMOUNT_TOL, _now
from services._bank_recon.parser import parse_statement_csv
from services._bank_recon.matcher import (_build_candidates, bank_net_sen, is_taken, match_score, pay_outflow_sen, take,
                                          used_targets)
from services._bank_recon.row_keys import assign_row_keys, claim_rows, claims_elsewhere, release_rows, used_message
from services._finance import payment_runs
from services._money.spec import mark as money_mark
from utils.rupiah import rp


async def list_sessions() -> list[dict]:
    db = get_db()
    items = await db.bank_recon_sessions.find({"deleted_at": None}).sort("created_at", -1).to_list(200)
    return [serialize(d) for d in items]


async def get_session(session_id: str) -> dict:
    db = get_db()
    s = await db.bank_recon_sessions.find_one({"id": session_id, "deleted_at": None})
    if not s:
        raise NotFoundError("Bank recon session tidak ditemukan")
    return serialize(s)


async def sessions_overlapping(start: str, end: str) -> list[dict]:
    """Sesi (status, baris, alasan sisa) yang rentang mutasinya bersinggungan dengan `[start, end]` — checklist tutup
    buku; pakai `is_settled` / `unexplained_rows`, bukan `status` saja."""
    return await get_db().bank_recon_sessions.find(
        {"deleted_at": None, "start_date": {"$lte": end}, "end_date": {"$gte": start}},
        {"_id": 0, "status": 1, "rows": 1, "leftover_reason": 1}).to_list(200)


def unexplained_rows(session: dict) -> list[dict]:
    """Mutasi yang belum cocok dan tidak punya alasan sendiri (exception + catatan) — UAT M-486."""
    return [r for r in session.get("rows") or [] if not r.get("matched")
            and not (r.get("exception") and str(r.get("exception_note") or "").strip())]


def is_settled(session: dict) -> bool:
    """Sesi benar-benar selesai: sudah di-commit dan tiap sisanya beralasan (per baris atau alasan umum). Sesi lama yang
    di-commit dengan sisa tanpa alasan belum dianggap selesai — batalkan lalu commit ulang dengan alasan."""
    return session.get("status") == "committed" and bool(session.get("leftover_reason") or not unexplained_rows(session))


async def open_session_with_payment(pay: dict) -> Optional[str]:
    """Rentang tanggal sesi yang belum di-commit dan sudah memasangkan Payment ini (langsung atau lewat payment run-nya)."""
    ids = [i for i in (pay["id"], pay.get("payment_run_id")) if i]
    s = await get_db().bank_recon_sessions.find_one(
        {"deleted_at": None, "status": {"$ne": "committed"},
         "rows": {"$elemMatch": {"matched": True, "match_target_id": {"$in": ids}}}}, {"_id": 0, "start_date": 1, "end_date": 1})
    return f"{date_label(s.get('start_date'))} sampai {date_label(s.get('end_date'))}" if s else None


TARGET_TYPES = ("payment_request", "payment_run", "journal_entry")
_LEFTOVER = ("leftover_reason", "leftover_by")
_CHANGED = "Sesi rekonsiliasi berubah (diproses pengguna lain) atau sudah di-commit — muat ulang halaman"


def _closing_balance(rows: list[dict]) -> Optional[tuple[str, int]]:
    """(tanggal, saldo sen) sesudah mutasi paling akhir di rekening koran; None bila berkasnya tidak memuat kolom saldo.
    Urutan baris satu tanggal dibaca dari kecocokan saldo berjalan: ada bank yang menulis mutasi terbaru di atas."""
    known = []
    for r in rows:
        try:
            known.append((str(r["date"])[:10], to_cents(r["balance"], rounding=HALF_UP), to_cents(r["amount"], rounding=HALF_UP)))
        except (KeyError, TypeError, ValueError):      # tanpa saldo / tidak terbaca (MoneyError ⊂ ValueError)
            continue
    if not known:
        return None
    pairs = list(zip(known, known[1:]))
    newest_first = known[0][0] > known[-1][0] or (known[0][0] == known[-1][0] and
                                                  sum(a[1] == b[1] + a[2] for a, b in pairs) >
                                                  sum(b[1] == a[1] + b[2] for a, b in pairs))
    last = max(d for d, _, _ in known)
    same_day = [(d, bal) for d, bal, _ in known if d == last]
    return same_day[0] if newest_first else same_day[-1]


async def latest_statement_balances(bank_account_ids: list[str]) -> dict[str, dict]:
    """{rekening: `{"balance_sen", "date", "session_id"}`} = saldo akhir mutasi bank terakhir yang diunggah (M-005)."""
    out: dict[str, dict] = {}
    async for s in get_db().bank_recon_sessions.find(
            {"bank_account_id": {"$in": list(set(bank_account_ids))}, "deleted_at": None, "rows.balance": {"$ne": None}},
            {"_id": 0, "id": 1, "bank_account_id": 1, "rows.date": 1, "rows.balance": 1, "rows.amount": 1}
    ).sort([("end_date", -1), ("created_at", -1)]):
        if s["bank_account_id"] not in out and (closing := _closing_balance(s.get("rows") or [])):
            out[s["bank_account_id"]] = {"date": closing[0], "balance_sen": closing[1], "session_id": s["id"]}
    return out


async def save_rows(session: dict) -> None:
    """Tulis `rows` (+ `matched_count`) hanya bila sesi masih `pending` dan belum diubah sejak dibaca (`rev` sama).

    L-43 / A1-12: dulu `update_one({"id"}, {"$set": {"rows": ...}})` — dua aksi paralel saling menimpa (pasangan manual
    hilang, baris aturan tanpa jurnal). Kalah balapan → 409 `RECON_SESSION_CHANGED`, tidak ada yang berubah."""
    matched = sum(1 for r in session["rows"] if r.get("matched"))
    res = await get_db().bank_recon_sessions.update_one(
        {"id": session["id"], "status": "pending", "deleted_at": None, "rev": session.get("rev")},
        {"$set": {"rows": session["rows"], "matched_count": matched, "updated_at": _now()},
         "$inc": {"rev": 1}})
    if not res.modified_count:
        raise ConflictError(_CHANGED, code="RECON_SESSION_CHANGED")


def _target_coll(target_type: str) -> str:
    """Koleksi yang ditandai terekonsiliasi (payment run: PAY di dalamnya)."""
    return "journal_entries" if target_type == "journal_entry" else "payment_requests"


def _live_target_filter(target_type: str) -> dict:
    """Target yang sah untuk dicocokkan: belum dihapus; JE juga harus terposting dan belum dibalik (A1-12)."""
    if target_type == "journal_entry":
        return {"deleted_at": None, "status": "posted", "reversed": {"$ne": True}}
    if target_type == "payment_request":       # M-467: batal sesudah dibayar = uangnya pernah keluar; batal sebelum dibayar tidak
        return {"deleted_at": None, "$nor": [{"status": PayStatus.CANCELLING},
                                             {"status": PayStatus.CANCELLED, "cancellation_status": {"$ne": PayCancelStatus.APPROVED}}]}
    return {"deleted_at": None}


async def _target(target_type: str, target_id: str) -> tuple[dict, list[dict]]:
    """(dokumen target, dokumen yang ditandai terekonsiliasi) — payment run menandai PAY di dalamnya."""
    if target_type == "payment_run":
        doc = await payment_runs.posted_run(target_id)
        marked = await get_db().payment_requests.find(
            {"id": {"$in": list(doc["pay_ids"])}, "deleted_at": None}).to_list(None) if doc else []
    else:
        doc = await get_db()[_target_coll(target_type)].find_one({"id": target_id, **_live_target_filter(target_type)})
        marked = [doc]
    if not doc or not marked:
        raise NotFoundError("Target tidak ditemukan (atau sudah dibatalkan/dihapus)")
    return doc, marked


def _check_amount(row: dict, target_type: str, tdoc: dict, session: dict, reason: Optional[str]) -> Optional[dict]:
    """Nominal mutasi vs transaksi yang dipilih pengguna. Beda lebih dari toleransi sesi → ditolak dengan kedua nominalnya,
    kecuali pengguna mengonfirmasi dengan alasan → {difference, reason} untuk riwayat."""
    gl = session.get("gl_account_id")
    if target_type == "payment_run":
        got = -read_cents(tdoc, "net_amount")
    elif target_type == "payment_request":
        got = pay_outflow_sen(tdoc)
    elif gl:
        got = bank_net_sen(tdoc, gl)
    else:
        return None      # rekening lama tanpa akun GL: nominal jurnal di bank ini tidak diketahui
    want = read_cents(row, "amount")
    diff = abs(want - got)
    if diff <= to_cents(session.get("amount_tol", DEFAULT_AMOUNT_TOL), rounding=HALF_UP):
        return None

    if not reason:
        opposite = got and (want < 0) != (got < 0)

        def text(sen: int) -> str:
            return rp(from_cents(abs(sen)), 2 if sen % 100 else 0) + (f" {'masuk' if sen > 0 else 'keluar'}" if opposite else "")
        raise ValidationError(f"Nominal berbeda: mutasi bank {text(want)}, {tdoc.get('doc_no') or 'transaksi'} {text(got)}, selisih "
                              f"{rp(from_cents(diff), 2 if diff % 100 else 0)}. Pilih transaksi lain, atau isi alasan bila selisih "
                              "ini memang benar", field="difference_reason", code="RECON_AMOUNT_DIFFERS")
    return {"difference": cents_to_float(diff), "reason": reason}


def parse_statement_any(content: bytes, filename: str) -> list[dict]:
    """Mutasi bank format apa pun (CSV/XLSX/XLS/HTML; KlikBCA, Mandiri, BRI, BNI, …) lewat mesin Impor Cerdas.
    Fallback ke parser CSV lama bila kolom wajib tidak ditemukan."""
    from services.smart_import import engine
    from services.smart_import import mapping as mp
    try:
        prof = engine.profile(content, filename, target="bank")
        if mp.missing_required("bank", prof["mapping"]):
            raise ValidationError("kolom wajib tidak ditemukan")
        rows = engine.extract(prof)["rows"]
    except ValidationError:
        if not filename.lower().endswith((".csv", ".txt")):
            raise
        return parse_statement_csv(content)
    return [{"id": str(uuid.uuid4()), "date": r["date"], "description": r["description"], "amount": r["amount"],
             "reference": r.get("reference"), "balance": r.get("balance"),
             "matched": False, "match_type": None, "match_target_type": None, "match_target_id": None,
             "match_target_doc_no": None, "match_confidence": None, "match_reason": None} for r in rows]


async def create_session_from_rows(
    *, bank_account_id: str, filename: str, rows: list[dict], user: dict,
    date_tol_days: int = DEFAULT_DATE_TOL_DAYS, amount_tol: float = DEFAULT_AMOUNT_TOL,
) -> dict:
    """Buat sesi rekonsiliasi dari baris mutasi yang sudah diparse (unggah langsung / Impor Cerdas), lalu auto-match."""
    db = get_db()
    ba = await db.bank_accounts.find_one({"id": bank_account_id, "deleted_at": None})
    if not ba:
        raise ValidationError("bank_account_id tidak valid")
    if not rows:
        raise ValidationError("Tidak ada baris valid terdeteksi dari file.")
    assign_row_keys(bank_account_id, rows)   # L-43: sidik baris fisik (deteksi rekening koran tumpang tindih)
    dates = sorted(r["date"] for r in rows)
    start_d, end_d = dates[0], dates[-1]
    cents = [to_cents(r["amount"], rounding=HALF_UP) for r in rows]     # ADR-0012 F3: total mutasi dalam sen
    total_in = sum(c for c in cents if c > 0)
    total_out = sum(-c for c in cents if c < 0)
    session = {
        "id": str(uuid.uuid4()), "bank_account_id": bank_account_id,
        "bank_account_name": f"{ba.get('bank', '')} {ba.get('account_number', '')} — {ba.get('name', '')}",
        "gl_account_id": ba.get("gl_account_id"),
        "filename": filename, "status": "pending",
        "start_date": start_d, "end_date": end_d,
        "total_rows": len(rows), **dual("total_inflow", total_in), **dual("total_outflow", total_out),
        "date_tol_days": int(date_tol_days), **dual("amount_tol", to_cents(amount_tol, rounding=HALF_UP)),
        "rows": rows, "created_at": _now(), "updated_at": _now(), "deleted_at": None,
        "created_by": user["id"], **money_mark("bank_recon_sessions"),
    }
    await db.bank_recon_sessions.insert_one(session)
    await audit_log(user_id=user["id"], entity_type="bank_recon_session",
                    entity_id=session["id"], action="create", after={"filename": filename, "rows": len(rows)})
    await auto_match(session["id"], user=user)
    return await get_session(session["id"])


async def upload_statement(
    *, bank_account_id: str, filename: str, content: bytes, user: dict,
    date_tol_days: int = DEFAULT_DATE_TOL_DAYS, amount_tol: float = DEFAULT_AMOUNT_TOL,
) -> dict:
    """Parse file (format bank apa pun), buat sesi, auto-match."""
    if not await get_db().bank_accounts.find_one({"id": bank_account_id, "deleted_at": None}):
        raise ValidationError("bank_account_id tidak valid")
    rows = parse_statement_any(content, filename)
    return await create_session_from_rows(bank_account_id=bank_account_id, filename=filename, rows=rows, user=user,
                                          date_tol_days=date_tol_days, amount_tol=amount_tol)


async def auto_match(session_id: str, *, user: dict) -> dict:
    session = await get_session(session_id)
    if session["status"] == "committed":
        raise ConflictError("Session sudah committed, tidak bisa re-match")
    bank_id = session["bank_account_id"]
    cands = await _build_candidates(
        start_date=session["start_date"],
        end_date=session["end_date"],
        bank_account_id=bank_id,
        gl_account_id=session.get("gl_account_id"),
    )
    cands = [c for c in cands if not c["reconciled"]]
    elsewhere = await claims_elsewhere(session)   # L-43: baris yang sudah direkonsiliasi di sesi lain tidak dicocokkan
    matched = 0
    # Pasangan manual & hasil aturan rekonsiliasi (F3d) dipertahankan; target-nya tidak boleh dipakai baris lain.
    keep = ("manual", "rule")
    used_target_ids = await used_targets([r for r in session["rows"] if r.get("match_type") in keep])
    for row in session["rows"]:
        if row.get("matched") and row.get("match_type") in keep:
            matched += 1
            continue
        row["reconciled_elsewhere"] = elsewhere.get(row.get("row_key"))
        if row["reconciled_elsewhere"]:
            row.update({"matched": False, "match_type": None, "match_target_type": None, "match_target_id": None,
                        "match_target_doc_no": None, "match_confidence": None,
                        "match_reason": "sudah direkonsiliasi di sesi lain"})
            continue
        best: Optional[dict] = None
        best_score = -1.0
        for c in cands:
            if is_taken(c, used_target_ids):
                continue
            s = match_score(row, c, date_tol_days=session.get("date_tol_days", DEFAULT_DATE_TOL_DAYS), amount_tol=session.get("amount_tol", DEFAULT_AMOUNT_TOL))
            if s > best_score:
                best_score = s
                best = c
        if best and best_score >= 0:
            row["matched"] = True
            row["match_type"] = "auto"
            row["match_target_type"] = best["target_type"]
            row["match_target_id"] = best["target_id"]
            row["match_target_doc_no"] = best["doc_no"]
            row["match_confidence"] = round(float(best_score), 3)
            row["match_reason"] = "date ±tol + amount ±tol" + (" + ref" if best.get("doc_no") and best["doc_no"].lower() in (row.get("description") or "").lower() else "")
            take(best, used_target_ids)
            matched += 1
        else:
            row.update({"matched": False, "match_type": None, "match_target_type": None, "match_target_id": None, "match_target_doc_no": None, "match_confidence": None, "match_reason": None})
    await save_rows(session)   # P1-7: dulu juga `$set status pending` tanpa syarat (sesi committed bisa "dibuka" lagi)
    await audit_log(user_id=user["id"], entity_type="bank_recon_session", entity_id=session_id, action="auto_match", after={"matched": matched, "total": len(session["rows"])})
    return await get_session(session_id)


async def set_manual_match(session_id: str, row_id: str, target_type: str, target_id: str, *, user: dict,
                           check_amount: bool = False, difference_reason: Optional[str] = None) -> dict:
    """Pasangkan satu baris mutasi ke Payment / payment run / jurnal. `check_amount` = pasangan dipilih orang: nominalnya
    harus sama, atau `difference_reason` terisi (`_check_amount`). Pemanggil sistem memasangkan jurnal yang dibuat dari
    baris itu sendiri, jadi tidak perlu dicek."""
    session = await get_session(session_id)
    if session["status"] == "committed":
        raise ConflictError("Session sudah committed")
    if target_type not in TARGET_TYPES:
        raise ValidationError(f"target_type harus salah satu dari {', '.join(TARGET_TYPES)}")
    tdoc, marked = await _target(target_type, target_id)
    # L-43 / A1-12: satu Payment/JE hanya boleh menutup SATU mutasi — dulu target apa pun diterima
    label = tdoc.get("doc_no") or target_id
    for d in marked:
        if d.get("reconciled_at") and d.get("reconciled_session_id") != session_id:
            raise ConflictError(f"{d.get('doc_no') or d['id']}{f' di dalam {label}' if d['id'] != target_id else ''} sudah "
                                "direkonsiliasi di sesi lain", code="RECON_TARGET_USED")
    if {target_id, *(d["id"] for d in marked)} & await used_targets([r for r in session["rows"] if r["id"] != row_id]):
        raise ConflictError(f"{label}{' atau PAY di dalamnya' if target_type == 'payment_run' else ''} sudah dipasangkan ke "
                            "baris mutasi lain di sesi ini", code="RECON_TARGET_USED")
    for d in marked:
        await _assert_not_payment_journal(target_type, d, session)
    row = next((r for r in session["rows"] if r["id"] == row_id), None)
    if row is not None and (await claims_elsewhere(session, [row])):
        raise ConflictError(used_message(row), code="RECON_ROW_USED")
    differs = _check_amount(row, target_type, tdoc, session, (difference_reason or "").strip()) if check_amount and row else None
    note = f"Selisih {rp(differs['difference'])}: {differs['reason']}" if differs else "manual"
    found = False
    for row in session["rows"]:
        if row["id"] == row_id:
            row.update({"matched": True, "match_type": "manual", "match_target_type": target_type, "match_target_id": target_id, "match_target_doc_no": tdoc.get("doc_no"), "match_confidence": 1.0, "match_reason": note,
                        "exception": False, "exception_note": None})
            found = True
            break
    if not found:
        raise NotFoundError("Row ID tidak ditemukan di session")
    await save_rows(session)
    await audit_log(user_id=user["id"], entity_type="bank_recon_session", entity_id=session_id, action="manual_match", after={"row_id": row_id, "target_type": target_type, "target_id": target_id,
                                                          "doc_no": tdoc.get("doc_no"), **(differs or {})})
    return await get_session(session_id)


async def unmatch_row(session_id: str, row_id: str, *, user: dict) -> dict:
    session = await get_session(session_id)
    if session["status"] == "committed":
        raise ConflictError("Session sudah committed")
    before = None
    for row in session["rows"]:
        if row["id"] == row_id:
            before = dict(row)
            row.update({"matched": False, "match_type": None, "match_target_type": None, "match_target_id": None, "match_target_doc_no": None, "match_confidence": None, "match_reason": None, "rule_id": None,
                        "journal_request_id": None})   # SEC-2: jurnal ajuannya sudah selesai; jangan dipasangkan lagi otomatis
            break
    if before is None:
        raise NotFoundError("Row ID tidak ditemukan")
    # P1-7 / L-43: baris dilepas DULU (optimistic lock) baru jurnal aturannya dibalik — lepas ganda/bersamaan tidak
    # membalik jurnal dua kali, dan sesi yang berubah (409) tidak meninggalkan baris "cocok" ke jurnal yang sudah dibalik.
    await save_rows(session)
    if before.get("row_key"):   # P3: klaim baris fisik milik sesi pending ini (rekon AI) ikut dilepas
        await release_rows(session_id, row_keys=[before["row_key"]])
    from services._bank_recon.rules import reverse_rule_journal
    await reverse_rule_journal(before, user=user, session_id=session_id)  # baris hasil aturan: jurnalnya dibalik
    return await get_session(session_id)


async def commit_session(session_id: str, *, user: dict, reason: Optional[str] = None) -> dict:
    """Klaim sesi `pending → committing → committed` (P1-7, dulu tanpa syarat status: commit ganda/commit ∥ cocok
    manual), lalu tandai setiap target terekonsiliasi dengan syarat belum dipakai sesi lain (L-43 / A1-12) — dalam SATU
    transaksi (core/tx.py). Target sudah dipakai → 409 `RECON_TARGET_USED`, sesi kembali `pending`, tidak ada target
    yang tertandai.

    M-486: masih ada mutasi yang belum cocok & tanpa alasan per baris → wajib `reason` (alasan umum), disimpan di sesi
    (`leftover_*`) dan audit log. Dulu satu baris cocok cukup untuk menyatakan seluruh rekening koran selesai."""
    session = await get_session(session_id)
    if session["status"] == "committed":
        raise ConflictError("Session sudah committed")
    if not [r for r in session["rows"] if r.get("matched")]:
        raise ValidationError("Tidak ada baris yang di-match, tidak bisa commit")
    left, reason = unexplained_rows(session), (reason or "").strip()
    if left and not reason:
        nominal = f"{from_cents(sum(abs(read_cents(r, 'amount')) for r in left)):,.0f}".replace(",", ".")
        raise ValidationError(f"{len(left)} dari {len(session['rows'])} mutasi (Rp {nominal}) belum cocok — cocokkan, beri "
                              "alasan per baris (Exception), atau isi alasan untuk semua sisanya",
                              field="reason", code="RECON_ROWS_UNMATCHED")
    leftover = {"leftover_reason": reason, "leftover_by": user["id"]} if left else {}
    done: dict = {"committed_by": user["id"], **leftover}
    async with claimed("bank_recon_sessions", session_id, "pending", "committing", "committed", done_fields=done,
                       extra_filter={"rev": session.get("rev")}, message=_CHANGED, code="RECON_SESSION_CHANGED") as s:
        matched_rows = [r for r in s["rows"] if r.get("matched") and r.get("match_target_id")]
        seen: set[str] = set()
        for r in matched_rows:
            closes = await used_targets([r])
            if closes & seen:
                raise ConflictError(f"{r.get('match_target_doc_no') or r['match_target_id']} dipasangkan ke dua baris "
                                    "mutasi — lepas salah satu", code="RECON_TARGET_USED")
            seen |= closes
        assign_row_keys(s.get("bank_account_id"), s.get("rows") or [])   # sesi lama tanpa sidik baris
        now = _now()
        await run_in_transaction(_mark_targets, s, matched_rows, now)
        done["committed_at"] = now
        done["rows"] = s["rows"]   # sidik baris (row_key) ikut tersimpan
    await audit_log(user_id=user["id"], entity_type="bank_recon_session", entity_id=session_id, action="commit",
                    after={"matched": len(matched_rows), **leftover, **({"leftover_count": len(left)} if left else {})})
    return await get_session(session_id)


async def _mark_targets(session: dict, rows: list[dict], now: str) -> None:
    db = get_db()
    session_id = session["id"]
    marked: list[tuple[str, str]] = []
    claims: list[str] = []
    try:
        for row in rows:
            coll, tid = _target_coll(row["match_target_type"]), row["match_target_id"]
            if row["match_target_type"] == "journal_entry":   # pasangan lama (sebelum P2-5) ke jurnal milik Payment
                await _assert_not_payment_journal("journal_entry", {"id": tid, "doc_no": row.get("match_target_doc_no")},
                                                  session, rows=rows)
            fields = {"reconciled_at": now, "reconciled_session_id": session_id, "updated_at": now}
            if coll == "payment_requests":
                fields["reconciled_row_id"] = row["id"]
            ids = [tid]
            if row["match_target_type"] == "payment_run":     # satu transfer menutup semua PAY di run itu, atau tidak sama sekali
                ids = (await payment_runs.pays_of_runs([tid])).get(tid) or [tid]
            marked += [(coll, i) for i in ids]
            res = await db[coll].update_many(
                {"id": {"$in": ids}, **_live_target_filter(row["match_target_type"]),
                 "$or": [{"reconciled_at": None}, {"reconciled_session_id": session_id}]},
                {"$set": fields})
            if res.matched_count != len(ids):
                raise ConflictError(f"{row.get('match_target_doc_no') or tid} sudah direkonsiliasi di sesi lain atau "
                                    "sudah dibatalkan/dihapus — lepas pasangan baris itu", code="RECON_TARGET_USED")
        claims = await claim_rows(session, rows, now)   # L-43: satu baris fisik → satu sesi (409 RECON_ROW_USED)
    except BaseException:
        if not tx_active():   # fallback tanpa transaksi: lepas tanda yang sempat ditulis percobaan ini
            if claims:
                await release_rows(session_id, claims)
            for coll, tid in marked:
                await db[coll].update_one({"id": tid, "reconciled_session_id": session_id, "reconciled_at": now},
                                          {"$unset": {"reconciled_at": "", "reconciled_session_id": "",
                                                      "reconciled_row_id": ""}})
        raise


async def reverse_commit(session_id: str, *, user: dict) -> dict:
    """Reverse a committed reconciliation session back to 'pending'.

    - Clears reconciled_at / reconciled_session_id on all payment_requests and
      journal_entries that were reconciled by THIS session (safe guard: only
      unsets records whose reconciled_session_id matches this session).
    - Preserves all row match data so the user can review and re-commit.
    - Creates an audit log entry.
    - P1-7: klaim atomik `committed → reversing → pending` (batal ganda / batal ∥ commit → satu menang, 409).
    """
    session = await get_session(session_id)
    if session["status"] != "committed":
        raise ConflictError("Session belum committed, tidak ada yang perlu di-reverse")
    out = {"reversed": 0}
    async with claimed("bank_recon_sessions", session_id, "committed", "reversing", "pending",
                       done_fields={"committed_at": None, "committed_by": None, **dict.fromkeys(_LEFTOVER)},
                       message=_CHANGED,
                       code="RECON_SESSION_CHANGED") as s:
        matched_rows = [r for r in s["rows"] if r.get("matched")]
        out["reversed"] = await run_in_transaction(_unmark_targets, session_id, matched_rows)
    await audit_log(
        user_id=user["id"], entity_type="bank_recon_session", entity_id=session_id,
        action="reverse_commit", after={"reversed": out["reversed"], "total_matched": len(matched_rows)},
    )
    return await get_session(session_id)


async def _unmark_targets(session_id: str, rows: list[dict]) -> int:
    db = get_db()
    reversed_count = 0
    runs = await payment_runs.pays_of_runs([r["match_target_id"] for r in rows if r.get("match_target_type") == "payment_run"])
    await release_rows(session_id)   # L-43: baris fisiknya boleh direkonsiliasi lagi (sesi ini atau sesi lain)
    for row in rows:
        ttype = row.get("match_target_type")
        tid = row.get("match_target_id")
        if not ttype or not tid:
            continue
        # Only unset if this session is the one that set reconciled_session_id
        # (prevents undoing a re-reconciliation done by a newer session)
        ids = runs.get(tid) or [tid]
        result = await db[_target_coll(ttype)].update_many(
            {"id": {"$in": ids}, "reconciled_session_id": session_id},
            {"$unset": {"reconciled_at": "", "reconciled_session_id": "", "reconciled_row_id": ""},
             "$set": {"updated_at": _now()}},
        )
        if result.modified_count:
            reversed_count += 1
    return reversed_count


async def _assert_not_payment_journal(target_type: str, tdoc: dict, session: dict, *,
                                      rows: Optional[list[dict]] = None) -> None:
    """L-43 (FIN-15): Payment dan jurnal pembayarannya satu kejadian kas. Dulu baris A bisa dicocokkan ke Payment dan
    baris B ke JE-nya (atau JE dicocokkan di sesi lain) → satu pengeluaran menutup dua mutasi. Jurnal milik Payment
    bukan target tersendiri; Payment tidak boleh dicocokkan bila jurnalnya sudah dipakai."""
    db = get_db()
    if rows is None:
        rows = session.get("rows") or []
    if target_type == "journal_entry":
        pay = await db.payment_requests.find_one({"journal_entry_id": tdoc["id"], "deleted_at": None},
                                                 {"_id": 0, "doc_no": 1, "payment_run_id": 1, "payment_ref": 1})
        if pay:
            run = f" atau payment run {pay.get('payment_ref')}" if pay.get("payment_run_id") else ""
            raise ConflictError(f"{tdoc.get('doc_no') or tdoc['id']} adalah jurnal pembayaran {pay.get('doc_no')} — "
                                f"cocokkan mutasi ke Payment-nya{run}", code="RECON_TARGET_USED")
        return
    je_id = tdoc.get("journal_entry_id")
    if not je_id:
        return
    je = await db.journal_entries.find_one({"id": je_id}, {"_id": 0, "reconciled_at": 1, "reconciled_session_id": 1})
    if (je and je.get("reconciled_at") and je.get("reconciled_session_id") != session["id"]) or any(
            r.get("matched") and r.get("match_target_id") == je_id for r in rows):
        raise ConflictError(f"Jurnal pembayaran {tdoc.get('doc_no') or tdoc['id']} sudah dipakai menutup mutasi lain",
                            code="RECON_TARGET_USED")


async def get_match_candidates(session_id: str, row_id: str) -> list[dict]:
    """Return scored candidates for a specific row."""
    session = await get_session(session_id)
    row = next((r for r in session["rows"] if r["id"] == row_id), None)
    if not row:
        raise NotFoundError("Row tidak ditemukan")
    cands = await _build_candidates(
        start_date=session["start_date"],
        end_date=session["end_date"],
        bank_account_id=session["bank_account_id"],
        gl_account_id=session.get("gl_account_id"),
    )
    scored = []
    for c in cands:
        s = match_score(row, c, date_tol_days=session.get("date_tol_days", DEFAULT_DATE_TOL_DAYS), amount_tol=session.get("amount_tol", DEFAULT_AMOUNT_TOL))
        if s >= 0:
            scored.append({**c, "score": round(float(s), 3)})
    import math
    loose_cands = []
    amt = abs(read_cents(row, "amount"))   # integer sen
    listed = {c["target_id"] for c in scored}
    for c in cands:
        if c["target_id"] in listed:
            continue
        ca = abs(read_cents(c, "amount"))
        if ca == 0:
            continue
        if math.isclose(ca, amt, rel_tol=0.05, abs_tol=500_000):   # ±5% atau ±Rp 5.000 (dalam sen)
            loose_cands.append({**c, "score": None, "loose": True})
    scored.sort(key=lambda x: -x["score"])
    loose_cands.sort(key=lambda x: x["date"])
    return scored + loose_cands[:20]
