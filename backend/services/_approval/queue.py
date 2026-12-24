"""Antrean persetujuan — fungsi baca RESMI untuk "dokumen menunggu persetujuan" (satu angka, satu fungsi).

Persetujuan disimpan tertanam per dokumen (`approval_chain`) di koleksi pemilik dokumennya; tidak ada koleksi
`approval_steps` (audit skema data 11 Des 2026, B4). Semua konsumen — Pusat Persetujuan (`routers/approvals.py`),
Beranda, Briefing harian, Digest Owner, jadwal laporan — wajib memakai `build_queue` / `pending_count` /
`pending_counts` di sini, bukan menulis query sendiri.
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Optional

from core.db import get_db, serialize
from core.exceptions import NotFoundError
from core.money import cents_to_float, read_cents
from core.security import SCOPE_ALL_KEY, attach_outlet_scope, doc_in_scope, get_user_permissions, load_scoped

from services._approval.constants import ENTITY_FILTERS
from services._approval.delegations import _check_delegation
from services._approval.evaluator import compute_amount, evaluate
from services._approval.permissions import FINANCE_SOD_TYPES, SOD_OVERRIDE_PERM, _user_matches_step, maker_of
from services._inventory.movement_types import reason_label
from services._inventory.units import fmt_qty
from services._outlet_budget._common import pr_estimate_sen

# Field nominal per jenis dokumen tanpa workflow (dibaca dalam sen — ADR-0012; `overtime` memakai jam, bukan uang)
_LEGACY_AMOUNT_FIELD = {
    "purchase_order": "grand_total",
    "employee_advance": "principal",
    "reimbursement": "amount",
    "cash_voucher": "total",
    "fund_transfer": "amount",
    "credit_note": "total",
    "petty_cash": "amount",
    "urgent_purchase": "total",
}

# Pengajuan Saya (self-service): penyetuju tidak boleh menyetujui pengajuannya sendiri
SELF_SERVICE_TYPES = ("reimbursement", "overtime")


def scope_fields(entity_type: str) -> tuple[str, ...]:
    """Field toko dokumen persetujuan untuk cek lingkup (S-09): transfer punya dua toko, sisanya `outlet_id`."""
    return ("from_outlet_id", "to_outlet_id") if entity_type == "stock_transfer" else ("outlet_id",)


def _adjustment_summary(d: dict) -> str:
    """"Terbuang: Susu UHT −2 liter, dan 1 barang lain" — nominal saja tidak menunjukkan arah tambah/kurang stok (M-193)."""
    lines = d.get("lines") or []
    parts = [f"{ln.get('item_name') or ln.get('item_id')} {fmt_qty(ln.get('qty_delta'), sign=True)} {ln.get('unit') or ''}".strip()
             for ln in lines[:2]]
    if len(lines) > 2:
        parts.append(f"dan {len(lines) - 2} barang lain")
    return f"{reason_label(d.get('reason'))}: {', '.join(parts)}"


# entity_type → koleksi, status menunggu, label nominal, judul, [ringkasan isi], tautan, id sekunder
ENTITY_QUERY_PROFILES = {
    "purchase_request": {
        "collection": "purchase_requests",
        "statuses": ["submitted", "awaiting_approval"],
        "status_field": "status",
        "amount_label": "Total Estimasi",
        "describe": lambda d: d.get("doc_no") or (d.get("id", "")[:8]),
        "link": lambda d: f"/procurement/pr/{d.get('id')}",
        "secondary": "outlet_id",
    },
    "purchase_order": {
        "collection": "purchase_orders",
        "statuses": ["awaiting_approval"],
        "status_field": "status",
        "amount_label": "Grand Total",
        "describe": lambda d: d.get("doc_no") or (d.get("id", "")[:8]),
        "link": lambda d: f"/procurement/po/{d.get('id')}",
        "secondary": "vendor_id",
    },
    "stock_adjustment": {
        "collection": "adjustments",
        "statuses": ["submitted", "awaiting_approval"],
        "status_field": "status",
        "amount_label": "Total Value",
        "summary": _adjustment_summary,
        "describe": lambda d: d.get("doc_no") or (d.get("id", "")[:8]),
        "link": lambda d: "/inventory/movements-hub?type=adjustments",
        "secondary": "outlet_id",
    },
    "employee_advance": {
        "collection": "employee_advances",
        "statuses": ["submitted", "awaiting_approval"],
        "status_field": "status",
        "amount_label": "Principal",
        "describe": lambda d: d.get("doc_no") or f"Kasbon {d.get('employee_name','?')}",
        "link": lambda d: "/hr/compensation?tab=advances",
        "secondary": "employee_id",
    },
    "payment_request": {
        "collection": "payment_requests",
        "statuses": ["submitted", "awaiting_approval"],
        "status_field": "status",
        "amount_label": "Amount",
        "describe": lambda d: d.get("doc_no") or d.get("title") or (d.get("id", "")[:8]),
        "link": lambda d: f"/finance/payments/{d.get('id')}",
        "secondary": "outlet_id",
    },
    "budget": {
        "collection": "budgets",
        "statuses": ["submitted", "awaiting_approval"],
        "status_field": "approval_status",
        "amount_label": "Total Anggaran",
        "describe": lambda d: d.get("name") or (d.get("id", "")[:8]),
        "link": lambda _d: "/finance/budget-hub?tab=manage",
        "secondary": "outlet_id",
    },
    # Pengajuan Saya (self-service, audit 30 Nov F2) — satu kotak persetujuan
    "reimbursement": {
        "collection": "reimbursements",
        "statuses": ["submitted"],
        "status_field": "status",
        "amount_label": "Nominal",
        "describe": lambda d: f"{d.get('doc_no')} · Reimburse {d.get('employee_name', '?')}",
        "link": lambda d: "/hr/requests?tab=reimburse",
        "secondary": "employee_id",
    },
    "overtime": {
        "collection": "overtime_requests",
        "statuses": ["submitted"],
        "status_field": "status",
        "amount_label": "Jam",
        "describe": lambda d: f"{d.get('doc_no')} · Lembur {d.get('employee_name', '?')} {d.get('date', '')}",
        "link": lambda d: "/hr/requests?tab=overtime",
        "secondary": "employee_id",
    },
    # Kas & Bank (audit 30 Nov F3a) — voucher BKM/BKK/BBM/BBK & pemindahan dana
    "cash_voucher": {
        "collection": "cash_vouchers",
        "statuses": ["submitted"],
        "status_field": "status",
        "amount_label": "Nominal",
        "describe": lambda d: f"{d.get('doc_no')} · {d.get('counterparty') or d.get('description') or d.get('account_name') or ''}".rstrip(" ·"),
        "link": lambda d: "/finance/cash-bank?tab=vouchers",
        "secondary": "account_id",
    },
    "fund_transfer": {
        "collection": "fund_transfers",
        "statuses": ["submitted"],
        "status_field": "status",
        "amount_label": "Nominal",
        "describe": lambda d: f"{d.get('doc_no')} · {d.get('from_account_name')} → {d.get('to_account_name')}",
        "link": lambda d: "/finance/cash-bank?tab=transfers",
        "secondary": "from_account_id",
    },
    # Nota & Refund (audit 30 Nov F3c) — CN / DN / RFD
    "credit_note": {
        "collection": "credit_notes",
        "statuses": ["submitted"],
        "status_field": "status",
        "amount_label": "Nominal",
        "describe": lambda d: f"{d.get('doc_no')} · {d.get('counterparty') or d.get('reason') or ''}".rstrip(" ·"),
        "link": lambda d: {"ar_credit_note": "/finance/ar?tab=credit-notes", "ap_debit_note": "/finance/ap?tab=debit-notes"}
                          .get(d.get("kind"), "/finance/sales-refunds"),
        "secondary": "outlet_id",
    },
    # Kas kecil toko (isi ulang/penyesuaian) — yang menunggu menahan tutup harian, jadi harus terlihat oleh penyetujunya
    "petty_cash": {
        "collection": "petty_cash_transactions",
        "statuses": ["pending_approval"],
        "status_field": "status",
        "amount_label": "Nominal",
        "describe": lambda d: " · ".join(x for x in (
            {"replenish": "Isi ulang", "adjustment": "Penyesuaian"}.get(d.get("type"), "Kas kecil"),
            d.get("txn_date"), d.get("description")) if x),
        "link": lambda d: "/outlet/petty-cash",
        "secondary": "outlet_id",
    },
    "urgent_purchase": {
        "collection": "urgent_purchases",
        "statuses": ["submitted"],
        "status_field": "status",
        "amount_label": "Total",
        # isi belanja ikut tampil: GM/Owner memutuskan dari antrean (portal Outlet tidak terbuka bagi mereka)
        "describe": lambda d: " · ".join(x for x in (
            ", ".join(str(i.get("name")) for i in (d.get("items") or [])[:3] if i.get("name")),
            d.get("vendor_text"), d.get("purchase_date"), d.get("notes")) if x) or "Pembelian mendadak",
        "link": lambda d: "/outlet/urgent-purchase",
        "secondary": "outlet_id",
    },
    "leave_request": {
        "collection": "leave_requests",
        "statuses": ["submitted", "awaiting_approval"],
        "status_field": "status",
        "amount_label": "Hari",
        "describe": lambda d: d.get("doc_no") or f"Cuti {d.get('employee_name', d.get('employee_id','?'))[:16]} ({d.get('leave_type','')})",
        "link": lambda d: "/hr/leaves",
        "secondary": "employee_id",
    },
    "stock_transfer": {
        "collection": "transfers",
        "statuses": ["submitted", "awaiting_approval"],
        "status_field": "status",
        "amount_label": "Total Value",
        "describe": lambda d: d.get("doc_no") or (d.get("id", "")[:8]),
        "link": lambda d: f"/inventory/transfers/{d.get('id')}",
        "secondary": "outlet_id",
    },
    "ar_invoice": {
        "collection": "ar_invoices",
        "statuses": ["submitted", "awaiting_approval"],
        "status_field": "status",
        "amount_label": "Total Invoice",
        "describe": lambda d: d.get("invoice_no") or (d.get("id", "")[:8]),
        "link": lambda d: "/finance/ar?tab=ar-invoices",
        "secondary": "customer_name",
    },
}

QUEUE_ENTITY_LABELS = {
    "purchase_request":  "Purchase Request",
    "purchase_order":    "Purchase Order",
    "stock_adjustment":  "Stock Adjustment",
    "employee_advance":  "Employee Advance",
    "payment_request":   "Payment Request",
    "budget":            "Budget",
    "leave_request":     "Leave Request",
    "reimbursement":     "Reimburse",
    "overtime":          "Lembur",
    "cash_voucher":      "Voucher Kas/Bank",
    "fund_transfer":     "Pemindahan Dana",
    "credit_note":       "Nota & Refund",
    "petty_cash":        "Kas Kecil",
    "urgent_purchase":   "Urgent Purchase",
    "stock_transfer":    "Stock Transfer",
    "ar_invoice":        "AR Invoice",
}


def default_required_perms(entity_type: str) -> list[str]:
    """Izin penyetuju untuk dokumen tanpa workflow (persetujuan satu langkah lama)."""
    return {
        "purchase_request": ["procurement.pr.approve"],
        "purchase_order":   ["procurement.po.approve", "procurement.po.send"],
        "stock_adjustment": ["inventory.adjustment.approve"],
        "employee_advance": ["hr.advance.approve"],
        "payment_request":  ["finance.payment.approve"],
        "budget":           ["finance.budget.update"],
        "leave_request":    ["hr.leave.approve"],
        "reimbursement":    ["hr.reimburse.approve"],
        "overtime":         ["hr.overtime.approve"],
        "cash_voucher":     ["finance.voucher.approve", "finance.voucher.approve_high"],
        "fund_transfer":    ["finance.voucher.approve", "finance.voucher.approve_high"],
        "credit_note":      ["finance.voucher.approve", "finance.voucher.approve_high"],
        "petty_cash":       ["finance.payment.approve", "outlet.daily_sales.validate"],
        "urgent_purchase":  ["finance.payment.approve"],
        "stock_transfer":   ["inventory.adjustment.approve"],
        "ar_invoice":       ["finance.ar.send"],
    }.get(entity_type, [])


# Jenis yang mensyaratkan SEMUA izin penyetujunya (route-nya `require_perm(a, b)`); jenis lain cukup salah satu.
ALL_PERMS_TYPES = ("petty_cash",)


def holds_required(entity_type: str, perms, required) -> bool:
    """Pemegang `perms` memenuhi izin penyetuju `required` jenis dokumen ini (dipakai antrean & quick-action)."""
    need = all if entity_type in ALL_PERMS_TYPES else any
    return "*" in perms or need(p in perms for p in required)


def legacy_amount(entity_type: str, entity: dict) -> float:
    """Nominal dokumen bila workflow tidak menghitungnya (dokumen tanpa workflow) — rupiah dari integer sen.
    Lembur (`overtime`) memakai jumlah jam (label antrean "jam"), bukan nominal."""
    if entity_type == "purchase_request":
        return cents_to_float(pr_estimate_sen(entity.get("lines"), price_keys=("est_cost",)))
    if entity_type == "stock_adjustment":
        return cents_to_float(abs(read_cents(entity, "total_value")))
    if entity_type == "overtime":
        return float(entity.get("hours", 0) or 0)
    field = _LEGACY_AMOUNT_FIELD.get(entity_type)
    return cents_to_float(read_cents(entity, field)) if field else 0.0


# Dokumen persetujuan yang memang tidak bernominal uang (cuti = hari, lembur = jam)
NO_NOMINAL_TYPES = ("leave_request", "overtime")


async def document_amount(entity_type: str, entity_id: str, user: dict) -> Optional[float]:
    """Nominal (rupiah) satu dokumen persetujuan dalam lingkup `user` — fungsi baca resmi untuk kanal yang hanya memegang
    id dokumen (mis. "setujui PO" lewat WhatsApp). None = nominal tidak bisa dipastikan (jenis tanpa nominal, dokumen
    tidak ada/di luar lingkup, atau nominalnya kosong) — pemanggil wajib memperlakukannya sebagai tidak diketahui."""
    profile = ENTITY_QUERY_PROFILES.get(entity_type)
    if not profile or not entity_id or entity_type in NO_NOMINAL_TYPES:
        return None
    if SCOPE_ALL_KEY not in user:                # pengguna dari luar HTTP (bot WA) belum ditandai
        user = await attach_outlet_scope(dict(user))
    try:
        doc = await load_scoped(profile["collection"], str(entity_id), user, fields=scope_fields(entity_type))
    except NotFoundError:
        return None
    entity = serialize(doc)
    return compute_amount(entity_type, entity) or legacy_amount(entity_type, entity) or None


def _deadline(step: dict, entity: dict) -> tuple[Optional[float], Optional[float], bool]:
    """→ (deadline_hours, hours_until_deadline, is_overdue) untuk langkah aktif."""
    deadline_hours = step.get("deadline_hours")
    if not deadline_hours:
        return deadline_hours, None, False
    ref_time = entity.get("submitted_at") or entity.get("created_at")
    chain = entity.get("approval_chain") or []
    if chain:
        ref_time = chain[-1].get("at") or ref_time
    try:
        ref_dt = datetime.fromisoformat(ref_time.replace("Z", "+00:00"))
        if ref_dt.tzinfo is None:
            ref_dt = ref_dt.replace(tzinfo=timezone.utc)
        elapsed = (datetime.now(timezone.utc) - ref_dt).total_seconds() / 3600
        hours_until_deadline = round(deadline_hours - elapsed, 2)
        return deadline_hours, hours_until_deadline, hours_until_deadline < 0
    except Exception:  # noqa: BLE001
        return deadline_hours, None, False


async def build_queue(
    user: Optional[dict],
    *,
    entity_types: Optional[list[str]] = None,
    min_amount: Optional[float] = None,
    outlet_only: bool = False,
) -> list[dict]:
    """Dokumen yang menunggu persetujuan, terbaru dulu.

    `user` diisi → antrean pengguna itu: hanya langkah aktif yang izinnya (dari peran, lihat
    `core.security.get_user_permissions`) cocok; pengajuan self-service miliknya sendiri tidak ikut.
    `user=None` → antrean GLOBAL: semua dokumen yang masih menunggu siapa pun (tanpa filter izin/toko) — dipakai
    konsumen tanpa pengguna seperti jadwal laporan. Untuk Super Admin ('*') hasilnya sama dengan antrean global,
    kecuali pengajuan self-service miliknya sendiri dan dokumen keuangan buatannya sendiri (SoD P2-5, kecuali izin
    eksplisit `finance.sod.override`).

    Filter opsional: `entity_types` (default semua), `min_amount` (nominal ≥), `outlet_only` (hanya toko pengguna).
    """
    db = get_db()
    if user is not None:
        user_perms = await get_user_permissions(user)
        is_super = "*" in user_perms
        user_outlets = list(user.get("outlet_ids") or [])
        if SCOPE_ALL_KEY not in user:            # pengguna dari luar HTTP (digest/bot) belum ditandai
            user = await attach_outlet_scope({**user, "permissions": sorted(user_perms)})
        # delegasi dicek per dokumen hanya bila pengguna memang punya delegasi aktif (satu query di sini)
        has_delegation = bool(await db.approval_delegations.find_one(
            {"delegate_id": user["id"], "active": True, "deleted_at": None}, {"_id": 1}))
        # P2-5 / L-42: dokumen keuangan buatan sendiri tidak masuk antrean (SoD), kecuali izin eksplisit override
        sod_override = SOD_OVERRIDE_PERM in (set(user_perms) | set(user.get("permissions") or []))
    else:
        user_perms, is_super, user_outlets, has_delegation, sod_override = set(), True, [], False, True

    types = entity_types or list(ENTITY_QUERY_PROFILES.keys())
    out: list[dict] = []
    for et in types:
        profile = ENTITY_QUERY_PROFILES.get(et)
        if not profile:
            continue
        sf = profile.get("status_field", "status")
        q = {**ENTITY_FILTERS.get(et, {}), "deleted_at": None, sf: {"$in": profile["statuses"]}}
        async for d in db[profile["collection"]].find(q, {"_id": 0}).sort("created_at", -1).limit(500):
            entity = serialize(d)
            if user is not None and et in SELF_SERVICE_TYPES and entity.get("user_id") == user["id"]:
                continue                                    # tidak menyetujui pengajuan sendiri
            if (user is not None and et in FINANCE_SOD_TYPES and not sod_override
                    and maker_of(entity) == user["id"]):
                continue                                    # SoD: pembuat tidak memutus dokumennya sendiri
            if user is not None and not is_super and not doc_in_scope(user, entity, scope_fields(et)):
                continue                                    # S-09: dokumen toko di luar lingkup pengguna
            try:
                state = await evaluate(et, entity)
            except Exception:  # noqa: BLE001
                continue
            if state.get("is_complete") or state.get("is_rejected"):
                continue
            step_idx = state.get("current_step_idx")
            steps = state.get("steps") or []
            if step_idx is None or step_idx >= len(steps):
                continue
            step = steps[step_idx]
            if is_super:
                eligible = True
            elif state.get("has_workflow"):
                # aturan yang sama dengan saat menyetujui: mode permission/role/user + delegasi (audit B14)
                eligible = await _user_matches_step(user, step, entity_type=et, perms=user_perms,
                                                    check_delegation=has_delegation)
            else:
                # Tanpa workflow → izin bawaan per dokumen / per jenis
                required = entity.get("required_perms") or default_required_perms(et)
                eligible = (not required or holds_required(et, user_perms, required)
                            or (has_delegation and await _check_delegation(user["id"], required, entity_type=et)))
            if not eligible:
                continue

            # nominal sudah rupiah tepat (cermin sen dari evaluate/legacy_amount); lembur = jam
            entity_amount = state.get("amount") or legacy_amount(et, entity) or 0
            if min_amount is not None and entity_amount < min_amount:
                continue
            if outlet_only and user_outlets:
                ent_outlet = entity.get("outlet_id")
                if ent_outlet and ent_outlet not in user_outlets:
                    continue

            deadline_hours, hours_until_deadline, is_overdue = _deadline(step, entity)
            out.append({
                "entity_type": et,
                "entity_id": entity.get("id"),
                "title": profile["describe"](entity),
                "summary": profile["summary"](entity) if profile.get("summary") else None,
                "doc_no": entity.get("doc_no"),
                "label": QUEUE_ENTITY_LABELS.get(et, et),
                "link": profile["link"](entity),
                "amount": entity_amount or None,
                "days_count": entity.get("days_count"),
                "amount_label": profile["amount_label"],
                "tier_label": (state.get("tier") or {}).get("label"),
                "current_step_idx": step_idx,
                "current_step_label": step.get("label") or f"Step {step_idx + 1}",
                "status": entity.get(sf),
                "outlet_id": entity.get("outlet_id"),
                "secondary_id": entity.get(profile["secondary"]),
                "created_at": entity.get("created_at"),
                "submitted_at": entity.get("submitted_at"),
                "created_by_name": entity.get("created_by_name") or entity.get("employee_name") or entity.get("customer_name"),
                "executed_steps": state.get("executed_steps") or [],
                "is_legacy": not state.get("has_workflow"),
                "deadline_hours": deadline_hours,
                "hours_until_deadline": hours_until_deadline,
                "is_overdue": is_overdue,
            })
    ids = list({x["outlet_id"] for x in out if x["outlet_id"]})
    names = {o["id"]: o.get("name") async for o in db.outlets.find({"id": {"$in": ids}}, {"_id": 0, "id": 1, "name": 1})} if ids else {}
    for x in out:
        x["outlet_name"] = names.get(x["outlet_id"])
    out.sort(key=lambda x: (x.get("submitted_at") or x.get("created_at") or ""), reverse=True)
    return out


def counts_of(items: list[dict]) -> dict:
    """{"total", "by_entity"} dari hasil `build_queue` (semua jenis dokumen selalu ada, 0 bila kosong)."""
    by_entity: dict[str, int] = {k: 0 for k in ENTITY_QUERY_PROFILES.keys()}
    for x in items:
        by_entity[x["entity_type"]] = by_entity.get(x["entity_type"], 0) + 1
    return {"total": len(items), "by_entity": by_entity}


async def pending_counts(user: Optional[dict] = None, **filters) -> dict:
    """Jumlah dokumen menunggu persetujuan → {"total", "by_entity"}. Semantik `user`/filter = `build_queue`."""
    return counts_of(await build_queue(user, **filters))


async def pending_count(user: Optional[dict] = None, **filters) -> int:
    """Angka resmi "dokumen menunggu persetujuan" (Beranda, Briefing, Digest, jadwal laporan).

    `user` diisi → antrean pengguna itu (sama dengan Pusat Persetujuan); `None` → semua dokumen yang menunggu.
    """
    return len(await build_queue(user, **filters))
