import PageHeader from "@/components/shared/PageHeader";
import { useEffect, useState } from "react";
import { RefreshCw, Server, Clock, AlertTriangle, Database, TrendingUp, ShieldCheck } from "lucide-react";
import { motion } from "framer-motion";
import { toast } from "sonner";

import api, { unwrap, unwrapError } from "@/lib/api";
import { Button } from "@/components/ui/button";
import CompactStatCard from "@/components/shared/CompactStatCard";
import LoadingState from "@/components/shared/LoadingState";
import ErrorState from "@/components/shared/ErrorState";
import DataTable from "@/components/shared/DataTable";
import { fmtNumber, fmtDateTime, fmtPct } from "@/lib/format";
import StatusPill from "@/components/shared/StatusPill";
import AsyncButton from "@/components/shared/AsyncButton";
import { useAuth } from "@/lib/auth";
import { permitted } from "@/lib/portalGate";

function fmtUptime(sec) {
  if (!sec || sec < 0) return "-";
  const s = Math.floor(sec);
  const d = Math.floor(s / 86400);
  const h = Math.floor((s % 86400) / 3600);
  const m = Math.floor((s % 3600) / 60);
  const ss = s % 60;
  // Satuan eksplisit (hari/jam/mnt/dtk) supaya "39m 3d" tidak terbaca 39 bulan 3 hari.
  if (d > 0) return `${d} hari ${h} jam`;
  if (h > 0) return `${h} jam ${m} mnt`;
  if (m > 0) return `${m} mnt ${ss} dtk`;
  return `${ss} dtk`;
}

// Status run kontrol data (services/data_invariants.py) → kunci StatusPill
const INVARIANT_PILL = { ok: "ok", fail: "failed", error: "error" };

