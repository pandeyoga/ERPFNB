# Inventaris mesin-terbaca FnB Group ERP — ringkasan (HEAD e89753d)

Dibuat oleh skrip AST di `tools/` (lihat §13 untuk reproduksi). Semua angka di bawah dihitung dari berkas JSON di folder ini; bukan penilaian severity.
Berkas: `collections.json`, `write_sites.json`, `status_literals.json`, `routes.json`, `jobs.json`, `domain_split.json`, `matriks_cakupan.csv`, `live.json` (hasil boot harness), `_work/` (antara).

## 1. Angka kunci

| Besaran | Nilai |
|---|---|
| Koleksi disebut kode (nama valid, non-tes) | 155 (+11 nama arsip turunan dinamis `<koleksi>_archive`, tidak dihitung) |
| Terdaftar di `core/collections.py` | 150 (147 aktif, 3 deprecated: kdo_bdo_orders, petty_cash, stock_transfers) |
| TIDAK TERDAFTAR (disebut kode non-tes) | 0 |
| Ada di DB hasil boot (seed snapshot + lifespan) | 145 dari 147 aktif (2 aktif tak muncul saat boot: _cache_kv, recipe_versions) |
| Koleksi aktif BERISI di seed demo | 53 |
| Koleksi aktif KOSONG di seed demo | 94 (termasuk 2 yang tak ada di DB) |
| Situs tulis (scope=app) | 628  — `update_one` 343, `insert_one` 168, `update_many` 45, `find_one_and_update` 34, `delete_many` 16, `insert_many` 13, `delete_one` 7, `bulk_write` 1, `replace_one` 1 |
| Situs tulis seed/script (di luar denominator) | 149 ; tes diabaikan: 217 |
| Route (dari `app.routes` hidup) | 873 objek route / 873 pasangan metode+path (GET 442, POST 323, DELETE 50, PUT 32, PATCH 26); +5 route non-API (docs/openapi/mount uploads) |
| Route ber-path-param | 359 |
| Job scheduler | 17 (+7 `create_task`/`add_task` di kode app, 36 rute publik tanpa login termasuk 2 webhook, 30 seed, 5+31 skrip) |
| `INDEX_FAILURES` setelah boot | 0 |
| Validator `$jsonSchema` | 0 (grep: tidak ada `create_collection`/`collMod`/`validator`; `list_collections` tak diimplementasi mongomock → tak teramati langsung) |
| Transaksi / `start_session` | 0 (grep non-tes: 0 baris; lihat `write_sites.json._meta.bukti_transaksi`) |

### Validasi silang jumlah route
- AST (dekorator `@router|app.<metode>` + `add_api_route`): **873** pasangan; live (`app.routes`, tanpa HEAD): **873**; selisih per berkas: **0**; duplikat metode+path di live: **0**. (Memperkirakan ±867 pada KONTEKS.md; angka sebenarnya 873.)
- Validasi koleksi vs `tests/collection_scan.py`: semua nama koleksi yang dipindai regex ada pada hasil AST, tidak ada nama hanya-di-scan; pemindai itu juga menghasilkan "nama" palsu dari regex/teks di skrip (dibuang dengan filter nama valid).

## 2. Koleksi

- Domain registri tersebar: lihat `collections.json` (`registri.domain`). Pemetaan A1/A2/A3: §9.
- **Koleksi aktif kosong di seed demo (94):** `_cache_kv`, `adjustments`, `ai_actions`, `ai_automation_runs`, `ai_automations`, `ai_feedback`, `ai_files`, `ai_inbox_items`, `ai_knowledge_chunks`, `ai_knowledge_docs`, `ai_memories`, `ai_pins`, `ai_qa_sessions`, `ai_research_notes`, `ai_runs`, `ai_sessions`, `ai_usage`, `ai_user_prefs`, `approval_delegations`, `asset_events`, `attachments`, `bank_recon_rules`, `bank_recon_sessions`, `brand_menu_pdfs`, `budgets`, `cash_vouchers`, `categorization_rules`, `cms_workflow_history`, `content_analytics_daily`, `content_versions`, `credit_notes`, `custom_pages`, `daily_close_records`, `depreciation_entries`, `digest_logs`, `digest_subscriptions`, `ebupot_export_jobs`, `efaktur_export_jobs`, `files`, `foc_entries`, `forecast_guard_logs`, `fund_transfers`, `import_batches`, `import_recipes`, `incentive_runs`, `incentive_schemes`, `job_applications`, `lb_fund_ledger`, `log_entries`, `market_list_prices`, `market_list_quarters`, `media_library`, `menu_items`, `notification_queue`, `notifications`, `ocr_receipt_cache`, `opname_sessions`, `overtime_requests`, `payment_requests`, `payment_run_templates`, `payment_runs`, `price_periods`, `pricelist_analyses`, `purchase_history`, `recipe_versions`, `recipes`, `recon_analyses`, `recon_rules`, `recurring_journals`, `redemptions`, `refresh_tokens`, `regions`, `reimbursements`, `report_schedule_runs`, `report_schedules`, `rfqs`, `sales_lines`, `sales_transactions`, `saved_reports`, `scheduler_locks`, `scheduler_runs`, `seo_settings`, `stock_locks`, `supplier_prices`, `system_configs`, `tour_analytics_events`, `urgent_purchases`, `user_preferences`, `vendor_item_price_history`, `vendor_items`, `vouchers`, `wa_links`, `wa_messages`, `withholding_transactions`. Konsekuensi untuk subagen lain: eksperimen dinamis pada koleksi ini harus menyiapkan data sendiri; "seed demo" bukan cermin produksi.
- **Koleksi tanpa index unik bisnis** (di DB boot; unik `doc_no` dihitung sebagai bisnis): **99** dari 145. Bila `doc_no` TIDAK dihitung: **116**.
  - Koleksi uang/legal di antaranya (27): `ap_ledgers`, `ar_customers`, `ar_invoices`, `ar_receipts`, `asset_events`, `audit_log`, `bank_recon_rules`, `bank_recon_sessions`, `budget_increase_requests`, `budgets`, `cash_balance_snapshots`, `depreciation_entries`, `ebupot_export_jobs`, `efaktur_export_jobs`, `fixed_assets`, `incentive_runs`, `inventory_movements`, `lb_fund_ledger`, `payment_run_templates`, `petty_cash_transactions`, `recurring_journals`, `redemptions`, `reservations`, `sales_lines`, `sales_transactions`, `vouchers`, `withholding_transactions`
  - Koleksi uang/legal tanpa unik selain `id` & `doc_no`: `adjustments`, `ap_ledgers`, `ar_customers`, `ar_invoices`, `ar_receipts`, `asset_events`, `audit_log`, `bank_recon_rules`, `bank_recon_sessions`, `budget_increase_requests`, `budgets`, `cash_balance_snapshots`, `cash_vouchers`, `credit_notes`, `depreciation_entries`, `ebupot_export_jobs`, `efaktur_export_jobs`, `employee_advances`, `fixed_assets`, `foc_entries`, `fund_transfers`, `goods_receipts`, `incentive_runs`, `inventory_movements`, `lb_fund_ledger`, `leave_requests`, `opname_sessions`, `overtime_requests`, `payment_requests`, `payment_run_templates`, `payment_runs`, `petty_cash_transactions`, `purchase_orders`, `purchase_requests`, `recurring_journals`, `redemptions`, `reimbursements`, `reservations`, `sales_lines`, `sales_transactions`, `transfers`, `urgent_purchases`, `vouchers`, `withholding_transactions`
  - Definisi "uang/legal" = daftar eksplisit (`UANG_LEGAL` di `tools/build_collections.py`); itu penilaian inventaris, bisa diperdebatkan.
  - Catatan: unik bisnis bisa ditegakkan di kode (cek `find_one` sebelum insert) — itu TIDAK terlihat di sini; angka hanya melihat index.
