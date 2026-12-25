"""Katalog izin TERKELOMPOK untuk layar Peran & Hak Akses: portal → modul → izin.

Sumber kode izin tetap `core/perms_catalog.py` (satu daftar datar; dipakai juga approval matrix). File ini hanya
MENURUNKAN struktur yang dibaca manusia: portal & modul dari prefix kode, jenis aksi dari segmen terakhir
(untuk tingkat cepat "Lihat saja" / "Penuh"), label bahasa Indonesia, penanda izin sensitif, dan dependensi
("ubah/approve butuh lihat"). Pola mengikuti DAHOST `data/permission_catalog.py`.

Menambah izin baru: tulis di perms_catalog.py; bila prefix/modulnya baru, beri label di PORTALS / MODULES di sini.
"""
from __future__ import annotations

from core.perms_catalog import PERMISSIONS_CATALOG

# prefix kode → (id portal, label portal). Urutan = urutan tampil.
PORTALS: list[tuple[str, str, tuple[str, ...]]] = [
    ("outlet", "Outlet", ("outlet", "outlet_budget", "reservations", "loyalty", "vouchers", "crm", "menu")),
    ("procurement", "Procurement", ("procurement",)),
    ("inventory", "Inventory", ("inventory",)),
    ("finance", "Finance", ("finance", "tax")),
    ("hr", "HR", ("hr",)),
    ("executive", "Executive & Owner", ("executive", "owner", "anomaly")),
    ("admin", "Admin", ("admin", "report_schedules")),
    ("system", "Sistem", ("system",)),
    ("tools", "AI & Alat", ("ai", "search", "import")),
]
_PREFIX_PORTAL = {p: (pid, label) for pid, label, prefixes in PORTALS for p in prefixes}

