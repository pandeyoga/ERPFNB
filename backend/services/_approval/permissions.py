"""Permission & step-matching helpers (perm | role | user modes)."""
from typing import Optional

from core.security import get_user_permissions

from services._approval.constants import ENTITY_COLLECTIONS
from services._approval.delegations import _check_delegation


async def _user_has_any_perm(user: dict, any_of_perms: list[str], *,
                              entity_type: Optional[str] = None) -> bool:
    if not any_of_perms:
        return True  # No requirement
    perms = await get_user_permissions(user)
    if "*" in perms:
        return True
    if any(p in perms for p in any_of_perms):
        return True
    # Check delegation
    return await _check_delegation(user["id"], any_of_perms, entity_type=entity_type)


async def _user_matches_step(user: dict, step: dict, *,
                              entity_type: Optional[str] = None,
                              perms: Optional[set] = None,
                              check_delegation: bool = True) -> bool:
    """Check if user is eligible to take this step.

    Backwards compatible:
      - If step has only `any_of_perms` (no match_mode), behaves as legacy.
      - If `match_mode` is set, uses that mode primarily; legacy perm check
        is still applied as fallback for "*" superusers.

    Satu aturan kelayakan untuk menyetujui DAN untuk antrean (`_approval/queue.py`). `perms` = izin yang sudah
    dihitung (hindari query per dokumen); `check_delegation=False` bila pengguna pasti tidak punya delegasi aktif.
    """
    if perms is None:
        perms = await get_user_permissions(user)
    if "*" in perms:
        return True

    mode = step.get("match_mode") or "permission"

    if mode == "user":
        user_ids = step.get("any_of_user_ids") or []
        if user_ids and user["id"] in user_ids:
            return True
        return False

    if mode == "role":
        role_ids = step.get("any_of_role_ids") or []
        user_role_ids = user.get("role_ids") or []
        if role_ids and any(rid in user_role_ids for rid in role_ids):
            return True
        return False

    # Default: permission mode (backwards compat)
    required = step.get("any_of_perms") or []
    if not required:
        return True
    if any(p in perms for p in required):
        return True
    if not check_delegation:
        return False
    return await _check_delegation(user["id"], required, entity_type=entity_type)


async def may_approve_type(user: dict, entity_type: str) -> bool:
    """G3 / S-33 (audit data 2026-12-12): apakah `user` SECARA PRINSIP boleh memutus dokumen `entity_type`?

    Gerbang route approve/reject (sebelum memuat dokumen): pengguna cocok dengan SALAH SATU step workflow aktif
    (mode izin/peran/pengguna, termasuk delegasi) atau memegang izin penyetuju bawaan jenis dokumen itu
    (`default_required_perms`). Step tanpa syarat (any_of_perms kosong) TIDAK memberi akses di gerbang ini — dulu
    dokumen tanpa workflow bisa diputus siapa pun yang login. Kelayakan step yang SEDANG berjalan tetap diperiksa
    engine (`runtime.approve/reject`)."""
    from services._approval.queue import default_required_perms, holds_required
    from services._approval.workflow import get_workflow
    perms = set(user.get("permissions") or await get_user_permissions(user))
    if "*" in perms:
        return True
    steps: list[dict] = []
    wf = await get_workflow(entity_type)
    for tier in ((wf or {}).get("rule_data") or {}).get("tiers") or []:
        steps += tier.get("steps") or []
    defaults = default_required_perms(entity_type)
    if defaults and holds_required(entity_type, perms, defaults):
        return True
    from services._approval.authority import APPROVER_ADVANCE_PERM
    if entity_type == "employee_advance" and APPROVER_ADVANCE_PERM in perms:      # kasbon yang mana: `authority.decide`
        return True
    if defaults and entity_type in ENTITY_COLLECTIONS:      # delegasi hanya untuk jenis di mesin persetujuan
        steps.append({"any_of_perms": defaults})
    for step in steps:
        mode = step.get("match_mode") or "permission"
        if mode == "permission" and not step.get("any_of_perms"):
            continue
        if await _user_matches_step(user, step, entity_type=entity_type, perms=perms):
            return True
    return False


