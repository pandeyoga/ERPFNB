"""Data master generik (`/api/master/{entity}`) — akses data & validasi yang membaca DB (P3 / G8: dipindah apa adanya dari
routers/master.py).

Router tetap memegang konfigurasi & aturan tanpa DB (peta entitas `_ENTITIES`, daftar putih field `_FIELDS` + aturan
gema S-21, izin baca/tulis per entitas, penyamaran karyawan, pembersihan payload gaji CTL-10, flag item ADR-0013) dan
urutan validasinya; modul ini menyediakan langkah yang menyentuh DB: daftar/detail, cek toko & identitas karyawan
(L-46), rujukan akun GL (S-21 / R6-03), keunikan kode, simpan/ubah/hapus-lunak.
"""
from __future__ import annotations

import re
import uuid
from contextlib import nullcontext
from typing import Optional

from pymongo.errors import DuplicateKeyError

from core.db import get_db, serialize
from core.exceptions import ConflictError, ValidationError
from core.clock import now_iso as _now
from services.master_refs import account_gl_slot, check_account_gl_free
from services.tax_rules_id import normalize_npwp, valid_nik


async def list_records(col: str, query: dict, *, sort_field: str, skip: int, limit: int) -> tuple[list[dict], int]:
    db = get_db()
    items = await db[col].find(query).sort(sort_field, 1).skip(skip).limit(limit).to_list(limit)
    total = await db[col].count_documents(query)
    return [serialize(d) for d in items], total


async def get_record(col: str, id_: str) -> Optional[dict]:
    """Dokumen aktif (belum dihapus) mentah, atau None."""
    return await get_db()[col].find_one({"id": id_, "deleted_at": None})


async def check_employee_outlet(outlet_id, *, required: bool) -> None:
    """CTL-10: employees must belong to an existing outlet (per-outlet payroll & SC allocation)."""
    if not outlet_id:
        if required:
            raise ValidationError("Outlet wajib diisi untuk karyawan", field="outlet_id")
        return
    if not await get_db().outlets.find_one({"id": outlet_id, "deleted_at": None}, {"_id": 1}):
        raise ValidationError("Outlet tidak ditemukan", field="outlet_id")


_ID_CHARS = re.compile(r"[\d.\-\s]+")
_EMAIL_RE = re.compile(r"[^@\s]+@[^@\s]+\.[^@\s]+")
EMPLOYEE_FORMATS = {
    "nik": (lambda v: _ID_CHARS.fullmatch(v) and valid_nik(v), "NIK harus 16 angka, sama seperti di KTP."),
    "npwp": (lambda v: _ID_CHARS.fullmatch(v) and normalize_npwp(v), "NPWP harus 15 atau 16 angka, sama seperti di kartu NPWP."),
    "email": (_EMAIL_RE.fullmatch, "Email tidak valid. Tulis lengkap, mis. nama@contoh.com."),
}


def check_employee_formats(payload: dict, before: Optional[dict] = None) -> None:
    """NIK/NPWP yang salah baru ketahuan saat PPh 21 dipotong 20% lebih tinggi atau bukti potongnya gagal dibuat. Hanya
    isian yang berubah yang diperiksa, jadi karyawan lama tetap bisa diubah."""
    for field, (valid, message) in EMPLOYEE_FORMATS.items():
        value = payload.get(field)
        if value in (None, "") or value == (before or {}).get(field):
            continue
        if not valid(str(value).strip()):
            raise ValidationError(f"{message} Kosongkan bila belum ada.", field=field)


async def check_employee_identity(payload: dict, *, exclude_id: str | None = None) -> None:
    """L-46 / A3-11 (E-52): satu akun ↔ satu karyawan. Email dinormalkan (huruf kecil, tanpa spasi) & unik;
    `user_id` harus akun yang ada dan belum tertaut ke karyawan lain (dulu tautan ganda → slip/kasbon tampil ke orang lain).
    Menormalkan `payload["email"]` / `payload["user_id"]` di tempat."""
    db = get_db()
    others = {"deleted_at": None, **({"id": {"$ne": exclude_id}} if exclude_id else {})}
    if "email" in payload:
        email = (payload.get("email") or "").strip().lower() or None
        payload["email"] = email
        if email and await db.employees.find_one(
                {**others, "email": {"$regex": f"^{re.escape(email)}$", "$options": "i"}}, {"_id": 1}):
            raise ConflictError(f"Email '{email}' sudah dipakai karyawan lain", field="email")
    if "user_id" in payload:
        uid = payload.get("user_id") or None
        payload["user_id"] = uid
        if uid is not None:
            if not isinstance(uid, str) or not await db.users.find_one({"id": uid, "deleted_at": None}, {"_id": 1}):
                raise ValidationError("Akun pengguna untuk karyawan tidak ditemukan", field="user_id")
            other = await db.employees.find_one({**others, "user_id": uid}, {"_id": 0, "code": 1})
            if other:
                raise ConflictError(f"Akun ini sudah tertaut ke karyawan lain (kode {other.get('code') or '-'}) — satu akun "
                                    "hanya untuk satu karyawan. Lepaskan dulu tautannya di karyawan itu.", field="user_id")


