"""Persetujuan service charge & insentif (M-364, M-365, keputusan pemilik 2026-12-25): HR menghitung, manajer keuangan
menyetujui atau menolak, lalu membukukan. Penghitungnya tidak pernah memutus hitungannya sendiri (`enforce_sod`, tanpa
pengecualian `finance.sod.override`). Yang ditolak kembali ke HR beserta alasannya dan bisa dihitung ulang.
"""
from __future__ import annotations

import calendar
from typing import Awaitable, Callable, Optional

from core.audit import log as audit_log
from core.claims import claim_transition, release_claim, short_lock
from core.clock import date_label, period_label, today_str
from core.db import get_db
from core.exceptions import ConflictError, NotFoundError, ValidationError
from core.money import cents_to_float
from core.tx import run_in_transaction
from services import outlet_reads
from services._approval.permissions import enforce_sod
from services._hr.staff_pay_notices import tell_holders
from services.hr_constants import _now
from utils.rupiah import rp

APPROVE_PERM = "finance.staff_pay.approve"
# jenis (= `entity_type` antrean & audit) → koleksi, sebutan, tab di Compensation (HR) & Uang Karyawan (Finance)
KINDS = {
    "service_charge": ("service_charge_periods", "Service charge", "service-charge"),
    "incentive_run": ("incentive_runs", "Insentif", "incentive"),
}
_REJECTED = ("rejected_at", "rejected_by", "reject_reason")
CLEAR = dict.fromkeys(_REJECTED, "")          # dihapus saat dihitung ulang


def on_screen(status: str) -> str:
    """Status menurut layar (StaffPayStatus): "calculated" ditulis "Menunggu persetujuan"."""
    return "menunggu persetujuan" if status == "calculated" else status


def sales_basis_lock(period: str):
    """Memposting atau membatalkan uang karyawan, membuka kembali penjualannya (M-462), dan menyetujui payroll bulan itu tidak
    boleh berselang-seling: salah satu menang, supaya yang diposting cocok dengan penjualannya dan yang dibayar tidak batal."""
    return short_lock(f"staff-pay-sales:{period}", message="Penjualan atau uang karyawan bulan ini sedang diproses orang lain. "
                                                           "Coba lagi sebentar.")


async def sales_changed(period: str, *, outlet_id: Optional[str], label: str, then_sen: int, now_sen: int) -> Optional[str]:
    """Kalimat bila penjualan dasar hitungan ini (toko `outlet_id`; None = semua toko) tidak lagi sama dengan saat dihitung:
    ada hari yang sedang dibuka kembali, atau jumlahnya (`label`) berbeda. None = masih sama."""
    days = [f"{date_label(r['sales_date'])} ({r['outlet_name']})" for r in await outlet_reads.find_reopened_sales(month=period)
            if outlet_id in (None, "", r["outlet_id"])]
    if days:
        more = f", dan {len(days) - 3} hari lainnya" if len(days) > 3 else ""
        return (f"Penjualan {', '.join(days[:3])}{more} sedang dibuka kembali. Tunggu sampai disahkan lagi, lalu minta HR "
                "menghitung ulang.")
    if then_sen != now_sen:
        was, now = (rp(cents_to_float(c)) for c in (then_sen, now_sen))
        return f"Penjualan berubah sejak dihitung ({label} {was} menjadi {now}). Minta HR menghitung ulang dulu."
    return None


async def incomplete_month(period: str, outlet_id: Optional[str]) -> list[str]:
    """M-363: alasan hitungan toko ini (None = semua toko) kemungkinan belum lengkap bila diposting sekarang (kosong = aman).
    Satu aturan untuk service charge dan insentif: memperingatkan, bukan menahan (`confirm_incomplete`)."""
    crit, recount = {"outlet": outlet_id or None, "month": period}, "lalu minta HR menghitung ulang."
    last_day = calendar.monthrange(int(period[:4]), int(period[5:7]))[1]
    out: list[str] = []
    if today_str() <= f"{period}-{last_day:02d}":
        rows = await outlet_reads.find_sales(status=outlet_reads.SALES_VALIDATED, projection={"_id": 0, "sales_date": 1}, **crit)
        dates = sorted({x["sales_date"] for x in rows if x.get("sales_date")})
        last = f", terakhir {date_label(dates[-1])}" if dates else ""
        out.append(f"{period_label(period)} belum selesai: penjualan tervalidasi baru {len(dates)} dari {last_day} hari{last}. "
                   f"Penjualan sesudahnya tidak ikut dihitung. Tunggu sampai bulannya selesai, {recount}")
    waiting = await outlet_reads.count_awaiting_validation(**crit)
    if waiting:
        out.append(f"{waiting} laporan penjualan bulan ini masih menunggu validasi Finance dan belum ikut dihitung. Tunggu sampai "
                   f"divalidasi, {recount}")
    return out


