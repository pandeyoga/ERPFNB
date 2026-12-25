"""RBAC sync — izin default untuk peran bawaan, diterapkan SEKALI per (peran, izin).

Dulu `$addToSet` dijalankan di setiap startup: begitu peran bisa dikonfigurasi, izin yang sengaja dicabut admin
muncul lagi setelah restart. Sekarang setiap izin yang pernah diberikan tercatat di `roles.default_permissions` (peran
buatan admin: ledger `system_settings.rbac_grants_applied`); startup berikutnya hanya memberi yang BARU.
"""
import logging
import uuid

from pymongo.errors import DuplicateKeyError

from core.clock import now_iso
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
                   "hr.recruitment.read", "hr.recruitment.manage",   # SEC-13: data pelamar kerja
                   "admin.pii.read"],   # P1-11 / KP-05: kontak & identitas karyawan tanpa samaran
    "HR_OFFICER": ["hr.read", "hr.payroll.read", "hr.payroll.manage", "hr.employee.read", "ai.agent.use",
                   "hr.recruitment.read", "hr.recruitment.manage"],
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

# SEC-12 (keputusan pemilik 2026-12-23): konten website (CMS) bawaan hanya untuk pemilik; editor CMS → layar Peran.
GRANTS.setdefault("OWNER", []).extend(["admin.cms.read", "admin.cms.write"])
# IA-11 (keputusan pemilik 2026-12-23): LB Fund kini di menu Keuangan. Hanya Finance Manager: izin `hr.*` ikut membuka
# portal SDM & ringkasannya, yang sudah boleh dilihatnya (`finance.report.profit_loss`) tetapi belum untuk Finance Staff.
GRANTS.setdefault("FINANCE_MANAGER", []).append("hr.lb_fund.read")
# Penyetuju kas kecil toko (setujui/tolak menahan tutup harian) harus bisa membuka daftar yang diputuskannya.
GRANTS.setdefault("FINANCE_MANAGER", []).append("outlet.petty_cash.read")

# SEC-4: tahap "Executive / GM" & "Owner" di matriks persetujuan memakai izin menyetujui sendiri (dulu izin melihat dashboard
# dan `*`, sehingga pemilik tidak bisa mengambil tahap Owner-nya).
for _role, _perms in {"EXECUTIVE": ["executive.document.approve"], "GM": ["executive.document.approve"],
                      "OWNER": ["executive.document.approve", "executive.document.approve_owner"]}.items():
    GRANTS.setdefault(_role, []).extend(_perms)

# M-005/M-006 (keputusan pemilik 2026-12-25): Cash Position = saldo pembukuan & peringatan uang tertahan. Di instalasi
# produksi izin ini dulu hanya ada di seed demo, jadi tim keuangan tidak bisa membuka layarnya.
for _role, _perms in {"FINANCE_MANAGER": ["finance.cash.read", "finance.cash.update"],
                      "FINANCE_STAFF": ["finance.cash.read", "finance.cash.update"],
                      "EXECUTIVE": ["finance.cash.read"], "GM": ["finance.cash.read"]}.items():
    GRANTS.setdefault(_role, []).extend(p for p in _perms if p not in GRANTS.get(_role, []))
# Keputusan pemilik 2026-12-25 (M-357, M-365, SC): HR menghitung/menyetujui, uangnya disetujui & dikeluarkan keuangan.
for _role, _perms in {"FINANCE_MANAGER": ["finance.advance.disburse", "finance.staff_pay.approve"],
                      "FINANCE_STAFF": ["finance.advance.disburse"]}.items():
    GRANTS.setdefault(_role, []).extend(_perms)
# M-160 (keputusan pemilik 2026-12-25): barang datang dicatat penerimanya di lokasi — gudang & manajer toko, untuk PO
# toko/gudang dalam lingkupnya sendiri. Selisih harga tetap disetujui keuangan (`procurement.gr.match_approve`).
GRANTS.setdefault("INVENTORY_STAFF", []).extend(["procurement.gr.receive"])
GRANTS.setdefault("INVENTORY_MANAGER", []).extend(["procurement.gr.receive"])
GRANTS.setdefault("OUTLET_MANAGER", []).extend(["procurement.gr.receive"])
# M-473 (keputusan pemilik 2026-12-25): staf keuangan membuat & mengubah draf invoice pelanggan; yang mengirim tetap
# manajer keuangan (`finance.ar.send`), dan selalu orang lain dari pembuatnya.
GRANTS.setdefault("FINANCE_STAFF", []).extend(["finance.ar.create", "finance.ar.update"])
# M-196, M-197 (keputusan pemilik 2026-12-25): manajer toko mengirim & menerima barang antar toko (dulu hanya tim gudang);
# barang kurang di atas batas disetujui manajer gudang.
GRANTS.setdefault("OUTLET_MANAGER", []).extend(
    ["inventory.transfer.create", "inventory.transfer.send", "inventory.transfer.receive"])
GRANTS.setdefault("INVENTORY_MANAGER", []).extend(["inventory.transfer.approve_loss"])
# M-194 (keputusan pemilik 2026-12-25): semua staf toko mencatat bahan terbuang; manajer toko (atau gudang) mengesahkan.
for _role in ("OUTLET_MANAGER", "OUTLET_STAFF", "KITCHEN_STAFF", "BAR_STAFF", "FLOOR_STAFF"):
    GRANTS.setdefault(_role, []).extend(["outlet.waste.create"])
