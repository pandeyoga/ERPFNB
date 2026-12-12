"""domain_split.json — petakan setiap koleksi, berkas router, berkas service (dan core/models/seed/skrip) ke A1/A2/A3.
Dasar: `domain` registri core/collections.py; override eksplisit untuk kasus ambigu (dijelaskan di 'alasan'/'ambigu')."""
import ast, json, os, re, sys, collections
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from astcommon import *
sys.path.insert(0, f"{BACKEND}")
from core import collections as reg

OUT = INV_OUT
P = Project()
WS = json.load(open(f"{OUT}/_work/write_sites_enriched.json"))
ROUTES = json.load(open(f"{OUT}/routes.json"))["routes"]
LIVE = json.load(open(f"{OUT}/live.json"))

G = {"A1": "A1 keuangan", "A2": "A2 operasi", "A3": "A3 SDM + platform"}

# --------------------------------------------------------------------------- koleksi
BASE = {"finance": "A1", "procurement": "A2", "inventory": "A2", "sales": "A2", "crm": "A2", "hr": "A3", "web": "A3", "ai": "A3", "system": "A3", "master": "A2"}
COLL_OVR = {
    # master
    "chart_of_accounts": ("A1", "COA = tulang punggung GL", None), "tax_codes": ("A1", "kode pajak (PPN/PBJT/PPh)", None),
    "payment_methods": ("A1", "metode bayar → resolve_receipt_target (akun penerimaan)", "dipakai juga outlet (daily_sales) → lintas A1/A2"),
    "bank_accounts": ("A1", "rekening bank → kas & bank/rekon", None),
    "employees": ("A3", "master karyawan (SDM)", "dipakai pula oleh payroll (A3) dan jurnal HR (A1)"),
    "number_series": ("A3", "penomoran dokumen semua modul (utils/number_series.py); protected", "dipakai semua kelompok: counter $inc lintas domain → perlu dilihat tiap kelompok"),
    "business_rules": ("A3", "aturan bisnis/ambang persetujuan (services/_business_rules)", "mengatur ambang approval lintas kelompok"),
    "groups": ("A2", "hierarki grup/brand/outlet = lingkup operasi", None), "brands": ("A2", "hierarki brand", None),
    "outlets": ("A2", "outlet = pusat operasi & dasar lingkup", None), "regions": ("A2", "wilayah harga sourcing", None),
    "items": ("A2", "master bahan/barang (pengadaan & persediaan)", None), "categories": ("A2", "kategori item", None),
    "vendors": ("A2", "master vendor (pengadaan); AP ada di A1", "ap_ledgers.vendor_id menaut ke sini → relasi A1↔A2"),
    "vendor_items": ("A2", "katalog harga vendor", None),
    # sales/HR-ish
    "foc_entries": ("A3", "registri domain 'sales' tetapi kode di services/_hr/foc.py (modul HR)", "AMBIGU: FOC = free-of-charge outlet; dampak ke pendapatan/HPP (A2/A1) namun penulis modul HR"),
    "vouchers": ("A3", "registri 'sales' tetapi kode di services/_hr/voucher.py (voucher karyawan: employee_id,status)", "AMBIGU: bukan voucher loyalti CRM; mirip benefit karyawan"),
    "lb_fund_ledger": ("A3", "registri 'sales' tetapi kode di services/_hr/lb_fund.py (dana LB / service charge)", "AMBIGU: dana LB berkaitan service charge (UU/PP 36/2021) → uang karyawan; ada jurnalnya (A1)"),
    "daily_sales": ("A2", "penjualan harian outlet", "memicu jurnal pendapatan (A1) dan insentif/service charge (A3)"),
    "daily_close_records": ("A2", "tutup harian outlet", None), "petty_cash_transactions": ("A2", "kas kecil outlet", "uang kas — jurnal ke A1"),
    "urgent_purchases": ("A2", "pembelian mendesak outlet", "memicu hutang/jurnal (A1)"),
    "import_batches": ("A2", "Impor Cerdas (penjualan/POS/delivery)", "Impor Cerdas juga mutasi bank (A1) & master"), "import_recipes": ("A2", "resep impor", None),
    "outlet_budgets": ("A2", "anggaran operasional outlet KDO/FDO/BDO (services/_outlet_budget)", "anggaran finansial 'budgets' ada di A1; pemisahan outlet_budgets vs budgets = kasus ambigu"),
    "budget_increase_requests": ("A2", "permintaan tambah anggaran outlet", "alur persetujuan → A3 approvals"),
    "sales_transactions": ("A2", "transaksi penjualan hasil impor", None), "sales_lines": ("A2", "baris penjualan hasil impor", None),
    # procurement/inventory deprecated
    "kdo_bdo_orders": ("A2", "deprecated → purchase_requests", None), "petty_cash": ("A2", "deprecated nama lama", None), "stock_transfers": ("A2", "deprecated nama lama", None),
    "goods_receipts": ("A2", "penerimaan barang (pengadaan) — memicu AP/jurnal", "jurnal GR & ap_ledgers ditulis A1; koleksi dimiliki A2 (owners mencakup services/_finance/)"),
    # finance
    "recon_rules": ("A1", "rekonsiliasi AI", None), "recon_analyses": ("A1", "rekonsiliasi AI", None), "categorization_rules": ("A1", "kategorisasi transaksi", None),
    # hr -> platform
    "job_listings": ("A3", "lowongan (CMS/lowongan)", "registri domain hr"), "job_applications": ("A3", "lamaran (publik)", "registri domain hr; data pribadi pelamar (UU PDP)"),
    "reimbursements": ("A3", "reimburse karyawan (SDM)", "dibayar via cash_bank (A1)"), "employee_advances": ("A3", "kasbon karyawan (SDM)", "uang + jurnal (A1)"),
    "payroll_cycles": ("A3", "payroll (SDM)", "uang + jurnal (A1) + PPh21"), "salary_masters": ("A3", "gaji pokok (SDM)", None),
    "service_charge_periods": ("A3", "service charge (SDM) — dihitung dari daily_sales (A2)", None), "incentive_runs": ("A3", "insentif (SDM)", None), "incentive_schemes": ("A3", "skema insentif", None),
    "leave_requests": ("A3", "cuti", None), "overtime_requests": ("A3", "lembur", None),
    # crm
    "customers": ("A2", "CRM pelanggan/loyalty", "data pribadi pelanggan (UU PDP); ar_customers = pelanggan piutang B2B (A1)"),
    "loyalty_transactions": ("A2", "poin loyalty", None), "rewards": ("A2", "rewards", None), "redemptions": ("A2", "penukaran rewards/voucher", None), "reservations": ("A2", "reservasi", "deposit uang?"),
    # ai
    "pricelist_analyses": ("A2", "AI Purchasing (services/ai_purchasing)", None), "forecast_guard_logs": ("A2", "forecasting (services/forecast_guard_service.py)", None),
    "ocr_receipt_cache": ("A1", "cache OCR struk → jurnal (ai_finance/receipts)", "owners services/ai_ocr_service.py; registri domain ai"),
    "anomaly_events": ("A3", "feed anomali (AI Auditor/detektor)", "AMBIGU: isi anomali menyentuh daily_sales/inventory/AP/jurnal (A1/A2); modul pemilik = _anomaly (platform AI)"),
    "ai_qa_sessions": ("A3", "Q&A eksekutif AI", None),
    # cms
    "brand_menu_items": ("A3", "e-menu publik (CMS)", "AMBIGU: menu & resep/HPP internal = A2 (menu_items,recipes); brand_menu_* = konten website"),
    "brand_menu_categories": ("A3", "e-menu publik (CMS)", None), "brand_menu_pdfs": ("A3", "e-menu publik (CMS)", None),
    # system
    "audit_log": ("A3", "jejak audit (platform)", "ditulis semua kelompok"), "report_schedules": ("A3", "laporan terjadwal (platform)", "isi laporan lintas domain"),
    "report_schedule_runs": ("A3", "riwayat laporan terjadwal", None), "saved_reports": ("A3", "laporan tersimpan", None),
    "digest_subscriptions": ("A3", "digest pemilik", None), "digest_logs": ("A3", "digest pemilik", None),
    "approval_delegations": ("A3", "delegasi persetujuan", None),
}


