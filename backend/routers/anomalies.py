"""/api/anomalies router — Phase 7D Real-Time Anomaly Detection."""
from typing import Optional

from fastapi import APIRouter, Body, Depends, Query

from core.exceptions import NotFoundError, ok_envelope
from core.security import load_scoped, require_any_perm, scoped_outlet_ids
from services import anomaly_service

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
    from core.db import get_db
    db = get_db()
    roles = await db.roles.find({}, {"_id": 0, "id": 1, "code": 1, "permissions": 1}).to_list(200)
    ok_roles = {r["id"]: r.get("code") for r in roles
                if {"*", "anomaly.feed.read", "finance.sales.validate"} & set(r.get("permissions") or [])}
    users = await db.users.find(
        {"deleted_at": None, "status": "active", "role_ids": {"$in": list(ok_roles)}},
        {"_id": 0, "id": 1, "full_name": 1, "email": 1, "role_ids": 1},
    ).sort("full_name", 1).to_list(500)
    return ok_envelope([{"id": u["id"], "full_name": u.get("full_name"), "email": u.get("email"),
                         "roles": [ok_roles[r] for r in u.get("role_ids", []) if r in ok_roles]} for u in users])


@router.get("")
async def list_anomalies(
    type: Optional[str] = None,
    severity: Optional[str] = None,
    status: Optional[str] = None,
    outlet_id: Optional[str] = None,
    vendor_id: Optional[str] = None,
    date_from: Optional[str] = None,
    date_to: Optional[str] = None,
    page: int = Query(1, ge=1),
    per_page: int = Query(50, ge=1, le=200),
    user: dict = Depends(require_any_perm(*READ_PERMS)),
):
    items, meta = await anomaly_service.list_events(
        type=type, severity=severity, status=status,
        outlet_id=outlet_id, vendor_id=vendor_id,
        date_from=date_from, date_to=date_to,
        page=page, per_page=per_page, outlet_ids=scoped_outlet_ids(user),
    )
    return ok_envelope(items, meta)


@router.get("/summary")
async def anomaly_summary(
    days: int = Query(7, ge=1, le=90),
    user: dict = Depends(require_any_perm(*READ_PERMS)),
):
    data = await anomaly_service.summary(days=days, outlet_ids=scoped_outlet_ids(user))  # P1-16
    return ok_envelope(data)


@router.get("/last-scan")
async def last_scan_info(user: dict = Depends(require_any_perm(*READ_PERMS))):
    """Return metadata about the last completed anomaly scan."""
    from core.db import get_db
    db = get_db()
    doc = await db.system_settings.find_one({"key": "last_anomaly_scan"})
    if not doc:
        return ok_envelope(None)
    return ok_envelope({
        "last_scan_at": doc.get("value"),
        "counts": doc.get("counts", {}),
        "updated_at": doc.get("updated_at"),
    })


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
    payload: dict = Body(...),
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
    from services import business_rules_service
    from core.db import get_db
    db = get_db()
    scope_type = payload.get("scope_type", "group")
    scope_id = payload.get("scope_id", "*")
    rule_data = payload.get("rule_data", {})

    # Check if active rule exists for this scope
    existing = await db.business_rules.find_one({
        "rule_type": "anomaly_threshold_policy",
        "scope_type": scope_type,
        "scope_id": scope_id,
        "active": True,
        "deleted_at": None,
    })
    if existing:
        rule = await business_rules_service.update_rule(
            existing["id"],
            {"rule_data": rule_data, "name": payload.get("name")},
            user=user,
        )
    else:
        rule = await business_rules_service.create_rule(
            {
                "rule_type": "anomaly_threshold_policy",
                "scope_type": scope_type,
                "scope_id": scope_id,
                "rule_data": rule_data,
                "active": True,
                "name": payload.get("name") or f"Anomaly Threshold ({scope_type}/{scope_id})",
            },
            user=user,
        )
    return ok_envelope(rule)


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
    payload: dict = Body(default={}),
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
    res = await anomaly_service.scan_all(
        as_of_date=payload.get("as_of_date"),
        days=int(payload.get("days", 7)),
        period=payload.get("period"),
        user_id=user["id"],
    )
    # Tombol "Scan" juga menjalankan AI Auditor (pemeriksaan pengendalian internal) — temuan masuk feed yang sama
    audit = None
    try:
        from services.ai_audit.auditor import run as run_auditor
        audit = await run_auditor(days=max(30, int(payload.get("days", 7))), user_id=user["id"])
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
    payload: dict = Body(...),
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
        new_status=payload.get("status", "acknowledged"),
        note=payload.get("note"),
        assigned_to=payload.get("assigned_to"),  # Phase 5C.3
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
    user: dict = Depends(require_any_perm(*READ_PERMS)),
):
    """Export anomalies as Excel (.xlsx) file."""
    from fastapi.responses import Response
    from services.excel_reports_service import generate_anomaly_xlsx
    file_bytes = await generate_anomaly_xlsx(
        type=type, severity=severity, status=status,
        outlet_id=outlet_id, vendor_id=vendor_id,
        date_from=date_from, date_to=date_to, outlet_ids=scoped_outlet_ids(user),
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
    user: dict = Depends(require_any_perm(*READ_PERMS)),
):
    """Export anomalies as CSV file."""
    import csv
    import io
    from fastapi.responses import StreamingResponse
    
    rows = await anomaly_service.export_to_csv(
        type=type, severity=severity, status=status,
        outlet_id=outlet_id, vendor_id=vendor_id,
        date_from=date_from, date_to=date_to, outlet_ids=scoped_outlet_ids(user),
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
