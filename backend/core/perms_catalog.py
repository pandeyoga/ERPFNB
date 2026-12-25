"""Master list of permission codes used by RBAC.
Syncronize with memory/RBAC_MATRIX.md.
"""
PERMISSIONS_CATALOG: list[dict] = [
    # Special
    {"code": "*", "category": "Special", "label": "Super (everything)"},

    # Outlet
    {"code": "outlet.daily_sales.read", "category": "Outlet", "label": "Read daily sales"},
    {"code": "outlet.daily_sales.create", "category": "Outlet", "label": "Create daily sales"},
    {"code": "outlet.daily_sales.validate", "category": "Outlet", "label": "Validate daily sales / approve petty cash"},
    {"code": "inventory.item.read", "category": "Inventory", "label": "Read items"},
    {"code": "inventory.item.update", "category": "Inventory", "label": "Update items"},
    {"code": "hr.read", "category": "HR", "label": "HR read (legacy)"},
    {"code": "hr.write", "category": "HR", "label": "HR write (legacy)"},
    {"code": "admin.loyalty.manage", "category": "Admin", "label": "Manage loyalty"},
    {"code": "admin.master_data.write", "category": "Admin", "label": "Write master data"},
    {"code": "outlet.daily_sales.submit", "category": "Outlet", "label": "Submit daily sales"},
    {"code": "outlet.daily_sales.update", "category": "Outlet", "label": "Update daily sales draft"},
    {"code": "outlet.petty_cash.read", "category": "Outlet", "label": "Read petty cash"},
    {"code": "outlet.petty_cash.create", "category": "Outlet", "label": "Create petty cash txn"},
    {"code": "outlet.petty_cash.replenish_request", "category": "Outlet", "label": "Replenish request"},
    {"code": "outlet.urgent_purchase.create", "category": "Outlet", "label": "Urgent purchase"},
    {"code": "outlet.kdo.create", "category": "Outlet", "label": "KDO request"},
    {"code": "outlet.bdo.create", "category": "Outlet", "label": "BDO request"},
    {"code": "outlet.daily_close.execute", "category": "Outlet", "label": "Daily close"},
    {"code": "outlet.opname.execute", "category": "Outlet", "label": "Stock opname"},
    # M-194 (keputusan pemilik 2026-12-25): bahan terbuang dicatat semua staf toko, disahkan orang lain
    {"code": "outlet.waste.create", "category": "Outlet", "label": "Report store waste"},
    {"code": "outlet.waste.approve", "category": "Outlet", "label": "Approve store waste"},

    # Procurement
    {"code": "procurement.pr.read", "category": "Procurement", "label": "Read PR"},
    {"code": "procurement.pr.create", "category": "Procurement", "label": "Create PR"},
    {"code": "procurement.pr.approve", "category": "Procurement", "label": "Approve PR"},
    {"code": "procurement.pr.reject", "category": "Procurement", "label": "Reject PR"},
    {"code": "procurement.pr.consolidate", "category": "Procurement", "label": "Consolidate PRs"},
    {"code": "procurement.po.create", "category": "Procurement", "label": "Create PO"},
    {"code": "procurement.po.send", "category": "Procurement", "label": "Send PO"},
    {"code": "procurement.po.approve", "category": "Procurement", "label": "Approve PO"},
    {"code": "procurement.po.cancel", "category": "Procurement", "label": "Cancel PO"},
    {"code": "procurement.gr.create", "category": "Procurement", "label": "Create GR"},
    {"code": "procurement.gr.post", "category": "Procurement", "label": "Post GR"},
    # M-160: penerima barang di lokasi — hanya dari PO toko/gudang dalam lingkupnya, tanpa izin baca PO
    {"code": "procurement.gr.receive", "category": "Procurement", "label": "Receive PO goods at own location"},
    # P1-17 (audit 2026-12-12): batalkan GR terposting & setujui selisih three-way match (harga invoice vs PO)
    {"code": "procurement.gr.reverse", "category": "Procurement", "label": "Reverse GR"},
    {"code": "procurement.gr.match_approve", "category": "Procurement", "label": "Approve GR price variance"},
    {"code": "procurement.vendor.read", "category": "Procurement", "label": "Read vendor"},
    {"code": "procurement.vendor.scorecard", "category": "Procurement", "label": "Vendor scorecard"},

    # Inventory
    {"code": "inventory.balance.read", "category": "Inventory", "label": "Read stock balance"},
    {"code": "inventory.movement.read", "category": "Inventory", "label": "Read movements"},
    {"code": "inventory.transfer.create", "category": "Inventory", "label": "Create transfer"},
    {"code": "inventory.transfer.send", "category": "Inventory", "label": "Send transfer"},
    {"code": "inventory.transfer.receive", "category": "Inventory", "label": "Receive transfer"},
    # M-197 (keputusan pemilik 2026-12-25): barang kurang di jalan di atas batas
    {"code": "inventory.transfer.approve_loss", "category": "Inventory", "label": "Approve transfer shortage"},
    {"code": "inventory.adjustment.create", "category": "Inventory", "label": "Create adjustment"},
    {"code": "inventory.adjustment.approve", "category": "Inventory", "label": "Approve adjustment"},
    {"code": "inventory.opname.start", "category": "Inventory", "label": "Start opname"},
    {"code": "inventory.opname.submit", "category": "Inventory", "label": "Submit opname"},
    {"code": "inventory.opname.approve", "category": "Inventory", "label": "Approve opname"},
    {"code": "inventory.valuation.read", "category": "Inventory", "label": "Read valuation"},

    # Finance
    {"code": "finance.sales.validate", "category": "Finance", "label": "Validate sales"},
    {"code": "finance.sales.request_fix", "category": "Finance", "label": "Request fix"},
    {"code": "finance.sales.reopen", "category": "Finance", "label": "Reopen validated sales"},      # M-462
    {"code": "finance.ap.read", "category": "Finance", "label": "Read AP"},
    {"code": "finance.payment.create", "category": "Finance", "label": "Create payment"},
    {"code": "finance.payment.approve", "category": "Finance", "label": "Approve payment"},
    {"code": "finance.payment.mark_paid", "category": "Finance", "label": "Mark paid"},
    {"code": "finance.journal_entry.read", "category": "Finance", "label": "Read journals"},
    {"code": "finance.journal_entry.create", "category": "Finance", "label": "Create journal"},
    {"code": "finance.journal_entry.post", "category": "Finance", "label": "Post journal"},
    {"code": "finance.journal_entry.reverse", "category": "Finance", "label": "Reverse journal"},
    # L-42 (audit data 2026-12-12): JE manual ke akun kontrol buku pembantu (piutang/hutang/persediaan) — koreksi khusus
    {"code": "finance.journal_entry.control_account", "category": "Finance",
     "label": "Manual journal to control accounts (AR/AP/Inventory)"},
    {"code": "finance.tax.manage", "category": "Finance", "label": "Manage tax"},
    {"code": "finance.period.close_step", "category": "Finance", "label": "Period close step"},
    {"code": "finance.period.lock", "category": "Finance", "label": "Lock period"},
    {"code": "finance.period.unlock", "category": "Finance", "label": "Unlock period"},
    {"code": "finance.period.write_to_locked", "category": "Finance", "label": "Write to locked period"},
    {"code": "finance.report.profit_loss", "category": "Finance", "label": "PL report"},
    {"code": "finance.report.balance_sheet", "category": "Finance", "label": "BS report"},
    {"code": "finance.report.cashflow", "category": "Finance", "label": "Cashflow report"},
    {"code": "finance.bank_reconciliation", "category": "Finance", "label": "Bank reconciliation"},
    # Phase 11B — Cash Position
    {"code": "finance.cash.read", "category": "Finance", "label": "Read cash accounts & position"},
    {"code": "finance.cash.update", "category": "Finance", "label": "Update cash account balance"},
    # P1-9 (audit data 2026-12-12) — kontrol invarian data keuangan (subledger vs GL, TB/JE seimbang)
    {"code": "finance.invariants.read", "category": "Finance", "label": "Read data invariants"},
    {"code": "finance.invariants.run", "category": "Finance", "label": "Run data invariants"},
    
    # Sprint 1b — e-Faktur / Coretax
    {"code": "tax.efaktur.read", "category": "Tax", "label": "Read e-Faktur exports"},
    {"code": "tax.efaktur.export", "category": "Tax", "label": "Create e-Faktur export"},
    
    # Sprint 2 — Fixed Assets
    {"code": "finance.asset.read", "category": "Finance", "label": "Read fixed assets"},
    {"code": "finance.asset.create", "category": "Finance", "label": "Create fixed asset"},
    {"code": "finance.asset.update", "category": "Finance", "label": "Update fixed asset"},
    {"code": "finance.asset.delete", "category": "Finance", "label": "Delete fixed asset"},
    {"code": "finance.asset.dispose", "category": "Finance", "label": "Dispose fixed asset"},
    {"code": "finance.asset.revalue", "category": "Finance", "label": "Revalue fixed asset"},
    {"code": "finance.asset.depreciate", "category": "Finance", "label": "Post depreciation"},
    
    # Sprint 2 — Budget vs Actual
    {"code": "finance.budget.read", "category": "Finance", "label": "Read budgets"},
    {"code": "finance.budget.create", "category": "Finance", "label": "Create budget"},
    {"code": "finance.budget.update", "category": "Finance", "label": "Update budget"},
    {"code": "finance.budget.delete", "category": "Finance", "label": "Delete budget"},
    # SEC-12: dulu `require_perm("admin")` (kode tak ada di katalog → hanya `*`). Tanpa grant bawaan: admin memberikannya
    # lewat layar Peran bila perlu.
    {"code": "finance.budget.unlock", "category": "Finance", "label": "Unlock locked budget"},
    
    # Sprint 2 — AR Ledger
    {"code": "finance.ar.read", "category": "Finance", "label": "Read AR invoices"},
    {"code": "finance.ar.create", "category": "Finance", "label": "Create AR invoice"},
    {"code": "finance.ar.update", "category": "Finance", "label": "Update AR invoice"},
    {"code": "finance.ar.send", "category": "Finance", "label": "Send AR invoice"},
    {"code": "finance.ar.receive", "category": "Finance", "label": "Record AR receipt"},
    # Keputusan pemilik 2026-12-25: uang karyawan disetujui/dikeluarkan keuangan, bukan HR yang menghitungnya
    {"code": "finance.advance.disburse", "category": "Finance", "label": "Cairkan kasbon karyawan yang sudah disetujui HR"},
    {"code": "finance.staff_pay.approve", "category": "Finance", "label": "Setujui & bukukan service charge dan insentif"},
    # Kas & Bank (audit 30 Nov F3a)
    {"code": "finance.cash_bank.read", "category": "Finance", "label": "Lihat rekening, voucher & pemindahan dana"},
    {"code": "finance.cash_bank.manage", "category": "Finance", "label": "Kelola rekening kas/bank (akun GL)"},
    {"code": "finance.voucher.create", "category": "Finance", "label": "Buat voucher kas/bank & pemindahan dana"},
    {"code": "finance.voucher.approve", "category": "Finance", "label": "Setujui voucher kas/bank (s.d. ambang)"},
    {"code": "finance.voucher.approve_high", "category": "Finance", "label": "Setujui voucher kas/bank di atas ambang"},
    # P2-5 / L-42 (audit data 2026-12-12): pengecualian SoD usaha kecil — pembuat boleh menyetujui/memposting dokumen
    # keuangannya sendiri; setiap pemakaian tercatat di audit log (`sod_override`). Wildcard `*` tidak termasuk.
    {"code": "finance.sod.override", "category": "Finance",
     "label": "Setujui/posting dokumen keuangan buatan sendiri (pengecualian SoD, tercatat di audit log)"},
    # Buku Besar (audit 30 Nov F3b)
    {"code": "finance.coa.manage", "category": "Finance", "label": "Kelola Chart of Accounts & pemetaan akun"},
    # Nota & Refund (audit 30 Nov F3c) — persetujuan memakai izin voucher (ambang yang sama)
    {"code": "finance.refund.read", "category": "Finance", "label": "Lihat credit note, debit note & refund"},
    {"code": "finance.refund.create", "category": "Finance", "label": "Buat credit note, retur/debit note & refund"},

    # HR
    {"code": "hr.advance.read", "category": "HR", "label": "Read advances"},
    {"code": "hr.advance.create", "category": "HR", "label": "Create advance"},
    {"code": "hr.advance.approve", "category": "HR", "label": "Approve advance"},
    {"code": "hr.reimburse.approve", "category": "HR", "label": "Setujui reimburse karyawan"},
    {"code": "hr.overtime.approve", "category": "HR", "label": "Setujui lembur karyawan"},
    {"code": "hr.service_charge.calculate", "category": "HR", "label": "Hitung service charge & periksa hari kerja"},
    {"code": "hr.service_charge.post", "category": "HR", "label": "Batalkan service charge & insentif yang sudah dibukukan"},
    {"code": "hr.incentive.calculate", "category": "HR", "label": "Calculate incentive"},
    {"code": "hr.voucher.issue", "category": "HR", "label": "Issue voucher"},
    {"code": "hr.voucher.redeem", "category": "HR", "label": "Redeem voucher"},
    {"code": "hr.foc.create", "category": "HR", "label": "Create FOC"},
    {"code": "hr.travel_incentive.manage", "category": "HR", "label": "Manage travel incentive"},
    {"code": "hr.lb_fund.read", "category": "HR", "label": "Read LB fund"},
    {"code": "hr.lb_fund.use", "category": "HR", "label": "Use LB fund"},
    # SEC-13: lowongan & data pelamar kerja
    {"code": "hr.recruitment.read", "category": "HR", "label": "Read job applications"},
    {"code": "hr.recruitment.manage", "category": "HR", "label": "Manage job applications"},

    # Admin
    {"code": "admin.user.read", "category": "Admin", "label": "Read users"},
    {"code": "admin.user.create", "category": "Admin", "label": "Create users"},
    {"code": "admin.user.update", "category": "Admin", "label": "Update users"},
    {"code": "admin.user.disable", "category": "Admin", "label": "Disable users"},
    {"code": "admin.user.reset_password", "category": "Admin", "label": "Reset password"},
    {"code": "admin.user.mfa_reset", "category": "Admin", "label": "Reset 2FA user lain"},
    {"code": "admin.user.impersonate", "category": "Admin", "label": "Impersonate user"},
    {"code": "admin.role.manage", "category": "Admin", "label": "Manage roles"},
    {"code": "admin.master_data.manage", "category": "Admin", "label": "Manage master data"},
    {"code": "admin.master_data.bulk_import", "category": "Admin", "label": "Bulk import"},
    {"code": "admin.business_rules.manage", "category": "Admin", "label": "Business rules"},
    {"code": "admin.control_limits.manage", "category": "Admin", "label": "Control limits"},
    {"code": "admin.workflow.manage", "category": "Admin", "label": "Workflows"},
    {"code": "admin.number_series.manage", "category": "Admin", "label": "Number series"},
    {"code": "admin.audit_log.read", "category": "Admin", "label": "Audit log read"},
    # P1-11 / KP-05 (audit data 2026-12-12): isi before/after audit_log mentah & PII tanpa samaran
    {"code": "admin.audit_log.read_raw", "category": "Admin", "label": "Audit log read raw"},
    {"code": "admin.pii.read", "category": "Admin", "label": "Read personal data unmasked"},
    {"code": "admin.audit_log.export", "category": "Admin", "label": "Audit log export"},
    {"code": "admin.system_settings.manage", "category": "Admin", "label": "System settings"},

    # Admin - Loyalty / CRM
    {"code": "admin.loyalty.read", "category": "Admin - Loyalty", "label": "Read loyalty data"},
    {"code": "admin.loyalty.manage_customers", "category": "Admin - Loyalty", "label": "Manage customers"},
    # SEC-5: nama/HP/email member + nonaktif/aktif — terpisah dari kelola member; tidak diberikan ke peran bawaan
    {"code": "admin.loyalty.edit_identity", "category": "Admin - Loyalty", "label": "Edit member identity and status"},
    {"code": "admin.loyalty.manage_rewards", "category": "Admin - Loyalty", "label": "Manage rewards"},
    {"code": "admin.loyalty.adjust_points", "category": "Admin - Loyalty", "label": "Adjust points"},
    {"code": "admin.loyalty.analytics.read", "category": "Admin - Loyalty", "label": "Read loyalty analytics"},

    # Outlet Operational Budget (Phase 14 — Executive cost control for KDO/FDO/BDO)
    {"code": "outlet_budget.read", "category": "Outlet Budget", "label": "Read outlet operational budgets"},
    {"code": "outlet_budget.set", "category": "Outlet Budget", "label": "Set outlet budget (Executive)"},
    {"code": "outlet_budget.monitor", "category": "Outlet Budget", "label": "Monitor all outlets (Executive)"},
    {"code": "outlet_budget.request_increase", "category": "Outlet Budget", "label": "Request budget increase (Outlet)"},
    {"code": "outlet_budget.approve_increase", "category": "Outlet Budget", "label": "Approve budget increase (Executive)"},

    # Approval Matrix (Phase 15 — visual workflow builder, multi-mode routing)
    {"code": "admin.approval.read", "category": "Admin", "label": "Read approval matrix workflows"},
    {"code": "admin.approval.write", "category": "Admin", "label": "Configure approval matrix workflows"},

    # Executive
    {"code": "executive.dashboard.read", "category": "Executive", "label": "Dashboard read"},
    {"code": "executive.drilldown.read", "category": "Executive", "label": "Drilldown"},
    {"code": "executive.export", "category": "Executive", "label": "Export dashboard"},
    {"code": "executive.dashboard_view.save", "category": "Executive", "label": "Save view"},

    # AI
    {"code": "ai.chat.use", "category": "AI", "label": "Use AI chat"},
    {"code": "ai.autocomplete.use", "category": "AI", "label": "Smart autocomplete"},
    {"code": "ai.ocr.use", "category": "AI", "label": "Receipt OCR"},
    {"code": "ai.categorize.use", "category": "AI", "label": "GL categorization"},
    {"code": "ai.forecast.read", "category": "AI", "label": "Forecast read"},
    {"code": "ai.anomaly.read", "category": "AI", "label": "Anomaly read"},
    # Phase 9D
    {"code": "ai.exec_qa.use", "category": "AI", "label": "Executive Q&A (tool-calling)"},
    {"code": "ai.vendor_recommend.use", "category": "AI", "label": "AI vendor recommendation"},
    # Asisten AI agentic (docs/ai/AGENTIC_AI_PLAN_2026-11-25.md)
    {"code": "ai.agent.use", "category": "AI", "label": "Pakai Asisten AI"},
    {"code": "ai.agent.automate", "category": "AI", "label": "Buat monitor & otomasi AI"},
    {"code": "ai.agent.admin", "category": "AI", "label": "Kelola AI (kebijakan, biaya, log)"},
    {"code": "ai.wa.use", "category": "AI", "label": "Bot WhatsApp Asisten AI"},
    {"code": "ai.knowledge.manage", "category": "AI", "label": "Kelola memori perusahaan & basis pengetahuan AI"},
    # Impor Cerdas & master menu (R2)
    {"code": "import.smart.use", "category": "Import", "label": "Impor Cerdas (penjualan, mutasi bank)"},
    {"code": "menu.item.read", "category": "Menu", "label": "Lihat master menu"},
    {"code": "menu.item.manage", "category": "Menu", "label": "Kelola master menu & alias"},

    # Anomaly (Phase 7D)
    {"code": "anomaly.feed.read", "category": "Anomaly", "label": "Read anomaly feed"},
    {"code": "anomaly.triage", "category": "Anomaly", "label": "Triage anomaly (ack/resolve/fp)"},
    {"code": "anomaly.scan.trigger", "category": "Anomaly", "label": "Trigger manual anomaly scan"},

    # Search
    {"code": "search.global.use", "category": "Search", "label": "Global search"},

    # System Operations (Phase 10)
    {"code": "system.metrics.read", "category": "System", "label": "Read system metrics & rate-limit stats"},
    {"code": "system.logs.read", "category": "System", "label": "Read system logs"},
    {"code": "system.scheduler.manage", "category": "System", "label": "Manage scheduled jobs"},
    {"code": "system.archival.manage", "category": "System", "label": "Manage data archival"},
    # Phase 11C++ \u2014 System Settings (UI-managed config)
    {"code": "system.settings.read", "category": "System", "label": "Read system settings (masked)"},
    {"code": "system.settings.manage", "category": "System", "label": "Manage system settings (Telegram token, Resend key, etc.)"},

    # Owner (Phase 11C)
    {"code": "owner.cockpit.access", "category": "Owner", "label": "Access Owner Cockpit portal"},
    {"code": "owner.digest.manage", "category": "Owner", "label": "Manage owner digest subscriptions"},

    # Sprint E \u2014 Scheduled Reports
    {"code": "report_schedules.manage", "category": "Reports", "label": "Manage scheduled report subscriptions"},
    # Sprint E \u2014 RFQ Flow
    {"code": "procurement.rfq.read",   "category": "Procurement", "label": "View RFQ list and details"},
    {"code": "procurement.rfq.create", "category": "Procurement", "label": "Create / edit RFQ, enter quotes"},
    # Sprint E \u2014 e-Bupot
    {"code": "tax.ebupot.read",   "category": "Tax", "label": "Read e-Bupot PPh23 preview"},
    {"code": "tax.ebupot.export", "category": "Tax", "label": "Export e-Bupot PPh23 CSV"},

    # ── Missing Outlet permissions ──
    {"code": "outlet.fdo.create", "category": "Outlet", "label": "FDO (Floor Daily Order) request"},
    {"code": "outlet.manager",    "category": "Outlet", "label": "Outlet Manager scope access"},

    # ── Missing Procurement permissions ──
    {"code": "procurement.view",               "category": "Procurement", "label": "View procurement portal"},
    {"code": "procurement.market_list.manage", "category": "Procurement", "label": "Manage market list"},
    # Sourcing (harga acuan per periode/wilayah, penawaran supplier, analisis)
    {"code": "procurement.sourcing.read", "category": "Procurement", "label": "View sourcing analysis, benchmarks and supplier offers"},
    {"code": "procurement.price_list.manage", "category": "Procurement", "label": "Manage supplier offers / price list"},
    {"code": "procurement.sourcing.settings", "category": "Procurement", "label": "Configure sourcing periods and alert thresholds"},
    {"code": "procurement.rfq.approve", "category": "Procurement", "label": "Accept RFQ quote"},

    # ── Missing Inventory permissions ──
    {"code": "inventory.view", "category": "Inventory", "label": "View inventory portal"},

    # ── Reservations ──
    {"code": "reservations.read",    "category": "Reservations", "label": "Read reservations"},
    {"code": "reservations.create",  "category": "Reservations", "label": "Create reservations"},
    {"code": "reservations.manage",  "category": "Reservations", "label": "Manage reservations (update, status, reschedule)"},
    {"code": "reservations.reports", "category": "Reservations", "label": "View reservation reports"},

    # ── CRM ──
    {"code": "crm.view",          "category": "CRM", "label": "View CRM portal"},
    {"code": "crm.customer.read", "category": "CRM", "label": "Read customer records"},
    # KP-23 (UU 27/2022 PDP): ledger persetujuan & hapus data subjek
    {"code": "crm.site_message.manage", "category": "CRM", "label": "Read & handle website contact messages"},
    {"code": "crm.consent.read",       "category": "CRM", "label": "Read consent ledger (UU PDP)"},
    {"code": "crm.consent.manage",     "category": "CRM", "label": "Record consent / withdrawal"},
    {"code": "crm.data_subject.erase", "category": "CRM", "label": "Erase data subject (UU PDP)"},

    # ── Loyalty ──
    {"code": "loyalty.read",               "category": "Loyalty", "label": "Read loyalty data & members"},
    {"code": "loyalty.transaction.create", "category": "Loyalty", "label": "Create loyalty points transaction"},
    {"code": "loyalty.redemption.create",  "category": "Loyalty", "label": "Create loyalty redemption"},

    # ── Vouchers ──
    {"code": "vouchers.read",   "category": "Vouchers", "label": "Read vouchers"},
    {"code": "vouchers.redeem", "category": "Vouchers", "label": "Redeem vouchers"},

    # ── Missing Executive permissions ──
    {"code": "executive.budget.approve", "category": "Executive", "label": "Approve executive-level budget"},
    {"code": "executive.document.approve", "category": "Executive", "label": "Setujui dokumen di tahap Executive / GM"},
    {"code": "executive.document.approve_owner", "category": "Executive", "label": "Setujui dokumen di tahap Owner"},
    {"code": "executive.advance.approve", "category": "Executive", "label": "Setujui kasbon manajer HR"},
    {"code": "executive.view",           "category": "Executive", "label": "View executive portal"},

    # ── Missing HR permissions ──
    {"code": "hr.leave.read",    "category": "HR", "label": "Read leave requests"},
    {"code": "hr.leave.create",  "category": "HR", "label": "Create / submit leave request"},
    {"code": "hr.leave.approve", "category": "HR", "label": "Approve leave request"},
    {"code": "hr.employee.read", "category": "HR", "label": "Read employee records"},
    {"code": "hr.payroll.read",  "category": "HR", "label": "Read payroll data"},
    {"code": "hr.payroll.manage", "category": "HR", "label": "Generate / cancel payroll, manage salary master"},
    {"code": "hr.payroll.approve", "category": "HR", "label": "Approve & post payroll"},

    # ── Missing Admin permissions ──
    {"code": "admin.settings",  "category": "Admin", "label": "Generic admin settings access"},
    {"code": "admin.cms.read",  "category": "Admin", "label": "Read CMS content"},
    {"code": "admin.cms.write", "category": "Admin", "label": "Write / publish CMS content"},

    # ── Finance — Payment Request ──
    {"code": "finance.payment_request.read",      "category": "Finance", "label": "Read payment requests"},
    {"code": "finance.payment_request.create",    "category": "Finance", "label": "Create payment request"},
    {"code": "finance.payment_request.submit",    "category": "Finance", "label": "Submit payment request for approval"},
    {"code": "finance.payment_request.approve",   "category": "Finance", "label": "Approve payment request"},
    {"code": "finance.payment_request.mark_paid", "category": "Finance", "label": "Mark payment request as paid"},

]