MODULES: dict[str, str] = {
    "outlet": "Akses portal Outlet", "outlet.daily_sales": "Daily Sales", "outlet.petty_cash": "Petty Cash",
    "outlet.urgent_purchase": "Urgent Purchase", "outlet.kdo": "KDO (order dapur)", "outlet.bdo": "BDO (order bar)",
    "outlet.fdo": "FDO", "outlet.daily_close": "Daily Close", "outlet.opname": "Stock Opname toko",
    "outlet.waste": "Bahan terbuang",
    "outlet_budget": "Budget outlet", "reservations": "Reservasi", "loyalty": "Loyalty (kasir)", "vouchers": "Voucher",
    "crm": "CRM", "crm.customer": "CRM — customer", "crm.consent": "CRM — persetujuan (UU PDP)",
    "crm.site_message": "CRM — pesan dari situs", "crm.data_subject": "CRM — hak subjek data (UU PDP)", "loyalty.transaction": "Loyalty — transaksi poin",
    "loyalty.redemption": "Loyalty — penukaran poin",
    "procurement": "Akses portal Procurement", "procurement.pr": "Purchase Request (PR)",
    "procurement.po": "Purchase Order (PO)", "procurement.gr": "Goods Receipt (GR)", "procurement.vendor": "Vendor",
    "procurement.rfq": "RFQ", "procurement.market_list": "Harga acuan (Market List)", "procurement.sourcing": "Sourcing",
    "procurement.price_list": "Penawaran supplier",
    "inventory": "Akses portal Inventory", "inventory.item": "Item", "inventory.balance": "Stock Balance",
    "inventory.movement": "Stock Movement", "inventory.transfer": "Stock Transfer",
    "inventory.adjustment": "Stock Adjustment", "inventory.opname": "Stock Opname",
    "inventory.valuation": "Stock Valuation",
    "finance.sales": "Validasi Daily Sales", "finance.ap": "Hutang (AP)", "finance.payment": "Payment",
    "finance.journal_entry": "Journal", "finance.tax": "Pajak", "finance.period": "Period closing",
    "finance.report": "Laporan keuangan", "finance.bank_reconciliation": "Bank reconciliation",
    "finance.cash": "Kas & Bank", "finance.asset": "Fixed Asset", "finance.budget": "Budget",
    "finance.advance": "Kasbon karyawan", "finance.staff_pay": "Service charge & insentif",
    "finance.ar": "Piutang (AR)", "finance.payment_request": "Payment Request", "tax.efaktur": "e-Faktur",
    "tax.ebupot": "e-Bupot",
    "hr": "Akses HR (umum)", "hr.advance": "Kasbon (Advance)", "hr.service_charge": "Service Charge",
    "hr.incentive": "Insentif", "hr.voucher": "Voucher karyawan", "hr.foc": "FOC", "hr.travel_incentive": "Travel incentive",
    "hr.lb_fund": "LB Fund", "hr.recruitment": "Rekrutmen (lowongan & lamaran)", "hr.leave": "Cuti", "hr.employee": "Karyawan", "hr.payroll": "Payroll",
    "executive": "Akses portal Executive", "executive.dashboard": "Dashboard", "executive.drilldown": "Drilldown",
    "executive.dashboard_view": "Tampilan dashboard", "executive.budget": "Approval budget", "executive.document": "Persetujuan tahap pimpinan", "executive.advance": "Kasbon manajer HR", "owner.cockpit": "Owner cockpit",
    "owner.digest": "Daily digest", "anomaly.feed": "Anomaly feed", "anomaly": "Triage anomali", "anomaly.scan": "Scan anomali",
    "admin.loyalty": "Loyalty (admin)", "admin.master_data": "Master data", "admin.user": "User",
    "admin.role": "Peran & hak akses", "admin.business_rules": "Business rules", "admin.control_limits": "Control limits", "admin.workflow": "Workflow",
    "admin.number_series": "Penomoran dokumen", "admin.audit_log": "Audit log", "admin.system_settings": "System settings",
    "admin.pii": "Data pribadi (PII)",
    "admin.approval": "Approval matrix", "admin.settings": "Pengaturan admin", "admin.cms": "CMS website",
    "report_schedules": "Laporan terjadwal",
    "system.metrics": "Metrics", "system.logs": "Logs", "system.scheduler": "Scheduler", "system.archival": "Archival",
    "system.settings": "Pengaturan sistem",
    "ai.chat": "AI chat", "ai.autocomplete": "AI autocomplete", "ai.ocr": "AI OCR (scan struk)", "ai.categorize": "AI kategori",
    "ai.forecast": "Forecast", "ai.anomaly": "AI anomali", "ai.exec_qa": "Executive Q&A", "ai.vendor_recommend": "Rekomendasi vendor", "ai.agent": "Asisten AI", "ai.wa": "WhatsApp bot", "import.smart": "Impor Cerdas", "menu.item": "Master menu",
    "search.global": "Pencarian global",
}

# segmen terakhir → jenis aksi (untuk tingkat cepat & urutan tampil)
_ACTION = {
    "read": "view", "view": "view", "access": "view", "monitor": "view",
    "create": "create", "submit": "create", "request_increase": "create", "replenish_request": "create", "issue": "create",
    "request_fix": "create", "use": "use",
    "update": "edit", "write": "edit", "set": "edit", "adjust_points": "edit", "manage_customers": "edit",
    "manage_rewards": "edit", "save": "edit", "edit_identity": "edit",
    "delete": "delete", "disable": "delete", "cancel": "delete", "dispose": "delete",
    "approve": "approve", "reject": "approve", "validate": "approve", "approve_increase": "approve", "approve_owner": "approve", "post": "approve",
    "lock": "approve", "unlock": "approve", "close_step": "approve", "write_to_locked": "approve", "mark_paid": "approve",
    "export": "export",
    "manage": "manage", "manager": "manage", "settings": "manage",
}
# kata kerja "jalankan" (aksi run) — dipakai juga untuk mengenali izin 2 segmen "<modul>.<aksi>"
_RUN_VERBS = {"redeem", "reports", "execute", "calculate", "trigger", "scan", "send", "receive", "start", "consolidate",
              "reverse", "impersonate", "reset_password", "mfa_reset", "bulk_import", "triage", "depreciate", "revalue"}
