"""RBAC sync — izin default untuk peran bawaan, diterapkan SEKALI per (peran, izin).

Dulu `$addToSet` dijalankan di setiap startup: begitu peran bisa dikonfigurasi, izin yang sengaja dicabut admin
muncul lagi setelah restart. Sekarang setiap pasangan yang sudah pernah diberikan dicatat di
`system_settings.rbac_grants_applied`; startup berikutnya hanya memberi pasangan BARU (mis. izin fitur baru).
"""
import logging

from core.db import get_db

logger = logging.getLogger("aurora.rbac")

GRANTS: dict[str, list[str]] = {
    "EXECUTIVE": ["admin.audit_log.read", "tax.efaktur.read", "tax.ebupot.read", "executive.view",
                  "anomaly.scan.trigger", "procurement.sourcing.read", "ai.agent.use", "ai.agent.automate", "ai.knowledge.manage", "import.smart.use", "menu.item.read", "ai.wa.use"],
    "OWNER": ["admin.audit_log.read", "admin.audit_log.read_raw", "admin.pii.read", "tax.efaktur.read", "tax.ebupot.read", "executive.view", "crm.view",
              "procurement.sourcing.read", "ai.agent.use", "ai.agent.automate", "ai.knowledge.manage", "ai.agent.admin", "import.smart.use", "menu.item.read", "menu.item.manage", "ai.wa.use",
              "finance.cash_bank.read", "finance.voucher.approve", "finance.voucher.approve_high",
              "finance.refund.read"],
    "GM": ["executive.view", "reservations.reports", "procurement.sourcing.read", "ai.agent.use",
           "ai.agent.automate", "ai.knowledge.manage", "import.smart.use", "menu.item.read", "menu.item.manage", "ai.wa.use"],
    "FINANCE_MANAGER": ["finance.asset.dispose", "finance.asset.revalue", "finance.asset.delete",
                        "tax.efaktur.read", "tax.efaktur.export", "tax.ebupot.read", "tax.ebupot.export",
                        "report_schedules.manage", "admin.audit_log.read", "outlet.daily_sales.validate",
                        "procurement.sourcing.read", "ai.agent.use", "ai.agent.automate", "import.smart.use", "menu.item.read", "ai.wa.use",
                        "hr.reimburse.approve", "finance.cash_bank.read", "finance.cash_bank.manage",
                        "finance.voucher.create", "finance.voucher.approve", "finance.voucher.approve_high",
                        "finance.coa.manage", "finance.refund.read", "finance.refund.create",
                        "procurement.gr.reverse", "procurement.gr.match_approve"],
    "FINANCE_STAFF": ["tax.efaktur.read", "tax.ebupot.read", "ai.agent.use", "import.smart.use", "menu.item.read",
                      "finance.cash_bank.read", "finance.voucher.create", "finance.voucher.approve",
                      "finance.refund.read", "finance.refund.create"],
    "HR_MANAGER": ["hr.read", "hr.write", "hr.payroll.read", "hr.payroll.manage", "hr.payroll.approve",
                   "hr.employee.read", "ai.agent.use", "ai.agent.automate", "ai.wa.use",
                   "hr.reimburse.approve", "hr.overtime.approve",
                   "admin.pii.read"],   # P1-11 / KP-05: kontak & identitas karyawan tanpa samaran
    "HR_OFFICER": ["hr.read", "hr.payroll.read", "hr.payroll.manage", "hr.employee.read", "ai.agent.use"],
    "INVENTORY_MANAGER": ["inventory.item.read", "inventory.item.update", "procurement.sourcing.read",
                          "ai.agent.use", "ai.agent.automate", "menu.item.read", "ai.wa.use"],
    "INVENTORY_STAFF": ["inventory.item.read", "ai.agent.use"],
    "PROCUREMENT_MANAGER": ["inventory.item.read", "procurement.sourcing.read", "procurement.price_list.manage",
                            "procurement.sourcing.settings", "ai.agent.use", "ai.agent.automate", "ai.wa.use",
                            "procurement.gr.reverse"],
    "PROCUREMENT_STAFF": ["inventory.item.read", "procurement.sourcing.read", "procurement.price_list.manage",
                          "ai.agent.use"],
    "OUTLET_MANAGER": ["inventory.item.read", "reservations.reports", "procurement.sourcing.read",
                       "ai.agent.use", "ai.agent.automate", "import.smart.use", "menu.item.read", "menu.item.manage", "ai.wa.use",
                       "hr.overtime.approve"],
}

