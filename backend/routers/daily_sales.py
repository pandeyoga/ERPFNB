"""
/api/outlet/daily-sales, /api/outlet/petty-cash, /api/outlet/urgent-purchases

Sprint A: Add all outlet operational CRUD endpoints that were missing from the API.
These complement the existing outlet.py (home, loyalty/lookup, vouchers).
"""
from typing import Optional
from fastapi import APIRouter, Depends, Query, Request

from core import idempotency
from core.clock import today_str
from core.exceptions import ok_envelope
from core.security import enforce_outlet_scope, load_scoped, require_any_perm, require_perm, resolve_outlet_filter
from models.money_in import (  # P1-10 / P3 B-11: body bermodel (validasi di batas)
    DailySalesDraftIn, DailySalesSubmitIn, PettyCashIn, ReasonIn, UrgentPurchaseApproveIn, UrgentPurchaseIn)
from services import approval_service, daily_sales_reopen, outlet_service, petty_cash_rules, urgent_purchase_accounts

router = APIRouter(prefix="/api/outlet", tags=["outlet-ops"])


# ─────────────────────────────────────────────────────────
# DAILY SALES
# ─────────────────────────────────────────────────────────

@router.get("/daily-sales")
async def list_daily_sales(
    outlet_id: Optional[str] = Query(None),
    date_from: Optional[str] = Query(None),
    date_to: Optional[str] = Query(None),
    status: Optional[str] = Query(None),
    page: int = Query(1, ge=1),
    per_page: int = Query(20, ge=1, le=100),
    user: dict = Depends(require_perm("outlet.daily_sales.read")),
):
    """List daily sales. Outlet staff only see their own outlet's records."""
    # Build outlet_ids scope
    outlet_ids = _resolve_outlet_ids(user, outlet_id)
    items, meta = await outlet_service.list_daily_sales(
        outlet_ids=outlet_ids,
        date_from=date_from,
        date_to=date_to,
        status=status,
        page=page,
        per_page=per_page,
    )
    return ok_envelope(items, meta)


@router.get("/daily-sales/{id_}")
async def get_daily_sales(
    id_: str,
    user: dict = Depends(require_any_perm("outlet.daily_sales.read", "finance.sales.validate")),   # toko | pemeriksa
):
    """Get single daily sales record (outlet-scoped)."""
    return ok_envelope(await outlet_service.daily_sales_detail(id_, user=user))


@router.post("/daily-sales/draft")
async def upsert_daily_sales_draft(
    body: DailySalesDraftIn,
    user: dict = Depends(require_any_perm("outlet.daily_sales.create", "outlet.daily_sales.update")),
):
    """Create or update a DRAFT daily sales record (one per outlet+date).

    Idempotent: if a draft already exists for the same outlet+date, it is updated. B-11: angka-teks form dinormalkan.
    """
    return ok_envelope(await outlet_service.upsert_daily_sales_draft(body.to_payload(), user=user))


@router.post("/daily-sales/{id_}/submit")
async def submit_daily_sales(
    id_: str,
    body: Optional[DailySalesSubmitIn] = None,
    user: dict = Depends(require_perm("outlet.daily_sales.submit")),
):
    """Submit daily sales for Finance validation. Body opsional: nominal yang tampil di layar & pernyataan tanpa penjualan."""
    b = body or DailySalesSubmitIn()
    return ok_envelope(await outlet_service.submit_daily_sales(
        id_, user=user, grand_total=b.grand_total, no_sales=bool(b.no_sales), no_sales_reason=b.no_sales_reason))


@router.post("/daily-sales/{id_}/validate")
async def validate_daily_sales(
    id_: str,
    user: dict = Depends(require_perm("finance.sales.validate")),
):
    """Finance validates daily sales → creates journal entry + awards loyalty points."""
    return ok_envelope(await outlet_service.validate_daily_sales(id_, user=user))


@router.post("/daily-sales/{id_}/reject")
async def reject_daily_sales(
    id_: str,
    body: Optional[ReasonIn] = None,
    user: dict = Depends(require_perm("finance.sales.validate")),
):
    """Finance rejects daily sales with a reason."""
    reason = (body.reason if body else None) or ""
    return ok_envelope(await outlet_service.reject_daily_sales(id_, user=user, reason=reason))


