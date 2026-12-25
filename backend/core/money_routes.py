"""Daftar eksplisit route MUTASI UANG — wajib mendukung `Idempotency-Key` (audit data 2026-12-12, P1-15 / L-09 / R4-18 /
R1-04).

Route uang = mutasi (POST/PUT/PATCH/DELETE) yang membuat/mengubah dokumen bernilai uang atau memposting jurnal: AR/AP
invoice & pembayaran, receipt, jurnal, kas/bank, kas kecil, payroll, kasbon/reimbursement, refund/credit note, write-off,
GR, transfer, reservasi DP, redeem voucher. Middleware `core.idempotency.IdempotencyMiddleware` menghormati kunci di
SEMUA mutasi; daftar ini menentukan:
- route yang klien lamanya dicatat (log `idempotency_key_missing`) bila tanpa kunci, dan yang WAJIB berkunci untuk agen
  AI (`IDEMPOTENCY_REQUIRED=ai`, bawaan) atau semua klien (`IDEMPOTENCY_REQUIRED=all`, setelah frontend baru tersebar);
- path yang otomatis diberi kunci oleh frontend (`frontend/src/lib/moneyRoutes.generated.js`, dibuat dari berkas ini:
  `python3 scripts/gen_money_routes.py`; tes memeriksa keduanya sinkron).

Klasifikasi wajib lengkap: setiap route mutasi di bawah `MONEY_PREFIXES` harus ada di `MONEY_ROUTES` atau `NOT_MONEY`
(beserta alasan) — `tests/test_p1_idempotency_middleware.py` gagal bila ada route baru yang belum diklasifikasikan.
"""
from __future__ import annotations

import re
from functools import lru_cache
from typing import Optional