def check_outlet_brand(payload: dict, before: Optional[dict] = None) -> None:
    """M-387: toko baru wajib punya brand — toko tanpa brand hilang dari pemilih Brand/Toko, laporan per brand, dan
    formulir pengguna. Toko lama yang belum ber-brand tetap bisa diubah; brand yang sudah ada tidak bisa dikosongkan."""
    if payload.get("brand_id"):
        return
    if before is None or ("brand_id" in payload and before.get("brand_id")):
        raise ValidationError("Brand toko wajib dipilih — buat brand-nya dulu di Master Data › Brands bila belum ada",
                              field="brand_id")


# S-21 / R6-03: rujukan akun GL di master (kategori, metode bayar, rekening, kode pajak, item) harus akun COA yang ada &
# aktif — dulu id apa pun tersimpan lewat Master Data (rekening kas/bank bisa menunjuk akun beban/pendapatan, melewati
# validasi `cash_bank_service.save_account`). Hanya nilai yang BERUBAH yang dicek (gema form tidak memblokir edit lain).
GL_REF_FIELDS = ("gl_account_id", "contra_account_id", "gl_account_payable_id", "gl_account_receivable_id")


# Jenis akun yang wajar per tipe kategori: belanja barang/jasa → beban, HPP, atau persediaan/aset
SPEND_ACCOUNT_TYPES = ("expense", "cogs", "asset")
_CATEGORY_ACCOUNT_TYPES = {"item": SPEND_ACCOUNT_TYPES, "expense": SPEND_ACCOUNT_TYPES, "revenue": ("revenue",)}
_NOT_SPEND_KEYS = {"cards_receivable": "piutang kartu", "marketplace_receivable": "piutang marketplace",
                   "ar_receivable": "piutang usaha", "employee_advance_receivable": "piutang kasbon karyawan",
                   "input_vat": "PPN Masukan", "accumulated_depreciation": "akumulasi penyusutan"}


async def money_accounts() -> dict[str, str]:
    """{id akun: sebutan} akun aset yang bukan akun belanja: penampung uang atau tagihan (kas, bank, piutang; jurnalnya
    mendebit dan mengkredit akun yang sama), PPN Masukan, dan akumulasi penyusutan. Dibaca dari rekening, metode bayar,
    kode, dan pemetaan akun."""
    from core.exceptions import AuroraException
    from services import gl_mapping
    from services.cashflow_service import _cash_coa_ids
    out = {m["gl_account_id"]: "metode bayar" async for m in get_db().payment_methods.find(
        {"gl_account_id": {"$nin": [None, ""]}, "deleted_at": None}, {"_id": 0, "gl_account_id": 1})}
    out.update(dict.fromkeys(await _cash_coa_ids(), "kas/bank"))
    try:
        mapping = await gl_mapping.get_mapping()
    except AuroraException:     # pemetaan akun belum diatur
        return out
    for k, v in mapping.items():
        if label := _NOT_SPEND_KEYS.get(str(k).split(".", 1)[0]):
            out.update(dict.fromkeys(filter(None, v.values() if isinstance(v, dict) else [v]), label))
    return out


def spend_account_problem(coa: dict, money: dict[str, str]) -> Optional[str]:
    """Sebab akun ini tidak boleh menjadi akun belanja barang/jasa (kategori & Urgent Purchase); None = boleh.
    `money` = hasil `money_accounts()`."""
    from services.coa_classification import GROUP_LABEL, GROUP_OF
    if coa.get("type") not in SPEND_ACCOUNT_TYPES:
        return f"berjenis {GROUP_LABEL.get(GROUP_OF.get(coa.get('type')), 'tidak dikenal')}"
    return f"dipakai sebagai akun {money[coa['id']]}" if coa["type"] == "asset" and coa["id"] in money else None


