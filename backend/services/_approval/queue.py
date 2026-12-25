"""Antrean persetujuan — fungsi baca RESMI untuk "dokumen menunggu persetujuan" (satu angka, satu fungsi).

Persetujuan disimpan tertanam per dokumen (`approval_chain`) di koleksi pemilik dokumennya; tidak ada koleksi
`approval_steps` (audit skema data 11 Des 2026, B4). Semua konsumen — Pusat Persetujuan (`routers/approvals.py`),
Beranda, Briefing harian, Digest Owner, jadwal laporan — wajib memakai `build_queue` / `pending_count` /
`pending_counts` di sini, bukan menulis query sendiri.
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Optional

from core.clock import date_label, period_label
from core.db import get_db, serialize
from core.exceptions import NotFoundError
from core.money import HALF_UP, cents_to_float, read_cents, sum_cents, to_cents
from core.security import SCOPE_ALL_KEY, attach_outlet_scope, doc_in_scope, has_group_scope, load_scoped

from models.leave_request import LEAVE_TYPES
from services._approval.authority import decide, viewer_context
from services._approval.constants import ENTITY_FILTERS, ENTITY_PENDING, EXECUTIVE, FINANCE_MANAGER, OWNER, entity_view
from services._approval.evaluator import compute_amount, evaluate, unknown_prices
from services._approval.permissions import maker_of
from services._inventory.movement_types import reason_label
from services._inventory.notices import rp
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
    "ar_invoice_send": "total_amount",
    "stock_opname": "variance_abs_value",
    "stock_waste": "total_value",
    "transfer_shortage": "shortage_value",
    "payment_cancellation": "amount",
    "service_charge": "distributable",
    "incentive_run": "total_amount",
}

# Pengajuan Saya (self-service): penyetuju tidak boleh menyetujui pengajuannya sendiri
SELF_SERVICE_TYPES = ("reimbursement", "overtime")


def scope_fields(entity_type: str) -> tuple[str, ...]:
    """Field toko dokumen persetujuan untuk cek lingkup (S-09): transfer punya dua toko, sisanya `outlet_id`."""
    return ("from_outlet_id", "to_outlet_id") if entity_type in ("stock_transfer", "transfer_shortage") else ("outlet_id",)


def _leave_name(d: dict) -> str:
    return {t["code"]: t["name"] for t in LEAVE_TYPES}.get(d.get("leave_type"), "Cuti")


def _adjustment_summary(d: dict, reason: Optional[str] = None) -> str:
    """"Terbuang: Susu UHT −2 liter, dan 1 barang lain" — nominal saja tidak menunjukkan arah tambah/kurang stok (M-193)."""
    lines = d.get("lines") or []
    parts = [f"{ln.get('item_name') or ln.get('item_id')} {fmt_qty(ln.get('qty_delta'), sign=True)} {ln.get('unit') or ''}".strip()
             for ln in lines[:2]]
    if len(lines) > 2:
        parts.append(f"dan {len(lines) - 2} barang lain")
    return f"{reason or reason_label(d.get('reason'))}: {', '.join(parts)}"


def _po_summary(d: dict) -> Optional[str]:
    """Diskon PO disebut ke penyetuju: PO bertotal Rp 0 karena diskon 100% naik ke jenjang tertinggi (R15)."""
    off = read_cents(d, "discount_total")
    return f"Sudah dipotong diskon {rp(off)}" if off > 0 else None


def _waste_summary(d: dict) -> str:
    """"Salah masak: Susu UHT −2 liter": sebab yang dipilih pencatat, bukan alasan baku penyesuaiannya (M-194)."""
    from services._inventory.store_waste import CAUSES
    cause = CAUSES.get(d.get("waste_cause"))
    return _adjustment_summary(d, cause[0] if cause else None)


def _opname_summary(d: dict) -> str:
    """"Selisih 4 barang: lebih Rp 100.000, kurang Rp 700.000" — nominal antrean adalah jumlah keduanya (M-187)."""
    off = sum(1 for ln in d.get("lines") or [] if ln.get("counted_qty") is not None and abs(float(ln.get("variance") or 0)) >= 0.001)
    return (f"Selisih {off} barang: lebih {rp(read_cents(d, 'variance_gain_value'))}, "
            f"kurang {rp(read_cents(d, 'variance_loss_value'))}")


def _shortage_summary(d: dict) -> str:
    """"Kurang: Kopi 2 kg. Alasan: pecah di jalan" (M-197)."""
    short = [f"{ln.get('item_name') or ln.get('item_id')} {fmt_qty(ln['qty_short'])} {ln.get('unit') or ''}".strip()
             for ln in d.get("lines") or [] if float(ln.get("qty_short") or 0) > 0]
    more = f" dan {len(short) - 3} barang lain" if len(short) > 3 else ""
    return f"Kurang: {', '.join(short[:3])}{more}. Alasan: {d.get('shortage_reason') or '-'}"


def _variance_lines(d: dict) -> list[dict]:
    return (d.get("match") or {}).get("lines") or []


def _variance_sen(d: dict) -> int:
    """Selisih invoice vendor dengan PO (sen): total invoice bila itu yang menyimpang, selain itu Σ selisih harga per barang."""
    m = d.get("match") or {}
    if m.get("total_variance"):
        return abs(to_cents(m.get("diff_total") or 0, rounding=HALF_UP))
    return sum(abs(to_cents(ln.get("diff") or 0, rounding=HALF_UP)) for ln in _variance_lines(d))


def _variance_summary(d: dict) -> str:
    """"Beras 10 kg: harga PO Rp 12.000, harga invoice Rp 15.000. Invoice INV-7"."""
    units = {ln.get("po_line_index"): ln.get("unit") or "" for ln in d.get("lines") or []}
    price = [f"{ln.get('item_name') or 'Barang'} {fmt_qty(ln.get('qty'))} {units.get(ln.get('po_line_index'), '')}".strip()
             + f": harga PO {rp(to_cents(ln.get('po_unit_cost') or 0, rounding=HALF_UP))}, "
               f"harga invoice {rp(to_cents(ln.get('invoice_unit_cost') or 0, rounding=HALF_UP))}" for ln in _variance_lines(d)]
    m = d.get("match") or {}
    parts = [*price[:3], *([f"dan {len(price) - 3} barang lain"] if len(price) > 3 else [])]
    if m.get("total_variance"):
        parts.append(f"Total invoice {rp(to_cents(m.get('invoice_total') or 0, rounding=HALF_UP))}, "
                     f"total menurut PO {rp(to_cents(m.get('gr_total') or 0, rounding=HALF_UP))}")
    if d.get("invoice_no"):
        parts.append(f"Invoice {d['invoice_no']}")
    return ". ".join(parts)


def _pr_summary(d: dict) -> str:
    """"Daging Sapi 5.000 kg, Beras 500 g" + barang yang harganya belum diketahui (B-3: nominalnya belum lengkap)."""
    lines = [ln for ln in d.get("lines") or [] if isinstance(ln, dict)]
    text = ", ".join(f"{ln.get('item_name') or ln.get('name') or 'Barang'} {fmt_qty(ln.get('qty'))} {ln.get('unit') or ''}".strip()
                     for ln in lines[:3])
    if len(lines) > 3:
        text += f", dan {len(lines) - 3} barang lain"
    if unpriced := unknown_prices("purchase_request", d):
        text += f". Harga belum diketahui: {', '.join(unpriced[:3])}" + (
            f" dan {len(unpriced) - 3} lainnya" if len(unpriced) > 3 else "")
    return text


# entity_type → koleksi, status menunggu, label nominal, judul, [ringkasan isi], tautan, id sekunder
ENTITY_QUERY_PROFILES = {
    "purchase_request": {
        "collection": "purchase_requests",
        "statuses": ["submitted", "awaiting_approval"],
        "status_field": "status",
        "amount_label": "Total Estimasi",
        "summary": _pr_summary,
        "describe": lambda d: d.get("doc_no") or (d.get("id", "")[:8]),
        "link": lambda d: f"/procurement/pr/{d.get('id')}",
        "secondary": "outlet_id",
    },
    "purchase_order": {
        "collection": "purchase_orders",
        "statuses": ["awaiting_approval"],
        "status_field": "status",
        "amount_label": "Grand Total",
        "summary": _po_summary,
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
        "amount_label": "Total Beban",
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
        "describe": lambda d: f"{d.get('doc_no')} · Lembur {d.get('employee_name', '?')} {date_label(d.get('date') or '')}",
        "summary": lambda d: f"{date_label(d.get('date'))}, pukul {d.get('start_time')} sampai {d.get('end_time')}",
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
    # Kas kecil toko (isi ulang/penyesuaian/belanja di atas batas) — yang menunggu menahan tutup harian, jadi harus terlihat oleh penyetujunya
    "petty_cash": {
        "collection": "petty_cash_transactions",
        "statuses": ["pending_approval"],
        "status_field": "status",
        "amount_label": "Nominal",
        "describe": lambda d: " · ".join(x for x in (
            {"purchase": "Pengeluaran", "replenish": "Isi ulang", "adjustment": "Penyesuaian"}.get(d.get("type"), "Kas kecil"),
            d.get("txn_date") and date_label(d["txn_date"]), d.get("category_name"), d.get("description"),
            *(d.get("approval_reasons") or [])) if x),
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
            d.get("vendor_text"), d.get("purchase_date") and date_label(d["purchase_date"]), d.get("notes")) if x) or "Pembelian mendadak",
        "link": lambda d: "/outlet/urgent-purchase",
        "secondary": "outlet_id",
    },
    "leave_request": {
        "collection": "leave_requests",
        "statuses": ["submitted", "awaiting_approval"],
        "status_field": "status",
        "amount_label": "Hari",
        "describe": lambda d: d.get("doc_no") or f"{_leave_name(d)} {(d.get('employee_name') or '')[:24]}".strip(),
        "summary": lambda d: f"{_leave_name(d)}, {date_label(d.get('start_date'))} sampai {date_label(d.get('end_date'))}",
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
    # Persediaan toko (M-187, M-194, M-197): diputus modul persediaan sendiri, tanpa matriks
    "stock_opname": {
        "collection": "opname_sessions",
        "statuses": ["awaiting_approval"],
        "status_field": "status",
        "amount_label": "Selisih",
        "summary": _opname_summary,
        "describe": lambda d: f"{d.get('doc_no')} · dicatat per {date_label(d.get('opname_date') or '')}",
        "link": lambda d: f"/inventory/opname/{d.get('id')}",
        "secondary": "outlet_id",
    },
    "stock_waste": {
        "collection": "adjustments",
        "statuses": ["submitted"],
        "status_field": "status",
        "status_label": "Menunggu disahkan",
        "amount_label": "Nilai",
        "summary": _waste_summary,
        "describe": lambda d: f"{d.get('doc_no')} · {date_label(d.get('adjustment_date') or '')}",
        "link": lambda d: f"/outlet/inventory/waste?id={d.get('id')}",
        "secondary": "outlet_id",
    },
    "transfer_shortage": {
        "collection": "transfers",
        "statuses": ["awaiting_approval"],
        "status_field": "shortage_status",
        "amount_label": "Nilai kurang",
        "summary": _shortage_summary,
        "describe": lambda d: d.get("doc_no") or (d.get("id", "")[:8]),
        "link": lambda d: f"/inventory/transfers/{d.get('id')}",
        "secondary": "to_outlet_id",
    },
    # M-160/M-163: harga invoice vendor ≠ harga PO. Keputusannya satu (`procurement_service.approve_match_variance`); tidak ada
    # "tolak": selama belum disetujui hutangnya tidak bisa dibayar, atau GR-nya dibatalkan di Procurement
    "gr_price_variance": {
        "collection": "goods_receipts",
        "statuses": ["variance"],
        "status_field": "match_status",
        "amount_label": "Selisih",
        "describe": lambda d: d.get("doc_no") or (d.get("id", "")[:8]),
        "summary": _variance_summary,
        "link": lambda d: f"/procurement/gr/{d.get('id')}",
        "secondary": "vendor_id",
        "approve_label": "Setujui selisih",
        "can_reject": False,
        "note_label": "Catatan persetujuan",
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
    # M-473: staf keuangan membuat draf, orang lain (`finance.ar.send`) mengirim, atau mengembalikannya dengan alasan
    "ar_invoice_send": {
        "collection": "ar_invoices",
        "statuses": ["draft"],
        "status_field": "status",
        "amount_label": "Total Invoice",
        "describe": lambda d: f"{d.get('invoice_no')} · {d.get('customer_name') or ''}".rstrip(" ·"),
        "summary": lambda d: f"Tanggal invoice {date_label(d.get('invoice_date'))}, jatuh tempo {date_label(d.get('due_date'))}",
        "link": lambda d: f"/finance/ar?tab=ar-invoices&invoice={d.get('id')}",
        "secondary": "customer_name",
        "group_only": True,              # modul Piutang tingkat Group (routers/ar.py)
        "approve_label": "Kirim invoice",
        "version": lambda d: int(d.get("draft_version") or 0),     # dikirim balik saat memutus: isi berubah → 409
        "reject_label": "Kembalikan",
    },
    # M-467: Payment yang sudah dibayar diajukan batal; orang kedua yang berhak menyetujui Payment mengesahkan
    "payment_cancellation": {
        "collection": "payment_requests",
        "statuses": ["submitted"],
        "status_field": "cancellation_status",
        "amount_label": "Nominal",
        "describe": lambda d: f"{d.get('doc_no')} · {d.get('description') or ''}".rstrip(" ·"),
        "summary": lambda d: f"Dibayar {date_label(d.get('payment_date'))}. Alasan dibatalkan: {d.get('cancellation_reason')}",
        "link": lambda d: f"/finance/payments/{d.get('id')}",
        "secondary": "outlet_id",
        "approve_label": "Sahkan pembatalan",
    },
    # Uang karyawan hitungan HR (M-364, M-365) — disetujui manajer keuangan di Keuangan › Uang Karyawan
    "service_charge": {
        "collection": "service_charge_periods",
        "statuses": list(ENTITY_PENDING["service_charge"]),
        "status_field": "status",
        "amount_label": "Untuk karyawan",
        "describe": lambda d: d.get("doc_no") or "Service charge",
        "summary": lambda d: (f"{period_label(d['period'])}: {len(d.get('allocations') or [])} orang, "
                              f"{fmt_qty(sum(a.get('days_worked') or 0 for a in d.get('allocations') or []))} hari kerja"),
        "link": lambda d: "/finance/staff-pay?tab=service-charge",
        "secondary": "outlet_id",
    },
    "incentive_run": {
        "collection": "incentive_runs",
        "statuses": list(ENTITY_PENDING["incentive_run"]),
        "status_field": "status",
        "amount_label": "Total insentif",
        "describe": lambda d: " · ".join(x for x in (d.get("doc_no"), d.get("scheme_name")) if x) or "Insentif",
        "summary": lambda d: f"{period_label(d['period'])}: {len(d.get('allocations') or [])} penerima",
        "link": lambda d: "/finance/staff-pay?tab=incentive",
        "secondary": "outlet_id",
    },
}

QUEUE_ENTITY_LABELS = {
    "purchase_request":  "Purchase Request",
    "purchase_order":    "Purchase Order",
    "stock_adjustment":  "Stock Adjustment",
    "employee_advance":  "Kasbon",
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
    "stock_opname":      "Selisih Opname",
    "stock_waste":       "Bahan Terbuang",
    "transfer_shortage": "Kiriman Kurang",
    "gr_price_variance": "Selisih Harga Barang Datang",
    "ar_invoice":        "AR Invoice",
    "ar_invoice_send":   "Kirim AR Invoice",
    "payment_cancellation": "Pembatalan Payment",
    "service_charge":    "Service Charge",
    "incentive_run":     "Insentif",
}


def default_required_perms(entity_type: str) -> list[str]:
    """Izin penyetuju untuk dokumen tanpa workflow (persetujuan satu langkah lama)."""
    return {
        "purchase_request": ["procurement.pr.approve"],
        "purchase_order":   ["procurement.po.approve"],
        "stock_adjustment": ["inventory.adjustment.approve"],
        "employee_advance": ["hr.advance.approve"],
        "payment_request":  ["finance.payment.approve"],
        "budget":           ["executive.budget.approve"],
        "leave_request":    ["hr.leave.approve"],
        "reimbursement":    ["hr.reimburse.approve"],
        "overtime":         ["hr.overtime.approve"],
        "cash_voucher":     ["finance.voucher.approve", "finance.voucher.approve_high"],
        "fund_transfer":    ["finance.voucher.approve", "finance.voucher.approve_high"],
        "credit_note":      ["finance.voucher.approve", "finance.voucher.approve_high"],
        "petty_cash":       ["finance.payment.approve", "outlet.daily_sales.validate"],
        "urgent_purchase":  ["finance.payment.approve"],
        "stock_transfer":   ["inventory.adjustment.approve"],
        "stock_opname":     ["inventory.opname.approve"],
        "stock_waste":      ["outlet.waste.approve"],
        "transfer_shortage": ["inventory.transfer.approve_loss"],
        "gr_price_variance": ["procurement.gr.match_approve"],
        "ar_invoice":       ["finance.payment.approve"],
        "service_charge":   ["finance.staff_pay.approve"],
        "incentive_run":    ["finance.staff_pay.approve"],
        "ar_invoice_send":  ["finance.ar.send"],
        "payment_cancellation": [*FINANCE_MANAGER, *EXECUTIVE, *OWNER],    # penyetuju di matriks Payment bawaan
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
    if entity_type == "gr_price_variance":
        return cents_to_float(_variance_sen(entity))
    field = _LEGACY_AMOUNT_FIELD.get(entity_type)
    return cents_to_float(read_cents(entity, field)) if field else 0.0


# Dokumen persetujuan yang memang tidak bernominal uang (cuti = hari, lembur = jam)
NO_NOMINAL_TYPES = ("leave_request", "overtime")
# Yang dilepas lebih besar daripada nominal antreannya (selisih harga → seluruh hutang GR bisa dibayar): hanya lewat aplikasi
_APP_ONLY_TYPES = ("gr_price_variance",)


async def document_amount(entity_type: str, entity_id: str, user: dict) -> Optional[float]:
    """Nominal (rupiah) satu dokumen persetujuan dalam lingkup `user` — fungsi baca resmi untuk kanal yang hanya memegang
    id dokumen (mis. "setujui PO" lewat WhatsApp). None = nominal tidak bisa dipastikan (jenis tanpa nominal, dokumen
    tidak ada/di luar lingkup, atau nominalnya kosong) — pemanggil wajib memperlakukannya sebagai tidak diketahui."""
    profile = ENTITY_QUERY_PROFILES.get(entity_type)
    if not profile or not entity_id or entity_type in (*NO_NOMINAL_TYPES, *_APP_ONLY_TYPES):
        return None
    if SCOPE_ALL_KEY not in user:                # pengguna dari luar HTTP (bot WA) belum ditandai
        user = await attach_outlet_scope(dict(user))
    try:
        doc = await load_scoped(profile["collection"], str(entity_id), user, fields=scope_fields(entity_type))
    except NotFoundError:
        return None
    entity = serialize(doc)
    if unknown_prices(entity_type, entity):         # M-126: sebagian harga belum diketahui → nominalnya tidak diketahui
        return None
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


def _total(entity_type: str, entity: dict, state: dict) -> float:
    """Nominal baris antrean (rupiah tepat, cermin sen); lembur = jam."""
    if amount := state.get("amount") or legacy_amount(entity_type, entity):
        return amount
    if entity_type == "budget":          # budget tidak punya field total: Σ baris beban (target pendapatan bukan belanja)
        return cents_to_float(sum_cents(read_cents(ln, "amount") for ln in entity.get("lines") or []
                                        if ln.get("category") != "REV"))
    return 0


async def _parties(rows: list[tuple[dict, dict]]) -> None:
    """Isi `party` (pihak: pemasok, penerima, karyawan) & `requested_by_name` untuk dialog konfirmasi (M-100)."""
    db = get_db()

    async def names(coll: str, ids: set, field: str) -> dict:
        ids.discard(None)
        return {d["id"]: d.get(field) async for d in db[coll].find({"id": {"$in": list(ids)}}, {"_id": 0, "id": 1, field: 1})} \
            if ids else {}
    vendors = await names("vendors", {e.get("vendor_id") or (e.get("payee_id") if e.get("payee_type") == "vendor" else None)
                                      for _, e in rows}, "name")
    staff = await names("employees", {e.get("employee_id") or (e.get("payee_id") if e.get("payee_type") == "employee" else None)
                                      for _, e in rows}, "full_name")
    users = await names("users", {maker_of(e) for _, e in rows}, "full_name")
    for item, e in rows:
        transfer = f"{e.get('from_account_name')} → {e.get('to_account_name')}" if item["entity_type"] == "fund_transfer" else None
        item["party"] = (transfer or vendors.get(e.get("vendor_id")) or vendors.get(e.get("payee_id"))
                         or staff.get(e.get("payee_id")) or e.get("payee_text") or e.get("counterparty") or e.get("vendor_text")
                         or e.get("customer_name") or e.get("employee_name") or staff.get(e.get("employee_id")))
        item["requested_by_name"] = users.get(maker_of(e))


def _voucher_out(d: dict) -> Optional[dict]:
    return {"account_id": d.get("account_id"), "amount": d.get("total")} if d.get("direction") == "out" else None


def _transfer_out(d: dict) -> dict:
    from services.cash_bank_service import transfer_out
    return {"account_id": d.get("from_account_id"), "amount": transfer_out(d)}


def _note_out(d: dict) -> dict:
    from services.credit_note_service import refund_out
    return {"account_id": refund_out(d), "amount": d.get("total")}


def _payment_out(d: dict) -> dict:
    from services.payment_service import funds_source
    return funds_source(d)


# M-019: dokumen yang mengeluarkan uang dari rekening saat (atau sesudah) disetujui → {account_id, amount}
_MONEY_OUT = {"payment_request": _payment_out, "cash_voucher": _voucher_out, "fund_transfer": _transfer_out,
              "credit_note": _note_out}


async def attach_funds(rows: list[dict], user: dict) -> list[dict]:
    """Isi `funds` (saldo buku rekening bila uangnya keluar) pada baris antrean yang akan ditampilkan."""
    from services.cash_bank_service import funds_statuses
    todo = [r for r in rows if r.get("money_out")]
    for r, st in zip(todo, await funds_statuses([r["money_out"] for r in todo], user=user) if todo else []):
        r["funds"] = st
    return rows


async def build_queue(
    user: Optional[dict],
    *,
    entity_types: Optional[list[str]] = None,
    min_amount: Optional[float] = None,
    outlet_only: bool = False,
) -> list[dict]:
    """Dokumen yang menunggu persetujuan, terbaru dulu.

    `user` diisi → antrean pengguna itu: hanya dokumen yang BENAR-BENAR bisa disetujuinya sekarang (`authority.decide`,
    aturan yang sama dengan eksekusi): cocok dengan tahap berjalan, bukan pembuatnya, belum menyetujui tahap lain (M-109).
    `user=None` → antrean GLOBAL: semua dokumen yang masih menunggu siapa pun (tanpa filter izin/toko) — dipakai
    konsumen tanpa pengguna seperti jadwal laporan.

    Filter opsional: `entity_types` (default semua), `min_amount` (nominal ≥), `outlet_only` (hanya toko pengguna).
    """
    db = get_db()
    if user is not None:
        ctx = await viewer_context(user)
        is_super = "*" in ctx["perms"]
        user_outlets = list(user.get("outlet_ids") or [])
        if SCOPE_ALL_KEY not in user:            # pengguna dari luar HTTP (digest/bot) belum ditandai
            user = await attach_outlet_scope({**user, "permissions": sorted(ctx["perms"])})
    else:
        is_super, user_outlets, ctx = True, [], None

    types = entity_types or list(ENTITY_QUERY_PROFILES.keys())
    rows: list[tuple[dict, dict]] = []           # (baris antrean, dokumennya)
    for et in types:
        profile = ENTITY_QUERY_PROFILES.get(et)
        if not profile or (profile.get("group_only") and user is not None and not has_group_scope(user)):
            continue
        sf = profile.get("status_field", "status")
        q = {**ENTITY_FILTERS.get(et, {}), "deleted_at": None, sf: {"$in": profile["statuses"]}}
        async for d in db[profile["collection"]].find(q, {"_id": 0}).sort("created_at", -1).limit(500):
            entity = entity_view(et, serialize(d))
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
            verdict = await decide(et, entity, user, state=state, ctx=ctx) if user is not None else {}
            if user is not None and not verdict["can_approve"]:
                continue

            entity_amount = _total(et, entity, state)
            unknown = bool(unknown_prices(et, entity))         # M-126: nilainya bisa berapa pun → jangan tersaring
            if min_amount is not None and entity_amount < min_amount and not unknown:
                continue
            if outlet_only and user_outlets:
                ent_outlet = entity.get("outlet_id")
                if ent_outlet and ent_outlet not in user_outlets:
                    continue

            deadline_hours, hours_until_deadline, is_overdue = _deadline(step, entity)
            rows.append(({
                "entity_type": et,
                "entity_id": entity.get("id"),
                "title": profile["describe"](entity),
                "summary": profile["summary"](entity) if profile.get("summary") else None,
                "doc_no": entity.get("doc_no"),
                "label": QUEUE_ENTITY_LABELS.get(et, et),
                "link": profile["link"](entity),
                # Rp 0 yang memang tercatat (PO diskon 100%) tampil "Rp 0"; None = dokumennya tidak punya nominal
                "amount": entity_amount or (0.0 if entity.get(_LEGACY_AMOUNT_FIELD.get(et, "")) is not None else None),
                "amount_unknown": unknown,
                "days_count": entity.get("days_count"),
                "amount_label": profile["amount_label"],
                "tier_label": (state.get("tier") or {}).get("label"),
                "current_step_idx": step_idx,
                "current_step_label": step.get("label") or f"Step {step_idx + 1}",
                "status": entity.get(sf),
                "status_label": profile.get("status_label"),            # sebutan status di layar modulnya bila berbeda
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
                # M-109/M-100: untuk dialog konfirmasi — tahap sesudah ini & akibat menyetujui tahap bawah
                "next_step_label": verdict.get("next_step_label"),
                "approve_warning": verdict.get("warning"),
                "approve_label": profile.get("approve_label"),          # kata kerja lain dari "Setujui" (M-473)
                "can_reject": profile.get("can_reject", True),          # selisih harga GR tidak punya Tolak (M-160)
                "reject_label": profile.get("reject_label"),           # selain "Tolak": mis. dikembalikan ke pembuatnya
                "version": profile["version"](entity) if profile.get("version") else None,
                "note_label": profile.get("note_label"),                # catatan wajib saat menyetujui
                "money_out": _MONEY_OUT[et](entity) if et in _MONEY_OUT else None,   # → `attach_funds`
            }, entity))
    await _parties(rows)
    out = [item for item, _ in rows]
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