ACTION_ORDER = ["view", "use", "create", "edit", "delete", "approve", "export", "manage", "run"]
ACTION_LABELS = {"view": "Lihat", "use": "Pakai", "create": "Buat", "edit": "Ubah", "delete": "Hapus",
                 "approve": "Approve", "export": "Ekspor", "manage": "Kelola", "run": "Jalankan"}

# Izin berdampak besar: UI memberi tanda & konfirmasi.
SENSITIVE = {
    "ai.agent.admin",
    "*", "admin.role.manage", "admin.user.create", "admin.user.update", "admin.user.disable",
    "admin.user.reset_password", "admin.user.mfa_reset", "admin.user.impersonate", "admin.system_settings.manage",
    "system.settings.manage",
    "system.scheduler.manage", "system.archival.manage", "finance.period.unlock", "finance.period.write_to_locked",
    "finance.journal_entry.reverse", "finance.payment.mark_paid", "finance.payment_request.mark_paid",
    "admin.master_data.bulk_import", "finance.asset.delete", "admin.approval.write", "admin.workflow.manage", "admin.control_limits.manage",
    "admin.audit_log.read_raw", "admin.pii.read", "finance.journal_entry.control_account", "finance.sod.override", "finance.sales.reopen",
    "admin.loyalty.edit_identity",
}

_VERBS = [  # label Inggris lama → kata kerja Indonesia (kata pertama)
    ("Read", "Lihat"), ("View", "Lihat"), ("Create", "Buat"), ("Update", "Ubah"), ("Edit", "Ubah"), ("Delete", "Hapus"),
    ("Approve", "Setujui"), ("Reject", "Tolak"), ("Manage", "Kelola"), ("Export", "Ekspor"), ("Send", "Kirim"),
    ("Cancel", "Batalkan"), ("Post", "Posting"), ("Submit", "Ajukan"), ("Validate", "Validasi"), ("Consolidate", "Konsolidasi"),
    ("Lock", "Kunci"), ("Unlock", "Buka kunci"), ("Receive", "Terima"), ("Calculate", "Hitung"), ("Issue", "Terbitkan"),
    ("Redeem", "Tukar"), ("Use", "Pakai"), ("Configure", "Atur"), ("Accept", "Terima"), ("Disable", "Nonaktifkan"),
    ("Reset", "Reset"), ("Write", "Ubah"), ("Request", "Ajukan"), ("Trigger", "Jalankan"), ("Start", "Mulai"),
]


def _split(code: str) -> tuple[str, str, str]:
    """(prefix, module_key, last segment)."""
    parts = code.split(".")
    if len(parts) == 1:
        return parts[0], parts[0], ""
    if len(parts) == 2:
        # "procurement.view" / "outlet_budget.read" / "hr.read" → modul = prefix (aksi di segmen kedua);
        # "finance.bank_reconciliation" / "reservations.reports" → izin = modulnya sendiri (aksi: kelola)
        if parts[1] in _ACTION or parts[1] in _RUN_VERBS:
            return parts[0], parts[0], parts[1]
        return parts[0], code, "manage"
    return parts[0], f"{parts[0]}.{parts[1]}", parts[-1]


def _action(last: str) -> str:
    return _ACTION.get(last, "run")


