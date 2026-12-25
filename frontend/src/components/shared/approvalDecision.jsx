/** Keputusan persetujuan di layar (SEC-4, M-100, M-109, M-110).
 *
 * Siapa boleh memutus dihitung server (`approval_state.viewer` / `row.viewer`, services/_approval/authority.py) — layar
 * tidak menebak dari daftar izin. Semua tombol Setujui memakai dialog ringkasan yang sama (`confirmApprove`).
 */
import { CheckCircle2, XCircle } from "lucide-react";
import { Button } from "@/components/ui/button";
import { confirmDialog, promptDialog } from "@/components/shared/confirmDialog";
import { withReason } from "@/components/shared/lowFunds";
import { fmtApprovalAmount, fmtRp } from "@/lib/format";

/** Ringkas `viewer` server. `blocked` = berwenang di tahap ini tetapi terhalang aturan dua orang (tombol mati + alasan). */
export function viewerDecision(viewer) {
  const v = viewer || {};
  return {
    canApprove: !!v.can_approve,
    canReject: !!v.can_reject,
    blocked: !v.can_approve && !!v.can_reject ? v.reason || "Anda tidak bisa menyetujui dokumen ini" : null,
    warning: (v.can_approve && v.warning) || null,
    stepLabel: v.step_label || null,
    nextStepLabel: v.next_step_label || null,
  };
}

/**
 * Dialog konfirmasi sebelum menyetujui: jenis dokumen, nomor, pihak, pengaju, toko, nominal, tahap, akibat.
 * `amountLabel` = sebutan nilainya bila bukan nominal dokumen (mis. "Lama" cuti, "Total beban" anggaran).
 * `amount` boleh rupiah (number) atau teks siap tampil (mis. "3 hari"). `action` = tombol bila bukan "Setujui" (mis. "Kirim
 * invoice"). `funds` = keadaan saldo rekening dari server: kurang → alasan wajib ditulis di dialog ini (M-019).
 * `noteLabel` = catatan wajib saat menyetujui jenis ini (mis. selisih harga barang datang).
 * → Promise<boolean | string> (teks = alasan saldo kurang, kirim lewat `withReason` di lowFunds.js; atau catatan `noteLabel`)
 */
export function confirmApprove({ label, title, party, requester, outlet, amount, amountLabel, summary, step, nextStep, effect, warning, action, funds, noteLabel, testId = "approve-confirm-dialog" }) {
  const nominal = typeof amount === "number" ? fmtRp(amount) : amount;
  const lines = [
    title,
    party && !String(title || "").includes(party) && `Pihak: ${party}`,
    requester && requester !== party && `Diajukan oleh: ${requester}`,
    outlet && `Toko: ${outlet}`,
    summary && `Isi: ${summary}`,
    `${amountLabel || "Nominal"}: ${nominal || "tidak tercatat di dokumen"}`,
    step && `Tahap: ${step}${nextStep ? ` (sesudah ini: ${nextStep})` : " (tahap terakhir)"}`,
  ].filter(Boolean).join("\n");
  const low = funds?.short ? funds.message : null;
  const cfg = {
    title: action ? `${action}?` : `Setujui ${label}?`,
    description: [lines, effect, warning && `Perhatian: ${warning}`, low && `Perhatian: ${low}`].filter(Boolean).join("\n\n"),
    confirmText: action || "Setujui",
    destructive: false,
    testId,
  };
  if (noteLabel) return promptDialog({ ...cfg, label: noteLabel, required: true, multiline: true });
  return low ? promptDialog({ ...cfg, label: "Alasan tetap dilanjutkan", required: true }) : confirmDialog(cfg);
}

export const CANCEL_PAYMENT_EFFECT = "Jurnal pembayaran dibalik, tagihannya terbuka lagi sebesar yang dibayar, dan PPh yang dipotong ikut batal. "
  + "Payment ini tidak bisa dibayar lagi. Bila perlu dibayar ulang, buat Payment baru.";

/** Uang karyawan hitungan HR (M-364, M-365). */
export const STAFF_PAY_EFFECT = "Sesudah disetujui, bukukan di Keuangan › Uang Karyawan supaya ikut payroll bulan itu.";

