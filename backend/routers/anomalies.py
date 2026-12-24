"""/api/anomalies router — Phase 7D Real-Time Anomaly Detection."""
from typing import Literal, Optional

from fastapi import APIRouter, Depends, Query

from core.exceptions import NotFoundError, ok_envelope
from core.security import load_scoped, require_any_perm, scoped_outlet_ids
from models.analytics_in import AnomalyScanIn, AnomalyTriageIn, ThresholdUpsertIn
from services import anomaly_service, executive_service
from utils.query_parts import split_csv

router = APIRouter(prefix="/api/anomalies", tags=["anomalies"])


# Users who can READ the feed: finance team + procurement team + executive + admin
READ_PERMS = [
    "anomaly.feed.read",
    "finance.sales.validate",
    "finance.report.profit_loss",
    "finance.report.cashflow",
    "executive.dashboard.read",
    "procurement.pr.approve",
    "procurement.po.approve",
]


TRIAGE_PERMS = [
    "anomaly.triage",
    "finance.sales.validate",
    "finance.report.profit_loss",
    "procurement.po.approve",
]


@router.get("/assignees")
async def list_assignees(user: dict = Depends(require_any_perm("anomaly.feed.read", "finance.sales.validate"))):
    """UI-04: assignee picker for the anomaly feed. Finance staff got 403 from /admin/users, so the
    dropdown was always empty. Returns only active users that can work the feed (id, name, email)."""
    return ok_envelope(await anomaly_service.list_assignees())


@router.get("")
async def list_anomalies(
    type: Optional[str] = None,
    severity: Optional[str] = None,
    status: Optional[str] = None,
    outlet_id: Optional[str] = None,
    vendor_id: Optional[str] = None,
    date_from: Optional[str] = None,
    date_to: Optional[str] = None,
    days: Optional[int] = Query(None, ge=1, le=365, description="Terdeteksi dalam N hari terakhir"),
    q: Optional[str] = Query(None, max_length=100, description="Cari judul / pesan"),
    sort: Literal["severity", "newest", "oldest", "amount"] = "severity",
    page: int = Query(1, ge=1),
    per_page: int = Query(50, ge=1, le=200),
    user: dict = Depends(require_any_perm(*READ_PERMS)),
):
    items, meta = await anomaly_service.list_events(
        type=type, severity=severity, status=status,
        outlet_id=outlet_id, vendor_id=vendor_id,
        date_from=date_from, date_to=date_to, days=days, search=q, sort=sort,
        page=page, per_page=per_page, outlet_ids=scoped_outlet_ids(user),
    )
    return ok_envelope(items, meta)


@router.get("/summary")
async def anomaly_summary(
    days: int = Query(7, ge=1, le=90),
    outlet_id: Optional[str] = None,
    brand_ids: Optional[str] = Query(None, description="Comma-separated brand ids"),
    outlet_ids: Optional[str] = Query(None, description="Comma-separated outlet ids"),
    user: dict = Depends(require_any_perm(*READ_PERMS)),
):
    # P1-16 lingkup pembaca; M-063: ikut konteks Brand/Toko
    data = await anomaly_service.summary(days=days, outlet_ids=await executive_service.context_outlets(
        user, brand_ids=split_csv(brand_ids), outlet_ids=split_csv(outlet_ids), outlet_id=outlet_id))
    return ok_envelope(data)


@router.get("/last-scan")
async def last_scan_info(user: dict = Depends(require_any_perm(*READ_PERMS))):
    """Return metadata about the last completed anomaly scan."""
    return ok_envelope(await anomaly_service.last_scan_info())


@router.get("/types")
async def list_anomaly_types(user: dict = Depends(require_any_perm(*READ_PERMS))):  # S-33: sama dengan daftarnya
    """Catalog of anomaly types for frontend filter dropdowns."""
    return ok_envelope([
        {"value": t, "label": anomaly_service.ANOMALY_TYPE_LABELS.get(t, t)}
        for t in anomaly_service.ANOMALY_TYPES
    ])


@router.get("/thresholds/resolve")
async def resolve_thresholds_endpoint(
    outlet_id: Optional[str] = None,
    brand_id: Optional[str] = None,
    on_date: Optional[str] = None,
    user: dict = Depends(require_any_perm(*READ_PERMS, "admin.business_rules.manage")),
):
    """Resolve the currently-effective thresholds for a scope — debug/admin helper."""
    th = await anomaly_service.resolve_thresholds(
        outlet_id=outlet_id, brand_id=brand_id, on_date=on_date,
    )
    return ok_envelope(th)


@router.get("/thresholds")
async def list_threshold_rules(
    user: dict = Depends(require_any_perm("admin.business_rules.manage", "finance.report.profit_loss")),
):
    """List all anomaly_threshold_policy business rules (all scopes)."""
    from services import business_rules_service
    items = await business_rules_service.list_rules(
        rule_type="anomaly_threshold_policy",
    )
    return ok_envelope(items)


@router.post("/thresholds")
async def upsert_threshold_rule(
    payload: ThresholdUpsertIn,
    user: dict = Depends(require_any_perm("admin.business_rules.manage")),
):
    """Create or update an anomaly threshold override for a scope.

    Payload: {
        scope_type: "group" | "brand" | "outlet",
        scope_id: "*" | brand_id | outlet_id,
        rule_data: { sales_deviation?: {...}, vendor_price_spike?: {...}, ... },
        name?: str,
    }
    Updates an existing active rule if one exists for this scope, else creates new.
    """
    rule_data = payload.rule_data.model_dump(exclude_unset=True) if payload.rule_data is not None else {}
    return ok_envelope(await anomaly_service.upsert_threshold_rule(
        scope_type=payload.scope_type, scope_id=payload.scope_id, rule_data=rule_data, name=payload.name, user=user))