# ── SoD (pemisahan tugas / maker-checker) dokumen keuangan ───────────────────────────────────────────────────────
# Audit data 2026-12-12 P2-5 / L-42 (A1-15, E-32): dulu SoD hanya di mesin persetujuan (Payment). Voucher kas/bank,
# pemindahan dana, nota kredit/debit (setujui atau `post_now`), eksekusi payment run, kirim invoice AR, write-off
# piutang dan persetujuan selisih invoice vendor bisa dibuat & diposting orang yang sama (FINANCE_STAFF memegang
# `finance.voucher.create` + `finance.voucher.approve`). Satu aturan untuk semuanya: pembuat dokumen tidak boleh
# menyetujui/memposting dokumennya sendiri → 403 `APPROVAL_SOD_VIOLATION`. Pengecualian usaha kecil (satu orang
# keuangan): izin EKSPLISIT `finance.sod.override` — wildcard `*` Super Admin TIDAK termasuk (sama dengan SoD mesin
# persetujuan) — dan setiap pemakaiannya dicatat di audit log (`action="sod_override"`).
SOD_OVERRIDE_PERM = "finance.sod.override"
FINANCE_SOD_TYPES: dict[str, str] = {
    "journal_entry": "jurnal manual",
    "ap_invoice": "invoice vendor (AP)",
    "gr_price_variance": "selisih harga barang datang",
    "ar_invoice": "invoice AR",
    "ar_invoice_send": "invoice AR",
    "ar_write_off": "write-off piutang",
    "credit_note": "nota kredit/debit & refund",
    "payment_request": "Payment",
    "payment_cancellation": "pembatalan Payment",
    "payment_run": "payment run",
    "cash_voucher": "voucher kas/bank",
    "fund_transfer": "pemindahan dana",
    "petty_cash": "transaksi kas kecil",
    "urgent_purchase": "urgent purchase",
}
_SOD_ACTIONS = {"approve": "menyetujui", "post": "memposting", "post_now": "memposting langsung",
                "send": "menerbitkan", "write_off": "me-write-off", "execute": "mengeksekusi"}


def maker_of(doc: dict) -> Optional[str]:
    """Pembuat dokumen: `calculated_by` (service charge & insentif: yang menghitung angkanya terakhir), `created_by`
    (dokumen keuangan) atau `requester_user_id` (dokumen mesin persetujuan lama)."""
    doc = doc or {}
    return doc.get("calculated_by") or doc.get("created_by") or doc.get("requester_user_id")


# Dokumen yang dikerjakan beberapa orang (M-187, M-197, M-473): semuanya bukan "orang kedua". Modul pemilik mengisi `sod_user_ids`.
_PARTY_TEXT = {"stock_opname": "Yang memulai, menghitung, atau mengajukan opname tidak boleh mengesahkannya sendiri",
               "transfer_shortage": "Pembuat, pengirim, dan penerima kiriman tidak boleh memutus barang yang kurang",
               "stock_waste": "Yang mencatat bahan terbuang tidak boleh mengesahkan catatannya sendiri",
               "ar_invoice": "Yang membuat atau mengubah draf invoice tidak boleh mengirimnya sendiri",
               "ar_invoice_send": "Yang membuat atau mengubah draf invoice tidak boleh mengirimnya sendiri"}


def involved_in(doc: dict) -> set[str]:
    """Pembuat + semua yang ikut mengerjakan dokumen (`sod_user_ids`: penghitung opname, pengirim & penerima kiriman,
    pengubah draf invoice)."""
    return {i for i in (maker_of(doc), *((doc or {}).get("sod_user_ids") or [])) if i}


async def has_sod_override(user: dict) -> bool:
    """Izin `finance.sod.override` dipegang SECARA EKSPLISIT (lewat peran); `*` tidak dihitung."""
    return SOD_OVERRIDE_PERM in (set(user.get("permissions") or []) | await get_user_permissions(user))


