"""Register all scheduler jobs."""
from __future__ import annotations

from services._scheduler._state import _JOB_REGISTRY, _register
from services._scheduler.jobs import (
    job_anomaly_scan,
    job_low_stock_digest,
    job_ar_aging_alert,
    job_sales_reminder,
    job_payroll_due_reminder,
    job_period_close_reminder,
    job_voucher_expiry_check,
    job_service_charge_reminder,
    job_flush_logs,
    job_owner_digest,
    job_report_schedules,
    job_cms_schedule_publish,
    job_ai_auditor,
    job_ai_automations,
    job_ai_inbox,
    job_data_retention,
    job_recurring_journals,
    job_outbox_dispatch,
    job_claim_sweeper,
    job_data_invariants,
    job_inventory_batch_expiry,
    job_ops_heartbeat,
    job_held_money,
)


def _ensure_registered() -> None:
    """Register all jobs into _JOB_REGISTRY if not already done."""
    if _JOB_REGISTRY:
        return
    _register("anomaly_scan", "Anomaly Scan", "0 3 * * *", job_anomaly_scan,
               description="Scan anomali di daily sales & inventory setiap jam 03:00 WIB.")
    _register("low_stock_digest", "Low Stock Digest", "0 7 * * *", job_low_stock_digest,
               description="Kirim ringkasan stok rendah via Telegram jam 07:00 WIB.")
    _register("ar_aging_alert", "AR Aging Alert", "0 8 1 * *", job_ar_aging_alert,
               description="Alert via Telegram jika ada AR >90 hari, setiap tgl 1.")
    _register("sales_reminder", "Sales Reminder", "0 8 * * 1-6", job_sales_reminder,
               description="Ingatkan outlet yang belum input daily sales kemarin.")
    _register("payroll_due_reminder", "Payroll Due Reminder", "0 9 20,25 * *", job_payroll_due_reminder,
               description="Pengingat payroll setiap tgl 20 & 25.")
    _register("period_close_reminder", "Period Close Reminder", "0 9 27-31,1-3 * *", job_period_close_reminder,
               description="Pengingat close period akhir/awal bulan.")
    _register("voucher_expiry_check", "Voucher Expiry Check", "10 0 * * *", job_voucher_expiry_check,
               description="00:10 WIB: tandai voucher HR & voucher reward yang lewat masa berlaku menjadi expired "
                           "(L-55), lalu kabari voucher yang kedaluwarsa ≤ 7 hari.")
    _register("service_charge_reminder", "Service Charge Reminder", "0 9 25 * *", job_service_charge_reminder,
               description="Pengingat service charge belum didistribusi, tgl 25.")
    _register("flush_logs", "Flush Logs", "*/10 * * * *", job_flush_logs,
               description="Persist buffered application logs ke koleksi log_entries setiap 10 menit.")
    _register("owner_digest", "Owner Digest", "0 6 * * *", job_owner_digest,
               description="Kirim digest harian pemilik (Telegram) jam 06:00 WIB.")
    _register("report_schedules", "Report Schedules", "* * * * *", job_report_schedules,
               description="Jalankan laporan terjadwal yang jatuh tempo (cek tiap menit, WIB).")
    _register("cms_schedule_publish", "CMS Scheduled Publish", "*/15 * * * *", job_cms_schedule_publish,
               description="Publish/unpublish konten CMS terjadwal (publish_at / unpublish_at).")
    _register("ai_auditor", "AI Auditor", "30 */3 * * *", job_ai_auditor,
               description="Tiap 3 jam: pemeriksaan pengendalian internal (invoice/bukti ganda, pecah pembelian, pembuat=penyetuju, "
                           "jurnal tidak wajar, Benford, harga PO > acuan) → feed Anomali.")
    _register("ai_automations", "Monitor & Otomasi AI", "* * * * *", job_ai_automations,
              description="Jalankan monitor kondisi & instruksi terjadwal Asisten AI yang sudah waktunya.")
    _register("ai_inbox", "Kotak Masuk Email AI", "*/10 * * * *", job_ai_inbox,
              description="Baca email dokumen (IMAP) → lampiran ke Kotak Masuk Asisten AI. Nonaktif bila INBOX_IMAP_HOST kosong.")
    _register("recurring_journals", "Jurnal Berulang", "10 0 * * *", job_recurring_journals,
              description="Posting jurnal berulang (sewa, amortisasi, langganan) yang jatuh tempo, 00:10 WIB.")
    _register("outbox_dispatch", "Outbox Efek Samping", "* * * * *", job_outbox_dispatch,
              description="Kirim efek samping (notifikasi, cek anomali, harga vendor) yang dicatat atomik bersama "
                          "transaksi uang; gagal diulang dengan jeda bertahap, lalu dead-letter + alarm (P1-13).")
    _register("claim_sweeper", "Penyapu Klaim Macet", "*/10 * * * *", job_claim_sweeper,
              description="Dokumen yang macet di status antara (paying/posting/voiding…) > 15 menit: selesaikan bila "
                          "jurnalnya ada, kembalikan bila belum ada efek, selain itu alarm pemilik (L-33).")
    _register("data_invariants", "Kontrol Data Keuangan", "40 4 * * *", job_data_invariants,
              description="Rekonsiliasi harian 04:40 WIB: TB & jurnal seimbang, AR/AP/persediaan/penyusutan vs GL, "
                          "settlement PPN; gagal → alarm Finance Manager & checklist tutup buku (P1-9).")
    _register("inventory_batch_expiry", "Batch Kedaluwarsa", "25 5 * * *", job_inventory_batch_expiry,
              description="Harian 05:25 WIB: selaraskan batch dengan stok buku, tandai batch lewat tanggal kedaluwarsa, "
                          "peringatan batch hampir kedaluwarsa (ambang BATCH_EXPIRY_WARN_DAYS) & kedaluwarsa ke "
                          "pengguna stok per toko (L-48 / ADR-0013).")
    _register("ops_heartbeat", "Heartbeat Pemantau Luar", "*/5 * * * *", job_ops_heartbeat,
              description="Tiap 5 menit: DB menjawab → ping HEALTHCHECK_PING_URL (pemantau luar, mis. healthchecks.io), "
                          "tidak → <url>/fail. Pemantau membunyikan alarm bila ping berhenti. Kosong = tidak aktif.")
    _register("data_retention", "Retensi Data", "15 2 * * *", job_data_retention,
              description="Kebijakan retensi registri koleksi, 02:15 WIB: audit log, notifikasi, log aplikasi, riwayat "
                          "scheduler & sesi QA AI dipindah ke <koleksi>_archive (otomatis — dulu hanya manual); cache OCR "
                          "dihapus; percakapan/run/file AI, log WA & riwayat otomasi dihapus sesuai retention_days "
                          "kebijakan AI (UU PDP). Menggantikan job ai_retention.")
    _register("held_money", "Uang Belum Masuk Bank", "20 8 * * *", job_held_money,
              description="Harian 08:20 WIB: uang tunai toko yang belum disetor dan uang kartu/QRIS yang belum masuk bank "
                          "melewati batas hari (Business Rules › Control limits) → manajer toko + ringkasan ke keuangan.")
