"""FnB Group — FastAPI entrypoint (Phase 10 productionization wired)."""
import logging
import asyncio
import os
from contextlib import asynccontextmanager
from datetime import datetime
from pathlib import Path

from dotenv import load_dotenv
from fastapi import Depends, FastAPI, Request
from fastapi.encoders import ENCODERS_BY_TYPE
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from pymongo.errors import DuplicateKeyError
from starlette.exceptions import HTTPException as StarletteHTTPException

ROOT_DIR = Path(__file__).parent
load_dotenv(ROOT_DIR / ".env")

from core.clock import as_utc  # noqa: E402
from core.config import cors_origins  # noqa: E402
from core.db import close_db, init_db  # noqa: E402
from core.exceptions import AuroraException, error_envelope  # noqa: E402
from core.money_guard import MoneyMirrorError  # noqa: E402
from core.logging_config import configure_logging, get_db_sink  # noqa: E402
from core.middleware import (RateLimitMiddleware, RequestIDMiddleware, SecurityHeadersMiddleware,  # noqa: E402
                             SelectiveGZipMiddleware)
from core.rate_limiter import limiter as rate_limiter  # noqa: E402
from core.scope import brand_scope  # noqa: E402

# Routers
from routers import crm_analytics, site_messages
from routers import data_management
from routers import admin, admin_loyalty, admin_ops, ai, ai_agent, anomalies, approval_matrix, approvals, ar, auth, bank_recon, budget, bulk_import, cash, daily_close, daily_sales, efaktur, executive, finance, fixed_asset, forecasting, hr, inventory, kdo_bdo, leave, loyalty, master, notifications, outlet, outlet_budget, owner, payments, payment_requests, payment_runs, payment_run_templates, procurement, reports, rewards, search, seo, system_settings, tax, telegram, uploads, public_content, admin_cms, cms_advanced, report_schedules, rfq, ebupot, user_preferences, market_list, sourcing, vendor_items, reservations, admin_menu, public_menu, tour_analytics, smart_import, menu_master, whatsapp_bot, ai_finance, ai_ops, ai_knowledge, ai_automations  # noqa: E402

# Configure structured JSON logging EARLY (before any logger.info calls)
configure_logging()
logger = logging.getLogger("aurora")


