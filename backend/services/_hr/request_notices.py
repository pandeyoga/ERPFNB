"""Kabar ke karyawan tentang pengajuannya sendiri (kasbon, cuti, reimburse, lembur) — uji lapangan IJ no. 8.

Dulu notifikasi penolakan kasbon menunjuk layar HR, sehingga karyawan tanpa akses portal mendapat "Akses Belum
Tersedia"; kasbon yang disetujui tanpa matriks persetujuan dan semua putusan lembur/reimburse tidak dikabarkan sama
sekali. Sekarang tautannya ke Pengajuan Saya (`/me`), yang terbuka untuk setiap pengguna.
"""
from __future__ import annotations

import logging
from typing import Optional

from core import outbox

logger = logging.getLogger("aurora.hr")

# jenis pengajuan → (tab di /me, nama di kalimat)
_MINE = {"employee_advance": ("kasbon", "Kasbon"), "leave_request": ("cuti", "Cuti"),
         "reimbursement": ("reimburse", "Reimburse"), "overtime": ("lembur", "Lembur")}


async def _account_of(entity: dict) -> Optional[str]:
    """Akun karyawan pemilik pengajuan: pengaju (`user_id`) atau akun yang tertaut ke `employee_id`; nonaktif → None."""
    if entity.get("user_id"):
        return entity["user_id"]
    if not entity.get("employee_id"):
        return None
    from services._hr.employees import account_summary_map
    acc = (await account_summary_map([entity["employee_id"]])).get(entity["employee_id"])
    return acc["user_id"] if acc and acc["active"] else None


async def own_request_link(entity_type: str, entity: dict, user_id: str) -> Optional[str]:
    """Tautan Pengajuan Saya bila `user_id` adalah karyawan pemilik pengajuan ini; None = bukan pengajuannya sendiri."""
    if entity_type not in _MINE or await _account_of(entity) != user_id:
        return None
    return f"/me?tab={_MINE[entity_type][0]}"


async def tell_employee(entity_type: str, entity: dict, *, approved: bool, actor: dict, detail: str,
                        reason: Optional[str] = None, already_told: Optional[str] = None) -> None:
    """Kabari pemilik pengajuan sesudah diputuskan. `already_told` = akun yang sudah dikabari mesin persetujuan. Kabar
    yang gagal tidak membatalkan putusan (dikirim ulang oleh outbox)."""
    tab, label = _MINE[entity_type]
    try:
        uid = await _account_of(entity)
        if not uid or uid in (actor.get("id"), already_told):
            return
        verdict = "disetujui" if approved else "ditolak"
        body = detail if approved else f"{detail}. Alasan: {reason}"
        key = await outbox.enqueue(
            "notification.push",
            {"user_id": uid, "type": "done" if approved else "urgent",
             "title": f"{label} {verdict}: {entity.get('doc_no') or ''}".rstrip(": "), "body": body,
             "link": f"/me?tab={tab}", "source_type": entity_type, "source_id": entity["id"]},
            key=f"own-request:{entity_type}:{entity['id']}:{verdict}", source_type=entity_type, source_id=entity["id"])
        await outbox.flush([key])
    except Exception:  # noqa: BLE001 — putusan sudah tersimpan; kabar tidak boleh menggagalkannya
        logger.exception("kabar pengajuan %s %s gagal", entity_type, entity.get("id"))
