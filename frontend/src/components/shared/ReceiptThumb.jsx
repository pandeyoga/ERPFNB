/** Foto struk belanja toko (UAT M-242): gambar kecil di daftar dan layar persetujuan, ketuk untuk memperbesar.
 *
 *   <ReceiptThumb url={doc.receipt_url} label="UP-2612-0002" testId={`up-receipt-${doc.id}`} />
 *
 * Berkas privat `/api/uploads/<id>`: server memeriksa izin (tim toko & penyetuju). Daftar memuat versi kecil (`?thumb`).
 * Bila gagal (mis. sesi perlu diperbarui) gambar diminta sekali lagi lewat `api`, yang memperbarui sesi. */
import { useEffect, useState } from "react";
import { ImageOff, ReceiptText } from "lucide-react";
import api, { API_BASE } from "@/lib/api";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogDescription, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { cn } from "@/lib/utils";

/** Id lampiran dari `receipt_url` ("…/api/uploads/<uuid>"); null bila bukan berkas unggahan. */
export const receiptFileId = (url) => /\/api\/uploads\/([0-9a-f-]{36})$/i.exec(url || "")?.[1] || null;

function ReceiptImage({ fileId, inlineUrl, thumb = false, alt, className }) {
  const direct = inlineUrl || `${API_BASE}/uploads/${fileId}${thumb ? "?thumb=true" : ""}`;
  const [src, setSrc] = useState(direct);
  const [failed, setFailed] = useState(false);
  useEffect(() => () => { if (src.startsWith("blob:")) URL.revokeObjectURL(src); }, [src]);

  const onError = async () => {
    if (src !== direct || inlineUrl) { setFailed(true); return; }
    try {
      const res = await api.get(`/uploads/${fileId}`, { params: thumb ? { thumb: true } : {}, responseType: "blob", scope: false });
      setSrc(URL.createObjectURL(res.data));
    } catch { setFailed(true); }
  };

  if (failed) {
    return thumb
      ? <span className={cn(className, "flex items-center justify-center bg-muted")} title="Struk gagal dimuat"><ImageOff className="h-4 w-4 text-muted-foreground" aria-label="Struk gagal dimuat" /></span>
      : <p className="py-8 text-center text-sm text-muted-foreground" role="alert">Foto struk gagal dimuat. Tutup lalu buka lagi; bila tetap gagal, minta toko mengunggah ulang.</p>;
  }
  return <img src={src} alt={alt} loading="lazy" onError={onError} className={className} />;
}

/** `title` = sebutan fotonya bila bukan struk (mis. "Foto bahan terbuang"). */
export default function ReceiptThumb({ url, label = "", title = "Foto struk", testId = "receipt-thumb", className, showEmpty = false }) {
  const [open, setOpen] = useState(false);
  const fileId = receiptFileId(url);
  const inlineUrl = /^data:image\//.test(url || "") ? url : null;
  if (!fileId && !inlineUrl) {
    return showEmpty ? <span className="text-xs text-muted-foreground" data-testid={`${testId}-empty`}>Tanpa struk</span> : null;
  }
  const alt = `${title} ${label}`.trim();
  // Klik di gambar/dialog tidak ikut membuka baris tabel di belakangnya
  const stop = (e) => e.stopPropagation();
  return (
    <span onClick={stop} onKeyDown={stop} role="presentation">
      <Button type="button" variant="ghost" size="icon" onClick={() => setOpen(true)} data-testid={testId}
        className={cn("p-0 overflow-hidden border border-border", className)} aria-label={`Perbesar ${alt.toLowerCase()}`}>
        <ReceiptImage key={url} fileId={fileId} inlineUrl={inlineUrl} thumb alt="" className="h-full w-full object-cover" />
      </Button>
      <Dialog open={open} onOpenChange={setOpen}>
        <DialogContent className="max-w-2xl" data-testid={`${testId}-dialog`}>
          <DialogHeader>
            <DialogTitle className="flex items-center gap-2"><ReceiptText className="h-4 w-4" /> {title}</DialogTitle>
            <DialogDescription>{label || "Bukti belanja"}</DialogDescription>
          </DialogHeader>
          <ReceiptImage key={url} fileId={fileId} inlineUrl={inlineUrl} alt={alt} className="mx-auto max-h-[70vh] w-auto rounded-md" />
        </DialogContent>
      </Dialog>
    </span>
  );
}