# (method, path template FastAPI, domain)
MONEY_ROUTES: tuple[tuple[str, str, str], ...] = (
    # ── AR (piutang): invoice, receipt, write-off ──
    ("POST", "/api/ar/invoices", "ar"),
    ("PUT", "/api/ar/invoices/{invoice_id}", "ar"),
    ("POST", "/api/ar/invoices/{invoice_id}/send", "ar"),
    ("POST", "/api/ar/invoices/{invoice_id}/receipt", "ar"),
    ("POST", "/api/ar/invoices/{invoice_id}/write-off", "ar"),
    # ── refund / credit note ──
    ("POST", "/api/finance/credit-notes", "refund"),
    ("POST", "/api/finance/credit-notes/{nid}/submit", "refund"),
    ("POST", "/api/finance/credit-notes/{nid}/approve", "refund"),
    ("POST", "/api/finance/credit-notes/{nid}/reject", "refund"),
    ("POST", "/api/finance/credit-notes/{nid}/void", "refund"),
    # ── AP: pembayaran & payment run ──
    ("POST", "/api/finance/payments", "ap"),
    ("PATCH", "/api/finance/payments/{pay_id}", "ap"),
    ("POST", "/api/finance/payments/{pay_id}/submit", "ap"),
    ("POST", "/api/finance/payments/{pay_id}/approve", "ap"),
    ("POST", "/api/finance/payments/{pay_id}/reject", "ap"),
    ("POST", "/api/finance/payments/{pay_id}/mark-paid", "ap"),
    ("POST", "/api/finance/payments/{pay_id}/cancel", "ap"),
    ("POST", "/api/finance/payments/{pay_id}/cancellation", "ap"),
    ("POST", "/api/finance/payments/{pay_id}/cancellation/withdraw", "ap"),
    ("POST", "/api/finance/payments/{pay_id}/cancellation/approve", "ap"),
    ("POST", "/api/finance/payments/{pay_id}/cancellation/reject", "ap"),
    ("POST", "/api/finance/payment-runs", "ap"),
    ("PATCH", "/api/finance/payment-runs/{run_id}", "ap"),
    ("POST", "/api/finance/payment-runs/{run_id}/confirm", "ap"),
    ("POST", "/api/finance/payment-runs/{run_id}/post", "ap"),
    ("POST", "/api/finance/payment-runs/{run_id}/cancel", "ap"),
    ("POST", "/api/finance/payment-run-templates/{tmpl_id}/apply", "ap"),
    # ── jurnal ──
    ("POST", "/api/finance/journals/manual", "journal"),
    ("POST", "/api/finance/journals/{je_id}/reverse", "journal"),
    ("POST", "/api/finance/journals/requests/{rid}/post", "journal"),
    ("POST", "/api/finance/recurring-journals/{tid}/run", "journal"),
    # ── kas & bank ──
    ("POST", "/api/finance/cash-bank/vouchers", "cash_bank"),
    ("POST", "/api/finance/cash-bank/vouchers/{vid}/submit", "cash_bank"),
    ("POST", "/api/finance/cash-bank/vouchers/{vid}/approve", "cash_bank"),
    ("POST", "/api/finance/cash-bank/vouchers/{vid}/reject", "cash_bank"),
    ("POST", "/api/finance/cash-bank/vouchers/{vid}/void", "cash_bank"),
    ("POST", "/api/finance/cash-bank/transfers", "cash_bank"),
    ("POST", "/api/finance/cash-bank/transfers/{tid}/approve", "cash_bank"),
    ("POST", "/api/finance/cash-bank/transfers/{tid}/reject", "cash_bank"),
    ("POST", "/api/finance/cash-bank/transfers/{tid}/void", "cash_bank"),
    ("POST", "/api/finance/cash/accounts/{account_id}/balance", "cash_bank"),
    ("POST", "/api/finance/cash/accounts/{account_id}/reconcile", "cash_bank"),
    ("POST", "/api/finance/cash/upload-csv", "cash_bank"),
    ("POST", "/api/finance/bank-recon/sessions/{session_id}/commit", "cash_bank"),
    ("POST", "/api/finance/bank-recon/sessions/{session_id}/reverse-commit", "cash_bank"),
    ("POST", "/api/finance/bank-recon/sessions/{session_id}/bulk-auto-accept", "cash_bank"),
    ("POST", "/api/finance/bank-recon/sessions/{session_id}/apply-rules", "cash_bank"),
    ("POST", "/api/ai/finance/recon/{session_id}/apply", "cash_bank"),
    # ── kas kecil & urgent purchase (toko) ──
    ("POST", "/api/outlet/petty-cash", "petty_cash"),
    ("POST", "/api/outlet/petty-cash/{id_}/approve", "petty_cash"),
    ("POST", "/api/outlet/petty-cash/{id_}/reject", "petty_cash"),
    ("POST", "/api/outlet/urgent-purchases", "petty_cash"),
    ("POST", "/api/outlet/urgent-purchases/{id_}/approve", "petty_cash"),
    ("POST", "/api/outlet/urgent-purchases/{id_}/reject", "petty_cash"),
    # ── penjualan → jurnal ──
    ("POST", "/api/outlet/daily-sales/{id_}/validate", "sales"),
    ("POST", "/api/outlet/daily-sales/{id_}/reopen", "sales"),
    ("POST", "/api/outlet/daily-close/cash-count", "sales"),
    ("POST", "/api/imports/{batch_id}/commit", "sales"),
    ("POST", "/api/imports/{batch_id}/rollback", "sales"),
    # ── payroll, kasbon, reimbursement, service charge, insentif ──
    ("POST", "/api/hr/payroll", "payroll"),
    ("POST", "/api/hr/payroll/{p_id}/approve", "payroll"),
    ("POST", "/api/hr/payroll/{p_id}/post", "payroll"),
    ("POST", "/api/hr/payroll/{p_id}/cancel", "payroll"),
    ("POST", "/api/hr/advances", "kasbon"),
    ("POST", "/api/hr/advances/{adv_id}/submit", "kasbon"),
    ("POST", "/api/hr/advances/{adv_id}/approve", "kasbon"),
    ("POST", "/api/hr/advances/{adv_id}/reject", "kasbon"),
    ("POST", "/api/hr/advances/{adv_id}/disburse", "kasbon"),
    ("POST", "/api/hr/advances/{adv_id}/cancel", "kasbon"),
    ("POST", "/api/hr/advances/{adv_id}/installments/{period}/mark-paid", "kasbon"),
    ("POST", "/api/me/advances", "kasbon"),
    ("POST", "/api/me/advances/{adv_id}/cancel", "kasbon"),
    ("POST", "/api/me/reimbursements", "reimbursement"),
    ("POST", "/api/me/reimbursements/{rid}/cancel", "reimbursement"),
    ("POST", "/api/hr/reimbursements/{rid}/approve", "reimbursement"),
    ("POST", "/api/hr/reimbursements/{rid}/reject", "reimbursement"),
    ("POST", "/api/hr/service-charges/calculate", "payroll"),
    ("POST", "/api/hr/service-charges/{sc_id}/approve", "payroll"),
    ("POST", "/api/hr/service-charges/{sc_id}/reject", "payroll"),
    ("POST", "/api/hr/service-charges/{sc_id}/post", "payroll"),
    ("POST", "/api/hr/service-charges/{sc_id}/cancel", "payroll"),
    ("POST", "/api/hr/incentive-runs/calculate", "payroll"),
    ("POST", "/api/hr/incentive-runs/{run_id}/approve", "payroll"),
    ("POST", "/api/hr/incentive-runs/{run_id}/reject", "payroll"),
    ("POST", "/api/hr/incentive-runs/{run_id}/post", "payroll"),
    ("POST", "/api/hr/incentive-runs/{run_id}/cancel", "payroll"),
    # ── voucher (terbit/redeem) & kompensasi pelanggan ──
    ("POST", "/api/hr/vouchers/issue", "voucher"),
    ("POST", "/api/hr/vouchers/{code}/redeem", "voucher"),
    ("POST", "/api/hr/foc", "voucher"),
    ("POST", "/api/outlet/vouchers/claim", "voucher"),
    # ── GR, transfer & penyesuaian stok (valuasi → jurnal) ──
    ("POST", "/api/procurement/grs", "inventory"),
    ("POST", "/api/procurement/grs/{id_}/reverse", "inventory"),
    ("POST", "/api/procurement/grs/{id_}/approve-match", "inventory"),
    ("POST", "/api/inventory/transfers", "inventory"),
    ("POST", "/api/inventory/transfers/{id_}/send", "inventory"),
    ("POST", "/api/inventory/transfers/{id_}/receive", "inventory"),
    ("POST", "/api/inventory/transfers/{id_}/cancel", "inventory"),
    ("POST", "/api/inventory/transfers/{id_}/shortage/approve", "inventory"),
    ("POST", "/api/inventory/transfers/{id_}/shortage/fix", "inventory"),
    ("POST", "/api/inventory/adjustments", "inventory"),
    ("POST", "/api/inventory/adjustments/{id_}/approve", "inventory"),
    ("POST", "/api/inventory/waste", "inventory"),
    ("POST", "/api/inventory/waste/{id_}/approve", "inventory"),
    ("POST", "/api/inventory/opname/{id_}/submit", "inventory"),
    ("POST", "/api/inventory/opname/{id_}/approve", "inventory"),
    # ── reservasi: DP = kewajiban ──
    ("POST", "/api/reservations", "reservation"),
    ("PUT", "/api/reservations/{reservation_id}", "reservation"),
    ("DELETE", "/api/reservations/{reservation_id}", "reservation"),
    ("POST", "/api/reservations/{reservation_id}/status", "reservation"),
    ("PATCH", "/api/reservations/{reservation_id}/deposit", "reservation"),
    # ── aset tetap (perolehan, penyusutan, pelepasan, revaluasi → jurnal) ──
    ("POST", "/api/assets", "fixed_asset"),
    ("POST", "/api/assets/depreciation/post", "fixed_asset"),
    ("POST", "/api/assets/{asset_id}/depreciation/post", "fixed_asset"),
    ("POST", "/api/assets/{asset_id}/acquisition", "fixed_asset"),
    ("POST", "/api/assets/{asset_id}/dispose", "fixed_asset"),
    ("POST", "/api/assets/{asset_id}/revalue", "fixed_asset"),
    # ── persetujuan satu klik (menyetujui pembayaran/voucher/dll.) ──
    ("POST", "/api/approvals/quick-action", "approval"),
)