@asynccontextmanager
async def lifespan(_: FastAPI):
    await init_db()
    # L-58 / R1-18: setiap migrasi data saat boot tercatat di buku `schema_migrations` (core/migrations.py) — versi,
    # waktu, jumlah dokumen berubah; kunci antar-proses saat beberapa worker start bersamaan. Logika & urutan tetap.
    from core.migrations import ONCE, run_migration
    # Attach DB log sink (logs persist to log_entries collection)
    try:
        get_db_sink()
    except Exception:  # noqa: BLE001
        logger.exception("db_log_sink_attach_failed")

    # Seed default approval workflows (idempotent — only inserts if missing)
    try:
        from services.approval_service import seed_defaults as _seed_wf
        n = await _seed_wf(user_id="system", overwrite=False)
        if n:
            logger.info(f"Seeded {n} default approval workflow(s)")
    except Exception as e:  # noqa: BLE001
        logger.exception(f"Approval workflow seed failed: {e}")

    # S-18 / A3-22: rahasia terenkripsi di DB tetapi kunci hilang/rusak → berhenti (jangan buat kunci baru diam-diam)
    from core.secrets import check_key_on_startup
    await check_key_on_startup()

    # Phase 12B \u2014 encrypt any legacy plaintext is_secret values in system_settings
    try:
        from services.system_settings_service import encrypt_legacy_plaintext_secrets
        result = await run_migration("encrypt_legacy_plaintext_secrets", encrypt_legacy_plaintext_secrets,
                                     title="Phase 12B: enkripsi nilai rahasia lama di system_settings") or {}
        if result.get("encrypted"):
            logger.info(
                "system_settings encryption migration: encrypted=%d skipped=%d errors=%d",
                result.get("encrypted", 0), result.get("skipped", 0), result.get("errors", 0),
            )
    except Exception:  # noqa: BLE001
        logger.exception("settings_encryption_migration_failed")

    # Audit Phase 2 — idempotent GL account migration (BPJS payable/expense, AR mapping)
    try:
        from services.gl_mapping import ensure_default_accounts
        added = await run_migration("gl_mapping_default_accounts", ensure_default_accounts,
                                    title="Akun GL bawaan (BPJS, piutang) & pemetaan")
        if added:
            logger.info("gl_mapping defaults added: %s", added)
    except Exception:  # noqa: BLE001
        logger.exception("gl_mapping_defaults_failed")

    try:
        from services._hr_payroll.salary_migration import migrate_employee_salary_to_master
        from utils.number_series import ensure_dedicated_series
        await run_migration("employee_salary_to_master", migrate_employee_salary_to_master,
                            title="Gaji karyawan → salary_masters")
        await run_migration("dedicated_number_series", ensure_dedicated_series, title="Deret nomor dokumen khusus")
        from services.data_migrations import (customer_identity_keys, legacy_seed_field_names, unify_journal_schema,
                                              withholding_rate_units)
        await run_migration("unify_journal_schema", unify_journal_schema,
                            title="B1/SSOT-05: doc_no ↔ je_number, outlet_id jurnal satu toko")
        await run_migration("customer_identity_keys", customer_identity_keys, title="POS-05: phone_key pelanggan")
        await run_migration("legacy_seed_field_names", legacy_seed_field_names,
                            title="UI-DATA-01..03: nama field seed lama, order KDO/BDO lama")
        await run_migration("withholding_rate_units", withholding_rate_units, title="P0-6 (L-04): satuan tarif PPh potong")
    except Exception:  # noqa: BLE001
        logger.exception("salary_migration_failed")

    try:  # P1-4 (L-17/L-46): email ternormalisasi, unik employees.user_id/email, cuti lama → employees.id
        from services.data_migrations import employee_identity
        await run_migration("employee_identity", employee_identity,
                            title="P1-4: email ternormalisasi, unik employees.user_id/email, cuti → employees.id")
    except Exception:  # noqa: BLE001
        logger.exception("employee_identity_migration_failed")

    try:  # M-257: toko situs → toko ERP, hanya bila kode/nama persis sama dan tunggal; sisanya ditautkan admin di CMS
        from services.cms.outlet_link import auto_link_outlets
        await run_migration("public_outlet_auto_link", auto_link_outlets,
                            title="M-257: tautan toko situs → toko ERP berkode/bernama persis sama")
    except Exception:  # noqa: BLE001
        logger.exception("public_outlet_auto_link_failed")

    try:  # M-285: penukaran lama hadiah barang tanpa kode → diberi kode supaya bisa diserahkan kasir (sekali)
        from services.reward_service import assign_missing_redemption_codes
        await run_migration("redemption_missing_codes", assign_missing_redemption_codes, mode=ONCE,
                            title="M-285: kode untuk penukaran hadiah barang lama yang belum diambil")
    except Exception:  # noqa: BLE001
        logger.exception("redemption_missing_codes_failed")

    try:  # P0-2 (S-02): hash/rahasia di entri audit lama → $unset (idempoten)
        from services.data_migrations import redact_audit_log_secrets
        await run_migration("redact_audit_log_secrets", redact_audit_log_secrets, title="P0-2 (S-02): rahasia di audit_log lama")
    except Exception:  # noqa: BLE001
        logger.exception("audit_log_redaction_migration_failed")

    try:  # PIN persetujuan WA & kode tautan yang terlanjur tersimpan polos di log pesan/percakapan → disamarkan (sekali)
        from services.wa_bot.redact import migrate_plaintext_pins
        await run_migration("wa_pin_redaction", migrate_plaintext_pins, mode=ONCE, title="WA: PIN & kode tautan disamarkan")
    except Exception:  # noqa: BLE001
        logger.exception("wa_pin_redaction_migration_failed")

    try:  # P2-3 (L-42 / A1-19): jenis & saldo normal akun lama dari kode standar/induk; sisanya dilaporkan (idempoten)
        from services.coa_classification import classify_legacy_accounts
        await classify_legacy_accounts()
    except Exception:  # noqa: BLE001
        logger.exception("coa_classification_migration_failed")

    try:  # SEC-1: templat jurnal berulang yang sudah ada tetap jalan sampai diubah, ditandai "belum diperiksa orang kedua"
        from services.recurring_journal_service import mark_legacy_templates
        await run_migration("recurring_journal_legacy_approval", mark_legacy_templates, mode=ONCE,
                            title="SEC-1: templat jurnal berulang lama tetap jalan, ditandai belum diperiksa")
    except Exception:  # noqa: BLE001
        logger.exception("recurring_journal_legacy_migration_failed")

    try:  # SEC-4: matriks persetujuan bawaan yang sudah tersimpan → izin menyetujui (langkah buatan pengguna tidak diubah)
        from services._approval.step_perms import migrate_stored_steps
        await run_migration("approval_step_perms", migrate_stored_steps, mode=ONCE,
                            title="SEC-4: tahap persetujuan bawaan memakai izin menyetujui")
    except Exception:  # noqa: BLE001
        logger.exception("approval_step_perms_migration_failed")

    try:  # P1-3 (L-15/L-40/L-35): kosakata movement_type, total_cost bertanda, transfer in_transit, saldo biaya (idempoten)
        from services._inventory.valuation import migrate_inventory_ledger
        await run_migration("inventory_ledger", migrate_inventory_ledger,
                            title="P1-3: movement_type, total_cost bertanda, transfer in_transit, saldo biaya")
    except Exception:  # noqa: BLE001
        logger.exception("inventory_ledger_migration_failed")

    try:  # P2-2 (L-40 / E-40): satu skema payment_requests — `kind` + field kanonis Payment, PR mingguan lama ditandai
        from services.data_migrations import payment_request_schema
        await run_migration("payment_request_schema", payment_request_schema,
                            title="P2-2 (L-40): satu skema payment_requests, PR mingguan lama ditandai")
    except Exception:  # noqa: BLE001
        logger.exception("payment_request_schema_migration_failed")
    try:  # P2-1 (L-37/E-59, L-40/E-74): format waktu kanonik & kode akun baris jurnal — sekali per versi
        from services.data_migrations import (JOURNAL_COA_CODES_VERSION, TIME_FORMATS_VERSION, backfill_journal_coa_codes,
                                              normalize_time_formats)
        await run_migration("normalize_time_formats", normalize_time_formats, mode=ONCE, version=TIME_FORMATS_VERSION,
                            title="P2-1: stempel UTC ISO ber-offset & tanggal bisnis YYYY-MM-DD (periode tutup dilewati)")
        await run_migration("journal_coa_codes", backfill_journal_coa_codes, mode=ONCE, version=JOURNAL_COA_CODES_VERSION,
                            title="E-74: coa_code/coa_name baris jurnal dari COA (periode tutup dilewati)")
    except Exception:  # noqa: BLE001
        logger.exception("time_format_migration_failed")

    # ADR-0012 (P3 / F1): uang → integer sen (`money_sen.<koleksi>`, sekali per versi) SEBELUM melayani. Sengaja TANPA
    # try/except: nilai tak terbaca / Σ sen ≠ cermin / JE tak seimbang → server tidak start (fail-closed).
    from services._money.migrate import migrate_all as _money_sen
    await _money_sen()
    # F8 bertahap (ADR-0015): validator `$jsonSchema` *_sen = int/long SETELAH backfill (env MONEY_SEN_VALIDATOR
    # error|warn|off). Galat per koleksi dicatat, tidak menghentikan startup (penjaga aplikasi core/money_guard tetap aktif).
    from services._money.validator import ensure_validators as _money_validators
    await _money_validators()

    try:  # M-297: total belanja & kunjungan member dari baris poin kasir lama (sesudah `_sen` terisi) — sekali
        from services.loyalty_service import backfill_purchase_stats
        await run_migration("loyalty_purchase_stats", backfill_purchase_stats, mode=ONCE,
                            title="M-297: belanja & kunjungan member dari poin kasir lama")
    except Exception:  # noqa: BLE001
        logger.exception("loyalty_purchase_stats_migration_failed")

    from services.ai.agent import executor as _ai_executor
    _ai_executor.set_app(app)  # agen menjalankan aksi lewat API ini sendiri (in-process)

    try:
        from core.object_storage import init_storage
        await asyncio.to_thread(init_storage)
        logger.info("object storage initialized")
    except Exception:  # noqa: BLE001
        logger.exception("object_storage_init_failed")

    try:
        # Sourcing: kuartal Market List lama → price_periods + indeks koleksi harga
        from services.sourcing_service import ensure_indexes as _sourcing_indexes, migrate_legacy_quarters
        await _sourcing_indexes()
        m = await run_migration("sourcing_legacy_quarters", migrate_legacy_quarters,
                                title="Sourcing: kuartal Market List lama → price_periods")
        if m:
            logger.info("sourcing legacy quarter migration: %d", m)
    except Exception:  # noqa: BLE001
        logger.exception("sourcing_migration_failed")

    try:
        from services.rbac_sync import ensure_owner_role, ensure_rbac_grants, ensure_role_defaults
        if await ensure_owner_role():
            logger.info("rbac: peran OWNER dibuat (belum diberikan ke siapa pun)")
        n = await ensure_rbac_grants()
        await ensure_role_defaults()
        if n:
            logger.info("rbac grants synced: %d roles updated", n)
    except Exception:  # noqa: BLE001
        logger.exception("rbac_sync_failed")

    try:    # sesudah peran siap: nilai MFA_REQUIRED_ROLES dari .env tidak melewati validasi layar pengaturan
        from services.mfa_service import check_policy_on_startup
        await check_policy_on_startup()
    except Exception:  # noqa: BLE001
        logger.exception("mfa_policy_check_failed")

    # Start background scheduler (Phase 10D)
    try:
        if os.environ.get("SCHEDULER_ENABLED", "true").lower() == "true":
            from services.scheduler_service import start_scheduler
            await start_scheduler()
    except Exception:  # noqa: BLE001
        logger.exception("scheduler_start_failed")

    # Phase 3 — Help & Tour analytics indexes
    try:
        from services.tour_analytics_service import ensure_indexes as _tour_indexes
        await _tour_indexes()
    except Exception:  # noqa: BLE001
        logger.exception("tour_analytics_indexes_failed")

    logger.info("FnB ERP backend started")
    try:
        yield
    finally:
        try:
            from services.scheduler_service import shutdown_scheduler
            await shutdown_scheduler()
        except Exception:  # noqa: BLE001
            pass
        await close_db()
        logger.info("FnB ERP backend shut down")


