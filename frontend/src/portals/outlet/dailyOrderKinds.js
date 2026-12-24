/** Pesanan harian toko: Kitchen (KDO), Bar (BDO), Floor (FDO). Satu dokumen (purchase request) dengan `source` berbeda —
 *  daftar, formulir, dan rinciannya satu komponen (KdoBdoList, DailyOrderForm, DailyOrderDialog). */
import { ChefHat, Utensils, Wine } from "lucide-react";
import { statusLabel } from "@/components/shared/StatusPill";

export const DAILY_ORDER_KINDS = [
  { id: "kdo", name: "Kitchen", doc: "KDO", icon: ChefHat, title: "KDO — Kitchen Daily Order", description: "Permintaan bahan dapur harian." },
  { id: "bdo", name: "Bar", doc: "BDO", icon: Wine, title: "BDO — Bar Daily Order", description: "Permintaan bahan bar harian." },
  { id: "fdo", name: "Floor", doc: "FDO", icon: Utensils, title: "FDO — Floor Daily Order", description: "Permintaan harian untuk floor/service." },
].map((k) => ({ ...k, perm: `outlet.${k.id}.create`, apiPath: `/outlet/${k.id}`, favPath: `/outlet/${k.id}/favorites` }));

export const dailyOrderKind = (id) => DAILY_ORDER_KINDS.find((k) => k.id === id) || DAILY_ORDER_KINDS[0];

/** Bagian yang pesanannya boleh dibuat pengguna (`can` dari useAuth) — tab & tombol lain hanya berisi penolakan server. */
export const allowedDailyOrderKinds = (can) => DAILY_ORDER_KINDS.filter((k) => can(k.perm));

export const DAILY_ORDER_STATUS_OPTIONS = [
  { value: "", label: "Semua status" },
  ...["draft", "submitted", "awaiting_approval", "approved", "rejected", "converted", "cancelled"]
    .map((value) => ({ value, label: statusLabel(value) })),
];

/** Arti status untuk staf toko: sudah sampai mana dan apa yang perlu dilakukan. */
const DAILY_ORDER_STATUS_HINT = {
  draft: "Belum dikirim. Ketuk Ajukan supaya pesanan ini diproses.",
  submitted: "Sudah dikirim, menunggu disetujui.",
  awaiting_approval: "Sebagian sudah menyetujui, menunggu persetujuan berikutnya.",
  approved: "Sudah disetujui. Bagian pembelian akan memesankan barangnya.",
  converted: "Sudah diproses bagian pembelian.",
  rejected: "Ditolak. Perbaiki sesuai alasannya lewat Pesan lagi.",
  cancelled: "Dibatalkan. Tidak diproses.",
  closed: "Pesanan lama, sudah selesai.",
};

/** Sampai mana barangnya (server: `supply_stage`, dari status PO yang memuat pesanan ini). */
const SUPPLY = {
  preparing: { label: "PO disiapkan", hint: "Sudah disetujui. PO-nya sedang disiapkan, belum dikirim ke supplier." },
  ordered: { label: "Sudah dipesan", hint: "Sudah dipesankan ke supplier." },
  partly_received: { label: "Datang sebagian", hint: "Sebagian barang sudah datang." },
  received: { label: "Sudah datang", hint: "Barangnya sudah datang." },
};

/** Arti status satu pesanan. Pesanan yang baru sebagian dibuatkan PO tetap `approved`: sisanya masih menunggu. */
export function dailyOrderHint(order) {
  const stage = SUPPLY[order?.supply_stage];
  if (order?.status === "converted") return stage?.hint || DAILY_ORDER_STATUS_HINT.converted;
  if (order?.status === "approved" && stage) return `Sebagian pesanan sudah dibuatkan PO, sisanya menunggu bagian pembelian. ${stage.hint}`;
  return DAILY_ORDER_STATUS_HINT[order?.status];
}

/** Label pil status; undefined = label biasa. */
export const dailyOrderLabel = (order) => (order?.status === "converted" ? SUPPLY[order.supply_stage]?.label : undefined);

/** Selama belum ada yang menyetujui, pesanan masih bisa dibatalkan (sama dengan aturan server). */
export const canCancelDailyOrder = (order) => ["draft", "submitted"].includes(order?.status);

export const lineName = (ln) => ln?.item_name || ln?.name || "Barang tanpa nama";

/** Masalah satu baris formulir, atau null bila baris siap dikirim / memang kosong (baris kosong diabaikan). */
export function lineProblem(ln) {
  const named = Boolean((ln.name || "").trim() || ln.item_id);
  const filled = `${ln.qty ?? ""}`.trim() !== "";
  if (!named && !filled) return null;
  if (!named) return "Barangnya belum diisi. Pilih barang, atau hapus baris ini.";
  if (!filled) return "Jumlahnya belum diisi. Isi jumlah, atau hapus baris ini.";
  return Number(ln.qty) > 0 ? null : "Jumlah harus lebih dari 0. Perbaiki jumlahnya, atau hapus baris ini.";
}

export const isBlankLine = (ln) => !(ln.name || "").trim() && !ln.item_id && `${ln.qty ?? ""}`.trim() === "";
