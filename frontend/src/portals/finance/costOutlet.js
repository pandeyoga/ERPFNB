/** Isian "Toko" penanggung biaya di Payment, item template, dan voucher (UAT M-018).
 *
 * Dipilih dengan sadar: "" = belum dipilih (form tidak bisa disimpan), HQ = "Pusat" (dikirim sebagai null), selain itu id
 * toko. Hutang memakai toko dokumennya (`document`): isian terkunci dan tidak dikirim — server mengambilnya dari dokumen,
 * sehingga hutang toko yang sudah tutup tetap bisa dibayar. `fallback` = tebakan awal yang terlihat (mis.
 * toko pemilik rekening kas); tanpa itu, toko konteks TopNav bila hanya satu. */
import useOutletScope from "@/hooks/useOutletScope";

export const HQ = "pusat";
export const COST_OUTLET_REQUIRED = "Pilih Toko untuk transaksi ini, atau Pusat bila bukan milik satu toko";

export function useCostOutlet(value, { document, fallback } = {}) {
  const { scopedOutlets, outletId, isFullAccess } = useOutletScope("", { form: true });
  const locked = Boolean(document?.outlet_id);
  const current = locked ? document.outlet_id : value || fallback || outletId;
  const options = locked
    ? [{ value: document.outlet_id, label: document.outlet_name || "Toko dokumen" }]
    : [{ value: "", label: "— pilih toko —" }, ...(isFullAccess ? [{ value: HQ, label: "Pusat (bukan milik satu toko)" }] : []),
      ...scopedOutlets.map((o) => ({ value: o.id, label: o.name }))];
  return { current, locked, options, apiValue: locked ? undefined : current === HQ ? null : current };
}
