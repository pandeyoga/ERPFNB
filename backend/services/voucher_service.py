"""Voucher service untuk Sprint C - Voucher Redemption di Outlet.

Configurable rules via System Settings:
  - voucher.rules.allow_multiple_per_sale
  - voucher.rules.require_customer_phone
  - voucher.rules.max_discount_amount
  - voucher.ui.accepted_formats_hint
"""
import logging
import uuid
from datetime import datetime, timezone
from typing import Optional

from core.claims import claim_transition
from core.clock import date_label, local_date_str, today_str
from core.db import get_db
from core.exceptions import ConflictError
from core.money import cents_to_float, read_cents
from models.reward import reward_benefit
from services import outlet_reads
from services._hr import voucher as company_vouchers
from services.reward_service import redemption_benefits
from services.system_settings_service import get_value

logger = logging.getLogger("aurora.voucher")
MEMBER, COMPANY = "member", "company"
COMPANY_NAME = "Voucher perusahaan"


async def get_voucher_rules() -> dict:
    """Ambil konfigurasi rules voucher dari System Settings.
    
    Returns dict dengan keys:
      - allow_multiple_per_sale (bool, default False)
      - require_customer_phone (bool, default False)
      - max_discount_amount (float|None)
      - accepted_formats_hint (str, untuk helper text UI)
    """
    return {
        "allow_multiple_per_sale": (await get_value("voucher.rules.allow_multiple_per_sale") or "false").lower() == "true",
        "require_customer_phone": (await get_value("voucher.rules.require_customer_phone") or "false").lower() == "true",
        "max_discount_amount": _parse_float(await get_value("voucher.rules.max_discount_amount")),
        "accepted_formats_hint": await get_value("voucher.ui.accepted_formats_hint") or "Masukkan kode voucher (contoh: VCH12345)",
    }


def _parse_float(val: Optional[str]) -> Optional[float]:
    if not val:
        return None
    try:
        return float(val)
    except (ValueError, TypeError):
        return None


async def validate_voucher(code: str, *, outlet_id: Optional[str] = None, sales_date: Optional[str] = None,
                           customer_phone: Optional[str] = None, for_discount: bool = False,
                           voucher_type: Optional[str] = None, held_by: Optional[str] = None) -> dict:
    """Periksa satu kode di kedua jenis voucher (M-277): voucher member (hadiah poin) dan voucher terbitan perusahaan, yang
    berlaku di semua toko. Bentuk jawaban = `_validate_member` + `voucher_type`. Kode yang bisa dipakai di dua jenis
    sekaligus → `ambiguous`; kasir memilih lewat `voucher_type`."""
    company = None if voucher_type == MEMBER else await _validate_company(code, on=sales_date or today_str(), held_by=held_by)
    if voucher_type == COMPANY:
        return company or _not_found(code)
    member = await _validate_member(code, outlet_id=outlet_id, sales_date=sales_date, customer_phone=customer_phone,
                                    for_discount=for_discount, held_by=held_by)
    member["voucher_type"] = MEMBER
    if not company or (member["valid"] and not company["valid"]):
        return member
    if member["valid"]:
        return {**member, "valid": False, "status": "ambiguous", "voucher_type": None, "choices": [
                    {"voucher_type": x["voucher_type"], "reward_name": x["reward_name"], "benefit_label": x["benefit_label"]}
                    for x in (member, company)],
                "message": "Kode ini ada di voucher member dan voucher perusahaan. Lihat voucher yang dibawa pelanggan, lalu "
                           "pilih jenisnya di layar Voucher Redemption."}
    return company if company["valid"] or member["status"] == "invalid" else member


def _not_found(code: str) -> dict:
    return {"valid": False, "status": "invalid", "discount_type": None, "discount_value": 0, "reward_name": "", "expiry": None,
            "customer_id": None, "message": f"Kode voucher '{(code or '').strip().upper()}' tidak ditemukan"}


