"""Kabar ke pemegang izin keuangan: ada uang karyawan yang menunggu mereka (kasbon siap cair, service charge & insentif
siap disetujui). Mesin persetujuan hanya mengabari dokumen yang punya matriks; ketiganya tidak."""
from __future__ import annotations

import logging
from typing import Iterable, Optional

from core.security import outlet_in_scope, users_with_any_perm
from services import notification_service

logger = logging.getLogger("aurora.hr")


async def tell_holders(perm: str, *, title: str, body: str, link: str, source_type: str, source_id: str,
                       outlet_id: Optional[str] = None, skip: Iterable = ()) -> int:
    """Notifikasi ke pengguna aktif ber-`perm` yang tokonya mencakup dokumen ini, selain `skip` (orang yang tidak boleh
    memutusnya). Gagal mengirim tidak membatalkan yang sudah tersimpan. → jumlah penerima."""
    n = 0
    try:
        skipped = set(skip)
        for u in await users_with_any_perm([perm], projection={"_id": 0, "id": 1, "outlet_ids": 1, "role_ids": 1}):
            if u["id"] in skipped or not outlet_in_scope(u, outlet_id):
                continue
            await notification_service.push(user_id=u["id"], type="warn", title=title, body=body, link=link,
                                            source_type=source_type, source_id=source_id)
            n += 1
    except Exception:  # noqa: BLE001 — dokumennya sudah tersimpan & tampil di antrean
        logger.exception("kabar %s %s gagal", source_type, source_id)
    return n
