/** Cek stok toko: stok, batas minimum, dan status setiap barang, juga yang sudah habis.
 *
 * Batas & status datang dari server (`/inventory/stock-check`), aturan yang sama dengan Low Stock Alert dan saran beli
 * (M-173). Pencarian, saringan, dan halaman dikerjakan server; kartu menghitung semua baris.
 */
import { useEffect, useState, useCallback, useRef } from "react";
import { Link } from "react-router-dom";
import { Package, AlertTriangle, RefreshCw, ArrowRight, Wallet } from "lucide-react";
import api, { unwrap, unwrapError } from "@/lib/api";
import { Button } from "@/components/ui/button";
import DataTable from "@/components/shared/DataTable";
import EmptyState from "@/components/shared/EmptyState";
import ListToolbar, { ListSearch } from "@/components/shared/ListToolbar";
import PageHeader from "@/components/shared/PageHeader";
import CompactStatCard from "@/components/shared/CompactStatCard";
import SegmentedFilter from "@/components/shared/SegmentedFilter";
import StatusPill from "@/components/shared/StatusPill";
import TablePager from "@/components/shared/TablePager";
import { fmtRp, fmtNumber, fmtQty } from "@/lib/format";
import { useDebounce } from "@/hooks/useDebounce";
import { useAuth } from "@/lib/auth";
import { canOpenPath } from "@/lib/unifiedNav";
import { useOutletScopeCtx } from "../OutletScopeContext";

const PER_PAGE = 100;
const EMPTY = { rows: [], total: 0, summary: {} };