async def _validate_company(code: str, *, on: str, held_by: Optional[str] = None) -> Optional[dict]:
    """Voucher terbitan perusahaan dalam bentuk jawaban `validate_voucher`; None bila kodenya tidak ada. Nilainya sudah
    dijanjikan di vouchernya, jadi tidak dipotong batas `max_discount_amount` (batas itu untuk hadiah member)."""
    v = await company_vouchers.find_by_code(code)
    if not v:
        return None
    benefit = reward_benefit("voucher", "fixed", cents_to_float(read_cents(v, "value")))
    held = bool(held_by) and v["status"] == "redeemed" and v.get("redeemed_ref") == held_by      # M-462, lihat `held_by` di bawah
    problem = None if held else await company_vouchers.why_unusable(v, on=on)
    if not problem and not held:
        in_sales = await outlet_reads.voucher_in_sales_message(v["code"])
        problem = ("used", in_sales) if in_sales else None
    return {"valid": not problem, "status": problem[0] if problem else "valid", "voucher_type": COMPANY, **benefit,
            "max_discount_amount": None, "reward_name": COMPANY_NAME, "expiry": v.get("expire_date"), "customer_id": None,
            "message": problem[1] if problem else f"Voucher valid. {benefit['benefit_label']}, sekali pakai."}


