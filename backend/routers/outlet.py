"""Outlet router — Sprint A: loyalty lookup.
Sprint B: Voucher Redemption Station (verify + claim + customer vouchers + today log).
Sprint C: Voucher validation for Daily Sales.
Sprint D fix: /outlet/home dashboard.
"""
from datetime import datetime, timezone, timedelta
from typing import Literal, Optional

from fastapi import APIRouter, Depends, Query, HTTPException
from pydantic import BaseModel, Field

from core.clock import to_utc_iso
from core.db import get_db
from core.exceptions import ok_envelope
from core.money import HALF_UP, MoneyError, cents_to_float, to_cents
from core.security import current_user, require_any_perm, require_perm
from models.money_in import BodyIn, Id, Short
from services import voucher_service
from services.reward_service import redemption_benefits
from services.voucher_service import validate_voucher, get_voucher_rules
from utils.rupiah import rp

router = APIRouter(prefix="/api/outlet", tags=["outlet"])


# ── Helpers ─────────────────────────────────────────────────
def _fmt_dt(val) -> Optional[str]:
    """Stempel UTC ber-offset untuk layar. Datetime dari MongoDB naif: tanpa offset, browser membacanya sebagai jam lokal,
    sehingga "Log Hari Ini" tampil 7 jam lebih awal (GKM-4). Nilai yang tidak terbaca dikirim apa adanya."""
    return None if val is None else to_utc_iso(val) or str(val)


_parse_dt = voucher_service.parse_dt  # satu pembaca tanggal tersimpan (voucher_service)


def _only_outlet(user: dict) -> Optional[str]:
    """Toko kasir bila aksesnya tepat satu toko; None = harus dipilih ('*' = semua toko, bukan id toko)."""
    ids = user.get("outlet_ids") or []
    return ids[0] if len(ids) == 1 and ids[0] != "*" else None


# ── Schemas ─────────────────────────────────────────────────
class VoucherValidateIn(BodyIn):
    """POST /api/outlet/vouchers/validate (DailySalesFormPkg) — P3 / G9: dulu `dict` mentah."""
    code: Optional[Short] = None
    outlet_id: Optional[Id] = None
    sales_date: Optional[Short] = None
    customer_phone: Optional[Short] = None


class ClaimVoucherRequest(BaseModel):
    code: str
    customer_phone: Optional[str] = None
    outlet_id: Optional[str] = None  # override (manager use-case)
    staff_note: Optional[str] = None
    voucher_type: Optional[Literal["member", "company"]] = None  # M-277: hanya bila kodenya ada di dua jenis


# ── Outlet Home ─────────────────────────────────────────────────
@router.get("/home")
async def outlet_home_summary(
    outlet_id: Optional[str] = Query(None, description="Filter to single outlet; empty=aggregate over user's scope"),
    user: dict = Depends(current_user),
):
    """Dashboard summary for Outlet Portal home screen.

    Scope rules:
    - If query param `outlet_id` provided AND user has access → filter to that outlet
    - If no `outlet_id` provided:
        - Full-access users (`*` perm or empty outlet_ids) → aggregate over ALL outlets
        - Restricted users → aggregate over their `outlet_ids` scope
    - If `outlet_id` provided but user has no access → 403
    """
    from core.clock import today_local
    from core.security import get_user_permissions, scoped_outlet_ids
    # POS-14/DB-14: business date (Asia/Jakarta), not the server's UTC date
    today_str = today_local().isoformat()
    yesterday_str = (today_local() - timedelta(days=1)).isoformat()

    user_scope = scoped_outlet_ids(user)  # None = unrestricted
    is_full_access = user_scope is None
    user_outlet_ids = list(user.get("outlet_ids", []) or [])

    # Resolve effective scope filter
    requested = (outlet_id or "").strip() or None
    if requested:
        # Single-outlet filter — validate access
        if user_scope is not None and requested not in user_scope:
            raise HTTPException(status_code=403, detail="outlet_not_in_scope")
        scope_filter = {"outlet_id": requested}
        scope_outlet_ids = [requested]
    else:
        # Aggregate mode (a scoped user without any outlet sees nothing — DUP-04)
        if user_scope is None:
            scope_filter = {}  # all outlets
            scope_outlet_ids = []  # signals "all"
        else:
            scope_filter = {"outlet_id": {"$in": user_scope}}
            scope_outlet_ids = user_scope
        # Konteks brand global (core/scope.py): ringkasan hanya toko brand itu
        from core.scope import narrow_to_brand
        brand_scope = narrow_to_brand(None if user_scope is None else user_scope)
        if brand_scope is not None:
            scope_filter = {"outlet_id": {"$in": brand_scope}}
            scope_outlet_ids = brand_scope

    from services import outlet_service
    perms = await get_user_permissions(user)
    figures = await outlet_service.home_summary(scope_filter, single=bool(requested), today=today_str, yesterday=yesterday_str,
                                                with_held=bool({"*", "outlet.manager", "finance.cash.read"} & perms))

    return ok_envelope({
        "today": today_str,
        "scope": {
            "outlet_id": requested,                # single outlet currently in view, or None
            "outlet_ids": scope_outlet_ids,        # full effective scope list (empty=all)
            "is_full_access": is_full_access,
            "user_outlet_ids": user_outlet_ids,    # raw user assignment
            "is_aggregate": not requested,
        },
        **figures,
        # Backward-compat keys (older clients)
        "outlet_ids": user_outlet_ids,
        "pending_approvals": figures["pending_pr_count"],
        "urgent_purchases": figures["open_urgent_purchase_count"],
    })


