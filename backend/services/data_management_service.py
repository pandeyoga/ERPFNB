"""Data Management (Admin › Data Management): operasi koleksi generik — hitung, alirkan, impor, kosongkan, contoh.

P3 / G8: akses data dipindah apa adanya dari routers/data_management.py. Gerbang peran, legal hold (`LEGAL_HOLD`),
konfirmasi, format berkas (JSON/XLSX/ZIP, manifest & checksum) dan `audit_log` tetap di router — fungsi di sini hanya
dipanggil SETELAH router memutuskan koleksi itu boleh dibaca/ditulis. Perkakas lintas koleksi (`TOOLING_PATHS` di
core/collections.py); `db` = handle dari `Depends(get_db)` router.
"""
from __future__ import annotations

import uuid
from datetime import datetime
from typing import AsyncIterator

from pymongo import UpdateOne


async def count(db, coll: str) -> int:
    return await db[coll].count_documents({})


async def iter_docs(db, coll: str) -> AsyncIterator[dict]:
    """Seluruh dokumen satu koleksi (dialirkan, tanpa batas baris)."""
    async for d in db[coll].find({}):
        yield d


def keep_stored_types(existing: dict, incoming: dict) -> dict:
    """Ekspor mengubah datetime BSON menjadi teks ISO. Saat merge, bila nilai tersimpan adalah datetime dan teks masuk
    = isoformat-nya, pakai kembali nilai tersimpan (tipe utuh; round-trip ekspor→impor tidak mengubah apa pun)."""
    out = {}
    for k, v in incoming.items():
        cur = existing.get(k)
        if isinstance(cur, datetime) and isinstance(v, str) and v == cur.isoformat():
            out[k] = cur
        elif isinstance(cur, dict) and isinstance(v, dict):
            out[k] = keep_stored_types(cur, v)
        else:
            out[k] = v
    return out


async def replace_all(db, coll: str, records: list) -> int:
    """mode='replace': kosongkan koleksi lalu insert semua. SEC-11: delete_many (index tetap), bukan drop()."""
    await db[coll].delete_many({})
    await db[coll].insert_many(records)
    return len(records)


async def merge_by_id(db, coll: str, records: list) -> int:
    """mode='merge': upsert per `id` (dokumen tanpa `id` → dokumen baru). Kembalikan upserted + modified."""
    ids = [r["id"] for r in records if isinstance(r, dict) and "id" in r]
    stored = {d["id"]: d async for d in db[coll].find({"id": {"$in": ids}})} if ids else {}
    ops = []
    for r in records:
        if isinstance(r, dict):
            filter_key = {"id": r["id"]} if "id" in r else {"_id": str(uuid.uuid4())}
            body = keep_stored_types(stored[r["id"]], r) if r.get("id") in stored else r
            if body:
                ops.append(UpdateOne(filter_key, {"$set": body}, upsert=True))
    if not ops:
        return 0
    result = await db[coll].bulk_write(ops)
    return result.upserted_count + result.modified_count


async def clear(db, coll: str) -> int:
    """Kosongkan satu koleksi; kembalikan jumlah dokumen terhapus."""
    res = await db[coll].delete_many({})
    return res.deleted_count


async def preview(db, coll: str, limit: int) -> tuple[list[dict], int]:
    docs = await db[coll].find({}).limit(limit).to_list(limit)
    total = await db[coll].count_documents({})
    return docs, total