# BSON Date keluar dari Mongo tanpa zona. Tanpa offset di JSON, peramban membacanya sebagai waktu setempat: tampil 7 jam lebih awal.
ENCODERS_BY_TYPE[datetime] = lambda v: as_utc(v).isoformat()

app = FastAPI(
    title="FnB Group API",
    version="0.3.0",
    description="Integrated F&B ERP for FnB Group (multi-brand, multi-outlet, single-tenant).",
    lifespan=lifespan,
    # POLICY: All API routes must be defined WITHOUT trailing slashes.
    # Setting redirect_slashes=False means /api/foo/ returns 404 instead of
    # silently redirecting to /api/foo (which would break POST body on 307).
    # The TrailingSlashMiddleware below converts 400 with a helpful hint.
    redirect_slashes=False,
    # Konteks brand global (`?brand_id=`) → daftar toko, dipakai resolve_outlet_filter (core/scope.py).
    dependencies=[Depends(brand_scope)],
)

# P1-15 / L-09: `Idempotency-Key` umum untuk semua mutasi (core/idempotency.py). Ditambahkan PERTAMA = paling dalam:
# 429 rate limit tidak mengklaim kunci, galat tak tertangani tetap dibungkus 500 oleh RequestIDMiddleware.
from core.idempotency import IdempotencyMiddleware  # noqa: E402
app.add_middleware(IdempotencyMiddleware)

