/** Bulan yang sedang dilihat, disimpan di alamat (`?period=YYYY-MM`): bertahan saat muat ulang dan tombol kembali, dan
 *  terbawa saat membuka rincian brand/toko (GKM-17). Kosong atau tidak sah = bulan ini. */
import { useSearchParams } from "react-router-dom";
import { periodJakarta } from "@/lib/format";

export function usePeriodParam() {
  const [params, setParams] = useSearchParams();
  const raw = params.get("period") || "";
  const setPeriod = (period) => setParams((prev) => {
    const next = new URLSearchParams(prev);
    next.set("period", period);
    return next;
  }, { replace: true });
  return [/^\d{4}-(0[1-9]|1[0-2])$/.test(raw) ? raw : periodJakarta(), setPeriod];
}

export const withPeriod = (path, period) => `${path}?period=${period}`;
