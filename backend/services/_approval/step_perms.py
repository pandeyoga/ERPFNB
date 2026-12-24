"""SEC-4: tahap persetujuan harus memakai izin MENYETUJUI, bukan izin membuat/mengirim dokumen yang sama.

- `step_issues`: tahap di satu matriks yang memakai izin pembuat (ditampilkan di Admin › Approval Matrix, ditolak saat
  menyimpan versi baru — `matrix.validate_workflow`).
- `migrate_stored_steps`: matriks BAWAAN yang sudah tersimpan di `business_rules` diperbarui sekali. Hanya langkah yang
  persis bawaan lama (label + izin) yang diganti; langkah buatan pengguna tidak disentuh, hanya dilaporkan.
"""
from __future__ import annotations

import logging
from typing import Optional

from core.audit import log as audit_log
from core.db import get_db
from core.exceptions import ValidationError

from services._approval.constants import EXECUTIVE, FINANCE_MANAGER, OWNER, PO_MANAGER, _now

logger = logging.getLogger("aurora.approval")

# Izin membuat / mengajukan / mengirim per jenis dokumen: dipegang staf yang menyusunnya, jadi bukan izin menyetujui.
MAKER_PERMS: dict[str, tuple[str, ...]] = {
    "purchase_request": ("procurement.pr.create",),
    "purchase_order": ("procurement.po.create", "procurement.po.send"),
    "stock_adjustment": ("inventory.adjustment.create",),
    "stock_transfer": ("inventory.transfer.create", "inventory.transfer.send"),
    "payment_request": ("finance.payment.create", "finance.payment_request.create", "finance.payment_request.submit"),
    "employee_advance": ("hr.advance.create",),
    "budget": ("finance.budget.create",),
    "ar_invoice": ("finance.ar.create",),
}

_DASHBOARD = frozenset({"executive.dashboard.read", "*"})
# (jenis dokumen, label, izin bawaan lama) → izin baru
_OLD_DEFAULTS: dict[tuple[str, str, frozenset], list[str]] = {
    ("purchase_order", "Procurement Manager", frozenset({"procurement.po.send", "procurement.po.create"})): PO_MANAGER,
    ("purchase_order", "Procurement Manager", frozenset({"procurement.po.send"})): PO_MANAGER,
    **{(et, "Executive / GM", _DASHBOARD): EXECUTIVE
       for et in ("purchase_request", "purchase_order", "payment_request", "ar_invoice")},
    ("budget", "Executive / GM", _DASHBOARD): ["executive.budget.approve", *EXECUTIVE],
    ("payment_request", "Owner", frozenset({"*"})): OWNER,
    ("budget", "Finance Manager", frozenset({"finance.budget.update"})): FINANCE_MANAGER,
    ("ar_invoice", "Finance Manager", frozenset({"finance.ar.send"})): FINANCE_MANAGER,
}


def _is_perm_step(step: dict) -> bool:
    return (step.get("match_mode") or "permission") == "permission"


def step_issues(entity_type: str, tiers: Optional[list[dict]]) -> list[str]:
    """Kalimat siap tampil per tahap yang bisa disetujui pembuat/pengirim dokumen."""
    makers = set(MAKER_PERMS.get(entity_type, ()))
    out = []
    for t_idx, tier in enumerate(tiers or []):
        for s_idx, step in enumerate(tier.get("steps") or []):
            bad = [p for p in step.get("any_of_perms") or [] if p in makers] if _is_perm_step(step) else []
            if bad:
                out.append(f"{tier.get('label') or f'Tier {t_idx + 1}'} › {step.get('label') or f'tahap {s_idx + 1}'}: "
                           f"{', '.join(bad)} adalah izin membuat/mengirim dokumen, bukan menyetujui — stafnya bisa "
                           "menyetujui sendiri. Pilih izin yang berakhiran approve, atau tunjuk peran/pengguna.")
    return out


def reject_maker_steps(entity_type: str, tiers: Optional[list[dict]]) -> None:
    """Tolak penyimpanan matriks yang membiarkan pembuat/pengirim menyetujui (semua jalur tulis matriks)."""
    issues = step_issues(entity_type, tiers)
    if issues:
        raise ValidationError(issues[0], field="any_of_perms")


async def migrate_stored_steps() -> int:
    """→ jumlah matriks yang diperbarui (termasuk versi lama: bisa diaktifkan lagi). Idempoten."""
    db = get_db()
    changed = 0
    async for rule in db.business_rules.find({"rule_type": "approval_workflow", "deleted_at": None}):
        data = rule.get("rule_data") or {}
        et, tiers, touched = data.get("entity_type"), data.get("tiers") or [], []
        for tier in tiers:
            for step in tier.get("steps") or []:
                new = _OLD_DEFAULTS.get((et, step.get("label"), frozenset(step.get("any_of_perms") or []))) \
                    if _is_perm_step(step) else None
                if new:
                    touched.append(f"{tier.get('label')} › {step['label']}: {', '.join(step['any_of_perms'])} → {', '.join(new)}")
                    step["any_of_perms"] = list(new)
        if touched:
            await db.business_rules.update_one({"id": rule["id"]}, {"$set": {"rule_data.tiers": tiers, "updated_at": _now()}})
            await audit_log(user_id="system", entity_type="approval_workflow", entity_id=rule["id"], action="update",
                            after={"steps": touched}, reason="SEC-4: tahap persetujuan memakai izin menyetujui")
            changed += 1
        for issue in step_issues(et, tiers) if rule.get("active") else []:      # buatan pengguna: tidak diubah diam-diam, ditandai di layar matriks
            logger.warning("approval_matrix_maker_perm", extra={"entity": et, "issue": issue})
    return changed
