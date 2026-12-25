"""Kesiapan tutup buku — SATU daftar cek (M-044) untuk Closing Wizard, kartu "Kesiapan tutup buku", dan penjaga
tutup/kunci (`transitions`). Dulu wizard (9 cek) dan kartu (9 cek lain) menghitung sendiri-sendiri dan berlawanan.

Status: `ok` beres · `info` perlu dilihat (tidak menahan) · `warn` belum beres (boleh ditutup dengan peringatan) ·
`fail` wajib; hanya `fail` + `blocker` yang ditolak server. Siap ditutup/dikunci = tidak ada `warn`/`fail` sama sekali.
"""
from __future__ import annotations

import logging
from typing import Any, Optional

from core.clock import date_label, month_bounds, period_label, today_local
from core.db import get_db
from core.enums import OpnameStatus
from core.money import HALF_UP, cents_to_float, to_cents
from services._finance.store_results import opname_note
from services._period._common import assert_period, first_unclosed_before, next_period
from services._period.crud import get_period
from services import outlet_reads, procurement_reads
from services._inventory import reads as inventory_reads

logger = logging.getLogger("aurora.period")

# Pekerjaan per modul dari `ai_finance.close.close_items`: kunci → nama cek (netral, berlaku saat beres maupun belum)
_MODULE_LABELS = {
    "daily_sales": "Daily Sales sudah divalidasi",
    "bank_recon": "Rekonsiliasi bank",
    "payroll": "Payroll diposting",
    "depreciation": "Penyusutan aset dijalankan",
    "petty_cash": "Persetujuan kas kecil",
    "urgent": "Persetujuan urgent purchase",
    "grni": "GR belum ditagih vendor (GRNI)",
    "ap_due": "Hutang jatuh tempo",
}
_ITEM_STATUS = {"beres": "ok", "info": "info", "warning": "warn", "kritis": "fail"}


def _check(id_: str, label: str, status: str, *, count: Optional[int] = None, amount: Any = None, detail: str = "",
           fix_link: Optional[str] = None, blocker: bool = False) -> dict:
    return {"id": id_, "label": label, "status": status, "count": count, "amount": amount, "detail": detail,
            "fix_link": fix_link, "blocker": blocker}


def _reopened_text(rows: list[dict]) -> str:
    days = ", ".join(f"{r['outlet_name']} {date_label(r['sales_date'])}" for r in rows[:3])
    more = f", dan {len(rows) - 3} hari lain" if len(rows) > 3 else ""
    return f"{days}{more} dibuka kembali dan belum disahkan lagi, jadi omzetnya belum ada di pembukuan"


async def _module_checks(period: str) -> list[dict]:
    from services.ai_finance.close import close_items
    submitted = await outlet_reads.count_awaiting_validation(month=period)
    reopened = await outlet_reads.find_reopened_sales(month=period)
    out = []
    for i in await close_items(period):
        status = _ITEM_STATUS[i["status"]]
        detail = i["rincian"] if status == "ok" else " · ".join(x for x in (i["judul"], i["rincian"]) if x)
        link, sales = i["halaman"], i["key"] == "daily_sales"
        if sales and reopened:                 # M-462: tautan membuka rincian hari pertama yang harus dibereskan
            first = reopened[0]
            detail = f"{_reopened_text(reopened)} · {detail}"
            tab = "submitted" if first["status"] in ("submitted", "validating") else "rejected"
            link = f"/finance/validation?status={tab}&id={first['id']}"
        out.append(_check(i["key"], _MODULE_LABELS.get(i["key"], i["judul"]), status, count=i["jumlah"],
                          amount=i["nominal"], detail=detail or "Tidak ada yang tertunda", fix_link=link,
                          # CTL-08: setelah tutup, penjualan yang menunggu validasi tidak bisa divalidasi lagi
                          blocker=sales and (submitted > 0 or bool(reopened))))
    return out


async def _trial_balance_check(period: str) -> dict:
    label, link = "Trial Balance seimbang (Dr = Cr)", f"/finance/reports?tab=trial-balance&period={period}"
    try:
        from services import finance_service
        tb = (await finance_service.trial_balance(period=period)).get("totals", {})
        diff = cents_to_float(abs(to_cents(tb["period_dr"], rounding=HALF_UP) - to_cents(tb["period_cr"], rounding=HALF_UP)))
    except Exception:  # noqa: BLE001 — laporan gagal dihitung = belum bisa dipastikan, bukan beres
        logger.warning("cek Trial Balance %s gagal", period, exc_info=True)
        return _check("tb_balanced", label, "warn", detail="Trial Balance tidak bisa dihitung — buka laporannya untuk memeriksa",
                      fix_link=link)
    ok = bool(tb.get("is_balanced_period"))
    return _check("tb_balanced", label, "ok" if ok else "fail", amount=diff, fix_link=link, blocker=True,
                  detail="Total Dr = total Cr" if ok else "Total Dr tidak sama dengan total Cr")


