"""Shared constants for approval engine (entity catalogs + default workflows)."""

from core.enums import ArStatus, GrStatus, PayStatus, payment_only
from core.clock import now_iso as _now  # noqa: F401 — re-ekspor untuk modul paket ini


# Map entity_type → mongo collection
ENTITY_COLLECTIONS: dict[str, str] = {
    "purchase_request":  "purchase_requests",
    "purchase_order":    "purchase_orders",
    "stock_adjustment":  "adjustments",
    "payment_request":   "payment_requests",
    "employee_advance":  "employee_advances",
    # New entity types
    "budget":            "budgets",
    "leave_request":     "leave_requests",
    "stock_transfer":    "transfers",
    "ar_invoice":        "ar_invoices",
}

# Filter tambahan per entity: dokumen yang BUKAN entity itu walau satu koleksi. L-40 (E-40 / A1-24): `payment_requests`
# juga menyimpan PR mingguan lama (hanya-baca) — tidak masuk antrean & tidak bisa di-approve/reject sebagai Payment.
# M-194: `adjustments` juga menyimpan catatan bahan terbuang dari toko (`waste_report`), diputus manajer toko, bukan matriks.
ENTITY_FILTERS: dict[str, dict] = {
    "payment_request": payment_only(),
    "stock_adjustment": {"waste_report": {"$ne": True}},
    "stock_waste": {"waste_report": True},
    "payment_cancellation": payment_only({"status": PayStatus.PAID}),
    # M-364/M-365: tanpa penerima (toko tanpa karyawan, target tidak tercapai) = tidak ada yang bisa disetujui
    "service_charge": {"allocations.0": {"$exists": True}},
    "incentive_run": {"allocations.0": {"$exists": True}},
    "gr_price_variance": {"status": GrStatus.POSTED},
    "ar_invoice_send": {"returned_at": None},
}


def entity_view(entity_type: str, doc: dict) -> dict:
    """Dokumen seperti dibaca aturan persetujuan (`authority.decide`, antrean). Satu dokumen bisa menunggu keputusan yang
    bukan persetujuan dokumennya sendiri, jadi "pembuat" dan status menunggunya berbeda. Aman diterapkan berulang."""
    if entity_type == "ar_invoice_send":            # M-473: draf invoice pelanggan menunggu dikirim orang lain
        waiting = doc.get("status") == ArStatus.DRAFT and not doc.get("returned_at")      # dikembalikan = giliran pembuatnya
        return {**doc, "status": "submitted"} if waiting else doc
    if entity_type == "transfer_shortage":          # M-197: yang melaporkan kurang = penerimanya, di toko tujuan
        return {**doc, "created_by": doc.get("received_by") or doc.get("created_by"), "outlet_id": doc.get("to_outlet_id"),
                "created_by_name": None, "submitted_at": doc.get("shortage_at"),
                "sod_user_ids": sorted({i for i in (*(doc.get("sod_user_ids") or []), doc.get("created_by"), doc.get("sent_by")) if i})}
    if entity_type == "gr_price_variance":          # M-160: GR-nya sudah diposting; yang menunggu = selisih harga invoicenya
        waiting = doc.get("status") == GrStatus.POSTED and doc.get("match_status") == "variance"
        return {**doc, "status": "submitted"} if waiting else doc
    if entity_type == "payment_cancellation":       # M-467: yang diputus = pengajuan batalnya; pengaju ≠ pembuat Payment
        status = doc.get("cancellation_status") if doc.get("status") == PayStatus.PAID else doc.get("status")
        return {**doc, "status": status, "approval_chain": [], "created_by": doc.get("cancellation_requested_by"),
                "created_by_name": None, "submitted_at": doc.get("cancellation_requested_at")}
    return doc

# Entities that use a non-standard field name for approval status
ENTITY_STATUS_FIELD: dict[str, str] = {
    "budget": "approval_status",   # budgets use approval_status, not status
    "transfer_shortage": "shortage_status",   # M-197: kirimannya sendiri sudah `received`
}

# Status "menunggu keputusan" jenis yang tidak memakai submitted/awaiting_approval (`authority.pending_statuses`)
ENTITY_PENDING: dict[str, tuple[str, ...]] = {
    "service_charge": ("calculated",),   # dihitung HR, menunggu manajer keuangan (M-364)
    "incentive_run": ("calculated",),    # M-365
}

