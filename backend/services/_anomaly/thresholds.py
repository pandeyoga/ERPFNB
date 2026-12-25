"""Ambang anomali per lingkup (business rule `anomaly_threshold_policy`): simpan/ubah override.

Dipindah dari `routers/anomalies.py` (P3 / G8). Pembacaan ambang efektif tetap `helpers.resolve_thresholds`
(outlet → brand → group). Validasi isi `rule_data` di `services/_business_rules/validation.py`.
"""
from __future__ import annotations

from typing import Optional

from core.db import get_db

RULE_TYPE = "anomaly_threshold_policy"


async def upsert_threshold_rule(*, scope_type: Optional[str], scope_id: Optional[str], rule_data: dict,
                                name: Optional[str], user: dict) -> dict:
    """Ubah aturan aktif untuk lingkup ini bila ada (tercatat di Riwayat Aturan lewat `update_rule`), bila tidak buat baru."""
    from services import business_rules_service
    existing = await business_rules_service.get_active_rule(
        rule_type=RULE_TYPE, scope_type=scope_type, scope_id=scope_id) or await get_db().business_rules.find_one({
        "rule_type": RULE_TYPE, "scope_type": scope_type, "scope_id": scope_id, "active": True, "deleted_at": None,
    }, {"_id": 0, "id": 1})
    if existing:
        return await business_rules_service.update_rule(existing["id"], {"rule_data": rule_data, "name": name}, user=user)
    return await business_rules_service.create_rule({
        "rule_type": RULE_TYPE, "scope_type": scope_type, "scope_id": scope_id, "rule_data": rule_data, "active": True,
        "name": name or f"Anomaly Threshold ({scope_type}/{scope_id})",
    }, user=user)