def confirm_incomplete(kind: str, warnings: list[str], confirmed: bool, *, user: dict) -> Optional[dict]:
    """Memposting walau belum lengkap = keputusan sadar: tanpa `confirmed` ditolak, dengan `confirmed` → siapa, kapan, dan apa
    yang sudah diperingatkan (disimpan sebagai `incomplete_confirm`). None = lengkap."""
    if not warnings:
        return None
    if not confirmed:
        raise ConflictError(" ".join(warnings), code={"service_charge": "SERVICE_CHARGE_INCOMPLETE",
                                                      "incentive_run": "INCENTIVE_INCOMPLETE"}[kind])
    return {"by": user["id"], "at": _now(), "reasons": warnings}


async def load(kind: str, doc_id: str) -> dict:
    coll, label, _ = KINDS[kind]
    d = await get_db()[coll].find_one({"id": doc_id, "deleted_at": None})
    if not d:
        raise NotFoundError(f"{label} tidak ditemukan")
    return d


async def tell_finance(kind: str, doc: dict, *, actor: dict, body: str) -> None:
    """`doc` = hasil baca get_run/get_service_charge: yang payroll-nya sudah lewat langsung disebut di kabarnya."""
    _, label, tab = KINDS[kind]
    body = " ".join(filter(None, (body, doc.get("post_blocked"))))
    await tell_holders(APPROVE_PERM, title=f"Perlu persetujuan: {label} {doc.get('doc_no') or ''}".rstrip(), body=body,
                       link=f"/finance/staff-pay?tab={tab}", source_type=kind, source_id=doc["id"],
                       outlet_id=doc.get("outlet_id"), skip={actor["id"]})


async def _tell_calculator(kind: str, doc: dict, *, actor: dict, title: str, body: str, type_: str) -> None:
    from services import notification_service
    _, label, tab = KINDS[kind]
    if doc.get("calculated_by") and doc["calculated_by"] != actor["id"]:
        await notification_service.push(user_id=doc["calculated_by"], type=type_, title=f"{title}: {label} {doc.get('doc_no') or ''}",
                                        body=body, link=f"/hr/compensation?tab={tab}", source_type=kind, source_id=doc["id"])


async def _decide(kind: str, d: dict, to: str, fields: dict, *, user: dict, reason: Optional[str] = None) -> None:
    """`calculated → approved | rejected`; angka yang dihitung ulang sesudah dibaca tidak ikut diputus (`calculated_at`)."""
    label = KINDS[kind][1]
    if d["status"] != "calculated":
        raise ValidationError(f"{label} ini tidak sedang menunggu persetujuan. Muat ulang halaman.")
    how = {"set_fields": fields, "extra_filter": {"calculated_at": d.get("calculated_at")},
           "message": f"{label} ini baru saja dihitung ulang atau diputuskan orang lain. Muat ulang halaman."}
    if kind == "service_charge":        # nama koleksi ditulis utuh supaya gerbang G6 bisa memeriksanya
        await claim_transition("service_charge_periods", d["id"], "calculated", to, **how)
    else:
        await claim_transition("incentive_runs", d["id"], "calculated", to, **how)
    await audit_log(user_id=user["id"], entity_type=kind, entity_id=d["id"], action="approve" if to == "approved" else "reject",
                    reason=reason)


async def approve(kind: str, d: dict, *, user: dict) -> None:
    await enforce_sod(kind, d, user, action="approve")
    await _decide(kind, d, "approved", {"approved_at": _now(), "approved_by": user["id"]}, user=user)
    await _tell_calculator(kind, d, actor=user, title="Disetujui", type_="done",
                           body=f"Disetujui {user.get('full_name') or 'manajer keuangan'}, lalu dibukukan keuangan.")


