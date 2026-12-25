/** Pembelian toko ditahan anggaran (422 OUTLET_BUDGET_BLOCK) → dialog sisa anggaran & minta tambahan (M-082).
 *  Dipakai pesanan harian, PR, belanja mendadak, dan PO draf; isinya tidak hilang: tetap di formulir atau tetap draf. */
import { useState } from "react";
import { toast } from "sonner";
import api, { unwrap } from "@/lib/api";
import BudgetBlockDialog from "@/components/shared/BudgetBlockDialog";

export default function useBudgetBlock() {
  const [block, setBlock] = useState(null); // { verdict, outletId, prId, poId }

  /** true bila galatnya memang tahanan anggaran dan dialognya tampil; false = pemanggil menampilkan pesan galatnya. `order` = { outlet_id, source, lines, request_date, needed_by?, id? }, atau PO yang sudah tersimpan: { po_id, outlet_id }. */
  const handle = async (e, order) => {
    const err = e.response?.data?.errors?.[0];
    if (err?.code !== "OUTLET_BUDGET_BLOCK") return false;
    let verdict;
    try {
      verdict = unwrap(order.po_id ? await api.get(`/procurement/pos/${order.po_id}/budget-check`) : await api.post("/outlet-budget/precheck-pr", {
        outlet_id: order.outlet_id, source: order.source, lines: order.lines, request_date: order.request_date, needed_by: order.needed_by,
      }));
    } catch (_) {
      return false;                           // rincian sisa tidak terbaca → pemanggil menampilkan pesan server
    }
    if (!verdict?.block) return false;        // anggarannya baru saja berubah
    setBlock({ verdict, outletId: order.outlet_id, prId: order.id, poId: order.po_id });
    return true;
  };

  const dialog = (
    <BudgetBlockDialog
      open={Boolean(block)}
      onClose={() => setBlock(null)}
      verdict={block?.verdict}
      outletId={block?.outletId}
      relatedPrId={block?.prId}
      storeTold={Boolean(block?.poId)}
      onSubmitted={() => toast.info("Permintaan tambahan budget terkirim. Ajukan lagi pembelian ini setelah tambahannya disetujui.")}
    />
  );
  return { handle, dialog };
}
