/**
 * auditLabels.js — label Bahasa Indonesia untuk kode aksi Audit Log (`audit_log.action`, ditulis backend lewat
 * `core/audit.log(action=…)` dan helper `_audit(...)` modul). Bahasa sesuai DESIGN_SYSTEM §10.5: kejadian/status ID
 * ("Dibuat", "Disetujui"), istilah teknis EN tetap (Login, Posted, Written Off, 2FA, Outbox).
 *
 * Kode tidak dikenal tetap tampil (di-humanize) — filter Audit Log memakai kode mentah, jadi kode selalu ada di
 * tooltip. Menambah aksi audit baru di backend → tambah barisnya di sini.
 */

/** kode → [label, tone]. tone: success | info | warning | danger | security | neutral */
const ACTIONS = {
  // ── Autentikasi & sesi
  login: ["Login", "security"],
  logout: ["Logout", "neutral"],
  login_failed: ["Login gagal", "danger"],
  refresh_reuse: ["Refresh token dipakai ulang", "danger"],
  change_password: ["Password diganti", "info"],
  reset_password: ["Password direset", "warning"],
  // ── 2FA (TOTP)
  mfa_setup: ["Aktivasi 2FA dimulai", "info"],
  mfa_enable: ["2FA diaktifkan", "success"],
  mfa_disable: ["2FA dinonaktifkan", "danger"],
  mfa_verify_failed: ["Kode 2FA salah", "danger"],
  mfa_recovery_used: ["Kode pemulihan 2FA dipakai", "warning"],
  mfa_recovery_regenerated: ["Kode pemulihan 2FA dibuat ulang", "info"],
  mfa_reset: ["2FA direset admin", "danger"],
  // ── CRUD umum
  create: ["Dibuat", "success"],
  update: ["Diedit", "info"],
  delete: ["Dihapus", "danger"],
  set: ["Diatur", "info"],
  activate: ["Diaktifkan", "success"],
  enable: ["Diaktifkan", "success"],
  disable: ["Dinonaktifkan", "warning"],
  adjust_points: ["Poin disesuaikan", "warning"],
  record_acquisition: ["Perolehan aset dicatat", "success"],
  deactivate: ["Dinonaktifkan", "warning"],
  deactivate_duplicate: ["Duplikat dinonaktifkan", "warning"],
  archive: ["Diarsipkan", "neutral"],
  merge: ["Digabung", "info"],
  reset: ["Direset", "warning"],
  restore: ["Dipulihkan", "warning"],
  save_version: ["Versi disimpan", "info"],
  upload: ["Diunggah", "neutral"],
  import: ["Diimpor", "info"],
  export: ["Diekspor", "neutral"],
  export_download: ["Ekspor diunduh", "neutral"],
  backup_download: ["Backup diunduh", "warning"],
  erase: ["Dihapus permanen", "danger"],
  // ── Persetujuan & dokumen
  submit: ["Diajukan", "info"],
  approve: ["Disetujui", "success"],
  approved: ["Disetujui", "success"],
  approve_step: ["Step disetujui", "success"],
  approve_match_variance: ["Selisih match disetujui", "success"],
  reject: ["Ditolak", "danger"],
  rejected: ["Ditolak", "danger"],
  reject_step: ["Step ditolak", "danger"],
  reject_request: ["Pengajuan ditolak", "danger"],
  cancel: ["Dibatalkan", "warning"],
  confirm: ["Dikonfirmasi", "success"],
  close: ["Ditutup", "neutral"],
  close_remainder: ["Sisa ditutup", "neutral"],
  reopen: ["Dibuka ulang", "warning"],
  validate: ["Divalidasi", "success"],
  receive: ["Diterima", "success"],
  send: ["Dikirim", "info"],
  email: ["Email dikirim", "info"],
  issue: ["Diterbitkan", "info"],
  redeem: ["Ditukar", "info"],
  grant: ["Diberikan", "info"],
  calculate: ["Dihitung", "info"],
  start: ["Dimulai", "info"],
  sod_override: ["Override SoD", "danger"],
  // ── Akuntansi & kas
  post: ["Posted", "success"],
  post_now: ["Posted langsung", "success"],
  post_manual: ["Posted (manual)", "success"],
  post_request: ["Posting diajukan", "info"],
  reverse: ["Reversal", "warning"],
  reversal: ["Reversal", "warning"],
  "auto-reverse": ["Reversal otomatis", "warning"],
  resettle: ["Settlement ulang", "warning"],
  record_nsfp: ["NSFP dicatat", "info"],
  write_off: ["Written Off", "warning"],
  mark_paid: ["Ditandai dibayar", "success"],
  execute: ["Dijalankan", "info"],
  apply: ["Diterapkan", "info"],
  apply_rules: ["Aturan rekonsiliasi diterapkan", "info"],
  auto_match: ["Match otomatis", "info"],
  manual_match: ["Match manual", "info"],
  bulk_accept: ["Diterima massal", "info"],
  exception: ["Ditandai exception", "warning"],
  commit: ["Diterapkan", "info"],
  reverse_commit: ["Penerapan dibatalkan", "warning"],
  rollback: ["Rollback", "warning"],
  "cash_account.create": ["Akun cash dibuat", "success"],
  "cash_account.update": ["Akun cash diedit", "info"],
  "cash_account.delete": ["Akun cash dihapus", "danger"],
  "cash_account.balance_update": ["Saldo cash diperbarui", "info"],
  "cash_account.reconcile": ["Akun cash direkonsiliasi", "success"],
  // ── Bulk import & data
  "bulk_import.preview": ["Pratinjau bulk import", "neutral"],
  "bulk_import.commit": ["Bulk import diterapkan", "info"],
  "bulk_import.template.download": ["Template bulk import diunduh", "neutral"],
  // ── AI & otomasi
  propose: ["Diusulkan AI", "info"],
  simulate: ["Disimulasikan", "neutral"],
  run: ["Dijalankan", "info"],
  delete_my_data: ["Data saya dihapus", "danger"],
  // ── Operasional (alarm & outbox)
  "claim_sweep.alert": ["Alarm klaim macet", "warning"],
  "outbox.dead": ["Outbox gagal permanen", "danger"],
  "outbox.retry": ["Outbox dikirim ulang", "warning"],
};

