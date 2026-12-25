"""Registri koleksi MongoDB — satu sumber kebenaran untuk SEMUA koleksi yang dipakai backend.

Kenapa ada (audit skema 11 Des 2026, akar AK1–AK3): nama koleksi dulu ditulis tangan di banyak tempat (index, Data
Management, arsip, dataset AI) dan modul membaca koleksi domain lain langsung. MongoDB tidak error untuk koleksi/field
yang tidak ada — hasilnya kosong — sehingga salah ketik & penyimpanan yang dipindah membuat angka diam-diam jadi 0.

Aturan:
- Koleksi baru WAJIB didaftarkan di sini (tes `tests/test_collection_registry.py` gagal bila tidak; di tes, `get_db()`
  menolak nama yang tidak terdaftar — lihat `core.db.STRICT_COLLECTIONS`; di produksi hanya peringatan log).
- `owners` = modul pemilik (path file atau paket `services/_x/`). Modul lain membaca lewat FUNGSI pemilik, bukan query
  langsung ("satu angka, satu fungsi"). Akses lintas domain lama dicatat di `tests/collection_access_baseline.json`
  sebagai utang yang hanya boleh berkurang.
- `shared=True` (master data & layanan sistem) boleh diakses modul mana pun.
- `legal_hold` = alasan wajib simpan (kosong = tidak dikunci). Koleksi uang/pajak/audit TIDAK boleh dihapus, dikosongkan,
  ditimpa (impor merge/replace) lewat Data Management (S-03/L-49, audit 12 Des 2026; UU KUP ps. 28(11) — masa simpan
  perlu dikonfirmasi konsultan pajak). Daftar & alasan: `LEGAL_HOLD` di bawah; salinan `<koleksi>_archive` ikut terkunci.
  Ekspor/backup tetap boleh (baca-saja, tercatat di audit_log). Pemulihan backup lengkap (/restore) = prosedur DR resmi,
  bukan jalur DM biasa: tetap diizinkan, wajib frasa konfirmasi + backup otomatis + audit.
- `backup` = kategori di Admin › Data Management (ekspor & hapus per kategori). `protected` tidak pernah dihapus.
- `status`: active | cache (boleh hilang) | deprecated (hanya migrasi/pembersihan seed yang boleh menyentuh).
- `retention` = kebijakan retensi (akar AK6: dulu terpecah antara arsip manual & retensi AI terjadwal). SATU job harian
  `data_retention` (`services/archival_service.py`) menjalankan semua kebijakan di sini:
  - `age_field`: field umur dokumen, dicocokkan sebagai string ISO MAUPUN BSON datetime (format campur, audit §5).
    Wajib sama dengan field yang ditulis produsen (cek `grep` penulisnya).
  - `action`: `archive` = salin (dengan `_id` yang sama) ke `<koleksi>_archive`, lalu hapus dari sumber hanya `_id` yang
    sudah ada di arsip (idempoten bila run terputus) · `delete` = hapus permanen (cache, data AI/UU PDP).
  - `days_from`: `fixed` = `days`, bisa ditimpa env `RETENTION_<KOLEKSI>_DAYS` (huruf besar; `env_alias` = nama env
    lama yang masih diterima) · `ai_policy` = `retention_days` kebijakan Asisten AI (None/0 = simpan selamanya).
  - `on_delete`: "modul:fungsi" async(docs) dipanggil sebelum dokumen dihapus (mis. objek storage `ai_files`).
"""
from __future__ import annotations

from dataclasses import dataclass, replace


@dataclass(frozen=True)
class Retention:
    age_field: str
    days: int | None = None   # default hari untuk days_from="fixed"
    action: str = "archive"   # archive | delete
    days_from: str = "fixed"  # fixed | ai_policy
    env_alias: str = ""       # env lama selain RETENTION_<KOLEKSI>_DAYS
    on_delete: str = ""       # "modul:fungsi" async(docs) sebelum hapus dari sumber


RETENTION_ACTIONS = ("archive", "delete")
RETENTION_SOURCES = ("fixed", "ai_policy")
_AI_RETENTION = {"action": "delete", "days_from": "ai_policy"}  # kebijakan AI `retention_days` (UU PDP)


@dataclass(frozen=True)
class Coll:
    name: str
    domain: str              # master | sales | procurement | inventory | finance | hr | crm | web | ai | system
    backup: str              # kategori Data Management
    status: str = "active"   # active | cache | deprecated
    protected: bool = False  # tidak pernah dihapus lewat Data Management
    shared: bool = False     # boleh diakses modul mana pun
    owners: tuple[str, ...] = ()
    note: str = ""
    retention: Retention | None = None  # None = disimpan selamanya
    legal_hold: str = ""     # alasan wajib simpan; terisi = dikunci dari hapus/timpa di Data Management


