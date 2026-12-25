/** ReceiptCapture — file upload + OCR extract + preview + confidence indicators.
 *
 * Phase 8C update:
 *   - Auto-uploads the receipt to /api/uploads (category=receipt) on file pick.
 *     This persists the file (audit trail + future re-OCR without re-upload),
 *     gives us a `file_id`, and lets the server-side cache short-circuit
 *     duplicate OCR calls (SHA-256 hash).
 *   - If the upload fails the user is told and can retry; OCR still works from base64, but the photo is NOT stored.
 *   - Returns the upload result via `onUploaded` so callers (e.g. Petty Cash,
 *     Urgent Purchase) can store `attachment_id` + `receipt_url`.
 *
 * Usage:
 *   <ReceiptCapture
 *     onExtracted={(data) => { ... }}
 *     onUploaded={(att) => { ... }}          // attachment metadata { id, url, ... }; null = foto dihapus / diganti
 *     onBusyChange={(busy) => { ... }}       // sedang mengunggah → tahan tombol simpan agar struk ikut tersimpan
 *     compact={false}                        // tighter layout when used in dialog
 *     sourceType="petty_cash"                // optional, attached to upload
 *     sourceId={pcId}                        // optional, attached to upload
 *     useUploadFlow={true}                   // default; set false to force base64-only
 *   />
 *
 * The component is non-blocking: OCR failure shows an error but never prevents
 * the user from manual entry.
 */
import { useEffect, useRef, useState } from "react";
import { Camera, Upload, Sparkles, X, AlertTriangle, CheckCircle2, Zap } from "lucide-react";
import api, { unwrap, unwrapError } from "@/lib/api";
import { Button } from "@/components/ui/button";
import { Badge } from "@/components/ui/badge";
import { toast } from "sonner";
import { cn } from "@/lib/utils";
import { logger } from "@/lib/logger";
import { fmtPct, fmtQty } from "@/lib/format";

const MAX_BYTES = 4 * 1024 * 1024; // 4 MB
const ACCEPTED = ["image/jpeg", "image/png", "image/webp", "image/jpg"];

