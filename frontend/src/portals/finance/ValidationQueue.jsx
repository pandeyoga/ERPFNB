/** Sales Validation Queue — Finance approves submitted DS → generates JE; manajer keuangan bisa membukanya kembali (M-462). */
import { useEffect, useRef, useState, useCallback } from "react";
import { Link, useSearchParams } from "react-router-dom";
import { ClipboardCheck, CheckCircle2, XCircle, Eye, Clock, ChevronLeft, ChevronRight, FileImage, RotateCcw } from "lucide-react";
import api, { unwrap } from "@/lib/api";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Textarea } from "@/components/ui/textarea";
import { Label } from "@/components/ui/label";
import {
  Dialog, DialogContent, DialogFooter, DialogHeader, DialogTitle, DialogDescription,
} from "@/components/ui/dialog";
import EmptyState from "@/components/shared/EmptyState";
import DataTable from "@/components/shared/DataTable";
import { cashDiffNote } from "@/components/shared/CashCountSummary";
import DailySalesBreakdown, { validateConfirm, validatedMessage } from "@/components/shared/DailySalesBreakdown";
import ListToolbar from "@/components/shared/ListToolbar";
import PageHeader from "@/components/shared/PageHeader";
import { StoreFilter } from "@/components/shared/ScopeControls";
import { REOPEN_PERM, isReopened, reopenSales, salesPillStatus } from "@/components/shared/salesReopen";
import SegmentedFilter from "@/components/shared/SegmentedFilter";
import StatusPill from "@/components/shared/StatusPill";
import { fmtRp, fmtDate, fmtRelative } from "@/lib/format";
import { toast } from "sonner";
import { confirmDialog } from "@/components/shared/confirmDialog";
import { useAuth } from "@/lib/auth";
import { canOpenPath } from "@/lib/unifiedNav";
import useOutletScope from "@/hooks/useOutletScope";

const STATUSES = ["submitted", "validated", "rejected"];