# File perkakas yang boleh menyentuh koleksi mana pun yang terdaftar (index, ekspor/hapus, arsip, migrasi, seed).
TOOLING_PATHS = ("seed/", "scripts/", "core/db.py", "routers/data_management.py", "services/data_management_service.py",
                 "services/data_migrations.py", "services/archival_service.py", "services/metrics_service.py",
                 "services/backup_service.py")

# Pembaca generik: membaca banyak domain lewat profil deklaratif, bukan logika bisnis sendiri — hanya BACA
# (tulis & koleksi deprecated tetap diperiksa). Antrean persetujuan (ENTITY_QUERY_PROFILES) & katalog dataset AI
# (field whitelist + izin per dataset).
GENERIC_READERS = ("services/_approval/queue.py", "services/ai/agent/datasets.py")

# Delegasi transisi status (gerbang G6, scripts/audit_data/gates.py): mesin status lintas domain → koleksi yang status-nya
# SAH ditulis berkas itu walau bukan pemilik — selalu lewat klaim atomik `core/claims.py`. Nama koleksi di berkas itu
# wajib terselesaikan statis dari peta konstantanya (tes `tests/test_p3_gate_debt.py` memastikan daftar = peta itu);
# entri yang tidak lagi dipakai = pelanggaran G6. Menambah entri = keputusan tertulis (alasan di komentar).
STATUS_DELEGATES: dict[str, tuple[str, ...]] = {
    # Mesin persetujuan (P0-7, require_approver/enforce_sod): submitted → approved/rejected untuk ENTITY_COLLECTIONS
    # (services/_approval/constants.py); efek domain tetap dijalankan modul pemilik setelah keputusan.
    "services/_approval/runtime.py": (
        "adjustments", "ar_invoices", "budgets", "employee_advances", "leave_requests", "payment_requests",
        "purchase_orders", "purchase_requests", "transfers"),
    # Penyapu klaim macet (P1-13, L-33): finish/release status antara klaim berdasar bukti efek dari fungsi pemilik (SPECS).
    "services/claim_sweeper.py": (
        "ai_actions", "ar_invoices", "bank_recon_sessions", "budget_increase_requests", "cash_vouchers", "credit_notes",
        "employee_advances", "fixed_assets", "fund_transfers", "goods_receipts", "import_batches", "incentive_runs",
        "manual_journal_requests",   # P3/L-42: pengajuan JE `posting` macet → posted (bukti jurnal) / dilepas ke submitted
        "opname_sessions",           # M-187: pengajuan/pengesahan opname macet → dibukukan (bukti jurnal) / dilepas
        "payment_requests", "payment_runs", "payroll_cycles", "petty_cash_transactions",
        "reservations",              # P4: DP `refunding` macet → refunded (bukti jurnal) / dilepas ke status asal
        "rfqs", "service_charge_periods", "transfers", "urgent_purchases", "vouchers"),
    # Alur kerja CMS (review → publish) atas konten publik milik routers/_admin_cms/ (CONTENT_COLLECTION_MAP).
    "routers/_cms_advanced/workflow.py": ("public_brands", "public_menu_items", "public_news", "public_outlets"),
}