- Tanpa index unik `id` di boot: `ocr_receipt_cache`, `scheduler_locks` (`scheduler_locks` memakai `_id`; `ocr_receipt_cache` unik `image_hash`).
- Koleksi yang menulis `doc_no` tetapi tak punya index unik `doc_no` di boot: `daily_sales`, `incentive_runs`, `service_charge_periods` (field `doc_no` diamati di dokumen insert; mungkin ada nomor lain yang dipakai sebagai kunci dokumen).
- Index deklarasi ≠ aktual (setelah boot): 3 koleksi: `_cache_kv` deklarasi-tak-aktual=[[['expires_at', 1], {'unique': False}], [['key', 1], {'unique': True}]]; `ai_qa_sessions` deklarasi-tak-aktual=[[['expires_at', 1], {'unique': False}], [['session_id', 1], {'unique': False}]]; `system_settings` deklarasi-tak-aktual=[[['key', 1], {'unique': True}]]. Deklarasi diperoleh dengan **mengeksekusi** `core.db.ensure_indexes` pada DB perekam (`tools/declared_indexes.py`: 276 index pada 145 koleksi) ditambah parsing statis `create_index`/`_unique_or_warn` di luar `core/db.py`. Selisih = index yang hanya dibuat saat modul pemiliknya dipanggil (lazy), bukan saat boot.

## 3. Situs tulis (scope=app, N=628)

| Atribut | Jumlah |
|---|---|
| Filter memuat lingkup outlet/brand (kunci) | 3 (0.5%) |
| `lingkup_ada` (kunci di filter ATAU helper lingkup di fungsi ATAU spread/fungsi ber-nama scope) | 25 (4.0%); dari 447 situs update/delete/bulk: 18 (4.0%) |
| Pemilik (user_id/employee_id/… di filter, atau cek pemilik inline) | 51 (8.1%) |
| Insert yang dokumennya MEMBAWA outlet_id/brand_id | 60 (33.1%) dari 181 insert |
| CAS (status/state/version/updated_at di filter) | 51 (8.1%); dari 447 update/delete/bulk: 51 (11.4%) |
| Update/delete dengan guard operator di filter (`$gte`,`$ne`,`$in`…) | 36 (8.1%) |
| Update yang membaca koleksi sama lebih dulu di fungsi yang sama TANPA CAS (pola baca-ubah-tulis) | 197 dari 447 |
| Dokumen dibangun dari model Pydantic | 8 (1.3%) (insert/replace: 6 dari 181) |
| Di dalam transaksi / `start_session` | 0 (0 (0.0%)) — bukti grep §1 |
| `upsert=True` | 26 |
| Hapus keras (`delete_*`) | 23 (tooling admin/retensi/cache: lihat `write_sites.json`; hapus pada koleksi uang/legal: [('services/credit_note_service.py:386', 'inventory_movements'), ('services/loyalty_service.py:66', 'loyalty_transactions'), ('services/procurement_service.py:588', 'goods_receipts'), ('services/procurement_service.py:589', 'inventory_movements'), ('services/procurement_service.py:590', 'ap_ledgers')]) |
| `$inc` (counter/saldo) | 32 situs; koleksi: `ai_sessions`, `ap_ledgers`, `ar_invoices`, `bank_recon_rules`, `categorization_rules`, `content_analytics_daily`, `customers`, `goods_receipts`, `import_recipes`, `number_series`, `ocr_receipt_cache`, `recon_rules`, `rewards`, `system_settings`, `vendor_items`, `wa_links` |
| Koleksi dinamis/tak pasti (kandidat) | 33 (13 sudah diverifikasi manual → `manual-terverifikasi`; sisanya kandidat loop/dict) |
| `perlu_baca_manual` | 98 (15.6%) |

Heuristik dan keterbatasan (jujur):
- **Lingkup** adalah angka paling lemah: banyak penulisan memakai filter `{id}` setelah pembacaan ber-lingkup di fungsi lain/handler (`_load_scoped`, `enforce_outlet_scope`) → tidak terlihat sebagai "lingkup" di situs tulis (false negative besar untuk `lingkup_ada`). Sebaliknya helper bernama mirip `scope` yang tak benar-benar membatasi akan terhitung (false positive). Gunakan kolom ini sebagai daftar tilik, bukan temuan.
- **CAS** hanya mengenali kunci di filter; cek `if doc["status"] != "x"` lalu tulis tanpa status di filter terhitung TIDAK-CAS (itulah pola baca-ubah-tulis di baris tabel).
- **Kunci tulis** dilacak statis dari literal dict, mutasi `x["k"]=`, `update()`, `setdefault`, fungsi pembantu 1 tingkat, dan field model; body `payload`/`data` dari klien dicatat sebagai tak lengkap (`tulis_lengkap=false`, 76 situs).
- **Model**: `dari_model` memberi tahu dokumen berasal dari model; mayoritas tulisan memakai dict tangan atau `payload: dict = Body(...)` (tanpa model) — lihat `route.body` di routes.json.
- **Koleksi** diselesaikan lewat: atribut/subscript/`getattr`/alias lokal/loop/parameter (call-site yang terbukti memanggil fungsi itu)/fungsi pembantu. Tidak terlihat: koleksi yang diambil dari atribut objek (`self.col`, kecuali `Repo`) dan nama dari data runtime.
- Situs tulis tak terhitung bila memakai operasi non-standar (mis. `aggregate` dengan `$out/$merge`, atau `create_index` — bukan data); pencarian `$out`/`$merge`: 2 kemunculan di kode non-tes.

## 4. Route (873)

| Jenis auth | Jumlah |
|---|---|
| izin | 724 |
| login-saja | 96 |
| publik | 36 |
| peran | 9 |
| pelanggan-loyalty | 8 |

- `izin` = `require_perm` (semua izin) 556 / `require_any_perm` (salah satu) 168; `peran` = `require_role` (9 route; lihat routes.json); `pelanggan-loyalty` = `get_current_customer` (token pelanggan portal loyalty); `login-saja` = hanya `current_user` (42 dari 96 memakai metode non-GET).
- Dependensi tingkat aplikasi: `brand_scope` — hanya menyempitkan konteks brand per request (core/scope.py), TIDAK memberlakukan akses.
- Middleware: BaseHTTPMiddleware, SelectiveGZipMiddleware, SecurityHeadersMiddleware, RequestIDMiddleware, RateLimitMiddleware, CORSMiddleware.
- **Rute publik tanpa login (36)**:

| Metode | Path | Jenis | Handler | Kata verifikasi manual terdeteksi |
|---|---|---|---|---|
| GET | `/api/files/{path:path}` | lain-publik | routers/files.py:12 | - |
| GET | `/api/auth/login-options` | auth(login/refresh/logout) | routers/auth.py:42 | - |
| POST | `/api/auth/login` | auth(login/refresh/logout) | routers/auth.py:49 | - |
| POST | `/api/auth/refresh` | auth(login/refresh/logout) | routers/auth.py:56 | - |
| POST | `/api/loyalty/register` | portal-loyalty (pelanggan) | routers/loyalty.py:124 | - |
| POST | `/api/loyalty/login` | portal-loyalty (pelanggan) | routers/loyalty.py:148 | - |
| POST | `/api/loyalty/logout` | portal-loyalty (pelanggan) | routers/loyalty.py:170 | - |
| POST | `/api/loyalty/login-phone` | portal-loyalty (pelanggan) | routers/loyalty.py:181 | - |
| GET | `/api/loyalty/rewards` | portal-loyalty (pelanggan) | routers/rewards.py:27 | - |
| GET | `/api/loyalty/rewards/{reward_id}` | portal-loyalty (pelanggan) | routers/rewards.py:40 | - |
| GET | `/api/seo/public` | lain-publik | routers/seo.py:98 | - |
| POST | `/api/wa/webhook` | webhook | routers/whatsapp_bot.py:20 | compare_digest,hmac,secret,webhook_secret |
| POST | `/api/telegram/webhook` | webhook | routers/telegram.py:20 | secret,webhook_secret |
| POST | `/api/public/analytics/track` | portal-publik (CMS/menu/lamaran/reservasi) | routers/public_content.py:61 | - |
| GET | `/api/public/pages` | portal-publik (CMS/menu/lamaran/reservasi) | routers/public_content.py:88 | - |
| GET | `/api/public/pages/{slug}` | portal-publik (CMS/menu/lamaran/reservasi) | routers/public_content.py:99 | - |
| GET | `/api/public/brands` | portal-publik (CMS/menu/lamaran/reservasi) | routers/public_content.py:116 | - |
| GET | `/api/public/brands/{brand_id}` | portal-publik (CMS/menu/lamaran/reservasi) | routers/public_content.py:127 | - |
| GET | `/api/public/outlets` | portal-publik (CMS/menu/lamaran/reservasi) | routers/public_content.py:140 | - |
| GET | `/api/public/news` | portal-publik (CMS/menu/lamaran/reservasi) | routers/public_content.py:173 | - |
| GET | `/api/public/news/{news_id}` | portal-publik (CMS/menu/lamaran/reservasi) | routers/public_content.py:188 | - |
| GET | `/api/public/menu` | portal-publik (CMS/menu/lamaran/reservasi) | routers/public_content.py:206 | - |
| GET | `/api/public/brands/{brand_id}/instagram` | portal-publik (CMS/menu/lamaran/reservasi) | routers/public_content.py:229 | - |
| GET | `/api/public/instagram/all` | portal-publik (CMS/menu/lamaran/reservasi) | routers/public_content.py:244 | - |
| GET | `/api/public/jobs` | portal-publik (CMS/menu/lamaran/reservasi) | routers/public_content.py:254 | - |
| POST | `/api/public/jobs/apply` | portal-publik (CMS/menu/lamaran/reservasi) | routers/public_content.py:279 | - |
| POST | `/api/admin/cms/analytics/track` | lain-publik | routers/_cms_advanced/analytics.py:19 | - |
| POST | `/api/public/reservations` | portal-publik (CMS/menu/lamaran/reservasi) | routers/reservations.py:39 | - |
| GET | `/api/public/menu/brands/{brand_slug}/items` | portal-publik (CMS/menu/lamaran/reservasi) | routers/public_menu.py:36 | - |
| GET | `/api/public/menu/brands/{brand_slug}/categories` | portal-publik (CMS/menu/lamaran/reservasi) | routers/public_menu.py:85 | - |
| GET | `/api/public/menu/brands/{brand_slug}/pdf` | portal-publik (CMS/menu/lamaran/reservasi) | routers/public_menu.py:114 | - |
| GET | `/api/public/menu/uploads/menu_images/{filename}` | portal-publik (CMS/menu/lamaran/reservasi) | routers/public_menu.py:148 | - |
| GET | `/api/public/menu/uploads/menu_pdfs/{filename}` | portal-publik (CMS/menu/lamaran/reservasi) | routers/public_menu.py:158 | - |
| GET | `/api/health` | health | server.py:348 | - |
| GET | `/api/` | lain-publik | server.py:360 | - |
| POST | `/api/errors/client` | lain-publik | server.py:365 | - |

