/** Executive Anomaly Detection — daftar temuan (berat lebih dulu, bisa dibuka sampai habis), ringkasan, filter. */
import { useEffect, useRef, useState, useCallback } from "react";
import { Link, useSearchParams } from "react-router-dom";
import { AlertTriangle, RefreshCw, Filter, ChevronRight, Activity, AlertOctagon, Inbox, ListChecks } from "lucide-react";
import api, { unwrap } from "@/lib/api";
import { useAuth } from "@/lib/auth";
import { canOpenPath } from "@/lib/unifiedNav";
import AnomalyDetailSheet from "@/components/shared/AnomalyDetailSheet";
import PageHeader from "@/components/shared/PageHeader";
import LoadingState from "@/components/shared/LoadingState";
import EmptyState from "@/components/shared/EmptyState";
import SimpleSelect from "@/components/shared/SimpleSelect";
import CompactStatCard from "@/components/shared/CompactStatCard";
import StatusPill, { statusLabel } from "@/components/shared/StatusPill";
import { Button } from "@/components/ui/button";
import { fmtRp, fmtDate, fmtNumber } from "@/lib/format";
import { toast } from "sonner";

const PER_PAGE = 50;
const SEVERITY_STYLES = {
  severe: "bg-red-500/15 text-red-800 dark:text-red-300 border-red-500/30",
  mild: "bg-amber-500/15 text-amber-800 dark:text-amber-300 border-amber-500/30",
};
const STATUSES = ["open", "acknowledged", "investigating", "resolved", "false_positive"];
const FEED = "/finance/period-closing?phase=1";
// Sama dengan izin POST /anomalies/scan
const SCAN_PERMS = ["anomaly.scan.trigger", "admin.business_rules.manage", "finance.sales.validate", "finance.report.profit_loss"];
const ROW = "flex w-full items-start gap-3 px-4 py-3 text-left hover:bg-foreground/5 group";