async def load_actor(user_id: str, user: Optional[dict] = None) -> dict:
    """Pengguna pelaku untuk cek SoD di service yang hanya menerima `user_id` (jalur lama/skrip). Izin selalu dari
    peran (`role_ids`), bukan field `permissions` tersimpan; pengguna tak dikenal → tanpa izin."""
    if user is not None:
        return user
    from core.db import get_db
    return await get_db().users.find_one({"id": user_id}, {"_id": 0, "password_hash": 0, "permissions": 0}) \
        or {"id": user_id}


async def log_sod_override(entity_type: str, doc: dict, user: dict, *, action: str) -> None:
    from core.audit import log as audit_log
    await audit_log(user_id=user["id"], entity_type=entity_type, entity_id=doc.get("id"), action="sod_override",
                    after={"action": action, "doc_no": doc.get("doc_no") or doc.get("invoice_no"),
                           "maker": maker_of(doc)},
                    reason=f"Pembuat = penyetuju ({SOD_OVERRIDE_PERM})")


async def enforce_sod(entity_type: str, doc: dict, user: dict, *, action: str = "approve", log: bool = True) -> bool:
    """Pembuat `doc` ≠ `user`, kecuali izin eksplisit `finance.sod.override` (hanya dokumen keuangan).

    → False bila bukan pembuat; True bila pengecualian dipakai (dicatat audit `sod_override` bila `log`; `log=False`
    untuk cek sebelum dokumen tersimpan — pemanggil mencatat sendiri lewat `log_sod_override`). Selain itu 403."""
    if user.get("id") not in involved_in(doc):
        return False
    if entity_type in FINANCE_SOD_TYPES and await has_sod_override(user):
        if log:
            await log_sod_override(entity_type, doc, user, action=action)
        return True
    from core.exceptions import ForbiddenError
    if entity_type in _PARTY_TEXT:
        raise ForbiddenError(f"{_PARTY_TEXT[entity_type]}. Minta orang lain yang berwenang.", code="APPROVAL_SOD_VIOLATION")
    raise ForbiddenError(f"Pembuat dokumen tidak boleh {_SOD_ACTIONS.get(action, action)} dokumennya sendiri. "
                         "Minta orang lain yang berwenang", code="APPROVAL_SOD_VIOLATION")


def require_approver(entity_type: str):
    """FastAPI dependency untuk route approve/reject: 403 bila pengguna tidak mungkin menjadi penyetuju jenis dokumen
    ini (lihat `may_approve_type`)."""
    from fastapi import Depends

    from core.exceptions import ForbiddenError
    from core.security import current_user

    async def dep(user: dict = Depends(current_user)) -> dict:
        if await may_approve_type(user, entity_type):
            return user
        raise ForbiddenError("Anda bukan penyetuju dokumen jenis ini", code="INSUFFICIENT_PERMISSION")
    dep.__qualname__ = f"require_approver.<locals>.dep[{entity_type}]"
    return dep


def require_reader_or_approver(entity_type: str, *read_perms: str):
    """FastAPI dependency untuk route BACA satu dokumen (M-110): pemegang salah satu izin baca ATAU penyetuju jenis
    dokumen itu — yang diminta memutus harus bisa membuka dokumennya. Lingkup toko tetap diperiksa route-nya."""
    from fastapi import Depends

    from core.exceptions import ForbiddenError
    from core.security import current_user

    async def dep(user: dict = Depends(current_user)) -> dict:
        held = await get_user_permissions(user)
        if "*" in held or any(p in held for p in read_perms) or await may_approve_type(user, entity_type):
            return user
        raise ForbiddenError(f"Butuh salah satu izin: {', '.join(read_perms)}", code="INSUFFICIENT_PERMISSION")
    dep.__qualname__ = f"require_reader_or_approver.<locals>.dep[{entity_type}]"
    return dep
