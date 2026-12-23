"""Inisialisasi database PRODUKSI baru (kosong) — tanpa data demo.

Membuat konfigurasi dasar yang dibutuhkan aplikasi agar langsung bisa dipakai:
- 1 Group (nama perusahaan), peran bawaan (Super Admin, Owner, Finance, Outlet Manager, …)
- COA standar F&B Indonesia (bisa diubah di Admin › Master), kode pajak PPN 11%
- metode bayar dasar (Tunai, QRIS, Debit/Kredit, Petty Cash), penomoran dokumen, kategori dasar
- GL mapping (akun per toko memakai kunci "default" sehingga toko baru otomatis terpetakan), lengkap untuk semua kunci
  wajib termasuk aset tetap, beban piutang tak tertagih & utang PPh 21/23/4(2) (audit 2026-12-12 P0-12)
- 1 Super Admin

Brand, toko, item, supplier, karyawan & saldo awal dibuat sendiri lewat aplikasi atau Impor Cerdas.

Aman dijalankan ulang: tidak mengubah apa pun bila database sudah berisi pengguna.

  ADMIN_PASSWORD='…' python -m seed.seed_production --email owner@perusahaan.com --name "Nama" --company "PT …"
  (ADMIN_PASSWORD kosong → dibuat acak dan dicetak sekali)

  python -m seed.seed_production --reset-all-passwords   # password acak BERBEDA per pengguna (mis. setelah data demo)
  (ADMIN_PASSWORD diisi → hanya untuk akun --admin-email; baris ACCOUNT=<email> <password> dicetak sekali untuk
   install.sh, yang menyimpannya ke berkas kredensial root)
"""
from __future__ import annotations

import argparse
import asyncio
import os
import re
import secrets
import string
import sys

from seed.seed_demo import (BASE_CATEGORIES, COA_TREE, NUMBER_SERIES, ROLES, build_gl_mapping,  # noqa: E402
                            doc, now)

from core.db import close_db, get_db, init_db  # noqa: E402
from core.security import hash_password  # noqa: E402

EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


def generate_password(n: int = 16) -> str:
    """Password acak yang memenuhi kebijakan umum (huruf besar, kecil, angka, simbol)."""
    alphabet = string.ascii_letters + string.digits
    while True:
        core = "".join(secrets.choice(alphabet) for _ in range(n - 2))
        pw = core + secrets.choice("@#%+=") + secrets.choice(string.digits)
        if any(c.isupper() for c in pw) and any(c.islower() for c in pw):
            return pw


async def init_production(*, email: str, password: str, full_name: str = "Administrator",
                          company: str = "FnB Group") -> dict:
    """Buat konfigurasi dasar + Super Admin. Return {"created": bool, ...}; tidak menyentuh DB yang sudah terisi."""
    if not EMAIL_RE.match(email or ""):
        raise ValueError(f"Email admin tidak valid: {email!r}")
    if len(password or "") < 8:
        raise ValueError("Password admin minimal 8 karakter")
    db = get_db()
    if await db.users.count_documents({}):
        return {"created": False, "reason": "Database sudah berisi pengguna — inisialisasi dilewati"}

    group = doc({"name": company, "legal_name": company, "currency_default": "IDR",
                 "settings": {"timezone": "Asia/Jakarta", "date_format": "DD MMM YYYY"}})
    await db.groups.insert_one(group)

    role_ids: dict[str, str] = {}
    for r in ROLES:
        if not await db.roles.find_one({"code": r["code"], "deleted_at": None}):
            rec = doc(r)
            await db.roles.insert_one(rec)
            role_ids[r["code"]] = rec["id"]
        else:
            role_ids[r["code"]] = (await db.roles.find_one({"code": r["code"], "deleted_at": None}))["id"]

    coa_by_code: dict[str, str] = {}
    if not await db.chart_of_accounts.count_documents({"deleted_at": None}):
        for code, name, type_, normal, postable, parent_code in COA_TREE:
            rec = doc({"code": code, "name": name, "type": type_, "normal_balance": normal, "is_postable": postable,
                       "parent_id": coa_by_code.get(parent_code) if parent_code else None,
                       "level": (parent_code.count(".") + 1) if parent_code else 1})
            await db.chart_of_accounts.insert_one(rec)
            coa_by_code[code] = rec["id"]
    else:
        async for c in db.chart_of_accounts.find({"deleted_at": None}, {"code": 1, "id": 1}):
            coa_by_code[c["code"]] = c["id"]

    if not await db.tax_codes.count_documents({}):
        await db.tax_codes.insert_one(doc({"code": "PPN-11", "name": "PPN 11%", "rate": 0.11,
                                           "gl_account_payable_id": coa_by_code.get("2110"),
                                           "gl_account_receivable_id": coa_by_code.get("1401")}))
    if not await db.payment_methods.count_documents({}):
        for code, name, type_ in [("CASH", "Tunai", "cash"), ("QRIS", "QRIS", "qris"),
                                  ("CARD", "Debit/Kredit", "card"), ("PETTY", "Petty Cash", "cash"),
                                  # P1-5 (L-18): porsi tagihan yang dibayar DP reservasi → Dr Uang Muka Pelanggan
                                  ("DPRSV", "DP Reservasi", "deposit")]:
            await db.payment_methods.insert_one(doc({"code": code, "name": name, "type": type_, "bank_account_id": None}))
    for code, prefix, padding, fmt in NUMBER_SERIES:
        if not await db.number_series.find_one({"code": code}):
            await db.number_series.insert_one(doc({"code": code, "prefix": prefix, "padding": padding,
                                                   "reset": "monthly" if "{MM}" in fmt else "yearly",
                                                   "current_value": 0, "format": fmt}))
    for code, name, type_, gl_code in BASE_CATEGORIES:
        if not await db.categories.find_one({"code": code}):
            await db.categories.insert_one(doc({"code": code, "name": name, "type": type_,
                                                "gl_account_id": coa_by_code.get(gl_code)}))
    if not await db.system_settings.find_one({"key": "gl_mapping"}):
        await db.system_settings.insert_one({**doc(), "key": "gl_mapping",
                                             "value": build_gl_mapping(coa_by_code, []), "updated_at": now()})
    # P0-12 (audit 2026-12-12): akun BPJS/PB1/AR + kunci standar (aset, piutang tak tertagih, PPh potong) langsung
    # lengkap — layar Pemetaan Akun `missing_required = 0` sejak instalasi, tidak menunggu restart backend.
    from services.gl_mapping import ensure_default_accounts
    await ensure_default_accounts()

    admin = doc({"email": email.strip().lower(), "password_hash": hash_password(password), "full_name": full_name,
                 "status": "active", "role_ids": [role_ids["SUPER_ADMIN"]], "outlet_ids": ["*"], "brand_ids": [],
                 "default_portal": "admin", "failed_login_count": 0, "locked_until": None, "mfa_enabled": False})
    await db.users.insert_one(admin)
    # Izin bawaan `GRANTS` langsung lengkap — backend sudah menyala sebelum seed ini (install.sh) dan tidak direstart.
    from services.rbac_sync import ensure_rbac_grants, ensure_role_defaults
    await ensure_rbac_grants()
    await ensure_role_defaults()
    return {"created": True, "email": admin["email"], "roles": len(role_ids), "coa": len(coa_by_code)}


