/** Payment Request detail with approval chain + actions.
 *  Phase 3: PeriodLockBanner on the Mark Paid dialog blocks submit when payment_date period is locked.
 */
import { useEffect, useState, useCallback } from "react";
import { Link, useNavigate, useParams } from "react-router-dom";
import { Banknote, CreditCard, ArrowLeft, ExternalLink } from "lucide-react";
import api, { unwrap } from "@/lib/api";
import { Button } from "@/components/ui/button";
import SimpleSelect from "@/components/shared/SimpleSelect";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Textarea } from "@/components/ui/textarea";
import { Dialog, DialogContent, DialogHeader, DialogTitle, DialogFooter } from "@/components/ui/dialog";
import LoadingState from "@/components/shared/LoadingState";
import StatusPill from "@/components/shared/StatusPill";
import ApprovalChain from "@/components/shared/ApprovalChain";
import PeriodLockBanner from "@/components/shared/PeriodLockBanner";
import PageHeader from "@/components/shared/PageHeader";
import EmptyState from "@/components/shared/EmptyState";
import { fmtRp, fmtDate, fmtDateTime, todayJakartaISO } from "@/lib/format";
import { toast } from "sonner";
import KeyFacts from "@/components/shared/KeyFacts";
import { ApprovalButtons, ApprovalNote, CANCEL_PAYMENT_EFFECT, confirmApprove, isStale, viewerDecision } from "@/components/shared/approvalDecision";
import { promptDialog } from "@/components/shared/confirmDialog";
import { postMoneyOut, withReason } from "@/components/shared/lowFunds";
import { useAuth } from "@/lib/auth";
import { permitted } from "@/lib/portalGate";
import { canOpenPath } from "@/lib/unifiedNav";
import { activeOnly } from "./cashBankShared";

const LIST_PATH = "/finance/ap?tab=payments";