async def _validate_member(
    code: str,
    *,
    outlet_id: Optional[str] = None,
    sales_date: Optional[str] = None,
    customer_phone: Optional[str] = None,
    for_discount: bool = False,
    held_by: Optional[str] = None,
) -> dict:
    """Validasi kode hadiah loyalty (Voucher Redemption & Daily Sales).
    
    Args:
        code: Kode voucher
        outlet_id: Optional outlet_id untuk validasi outlet-specific
        sales_date: Optional tanggal sales untuk validasi periode
        customer_phone: Optional customer phone untuk validasi customer-bound voucher
        for_discount: True = dipakai sebagai potongan harga (Daily Sales): kode barang/menu dan voucher yang nilainya
            belum diatur dijawab `not_allowed`
        held_by: id Daily Sales yang sedang diperbaiki. Voucher yang sudah dipakai laporan itu sendiri tetap sah (M-462)
    
    Returns:
        {
            "valid": bool,
            "status": "valid" | "invalid" | "expired" | "used" | "customer_mismatch" | "not_allowed",
            "discount_type": "percentage" | "fixed" | "item" | None (voucher lama yang isinya belum diatur admin),
            "discount_value": float | None,
            "benefit_label": str (isi hadiah untuk dibaca kasir),
            "max_discount_amount": float | None (batas rupiah potongan, untuk hitungan persen di layar),
            "reward_name": str,
            "expiry": str (ISO date) | None,
            "customer_id": str | None,
            "message": str (error/info message)
        }
    """
    db = get_db()
    rules = await get_voucher_rules()
    
    code_clean = (code or "").strip().upper()
    if not code_clean:
        return {
            "valid": False,
            "status": "invalid",
            "discount_type": None,
            "discount_value": 0,
            "reward_name": "",
            "expiry": None,
            "customer_id": None,
            "message": "Kode voucher wajib diisi",
        }
    
    # Cari redemption dengan voucher_code (dari reward_service.redeem_reward)
    redemption = await db.redemptions.find_one({"voucher_code": code_clean})
    if not redemption:
        return _not_found(code_clean)
    
    # M-462: laporan yang dibuka kembali tetap memegang vouchernya, juga bila masa berlakunya lewat sementara diperbaiki
    held = bool(held_by) and redemption.get("status") == "claimed" and redemption.get("claimed_reference_id") == held_by

    # Check status
    if redemption.get("status") == "expired":
        return {
            "valid": False,
            "status": "expired",
            "discount_type": None,
            "discount_value": 0,
            "reward_name": redemption.get("reward_name", ""),
            "expiry": redemption.get("expires_at"),
            "customer_id": redemption.get("customer_id"),
            "message": _member_expired(redemption),
        }
    
    if redemption.get("status") == "claimed" and not held:
        return {
            "valid": False,
            "status": "used",
            "discount_type": None,
            "discount_value": 0,
            "reward_name": redemption.get("reward_name", ""),
            "expiry": redemption.get("expires_at"),
            "customer_id": redemption.get("customer_id"),
            "message": await _member_used(redemption),
        }
    
    # Check expiry date (handle both datetime objects and ISO strings)
    expires_at = redemption.get("expires_at")
    if expires_at and not held:
        try:
            if isinstance(expires_at, datetime):
                expiry_dt = expires_at if expires_at.tzinfo else expires_at.replace(tzinfo=timezone.utc)
            else:
                expiry_dt = datetime.fromisoformat(str(expires_at).replace("Z", "+00:00"))
            if datetime.now(timezone.utc) > expiry_dt:
                # Auto-mark as expired — P1-7 (G1): hanya dari `pending` (voucher yang baru saja dipakai kasir
                # di permintaan lain tidak ditimpa menjadi "expired")
                await db.redemptions.update_one(
                    {"id": redemption["id"], "status": "pending"},
                    {"$set": {"status": "expired", "updated_at": datetime.now(timezone.utc)}},
                )
                return {
                    "valid": False,
                    "status": "expired",
                    "discount_type": None,
                    "discount_value": 0,
                    "reward_name": redemption.get("reward_name", ""),
                    "expiry": expires_at,
                    "customer_id": redemption.get("customer_id"),
                    "message": _member_expired(redemption),
                }
        except (ValueError, AttributeError):
            pass
    
    used_in = await outlet_reads.voucher_in_sales_message(code_clean)
    if used_in:
        return {
            "valid": False,
            "status": "used",
            "discount_type": None,
            "discount_value": 0,
            "reward_name": redemption.get("reward_name", ""),
            "expiry": expires_at,
            "customer_id": redemption.get("customer_id"),
            "message": used_in,
        }

    # Check customer binding (jika rules require_customer_phone)
    voucher_customer_id = redemption.get("customer_id")
    if voucher_customer_id and customer_phone:
        # Lookup customer by phone untuk match customer_id
        from services.customer_service import get_customer_by_phone
        customer = await get_customer_by_phone(db, customer_phone)
        if not customer or customer.id != voucher_customer_id:
            if rules["require_customer_phone"]:
                return {
                    "valid": False,
                    "status": "customer_mismatch",
                    "discount_type": None,
                    "discount_value": 0,
                    "reward_name": redemption.get("reward_name", ""),
                    "expiry": expires_at,
                    "customer_id": voucher_customer_id,
                    "message": "Voucher ini milik customer lain",
                }
    
    # M-284: isi voucher dari penukarannya/rewardnya; tanpa data = "belum diatur" (dulu ditebak Rp10.000)
    benefit = (await redemption_benefits([redemption]))[redemption.get("id")]
    name = redemption.get("reward_name", "")
    cap = rules["max_discount_amount"] or None
    if benefit["discount_type"] == "fixed" and cap and benefit["discount_value"] > cap:
        benefit = reward_benefit("voucher", "fixed", cap)      # batas rupiah; potongan persen dibatasi saat dihitung

    result = {
        "valid": True,
        "status": "valid",
        **benefit,
        "max_discount_amount": cap,
        "reward_name": name,
        "expiry": expires_at,
        "customer_id": voucher_customer_id,
        "redemption_id": redemption.get("id"),
    }
    if benefit["discount_type"] is None:
        result["message"] = ("Kode valid, tetapi nilai potongannya belum diatur. Minta admin mengisi jenis dan nilai "
                             f"potongan reward \"{name}\" di Loyalty > Rewards.")
    elif benefit["discount_type"] == "item":
        result["message"] = f"Kode valid. Serahkan ke pelanggan: {name}."
    else:
        result["message"] = f"Voucher valid. {benefit['benefit_label']}."
    if for_discount and benefit["discount_type"] not in ("percentage", "fixed"):
        result.update(valid=False, status="not_allowed")
        if benefit["discount_type"] == "item":
            result["message"] = (f"Kode ini untuk barang atau menu ({name}), bukan potongan harga. Serahkan lewat menu "
                                 "Voucher Redemption.")
    return result


# L-54 / E-75 (audit data 2026-12-12): `consume_voucher` dihapus — kode mati tanpa pemanggil (backend, frontend, agen AI).
# Klaim voucher penjualan harian = `outlet_service._claim_voucher` (CAS `pending → claimed`); voucher
# perusahaan = `services/_hr/voucher.redeem_voucher` / `redeem_in_sales` (klaim atomik `core/claims`).