# Prefix domain uang: SETIAP route mutasi di bawahnya wajib diklasifikasikan (MONEY_ROUTES atau NOT_MONEY).
MONEY_PREFIXES: tuple[str, ...] = (
    "/api/ar/", "/api/finance/", "/api/outlet/petty-cash", "/api/outlet/urgent-purchases", "/api/outlet/daily-sales",
    "/api/outlet/vouchers", "/api/hr/payroll", "/api/hr/advances", "/api/hr/reimbursements", "/api/hr/service-charges",
    "/api/hr/incentive-runs", "/api/hr/vouchers", "/api/hr/foc", "/api/me/advances", "/api/me/reimbursements",
    "/api/procurement/grs", "/api/inventory/transfers", "/api/inventory/adjustments", "/api/reservations", "/api/assets",
    "/api/imports", "/api/ai/finance", "/api/approvals",
)

_CFG = "konfigurasi/master, tanpa nilai uang"
_READ = "hanya membaca/menghitung (pratinjau, analisis, ekspor)"
_STATE = "status kerja tanpa jurnal/saldo"
# Route mutasi di bawah MONEY_PREFIXES yang BUKAN mutasi uang → (method, path) : alasan.
NOT_MONEY: dict[tuple[str, str], str] = {
    ("POST", "/api/ar/customers"): _CFG,
    ("PUT", "/api/ar/customers/{customer_id}"): _CFG,
    ("POST", "/api/ar/invoices/{invoice_id}/pdf"): _READ,
    ("POST", "/api/ar/invoices/{invoice_id}/cancel"): _STATE + " (hanya draf)",
    ("POST", "/api/ar/invoices/{invoice_id}/return"): _STATE + " (hanya draf)",
    ("POST", "/api/ar/invoices/{invoice_id}/resubmit"): _STATE + " (hanya draf)",
    ("POST", "/api/ar/invoices/{invoice_id}/remind"): "kirim pengingat email/WA, tanpa nilai uang",
    ("POST", "/api/finance/cash-bank/accounts"): _CFG,
    ("PATCH", "/api/finance/cash-bank/accounts/{account_id}"): _CFG,
    ("PUT", "/api/finance/gl-mapping"): _CFG,
    ("PUT", "/api/finance/gl-mapping/petty-cash-categories"): _CFG,
    ("POST", "/api/finance/gl-mapping/autofill"): _CFG,
    ("POST", "/api/finance/recurring-journals"): "templat jurnal berulang (jurnal dibuat oleh /run)",
    ("PATCH", "/api/finance/recurring-journals/{tid}"): _CFG,
    ("POST", "/api/finance/recurring-journals/{tid}/approve"): "setujui templat (jurnalnya dibuat job/`/run`)",
    ("POST", "/api/finance/recurring-journals/{tid}/reject"): "tolak templat, " + _STATE,
    ("POST", "/api/finance/recurring-journals/{tid}/pause"): _CFG,
    ("POST", "/api/finance/recurring-journals/{tid}/resume"): _CFG,
    ("DELETE", "/api/finance/recurring-journals/{tid}"): _CFG,
    ("POST", "/api/finance/invariants/run"): "kontrol buku besar baca-saja",
    ("POST", "/api/finance/journals/requests/{rid}/reject"): "tolak pengajuan jurnal (belum ada jurnal), " + _STATE,
    ("POST", "/api/finance/periods/{period}/close"): "langkah tutup buku (transisi status periode, cakupan B1)",
    ("POST", "/api/finance/periods/{period}/lock"): "transisi status periode",
    ("POST", "/api/finance/periods/{period}/unlock"): "transisi status periode",
    ("POST", "/api/finance/payment-run-templates"): _CFG,
    ("PATCH", "/api/finance/payment-run-templates/{tmpl_id}"): _CFG,
    ("DELETE", "/api/finance/payment-run-templates/{tmpl_id}"): _CFG,
    ("POST", "/api/finance/bank-recon/upload"): "unggah mutasi bank ke sesi rekonsiliasi (belum menjurnal)",
    ("POST", "/api/finance/bank-recon/sessions/{session_id}/auto-match"): _STATE,
    ("POST", "/api/finance/bank-recon/sessions/{session_id}/rows/{row_id}/match"): _STATE,
    ("POST", "/api/finance/bank-recon/sessions/{session_id}/rows/{row_id}/unmatch"): _STATE,
    ("POST", "/api/finance/bank-recon/sessions/{session_id}/rows/{row_id}/exception"): _STATE,
    ("POST", "/api/finance/bank-recon/rules"): _CFG,
    ("POST", "/api/finance/bank-recon/rules/defaults"): _CFG,
    ("PATCH", "/api/finance/bank-recon/rules/{rule_id}"): _CFG,
    ("DELETE", "/api/finance/bank-recon/rules/{rule_id}"): _CFG,
    ("POST", "/api/finance/cash/accounts"): _CFG,
    ("PATCH", "/api/finance/cash/accounts/{account_id}"): _CFG,
    ("DELETE", "/api/finance/cash/accounts/{account_id}"): _CFG,
    ("POST", "/api/finance/payment-requests"): "modul lama dipensiunkan (410) — pakai /api/finance/payments",
    ("POST", "/api/finance/payment-requests/{pr_id}/submit"): "modul lama dipensiunkan (410)",
    ("POST", "/api/finance/payment-requests/{pr_id}/approve"): "modul lama dipensiunkan (410)",
    ("POST", "/api/finance/payment-requests/{pr_id}/reject"): "modul lama dipensiunkan (410)",
    ("POST", "/api/finance/payment-requests/{pr_id}/mark-paid"): "modul lama dipensiunkan (410)",
    ("POST", "/api/outlet/daily-sales/draft"): "draf penjualan (jurnal dibuat saat validate)",
    ("POST", "/api/outlet/daily-sales/{id_}/submit"): _STATE,
    ("POST", "/api/outlet/daily-sales/{id_}/reject"): _STATE,
    ("POST", "/api/outlet/vouchers/validate"): _READ,
    ("PUT", "/api/reservations/settings/{outlet_id}"): _CFG,
    ("POST", "/api/reservations/{reservation_id}/notify"): "kirim notifikasi ke tamu",
    ("POST", "/api/reservations/{reservation_id}/reschedule"): "ubah jadwal, tanpa nilai uang",
    ("PUT", "/api/assets/{asset_id}"): "ubah master aset (nilai buku lewat revalue/dispose)",
    ("DELETE", "/api/assets/{asset_id}"): "hapus master aset draf",
    ("POST", "/api/imports"): "pratinjau batch impor (belum menulis data bisnis)",
    ("POST", "/api/imports/upload"): "pratinjau batch impor (belum menulis data bisnis)",
    ("PATCH", "/api/imports/{batch_id}"): "ubah pemetaan pratinjau",
    ("DELETE", "/api/imports/recipes/{recipe_id}"): _CFG,
    ("POST", "/api/ai/finance/receipts/analyze"): _READ,
    ("POST", "/api/ai/finance/recon/{session_id}/analyze"): _READ,
    ("POST", "/api/ai/finance/recon/{session_id}/choose"): "pilih kemungkinan settlement di hasil analisis (belum menjurnal)",
    ("POST", "/api/ai/finance/recon-rules"): _CFG,
    ("DELETE", "/api/ai/finance/recon-rules/{rule_id}"): _CFG,
    ("POST", "/api/ai/finance/reconcile/vendor-statement"): _READ,
    ("POST", "/api/ai/finance/reconcile/non-cash"): _READ,
    ("POST", "/api/ai/finance/reconcile/export"): _READ,
    ("POST", "/api/approvals/delegations"): _CFG,
    ("DELETE", "/api/approvals/delegations/{delegation_id}"): _CFG,
    ("POST", "/api/inventory/adjustments/{id_}/reject"): _STATE,
    ("POST", "/api/inventory/transfers/{id_}/shortage/reject"): "tolak barang kurang (belum ada yang dibukukan), " + _STATE,
}