_ALL: tuple[Coll, ...] = (
    # ── master ──────────────────────────────────────────────────────────────────────────────────────────────
    Coll("groups", "master", "master", shared=True),
    Coll("brands", "master", "master", shared=True),
    Coll("outlets", "master", "master", shared=True),
    Coll("regions", "master", "master", shared=True),
    Coll("items", "master", "master", shared=True),
    Coll("categories", "master", "master", shared=True),
    Coll("vendors", "master", "master", shared=True),
    Coll("vendor_items", "master", "master", shared=True),
    Coll("employees", "master", "master", shared=True),
    Coll("chart_of_accounts", "master", "master", shared=True),
    Coll("tax_codes", "master", "master", shared=True),
    Coll("payment_methods", "master", "master", shared=True),
    Coll("bank_accounts", "master", "master", shared=True),
    Coll("number_series", "master", "master", protected=True, shared=True),
    Coll("business_rules", "master", "master", shared=True),
    # ── sales ───────────────────────────────────────────────────────────────────────────────────────────────
    Coll("daily_sales", "sales", "outlet", owners=("services/outlet_reads.py", "services/outlet_service.py", "services/daily_sales_reopen.py",
                                                      "services/cash_count_service.py", "services/smart_import/")),
    Coll("sales_transactions", "sales", "outlet", owners=("services/smart_import/",)),
    Coll("sales_lines", "sales", "outlet", owners=("routers/menu_master.py", "services/smart_import/")),
    Coll("daily_close_records", "sales", "outlet", owners=("services/daily_close_service.py",)),
    Coll("petty_cash_transactions", "sales", "outlet", owners=("services/outlet_reads.py", "services/outlet_service.py")),
    # L-29 (audit 2026-12-12): saldo kas kecil per toko untuk `$inc` bersyarat (anti-overdraw paralel). Turunan dari
    # Σ petty_cash_transactions posted — dibuat malas oleh outlet_service bila belum ada.
    Coll("petty_cash_balances", "sales", "outlet", owners=("services/outlet_service.py",)),
    Coll("urgent_purchases", "sales", "outlet", owners=("services/outlet_reads.py", "services/outlet_service.py")),
    Coll("foc_entries", "sales", "outlet", owners=("services/_hr/",)),
    Coll("vouchers", "sales", "outlet", owners=("services/_hr/",)),
    Coll("lb_fund_ledger", "sales", "outlet", owners=("services/_hr/",)),
    Coll("outlet_budgets", "sales", "outlet", owners=("services/_outlet_budget/",)),
    Coll("budget_increase_requests", "sales", "outlet", owners=("services/_outlet_budget/",)),
    Coll("import_batches", "sales", "outlet", owners=("services/smart_import/",)),
    Coll("import_recipes", "sales", "outlet", owners=("services/smart_import/",)),
    Coll("kdo_bdo_orders", "sales", "outlet", status="deprecated", note="Diganti purchase_requests (source=kdo/bdo/fdo); hanya migrasi."),
    Coll("petty_cash", "sales", "outlet", status="deprecated", note="Nama lama petty_cash_transactions; hanya pembersihan seed."),
    # ── procurement ─────────────────────────────────────────────────────────────────────────────────────────
    Coll("purchase_requests", "procurement", "procurement", owners=("services/procurement_reads.py", "services/procurement_service.py")),
    Coll("purchase_orders", "procurement", "procurement", owners=("routers/procurement.py", "services/procurement_reads.py", "services/procurement_service.py")),
    Coll("goods_receipts", "procurement", "procurement", owners=("services/_finance/", "services/credit_note_service.py", "services/procurement_reads.py", "services/procurement_service.py")),
    Coll("rfqs", "procurement", "procurement", owners=("services/rfq_service.py",)),
    Coll("supplier_prices", "procurement", "procurement", owners=("services/sourcing_service.py",)),
    Coll("market_list_prices", "procurement", "procurement", owners=("services/market_list_service.py", "services/sourcing_service.py")),
    Coll("market_list_quarters", "procurement", "procurement", owners=("services/market_list_service.py",)),
    Coll("price_periods", "procurement", "procurement", owners=("services/sourcing_service.py",)),
    Coll("vendor_item_price_history", "procurement", "procurement", owners=("services/vendor_item_service.py",)),
    Coll("purchase_history", "procurement", "procurement", owners=("services/smart_import/",)),
    Coll("pricelist_analyses", "procurement", "procurement", owners=("services/ai_purchasing/",)),
    # ── inventory ───────────────────────────────────────────────────────────────────────────────────────────
    Coll("inventory_movements", "inventory", "inventory", owners=("services/_inventory/", "services/credit_note_service.py", "services/inventory_service.py", "services/procurement_service.py", "services/smart_import/"),
         note="Tulis HANYA lewat services/_inventory/valuation.record_movements/reverse_movements (nilai rata-rata bergerak, satuan dasar)."),
    Coll("inventory_cost_balances", "inventory", "inventory", owners=("services/_inventory/",),
         note="Saldo biaya rata-rata tertimbang bergerak per (toko, item); turunan inventory_movements (rebuild_balances)."),
    Coll("inventory_batches", "inventory", "inventory", owners=("services/_inventory/",),
         note="Batch & kedaluwarsa per (toko, item, batch): qty_remaining FEFO, tanpa biaya (ADR-0013); tulis HANYA "
              "lewat services/_inventory/batches.py (dipanggil record_movements/reverse_movements)."),
    Coll("transfers", "inventory", "inventory", owners=("services/_inventory/", "services/inventory_service.py")),
    Coll("adjustments", "inventory", "inventory", owners=("services/_inventory/opname_approval.py", "services/_inventory/reads.py",
                                                          "services/_inventory/store_waste.py", "services/inventory_service.py")),
    Coll("opname_sessions", "inventory", "inventory", owners=("services/_inventory/opname_approval.py", "services/_inventory/reads.py",
                                                              "services/inventory_service.py", "services/smart_import/")),
    Coll("stock_locks", "inventory", "inventory", owners=("services/inventory_service.py",)),
    Coll("menu_items", "inventory", "inventory", owners=("routers/menu_master.py", "services/menu_recipe_service.py", "services/smart_import/")),
    Coll("recipes", "inventory", "inventory", owners=("services/menu_recipe_service.py",)),
    Coll("recipe_versions", "inventory", "inventory", owners=("services/menu_recipe_service.py",)),
    Coll("stock_transfers", "inventory", "inventory", status="deprecated", note="Nama lama transfers; hanya pembersihan seed."),
    # ── finance ─────────────────────────────────────────────────────────────────────────────────────────────
    Coll("journal_entries", "finance", "finance", owners=("services/_bank_recon/", "services/_finance/", "services/_journal/", "services/_period/", "services/procurement_service.py", "services/recurring_journal_service.py")),
    Coll("accounting_periods", "finance", "finance", owners=("services/_journal/", "services/_period/")),
    Coll("ap_ledgers", "finance", "finance", owners=("services/_finance/", "services/credit_note_service.py", "services/procurement_service.py", "services/smart_import/")),
    Coll("payment_requests", "finance", "finance", owners=("services/_bank_recon/", "services/_finance/", "services/payment_request_service.py", "services/payment_service.py")),
    Coll("payment_runs", "finance", "finance", owners=("services/_finance/",)),
    Coll("payment_run_templates", "finance", "finance", owners=("services/_finance/",)),
    Coll("ar_customers", "finance", "finance", owners=("services/_ar/",)),
    Coll("ar_invoices", "finance", "finance", owners=("services/_ar/", "services/credit_note_service.py", "services/smart_import/")),
    Coll("ar_receipts", "finance", "finance", owners=("services/_ar/",)),
    Coll("credit_notes", "finance", "finance", owners=("services/credit_note_service.py",)),
    Coll("cash_vouchers", "finance", "finance", owners=("services/cash_bank_service.py",)),
    Coll("fund_transfers", "finance", "finance", owners=("services/cash_bank_service.py",)),
    Coll("recurring_journals", "finance", "finance", owners=("services/recurring_journal_service.py",)),
    Coll("manual_journal_requests", "finance", "finance", owners=("services/_finance/",),
         note="P3 / L-42 (A1-15): pengajuan JE manual menunggu diposting pengguna lain (SoD pembuat ≠ pemosting)"),
    Coll("bank_recon_sessions", "finance", "finance", owners=("services/_bank_recon/", "services/smart_import/")),
    Coll("bank_recon_rules", "finance", "finance", owners=("services/_bank_recon/",)),
    Coll("bank_recon_row_claims", "finance", "finance", owners=("services/_bank_recon/",),
         note="P2-5 / L-43: satu baris mutasi bank fisik (row_key) terekonsiliasi di satu sesi saja"),
    Coll("recon_rules", "finance", "finance", owners=("services/ai_finance/",)),
    Coll("recon_analyses", "finance", "finance", owners=("services/ai_finance/",)),
    Coll("categorization_rules", "finance", "finance", owners=("services/_finance/", "services/ai_service.py")),
    Coll("cash_accounts", "finance", "finance", owners=("services/cash_position_service.py",)),
    Coll("cash_balance_snapshots", "finance", "finance", owners=("services/cash_position_service.py",)),
    Coll("budgets", "finance", "finance", owners=("services/_budget/",)),
    Coll("fixed_assets", "finance", "finance", owners=("services/fixed_asset_service.py", "services/fixed_asset_requests.py")),
    Coll("depreciation_entries", "finance", "finance", owners=("services/fixed_asset_service.py",)),
    Coll("asset_events", "finance", "finance", owners=("services/fixed_asset_service.py",)),
    Coll("withholding_transactions", "finance", "finance", owners=("services/tax_service.py",)),
    Coll("efaktur_export_jobs", "finance", "finance", owners=("services/efaktur_service.py",)),
    # P1-1 (L-14): Faktur Pajak keluaran per dokumen (rujukan FK, NSFP dari Coretax, status draft→exported→approved)
    Coll("tax_invoices", "finance", "finance", owners=("services/efaktur_service.py",)),
    Coll("invariant_runs", "finance", "finance", owners=("services/data_invariants.py",),
         retention=Retention("ran_at", 400, action="delete"),
         note="Hasil job data_invariants: TB, AR/AP/persediaan/aset vs GL, JE seimbang (audit P1-9 / L-25, L-44)."),
    Coll("ebupot_export_jobs", "finance", "finance", owners=("services/ebupot_service.py",)),
    # ── hr ──────────────────────────────────────────────────────────────────────────────────────────────────
    Coll("payroll_cycles", "hr", "employees", owners=("services/_hr_payroll/",)),
    Coll("payroll_employee_periods", "hr", "employees", owners=("services/_hr_payroll/",),
         note="Kunci satu karyawan = satu payroll aktif per periode (unik period+employee_id; audit L-08)."),
    Coll("salary_masters", "hr", "employees", owners=("services/_hr_payroll/",)),
    Coll("service_charge_periods", "hr", "employees", owners=("services/_hr/",)),
    Coll("service_charge_workdays", "hr", "employees", owners=("services/_hr/",),
         note="Hari kerja per karyawan per bulan dari manajer toko, dasar pembagian service charge (unik period+outlet_id)."),
    Coll("incentive_runs", "hr", "employees", owners=("services/_hr/",)),
    Coll("incentive_schemes", "hr", "employees", owners=("services/_hr/",)),
    Coll("employee_advances", "hr", "employees", owners=("services/_hr/", "services/_hr_payroll/")),
    Coll("leave_requests", "hr", "employees", owners=("services/leave_service.py",)),
    Coll("overtime_requests", "hr", "employees", owners=("services/self_service.py",)),
    Coll("reimbursements", "hr", "employees", owners=("services/cash_bank_service.py", "services/self_service.py")),
    Coll("job_listings", "hr", "employees", owners=("routers/_admin_cms/", "routers/hr.py", "services/job_listing_service.py")),
    # S-20 / R3-14: data pelamar (PII publik) tidak disimpan selamanya — 365 hari sejak melamar, lalu dihapus
    # (RETENTION_JOB_APPLICATIONS_DAYS; durasi final perlu dikonfirmasi konsultan UU PDP, KP-23).
    Coll("job_applications", "hr", "employees", owners=("routers/hr.py", "services/job_application_service.py"),
         retention=Retention("applied_at", 365, action="delete")),
    # ── crm ─────────────────────────────────────────────────────────────────────────────────────────────────
    Coll("customers", "crm", "crm", owners=("routers/loyalty.py", "services/_reservation/", "services/admin_loyalty_service.py", "services/customer_service.py",
                                           "services/member_password.py", "services/crm_analytics_service.py")),  # analitik CRM baca-saja (P3 / G8)
    Coll("loyalty_transactions", "crm", "crm", owners=("services/loyalty_service.py", "services/crm_analytics_service.py")),
    Coll("rewards", "crm", "crm", owners=("services/reward_service.py",)),
    Coll("redemptions", "crm", "crm", owners=("routers/outlet.py", "services/outlet_service.py", "services/reward_service.py", "services/voucher_service.py")),
    Coll("reservations", "crm", "crm", owners=("services/_reservation/",)),
    # M-309: pesan formulir kontak situs (nama & kontak tamu) — 365 hari lalu dihapus (RETENTION_SITE_MESSAGES_DAYS)
    Coll("site_messages", "crm", "crm", owners=("services/site_message_service.py",),
         retention=Retention("created_at", 365, action="delete")),
    Coll("reservation_locks", "crm", "crm", status="cache", owners=("services/_reservation/",),
         note="Kunci singkat (toko, tanggal) saat cek kapasitas/duplikat + simpan reservasi (L-57 / R4-38); TTL 30 dtk."),
    # KP-23 / S-20 (UU 27/2022 PDP Pasal 20-24): ledger persetujuan & penarikan per subjek/tujuan, append-only (hanya
    # insert di services/consent_service.py). Kontak disimpan sebagai HMAC, bukan teks polos. Retensi 5 tahun sejak
    # dicatat lalu dihapus (RETENTION_CONSENT_LEDGER_DAYS) — persetujuan yang lebih tua ikut hilang → tidak aktif
    # (fail-closed, minta persetujuan ulang). Durasi final perlu dikonfirmasi konsultan UU PDP.
    Coll("consent_ledger", "crm", "crm", owners=("services/consent_service.py",),
         retention=Retention("recorded_at", 1825, action="delete")),
    # ── web ─────────────────────────────────────────────────────────────────────────────────────────────────
    # P3 / G8: akses data CMS di services/cms/ (router hanya memanggil service); job terjadwal → services/cms/schedule.py
    Coll("public_brands", "web", "cms", owners=("routers/_admin_cms/", "services/cms/")),
    Coll("public_outlets", "web", "cms", owners=("routers/_admin_cms/", "services/cms/")),
    Coll("public_menu_items", "web", "cms", owners=("routers/_admin_cms/", "services/cms/")),
    Coll("public_news", "web", "cms", owners=("routers/_admin_cms/", "services/cms/")),
    Coll("custom_pages", "web", "cms", owners=("routers/_cms_advanced/", "services/cms/")),
    Coll("brand_menu_items", "web", "cms", owners=("routers/admin_menu.py", "services/emenu_admin_service.py")),
    Coll("brand_menu_categories", "web", "cms", owners=("routers/admin_menu.py", "services/emenu_admin_service.py")),
    Coll("brand_menu_pdfs", "web", "cms", owners=("routers/admin_menu.py", "services/emenu_admin_service.py")),
    Coll("brand_instagram_posts", "web", "cms", owners=("routers/_admin_cms/", "services/cms/")),
    Coll("media_library", "web", "cms", owners=("routers/_cms_advanced/", "services/cms/")),
    Coll("seo_settings", "web", "cms", owners=("routers/seo.py", "services/cms/")),
    Coll("content_versions", "web", "cms", owners=("routers/_cms_advanced/", "services/cms/")),
    Coll("content_analytics_daily", "web", "cms", owners=("routers/_cms_advanced/", "routers/public_content.py",
                                                         "services/cms/"),
         retention=Retention("date", 400, action="delete")),  # S-17 / R3-11: agregat analitik publik
    Coll("cms_workflow_history", "web", "cms", owners=("routers/_cms_advanced/", "services/cms/")),
    # ── ai ──────────────────────────────────────────────────────────────────────────────────────────────────
    Coll("ai_actions", "ai", "ai", owners=("services/ai/",)),
    Coll("ai_sessions", "ai", "ai", owners=("services/ai/",), retention=Retention("updated_at", **_AI_RETENTION)),
    Coll("ai_runs", "ai", "ai", owners=("services/ai/",), retention=Retention("created_at", **_AI_RETENTION)),
    Coll("ai_usage", "ai", "ai", owners=("services/ai/",)),
    Coll("ai_feedback", "ai", "ai", owners=("services/ai/",)),
    Coll("ai_files", "ai", "ai", owners=("services/ai/",),
         retention=Retention("created_at", **_AI_RETENTION, on_delete="services.ai.privacy:delete_file_objects")),
    Coll("ai_memories", "ai", "ai", owners=("services/ai/",)),
    Coll("ai_knowledge_docs", "ai", "ai", owners=("services/ai/",)),
    Coll("ai_knowledge_chunks", "ai", "ai", owners=("services/ai/",)),
    Coll("ai_research_notes", "ai", "ai", owners=("services/ai/",)),
    Coll("ai_pins", "ai", "ai", owners=("services/ai/",)),
    Coll("ai_inbox_items", "ai", "ai", owners=("services/ai/",)),
    Coll("ai_automations", "ai", "ai", owners=("services/ai/",)),
    Coll("ai_automation_runs", "ai", "ai", owners=("services/ai/",), retention=Retention("started_at", **_AI_RETENTION)),
    Coll("ai_user_prefs", "ai", "ai", owners=("services/ai/",)),
    # Riwayat versi kebijakan AI (§8 "kebijakan per peran, tersimpan berversi"): salinan lengkap tiap simpan + field
    # yang berubah; tidak ikut retensi (jejak tata kelola), tidak bisa dihapus lewat Data Management.
    Coll("ai_policy_versions", "ai", "ai", protected=True, owners=("services/ai/",)),
    # Notifikasi otomasi AI yang ditunda jam tenang (services/ai/notify.py) — dikirim job ai_automations, lalu dibuang.
    Coll("ai_notify_queue", "ai", "ai", owners=("services/ai/",), retention=Retention("created_at", 30, action="delete")),
    Coll("ai_qa_sessions", "ai", "ai", owners=("services/ai_executive_qa_service.py",), retention=Retention("updated_at", 30)),
    Coll("forecast_guard_logs", "ai", "ai", owners=("services/forecast_guard_service.py",)),
    Coll("anomaly_events", "ai", "ai", owners=("services/_anomaly/",)),
    Coll("ocr_receipt_cache", "ai", "ai", status="cache", owners=("services/ai_ocr_service.py",),
         retention=Retention("updated_at", 60, action="delete", env_alias="RETENTION_OCR_CACHE_DAYS")),
    Coll("wa_links", "ai", "ai", owners=("services/wa_bot/",)),
    Coll("wa_messages", "ai", "ai", owners=("services/ai/", "services/wa_bot/"), retention=Retention("created_at", **_AI_RETENTION)),
    # ── system ──────────────────────────────────────────────────────────────────────────────────────────────
    Coll("users", "system", "system", protected=True, shared=True),
    Coll("roles", "system", "system", protected=True, shared=True),
    Coll("system_settings", "system", "system", protected=True, shared=True),
    Coll("system_configs", "system", "system", shared=True),
    Coll("audit_log", "system", "system", shared=True, retention=Retention("timestamp", 180)),
    Coll("log_entries", "system", "system", shared=True, retention=Retention("ts", 30)),
    Coll("notifications", "system", "system", shared=True, retention=Retention("created_at", 90)),
    Coll("notification_queue", "system", "system", shared=True),
    Coll("refresh_tokens", "system", "system", shared=True),
    Coll("scheduler_runs", "system", "system", shared=True, retention=Retention("ran_at", 60)),
    Coll("scheduler_locks", "system", "system", status="cache", shared=True),
    Coll("short_locks", "system", "system", status="cache", owners=("core/claims.py",),
         note="Kunci singkat cek + tulis (`core/claims.short_lock`): jatah jurnal rekonsiliasi, akun GL rekening; TTL 30 dtk."),
    Coll("ops_alert_state", "system", "system", status="cache", owners=("services/ops_alerts.py",),
         note="Throttle alarm ops (1 per key per 6 jam: job terjadwal gagal, backup host gagal) — `_id` = key; boleh "
              "hilang (paling buruk satu alarm tambahan)."),
    Coll("outbox", "system", "system", owners=("core/outbox.py",), retention=Retention("done_at", 30, action="delete"),
         note="Transactional outbox: efek samping dicatat atomik bersama tulisan bisnis, dikirim job outbox_dispatch "
              "(core/outbox.py; audit P1-13 / L-33). Retensi hanya entri `done` (punya done_at); pending/dead disimpan."),
    Coll("schema_migrations", "system", "system", owners=("core/migrations.py",),
         note="Buku migrasi data: satu dokumen per migrasi boot (versi, waktu, hasil, jumlah berubah, kunci antar-proses, "
              "riwayat run yang mengubah data). core/migrations.py; audit L-58 / R1-18. Waktu = BSON Date (KP-27)."),
    Coll("idempotency_keys", "system", "system", shared=True, retention=Retention("created_at", 2, action="delete"),
         note="Kunci Idempotency-Key: run_once 4 alur uang (P0-15) + middleware semua mutasi (P1-15: status & body "
              "respons ≤ 512 KB untuk diputar ulang). Retensi ≥ 24 jam (core/idempotency.py; L-09)."),
    Coll("digest_subscriptions", "system", "system", shared=True),
    Coll("telegram_webhook_updates", "system", "system", status="cache", owners=("services/telegram_service.py",),
         retention=Retention("created_at", 7, action="delete"),
         note="update_id Telegram yang sudah diproses (dedup retry webhook; S-18 / E-70)."),
    Coll("digest_logs", "system", "system", shared=True),
    Coll("report_schedules", "system", "system", shared=True),
    Coll("report_schedule_runs", "system", "system", shared=True),
    Coll("saved_reports", "system", "system", shared=True),
    Coll("attachments", "system", "system", shared=True),
    Coll("files", "system", "system", shared=True),
    Coll("user_preferences", "system", "system", shared=True),
    Coll("tour_analytics_events", "system", "system", shared=True),
    Coll("approval_delegations", "system", "system", shared=True),
    Coll("_cache_kv", "system", "system", status="cache", shared=True),
)