# Order matters: outermost first.
# CORS must wrap the rate-limit + request-id middlewares so preflight isn't rate-limited.
app.add_middleware(
    CORSMiddleware,
    allow_credentials=True,
    allow_origins=cors_origins(),  # S-26: tanpa bawaan "*" — produksi gagal start bila CORS_ORIGINS kosong/"*"
    allow_methods=["*"],
    allow_headers=["*"],
    expose_headers=[
        "X-Request-ID", "X-RateLimit-Limit", "X-RateLimit-Remaining",
        "X-RateLimit-Reset", "Retry-After",
    ],
)
# Configure rate limit buckets from env (override defaults)
# api: 1000/60s/user — a dashboard-heavy SPA fires many calls per page (KPIs, charts,
#   notification/approval polling) + fast navigation; 120 caused false 429s. login: 30/60s/IP
#   keeps brute-force protection while allowing shift-start logins from a shared outlet IP.
rate_limiter.configure("login",       limit=int(os.environ.get("RATE_LIMIT_LOGIN", "30")),       window_sec=60)
rate_limiter.configure("ai",          limit=int(os.environ.get("RATE_LIMIT_AI", "30")),          window_sec=60)
rate_limiter.configure("api",         limit=int(os.environ.get("RATE_LIMIT_API", "1000")),       window_sec=60)
rate_limiter.configure("public_form", limit=int(os.environ.get("RATE_LIMIT_PUBLIC_FORM", "10")), window_sec=60)
rate_limiter.configure("public_form_hour", limit=int(os.environ.get("RATE_LIMIT_PUBLIC_FORM_HOUR", "60")), window_sec=3600)
rate_limiter.configure("webhook",     limit=int(os.environ.get("RATE_LIMIT_WEBHOOK", "60")),     window_sec=60)