@router.post("/daily-sales/{id_}/reopen")
async def reopen_daily_sales(
    id_: str,
    body: ReasonIn,
    user: dict = Depends(require_perm("finance.sales.reopen")),
):
    """M-462: buka kembali penjualan yang sudah disahkan (alasan wajib). Jurnalnya dibalik, tutup harinya ikut terbuka, dan toko
    mengisi ulang lalu mengajukan lagi."""
    return ok_envelope(await daily_sales_reopen.reopen(id_, user=user, reason=body.reason or ""))


# ─────────────────────────────────────────────────────────
# PETTY CASH
# ─────────────────────────────────────────────────────────

@router.get("/petty-cash")
async def list_petty_cash(
    outlet_id: Optional[str] = Query(None),
    date_from: Optional[str] = Query(None),
    date_to: Optional[str] = Query(None),
    page: int = Query(1, ge=1),
    per_page: int = Query(20, ge=1, le=100),
    user: dict = Depends(require_any_perm("outlet.petty_cash.read", "outlet.daily_sales.read")),
):
    """List petty cash transactions for the user's outlet scope."""
    outlet_ids = _resolve_outlet_ids(user, outlet_id)
    items, meta = await outlet_service.list_petty_cash(
        outlet_ids=outlet_ids,
        date_from=date_from,
        date_to=date_to,
        page=page,
        per_page=per_page,
    )
    return ok_envelope(await approval_service.attach_viewer("petty_cash", items, user), meta)


@router.get("/petty-cash/balance")
async def petty_cash_balance(
    outlet_id: str = Query(..., description="Outlet ID to get balance for"),
    user: dict = Depends(require_any_perm("outlet.petty_cash.read", "outlet.daily_sales.read")),
):
    """Get current petty cash balance for a specific outlet."""
    enforce_outlet_scope(user, outlet_id)
    balance = await outlet_service.petty_cash_balance(outlet_id)
    return ok_envelope({"outlet_id": outlet_id, "balance": balance})


@router.get("/petty-cash/form-info")
async def petty_cash_form_info(
    outlet_id: str = Query(..., description="Toko transaksi"),
    txn_date: Optional[str] = Query(None, pattern=r"^\d{4}-\d{2}-\d{2}$", description="Tanggal transaksi (bawaan hari ini)"),
    user: dict = Depends(require_any_perm("outlet.petty_cash.create", "outlet.petty_cash.read")),
):
    """Bahan formulir belanja: kategori, batas yang berlaku (`policy`, null = tanpa batas), dan belanja bulan itu (M-240, M-382)."""
    enforce_outlet_scope(user, outlet_id)
    return ok_envelope(await petty_cash_rules.form_info(outlet_id, txn_date or today_str()))


@router.post("/petty-cash")
async def add_petty_cash(
    request: Request,
    body: PettyCashIn,
    user: dict = Depends(require_perm("outlet.petty_cash.create")),
):
    """Record a petty cash transaction (purchase / replenish / adjustment). Hormati header `Idempotency-Key`."""
    return ok_envelope(await outlet_service.add_petty_cash(idempotency.with_request_key(body.to_payload(), request),
                                                        user=user))


@router.post("/petty-cash/{id_}/approve")
async def approve_petty_cash(
    id_: str,
    user: dict = Depends(require_perm("finance.payment.approve", "outlet.daily_sales.validate")),
):
    """FIN-05: approve replenish/adjustment/belanja di atas batas (M-382) → JE posted, counted in balance. Toko di luar lingkup → 404."""
    await load_scoped("petty_cash_transactions", id_, user, label="Petty cash")
    return ok_envelope(await outlet_service.approve_petty_cash(id_, user=user))