def coll_group(name):
    if name.endswith("_archive") and name[:-8] in reg.COLLECTIONS:
        g = coll_group(name[:-8])
        return g[0], f"arsip retensi dari {name[:-8]}", g[2]
    c = reg.COLLECTIONS.get(name)
    if c is None:
        return None, "TIDAK TERDAFTAR", "tidak terdaftar di registri — kelompok ditentukan dari penulis"
    if name in COLL_OVR:
        g, why, amb = COLL_OVR[name]
        return g, why, amb
    return BASE[c.domain], f"domain registri '{c.domain}'", None


# --------------------------------------------------------------------------- berkas (router/service/...)
R = [  # (regex path relatif backend, grup, alasan, ambigu)
    (r"^routers/(ar|bank_recon|budget|cash|cash_bank|credit_notes|ebupot|efaktur|finance|fixed_asset|gl_mapping|payment_requests|payment_run_templates|payment_runs|payments|recurring_journals|tax|ai_finance)\.py$", "A1", "modul keuangan", None),
    (r"^routers/(reports|executive|owner)\.py$", "A1", "laporan/dasbor eksekutif — dominan keuangan", "AMBIGU: lintas domain (penjualan, persediaan, SDM); dikelompokkan A1 karena laporan keuangan dominan"),
    (r"^routers/(procurement|inventory|kdo_bdo|market_list|rfq|sourcing|vendor_items|menu_master|daily_sales|daily_close|outlet|outlet_budget|loyalty|rewards|admin_loyalty|crm_analytics|reservations|smart_import|forecasting)\.py$", "A2", "modul operasi", None),
    (r"^routers/(ai_ops)\.py$", "A2", "AI Purchasing + AI Auditor", "AMBIGU: AI Auditor (anomali) menyentuh keuangan; AI Purchasing = A2"),
    (r"^routers/master\.py$", "A2", "CRUD master (13 entitas: groups, brands, outlets, items, categories, vendors, employees, COA, tax_codes, payment_methods, bank_accounts, number_series, regions)", "AMBIGU: master lintas 3 kelompok (COA/pajak/bank=A1; employees/number_series=A3); audit jalur generik sekali"),
    (r"^routers/(bulk_import)\.py$", "A3", "impor Excel massal (data management)", "AMBIGU: menulis master lintas kelompok"),
    (r"^routers/(hr|leave|me|approvals|approval_matrix|admin|admin_ops|auth|notifications|files|uploads|search|system_settings|telegram|whatsapp_bot|ai|ai_agent|ai_automations|ai_knowledge|tour_analytics|user_preferences|data_management|report_schedules|public_content|public_menu|seo|admin_cms|cms_advanced|admin_menu)\.py$", "A3", "SDM/platform/CMS/AI asisten", None),
    (r"^routers/(home|anomalies)\.py$", "A3", "dasbor beranda / feed anomali (platform)", "AMBIGU: menampilkan data lintas domain"),
    (r"^routers/(_admin_cms|_cms_advanced)/", "A3", "CMS website publik", None),
    (r"^routers/__init__\.py$", "A3", "paket", None),
    # services
    (r"^services/(_ar|_bank_recon|_budget|_finance|_journal|_period)/", "A1", "paket keuangan", None),
    (r"^services/(ai_finance)/", "A1", "AI Finance", None),
    (r"^services/(bank_recon_service|balance_sheet_service|budget_service|cash_bank_service|cash_position_service|cashflow_service|credit_note_service|ebupot_service|efaktur_service|finance_service|fixed_asset_service|gl_mapping|gl_mapping_admin|journal_service|payment_request_service|payment_run_templates_service|payment_runs_service|payment_service|recurring_journal_service|tax_service|ai_journal_generator_service|ai_ocr_service|profit_walk_service|reports_excel_finance_service|_reports_excel_finance)\.py$", "A1", "layanan keuangan", None),
    (r"^services/_reports_excel_finance/", "A1", "laporan Excel keuangan", None),
    (r"^services/(ai_variance_service|executive_service|executive_drilldown_service|reports_service|reports_excel_service|excel_reports_service|excel_export_service|reports_analytics_service|owner_digest_service|daily_briefing_service|home_service)\.py$", "A1", "laporan/KPI lintas domain", "AMBIGU: lintas domain, dikelompokkan A1 (keuangan dominan)"),
    (r"^services/(_reports_analytics|_exec_drilldown)/", "A1", "laporan/analitik lintas domain", "AMBIGU: lintas domain"),
    (r"^services/(_outlet_budget|_reservation)/", "A2", "paket operasi outlet/reservasi", None),
    (r"^services/(ai_purchasing|ai_domain)/", "A2", "AI Purchasing / agen domain (persediaan, outlet-HR)", "ai_domain/outlet_hr.py menyentuh SDM (A3)"),
    (r"^services/smart_import/", "A2", "Impor Cerdas (penjualan POS/delivery; juga mutasi bank & master)", "AMBIGU: records.py menulis master & AP/AR opening (A1/A2); bank mutasi → A1"),
    (r"^services/(procurement_service|procurement_workboard_service|rfq_service|sourcing_service|market_list_service|vendor_item_service|vendor_comparison_service|ai_vendor_service|po_pdf_service|inventory_service|inventory_matrix_service|kdo_bdo_service|menu_recipe_service|outlet_service|outlet_budget_service|daily_close_service|customer_service|loyalty_service|reward_service|voucher_service|admin_loyalty_service|forecasting_service|forecast_guard_service|reports_excel_inventory_service|reports_excel_procurement_service|reports_excel_sales_service|excel_import_service)\.py$", "A2", "layanan operasi/CRM", None),
    (r"^services/(_hr|_hr_payroll)/", "A3", "paket SDM", None),
    (r"^services/(hr_service|hr_payroll_service|hr_constants|leave_service|self_service|job_application_service|job_listing_service)\.py$", "A3", "layanan SDM/lowongan", None),
    (r"^services/(_approval|_system_settings|_business_rules|_scheduler|_anomaly)/", "A3", "paket platform", None),
    (r"^services/(ai|ai_steward|ai_audit|wa_bot)/", "A3", "Asisten AI / WA bot / auditor", "ai_audit & _anomaly memeriksa data keuangan & pengadaan (lintas)" ),
    (r"^services/", "A3", "layanan platform (auth, approval, backup, arsip, notifikasi, WA/Telegram/email, pengaturan, log, cache, pencarian, tour, preferensi, scheduler, RBAC, migrasi)", None),
    # core/models/utils
    (r"^core/", "A3", "inti platform (auth, izin, scope, DB, registri, audit)", None),
    (r"^utils/", "A3", "penomoran dokumen (number_series) lintas domain", "AMBIGU: dipakai semua kelompok"),
    (r"^models/(ar|budget|efaktur|fixed_asset|journal|payment_request|tax)\.py$", "A1", "model keuangan", None),
    (r"^models/(customer|loyalty_transaction|market_list|menu|outlet_budget|reservation|reward)\.py$", "A2", "model operasi/CRM", None),
    (r"^models/(hr|leave_request|public_content)\.py$", "A3", "model SDM/CMS", None),
    (r"^models/(master|transactions)\.py$", "A2", "model master/transaksi umum", "AMBIGU: lintas kelompok"),
    (r"^models/", "A3", "model lain", None),
    (r"^repositories/", "A3", "repositori generik (dipakai admin users/roles)", None),
    (r"^server\.py$", "A3", "bootstrap aplikasi", None),
]