# ── Legal hold: koleksi uang, pajak, dan jejak audit (S-03 / L-49) ───────────────────────────────────────────────
_H_FIN = "Catatan keuangan (jurnal, hutang/piutang, kas & bank) — wajib simpan untuk pembukuan & pemeriksaan pajak"
_H_TAX = "Dokumen & data pajak (PPN/PPh, e-Faktur, e-Bupot) — wajib simpan untuk pemeriksaan pajak"
_H_HR = "Payroll & kewajiban karyawan (slip, PPh 21, BPJS, kasbon, service charge) — dasar pajak & hukum ketenagakerjaan"
_H_PROC = "Dokumen pembelian (PO, GR) — bukti transaksi hutang & persediaan"
_H_INV = "Mutasi persediaan & stok — dasar HPP dan saldo persediaan di neraca"
_H_SALES = "Catatan penjualan & kas toko — dasar pendapatan, PPN keluaran, dan setoran"
_H_AUDIT = "Jejak audit — bukti kendali internal; tidak boleh dihapus manual (retensi lewat job data_retention)"
_H_MIGRATION = ("Jejak migrasi data (kapan & berapa dokumen buku besar/master diubah migrasi boot) — bukti audit "
                "perubahan data; tidak boleh dihapus/ditimpa manual")