# ── Loyalty Lookup ───────────────────────────────────────────────
@router.get("/loyalty/lookup")
async def loyalty_customer_lookup(
    phone: Optional[str] = Query(None),
    query: Optional[str] = Query(None),
    limit: int = Query(5, ge=1, le=20),
    user: dict = Depends(require_perm("loyalty.transaction.create", "loyalty.read")),
    db=Depends(get_db),
):
    """Look up loyalty customers by phone or name (SEC-02: loyalty permission required)."""
    from services.customer_service import search_customer_docs

    results = []
    search_term = (phone or query or "").strip()
    if not search_term:
        return ok_envelope([])

    try:
        docs = await search_customer_docs(db, search_term, limit=limit)
        for d in docs:
            results.append({
                "id": d.get("id") or str(d.get("_id", "")),
                "full_name": d.get("full_name", ""),
                "phone": d.get("phone", ""),
                "email": d.get("email", ""),
                "loyalty_tier": d.get("loyalty_tier", "bronze"),
                "total_points": d.get("total_points", 0),
                "lifetime_points": d.get("lifetime_points", 0),
            })
    except Exception as e:
        import logging as _log
        _log.getLogger("aurora.outlet").warning("Loyalty lookup error: %s", e)
        return ok_envelope([])

    return ok_envelope(results)


# ── Voucher Validation (Daily Sales) ───────────────────────────────
@router.post("/vouchers/validate")
async def validate_voucher_endpoint(
    body: VoucherValidateIn,
    user: dict = Depends(require_perm("outlet.daily_sales.create", "loyalty.redemption.create", "loyalty.read")),
):
    """Validasi voucher untuk Daily Sales."""
    result = await validate_voucher(
        body.code or "",
        outlet_id=body.outlet_id,
        sales_date=body.sales_date,
        customer_phone=body.customer_phone,
        for_discount=True,
    )
    return ok_envelope(result)


@router.get("/vouchers/rules")
async def get_voucher_rules_endpoint(
    user: dict = Depends(current_user),
):
    """Ambil konfigurasi rules voucher."""
    rules = await get_voucher_rules()
    return ok_envelope(rules)