def file_group(rel):
    for rx, g, why, amb in R:
        if re.search(rx, rel):
            return g, why, amb
    return None, "tak ada aturan", None


rows = {"routers": {}, "services": {}, "core": {}, "models": {}, "lain": {}}
for rel in sorted(P.mods):
    if rel.startswith("tests/") or rel.startswith("seed/") or rel.startswith("scripts/") or rel.startswith("REPO:"):
        continue
    g, why, amb = file_group(rel)
    k = "routers" if rel.startswith("routers/") else "services" if rel.startswith("services/") else "core" if rel.startswith("core/") else "models" if rel.startswith("models/") else "lain"
    rows[k][rel] = {"kelompok": g, "alasan": why, "ambigu": amb}

# seed & skrip: kelompok mayoritas dari koleksi yang ditulis
coll_to_g = {}
all_colls = set(LIVE["collections"]) | set(reg.COLLECTIONS) | {c for s in WS for c in s["colls"] if not c.startswith("<")}
for c in sorted(all_colls):
    g, why, amb = coll_group(c)
    coll_to_g[c] = {"kelompok": g, "alasan": why, "ambigu": amb}
tool_rows = {}
for rel, m in sorted(P.mods.items()):
    if not (rel.startswith("seed/") or rel.startswith("scripts/") or rel.startswith("REPO:scripts/")):
        continue
    cs = collections.Counter()
    for s in WS:
        if s["file"] == rel:
            for c in s["colls"]:
                if c in coll_to_g and coll_to_g[c]["kelompok"]:
                    cs[coll_to_g[c]["kelompok"]] += 1
    top = cs.most_common()
    tool_rows[rel] = {"kelompok": top[0][0] if top and (len(top) == 1 or top[0][1] > 0.6 * sum(cs.values())) else ("lintas" if top else "tanpa-tulis-db"), "distribusi_tulis": dict(cs)}

