/** Adjustment list + create + approve (multi-tier aware). */
import { useEffect, useMemo, useState } from "react";
import { Plus, Sliders, CheckCircle2, XCircle, Eye } from "lucide-react";
import api, { unwrap } from "@/lib/api";
import { usePaginatedList } from "@/hooks/useListQuery";
import { Button } from "@/components/ui/button";
import AsyncButton from "@/components/shared/AsyncButton";
import SimpleSelect from "@/components/shared/SimpleSelect";
import {
  Dialog, DialogContent, DialogFooter, DialogHeader, DialogTitle, DialogDescription,
} from "@/components/ui/dialog";
import StatusPill from "@/components/shared/StatusPill";
import EmptyState from "@/components/shared/EmptyState";
import DataTable from "@/components/shared/DataTable";
import ApprovalProgress from "@/components/shared/ApprovalProgress";
import ApprovalChain from "@/components/shared/ApprovalChain";
import { fmtRp, fmtDate, fmtNumber } from "@/lib/format";
import { toast } from "sonner";
import { useAuth } from "@/lib/auth";
import { cn } from "@/lib/utils";
import useOutletScope from "@/hooks/useOutletScope";
import { promptDialog } from "@/components/shared/confirmDialog";
import { ApprovalNote, approveBlockedNote, confirmApprove, viewerDecision } from "@/components/shared/approvalDecision";
import ListHeader from "./ListHeader";
import RowActions from "@/components/shared/RowActions";
import AdjustmentForm from "./AdjustmentForm";
import { adjustmentSummary, reasonLabel, signedQty } from "./adjustmentTypes";

// Catatan bahan terbuang dari toko (M-194) punya route & penyetuju sendiri: satu orang kedua, tanpa tahapan approval
const actionPath = (a) => `/inventory/${a.waste_report ? "waste" : "adjustments"}/${a.id}`;