export default function ReceiptCapture({
  onExtracted,
  onUploaded,
  onBusyChange,
  compact = false,
  sourceType,
  sourceId,
  useUploadFlow = true,
}) {
  const [imageData, setImageData] = useState(null); // data URL preview
  const [mime, setMime] = useState(null);
  const [base64, setBase64] = useState(null);
  const [fileId, setFileId] = useState(null);
  const [uploading, setUploadingState] = useState(false);
  const [file, setFile] = useState(null);           // berkas terpilih, untuk "Unggah ulang"
  const [uploadFailed, setUploadFailed] = useState(false);
  const setUploading = (v) => { setUploadingState(v); onBusyChange?.(v); };
  const attempt = useRef(0);                         // foto dihapus/diganti saat masih mengunggah → hasil lama diabaikan
  const [extracted, setExtracted] = useState(null);
  const [extracting, setExtracting] = useState(false);
  const [cacheHit, setCacheHit] = useState(false);
  const [error, setError] = useState(null);
  const fileRef = useRef(null);

  // Form ditutup saat masih mengunggah: hasilnya tidak boleh masuk ke form berikutnya
  const busyRef = useRef(onBusyChange);
  busyRef.current = onBusyChange;
  useEffect(() => () => { attempt.current += 1; busyRef.current?.(false); }, []);

  const reset = () => {
    attempt.current += 1;
    onUploaded?.(null);
    setFile(null);
    setUploadFailed(false);
    setImageData(null);
    setMime(null);
    setBase64(null);
    setFileId(null);
    setExtracted(null);
    setExtracting(false);
    setUploading(false);
    setCacheHit(false);
    setError(null);
    if (fileRef.current) fileRef.current.value = "";
  };

  const handleFile = async (picked) => {
    if (!picked) return;
    setError(null);
    setExtracted(null);
    setCacheHit(false);
    if (!ACCEPTED.includes(picked.type)) {
      setError(`Format ${picked.type || "?"} tidak didukung. Gunakan JPG / PNG / WEBP.`);
      return;
    }
    if (picked.size > MAX_BYTES) {
      setError(`Ukuran terlalu besar (${Math.round(picked.size / 1024 / 1024)}MB). Maks 4MB.`);
      return;
    }
    // 1. Read as data URL for preview + base64 fallback
    const reader = new FileReader();
    reader.onload = async (e) => {
      const dataUrl = e.target.result;
      setImageData(dataUrl);
      setMime(picked.type);
      const comma = dataUrl.indexOf(",");
      const b64 = comma > 0 ? dataUrl.slice(comma + 1) : dataUrl;
      setBase64(b64);
      setFile(picked);
      // 2. Auto-upload to /api/uploads (preferred path for Phase 8C)
      if (useUploadFlow) await upload(picked);
    };
    reader.onerror = () => setError("Gagal membaca file");
    reader.readAsDataURL(picked);
  };

  /** Simpan fotonya di server. Gagal → pengguna diberi tahu (dulu diam-diam: dokumen tersimpan tanpa struk). */
  const upload = async (f) => {
    const mine = ++attempt.current;
    setUploading(true);
    setUploadFailed(false);
    try {
      const fd = new FormData();
      fd.append("file", f);
      fd.append("category", "receipt");
      if (sourceType) fd.append("source_type", sourceType);
      if (sourceId) fd.append("source_id", sourceId);
      const att = unwrap(await api.post("/uploads", fd, { headers: { "Content-Type": "multipart/form-data" } }));
      if (mine !== attempt.current) return;
      setFileId(att.id);
      onUploaded?.(att);
    } catch (e) {
      if (mine !== attempt.current) return;
      logger.warn("Receipt upload failed", { error: e.message });
      setUploadFailed(true);
      toast.error(`Foto struk gagal disimpan: ${unwrapError(e)}`);
    } finally {
      if (mine === attempt.current) setUploading(false);
    }
  };

  const runOCR = async () => {
    if (!base64 && !fileId) {
      setError("Pilih gambar struk terlebih dahulu");
      return;
    }
    setExtracting(true);
    setError(null);
    setCacheHit(false);
    try {
      // Prefer file_id path (server-side cache + audit linkage)
      const body = fileId
        ? { file_id: fileId }
        : { image_base64: base64, mime_type: mime || "image/jpeg" };
      const res = await api.post("/ai/ocr/receipt", body);
      const data = unwrap(res) || {};
      if (data.error) {
        setError(data.error);
        toast.error(data.error);
        return;
      }
      setExtracted(data);
      if (data._cache_hit) setCacheHit(true);
      if (onExtracted) onExtracted(data);
      toast.success(
        data._cache_hit
          ? "Struk sudah pernah diekstrak — pakai hasil cache (instan)"
          : "Struk berhasil di-extract",
      );
    } catch (e) {
      const msg = unwrapError(e);
      setError(msg);
      toast.error(`OCR gagal: ${msg}`);
    } finally {
      setExtracting(false);
    }
  };

  return (
    <div className={cn("space-y-3", compact && "text-sm")} data-testid="receipt-capture">
      {!imageData ? (
        <>
          <UploadDropzone fileRef={fileRef} onFile={handleFile} />
          {error && <p className="text-xs text-red-700 dark:text-red-400" role="alert" data-testid="receipt-error">{error}</p>}
        </>
      ) : (
        <div className="glass-card-hover p-3 flex gap-3 items-start">
          <img
            src={imageData}
            alt="Receipt preview"
            className="h-32 w-24 object-cover rounded-lg border border-white/10"
            data-testid="receipt-preview"
          />
          <div className="flex-1 space-y-2">
            <div className="flex items-center justify-between gap-2 flex-wrap">
              <span className="text-xs font-medium text-muted-foreground inline-flex items-center gap-1.5">
                Foto struk
                {uploading && (
                  <span className="text-xs text-muted-foreground italic">
                    (mengunggah…)
                  </span>
                )}
                {fileId && !uploading && (
                  <CheckCircle2 className="h-3 w-3 text-emerald-700 dark:text-emerald-400" />
                )}
              </span>
              <Button size="sm" variant="ghost" onClick={reset} className="px-2" aria-label="Hapus foto struk"
                       data-testid="receipt-clear">
                <X className="h-3.5 w-3.5" />
              </Button>
            </div>
            {!extracted && (
              <Button onClick={runOCR} disabled={extracting || uploading}
                       data-testid="receipt-extract-btn">
                {extracting ? (
                  <><Sparkles className="h-3.5 w-3.5 mr-2 animate-pulse" /> Extracting…</>
                ) : (
                  <><Sparkles className="h-3.5 w-3.5 mr-2" /> Extract dengan AI</>
                )}
              </Button>
            )}
            {uploadFailed && (
              <div className="flex flex-wrap items-center gap-2 text-xs text-red-700 dark:text-red-400" role="alert" data-testid="receipt-upload-failed">
                <span>Foto belum tersimpan. Periksa koneksi, lalu unggah ulang.</span>
                <Button size="sm" variant="outline" onClick={() => upload(file)} data-testid="receipt-retry">Unggah ulang</Button>
              </div>
            )}
            {error && (
              <div className="flex items-start gap-1.5 text-xs text-red-700 dark:text-red-400">
                <AlertTriangle className="h-3.5 w-3.5 flex-shrink-0 mt-0.5" />
                <span>{error}</span>
              </div>
            )}
          </div>
        </div>
      )}

      {extracted && <ExtractedSummary data={extracted} cacheHit={cacheHit} />}
    </div>
  );
}

