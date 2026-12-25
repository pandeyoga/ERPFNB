/** PR Detail — view + multi-tier approve/reject + ApprovalChain + ApprovalProgress. */
import { useEffect, useState, useCallback } from "react";
import { Link, useNavigate, useParams } from "react-router-dom";
import { ArrowLeft, ArrowRight, ShoppingCart, FileText, ListX } from "lucide-react";
import api, { unwrap } from "@/lib/api";
import { Button } from "@/components/ui/button";
import { Textarea } from "@/components/ui/textarea";
import { Label } from "@/components/ui/label";
import PageHeader from "@/components/shared/PageHeader";
import {
  Dialog, DialogContent, DialogFooter, DialogHeader, DialogTitle, DialogDescription,
} from "@/components/ui/dialog";
import StatusPill from "@/components/shared/StatusPill";
import ApprovalChain from "@/components/shared/ApprovalChain";
import ApprovalProgress from "@/components/shared/ApprovalProgress";
import LoadingState from "@/components/shared/LoadingState";
import DataTable from "@/components/shared/DataTable";
import EmptyState from "@/components/shared/EmptyState";
import { fmtRp, fmtDate, fmtQty } from "@/lib/format";
import { toast } from "sonner";
import { useAuth } from "@/lib/auth";
import { promptDialog } from "@/components/shared/confirmDialog";
import { ApprovalButtons, ApprovalNote, confirmApprove, viewerDecision } from "@/components/shared/approvalDecision";
import { approvalDocPath, canOpenPath } from "@/lib/unifiedNav";

import { fetchAll } from "@/lib/api";
import KeyFacts from "@/components/shared/KeyFacts";
import PrDraftActions from "./PrDraftActions";
import { estimateTotal, hasPrice, linePrice, linesTotal, namesOf, priceSourceLabel, withoutPrice } from "./zeroPrice";

