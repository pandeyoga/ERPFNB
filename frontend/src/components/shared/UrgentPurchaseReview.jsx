/** Rincian urgent purchase + keputusan penyetuju (UAT M-247, M-242). Dipakai di Outlet › Urgent Purchase dan Pusat
 *  Persetujuan (GM/Owner tidak bisa membuka portal Outlet).
 *
 *  Penyetuju melihat barang, foto struk, dan akun GL tiap barang. Akun terisi dari kategori barang; yang kosong dipilih di
 *  sini (dulu ditolak "Item tanpa akun GL" tanpa tempat mengisinya).
 *
 *    <UrgentPurchaseReview id={openId} onClose={…} onApproved={(doc) => …} onReject={(doc) => …} />
 */
import { useEffect, useState } from "react";
import { CheckCircle2, XCircle } from "lucide-react";
import api, { fetchAll, unwrap, unwrapError } from "@/lib/api";
import { fmtDate, fmtRp } from "@/lib/format";
import { viewerDecision } from "@/components/shared/approvalDecision";
import AsyncButton from "@/components/shared/AsyncButton";
import KeyFacts from "@/components/shared/KeyFacts";
import LoadingState from "@/components/shared/LoadingState";
import ReceiptThumb from "@/components/shared/ReceiptThumb";
import SimpleSelect from "@/components/shared/SimpleSelect";
import StatusPill from "@/components/shared/StatusPill";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { toast } from "sonner";

