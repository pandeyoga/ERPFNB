/** Aksi pembuat PR sebelum disetujui (UAT M-127): ubah & ajukan draf, batalkan draf / PR yang baru diajukan.
 *  Pesanan harian toko (KDO/BDO/FDO) isinya diubah di Outlet › Daily Orders; mengajukan & membatalkan juga bisa dari sini. */
import { useState } from "react";
import { Link } from "react-router-dom";
import { Ban, Pencil, Send } from "lucide-react";
import { toast } from "sonner";
import api from "@/lib/api";
import { useAuth } from "@/lib/auth";
import { Button } from "@/components/ui/button";
import { promptDialog } from "@/components/shared/confirmDialog";
import { DAILY_ORDER_KINDS } from "@/portals/outlet/dailyOrderKinds";
import { confirmZeroPrice } from "./zeroPrice";
import useBudgetBlock from "@/hooks/useBudgetBlock";

export default function PrDraftActions({ pr, onDone }) {
  const { can } = useAuth();
  const [busy, setBusy] = useState(false);
  const budget = useBudgetBlock();
  const draft = pr.status === "draft";
  if (!can("procurement.pr.create") || !(draft || pr.status === "submitted")) return null;
  const daily = DAILY_ORDER_KINDS.find((k) => k.id === pr.source);
  const editPath = !daily ? `/procurement/pr/${pr.id}/edit` : can(daily.perm) ? `/outlet/daily-orders?type=${daily.id}&id=${pr.id}` : null;

  const run = async (path, body, done) => {
    setBusy(true);
    try {
      await api.post(`/procurement/prs/${pr.id}/${path}`, body);
      toast.success(done);
      await onDone();
    } catch (e) {
      if (path === "submit" && await budget.handle(e, pr)) return;
      toast.error(e.response?.data?.errors?.[0]?.message || "Belum berhasil. Periksa koneksi lalu coba lagi.");
    } finally { setBusy(false); }
  };
  // pesanan harian toko tidak meminta harga di formulirnya; yang ditanya hanya PR biasa (mis. dari Low Stock)
  const submit = async () => {
    if (daily || await confirmZeroPrice(pr.lines)) await run("submit", undefined, "PR diajukan");
  };
  const cancel = async () => {
    const reason = await promptDialog({
      title: "Batalkan PR ini?", description: "PR tidak diproses lagi, tetapi tetap terlihat di daftar dengan status Dibatalkan.",
      label: "Alasan (boleh dikosongkan)", placeholder: "Mis. barang sudah tersedia", required: false, destructive: true,
      confirmText: "Ya, batalkan", cancelText: "Kembali", testId: "pr-cancel-dialog",
    });
    if (reason !== null) await run("cancel", { reason: reason || null }, "PR dibatalkan");
  };

  return (
    <>
      <Button variant="outline" onClick={cancel} disabled={busy} className="text-destructive hover:text-destructive" data-testid="pr-cancel"><Ban /> Batalkan</Button>
      {draft && editPath && <Button asChild variant="outline"><Link to={editPath} data-testid="pr-edit"><Pencil /> Ubah</Link></Button>}
      {draft && <Button onClick={submit} disabled={busy} data-testid="pr-submit-draft"><Send /> Ajukan</Button>}
      {budget.dialog}
    </>
  );
}
