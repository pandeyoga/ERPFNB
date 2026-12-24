/** Daftar pesanan harian satu bagian: KDO (Kitchen), BDO (Bar), atau FDO (Floor) lewat prop `kind`.
 *  Ketuk baris = buka isinya; formulir & rincian ada di DailyOrderDialog. */
import { useCallback, useEffect, useState } from "react";
import { Plus } from "lucide-react";
import api, { unwrap } from "@/lib/api";
import { Button } from "@/components/ui/button";
import SimpleSelect from "@/components/shared/SimpleSelect";
import StatusPill from "@/components/shared/StatusPill";
import EmptyState from "@/components/shared/EmptyState";
import DataTable from "@/components/shared/DataTable";
import { fmtDate } from "@/lib/format";
import { toast } from "sonner";
import { useOutletScopeCtx } from "./OutletScopeContext";
import { DAILY_ORDER_STATUS_OPTIONS, dailyOrderKind, dailyOrderLabel, lineName } from "./dailyOrderKinds";
import DailyOrderDialog from "./DailyOrderDialog";

/** "Ayam Fillet, Beras, +3 lagi" — cukup untuk mengenali pesanan tanpa membukanya. */
function linesSummary(lines = []) {
  const names = lines.slice(0, 2).map(lineName).join(", ");
  return lines.length > 2 ? `${names}, +${lines.length - 2} lagi` : names || "—";
}

/** `openTarget` (dari tautan): { id } langsung membuka pesanan, { kind } langsung membuka formulir. */
export default function KdoBdoList({ kind = "kdo", openTarget = null, onDialogClosed }) {
  const meta = dailyOrderKind(kind);
  const Icon = meta.icon;
  const { scopedOutlets: userOutlets, outletId, loaded } = useOutletScopeCtx();
  const [items, setItems] = useState([]);
  const [loading, setLoading] = useState(true);
  const [target, setTarget] = useState(openTarget);
  const [status, setStatus] = useState("");
  const [page, setPage] = useState(1);
  const [pageMeta, setPageMeta] = useState({ total: 0, per_page: 20 });

  const load = useCallback(async () => {
    setLoading(true);
    try {
      const params = { page, per_page: 20 };
      if (outletId) params.outlet_id = outletId;
      if (status) params.status = status;
      const res = await api.get(meta.apiPath, { params });
      setItems(unwrap(res) || []);
      setPageMeta(res.data?.meta || {});
    } catch (e) {
      toast.error("Daftar pesanan gagal dimuat. Periksa jaringan, lalu muat ulang halaman.");
    } finally {
      setLoading(false);
    }
  }, [page, outletId, status, meta.apiPath]);
  useEffect(() => { load(); }, [load]);
  useEffect(() => { if (openTarget) setTarget(openTarget); }, [openTarget]);

  const totalPages = Math.max(1, Math.ceil((pageMeta.total || 0) / (pageMeta.per_page || 20)));

  return (
    <div className="space-y-3">
      {/* Section toolbar: judul station + filter status + aksi buat.
          Outlet picker ada di header Outlet Aktif. */}
      <div className="glass-card p-3 flex flex-col sm:flex-row sm:items-center gap-3" data-testid={`${kind}-toolbar`}>
        <div className="flex items-center gap-2.5 min-w-0 flex-1">
          <div className="h-8 w-8 rounded-[calc(var(--radius)-2px)] grad-aurora-soft flex items-center justify-center shrink-0">
            <Icon className="h-4 w-4" />
          </div>
          <div className="min-w-0">
            <h2 className="text-base md:text-lg font-semibold leading-tight">{meta.title}</h2>
            <p className="text-xs text-muted-foreground">{meta.description}</p>
          </div>
        </div>
        <div className="flex items-center gap-2">
          <div className="w-full sm:w-48">
            <SimpleSelect
              value={status}
              onValueChange={(v) => { setStatus(v); setPage(1); }}
              options={DAILY_ORDER_STATUS_OPTIONS}
              placeholder="Semua status"
              className="glass-input w-full"
              ariaLabel="Filter status"
              testId={`${kind}-status`}
            />
          </div>
          <Button
            onClick={() => setTarget({ kind })}
            className="shrink-0"
            data-testid={`${kind}-new`}
          >
            <Plus className="h-4 w-4" /> {meta.doc} Baru
          </Button>
        </div>
      </div>

      {/* List */}
      <div className="glass-card">
        <DataTable
          columns={[
            {
              key: "doc_no", label: "No Dokumen", primary: true,
              render: pr => <span className="text-xs font-medium tabular-nums">{pr.doc_no || pr.id.slice(0, 8)}</span>,
            },
            { key: "request_date", label: "Tanggal", render: pr => fmtDate(pr.request_date) },
            {
              key: "outlet", label: "Outlet",
              render: pr => userOutlets.find(o => o.id === pr.outlet_id)?.name || pr.outlet_id,
            },
            {
              key: "items", label: "Barang",
              render: pr => linesSummary(pr.lines),
            },
            { key: "status", label: "Status", render: pr => <StatusPill status={pr.status} label={dailyOrderLabel(pr)} /> },
          ]}
          rows={items}
          loading={loading}
          empty={
            <EmptyState
              icon={Icon}
              title={status ? `Tidak ada ${meta.doc} dengan status ini` : `Belum ada ${meta.doc}`}
              description={`Buat ${meta.doc} untuk mengajukan kebutuhan bahan harian ke purchasing.`}
              action={<Button size="sm" variant="outline" onClick={() => setTarget({ kind })}>{meta.doc} Baru</Button>}
            />
          }
          onRowClick={pr => setTarget({ id: pr.id })}
          rowAction={pr => <Button size="sm" variant="outline" onClick={() => setTarget({ id: pr.id })} data-testid={`${kind}-open-${pr.id}`}>Lihat</Button>}
          rowTestIdPrefix={kind}
        />
        {totalPages > 1 && (
          <div className="px-4 py-3 border-t border-border/50 flex items-center justify-between text-xs text-muted-foreground">
            <span>Total: {pageMeta.total}</span>
            <div className="flex items-center gap-2">
              <Button size="sm" variant="outline" disabled={page <= 1} onClick={() => setPage(p => p - 1)} aria-label="Halaman sebelumnya">Sebelumnya</Button>
              <span className="px-1 tabular-nums">{page}/{totalPages}</span>
              <Button size="sm" variant="outline" disabled={page >= totalPages} onClick={() => setPage(p => p + 1)} aria-label="Halaman berikutnya">Berikutnya</Button>
            </div>
          </div>
        )}
      </div>

      <DailyOrderDialog
        target={loaded === false ? null : target}
        outlets={userOutlets}
        defaultOutletId={outletId}
        onClose={() => { setTarget(null); onDialogClosed?.(); }}
        onChanged={load}
      />
    </div>
  );
}