# ── Sprint CRM-B: Voucher Redemption Station ─────────────────────────────
@router.get("/vouchers/customer/{customer_id}")
async def list_customer_vouchers(
    customer_id: str,
    user: dict = Depends(require_perm("loyalty.redemption.create", "loyalty.read")),  # SEC-02
):
    """List pending (active) voucher redemptions for a specific customer.

    Returns only vouchers that are pending + not yet expired.
    Used by Voucher Redemption Station to show a customer's available rewards.
    """
    # Auto-expire overdue vouchers first (atomik per dokumen, di voucher_service)
    docs = await voucher_service.pending_customer_vouchers(customer_id, now=datetime.now(timezone.utc))
    benefits = await redemption_benefits(docs)

    results = []
    for d in docs:
        expires = _parse_dt(d.get("expires_at"))
        results.append({
            "id": d.get("id"),
            "reward_id": d.get("reward_id"),
            "reward_name": d.get("reward_name"),
            "points_used": d.get("points_used", 0),
            "voucher_code": d.get("voucher_code"),
            "benefit_label": benefits[d.get("id")]["benefit_label"],
            "status": d.get("status"),
            "created_at": _fmt_dt(d.get("created_at")),
            "expires_at": _fmt_dt(expires),
        })

    return ok_envelope(results)


@router.get("/vouchers/verify/{code}")
async def verify_voucher_endpoint(
    code: str,
    voucher_type: Optional[Literal["member", "company"]] = None,
    user: dict = Depends(require_perm("loyalty.redemption.create", "loyalty.read")),  # SEC-02
    db=Depends(get_db),
):
    """Verify a voucher code (member atau terbitan perusahaan, M-277) — enriched with customer info.

    Used by Voucher Redemption Station to show full details before claiming.
    Does NOT change any state.
    """
    code_clean = code.strip().upper()

    # Base validation
    result = await validate_voucher(code_clean, voucher_type=voucher_type)

    # Enrich with customer info if valid or found
    redemption = (await voucher_service.redemption_by_code(code_clean)
                  if result.get("voucher_type") == voucher_service.MEMBER else None)
    customer_info = None
    if redemption:
        cid = redemption.get("customer_id")
        if cid:
            from services.customer_service import customer_docs_by_ids
            c = (await customer_docs_by_ids(db, [cid])).get(cid)
            if c:
                customer_info = {
                    "id": c.get("id"),
                    "full_name": c.get("full_name"),
                    "phone": c.get("phone"),
                    "email": c.get("email"),
                    "loyalty_tier": c.get("loyalty_tier"),
                    "total_points": c.get("total_points", 0),
                }
        result["redemption_id"] = redemption.get("id")
        result["points_used"] = redemption.get("points_used", 0)
        result["created_at"] = _fmt_dt(redemption.get("created_at"))

    result["customer"] = customer_info
    result["code"] = code_clean
    return ok_envelope(result)


@router.post("/vouchers/claim")
async def claim_voucher_at_outlet(
    payload: ClaimVoucherRequest,
    user: dict = Depends(require_perm("loyalty.redemption.create", "loyalty.transaction.create")),
):
    """Pakai voucher member atau voucher perusahaan di toko mana pun, sekali untuk semua toko (M-277).

    Marks a pending redemption as 'claimed' without requiring a daily_sales_id.
    Audit fields: claimed_at, claimed_by_user_id, claimed_outlet_id, claimed_reference_type.
    Idempotent: if already claimed by same staff+code, returns success.
    """
    code_clean = (payload.code or "").strip().upper()
    if not code_clean:
        return ok_envelope({"success": False, "message": "Kode voucher wajib diisi"})

    from core.security import enforce_outlet_scope
    # Akses lebih dari satu toko: dulu tercatat diam-diam di toko pertama dalam daftar pengguna
    outlet_id = payload.outlet_id or _only_outlet(user)
    if not outlet_id:
        return ok_envelope({"success": False, "status": "outlet_required",
                            "message": "Pilih toko yang menyerahkan hadiah ini dulu, lalu klaim lagi."})
    enforce_outlet_scope(user, outlet_id)
    return ok_envelope(await voucher_service.claim_at_outlet(
        code_clean, outlet_id=outlet_id, user=user, staff_note=payload.staff_note, voucher_type=payload.voucher_type))