export default function MetricsView() {
  const { user } = useAuth();
  const canRetry = permitted(user, "system.scheduler.manage");
  const [data, setData] = useState(null);
  const [error, setError] = useState(null);
  const [loading, setLoading] = useState(true);
  const [refreshing, setRefreshing] = useState(false);

  async function load(showSpin = true) {
    if (showSpin) setLoading(true);
    setRefreshing(true);
    setError(null);
    try {
      const r = await api.get("/admin/metrics");
      setData(unwrap(r));
    } catch (e) {
      setError(unwrapError(e));
    } finally {
      setLoading(false);
      setRefreshing(false);
    }
  }

  useEffect(() => {
    load();
    const id = setInterval(() => load(false), 15000);
    return () => clearInterval(id);
  }, []);

  async function retryOutbox(id) {
    try {
      await api.post(`/admin/outbox/${id}/retry`);
      toast.success("Efek samping dikirim ulang");
      await load(false);
    } catch (e) {
      toast.error("Gagal mengirim ulang", { description: unwrapError(e) });
    }
  }

  if (loading) return <LoadingState />;
  if (error) return <ErrorState message={error} onRetry={() => load()} />;
  if (!data) return null;

  const errRate = (data.requests?.error_rate_last_min ?? 0) * 100;
  const errColor = errRate >= 5 ? "aurora-6" : errRate > 0 ? "aurora-5" : "aurora-4";
  const errTone = errRate >= 5 ? "danger" : errRate > 0 ? "warning" : "default";

  return (
    <div className="space-y-3 lg:space-y-4">
      {/* Di hub Monitoring, PageHeader mengisi subtitle & aksi header hub (DESIGN_SYSTEM §10.1). */}
      <PageHeader
        title="Metrics"
        subtitle="Kesehatan sistem — auto-refresh tiap 15 detik."
        actions={<>
          <Button variant="outline" onClick={() => load()} disabled={refreshing} data-testid="metrics-refresh">
            <RefreshCw className={`h-3.5 w-3.5 ${refreshing ? "animate-spin" : ""}`} /> Muat ulang
          </Button>
        </>}
      />

      <div className="grid grid-cols-2 md:grid-cols-4 gap-3">
        <CompactStatCard label="Uptime" value={fmtUptime(data.uptime_sec)} sub="sejak start" icon={Clock} color="aurora-1" />
        <CompactStatCard label="Total Requests" value={fmtNumber(data.requests?.total || 0)}
                 sub={`${data.requests?.rps_last_min || 0} req/s (60s)`} icon={Server} color="aurora-2" />
        <CompactStatCard label="Error Rate (60s)" value={fmtPct(errRate, 2)} tone={errTone}
                 sub={`${data.requests?.["5xx"] || 0} 5xx total`} icon={AlertTriangle} color={errColor} />
        <CompactStatCard label="Sesi Aktif" value={fmtNumber(data.collection_counts?.refresh_tokens || 0)}
                 sub="refresh tokens" icon={TrendingUp} color="aurora-4" />
      </div>

      <div className="grid grid-cols-1 lg:grid-cols-2 gap-3 lg:gap-4">
        <div className="glass-card p-4 min-w-0">
          <h3 className="text-sm md:text-base font-semibold mb-3 flex items-center gap-2">
            <Database className="h-4 w-4" /> Collection Counts
          </h3>
          <div className="grid grid-cols-2 gap-2 text-sm">
            {Object.entries(data.collection_counts || {}).map(([k, v]) => (
              <div key={k} className="flex items-center justify-between rounded-md px-2 py-1.5 hover:bg-muted/50">
                <span className="text-muted-foreground truncate">{k}</span>
                <span className="tabular-nums">{fmtNumber(v < 0 ? 0 : v)}</span>
              </div>
            ))}
          </div>
        </div>

        <div className="glass-card p-4 min-w-0 overflow-hidden">
          <h3 className="text-sm md:text-base font-semibold mb-3">Top Slow Routes (p95)</h3>
          {(data.top_slow_routes || []).length === 0 ? (
            <p className="text-sm text-muted-foreground">Belum ada data.</p>
          ) : (
            <DataTable
              rows={data.top_slow_routes || []}
              keyField="route"
              rowTestIdPrefix="metrics-route"
              empty={<p className="text-sm text-muted-foreground py-2">Belum ada data.</p>}
              columns={[
                { key: "route", label: "Route", primary: true,
                  render: (r) => <span className="text-xs font-medium tabular-nums break-all">{r.route}</span> },
                { key: "count", label: "Jumlah", numeric: true, sortable: true,
                  render: (r) => fmtNumber(r.count) },
                { key: "avg_ms", label: "Avg ms", numeric: true, sortable: true,
                  render: (r) => fmtNumber(r.avg_ms, 1) },
                { key: "p95_ms", label: "p95 ms", numeric: true, sortable: true,
                  render: (r) => <span className="font-medium">{fmtNumber(r.p95_ms, 1)}</span> },
              ]}
            />
          )}
        </div>
      </div>

      {/* Kesehatan data (audit data 2026-12-12: L-36 index unik, P1-9 kontrol data, L-33 outbox) */}
      <div className="grid grid-cols-1 lg:grid-cols-2 gap-3 lg:gap-4">
        <div className="glass-card p-4 min-w-0 overflow-hidden" data-testid="metrics-index-failures">
          <h3 className="text-sm md:text-base font-semibold mb-3 flex items-center gap-2">
            <Database className="h-4 w-4" /> Index Unik Gagal Dibuat
          </h3>
          {(data.index_failures || []).length === 0 ? (
            <p className="text-sm text-muted-foreground">Semua index unik terpasang.</p>
          ) : (
            <>
              <p className="text-xs text-muted-foreground mb-2">
                Data lama kembar mencegah index unik dibuat — bersihkan duplikat (scripts/schema_diagnose.py), lalu
                restart backend. Selama ada, /api/health berstatus degraded.
              </p>
              <DataTable
                rows={(data.index_failures || []).map((f) => ({ ...f, key: `${f.collection}.${f.index}` }))}
                keyField="key"
                rowTestIdPrefix="metrics-index-failure"
                columns={[
                  { key: "collection", label: "Koleksi", primary: true },
                  { key: "index", label: "Index" },
                  { key: "error", label: "Galat",
                    render: (r) => <span className="text-xs text-muted-foreground break-all">{r.error}</span> },
                ]}
              />
            </>
          )}
        </div>

        <div className="glass-card p-4 min-w-0" data-testid="metrics-data-invariants">
          <h3 className="text-sm md:text-base font-semibold mb-3 flex items-center gap-2">
            <ShieldCheck className="h-4 w-4" /> Kontrol Data Keuangan
          </h3>
          {!data.data_invariants || data.data_invariants.status === "never" ? (
            <p className="text-sm text-muted-foreground">Belum pernah dijalankan (job harian data_invariants).</p>
          ) : (
            <div className="space-y-2 text-sm">
              <div className="flex items-center gap-2">
                <StatusPill status={INVARIANT_PILL[data.data_invariants.status] || data.data_invariants.status} />
                <span className="text-muted-foreground">Run {fmtDateTime(data.data_invariants.ran_at)}</span>
              </div>
              {(data.data_invariants.failed_labels || []).length > 0 ? (
                <ul className="list-disc pl-5 space-y-0.5">
                  {data.data_invariants.failed_labels.map((l) => <li key={l}>{l}</li>)}
                </ul>
              ) : (
                <p className="text-muted-foreground">Subledger = GL, Trial Balance & jurnal seimbang.</p>
              )}
            </div>
          )}
        </div>
      </div>

      <div className="glass-card p-4 min-w-0 overflow-hidden" data-testid="metrics-outbox">
        <h3 className="text-sm md:text-base font-semibold mb-1">Outbox Efek Samping</h3>
        <p className="text-xs text-muted-foreground mb-3">
          Pending {fmtNumber(data.outbox?.pending || 0)} · Diproses {fmtNumber(data.outbox?.processing || 0)} ·
          Dead letter {fmtNumber(data.outbox?.dead || 0)}
          {data.outbox?.oldest_pending_at ? ` · pending tertua ${fmtDateTime(data.outbox.oldest_pending_at)}` : ""}
        </p>
        <DataTable
          rows={data.outbox?.dead_items || []}
          keyField="id"
          rowTestIdPrefix="metrics-outbox-dead"
          empty={<p className="text-sm text-muted-foreground py-2">Tidak ada efek samping yang gagal permanen.</p>}
          columns={[
            { key: "kind", label: "Jenis", primary: true },
            { key: "key", label: "Kunci",
              render: (r) => <span className="text-xs break-all">{r.key}</span> },
            { key: "attempts", label: "Percobaan", numeric: true },
            { key: "last_error", label: "Galat Terakhir",
              render: (r) => <span className="text-xs text-muted-foreground break-all">{r.last_error}</span> },
            ...(canRetry ? [{ key: "actions", label: "Aksi", align: "right",
              render: (r) => (
                <AsyncButton size="sm" variant="outline" onClick={() => retryOutbox(r.id)}
                             data-testid={`metrics-outbox-retry-${r.id}`}>
                  Kirim ulang
                </AsyncButton>
              ) }] : []),
          ]}
        />
      </div>

      <div className="grid grid-cols-1 lg:grid-cols-2 gap-3 lg:gap-4">
        <div className="glass-card p-4">
          <h3 className="text-sm md:text-base font-semibold mb-3">Per Status Code</h3>
          <div className="flex flex-wrap gap-2">
            {Object.entries(data.requests?.by_status || {}).map(([k, v]) => {
              const s = parseInt(k, 10);
              const color = s >= 500 ? "bg-red-500/15 text-red-800 dark:text-red-400"
                          : s >= 400 ? "bg-amber-500/15 text-amber-800 dark:text-amber-400"
                          : "bg-emerald-500/15 text-emerald-800 dark:text-emerald-400";
              return (
                <motion.span key={k} initial={{ opacity: 0, y: 4 }} animate={{ opacity: 1, y: 0 }}
                              className={`px-3 py-1.5 rounded-full text-xs font-medium ${color}`}>
                  {k}: {fmtNumber(v)}
                </motion.span>
              );
            })}
          </div>
        </div>
        <div className="glass-card p-4">
          <h3 className="text-sm md:text-base font-semibold mb-3">Per Method</h3>
          <div className="flex flex-wrap gap-2">
            {Object.entries(data.requests?.by_method || {}).map(([k, v]) => (
              <span key={k} className="px-3 py-1.5 rounded-full text-xs font-medium bg-blue-500/10 text-blue-800 dark:text-blue-400">
                {k}: {fmtNumber(v)}
              </span>
            ))}
          </div>
        </div>
      </div>
    </div>
  );
}