/** Tint badge sesuai DESIGN_SYSTEM §7: bg-*-500/15 + teks -800 + dark:-400. */
export const AUDIT_TONE_CLASS = {
  success: "bg-emerald-500/15 text-emerald-800 dark:text-emerald-400",
  info: "bg-blue-500/15 text-blue-800 dark:text-blue-400",
  warning: "bg-amber-500/15 text-amber-800 dark:text-amber-400",
  danger: "bg-red-500/15 text-red-800 dark:text-red-400",
  security: "bg-cyan-500/15 text-cyan-800 dark:text-cyan-400",
  neutral: "bg-muted text-foreground",
};

/** Kode audit yang dikenal (urut abjad) — untuk saran di filter aksi. */
export const AUDIT_ACTION_CODES = Object.keys(ACTIONS).sort();

function humanize(code) {
  const s = String(code).replace(/[._-]+/g, " ").trim();
  return s ? s.charAt(0).toUpperCase() + s.slice(1) : "—";
}

/** Label Indonesia aksi audit; kode asing → di-humanize ("foo_bar" → "Foo bar"). */
export function auditActionLabel(code) {
  if (code === null || code === undefined || code === "") return "—";
  return (ACTIONS[code] || ACTIONS[String(code).toLowerCase()] || [humanize(code)])[0];
}

/** Pelaku yang bukan pengguna ERP: member aplikasi (`customer:<id>`, ditulis `customer_service.member_actor`) dan proses
 *  otomatis; id pengguna yang namanya tidak ditemukan → 8 karakter pertama. */
export function auditActorLabel(userId) {
  const id = String(userId || "");
  if (id.startsWith("customer:")) return "Member";
  if (!id || /^(system|seed)\b/.test(id)) return "Sistem";
  return id.length > 8 ? `${id.slice(0, 8)}…` : id;
}

/** Kelas warna badge aksi audit (kode asing → netral). */
export function auditActionClass(code) {
  const tone = (ACTIONS[code] || ACTIONS[String(code || "").toLowerCase()] || [null, "neutral"])[1];
  return AUDIT_TONE_CLASS[tone] || AUDIT_TONE_CLASS.neutral;
}