_H_CONSENT = ("Bukti persetujuan & penarikan (UU 27/2022 Pasal 24) — tidak boleh dihapus/ditimpa manual; umur lewat job "
              "data_retention")
LEGAL_HOLD: dict[str, str] = {
    **{n: _H_FIN for n in (
        "journal_entries", "accounting_periods", "ap_ledgers", "payment_requests", "payment_runs", "ar_invoices",
        "ar_receipts", "credit_notes", "cash_vouchers", "fund_transfers", "recurring_journals", "manual_journal_requests",
        "bank_recon_sessions",
        "bank_recon_row_claims",
        "cash_balance_snapshots", "fixed_assets", "depreciation_entries", "asset_events", "budgets")},
    **{n: _H_TAX for n in ("withholding_transactions", "efaktur_export_jobs", "ebupot_export_jobs", "tax_invoices")},
    **{n: _H_HR for n in ("payroll_cycles", "salary_masters", "service_charge_periods", "service_charge_workdays", "incentive_runs",
                          "employee_advances", "reimbursements")},
    **{n: _H_PROC for n in ("purchase_orders", "goods_receipts")},
    **{n: _H_INV for n in ("inventory_movements", "inventory_cost_balances", "inventory_batches", "transfers",
                           "adjustments", "opname_sessions")},
    **{n: _H_SALES for n in ("daily_sales", "sales_transactions", "daily_close_records", "petty_cash_transactions",
                             "petty_cash_balances", "reservations")},
    "audit_log": _H_AUDIT,
    "schema_migrations": _H_MIGRATION,
    "consent_ledger": _H_CONSENT,
}
_ALL = tuple(replace(c, legal_hold=LEGAL_HOLD[c.name]) if c.name in LEGAL_HOLD else c for c in _ALL)