export default function ValidationQueue() {
  const [params, setParams] = useSearchParams(); // ?status=&id= dari notifikasi tutup harian
  const [items, setItems] = useState([]);
  const [loading, setLoading] = useState(true);
  const [page, setPage] = useState(1);
  // Default = yang benar-benar menunggu; tanpa filter API mengembalikan juga yang sudah
  // divalidasi/ditolak (dulu tampil "303 menunggu" lengkap dengan tombol Validasi).
  const [status, setStatus] = useState(() => (STATUSES.includes(params.get("status")) ? params.get("status") : "submitted"));
  const [sort, setSort] = useState(null);       // judul kolom → diurutkan server, untuk semua halaman
  const [meta, setMeta] = useState({ total: 0, per_page: 50 });
  const [reject, setReject] = useState(null);
  const [reason, setReason] = useState("");
  const [actingId, setActingId] = useState(null);
  const [detail, setDetail] = useState(null);   // baris yang rinciannya dibuka di dalam layar ini (M-235)
  const { user, can } = useAuth();
  const linkedId = params.get("id");
  const { outletId, setOutletId, storeFilter } = useOutletScope();
  const [dateFrom, setDateFrom] = useState("");
  const [dateTo, setDateTo] = useState("");
  const pickedStore = storeFilter.options.length ? outletId : "";   // konteks satu toko = bukan filter lokal
  const filtered = !!(dateFrom || dateTo || pickedStore);
  const clearFilters = () => { setDateFrom(""); setDateTo(""); setOutletId(""); setPage(1); };
  useEffect(() => { setPage(1); }, [outletId]);

  const request = useRef(0);   // jawaban lama yang datang terlambat tidak menimpa hasil filter terbaru
  const load = useCallback(async () => {
    const mine = ++request.current;
    setLoading(true);
    try {
      const res = await api.get("/finance/validation-queue", { params: { page, per_page: 50, status,
        ...(outletId && { outlet_id: outletId }), ...(dateFrom && { date_from: dateFrom }), ...(dateTo && { date_to: dateTo }),
        ...(sort && { sort_by: sort.key, sort_dir: sort.dir }) } });
      if (mine !== request.current) return;
      setItems(unwrap(res) || []);
      setMeta(res.data?.meta || {});
    } catch (e) {
      if (mine === request.current) toast.error("Gagal memuat antrian validasi");
    } finally { if (mine === request.current) setLoading(false); }
  }, [page, status, outletId, dateFrom, dateTo, sort]);
  useEffect(() => { load(); }, [load]);

  /** Rincian dibuka di layar ini: pemeriksa Finance tidak punya menu Outlet, jadi tautan ke sana berakhir /no-access. */
  async function openDetail(ds) {
    setDetail({ ...ds, loading: true });
    try {
      const full = unwrap(await api.get(`/outlet/daily-sales/${ds.id}`, { scope: false }));
      setDetail(d => (d?.id === ds.id ? { ...ds, ...full, loading: false } : d));
    } catch (e) {
      setDetail(d => (d?.id === ds.id ? null : d));
      toast.error(e.response?.data?.errors?.[0]?.message || "Rincian gagal dimuat. Coba buka lagi.");
    }
  }

  useEffect(() => {
    if (!linkedId) return;
    if (STATUSES.includes(params.get("status"))) setStatus(params.get("status"));
    openDetail({ id: linkedId });
    setParams((p) => { const next = new URLSearchParams(p); next.delete("id"); return next; }, { replace: true });
    // eslint-disable-next-line react-hooks/exhaustive-deps -- dibuka sekali per tautan
  }, [linkedId]);

  async function validate(ds) {
    if (actingId) return; // RC-12/POS-03: one in-flight action at a time (no double-posting)
    if (!(await confirmDialog(validateConfirm(ds, ds.outlet_name)))) return;
    setActingId(ds.id);
    try {
      const saved = unwrap(await api.post(`/outlet/daily-sales/${ds.id}/validate`));
      toast.success(validatedMessage(saved));
      setDetail(null);
      load();
    } catch (e) {
      toast.error(e.response?.data?.errors?.[0]?.message || "Gagal memvalidasi");
    } finally {
      setActingId(null);
    }
  }

  async function reopen(ds) {
    if (actingId) return;
    setActingId(ds.id);
    try {
      if (await reopenSales(ds, ds.outlet_name)) { setDetail(null); load(); }
    } finally {
      setActingId(null);
    }
  }

  async function rejectSubmit() {
    if (!reason.trim()) { toast.error("Alasan wajib"); return; }
    if (actingId) return;
    setActingId(reject.id);
    try {
      await api.post(`/outlet/daily-sales/${reject.id}/reject`, { reason });
      toast.success("Daily sales ditolak. Toko diberi tahu beserta alasannya.");
      setReject(null); setReason(""); setDetail(null);
      load();
    } catch (e) {
      toast.error(e.response?.data?.errors?.[0]?.message || "Gagal menolak");
    } finally {
      setActingId(null);
    }
  }

  const totalPages = Math.max(1, Math.ceil((meta.total || 0) / (meta.per_page || 50)));

  return (
    <div data-testid="validation-queue-page" className="space-y-3 lg:space-y-4">
      <div data-testid="vq-header-card">
        <PageHeader
          icon={ClipboardCheck}
          title="Sales Validation"
          subtitle="Daily sales yang sudah di-submit outlet. Validasi untuk membuat jurnal otomatis, atau tolak agar outlet memperbaiki."
          actions={status === "submitted" && (
            <span className="inline-flex items-center h-8 px-3 rounded-full bg-amber-500/15 text-amber-800 dark:text-amber-400 text-sm font-semibold tabular-nums" data-testid="vq-pending-count">
              {meta.total || 0} menunggu
            </span>
          )}
        />
      </div>

      <div data-testid="vq-table-card" className="glass-card overflow-hidden">
        <ListToolbar testId="vq-toolbar">
          <SegmentedFilter
            value={status}
            onChange={(v) => { setStatus(v); setPage(1); }}
            ariaLabel="Status validasi"
            testId="vq-status-filter"
            options={[
              { value: "submitted", label: "Menunggu validasi", testId: "vq-status-submitted" },
              { value: "validated", label: "Tervalidasi", testId: "vq-status-validated" },
              { value: "rejected", label: "Ditolak", testId: "vq-status-rejected" },
            ]}
          />
          <StoreFilter filter={storeFilter} bare testId="vq-store-filter" />
          <div className="flex items-center gap-1.5">
            <Input type="date" value={dateFrom} max={dateTo || undefined} aria-label="Dari tanggal" className="glass-input w-[150px]"
              onChange={(e) => { setDateFrom(e.target.value); setPage(1); }} data-testid="vq-date-from" />
            <span className="text-xs text-muted-foreground">sampai</span>
            <Input type="date" value={dateTo} min={dateFrom || undefined} aria-label="Sampai tanggal" className="glass-input w-[150px]"
              onChange={(e) => { setDateTo(e.target.value); setPage(1); }} data-testid="vq-date-to" />
          </div>
          {filtered && (
            <Button variant="ghost" onClick={clearFilters} data-testid="vq-filter-clear">Hapus filter</Button>
          )}
        </ListToolbar>
        <DataTable
          rows={items}
          keyField="id"
          loading={loading}
          rowTestIdPrefix="vq-row"
          onSort={(next) => { setSort(next); setPage(1); }}
          empty={<div className="p-6"><EmptyState icon={ClipboardCheck}
            title={filtered ? "Tidak ada yang cocok" : status === "submitted" ? "Inbox kosong" : "Belum ada data"}
            description={filtered ? "Ubah tanggal atau tokonya, atau hapus filter." : status === "submitted" ? "Tidak ada daily sales yang menunggu validasi." : "Tidak ada daily sales dengan status ini."} /></div>}
          columns={[
            { key: "sales_date", label: "Tanggal", sortable: true, primary: true,
              render: (ds) => <span className="font-medium">{fmtDate(ds.sales_date)}</span> },
            { key: "outlet_name", label: "Outlet",
              render: (ds) => (
                <div className="min-w-0">
                  <div>{ds.outlet_name}</div>
                  {ds.status === "rejected" && ds.rejected_reason && (
                    <div className="text-xs text-red-700 dark:text-red-400 max-w-[260px]" data-testid={`vq-reason-${ds.id}`}>{isReopened(ds) ? "Dibuka kembali: " : "Alasan: "}{ds.rejected_reason}</div>
                  )}
                  {cashDiffNote(ds) && (
                    <div className="text-xs text-amber-800 dark:text-amber-400 max-w-[260px]" data-testid={`vq-cash-${ds.id}`}>{cashDiffNote(ds)}</div>
                  )}
                  {ds.no_sales && (
                    <div className="text-xs text-amber-800 dark:text-amber-400 max-w-[260px]" data-testid={`vq-no-sales-${ds.id}`}>Tidak ada penjualan: {ds.no_sales_reason}</div>
                  )}
                </div>
              ) },
            { key: "grand_total", label: "Total diterima", numeric: true, sortable: true,
              render: (ds) => <span className="font-semibold">{fmtRp(ds.grand_total || 0)}</span> },
            { key: "transaction_count", label: "Trx", numeric: true,
              render: (ds) => <span className="text-muted-foreground">{ds.transaction_count || 0}</span> },
            { key: "submitted_at", label: "Diajukan",
              render: (ds) => (
                <span className="text-xs text-muted-foreground inline-flex items-center gap-1">
                  <Clock className="h-3 w-3" />{ds.submitted_at ? fmtRelative(ds.submitted_at) : "—"}
                </span>
              ) },
          ]}
          rowAction={(ds) => ds.status !== "submitted" ? (
            <div className="inline-flex items-center gap-1.5">
              <StatusPill status={salesPillStatus(ds)} />
              <Button onClick={() => openDetail(ds)} size="sm" variant="ghost" data-testid={`fin-vq-view-${ds.id}`}>
                <Eye className="h-3.5 w-3.5" /> Detail
              </Button>
            </div>
          ) : (
            <div className="inline-flex items-center gap-1.5">
              <Button onClick={() => openDetail(ds)} size="sm" variant="ghost" data-testid={`fin-vq-view-${ds.id}`}>
                <Eye className="h-3.5 w-3.5" /> Detail
              </Button>
              <Button onClick={() => setReject(ds)} size="sm" variant="outline" className="text-red-700 dark:text-red-400 hover:text-red-700" data-testid={`fin-vq-reject-${ds.id}`}>
                <XCircle className="h-3.5 w-3.5" /> Tolak
              </Button>
              <Button onClick={() => validate(ds)} disabled={!!actingId} size="sm" data-testid={`fin-vq-validate-${ds.id}`}>
                <CheckCircle2 className="h-3.5 w-3.5" /> Validasi
              </Button>
            </div>
          )}
        />
        {totalPages > 1 && (
          <div className="px-4 py-3 border-t border-border/50 flex items-center justify-between text-xs text-muted-foreground" data-testid="vq-pagination">
            <span>Total: {meta.total}</span>
            <div className="flex items-center gap-2">
              <Button variant="outline" size="sm" disabled={page <= 1} onClick={() => setPage(p => p - 1)} aria-label="Halaman sebelumnya" data-testid="vq-page-prev">
                <ChevronLeft className="h-4 w-4" />Sebelumnya
              </Button>
              <span className="px-1 tabular-nums">{page}/{totalPages}</span>
              <Button variant="outline" size="sm" disabled={page >= totalPages} onClick={() => setPage(p => p + 1)} aria-label="Halaman berikutnya" data-testid="vq-page-next">
                Berikutnya<ChevronRight className="h-4 w-4" />
              </Button>
            </div>
          </div>
        )}
      </div>

      <Dialog open={!!detail} onOpenChange={(o) => !o && setDetail(null)}>
        <DialogContent data-testid="vq-detail-dialog" className="max-w-3xl max-h-[90vh] overflow-y-auto">
          <DialogHeader>
            <DialogTitle>{detail?.sales_date ? `Penjualan ${detail.outlet_name || "toko"} · ${fmtDate(detail.sales_date)}` : "Memuat rincian penjualan…"}</DialogTitle>
            <DialogDescription>
              {detail?.sales_date ? `Total diterima ${fmtRp(detail.grand_total || 0)} · ${detail.transaction_count || 0} transaksi` : ""}
            </DialogDescription>
          </DialogHeader>
          {detail && <div className="nested-cards"><DailySalesBreakdown ds={detail} loading={detail.loading} /></div>}
          {detail?.daily_close && (
            <div className="flex flex-wrap items-center justify-between gap-2 border-t border-border/60 pt-3 text-sm" data-testid="vq-daily-close">
              <span>
                Hari sudah ditutup{detail.daily_close.closed_by_name ? ` oleh ${detail.daily_close.closed_by_name}` : ""}.
                {!detail.daily_close.deposit_slip_url && (detail.no_sales ? " Tidak ada penjualan, slip setoran tidak diperlukan." : " Slip setoran tidak tercatat.")}
              </span>
              {detail.daily_close.deposit_slip_url && (
                <Button asChild size="sm" variant="outline">
                  <a href={`${process.env.REACT_APP_BACKEND_URL || ""}${detail.daily_close.deposit_slip_url}`} target="_blank" rel="noopener noreferrer" data-testid="vq-daily-close-slip">
                    <FileImage className="h-4 w-4" /> Lihat slip setoran
                  </a>
                </Button>
              )}
            </div>
          )}
          <DialogFooter>
            <Button variant="outline" onClick={() => setDetail(null)} data-testid="vq-detail-close">Tutup</Button>
            {detail?.journal_entry_id && canOpenPath(user, `/finance/journals/${detail.journal_entry_id}`) && (
              <Button variant="outline" asChild>
                <Link to={`/finance/journals/${detail.journal_entry_id}`} data-testid="vq-detail-journal">Lihat jurnal</Link>
              </Button>
            )}
            {detail?.status === "validated" && !detail.loading && can(REOPEN_PERM) && (
              <Button variant="outline" onClick={() => reopen(detail)} disabled={!!actingId} data-testid="vq-detail-reopen">
                <RotateCcw className="h-4 w-4" /> Buka kembali
              </Button>
            )}
            {detail?.status === "submitted" && !detail.loading && (
              <>
                <Button variant="outline" className="text-red-700 dark:text-red-400 hover:text-red-700" onClick={() => setReject(detail)} disabled={!!actingId} data-testid="vq-detail-reject">
                  <XCircle className="h-4 w-4" /> Tolak
                </Button>
                <Button onClick={() => validate(detail)} disabled={!!actingId} data-testid="vq-detail-validate">
                  <CheckCircle2 className="h-4 w-4" /> Validasi
                </Button>
              </>
            )}
          </DialogFooter>
        </DialogContent>
      </Dialog>

      <Dialog open={!!reject} onOpenChange={(o) => !o && setReject(null)}>
        <DialogContent data-testid="vq-reject-dialog" className="max-w-md">
          <DialogHeader>
            <DialogTitle>Tolak daily sales?</DialogTitle>
            <DialogDescription>
              {reject ? `${fmtDate(reject.sales_date)} · ${reject.outlet_name} · ${fmtRp(reject.grand_total || 0)}` : ""}
            </DialogDescription>
          </DialogHeader>
          <div className="space-y-1.5">
            <Label htmlFor="fin-vq-reject-reason">Alasan penolakan <span className="text-red-700 dark:text-red-400">*</span></Label>
            <Textarea id="fin-vq-reject-reason" value={reason} onChange={e => setReason(e.target.value)} placeholder="Mis: total pembayaran tidak balance" className="glass-input min-h-[100px]" data-testid="fin-vq-reject-reason" />
          </div>
          <DialogFooter>
            <Button variant="outline" onClick={() => setReject(null)} data-testid="fin-vq-reject-cancel">Batal</Button>
            <Button onClick={rejectSubmit} variant="destructive" disabled={!reason.trim() || !!actingId} data-testid="fin-vq-reject-confirm">Tolak</Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </div>
  );
}