async def reset_all_passwords(password: str) -> int:
    """Ganti password semua pengguna aktif (mis. data demo memakai password publik Demo@2026)."""
    if len(password or "") < 8:
        raise ValueError("Password minimal 8 karakter")
    res = await get_db().users.update_many({"deleted_at": None},
                                           {"$set": {"password_hash": hash_password(password), "failed_login_count": 0,
                                                     "locked_until": None, "updated_at": now()}})
    await get_db().refresh_tokens.delete_many({})
    return res.modified_count


DEMO_ADMIN_EMAIL = "admin@fnbgroup.id"


async def reset_passwords_per_user(*, fixed: dict[str, str] | None = None) -> list[tuple[str, str]]:
    """S-30 / R3-20: password acak BERBEDA untuk tiap pengguna aktif (mode demo installer). Dulu satu password untuk
    semua akun — siapa pun yang diberi akun demo Outlet Manager juga memegang password SUPER_ADMIN. `fixed` = password
    pilihan per email (mis. ADMIN_PASSWORD untuk admin). Sesi lama dicabut. Return [(email, password)] urut email —
    dicetak sekali oleh CLI (install.sh menyimpannya ke berkas kredensial root, umask 077), tidak disimpan di DB."""
    fixed = {k.strip().lower(): v for k, v in (fixed or {}).items()}
    for v in fixed.values():
        if len(v or "") < 8:
            raise ValueError("Password minimal 8 karakter")
    db = get_db()
    out: list[tuple[str, str]] = []
    users = await db.users.find({"deleted_at": None}, {"_id": 0, "id": 1, "email": 1}).sort("email", 1).to_list(None)
    for u in users:
        email = str(u.get("email") or "").strip().lower()
        pw = fixed.get(email) or generate_password()
        await db.users.update_one({"id": u["id"]}, {"$set": {
            "password_hash": hash_password(pw), "failed_login_count": 0, "locked_until": None, "updated_at": now()},
            "$inc": {"token_version": 1}})
        out.append((email, pw))
    await db.refresh_tokens.delete_many({})
    return out


async def _main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--email")
    ap.add_argument("--name", default="Administrator")
    ap.add_argument("--company", default="FnB Group")
    ap.add_argument("--reset-all-passwords", action="store_true")
    ap.add_argument("--admin-email", default=DEMO_ADMIN_EMAIL,
                    help="akun yang password-nya dicetak sebagai PASSWORD= (mode --reset-all-passwords)")
    a = ap.parse_args(argv)
    password = os.environ.get("ADMIN_PASSWORD") or ""
    generated = not password
    if generated:
        password = generate_password()
    await init_db()
    try:
        if a.reset_all_passwords:
            admin = a.admin_email.strip().lower()
            rows = await reset_passwords_per_user(fixed=None if generated else {admin: password})
            print(f"Password {len(rows)} pengguna diganti — acak, berbeda per akun (mode demo: jangan untuk data nyata).")
            for email, pw in rows:
                print(f"ACCOUNT={email} {pw}")       # dibaca install.sh → berkas kredensial root; tampil sekali
            password = dict(rows).get(admin) or ""
        else:
            if not a.email:
                ap.error("--email wajib diisi")
            out = await init_production(email=a.email, password=password, full_name=a.name, company=a.company)
            if not out["created"]:
                print(out["reason"])
                return 0
            print(f"Database produksi siap: {out['roles']} peran, {out['coa']} akun COA. Super Admin: {out['email']}")
        if generated and password:
            print(f"PASSWORD={password}")          # dibaca install.sh; tampil sekali
    finally:
        await close_db()
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(_main(sys.argv[1:])))