if os.environ.get("RATE_LIMIT_ENABLED", "true").lower() == "true":
    app.add_middleware(RateLimitMiddleware, limiter=rate_limiter)
app.add_middleware(RequestIDMiddleware)
# A8 fix: SEC-003 — Security headers (X-Frame-Options, CSP, HSTS, etc.)
app.add_middleware(SecurityHeadersMiddleware)
# GZip compression for API responses (min 1KB — saves ~60-80% on JSON payloads); unduhan backup .tar.gz dilewati
app.add_middleware(SelectiveGZipMiddleware, minimum_size=1024)


# ── Trailing-slash guard ────────────────────────────────────────────────────
# POLICY: No trailing slashes on API routes.
# Returns 400 with the corrected URL instead of a silent 404.
# This only affects /api/* paths (the backend never receives frontend routes).
@app.middleware("http")
async def reject_trailing_slash(request: Request, call_next):
    path = request.url.path
    if path != "/" and path.endswith("/"):
        clean = path.rstrip("/")
        return JSONResponse(
            status_code=400,
            content={
                "success": False,
                "code": "TRAILING_SLASH",
                "message": f"Trailing slash tidak diizinkan. Gunakan: {clean}",
            },
        )
    return await call_next(request)


# Global exception handlers — always return our envelope
@app.exception_handler(AuroraException)
async def aurora_exception_handler(_, exc: AuroraException):
    return JSONResponse(
        status_code=exc.status_code,
        content=error_envelope(exc.code, exc.message, exc.field),
    )


@app.exception_handler(StarletteHTTPException)
async def http_exception_handler(_, exc: StarletteHTTPException):
    return JSONResponse(
        status_code=exc.status_code,
        content=error_envelope("HTTP_ERROR", str(exc.detail)),
    )


@app.exception_handler(RequestValidationError)
async def validation_exception_handler(_, exc: RequestValidationError):
    from core.exceptions import pydantic_errors   # P1-10: field + pesan Bahasa Indonesia
    errs = pydantic_errors(exc.errors())
    return JSONResponse(
        status_code=422,
        content={"success": False, "data": None, "errors": errs, "meta": None},
    )


