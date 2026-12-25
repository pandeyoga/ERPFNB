/**
 * M-462 — buka kembali penjualan harian yang sudah disahkan (manajer keuangan, sebelum tutup buku). Dipakai Sales Validation
 * dan detail Daily Sales supaya syarat, dialog, dan pesannya sama.
 */
import { toast } from "sonner";
import api, { unwrap } from "@/lib/api";
import { fmtDate, fmtRp } from "@/lib/format";
import { promptDialog } from "@/components/shared/confirmDialog";

export const REOPEN_PERM = "finance.sales.reopen";

/** Laporan yang dibuka kembali tersimpan sebagai `rejected`/`draft` + `reopened_reason` sampai diajukan ulang. */
export const isReopened = (ds) => !!ds?.reopened_reason && ["draft", "rejected"].includes(ds.status);
export const salesPillStatus = (ds) => (isReopened(ds) ? "reopened" : ds.status);

/** Tanya alasan lalu buka kembali. → laporan terbaru, atau null bila batal/ditolak (alasannya sudah ditampilkan). */
export async function reopenSales(ds, outletName) {
  const reason = await promptDialog({
    title: `Buka kembali penjualan ${fmtRp(ds.grand_total || 0)}?`,
    description: `${outletName || "Toko"} · ${fmtDate(ds.sales_date)}\nJurnalnya dibalik otomatis dan tutup harinya ikut terbuka. `
      + "Toko diberi tahu, mengisi ulang, lalu mengajukan lagi untuk disahkan.",
    label: "Alasan dibuka kembali",
    placeholder: "Mis: total kartu salah ketik",
    confirmText: "Buka kembali", destructive: true, testId: "ds-reopen-dialog",
  });
  if (!reason) return null;
  try {
    const saved = unwrap(await api.post(`/outlet/daily-sales/${ds.id}/reopen`, { reason }));
    toast.success("Penjualan dibuka kembali. Jurnalnya dibalik dan toko sudah diberi tahu.");
    return saved;
  } catch (e) {
    toast.error(e.response?.data?.errors?.[0]?.message || "Gagal membuka kembali", { duration: 12000 });
    return null;
  }
}