### Route by-id tanpa lingkup (heuristik)
- Route ber-path-param: 359. Dengan by-id lookup terdeteksi: 299; **tak terdeteksi (perlu baca manual): 60**.
- **Terdeteksi by-id TANPA lingkup/pemilik** (tidak ada kunci outlet/brand/pemilik di filter, tidak ada helper lingkup di handler/rantai, tidak ada perbandingan inline): **234** route; di antaranya pada koleksi yang dokumennya membawa outlet_id/brand_id/user_id/employee_id: **210**. Bila hanya kriteria "formal" (tanpa menghitung cek inline): 263.
- Per koleksi (bertenant): ar_invoices=20, budgets=19, payment_requests=19, purchase_orders=19, leave_requests=18, employee_advances=17, transfers=15, adjustments=14, purchase_requests=14, bank_recon_sessions=14, business_rules=8, public_news=8, fixed_assets=7, public_outlets=7, public_menu_items=7, rfqs=7, cash_vouchers=6, fund_transfers=6, payroll_cycles=5, recurring_journals=5, menu_items=5, payment_runs=5, report_schedules=5, credit_notes=4, roles=4.
- Daftar lengkap 210 route (bertenant) di bawah; seluruh 234 ada di `routes.json` (`heuristik_byid_tanpa_lingkup`) dan `matriks_cakupan.csv`.
- **Keterbatasan:** (1) pelacakan taint parameter → panggilan → fungsi kedalaman ≤3; panggilan lewat objek/metode tak terselesaikan tak terlihat → false negative "tak terdeteksi". (2) Banyak koleksi finance/master sengaja tingkat Group (tanpa outlet) — "tanpa lingkup" bukan berarti cacat; kolom `koleksi_bertenant` mempersempit. (3) False positive nyata: `/api/me/payslips/{cycle_id}` ditandai karena `payroll_cycles` dibaca by-id, padahal slip dipilih per `employee_id` milik pengguna di dalam dokumen (pemilik ditegakkan lewat parameter `employee_id`, bukan filter) — lihat sampel §12. (4) Cek akses di dependency khusus (selain `require_perm`) tidak dikenali.

