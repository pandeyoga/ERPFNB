/** BackupTab — backup lengkap (lossless, BSON/mongodump) & pemulihan dari backup.
 *
 * Backend: POST /admin/data/backup (unduh .tar.gz), POST /admin/data/restore (multipart file + confirm "PULIHKAN"),
 * GET /admin/data/backups (+ /{name}) = backup otomatis sebelum pemulihan (3 terbaru). Lihat services/backup_service.py.
 * Ekspor JSON di tab Ekspor data hanya untuk analisis — tanggal & ID menjadi teks, tidak layak dipulihkan.
 */
import { useCallback, useEffect, useRef, useState } from "react";
import { toast } from "sonner";
import {
  AlertTriangle, ArchiveRestore, CheckCircle, Download, HardDriveDownload, Loader2, RefreshCw,
} from "lucide-react";
import api, { unwrapError } from "@/lib/api";
import { fmtDateTime, fmtNumber } from "@/lib/format";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import DataTable from "@/components/shared/DataTable";
import EmptyState from "@/components/shared/EmptyState";
import RowActions from "@/components/shared/RowActions";
import { InlineHelp } from "@/components/shared/InlineHelp";
import { confirmDialog } from "@/components/shared/confirmDialog";

const CONFIRM_PHRASE = "PULIHKAN";

const BACKUP_HELP = [
  "**Lossless**: tanggal, _id, Decimal128 & angka tersimpan apa adanya (BSON), tidak diubah menjadi teks.",
  "• Isi: semua koleksi data aktif + arsip, dalam satu file .tar.gz.",
  "• Format mongodump: dump/‹db›/‹koleksi›.bson + metadata index, plus manifest.json.",
  "• Bisa dipulihkan di menu ini, atau tanpa aplikasi: tar xzf ‹file› lalu mongorestore --drop --dir dump/",
  "• File upload (foto, struk) tidak ikut — dibackup terpisah di server.",
].join("\n");

const RESTORE_HELP = [
  "Setiap koleksi yang ada di file **dikosongkan lalu diisi ulang** dari backup (_id tetap).",
  "• Sebelum itu, data saat ini otomatis di-backup ke server (3 terbaru disimpan, lihat tabel di bawah).",
  "• Arsip diperiksa dulu: hanya file dump/‹db›/… yang aman; koleksi yang tidak dikenal dilewati.",
  "• Index tidak dipulihkan dari backup — aplikasi memakai index-nya sendiri.",
].join("\n");

function fmtSize(bytes) {
  if (!bytes && bytes !== 0) return "—";
  if (bytes < 1024 * 1024) return `${fmtNumber(Math.max(1, Math.round(bytes / 1024)))} KB`;
  return `${(bytes / 1024 / 1024).toLocaleString("id-ID", { maximumFractionDigits: 1 })} MB`;
}

function saveBlob(blob, filename) {
  const url = URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = url;
  a.download = filename;
  document.body.appendChild(a);
  a.click();
  a.remove();
  URL.revokeObjectURL(url);
}

function filenameFrom(res, fallback) {
  const cd = res.headers?.["content-disposition"] || "";
  const m = cd.match(/filename\*?=(?:UTF-8'')?"?([^";]+)"?/i);
  return m ? decodeURIComponent(m[1]) : fallback;
}

/** Pesan galat dari respons blob (unduhan) atau JSON biasa. */
async function errorMessage(e) {
  const data = e?.response?.data;
  if (data instanceof Blob) {
    try {
      const json = JSON.parse(await data.text());
      return json?.errors?.[0]?.message || json?.detail || e.message;
    } catch {
      return e.message;
    }
  }
  return unwrapError(e);
}

function StatusNote({ tone, children, testId }) {
  const cls = tone === "success"
    ? "bg-emerald-500/10 border-emerald-500/30 text-emerald-800 dark:text-emerald-400"
    : tone === "warn"
      ? "bg-amber-500/10 border-amber-500/30 text-amber-800 dark:text-amber-400"
      : "bg-destructive/10 border-destructive/30 text-destructive";
  const Icon = tone === "success" ? CheckCircle : AlertTriangle;
  return (
    <div className={`flex items-start gap-2 rounded-md border p-3 text-sm ${cls}`} data-testid={testId}>
      <Icon className="w-4 h-4 mt-0.5 shrink-0" />
      <div className="min-w-0 space-y-1">{children}</div>
    </div>
  );
}

