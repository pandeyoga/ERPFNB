/** RecoveryCodesPanel — tampilkan kode pemulihan 2FA SEKALI (server hanya menyimpan hash-nya) + salin / unduh .txt.
 *  `onDone` aktif setelah pengguna mencentang "sudah saya simpan". Peringatan tutup halaman selama belum dikonfirmasi. */
import { useState } from "react";
import { Copy, Download, KeyRound } from "lucide-react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import { Label } from "@/components/ui/label";
import { useUnsavedChanges } from "@/components/shared/UnsavedChanges";

export default function RecoveryCodesPanel({ codes = [], account, onDone, doneLabel = "Selesai", testId = "mfa-recovery-codes" }) {
  const [saved, setSaved] = useState(false);
  useUnsavedChanges(codes.length > 0 && !saved);   // kode hilang bila halaman ditutup sebelum disimpan

  const text = [
    "Kode pemulihan 2FA — FnB Group ERP",
    account ? `Akun: ${account}` : null,
    "Setiap kode hanya bisa dipakai sekali. Simpan di tempat aman (password manager / kertas di brankas).",
    "",
    ...codes,
    "",
  ].filter((l) => l !== null).join("\n");

  const copy = async () => {
    try {
      await navigator.clipboard.writeText(text);
      toast.success("Kode pemulihan disalin");
    } catch {
      toast.error("Gagal menyalin — pilih teks kode lalu salin manual");
    }
  };

  const download = () => {
    const url = URL.createObjectURL(new Blob([text], { type: "text/plain;charset=utf-8" }));
    const a = document.createElement("a");
    a.href = url;
    a.download = "kode-pemulihan-2fa.txt";
    document.body.appendChild(a);
    a.click();
    a.remove();
    URL.revokeObjectURL(url);
  };

  return (
    <div className="space-y-3" data-testid={testId}>
      <div className="flex items-start gap-2 rounded-lg border border-amber-500/30 bg-amber-500/10 p-3">
        <KeyRound className="h-4 w-4 mt-0.5 shrink-0 text-amber-800 dark:text-amber-400" />
        <p className="text-xs md:text-sm text-amber-800 dark:text-amber-400">
          Simpan kode di bawah sekarang. Kode ini <strong>hanya ditampilkan sekali</strong> dan dipakai untuk masuk bila
          HP Anda hilang. Setiap kode hanya berlaku satu kali.
        </p>
      </div>
      <ol className="grid grid-cols-2 gap-x-4 gap-y-1.5 rounded-lg bg-muted p-3 font-mono text-sm tabular-nums"
          data-testid={`${testId}-list`}>
        {codes.map((c, i) => (
          <li key={c} className="flex items-center gap-2">
            <span className="text-xs text-muted-foreground w-5 text-right">{i + 1}.</span>
            <span className="select-all tracking-wider">{c}</span>
          </li>
        ))}
      </ol>
      <div className="flex flex-wrap items-center gap-2">
        <Button type="button" variant="outline" size="sm" onClick={copy} data-testid={`${testId}-copy`}>
          <Copy /> Salin
        </Button>
        <Button type="button" variant="outline" size="sm" onClick={download} data-testid={`${testId}-download`}>
          <Download /> Unduh .txt
        </Button>
      </div>
      <div className="flex items-center gap-2">
        <Checkbox id={`${testId}-saved`} checked={saved} onCheckedChange={(v) => setSaved(!!v)}
                  data-testid={`${testId}-saved`} />
        <Label htmlFor={`${testId}-saved`} className="text-sm">Saya sudah menyimpan kode pemulihan ini</Label>
      </div>
      {onDone && (
        <div className="flex justify-end">
          <Button type="button" onClick={onDone} disabled={!saved} data-testid={`${testId}-done`}>
            {doneLabel}
          </Button>
        </div>
      )}
    </div>
  );
}