export default function AnomalyDetection() {
  const { user, can } = useAuth();
  const canFeed = canOpenPath(user, FEED);     // tanpa akses Anomaly Feed → rincian dibuka di halaman ini (GKM-8)
  const canScan = SCAN_PERMS.some((p) => can(p));
  const [searchParams, setSearchParams] = useSearchParams();
  const openId = searchParams.get("id");
  const [selected, setSelected] = useState(null);
  const [items, setItems] = useState([]);
  const [meta, setMeta] = useState({});
  const [types, setTypes] = useState([]);
  // "unresolved" = Terbuka + Ditinjau + Diselidiki, sama dengan angka di Beranda; semua waktu agar tidak ada yang tersembunyi
  const [filters, setFilters] = useState({ severity: "", status: "unresolved", type: "", days: "" });
  const [loading, setLoading] = useState(true);
  const [loadingMore, setLoadingMore] = useState(false);
  const [scanning, setScanning] = useState(false);
  const request = useRef(0);      // jawaban untuk saringan lama diabaikan

  const load = useCallback(async (page = 1) => {
    const id = ++request.current;
    (page > 1 ? setLoadingMore : setLoading)(true);
    try {
      const res = await api.get("/anomalies", { params: {
        severity: filters.severity || undefined, status: filters.status || undefined, type: filters.type || undefined,
        days: filters.days || undefined, page, per_page: PER_PAGE,
      } });
      if (id !== request.current) return;
      const rows = unwrap(res) || [];
      setItems((prev) => (page > 1 ? [...prev, ...rows.filter((r) => !prev.some((x) => x.id === r.id))] : rows));
      setMeta(res.data?.meta || {});
    } catch (e) {
      if (id === request.current) toast.error("Gagal memuat anomali");
    } finally {
      if (id === request.current) { setLoading(false); setLoadingMore(false); }
    }
  }, [filters.severity, filters.status, filters.type, filters.days]);
  useEffect(() => { load(); }, [load]);
  useEffect(() => {
    api.get("/anomalies/types").then((r) => setTypes(unwrap(r) || [])).catch(() => {});
  }, []);

  // ?id= = tautan notifikasi atau baris yang diklik
  useEffect(() => {
    if (!openId) { setSelected(null); return undefined; }
    let live = true;
    api.get(`/anomalies/${openId}`).then((r) => { if (live) setSelected(unwrap(r) || null); })
      .catch(() => { if (live) toast.error("Temuan tidak ditemukan atau bukan milik toko Anda"); });
    return () => { live = false; };
  }, [openId]);
  const open = (id) => setSearchParams((prev) => {
    const next = new URLSearchParams(prev);
    if (id) next.set("id", id); else next.delete("id");
    return next;
  });

  async function runScan() {
    setScanning(true);
    try {
      await api.post("/anomalies/scan", { days: 7 });
      toast.success("Scan selesai");
      load();
    } catch (e) {
      toast.error("Gagal menjalankan scan: " + (e.response?.data?.errors?.[0]?.message || e.message));
    } finally { setScanning(false); }
  }

  const total = meta.total || 0;
  const hasMore = (meta.page || 1) < (meta.total_pages || 1);

  return (
    <div className="space-y-3 lg:space-y-4" data-testid="executive-anomaly-page">
      <PageHeader
        icon={AlertTriangle}
        title="Anomaly Detection"
        subtitle="Deteksi otomatis pola tidak biasa pada operasi bisnis"
        className="mb-0 md:mb-0"
        actions={canScan &&
          <Button onClick={runScan} disabled={scanning} data-testid="anomaly-scan-btn">
            <RefreshCw className={scanning ? "animate-spin" : undefined} /> {scanning ? "Memindai…" : "Jalankan Scan"}
          </Button>
        }
      />

      {/* Angka dari server (seluruh temuan sesuai saringan), bukan dari baris yang sudah dimuat */}
      <div className="grid grid-cols-2 md:grid-cols-4 gap-3" data-testid="anomaly-severity-counts">
        {[
          ["total", "Total sesuai filter", total, ListChecks, "aurora-1", "default"],
          ["severe", "Severe", meta.severity_counts?.severe || 0, AlertOctagon, "aurora-6", "danger"],
          ["mild", "Mild", meta.severity_counts?.mild || 0, AlertTriangle, "aurora-5", "warning"],
          ["unresolved", "Belum selesai", meta.unresolved || 0, Inbox, "aurora-3", "info"],
        ].map(([k, label, value, Icon, color, tone]) => (
          <CompactStatCard key={k} size="sm" testId={`anomaly-count-${k}`} label={label} value={value} icon={Icon}
            color={color} tone={value > 0 ? tone : "default"} />
        ))}
      </div>

      {/* Filters */}
      <div className="flex flex-wrap gap-2 items-center" data-testid="anomaly-filters">
        <Filter className="h-4 w-4 text-muted-foreground" aria-hidden />
        <SimpleSelect value={filters.severity} onValueChange={(v) => setFilters((f) => ({ ...f, severity: v }))} className="w-[170px]" ariaLabel="Filter severity" testId="anomaly-filter-severity" placeholder="Semua Severity"
          options={[
            { value: "", label: "Semua Severity" },
            { value: "severe", label: "Severe" },
            { value: "mild", label: "Mild" },
          ]} />
        <SimpleSelect value={filters.status} onValueChange={(v) => setFilters((f) => ({ ...f, status: v }))} className="w-[160px]" ariaLabel="Filter status" testId="anomaly-filter-status" placeholder="Semua Status"
          options={[
            { value: "", label: "Semua Status" },
            { value: "unresolved", label: "Belum selesai" },
            ...STATUSES.map((value) => ({ value, label: statusLabel(value) })),
          ]} />
        <SimpleSelect value={filters.type} onValueChange={(v) => setFilters((f) => ({ ...f, type: v }))} className="w-[200px]" ariaLabel="Filter tipe" testId="anomaly-filter-type" placeholder="Semua Tipe"
          options={[{ value: "", label: "Semua Tipe" }, ...types.map((t) => ({ value: t.value, label: t.label }))]} />
        <SimpleSelect value={filters.days} onValueChange={(v) => setFilters((f) => ({ ...f, days: v }))} className="w-[160px]" ariaLabel="Rentang waktu" testId="anomaly-filter-days" placeholder="Semua waktu"
          options={[
            { value: "", label: "Semua waktu" },
            { value: "7", label: "7 hari terakhir" },
            { value: "14", label: "14 hari terakhir" },
            { value: "30", label: "30 hari terakhir" },
          ]} />
      </div>

      {/* List */}
      <div className="glass-card overflow-hidden">
        {loading ? (
          <div className="p-4"><LoadingState rows={5} /></div>
        ) : items.length === 0 ? (
          <EmptyState
            icon={Activity}
            title="Tidak ada anomali ditemukan"
            description={`Sistem tidak mendeteksi pola tidak biasa untuk filter saat ini.${canScan ? " Klik Jalankan Scan untuk memindai ulang." : ""}`}
          />
        ) : (
          <div className="divide-y divide-border/30">
            {items.map((a) => (
              <FindingRow key={a.id} to={canFeed ? `${FEED}&id=${a.id}` : null} onOpen={() => open(a.id)} testId={`anomaly-row-${a.id}`}>
                <div className={`shrink-0 px-2 py-0.5 text-[11px] uppercase font-semibold rounded-md border ${SEVERITY_STYLES[a.severity] || SEVERITY_STYLES.mild}`}>
                  {a.severity}
                </div>
                <div className="flex-1 min-w-0">
                  <div className="text-sm font-semibold truncate">{a.title || a.label || a.type}</div>
                  <div className="text-xs text-muted-foreground mt-0.5 line-clamp-2">{a.description || a.message || a.detail}</div>
                  <div className="text-xs text-muted-foreground mt-1 flex flex-wrap items-center gap-3">
                    <StatusPill status={a.status} />
                    <span>{fmtDate(a.detected_at || a.created_at)}</span>
                    {a.amount != null && <span>Nilai: {fmtRp(Number(a.amount))}</span>}
                    {a.outlet_name && <span>Outlet: {a.outlet_name}</span>}
                    {a.vendor_name && <span>Vendor: {a.vendor_name}</span>}
                  </div>
                </div>
                <ChevronRight className="h-4 w-4 text-muted-foreground group-hover:text-foreground shrink-0" />
              </FindingRow>
            ))}
          </div>
        )}
        {!loading && items.length > 0 && (
          <div className="flex flex-wrap items-center justify-center gap-3 border-t border-border/30 px-4 py-3 text-sm text-muted-foreground">
            <span data-testid="anomaly-shown-count">Menampilkan {fmtNumber(items.length)} dari {fmtNumber(total)} temuan, yang berat lebih dulu</span>
            {hasMore && (
              <Button variant="outline" size="sm" onClick={() => load((meta.page || 1) + 1)} disabled={loadingMore} data-testid="anomaly-load-more">
                {loadingMore ? "Memuat…" : "Muat lagi"}
              </Button>
            )}
          </div>
        )}
      </div>

      <div className="text-xs text-muted-foreground text-center">
        {canFeed
          ? <>Untuk menindaklanjuti temuan (ditinjau, diselidiki, selesai), buka <Link to={FEED} className="text-primary hover:underline">Finance → Anomaly Feed</Link>.</>
          : "Klik temuan untuk melihat rinciannya. Tindak lanjut (ditinjau, diselidiki, selesai) dicatat tim Finance."}
      </div>
      <AnomalyDetailSheet event={selected} onClose={() => open(null)} />
    </div>
  );
}

function FindingRow({ to, onOpen, testId, children }) {
  return to ? <Link to={to} className={ROW} data-testid={testId}>{children}</Link>
    : <button type="button" onClick={onOpen} className={ROW} data-testid={testId}>{children}</button>;
}
