"""Kosakata pusat dokumen uang & metode bayar (audit data 2026-12-12, P2-2).

L-40 (E-64 / A1-28, E-40 / A1-24): status dokumen uang dulu literal tersebar (268 literal vs 24 enum) — pembaca mencari
nilai yang tidak pernah ditulis (AP `overdue`, GR `completed`/`received`, AR `void`, JE `reversed`, periode `closing`)
sehingga hasilnya kosong diam-diam. Satu sumber di sini: penulis & pembaca memakai konstanta yang sama, dan
`tests/test_p2_enums.py` memindai literal status pada query/update koleksi di `STATUS_VOCAB` lalu menolak nilai di luar
kosakata. Semantik transisi tetap milik modul pemilik + `core/claims.py` (modul ini hanya kamus nilai).
`movement_type` persediaan: `services/_inventory/movement_types.py` (P1-3).

L-41 (E-62 / C-06, A1-30): `PaymentMethodType` = satu daftar tipe `payment_methods.type` → perlakuan jurnal
(`services/_journal/_common.py`). Tipe di luar daftar ditolak; `voucher`/`other` wajib akun GL eksplisit; QRIS/kartu/
e-wallet tidak pernah langsung ke bank.

Konstanta berupa `str` biasa (bukan `Enum`) agar aman untuk BSON, JSON, dan perbandingan dengan data lama.
"""
from __future__ import annotations

from typing import Optional


class PayStatus:
    """`payment_requests.status` — Payment (PAY), penulis `services/payment_service.py` (+ mesin approval,
    `services/_finance/payment_runs.py`, `payment_run_templates.py`)."""
    DRAFT = "draft"
    SUBMITTED = "submitted"
    AWAITING_APPROVAL = "awaiting_approval"
    APPROVED = "approved"
    PAYING = "paying"              # klaim mark-paid / payment run sedang berjalan
    PAID = "paid"
    CANCELLING = "cancelling"      # klaim pengesahan pembatalan Payment yang sudah dibayar (M-467) sedang berjalan
    REJECTED = "rejected"
    CANCELLED = "cancelled"
    ALL = frozenset({DRAFT, SUBMITTED, AWAITING_APPROVAL, APPROVED, PAYING, PAID, CANCELLING, REJECTED, CANCELLED})
    AWAITING = (SUBMITTED, AWAITING_APPROVAL)
    UNPAID = (DRAFT, SUBMITTED, AWAITING_APPROVAL, APPROVED)
    OPEN = UNPAID + (PAYING,)      # belum paid/rejected/cancelled — menahan sisa hutang GR/AP
    CANCELLABLE = (DRAFT, SUBMITTED, AWAITING_APPROVAL, APPROVED, REJECTED)


class PayCancelStatus:
    """`payment_requests.cancellation_status` — pengajuan pembatalan Payment yang sudah dibayar (M-467,
    `services/_finance/payment_cancellation.py`). Status Payment tetap `paid` sampai disahkan orang kedua."""
    SUBMITTED = "submitted"
    APPROVED = "approved"
    REJECTED = "rejected"
    WITHDRAWN = "withdrawn"
    ALL = frozenset({SUBMITTED, APPROVED, REJECTED, WITHDRAWN})


class PayKind:
    """`payment_requests.kind` — diskriminator skema (L-40 / E-40 / A1-24). Satu bentuk tulis: `PAYMENT`
    (`payment_service.new_payment_doc`). `LEGACY_WEEKLY` = Payment Request mingguan lama (`items[]`, `period_week`,
    modul dipensiunkan P0-04) — hanya-baca, tidak pernah ikut alur Payment/approval/payment run."""
    PAYMENT = "payment"
    LEGACY_WEEKLY = "legacy_weekly_pr"
    ALL = frozenset({PAYMENT, LEGACY_WEEKLY})