async def _check_category_account(patch: dict, before: Optional[dict]) -> None:
    """GKM-15: akun pendapatan/hutang di kategori belanja membuat jurnal Urgent Purchase mendebit akun yang salah."""
    merged = {**(before or {}), **patch}
    changed = before is None or any(k in patch and patch[k] != before.get(k) for k in ("type", "gl_account_id"))
    allowed = _CATEGORY_ACCOUNT_TYPES.get(merged.get("type"))
    if not (changed and allowed and merged.get("gl_account_id")):
        return
    from services.coa_classification import GROUP_LABEL, GROUP_OF
    coa = await get_db().chart_of_accounts.find_one({"id": merged["gl_account_id"]}, {"_id": 0, "id": 1, "code": 1, "name": 1, "type": 1})
    if coa and coa.get("type") not in allowed:
        kind = GROUP_LABEL.get(GROUP_OF.get(coa.get("type")), "tidak dikenal")
        need = "akun pendapatan" if allowed == ("revenue",) else "akun beban, HPP, atau aset (persediaan)"
        raise ValidationError(f"Akun {coa.get('code')} {coa.get('name')} berjenis {kind}. Kategori ini butuh {need}.",
                              field="gl_account_id", code="CATEGORY_ACCOUNT_TYPE")
    if coa and allowed == SPEND_ACCOUNT_TYPES and (problem := spend_account_problem(coa, await money_accounts())):
        raise ValidationError(f"Akun {coa.get('code')} {coa.get('name')} {problem}. Pilih akun beban, HPP, atau persediaan.",
                              field="gl_account_id", code="CATEGORY_ACCOUNT_TYPE")


async def check_gl_refs(col: str, patch: dict, before: Optional[dict] = None) -> None:
    db = get_db()
    for f in GL_REF_FIELDS:
        v = patch.get(f)
        if f not in patch or v in (None, "") or (before is not None and before.get(f) == v):
            continue
        coa = await db.chart_of_accounts.find_one({"id": v, "deleted_at": None}, {"_id": 0, "type": 1, "active": 1}) \
            if isinstance(v, str) else None
        if not coa or coa.get("active") is False:
            raise ValidationError("Akun GL tidak ditemukan atau nonaktif", field=f)
        if col == "bank_accounts" and f == "gl_account_id" and coa.get("type") not in (None, "asset"):
            raise ValidationError(f"Akun GL rekening harus akun aset (kas/bank), bukan {coa.get('type')}", field=f)
    if col == "categories":
        await _check_category_account(patch, before)
    if col == "bank_accounts":
        # M-390: rekening aktif wajib berakun buku besar, sama dengan `cash_bank_service.save_account`; rekening lama
        # tanpa akun tetap bisa dinonaktifkan
        merged = {**(before or {}), **patch}
        if merged.get("active") is not False and not merged.get("gl_account_id"):
            raise ValidationError("Akun GL (akun buku besar kas/bank) wajib dipilih — tanpa akun, uang rekening ini "
                                  "tidak bisa dicatat di Payment, Voucher, maupun rekonsiliasi", field="gl_account_id",
                                  code="ACCOUNT_GL_MISSING")
        await check_account_gl_free(merged, before)


async def ensure_code_unique(col: str, field: str, code, *, exclude_id: Optional[str] = None) -> None:
    q: dict = {field: code, "deleted_at": None}
    if exclude_id:
        q["id"] = {"$ne": exclude_id}
    if await get_db()[col].find_one(q):
        raise ConflictError(f"{field} '{code}' sudah ada", field=field)


def _save_slot(col: str, doc: dict, before: Optional[dict] = None):
    """Rekening: cek akun GL diulang di dalam kunci singkat bersama penulisannya; master lain langsung ditulis."""
    return account_gl_slot(doc, before) if col == "bank_accounts" else nullcontext()


async def insert_record(col: str, payload: dict, *, user_id: str, uniq: Optional[str]) -> dict:
    """Simpan dokumen baru (id, jejak audit, `active` bawaan True). Index unik kode menolak duplikat → 409."""
    doc = dict(payload)
    doc["id"] = str(uuid.uuid4())
    doc["created_at"] = _now()
    doc["updated_at"] = _now()
    doc["deleted_at"] = None
    doc["created_by"] = user_id
    doc.setdefault("active", True)
    try:
        async with _save_slot(col, doc):
            await get_db()[col].insert_one(doc)
    except DuplicateKeyError as e:
        # Belt-and-suspenders: index might still be non-partial in older deployments
        raise ConflictError(
            f"Duplicate key on {col}: {e.details.get('keyValue', {})}",
            field=uniq,
        )
    return doc


async def update_record(col: str, id_: str, patch: dict, *, user_id: str) -> dict:
    patch["updated_at"] = _now()
    patch["updated_by"] = user_id
    before = await get_record(col, id_) if col == "bank_accounts" else None
    try:
        async with _save_slot(col, {**(before or {}), **patch}, before):
            return await get_db()[col].find_one_and_update({"id": id_}, {"$set": patch}, return_document=True)
    except DuplicateKeyError:   # dua orang menyimpan kode/email/akun yang sama bersamaan (index unik)
        raise ConflictError("Kode, email, atau akun ini baru saja dipakai data lain — muat ulang lalu periksa lagi")


async def soft_delete_record(col: str, id_: str) -> bool:
    res = await get_db()[col].update_one(
        {"id": id_, "deleted_at": None},
        {"$set": {"deleted_at": _now()}},
    )
    return bool(res.matched_count)