export default function StockCheck() {
  const { user } = useAuth();
  const { scopedOutlets, outletId, currentOutlet } = useOutletScopeCtx();
  const [data, setData] = useState(EMPTY);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState(null);
  const [q, setQ] = useState("");
  const [status, setStatus] = useState("all");
  const search = useDebounce(q.trim().slice(0, 60), 300);
  // Halaman melekat pada pilihan toko/status/kata kunci: pilihan berubah → otomatis halaman 1
  const view = `${outletId}|${status}|${search}`;
  const [paging, setPaging] = useState({ view, page: 1 });
  const page = paging.view === view ? paging.page : 1;
  const latest = useRef(0);
  const aggregateMode = !outletId;

  const load = useCallback(async () => {
    const mine = ++latest.current;
    setLoading(true);
    setError(null);
    try {
      const params = { page, per_page: PER_PAGE };
      if (outletId) params.outlet_id = outletId;
      if (search) params.search = search;
      if (status !== "all") params.status = status;
      const res = await api.get("/inventory/stock-check", { params });
      if (mine !== latest.current) return;          // jawaban lama tidak menimpa pilihan baru
      const meta = res.data?.meta || {};
      setData({ rows: (unwrap(res) || []).map((r) => ({ ...r, _rk: `${r.item_id}-${r.outlet_id}` })), total: meta.total || 0, summary: meta.summary || {} });
    } catch (e) {
      if (mine !== latest.current) return;
      setData(EMPTY);
      setError(unwrapError(e));
    } finally {
      if (mine === latest.current) setLoading(false);
    }
  }, [outletId, page, search, status]);

  useEffect(() => { load(); }, [load]);

  const { summary } = data;
  const need = (summary.critical || 0) + (summary.low || 0);
  const filtering = !!search || status !== "all";

  const columns = [
    { key: "item_name", label: "Item", primary: true,
      render: (r) => <span className="font-medium">{r.item_name || r.item_id}</span> },
    ...(aggregateMode ? [{ key: "outlet_name", label: "Outlet" }] : []),
    { key: "qty", label: "Stok", numeric: true,
      render: (r) => <><span>{fmtQty(r.qty)}</span> <span className="text-muted-foreground text-xs">{r.unit || ""}</span></> },
    { key: "par_level", label: "Batas minimum", numeric: true,
      render: (r) => <span className="text-muted-foreground">{r.par_level > 0 ? fmtQty(r.par_level) : "—"}</span> },
    { key: "last_unit_cost", label: "Harga/Unit", numeric: true, render: (r) => fmtRp(r.last_unit_cost || 0) },
    { key: "total_value", label: "Nilai", numeric: true,
      render: (r) => <span className="font-semibold">{fmtRp(r.total_value || 0)}</span> },
    { key: "status", label: "Status", render: (r) => <StatusPill status={`stock_${r.status}`} /> },
  ];

  return (
    <div className="space-y-3 lg:space-y-4" data-testid="outlet-stock-check">
      <PageHeader
        icon={Package}
        title="Stock Check"
        subtitle={`Level stok terkini · ${currentOutlet ? currentOutlet.name : `Semua Outlet (${scopedOutlets.length})`}`}
        className="mb-0 md:mb-0"
        actions={
          <>
            <Button variant="outline" onClick={load} data-testid="stock-check-refresh">
              <RefreshCw className="h-4 w-4" /> Muat ulang
            </Button>
            {canOpenPath(user, "/inventory/opname") && (
              <Button variant="outline" asChild>
                <Link to="/inventory/opname" data-testid="stock-check-opname">
                  Mulai Opname <ArrowRight className="h-4 w-4" />
                </Link>
              </Button>
            )}
          </>
        }
      />

      <div className="grid grid-cols-2 lg:grid-cols-3 gap-3">
        <CompactStatCard label="Total Item" value={fmtNumber(summary.items || 0)} icon={Package} color="aurora-1" loading={loading} testId="stock-kpi-total" />
        <CompactStatCard label="Perlu Restock" value={fmtNumber(need)} sub={`${fmtNumber(summary.critical || 0)} habis · ${fmtNumber(summary.low || 0)} rendah`}
          icon={AlertTriangle} color="aurora-3" tone={need > 0 ? "warning" : "default"} loading={loading} testId="stock-kpi-low"
          onClick={() => setStatus((s) => (s === "below" ? "all" : "below"))} active={status === "below"} />
        <CompactStatCard label="Total Nilai Persediaan" value={fmtRp(summary.total_value || 0)}
          icon={Wallet} color="aurora-4" loading={loading} testId="stock-kpi-value" className="col-span-2 lg:col-span-1" />
      </div>

      <div className="glass-card overflow-hidden">
        <ListToolbar testId="stock-check-toolbar" search={(
          <ListSearch value={q} onChange={setQ} placeholder="Cari nama item…" ariaLabel="Cari nama item" testId="stock-check-search" />
        )}>
          <SegmentedFilter value={status} onChange={setStatus} ariaLabel="Status stok" testId="stock-check-status" options={[
            { value: "all", label: "Semua" }, { value: "below", label: "Perlu restock" }, { value: "critical", label: "Habis" }, { value: "ok", label: "Cukup" }]} />
        </ListToolbar>
        <DataTable
          columns={columns}
          rows={data.rows}
          keyField="_rk"
          loading={loading}
          empty={error ? (
            <EmptyState icon={AlertTriangle} title="Gagal memuat stok" description={error}
              action={<Button variant="outline" onClick={load} data-testid="stock-check-retry"><RefreshCw /> Coba lagi</Button>} />
          ) : (
            <EmptyState
              icon={Package}
              title={filtering ? "Item tidak ditemukan" : "Belum ada data stok"}
              description={filtering
                ? "Ubah kata kunci atau status stok."
                : "Stok akan muncul setelah ada item di master data dan penerimaan barang (GR)."}
            />
          )}
          rowTestIdPrefix="stock-check-row"
        />
        {!loading && (
          <TablePager page={page} pageSize={PER_PAGE} total={data.total} shown={data.rows.length} onPage={(p) => setPaging({ view, page: p })} testId="stock-check-pager" />
        )}
      </div>
    </div>
  );
}