# KP-23 (UU 27/2022 PDP): ledger persetujuan — pemilik memegang hapus data subjek (tak dapat dibatalkan); GM & manajer
# toko mencatat persetujuan/penarikan atas permintaan pelanggan; pimpinan membaca.
for _role, _perms in {"OWNER": ["crm.consent.read", "crm.consent.manage", "crm.data_subject.erase"],
                      "EXECUTIVE": ["crm.consent.read"], "GM": ["crm.consent.read", "crm.consent.manage"],
                      "OUTLET_MANAGER": ["crm.consent.read", "crm.consent.manage"]}.items():
    GRANTS.setdefault(_role, []).extend(p for p in _perms if p not in GRANTS.get(_role, []))

# P1-9 / KP-15 (audit data 2026-12-12): kontrol invarian data keuangan — Finance Lead (peran terdekat: FINANCE_MANAGER)
# menjalankan & menerima alarm; pimpinan membaca hasilnya.
for _role, _perms in {"FINANCE_MANAGER": ["finance.invariants.read", "finance.invariants.run"],
                      "OWNER": ["finance.invariants.read"], "EXECUTIVE": ["finance.invariants.read"]}.items():
    GRANTS.setdefault(_role, []).extend(p for p in _perms if p not in GRANTS.get(_role, []))

# L-42 (audit data 2026-12-12): JE manual ke akun kontrol buku pembantu hanya Finance Lead (koreksi beralasan)
GRANTS.setdefault("FINANCE_MANAGER", []).append("finance.journal_entry.control_account")
# P2-5 / L-42 (audit data 2026-12-12): pengecualian SoD dokumen keuangan hanya untuk pemilik (usaha kecil dengan satu
# orang keuangan) — peran keuangan/manajer TIDAK mendapatkannya bawaan; admin bisa memberikannya lewat layar Peran.
GRANTS.setdefault("OWNER", []).append("finance.sod.override")
# 2FA TOTP: reset 2FA akun lain (HP hilang) hanya Super Admin bawaan (izin '*' sudah mencakup; dicatat eksplisit agar
# tetap ada bila peran itu dipersempit). Admin lain bisa diberi lewat layar Peran; akun sendiri tidak pernah lewat jalur ini.
GRANTS.setdefault("SUPER_ADMIN", []).append("admin.user.mfa_reset")

_LEDGER_KEY = "rbac_grants_applied"


async def ensure_rbac_grants() -> int:
    db = get_db()
    ledger = await db.system_settings.find_one({"key": _LEDGER_KEY})
    applied = set((ledger or {}).get("value") or [])
    changed = 0
    newly = []
    # Run pertama: semua grant diterapkan (aman — sebelum peran bisa diedit, versi lama menambahkannya tiap startup).
    for code, perms in GRANTS.items():
        pending = [p for p in perms if f"{code}:{p}" not in applied]
        if not pending:
            continue
        res = await db.roles.update_one({"code": code, "deleted_at": None},
                                        {"$addToSet": {"permissions": {"$each": pending}}})
        changed += res.modified_count
        # izin bawaan baru juga masuk ke default peran (dipakai "Kembalikan ke bawaan")
        await db.roles.update_one({"code": code, "deleted_at": None, "default_permissions": {"$exists": True}},
                                  {"$addToSet": {"default_permissions": {"$each": pending}}})
        newly += [f"{code}:{p}" for p in pending]
    if newly:
        await db.system_settings.update_one(
            {"key": _LEDGER_KEY}, {"$set": {"key": _LEDGER_KEY, "value": sorted(applied | set(newly))}}, upsert=True)
    return changed


async def ensure_role_defaults() -> int:
    """Peran bawaan tanpa `default_permissions` → snapshot izin saat ini sebagai bawaan (sekali)."""
    db = get_db()
    n = 0
    async for r in db.roles.find({"is_system": True, "deleted_at": None, "default_permissions": {"$exists": False}},
                                 {"id": 1, "permissions": 1}):
        await db.roles.update_one({"id": r["id"]}, {"$set": {"default_permissions": list(r.get("permissions") or [])}})
        n += 1
    return n
