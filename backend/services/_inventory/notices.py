"""Pemberitahuan persediaan yang menunggu orang kedua (opname, bahan terbuang, kiriman antar toko).

Penerima = pemegang salah satu izin yang lingkupnya memuat toko dokumen; yang tidak mungkin memutus (pembuat, penghitung,
pengirim) tidak ikut diberi tahu. Lewat outbox (`core/outbox.py`) supaya tidak hilang bila proses mati, dengan kunci per
kejadian + penerima supaya tidak ganda.
"""
from __future__ import annotations

import logging
from typing import Iterable, Optional

from core import outbox
from core.db import get_db
from core.money import to_cents
from core.security import has_group_scope, outlet_in_scope, users_with_any_perm

logger = logging.getLogger("aurora.inventory.notices")


async def people(perms: Iterable[str], outlet_id: Optional[str], *, exclude: Iterable[Optional[str]] = (),
                 local: bool = False) -> list[str]:
    """Id pengguna aktif pemegang salah satu `perms` yang boleh membuka toko itu, selain `exclude`. `local` = cukup orang
    yang ditugaskan di toko itu bila ada; tim tingkat Group (`*`, atau daftar tokonya berisi semua toko) hanya bila toko itu
    belum punya orangnya."""
    out = set(exclude)
    users = [u for u in await users_with_any_perm(list(perms), projection={"_id": 0, "id": 1, "outlet_ids": 1, "role_ids": 1})
             if u["id"] not in out and outlet_in_scope(u, outlet_id)]
    here = [u for u in users if not has_group_scope(u)] if local else []
    return sorted({u["id"] for u in here or users})


async def enqueue(user_ids: Iterable[Optional[str]], *, event: str, title: str, body: str, link: str, source_type: str,
                  source_id: str, type_: str = "warn") -> list[str]:
    """Titipkan pemberitahuan (dipanggil di dalam transaksi bila ada) → kunci untuk `flush`. `event` unik per kejadian."""
    keys = []
    for uid in sorted({u for u in user_ids if u}):
        keys.append(await outbox.enqueue(
            "notification.push", {"user_id": uid, "type": type_, "title": title, "body": body, "link": link,
                                  "source_type": source_type, "source_id": source_id},
            key=f"{source_type}:{source_id}:{event}:{uid}", source_type=source_type, source_id=source_id))
    return keys


async def flush(keys: list[str]) -> None:
    """Kirim sesudah dokumen tersimpan. Gagal kirim tidak membatalkan dokumennya: outbox mencoba lagi."""
    if keys:
        try:
            await outbox.flush(keys)
        except Exception:  # noqa: BLE001
            logger.exception("Pemberitahuan persediaan belum terkirim; dicoba lagi oleh outbox")


async def outlet_name(outlet_id: Optional[str]) -> str:
    o = await get_db().outlets.find_one({"id": outlet_id}, {"_id": 0, "name": 1}) if outlet_id else None
    return (o or {}).get("name") or "toko"


async def user_names(ids: Iterable[Optional[str]]) -> dict[str, str]:
    want = sorted({i for i in ids if i})
    return {u["id"]: u.get("full_name") or u["id"] async for u in get_db().users.find(
        {"id": {"$in": want}}, {"_id": 0, "id": 1, "full_name": 1})} if want else {}


def why_waiting(limit: float) -> str:
    """Kenapa menunggu orang kedua: di atas batas, atau batasnya 0 (semua harus disahkan)."""
    return f"di atas batas {rp(to_cents(limit))}" if limit > 0 else "batasnya Rp 0, jadi semuanya harus disahkan"


def rp(sen: int) -> str:
    """Nominal sen → "Rp 1.250.000" untuk kalimat ke pemakai."""
    return f"Rp {round(sen / 100):,}".replace(",", ".")