export default function PaymentDetail() {
  const { id } = useParams();
  const navigate = useNavigate();
  const { user } = useAuth();
  // Penyetuju tanpa akses modul Keuangan membuka halaman ini dari Pusat Persetujuan (/my-approvals/payment/:id)
  const [backPath, backLabel] = canOpenPath(user, LIST_PATH)
    ? [LIST_PATH, "Kembali ke Payments"] : ["/my-approvals", "Kembali ke Pusat Persetujuan"];
  const [doc, setDoc] = useState(null);
  const [loading, setLoading] = useState(true);
  const [acting, setActing] = useState(false);
  const [showReject, setShowReject] = useState(false);
  const [showPay, setShowPay] = useState(false);
  const [showCancel, setShowCancel] = useState(false);
  const [rejectReason, setRejectReason] = useState("");
  const [cancelReason, setCancelReason] = useState("");
  const [payForm, setPayForm] = useState({ payment_date: todayJakartaISO(), payment_ref: "", bank_account_id: "" });
  const [banks, setBanks] = useState([]);
  const [payPeriodLocked, setPayPeriodLocked] = useState(false);

  const load = useCallback(async () => {
    setLoading(true);
    try {
      const res = await api.get(`/finance/payments/${id}`);
      setDoc(unwrap(res));
    } catch (e) {
      toast.error(e.response?.data?.errors?.[0]?.message || "Gagal memuat PAY");
    } finally { setLoading(false); }
  }, [id]);
  const mayPay = permitted(user, "finance.payment.mark_paid");
  useEffect(() => { load(); }, [load]);
  useEffect(() => {      // hanya untuk dialog Tandai dibayar
    if (mayPay) api.get("/master/bank-accounts?page=1&per_page=50").then((r) => setBanks(activeOnly(unwrap(r)))).catch(() => {});
  }, [mayPay]);
  // Isi bank dari dokumen hanya bila form belum punya (dibaca dari state terbaru; tanpa perubahan → React tidak render ulang)
  useEffect(() => { if (doc?.bank_account_id) setPayForm(f => (f.bank_account_id ? f : { ...f, bank_account_id: doc.bank_account_id })); }, [doc]);

  /** → true = dialognya boleh ditutup (berhasil, atau keadaan Payment sudah lain dan dimuat ulang). */
  async function doAction(action, body = {}) {
    setActing(true);
    try {
      if (!(await postMoneyOut(`/finance/payments/${id}/${action}`, body))) return false;
      toast.success({ submit: "PAY diajukan untuk approval", approve: "PAY disetujui", reject: "PAY ditolak", "mark-paid": "PAY ditandai dibayar & jurnal diposting", cancel: "PAY dibatalkan",
        cancellation: "Pembatalan diajukan. Menunggu disahkan orang lain", "cancellation/withdraw": "Pengajuan pembatalan ditarik",
        "cancellation/approve": "Pembatalan disahkan, jurnal pembayaran dibalik", "cancellation/reject": "Pengajuan pembatalan ditolak" }[action] || "Berhasil");
      await load();
      return true;
    } catch (e) {
      toast.error(e.response?.data?.errors?.[0]?.message || `Gagal ${action}`);
      if (!isStale(e)) return false;
      await load();
      return true;
    } finally { setActing(false); }
  }

  if (loading) return <LoadingState rows={6} />;
  if (!doc) return (
    <div className="glass-card" data-testid="pay-not-found">
      <EmptyState icon={Banknote} title="Payment tidak ditemukan"
        description="Payment mungkin sudah dihapus atau tautannya salah."
        action={<Button variant="outline" size="sm" onClick={() => navigate(backPath)} data-testid="pay-notfound-back">
          <ArrowLeft className="h-4 w-4" />{backLabel}</Button>} />
    </div>
  );

  const st = doc.approval_state || {};
  const decision = viewerDecision(st.viewer);
  const pending = doc.status === "awaiting_approval" || doc.status === "submitted";
  const mayManage = permitted(user, "finance.payment.create");      // = guard ajukan & batalkan
  const canSubmit = doc.status === "draft" && mayManage;
  const canMarkPaid = doc.status === "approved" && mayPay;
  const canCancel = mayManage && ["draft", "submitted", "awaiting_approval", "approved"].includes(doc.status);
  const cancelAsked = doc.status === "paid" && doc.cancellation_status === "submitted";      // M-467
  const mayAskCancel = mayManage || mayPay;                             // = guard ajukan pembatalan
  const canAskCancel = doc.status === "paid" && !cancelAsked && mayAskCancel;
  const cancelViewer = cancelAsked ? doc.cancellation_viewer : null;
  const ownRequest = cancelAsked && mayAskCancel && doc.cancellation_requested_by === user?.id;
  const cancelDecision = viewerDecision(cancelViewer);
  const hasActions = canAskCancel || ownRequest || cancelDecision.canApprove || cancelDecision.canReject || canSubmit || (pending && (decision.canReject || decision.canApprove)) || canMarkPaid || canCancel;

  async function approve() {
    const ok = await confirmApprove({
      label: "Payment", title: doc.doc_no, party: doc.payee_name || doc.payee_text, amount: Number(doc.amount || 0),
      step: st.has_workflow ? decision.stepLabel : null, nextStep: decision.nextStepLabel, warning: decision.warning,
      funds: doc.funds,
    });
    if (ok) await doAction("approve", withReason(ok, { note: "" }));
  }

  async function askCancel() {
    const reason = await promptDialog({ title: `Ajukan pembatalan ${doc.doc_no}?`, label: "Alasan pembatalan", required: true, multiline: true,
      placeholder: "mis. transfer gagal, salah vendor", confirmText: "Ajukan pembatalan", testId: "pay-cancellation-ask-dialog",
      description: `Payment tetap berstatus dibayar sampai disahkan orang lain yang berhak menyetujui Payment. Sesudah disahkan: ${CANCEL_PAYMENT_EFFECT}` });
    if (reason) await doAction("cancellation", { reason });
  }
  async function confirmCancel() {
    if (await confirmApprove({ label: "pembatalan", title: doc.doc_no, party: doc.payee_name || doc.payee_text, amount: Number(doc.amount || 0),
      requester: doc.cancellation_requested_by_name, summary: `Alasan dibatalkan: ${doc.cancellation_reason}`, effect: CANCEL_PAYMENT_EFFECT,
      action: "Sahkan pembatalan" })) await doAction("cancellation/approve");
  }
  async function refuseCancel() {
    const reason = await promptDialog({ title: `Tolak pembatalan ${doc.doc_no}?`, label: "Alasan penolakan", required: true, multiline: true,
      confirmText: "Tolak", description: "Payment tetap berstatus dibayar.", testId: "pay-cancellation-reject-dialog" });
    if (reason) await doAction("cancellation/reject", { reason });
  }

  return (
    <div className="space-y-3 lg:space-y-4" data-testid="payment-detail-page">
      <Button variant="ghost" size="sm" className="-ml-2" onClick={() => navigate(backPath)}
        data-testid="pay-back"><ArrowLeft className="h-4 w-4" />{backLabel}</Button>
      <div data-testid="pay-detail-header">
        {/* Aksi dokumen di kanan judul + fakta kunci di header (DESIGN_SYSTEM §10.1 / §10.10) */}
        <PageHeader
          icon={Banknote}
          title={<span data-testid="pay-doc-no">{doc.doc_no}</span>}
          subtitle={<span data-testid="pay-meta">{doc.description || `Payment ke ${doc.payee_name || doc.payee_text || "-"}`}</span>}
          actions={hasActions ? (
            <div className="flex flex-wrap items-center gap-2" data-testid="pay-actions-card">
              {canAskCancel && <Button disabled={acting} variant="outline" onClick={askCancel} data-testid="pay-cancellation-ask">Ajukan pembatalan</Button>}
              {ownRequest && <Button disabled={acting} variant="ghost" onClick={() => doAction("cancellation/withdraw")} data-testid="pay-cancellation-withdraw">Tarik pengajuan</Button>}
              {cancelAsked && !ownRequest && <ApprovalButtons viewer={cancelViewer} busy={acting} onApprove={confirmCancel} onReject={refuseCancel}
                approveLabel="Sahkan pembatalan" prefix="pay-cancellation" />}
              {ownRequest && cancelDecision.canApprove && <Button disabled={acting} onClick={confirmCancel} data-testid="pay-cancellation-approve">Sahkan pembatalan</Button>}
              {canCancel && <Button disabled={acting} variant="ghost" onClick={() => setShowCancel(true)} data-testid="pay-cancel">Batalkan</Button>}
              {canSubmit && <Button disabled={acting} onClick={() => doAction("submit")} data-testid="pay-submit">Ajukan approval</Button>}
              {pending && <ApprovalButtons viewer={st.viewer} busy={acting} onApprove={approve} onReject={() => setShowReject(true)}
                prefix="pay" noteId="pay-approval-note" />}
              {canMarkPaid && <Button disabled={acting} onClick={() => setShowPay(true)} data-testid="pay-markpaid"><CreditCard /> Tandai dibayar</Button>}
            </div>
          ) : null}
        >
          <KeyFacts testId="pay-key-facts" items={[
            { label: "Status", value: <StatusPill status={doc.status} /> },
            { label: "Nominal", numeric: true, value: <span data-testid="pay-amount-display">{fmtRp(doc.amount)}</span> },
            { label: "Tanggal pengajuan", value: fmtDate(doc.request_date) },
            { label: "Payee", value: <span><span className="capitalize">{doc.payee_type}</span> · {doc.payee_name || doc.payee_text || "-"}</span> },
            { label: "Dibayar", hidden: !doc.payment_date, value: doc.payment_date && `${fmtDate(doc.payment_date)} · ref ${doc.payment_ref || "-"}` },
          ]} />
        </PageHeader>
      </div>

      <div className="grid lg:grid-cols-3 gap-3 lg:gap-4">
        <div className="lg:col-span-2 space-y-3 lg:space-y-4">
          <div className="glass-card p-4 space-y-3" data-testid="pay-info-card">
            <h3 className="text-base font-semibold">Rincian</h3>
            <Row label="Deskripsi" value={doc.description} />
            <Row label="GL Debit" value={doc.gl_debit_code ? `${doc.gl_debit_code} · ${doc.gl_debit_name}` : doc.gl_debit_id} />
            <Row label="Toko" value={doc.outlet_name || "Pusat"} />
            <Row label="Rekening sumber" value={doc.bank_account_name || "-"} />
            {doc.payee_type === "vendor" && <Row label="Rekening tujuan" value={doc.payee_bank || "Belum diisi di Master Data › Vendors"} />}
            {doc.invoice_no && <Row label="Invoice" value={`${doc.invoice_no} (${fmtDate(doc.invoice_date)})`} />}
            {doc.gr_id && <Row label="GR terkait" value={!canOpenPath(user, "/procurement/gr") ? doc.gr_doc_no || "GR"
              : <Link className="text-primary hover:underline" to={`/procurement/gr/${doc.gr_id}`} data-testid="pay-linked-gr">{doc.gr_doc_no || "Lihat GR"} <ExternalLink className="h-3 w-3 inline" /></Link>} />}
            {doc.journal_entry_id && canOpenPath(user, `/finance/journals/${doc.journal_entry_id}`) && <Row label="Journal entry" value={<Link className="text-primary hover:underline" to={`/finance/journals/${doc.journal_entry_id}`} data-testid="pay-linked-je">Lihat jurnal <ExternalLink className="h-3 w-3 inline" /></Link>} />}
            {doc.reconciled_at && <Row label="Direkonsiliasi" value={`✓ ${fmtDateTime(doc.reconciled_at)}`} />}
            {doc.notes && <Row label="Catatan" value={doc.notes} />}
            {(doc.low_funds_notes || []).map((n) => <Row key={n.at} label="Saldo kurang" value={`Dilanjutkan ${n.by_name}: ${n.reason}`} />)}
          </div>

          {cancelAsked && (
            <div className="glass-card p-4 border-amber-500/30 bg-amber-500/5" data-testid="pay-cancellation-pending">
              <div className="text-sm font-semibold text-amber-800 dark:text-amber-400">Pembatalan menunggu disahkan</div>
              <div className="text-sm mt-1 break-words">{doc.cancellation_reason}</div>
              <div className="text-xs text-muted-foreground mt-1">
                Diajukan {doc.cancellation_requested_by_name || "pengguna"}, {fmtDateTime(doc.cancellation_requested_at)}.{" "}
                {cancelDecision.canApprove ? "Anda berwenang mengesahkannya." : "Menunggu orang lain yang berhak menyetujui Payment."}
              </div>
            </div>
          )}
          {doc.status === "paid" && doc.cancellation_status === "rejected" && (
            <div className="glass-card p-4" data-testid="pay-cancellation-rejected">
              <div className="text-sm font-semibold">Pengajuan pembatalan ditolak</div>
              <div className="text-sm mt-1 break-words">{doc.cancellation_note}</div>
              <div className="text-xs text-muted-foreground mt-1">{doc.cancellation_decided_by_name}, {fmtDateTime(doc.cancellation_decided_at)}. Payment tetap dibayar.</div>
            </div>
          )}
          {doc.cancelled_at && (
            <div className="glass-card p-4 border-red-500/30 bg-red-500/5" data-testid="pay-cancelled-banner">
              <div className="text-sm font-semibold text-red-700 dark:text-red-400">Dibatalkan</div>
              <div className="text-xs mt-1">{doc.cancelled_reason}</div>
              {doc.cancellation_status === "approved" && (
                <div className="text-xs text-muted-foreground mt-1" data-testid="pay-cancellation-done">
                  Sudah dibayar lalu dibatalkan. Diajukan {doc.cancellation_requested_by_name || "pengguna"}, disahkan {doc.cancellation_decided_by_name || "pengguna"} {fmtDateTime(doc.cancellation_decided_at)}.{" "}
                  {doc.cancellation_je_id && canOpenPath(user, `/finance/journals/${doc.cancellation_je_id}`) && (
                    <Link className="text-primary hover:underline" to={`/finance/journals/${doc.cancellation_je_id}`} data-testid="pay-cancellation-je">Jurnal pembalik {doc.cancellation_je_no}</Link>
                  )}
                </div>
              )}
              {doc.cancellation_tax_note && <div className="text-xs mt-1 text-amber-800 dark:text-amber-400">{doc.cancellation_tax_note}.</div>}
            </div>
          )}
          {doc.status === "rejected" && (
            <div className="glass-card p-4 border-red-500/30 bg-red-500/5" data-testid="pay-rejected-banner">
              <div className="text-sm font-semibold text-red-700 dark:text-red-400">Ditolak</div>
              <div className="text-xs mt-1">{doc.rejected_reason}</div>
            </div>
          )}
        </div>

        <div className="space-y-3 lg:space-y-4">
          <div className="glass-card p-4" data-testid="pay-approval-card">
            <h3 className="text-base font-semibold mb-2">Approval</h3>
            {st.has_workflow ? (
              <ApprovalChain chain={st.executed_steps || []} />
            ) : (
              <div className="text-xs text-muted-foreground" data-testid="pay-no-workflow">Tidak ada workflow approval untuk tier ini — cukup satu langkah.</div>
            )}
            {pending && <ApprovalNote viewer={st.viewer} id="pay-approval-note" testId="pay-approval-step-info" />}
            {doc.funds?.short && <p className="mt-3 text-xs text-amber-800 dark:text-amber-400" data-testid="pay-low-funds">{doc.funds.message}</p>}
            {st.tier && (
              <div className="mt-3 text-xs text-muted-foreground" data-testid="pay-tier-info">
                Tier: <span className="font-semibold">{st.tier.label}</span>
              </div>
            )}
          </div>

        </div>
      </div>

      {/* Reject dialog */}
      <Dialog open={showReject} onOpenChange={setShowReject}>
        <DialogContent data-testid="pay-reject-dialog"><DialogHeader><DialogTitle>Tolak PAY {doc.doc_no}</DialogTitle></DialogHeader>
          <div className="space-y-2"><Label htmlFor="pay-reject-reason">Alasan penolakan <span className="text-red-700 dark:text-red-400">*</span></Label>
            <Textarea id="pay-reject-reason" value={rejectReason} onChange={e => setRejectReason(e.target.value)} rows={3} data-testid="pay-reject-reason" />
          </div>
          <DialogFooter><Button variant="outline" onClick={() => setShowReject(false)} data-testid="pay-reject-cancel">Batal</Button>
            <Button disabled={!rejectReason.trim() || acting} onClick={async () => { await doAction("reject", { reason: rejectReason.trim() }); setShowReject(false); setRejectReason(""); }} variant="destructive" data-testid="pay-reject-confirm">Tolak</Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>

      {/* Mark-paid dialog */}
      <Dialog open={showPay} onOpenChange={setShowPay}>
        <DialogContent data-testid="pay-markpaid-dialog"><DialogHeader><DialogTitle>Tandai dibayar — {doc.doc_no}</DialogTitle></DialogHeader>
          <div className="space-y-3">
            {doc.payee_bank && <p className="text-sm" data-testid="pay-payee-bank">Transfer ke <span className="font-semibold">{doc.payee_bank}</span></p>}
            <div><Label htmlFor="pay-paydate">Payment Date <span className="text-red-700 dark:text-red-400">*</span></Label>
              <Input id="pay-paydate" type="date" value={payForm.payment_date} onChange={e => setPayForm(f => ({ ...f, payment_date: e.target.value }))} className="mt-1" data-testid="pay-paydate" />
            </div>
            <PeriodLockBanner
              date={payForm.payment_date}
              action="menandai Payment dibayar"
              onLockState={({ locked, closed }) => setPayPeriodLocked(locked || closed)}
            />
            <div><Label htmlFor="pay-payref">Payment Reference (ref bank, no. transfer, dll)</Label>
              <Input id="pay-payref" value={payForm.payment_ref} onChange={e => setPayForm(f => ({ ...f, payment_ref: e.target.value }))} placeholder="mis. TF-20260420-001" className="mt-1" data-testid="pay-payref" />
            </div>
            <div><Label>Bank Account (dari) <span className="text-red-700 dark:text-red-400">*</span></Label>
              <SimpleSelect ariaLabel="Bank Account (dari)" value={payForm.bank_account_id} onValueChange={v => setPayForm(f => ({ ...f, bank_account_id: v }))} className="glass-input mt-1 w-full" testId="pay-paybank" placeholder="Pilih..."
                options={[{ value: "", label: "Pilih..." }, ...banks.map(b => ({ value: b.id, label: `${b.bank} ${b.account_number} — ${b.name}` }))]} />
            </div>
            {doc.funds?.short && doc.funds.account_id === payForm.bank_account_id && (
              <p className="text-sm text-amber-800 dark:text-amber-400" data-testid="pay-paid-low-funds">{doc.funds.message} Alasan akan diminta.</p>
            )}
          </div>
          <DialogFooter><Button variant="outline" onClick={() => setShowPay(false)} data-testid="pay-paid-cancel">Batal</Button>
            <Button disabled={!payForm.payment_date || !payForm.bank_account_id || acting || payPeriodLocked} onClick={async () => { if (await doAction("mark-paid", payForm)) setShowPay(false); }} data-testid="pay-paid-confirm">Tandai dibayar & posting jurnal</Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>

      {/* Cancel dialog */}
      <Dialog open={showCancel} onOpenChange={setShowCancel}>
        <DialogContent data-testid="pay-cancel-dialog"><DialogHeader><DialogTitle>Batalkan PAY {doc.doc_no}</DialogTitle></DialogHeader>
          <div className="space-y-2"><Label htmlFor="pay-cancel-reason">Alasan pembatalan <span className="text-red-700 dark:text-red-400">*</span></Label>
            <Textarea id="pay-cancel-reason" value={cancelReason} onChange={e => setCancelReason(e.target.value)} rows={3} data-testid="pay-cancel-reason" />
          </div>
          <DialogFooter><Button variant="outline" onClick={() => setShowCancel(false)} data-testid="pay-cancel-close">Tutup</Button>
            <Button disabled={!cancelReason.trim() || acting} onClick={async () => { await doAction("cancel", { reason: cancelReason.trim() }); setShowCancel(false); setCancelReason(""); }} variant="destructive" data-testid="pay-cancel-confirm">Batalkan PAY</Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </div>
  );
}

function Row({ label, value }) {
  return (
    <div className="flex gap-3 text-sm border-b border-border/30 pb-2 last:border-0">
      <div className="w-32 text-muted-foreground text-xs uppercase tracking-wide">{label}</div>
      <div className="flex-1">{value}</div>
    </div>
  );
}