# koleksi: tambahkan penulis (app) per kelompok untuk deteksi lintas kelompok
writers = collections.defaultdict(lambda: collections.defaultdict(set))
for s in WS:
    if s["scope"] != "app":
        continue
    g = file_group(s["file"])[0]
    for c in s["colls"]:
        writers[c][g].add(s["file"])
coll_rows = {}
for c in sorted(all_colls):
    info = dict(coll_to_g[c])
    w = writers.get(c, {})
    info["penulis_app_per_kelompok"] = {g: len(f) for g, f in sorted(w.items())}
    info["lintas_kelompok_penulis"] = sorted(g for g in w if g and g != info["kelompok"])
    info["registri_domain"] = reg.COLLECTIONS[c].domain if c in reg.COLLECTIONS else None
    coll_rows[c] = info

# route per kelompok (berdasar berkas handler) & situs tulis
route_g = collections.Counter()
for r in ROUTES:
    f = (r["handler"] or "").split(":")[0]
    route_g[file_group(f)[0]] += 1
site_g = collections.Counter(file_group(s["file"])[0] for s in WS if s["scope"] == "app")
amb_list = [{"jenis": "koleksi", "nama": c, "kelompok": v["kelompok"], "penjelasan": v["ambigu"]} for c, v in coll_rows.items() if v["ambigu"]]
for k in ("routers", "services", "core", "models", "lain"):
    for f, v in rows[k].items():
        if v["ambigu"]:
            amb_list.append({"jenis": k, "nama": f, "kelompok": v["kelompok"], "penjelasan": v["ambigu"]})