/** `embedded` = dirender sebagai tab di Stock Movements hub (tanpa <h1> sendiri). */
export default function AdjustmentList({ embedded = false }) {
  const { can } = useAuth();
  const { outletId, setOutletId, scopedOutlets, allOutlets, currentOutlet, allLabel } = useOutletScope();
  const [showForm, setShowForm] = useState(false);
  const [page, setPage] = useState(1);

  const filters = useMemo(() => {
    const f = {};
    if (outletId) f.outlet_id = outletId;
    return f;
  }, [outletId]);

  const { data, isLoading: loading, refetch } = usePaginatedList("/inventory/adjustments", filters, page, 20);
  const items = data?.data || [];
  const meta = data?.meta || { total: 0, per_page: 20 };

  const outletMap = useMemo(
    () => Object.fromEntries(allOutlets.map(o => [o.id, o])),
    [allOutlets],
  );

  // Reset page when outlet scope changes
  useEffect(() => { setPage(1); }, [outletId]);

  async function approve(a) {
    const d = viewerDecision(a.viewer);
    if (!(await confirmApprove({
      label: "Stock Adjustment", title: `${a.doc_no || a.id.slice(0, 8)} · ${reasonLabel(a.reason)}`,
      outlet: outletMap[a.outlet_id]?.name, amount: Number(a.net_value ?? a.total_value ?? 0), step: d.stepLabel, nextStep: d.nextStepLabel,
      effect: `${adjustmentSummary(a)}.${d.nextStepLabel ? "" : " Stok & jurnal langsung diperbarui."}`, warning: d.warning,
    }))) return;
    try {
      await api.post(`${actionPath(a)}/approve`, { note: "approved" });
      toast.success("Adjustment disetujui"); refetch();
    } catch (e) { toast.error(e.response?.data?.errors?.[0]?.message || "Gagal menyetujui adjustment"); }
  }

  const [stateDlg, setStateDlg] = useState(null);
  const [stateData, setStateData] = useState(null);

  async function openState(a) {
    setStateDlg(a);
    setStateData(null);
    try {
      const res = await api.get(`/inventory/adjustments/${a.id}/approval-state`);
      setStateData(unwrap(res));
    } catch { setStateData(null); }
  }

  // Alasan penolakan via promptDialog global (sebelumnya dialog ad-hoc lokal).
  async function reject(a) {
    const reason = await promptDialog({
      title: "Tolak adjustment?",
      description: `${a.doc_no || a.id.slice(0, 8)} — stok tidak akan berubah.`,
      label: "Alasan penolakan",
      placeholder: "Tulis alasan penolakan…",
      required: true,
      multiline: true,
      destructive: true,
      confirmText: "Tolak",
    });
    if (reason == null) return;
    try {
      await api.post(`${actionPath(a)}/reject`, { reason: reason.trim() });
      toast.success("Adjustment ditolak");
      refetch();
    } catch (e) { toast.error(e.response?.data?.errors?.[0]?.message || "Gagal menolak adjustment"); }
  }

  const totalPages = Math.max(1, Math.ceil((meta.total || 0) / (meta.per_page || 20)));

  return (
    <div className="space-y-3 lg:space-y-4" data-testid="inventory-adjustment-page">
      <div data-testid="adj-header-card">
        <ListHeader
          embedded={embedded}
          icon={Sliders}
          title="Stock Adjustments"
          subtitle={`${outletId && currentOutlet ? `Outlet: ${currentOutlet.name}` : allLabel} — waste, rusak, atau koreksi stok. Approval menghasilkan jurnal.`}
          actions={
            <>
              {/* Outlet switcher for multi-outlet / full-access users */}
              {scopedOutlets.length > 1 && (
                <SimpleSelect
                  value={outletId}
                  onValueChange={setOutletId}
                  options={[{ value: "", label: allLabel }, ...scopedOutlets.map(o => ({ value: o.id, label: o.name }))]}
                  placeholder={allLabel}
                  className="glass-input w-44"
                  testId="adj-outlet-filter"
                  ariaLabel="Toko"
                />
              )}
              <Button onClick={() => setShowForm(true)} data-testid="adj-new" disabled={!can("inventory.adjustment.create")}>
                <Plus /> Buat Adjustment
              </Button>
            </>
          }
        />
      </div>

      <div className="glass-card overflow-hidden" data-testid="adj-table">
        <DataTable
          columns={[
            { key: "doc_no", label: "Doc No", primary: true, sortable: true,
              render: a => <span className="font-medium tabular-nums">{a.doc_no || a.id.slice(0, 8)}</span> },
            { key: "adjustment_date", label: "Tanggal", sortable: true, render: a => fmtDate(a.adjustment_date) },
            { key: "outlet", label: "Outlet", render: a => outletMap[a.outlet_id]?.name || a.outlet_id },
            { key: "reason", label: "Alasan", sortable: true, render: a => reasonLabel(a.reason) },
            { key: "lines", label: "Lines", numeric: true, sortable: true, sortAccessor: a => a.lines?.length || 0, render: a => a.lines?.length || 0 },
            // Nilai bersih bertanda (net_value; dokumen lama: total_value). total_value baru = Σ|nilai baris| (dasar tier).
            { key: "total_value", label: "Nilai Total", numeric: true, sortable: true, sortAccessor: a => Number(a.net_value ?? a.total_value ?? 0),
              render: a => { const v = Number(a.net_value ?? a.total_value ?? 0); return <span className={cn("font-semibold", v < 0 ? "text-red-700 dark:text-red-400" : "text-emerald-700 dark:text-emerald-400")}>{fmtRp(v)}</span>; } },
            { key: "status", label: "Status", render: a => <StatusPill status={a.status} /> },
          ]}
          rows={items}
          loading={loading}
          rowTestIdPrefix="adj-row"
          defaultSort={{ key: "adjustment_date", dir: "desc" }}
          renderExpanded={(a) => <AdjustmentLines a={a} />}
          empty={<EmptyState icon={Sliders} title="Belum ada adjustment" description="Buat adjustment untuk mencatat waste, barang rusak, atau koreksi stok." />}
          rowAction={(a) => {
            // Keputusan server per baris (aturan yang sama dengan Pusat Persetujuan & eksekusi): bukan sekadar punya izin
            const { canApprove, canReject } = viewerDecision(a.viewer);
            // Aksi baris: maks. 1 tombol + "⋯" (DESIGN_SYSTEM §10.1)
            return (
              <RowActions
                testId={`adj-actions-${a.id}`}
                promote={false}
                primary={canApprove ? (
                  <AsyncButton onClick={async (e) => { e.stopPropagation(); await approve(a); }} size="sm" variant="outline" busyText="Menyetujui…" data-testid={`adj-approve-${a.id}`}>
                    <CheckCircle2 /> Setujui
                  </AsyncButton>
                ) : approveBlockedNote(a.viewer, `adj-approve-blocked-${a.id}`)}
                items={[
                  { label: "Lihat status approval", icon: Eye, hidden: !!a.waste_report, onSelect: () => openState(a), testId: `adj-state-${a.id}` },
                  { label: "Tolak", icon: XCircle, destructive: true, hidden: !canReject, onSelect: () => reject(a), testId: `adj-reject-${a.id}` },
                ]}
              />
            );
          }}
        />
        {totalPages > 1 && (
          <div className="px-4 py-3 border-t border-border/50 flex items-center justify-between gap-2 text-xs text-muted-foreground" data-testid="adj-pagination">
            <span>Total: {fmtNumber(meta.total)}</span>
            <div className="flex items-center gap-2">
              <Button variant="outline" size="sm" disabled={page <= 1} onClick={() => setPage(p => p - 1)} data-testid="adj-prev">Sebelumnya</Button>
              <span className="tabular-nums">{page}/{totalPages}</span>
              <Button variant="outline" size="sm" disabled={page >= totalPages} onClick={() => setPage(p => p + 1)} data-testid="adj-next">Berikutnya</Button>
            </div>
          </div>
        )}
      </div>

      <AdjustmentForm
        open={showForm}
        outlets={scopedOutlets}
        defaultOutletId={outletId}
        onClose={() => setShowForm(false)}
        onSaved={() => { setShowForm(false); refetch(); }}
      />

      {/* Approval state detail */}
      <Dialog open={!!stateDlg} onOpenChange={(v) => !v && setStateDlg(null)}>
        <DialogContent className="glass-card max-w-2xl">
          <DialogHeader>
            <DialogTitle>Status approval · {stateDlg?.doc_no || stateDlg?.id?.slice(0, 8)}</DialogTitle>
            <DialogDescription>Tier, step saat ini, dan timeline approval.</DialogDescription>
          </DialogHeader>
          <div className="space-y-4">
            <div>
              <h3 className="text-sm font-semibold mb-2">Progres approval</h3>
              <ApprovalProgress state={stateData} />
              <ApprovalNote viewer={stateData?.viewer} testId="adj-approval-note" />
            </div>
            <div>
              <h3 className="text-sm font-semibold mb-2">Timeline</h3>
              <ApprovalChain chain={stateDlg?.approval_chain || []} />
            </div>
          </div>
          <DialogFooter>
            <Button variant="outline" onClick={() => setStateDlg(null)} data-testid="adj-state-close">Tutup</Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </div>
  );
}