- GET `/api/inventory/adjustments/{id_}/approval-state` [login-saja] → adjustments (routers/inventory.py:127)
- POST `/api/budget/budgets/{budget_id}/approve` [izin] → adjustments,ar_invoices,budgets,employee_advances,leave_requests,payment_requests,purchase_orders,purchase_requests,transfers (routers/budget.py:131)
- POST `/api/budget/budgets/{budget_id}/reject` [izin] → adjustments,ar_invoices,budgets,employee_advances,leave_requests,payment_requests,purchase_orders,purchase_requests,transfers (routers/budget.py:144)
- POST `/api/finance/payments/{pay_id}/approve` [login-saja] → adjustments,ar_invoices,budgets,employee_advances,leave_requests,payment_requests,purchase_orders,purchase_requests,transfers (routers/payments.py:65)
- POST `/api/finance/payments/{pay_id}/reject` [login-saja] → adjustments,ar_invoices,budgets,employee_advances,leave_requests,payment_requests,purchase_orders,purchase_requests,transfers (routers/payments.py:73)
- POST `/api/hr/advances/{adv_id}/reject` [izin] → adjustments,ar_invoices,budgets,employee_advances,leave_requests,payment_requests,purchase_orders,purchase_requests,transfers (routers/hr.py:114)
- POST `/api/hr/leaves/{leave_id}/approve` [izin] → adjustments,ar_invoices,budgets,employee_advances,leave_requests,payment_requests,purchase_orders,purchase_requests,transfers (routers/leave.py:119)
- POST `/api/hr/leaves/{leave_id}/reject` [izin] → adjustments,ar_invoices,budgets,employee_advances,leave_requests,payment_requests,purchase_orders,purchase_requests,transfers (routers/leave.py:131)
- POST `/api/inventory/adjustments/{id_}/approve` [login-saja] → adjustments,ar_invoices,budgets,employee_advances,leave_requests,payment_requests,purchase_orders,purchase_requests,transfers (routers/inventory.py:112)
- POST `/api/inventory/adjustments/{id_}/reject` [login-saja] → adjustments,ar_invoices,budgets,employee_advances,leave_requests,payment_requests,purchase_orders,purchase_requests,transfers (routers/inventory.py:120)
- POST `/api/procurement/pos/{id_}/approve` [login-saja] → adjustments,ar_invoices,budgets,employee_advances,leave_requests,payment_requests,purchase_orders,purchase_requests,transfers (routers/procurement.py:171)
- POST `/api/procurement/pos/{id_}/reject` [login-saja] → adjustments,ar_invoices,budgets,employee_advances,leave_requests,payment_requests,purchase_orders,purchase_requests,transfers (routers/procurement.py:179)
- POST `/api/procurement/prs/{id_}/approve` [login-saja] → adjustments,ar_invoices,budgets,employee_advances,leave_requests,payment_requests,purchase_orders,purchase_requests,transfers (routers/procurement.py:72)
- POST `/api/procurement/prs/{id_}/reject` [login-saja] → adjustments,ar_invoices,budgets,employee_advances,leave_requests,payment_requests,purchase_orders,purchase_requests,transfers (routers/procurement.py:80)
- GET `/api/ai/knowledge/docs/{doc_id}` [izin] → ai_knowledge_docs (routers/ai_knowledge.py:52)
- DELETE `/api/ai/knowledge/docs/{doc_id}` [izin] → ai_knowledge_docs (routers/ai_knowledge.py:57)
- GET `/api/anomalies/{anomaly_id}` [izin] → anomaly_events (routers/anomalies.py:228)
- POST `/api/anomalies/{anomaly_id}/triage` [izin] → anomaly_events (routers/anomalies.py:239)
- DELETE `/api/approvals/delegations/{delegation_id}` [login-saja] → approval_delegations (routers/approvals.py:212)
- GET `/api/ar/customers/{customer_id}` [izin] → ar_customers (routers/ar.py:73)
- PUT `/api/ar/customers/{customer_id}` [izin] → ar_customers (routers/ar.py:98)
- GET `/api/ar/invoices/{invoice_id}` [izin] → ar_invoices (routers/ar.py:152)
- PUT `/api/ar/invoices/{invoice_id}` [izin] → ar_invoices (routers/ar.py:164)
- POST `/api/ar/invoices/{invoice_id}/pdf` [izin] → ar_invoices (routers/ar.py:192)
- POST `/api/ar/invoices/{invoice_id}/receipt` [izin] → ar_invoices (routers/ar.py:247)
- POST `/api/ar/invoices/{invoice_id}/remind` [izin] → ar_invoices (routers/ar.py:213)
- POST `/api/ar/invoices/{invoice_id}/send` [izin] → ar_invoices (routers/ar.py:180)
- POST `/api/ar/invoices/{invoice_id}/write-off` [izin] → ar_invoices (routers/ar.py:276)
- DELETE `/api/uploads/{file_id}` [login-saja] → attachments (routers/uploads.py:66)
- PATCH `/api/finance/cash-bank/accounts/{account_id}` [izin] → bank_accounts (routers/cash_bank.py:40)
- PATCH `/api/finance/bank-recon/rules/{rule_id}` [izin] → bank_recon_rules (routers/bank_recon.py:188)
- DELETE `/api/finance/bank-recon/rules/{rule_id}` [izin] → bank_recon_rules (routers/bank_recon.py:195)
- POST `/api/ai/finance/recon/{session_id}/analyze` [izin] → bank_recon_sessions (routers/ai_finance.py:25)
- GET `/api/finance/bank-recon/sessions/{session_id}` [izin] → bank_recon_sessions (routers/bank_recon.py:18)
- POST `/api/finance/bank-recon/sessions/{session_id}/apply-rules` [izin] → bank_recon_sessions (routers/bank_recon.py:202)
- POST `/api/finance/bank-recon/sessions/{session_id}/auto-match` [izin] → bank_recon_sessions (routers/bank_recon.py:46)
- POST `/api/finance/bank-recon/sessions/{session_id}/bulk-auto-accept` [izin] → bank_recon_sessions (routers/bank_recon.py:132)
- POST `/api/finance/bank-recon/sessions/{session_id}/commit` [izin] → bank_recon_sessions (routers/bank_recon.py:79)
- GET `/api/finance/bank-recon/sessions/{session_id}/export-csv` [izin] → bank_recon_sessions (routers/bank_recon.py:144)
- POST `/api/finance/bank-recon/sessions/{session_id}/reverse-commit` [izin] → bank_recon_sessions (routers/bank_recon.py:87)
- GET `/api/finance/bank-recon/sessions/{session_id}/rows/{row_id}/candidates` [izin] → bank_recon_sessions (routers/bank_recon.py:52)
- POST `/api/finance/bank-recon/sessions/{session_id}/rows/{row_id}/exception` [izin] → bank_recon_sessions (routers/bank_recon.py:120)
- POST `/api/finance/bank-recon/sessions/{session_id}/rows/{row_id}/match` [izin] → bank_recon_sessions (routers/bank_recon.py:60)
- POST `/api/finance/bank-recon/sessions/{session_id}/rows/{row_id}/unmatch` [izin] → bank_recon_sessions (routers/bank_recon.py:73)
- GET `/api/finance/bank-recon/sessions/{session_id}/summary` [izin] → bank_recon_sessions (routers/bank_recon.py:111)
- POST `/api/ai/finance/recon/{session_id}/apply` [izin] → bank_recon_sessions,recon_analyses (routers/ai_finance.py:31)
- PUT `/api/admin/cms/brands/{brand_id}/instagram/{post_id}` [izin] → brand_instagram_posts (routers/_admin_cms/instagram.py:89)
- DELETE `/api/admin/cms/brands/{brand_id}/instagram/{post_id}` [izin] → brand_instagram_posts (routers/_admin_cms/instagram.py:111)
- PATCH `/api/admin/cms/brands/{brand_id}/instagram/{post_id}/pin` [izin] → brand_instagram_posts (routers/_admin_cms/instagram.py:130)
- PUT `/api/admin/cms/menu/categories/{category_id}` [izin] → brand_menu_categories (routers/admin_menu.py:212)
- DELETE `/api/admin/cms/menu/categories/{category_id}` [izin] → brand_menu_categories (routers/admin_menu.py:237)
- GET `/api/admin/cms/menu/items/{item_id}` [izin] → brand_menu_items (routers/admin_menu.py:287)
- PUT `/api/admin/cms/menu/items/{item_id}` [izin] → brand_menu_items (routers/admin_menu.py:329)
- DELETE `/api/admin/cms/menu/items/{item_id}` [izin] → brand_menu_items (routers/admin_menu.py:354)
- DELETE `/api/admin/cms/menu/pdfs/{pdf_id}` [izin] → brand_menu_pdfs (routers/admin_menu.py:159)
- POST `/api/outlet-budget/increase-requests/{req_id}/approve` [izin] → budget_increase_requests (routers/outlet_budget.py:183)
- POST `/api/outlet-budget/increase-requests/{req_id}/reject` [izin] → budget_increase_requests (routers/outlet_budget.py:196)
- GET `/api/budget/budgets/{budget_id}` [izin] → budgets (routers/budget.py:79)
- PUT `/api/budget/budgets/{budget_id}` [izin] → budgets (routers/budget.py:91)
- DELETE `/api/budget/budgets/{budget_id}` [izin] → budgets (routers/budget.py:104)
- POST `/api/budget/budgets/{budget_id}/lock` [izin] → budgets (routers/budget.py:163)
- POST `/api/budget/budgets/{budget_id}/submit` [izin] → budgets (routers/budget.py:118)
- POST `/api/budget/budgets/{budget_id}/unlock` [izin] → budgets (routers/budget.py:176)
- DELETE `/api/admin/approval-matrix/workflows/{workflow_id}` [izin] → business_rules (routers/approval_matrix.py:235)
- GET `/api/admin/business-rules/{rule_id}` [login-saja] → business_rules (routers/admin.py:589)
- PATCH `/api/admin/business-rules/{rule_id}` [login-saja] → business_rules (routers/admin.py:618)
- DELETE `/api/admin/business-rules/{rule_id}` [login-saja] → business_rules (routers/admin.py:690)
- POST `/api/admin/business-rules/{rule_id}/activate` [login-saja] → business_rules (routers/admin.py:673)
- POST `/api/admin/business-rules/{rule_id}/archive` [login-saja] → business_rules (routers/admin.py:655)
- POST `/api/admin/business-rules/{rule_id}/duplicate` [login-saja] → business_rules (routers/admin.py:637)
- DELETE `/api/anomalies/thresholds/{rule_id}` [izin] → business_rules (routers/anomalies.py:182)
- POST `/api/finance/cash-bank/transfers/{tid}/approve` [izin] → cash_vouchers,fund_transfers (routers/cash_bank.py:103)
- POST `/api/finance/cash-bank/transfers/{tid}/reject` [izin] → cash_vouchers,fund_transfers (routers/cash_bank.py:109)
- GET `/api/finance/cash-bank/vouchers/{vid}` [izin] → cash_vouchers,fund_transfers (routers/cash_bank.py:54)
- POST `/api/finance/cash-bank/vouchers/{vid}/approve` [izin] → cash_vouchers,fund_transfers (routers/cash_bank.py:72)
- POST `/api/finance/cash-bank/vouchers/{vid}/reject` [izin] → cash_vouchers,fund_transfers (routers/cash_bank.py:78)
- POST `/api/finance/cash-bank/vouchers/{vid}/submit` [izin] → cash_vouchers,fund_transfers (routers/cash_bank.py:66)
- GET `/api/finance/credit-notes/{nid}` [izin] → credit_notes (routers/credit_notes.py:47)
- POST `/api/finance/credit-notes/{nid}/approve` [izin] → credit_notes (routers/credit_notes.py:65)
- POST `/api/finance/credit-notes/{nid}/reject` [izin] → credit_notes (routers/credit_notes.py:71)
- POST `/api/finance/credit-notes/{nid}/submit` [izin] → credit_notes (routers/credit_notes.py:59)
- GET `/api/admin/cms/pages/{page_id}` [izin] → custom_pages (routers/_cms_advanced/pages.py:74)
- PUT `/api/admin/cms/pages/{page_id}` [izin] → custom_pages (routers/_cms_advanced/pages.py:87)
- DELETE `/api/admin/cms/pages/{page_id}` [izin] → custom_pages (routers/_cms_advanced/pages.py:117)
- GET `/api/public/pages/{slug}` [publik] → custom_pages (routers/public_content.py:99)
- POST `/api/outlet/daily-close/{record_id}/reopen` [login-saja] → daily_close_records (routers/daily_close.py:67)
- GET `/api/efaktur/exports/{export_id}` [izin] → efaktur_export_jobs (routers/efaktur.py:84)
- GET `/api/hr/advances/{adv_id}` [izin] → employee_advances (routers/hr.py:89)
- GET `/api/hr/advances/{adv_id}/approval-state` [login-saja] → employee_advances (routers/hr.py:121)
- POST `/api/hr/advances/{adv_id}/installments/{period}/mark-paid` [izin] → employee_advances (routers/hr.py:126)
- POST `/api/hr/advances/{adv_id}/submit` [izin] → employee_advances (routers/hr.py:101)
- GET `/api/hr/salary-master/{employee_id}` [izin] → employees (routers/hr.py:374)
- PUT `/api/hr/salary-master/{employee_id}` [izin] → employees (routers/hr.py:380)
- GET `/api/assets/{asset_id}` [izin] → fixed_assets (routers/fixed_asset.py:105)
- PUT `/api/assets/{asset_id}` [izin] → fixed_assets (routers/fixed_asset.py:117)
- DELETE `/api/assets/{asset_id}` [izin] → fixed_assets (routers/fixed_asset.py:130)
- POST `/api/assets/{asset_id}/depreciation/post` [izin] → fixed_assets (routers/fixed_asset.py:154)
- POST `/api/assets/{asset_id}/dispose` [izin] → fixed_assets (routers/fixed_asset.py:179)
- POST `/api/assets/{asset_id}/revalue` [izin] → fixed_assets (routers/fixed_asset.py:207)
- GET `/api/assets/{asset_id}/schedule` [izin] → fixed_assets (routers/fixed_asset.py:140)
- DELETE `/api/imports/recipes/{recipe_id}` [izin] → import_recipes (routers/smart_import.py:57)
- GET `/api/hr/incentive-runs/{run_id}` [izin] → incentive_runs (routers/hr.py:207)
- POST `/api/hr/incentive-runs/{run_id}/approve` [izin] → incentive_runs (routers/hr.py:219)
- POST `/api/hr/incentive-runs/{run_id}/post` [izin] → incentive_runs (routers/hr.py:225)
- POST `/api/market-list/items/{item_id}/approve` [izin] → items (routers/market_list.py:107)
- GET `/api/market-list/items/{item_id}/ref-price` [izin] → items (routers/market_list.py:82)
- GET `/api/market-list/items/{item_id}/vendors` [izin] → items (routers/market_list.py:94)
- GET `/api/vendor-items/item/{item_id}` [izin] → items (routers/vendor_items.py:29)
- PUT `/api/admin/cms/jobs/{job_id}` [izin] → job_listings (routers/_admin_cms/uploads.py:178)
- DELETE `/api/admin/cms/jobs/{job_id}` [izin] → job_listings (routers/_admin_cms/uploads.py:205)
- PATCH `/api/hr/job-listings/{job_id}` [izin] → job_listings (routers/hr.py:545)
- POST `/api/finance/journals/{je_id}/reverse` [izin] → journal_entries (routers/finance.py:75)
- GET `/api/hr/leaves/{leave_id}` [login-saja] → leave_requests (routers/leave.py:86)
- PATCH `/api/hr/leaves/{leave_id}` [login-saja] → leave_requests (routers/leave.py:95)
- DELETE `/api/hr/leaves/{leave_id}` [login-saja] → leave_requests (routers/leave.py:101)
- POST `/api/hr/leaves/{leave_id}/cancel` [login-saja] → leave_requests (routers/leave.py:113)
- POST `/api/hr/leaves/{leave_id}/submit` [login-saja] → leave_requests (routers/leave.py:107)
- POST `/api/market-list/quarters/{quarter_id}/activate` [izin] → market_list_quarters (routers/market_list.py:40)
- PUT `/api/admin/cms/media/{media_id}` [izin] → media_library (routers/_cms_advanced/media.py:179)
- DELETE `/api/admin/cms/media/{media_id}` [izin] → media_library (routers/_cms_advanced/media.py:197)
- PATCH `/api/menu/items/{item_id}` [izin] → menu_items (routers/menu_master.py:67)
- DELETE `/api/menu/items/{item_id}` [izin] → menu_items (routers/menu_master.py:119)
- POST `/api/menu/items/{item_id}/merge` [izin] → menu_items (routers/menu_master.py:95)
- GET `/api/menu/items/{item_id}/recipe` [izin] → menu_items (routers/menu_master.py:144)
- PUT `/api/menu/items/{item_id}/recipe` [izin] → menu_items (routers/menu_master.py:150)
- POST `/api/ai/opname/{session_id}/explain-variance` [izin] → opname_sessions (routers/ai.py:158)
- PATCH `/api/inventory/opname/{id_}/lines` [izin] → opname_sessions (routers/inventory.py:161)
- POST `/api/inventory/opname/{id_}/submit` [izin] → opname_sessions (routers/inventory.py:168)
- DELETE `/api/outlet-budget/budgets/{budget_id}` [izin] → outlet_budgets (routers/outlet_budget.py:90)
- POST `/api/admin/bulk-import/commit/{entity_type}` [izin] → outlets (routers/bulk_import.py:117)
- GET `/api/finance/payment-requests/{pr_id}` [izin] → payment_requests (routers/payment_requests.py:55)
- GET `/api/finance/payments/{pay_id}` [izin] → payment_requests (routers/payments.py:42)
- PATCH `/api/finance/payments/{pay_id}` [izin] → payment_requests (routers/payments.py:53)
- POST `/api/finance/payments/{pay_id}/cancel` [izin] → payment_requests (routers/payments.py:87)
- POST `/api/finance/payments/{pay_id}/mark-paid` [izin] → payment_requests (routers/payments.py:81)
- POST `/api/finance/payments/{pay_id}/submit` [izin] → payment_requests (routers/payments.py:59)
- GET `/api/finance/payment-run-templates/{tmpl_id}` [izin] → payment_run_templates (routers/payment_run_templates.py:34)
- PATCH `/api/finance/payment-run-templates/{tmpl_id}` [izin] → payment_run_templates (routers/payment_run_templates.py:40)
- DELETE `/api/finance/payment-run-templates/{tmpl_id}` [izin] → payment_run_templates (routers/payment_run_templates.py:50)
- POST `/api/finance/payment-run-templates/{tmpl_id}/apply` [izin] → payment_run_templates (routers/payment_run_templates.py:59)
- GET `/api/finance/payment-runs/{run_id}` [izin] → payment_runs (routers/payment_runs.py:48)
- PATCH `/api/finance/payment-runs/{run_id}` [izin] → payment_runs (routers/payment_runs.py:57)
- POST `/api/finance/payment-runs/{run_id}/cancel` [izin] → payment_runs (routers/payment_runs.py:88)
- POST `/api/finance/payment-runs/{run_id}/confirm` [izin] → payment_runs (routers/payment_runs.py:67)
- POST `/api/finance/payment-runs/{run_id}/post` [izin] → payment_runs (routers/payment_runs.py:77)
- GET `/api/hr/payroll/{cycle_id}/payslip/{employee_id}` [izin] → payroll_cycles (routers/hr.py:398)
- GET `/api/hr/payroll/{p_id}` [izin] → payroll_cycles (routers/hr.py:329)
- POST `/api/hr/payroll/{p_id}/cancel` [izin] → payroll_cycles (routers/hr.py:353)
- POST `/api/hr/payroll/{p_id}/post` [izin] → payroll_cycles (routers/hr.py:347)
- GET `/api/me/payslips/{cycle_id}` [login-saja] → payroll_cycles (routers/me.py:101)
- PUT `/api/admin/cms/menu/{menu_id}` [izin] → public_menu_items (routers/_admin_cms/menu.py:68)
- DELETE `/api/admin/cms/menu/{menu_id}` [izin] → public_menu_items (routers/_admin_cms/menu.py:95)
- POST `/api/admin/cms/menu/{menu_id}/clone` [izin] → public_menu_items (routers/_admin_cms/menu.py:115)
- POST `/api/admin/cms/{content_type}/{item_id}/approve` [izin] → public_menu_items,public_news,public_outlets (routers/_cms_advanced/workflow.py:77)
- POST `/api/admin/cms/{content_type}/{item_id}/reject` [izin] → public_menu_items,public_news,public_outlets (routers/_cms_advanced/workflow.py:113)
- POST `/api/admin/cms/{content_type}/{item_id}/submit-for-review` [izin] → public_menu_items,public_news,public_outlets (routers/_cms_advanced/workflow.py:49)
- POST `/api/admin/cms/{content_type}/{item_id}/versions/{version_num}/restore` [izin] → public_menu_items,public_news,public_outlets (routers/_cms_advanced/versions.py:56)
- PUT `/api/admin/cms/news/{news_id}` [izin] → public_news (routers/_admin_cms/news.py:64)
- DELETE `/api/admin/cms/news/{news_id}` [izin] → public_news (routers/_admin_cms/news.py:109)
- POST `/api/admin/cms/news/{news_id}/clone` [izin] → public_news (routers/_admin_cms/news.py:129)
- GET `/api/public/news/{news_id}` [publik] → public_news (routers/public_content.py:188)
- PUT `/api/admin/cms/outlets/{outlet_id}` [izin] → public_outlets (routers/_admin_cms/outlets.py:73)
- DELETE `/api/admin/cms/outlets/{outlet_id}` [izin] → public_outlets (routers/_admin_cms/outlets.py:103)
- POST `/api/admin/cms/outlets/{outlet_id}/clone` [izin] → public_outlets (routers/_admin_cms/outlets.py:123)
- GET `/api/procurement/pos/{id_}/approval-state` [login-saja] → purchase_orders (routers/procurement.py:187)
- POST `/api/procurement/pos/{id_}/cancel` [izin] → purchase_orders (routers/procurement.py:210)
- POST `/api/procurement/pos/{id_}/email` [izin] → purchase_orders (routers/procurement.py:377)
- GET `/api/procurement/pos/{id_}/pdf` [izin] → purchase_orders (routers/procurement.py:317)
- POST `/api/procurement/pos/{id_}/send` [izin] → purchase_orders (routers/procurement.py:205)
- POST `/api/procurement/pos/{id_}/submit` [izin] → purchase_orders (routers/procurement.py:166)
- GET `/api/procurement/prs/{id_}/approval-state` [login-saja] → purchase_requests (routers/procurement.py:88)
- GET `/api/finance/recurring-journals/{tid}` [izin] → recurring_journals (routers/recurring_journals.py:21)
- DELETE `/api/finance/recurring-journals/{tid}` [izin] → recurring_journals (routers/recurring_journals.py:58)
- POST `/api/finance/recurring-journals/{tid}/pause` [izin] → recurring_journals (routers/recurring_journals.py:40)
- POST `/api/finance/recurring-journals/{tid}/resume` [izin] → recurring_journals (routers/recurring_journals.py:46)
- POST `/api/finance/recurring-journals/{tid}/run` [izin] → recurring_journals (routers/recurring_journals.py:52)
- PATCH `/api/admin/loyalty/redemptions/{redemption_id}/status` [izin] → redemptions (routers/admin_loyalty.py:455)
- GET `/api/report-schedules/{schedule_id}` [izin] → report_schedules (routers/report_schedules.py:58)
- PUT `/api/report-schedules/{schedule_id}` [izin] → report_schedules (routers/report_schedules.py:69)
- DELETE `/api/report-schedules/{schedule_id}` [izin] → report_schedules (routers/report_schedules.py:81)
- POST `/api/report-schedules/{schedule_id}/preview` [izin] → report_schedules (routers/report_schedules.py:105)
- POST `/api/report-schedules/{schedule_id}/run-now` [izin] → report_schedules (routers/report_schedules.py:92)
- GET `/api/rfq/{rfq_id}` [izin] → rfqs (routers/rfq.py:50)
- PUT `/api/rfq/{rfq_id}` [izin] → rfqs (routers/rfq.py:61)
- POST `/api/rfq/{rfq_id}/accept/{vendor_id}` [izin] → rfqs (routers/rfq.py:113)
- POST `/api/rfq/{rfq_id}/cancel` [izin] → rfqs (routers/rfq.py:125)
- GET `/api/rfq/{rfq_id}/compare` [izin] → rfqs (routers/rfq.py:102)
- POST `/api/rfq/{rfq_id}/send` [izin] → rfqs (routers/rfq.py:73)
- POST `/api/rfq/{rfq_id}/quotes/{vendor_id}` [izin] → rfqs,vendors (routers/rfq.py:84)
- PATCH `/api/admin/roles/{role_id}` [izin] → roles (routers/admin.py:342)
- DELETE `/api/admin/roles/{role_id}` [izin] → roles (routers/admin.py:436)
- POST `/api/admin/roles/{role_id}/duplicate` [izin] → roles (routers/admin.py:395)
- POST `/api/admin/roles/{role_id}/reset` [izin] → roles (routers/admin.py:372)
- GET `/api/reports/saved/{saved_id}` [izin] → saved_reports (routers/reports.py:188)
- PATCH `/api/reports/saved/{saved_id}` [izin] → saved_reports (routers/reports.py:207)
- DELETE `/api/reports/saved/{saved_id}` [izin] → saved_reports (routers/reports.py:220)
- PUT `/api/seo/pages/{seo_id}` [izin] → seo_settings (routers/seo.py:147)
- DELETE `/api/seo/pages/{seo_id}` [izin] → seo_settings (routers/seo.py:158)
- GET `/api/hr/service-charges/{sc_id}` [izin] → service_charge_periods (routers/hr.py:151)
- POST `/api/hr/service-charges/{sc_id}/approve` [izin] → service_charge_periods (routers/hr.py:163)
- POST `/api/hr/service-charges/{sc_id}/post` [izin] → service_charge_periods (routers/hr.py:169)
- PUT `/api/sourcing/offers/{offer_id}` [izin] → supplier_prices (routers/sourcing.py:103)
- DELETE `/api/sourcing/offers/{offer_id}` [izin] → supplier_prices (routers/sourcing.py:109)
- POST `/api/inventory/transfers/{id_}/receive` [izin] → transfers (routers/inventory.py:86)
- POST `/api/inventory/transfers/{id_}/send` [izin] → transfers (routers/inventory.py:81)
- GET `/api/admin/users/{user_id}` [izin] → users (routers/admin.py:155)
- GET `/api/admin/users/{user_id}/effective-permissions` [izin] → users (routers/admin.py:453)
- POST `/api/admin/users/{user_id}/reset-password` [izin] → users (routers/admin.py:190)
- POST `/api/hr/vouchers/{code}/redeem` [izin] → vouchers (routers/hr.py:254)
- DELETE `/api/wa/links/{link_id}` [izin] → wa_links (routers/whatsapp_bot.py:65)