unassigned = [f for k in rows for f, v in rows[k].items() if v["kelompok"] is None]
summary = {
    "koleksi_per_kelompok": dict(collections.Counter(v["kelompok"] for v in coll_rows.values())),
    "koleksi_registri_aktif_per_kelompok": dict(collections.Counter(coll_rows[c]["kelompok"] for c in reg.active_names())),
    "berkas_router_per_kelompok": dict(collections.Counter(v["kelompok"] for v in rows["routers"].values())),
    "berkas_service_per_kelompok": dict(collections.Counter(v["kelompok"] for v in rows["services"].values())),
    "route_per_kelompok_by_handler_file": dict(route_g), "situs_tulis_app_per_kelompok_by_file": dict(site_g),
    "berkas_tanpa_kelompok": unassigned,
}
cross = sorted(({"koleksi": c, "kelompok_koleksi": v["kelompok"], "penulis_kelompok_lain": v["lintas_kelompok_penulis"], "penulis_app_per_kelompok": v["penulis_app_per_kelompok"]}
                for c, v in coll_rows.items() if v["lintas_kelompok_penulis"]), key=lambda x: -sum(x["penulis_app_per_kelompok"].values()))
res = {"_meta": {"HEAD": "e89753d", "kelompok": G,
                 "aturan": "Dasar = domain registri core/collections.py (finance→A1; procurement/inventory/sales/crm→A2; hr/web/ai/system→A3; master→A2 kecuali COA/pajak/bank/payment_methods→A1 dan employees/number_series/business_rules→A3) dengan override eksplisit (COLL_OVR di tools/build_domain.py). Berkas: aturan regex pada path (R di build_domain.py), kelompok = modul pemilik fungsi. 'lintas_kelompok_penulis' = kelompok lain yang menulis koleksi itu (indikasi relasi lintas kelompok).",
                 "keterbatasan": "Pengelompokan berkas adalah per-berkas, bukan per-fungsi; router master/reports/executive/home/anomalies dan Impor Cerdas bersifat lintas."},
       "ringkasan": summary, "koleksi": coll_rows, "router": rows["routers"], "service": rows["services"], "core": rows["core"], "models": rows["models"], "lain": rows["lain"],
       "seed_dan_skrip": tool_rows, "kasus_ambigu": amb_list, "koleksi_ditulis_lintas_kelompok": cross}
json.dump(res, open(f"{OUT}/domain_split.json", "w"), ensure_ascii=False, indent=1, default=repr)
print(json.dumps(summary, indent=0, ensure_ascii=False))
print("ambigu", len(amb_list), "lintas", len(cross))
