"""/api/finance/recurring-journals — Jurnal berulang (audit 30 Nov F3d). Lihat services/recurring_journal_service.py."""
from fastapi import APIRouter, Depends

from core.exceptions import ok_envelope
from core.security import require_any_perm
from models.money_in import RecurringDecisionIn, RecurringJournalIn  # G9: body bermodel
from services import recurring_journal_service as rj

router = APIRouter(prefix="/api/finance/recurring-journals", tags=["recurring-journals"])

_READ = require_any_perm("finance.journal_entry.read", "finance.journal_entry.create")
_MANAGE = require_any_perm("finance.journal_entry.create")
_APPROVE = require_any_perm("finance.journal_entry.post")     # SEC-1: orang kedua = pemegang izin memposting jurnal


@router.get("")
async def list_templates(user: dict = Depends(_READ)):
    """Daftar jurnal berulang + jadwal berikutnya."""
    return ok_envelope({"items": await rj.list_templates(),
                        "frequencies": {k: v[0] for k, v in rj.FREQUENCIES.items()}})


@router.get("/{tid}")
async def get_template(tid: str, user: dict = Depends(_READ)):
    """Detail + riwayat posting."""
    return ok_envelope(await rj.get_template(tid))


@router.post("")
async def create_template(body: RecurringJournalIn, user: dict = Depends(_MANAGE)):
    """Buat jurnal berulang: name, lines [{coa_id, dr, cr, memo}], frequency monthly|quarterly|yearly,
    day 1–28 / 0 = akhir bulan, start_date, end_date/max_runs opsional, auto_reverse. Belum diposting sampai disetujui
    orang lain (POST …/{tid}/approve)."""
    return ok_envelope(await rj.save_template(body.to_payload(), user=user))


@router.patch("/{tid}")
async def update_template(tid: str, body: RecurringJournalIn, user: dict = Depends(_MANAGE)):
    """Ubah template (jadwal dihitung ulang bila frekuensi/tanggal berubah). Isi berubah → perlu disetujui lagi."""
    return ok_envelope(await rj.save_template(body.to_payload(), user=user, tid=tid))


@router.post("/{tid}/approve")
async def approve(tid: str, body: RecurringDecisionIn, user: dict = Depends(_APPROVE)):
    """Setujui templat (sekali, oleh orang yang tidak menyusunnya) → jadwalnya mulai diposting. rev = content_rev templat
    yang diperiksa."""
    return ok_envelope(await rj.approve_template(tid, user=user, rev=body.rev))


@router.post("/{tid}/reject")
async def reject(tid: str, body: RecurringDecisionIn, user: dict = Depends(_APPROVE)):
    """Tolak templat (alasan wajib) → berhenti diposting sampai diperbaiki pembuatnya & disetujui."""
    return ok_envelope(await rj.reject_template(tid, user=user, rev=body.rev, reason=body.reason))


@router.post("/{tid}/pause")
async def pause(tid: str, user: dict = Depends(_MANAGE)):
    """Jeda posting otomatis."""
    return ok_envelope(await rj.set_status(tid, "paused", user=user))


@router.post("/{tid}/resume")
async def resume(tid: str, user: dict = Depends(_MANAGE)):
    """Lanjutkan posting otomatis."""
    return ok_envelope(await rj.set_status(tid, "active", user=user))


@router.post("/{tid}/run")
async def run_now(tid: str, user: dict = Depends(_MANAGE)):
    """Posting jadwal berikutnya sekarang."""
    return ok_envelope(await rj.run_now(tid, user=user))


@router.delete("/{tid}")
async def delete_template(tid: str, user: dict = Depends(_MANAGE)):
    """Hapus template (jurnal yang sudah terposting tetap)."""
    return ok_envelope(await rj.delete_template(tid, user=user))