# Human-readable labels for all entity types
ENTITY_LABELS: dict[str, str] = {
    "purchase_request":  "Purchase Request",
    "purchase_order":    "Purchase Order",
    "stock_adjustment":  "Stock Adjustment",
    "payment_request":   "Payment Request",
    "employee_advance":  "Kasbon",
    "budget":            "Budget",
    "leave_request":     "Leave Request",
    "stock_transfer":    "Stock Transfer",
    "ar_invoice":        "AR Invoice",
}

ENTITY_LINK_BUILDERS = {
    "purchase_request":  lambda eid: f"/procurement/pr/{eid}",
    "purchase_order":    lambda eid: f"/procurement/po/{eid}",
    "stock_adjustment":  lambda _eid: "/inventory/movements-hub?type=adjustments",
    "payment_request":   lambda eid: f"/finance/payments/{eid}",   # L-40: satu halaman Payment
    "employee_advance":  lambda _eid: "/hr/compensation?tab=advances",
    "budget":            lambda eid: "/finance/budget-hub?tab=manage",
    "leave_request":     lambda eid: "/hr/leaves",
    "stock_transfer":    lambda eid: "/inventory/movements-hub?type=transfers",
    "ar_invoice":        lambda eid: "/finance/ar?tab=ar-invoices",
}


# SEC-4: tahap persetujuan memakai izin MENYETUJUI. Dulu "Procurement Manager" pada PO lolos dengan izin membuat/mengirim PO
# (dipegang staf pembelian), dan "Executive / GM" dengan izin MELIHAT dashboard. Workflow bawaan yang sudah tersimpan
# diperbarui sekali saat boot (`step_perms.migrate_stored_steps`).
PO_MANAGER = ["procurement.po.approve"]
FINANCE_MANAGER = ["finance.payment.approve"]
EXECUTIVE = ["executive.document.approve"]
OWNER = ["executive.document.approve_owner"]

