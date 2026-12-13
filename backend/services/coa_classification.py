"""Klasifikasi akun COA — satu sumber jenis, kelompok & saldo normal (audit data 2026-12-12: L-42 / A1-19 / E-36, P2-3).

Dulu Master Data menyimpan `type`/`normal_balance` apa adanya (string bebas). Neraca hanya mengenal asset/liability/
equity, laba berjalan hanya revenue/cogs/expense, Trial Balance menganggap saldo normal kosong = debit sedangkan neraca
menganggap kewajiban kosong = kredit → satu akun berjenis di luar himpunan hilang dari laporan dan neraca tidak seimbang.

Aturan (dipakai Master Data, JE manual, jurnal berulang & migrasi):
- `type` WAJIB salah satu `ACCOUNT_TYPES` (sama dengan template impor COA `excel_import_service`); sinonim umum (huruf
  besar/kecil, "aset", "beban", …) dinormalkan. Kelompok normal (`GROUP_OF`): aset/kewajiban/ekuitas/pendapatan/beban.
- `normal_balance` = "Dr" | "Cr"; kosong → bawaan jenisnya (`DEFAULT_NORMAL`). Kontra-akun (akumulasi penyusutan,
  diskon penjualan) boleh berbeda dari bawaan — diisi eksplisit.
- Akun header (`is_postable: False`) tidak bisa diposting; hanya akun header yang boleh menjadi induk (`parent_id`),
  induk & anak satu kelompok; akun bertransaksi tidak bisa dijadikan header, akun beranak tidak bisa dijadikan postable.
- `classify_legacy_accounts()` (startup, idempoten): akun lama tanpa jenis/saldo normal yang sah diisi HANYA dari kode
  akun standar (`seed.seed_demo.COA_TREE`, sumber yang sama dengan installer) atau dari induk yang sudah berjenis sah;
  sisanya TIDAK ditebak — dilaporkan (log WARNING tiap startup berisi kode akunnya) dan ditolak JE manual/jurnal
  berulang (`COA_UNCLASSIFIED`) sampai jenisnya diisi di Master Data › COA.
"""
from __future__ import annotations

import logging
from datetime import datetime, timezone
from typing import Any, Optional

from core.db import get_db
from core.exceptions import ValidationError

logger = logging.getLogger("aurora.coa")

ACCOUNT_TYPES: tuple[str, ...] = ("asset", "liability", "equity", "revenue", "cogs", "expense")
GROUP_OF: dict[str, str] = {"asset": "asset", "liability": "liability", "equity": "equity", "revenue": "revenue",
                            "cogs": "expense", "expense": "expense"}
GROUP_LABEL: dict[str, str] = {"asset": "Aset", "liability": "Kewajiban", "equity": "Ekuitas", "revenue": "Pendapatan",
                               "expense": "Beban"}
DEFAULT_NORMAL: dict[str, str] = {"asset": "Dr", "liability": "Cr", "equity": "Cr", "revenue": "Cr", "cogs": "Dr",
                                  "expense": "Dr"}
_TYPE_ALIASES: dict[str, str] = {
    "aset": "asset", "assets": "asset", "aktiva": "asset", "harta": "asset",
    "kewajiban": "liability", "liabilitas": "liability", "liabilities": "liability",
    "ekuitas": "equity", "modal": "equity",
    "pendapatan": "revenue", "income": "revenue", "penjualan": "revenue",
    "hpp": "cogs", "harga pokok penjualan": "cogs", "cost of goods sold": "cogs",
    "beban": "expense", "biaya": "expense", "expenses": "expense",
}
_NB_ALIASES: dict[str, str] = {"dr": "Dr", "d": "Dr", "debit": "Dr", "debet": "Dr",
                               "cr": "Cr", "c": "Cr", "k": "Cr", "credit": "Cr", "kredit": "Cr"}
TYPES_HELP = "asset / liability / equity / revenue / cogs / expense"


def normalize_type(value: Any) -> Optional[str]:
    """Jenis akun kanonis, atau None bila tidak dikenal/kosong."""
    if not isinstance(value, str):
        return None
    v = " ".join(value.strip().lower().replace("_", " ").split())
    if v in ACCOUNT_TYPES:
        return v
    return _TYPE_ALIASES.get(v)


def normalize_normal_balance(value: Any) -> Optional[str]:
    if not isinstance(value, str):
        return None
    return _NB_ALIASES.get(value.strip().lower())


async def list_accounts(*, type: Optional[str] = None, is_postable: Optional[bool] = None) -> list[dict]:
    """Akun COA aktif (belum dihapus) urut kode — GET /api/finance/chart-of-accounts (G8: dulu query di router)."""
    q: dict = {"deleted_at": None, "active": True}
    if type:
        q["type"] = type
    if is_postable is not None:
        q["is_postable"] = is_postable
    return await get_db().chart_of_accounts.find(q, {"_id": 0}).sort("code", 1).to_list(None)


