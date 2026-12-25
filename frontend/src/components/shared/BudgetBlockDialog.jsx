/**
 * Pembelian toko (pesanan harian, PR, belanja mendadak, PO) ditahan anggaran: tampilkan sisanya, dan pemegang izin
 * `outlet_budget.request_increase` bisa langsung meminta tambahan.
 */
import { useState } from "react";
import { AlertCircle, X, Send } from "lucide-react";
import {
  Dialog, DialogContent, DialogHeader, DialogTitle, DialogFooter, DialogDescription,
} from "@/components/ui/dialog";
import { Button } from "@/components/ui/button";
import { MoneyInput } from "@/components/shared/NumberInput";
import { Label } from "@/components/ui/label";
import { Textarea } from "@/components/ui/textarea";
import { Badge } from "@/components/ui/badge";
import { toast } from "sonner";
import { fmtRp } from "@/lib/format";
import { useAuth } from "@/lib/auth";
import { BUCKET_COLORS, bucketLabel, submitIncreaseRequest } from "@/lib/outletBudgetApi";

/**
 * Props:
 *   open: bool
 *   onClose: fn
 *   verdict: object — from precheckPR (has bucket, pr_total, remaining, shortfall, budget_id, reason; NO_BUDGET: period_key,
 *            period_label, spent)
 *   outletId: string
 *   relatedPrId: string?
 *   storeTold: bool        — server sudah mengabari manajer toko (PO bagian pembelian)
 *   onSubmitted: fn(req)  — called after request submitted
 */
