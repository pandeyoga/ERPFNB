/**
 * CashCsvUploader — upload CSV with columns: account_code,balance,recorded_at(opt),notes(opt)
 * Shows preview on success, errors per row.
 * Phase 11B.
 */
import { useState } from "react";
import {
  Dialog, DialogContent, DialogHeader, DialogTitle, DialogFooter,
} from "@/components/ui/dialog";
import { Button } from "@/components/ui/button";
import DataTable from "@/components/shared/DataTable";
import api from "@/lib/api";
import { fmtRp, fmtNumber } from "@/lib/format";
import { Upload, FileSpreadsheet, Download } from "lucide-react";
import { toast } from "sonner";
import { cn } from "@/lib/utils";

const TEMPLATE = "account_code,balance,recorded_at,notes\nBANK-BCA-OPS,500000000,,Saldo akhir bulan\nPC-CFS,4500000,,\n";

export default function CashCsvUploader({ onClose, onDone }) {
  const [file, setFile] = useState(null);
  const [busy, setBusy] = useState(false);
  const [result, setResult] = useState(null);

  async function upload() {
    if (!file) return;
    setBusy(true);
    try {
      const fd = new FormData();
      fd.append("file", file);
      const res = await api.post("/finance/cash/upload-csv", fd, {
        headers: { "Content-Type": "multipart/form-data" },
      });
      const data = res.data?.data;
      setResult(data);
      if (data.updated > 0) {
        toast.success(`${data.updated} akun di-update`);
      } else if (data.errors?.length) {
        toast.warning("Tidak ada akun di-update, lihat detail error");
      }
    } catch (e) {
      toast.error(e?.response?.data?.errors?.[0]?.message || "Unggah gagal");
    } finally {
      setBusy(false);
    }
  }

  function downloadTemplate() {
    const blob = new Blob([TEMPLATE], { type: "text/csv" });
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url; a.download = "cash_balance_template.csv";
    document.body.appendChild(a); a.click(); a.remove();
    URL.revokeObjectURL(url);
  }

  return (
    <Dialog open onOpenChange={(v) => !v && onClose?.()}>
      <DialogContent className="max-w-2xl">
        <DialogHeader>
          <DialogTitle className="flex items-center gap-2">
            <FileSpreadsheet className="h-4 w-4" /> Unggah saldo menurut bank (CSV)
          </DialogTitle>
        </DialogHeader>

        {!result && (
          <>
            <div className="space-y-3">
              <div className="text-xs text-muted-foreground">
                Untuk rekening yang mutasinya tidak diunggah di Rekonsiliasi Bank. Angka ini hanya pembanding, bukan saldo resmi.<br />
                Format: <code className="text-foreground">account_code,balance,recorded_at(opt),notes(opt)</code>
              </div>
              <Button variant="outline" size="sm" onClick={downloadTemplate} data-testid="cash-csv-template">
                <Download /> Unduh template
              </Button>
              <div className="border-2 border-dashed rounded-lg p-4 text-center">
                <Upload className="h-6 w-6 mx-auto text-muted-foreground mb-2" />
                <label htmlFor="cash-csv-file" className="block text-sm font-medium mb-1.5">Pilih file CSV *</label>
                <input
                  id="cash-csv-file"
                  type="file"
                  accept=".csv"
                  onChange={(e) => setFile(e.target.files?.[0] || null)}
                  className="text-sm file:mr-3 file:h-8 file:px-3 file:rounded-md file:border file:border-border file:bg-transparent file:text-sm file:font-medium"
                  data-testid="cash-csv-file"
                />
                {file && (
                  <div className="mt-2 text-xs font-medium">{file.name} ({fmtNumber(file.size / 1024, 1)} KB)</div>
                )}
              </div>
            </div>
            <DialogFooter>
              <Button variant="outline" onClick={onClose}>Batal</Button>
              <Button onClick={upload} disabled={!file || busy}>
                {busy ? "Memproses…" : "Unggah & terapkan"}
              </Button>
            </DialogFooter>
          </>
        )}

        {result && (
          <>
            <div className="grid grid-cols-3 gap-3 mb-3">
              <div className="glass-card p-3 text-center">
                <div className="text-xs text-muted-foreground">Updated</div>
                <div className="text-2xl font-bold text-emerald-700 dark:text-emerald-400">{result.updated}</div>
              </div>
              <div className="glass-card p-3 text-center">
                <div className="text-xs text-muted-foreground">Skipped</div>
                <div className="text-2xl font-bold text-amber-800 dark:text-amber-400">{result.skipped}</div>
              </div>
              <div className="glass-card p-3 text-center">
                <div className="text-xs text-muted-foreground">Errors</div>
                <div className="text-2xl font-bold text-rose-700 dark:text-rose-400">{result.errors?.length || 0}</div>
              </div>
            </div>
            {result.rows?.length > 0 && (
              <div className="max-h-48 overflow-y-auto mb-3">
                <DataTable
                  rows={result.rows}
                  keyField="row"
                  loading={busy}
                  rowTestIdPrefix="cash-csv-row"
                  className="text-xs"
                  columns={[
                    { key: "row", label: "Row", primary: true },
                    { key: "code", label: "Kode" },
                    { key: "prev", label: "Sebelumnya", numeric: true, render: (r) => <span className="font-mono">{fmtRp(r.prev)}</span> },
                    { key: "new", label: "Baru", numeric: true, render: (r) => <span className="font-mono font-semibold">{fmtRp(r.new)}</span> },
                    { key: "delta", label: "Delta", numeric: true, render: (r) => (
                      <span className={cn("font-mono", r.delta > 0 ? "text-emerald-700 dark:text-emerald-400" : r.delta < 0 ? "text-rose-700 dark:text-rose-400" : "")}>
                        {r.delta > 0 ? "+" : ""}{fmtRp(r.delta)}
                      </span>
                    ) },
                  ]}
                />
              </div>
            )}
            {result.errors?.length > 0 && (
              <div className="max-h-32 overflow-y-auto mb-3 bg-rose-50 dark:bg-rose-950/30 p-2 rounded">
                <div className="text-xs font-semibold text-rose-700 dark:text-rose-400 mb-1">Errors</div>
                <ul className="text-xs space-y-0.5">
                  {result.errors.map((e, i) => (
                    <li key={i} className="text-rose-700 dark:text-rose-400">Row {e.row}: {e.reason}</li>
                  ))}
                </ul>
              </div>
            )}
            <DialogFooter>
              <Button onClick={() => { setResult(null); setFile(null); }}>Unggah lagi</Button>
              <Button variant="default" onClick={onDone}>Selesai</Button>
            </DialogFooter>
          </>
        )}
      </DialogContent>
    </Dialog>
  );
}
