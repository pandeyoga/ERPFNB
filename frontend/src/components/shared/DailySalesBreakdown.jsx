/**
 * DailySalesBreakdown — rincian laporan penjualan harian (channel, revenue bucket, pajak, pembayaran, catatan).
 * Dipakai halaman detail toko dan dialog rincian di Sales Validation (M-235), supaya pemeriksa dan toko melihat angka
 * yang sama. Di dalam dialog bungkus dengan `.nested-cards`.
 *
 * `validateConfirm` / `validatedMessage`: kalimat dialog & pesan validasi — menyebut nominal dan jujur bila tidak ada
 * jurnal (M-461).
 */
import { AlertTriangle, Store } from "lucide-react";
import CashCountSummary, { cashDiffNote } from "@/components/shared/CashCountSummary";
import DataTable from "@/components/shared/DataTable";
import EmptyState from "@/components/shared/EmptyState";
import LoadingState from "@/components/shared/LoadingState";
import { isReopened } from "@/components/shared/salesReopen";
import { fmtDate, fmtDateTime, fmtRp } from "@/lib/format";

export const validateConfirm = (ds, outletName) => ({
  title: ds.no_sales ? "Validasi laporan tanpa penjualan?" : `Validasi penjualan ${fmtRp(ds.grand_total || 0)}?`,
  description: `${outletName || "Toko"} · ${fmtDate(ds.sales_date)}\n${ds.no_sales
    ? `Toko menyatakan tidak ada penjualan: ${ds.no_sales_reason || "tanpa alasan"}. Tidak ada jurnal yang dibuat.`
    : "Jurnal akan dibuat dari nominal ini, dan toko tidak bisa mengubahnya lagi kecuali manajer keuangan membukanya kembali."}${cashDiffNote(ds) ? `\n${cashDiffNote(ds)}.` : ""}`,
  confirmText: "Validasi", destructive: false, testId: "ds-validate-dialog",
});

export const validatedMessage = (saved) => (saved?.journal_entry_id
  ? `Penjualan ${fmtRp(saved.grand_total || 0)} tervalidasi. Jurnal dibuat.`
  : "Laporan tervalidasi tanpa jurnal karena penjualannya Rp 0.");

const SENT = ["submitted", "validating", "validated"];
const Line = ({ label, value, strong }) => (
  <div className={strong ? "flex justify-between pt-2 border-t border-border/50 text-base font-semibold" : "flex justify-between gap-3"}>
    <span className={strong ? "" : "text-muted-foreground"}>{label}</span>
    <span className="tabular-nums font-medium">{fmtRp(value || 0)}</span>
  </div>
);

