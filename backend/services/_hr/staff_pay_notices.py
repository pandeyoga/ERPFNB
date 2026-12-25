"""Kabar ke pemegang izin keuangan: ada uang karyawan yang menunggu mereka (kasbon siap cair, service charge & insentif
siap disetujui). Mesin persetujuan hanya mengabari dokumen yang punya matriks; ketiganya tidak. Juga kalimat "minta siapa"
untuk pesan penolakan (`ask_holders`)."""
from __future__ import annotations

import logging
from typing import Iterable, Optional

from core.security import outlet_in_scope, users_with_any_perm
from services import notification_service

logger = logging.getLogger("aurora.hr")


async def ask_holders(perms: Iterable[str], *, outlet_id: Optional[str], skip: str) -> str:
    """"Minta A atau B.": pengguna aktif selain `skip` yang memegang salah satu `perms` dan tokonya mencakup `outlet_id`,
    jadi yang disebut memang bisa melakukannya."""
    found = await users_with_any_perm(list(perms), projection={"_id": 0, "id": 1, "full_name": 1, "email": 1, "outlet_ids": 1,
                                                               "role_ids": 1})
    names = sorted(u.get("full_name") or u.get("email") or "" for u in found
                   if u["id"] != skip and outlet_in_scope(u, outlet_id))
    if not names:
        return "Belum ada orang lain yang berizin melakukannya. Izinnya diberikan di Admin › Pengguna."
    if len(names) > 3:
        names = [*names[:3], f"{len(names) - 3} orang lain yang berizin"]
    return f"Minta {', '.join(names[:-1])}{',' if len(names) > 2 else ''} atau {names[-1]}." if len(names) > 1 else f"Minta {names[0]}."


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