## 5. Job, webhook, CLI, proses

| Job | Cron (WIB) | Fungsi | Koleksi ditulis (jangkauan call graph, presisi) | Efek luar |
|---|---|---|---|---|
| `anomaly_scan` | `0 3 * * *` | job_anomaly_scan | anomaly_events, notifications, system_settings, wa_messages | notifikasi-in-app, whatsapp |
| `low_stock_digest` | `0 7 * * *` | job_low_stock_digest | - | telegram |
| `ar_aging_alert` | `0 8 1 * *` | job_ar_aging_alert | - | telegram |
| `sales_reminder` | `0 8 * * 1-6` | job_sales_reminder | - | telegram |
| `payroll_due_reminder` | `0 9 20,25 * *` | job_payroll_due_reminder | - | telegram |
| `period_close_reminder` | `0 9 27-31,1-3 * *` | job_period_close_reminder | - | telegram |
| `voucher_expiry_check` | `0 8 * * *` | job_voucher_expiry_check | - | telegram |
| `service_charge_reminder` | `0 9 25 * *` | job_service_charge_reminder | - | telegram |
| `flush_logs` | `*/10 * * * *` | job_flush_logs | - (+perkiraan: log_entries) | - |
| `owner_digest` | `0 6 * * *` | job_owner_digest | _cache_kv, digest_logs, digest_subscriptions, notifications | email, telegram, whatsapp |
| `report_schedules` | `* * * * *` | job_report_schedules | report_schedule_runs, report_schedules | email, telegram, whatsapp |
| `cms_schedule_publish` | `*/15 * * * *` | job_cms_schedule_publish | custom_pages, public_brands, public_menu_items, public_news, public_outlets | - |
| `ai_auditor` | `30 */3 * * *` | job_ai_auditor | anomaly_events | - |
| `ai_automations` | `* * * * *` | job_ai_automations | ai_actions, ai_automation_runs, ai_automations, ai_files, ai_memories, ai_research_notes, ai_runs … | claude-api, notifikasi-in-app, object-storage/disk, whatsapp |
| `ai_inbox` | `*/10 * * * *` | job_ai_inbox | ai_inbox_items, attachments, audit_log, notifications, wa_messages | imap, notifikasi-in-app, object-storage/disk, whatsapp |
| `recurring_journals` | `10 0 * * *` | job_recurring_journals | attachments, categorization_rules, journal_entries, number_series, recurring_journals | - |
| `data_retention` | `15 2 * * *` | job_data_retention | <dinamis>_archive, ai_automation_runs, ai_files, ai_qa_sessions, ai_runs, ai_sessions, audit_log … | claude-api |

