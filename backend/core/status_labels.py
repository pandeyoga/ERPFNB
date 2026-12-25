"""Nama status dokumen untuk kalimat ke pengguna, sama persis dengan yang tampil di layar.

Sumbernya kamus `STATUS` di `frontend/src/components/shared/StatusPill.jsx`; kesamaannya dijaga `tests/test_keputusan_s_2.py`.
Pesan galat memakai `status_label(doc["status"])`, bukan kode statusnya ("receiving", "variance_approved").
"""
from __future__ import annotations

from typing import Optional

STATUS_LABELS: dict[str, str] = {
    "active": "Aktif",
    "ended": "Berakhir",
    "draft": "Draft",
    "open": "Terbuka",
    "pending": "Menunggu",
    "submitted": "Diajukan",
    "awaiting_approval": "Menunggu Approval",
    "pending_approval": "Menunggu Approval",
    "validating": "Sedang Divalidasi",
    "validated": "Tervalidasi",
    "approved": "Disetujui",
    "rejected": "Ditolak",
    "in_progress": "Dalam Proses",
    "confirmed": "Dikonfirmasi",
    "sending": "Mengirim",
    "sent": "Terkirim",
    "in_transit": "Dalam Perjalanan",
    "receiving": "Proses Terima",
    "received": "Diterima",
    "partial": "Partial",
    "overdue": "Overdue",
    "written_off": "Written Off",
    "locked": "Dikunci",
    "converted": "Dikonversi",
    "converted_to_po": "Dikonversi ke PO",
    "posting": "Posting",
    "posted": "Posted",
    "paying": "Proses Bayar",
    "paid": "Dibayar",
    "cancelling": "Proses Batal",
    "cancelled": "Dibatalkan",
    "reversing": "Proses Batal",
    "reversed": "Reversed",
    "variance": "Selisih Harga",
    "variance_approved": "Selisih Disetujui",
    "calculated": "Dihitung",
    "repaying": "Cicilan Berjalan",
    "to_disburse": "Menunggu Dicairkan",
    "disbursing": "Proses Dicairkan",
    "settled": "Lunas",
    "issued": "Diterbitkan",
    "redeemed": "Ditukar",
    "expired": "Kedaluwarsa",
    "completed": "Selesai",
    "closed": "Ditutup",
    "voiding": "Proses Batal",
    "void": "Void",
    "rescheduled": "Dijadwal Ulang",
    "waitlist": "Waitlist",
    "seated": "Sudah Datang",
    "no_show": "Tidak Hadir",
}


def status_label(status: Optional[str]) -> str:
    """Status yang belum terdaftar ditulis sebagai kata biasa (aturan yang sama dengan StatusPill), kosong = "—"."""
    key = str(status or "").lower()
    if not key:
        return "—"
    return STATUS_LABELS.get(key) or key.replace("_", " ").capitalize()


def moved_on(what: str, status: Optional[str], then: str) -> str:
    """Kalimat untuk yang kalah cepat: dokumennya sudah diproses orang lain (atau klik kedua) sejak halamannya dibuka."""
    return f"{what} sekarang berstatus {status_label(status)}, jadi {then}. Muat ulang halaman."
