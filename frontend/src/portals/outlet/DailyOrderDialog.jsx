/** Satu pesanan harian (KDO/BDO/FDO): isi, sudah sampai mana, dan apa yang masih bisa dilakukan.
 *
 *  `target` = { id } membuka pesanan · { kind } membuka formulir baru · null tertutup. Dari rincian pengguna bisa mengubah atau
 *  mengajukan draf, membatalkan selama belum disetujui, dan memesan ulang. Dipakai daftar pesanan dan checklist tutup harian. */
import { useCallback, useEffect, useState } from "react";
import { Copy, Pencil, Send, XCircle } from "lucide-react";
import { toast } from "sonner";
import api, { unwrap } from "@/lib/api";
import { useAuth } from "@/lib/auth";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import KeyFacts from "@/components/shared/KeyFacts";
import LoadingState from "@/components/shared/LoadingState";
import StatusPill from "@/components/shared/StatusPill";
import { promptDialog } from "@/components/shared/confirmDialog";
import { fmtDate, fmtDateTime, fmtRp } from "@/lib/format";
import { canCancelDailyOrder, dailyOrderHint, dailyOrderKind, dailyOrderLabel, lineName } from "./dailyOrderKinds";
import DailyOrderForm from "./DailyOrderForm";
import useDailyOrderBudgetBlock from "./useDailyOrderBudgetBlock";

const errorText = (e, fallback) => e.response?.data?.errors?.[0]?.message || fallback;

/** Urutan kejadian pesanan untuk "Riwayat". */
function historyOf(order) {
  return [
    order.created_at && { key: "created", at: order.created_at, text: `Dibuat${order.requester_name ? ` oleh ${order.requester_name}` : ""}` },
    order.submitted_at && { key: "submitted", at: order.submitted_at, text: "Diajukan" },
    ...(order.approval_chain || []).map((s, i) => ({
      key: `step-${i}`, at: s.at, note: s.action === "rejected" || s.note === "Approved" ? null : s.note, // alasan tolak sudah tampil di atas
      text: `${s.action === "rejected" ? "Ditolak" : "Disetujui"}${s.approver_name ? ` oleh ${s.approver_name}` : ""}`,
    })),
    order.cancelled_at && { key: "cancelled", at: order.cancelled_at, note: order.cancelled_reason, text: `Dibatalkan${order.cancelled_by_name ? ` oleh ${order.cancelled_by_name}` : ""}` },
  ].filter(Boolean);
}