export default function DailySalesBreakdown({ ds, paymentName, loading = false }) {
  if (loading) return <LoadingState rows={6} />;
  const channelNet = (ds.channels || []).reduce((s, c) => s + Number(c.net || 0), 0);
  const revenue = (ds.revenue_buckets || []).reduce((s, b) => s + Number(b.amount || 0), 0);
  const paid = (ds.payment_breakdown || []).reduce((s, p) => s + Number(p.amount || 0), 0);
  const pmName = (p) => p.payment_method_name || paymentName?.(p) || p.payment_method_id || "Tanpa metode";
  return (
    <div className="space-y-3 lg:space-y-4" data-testid="ds-breakdown">
      {ds.no_sales && (
        <div className="glass-card border-l-4 border-amber-500 p-3 text-sm flex items-start gap-2" data-testid="ds-no-sales-note">
          <Store className="h-4 w-4 mt-0.5 shrink-0 text-amber-800 dark:text-amber-400" />
          <span><strong>Tidak ada penjualan:</strong> {ds.no_sales_reason}</span>
        </div>
      )}
      {!ds.no_sales && revenue <= 0 && (
        <div className="glass-card border-l-4 border-red-500 p-3 text-sm flex items-start gap-2" data-testid="ds-zero-note">
          <AlertTriangle className="h-4 w-4 mt-0.5 shrink-0 text-red-700 dark:text-red-400" />
          <span>Penjualan pada laporan ini <strong>Rp 0</strong>. Toko belum menyatakan bahwa memang tidak ada penjualan.</span>
        </div>
      )}
      {ds.rejected_reason && (
        <div className="glass-card border-l-4 border-red-500 p-3 text-sm" data-testid="ds-rejected-note">
          <strong className="text-red-700 dark:text-red-400">{isReopened(ds) ? "Dibuka kembali Finance:" : "Ditolak:"}</strong> {ds.rejected_reason}
        </div>
      )}
      {!isReopened(ds) && (ds.reopen_history || []).length > 0 && (
        <div className="glass-card border-l-4 border-amber-500 p-3 text-sm space-y-1" data-testid="ds-reopen-history">
          <strong className="text-amber-800 dark:text-amber-400">Pernah dibuka kembali</strong>
          {ds.reopen_history.map((h) => (
            <p key={h.at}>
              {fmtDateTime(h.at)} oleh {h.by_name || "Finance"}: {h.reason}. Nominal sebelumnya {fmtRp(h.grand_total || 0)}.
            </p>
          ))}
        </div>
      )}

      <div className="glass-card p-4">
        <h3 className="text-sm md:text-base font-semibold mb-2">Channels</h3>
        <DataTable
          rows={ds.channels || []}
          keyField="channel"
          stickyHeader={false}
          rowTestIdPrefix="ds-channel-row"
          empty={<EmptyState title="Tidak ada channel" description="Belum ada data penjualan per channel." />}
          columns={[
            { key: "channel", label: "Channel", primary: true,
              render: (c) => <span className="capitalize">{c.label || String(c.channel || "").replace(/_/g, " ")}</span> },
            { key: "gross", label: "Gross", numeric: true, sortable: true, render: (c) => fmtRp(c.gross || 0) },
            { key: "discount", label: "Diskon", numeric: true, render: (c) => fmtRp(c.discount || 0) },
            { key: "net", label: "Net", numeric: true, sortable: true,
              render: (c) => <span className="font-medium">{fmtRp(c.net || 0)}</span> },
          ]}
        />
        {channelNet > 0 && Math.abs(channelNet - revenue) >= 1 && (
          <p className="mt-2 text-xs text-amber-800 dark:text-amber-400" data-testid="ds-channel-diff">
            Net channel {fmtRp(channelNet)} berbeda dengan total revenue bucket {fmtRp(revenue)}.
          </p>
        )}
      </div>

      <div className="grid grid-cols-1 lg:grid-cols-2 gap-3 lg:gap-4">
        <div className="glass-card p-4">
          <h3 className="text-sm md:text-base font-semibold mb-3">Revenue Buckets</h3>
          <div className="space-y-2 text-sm">
            {(ds.revenue_buckets || []).map(b => (
              <Line key={b.bucket} label={<span className="capitalize">{b.label || b.bucket}</span>} value={b.amount} />
            ))}
            <Line label="Service Charge" value={ds.service_charge} />
            <Line label="Pajak" value={ds.tax_amount} />
            {ds.voucher_code && <Line label={`Diskon voucher ${ds.voucher_code}`} value={-Number(ds.voucher_discount_amount || 0)} />}
            <Line label="Total diterima" value={ds.grand_total} strong />
          </div>
        </div>
        <div className="glass-card p-4">
          <h3 className="text-sm md:text-base font-semibold mb-3">Payment Breakdown</h3>
          {(ds.payment_breakdown || []).length === 0 && <div className="text-sm text-muted-foreground">Belum ada pembayaran.</div>}
          <div className="space-y-2 text-sm">
            {(ds.payment_breakdown || []).map((p, i) => <Line key={i} label={pmName(p)} value={p.amount} />)}
            {(ds.payment_breakdown || []).length > 0 && <Line label="Total pembayaran" value={paid} strong />}
          </div>
        </div>
      </div>

      {(ds.cash_count || (!ds.no_sales && SENT.includes(ds.status))) && (
        <div className="glass-card p-4" data-testid="ds-cash-count">
          <h3 className="text-sm md:text-base font-semibold mb-3">Uang tunai di laci</h3>
          {ds.cash_count ? <CashCountSummary count={ds.cash_count} /> : (
            <p className="text-sm text-muted-foreground">
              {ds.daily_close ? "Hari ini ditutup tanpa hitungan uang laci." : "Belum dihitung toko. Hitungannya masuk saat toko menutup hari."}
            </p>
          )}
        </div>
      )}

      {ds.notes && (
        <div className="glass-card p-4">
          <h3 className="text-sm md:text-base font-semibold mb-1">Catatan</h3>
          <p className="text-sm text-muted-foreground whitespace-pre-line">{ds.notes}</p>
        </div>
      )}
    </div>
  );
}
