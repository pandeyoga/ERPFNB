/** Hampir Kedaluwarsa — batch bersisa dari item terlacak (track_batch/track_expiry) yang kedaluwarsa dalam
 * N hari atau sudah lewat (ADR-0013, L-48). Sumber: GET /inventory/batches/expiring (lingkup toko pengguna).
 * Ambang bawaan = setelan BATCH_EXPIRY_WARN_DAYS (backend); pengguna bisa memilih 7/14/30 hari.
 */
import { useCallback, useEffect, useState } from "react";
import { CalendarClock, RefreshCw, ShieldCheck, XOctagon, Hourglass, Layers } from "lucide-react";
import api, { unwrap } from "@/lib/api";
import { Button } from "@/components/ui/button";
import EmptyState from "@/components/shared/EmptyState";
import DataTable from "@/components/shared/DataTable";
import PageHeader from "@/components/shared/PageHeader";
import CompactStatCard from "@/components/shared/CompactStatCard";
import SegmentedFilter from "@/components/shared/SegmentedFilter";
import StatusPill from "@/components/shared/StatusPill";
import ListToolbar from "@/components/shared/ListToolbar";
import { StoreFilter } from "@/components/shared/ScopeControls";
import useOutletScope from "@/hooks/useOutletScope";
import { fmtDate, fmtNumber } from "@/lib/format";
import { toast } from "sonner";

const DAY_OPTIONS = [
  { value: "default", label: "Bawaan", testId: "exp-days-default" },
  { value: "7", label: "7 hari", testId: "exp-days-7" },
  { value: "14", label: "14 hari", testId: "exp-days-14" },
  { value: "30", label: "30 hari", testId: "exp-days-30" },
];

function daysLeftLabel(n) {
  if (n == null) return "—";
  if (n < 0) return `Lewat ${-n} hari`;
  if (n === 0) return "Hari ini";
  return `${n} hari lagi`;
}

export default function ExpiringBatches() {
  const { outletId, params: scopeParams, storeFilter } = useOutletScope();
  const [days, setDays] = useState("default");
  const [data, setData] = useState({ rows: [], total: 0, expired: 0, expiring: 0 });
  const [loading, setLoading] = useState(true);

  const load = useCallback(async () => {
    setLoading(true);
    try {
      const params = { ...scopeParams, include_expired: true };
      if (days !== "default") params.days = Number(days);
      const res = await api.get("/inventory/batches/expiring", { params });
      setData(unwrap(res) || { rows: [], total: 0, expired: 0, expiring: 0 });
    } catch (e) {
      toast.error("Gagal memuat batch hampir kedaluwarsa");
    } finally { setLoading(false); }
  // eslint-disable-next-line react-hooks/exhaustive-deps -- scopeParams objek baru tiap render; outletId = pemicu
  }, [days, outletId]);
  useEffect(() => { load(); }, [load]);

  const rows = data.rows || [];

  return (
    <div className="space-y-3 lg:space-y-4" data-testid="expiring-batches-page">
      <PageHeader
        icon={CalendarClock}
        title="Hampir Kedaluwarsa"
        subtitle="Batch item terlacak yang kedaluwarsa dalam ambang hari atau sudah lewat — pakai lebih dulu (FEFO) atau catat sebagai waste."
        className="mb-0 md:mb-0"
        actions={
          <Button variant="outline" onClick={load} disabled={loading} data-testid="exp-refresh">
            <RefreshCw /> Muat ulang
          </Button>
        }
      />

      <div className="grid grid-cols-1 sm:grid-cols-3 gap-3">
        <CompactStatCard size="sm" label="Total batch" sub={data.until ? `s.d. ${fmtDate(data.until)}` : undefined}
          value={data.total || 0} icon={Layers} color="aurora-1" loading={loading} testId="exp-tile-total" />
        <CompactStatCard size="sm" label="Hampir kedaluwarsa" sub={data.days != null ? `≤ ${data.days} hari` : undefined}
          value={data.expiring || 0} tone="warning" icon={Hourglass} color="aurora-5" loading={loading} testId="exp-tile-expiring" />
        <CompactStatCard size="sm" label="Sudah kedaluwarsa" value={data.expired || 0} tone="danger"
          icon={XOctagon} color="aurora-6" loading={loading} testId="exp-tile-expired" />
      </div>

      <div className="glass-card overflow-hidden" data-testid="exp-table-card">
        <ListToolbar testId="exp-toolbar">
          <StoreFilter filter={storeFilter} bare testId="exp-outlet" />
          <SegmentedFilter value={days} onChange={setDays} options={DAY_OPTIONS} ariaLabel="Ambang hari" testId="exp-days" />
        </ListToolbar>
        <DataTable
          rows={rows}
          keyField="id"
          loading={loading}
          rowTestIdPrefix="exp-row"
          empty={<EmptyState icon={ShieldCheck} title="Tidak ada batch hampir kedaluwarsa"
            description="Hanya item dengan pelacakan batch/kedaluwarsa aktif (Item Catalog) yang tampil di sini." />}
          columns={[
            { key: "item_name", label: "Item", primary: true, sortable: true,
              render: (r) => (
                <div>
                  <div className="font-medium text-sm">{r.item_name || r.item_id}</div>
                  <div className="text-xs text-muted-foreground">{r.outlet_name || r.outlet_id}</div>
                </div>
              ) },
            { key: "batch_no", label: "No. Batch", sortable: true,
              render: (r) => r.batch_no || <span className="text-xs text-muted-foreground">Tanpa batch</span> },
            { key: "expiry_date", label: "Tanggal Kedaluwarsa", sortable: true,
              render: (r) => (r.expiry_date ? fmtDate(r.expiry_date) : "—") },
            { key: "days_left", label: "Sisa Hari", numeric: true, sortable: true,
              render: (r) => (
                <span className={r.days_left != null && r.days_left < 0
                  ? "text-rose-700 dark:text-rose-400 font-semibold"
                  : "text-amber-800 dark:text-amber-400 font-medium"}>
                  {daysLeftLabel(r.days_left)}
                </span>
              ) },
            { key: "qty_remaining", label: "Sisa Qty", numeric: true, sortable: true,
              render: (r) => (
                <span>
                  <span className="font-semibold">{fmtNumber(r.qty_remaining, 2)}</span>
                  <span className="text-xs text-muted-foreground"> {r.unit}</span>
                </span>
              ) },
            { key: "status", label: "Status",
              render: (r) => <StatusPill status={r.days_left != null && r.days_left < 0 ? "expired" : "due"}
                label={r.days_left != null && r.days_left < 0 ? undefined : "Hampir Kedaluwarsa"} /> },
          ]}
        />
      </div>
    </div>
  );
}
