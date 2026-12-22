/** ChartBlock versi lazy — recharts (±125 KB gzip) baru diunduh saat grafik pertama tampil, bukan saat Beranda /
 *  panel Asisten AI di TopNav dibuka. Props sama dengan ChartBlock; Suspense lokal agar hanya kotak grafik yang menunggu
 *  (tanpa ini Suspense terdekat milik rute dan seluruh halaman/kerangka diganti loader). Batas bundle: CLAUDE.md. */
import { Suspense } from "react";
import { Skeleton } from "@/components/ui/skeleton";
import { lazyWithRetry } from "@/lib/lazyWithRetry";

const ChartBlock = lazyWithRetry(() => import("./ChartBlock"), "ChartBlock");

export default function LazyChartBlock(props) {
  if (!props.spec) return null;
  return (
    <Suspense fallback={<Skeleton style={{ height: props.height ?? 260 }} data-testid="ai-chart-loading" />}>
      <ChartBlock {...props} />
    </Suspense>
  );
}
