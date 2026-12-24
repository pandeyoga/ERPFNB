"""/api/finance/bank-recon router."""
from typing import Optional

from fastapi import APIRouter, Depends, File, Form, UploadFile

from core.exceptions import ok_envelope, ValidationError
from core.security import group_scope_dep, require_perm
from models.cash_in import ReconCommitIn, ReconExceptionIn, ReconMatchIn, ReconRuleIn  # P3 / G9
from models.money_in import ApplyRulesIn, ReconBulkAcceptIn
from services import bank_recon_service

# P1-16: sesi rekonsiliasi & kandidat cocok mencakup rekening/jurnal semua toko → hanya pengguna tingkat Group
router = APIRouter(prefix="/api/finance/bank-recon", tags=["finance-bank-recon"],
                   dependencies=[Depends(group_scope_dep("Rekonsiliasi bank"))])


@router.get("/sessions")
async def list_sessions(user: dict = Depends(require_perm("finance.bank_reconciliation"))):
    return ok_envelope(await bank_recon_service.list_sessions())


@router.get("/sessions/{session_id}")
async def get_session(session_id: str,
                      user: dict = Depends(require_perm("finance.bank_reconciliation"))):
    return ok_envelope(await bank_recon_service.get_session(session_id))


@router.post("/upload")
async def upload_statement(
    bank_account_id: str = Form(...),
    file: UploadFile = File(...),
    date_tol_days: Optional[int] = Form(3),
    amount_tol: Optional[float] = Form(1000),
    user: dict = Depends(require_perm("finance.bank_reconciliation")),
):
    if not file.filename or not file.filename.lower().endswith((".csv", ".txt", ".xlsx", ".xls")):
        raise ValidationError("Format didukung: CSV, TXT, XLSX, XLS (ekspor mutasi bank apa pun)")
    content = await file.read()
    if len(content) > 10 * 1024 * 1024:
        raise ValidationError("File terlalu besar (max 10MB)")
    result = await bank_recon_service.upload_statement(
        bank_account_id=bank_account_id, filename=file.filename,
        content=content, user=user,
        date_tol_days=int(date_tol_days or 3),
        amount_tol=amount_tol or 1000,   # rupiah (Form float); disimpan ganda sen oleh service (`dual("amount_tol")`)
    )
    return ok_envelope(result)


@router.post("/sessions/{session_id}/auto-match")
async def auto_match(session_id: str,
                     user: dict = Depends(require_perm("finance.bank_reconciliation"))):
    return ok_envelope(await bank_recon_service.auto_match(session_id, user=user))


@router.get("/sessions/{session_id}/rows/{row_id}/candidates")
async def row_candidates(
    session_id: str, row_id: str,
    user: dict = Depends(require_perm("finance.bank_reconciliation")),
):
    return ok_envelope(await bank_recon_service.get_match_candidates(session_id, row_id))


@router.post("/sessions/{session_id}/rows/{row_id}/match")
async def manual_match(
    session_id: str, row_id: str, body: ReconMatchIn,
    user: dict = Depends(require_perm("finance.bank_reconciliation")),
):
    return ok_envelope(await bank_recon_service.set_manual_match(
        session_id, row_id,
        target_type=body.target_type,
        target_id=body.target_id,
        user=user,
        check_amount=True,
        difference_reason=body.difference_reason,
    ))


@router.post("/sessions/{session_id}/rows/{row_id}/unmatch")
async def unmatch(session_id: str, row_id: str,
                  user: dict = Depends(require_perm("finance.bank_reconciliation"))):
    return ok_envelope(await bank_recon_service.unmatch_row(session_id, row_id, user=user))


@router.post("/sessions/{session_id}/commit")
async def commit_session(
    session_id: str,
    body: Optional[ReconCommitIn] = None,
    user: dict = Depends(require_perm("finance.bank_reconciliation")),
):
    """Selesaikan sesi. Mutasi yang belum cocok harus beralasan: per baris (`/exception`) atau `reason` untuk sisanya."""
    return ok_envelope(await bank_recon_service.commit_session(session_id, user=user, reason=body.reason if body else None))


@router.post("/sessions/{session_id}/reverse-commit")
async def reverse_commit(
    session_id: str,
    user: dict = Depends(require_perm("finance.bank_reconciliation")),
):
    """Reverse a committed session back to pending.

    Clears reconciled_at on all payment_requests and journal_entries that were
    reconciled by this session. Match data on rows is preserved.
    """
    return ok_envelope(await bank_recon_service.reverse_commit(session_id, user=user))