def payment_only(q: Optional[dict] = None) -> dict:
    """Filter Mongo: hanya Payment (PAY). Dokumen mingguan lama tidak ikut — yang sudah ditandai migrasi (`kind`) maupun
    yang belum (bentuk lama selalu punya `period_week`)."""
    return {**(q or {}), "kind": {"$ne": PayKind.LEGACY_WEEKLY}, "period_week": {"$exists": False}}


def legacy_weekly_only(q: Optional[dict] = None) -> dict:
    """Filter Mongo: hanya Payment Request mingguan lama (ditandai atau belum termigrasi)."""
    return {**(q or {}), "$or": [{"kind": PayKind.LEGACY_WEEKLY}, {"period_week": {"$exists": True}}]}


def is_legacy_weekly(doc: Optional[dict]) -> bool:
    d = doc or {}
    return d.get("kind") == PayKind.LEGACY_WEEKLY or "period_week" in d


class PaymentRunStatus:
    """`payment_runs.status` (`services/_finance/payment_runs.py`)."""
    DRAFT = "draft"
    CONFIRMED = "confirmed"
    POSTING = "posting"            # klaim eksekusi
    POSTED = "posted"
    CANCELLED = "cancelled"
    ALL = frozenset({DRAFT, CONFIRMED, POSTING, POSTED, CANCELLED})


class ApStatus:
    """`ap_ledgers.status` (`services/_finance/ap_settlement.py`, pembatalan GR di `procurement_service`). Jatuh tempo
    TIDAK disimpan sebagai status (`overdue` tidak pernah ditulis) — hitung dari `due_date`."""
    OPEN = "open"
    PARTIAL = "partial"
    PAID = "paid"
    CANCELLED = "cancelled"
    ALL = frozenset({OPEN, PARTIAL, PAID, CANCELLED})
    OUTSTANDING = (OPEN, PARTIAL)


class ArStatus:
    """`ar_invoices.status` (`services/_ar/`, `credit_note_service`). `overdue` disimpan oleh nota kredit & diturunkan saat
    dibaca (status turunan — L-35). Batal = `cancelled` (ejaan `void` tidak pernah ditulis): hanya draf yang bisa
    dibatalkan (`_ar/draft.cancel_draft`); yang sudah terkirim dikoreksi lewat nota kredit."""
    DRAFT = "draft"
    SENDING = "sending"                      # klaim terbit draft → sent (`_ar/invoice.mark_sent`, P3/F2 temuan b)
    SENT = "sent"
    PARTIAL = "partial"
    OVERDUE = "overdue"
    PAID = "paid"
    CREDITED = "credited"
    WRITING_OFF = "writing_off"              # klaim write-off (`_ar/write_off.py`)
    WRITTEN_OFF = "written_off"
    CANCELLED = "cancelled"
    ALL = frozenset({DRAFT, SENDING, SENT, PARTIAL, OVERDUE, PAID, CREDITED, WRITING_OFF, WRITTEN_OFF, CANCELLED})
    RECEIVABLE = (SENT, PARTIAL, OVERDUE)    # boleh menerima pembayaran
    NOT_IN_SUBLEDGER = (DRAFT, CANCELLED)


class GrStatus:
    """`goods_receipts.status` (`services/procurement_service.py`). `completed`/`received` tidak pernah ditulis."""
    POSTED = "posted"
    REJECTED = "rejected"
    REVERSING = "reversing"
    REVERSED = "reversed"
    ALL = frozenset({POSTED, REJECTED, REVERSING, REVERSED})
    VOIDED = (REVERSING, REVERSED, REJECTED)   # tidak punya hutang


class GrPaymentStatus:
    """`goods_receipts.payment_status` (`services/_finance/ap_settlement.refresh_gr_payment_status`)."""
    UNPAID = "unpaid"
    PARTIAL = "partial"
    PAID = "paid"
    ALL = frozenset({UNPAID, PARTIAL, PAID})


