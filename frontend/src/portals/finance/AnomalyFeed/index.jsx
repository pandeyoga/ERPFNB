/** Phase 7D — Anomaly Feed (Finance).
 * Lists anomaly_events with filter + triage actions + detail drawer.
 */
import { useEffect, useRef, useState, useCallback } from "react";
import { useSearchParams } from "react-router-dom";
import { useDebounce } from "@/hooks/useDebounce"; // Phase 5C.5
import {
  AlertTriangle, CheckCircle2, Play,
  RefreshCw, Filter, ChevronRight, Search, Shield, ArrowUpDown, Calendar,
  Info, ShieldAlert, Inbox, Download, BarChart3, SlidersHorizontal, ListChecks,
} from "lucide-react";
import { toast } from "sonner";

import api, { unwrap } from "@/lib/api";
import { fmtRp, fmtRelative, monthDateRange, todayJakartaISO } from "@/lib/format";
import { Button } from "@/components/ui/button";
import SimpleSelect from "@/components/shared/SimpleSelect";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import useExcelExport from "@/hooks/useExcelExport";
import {
  Dialog, DialogContent, DialogHeader, DialogTitle, DialogFooter,
} from "@/components/ui/dialog";
import LoadingState from "@/components/shared/LoadingState";
import EmptyState from "@/components/shared/EmptyState";
import PageHeader from "@/components/shared/PageHeader";
import CompactStatCard from "@/components/shared/CompactStatCard";
import StatusPill, { statusLabel } from "@/components/shared/StatusPill";
import AnomalyAnalyticsDashboard from "@/components/shared/AnomalyAnalyticsDashboard"; // Phase 5C.6
import AnomalyDetailSheet, { SEVERITY_LABELS, sevBucket, severityStyle } from "@/components/shared/AnomalyDetailSheet";
import { ThresholdSettingsDialog } from "./ThresholdSettingsDialog";
import { cn } from "@/lib/utils";
import useOutletScope from "@/hooks/useOutletScope";
import { MoreFilters } from "@/components/shared/ListToolbar";

const LABEL = "text-xs font-medium text-muted-foreground";

/** Status triage anomali — label & warna dari kamus global StatusPill. */
const TRIAGE_STATUSES = ["open", "acknowledged", "investigating", "resolved", "false_positive"];