@router.get("/sessions/{session_id}/history")
async def get_session_history(
    session_id: str,
    user: dict = Depends(require_perm("finance.bank_reconciliation")),
):
    """Return audit timeline for a session — sorted oldest-first."""
    return ok_envelope(await bank_recon_service.get_session_history(session_id))


# ─── Sprint F v2 endpoints ───────────────────────────────────────────────────

@router.get("/sessions/{session_id}/summary")
async def session_summary(
    session_id: str,
    user: dict = Depends(require_perm("finance.bank_reconciliation")),
):
    """Reconciliation summary stats."""
    return ok_envelope(await bank_recon_service.get_summary(session_id))


@router.post("/sessions/{session_id}/rows/{row_id}/exception")
async def mark_exception(
    session_id: str,
    row_id: str,
    body: ReconExceptionIn,
    user: dict = Depends(require_perm("finance.bank_reconciliation")),
):
    """Mark a row as exceptional (unreconcilable)."""
    note = body.note or ""
    return ok_envelope(await bank_recon_service.mark_exception(session_id, row_id, note, user=user))


@router.post("/sessions/{session_id}/bulk-auto-accept")
async def bulk_auto_accept(
    session_id: str,
    body: Optional[ReconBulkAcceptIn] = None,
    user: dict = Depends(require_perm("finance.bank_reconciliation")),
):
    """Bulk-accept all rows whose best match meets min_score threshold."""
    min_score = body.min_score if body and body.min_score is not None else 0.75
    result = await bank_recon_service.bulk_auto_accept(session_id, min_score, user=user)
    return ok_envelope(result)


@router.get("/sessions/{session_id}/export-csv")
async def export_csv(
    session_id: str,
    user: dict = Depends(require_perm("finance.bank_reconciliation")),
):
    """Export session rows as CSV download."""
    from fastapi.responses import StreamingResponse
    session = await bank_recon_service.get_session(session_id)
    csv_content = bank_recon_service.export_session_csv(session)
    filename = f"bank_recon_{session_id[:8]}.csv"
    return StreamingResponse(
        iter([csv_content]),
        media_type="text/csv",
        headers={"Content-Disposition": f"attachment; filename={filename}"},
    )



# ---------------- Aturan rekonsiliasi (audit 30 Nov F3d) ----------------
_RECON = require_perm("finance.bank_reconciliation")


@router.get("/rules")
async def list_rules(user: dict = Depends(_RECON)):
    """Aturan: kata kunci keterangan mutasi → akun lawan (biaya adm, bunga, dll)."""
    from services._bank_recon import rules
    return ok_envelope({"rules": await rules.list_rules(), "directions": rules.DIRECTIONS})


@router.post("/rules")
async def create_rule(body: ReconRuleIn, user: dict = Depends(_RECON)):
    """Tambah aturan: name, keywords ("biaya adm|adm bank"), direction out|in|any, coa_id, opsional bank_account_id,
    min_amount, max_amount, memo, priority."""
    from services._bank_recon import rules
    return ok_envelope(await rules.save_rule(body.to_payload(), user=user))


@router.post("/rules/defaults")
async def add_default_rules(user: dict = Depends(_RECON)):
    """Tambah aturan bawaan (biaya administrasi, biaya transfer, bunga) yang belum ada."""
    from services._bank_recon import rules
    return ok_envelope(await rules.add_defaults(user=user))


@router.patch("/rules/{rule_id}")
async def update_rule(rule_id: str, body: ReconRuleIn, user: dict = Depends(_RECON)):
    """Ubah aturan (termasuk menonaktifkan: active=false)."""
    from services._bank_recon import rules
    return ok_envelope(await rules.save_rule(body.to_payload(), user=user, rule_id=rule_id))


@router.delete("/rules/{rule_id}")
async def delete_rule(rule_id: str, user: dict = Depends(_RECON)):
    """Hapus aturan."""
    from services._bank_recon import rules
    return ok_envelope(await rules.delete_rule(rule_id, user=user))


@router.post("/sessions/{session_id}/apply-rules")
async def apply_rules(session_id: str, body: Optional[ApplyRulesIn] = None, user: dict = Depends(_RECON)):
    """Jalankan aturan pada baris yang belum cocok: buat jurnal & cocokkan. dry_run=true → pratinjau saja."""
    from services._bank_recon import rules
    return ok_envelope(await rules.apply_rules(session_id, user=user, dry_run=bool(body and body.dry_run)))