class PoStatus:
    """`purchase_orders.status` (`services/procurement_service.py` + mesin approval)."""
    DRAFT = "draft"
    AWAITING_APPROVAL = "awaiting_approval"
    APPROVED = "approved"
    REJECTED = "rejected"
    SENT = "sent"
    PARTIAL = "partial"
    RECEIVED = "received"
    CLOSED = "closed"
    CANCELLED = "cancelled"
    ALL = frozenset({DRAFT, AWAITING_APPROVAL, APPROVED, REJECTED, SENT, PARTIAL, RECEIVED, CLOSED, CANCELLED})


class JournalStatus:
    """`journal_entries.status` (A1-28): hanya `posted` dan `void` (kompensasi lama, L-51) yang pernah ditulis. Jurnal
    yang dibalik TETAP `posted` dengan flag `reversed: true` + `reversal_je_id`; jurnal pembaliknya `reversal_of`.
    Tidak ada status `draft`/`reversed`."""
    POSTED = "posted"
    VOID = "void"
    ALL = frozenset({POSTED, VOID})


class PeriodStatus:
    """`accounting_periods.status` (`services/_period/transitions.py`, A1-28): `closing` tidak pernah ditulis."""
    OPEN = "open"
    CLOSED = "closed"
    LOCKED = "locked"
    ALL = frozenset({OPEN, CLOSED, LOCKED})


class OpnameStatus:
    """`opname_sessions.status` (`services/inventory_service.py`, `services/_inventory/opname_approval.py`; M-187).
    `submitted` = data lama: selisihnya sudah dibukukan saat diajukan (tampil sebagai `posted`), tidak ditulis lagi."""
    IN_PROGRESS = "in_progress"
    SUBMITTING = "submitting"              # klaim pengajuan sedang berjalan
    AWAITING_APPROVAL = "awaiting_approval"  # selisih di atas batas: stok & jurnal belum berubah
    POSTING = "posting"                    # klaim pengesahan sedang berjalan
    POSTED = "posted"
    SUBMITTED = "submitted"
    CANCELLED = "cancelled"
    ALL = frozenset({IN_PROGRESS, SUBMITTING, AWAITING_APPROVAL, POSTING, POSTED, SUBMITTED, CANCELLED})
    WAITING = (AWAITING_APPROVAL, POSTING)
    BOOKED = (POSTED, SUBMITTED)           # selisihnya sudah masuk stok & jurnal


class ShortageStatus:
    """`transfers.shortage_status` — barang kurang pada kiriman antar toko (`services/_inventory/transfer_shortage.py`; M-197).
    Kosong = diterima lengkap atau data lama (kurangnya langsung dibukukan)."""
    BOOKED = "booked"                      # sampai batas: langsung dibukukan rugi
    AWAITING_APPROVAL = "awaiting_approval"
    POSTING = "posting"                    # klaim keputusan/perbaikan sedang berjalan
    APPROVED = "approved"
    REJECTED = "rejected"
    RESOLVED = "resolved"                  # ditolak lalu semua barangnya ketemu
    ALL = frozenset({BOOKED, AWAITING_APPROVAL, POSTING, APPROVED, REJECTED, RESOLVED})
    IN_TRANSIT = (AWAITING_APPROVAL, POSTING, REJECTED)   # nilainya masih di akun persediaan dalam perjalanan


class SiteMessageStatus:
    """`site_messages.status` (`services/site_message_service.py`, M-309): belum dibalas → dibalas → selesai."""
    NEW = "new"
    REPLIED = "replied"
    DONE = "done"
    ALL = frozenset({NEW, REPLIED, DONE})