- Kunci tick lintas-proses: `scheduler_locks` (`_state.py`), job manual `run_now` tanpa kunci; tidak ada `misfire_grace_time`/`coalesce` eksplisit. Otomasi AI (`ai_automations`) menjalankan `asyncio.create_task` per otomasi (tak dilacak/tidak tahan restart).
- Proses (dari `docker-compose.yml`/`deploy/`): MongoDB 7 standalone (tanpa replica set), backend `uvicorn` 1 proses (`deploy/backend.Dockerfile:39`), scheduler in-process (`server.py:120`), backup harian `mongodump` via cron VPS `30 2 * * *` (`deploy/install.sh:496`) + backup UI `backup_service.py`. Detail: `jobs.json.proses_runtime`.
- Startup `lifespan` menjalankan 12 fungsi migrasi/ensure (idempoten) — daftar di `jobs.json.startup_migrasi`; fungsi `ensure_/migrate_/backfill_` seluruh app: 21.
- Seed 30 berkas, skrip backend 5, skrip akar repo 31 + 5 shell — `jobs.json` memuat koleksi yang ditulis & penanda hapus massal/drop.
- Keterbatasan call graph: edge via nama-unik ditandai terpisah ("tambahan_perkiraan"); fungsi dipanggil lewat referensi/callback/metode objek tak terlihat; `flush_logs` misalnya hanya tampak lewat edge nama-unik.