export default function AnomalyFeed({ embedded = false }) {
  const [searchParams, setSearchParams] = useSearchParams();
  const [types, setTypes] = useState([]);
  const [items, setItems] = useState([]);
  const [meta, setMeta] = useState({});
  const [loading, setLoading] = useState(true);
  const [scanning, setScanning] = useState(false);
  const [selected, setSelected] = useState(null);
  const [users, setUsers] = useState([]); // Phase 5C.3: for assignment
  const [showAnalytics, setShowAnalytics] = useState(false); // Phase 5C.6
  const { downloading, exportXlsx } = useExcelExport();
  // Bug fix 2026-05-26: useOutletScope was imported but never invoked.
  const { scopedOutlets, allLabel } = useOutletScope();

  // Filters
  const [fType, setFType] = useState("");
  const [fSeverity, setFSeverity] = useState("");
  const [fStatus, setFStatus] = useState("unresolved"); // Terbuka + Ditinjau + Diselidiki = angka di Beranda
  const [fOutlet, setFOutlet] = useState("");
  const [fQuery, setFQuery] = useState("");
  const [fPeriod, setFPeriod] = useState(""); // Phase 5C.1: Period filter
  
  // Pagination & Sorting (Phase 5C.1)
  const [page, setPage] = useState(1);
  const [perPage] = useState(50);
  const [sortBy, setSortBy] = useState("severity");
  const [showScanDialog, setShowScanDialog] = useState(false);
  const [lastScan, setLastScan] = useState(null);
  const [scanResult, setScanResult] = useState(null);
  const [showThresholdSettings, setShowThresholdSettings] = useState(false);
  
  // Phase 5C.5: Debounced search query
  const debouncedQuery = useDebounce(fQuery, 300);

  const request = useRef(0); // jawaban untuk filter/pencarian lama diabaikan

  const load = useCallback(async () => {
    const id = ++request.current;
    setLoading(true);
    try {
      const params = {
        type: fType || undefined,
        severity: fSeverity || undefined,
        status: fStatus || undefined,
        outlet_id: fOutlet || undefined,
        q: debouncedQuery.trim() || undefined,
        sort: sortBy,
        page,
        per_page: perPage,
        ...monthDateRange(fPeriod),   // Phase 5C.1: Period filter (date_from/date_to)
      };
      const res = await api.get("/anomalies", { params });
      if (id !== request.current) return;
      const data = unwrap(res) || [];
      if (!data.length && page > 1) { setPage(page - 1); return; }   // halaman terakhir habis ditindaklanjuti
      setItems(data);
      setMeta(res.data?.meta || {});
    } catch (e) {
      if (id === request.current) toast.error("Gagal memuat anomali: " + (e?.response?.data?.errors?.[0]?.message || e.message));
    } finally {
      if (id === request.current) setLoading(false);
    }
  }, [fType, fSeverity, fStatus, fOutlet, fPeriod, debouncedQuery, sortBy, page, perPage]);

  useEffect(() => {
    api.get("/anomalies/types").then((r) => setTypes(unwrap(r) || [])).catch(() => {});
    // Load last scan info
    api.get("/anomalies/last-scan").then((r) => setLastScan(unwrap(r))).catch(() => {});
    // Phase 5C.3: Load users for assignment dropdown
    // UI-04: scoped assignee list (finance staff cannot read /admin/users)
    api.get("/anomalies/assignees").then((r) => setUsers(unwrap(r) || [])).catch(() => {});
  }, []);

  useEffect(() => {
    load();
  }, [load]);

  // Open detail when ?id= provided
  useEffect(() => {
    const id = searchParams.get("id");
    if (!id) {
      setSelected(null);
      return;
    }
    const found = items.find((i) => i.id === id);
    if (found) setSelected(found);
    else {
      api.get(`/anomalies/${id}`).then((r) => setSelected(unwrap(r))).catch(() => setSelected(null));
    }
  }, [searchParams, items]);

  async function runScan(opts = {}) {
    setScanning(true);
    setScanResult(null);
    try {
      const payload = {
        days: opts.days || 14,
        as_of_date: opts.as_of_date || undefined,
        period: opts.period || undefined,
      };
      const res = await api.post("/anomalies/scan", payload);
      const data = unwrap(res);
      setScanResult(data);
      toast.success(`Scan selesai — ${data.counts.total} anomali ditemukan/diperbarui`);
      setLastScan({ last_scan_at: new Date().toISOString(), counts: data.counts });
      await load();
    } catch (e) {
      toast.error("Scan gagal: " + (e?.response?.data?.errors?.[0]?.message || e.message));
    } finally {
      setScanning(false);
    }
  }

  async function triage(id, status, note, assignedTo = null) {
    try {
      const payload = { status, note: note || null };
      if (assignedTo) payload.assigned_to = assignedTo; // Phase 5C.3
      await api.post(`/anomalies/${id}/triage`, payload);
      toast.success(`Status diperbarui: ${statusLabel(status)}`);
      setSelected(null);
      setSearchParams((p) => {
        const n = new URLSearchParams(p);
        n.delete("id");
        return n;
      });
      await load();
    } catch (e) {
      toast.error("Gagal memperbarui status: " + (e?.response?.data?.errors?.[0]?.message || e.message));
    }
  }

  // Angka kartu dari server: seluruh temuan sesuai filter, bukan hanya baris di halaman ini (M-066)
  const counts = {
    total: meta.total || 0, severe: meta.severity_counts?.severe || 0, mild: meta.severity_counts?.mild || 0,
    open: meta.unresolved || 0,
  };

  const headerActions = (
    <>
      <Button
        variant={showAnalytics ? "secondary" : "outline"}
        onClick={() => setShowAnalytics(!showAnalytics)}
        aria-pressed={showAnalytics}
        data-testid="anomaly-analytics-toggle"
      >
        <BarChart3 /> Analitik
      </Button>
      <Button
        variant="outline"
        onClick={() => exportXlsx("/anomalies/export/xlsx", "anomaly_feed.xlsx", {
          type: fType || undefined,
          severity: fSeverity || undefined,
          status: fStatus || undefined,
          outlet_id: fOutlet || undefined,
          q: debouncedQuery.trim() || undefined,
          ...monthDateRange(fPeriod),
        })}
        disabled={downloading}
        data-testid="anomaly-export-xlsx-btn"
      >
        <Download /> {downloading ? "Mengunduh…" : "Ekspor Excel"}
      </Button>
      <Button variant="outline" size="icon" onClick={load} disabled={loading}
        aria-label="Muat ulang" title="Muat ulang" data-testid="anomaly-reload-btn">
        <RefreshCw className={cn(loading && "animate-spin")} />
      </Button>
      <Button variant="outline" size="icon"
        onClick={() => setShowThresholdSettings(true)}
        aria-label="Pengaturan threshold anomali"
        title="Pengaturan threshold anomali"
        data-testid="anomaly-threshold-settings-btn">
        <SlidersHorizontal />
      </Button>
      <Button onClick={() => setShowScanDialog(true)} disabled={scanning} data-testid="anomaly-scan-btn">
        <Play className={cn(scanning && "animate-pulse")} />
        {scanning ? "Memindai…" : "Jalankan Scan"}
      </Button>
    </>
  );

  return (
    <div data-testid="anomaly-feed-page">
      {!embedded && (
        <PageHeader
          icon={ShieldAlert}
          title="Anomaly Feed"
          subtitle="Deteksi deviasi sales, harga vendor, lead time, dan lonjakan kas/AP"
          actions={headerActions}
        />
      )}

      <div className="space-y-3 lg:space-y-4">
      {embedded && (
        <div className="flex flex-wrap items-center justify-end gap-2">{headerActions}</div>
      )}

      {/* Summary tiles */}
      <div className="grid grid-cols-2 sm:grid-cols-4 gap-3">
        <CompactStatCard size="sm" label="Total sesuai filter" value={counts.total} icon={ListChecks} color="aurora-1" testId="sum-total" />
        <CompactStatCard size="sm" label="Severe" value={counts.severe} icon={AlertTriangle} color="aurora-6" tone={counts.severe ? "danger" : "default"} testId="sum-severe" />
        <CompactStatCard size="sm" label="Mild" value={counts.mild} icon={Info} color="aurora-5" tone={counts.mild ? "warning" : "default"} testId="sum-mild" />
        <CompactStatCard size="sm" label="Belum selesai" value={counts.open} icon={Inbox} color="aurora-3" tone="info" testId="sum-open" />
      </div>
      {/* Last scan indicator */}
      {lastScan && (
        <div className="flex flex-wrap items-center gap-2 text-xs text-muted-foreground" data-testid="anomaly-last-scan-info">
          <CheckCircle2 className="h-3.5 w-3.5 text-emerald-700 dark:text-emerald-400" />
          Scan terakhir: <strong>{fmtRelative(lastScan.last_scan_at)}</strong>
          {lastScan.counts && (
            <span className="ml-1 text-muted-foreground">
              · Sales: {lastScan.counts.sales_deviation || 0}
              · Vendor: {lastScan.counts.vendor || 0}
              · AP: {lastScan.counts.ap_cash_spike || 0}
            </span>
          )}
        </div>
      )}

      {/* Phase 5C.6: Analytics Dashboard (collapsible) */}
      {showAnalytics && (
        <div className="glass-card p-4" data-testid="anomaly-analytics-panel">
          <AnomalyAnalyticsDashboard days={30} />
        </div>
      )}

      {/* Filter bar (Phase 5C.1 enhanced) */}
      <div className="glass-card p-3">
        <div className="flex items-center justify-between mb-2 gap-2">
          <h3 className="flex items-center gap-2 text-sm font-semibold">
            <Filter className="h-3.5 w-3.5 text-muted-foreground" /> Filter &amp; urutan
          </h3>
          <div className="flex items-center gap-1.5">
            <ArrowUpDown className="h-3.5 w-3.5 text-muted-foreground" aria-hidden />
            <SimpleSelect value={sortBy} onValueChange={(v) => { setSortBy(v); setPage(1); }} ariaLabel="Urutkan"
              className="glass-input rounded-lg px-2.5 h-8 text-xs w-40" testId="anomaly-sort"
              options={[
                { value: "severity", label: "Severity tertinggi" },
                { value: "newest", label: "Terbaru" },
                { value: "oldest", label: "Terlama" },
                { value: "amount", label: "Nilai terbesar" },
              ]} />
          </div>
        </div>
        {/* Maks. 4 filter terlihat; Tipe & Severity di "Filter lain" (DESIGN_SYSTEM §10.9) */}
        {/* kolom berbagi lebar (flex-1) agar "Filter lain" tetap di baris yang sama, tidak yatim di baris kedua */}
        <div className="flex flex-wrap items-end gap-3" data-testid="anomaly-filter-row">
          <div className="w-full sm:w-auto sm:flex-[1.4] sm:min-w-[12rem]">
            <Label htmlFor="anomaly-filter-query" className={LABEL}>Cari</Label>
            <div className="relative mt-1">
              <Search className="absolute left-2.5 top-2.5 h-4 w-4 text-muted-foreground" />
              <Input id="anomaly-filter-query" value={fQuery} onChange={(e) => { setFQuery(e.target.value); setPage(1); }}
                placeholder="Cari judul / pesan"
                className="pl-8 h-9 text-sm" data-testid="anomaly-filter-query" />
            </div>
          </div>
          <div className="flex-1 min-w-[10rem]">
            <Label htmlFor="anomaly-filter-period" className={LABEL}>Periode</Label>
            <div className="relative mt-1">
              <Calendar className="absolute left-2.5 top-2.5 h-4 w-4 text-muted-foreground pointer-events-none" />
              <Input
                id="anomaly-filter-period"
                type="month"
                value={fPeriod}
                onChange={(e) => {
                  setFPeriod(e.target.value);
                  setPage(1); // Reset to page 1
                }}
                placeholder="YYYY-MM"
                className="pl-8 h-9 text-sm"
                data-testid="anomaly-filter-period"
              />
            </div>
          </div>
          <div className="flex-1 min-w-[10rem]">
            <Label className={LABEL}>Status</Label>
            <SimpleSelect value={fStatus} onValueChange={(v) => { setFStatus(v); setPage(1); }} ariaLabel="Status"
              className="glass-input rounded-lg w-full px-3 h-9 text-sm mt-1" testId="anomaly-filter-status" placeholder="Semua Status"
              options={[
                { value: "", label: "Semua Status" },
                { value: "unresolved", label: "Belum selesai" },
                ...TRIAGE_STATUSES.map((value) => ({ value, label: statusLabel(value) })),
              ]} />
          </div>
          {scopedOutlets.length > 1 && (
          <div className="flex-1 min-w-[10rem]">
            <Label className={LABEL}>Toko</Label>
            <SimpleSelect value={fOutlet} onValueChange={(v) => { setFOutlet(v); setPage(1); }} ariaLabel="Toko"
              className="glass-input rounded-lg w-full px-3 h-9 text-sm mt-1" testId="anomaly-filter-outlet" placeholder={allLabel}
              options={[{ value: "", label: allLabel }, ...scopedOutlets.map(o => ({ value: o.id, label: o.name }))]} />
          </div>
          )}
          <MoreFilters testId="anomaly-more-filters" count={(fType ? 1 : 0) + (fSeverity ? 1 : 0)}>
          <div>
            <Label className={LABEL}>Tipe</Label>
            <SimpleSelect value={fType} onValueChange={(v) => { setFType(v); setPage(1); }} ariaLabel="Tipe"
              className="glass-input rounded-lg w-full px-3 h-9 text-sm mt-1" testId="anomaly-filter-type" placeholder="Semua Tipe"
              options={[{ value: "", label: "Semua Tipe" }, ...types.map((t) => ({ value: t.value, label: t.label }))]} />
          </div>
          <div>
            <Label className={LABEL}>Severity</Label>
            <SimpleSelect value={fSeverity} onValueChange={(v) => { setFSeverity(v); setPage(1); }} ariaLabel="Severity"
              className="glass-input rounded-lg w-full px-3 h-9 text-sm mt-1" testId="anomaly-filter-severity" placeholder="Semua"
              options={[
                { value: "", label: "Semua" },
                { value: "severe", label: "Severe" },
                { value: "mild", label: "Mild" },
              ]} />
          </div>
          </MoreFilters>
        </div>
      </div>

      {/* List: urutan, pencarian, dan halaman dikerjakan server */}
      <div className="glass-card p-2 sm:p-3">
        {loading ? (
          <LoadingState rows={5} />
        ) : items.length === 0 ? (
          <EmptyState
            icon={Shield}
            title="Tidak ada anomali ditemukan"
            description="Coba ubah filter atau jalankan scan untuk memperbarui data."
          />
        ) : (
          <>
            <ul className="divide-y divide-border/40">
              {items.map((ev) => (
                <AnomalyRow
                  key={ev.id}
                  ev={ev}
                  onOpen={() => {
                    setSelected(ev);
                    setSearchParams((p) => {
                      const n = new URLSearchParams(p);
                      n.set("id", ev.id);
                      return n;
                    });
                  }}
                />
              ))}
            </ul>
            
            {/* Pagination controls (Phase 5C.1) */}
            {meta.total_pages > 1 && (
              <div className="flex flex-wrap items-center justify-between gap-2 mt-3 pt-3 border-t border-border/40 text-sm">
                <div className="text-muted-foreground" data-testid="anomaly-page-info">
                  Halaman {meta.page || page} dari {meta.total_pages} · {meta.total} temuan
                </div>
                <div className="flex items-center gap-2">
                  <Button
                    variant="outline"
                    size="sm"
                    onClick={() => setPage(p => Math.max(1, p - 1))}
                    disabled={page <= 1}
                    data-testid="anomaly-prev-page"
                  >
                    Sebelumnya
                  </Button>
                  <Button
                    variant="outline"
                    size="sm"
                    onClick={() => setPage(p => p + 1)}
                    disabled={page >= (meta.total_pages || 1)}
                    data-testid="anomaly-next-page"
                  >
                    Berikutnya
                  </Button>
                </div>
              </div>
            )}
          </>
        )}
      </div>

      {/* Detail Sheet */}
      <AnomalyDetailSheet
        event={selected}
        onClose={() => {
          setSelected(null);
          setSearchParams((p) => {
            const n = new URLSearchParams(p);
            n.delete("id");
            return n;
          });
        }}
        onTriage={triage}
        types={types}
        users={users} // Phase 5C.3
      />

      {/* Scan Dialog */}
      {showScanDialog && (
        <ScanDialog
          scanning={scanning}
          scanResult={scanResult}
          onClose={() => { setShowScanDialog(false); setScanResult(null); }}
          onRunScan={(opts) => runScan(opts)}
        />
      )}

      {/* Threshold Settings Dialog */}
      {showThresholdSettings && (
        <ThresholdSettingsDialog onClose={() => setShowThresholdSettings(false)} />
      )}
      </div>
    </div>
  );
}