@router.delete("/thresholds/{rule_id}")
async def delete_threshold_rule(
    rule_id: str,
    user: dict = Depends(require_any_perm("admin.business_rules.manage")),
):
    """Delete (soft-delete) a threshold override — reverts to default."""
    from services import business_rules_service
    await business_rules_service.delete_rule(rule_id, user=user)
    return ok_envelope({"deleted": rule_id})


@router.post("/scan")
async def manual_scan(
    payload: Optional[AnomalyScanIn] = None,
    user: dict = Depends(require_any_perm(
        "anomaly.scan.trigger",
        "admin.business_rules.manage",
        "finance.sales.validate",
        "finance.report.profit_loss",
    )),
):
    """Trigger a full anomaly scan (admin/finance manager only).
    Body: { as_of_date?: "YYYY-MM-DD", days?: 7, period?: "YYYY-MM" }
    """
    payload = payload or AnomalyScanIn()
    days = payload.days if payload.days is not None else 7
    res = await anomaly_service.scan_all(
        as_of_date=payload.as_of_date,
        days=days,
        period=payload.period,
        user_id=user["id"],
    )
    # Tombol "Scan" juga menjalankan AI Auditor (pemeriksaan pengendalian internal) — temuan masuk feed yang sama
    audit = None
    try:
        from services.ai_audit.auditor import run as run_auditor
        audit = await run_auditor(days=max(30, days), user_id=user["id"])
    except Exception:  # noqa: BLE001 — auditor gagal tidak menggagalkan scan anomali
        audit = {"error": "AI Auditor gagal dijalankan"}
    # Don't dump all events in response (could be huge) — only return counts + scan meta
    return ok_envelope({
        "as_of_date": res["as_of_date"],
        "period": res["period"],
        "counts": res["counts"],
        "auditor": audit,
    })


@router.get("/{anomaly_id}")
async def get_anomaly(
    anomaly_id: str,
    user: dict = Depends(require_any_perm(*READ_PERMS)),
):
    # S-09: anomali toko lain → 404 (tanpa toko = tingkat Group)
    await load_scoped("anomaly_events", anomaly_id, user, label="Anomaly event")
    ev = await anomaly_service.get_event(anomaly_id)
    if not ev:
        raise NotFoundError("Anomaly event")
    return ok_envelope(ev)


@router.post("/{anomaly_id}/triage")
async def triage_anomaly(
    anomaly_id: str,
    payload: AnomalyTriageIn,
    user: dict = Depends(require_any_perm(*TRIAGE_PERMS)),
):
    """Acknowledge / mark investigating / resolve / mark false-positive.
    Body: { 
        status: "acknowledged|investigating|resolved|false_positive", 
        note?: "...",
        assigned_to?: "user_id"  # Phase 5C.3
    }
    """
    await load_scoped("anomaly_events", anomaly_id, user, label="Anomaly event")  # S-09
    ev = await anomaly_service.triage_event(
        anomaly_id,
        new_status=payload.status,
        note=payload.note,
        assigned_to=payload.assigned_to,  # Phase 5C.3
        user=user,
    )
    return ok_envelope(ev)




@router.get("/export/xlsx")
async def export_anomalies_xlsx(
    type: Optional[str] = None,
    severity: Optional[str] = None,
    status: Optional[str] = None,
    outlet_id: Optional[str] = None,
    vendor_id: Optional[str] = None,
    date_from: Optional[str] = None,
    date_to: Optional[str] = None,
    q: Optional[str] = Query(None, max_length=100),
    user: dict = Depends(require_any_perm(*READ_PERMS)),
):
    """Export anomalies as Excel (.xlsx) file."""
    from fastapi.responses import Response
    from services.excel_reports_service import generate_anomaly_xlsx
    file_bytes = await generate_anomaly_xlsx(
        type=type, severity=severity, status=status,
        outlet_id=outlet_id, vendor_id=vendor_id,
        date_from=date_from, date_to=date_to, search=q, outlet_ids=scoped_outlet_ids(user),
    )
    return Response(
        content=file_bytes,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": "attachment; filename=anomaly_feed.xlsx"},
    )


# Phase 5C.3: CSV Export endpoint
@router.get("/export/csv")
async def export_anomalies_csv(
    type: Optional[str] = None,
    severity: Optional[str] = None,
    status: Optional[str] = None,
    outlet_id: Optional[str] = None,
    vendor_id: Optional[str] = None,
    date_from: Optional[str] = None,
    date_to: Optional[str] = None,
    q: Optional[str] = Query(None, max_length=100),
    user: dict = Depends(require_any_perm(*READ_PERMS)),
):
    """Export anomalies as CSV file."""
    import csv
    import io
    from fastapi.responses import StreamingResponse
    
    rows = await anomaly_service.export_to_csv(
        type=type, severity=severity, status=status,
        outlet_id=outlet_id, vendor_id=vendor_id,
        date_from=date_from, date_to=date_to, search=q, outlet_ids=scoped_outlet_ids(user),
    )
    
    if not rows:
        return ok_envelope({"message": "No data to export"})
    
    # Generate CSV
    output = io.StringIO()
    fieldnames = rows[0].keys()
    writer = csv.DictWriter(output, fieldnames=fieldnames)
    writer.writeheader()
    from core.export_safe import safe_rows
    writer.writerows(safe_rows(rows))   # S-16 / R3-10
    
    output.seek(0)
    return StreamingResponse(
        iter([output.getvalue()]),
        media_type="text/csv",
        headers={"Content-Disposition": "attachment; filename=anomalies_export.csv"}
    )