# SEC-ERR: services raise plain ValueError for business-rule violations ("Invoice berstatus draft…");
# those are client errors, not server faults → 400 in the standard envelope instead of a bare 500.
@app.exception_handler(ValueError)
async def value_error_handler(_, exc: ValueError):
    return JSONResponse(status_code=400, content=error_envelope("VALIDATION_ERROR", str(exc) or "Input tidak valid"))


# A unique index rejected a concurrent duplicate (double click / retry) → 409, never a 500.
@app.exception_handler(DuplicateKeyError)
async def duplicate_key_handler(_, exc: DuplicateKeyError):
    return JSONResponse(status_code=409, content=error_envelope(
        "CONFLICT", "Data yang sama sudah diproses (duplikat). Muat ulang lalu coba lagi."))


# F8 bertahap (ADR-0015): tulisan yang melanggar pasangan cermin ↔ `_sen` di koleksi uang = bug kode penulis (bukan
# input pengguna) → 500 dengan kode khusus; rincian field sudah dicatat `aurora.money_guard` (log error).
@app.exception_handler(MoneyMirrorError)
async def money_mirror_handler(_, exc: MoneyMirrorError):
    logger.error("MONEY_MIRROR_VIOLATION ditolak: %s", exc)
    return JSONResponse(status_code=500, content=error_envelope(
        MoneyMirrorError.code, "Kesalahan internal: nilai uang tidak konsisten (cermin rupiah ≠ sen) — operasi "
        "dihentikan. Laporkan ke admin."))


# Routers
from routers import files as files_router  # noqa: E402
from routers import home as home_router  # noqa: E402
from routers import me as me_router  # noqa: E402
from routers import cash_bank as cash_bank_router  # noqa: E402
from routers import gl_mapping as gl_mapping_router  # noqa: E402
from routers import credit_notes as credit_notes_router  # noqa: E402
from routers import recurring_journals as recurring_journals_router  # noqa: E402
from routers import data_invariants as data_invariants_router  # noqa: E402  (P1-9)
from routers import privacy as privacy_router  # noqa: E402  (KP-23 UU PDP)
app.include_router(files_router.router)
app.include_router(home_router.router)
app.include_router(me_router.router)
app.include_router(cash_bank_router.router)
app.include_router(gl_mapping_router.router)
app.include_router(credit_notes_router.router)
app.include_router(recurring_journals_router.router)
app.include_router(data_invariants_router.router)
app.include_router(privacy_router.router)
app.include_router(auth.router)
app.include_router(loyalty.router)
app.include_router(rewards.router)
app.include_router(admin.router)
app.include_router(admin_loyalty.router)
app.include_router(admin_ops.router)
app.include_router(master.router)
app.include_router(notifications.router)
app.include_router(crm_analytics.router)  # Sprint CRM Advanced Analytics
app.include_router(site_messages.router)  # M-309: pesan formulir kontak situs
app.include_router(search.router)
app.include_router(seo.router)  # Smart SEO Optimization module
app.include_router(outlet.router)
app.include_router(daily_sales.router)  # Sprint A: daily sales, petty cash, urgent purchase CRUD
app.include_router(procurement.router)
app.include_router(inventory.router)
app.include_router(approvals.router)
app.include_router(approval_matrix.router)  # Phase 15: visual workflow builder
app.include_router(bulk_import.router)  # Sprint D: Bulk Excel Import
app.include_router(ai.router)
app.include_router(ai_agent.router)    # Asisten AI agentic (docs/ai/AGENTIC_AI_PLAN_2026-11-25.md)
app.include_router(smart_import.router)  # Impor Cerdas (penjualan detail, mutasi bank)
app.include_router(menu_master.router)   # Master menu + alias per sumber
app.include_router(whatsapp_bot.router)  # Bot WhatsApp Asisten AI (Evolution API)
app.include_router(ai_finance.router)    # AI Finance: foto → jurnal, rekonsiliasi AI, tutup buku
app.include_router(ai_ops.router)        # AI Purchasing (price list, restock) & AI Auditor
app.include_router(ai_knowledge.router)  # Memori, basis pengetahuan & catatan riset Asisten AI
app.include_router(ai_automations.router)  # Monitor & Otomasi Asisten AI
app.include_router(ai_automations.inbox_router)  # Kotak masuk email Asisten AI
app.include_router(finance.router)
app.include_router(payments.router)
app.include_router(payment_runs.router)
app.include_router(payment_run_templates.router)
app.include_router(bank_recon.router)
app.include_router(cash.router)
app.include_router(executive.router)
app.include_router(hr.router)
app.include_router(reports.router)
app.include_router(forecasting.router)
app.include_router(anomalies.router)
app.include_router(uploads.router)
app.include_router(daily_close.router)
app.include_router(kdo_bdo.router)
app.include_router(owner.router)
app.include_router(system_settings.router)
app.include_router(tax.router)
app.include_router(efaktur.router)
app.include_router(fixed_asset.router)
app.include_router(budget.router)
app.include_router(outlet_budget.router)  # Outlet Operational Budget (KDO/FDO/BDO cost control)
app.include_router(ar.router)
app.include_router(leave.router)
app.include_router(telegram.router)
app.include_router(public_content.router)  # Sprint D: Public CMS API
app.include_router(admin_cms.router)
app.include_router(cms_advanced.router)       # Sprint D: Admin CMS CRUD
app.include_router(report_schedules.router) # Sprint E: Scheduled Reports
app.include_router(rfq.router)             # Sprint E: RFQ Flow
app.include_router(ebupot.router)          # Sprint E: e-Bupot PPh23
app.include_router(user_preferences.router) # Sprint F: User Preferences + Dashboard Presets
app.include_router(payment_requests.router) # Fase 1: Payment Request Workflow (Excel Migration)
app.include_router(market_list.router)     # Smart Procurement: Market List + Quarterly Pricing
app.include_router(sourcing.router)        # Sourcing: harga acuan per periode/wilayah, penawaran supplier, analisis
app.include_router(vendor_items.router)    # Smart Procurement: Vendor Item Catalog
app.include_router(reservations.router)    # Reservation Feature: Online booking + outlet management
app.include_router(data_management.router)  # Data Management: Import / Export / Delete
app.include_router(admin_menu.router)      # E-Menu: Admin CMS for menu management
app.include_router(public_menu.router)     # E-Menu: Public menu viewing per brand
app.include_router(tour_analytics.router)  # Help & Tour: analytics event tracking + admin summary

