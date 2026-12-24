/**
 * LoyaltyAdminRedemptions — Sprint CRM-C
 * Admin view of ALL redemptions: table, filter, search, status update, export
 *
 * Paginasi SERVER (`/admin/loyalty/redemptions?limit&skip`, urut created_at terbaru dulu):
 * - satu sumber pemuatan (efek bereaksi pada halaman/status/pencarian) + nomor urut permintaan, jadi klik cepat
 *   tidak memuat ganda dan respons lama tidak menimpa halaman yang sedang dibuka;
 * - sort kolom hanya aktif bila semua hasil muat di satu halaman (sort per halaman menyesatkan);
 * - Ekspor CSV = semua hasil filter (bukan hanya halaman yang tampil), maks. EXPORT_MAX baris.
 */
import { useEffect, useState, useCallback, useMemo, useRef } from "react";
import { Download, RefreshCw, Loader2, Ticket } from "lucide-react";
import api from "@/lib/api";
import { Card } from "@/components/ui/card";
import { Button, buttonVariants } from "@/components/ui/button";
import DataTable from "@/components/shared/DataTable";
import PageHeader from "@/components/shared/PageHeader";
import StatusPill from "@/components/shared/StatusPill";
import EmptyState from "@/components/shared/EmptyState";
import ListToolbar, { ListSearch } from "@/components/shared/ListToolbar";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select";
import {
  AlertDialog,
  AlertDialogAction,
  AlertDialogCancel,
  AlertDialogContent,
  AlertDialogDescription,
  AlertDialogFooter,
  AlertDialogHeader,
  AlertDialogTitle,
} from "@/components/ui/alert-dialog";
import { toast } from "sonner";
import { todayJakartaISO } from "@/lib/format";
import { downloadCsv } from "@/lib/csv";

export const PAGE_SIZE = 50;
const EXPORT_PAGE = 500;     // batas `limit` backend
export const EXPORT_MAX = 5000;
const ENDPOINT = "/admin/loyalty/redemptions";

/** Label status = kamus StatusPill (pending → Menunggu, claimed → Diklaim, expired → Kedaluwarsa). */
const STATUS_OPTIONS = [
  { value: "all", label: "Semua Status" },
  { value: "pending", label: "Menunggu" },
  { value: "claimed", label: "Diklaim" },
  { value: "expired", label: "Kedaluwarsa" },
];

/** Respons backend `{items, total, limit, skip}` (tanpa envelope); bentuk lain → kosong. */
function normalize(body) {
  const items = Array.isArray(body?.items) ? body.items : [];
  return { items, total: Number(body?.total) || 0 };
}

function fmtDate(dateStr) {
  if (!dateStr) return "-";
  try {
    const d = new Date(dateStr);
    return d.toLocaleDateString("id-ID", { day: "2-digit", month: "short", year: "numeric", timeZone: "Asia/Jakarta" });
  } catch {
    return dateStr;
  }
}