@router.get("/vouchers/today")
async def today_claimed_vouchers(
    limit: int = Query(20, ge=1, le=100),
    user: dict = Depends(require_perm("loyalty.redemption.create", "loyalty.read")),
    db=Depends(get_db),
):
    """Today's claimed vouchers at this outlet (Redemption Log).

    SEC-02: scoped to the user's outlet_ids (unrestricted only for '*' scope).
    """
    from core.security import scoped_outlet_ids
    from core.clock import TZ, today_local
    from services.customer_service import customer_docs_by_ids
    # business day starts at 00:00 Asia/Jakarta (POS-24), expressed in UTC for the stored timestamps
    today_start = datetime.combine(today_local(), datetime.min.time()).replace(tzinfo=TZ).astimezone(timezone.utc)
    docs = await voucher_service.claimed_since(today_start, outlet_ids=scoped_outlet_ids(user), limit=limit)
    benefits = await redemption_benefits(docs)

    # Enrich with customer info
    customers = await customer_docs_by_ids(db, [d.get("customer_id") for d in docs],
                                           {"id": 1, "full_name": 1, "phone": 1, "loyalty_tier": 1})
    customer_map = {cid: {"full_name": c.get("full_name"), "phone": c.get("phone"),
                          "loyalty_tier": c.get("loyalty_tier")} for cid, c in customers.items()}

    results = []
    for d in docs:
        cid = d.get("customer_id")
        ci = customer_map.get(cid, {})
        results.append({
            "id": d.get("id"),
            "voucher_code": d.get("voucher_code"),
            "reward_name": d.get("reward_name"),
            "benefit_label": benefits[d.get("id")]["benefit_label"],
            "points_used": d.get("points_used", 0),
            "customer_name": ci.get("full_name"),
            "customer_phone": ci.get("phone"),
            "loyalty_tier": ci.get("loyalty_tier"),
            "claimed_at": _fmt_dt(d.get("claimed_at")),
            "reference_id": d.get("claimed_reference_id"),
        })
    results += await voucher_service.company_used_since(today_start, outlet_ids=scoped_outlet_ids(user), limit=limit)
    return ok_envelope(sorted(results, key=lambda r: r["claimed_at"] or "", reverse=True)[:limit])


# ─────────────────────────────────────────────────────────────
# CASHIER LOYALTY POINTS ENTRY  (Sprint Loyalty-Cashier)
# ─────────────────────────────────────────────────────────────

# Batas nominal per input kasir, dibandingkan dalam integer sen (ADR-0012).
_CASHIER_MAX_AMOUNT_SEN = to_cents(__import__("os").environ.get("LOYALTY_CASHIER_MAX_AMOUNT", "50000000"),
                                   rounding=HALF_UP)


class CashierAddPointsRequest(BaseModel):
    phone: str
    amount_idr: float
    note: Optional[str] = None
    order_ref: Optional[str] = None
    outlet_id: Optional[str] = None  # required when the cashier has access to more than one outlet
    # KP-23 (UU 27/2022 PDP Pasal 20 ayat (2) huruf a & Pasal 22): pelanggan BARU hanya didaftarkan bila menyetujui
    # keanggotaan (dikonfirmasi kasir & tercatat di ledger); promosi WA = persetujuan terpisah (opsional).
    consent_membership: bool = False
    consent_marketing_whatsapp: bool = False