@router.post("/petty-cash/{id_}/reject")
async def reject_petty_cash(
    id_: str,
    body: ReasonIn,
    user: dict = Depends(require_perm("finance.payment.approve", "outlet.daily_sales.validate")),
):
    """Tolak isi ulang/penyesuaian yang menunggu persetujuan (alasan wajib) — tanpa jurnal, saldo tidak berubah."""
    await load_scoped("petty_cash_transactions", id_, user, label="Petty cash")
    return ok_envelope(await outlet_service.reject_petty_cash(id_, reason=body.reason or "", user=user))


# ─────────────────────────────────────────────────────────
# URGENT PURCHASE
# ─────────────────────────────────────────────────────────

@router.get("/urgent-purchases")
async def list_urgent_purchases(
    outlet_id: Optional[str] = Query(None),
    status: Optional[str] = Query(None),
    page: int = Query(1, ge=1),
    per_page: int = Query(20, ge=1, le=100),
    user: dict = Depends(require_any_perm("outlet.daily_sales.read", "finance.payment.approve")),   # toko | penyetuju
):
    """List urgent purchases for the user's outlet scope."""
    outlet_ids = _resolve_outlet_ids(user, outlet_id)
    items, meta = await outlet_service.list_urgent_purchases(
        outlet_ids=outlet_ids,
        status=status,
        page=page,
        per_page=per_page,
    )
    return ok_envelope(await approval_service.attach_viewer("urgent_purchase", items, user), meta)


@router.get("/urgent-purchases/{id_}")
async def get_urgent_purchase(
    id_: str,
    user: dict = Depends(require_any_perm("outlet.daily_sales.read", "finance.payment.approve")),
):
    """Satu urgent purchase beserta akun GL yang akan dipakai per barang; penyetuju juga mendapat `account_options` = akun yang
    boleh dipilih. Toko di luar lingkup → 404."""
    up = await outlet_service.urgent_purchase_detail(await load_scoped("urgent_purchases", id_, user, label="Urgent purchase"))
    await approval_service.attach_viewer("urgent_purchase", [up], user)
    if (up.get("viewer") or {}).get("can_approve"):
        up["account_options"] = await urgent_purchase_accounts.account_options()
    return ok_envelope(up)


@router.post("/urgent-purchases")
async def create_urgent_purchase(
    request: Request,
    body: UrgentPurchaseIn,
    user: dict = Depends(require_perm("outlet.urgent_purchase.create")),
):
    """Create a new urgent purchase request. Hormati header `Idempotency-Key`."""
    return ok_envelope(await outlet_service.create_urgent_purchase(idempotency.with_request_key(body.to_payload(), request),
                                                                    user=user))


@router.post("/urgent-purchases/{id_}/approve")
async def approve_urgent_purchase(
    id_: str,
    body: Optional[UrgentPurchaseApproveIn] = None,
    user: dict = Depends(require_perm("finance.payment.approve")),
):
    """Approve urgent purchase → creates journal entry (FIN-06: approval permission, SoD in service). Toko di luar
    lingkup → 404. Akun GL barang diambil dari kategorinya; `item_accounts` mengisi/mengganti per baris."""
    await load_scoped("urgent_purchases", id_, user, label="Urgent purchase")
    chosen = body.to_payload().get("item_accounts") if body else None
    return ok_envelope(await outlet_service.approve_urgent_purchase(id_, user=user, item_accounts=chosen))


@router.post("/urgent-purchases/{id_}/reject")
async def reject_urgent_purchase(
    id_: str,
    body: ReasonIn,
    user: dict = Depends(require_perm("finance.payment.approve")),
):
    """Tolak urgent purchase yang menunggu persetujuan (alasan wajib) — tanpa jurnal, kas kecil tidak dipotong."""
    await load_scoped("urgent_purchases", id_, user, label="Urgent purchase")
    return ok_envelope(await outlet_service.reject_urgent_purchase(id_, reason=body.reason or "", user=user))


# ─────────────────────────────────────────────────────────
# HELPERS
# ─────────────────────────────────────────────────────────

def _resolve_outlet_ids(user: dict, outlet_id_filter: Optional[str]) -> Optional[list[str]]:
    """Outlet scope for list queries (None = unrestricted, [] = no accessible outlet)."""
    return resolve_outlet_filter(user, outlet_id_filter)