async def _open_opname_check(period: str) -> dict:
    """Opname untuk bulan ini (atau sebelumnya) yang belum dibukukan: sesudah buku ditutup tidak bisa masuk bulan itu lagi."""
    docs = await inventory_reads.find_opname(
        status=["draft", OpnameStatus.IN_PROGRESS, OpnameStatus.SUBMITTING, *OpnameStatus.WAITING], period_to=period,
        projection={"_id": 0, "doc_no": 1, "status": 1, "outlet_id": 1}, sort=[("status", 1), ("doc_no", 1)])
    counting = sum(d["status"] in ("draft", OpnameStatus.IN_PROGRESS) for d in docs)
    names = {o["id"]: o.get("name") async for o in get_db().outlets.find(
        {"id": {"$in": [d["outlet_id"] for d in docs]}}, {"_id": 0, "id": 1, "name": 1})}
    shown = ", ".join(f"{d.get('doc_no')} {names.get(d['outlet_id']) or ''}".strip() for d in docs[:5])
    more = f", dan {len(docs) - 5} lagi" if len(docs) > 5 else ""
    return _check("open_opname", "Opname bulan ini sudah dibukukan", "warn" if docs else "ok", count=len(docs),
                  detail=f"{counting} sesi opname belum diajukan, {len(docs) - counting} menunggu disahkan: {shown}{more}. "
                         f"Sesudah {period_label(period)} ditutup, HPP-nya tidak bisa masuk bulan itu lagi" if docs
                  else "Tidak ada opname bulan ini yang tertunda", fix_link="/inventory/opname")


async def closing_checks(period: str) -> dict:
    """Jalankan semua cek kesiapan untuk satu periode."""
    assert_period(period)
    cur_status = (await get_period(period)).get("status", "open")
    today = today_local()

    ended = f"{next_period(period)}-01" <= today.isoformat()
    checks: list[dict] = [_check(
        "period_ended", "Bulan sudah berakhir", "ok" if ended else "warn",
        detail="Semua hari di bulan ini sudah lewat" if ended else
        "Bulan belum berakhir: transaksi sisa bulan ini belum tercatat dan akan ditolak bila periode sudah ditutup")]
    older = await first_unclosed_before(period) if cur_status == "open" else None
    checks.append(_check(
        "previous_periods", "Periode sebelumnya sudah ditutup", "fail" if older else "ok",
        detail=f"Periode {older} belum ditutup — tutup periode itu dulu" if older else "Urutan tutup buku lengkap",
        fix_link=f"/finance/period-closing/{older}" if older else None))
    checks += await _module_checks(period)
    checks.append(await _trial_balance_check(period))

    pending_pr = await procurement_reads.count_prs(status=["submitted", "awaiting_approval"])
    pending_po = await procurement_reads.count_pos(status=["awaiting_approval"])
    checks.append(_check("pending_approvals", "Persetujuan PR/PO", "info" if pending_pr + pending_po else "ok",
                         count=pending_pr + pending_po, detail=f"{pending_pr} PR + {pending_po} PO menunggu persetujuan",
                         fix_link="/my-approvals"))
    negative = await inventory_reads.negative_stock_pair_count()
    checks.append(_check("negative_stock", "Stok tidak ada yang minus", "warn" if negative else "ok", count=negative,
                         detail=f"{negative} pasangan item dan toko bersaldo minus", fix_link="/inventory/balance"))
    checks.append(await _open_opname_check(period))
    hpp = await opname_note(*month_bounds(period))        # M-030: HPP Rp 0 dengan penjualan = laba belum final
    checks.append(_check("opname_booked", "HPP semua toko sudah dibukukan (stok opname)", "ok" if hpp["final"] else "warn",
                         count=len(hpp["outlets"]), detail=hpp["note"] or "Semua toko yang berjualan sudah opname semua barangnya bulan ini",
                         fix_link="/inventory/opname"))
    manual = await get_db().journal_entries.count_documents(
        {"deleted_at": None, "period": period, "source_type": "manual", "status": "posted"})
    checks.append(_check("manual_je", "Jurnal manual bulan ini", "info" if manual else "ok", count=manual,
                         detail=f"{manual} jurnal manual — tinjau sebelum menutup" if manual else "Tidak ada jurnal manual",
                         fix_link=f"/finance/journals?period={period}&source_type=manual"))

    from services._finance.journal_requests import count_waiting
    waiting = await count_waiting(period)
    checks.append(_check("journal_requests", "Pengajuan jurnal sudah diposting", "warn" if waiting else "ok", count=waiting,
                         detail=f"{waiting} jurnal bertanggal bulan ini masih menunggu diposting — sesudah periode ditutup "
                                "tidak bisa diposting lagi" if waiting else "Tidak ada yang menunggu",
                         fix_link="/finance/journals"))

    # P1-9 / L-25: hasil terakhir job harian data_invariants (subledger AR/AP/persediaan/penyusutan = GL, jurnal seimbang)
    from services.data_invariants import latest_summary
    inv = await latest_summary()
    never, failed = inv["status"] == "never", inv.get("failed") or []
    checks.append(_check(
        "data_invariants", "Kontrol data: buku pembantu = GL", "ok" if inv["status"] == "ok" else "info" if never else "warn",
        count=1 if never else len(failed),
        detail="Belum pernah dijalankan (berjalan otomatis tiap hari)" if never else
        f"Dicek {str(inv.get('ran_at') or '')[:16]}: " + ("semua cocok" if inv["status"] == "ok" else
                                                         "; ".join(inv.get("failed_labels") or []) or "gagal dihitung")))

    n = {st: sum(c["status"] == st for c in checks) for st in ("ok", "info", "warn", "fail")}
    blockers = sum(c["status"] == "fail" and c["blocker"] for c in checks)
    open_items = n["warn"] + n["fail"]
    can_lock = cur_status in ("open", "closed") and not blockers and not older
    return {
        "period": period,
        "current_status": cur_status,
        "checks": checks,
        "summary": {
            "ok": n["ok"], "infos": n["info"], "blockers": blockers, "warnings": open_items - blockers,
            "open_items": open_items,
            "ready_to_close": cur_status == "open" and not open_items,             # semua beres
            "ready_to_lock": cur_status in ("open", "closed") and not open_items,
            "can_close": cur_status == "open" and can_lock, "can_lock": can_lock,  # server menerima (dengan peringatan)
        },
    }
