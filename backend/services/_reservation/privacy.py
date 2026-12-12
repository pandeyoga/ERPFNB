"""Hapus data subjek pada reservasi (UU 27/2022 PDP; KP-23 / KP-R5-F) — dipanggil `services/consent_service.py`.

Reservasi tanpa uang (DP tidak pernah diterima): nama, telepon & email tamu dianonimkan. Reservasi yang membawa uang
(DP diterima/dipakai/dikembalikan/hangus — ada jurnal `dp_journal_entry_id`) adalah bagian catatan penjualan & kas yang
wajib disimpan (UU 28/2007 KUP Pasal 28 ayat (11); legal hold `reservations`): hanya NAMA tamu yang dipertahankan sebagai
salinan identitas minimum untuk dokumen uang, telepon & email tetap dihapus. Nominal, status, dan jurnal tidak disentuh.
Tautan `member_id` ke pelanggan dilepas (KP-R5-F). Batas "identitas minimum" = PERLU VERIFIKASI KONSULTAN (UU PDP).
"""
from __future__ import annotations

from typing import Optional

from core.db import get_db
from services._reservation._common import _normalize_phone, _now, _phone_variants

ERASED_NAME = "Data dihapus"
_NO_MONEY_DP = (None, "", "none", "pending")


def _has_money(doc: dict) -> bool:
    return bool(doc.get("dp_journal_entry_id")) or doc.get("deposit_status") not in _NO_MONEY_DP


async def anonymize_member_reservations(*, member_id: Optional[str], phone: Optional[str], erased_by: str) -> dict:
    """Anonimkan PII tamu pada reservasi milik pelanggan (berdasar `member_id` ATAU nomor telepon yang sama)."""
    ors: list[dict] = []
    if member_id:
        ors.append({"member_id": member_id})
    if phone:
        variants = set(_phone_variants(_normalize_phone(phone)))
        digits = "".join(ch for ch in phone if ch.isdigit())
        if digits.startswith("62"):
            variants |= {"+" + digits, digits, "0" + digits[2:]}
        ors.append({"customer_phone": {"$in": sorted(variants)}})
    if not ors:
        return {"anonymized": 0, "identity_kept_for_money": 0, "reservation_ids": []}
    db = get_db()
    now = _now()
    ids, kept = [], 0
    async for doc in db.reservations.find({"$or": ors}, {"_id": 0, "id": 1, "deposit_status": 1,
                                                          "dp_journal_entry_id": 1}):
        money = _has_money(doc)
        fields = {"customer_phone": None, "customer_email": None, "member_id": None, "pii_erased_at": now,
                  "pii_erased_by": erased_by, "updated_at": now}
        if not money:
            fields["customer_name"] = ERASED_NAME
        else:
            kept += 1
        await db.reservations.update_one({"id": doc["id"]}, {"$set": fields})
        ids.append(doc["id"])
    return {"anonymized": len(ids), "identity_kept_for_money": kept, "reservation_ids": ids}