# (koleksi, field) → kosakata sah. Dipakai tes registri (literal status di query/update kode) & migrasi.
STATUS_VOCAB: dict[tuple[str, str], frozenset] = {
    ("payment_requests", "status"): PayStatus.ALL,
    ("payment_requests", "cancellation_status"): PayCancelStatus.ALL,
    ("payment_runs", "status"): PaymentRunStatus.ALL,
    ("ap_ledgers", "status"): ApStatus.ALL,
    ("ar_invoices", "status"): ArStatus.ALL,
    ("goods_receipts", "status"): GrStatus.ALL,
    ("goods_receipts", "payment_status"): GrPaymentStatus.ALL,
    ("purchase_orders", "status"): PoStatus.ALL,
    ("journal_entries", "status"): JournalStatus.ALL,
    ("accounting_periods", "status"): PeriodStatus.ALL,
    ("opname_sessions", "status"): OpnameStatus.ALL,
    ("transfers", "shortage_status"): ShortageStatus.ALL,
    ("site_messages", "status"): SiteMessageStatus.ALL,
}


class PaymentMethodType:
    """`payment_methods.type` → akun jurnal (L-41; perlakuan di `services/_journal/_common.py`).

    - `cash` → Kas di Tangan; `transfer` → rekening bank metode (atau Bank utama). Hanya dua tipe ini yang langsung
      ke rekening bank metode.
    - `qris`/`card`/`ewallet` (`SETTLES_LATER`) → Piutang kartu/QRIS: dana cair T+n DIKURANGI MDR, jadi tidak pernah
      dibukukan bruto ke bank (A1-30). `bank_account_id` metode = rekening tujuan settlement (rekonsiliasi); MDR diakui
      saat settlement (Dr Bank neto + Dr Biaya MDR / Cr Piutang kartu).
    - `marketplace` → Piutang marketplace; `deposit` → Uang Muka Pelanggan (DP reservasi, L-18).
    - `voucher`/`other` (`NEEDS_ACCOUNT`) → WAJIB akun GL eksplisit (`gl_account_id`); tanpa pemetaan transaksi ditolak
      (dulu jatuh ke Kas diam-diam — E-62/C-06).
    """
    CASH = "cash"
    TRANSFER = "transfer"
    QRIS = "qris"
    CARD = "card"
    EWALLET = "ewallet"
    MARKETPLACE = "marketplace"
    DEPOSIT = "deposit"
    VOUCHER = "voucher"
    OTHER = "other"
    LABELS: dict[str, str] = {
        CASH: "Tunai", TRANSFER: "Transfer", QRIS: "QRIS", CARD: "Kartu debit/kredit (EDC)", EWALLET: "E-wallet",
        MARKETPLACE: "Marketplace (GoFood/Grab/Shopee)", DEPOSIT: "DP Reservasi", VOUCHER: "Voucher", OTHER: "Lainnya",
    }
    ALL = frozenset(LABELS)
    SETTLES_LATER = frozenset({QRIS, CARD, EWALLET})
    DIRECT_TO_BANK = frozenset({CASH, TRANSFER})      # boleh memakai rekening bank metode sebagai akun debit/kredit
    RECEIPT_ONLY = frozenset({MARKETPLACE, DEPOSIT})  # tidak bisa dipakai membayar keluar
    NEEDS_ACCOUNT = frozenset({VOUCHER, OTHER})
    # Ejaan lain yang dipakai form/impor/kontrak → tipe kanonis
    ALIASES: dict[str, str] = {
        "e-wallet": EWALLET, "e_wallet": EWALLET, "edc": CARD, "debit": CARD, "credit": CARD, "kartu": CARD,
        "bank_transfer": TRANSFER, "transfer_bank": TRANSFER, "virtual_account": TRANSFER, "giro": TRANSFER,
        "tunai": CASH,
    }


def normalize_payment_type(value) -> Optional[str]:
    """Tipe metode bayar kanonis, atau None bila tidak dikenal (pemanggil wajib menolak, bukan menebak kas)."""
    t = str(value or "").strip().lower()
    if t in PaymentMethodType.ALL:
        return t
    return PaymentMethodType.ALIASES.get(t)