export default function BackupTab({ onRestored }) {
  const [downloading, setDownloading] = useState(false);
  const [file, setFile] = useState(null);
  const [restoring, setRestoring] = useState(false);
  const [progress, setProgress] = useState(0);
  const [result, setResult] = useState(null);
  const [restoreError, setRestoreError] = useState(null);
  const [preBackups, setPreBackups] = useState([]);
  const [loadingList, setLoadingList] = useState(true);
  const [fetchingName, setFetchingName] = useState(null);
  const fileRef = useRef(null);

  const loadPreBackups = useCallback(async () => {
    setLoadingList(true);
    try {
      const res = await api.get("/admin/data/backups");
      setPreBackups(res.data?.data || []);
    } catch (e) {
      toast.error(`Daftar backup gagal dimuat: ${unwrapError(e)}`);
    } finally {
      setLoadingList(false);
    }
  }, []);

  useEffect(() => { loadPreBackups(); }, [loadPreBackups]);

  const downloadBackup = async () => {
    setDownloading(true);
    try {
      // Backup besar butuh waktu: tanpa batas waktu axios (default 30 dtk).
      const res = await api.post("/admin/data/backup", null, { responseType: "blob", timeout: 0 });
      const stamp = new Date().toISOString().slice(0, 19).replace(/[-:]/g, "").replace("T", "-");
      const name = filenameFrom(res, `fnb-backup-${stamp}.tar.gz`);
      saveBlob(res.data, name);
      toast.success(`Backup ${name} berhasil diunduh`);
    } catch (e) {
      toast.error(`Backup gagal: ${await errorMessage(e)}`);
    } finally {
      setDownloading(false);
    }
  };

  const downloadPreBackup = async (name) => {
    setFetchingName(name);
    try {
      const res = await api.get(`/admin/data/backups/${encodeURIComponent(name)}`, { responseType: "blob", timeout: 0 });
      saveBlob(res.data, name);
    } catch (e) {
      toast.error(`Unduh gagal: ${await errorMessage(e)}`);
    } finally {
      setFetchingName(null);
    }
  };

  const pickFile = (f) => {
    setFile(f || null);
    setResult(null);
    setRestoreError(null);
  };

  const startRestore = async () => {
    if (!file) return;
    const ok = await confirmDialog({
      title: "Pulihkan database dari backup?",
      description: `Data saat ini pada setiap koleksi di "${file.name}" akan diganti dengan isi backup — termasuk user, peran, dan pengaturan. Data saat ini di-backup otomatis lebih dulu. Anda mungkin perlu login ulang setelahnya.`,
      confirmText: "Pulihkan",
      destructive: true,
      confirmPhrase: CONFIRM_PHRASE,
      testId: "dm-restore-confirm",
    });
    if (!ok) return;
    setRestoring(true);
    setProgress(0);
    setResult(null);
    setRestoreError(null);
    try {
      const form = new FormData();
      form.append("file", file);
      form.append("confirm", CONFIRM_PHRASE);
      const res = await api.post("/admin/data/restore", form, {
        timeout: 0,
        onUploadProgress: (p) => { if (p.total) setProgress(Math.round((p.loaded * 100) / p.total)); },
      });
      setResult(res.data?.data || null);
      setFile(null);
      if (fileRef.current) fileRef.current.value = "";
      toast.success("Pemulihan selesai");
      loadPreBackups();
      onRestored?.();
    } catch (e) {
      setRestoreError(unwrapError(e));
      loadPreBackups();
    } finally {
      setRestoring(false);
    }
  };

  const uploading = restoring && progress < 100;
  const errorEntries = Object.entries(result?.errors || {});

  return (
    <div className="space-y-3 lg:space-y-4" data-testid="dm-backup-tab">
      <div className="grid grid-cols-1 lg:grid-cols-2 gap-3 lg:gap-4">
        {/* Backup lengkap */}
        <Card data-testid="dm-backup-card">
          <CardHeader className="flex-row items-start justify-between gap-3 space-y-0">
            <div className="space-y-1">
              <div className="flex items-center gap-1.5">
                <CardTitle>Backup lengkap</CardTitle>
                <InlineHelp title="Backup lengkap" content={BACKUP_HELP} placement="bottom-start" />
              </div>
              <CardDescription>Semua data dalam satu file .tar.gz yang bisa dipulihkan utuh.</CardDescription>
            </div>
            <Button size="sm" onClick={downloadBackup} disabled={downloading} data-testid="dm-backup-download">
              {downloading ? <Loader2 className="animate-spin" /> : <HardDriveDownload />}
              {downloading ? "Menyiapkan…" : "Unduh backup"}
            </Button>
          </CardHeader>
          <CardContent className="space-y-2 text-sm text-muted-foreground">
            <p>Tanggal, ID, dan nominal tersimpan apa adanya (format mongodump), berbeda dengan ekspor JSON yang hanya untuk analisis.</p>
            <p>Simpan file di luar server. Database besar butuh beberapa menit; jangan tutup halaman ini.</p>
          </CardContent>
        </Card>

        {/* Pulihkan */}
        <Card data-testid="dm-restore-card">
          <CardHeader className="space-y-1">
            <div className="flex items-center gap-1.5">
              <CardTitle>Pulihkan dari backup</CardTitle>
              <InlineHelp title="Pulihkan dari backup" content={RESTORE_HELP} placement="bottom-start" />
            </div>
            <CardDescription>Ganti data saat ini dengan isi file backup .tar.gz.</CardDescription>
          </CardHeader>
          <CardContent className="space-y-3">
            <div className="space-y-1.5">
              <Label htmlFor="dm-restore-file">File backup (.tar.gz)</Label>
              <Input
                id="dm-restore-file"
                ref={fileRef}
                type="file"
                accept=".tar.gz,.tgz,application/gzip,application/x-gzip"
                onChange={(e) => pickFile(e.target.files?.[0])}
                disabled={restoring}
                data-testid="dm-restore-file"
              />
              {file && (
                <p className="text-xs text-muted-foreground tabular-nums">{file.name} · {fmtSize(file.size)}</p>
              )}
            </div>
            <Button
              variant="destructive"
              onClick={startRestore}
              disabled={!file || restoring}
              data-testid="dm-restore-btn"
            >
              {restoring ? <Loader2 className="animate-spin" /> : <ArchiveRestore />}
              {restoring ? (uploading ? `Mengunggah ${progress}%…` : "Memulihkan…") : "Pulihkan"}
            </Button>

            {restoreError && <StatusNote tone="error" testId="dm-restore-error"><p>{restoreError}</p></StatusNote>}
            {result && (
              <div className="space-y-2" data-testid="dm-restore-result">
                <StatusNote tone={errorEntries.length ? "warn" : "success"}>
                  <p>
                    Pemulihan selesai: <strong>{fmtNumber(result.collection_count)}</strong> koleksi,{" "}
                    <strong>{fmtNumber(result.total_documents)}</strong> dokumen.
                  </p>
                  <p className="text-xs break-all">Backup sebelum pemulihan: {result.pre_backup}</p>
                  {result.source?.created_at && (
                    <p className="text-xs">Backup dibuat: {fmtDateTime(result.source.created_at)}</p>
                  )}
                </StatusNote>
                {result.skipped?.length > 0 && (
                  <StatusNote tone="warn" testId="dm-restore-skipped">
                    <p>Dilewati ({result.skipped.length}) — koleksi tidak dikenal, cache, atau usang:</p>
                    <p className="text-xs break-words">{result.skipped.join(", ")}</p>
                  </StatusNote>
                )}
                {errorEntries.length > 0 && (
                  <StatusNote tone="error" testId="dm-restore-errors">
                    <p>Sebagian dokumen gagal ditulis:</p>
                    <ul className="text-xs space-y-0.5">
                      {errorEntries.map(([coll, msg]) => <li key={coll} className="break-words"><strong>{coll}</strong>: {msg}</li>)}
                    </ul>
                  </StatusNote>
                )}
              </div>
            )}
          </CardContent>
        </Card>
      </div>

      {/* Backup otomatis sebelum pemulihan */}
      <Card className="overflow-hidden" data-testid="dm-pre-restore-card">
        <CardHeader className="flex-row items-start justify-between gap-3 space-y-0">
          <div className="space-y-1">
            <CardTitle>Backup sebelum pemulihan</CardTitle>
            <CardDescription>Dibuat otomatis setiap kali memulihkan; 3 terbaru disimpan di server.</CardDescription>
          </div>
          <Button
            size="icon-sm"
            variant="ghost"
            onClick={loadPreBackups}
            disabled={loadingList}
            aria-label="Muat ulang daftar backup"
            data-testid="dm-pre-restore-refresh"
          >
            <RefreshCw className={loadingList ? "animate-spin" : ""} />
          </Button>
        </CardHeader>
        <DataTable
          rows={preBackups}
          keyField="name"
          loading={loadingList}
          loadingRows={3}
          rowTestIdPrefix="dm-pre-restore-row"
          columns={[
            { key: "name", label: "Nama file", primary: true,
              render: (r) => <span className="break-all">{r.name}</span> },
            { key: "size", label: "Ukuran", numeric: true, render: (r) => fmtSize(r.size) },
            { key: "created_at", label: "Tanggal", sortable: true, render: (r) => fmtDateTime(r.created_at) },
          ]}
          rowAction={(r) => (
            <RowActions
              primary={{
                label: fetchingName === r.name ? "Mengunduh…" : "Unduh",
                icon: Download,
                onClick: () => downloadPreBackup(r.name),
                disabled: !!fetchingName,
                testId: `dm-pre-restore-download-${r.name.replace(/[^a-z0-9]+/gi, "-").toLowerCase()}`,
              }}
            />
          )}
          empty={(
            <EmptyState
              icon={ArchiveRestore}
              title="Belum ada backup sebelum pemulihan"
              description="Backup ini dibuat otomatis saat Anda memulihkan dari file backup."
              testId="dm-pre-restore-empty"
            />
          )}
        />
      </Card>
    </div>
  );
}