@router.post("/loyalty/cashier/add-points")
async def cashier_add_loyalty_points(
    payload: CashierAddPointsRequest,
    user: dict = Depends(require_perm("loyalty.transaction.create")),
    db=Depends(get_db),
):
    """Cashier input nominal transaksi → award poin ke customer.

    - Lookup customer by phone.
    - If not found → create account ONLY with `consent_membership=true` (KP-23 / UU PDP; else 409 CONSENT_REQUIRED and
      nothing is written). Existing members keep earning points (contract basis, no marketing consent needed).
    - Calculate points: Rp 10,000 = 1 point × tier multiplier.
    - Award points + create transaction record.
    - Send WhatsApp notification (best-effort, skip if not configured).
    """
    from services.customer_service import (
        get_customer_by_phone,
        create_customer_from_phone,
    )
    from services.loyalty_service import (
        create_transaction,
        calculate_points_from_amount,
        TIER_MULTIPLIERS,
    )
    import logging as _log

    phone = payload.phone.strip()
    try:
        amount_sen = to_cents(payload.amount_idr or 0, rounding=HALF_UP)
    except MoneyError:
        raise HTTPException(status_code=400, detail="Nominal transaksi tidak valid")
    amount = cents_to_float(amount_sen)

    if not phone:
        raise HTTPException(status_code=400, detail="Nomor HP wajib diisi")
    if amount_sen <= 0:
        raise HTTPException(status_code=400, detail="Nominal transaksi harus > 0")
    # SEC-01: bound to a unique receipt/order ref (idempotent) and capped
    order_ref = (payload.order_ref or "").strip()
    if not order_ref:
        raise HTTPException(status_code=400, detail="order_ref (nomor struk) wajib diisi")
    if len(order_ref) > 100:
        raise HTTPException(status_code=400, detail="Nomor struk terlalu panjang (paling banyak 100 karakter)")
    if amount_sen > _CASHIER_MAX_AMOUNT_SEN:
        raise HTTPException(status_code=400, detail=f"Nominal melebihi batas {rp(cents_to_float(_CASHIER_MAX_AMOUNT_SEN))}")
    # DUP-09/POS-04: a receipt number is unique per OUTLET (two outlets may both print "TRX-001")
    from core.security import enforce_outlet_scope
    outlet_id = (payload.outlet_id or "").strip() or _only_outlet(user)
    if not outlet_id:
        raise HTTPException(status_code=400, detail="Pilih toko tempat transaksi ini terjadi dulu, lalu simpan lagi")
    enforce_outlet_scope(user, outlet_id)
    from services.loyalty_service import receipt_awarded, receipt_key
    ref_key = f"{outlet_id}:{receipt_key(order_ref)}"
    if await receipt_awarded(db, outlet_id, order_ref):
        raise HTTPException(status_code=409, detail=f"Poin untuk struk {order_ref} sudah pernah diberikan")

    # 1. Lookup or create customer (new member requires recorded consent — KP-23)
    from core.exceptions import ConflictError
    from services import consent_service
    customer = await get_customer_by_phone(db, phone)
    was_created = False
    if not customer:
        if not payload.consent_membership:
            raise ConflictError("Pelanggan baru: minta persetujuan keanggotaan loyalty (UU PDP) lalu centang "
                                "persetujuan sebelum menambah poin", code="CONSENT_REQUIRED", field="consent_membership")
        customer = await create_customer_from_phone(db, phone, actor=user["id"])
        was_created = True
    evidence = {"method": "konfirmasi_pelanggan_di_kasir", "reference": ref_key}
    if was_created:
        await consent_service.record(subject_type="customer", subject_id=customer.id, purpose="loyalty_membership",
                                     action="grant", channel="kasir", evidence=evidence, recorded_by=user["id"],
                                     outlet_id=outlet_id)
    if payload.consent_marketing_whatsapp and not await consent_service.is_active("marketing_whatsapp",
                                                                                   customer_id=customer.id):
        await consent_service.record(subject_type="customer", subject_id=customer.id, purpose="marketing_whatsapp",
                                     action="grant", channel="kasir", evidence=evidence, recorded_by=user["id"],
                                     outlet_id=outlet_id)

    # 2. Calculate points
    multiplier = TIER_MULTIPLIERS.get(customer.loyalty_tier, 1.0)
    points_awarded = calculate_points_from_amount(amount, tier_multiplier=multiplier)
    if points_awarded < 1:
        points_awarded = 0

    # 3. Award points. Belanja di bawah 1 poin tetap dicatat (0 poin): nominal & kunjungannya masuk analisa pelanggan.
    note = payload.note or f"Kasir – {rp(amount)}"
    await create_transaction(
        db=db,
        customer_id=customer.id,
        transaction_type="earn",
        points=points_awarded,
        description=note,
        reference_type="cashier_entry",
        reference_id=ref_key,
        created_by=user["id"],
        outlet_id=outlet_id,
        amount_sen=amount_sen,
    )

    # Refresh customer after point update
    from services.customer_service import get_customer_by_id
    updated = await get_customer_by_id(db, customer.id)
    new_total = updated.total_points if updated else customer.total_points
    total_text = f"{new_total:,}".replace(",", ".")

    # M-289: member baru membuat sandinya sendiri lewat tautan WhatsApp; kasir melihat hasilnya, bukan tautannya
    from services import member_password
    link = await member_password.send_link(customer.id, actor=user["id"]) if was_created else None

    # 4. WhatsApp notification (best-effort)
    notified = False
    try:
        from services.whatsapp_service import send_message, is_configured
        if points_awarded > 0 and await is_configured():   # dulu tanpa await → coroutine selalu "benar"
            tier_icons = {"bronze": "🥉", "silver": "🥈", "gold": "🥇", "platinum": "👑"}
            tier = updated.loyalty_tier if updated else customer.loyalty_tier
            icon = tier_icons.get(tier, "🏅")
            name = (updated.full_name if updated else customer.full_name) or "Member"
            if was_created:
                msg = (
                    f"*FnB Rewards* 🎉\n\n"
                    f"Halo! Akun loyalty Anda telah dibuat.\n\n"
                    f"✅ *+{points_awarded} poin* untuk transaksi {rp(amount)}\n"
                    f"{icon} Tier: *{tier.title()}*\n"
                    f"💰 Total poin: *{total_text} poin*\n\n"
                    f"Poin tersimpan di nomor HP ini. Sebutkan nomor ini ke kasir setiap kali bertransaksi."
                )
            else:
                msg = (
                    f"*FnB Rewards*\n\n"
                    f"Halo {name}! 👋\n\n"
                    f"✅ *+{points_awarded} poin* dari transaksi {rp(amount)}\n"
                    f"{icon} Tier: *{tier.title()}*\n"
                    f"💰 Total poin: *{total_text} poin*"
                )
            notified = bool((await send_message(to=phone, text=msg) or {}).get("sent"))
    except Exception as e:
        _log.getLogger("aurora.loyalty").warning("WA notification failed: %s", e)

    return ok_envelope({
        "customer": {
            "id": (updated or customer).id,
            "full_name": (updated or customer).full_name,
            "phone": (updated or customer).phone,
            "loyalty_tier": (updated or customer).loyalty_tier,
            "total_points": new_total,
        },
        "points_awarded": points_awarded,
        "amount_idr": amount,
        "multiplier": multiplier,
        "was_created": was_created,
        "notification_sent": notified,
        "password_link": link,
    })