COLLECTIONS: dict[str, Coll] = {c.name: c for c in _ALL}
ARCHIVE_SUFFIX = "_archive"  # salinan arsip dari services/archival_service.py

# ── Arsip retensi `<koleksi>_archive` (S-20 / A3-18 / E-58, audit 12 Des 2026) ────────────────────────────────────
# Dulu arsip tidak terdaftar & tanpa retensi (log, notifikasi, audit disimpan selamanya). Setiap koleksi ber-aksi
# `archive` kini punya entri arsip terdaftar dengan retensi AKHIR (hapus), dihitung dari field umur yang sama (umur sejak
# peristiwa, bukan sejak diarsip). Override: env RETENTION_<KOLEKSI>_ARCHIVE_DAYS. Arsip jejak audit tetap ber-legal
# hold (tidak bisa dihapus manual lewat Data Management) — 10 tahun mengikuti masa simpan pembukuan (perlu dikonfirmasi
# konsultan). Entri arsip TIDAK masuk COLLECTIONS (bukan koleksi kerja: tanpa index id, ikut backup lewat
# `backup_service.restorable`), tetapi `get()`/`is_registered()`/RETENTION mengenalnya.
_ARCHIVE_FINAL_DAYS = {"audit_log": 3650}
ARCHIVE_DEFAULT_DAYS = 365
ARCHIVES: dict[str, Coll] = {
    c.name + ARCHIVE_SUFFIX: Coll(
        c.name + ARCHIVE_SUFFIX, c.domain, c.backup, shared=c.shared, owners=("services/archival_service.py",),
        note=f"Arsip retensi {c.name} (services/archival_service.py)", legal_hold=c.legal_hold,
        retention=Retention(c.retention.age_field, _ARCHIVE_FINAL_DAYS.get(c.name, ARCHIVE_DEFAULT_DAYS), action="delete"))
    for c in _ALL if c.retention and c.retention.action == "archive"
}
# Kebijakan retensi per koleksi (urutan = urutan job `data_retention`; arsip setelah sumbernya).
RETENTION: dict[str, Retention] = {c.name: c.retention for c in _ALL if c.retention}
RETENTION.update({name: a.retention for name, a in ARCHIVES.items()})


