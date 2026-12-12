import PageHeader from "@/components/shared/PageHeader";
import { useEffect, useState, useCallback } from "react";
import { Archive as ArchiveIcon, RefreshCw, Trash2, AlertCircle } from "lucide-react";

import api, { unwrap, unwrapError } from "@/lib/api";
import { confirmDialog } from "@/components/shared/confirmDialog";
import { Button } from "@/components/ui/button";
import LoadingState from "@/components/shared/LoadingState";
import ErrorState from "@/components/shared/ErrorState";
import DataTable from "@/components/shared/DataTable";
import StatusPill from "@/components/shared/StatusPill";
import { toast } from "sonner";
import { fmtNumber, fmtDateTime } from "@/lib/format";

export default function ArchivalView() {
  const [stats, setStats] = useState({});
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState(null);
  const [running, setRunning] = useState(false);
  const [lastResult, setLastResult] = useState(null);

  const load = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const r = await api.get("/admin/archival/stats");
      setStats(unwrap(r) || {});
    } catch (e) {
      setError(unwrapError(e));
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => { load(); }, [load]);

  async function run(dryRun) {
    if (!dryRun && !(await confirmDialog({ title: "Jalankan retensi sekarang?", description: "Data yang lebih lama dari masa retensi dipindah ke koleksi *_archive (aksi Arsip) atau dihapus permanen (aksi Hapus).", destructive: true }))) return;
    setRunning(true);
    try {
      const r = await api.post("/admin/archival/run", { dry_run: dryRun, batch_size: 1000 });
      const result = unwrap(r);
      setLastResult(result);
      const total = Object.values(result.summary || {}).reduce((s, v) => s + ((dryRun ? v.eligible : v.deleted) || 0), 0);
      const failed = Object.keys(result.errors || {});
      const notes = [`Dijalankan: ${fmtDateTime(result.finished_at)}`];
      if (result.more) notes.push("Masih ada sisa — dilanjutkan run berikutnya.");
      if (failed.length) notes.push(`Gagal: ${failed.join(", ")}`);
      (failed.length ? toast.warning : toast.success)(dryRun ? `Dry run: ${fmtNumber(total)} dokumen melewati retensi` : `Retensi selesai: ${fmtNumber(total)} dokumen`, {
        description: notes.join(" "),
      });
      await load();
    } catch (e) {
      toast.error("Retensi gagal", { description: unwrapError(e) });
    } finally {
      setRunning(false);
    }
  }

  if (loading) return <LoadingState />;
  if (error) return <ErrorState message={error} onRetry={load} />;

  return (
    <div className="space-y-3 lg:space-y-4">
      {/* Di hub Monitoring, PageHeader mengisi subtitle & aksi header hub (DESIGN_SYSTEM §10.1). */}
      <PageHeader
        title="Archival"
        subtitle="Retensi data per koleksi — otomatis tiap hari 02:15 WIB (job Retensi Data)."
        actions={<>
            <Button variant="outline" size="icon" onClick={load} aria-label="Muat ulang" title="Muat ulang" data-testid="archival-refresh">
              <RefreshCw className="h-3.5 w-3.5" />
            </Button>
            <Button variant="outline" onClick={() => run(true)} disabled={running} data-testid="archival-dry-run">
              <ArchiveIcon className="h-3.5 w-3.5" /> Dry run
            </Button>
            <Button onClick={() => run(false)} disabled={running} data-testid="archival-run">
              <Trash2 className="h-3.5 w-3.5" /> {running ? "Menjalankan…" : "Jalankan Sekarang"}
            </Button>
        </>}
      />

      <div className="glass-card p-4 flex items-start gap-3 border-l-4 border-amber-500">
        <AlertCircle className="h-5 w-5 text-amber-800 dark:text-amber-400 mt-0.5 flex-shrink-0" />
        <div className="text-sm">
          <p><strong>Arsip</strong> = dipindah ke koleksi <code>*_archive</code>; <strong>Hapus</strong> = dihapus permanen (cache & data Asisten AI). Masa retensi koleksi sistem diatur lewat env <code>RETENTION_&lt;KOLEKSI&gt;_DAYS</code>; data AI mengikuti pengaturan retensi di Pengaturan AI. Jalankan “Dry run” dulu untuk melihat jumlahnya.</p>
        </div>
      </div>

      <div className="glass-card overflow-hidden">
        <DataTable
          columns={[
            { key: "coll", label: "Collection", primary: true, sortable: true, render: (r) => <span className="text-xs font-medium tabular-nums">{r.coll}</span> },
            { key: "action", label: "Aksi", sortable: true, render: (r) => <StatusPill status={r.action === "archive" ? "archived" : "warn"} label={r.action === "archive" ? "Arsip" : "Hapus"} /> },
            { key: "retention_days", label: "Retensi", numeric: true, sortable: true, render: (r) => (
              <div className="whitespace-nowrap">
                <div>{r.retention_days ? `${r.retention_days} hari` : "Simpan selamanya"}</div>
                <div className="text-xs text-muted-foreground">{r.days_from === "ai_policy" ? "Pengaturan AI" : r.env}</div>
              </div>
            ) },
            { key: "age_field", label: "Field umur", render: (r) => <span className="text-xs tabular-nums">{r.age_field}</span> },
            { key: "cutoff", label: "Cutoff", render: (r) => <span className="text-xs tabular-nums whitespace-nowrap">{fmtDateTime(r.cutoff)}</span> },
            { key: "total", label: "Total", numeric: true, sortable: true, render: (r) => fmtNumber(r.total) },
            { key: "eligible", label: "Eligible", numeric: true, sortable: true, render: (r) => <span className={r.eligible > 0 ? "font-semibold text-amber-800 dark:text-amber-400" : "font-semibold"}>{fmtNumber(r.eligible)}</span> },
            { key: "archive_total", label: "Di Arsip", numeric: true, sortable: true, render: (r) => <span className="text-muted-foreground">{r.action === "archive" ? fmtNumber(r.archive_total) : "—"}</span> },
          ]}
          rows={Object.entries(stats).map(([coll, info]) => ({ coll, ...info }))}
          keyField="coll"
          empty={<div className="py-8 px-4 text-center text-muted-foreground">Belum ada data koleksi.</div>}
          rowTestIdPrefix="archival-row"
        />
      </div>

      {lastResult && (
        <div className="glass-card p-4">
          <h3 className="text-sm md:text-base font-semibold mb-2">Hasil Run Terakhir</h3>
          <pre className="text-xs font-mono bg-muted/40 p-3 rounded overflow-auto max-h-[280px]">{JSON.stringify(lastResult, null, 2)}</pre>
        </div>
      )}
    </div>
  );
}