async def reject(kind: str, d: dict, *, user: dict, reason: Optional[str]) -> None:
    reason = (reason or "").strip()
    if len(reason) < 5:
        raise ValidationError("Alasan penolakan wajib diisi (minimal 5 huruf)", field="reason")
    await _decide(kind, d, "rejected", {"rejected_at": _now(), "rejected_by": user["id"], "reject_reason": reason},
                  user=user, reason=reason)
    await _tell_calculator(kind, d, actor=user, title="Ditolak", body=f"Alasan: {reason}. Betulkan, lalu hitung ulang.",
                           type_="urgent")


_PAYROLL_STATUS = {"approved": "disetujui", "posting": "sedang diposting", "posted": "diposting"}


async def cancel(kind: str, d: dict, *, user: dict, reason: Optional[str], paid_by: Callable[[], Awaitable[Optional[dict]]],
                 reverse: Callable[[str], Awaitable[Optional[str]]]) -> None:
    """M-363, M-462: batalkan yang sudah diposting selama belum ikut payroll yang disetujui (`paid_by` = payroll itu).
    Dokumennya tetap terlihat ("cancelled"); hitung lagi = dokumen baru. Klaim `posted → reversing` dulu, lalu `reverse`
    (→ id jurnal pembalik; aman diulang) dan status akhirnya dalam satu transaksi."""
    label = KINDS[kind][1]
    reason = (reason or "").strip()
    if len(reason) < 5:
        raise ValidationError("Alasan pembatalan wajib diisi (minimal 5 huruf)", field="reason")
    if d["status"] in ("calculated", "approved", "rejected"):
        raise ConflictError(f"{label} ini belum diposting. Cukup hitung ulang, tidak perlu dibatalkan.")
    claim = {"set_fields": {"claimed_at": _now(), "claim_from": "posted"},
             "message": f"{label} sudah atau sedang dibatalkan pengguna lain. Muat ulang halaman."}
    async with sales_basis_lock(d["period"]):
        p = await paid_by()
        if p:
            raise ConflictError(
                f"Tidak bisa dibatalkan: payroll {p.get('doc_no')} {period_label(d['period'])} sudah "
                f"{_PAYROLL_STATUS.get(p.get('status'), p.get('status'))} dan memuat {label.lower()} ini. Batalkan payroll itu "
                "dulu selama belum diposting.")
        if kind == "service_charge":        # nama koleksi ditulis utuh supaya gerbang G6 bisa memeriksanya
            await claim_transition("service_charge_periods", d["id"], "posted", "reversing", **claim)
        else:
            await claim_transition("incentive_runs", d["id"], "posted", "reversing", **claim)

    async def _write() -> None:
        done = {"set_fields": {"cancelled_at": _now(), "cancelled_by": user["id"], "cancel_reason": reason,
                               "reversal_je_id": await reverse(reason)}, "unset": ["claimed_at", "claim_from"]}
        if kind == "service_charge":
            await claim_transition("service_charge_periods", d["id"], "reversing", "cancelled", **done)
        else:
            await claim_transition("incentive_runs", d["id"], "reversing", "cancelled", **done)

    try:
        await run_in_transaction(_write)
    except BaseException:
        if kind == "service_charge":
            await release_claim("service_charge_periods", d["id"], "reversing", "posted", unset=["claimed_at", "claim_from"])
        else:
            await release_claim("incentive_runs", d["id"], "reversing", "posted", unset=["claimed_at", "claim_from"])
        raise
    await audit_log(user_id=user["id"], entity_type=kind, entity_id=d["id"], action="cancel", reason=reason)
    await _tell_calculator(kind, d, actor=user, title="Dibatalkan", type_="urgent",
                           body=f"Alasan: {reason}. Hitung ulang bila bulan ini masih harus dibayar.")


async def reverse_entry(kind: str, d: dict, *, user: dict, reason: str) -> Optional[str]:
    """Balik jurnal `d` di tanggal aslinya; yang sudah terbalik dilewati. → id jurnal pembalik (None = tidak pernah dijurnal)."""
    from services._finance.journals import get_journal, reverse_journal
    if not d.get("journal_entry_id"):
        return None
    source = {"service_charge": "service_charge", "incentive_run": "incentive"}[kind]
    je = await get_journal(d["journal_entry_id"])
    return je.get("reversal_je_id") or (await reverse_journal(
        je["id"], user=user, reason=f"Pembatalan {KINDS[kind][1].lower()} {d.get('doc_no')}: {reason}", allow_sources=(source,),
        entry_date=je.get("entry_date")))["id"]