_PARAM = re.compile(r"\{[^}/]+\}")


def template_regex(template: str) -> str:
    """Template FastAPI → regex path utuh (`{x}` = satu segmen)."""
    parts = _PARAM.split(template)
    return "^" + "[^/]+".join(re.escape(p) for p in parts) + "$"


@lru_cache(maxsize=1)
def _compiled() -> tuple:
    # Template statis didahulukan agar `/api/assets/depreciation/post` tidak tertangkap `/api/assets/{asset_id}/...`.
    rows = sorted(MONEY_ROUTES, key=lambda r: (r[1].count("{"), -len(r[1])))
    return tuple((m, re.compile(template_regex(t)), t, d) for m, t, d in rows)


def match(method: str, path: str) -> Optional[tuple[str, str]]:
    """(template, domain) bila `method path` adalah mutasi uang; None bila bukan."""
    method = (method or "").upper()
    for m, rx, t, d in _compiled():
        if m == method and rx.match(path or ""):
            return t, d
    return None


def is_money_route(method: str, path: str) -> bool:
    return match(method, path) is not None


def js_module() -> str:
    """Isi `frontend/src/lib/moneyRoutes.generated.js` (dibuat `scripts/gen_money_routes.py`)."""
    rows = "\n".join(f'  ["{m}", "{t}"],' for m, t, _d in MONEY_ROUTES)
    return (
        "// DIBUAT OTOMATIS oleh scripts/gen_money_routes.py dari backend/core/money_routes.py — jangan diedit manual.\n"
        "// Route mutasi uang (audit P1-15 / L-09): lib/api.js otomatis mengirim `Idempotency-Key` per aksi pengguna.\n"
        "export const MONEY_ROUTES = [\n"
        f"{rows}\n"
        "];\n"
    )
