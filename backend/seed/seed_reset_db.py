"""seed_reset_db.py — kosongkan database DEMO sebelum seed ulang (L-53 / B-17 / E-72, audit data 2026-12-12).

Dulu `scripts/seed_reset.sh` tidak men-drop DB: sebagian seed hapus-isi, sebagian upsert-idempoten, sehingga seed ulang
meninggalkan cuti/payroll yatim (karyawan ber-UUID baru) dan anomali berlipat. Kini langkah pertama `seed_reset.sh`
men-drop semua koleksi lalu membuat ulang index (`core.db.ensure_indexes`).

Pengaman: DB yang berisi pengguna non-demo (email di luar `@fnbgroup.id`) ditolak — kemungkinan DB produksi — kecuali
`SEED_RESET_FORCE=1` / `--force`.

Run: cd backend && python3 -m seed.seed_reset_db [--force]
"""
from __future__ import annotations

import argparse
import asyncio
import os
import re
import sys
from pathlib import Path

from dotenv import load_dotenv

ROOT_DIR = Path(__file__).parent.parent
sys.path.insert(0, str(ROOT_DIR))
load_dotenv(ROOT_DIR / ".env")

from core import db as core_db  # noqa: E402
from core.db import close_db, init_db  # noqa: E402

DEMO_EMAIL_DOMAIN = "@fnbgroup.id"


class ResetRefused(RuntimeError):
    """DB bukan DB demo — tidak di-drop."""


async def reset_database(*, force: bool = False) -> int:
    """Drop semua koleksi DB aktif (kecuali `system.*`) lalu buat ulang index. Mengembalikan jumlah koleksi di-drop."""
    raw = core_db._db                       # tanpa pembungkus registri: drop juga koleksi lama/tak terdaftar
    if raw is None:
        raise RuntimeError("DB belum diinisialisasi")
    if not force:
        demo = re.compile(re.escape(DEMO_EMAIL_DOMAIN) + "$", re.IGNORECASE)
        foreign = await raw["users"].count_documents({"email": {"$not": demo}})
        if foreign:
            raise ResetRefused(f"DB berisi {foreign} pengguna non-demo — bukan DB demo, tidak di-drop. "
                               "Pakai SEED_RESET_FORCE=1 bila memang ingin mengosongkannya.")
    names = [n for n in await raw.list_collection_names() if not n.startswith("system.")]
    for n in names:
        await raw.drop_collection(n)
    await core_db.ensure_indexes()
    return len(names)


async def main() -> None:
    ap = argparse.ArgumentParser(description="Kosongkan database demo sebelum seed ulang")
    ap.add_argument("--force", action="store_true", help="drop walau ada pengguna non-demo")
    args, _ = ap.parse_known_args()   # dipanggil juga dari seed_master (argv milik seed_master)
    await init_db()
    try:
        n = await reset_database(force=args.force or os.environ.get("SEED_RESET_FORCE") == "1")
        print(f"  ✓ {n} koleksi di-drop; index dibuat ulang")
    except ResetRefused as e:
        print(f"ERROR: {e}")
        sys.exit(2)
    finally:
        await close_db()


if __name__ == "__main__":
    asyncio.run(main())