# Default workflows used by seed and admin "Reset to default"
DEFAULT_WORKFLOWS: dict[str, dict] = {
    "purchase_request": {
        "entity_type": "purchase_request",
        "amount_field": None,
        "tiers": [
            {
                "min_amount": 0, "max_amount": 1000000, "label": "Tier 1 (<Rp 1jt)",
                "steps": [
                    {"label": "Procurement", "any_of_perms": ["procurement.pr.approve"]},
                ],
            },
            {
                "min_amount": 1000000, "max_amount": 10000000, "label": "Tier 2 (Rp 1jt – 10jt)",
                "steps": [
                    {"label": "Procurement Manager", "any_of_perms": ["procurement.pr.approve"]},
                    {"label": "Finance Manager",     "any_of_perms": FINANCE_MANAGER},
                ],
            },
            {
                "min_amount": 10000000, "max_amount": None, "label": "Tier 3 (>Rp 10jt)",
                "steps": [
                    {"label": "Procurement Manager", "any_of_perms": ["procurement.pr.approve"]},
                    {"label": "Finance Manager",     "any_of_perms": FINANCE_MANAGER},
                    {"label": "Executive / GM",      "any_of_perms": EXECUTIVE},
                ],
            },
        ],
    },
    "purchase_order": {
        "entity_type": "purchase_order",
        "amount_field": "grand_total",
        "tiers": [
            {
                "min_amount": 0, "max_amount": 5000000, "label": "Tier 1 (<Rp 5jt)",
                "steps": [
                    {"label": "Procurement Manager", "any_of_perms": PO_MANAGER},
                ],
            },
            {
                "min_amount": 5000000, "max_amount": 50000000, "label": "Tier 2 (Rp 5jt – 50jt)",
                "steps": [
                    {"label": "Procurement Manager", "any_of_perms": PO_MANAGER},
                    {"label": "Finance Manager",     "any_of_perms": FINANCE_MANAGER},
                ],
            },
            {
                "min_amount": 50000000, "max_amount": None, "label": "Tier 3 (>Rp 50jt)",
                "steps": [
                    {"label": "Procurement Manager", "any_of_perms": PO_MANAGER},
                    {"label": "Finance Manager",     "any_of_perms": FINANCE_MANAGER},
                    {"label": "Executive / GM",      "any_of_perms": EXECUTIVE},
                ],
            },
        ],
    },
    "stock_adjustment": {
        "entity_type": "stock_adjustment",
        "amount_field": "total_value",
        "tiers": [
            {
                "min_amount": 0, "max_amount": 500000, "label": "Tier 1 (<Rp 500rb)",
                "steps": [
                    {"label": "Inventory Approver", "any_of_perms": ["inventory.adjustment.approve"]},
                ],
            },
            {
                "min_amount": 500000, "max_amount": None, "label": "Tier 2 (≥Rp 500rb)",
                "steps": [
                    {"label": "Inventory Approver", "any_of_perms": ["inventory.adjustment.approve"]},
                    {"label": "Finance Manager",    "any_of_perms": FINANCE_MANAGER},
                ],
            },
        ],
    },
    "payment_request": {
        "entity_type": "payment_request",
        "amount_field": "amount",
        "tiers": [
            {
                "min_amount": 0, "max_amount": 10000000, "label": "Tier 1 (<Rp 10jt)",
                "steps": [
                    {"label": "Finance Manager", "any_of_perms": FINANCE_MANAGER, "deadline_hours": 24},
                ],
            },
            {
                "min_amount": 10000000, "max_amount": 50000000, "label": "Tier 2 (Rp 10jt – 50jt)",
                "steps": [
                    {"label": "Finance Manager", "any_of_perms": FINANCE_MANAGER, "deadline_hours": 24},
                    {"label": "Executive / GM",   "any_of_perms": EXECUTIVE, "deadline_hours": 48, "escalate_to_perms": ["*"]},
                ],
            },
            {
                "min_amount": 50000000, "max_amount": None, "label": "Tier 3 (>Rp 50jt)",
                "steps": [
                    {"label": "Finance Manager", "any_of_perms": FINANCE_MANAGER, "deadline_hours": 24},
                    {"label": "Executive / GM",   "any_of_perms": EXECUTIVE, "deadline_hours": 24},
                    {"label": "Owner",            "any_of_perms": OWNER, "deadline_hours": 48, "escalate_to_perms": ["*"]},
                ],
            },
        ],
    },
    "budget": {
        "entity_type": "budget",
        "amount_field": None,
        "tiers": [
            {
                "min_amount": 0, "max_amount": None, "label": "Semua Budget",
                "steps": [
                    {"label": "Finance Manager", "any_of_perms": FINANCE_MANAGER, "deadline_hours": 48},
                    {"label": "Executive / GM",  "any_of_perms": ["executive.budget.approve", *EXECUTIVE], "deadline_hours": 72, "escalate_to_perms": ["*"]},
                ],
            },
        ],
    },
    "leave_request": {
        "entity_type": "leave_request",
        "amount_field": None,
        "tiers": [
            {
                "min_amount": 0, "max_amount": None, "label": "Semua Leave",
                "steps": [
                    {"label": "HR / Outlet Manager", "any_of_perms": ["hr.leave.approve"], "deadline_hours": 24, "escalate_to_perms": ["hr.advance.approve"]},
                ],
            },
        ],
    },
    "stock_transfer": {
        "entity_type": "stock_transfer",
        "amount_field": "total_value",
        "tiers": [
            {
                "min_amount": 0, "max_amount": 5000000, "label": "Tier 1 (<Rp 5jt)",
                "steps": [
                    {"label": "Inventory Approver", "any_of_perms": ["inventory.adjustment.approve"], "deadline_hours": 4},
                ],
            },
            {
                "min_amount": 5000000, "max_amount": None, "label": "Tier 2 (≥Rp 5jt)",
                "steps": [
                    {"label": "Inventory Approver", "any_of_perms": ["inventory.adjustment.approve"], "deadline_hours": 4},
                    {"label": "Finance Manager",    "any_of_perms": FINANCE_MANAGER, "deadline_hours": 24},
                ],
            },
        ],
    },
    "ar_invoice": {
        "entity_type": "ar_invoice",
        "amount_field": "total_amount",
        "tiers": [
            {
                "min_amount": 0, "max_amount": 10000000, "label": "Tier 1 (<Rp 10jt)",
                "steps": [
                    {"label": "Finance Manager", "any_of_perms": FINANCE_MANAGER, "deadline_hours": 24},
                ],
            },
            {
                "min_amount": 10000000, "max_amount": None, "label": "Tier 2 (≥Rp 10jt)",
                "steps": [
                    {"label": "Finance Manager", "any_of_perms": FINANCE_MANAGER, "deadline_hours": 24},
                    {"label": "Executive / GM",  "any_of_perms": EXECUTIVE, "deadline_hours": 48},
                ],
            },
        ],
    },
}