export default function UrgentPurchaseReview({ id, onClose, onApproved, onReject }) {
  const [up, setUp] = useState(null);
  const [error, setError] = useState("");
  const [coas, setCoas] = useState([]);
  const [picked, setPicked] = useState({});   // index barang → akun yang dipilih penyetuju
  const { canApprove: canDecide, canReject, blocked } = viewerDecision(up?.viewer);   // dihitung server (pembuat ≠ penyetuju)

  useEffect(() => {
    setUp(null); setError(""); setPicked({});
    if (!id) return undefined;
    let alive = true;
    api.get(`/outlet/urgent-purchases/${id}`, { scope: false })
      .then((r) => { if (alive) setUp(unwrap(r)); })
      .catch((e) => { if (alive) setError(unwrapError(e)); });
    return () => { alive = false; };
  }, [id]);

  useEffect(() => {
    if (!canDecide || coas.length) return;
    fetchAll("/master/chart-of-accounts")
      .then((r) => setCoas((unwrap(r) || []).filter((c) => c.is_postable && c.active)
        .sort((a, b) => String(a.code).localeCompare(String(b.code), "id", { numeric: true }))))
      .catch((e) => toast.error(`Daftar akun GL gagal dimuat: ${unwrapError(e)}`));
  }, [canDecide, coas.length]);

  const items = up?.items || [];
  const accountOf = (i) => picked[i] ?? items[i]?.account?.id ?? "";
  const missing = items.filter((_, i) => !accountOf(i)).length;

  async function approve() {
    const changed = Object.entries(picked).filter(([i, acc]) => acc && acc !== items[i]?.account?.id)
      .map(([i, acc]) => ({ index: Number(i), gl_account_id: acc }));
    try {
      const doc = unwrap(await api.post(`/outlet/urgent-purchases/${up.id}/approve`, changed.length ? { item_accounts: changed } : {}));
      toast.success(`${up.doc_no || "Urgent purchase"} disetujui ${fmtRp(up.total || 0)}. Jurnal dibuat.`);
      onApproved?.(doc || up);
    } catch (e) {
      toast.error(unwrapError(e));
    }
  }

  return (
    <Dialog open={!!id} onOpenChange={(o) => !o && onClose?.()}>
      <DialogContent className="max-w-2xl" data-testid="up-review-dialog">
        <DialogHeader>
          <DialogTitle>Urgent Purchase {up?.doc_no || ""}</DialogTitle>
          <DialogDescription>
            {canDecide ? "Periksa struk dan akun GL sebelum menyetujui. Jurnal dibuat setelah disetujui." : "Rincian pembelian mendadak."}
          </DialogDescription>
        </DialogHeader>

        {error && <p className="text-sm text-red-700 dark:text-red-400" role="alert">Rincian gagal dimuat: {error}</p>}
        {!up && !error && <LoadingState rows={4} />}
        {up && (
          <div className="space-y-4 min-w-0">
            <div className="flex items-start justify-between gap-4">
              <KeyFacts items={[
                { label: "Status", value: <StatusPill status={up.status} /> },
                { label: "Total", value: fmtRp(up.total || 0), numeric: true },
                { label: "Tanggal", value: fmtDate(up.purchase_date) },
                { label: "Toko", value: up.outlet_name },
                { label: "Vendor", value: up.vendor_text || up.vendor_name },
                { label: "Metode bayar", value: up.payment_method_name || "Tidak diisi, dicatat ke Kas di Tangan" },
                { label: "Dibayar oleh", value: up.paid_by, hidden: !up.paid_by },
                { label: "Dibuat oleh", value: up.created_by_name, hidden: !up.created_by_name },
              ]} />
              <ReceiptThumb url={up.receipt_url} label={up.doc_no || ""} testId="up-review-receipt" className="h-24 w-20 shrink-0" showEmpty />
            </div>

            <ul className="divide-y divide-border/60 border-y border-border/60">
              {items.map((it, i) => (
                <li key={i} className="py-2 grid gap-2 sm:grid-cols-2 sm:items-center" data-testid={`up-review-item-${i}`}>
                  <div className="min-w-0 text-sm">
                    <div className="font-medium">{it.name}</div>
                    <div className="text-xs text-muted-foreground tabular-nums">{it.qty} {it.unit || ""} · {fmtRp(it.total || 0)}</div>
                  </div>
                  {canDecide ? (
                    <SimpleSelect
                      value={accountOf(i)}
                      onValueChange={(v) => setPicked((p) => ({ ...p, [i]: v }))}
                      options={[{ value: "", label: "-- pilih akun GL --" }, ...coas.map((c) => ({ value: c.id, label: `${c.code} — ${c.name_id || c.name}` }))]}
                      placeholder="-- pilih akun GL --"
                      className="glass-input w-full"
                      ariaLabel={`Akun GL ${it.name}`}
                      testId={`up-review-gl-${i}`}
                    />
                  ) : (
                    <div className="text-xs text-muted-foreground sm:text-right">
                      {it.account ? `${it.account.code} — ${it.account.name}` : "Akun GL dipilih penyetuju"}
                    </div>
                  )}
                </li>
              ))}
            </ul>

            {up.notes && <p className="text-sm"><span className="text-muted-foreground">Catatan: </span>{up.notes}</p>}
            {up.forecast_guard_reason && <p className="text-sm"><span className="text-muted-foreground">Alasan melewati forecast: </span>{up.forecast_guard_reason}</p>}
            {up.rejected_reason && <p className="text-sm"><span className="text-muted-foreground">Alasan penolakan: </span>{up.rejected_reason}</p>}
            {blocked && <p className="text-sm text-amber-800 dark:text-amber-400" role="status" data-testid="up-review-blocked">{blocked}</p>}
            {canDecide && missing > 0 && (
              <p className="text-sm text-amber-800 dark:text-amber-400" role="status" data-testid="up-review-missing">
                Pilih akun GL untuk {missing} barang. Agar terisi sendiri lain kali, isi Akun GL pada kategori barang di Master Data.
              </p>
            )}
          </div>
        )}

        <DialogFooter className="gap-2">
          <Button variant="outline" onClick={onClose}>Tutup</Button>
          {canReject && onReject && (
            <Button variant="outline" onClick={() => onReject(up)} data-testid="up-review-reject"><XCircle className="h-4 w-4" /> Tolak</Button>
          )}
          {canDecide && (
            <AsyncButton onClick={approve} disabled={missing > 0} busyText="Menyetujui…" data-testid="up-review-approve">
              <CheckCircle2 className="h-4 w-4" /> Setujui {fmtRp(up.total || 0)}
            </AsyncButton>
          )}
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