def is_classified(coa: Optional[dict]) -> bool:
    """Akun sudah berjenis kanonis (syarat diposting lewat JE manual & tampil konsisten di semua laporan)."""
    return bool(coa) and coa.get("type") in ACCOUNT_TYPES


def group_of(coa: Optional[dict]) -> Optional[str]:
    t = normalize_type((coa or {}).get("type"))
    return GROUP_OF.get(t) if t else None


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


async def check_coa_write(payload: dict, *, before: Optional[dict] = None, account_id: Optional[str] = None) -> dict:
    """Validasi & normalisasi field klasifikasi pada tulis Master Data COA (`before=None` = akun baru).

    Mengubah `payload` di tempat (nilai kanonis) dan mengembalikannya. Galat → ValidationError (400) per field."""
    db = get_db()
    creating = before is None
    cur = {**(before or {}), **payload}
    if creating or "type" in payload:
        t = normalize_type(cur.get("type"))
        if not t:
            raise ValidationError(f"Jenis akun wajib diisi: {TYPES_HELP}", field="type", code="COA_TYPE_INVALID")
        payload["type"] = t
    else:
        t = normalize_type(cur.get("type"))
    if creating or "normal_balance" in payload:
        raw = cur.get("normal_balance")
        nb = normalize_normal_balance(raw) if raw not in (None, "") else (DEFAULT_NORMAL.get(t) if t else None)
        if not nb:
            raise ValidationError("Saldo normal harus Dr (debit) atau Cr (kredit)", field="normal_balance",
                                  code="COA_NORMAL_BALANCE_INVALID")
        payload["normal_balance"] = nb
    if "is_postable" in payload and not isinstance(payload["is_postable"], bool):
        raise ValidationError("is_postable harus true/false", field="is_postable")
    if creating:
        payload.setdefault("is_postable", True)
    acc_id = account_id or (before or {}).get("id")
    parent_id = payload.get("parent_id")
    if parent_id and (creating or parent_id != (before or {}).get("parent_id")):
        if parent_id == acc_id:
            raise ValidationError("Akun tidak boleh menjadi induk dirinya sendiri", field="parent_id")
        parent = await db.chart_of_accounts.find_one({"id": parent_id, "deleted_at": None},
                                                     {"_id": 0, "id": 1, "code": 1, "type": 1, "is_postable": 1,
                                                      "parent_id": 1})
        if not parent:
            raise ValidationError("Akun induk tidak ditemukan", field="parent_id", code="REF_NOT_FOUND")
        if parent.get("is_postable") is not False:
            raise ValidationError(f"Akun induk {parent.get('code')} bukan akun header — induk harus akun header "
                                  "(tidak bisa diposting)", field="parent_id", code="COA_PARENT_NOT_HEADER")
        if group_of(parent) != GROUP_OF.get(t or ""):
            raise ValidationError(f"Akun induk {parent.get('code')} berkelompok "
                                  f"{GROUP_LABEL.get(group_of(parent) or '', '?')}, akun ini "
                                  f"{GROUP_LABEL.get(GROUP_OF.get(t or ''), '?')} — induk & anak harus satu kelompok",
                                  field="parent_id", code="COA_PARENT_GROUP")
        seen, up = {acc_id}, parent
        for _ in range(32):  # cegah siklus induk (A → B → A)
            nxt = up.get("parent_id")
            if not nxt:
                break
            if nxt in seen:
                raise ValidationError("Susunan induk akun membentuk lingkaran", field="parent_id")
            seen.add(nxt)
            up = await db.chart_of_accounts.find_one({"id": nxt}, {"_id": 0, "parent_id": 1}) or {}
    if not creating and acc_id:
        from services._finance.journals import account_has_postings
        # CTL-09: jenis/saldo normal/kategori beku setelah berjurnal — KECUALI membetulkan nilai lama yang tidak sah
        # (L-42: akun lama yang tidak bisa diklasifikasi migrasi harus tetap bisa dilengkapi pengguna)
        frozen = [k for k in ("type", "normal_balance", "category") if k in payload and payload[k] != before.get(k)
                  and not (k == "type" and before.get(k) not in ACCOUNT_TYPES)
                  and not (k == "normal_balance" and before.get(k) not in ("Dr", "Cr"))]
        if frozen and await account_has_postings(acc_id):
            raise ValidationError(f"COA sudah punya jurnal — '{frozen[0]}' tidak boleh diubah", field=frozen[0],
                                  code="COA_HAS_POSTINGS")
        was_postable = before.get("is_postable") is not False
        if payload.get("is_postable") is False and was_postable:
            if await account_has_postings(acc_id):
                raise ValidationError("Akun sudah punya jurnal — tidak bisa dijadikan akun header", field="is_postable",
                                      code="COA_HAS_POSTINGS")
        if payload.get("is_postable") is True and not was_postable:
            if await db.chart_of_accounts.find_one({"parent_id": acc_id, "deleted_at": None}, {"_id": 1}):
                raise ValidationError("Akun header masih punya sub-akun — pindahkan sub-akunnya dulu",
                                      field="is_postable", code="COA_HAS_CHILDREN")
        if "type" in payload and GROUP_OF.get(payload["type"]) != group_of(before):
            kids = [k async for k in db.chart_of_accounts.find({"parent_id": acc_id, "deleted_at": None},
                                                                {"_id": 0, "type": 1})]
            if any(group_of(k) != GROUP_OF.get(payload["type"]) for k in kids):
                raise ValidationError("Sub-akun berkelompok lain — kelompok akun header tidak bisa diganti",
                                      field="type", code="COA_PARENT_GROUP")
    return payload


