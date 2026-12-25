"""M-462 (keputusan pemilik 2026-12-25): manajer keuangan membuka kembali penjualan harian yang sudah disahkan.

Berlaku selama bulannya belum ditutup dan alasannya diisi. Jurnalnya dibalik di tanggal penjualan yang sama, tutup harinya ikut
terbuka, dan laporannya kembali ke toko sebagai `rejected` + `reopened_reason`: diperbaiki, diajukan, lalu disahkan orang lain
lewat jalur biasa. Tiap pembukaan tercatat di `reopen_history`; jurnal pengganti memakai kunci sumber baru (`sales_source_id`).
"""
from typing import Optional

from core import outbox
from core.audit import log as audit_log
from core.claims import claim_transition
from core.clock import date_label, now_iso, period_label
from core.db import get_db
from core.exceptions import ConflictError, ValidationError
from core.money import dual, read_cents
from core.tx import run_in_transaction
from services import credit_note_service, daily_close_service, outlet_service
from services._finance import cash_balances
from services._finance.journals import reverse_journal

_NOT_VALIDATED = "Hanya penjualan yang sudah disahkan yang bisa dibuka kembali. Muat ulang halaman."
_JUST_REOPENED = "Penjualan ini baru saja dibuka pengguna lain. Muat ulang halaman."


async def _final_effects(s: dict) -> Optional[str]:
    """Kalimat penolakan bila angka penjualan ini sudah menjadi dasar dokumen yang final, supaya dokumen itu tidak berbeda
    diam-diam dengan penjualannya. Yang belum final (baru dihitung) cukup dihitung ulang."""
    from services._hr.incentive import final_runs
    from services._hr.service_charge import live_service_charge
    month = s["sales_date"][:7]
    if any(d.get("status") in ("posting", "posted", "reversing") for d in await live_service_charge(month, outlet_id=s["outlet_id"])):
        return (f"Service charge {period_label(month)} toko ini sudah diposting dari penjualan ini. Batalkan dulu di "
                "HR > Service Charge, lalu buka kembali penjualannya.")
    runs = [r for r in await final_runs(month) if r.get("outlet_id") in (None, "", s["outlet_id"])
            and r.get("brand_id") in (None, "", s.get("brand_id"))]
    if runs:
        return (f"Insentif {period_label(month)} ({runs[0].get('doc_no') or runs[0].get('scheme_name') or 'insentif'}) sudah diposting "
                "dari penjualan bulan ini. Batalkan dulu di Keuangan > Uang Karyawan, lalu buka kembali penjualannya.")
    if await credit_note_service.active_notes_for_ref(s["id"]):
        return "Penjualan ini sudah punya refund. Batalkan refundnya dulu di Keuangan > Refund penjualan, lalu buka kembali."
    return None


async def _reverse_sales_journal(s: dict, *, user: dict, reason: str) -> Optional[str]:
    """Balik jurnal penjualan di tanggal penjualannya. → id jurnal pembalik; None untuk hari tanpa penjualan (tanpa jurnal).
    Jurnal yang sudah dicocokkan ke mutasi bank ditolak di sini (`JE_RECONCILED`)."""
    if not s.get("journal_entry_id"):
        return None
    try:
        rev = await reverse_journal(s["journal_entry_id"], user=user, reason=f"Penjualan dibuka kembali: {reason}",
                                    allow_sources=("sales",), entry_date=s["sales_date"])
    except ConflictError as e:
        if e.code == "ALREADY_REVERSED":        # kalah cepat: jurnal penjualan hanya dibalik lewat pembukaan ini
            raise ConflictError(_JUST_REOPENED, code="DAILY_SALES_REOPENED") from e
        raise
    return rev["id"]


async def reopen(id_: str, *, user: dict, reason: str) -> dict:
    from services._period import assert_period_unlocked
    s = await outlet_service.load_sales_in_scope(id_, user)
    reason = (reason or "").strip()
    if not reason:
        raise ValidationError("Alasan membuka kembali wajib diisi", field="reason")
    if s.get("status") != "validated":
        raise ConflictError(_NOT_VALIDATED)
    await assert_period_unlocked(s["sales_date"][:7], action="membuka kembali penjualan")
    from services._hr.staff_pay_approval import sales_basis_lock
    async with sales_basis_lock(s["sales_date"][:7]):       # service charge/insentif yang diposting bersamaan: salah satu menang
        blocked = await _final_effects(s)
        if blocked:
            raise ConflictError(blocked, code="DAILY_SALES_FINAL")
        keys = await _reopen(s, user=user, reason=reason)
    await cash_balances.refresh_screens()
    await outbox.flush(keys)
    return await outlet_service.get_daily_sales(id_)


async def _reopen(s: dict, *, user: dict, reason: str) -> list[str]:
    """Balik jurnal dan kembalikan laporannya ke toko dalam satu transaksi → kunci pemberitahuan yang harus dikirim."""
    id_ = s["id"]
    db, now = get_db(), now_iso()
    outlet = await db.outlets.find_one({"id": s.get("outlet_id")}, {"_id": 0, "name": 1}) or {}
    closed = await daily_close_service.close_summary(s.get("outlet_id"), s["sales_date"])
    again = " Hari itu ikut terbuka: tutup hari lagi sesudah penjualannya disahkan." if closed else ""
    notice = {"type": "warn", "title": f"Penjualan {date_label(s['sales_date'])} dibuka kembali Finance: {outlet.get('name') or 'toko'}",
              "body": f"Alasan: {reason}. Periksa angkanya, perbaiki, lalu ajukan ulang.{again}",
              "link": f"/outlet/daily-sales/{id_}/edit", "source_type": "daily_sales", "source_id": id_}
    recipients = await outlet_service.sales_notice_recipients(s, exclude=user["id"])
    by_name = user.get("full_name") or user.get("email")

    async def _write() -> list[str]:
        # Jurnal dibalik DULU: klaimnya atomik, jadi dua manajer yang menekan bersamaan menghasilkan satu pembalik
        rev_id = await _reverse_sales_journal(s, user=user, reason=reason)
        entry = {"at": now, "by": user["id"], "by_name": by_name, "reason": reason, **dual("grand_total", read_cents(s, "grand_total")),
                 "validated_at": s.get("validated_at"), "validated_by": s.get("validated_by"),
                 "journal_entry_id": s.get("journal_entry_id"), "reversal_je_id": rev_id}
        await claim_transition(
            "daily_sales", id_, "validated", "rejected", extra_filter={"validated_at": s.get("validated_at")},
            set_fields={"rejected_reason": reason, "reopened_reason": reason, "reopened_at": now, "reopened_by": user["id"],
                        "journal_entry_id": None, "validated_at": None, "validated_by": None},
            push={"reopen_history": entry}, message=_JUST_REOPENED)
        await daily_close_service.reopen_day(s["outlet_id"], s["sales_date"], reason=f"Penjualan dibuka kembali: {reason}", user=user)
        await audit_log(user_id=user["id"], entity_type="daily_sales", entity_id=id_, action="reopen", reason=reason,
                        before={"journal_entry_id": s.get("journal_entry_id")}, after={"reversal_je_id": rev_id})
        return [await outbox.enqueue("notification.push", {"user_id": uid, **notice}, key=f"daily_sales:{id_}:reopened:{now}:{uid}",
                                     source_type="daily_sales", source_id=id_) for uid in recipients]
    return await run_in_transaction(_write)