# ── Voucher Redemption Station (Sprint CRM-B) — P3 / G8 (audit data 2026-12-12, De3) ──────────────────────────────
# Query & klaim `redemptions` dulu ditulis langsung di `routers/outlet.py`; dipindah ke modul pemilik ini tanpa
# mengubah bentuk respons. Router tetap memegang izin & lingkup toko (`enforce_outlet_scope`/`scoped_outlet_ids`).

def parse_dt(val) -> Optional[datetime]:
    """Datetime aware (UTC) dari nilai tersimpan (objek datetime atau teks ISO); None bila kosong/tidak terbaca."""
    if val is None:
        return None
    if isinstance(val, datetime):
        return val if val.tzinfo else val.replace(tzinfo=timezone.utc)
    try:
        return datetime.fromisoformat(str(val).replace("Z", "+00:00"))
    except Exception:  # noqa: BLE001 — nilai lama tak terbaca = tanpa kedaluwarsa
        return None


async def pending_customer_vouchers(customer_id: str, *, now: datetime, limit: int = 50) -> list[dict]:
    """Voucher `pending` milik pelanggan (terbaru dulu). Yang lewat `expires_at` ditandai `expired` dulu — atomik per
    dokumen (filter `status: pending`), klaim kasir yang bersamaan tidak tertimpa."""
    db = get_db()
    await db.redemptions.update_many(
        {"customer_id": customer_id, "status": "pending", "expires_at": {"$lt": now}},
        {"$set": {"status": "expired", "updated_at": now}},
    )
    return await db.redemptions.find({"customer_id": customer_id, "status": "pending"}).sort(
        "created_at", -1).to_list(limit)


async def redemption_by_code(code: str) -> Optional[dict]:
    """Dokumen redemption untuk kode voucher (sudah dinormalkan huruf besar); None bila tidak ada."""
    return await get_db().redemptions.find_one({"voucher_code": code})


async def _member_used(r: dict) -> str:
    return await outlet_reads.voucher_used_message(r["voucher_code"], r.get("claimed_outlet_id"), r.get("claimed_at"))


def _member_expired(r: dict) -> str:
    day = local_date_str(r.get("expires_at"))
    return f"Voucher {r['voucher_code']} sudah kedaluwarsa" + (f". Masa berlakunya sampai {date_label(day)}." if day else ".")


async def claim_at_outlet(code: str, *, outlet_id: Optional[str], user: dict, staff_note: Optional[str] = None,
                          voucher_type: Optional[str] = None) -> dict:
    """Pakai voucher di kasir, jenis apa pun (M-277). Voucher perusahaan terpakai senilai penuh, sekali untuk semua toko,
    beserta jurnalnya (`company_vouchers.redeem_voucher`)."""
    if not voucher_type:
        found = await validate_voucher(code)
        if found["status"] == "ambiguous":
            return {"success": False, "status": "ambiguous", "message": found["message"], "choices": found["choices"]}
        voucher_type = found["voucher_type"] if "voucher_type" in found else MEMBER
    if voucher_type == MEMBER:
        return await _claim_member(code, outlet_id=outlet_id, staff_id=user.get("id"), staff_note=staff_note)
    v = await company_vouchers.redeem_voucher(code, {"outlet_id": outlet_id, "ref": staff_note}, user=user)
    label = reward_benefit("voucher", "fixed", v["redeemed_amount"])["benefit_label"]
    return {"success": True, "message": f"Voucher dipakai. {label} dari tagihan pelanggan.", "voucher_type": COMPANY,
            "reference_id": v["id"], "reward_name": COMPANY_NAME, "benefit_label": label, "voucher_code": v["code"],
            "claimed_at": v["redeemed_at"]}


