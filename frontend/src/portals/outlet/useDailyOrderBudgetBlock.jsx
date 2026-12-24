/** Pengajuan pesanan harian ditahan anggaran toko (422 OUTLET_BUDGET_BLOCK) → dialog minta tambahan anggaran.
 *  Dipakai formulir dan rincian pesanan; isi pesanan tidak hilang: tetap di formulir atau tetap draf. */
import { useState } from "react";
import { toast } from "sonner";
import api, { unwrap } from "@/lib/api";
import BudgetBlockDialog from "@/components/shared/BudgetBlockDialog";

export default function useDailyOrderBudgetBlock() {
  const [block, setBlock] = useState(null); // { verdict, outletId, prId }

  /** true bila galatnya memang tahanan anggaran (dialog ditampilkan). */
  const handle = async (e, order) => {
    const err = e.response?.data?.errors?.[0];
    if (err?.code !== "OUTLET_BUDGET_BLOCK") return false;
    let verdict;
    try {
      verdict = unwrap(await api.post("/outlet-budget/precheck-pr", {
        outlet_id: order.outlet_id, source: order.source, lines: order.lines, request_date: order.request_date,
      }));
    } catch (_) {
      verdict = { bucket: order.source, pr_total: 0, reason: err.field || "OVER_BUDGET", message: err.message };
    }
    setBlock({ verdict, outletId: order.outlet_id, prId: order.id });
    return true;
  };

  const dialog = (
    <BudgetBlockDialog
      open={Boolean(block)}
      onClose={() => setBlock(null)}
      verdict={block?.verdict}
      outletId={block?.outletId}
      relatedPrId={block?.prId}
      onSubmitted={() => toast.info("Permintaan tambahan anggaran terkirim. Simpan pesanan sebagai draf, lalu ajukan lagi setelah disetujui.")}
    />
  );
  return { handle, dialog };
}