// ── Scan Dialog ───────────────────────────────────────────────────────────────
function ScanDialog({ scanning, scanResult, onClose, onRunScan }) {
  const today = todayJakartaISO();
  const curMonth = today.slice(0, 7);
  const [days, setDays] = useState(14);
  const [asOfDate, setAsOfDate] = useState(today);
  const [period, setPeriod] = useState(curMonth);
  const hasResult = scanResult && !scanning;

  return (
    <Dialog open onOpenChange={onClose}>
      <DialogContent className="max-w-lg" data-testid="scan-dialog">
        <DialogHeader>
          <DialogTitle className="flex items-center gap-2">
            <Play className="h-4 w-4" /> Konfigurasi Scan Anomali
          </DialogTitle>
        </DialogHeader>

        {!hasResult ? (
          <div className="space-y-4 py-2">
            <p className="text-sm text-muted-foreground">
              Scan akan mendeteksi deviasi penjualan, lonjakan harga vendor, lead-time lambat, dan spike kas/AP.
            </p>
            <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
              <div className="space-y-1.5">
                <Label className="text-xs md:text-sm font-medium">Window hari</Label>
                <SimpleSelect
                  ariaLabel="Window hari"
                  value={String(days)}
                  onValueChange={v => setDays(Number(v))}
                  options={[
                    { value: "7", label: "7 hari" },
                    { value: "14", label: "14 hari" },
                    { value: "30", label: "30 hari" },
                    { value: "90", label: "90 hari" },
                  ]}
                  className="glass-input rounded-lg w-full px-3 h-9 text-sm"
                  testId="scan-days-select"
                />
              </div>
              <div className="space-y-1.5">
                <Label htmlFor="scan-asof-date" className="text-xs md:text-sm font-medium">Tanggal referensi</Label>
                <Input id="scan-asof-date" type="date" value={asOfDate}
                  onChange={e => setAsOfDate(e.target.value)}
                  className="glass-input h-9 text-sm" data-testid="scan-asof-date" />
              </div>
            </div>
            <div className="space-y-1.5">
              <Label htmlFor="scan-period" className="text-xs md:text-sm font-medium">Periode AP/Kas (bulan)</Label>
              <Input id="scan-period" type="month" value={period}
                onChange={e => setPeriod(e.target.value)}
                className="glass-input h-9 text-sm" data-testid="scan-period" />
              <p className="text-xs text-muted-foreground">Digunakan untuk deteksi spike kas/AP bulan tertentu</p>
            </div>
          </div>
        ) : (
          <div className="space-y-3 py-2" data-testid="scan-result-panel">
            <div className="flex items-center gap-2 text-emerald-700 dark:text-emerald-400 font-semibold">
              <CheckCircle2 className="h-4 w-4" /> Scan selesai
            </div>
            <div className="grid grid-cols-3 gap-3">
              <CompactStatCard size="sm" label="Deviasi sales" value={scanResult.counts?.sales_deviation || 0} testId="scan-result-sales" />
              <CompactStatCard size="sm" label="Vendor" value={scanResult.counts?.vendor || 0} testId="scan-result-vendor" />
              <CompactStatCard size="sm" label="AP / Kas" value={scanResult.counts?.ap_cash_spike || 0} testId="scan-result-ap" />
            </div>
            <div className="bg-muted/40 rounded-lg p-3 text-sm">
              <strong>Total: {scanResult.counts?.total || 0}</strong> anomali ditemukan/diperbarui
              <div className="text-xs text-muted-foreground mt-1">
                Per tanggal {asOfDate} · Periode AP: {period}
              </div>
            </div>
          </div>
        )}

        <DialogFooter className="gap-2">
          <Button variant="outline" onClick={onClose} data-testid="scan-dialog-close">{hasResult ? "Tutup" : "Batal"}</Button>
          {!hasResult && (
            <Button onClick={() => onRunScan({ days, as_of_date: asOfDate, period })}
              disabled={scanning} data-testid="scan-dialog-run">
              <Play className={cn(scanning && "animate-pulse")} />
              {scanning ? "Memindai…" : "Jalankan Scan"}
            </Button>
          )}
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}

function AnomalyRow({ ev, onOpen }) {
  const sev = ev.severity || "none";
  const bucket = sevBucket(sev);
  const dev = typeof ev.deviation_pct === "number" ? ev.deviation_pct : null;
  const amount = ev.observed_value || 0;
  
  return (
    <li
      className="p-3 hover:bg-foreground/5 rounded-lg cursor-pointer transition-colors group focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
      onClick={onOpen}
      onKeyDown={(e) => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); onOpen(); } }}
      role="button"
      tabIndex={0}
      aria-label={`Lihat detail: ${ev.title}`}
      data-testid={`anomaly-row-${ev.id}`}
    >
      {/* Phase 5C.1: Improved visual hierarchy */}
      <div className="flex items-start gap-3">
        {/* Severity indicator dot */}
        <div className="mt-1 shrink-0">
          <div className={cn(
            "h-9 w-9 rounded-[calc(var(--radius)-2px)] flex items-center justify-center",
            bucket === "severe" ? "bg-red-500/15 text-red-800 dark:text-red-300" :
            bucket === "mild" ? "bg-amber-500/15 text-amber-800 dark:text-amber-300" :
            "bg-emerald-500/15 text-emerald-800 dark:text-emerald-300",
          )}>
            <AlertTriangle className="h-4 w-4" />
          </div>
        </div>
        
        {/* Content */}
        <div className="flex-1 min-w-0">
          {/* Badges row */}
          <div className="flex items-center gap-2 mb-1.5 flex-wrap">
            <span className={cn("text-[11px] uppercase font-bold px-2 py-0.5 rounded", severityStyle(sev))}>
              {SEVERITY_LABELS[sev] || sev}
            </span>
            <StatusPill status={ev.status} />
            <span className="text-xs px-2 py-0.5 rounded bg-foreground/5 text-muted-foreground">
              {ev.type_label || ev.type}
            </span>
            {ev.outlet_name && (
              <span className="text-xs px-2 py-0.5 rounded bg-sky-500/10 text-sky-800 dark:text-sky-300">
                {ev.outlet_name}
              </span>
            )}
          </div>
          
          {/* Title */}
          <div className="font-semibold text-sm md:text-base group-hover:text-primary transition-colors">
            {ev.title}
          </div>
          
          {/* Message preview */}
          <div className="text-xs text-muted-foreground mt-1 line-clamp-2">
            {ev.message}
          </div>
          
          {/* Metadata row */}
          <div className="flex items-center gap-3 mt-2 text-xs text-muted-foreground">
            <span>{fmtRelative(ev.created_at)}</span>
            {ev.period && <span>· Periode: {ev.period}</span>}
          </div>
        </div>
        
        {/* Right side: deviation & amount */}
        <div className="flex flex-col items-end gap-1 shrink-0">
          {dev !== null && (
            <div className={cn(
              "text-sm font-semibold tabular-nums px-2 py-0.5 rounded",
              dev >= 0 ? "bg-red-500/10 text-red-800 dark:text-red-400" : "bg-emerald-500/10 text-emerald-800 dark:text-emerald-400",
            )}>
              {dev >= 0 ? "+" : ""}{dev.toFixed(1)}%
            </div>
          )}
          {amount > 0 && ev.type !== "vendor_leadtime" && (
            <div className="text-xs font-semibold tabular-nums text-muted-foreground">
              {fmtRp(amount)}
            </div>
          )}
          <ChevronRight className="h-4 w-4 text-muted-foreground group-hover:text-primary transition-colors mt-1" />
        </div>
      </div>
    </li>
  );
}
