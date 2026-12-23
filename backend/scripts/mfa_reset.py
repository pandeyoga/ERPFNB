#!/usr/bin/env python3
"""Jalur darurat: reset 2FA satu akun dari server (tanpa login ERP).

    sudo docker compose exec backend python -m scripts.mfa_reset --email owner@contoh.com --reason "HP hilang"

Untuk keadaan tidak ada Super Admin yang bisa masuk: HP + kode pemulihan hilang, atau SECRETS_ENCRYPTION_KEY hilang/diganti
(rahasia 2FA & hash kode pemulihan semua akun tidak terbaca). Bila masih ada admin yang bisa masuk, pakai Admin › Users ›
Reset 2FA. Setelah satu Super Admin direset, akun lain direset dari layar itu.

Menghapus data 2FA akun, mengakhiri semua sesinya, dan mencatat `mfa_reset` di audit log (`via: server_cli`). Password TIDAK
diubah dan kunci lockout login (15 menit) tidak dibuka. Tidak pernah mencetak rahasia; tidak memerlukan kunci enkripsi.
Exit: 0 direset · 1 akun tidak ditemukan / 2FA memang tidak aktif · 2 galat argumen.
"""
from __future__ import annotations

import argparse
import asyncio
import sys

from core.db import init_db
from services import mfa_service


async def reset(email: str, reason: str) -> int:
    res = await mfa_service.emergency_reset(email, reason=reason)
    if res is None:
        print(f"Akun aktif dengan email {email.strip().lower()} tidak ditemukan.", file=sys.stderr)
        return 1
    if not res["was_enabled"]:
        print(f"2FA {res['email']} memang tidak aktif — tidak ada yang diubah.", file=sys.stderr)
        return 1
    print(f"2FA {res['email']} direset; semua sesinya berakhir dan tercatat di audit log.")
    if res["locked_until"]:
        print(f"Login akun ini masih terkunci sampai {res['locked_until']} (terlalu banyak percobaan gagal).")
    print("Login berikutnya cukup password. Aktifkan lagi di Keamanan Akun (peran wajib 2FA langsung diminta enrol).")
    return 0


async def _main(args: argparse.Namespace) -> int:
    await init_db()
    return await reset(args.email, args.reason)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Reset 2FA satu akun dari server (jalur darurat, tercatat di audit log)")
    ap.add_argument("--email", required=True, help="email login akun yang 2FA-nya direset")
    ap.add_argument("--reason", default="Reset darurat dari server", help="alasan untuk audit log, mis. \"HP hilang\"")
    return asyncio.run(_main(ap.parse_args(argv)))


if __name__ == "__main__":
    sys.exit(main())