export default function BudgetBlockDialog({ open, onClose, verdict, outletId, relatedPrId, storeTold = false, onSubmitted }) {
  const { can } = useAuth();
  const mayRequest = can("outlet_budget.request_increase");
  const [amount, setAmount] = useState("");
  const [reason, setReason] = useState("");
  const [submitting, setSubmitting] = useState(false);

  // pre-fill amount with shortfall
  const shortfall = verdict?.shortfall || verdict?.pr_total || 0;
  const mode = verdict?.mode || "per_bucket";
  // Routed bucket: use effective_bucket which is "combined" in combined mode
  const bucket = verdict?.effective_bucket || verdict?.bucket || "kdo";
  const requestBucket = mode === "combined" ? "combined" : bucket;
  const reason_kind = verdict?.reason;
  const budget_id = verdict?.budget_id;

  // Bulan itu belum punya budget → yang diminta budget gabungan sebulan, bukan tambahan
  const first = reason_kind === "NO_BUDGET";
  const period = first ? verdict.period_label : verdict?.budget?.period_key;
  const canAsk = mayRequest && Boolean(first ? verdict.period_key : budget_id);

  const submit = async () => {
    const amt = parseFloat(first ? amount : amount || shortfall);
    if (!amt || amt <= 0) {
      toast.error(first ? `Isi budget yang diminta untuk ${period}` : "Jumlah harus > 0");
      return;
    }
    if (first && amt < shortfall) {
      toast.error(`Budget paling sedikit ${fmtRp(shortfall)} supaya pembelian ini bisa diajukan`);
      return;
    }
    if ((reason || "").trim().length < 10) {
      toast.error("Alasan minimal 10 karakter");
      return;
    }
    setSubmitting(true);
    try {
      const res = await submitIncreaseRequest({
        outlet_id: outletId,
        ...(first ? { budget_id: null, period_key: verdict.period_key, bucket: "combined" } : { budget_id, bucket: requestBucket }),
        requested_amount: amt,
        reason,
        related_pr_id: relatedPrId || null,
        related_pr_amount: verdict?.pr_total,
      });
      toast.success("Request terkirim ke Executive. Menunggu approval.");
      onSubmitted?.(res);
      onClose?.();
    } catch (e) {
      toast.error(e.response?.data?.errors?.[0]?.message || "Gagal kirim request");
    } finally {
      setSubmitting(false);
    }
  };

  return (
    <Dialog open={open} onOpenChange={(o) => !o && onClose?.()}>
      <DialogContent>
        <DialogHeader>
          <DialogTitle className="flex items-center gap-2">
            <AlertCircle className="h-5 w-5 text-amber-800 dark:text-amber-400" />
            {first ? "Budget toko belum ditetapkan" : "Melebihi budget toko"}
          </DialogTitle>
          <DialogDescription>
            {first
              ? `Pembelian ini ditahan karena budget toko untuk ${period} belum ditetapkan. Minta budgetnya, lalu ajukan lagi setelah disetujui.`
              : reason_kind === "BUCKET_ZERO"
                ? (mode === "combined"
                    ? "Budget gabungan periode ini 0. Ajukan permintaan budget lebih dulu."
                    : "Budget bagian ini 0 di periode berjalan. Ajukan penambahan budget lebih dulu.")
                : `Nilainya melebihi sisa budget ${bucketLabel(bucket)}. Ajukan penambahan budget, lalu kirim lagi setelah disetujui.`}
          </DialogDescription>
        </DialogHeader>

        <div className="space-y-3 text-sm">
          <div className="rounded-lg border border-amber-500/30 bg-amber-500/5 p-3 space-y-1">
            {!first && (
              <>
                <div>
                  <span className="text-muted-foreground">Mode:</span>{" "}
                  <Badge variant="outline" className={mode === "combined" ? "border-sky-500/40 text-sky-700 dark:text-sky-400" : "border-emerald-500/40 text-emerald-700 dark:text-emerald-400"}>
                    {mode === "combined" ? "Gabungan" : "Per-Bucket"}
                  </Badge>
                </div>
                <div>
                  <span className="text-muted-foreground">Budget yang terlampaui:</span>{" "}
                  <Badge variant="outline" style={{ borderColor: BUCKET_COLORS[requestBucket] }} data-testid="block-bucket">
                    {bucketLabel(requestBucket)}
                  </Badge>
                </div>
              </>
            )}
            {period && (
              <div>
                <span className="text-muted-foreground">Periode budget:</span>{" "}
                <strong data-testid="block-period">{period}</strong>{" "}
                <span className="text-xs text-muted-foreground">(saat diajukan, bukan tanggal mundur di dokumennya)</span>
              </div>
            )}
            <div>
              <span className="text-muted-foreground">{verdict?.excess ? "Kelebihan PO ini dari perkiraan PR-nya:" : "Nilai pembelian ini:"}</span>{" "}
              <strong>{fmtRp(verdict?.pr_total)}</strong>
            </div>
            {verdict?.remaining != null && (
              <div>
                <span className="text-muted-foreground">Sisa budget:</span>{" "}
                <strong>{fmtRp(verdict.remaining)}</strong>
              </div>
            )}
            {first && verdict.spent > 0 && (
              <div>
                <span className="text-muted-foreground">Sudah dibelanjakan bulan itu:</span>{" "}
                <strong>{fmtRp(verdict.spent)}</strong>
              </div>
            )}
            {!first && verdict?.shortfall != null && (
              <div>
                <span className="text-muted-foreground">Kekurangan:</span>{" "}
                <strong className="text-amber-800 dark:text-amber-400">{fmtRp(verdict.shortfall)}</strong>
              </div>
            )}
          </div>

          {canAsk ? (
            <>
              <div>
                <Label htmlFor="amt">{first ? `Budget yang diminta untuk ${period} (Rp)` : "Jumlah Penambahan (Rp)"}</Label>
                <MoneyInput
                  id="amt"
                  value={amount}
                  onValueChange={setAmount}
                  placeholder={Number(shortfall || 0).toLocaleString("id-ID")}
                  className="mt-1"
                  data-testid="block-input-amount"
                />
                <div className="text-xs text-muted-foreground mt-1">
                  {first
                    ? `Untuk seluruh pembelian toko bulan itu, paling sedikit ${fmtRp(shortfall)}${verdict.spent > 0 ? " (yang sudah dibelanjakan ditambah pembelian ini)" : ""}.`
                    : `Default = nilai kekurangan ${fmtRp(shortfall)}`}
                </div>
              </div>
              <div>
                <Label htmlFor="reason">Alasan (min 10 karakter)</Label>
                <Textarea
                  id="reason" rows={3} value={reason}
                  onChange={(e) => setReason(e.target.value)}
                  placeholder="Misal: Promo musiman, demand sayur dan daging meningkat 25%…"
                  className="mt-1"
                  data-testid="block-input-reason"
                />
              </div>
            </>
          ) : (
            <div className="text-sm text-muted-foreground" data-testid="block-no-permission">
              {storeTold
                ? "Manajer toko sudah diberi tahu untuk meminta budget. PO ini tetap draf; ajukan lagi setelah budgetnya disetujui."
                : `Hubungi manajer toko untuk meminta ${first ? "budget bulan itu" : "tambahan budget"} di menu Outlet › Budget Toko.`}
            </div>
          )}
        </div>

        <DialogFooter>
          <Button variant="outline" onClick={onClose} disabled={submitting}>
            <X className="h-4 w-4 mr-1" /> Tutup
          </Button>
          {canAsk && (
            <Button onClick={submit} disabled={submitting} className="gap-2" data-testid="block-btn-submit">
              <Send className="h-4 w-4" /> {submitting ? "Mengirim…" : "Kirim Request"}
            </Button>
          )}
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
