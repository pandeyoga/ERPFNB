/** ReservationList/DepositPanel.jsx */
/**
 * Outlet Portal — Reservation Management
 * Statuses: pending, waitlist, confirmed, rescheduled, cancelled, completed, no_show
 * DP/Downpayment: amount, status, payment_method, dp_deadline, dp_reference, dp_paid_at
 */
import { useState, useEffect } from "react";
import {
  Loader2,
  Edit2,
  Banknote, CheckCheck,
} from "lucide-react";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { Dialog, DialogContent, DialogHeader, DialogTitle, DialogFooter, DialogDescription } from "@/components/ui/dialog";
import api from "@/lib/api";
import { sendMoneyOut } from "@/components/shared/lowFunds";
import { toast } from "sonner";

// ─── STATUS CONFIG ──────────────────────────────────────────────
import { DEPOSIT_CONFIG, PAYMENT_METHODS, RECEIVABLE_METHODS, dpTargetText, fmtRp, fmtDate } from "./constants";

// P4: pengembalian sebagian DP hanya untuk reservasi batal/no-show (backend FORFEIT_RES_STATUSES) dengan DP yang masih
// menjadi kewajiban (HELD) dan sudah berjurnal; sisanya dibukukan server sebagai biaya pembatalan (pendapatan lain).
const PARTIAL_REFUND_RES_STATUSES = ["cancelled", "no_show"];
const HELD_DP_STATUSES = ["paid", "refund_pending"];
const toSen = (v) => Math.round(Number(v) * 100);