## 6. Status (field status/state/stage/phase/*_status)

- 98 pasangan koleksi.field pada 80 koleksi memiliki penulisan literal. Tidak ada enum pusat (`core/constants.py` dan `services/hr_constants.py` tak memuat status): 24 konstanta/enum/Literal tersebar; hanya sebagian koleksi punya padanan (`banding_enum_terdekat` — pencocokan nama + overlap, perkiraan).
- Ejaan mirip dalam satu field (cancelled/canceled, APPROVED/approved dst): **0**; global antar-koleksi: **0** (tidak ditemukan varian huruf besar/ejaan Amerika; sinonim semantik tetap ada: `void`, `cancelled`, `rejected`, `revoked`, `refunded`, `expired`, `replaced`).
- Nilai berbahasa Indonesia pada field status: `ai_automation_runs.status`=['aman', 'dikirim', 'error', 'terpenuhi', 'tidak_ada_temuan']; `ai_automations.last_status`=['None', 'aman', 'dikirim', 'error', 'terpenuhi', 'tidak_ada_temuan']; `ai_inbox_items.status`=['baru'] (selain itu Inggris).
- **20 field dengan >1 berkas penulis (app):**

| # | Koleksi.field | Berkas penulis | Nilai literal |
|---|---|---|---|
| 1 | `ap_ledgers.status` | 4 | open, paid, partial |
| 2 | `ar_invoices.status` | 4 | draft, open, paid, partial, sent, written_off |
| 3 | `budgets.approval_status` | 4 | approved, awaiting_approval, draft, locked, rejected, submitted |
| 4 | `journal_entries.status` | 4 | posted, void |
| 5 | `payment_requests.status` | 4 | approved, awaiting_approval, cancelled, draft, paid, paying, rejected, submitted |
| 6 | `public_brands.status` | 4 | <model-default>, draft, published |
| 7 | `public_menu_items.status` | 4 | <model-default>, draft, published |
| 8 | `public_news.status` | 4 | <model-default>, draft, published |
| 9 | `public_outlets.status` | 4 | <model-default>, draft, published |
| 10 | `redemptions.status` | 4 | claimed, expired, pending |
| 11 | `accounting_periods.status` | 3 | closed, locked, open |
| 12 | `budgets.status` | 2 | active, archived |
| 13 | `employee_advances.status` | 2 | awaiting_approval, draft, repaying, settled |
| 14 | `goods_receipts.payment_status` | 2 | paid, partial, unpaid |
| 15 | `items.ml_status` | 2 | active, pending_review |
| 16 | `notification_queue.status` | 2 | pending |
| 17 | `payment_runs.status` | 2 | cancelled, confirmed, draft, posted, posting |
| 18 | `public_brands.workflow_status` | 2 | draft, pending_review, published, rejected |
| 19 | `public_menu_items.workflow_status` | 2 | draft, pending_review, published, rejected |
| 20 | `public_news.workflow_status` | 2 | draft, pending_review, published, rejected |

- Total pasangan dengan >1 berkas penulis: 24. Nilai yang DIBACA di filter tetapi tak pernah ditulis literal: lihat `per_koleksi.*.*.nilai_dibaca_filter_tak_pernah_ditulis`.
- Keterbatasan: hanya nilai literal/konstanta yang dapat diselesaikan; status dari body klien/variabel dihitung ke `nilai_dinamis_tak_terselesaikan`; transisi (graf status) tidak diekstrak.

## 7. 20 koleksi dengan penulis (berkas app) terbanyak

| # | Koleksi | Berkas penulis | Situs tulis | Kelompok | Uang/legal |
|---|---|---|---|---|---|
| 1 | `system_settings` | 11 | 13 | A3 |  |
| 2 | `ar_invoices` | 8 | 16 | A1 | ya |
| 3 | `journal_entries` | 8 | 14 | A1 | ya |
| 4 | `payment_requests` | 6 | 20 | A1 | ya |
| 5 | `items` | 6 | 12 | A2 |  |
| 6 | `public_brands` | 5 | 13 | A3 |  |
| 7 | `public_menu_items` | 5 | 13 | A3 |  |
| 8 | `public_news` | 5 | 13 | A3 |  |
| 9 | `public_outlets` | 5 | 13 | A3 |  |
| 10 | `budgets` | 5 | 12 | A1 | ya |
| 11 | `customers` | 5 | 11 | A2 |  |
| 12 | `notifications` | 5 | 10 | A3 |  |
| 13 | `business_rules` | 4 | 15 | A3 |  |
| 14 | `ap_ledgers` | 4 | 11 | A1 | ya |
| 15 | `inventory_movements` | 4 | 11 | A2 | ya |
| 16 | `bank_recon_sessions` | 4 | 10 | A1 | ya |
| 17 | `vendors` | 4 | 10 | A2 |  |
| 18 | `redemptions` | 4 | 9 | A2 | ya |
| 19 | `ai_files` | 4 | 5 | A3 |  |
| 20 | `audit_log` | 4 | 5 | A3 | ya |

## 8. Skema kelompok (A1/A2/A3)
| Kelompok | Koleksi aktif | Router | Service | Route (berkas handler) | Situs tulis app |
|---|---|---|---|---|---|
| A1 | 32 | 21 | 109 | 252 | 167 |
| A2 | 43 | 21 | 53 | 244 | 175 |
| A3 | 72 | 47 | 104 | 377 | 286 |

Koleksi yang ditulis lintas kelompok (15 teratas dari 37):

| Koleksi | Kelompok | Penulis app per kelompok (berkas) |
|---|---|---|
| `system_settings` | A3 | {'A1': 4, 'A2': 2, 'A3': 5} |
| `ar_invoices` | A1 | {'A1': 6, 'A2': 1, 'A3': 1} |
| `journal_entries` | A1 | {'A1': 6, 'A2': 1, 'A3': 1} |
| `items` | A2 | {'A2': 5, 'A3': 1} |
| `payment_requests` | A1 | {'A1': 5, 'A3': 1} |
| `budgets` | A1 | {'A1': 3, 'A2': 1, 'A3': 1} |
| `customers` | A2 | {'A2': 4, 'A3': 1} |
| `notifications` | A3 | {'A1': 1, 'A2': 1, 'A3': 3} |
| `ap_ledgers` | A1 | {'A1': 2, 'A2': 2} |
| `audit_log` | A3 | {'A1': 1, 'A3': 3} |
| `bank_recon_sessions` | A1 | {'A1': 3, 'A2': 1} |
| `inventory_movements` | A2 | {'A1': 1, 'A2': 3} |
| `vendors` | A2 | {'A2': 3, 'A3': 1} |
| `ar_customers` | A1 | {'A1': 1, 'A2': 2} |
| `attachments` | A3 | {'A1': 1, 'A3': 2} |

