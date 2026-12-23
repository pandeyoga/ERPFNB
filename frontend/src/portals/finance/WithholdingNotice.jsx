/** Pemberitahuan potongan PPh yang belum sah (gagal/masih memuat, jenis belum dipilih) + tombol muat ulang. */
import { AlertTriangle, Loader2, RefreshCw } from "lucide-react";
import { Button } from "@/components/ui/button";

export default function WithholdingNotice({ status, problem, onReload, testId }) {
  if (status !== "error" && !problem) return null;
  const loading = status === "loading";
  const Icon = loading ? Loader2 : AlertTriangle;
  return (
    <div role={loading ? "status" : "alert"} data-testid={testId}
      className="flex items-center justify-between gap-3 flex-wrap rounded-lg border border-amber-500/30 bg-amber-500/10 p-3 text-sm text-amber-800 dark:text-amber-400">
      <span className="flex items-start gap-2 min-w-0">
        <Icon className={`h-4 w-4 mt-0.5 shrink-0 ${loading ? "animate-spin" : ""}`} aria-hidden />
        <span>{problem || "Jenis & tarif PPh gagal dimuat. Payment tanpa PPh tetap bisa disimpan."}</span>
      </span>
      {status === "error" && (
        <Button size="sm" variant="outline" onClick={onReload} data-testid={`${testId}-reload`}>
          <RefreshCw className="h-3.5 w-3.5" /> Muat lagi
        </Button>
      )}
    </div>
  );
}