/** Akibat tombol antrean yang bukan persetujuan biasa. */
const QUEUE_EFFECTS = {
  ar_invoice_send: "Jurnal piutang dibuat dan piutang ini mulai dihitung. Sesudah dikirim, invoice tidak bisa diedit.",
  payment_cancellation: CANCEL_PAYMENT_EFFECT,
  service_charge: STAFF_PAY_EFFECT,
  incentive_run: STAFF_PAY_EFFECT,
  gr_price_variance: "Hutangnya bisa dibayar, tetap sebesar harga PO. Selisih dengan invoice vendor diselesaikan lewat nota debit/kredit.",
};

/** Isi `confirmApprove` dari satu baris antrean (/approvals/queue). */
export function confirmQueueItem(it, title) {
  return confirmApprove({
    label: it.label || "dokumen",
    title,
    party: it.party,
    requester: it.requested_by_name || it.created_by_name,
    outlet: it.outlet_name,
    amount: it.amount != null || it.days_count != null || it.amount_unknown ? fmtApprovalAmount(it) : null,
    amountLabel: it.days_count != null || ["Jam", "Hari"].includes(it.amount_label) ? "Lama" : it.entity_type === "budget" ? "Total beban" : null,
    summary: it.summary,
    step: it.is_legacy ? null : it.current_step_label,
    nextStep: it.next_step_label,
    warning: it.approve_warning,
    action: it.approve_label,
    effect: QUEUE_EFFECTS[it.entity_type],
    funds: it.funds,
    noteLabel: it.note_label,
  });
}

/** Isi dokumen yang dilihat penyetujunya, ikut dikirim: sudah diubah orang lain → server menolak (M-473). */
export const seenVersion = (it) => (it.version == null ? {} : { version: it.version, total_amount: it.amount ?? 0 });

/** Ditolak karena keadaannya sudah lain (diputus/diubah orang lain, izin berubah) → daftar di layar harus dimuat ulang. */
export const isStale = (e) => [403, 404, 409].includes(e?.response?.status);

/** Body quick-action menyetujui dari jawaban `confirmQueueItem`: catatan wajib → `note`, alasan saldo kurang → `low_funds_reason`. */
export const approveBody = (it, ok, body) => (it.note_label ? { ...body, note: ok } : withReason(ok, body));

/** Tombol Tolak + Setujui halaman dokumen. Terhalang aturan dua orang → Setujui mati, alasannya di `ApprovalNote`. */
export function ApprovalButtons({ viewer, busy = false, onApprove, onReject, prefix, noteId, approveLabel = "Setujui" }) {
  const { canApprove, canReject, blocked } = viewerDecision(viewer);
  return (
    <>
      {canReject && (
        <Button onClick={onReject} disabled={busy} variant="outline" className="text-destructive hover:text-destructive"
          data-testid={`${prefix}-reject`}>
          <XCircle /> Tolak
        </Button>
      )}
      {(canApprove || blocked) && (
        <Button onClick={onApprove} disabled={busy || !!blocked} title={blocked || undefined}
          aria-describedby={blocked ? noteId : undefined} data-testid={`${prefix}-approve`}>
          <CheckCircle2 /> {approveLabel}
        </Button>
      )}
    </>
  );
}

/** Pengganti tombol Setujui di baris daftar bila penggunanya terhalang aturan dua orang (pembuat / sudah menyetujui). */
export function approveBlockedNote(viewer, testId) {
  const { blocked } = viewerDecision(viewer);
  return blocked ? <span className="text-xs text-muted-foreground" title={blocked} data-testid={testId}>Perlu orang lain</span> : null;
}

/** Satu kalimat di bawah progres: tahap sekarang + boleh/tidaknya pengguna ini, dan akibatnya bila menyetujui. */
export function ApprovalNote({ viewer, id, testId }) {
  const { canApprove, blocked, warning, stepLabel } = viewerDecision(viewer);
  if (!viewer || viewer.code === "NOT_PENDING") return null;
  return (
    <div id={id} className="text-xs text-muted-foreground mt-3 space-y-1" data-testid={testId}>
      <p>
        Tahap saat ini: <b>{stepLabel}</b>.{" "}
        {canApprove ? "Anda berwenang menyetujui di tahap ini." : blocked || "Menunggu penyetuju tahap ini."}
      </p>
      {warning && <p className="text-amber-800 dark:text-amber-400">{warning}</p>}
    </div>
  );
}