Kasus ambigu: 101 entri di `domain_split.json.kasus_ambigu` (mis. `foc_entries`/`vouchers`/`lb_fund_ledger` domain registri 'sales' tapi kode `services/_hr/`; `anomaly_events`; `number_series`; router `master`/`reports`/`executive`; Impor Cerdas).

## 9. Anomali yang terlihat (fakta, bukan severity)

1. **Index deklarasi ≠ aktual saat boot:** `_cache_kv` (belum ada: [[['expires_at', 1], {'unique': False}], [['key', 1], {'unique': True}]]); `ai_qa_sessions` (belum ada: [[['expires_at', 1], {'unique': False}], [['session_id', 1], {'unique': False}]]); `system_settings` (belum ada: [[['key', 1], {'unique': True}]]). `system_settings` unik `key` hanya dibuat oleh `_system_settings/_helpers.py:33` saat modul itu dipakai, bukan di `ensure_indexes`.
2. **Koleksi arsip retensi** `<koleksi>_archive` (11 nama) dibuat dinamis oleh `archival_service` — tidak ada di registri, tak ada index `id` unik, tidak tampil di Data Management; sah menurut `is_registered` karena sufiks.
3. **Tidak ada transaksi/validator:** 0 `start_session`, 0 validator; kompensasi manual dengan hapus keras terlihat di `services/procurement_service.py:588-590` (hapus GR + pergerakan stok + AP), `credit_note_service.py:386`, `loyalty_service.py:66`.
4. **Penulisan generik admin** (`routers/data_management.py:375-386,529,539`, `backup_service.py:554,561`) menulis ke koleksi mana pun (nama dari berkas/permintaan) — di luar jalur model/CAS; `check_collection` hanya log peringatan di produksi.
5. **Webhook:** Telegram menerima tanpa pemeriksaan bila `TELEGRAM_WEBHOOK_SECRET` kosong (`routers/telegram.py:24`: `if expected and …`); WhatsApp menolak bila secret tak dikonfigurasi (`routers/whatsapp_bot.py`, perbandingan `hmac.compare_digest`). Keduanya publik (tanpa `current_user`).
6. **42 route non-GET hanya `login-saja`** (tanpa kode izin) — termasuk `/api/me/*` swalayan; daftar di routes.json (`auth=login-saja` & metode ≠ GET).
7. **94 dari 147 koleksi aktif kosong di seed demo** — pembatas bagi uji dinamis (mis. `payment_requests`, `payment_runs`, `credit_notes`, `budgets`, `daily_close_records`, `cash_vouchers`, `import_batches`, `notifications` kosong).
8. **3 koleksi menulis `doc_no` tanpa index unik `doc_no`:** `daily_sales`, `incentive_runs`, `service_charge_periods`; sementara `_DOC_NO_UNIQUE` hanya 19 koleksi.
9. **Status:** tidak ada enum pusat; 24 field berpenulis ganda; campuran bahasa pada status AI (`baru`, `dikirim`, `terpenuhi`, `aman`); `purchase_orders.status` ditulis literal oleh banyak jalur (cek per_koleksi).
10. Jalur persetujuan generik `services/_approval/runtime.py:128,204` menulis `status` ke 9 koleksi lewat peta `ENTITY_COLLECTIONS` — satu fungsi memengaruhi banyak dokumen uang (`purchase_orders`, `payment_requests`, `budgets`, `ar_invoices`, `leave_requests`, `employee_advances`, dst).
11. Boot mongomock: `INDEX_FAILURES`=0. Data produksi lama bisa memicu kegagalan index unik (tidak terlihat di seed).

## 10. Matriks cakupan kosong
`matriks_cakupan.csv`: 506 baris = 147 koleksi aktif + 359 route ber-path-param. Kolom: `tipe_baris`, `id_baris`, `kelompok`, `uang_legal_atau_publik`, `bahan_inventaris` (petunjuk terhitung), lalu 6 kolom audit KOSONG: `model_vs_tulis`, `baca_vs_tulis`, `relasi`, `lingkup_tenancy`, `keamanan`, `non_happy`, dan `kelompok_A1_A2_A3_catatan`.

## 11. Keterbatasan umum
- Analisis statis; mongomock ≠ MongoDB 7 (index aktual, `$expr`, collation); `list_collections` tak tersedia → validator tak teramati (diganti bukti grep).
- Frontend tidak dipindai. Route yang dipasang dinamis di luar `app.routes` tidak ada (live=AST).
- Pelacakan nama koleksi/kunci tidak menangani `exec`/refleksi; dict yang dibangun dalam loop lintas fungsi dicatat tak lengkap, bukan salah.
- Skrip akar repo (`scripts/*.py`) dipindai sebagai scope `script` (bukan denominator).

## 12. Sampel yang diverifikasi manual (3 per JSON; dibandingkan dengan sumber)
Tiap JSON diverifikasi manual dengan membuka kode sumber di `e89753d` dan membandingkannya dengan entri JSON. Hasil: cocok (OK) atau catatan selisih.

**collections.json**
1. `daily_sales`: indeks unik parsial outlet_id+sales_date dan unik `id` sesuai `core/db.py`; kode penulis ada di `services/outlet_service.py:190,216,255,287,314,379` dan `services/smart_import/service.py:625,709,712`; 420 dokumen seed. OK.
2. `system_settings`: indeks unik `key` hanya dibuat malas lewat `_ensure_index` (`services/_system_settings/_helpers.py:31-33`), jadi tidak ada setelah boot (selisih deklarasi vs aktual tercatat). OK.
3. `ocr_receipt_cache`: ditulis di `services/ai_ocr_service.py:126,138`, kunci bisnis `image_hash`, tanpa indeks unik `id`. OK.

**write_sites.json**
1. `services/credit_note_service.py:313` (goods_receipts `find_one_and_update`, filter `{id}`, `$inc credited_amount`, tanpa scope/CAS). OK.
2. `services/_ar/receipt.py:63` (ar_invoices, CAS pada status + penjaga outstanding, `$inc`). OK.
3. `routers/master.py:255` (13 koleksi master dinamis lewat `manual_coll.json`, `$set patch`, rute `PATCH /api/master/{entity}/{id_}`); juga `services/_ar/write_off.py:90` (ar_invoices update_one `{id}` tanpa CAS) dan `services/procurement_service.py:588-590` (tiga hard delete kompensasi). OK.

**status_literals.json**
1. `ar_invoices.status`: nilai tertulis draft/open/paid/partial/sent/written_off, penulis tercatat per situs. OK.
2. `ai_inbox_items.status`: literal `baru` di `services/ai/inbox.py:128`; `diproses`/`diabaikan` lewat tuple whitelist di `inbox.py:169-170` (ditulis dari parameter, bukan literal; dicatat). OK dengan catatan.
3. `journal_entries.status`: posted/void; `void` ditulis bersama `deleted_at` di `services/procurement_service.py:592`. OK.

**routes.json**
1. `/api/me/payslips/{cycle_id}`: contoh positif palsu heuristik by-id; kepemilikan dipaksa lewat parameter `employee_id`. Dicatat sebagai keterbatasan.
2. `POST /api/telegram/webhook`: publik, rahasia opsional (`routers/telegram.py:24`). OK.
3. `GET /api/finance/payment-runs/{run_id}`: pencarian by-id `{id, deleted_at}` di `services/_finance/payment_runs.py:67` tanpa scope. OK.

**jobs.json**
1. `data_retention`: `services/_scheduler/jobs.py:55-66` memanggil `run_archival`; koleksi retensi + `<dinamis>_archive`. OK.
2. `cms_schedule_publish`: lima koleksi lewat loop di `jobs.py:205`. OK.
3. `flush_logs`: menulis `log_entries` (lewat sisi pendekatan nama-unik, bertanda `metode`/`nama-unik`). OK dengan catatan.

**domain_split.json**
1. `foc_entries`: registri domain sales, kode di `services/_hr/foc.py` sehingga A3; ditandai ambigu. OK.
2. `ocr_receipt_cache`: A1, ambigu. OK.
3. `routers/master.py`: A2, ambigu (13 koleksi master lintas domain). OK.


## 13. Reproduksi
```
cd KERJA/inventaris/tools/..
../../venv/bin/python tools/boot_inventaris.py   # → live.json (boot harness DB audit_inventaris, ±30 dtk)
bash tools/run_all.sh                           # scan_sites → build_routes → build_status → build_jobs → build_domain → declared_indexes → build_collections
../../venv/bin/python tools/build_ringkasan.py  # write_sites.json, matriks_cakupan.csv, ringkasan.md
```