# P0-1 (audit data 2026-12-12, S-01/S-05): folder upload TIDAK di-mount statis. Lampiran privat hanya lewat
# /api/uploads/{id} (login + cek akses); alias lama /uploads/... hanya untuk aset publik (routers/files.py).
from core.config import settings as _up_settings  # B6/SSOT-09
os.makedirs(_up_settings.upload_dir, exist_ok=True)  # clone baru: folder uploads tidak ada di git
app.include_router(files_router.legacy_router)


@app.get("/api/health")
async def health():
    """Liveness + db health probe (extended for Phase 10)."""
    from services.metrics_service import health_extended
    return {
        "success": True,
        "data": await health_extended(),
        "errors": None,
        "meta": None,
    }


# Dulu `GET /api/` (info versi) — tidak pernah tercapai karena `reject_trailing_slash` menolak "/" akhir lebih dulu (400),
# dan Caddy hanya meneruskan `/api/*`. Route mati dihapus; probe hidup = `GET /api/health`.


@app.post("/api/errors/client")
async def log_client_error(request: Request):
    """Laporan galat klien (ErrorBoundary & logger.error frontend). Best-effort, never 500.
    S-17 / R3-11: publik → bucket rate limit public_form, body ≤ 16 KB, field dipotong & PII disamarkan, hanya log
    (services/client_errors.py)."""
    logged = False
    try:
        from services.client_errors import record
        logged = await record(request)
    except Exception:  # noqa: BLE001
        pass
    return {"success": True, "data": {"logged": logged}, "errors": None, "meta": None}