export default function PRDetail() {
  const { id } = useParams();
  const navigate = useNavigate();
  const { can, user } = useAuth();
  const [pr, setPr] = useState(null);
  const [state, setState] = useState(null);
  const [outlets, setOutlets] = useState([]);
  const [loading, setLoading] = useState(true);
  const [reject, setReject] = useState(false);
  const [reason, setReason] = useState("");
  const [acting, setActing] = useState(false);

  const load = useCallback(async () => {
    setLoading(true);
    try {
      const [prRes, o, st] = await Promise.all([
        api.get(`/procurement/prs/${id}`).catch(() => null),      // 403/404 → kartu "PR tidak ditemukan"
        fetchAll("/master/outlets"),
        api.get(`/procurement/prs/${id}/approval-state`).catch(() => null),
      ]);
      setOutlets(unwrap(o) || []);
      setPr(prRes ? unwrap(prRes) : null);
      setState(st ? unwrap(st) : null);
    } finally { setLoading(false); }
  }, [id]);
  useEffect(() => { load(); }, [load]);

  async function approve() {
    const d = viewerDecision(state?.viewer);
    if (!(await confirmApprove({ label: "Purchase Request", title: docNo, outlet: outletName,
      amount: unpriced.length ? `belum diketahui (belum ada harga: ${namesOf(unpriced)})` : linesTotal(pr.lines), amountLabel: "Perkiraan nominal",
      step: state?.has_workflow ? d.stepLabel : null, nextStep: d.nextStepLabel, warning: d.warning }))) return;
    try {
      setActing(true);
      await api.post(`/procurement/prs/${id}/approve`, { note: "Approved" });
      toast.success("PR disetujui");
      load();
    } catch (e) {
      toast.error(e.response?.data?.errors?.[0]?.message || "Gagal menyetujui PR");
    } finally { setActing(false); }
  }
  async function rejectSubmit() {
    if (!reason.trim()) { toast.error("Alasan penolakan wajib diisi"); return; }
    try {
      setActing(true);
      await api.post(`/procurement/prs/${id}/reject`, { reason });
      toast.success("PR ditolak");
      setReject(false); setReason("");
      load();
    } catch (e) {
      toast.error(e.response?.data?.errors?.[0]?.message || "Gagal menolak PR");
    } finally { setActing(false); }
  }

  async function closeRemainder() {
    const why = await promptDialog({
      title: "Tutup sisa PR?",
      description: "Barang yang belum dipesan dianggap tidak jadi dibeli dan PR keluar dari daftar kerja. PO yang sudah dibuat tidak berubah.",
      label: "Alasan", placeholder: "Mis. stok masih cukup", confirmText: "Tutup sisa PR", testId: "pr-close-remainder-dialog",
    });
    if (!why) return;
    try {
      setActing(true);
      await api.post(`/procurement/prs/${id}/close`, { reason: why });
      toast.success("Sisa PR ditutup");
      load();
    } catch (e) {
      toast.error(e.response?.data?.errors?.[0]?.message || "Gagal menutup sisa PR");
    } finally { setActing(false); }
  }

  if (loading) return <LoadingState rows={6} />;
  if (!pr) return (
    <div className="glass-card" data-testid="pr-detail-not-found">
      <EmptyState icon={FileText} title="PR tidak ditemukan" description="PR mungkin sudah dihapus atau Anda tidak punya akses."
        action={<Button asChild variant="outline">{canOpenPath(user, "/procurement/pr")
          ? <Link to="/procurement/pr"><ArrowLeft /> Kembali ke Purchase Requests</Link>
          : <Link to="/my-approvals"><ArrowLeft /> Kembali ke Pusat Persetujuan</Link>}</Button>} />
    </div>
  );

  const outletName = outlets.find(o => o.id === pr.outlet_id)?.name || pr.outlet_name || "—";
  // Approve/Reject hanya relevan selama PR masih menunggu approval
  const isPending = ["submitted", "awaiting_approval"].includes(pr.status);
  const totalEst = estimateTotal(pr.lines || []);
  const unpriced = withoutPrice(pr.lines);      // M-126: nilainya tidak diketahui, bukan Rp 0

  const docNo = pr.doc_no || "PR tanpa nomor";
  // M-135: PR yang baru dipesan sebagian tetap terbuka dengan sisa per baris
  const progress = pr.order_progress || "none";
  const openCount = (pr.lines || []).filter(ln => Number(ln.qty_remaining) > 0).length;
  const poNo = { ...Object.fromEntries((pr.po_allocations || []).map(a => [a.po_id, a.po_no])), ...pr.po_docs };

  return (
    <div className="space-y-3 lg:space-y-4 max-w-5xl mx-auto" data-testid="pr-detail-page">
      <div data-testid="pr-detail-header">
        <Button variant="ghost" size="sm" onClick={() => navigate(-1)} className="-ml-2 mb-1" data-testid="pr-detail-back">
          <ArrowLeft /> Kembali
        </Button>
        <PageHeader
          icon={FileText}
          title={<span data-testid="pr-detail-doc-no">{docNo}</span>}
          subtitle={`Purchase Request · ${outletName}`}
          className="mb-0 md:mb-0"
          actions={
            <div className="flex items-center gap-2 flex-wrap" data-testid="pr-detail-actions">
              <PrDraftActions pr={pr} onDone={load} />
              {/* Convert to PO — visible only when approved and user has PO create permission */}
              {pr.status === "approved" && progress === "partial" && can("procurement.po.create") && (
                <Button variant="outline" onClick={closeRemainder} disabled={acting} data-testid="pr-close-remainder">
                  <ListX /> Tutup sisa PR
                </Button>
              )}
              {pr.status === "approved" && can("procurement.po.create") && (
                <Button onClick={() => navigate(`/procurement/po/new?pr=${id}`)} data-testid="pr-convert-to-po-btn">
                  <ShoppingCart /> {progress === "partial" ? "Buat PO dari sisa PR" : "Buat PO dari PR"} <ArrowRight />
                </Button>
              )}
              {isPending && (
                <ApprovalButtons viewer={state?.viewer} busy={acting} onApprove={approve} onReject={() => setReject(true)}
                  prefix="pr" noteId="pr-approval-note" />
              )}
            </div>
          }
        >
          {/* Fakta kunci di header, bukan kartu tipis (DESIGN_SYSTEM §10.10) */}
          <KeyFacts testId="pr-info-card" items={[
            { label: "Status", value: <StatusPill status={pr.status} /> },
            { label: "Pemesanan", testId: "pr-info-order-progress", hidden: !["partial", "closed"].includes(progress),
              value: progress === "closed" ? "Sisa ditutup" : `Partial: sisa ${openCount} dari ${pr.lines.length} item` },
            { label: "Toko", value: outletName, testId: "pr-info-outlet" },
            { label: "Tanggal pengajuan", value: fmtDate(pr.request_date), testId: "pr-info-date" },
            { label: "Tanggal dibutuhkan", value: pr.needed_by ? fmtDate(pr.needed_by) : "—", testId: "pr-info-needed" },
            { label: "Sumber", value: pr.source || "—", testId: "pr-info-source" },
          ]} />
        </PageHeader>
      </div>

      {(state?.has_workflow || (isPending && viewerDecision(state?.viewer).blocked)) && (
        <div className="glass-card p-4" data-testid="pr-approval-progress-card">
          <h3 className="text-sm md:text-base font-semibold mb-3">Progres approval</h3>
          <ApprovalProgress state={state} amountLabel="Total Estimasi" />
          {isPending && <ApprovalNote viewer={state.viewer} id="pr-approval-note" testId="pr-approval-step-info" />}
        </div>
      )}

      <div className="glass-card p-4" data-testid="pr-lines-card">
        <h3 className="text-sm md:text-base font-semibold mb-3">Item</h3>
        <DataTable
          rows={(pr.lines || []).map((ln, i) => ({ ...ln, _idx: i }))}
          keyField="_idx"
          stickyHeader={false}
          rowTestIdPrefix="pr-line-row"
          empty={<EmptyState title="Tidak ada item" description="PR ini belum memiliki line item." />}
          columns={[
            { key: "item_name", label: "Item", primary: true, sortable: true,
              render: (ln) => <span className="font-medium">{ln.item_name}</span> },
            { key: "qty", label: "Qty", numeric: true, render: (ln) => fmtQty(ln.qty) },
            { key: "unit", label: "Unit", render: (ln) => <span className="text-muted-foreground">{ln.unit}</span> },
            ...(progress === "none" ? [] : [{ key: "qty_remaining", label: "Belum dipesan", numeric: true,
              render: (ln) => {
                const left = progress === "closed" ? Number(ln.qty) - Number(ln.qty_ordered) : Number(ln.qty_remaining);
                return left > 0
                  ? <span className={progress === "closed" ? "text-muted-foreground" : "text-amber-800 dark:text-amber-400"}>{fmtQty(left)}{progress === "closed" ? " (ditutup)" : ""}</span>
                  : <span className="text-muted-foreground">—</span>;
              } }]),
            { key: "est_cost", label: "Est. harga", numeric: true, render: (ln) => (hasPrice(ln) ? (
              <span>{fmtRp(linePrice(ln))}{priceSourceLabel(ln) && <span className="block text-xs text-muted-foreground" data-testid={`pr-line-price-source-${ln._idx}`}>{priceSourceLabel(ln)}</span>}</span>
            ) : <span className="text-amber-800 dark:text-amber-400">Belum diketahui</span>) },
            { key: "subtotal", label: "Subtotal", numeric: true,
              render: (ln) => <span className="font-medium" data-testid={`pr-line-subtotal-${ln._idx}`}>{hasPrice(ln) ? fmtRp(Number(ln.qty || 0) * linePrice(ln)) : "—"}</span> },
            { key: "notes", label: "Catatan", render: (ln) => <span className="text-xs text-muted-foreground">{ln.notes || "—"}</span> },
          ]}
          footer={
            <tr className="font-semibold" data-testid="pr-totals-row">
              <td colSpan={progress === "none" ? 4 : 5} className="px-4 py-3 text-right">Total Estimasi</td>
              <td className="px-4 py-3 text-right tabular-nums" data-testid="pr-total-est">
                {totalEst.text}
                {totalEst.note && <span className="block text-xs font-normal text-amber-800 dark:text-amber-400">{totalEst.note}</span>}
              </td>
              <td />
            </tr>
          }
        />
      </div>

      <div className="grid grid-cols-1 lg:grid-cols-2 gap-3 lg:gap-4">
        <div className="glass-card p-4" data-testid="pr-timeline-card">
          <h3 className="text-sm md:text-base font-semibold mb-3">Riwayat approval</h3>
          <ApprovalChain chain={pr.approval_chain || []} />
        </div>
        <div className="glass-card p-4" data-testid="pr-notes-card">
          <h3 className="text-sm md:text-base font-semibold mb-2">Catatan</h3>
          <p className="text-sm text-muted-foreground whitespace-pre-line">{pr.notes || "—"}</p>
          {pr.status === "cancelled" && (
            <p className="mt-3 text-sm" data-testid="pr-cancelled-note"><strong>Dibatalkan:</strong> {pr.cancelled_reason || "tanpa alasan"}</p>
          )}
          {pr.rejected_reason && (
            <div className="mt-3 text-sm border-l-4 border-red-500 pl-3" data-testid="pr-rejected-banner">
              <strong className="text-red-700 dark:text-red-400">Ditolak:</strong> {pr.rejected_reason}
            </div>
          )}
          {pr.remainder_closed_reason && (
            <p className="mt-3 text-sm" data-testid="pr-remainder-closed"><strong>Sisa ditutup:</strong> {pr.remainder_closed_reason}</p>
          )}
          {pr.converted_to_po_ids?.length > 0 && (
            <div className="mt-3 text-sm" data-testid="pr-converted-pos">
              <strong>Sudah dibuatkan PO:</strong>
              <ul className="mt-1 space-y-0.5 text-xs">
                {pr.converted_to_po_ids.map(p => (
                  <li key={p}>
                    {approvalDocPath(user, `/procurement/po/${p}`) ? (
                      <Link to={approvalDocPath(user, `/procurement/po/${p}`)} className="text-primary hover:underline" data-testid={`pr-converted-po-link-${p}`}>
                        {poNo[p] || "Lihat PO"}
                      </Link>
                    ) : (poNo[p] || "PO tanpa nomor")}
                  </li>
                ))}
              </ul>
            </div>
          )}
        </div>
      </div>

      <Dialog open={reject} onOpenChange={setReject}>
        <DialogContent className="glass-card max-w-md" data-testid="pr-reject-dialog">
          <DialogHeader>
            <DialogTitle>Tolak PR?</DialogTitle>
            <DialogDescription>Berikan alasan agar requester dapat memperbaiki.</DialogDescription>
          </DialogHeader>
          <div className="space-y-1">
            <Label htmlFor="pr-reject-reason" className="text-xs md:text-sm font-medium">Alasan penolakan *</Label>
            <Textarea id="pr-reject-reason" value={reason} onChange={e => setReason(e.target.value)} className="glass-input min-h-[100px]" placeholder="Mis. qty terlalu besar, item sudah ada stok…" data-testid="pr-reject-reason" />
          </div>
          <DialogFooter>
            <Button variant="outline" onClick={() => setReject(false)} data-testid="pr-reject-cancel">Batal</Button>
            <Button variant="destructive" onClick={rejectSubmit} disabled={acting} data-testid="pr-reject-confirm">Tolak PR</Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </div>
  );
}