async def _claim_member(code: str, *, outlet_id: Optional[str], staff_id: Optional[str],
                        staff_note: Optional[str]) -> dict:
    """Klaim voucher loyalty di kasir (`POST /api/outlet/vouchers/claim`) — `pending → claimed` compare-and-set
    (SEC-02): klaim bersamaan → satu yang menang, sisanya "already_claimed". Voucher kedaluwarsa ditandai `expired`
    hanya dari `pending` (P1-7 / G1: klaim yang sudah/sedang terjadi tidak tertimpa). Mengembalikan isi respons."""
    db = get_db()
    now = datetime.now(timezone.utc)
    redemption = await redemption_by_code(code)
    if not redemption:
        return {"success": False, "message": f"Voucher '{code}' tidak ditemukan"}

    expires = parse_dt(redemption.get("expires_at"))
    if expires and now > expires:
        await db.redemptions.update_one(
            {"id": redemption["id"], "status": "pending"},
            {"$set": {"status": "expired", "updated_at": now}},
        )
        if redemption.get("status") == "claimed":
            return {"success": False, "message": await _member_used(redemption),
                    "status": "already_claimed", "reference_id": redemption.get("claimed_reference_id", "")}
        return {"success": False, "message": _member_expired(redemption), "status": "expired"}

    current_status = redemption.get("status")
    if current_status == "claimed":   # idempoten: kode yang sama sudah diklaim
        return {"success": False, "message": await _member_used(redemption), "status": "already_claimed",
                "reference_id": redemption.get("claimed_reference_id", "")}
    if current_status == "expired":
        return {"success": False, "message": _member_expired(redemption), "status": "expired"}
    if current_status != "pending":
        return {"success": False, "message": f"Status voucher tidak valid: {current_status}"}
    used_in = await outlet_reads.voucher_in_sales_message(code)
    if used_in:
        return {"success": False, "message": used_in, "status": "in_daily_sales"}

    reference_id = str(uuid.uuid4())
    try:    # SEC-02 / M-285: satu kode diserahkan satu kali, juga saat dua kasir menekan bersamaan
        await claim_transition("redemptions", redemption["id"], "pending", "claimed", set_fields={
            "claimed_at": now,
            "claimed_by_user_id": staff_id,
            "claimed_outlet_id": outlet_id,
            "claimed_reference_type": "outlet_redeem",
            "claimed_reference_id": reference_id,
            "staff_note": staff_note or "",
            "updated_at": now,
        })
    except ConflictError:
        return {"success": False, "message": f"Voucher {code} baru saja dipakai di kasir lain.", "status": "already_claimed"}
    return {
        "success": True,
        "message": "Voucher berhasil diklaim!",
        "reference_id": reference_id,
        "reward_name": redemption.get("reward_name"),
        "benefit_label": (await redemption_benefits([redemption]))[redemption["id"]]["benefit_label"],
        "voucher_code": code,
        "claimed_at": now.isoformat(),
    }


async def claimed_since(since: datetime, *, outlet_ids: Optional[list[str]], limit: int) -> list[dict]:
    """Voucher yang diklaim (kasir/penjualan harian) sejak `since`, terbaru dulu; `outlet_ids` None = semua toko."""
    query: dict = {
        "status": "claimed",
        "claimed_reference_type": {"$in": ["outlet_redeem", "daily_sales"]},
        "$or": [{"claimed_at": {"$gte": since}}, {"claimed_at": {"$gte": since.isoformat()}}],
    }
    if outlet_ids is not None:
        query["claimed_outlet_id"] = {"$in": outlet_ids}
    return await get_db().redemptions.find(query).sort("claimed_at", -1).limit(limit).to_list(limit)


async def company_used_since(since: datetime, *, outlet_ids: Optional[list[str]], limit: int) -> list[dict]:
    """Voucher perusahaan yang dipakai sejak `since`, dalam bentuk baris log hari ini (M-277)."""
    return [{"id": v["id"], "voucher_code": v["code"], "reward_name": COMPANY_NAME, "voucher_type": COMPANY,
             "benefit_label": reward_benefit("voucher", "fixed", cents_to_float(read_cents(v, "redeemed_amount")))["benefit_label"],
             "claimed_at": v["redeemed_at"], "reference_id": v.get("redeemed_ref")}
            for v in await company_vouchers.redeemed_since(since, outlet_ids=outlet_ids, limit=limit)]