# Label yang ditulis ulang (label Inggris lama terlalu singkat / ambigu)
LABEL_OVERRIDES = {
    "finance.staff_pay.approve": "Setujui & bukukan service charge dan insentif hitungan HR",
    "admin.user.mfa_reset": "Reset 2FA user lain (HP hilang) — semua sesinya berakhir, tercatat di audit log",
    "finance.sales.reopen": "Buka kembali penjualan yang sudah disahkan (jurnalnya dibalik, sebelum tutup buku)",
    "finance.journal_entry.control_account": "Jurnal manual ke akun kontrol (piutang, hutang, persediaan) — koreksi khusus",
    "finance.sod.override": "Setujui/posting dokumen keuangan buatan sendiri (pengecualian SoD, tercatat di audit log)",
    "admin.audit_log.read_raw": "Lihat isi audit log mentah (nilai sebelum/sesudah) — auditor",
    "admin.pii.read": "Lihat data pribadi tanpa samaran (telepon, email, NIK, NPWP, rekening)",
    "admin.loyalty.edit_identity": "Ubah identitas member (nama, nomor HP) & nonaktifkan/aktifkan akunnya",
    "crm.consent.read": "Lihat ledger persetujuan pelanggan/pelamar (UU PDP)",
    "crm.consent.manage": "Catat persetujuan / penarikan persetujuan (UU PDP)",
    "crm.site_message.manage": "Baca & tandai pesan tamu dari formulir kontak situs (termasuk nomor HP & email)",
    "crm.data_subject.erase": "Hapus data pribadi subjek atas permintaan (UU PDP) — tidak dapat dibatalkan",
    "ai.agent.use": "Pakai Asisten AI (chat, analisis, usulan aksi)",
    "ai.agent.automate": "Buat monitor & otomasi AI",
    "ai.agent.admin": "Kelola AI: kebijakan, tombol darurat, biaya, log",
    "import.smart.use": "Impor Cerdas: unggah & impor penjualan / mutasi bank",
    "ai.wa.use": "Pakai Asisten AI lewat WhatsApp (owner & manager)",
    "menu.item.read": "Lihat master menu",
    "menu.item.manage": "Kelola master menu, kategori & alias",
    "finance.report.profit_loss": "Lihat laporan Laba Rugi (P&L)",
    "finance.report.balance_sheet": "Lihat Neraca (Balance Sheet)",
    "finance.report.cashflow": "Lihat laporan Cashflow",
    "finance.bank_reconciliation": "Kelola Bank reconciliation",
    "reservations.reports": "Lihat laporan reservasi",
    "outlet.manager": "Akses fitur manajer toko",
    "procurement.view": "Buka portal Procurement",
    "inventory.view": "Buka portal Inventory",
    "executive.view": "Buka portal Executive",
    "executive.document.approve": "Setujui PR, PO, Payment & budget di tahap Executive / GM",
    "executive.document.approve_owner": "Setujui Payment besar di tahap Owner",
    "executive.advance.approve": "Setujui kasbon milik penyetuju kasbon (manajer HR)",
    "admin.control_limits.manage": "Ubah angka batas di Control limits (tanpa aturan bisnis lain)",
    "hr.read": "Lihat data HR (umum)",
    "hr.write": "Ubah data HR (umum)",
    "hr.recruitment.read": "Lihat lowongan & data pelamar kerja",
    "hr.recruitment.manage": "Kelola lowongan & proses lamaran (ubah status, catatan)",
    "procurement.vendor.scorecard": "Lihat vendor scorecard",
    "outlet.daily_close.execute": "Jalankan Daily Close",
    "outlet.opname.execute": "Jalankan stock opname toko",
    "outlet.waste.create": "Catat bahan terbuang di toko",
    "outlet.waste.approve": "Sahkan bahan terbuang (stok berkurang setelah disahkan)",
    "inventory.transfer.approve_loss": "Setujui barang kurang pada kiriman antar toko (di atas batas)",
    "owner.cockpit.access": "Buka Owner cockpit",
    "procurement.rfq.read": "Lihat RFQ",
    "procurement.rfq.create": "Buat & ubah RFQ, catat penawaran",
    "procurement.rfq.approve": "Terima penawaran RFQ",
    "procurement.pr.consolidate": "Konsolidasi PR",
    "procurement.market_list.manage": "Tetapkan harga acuan & review item baru",
    "procurement.sourcing.read": "Lihat analisis sourcing, harga acuan & penawaran",
    "procurement.price_list.manage": "Kelola penawaran supplier (termasuk impor)",
    "procurement.sourcing.settings": "Atur periode harga acuan & ambang peringatan",
    "outlet_budget.monitor": "Pantau budget semua outlet",
    "finance.payment_request.submit": "Ajukan payment request untuk approval",
    "procurement.gr.receive": "Terima barang datang dari PO di lokasinya sendiri",
    "procurement.gr.reverse": "Batalkan GR terposting (stok, hutang & jurnal dibalik)",
    "procurement.gr.match_approve": "Setujui selisih harga invoice vs PO (three-way match)",
}