function DepositPanel({ reservation, onUpdated }) {
  const [open, setOpen] = useState(false);
  const [loading, setLoading] = useState(false);
  const [form, setForm] = useState({
    deposit_status: reservation.deposit_status || "none",
    deposit_amount: reservation.deposit_amount || 0,
    dp_payment_method: reservation.dp_payment_method || "",
    dp_reference: reservation.dp_reference || "",
    dp_deadline: reservation.dp_deadline || "",
  });
  const [refundAmount, setRefundAmount] = useState(String(reservation.deposit_amount || 0));
  useEffect(() => {
    setRefundAmount(String(reservation.deposit_amount || 0));
  }, [reservation.id, reservation.deposit_amount]);

  const ds = DEPOSIT_CONFIG[reservation.deposit_status] || DEPOSIT_CONFIG.none;
  const needsDP = reservation.deposit_amount > 0;
  const heldSen = toSen(reservation.deposit_amount || 0);
  const refunding = form.deposit_status === "refunded" && HELD_DP_STATUSES.includes(reservation.deposit_status);
  // M-264: menerima DP = jurnal kas/bank → metode wajib
  const receiving = form.deposit_status === "paid" && ["none", "pending", undefined, null].includes(reservation.deposit_status);
  const methods = receiving ? RECEIVABLE_METHODS : PAYMENT_METHODS;
  const methodMissing = receiving && !methods.some(m => m.value === form.dp_payment_method);
  const canPartialRefund = refunding && PARTIAL_REFUND_RES_STATUSES.includes(reservation.status)
    && Boolean(reservation.dp_journal_entry_id);
  const refundSen = refundAmount === "" ? NaN : toSen(refundAmount);
  const refundValid = Number.isFinite(refundSen) && refundSen > 0 && refundSen <= heldSen;
  const retainedSen = refundValid ? heldSen - refundSen : 0;
  const refundedSen = toSen(reservation.dp_refund_amount ?? reservation.deposit_amount ?? 0);
  const retainedDoneSen = toSen(reservation.dp_retained_amount || 0);

  const handleSave = async () => {
    setLoading(true);
    try {
      // Idempotency-Key otomatis (route uang, lib/api.js → lib/idempotency.js)
      const body = canPartialRefund ? { ...form, refund_amount: refundSen / 100 } : form;
      const res = await sendMoneyOut((b) => api.patch(`/reservations/${reservation.id}/deposit`, b), body);
      if (!res) return;                                      // batal menulis alasan saldo kurang → formulir tetap terbuka
      toast.success("Informasi DP diperbarui");
      onUpdated(res.data?.data);
      setOpen(false);
    } catch (e) {
      toast.error(e.response?.data?.errors?.[0]?.message || "Gagal memperbarui DP");
    } finally {
      setLoading(false);
    }
  };

  return (
    <>
      <div
        className={`rounded-lg border p-3 ${
          reservation.deposit_status === "paid"   ? "bg-emerald-500/10 border-emerald-500/30" :
          ["pending", "refund_pending"].includes(reservation.deposit_status) ? "bg-amber-500/10 border-amber-500/30" :
          reservation.deposit_status === "forfeited" ? "bg-red-500/10 border-red-500/30" :
          "bg-muted/40 border-border/60"
        }`}
        data-testid="deposit-panel"
      >
        <div className="flex items-center justify-between mb-3">
          <div className="flex items-center gap-2">
            <Banknote className="h-4 w-4 text-muted-foreground" />
            <h3 className="font-semibold text-sm">Down Payment (DP)</h3>
          </div>
          <Button size="sm" variant="outline" onClick={() => setOpen(true)} data-testid="btn-update-dp">
            <Edit2 className="h-3.5 w-3.5" /> Ubah DP
          </Button>
        </div>

        <div className="grid grid-cols-2 gap-x-4 gap-y-2 text-sm">
          <div>
            <p className="text-xs text-muted-foreground">Jumlah DP</p>
            <p className="font-semibold">{needsDP ? fmtRp(reservation.deposit_amount) : "Tidak diperlukan"}</p>
          </div>
          <div>
            <p className="text-xs text-muted-foreground">Status DP</p>
            <p className={`font-semibold ${ds.color}`}>{ds.label}</p>
          </div>
          {reservation.dp_deadline && (
            <div>
              <p className="text-xs text-muted-foreground">Deadline Bayar</p>
              <p className="font-medium">{fmtDate(reservation.dp_deadline)}</p>
            </div>
          )}
          {reservation.dp_payment_method && (
            <div>
              <p className="text-xs text-muted-foreground">Metode Bayar</p>
              <p className="font-medium">{PAYMENT_METHODS.find(m => m.value === reservation.dp_payment_method)?.label || reservation.dp_payment_method}</p>
            </div>
          )}
          {reservation.dp_reference && (
            <div className="col-span-2">
              <p className="text-xs text-muted-foreground">No. Referensi / Bukti</p>
              <p className="font-medium text-xs tracking-wide">{reservation.dp_reference}</p>
            </div>
          )}
          {reservation.dp_paid_at && (
            <div className="col-span-2">
              <p className="text-xs text-muted-foreground">Waktu Pembayaran</p>
              <p className="font-medium text-xs">{fmtDate(reservation.dp_paid_at)}</p>
            </div>
          )}
          {reservation.deposit_status === "refunded" && (
            <div data-testid="dp-refunded-amount">
              <p className="text-xs text-muted-foreground">Nominal Dikembalikan</p>
              <p className="font-medium">{fmtRp(refundedSen / 100, { decimals: 2 })}</p>
            </div>
          )}
          {reservation.deposit_status === "refunded" && retainedDoneSen > 0 && (
            <div data-testid="dp-retained-amount">
              <p className="text-xs text-muted-foreground">Ditahan (Biaya Pembatalan)</p>
              <p className="font-medium">{fmtRp(retainedDoneSen / 100, { decimals: 2 })}</p>
            </div>
          )}
          {(reservation.low_funds_notes || []).map((n) => (
            <div key={n.at} className="col-span-2" data-testid="dp-low-funds">
              <p className="text-xs text-muted-foreground">Saldo kurang, dilanjutkan {n.by_name}</p>
              <p className="font-medium text-xs break-words">{n.reason}</p>
            </div>
          ))}
        </div>

        {/* Quick "Tandai Lunas" button */}
        {reservation.deposit_status === "pending" && reservation.deposit_amount > 0 && (
          <div className="mt-3 pt-3 border-t border-amber-500/30">
            <Button
              size="sm"
              className="w-full"
              onClick={() => { setForm(f => ({ ...f, deposit_status: "paid" })); setOpen(true); }}
              data-testid="btn-tandai-dp-lunas"
            >
              <CheckCheck className="h-3.5 w-3.5" /> Tandai DP Lunas
            </Button>
          </div>
        )}
      </div>

      {/* DP Update Dialog */}
      <Dialog open={open} onOpenChange={setOpen}>
        <DialogContent className="max-w-sm">
          <DialogHeader>
            <DialogTitle>Ubah Down Payment</DialogTitle>
            <DialogDescription>Perbarui informasi DP untuk reservasi {reservation.customer_name}</DialogDescription>
          </DialogHeader>
          <div className="space-y-3">
            <div className="space-y-1">
              <Label htmlFor="dp-status" className="text-xs md:text-sm font-medium">Status DP</Label>
              <Select value={form.deposit_status} onValueChange={v => setForm(f => ({ ...f, deposit_status: v }))}>
                <SelectTrigger id="dp-status" data-testid="dp-status-select">
                  <SelectValue />
                </SelectTrigger>
                <SelectContent>
                  {/* L-18: refund_pending hanya diset sistem saat reservasi ber-DP lunas dibatalkan */}
                  {Object.entries(DEPOSIT_CONFIG)
                    .filter(([k]) => k !== "refund_pending" || reservation.deposit_status === k)
                    .map(([k, v]) => (
                      <SelectItem key={k} value={k}>{v.label}</SelectItem>
                    ))}
                </SelectContent>
              </Select>
            </div>
            {refunding && (canPartialRefund ? (
              <div className="space-y-1">
                <Label htmlFor="dp-refund-amount" className="text-xs md:text-sm font-medium">Nominal dikembalikan (Rp)</Label>
                <Input id="dp-refund-amount" type="number" inputMode="decimal" min="0" step="0.01"
                  max={heldSen / 100} value={refundAmount}
                  onChange={e => setRefundAmount(e.target.value)} data-testid="dp-refund-amount-input" />
                {!refundValid ? (
                  <p className="text-xs text-red-700 dark:text-red-400" data-testid="dp-refund-amount-error">
                    Nominal harus lebih dari 0 dan tidak melebihi DP {fmtRp(heldSen / 100, { decimals: 2 })}.
                  </p>
                ) : retainedSen > 0 ? (
                  <p className="text-xs text-amber-800 dark:text-amber-400" data-testid="dp-retained-preview">
                    Ditahan sebagai biaya pembatalan: {fmtRp(retainedSen / 100, { decimals: 2 })}
                  </p>
                ) : null}
              </div>
            ) : (
              <p className="text-xs text-muted-foreground" data-testid="dp-refund-full-note">
                DP dikembalikan penuh: {fmtRp(heldSen / 100, { decimals: 2 })}.{" "}
                {PARTIAL_REFUND_RES_STATUSES.includes(reservation.status)
                  ? "DP lama tanpa jurnal penerimaan tidak bisa dikembalikan sebagian."
                  : "Pengembalian sebagian hanya untuk reservasi batal/no-show."}
              </p>
            ))}
            <div className="space-y-1">
              <Label htmlFor="dp-amount" className="text-xs md:text-sm font-medium">Jumlah DP (Rp)</Label>
              <Input id="dp-amount" type="number" value={form.deposit_amount}
                onChange={e => setForm(f => ({ ...f, deposit_amount: parseFloat(e.target.value) || 0 }))} />
            </div>
            <div className="space-y-1">
              <Label htmlFor="dp-method" className="text-xs md:text-sm font-medium">Metode pembayaran{receiving ? " *" : ""}</Label>
              <Select value={methodMissing ? "" : form.dp_payment_method || ""} onValueChange={v => setForm(f => ({ ...f, dp_payment_method: v }))}>
                <SelectTrigger id="dp-method" data-testid="dp-method-select">
                  <SelectValue placeholder="Pilih metode..." />
                </SelectTrigger>
                <SelectContent>
                  {methods.map(m => (
                    <SelectItem key={m.value} value={m.value}>{m.label}</SelectItem>
                  ))}
                </SelectContent>
              </Select>
              {receiving && (
                <p className="text-xs text-muted-foreground" data-testid="dp-method-target">
                  {methodMissing ? "Wajib dipilih: menentukan uangnya masuk ke kas atau bank." : dpTargetText(form.dp_payment_method)}
                </p>
              )}
            </div>
            <div className="space-y-1">
              <Label htmlFor="dp-reference" className="text-xs md:text-sm font-medium">No. referensi / bukti transfer</Label>
              <Input id="dp-reference" placeholder="Contoh: TRF-2026051100123"
                value={form.dp_reference || ""}
                onChange={e => setForm(f => ({ ...f, dp_reference: e.target.value }))} />
            </div>
            <div className="space-y-1">
              <Label htmlFor="dp-deadline" className="text-xs md:text-sm font-medium">Deadline bayar DP</Label>
              <Input id="dp-deadline" type="date" value={form.dp_deadline || ""}
                onChange={e => setForm(f => ({ ...f, dp_deadline: e.target.value }))} />
            </div>
          </div>
          <DialogFooter>
            <Button variant="outline" onClick={() => setOpen(false)}>Batal</Button>
            <Button onClick={handleSave} disabled={loading || methodMissing || (canPartialRefund && !refundValid)} data-testid="btn-save-dp">
              {loading && <Loader2 className="h-4 w-4 animate-spin" />} Simpan
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </>
  );
}

// ─── RESCHEDULE DIALOG ───────────────────────────────────────────
export default DepositPanel;