function UploadDropzone({ fileRef, onFile }) {
  const [dragOver, setDragOver] = useState(false);
  return (
    <div
      className={cn(
        "glass-card-hover border-2 border-dashed border-foreground/15 p-4 text-center cursor-pointer transition-colors",
        dragOver && "border-aurora-3 bg-aurora-3/5",
      )}
      onClick={() => fileRef.current?.click()}
      onDragOver={(e) => { e.preventDefault(); setDragOver(true); }}
      onDragLeave={() => setDragOver(false)}
      onDrop={(e) => {
        e.preventDefault();
        setDragOver(false);
        const f = e.dataTransfer.files?.[0];
        if (f) onFile(f);
      }}
      role="button"
      tabIndex={0}
      data-testid="receipt-dropzone"
    >
      <div className="h-10 w-10 rounded-xl grad-aurora-soft flex items-center justify-center mx-auto mb-2">
        <Upload className="h-5 w-5" />
      </div>
      <p className="text-sm font-medium mb-1">Upload foto struk</p>
      <p className="text-xs text-muted-foreground mb-2">Drop file atau klik — JPG / PNG / WEBP, maks 4MB</p>
      <div className="flex justify-center gap-2 mt-2">
        <Button size="sm" variant="outline" className="touch-target"
                 onClick={(e) => { e.stopPropagation(); fileRef.current?.click(); }}>
          <Upload className="h-3.5 w-3.5 mr-1" /> Browse
        </Button>
        <Button size="sm" variant="outline" className="touch-target"
                 onClick={(e) => {
                   e.stopPropagation();
                   if (fileRef.current) {
                     fileRef.current.setAttribute("capture", "environment");
                     fileRef.current.click();
                   }
                 }}>
          <Camera className="h-3.5 w-3.5 mr-1" /> Camera
        </Button>
      </div>
      <input
        ref={fileRef}
        type="file"
        accept="image/jpeg,image/png,image/webp"
        className="hidden"
        onChange={(e) => onFile(e.target.files?.[0])}
        data-testid="receipt-file-input"
      />
    </div>
  );
}

function ExtractedSummary({ data, cacheHit }) {
  const conf = data.confidence_overall ?? 0;
  const confColor = conf >= 0.8 ? "text-emerald-700 dark:text-emerald-400"
                  : conf >= 0.5 ? "text-amber-800 dark:text-amber-400" : "text-red-700 dark:text-red-400";
  return (
    <div className="glass-card p-3 space-y-2 text-sm" data-testid="receipt-extracted">
      <div className="flex items-center justify-between mb-1 gap-2 flex-wrap">
        <span className="text-xs font-semibold uppercase tracking-wide text-muted-foreground">
          Hasil Extract
        </span>
        <div className="flex items-center gap-1.5">
          {cacheHit && (
            <Badge variant="secondary" className="text-xs gap-1 px-2">
              <Zap className="h-3 w-3" /> cache
            </Badge>
          )}
          <Badge variant="secondary" className={cn("text-xs", confColor)}>
            <CheckCircle2 className="h-3 w-3 mr-1 inline" />
            {fmtPct(conf * 100, 0)} confidence
          </Badge>
        </div>
      </div>
      <div className="grid grid-cols-2 gap-x-3 gap-y-1 text-xs">
        <Field label="Vendor" value={data.vendor_name} />
        <Field label="Tanggal" value={data.receipt_date} />
        <Field label="No Struk" value={data.receipt_no} />
        <Field label="NPWP" value={data.vendor_npwp} />
        <Field label="Subtotal" value={data.subtotal ? `Rp ${(data.subtotal).toLocaleString("id-ID")}` : null} />
        <Field label="Tax" value={data.tax ? `Rp ${(data.tax).toLocaleString("id-ID")}` : null} />
        <Field label="Total" value={data.total ? `Rp ${(data.total).toLocaleString("id-ID")}` : null} highlight />
      </div>
      {data.items?.length > 0 && (
        <div className="border-t border-white/10 pt-2">
          <div className="text-xs font-medium text-muted-foreground mb-1">Items ({data.items.length}):</div>
          <ul className="text-xs space-y-0.5 max-h-24 overflow-y-auto">
            {data.items.map((it, idx) => (
              <li key={idx} className="flex justify-between gap-2">
                <span className="truncate">{fmtQty(it.qty)}× {it.name}</span>
                <span className="tabular-nums">Rp {Number(it.total || 0).toLocaleString("id-ID")}</span>
              </li>
            ))}
          </ul>
        </div>
      )}
      <p className="text-xs text-muted-foreground italic pt-1 border-t border-white/10">
        Periksa hasil. Anda dapat mengubah field manual sebelum simpan.
      </p>
    </div>
  );
}

function Field({ label, value, highlight }) {
  return (
    <div className="flex items-baseline gap-1.5">
      <span className="text-muted-foreground">{label}:</span>
      <span className={cn(
        "truncate",
        value ? (highlight ? "font-bold tabular-nums" : "font-medium") : "text-muted-foreground italic",
      )}>
        {value ?? "—"}
      </span>
    </div>
  );
}