export default function LoyaltyAdminRedemptions({ embedded = false }) {
  const [data, setData] = useState({ items: [], total: 0 });
  const [loading, setLoading] = useState(true);
  const [page, setPage] = useState(0);
  const [statusFilter, setStatusFilter] = useState("all");
  const [search, setSearch] = useState("");
  const [debouncedSearch, setDebouncedSearch] = useState("");
  const [confirmAction, setConfirmAction] = useState(null); // { redemption, newStatus }
  const [statusUpdating, setStatusUpdating] = useState(false);
  const [exporting, setExporting] = useState(false);
  const reqSeq = useRef(0);

  const filterParams = useMemo(() => {
    const p = {};
    if (statusFilter && statusFilter !== "all") p.status = statusFilter;
    if (debouncedSearch.trim()) p.search = debouncedSearch.trim();
    return p;
  }, [statusFilter, debouncedSearch]);

  const load = useCallback(async () => {
    const seq = ++reqSeq.current;
    setLoading(true);
    try {
      const res = await api.get(ENDPOINT, { params: { ...filterParams, limit: PAGE_SIZE, skip: page * PAGE_SIZE } });
      if (seq === reqSeq.current) setData(normalize(res.data));
    } catch {
      if (seq === reqSeq.current) toast.error("Gagal memuat redemptions");
    } finally {
      if (seq === reqSeq.current) setLoading(false);
    }
  }, [page, filterParams]);

  useEffect(() => {
    load();
  }, [load]);

  // Debounce pencarian: hanya bila teks benar-benar berubah (dulu juga jalan saat mount → halaman direset ke 1).
  useEffect(() => {
    if (search === debouncedSearch) return undefined;
    const t = setTimeout(() => {
      setDebouncedSearch(search);
      setPage(0);
    }, 400);
    return () => clearTimeout(t);
  }, [search, debouncedSearch]);

  const totalPages = Math.max(1, Math.ceil((data.total || 0) / PAGE_SIZE));
  // Data menyusut (status diubah/difilter) → jangan tertinggal di halaman kosong setelah halaman terakhir.
  useEffect(() => {
    if (!loading && page > 0 && page >= totalPages) setPage(totalPages - 1);
  }, [loading, page, totalPages]);

  function handleStatusChange(val) {
    setStatusFilter(val);
    setPage(0);
  }

  async function doStatusUpdate() {
    if (!confirmAction) return;
    setStatusUpdating(true);
    try {
      await api.patch(`${ENDPOINT}/${confirmAction.redemption.id}/status`, {
        status: confirmAction.newStatus,
      });
      const label = STATUS_OPTIONS.find((o) => o.value === confirmAction.newStatus)?.label || confirmAction.newStatus;
      toast.success(`Status diubah menjadi ${label}`);
      setConfirmAction(null);
      load();
    } catch (e) {
      toast.error((e?.response?.data?.errors?.[0]?.message || e?.response?.data?.detail) || "Gagal mengubah status");
    } finally {
      setStatusUpdating(false);
    }
  }

  async function exportCSV() {
    if (!data.total) { toast.error("Tidak ada data untuk diekspor"); return; }
    setExporting(true);
    try {
      const items = [];
      const target = Math.min(data.total, EXPORT_MAX);
      for (let skip = 0; skip < target; skip += EXPORT_PAGE) {
        const res = await api.get(ENDPOINT, { params: { ...filterParams, limit: Math.min(EXPORT_PAGE, target - skip), skip } });
        const batch = normalize(res.data).items;
        items.push(...batch);
        if (batch.length < Math.min(EXPORT_PAGE, target - skip)) break;
      }
      if (!items.length) { toast.error("Tidak ada data untuk diekspor"); return; }
      const headers = ["ID", "Customer", "Email", "Reward", "Isi", "Poin Dipakai", "Voucher Code", "Status", "Tanggal", "Kedaluwarsa"];
      const rows = items.map((r) => [
        r.id,
        r.customer_name || "-",
        r.customer_email || "-",
        r.reward_name,
        r.benefit_label || "-",
        r.points_used,
        r.voucher_code || "-",
        r.status,
        fmtDate(r.created_at),
        fmtDate(r.expires_at),
      ]);
      downloadCsv(`redemptions_${todayJakartaISO()}.csv`, headers, rows);
      toast.success(data.total > EXPORT_MAX
        ? `Diekspor ${items.length} baris (maks. ${EXPORT_MAX.toLocaleString("id-ID")} dari ${data.total.toLocaleString("id-ID")})`
        : `Diekspor ${items.length} baris`);
    } catch {
      toast.error("Gagal mengekspor redemptions");
    } finally {
      setExporting(false);
    }
  }

  const allOnOnePage = (data.total || 0) <= PAGE_SIZE;
  const hasFilter = statusFilter !== "all" || !!debouncedSearch.trim();

  const subtitle = (
    <>Semua redemption reward oleh customer. Total: <strong>{(data.total || 0).toLocaleString("id-ID")}</strong></>
  );
  const headerActions = (
    <>
      <Button variant="outline" onClick={() => load()} data-testid="redemptions-refresh">
        <RefreshCw className="h-3.5 w-3.5" /> Muat ulang
      </Button>
      <Button variant="outline" onClick={exportCSV} disabled={!data.total || exporting} data-testid="export-csv">
        {exporting ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : <Download className="h-3.5 w-3.5" />} Ekspor CSV
      </Button>
    </>
  );

  return (
    <div className="space-y-3" data-testid="admin-loyalty-redemptions">
      {/* Header */}
      <PageHeader icon={Ticket} title="Redemptions" subtitle={subtitle} actions={headerActions} />

      {/* Table — filter di dalam kartu tabel (DESIGN_SYSTEM §10.3) */}
      <Card className="overflow-hidden">
        <ListToolbar
          testId="redemptions-toolbar"
          search={(
            <ListSearch
              value={search}
              onChange={setSearch}
              placeholder="Cari customer, voucher, reward…"
              ariaLabel="Cari redemption"
              testId="redemptions-search"
            />
          )}
        >
          <Select value={statusFilter} onValueChange={handleStatusChange}>
            <SelectTrigger className="w-[160px]" aria-label="Filter status" data-testid="status-filter">
              <SelectValue placeholder="Status" />
            </SelectTrigger>
            <SelectContent>
              {STATUS_OPTIONS.map((o) => <SelectItem key={o.value} value={o.value}>{o.label}</SelectItem>)}
            </SelectContent>
          </Select>
        </ListToolbar>

        <DataTable
          columns={[
            { key: "customer_name", label: "Customer", primary: true, sortable: allOnOnePage, render: (item) => (
              <div>
                <div className="font-medium">{item.customer_name || "-"}</div>
                <div className="text-xs text-muted-foreground">{item.customer_email || "-"}</div>
              </div>
            ) },
            { key: "reward_name", label: "Reward", sortable: allOnOnePage, render: (item) => (
              <div className="max-w-[200px]">
                <div className="font-medium line-clamp-1">{item.reward_name}</div>
                {item.benefit_label && <div className="text-xs text-muted-foreground">{item.benefit_label}</div>}
              </div>
            ) },
            { key: "points_used", label: "Poin", numeric: true, sortable: allOnOnePage, render: (item) => (item.points_used || 0).toLocaleString("id-ID") },
            { key: "voucher_code", label: "Voucher Code", render: (item) => (
              item.voucher_code ? (
                <span className="bg-muted px-1.5 py-0.5 rounded text-xs font-medium tabular-nums">{item.voucher_code}</span>
              ) : (
                <span className="text-muted-foreground text-xs">-</span>
              )
            ) },
            { key: "status", label: "Status", align: "center", sortable: allOnOnePage, render: (item) => <StatusPill status={item.status} /> },
            { key: "created_at", label: "Tanggal", sortable: allOnOnePage, render: (item) => <span className="text-xs text-muted-foreground">{fmtDate(item.created_at)}</span> },
            { key: "expires_at", label: "Kedaluwarsa", hideOnMobile: true, render: (item) => <span className="text-xs text-muted-foreground">{fmtDate(item.expires_at)}</span> },
          ]}
          rows={data.items}
          loading={loading}
          empty={(
            <EmptyState
              icon={Ticket}
              title={hasFilter ? "Tidak ada redemption yang cocok" : "Belum ada redemption"}
              description={hasFilter ? "Ubah kata kunci atau filter status." : "Penukaran reward oleh customer akan tampil di sini."}
              testId="redemptions-empty"
            />
          )}
          rowAction={(item) => (
            item.status === "pending" ? (
              <div className="flex items-center justify-end gap-1 whitespace-nowrap">
                <Button
                  size="sm"
                  variant="outline"
                  className="text-emerald-700 dark:text-emerald-400 border-emerald-300 dark:border-emerald-500/30 hover:bg-emerald-50 dark:hover:bg-emerald-500/10"
                  onClick={() => setConfirmAction({ redemption: item, newStatus: "claimed" })}
                  data-testid={`claim-btn-${item.id}`}
                >
                  Klaim
                </Button>
                <Button
                  size="sm"
                  variant="outline"
                  className="text-red-700 dark:text-red-400 border-red-300 dark:border-red-500/30 hover:bg-red-50 dark:hover:bg-red-500/10"
                  onClick={() => setConfirmAction({ redemption: item, newStatus: "expired" })}
                  data-testid={`expire-btn-${item.id}`}
                >
                  Kedaluwarsa
                </Button>
              </div>
            ) : (
              <span className="text-xs text-muted-foreground">Final</span>
            )
          )}
          rowTestIdPrefix="redemption-row"
        />

        {/* Pagination (server) */}
        {totalPages > 1 && (
          <div className="px-4 py-2.5 border-t border-border/50 flex items-center justify-between text-xs text-muted-foreground" data-testid="redemptions-pagination">
            <span>Total: {(data.total || 0).toLocaleString("id-ID")}</span>
            <div className="flex items-center gap-2">
              <Button
                size="sm"
                variant="outline"
                onClick={() => setPage((p) => Math.max(0, p - 1))}
                disabled={page === 0 || loading}
                data-testid="redemptions-prev"
              >
                Sebelumnya
              </Button>
              <span className="px-1 tabular-nums" data-testid="redemptions-page">{page + 1}/{totalPages}</span>
              <Button
                size="sm"
                variant="outline"
                onClick={() => setPage((p) => Math.min(totalPages - 1, p + 1))}
                disabled={page >= totalPages - 1 || loading}
                data-testid="redemptions-next"
              >
                Berikutnya
              </Button>
            </div>
          </div>
        )}
      </Card>

      {/* Confirm Status Change */}
      <AlertDialog open={!!confirmAction} onOpenChange={(o) => !o && setConfirmAction(null)}>
        <AlertDialogContent data-testid="confirm-status-dialog">
          <AlertDialogHeader>
            <AlertDialogTitle>
              {confirmAction?.newStatus === "claimed" ? "Konfirmasi Klaim" : "Tandai Kedaluwarsa"}
            </AlertDialogTitle>
            <AlertDialogDescription>
              {confirmAction?.newStatus === "claimed"
                ? `Tandai redemption "${confirmAction?.redemption?.reward_name}" oleh ${confirmAction?.redemption?.customer_name || "customer"} sebagai sudah diklaim? Tindakan ini tidak bisa diubah.`
                : `Tandai redemption ini sebagai kedaluwarsa?`}
            </AlertDialogDescription>
          </AlertDialogHeader>
          <AlertDialogFooter>
            <AlertDialogCancel disabled={statusUpdating}>Batal</AlertDialogCancel>
            <AlertDialogAction
              onClick={doStatusUpdate}
              disabled={statusUpdating}
              className={buttonVariants({ variant: confirmAction?.newStatus === "claimed" ? "success" : "destructive" })}
              data-testid="confirm-status-action"
            >
              {statusUpdating ? <><Loader2 className="h-4 w-4 animate-spin" />Memproses…</> : "Ya, Lanjutkan"}
            </AlertDialogAction>
          </AlertDialogFooter>
        </AlertDialogContent>
      </AlertDialog>
    </div>
  );
}