class CashierPasswordLinkRequest(BaseModel):
    customer_id: str = Field(..., min_length=1, max_length=64)


@router.post("/loyalty/cashier/password-link")
async def cashier_send_password_link(payload: CashierPasswordLinkRequest,
                                     user: dict = Depends(require_perm("loyalty.transaction.create"))):
    """M-289: kirim (ulang) tautan sandi ke WhatsApp member. Hanya hasilnya yang dijawab, tidak pernah tautannya."""
    from services import member_password
    return ok_envelope(await member_password.send_link(payload.customer_id, actor=user["id"]))


@router.get("/loyalty/cashier/lookup")
async def cashier_lookup_customer(
    phone: str = Query(..., description="Customer phone number"),
    user: dict = Depends(require_any_perm("loyalty.transaction.create", "loyalty.redemption.create",
                                          "admin.loyalty.manage_customers")),  # POS-11: member PII
    db=Depends(get_db),
):
    """Quick lookup customer by phone for cashier UI.

    Returns customer info if found, or null (no 404) — cashier will auto-create. Nomor yang tidak sah ditolak di sini,
    bukan sesudah kasir mengisi semuanya.
    """
    from services.customer_service import get_customer_by_phone, require_phone
    from services.loyalty_service import TIER_MULTIPLIERS

    customer = await get_customer_by_phone(db, phone)
    if not customer:
        require_phone(phone)
        return ok_envelope(None)

    multiplier = TIER_MULTIPLIERS.get(customer.loyalty_tier, 1.0)

    return ok_envelope({
        "id": customer.id,
        "full_name": customer.full_name,
        "phone": customer.phone,
        "loyalty_tier": customer.loyalty_tier,
        "total_points": customer.total_points,
        "lifetime_points": customer.lifetime_points,
        "multiplier": multiplier,
        "is_auto_created": getattr(customer, "is_auto_created", False),
    })
