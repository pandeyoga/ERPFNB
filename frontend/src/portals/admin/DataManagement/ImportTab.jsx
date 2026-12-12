/** ImportTab — impor JSON ke SATU koleksi (muat/olah data).
 *
 * Pemulihan database TIDAK lewat sini: JSON mengubah tanggal/ID menjadi teks. Restore "full backup" JSON
 * (/admin/data/import/backup) sudah dihapus — pakai tab Backup & Pulihkan (BackupTab, lossless).
 */
import { useState, useEffect, useRef, useCallback } from "react";
import { motion, AnimatePresence } from "framer-motion";
import SimpleSelect from "@/components/shared/SimpleSelect";
import {
  Download, Upload, Trash2, Database, ChevronDown, ChevronUp,
  FileJson, FileSpreadsheet, Archive, AlertTriangle, CheckCircle,
  Eye, RefreshCw, X, Search, Package, DollarSign, ShoppingCart,
  BoxIcon, Users, Globe, Settings, BarChart3, Shield,
} from "lucide-react";
import { useAuth } from "@/lib/auth";
import api, { authFetch } from "@/lib/api";
import { Button } from "@/components/ui/button";

// \u2500\u2500 Category config (mirrors backend) \u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500
import { CATEGORY_ICONS, CATEGORY_COLORS } from "./constants";