def _label_id(label: str) -> str:
    for en, idn in _VERBS:
        if label.startswith(en + " ") or label == en:
            return idn + label[len(en):]
    return label


def _humanize(key: str) -> str:
    return key.split(".")[-1].replace("_", " ").capitalize()


def describe(entry: dict) -> dict:
    code = entry["code"]
    prefix, module_key, last = _split(code)
    action = _action(last) if code != "*" else "manage"
    return {
        "code": code,
        "label": LABEL_OVERRIDES.get(code) or _label_id(entry.get("label") or code),
        "label_en": entry.get("label"),
        "action": action,
        "action_label": ACTION_LABELS[action],
        "sensitive": code in SENSITIVE,
        "module": module_key,
        "portal": _PREFIX_PORTAL.get(prefix, ("other", "Lainnya"))[0],
    }


def grouped() -> dict:
    """{ super: {...}, portals: [{id, label, modules: [{id, label, permissions: [...]}]}] }."""
    seen: set[str] = set()
    portals: dict[str, dict] = {pid: {"id": pid, "label": label, "modules": {}} for pid, label, _ in PORTALS}
    portals["other"] = {"id": "other", "label": "Lainnya", "modules": {}}
    super_entry = None
    for e in PERMISSIONS_CATALOG:
        if e["code"] in seen:
            continue
        seen.add(e["code"])
        d = describe(e)
        if d["code"] == "*":
            super_entry = {**d, "label": "Akses penuh ke semua fitur (Super Admin)"}
            continue
        mods = portals[d["portal"]]["modules"]
        mod = mods.setdefault(d["module"], {"id": d["module"], "label": MODULES.get(d["module"]) or _humanize(d["module"]),
                                            "permissions": []})
        mod["permissions"].append(d)
    out = []
    for p in portals.values():
        if not p["modules"]:
            continue
        mods = list(p["modules"].values())
        for m in mods:
            m["permissions"].sort(key=lambda x: (ACTION_ORDER.index(x["action"]), x["code"]))
            views = [x["code"] for x in m["permissions"] if x["action"] == "view"]
            # Ubah/approve/dll. di modul yang punya izin "lihat" butuh izin lihat itu (UI menambahkannya otomatis)
            for x in m["permissions"]:
                x["requires"] = views[:1] if (views and x["action"] != "view") else []
        out.append({"id": p["id"], "label": p["label"], "modules": mods,
                    "count": sum(len(m["permissions"]) for m in mods)})
    return {"super": super_entry, "portals": out, "actions": [{"id": a, "label": ACTION_LABELS[a]} for a in ACTION_ORDER]}


def names(codes) -> str:
    """Nama izin untuk kalimat di layar ("Setujui opname atau Setujui payment"), bukan kode mentahnya."""
    by_code = {e["code"]: e for e in PERMISSIONS_CATALOG}
    return " atau ".join(dict.fromkeys(describe(by_code.get(c) or {"code": c})["label"].split(" (")[0] for c in codes))


def known_codes() -> set[str]:
    return {e["code"] for e in PERMISSIONS_CATALOG}
