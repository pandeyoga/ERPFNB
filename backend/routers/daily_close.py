"""/api/outlet/daily-close router."""
from typing import Optional

from fastapi import APIRouter, Depends, Query

from core.exceptions import ok_envelope
from core.security import enforce_outlet_scope, load_scoped, require_perm, resolve_outlet_filter
from models.cash_in import CashCountIn, DailyCloseSubmitIn  # P3 / G9
from models.money_in import ReasonIn
from services import cash_count_service, daily_close_service

router = APIRouter(prefix="/api/outlet/daily-close", tags=["daily-close"])


@router.get("/status")
async def status(
    outlet_id: str = Query(...),
    date: str = Query(..., description="YYYY-MM-DD"),
    deposit_slip_attachment_id: Optional[str] = Query(None),
    user: dict = Depends(require_perm("outlet.daily_close.execute")),
):
    return ok_envelope(await daily_close_service.get_status(
        outlet_id, date, user=user,
        deposit_slip_attachment_id=deposit_slip_attachment_id,
    ))


@router.get("")
async def list_records(
    outlet_id: Optional[str] = None,
    date_from: Optional[str] = None,
    date_to: Optional[str] = None,
    page: int = Query(1, ge=1),
    per_page: int = Query(30, ge=1, le=100),
    user: dict = Depends(require_perm("outlet.daily_close.execute")),
):
    outlet_ids = resolve_outlet_filter(user, outlet_id)  # POS-11: requested outlet must be in scope
    if outlet_ids == []:
        return ok_envelope([], {"page": page, "per_page": per_page, "total": 0})
    items, meta = await daily_close_service.list_records(
        outlet_ids=outlet_ids, date_from=date_from, date_to=date_to,
        page=page, per_page=per_page,
    )
    return ok_envelope(items, meta)


@router.post("/cash-count")
async def cash_count(body: CashCountIn, user: dict = Depends(require_perm("outlet.daily_close.execute"))):
    """M-228: simpan hitungan uang tunai di laci → butir checklist terbaru (pembanding & selisihnya baru terlihat di sini)."""
    enforce_outlet_scope(user, body.outlet_id)
    return ok_envelope(await cash_count_service.save(
        body.outlet_id, body.date, [c.model_dump() for c in body.cash_counts], reason=body.reason, user=user))


@router.post("/submit")
async def submit(
    body: DailyCloseSubmitIn,
    user: dict = Depends(require_perm("outlet.daily_close.execute")),
):
    return ok_envelope(await daily_close_service.submit(
        outlet_id=body.outlet_id,
        date_str=body.date or body.close_date,
        deposit_slip_attachment_id=body.deposit_slip_attachment_id,
        notes=body.notes,
        user=user,
    ))


@router.get("/{record_id}")
async def detail(record_id: str,
                 user: dict = Depends(require_perm("outlet.daily_close.execute"))):
    rec = await daily_close_service.get_record(record_id)
    enforce_outlet_scope(user, rec.get("outlet_id") or "__missing__")
    return ok_envelope(rec)


@router.post("/{record_id}/reopen")
async def reopen(record_id: str, body: ReasonIn,
                 user: dict = Depends(require_perm("admin.system_settings.manage"))):
    # G3 (audit 2026-12-12): izin yang sama dengan cek di service, kini di gerbang route + lingkup toko (404 di luar)
    await load_scoped("daily_close_records", record_id, user, label="Daily close")
    return ok_envelope(await daily_close_service.reopen(
        record_id, reason=body.reason or "", user=user,
    ))