def retention_env(name: str) -> str:
    """Nama env override hari retensi (days_from="fixed")."""
    return f"RETENTION_{name.upper()}_DAYS"


def get(name: str) -> Coll | None:
    return COLLECTIONS.get(name) or ARCHIVES.get(name)


def is_registered(name: str) -> bool:
    if name in COLLECTIONS:
        return True
    return name.endswith(ARCHIVE_SUFFIX) and name[: -len(ARCHIVE_SUFFIX)] in COLLECTIONS


def active_names() -> set[str]:
    """Semua koleksi yang masih dipakai (bukan deprecated)."""
    return {c.name for c in _ALL if c.status != "deprecated"}


def names_in_backup(category: str) -> list[str]:
    return [c.name for c in _ALL if c.backup == category and c.status == "active"]


def backup_categories() -> list[str]:
    seen: list[str] = []
    for c in _ALL:
        if c.backup not in seen:
            seen.append(c.backup)
    return seen


def legal_hold_reason(name: str) -> str:
    """Alasan wajib simpan untuk koleksi (atau arsipnya `<koleksi>_archive`); "" bila tidak dikunci."""
    base = name[: -len(ARCHIVE_SUFFIX)] if name.endswith(ARCHIVE_SUFFIX) and name[: -len(ARCHIVE_SUFFIX)] in COLLECTIONS else name
    c = COLLECTIONS.get(base)
    return c.legal_hold if c else ""


def is_legal_hold(name: str) -> bool:
    return bool(legal_hold_reason(name))