async def classify_legacy_accounts() -> dict:
    """Migrasi idempoten (startup): isi/normalkan `type` & `normal_balance` akun lama.

    Sumber (berurutan): nilai yang ada (dinormalkan: huruf besar/kecil & sinonim) → kode akun standar (COA_TREE) →
    induk berjenis sah. Saldo normal kosong → saldo normal kode standar, atau bawaan jenisnya. Tidak ada tebakan dari
    nama/angka depan kode. Akun yang tetap tak terklasifikasi dikembalikan di `unresolved` (dan dicatat di log)."""
    from seed.seed_demo import COA_TREE
    db = get_db()
    standard = {row[0]: (row[2], row[3]) for row in COA_TREE}
    docs = [d async for d in db.chart_of_accounts.find(
        {"deleted_at": None}, {"_id": 0, "id": 1, "code": 1, "name": 1, "type": 1, "normal_balance": 1, "parent_id": 1})]
    by_id = {d["id"]: d for d in docs if d.get("id")}
    resolved: dict[str, tuple[str, str]] = {}  # id → (type, sumber)
    for d in docs:
        t = normalize_type(d.get("type"))
        if t:
            resolved[d["id"]] = (t, "normalisasi")
        elif str(d.get("code") or "") in standard:
            resolved[d["id"]] = (standard[str(d["code"])][0], "kode standar")
    for _ in range(8):  # warisi jenis dari induk (berlapis), berhenti bila tak ada yang berubah
        changed = False
        for d in docs:
            pid = d.get("parent_id")
            if d.get("id") and d["id"] not in resolved and pid in resolved:
                resolved[d["id"]] = (resolved[pid][0], "induk")
                changed = True
        if not changed:
            break
    updated, unresolved = 0, []
    for d in docs:
        if not d.get("id"):
            continue
        if d["id"] not in resolved:
            unresolved.append({"id": d["id"], "code": d.get("code"), "name": d.get("name"), "type": d.get("type")})
            continue
        t, src = resolved[d["id"]]
        fix: dict = {}
        if d.get("type") != t:
            fix["type"] = t
        nb = normalize_normal_balance(d.get("normal_balance"))
        if not nb:
            std = standard.get(str(d.get("code") or ""))
            nb = std[1] if std and std[0] == t else DEFAULT_NORMAL[t]
        if d.get("normal_balance") != nb:
            fix["normal_balance"] = nb
        if not fix:
            continue
        res = await db.chart_of_accounts.update_one(
            {"id": d["id"], "type": d.get("type"), "normal_balance": d.get("normal_balance")},
            {"$set": {**fix, "classification_source": src, "classified_at": _now()}})
        updated += res.modified_count
    if updated:
        logger.info("klasifikasi COA lama: %d akun dinormalkan/diisi", updated)
    if unresolved:
        logger.warning("klasifikasi COA: %d akun tanpa jenis yang sah — isi di Master Data › COA: %s", len(unresolved),
                       ", ".join(str(u.get("code")) for u in unresolved[:20]))
    return {"updated": updated, "unresolved": unresolved}


# Akun kontrol buku pembantu (kunci pemetaan akun → label): saldonya harus = Σ dokumen pembantu (cek harian
# `ar_control`/`ap_control`/`inventory_control` di services/data_invariants.py), jadi tidak boleh digeser JE manual.
CONTROL_KEYS: dict[str, str] = {"ar_receivable": "piutang usaha", "accounts_payable": "hutang usaha",
                                "inventory": "persediaan", "inventory_in_transit": "persediaan dalam perjalanan"}


async def control_accounts() -> dict[str, str]:
    """{coa_id: label} akun kontrol menurut pemetaan akun (nilai tunggal, peta per toko, atau kunci `<kunci>.<toko>`).
    Pemetaan belum ada → {}."""
    from core.exceptions import AuroraException
    from services import gl_mapping
    try:
        m = await gl_mapping.get_mapping()
    except AuroraException:
        return {}
    out: dict[str, str] = {}
    for k, v in (m or {}).items():
        label = CONTROL_KEYS.get(str(k).split(".", 1)[0])
        if not label:
            continue
        for cid in (v.values() if isinstance(v, dict) else [v]):
            if isinstance(cid, str) and cid:
                out[cid] = label
    return out