for _role in ("OUTLET_MANAGER", "INVENTORY_MANAGER"):
    GRANTS.setdefault(_role, []).extend(["outlet.waste.approve"])
# M-462 (keputusan pemilik 2026-12-25): membuka kembali penjualan yang sudah disahkan, selama bulannya belum ditutup
GRANTS.setdefault("FINANCE_MANAGER", []).extend(["finance.sales.reopen"])
# M-309 (keputusan pemilik 2026-12-25): pesan tamu dari situs → manajer toko yang dipilih tamu; pesan umum → pimpinan.
for _role in ("OUTLET_MANAGER", "GM", "OWNER"):
    GRANTS.setdefault(_role, []).extend(["crm.site_message.manage"])

# Keputusan pemilik 2026-12-25: pemilik mengganti angka di Control limits dan memutus kasbon manajer HR. Izinnya sengaja
# sempit: `admin.business_rules.manage` membuka semua aturan bisnis, `hr.advance.approve` membuka payroll.
GRANTS.setdefault("OWNER", []).extend(["admin.control_limits.manage", "executive.advance.approve"])

# Peran pemilik — dipakai seed produksi & demo. Dulu hanya dibuat seed demo, sehingga di produksi semua izin khusus OWNER
# di atas (pengecualian SoD, hapus data subjek, admin AI, …) tidak pernah berlaku untuk siapa pun.
OWNER_ROLE: dict = {
    "code": "OWNER",
    "name": "Owner / Founder",
    "description": "Read-only finance + executive + cash position. Approve PR/PO/PAY. Mobile-friendly.",
    "permissions": [
        # Executive & dashboards
        "executive.dashboard.read", "executive.drilldown.read", "executive.export",
        # Cash position (Phase 11B)
        "finance.cash.read",
        # Finance reads
        "finance.report.profit_loss", "finance.report.balance_sheet",
        "finance.report.cashflow", "finance.ap.read",
        "finance.journal_entry.read",
        # AI
        "ai.chat.use", "ai.exec_qa.use", "ai.forecast.read", "ai.anomaly.read",
        "search.global.use",
        # Approvals
        "procurement.pr.read", "procurement.pr.approve", "procurement.po.approve",
        "finance.payment.approve",
        # Anomaly feed
        "anomaly.feed.read",
        # Owner-specific
        "owner.digest.manage", "owner.cockpit.access",
        # Phase 11C++: Owner can manage system settings (Telegram token, etc.)
        "system.settings.read", "system.settings.manage",
    ],
    "is_system": True,
}

_LEDGER_KEY = "rbac_grants_applied"


async def ensure_owner_role() -> bool:
    """Instalasi yang dibuat sebelum peran OWNER masuk seed produksi → buat perannya (belum dipegang siapa pun sampai admin
    memberikannya). DB kosong dilewati (seed yang membuat); peran OWNER yang pernah ada/dihapus admin tidak disentuh."""
    db = get_db()
    if not await db.roles.find_one({"code": "SUPER_ADMIN", "deleted_at": None}, {"_id": 1}):
        return False
    if await db.roles.find_one({"code": "OWNER"}, {"_id": 1}):
        return False
    now = now_iso()
    try:
        await db.roles.insert_one({"id": str(uuid.uuid4()), **OWNER_ROLE, "permissions": list(OWNER_ROLE["permissions"]),
                                   "created_at": now, "updated_at": now, "deleted_at": None})
    except DuplicateKeyError:      # worker lain mendahului
        return False
    return True


async def ensure_rbac_grants() -> int:
    """Terapkan `GRANTS` yang belum pernah diterapkan ke peran yang ADA. Izin yang dicabut admin tidak dikembalikan.

    "Sudah diterapkan" dibaca dari `default_permissions` peran bawaan (setiap grant yang diterapkan tercatat di sana dan
    tidak diubah suntingan admin). Ledger `rbac_grants_applied` hanya untuk peran tanpa bawaan (peran buatan admin yang
    kodenya sama). Dulu ledger saja, dan ditandai "diterapkan" walau perannya belum ada: `install.sh` menyalakan backend di
    DB kosong SEBELUM seed membuat peran → semua peran selain Super Admin kehilangan izin bawaannya, selamanya
    (mis. FINANCE_MANAGER 30 izin). Aturan ini sekaligus memulihkan instalasi yang terlanjur begitu."""
    db = get_db()
    ledger = await db.system_settings.find_one({"key": _LEDGER_KEY})
    applied = set((ledger or {}).get("value") or [])
    changed = 0
    newly = []
    for code, perms in GRANTS.items():
        async for role in db.roles.find({"code": code, "deleted_at": None},
                                        {"_id": 0, "id": 1, "is_system": 1, "default_permissions": 1}):
            defaults = role.get("default_permissions")
            if defaults is None and not role.get("is_system"):
                pending = [p for p in perms if f"{code}:{p}" not in applied]
            else:       # peran bawaan tanpa snapshot = baru dibuat seed sejak boot terakhir → belum pernah menerima grant
                pending = [p for p in perms if p not in (defaults or [])]
            if not pending:
                continue
            add: dict = {"permissions": {"$each": pending}}
            if defaults is not None:       # dipakai "Kembalikan ke bawaan"; yang belum punya → ensure_role_defaults
                add["default_permissions"] = {"$each": pending}
            res = await db.roles.update_one({"id": role["id"]}, {"$addToSet": add})
            changed += res.modified_count
            newly += [f"{code}:{p}" for p in pending]
    if set(newly) - applied:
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
