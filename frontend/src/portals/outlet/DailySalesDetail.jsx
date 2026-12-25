/** Daily Sales Detail — read-only view + Validate/Reject/Buka kembali (finance) buttons + Edit (outlet). */
import { useEffect, useState, useCallback } from "react";
import { useNavigate, useParams, Link } from "react-router-dom";
import { ArrowLeft, Edit2, CheckCircle2, XCircle, Receipt, RotateCcw } from "lucide-react";
import api, { unwrap, unwrapError } from "@/lib/api";
import { Button } from "@/components/ui/button";
import { fmtRp, fmtDate, fmtDateTime } from "@/lib/format";
import StatusPill from "@/components/shared/StatusPill";
import EmptyState from "@/components/shared/EmptyState";
import LoadingState from "@/components/shared/LoadingState";
import DailySalesBreakdown, { validateConfirm, validatedMessage } from "@/components/shared/DailySalesBreakdown";
import PageHeader from "@/components/shared/PageHeader";
import { REOPEN_PERM, reopenSales, salesPillStatus } from "@/components/shared/salesReopen";
import { toast } from "sonner";
import { useAuth } from "@/lib/auth";
import { confirmDialog, promptDialog } from "@/components/shared/confirmDialog";

import { fetchAll } from "@/lib/api";
import KeyFacts from "@/components/shared/KeyFacts";
export default function DailySalesDetail() {
  const { id } = useParams();
  const navigate = useNavigate();
  const { can } = useAuth();
  const [ds, setDs] = useState(null);
  const [outlets, setOutlets] = useState([]);
  const [paymentMethods, setPaymentMethods] = useState([]);
  const [loading, setLoading] = useState(true);
  const [failed, setFailed] = useState(null);     // { denied, message }

  const load = useCallback(async () => {
    setLoading(true);
    try {
      const [r, o, pm] = await Promise.all([
        api.get(`/outlet/daily-sales/${id}`),
        fetchAll("/master/outlets"),
        // Nama metode pembayaran: entri lama hanya menyimpan payment_method_id → tampil UUID.
        fetchAll("/master/payment-methods").catch(() => null),
      ]);
      setDs(unwrap(r));
      setOutlets(unwrap(o) || []);
      setPaymentMethods(pm ? (unwrap(pm) || []) : []);
      setFailed(null);
    } catch (e) {
      setFailed({ denied: [403, 404].includes(e?.response?.status), message: unwrapError(e) });
    } finally {
      setLoading(false);
    }
  }, [id]);
  useEffect(() => { load(); }, [load]);

  const back = (
    <Button variant="ghost" size="sm" onClick={() => navigate("/outlet/daily-sales")} className="-ml-2 mb-1" data-testid="ds-back">
      <ArrowLeft className="h-4 w-4" /> Kembali ke Daily Sales
    </Button>
  );

  if (loading) return <LoadingState rows={8} />;
  if (failed || !ds) {
    return (
      <div className="space-y-3 max-w-5xl mx-auto">
        {back}
        <div className="glass-card">
          <EmptyState icon={Receipt} testId="ds-detail-failed"
            title={failed?.denied ? "Laporan tidak bisa dibuka" : "Laporan gagal dimuat"}
            description={failed?.denied
              ? "Laporan ini tidak ada atau milik toko lain. Akun Anda hanya bisa membuka laporan toko yang diberikan kepada Anda."
              : failed?.message}
            {...(failed?.denied ? {} : { actionLabel: "Coba lagi", onAction: load })} />
        </div>
      </div>
    );
  }
  const outletName = ds.outlet_name || outlets.find(o => o.id === ds.outlet_id)?.name || ds.outlet_id;

  async function validate() {
    if (!(await confirmDialog(validateConfirm(ds, outletName)))) return;
    try {
      const saved = unwrap(await api.post(`/outlet/daily-sales/${id}/validate`));
      toast.success(validatedMessage(saved));
      load();
    } catch (e) {
      toast.error(e.response?.data?.errors?.[0]?.message || "Gagal validasi");
    }
  }

  async function rejectSubmit() {
    const reason = await promptDialog({
      title: `Tolak penjualan ${fmtRp(ds.grand_total || 0)}?`,
      description: "Toko diberi tahu beserta alasannya agar bisa memperbaiki dan mengajukan ulang.",
      label: "Alasan penolakan",
      placeholder: "Mis: Total pembayaran tidak cocok dengan total diterima…",
      multiline: true,
      destructive: true,
      confirmText: "Tolak",
    });
    if (!reason) return;
    try {
      await api.post(`/outlet/daily-sales/${id}/reject`, { reason });
      toast.success("Daily sales ditolak. Toko diberi tahu beserta alasannya.");
      load();
    } catch (e) {
      toast.error(e.response?.data?.errors?.[0]?.message || "Gagal menolak");
    }
  }

  const canValidate = can("finance.sales.validate") && ds.status === "submitted";
  const canReject = can("finance.sales.request_fix") && ds.status === "submitted";
  const canReopen = can(REOPEN_PERM) && ds.status === "validated";      // M-462
  const canEdit = (ds.status === "draft" || ds.status === "rejected") && can("outlet.daily_sales.create");

  return (
    <div className="space-y-3 lg:space-y-4 max-w-5xl mx-auto" data-testid="daily-sales-detail-page">
      <div data-testid="ds-detail-header">
        {back}
        <PageHeader
          icon={Receipt}
          title={`Daily Sales ${fmtDate(ds.sales_date)}`}
          noExtras
          subtitle={outletName}
          className="mb-0 md:mb-0"
          actions={(canEdit || canReject || canValidate || canReopen) && (
            <>
              {canEdit && (
                <Button variant="outline" asChild>
                  <Link to={`/outlet/daily-sales/${id}/edit`} data-testid="ds-edit">
                    <Edit2 className="h-4 w-4" /> Edit
                  </Link>
                </Button>
              )}
              {canReject && (
                <Button onClick={rejectSubmit} variant="outline" className="text-red-700 dark:text-red-400 hover:bg-red-500/10" data-testid="ds-reject">
                  <XCircle className="h-4 w-4" /> Tolak
                </Button>
              )}
              {canReopen && (
                <Button onClick={async () => { if (await reopenSales(ds, outletName)) load(); }} variant="outline" data-testid="ds-reopen">
                  <RotateCcw className="h-4 w-4" /> Buka kembali
                </Button>
              )}
              {canValidate && (
                <Button onClick={validate} data-testid="ds-validate">
                  <CheckCircle2 className="h-4 w-4" /> Validasi
                </Button>
              )}
            </>
          )}
        >
          {/* Fakta kunci di header, bukan kartu tipis (DESIGN_SYSTEM §10.10) */}
          <KeyFacts testId="ds-key-facts" items={[
            { label: "Status", value: <StatusPill status={salesPillStatus(ds)} /> },
            { label: "Toko", value: outletName },
            { label: "Tanggal", value: fmtDate(ds.sales_date) },
            { label: "Total diterima", numeric: true, value: fmtRp(ds.grand_total || 0) },
            { label: "Jumlah transaksi", numeric: true, value: ds.transaction_count || 0 },
            { label: "Diajukan", value: ds.submitted_at ? fmtDateTime(ds.submitted_at) : "—" },
            { label: "Jurnal", hidden: !ds.journal_entry_id, value: ds.journal_entry_id && (
              <Link to={`/finance/journals/${ds.journal_entry_id}`} className="hover:underline" data-testid="ds-journal-link">Lihat jurnal</Link>
            ) },
          ]} />
        </PageHeader>
      </div>

      <DailySalesBreakdown ds={ds} paymentName={(p) => paymentMethods.find(m => m.id === p.payment_method_id)?.name} />
    </div>
  );
}