function OrderDetail({ id, onClose, onChanged, onEdit, onReorder }) {
  const { can } = useAuth();
  const [order, setOrder] = useState(null);
  const [error, setError] = useState("");
  const [acting, setActing] = useState(false);
  const budget = useDailyOrderBudgetBlock();

  const load = useCallback(async () => {
    setError("");
    try {
      setOrder(unwrap(await api.get(`/outlet/daily-orders/${id}`)));
    } catch (e) {
      setError(errorText(e, "Pesanan gagal dimuat. Periksa jaringan, lalu coba lagi."));
    }
  }, [id]);
  useEffect(() => { load(); }, [load]);

  const act = async (action, body, done) => {
    setActing(true);
    try {
      await api.post(`/outlet/daily-orders/${id}/${action}`, body);
      toast.success(done);
      onChanged?.();
      await load();
    } catch (e) {
      if (!(action === "submit" && await budget.handle(e, order))) {
        toast.error(errorText(e, "Belum berhasil. Periksa jaringan, lalu coba lagi."));
        if (e.response?.status === 409) { load(); onChanged?.(); } // status berubah di tempat lain → tampilkan yang terbaru, juga di daftar
      }
    } finally {
      setActing(false);
    }
  };
  const cancel = async () => {
    const reason = await promptDialog({
      title: "Batalkan pesanan ini?", description: "Pesanan yang dibatalkan tidak diproses. Riwayatnya tetap tersimpan.",
      label: "Alasan (opsional)", placeholder: "Mis. barang masih ada", confirmText: "Batalkan pesanan", cancelText: "Kembali",
      required: false, destructive: true, testId: "daily-order-cancel-dialog",
    });
    if (reason !== null) await act("cancel", { reason: reason || null }, "Pesanan dibatalkan.");
  };

  const meta = dailyOrderKind(order?.kind);
  const allowed = order && can(meta.perm);
  const draft = order?.status === "draft";

  return (
    <Dialog open onOpenChange={(o) => { if (!o) onClose(); }}>
      <DialogContent className="glass-card max-w-2xl" data-testid="daily-order-detail">
        <DialogHeader>
          <DialogTitle className="flex items-center gap-2 flex-wrap">
            {order ? <>{order.doc_no || meta.doc} <StatusPill status={order.status} label={dailyOrderLabel(order)} /></> : "Pesanan harian"}
          </DialogTitle>
          <DialogDescription data-testid="daily-order-hint">
            {order ? dailyOrderHint(order) || meta.title : error ? "Pesanan tidak bisa dibuka." : "Memuat pesanan…"}
          </DialogDescription>
        </DialogHeader>

        {error && (
          <div className="space-y-2" role="alert">
            <p className="text-sm text-destructive" data-testid="daily-order-error">{error}</p>
            <Button variant="outline" onClick={load}>Coba lagi</Button>
          </div>
        )}
        {!order && !error && <LoadingState rows={4} />}
        {order && (
          <>
            {order.rejected_reason && (
              <div className="rounded-lg border border-destructive/40 bg-destructive/5 p-3 text-sm" data-testid="daily-order-rejected">
                <span className="font-semibold">Alasan ditolak:</span> {order.rejected_reason}
              </div>
            )}
            <KeyFacts testId="daily-order-facts" items={[
              { label: "Bagian", value: meta.name },
              { label: "Toko", value: order.outlet_name },
              { label: "Tanggal", value: fmtDate(order.request_date) },
              { label: "Dibutuhkan", value: order.needed_by ? fmtDate(order.needed_by) : "", hidden: !order.needed_by },
              { label: "Pemohon", value: order.requester_name },
              { label: "Perkiraan nominal", numeric: true, value: !order.est_total ? "Belum ada harga"
                : `${fmtRp(order.est_total)}${(order.lines || []).some((ln) => !Number(ln.unit_cost || ln.est_cost)) ? " (belum termasuk barang tanpa harga)" : ""}` },
            ]} />
            <section>
              <h3 className="text-sm font-semibold mb-1">Barang ({(order.lines || []).length})</h3>
              <ul className="divide-y divide-border/60" data-testid="daily-order-lines">
                {(order.lines || []).map((ln, i) => (
                  <li key={i} className="flex items-baseline justify-between gap-3 py-2 text-sm">
                    <span className="min-w-0">
                      {lineName(ln)}
                      {(ln.note || ln.notes) && <span className="block text-xs text-muted-foreground">{ln.note || ln.notes}</span>}
                    </span>
                    <span className="font-medium tabular-nums whitespace-nowrap">{Number(ln.qty || 0).toLocaleString("id-ID")} {ln.unit}</span>
                  </li>
                ))}
              </ul>
              {order.notes && <p className="mt-1 text-sm text-muted-foreground whitespace-pre-line">Catatan: {order.notes}</p>}
            </section>
            <section>
              <h3 className="text-sm font-semibold mb-1">Riwayat</h3>
              <ul className="space-y-1 text-sm" data-testid="daily-order-history">
                {historyOf(order).map((h) => (
                  <li key={h.key} className="flex flex-wrap items-baseline justify-between gap-x-3">
                    <span>{h.text}{h.note ? <span className="text-muted-foreground"> · {h.note}</span> : null}</span>
                    <span className="text-xs text-muted-foreground">{fmtDateTime(h.at)}</span>
                  </li>
                ))}
              </ul>
            </section>
            {allowed && (
              <DialogFooter className="gap-2 sm:space-x-0">
                {canCancelDailyOrder(order) && (
                  <Button variant="outline" className="text-destructive hover:text-destructive sm:mr-auto" onClick={cancel} disabled={acting}
                    data-testid="daily-order-cancel">
                    <XCircle className="h-4 w-4" /> Batalkan
                  </Button>
                )}
                {!draft && (
                  <Button variant="outline" onClick={() => onReorder(order)} data-testid="daily-order-reorder">
                    <Copy className="h-4 w-4" /> Pesan lagi
                  </Button>
                )}
                {draft && (
                  <>
                    <Button variant="outline" onClick={() => onEdit(order)} disabled={acting} data-testid="daily-order-edit">
                      <Pencil className="h-4 w-4" /> Ubah
                    </Button>
                    <Button onClick={() => act("submit", undefined, "Pesanan dikirim. Menunggu disetujui.")} disabled={acting} data-testid="daily-order-submit">
                      <Send className="h-4 w-4" /> Ajukan
                    </Button>
                  </>
                )}
              </DialogFooter>
            )}
          </>
        )}
      </DialogContent>
      {budget.dialog}
    </Dialog>
  );
}

export default function DailyOrderDialog({ target, outlets, defaultOutletId, onClose, onChanged }) {
  const [form, setForm] = useState(null); // { order } = ubah draf · { copyFrom } = pesan lagi
  useEffect(() => { setForm(null); }, [target]);
  if (!target) return null;
  if (form || target.kind) {
    const src = form?.order || form?.copyFrom;
    return (
      <DailyOrderForm
        key={src?.id || "baru"}
        kind={src ? src.kind : target.kind}
        order={form?.order}
        copyFrom={form?.copyFrom}
        outlets={outlets}
        defaultOutletId={defaultOutletId}
        onClose={form ? () => setForm(null) : onClose}
        onSaved={() => { onChanged?.(); onClose(); }}
      />
    );
  }
  return (
    <OrderDetail
      id={target.id}
      onClose={onClose}
      onChanged={onChanged}
      onEdit={(order) => setForm({ order })}
      onReorder={(copyFrom) => setForm({ copyFrom })}
    />
  );
}
