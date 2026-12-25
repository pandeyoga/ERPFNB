/** Journal Detail with drill-down to source + reverse action. */
import { useEffect, useState, useCallback } from "react";
import { Link, useNavigate, useParams } from "react-router-dom";
import { ArrowLeft, RotateCcw, ExternalLink, BookOpenCheck } from "lucide-react";
import api, { unwrap } from "@/lib/api";
import { Button } from "@/components/ui/button";
import { Textarea } from "@/components/ui/textarea";
import { Label } from "@/components/ui/label";
import {
  Dialog, DialogContent, DialogFooter, DialogHeader, DialogTitle, DialogDescription,
} from "@/components/ui/dialog";
import StatusPill from "@/components/shared/StatusPill";
import LoadingState from "@/components/shared/LoadingState";
import EmptyState from "@/components/shared/EmptyState";
import DataTable from "@/components/shared/DataTable";
import PageHeader from "@/components/shared/PageHeader";
import { fmtRp, fmtDate, fmtDateTime, todayJakartaISO } from "@/lib/format";
import { toast } from "sonner";
import { useAuth } from "@/lib/auth";
import { cn } from "@/lib/utils";
import KeyFacts from "@/components/shared/KeyFacts";

export default function JournalDetail() {
  const { id } = useParams();
  const navigate = useNavigate();
  const { can } = useAuth();
  const [je, setJe] = useState(null);
  const [loading, setLoading] = useState(true);
  const [revOpen, setRevOpen] = useState(false);
  const [reason, setReason] = useState("");
  const [busy, setBusy] = useState(false);
  const [notFound, setNotFound] = useState(false);

  const load = useCallback(async () => {
    setLoading(true);
    setNotFound(false);
    try {
      const res = await api.get(`/finance/journals/${id}`);
      setJe(unwrap(res));
    } catch (e) {
      setNotFound(true);
      toast.error("Gagal memuat journal");
    } finally { setLoading(false); }
  }, [id]);
  useEffect(() => { load(); }, [load]);

  async function reverse() {
    if (!reason.trim()) { toast.error("Alasan wajib"); return; }
    if (busy) return;   // klik ganda: dulu satu berhasil dan satu galat muncul bersamaan
    setBusy(true);
    try {
      await api.post(`/finance/journals/${id}/reverse`, { reason });
      toast.success("Jurnal dibalik. Jurnal pembaliknya sudah diposting.");
      setRevOpen(false); setReason("");
      load();
    } catch (e) {
      toast.error(e.response?.data?.errors?.[0]?.message || "Gagal membalik jurnal");
    } finally { setBusy(false); }
  }

  if (!loading && (notFound || !je)) return (
    <div className="glass-card" data-testid="je-detail-not-found">
      <EmptyState icon={BookOpenCheck} title="Journal tidak ditemukan"
        description="Journal entry mungkin sudah dihapus atau tautannya salah."
        action={<Button variant="outline" size="sm" onClick={() => navigate("/finance/journals")} data-testid="je-notfound-back">
          <ArrowLeft className="h-4 w-4" />Kembali ke Journals</Button>} />
    </div>
  );
  if (loading || !je) return <LoadingState rows={6} />;

  const canReverse = can("finance.journal_entry.reverse") && je.status === "posted" && !je.reversed
    && (je.source_type || "manual") === "manual"; // dokumen lain dibatalkan dari modulnya (server menolak)

  const lineColumns = [
    { key: "coa", label: "COA", primary: true,
      render: (ln) => (
        <div>
          <div className="text-xs text-muted-foreground tabular-nums">{ln.coa_code}</div>
          <div className="font-medium">{ln.coa_name || ln.coa_id}</div>
        </div>
      ) },
    { key: "memo", label: "Memo", render: (ln) => <span className="text-xs text-muted-foreground">{ln.memo || "—"}</span> },
    { key: "dr", label: "Debit", numeric: true,
      render: (ln) => <span className={cn(ln.dr ? "font-semibold" : "text-muted-foreground")}>{ln.dr ? fmtRp(ln.dr) : "—"}</span> },
    { key: "cr", label: "Kredit", numeric: true,
      render: (ln) => <span className={cn(ln.cr ? "font-semibold" : "text-muted-foreground")}>{ln.cr ? fmtRp(ln.cr) : "—"}</span> },
    { key: "dim", label: "Dimensi",
      render: (ln) => (
        <span className="text-xs text-muted-foreground">
          {ln.dim_outlet && <span className="mr-2">Outlet: {ln.dim_outlet_name || ln.dim_outlet.slice(0, 8)}</span>}
          {ln.dim_brand && <span className="mr-2">Brand: {ln.dim_brand_name || ln.dim_brand.slice(0, 8)}</span>}
          {ln.dim_vendor && <span className="mr-2">Vendor: {ln.dim_vendor_name || ln.dim_vendor.slice(0, 8)}</span>}
          {ln.dim_employee && <span>Karyawan: {ln.dim_employee_name || ln.dim_employee.slice(0, 8)}</span>}
        </span>
      ) },
  ];
  const lineRows = (je.lines || []).map((ln, i) => ({ ...ln, id: i }));

  return (
    <div className="space-y-3 lg:space-y-4" data-testid="je-detail-page">
      <Button variant="ghost" size="sm" className="-ml-2" onClick={() => navigate("/finance/journals")} data-testid="je-detail-back">
        <ArrowLeft className="h-4 w-4" /> Kembali ke Journals
      </Button>
      <div data-testid="je-detail-header">
        <PageHeader
          icon={BookOpenCheck}
          title={<span data-testid="je-detail-doc-no">{je.doc_no || je.id.slice(0, 8)}</span>}
          subtitle={<span data-testid="je-detail-description">{je.description || "—"}</span>}
          actions={canReverse ? (
            <Button onClick={() => setRevOpen(true)} variant="outline" className="text-amber-700 dark:text-amber-400" data-testid="je-reverse">
              <RotateCcw className="h-4 w-4" /> Reverse JE
            </Button>
          ) : null}
        >
          {/* Fakta kunci di header, bukan kartu tipis terpisah (DESIGN_SYSTEM §10.10) */}
          <KeyFacts testId="je-detail-meta" items={[
            { label: "Status", value: <span data-testid="je-detail-status"><StatusPill status={je.status} /></span> },
            { label: "Tanggal", value: fmtDate(je.entry_date) },
            { label: "Periode", value: je.period },
            { label: "Sumber", value: <span className="capitalize">{(je.source_type || "").replace(/_/g, " ")}</span> },
            { label: "Diposting", value: je.posted_at ? fmtDateTime(je.posted_at) : "—" },
            { label: "Dokumen sumber", hidden: !je.source_link, testId: "je-detail-source-card", value: je.source_link && (
              <span className="inline-flex items-center gap-1.5">
                <span className="tabular-nums" data-testid="je-detail-source-doc-no">{je.source_link.doc_no || je.source_link.id.slice(0, 8)}</span>
                {je.source_link.route && (
                  <Link to={`${je.source_link.route}/${je.source_link.id}`} data-testid="je-drill-source"
                    className="inline-flex items-center gap-0.5 text-muted-foreground hover:text-foreground">
                    Buka <ExternalLink className="h-3.5 w-3.5" />
                  </Link>
                )}
              </span>
            ) },
          ]} />
        </PageHeader>
      </div>

      <div className="glass-card p-4">
        <h3 className="text-sm md:text-base font-semibold mb-3">Baris jurnal</h3>
        <DataTable
          rows={lineRows}
          columns={lineColumns}
          keyField="id"
          rowTestIdPrefix="je-detail-line"
          empty={<div className="p-6"><EmptyState title="Tidak ada baris" description="Journal ini belum punya baris." /></div>}
          footer={
            <tr className="font-bold" data-testid="je-detail-totals-row">
              <td colSpan={2} className="px-4 py-3 text-right">Total</td>
              <td className="px-4 py-3 text-right tabular-nums" data-testid="je-detail-total-dr">{fmtRp(je.total_dr || 0)}</td>
              <td className="px-4 py-3 text-right tabular-nums" data-testid="je-detail-total-cr">{fmtRp(je.total_cr || 0)}</td>
              <td />
            </tr>
          }
        />
      </div>

      {/* M-467: jurnal Payment dibalik lewat pembatalan Payment-nya, disahkan orang kedua */}
      {["payment_request", "payment_run"].includes(je.source_type) && !je.reversed && can("finance.journal_entry.reverse") && (
        <p className="text-sm text-muted-foreground" data-testid="je-detail-payment-hint">
          Jurnal pembayaran dibalik dari dokumennya: buka{" "}
          <Link className="text-primary hover:underline" data-testid="je-detail-payment-link"
            to={`/finance/${je.source_type === "payment_run" ? "payment-runs" : "payments"}/${je.source_id}`}>
            {je.source_type === "payment_run" ? "payment run-nya, pilih Payment yang salah" : "Payment-nya"}
          </Link>, lalu pilih Ajukan pembatalan.
        </p>
      )}

      {/* L-40 / A1-28: jurnal yang dibalik tetap berstatus posted + flag `reversed` (status "reversed" tidak pernah ditulis) */}
      {je.reversed && (
        <div className="glass-card p-4 border-l-4 border-amber-500 text-sm" data-testid="je-detail-reversed-banner">
          <strong>JE ini di-reverse.</strong> Reversal entry sudah dibuat untuk meng-counter saldo.
        </div>
      )}
      {je.source_type === "reversal" && je.reversal_of && (
        <div className="glass-card p-4 border-l-4 border-sky-500 text-sm flex items-center gap-2" data-testid="je-detail-reversal-banner">
          <RotateCcw className="h-4 w-4" />
          <span>Reversal dari JE {je.reversal_of.slice(0, 8)}…</span>
          <Link to={`/finance/journals/${je.reversal_of}`} className="ml-auto text-sm font-medium text-foreground/80 hover:text-foreground inline-flex items-center gap-1" data-testid="je-detail-original-link">
            Lihat asli <ExternalLink className="h-3 w-3" />
          </Link>
        </div>
      )}

      <Dialog open={revOpen} onOpenChange={setRevOpen}>
        <DialogContent className="max-w-md" data-testid="je-reverse-dialog">
          <DialogHeader>
            <DialogTitle>Reverse Journal Entry?</DialogTitle>
            <DialogDescription>Jurnal pembalik dibuat bertanggal hari ini ({fmtDate(todayJakartaISO())}), bukan tanggal jurnal asli ({fmtDate(je.entry_date)}). Tindakan ini tercatat di audit trail.</DialogDescription>
          </DialogHeader>
          <div className="space-y-1.5">
            <Label htmlFor="je-reverse-reason">Alasan reversal <span className="text-red-700 dark:text-red-400">*</span></Label>
            <Textarea id="je-reverse-reason" value={reason} onChange={e => setReason(e.target.value)} className="glass-input min-h-[100px]" placeholder="Alasan reversal…" data-testid="je-reverse-reason" />
          </div>
          <DialogFooter>
            <Button variant="outline" onClick={() => setRevOpen(false)} data-testid="je-reverse-cancel">Batal</Button>
            <Button onClick={reverse} variant="destructive" disabled={!reason.trim() || busy} data-testid="je-reverse-confirm">{busy ? "Memproses…" : "Reverse jurnal"}</Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </div>
  );
}