function ImportTab({ collections, onSuccess }) {
  const [file, setFile] = useState(null);
  const [targetCollection, setTargetCollection] = useState("");
  const [mergeMode, setMergeMode] = useState("merge");
  const [importing, setImporting] = useState(false);
  const [status, setStatus] = useState(null);
  const [preview, setPreview] = useState(null);
  const fileRef = useRef();
  const allCollections = collections?.all_collections || [];

  const handleFile = (f) => {
    setFile(f);
    setStatus(null);
    setPreview(null);
    // Parse JSON for preview
    const reader = new FileReader();
    reader.onload = (e) => {
      try {
        const data = JSON.parse(e.target.result);
        if (Array.isArray(data)) {
          setPreview({ type: "array", count: data.length, keys: data[0] ? Object.keys(data[0]).slice(0, 8) : [] });
        } else if (data._meta) {
          // File dari Ekspor data (JSON): impor satu koleksi yang ada di file
          const colls = Object.keys(data).filter(k => k !== "_meta");
          const total = colls.reduce((s, k) => s + (Array.isArray(data[k]) ? data[k].length : 0), 0);
          setPreview({ type: "export", collections: colls, total, meta: data._meta });
          if (colls.length === 1) setTargetCollection(colls[0]);
        } else {
          setPreview({ type: "error" });
        }
      } catch {
        setPreview({ type: "error" });
      }
    };
    reader.readAsText(f);
  };

  const handleImport = async () => {
    if (!file) { setStatus({ type: "error", msg: "Pilih file terlebih dahulu" }); return; }
    if (!targetCollection) {
      setStatus({ type: "error", msg: "Pilih koleksi target" }); return;
    }
    if (preview?.type === "export" && !preview.collections.includes(targetCollection)) {
      setStatus({ type: "error", msg: `Koleksi ${targetCollection} tidak ada di file ini` }); return;
    }
    setImporting(true);
    setStatus(null);
    try {
      const formData = new FormData();
      formData.append("file", file);
      formData.append("collection", targetCollection);
      formData.append("mode", mergeMode);

      const response = await authFetch(
        `${process.env.REACT_APP_BACKEND_URL || ""}/api/admin/data/import`,
        {
          method: "POST",
          credentials: "include",
          body: formData,
        }
      );
      const data = await response.json();
      if (!data.success) throw new Error(data.errors?.[0]?.message || "Import failed");

      const imported = data.data?.imported || 0;
      setStatus({ type: "success", msg: `Import berhasil! ${imported} records diproses.` });
      onSuccess?.();
      setFile(null);
      setPreview(null);
    } catch (e) {
      setStatus({ type: "error", msg: e.message });
    } finally {
      setImporting(false);
    }
  };

  return (
    <div className="max-w-2xl mx-auto space-y-5">
      <div className="flex items-start gap-2 p-3 bg-muted/40 rounded-lg text-sm text-muted-foreground" data-testid="import-scope-note">
        <AlertTriangle className="w-4 h-4 mt-0.5 flex-shrink-0" />
        <p>
          Impor JSON memuat data ke <strong className="text-foreground">satu koleksi</strong> (olah/muat data).
          Tanggal & ID dari file JSON tersimpan sebagai teks — untuk memulihkan database pakai tab <strong className="text-foreground">Backup & Pulihkan</strong>.
        </p>
      </div>

      {/* Upload zone */}
      <div
        className="glass-card border-2 border-dashed border-border p-4 text-center hover:border-primary/50 transition-colors cursor-pointer"
        onClick={() => fileRef.current?.click()}
        onDragOver={(e) => { e.preventDefault(); }}
        onDrop={(e) => { e.preventDefault(); const f = e.dataTransfer.files[0]; if (f) handleFile(f); }}
        data-testid="import-dropzone"
      >
        <input
          ref={fileRef}
          type="file"
          accept=".json"
          className="hidden"
          onChange={(e) => { if (e.target.files[0]) handleFile(e.target.files[0]); }}
        />
        <Upload className="w-10 h-10 text-muted-foreground/50 mx-auto mb-3" />
        {file ? (
          <div>
            <p className="font-medium text-foreground">{file.name}</p>
            <p className="text-sm text-muted-foreground">{(file.size / 1024).toFixed(1)} KB</p>
          </div>
        ) : (
          <div>
            <p className="text-muted-foreground font-medium">Drop file JSON di sini atau klik untuk pilih</p>
            <p className="text-sm text-muted-foreground mt-1">Format: .json (array dokumen, atau file Ekspor data JSON)</p>
          </div>
        )}
      </div>

      {/* Preview */}
      {preview && (
        <div className="glass-card p-4">
          <h3 className="text-sm md:text-base font-semibold mb-3">Preview File</h3>
          {preview.type === "export" ? (
            <div className="space-y-2">
              <div className="flex items-center gap-2">
                <span className="bg-sky-500/15 text-sky-800 dark:text-sky-400 text-xs px-2 py-0.5 rounded-full">File ekspor JSON</span>
                <span className="text-sm text-muted-foreground">{preview.total?.toLocaleString("id-ID")} total records</span>
              </div>
              <div className="flex flex-wrap gap-1 mt-2">
                {preview.collections.map(c => (
                  <span key={c} className="text-xs bg-muted text-muted-foreground px-2 py-0.5 rounded font-medium tabular-nums">{c}</span>
                ))}
              </div>
              {preview.meta?.exported_at && (
                <p className="text-xs text-muted-foreground">Exported: {new Date(preview.meta.exported_at).toLocaleString("id-ID")}</p>
              )}
            </div>
          ) : preview.type === "array" ? (
            <div>
              <span className="bg-emerald-500/15 text-emerald-800 dark:text-emerald-400 text-xs px-2 py-0.5 rounded-full">Single Collection</span>
              <p className="text-sm text-muted-foreground mt-1">{preview.count} records ditemukan</p>
              {preview.keys.length > 0 && (
                <div className="flex flex-wrap gap-1 mt-1">
                  {preview.keys.map(k => (
                    <span key={k} className="text-xs bg-muted text-muted-foreground px-1.5 py-0.5 rounded font-medium tabular-nums">{k}</span>
                  ))}
                </div>
              )}
            </div>
          ) : (
            <p className="text-sm text-destructive">File tidak dapat dibaca. Pastikan format JSON valid.</p>
          )}
        </div>
      )}

      {/* Import options */}
      <div className="glass-card p-4 space-y-3">
        <h3 className="text-sm md:text-base font-semibold">Opsi Import</h3>

        {/* Target collection */}
        <div className="space-y-1">
          <label className="text-xs font-medium text-muted-foreground" id="import-target-label">Koleksi Target</label>
          <SimpleSelect
            ariaLabel="Koleksi target"
            value={targetCollection}
            onValueChange={setTargetCollection}
            options={[{ value: "", label: "— Pilih koleksi —" }, ...allCollections
              .filter(c => !c.locked)  // legal hold: tidak bisa ditimpa lewat impor
              .filter(c => preview?.type !== "export" || preview.collections.includes(c.name))
              .map(c => ({ value: c.name, label: `${c.name} (${c.count} records)` }))]}
            placeholder="— Pilih koleksi —"
            className="w-full border rounded-lg px-3 py-2 text-sm focus:outline-none focus:ring-2 focus:ring-primary/30"
            testId="import-target-collection"
          />
          <p className="text-xs text-muted-foreground" data-testid="import-locked-note">
            Koleksi uang, pajak, dan audit (legal hold) tidak ditampilkan: tidak bisa diimpor/ditimpa dari sini.
            File ekspor yang memuat manifest diverifikasi checksum-nya sebelum diimpor.
          </p>
        </div>

        {/* Merge mode */}
        <div className="space-y-2">
          <p className="text-xs font-medium text-muted-foreground">Mode Penggabungan</p>
          <div className="grid grid-cols-2 gap-2">
            {[
              { id: "merge", label: "Merge (Upsert)", desc: "Update existing + tambah baru" },
              { id: "replace", label: "Replace", desc: "Hapus koleksi lalu insert" },
            ].map((m) => (
              <label key={m.id} className={`flex items-start gap-2 p-3 rounded-lg border cursor-pointer transition-all ${
                mergeMode === m.id ? "border-primary bg-primary/5" : "border-border hover:border-foreground/20"
              }`}>
                <input type="radio" name="mmode" value={m.id} checked={mergeMode === m.id}
                  onChange={() => setMergeMode(m.id)} className="mt-0.5" />
                <div>
                  <p className="text-sm font-medium">{m.label}</p>
                  <p className="text-xs text-muted-foreground">{m.desc}</p>
                </div>
              </label>
            ))}
          </div>
        </div>

        {mergeMode === "replace" && (
          <div className="flex items-start gap-2 p-3 bg-amber-500/10 border border-amber-500/30 rounded-lg">
            <AlertTriangle className="w-4 h-4 text-amber-700 dark:text-amber-400 mt-0.5 flex-shrink-0" />
            <p className="text-xs text-amber-800 dark:text-amber-400">Mode <strong>Replace</strong> akan menghapus seluruh data di koleksi tujuan sebelum import. Pastikan Anda sudah membuat Backup lengkap (tab Backup & Pulihkan).</p>
          </div>
        )}
      </div>

      {status && (
        <div className={`flex items-start gap-2 p-4 rounded-xl ${
          status.type === "success" ? "bg-emerald-500/10 border border-emerald-500/30 text-emerald-800 dark:text-emerald-400"
            : "bg-destructive/10 border border-destructive/30 text-destructive"
        }`}>
          {status.type === "success" ? <CheckCircle className="w-5 h-5 flex-shrink-0" /> : <AlertTriangle className="w-5 h-5 flex-shrink-0" />}
          <p className="text-sm">{status.msg}</p>
        </div>
      )}

      <Button
        onClick={handleImport}
        disabled={importing || !file}
        className="w-full"
        data-testid="import-btn"
      >
        {importing ? (
          <><div className="animate-spin w-4 h-4 border-2 border-white border-t-transparent rounded-full" /> Mengimpor...</>
        ) : (
          <><Upload className="w-4 h-4" /> Impor Data</>
        )}
      </Button>
    </div>
  );
}

// \u2500\u2500 Delete Tab \u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500\u2500

export default ImportTab;