function AdjustmentLines({ a }) {
  const lines = a.lines || [];
  if (!lines.length) return <p className="text-sm text-muted-foreground">Tidak ada item.</p>;
  return (
    <div className="space-y-2" data-testid={`adj-lines-${a.id}`}>
      <div className="text-[11px] uppercase tracking-wide text-muted-foreground font-semibold">Item ({lines.length})</div>
      <div className="overflow-x-auto">
        <table className="w-full text-xs">
          <thead>
            <tr className="text-left text-muted-foreground">
              <th className="py-1 pr-3 font-medium">Item</th>
              <th className="py-1 pr-3 font-medium text-right">± Qty</th>
              <th className="py-1 pr-3 font-medium">Unit</th>
              <th className="py-1 pr-3 font-medium text-right">Harga</th>
              <th className="py-1 pr-3 font-medium text-right">Subtotal</th>
              <th className="py-1 pr-3 font-medium">Catatan</th>
            </tr>
          </thead>
          <tbody>
            {lines.map((l, i) => (
              <tr key={i} className="border-t border-border/30">
                <td className="py-1.5 pr-3 font-medium">{l.item_name}</td>
                <td className={cn("py-1.5 pr-3 text-right tabular-nums", Number(l.qty_delta) < 0 ? "text-red-700 dark:text-red-400" : "text-emerald-700 dark:text-emerald-400")}>
                  {signedQty(l.qty_delta)}
                </td>
                <td className="py-1.5 pr-3 text-muted-foreground">{l.unit}</td>
                <td className="py-1.5 pr-3 text-right tabular-nums">{fmtRp(l.unit_cost || 0)}</td>
                <td className="py-1.5 pr-3 text-right tabular-nums font-medium">{fmtRp(l.total_cost ?? Number(l.qty_delta || 0) * Number(l.unit_cost || 0))}</td>
                <td className="py-1.5 pr-3 text-muted-foreground">{l.notes || "—"}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </div>
  );
}
