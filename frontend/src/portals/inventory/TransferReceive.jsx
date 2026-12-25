/** Terima kiriman antar toko dan barang yang kurang di jalan (M-196, M-197) — dipakai halaman kiriman & layar toko. */
import { useEffect, useState } from "react";
import { AlertTriangle, Inbox, PackageSearch } from "lucide-react";
import api, { unwrap } from "@/lib/api";
import { Button } from "@/components/ui/button";
import { Label } from "@/components/ui/label";
import { Textarea } from "@/components/ui/textarea";
import {
  Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle,
} from "@/components/ui/dialog";
import QtyInput from "@/components/shared/QtyInput";
import KeyFacts from "@/components/shared/KeyFacts";
import StatusPill from "@/components/shared/StatusPill";
import { ApprovalButtons, confirmApprove, viewerDecision } from "@/components/shared/approvalDecision";
import { promptDialog } from "@/components/shared/confirmDialog";
import { fmtDateTime, fmtQty, fmtRp, parseQty } from "@/lib/format";
import { cn } from "@/lib/utils";
import { toast } from "sonner";

const errorText = (e, fallback) => e?.response?.data?.errors?.[0]?.message || fallback;

/** Satu isian jumlah per barang; `max` = paling banyak yang boleh diisi. */
function QtyRows({ rows, qtys, setQtys, testId, label }) {
  return rows.map((r, i) => (
    <div key={r.key} className="flex items-center gap-2">
      <div className="flex-1 min-w-0 text-sm">
        <span className="block break-words">{r.name}</span>
        <span className="text-xs text-muted-foreground">{label} {fmtQty(r.max)} {r.unit}</span>
      </div>
      <QtyInput className="w-28" value={qtys[i] ?? ""} onChange={(v) => setQtys((q) => q.map((x, j) => (j === i ? v : x)))}
        onFocus={(e) => e.target.select()} aria-label={`Jumlah ${r.name}`} testId={`${testId}-${i}`} />
    </div>
  ));
}

function qtyProblem(rows, numbers, over) {
  const bad = numbers.findIndex((n, i) => n === null || Number.isNaN(n) || n < 0 || n > (rows[i]?.max || 0));
  if (bad < 0) return "";
  const r = rows[bad];
  return numbers[bad] > (r?.max || 0) ? `${r.name}: ${over} (${fmtQty(r.max)} ${r.unit}).` : `${r?.name || "Barang"}: isi jumlahnya. Tulis 0 bila tidak ada.`;
}

function ReasonField({ value, onChange, note }) {
  return (
    <div>
      <Label htmlFor="trf-short-reason" className="text-sm font-medium">Kenapa kurang? <span className="text-destructive">*</span></Label>
      <Textarea id="trf-short-reason" rows={2} value={value} onChange={(e) => onChange(e.target.value)} className="glass-input mt-1"
        placeholder="Mis. 2 kg tumpah di jalan" data-testid="trf-short-reason" />
      {note && <p className="text-xs text-muted-foreground mt-1">{note}</p>}
    </div>
  );
}

/** Hitung & terima. Kurang dari yang dikirim → alasan wajib berapa pun nilainya; di atas batas menunggu manajer gudang. */
export function ReceiveDialog({ transfer, open, onClose, onDone }) {
  const [qtys, setQtys] = useState([]);
  const [reason, setReason] = useState("");
  const [busy, setBusy] = useState(false);
  const lines = transfer?.lines;
  // mulai kosong supaya barangnya benar-benar dihitung; jumlah kirimnya tertulis di sampingnya
  useEffect(() => { if (open) { setQtys((lines || []).map(() => "")); setReason(""); } }, [open, lines]);
  if (!open || !transfer) return null;
  const rows = (lines || []).map((l, i) => ({ key: i, name: l.item_name || l.item_id, unit: l.unit || "", max: Number(l.qty || 0),
    cost: Number(l.qty || 0) ? Number(l.total_cost || 0) / Number(l.qty) : 0 }));
  const numbers = qtys.map(parseQty);
  const problem = qtyProblem(rows, numbers, "melebihi yang dikirim");
  const typing = numbers.some((n, i) => n !== null && (Number.isNaN(n) || n > (rows[i]?.max || 0)));    // salah isi, bukan belum diisi
  const lost = problem ? 0 : rows.reduce((s, r, i) => s + (r.max - numbers[i]) * r.cost, 0);
  const short = !problem && rows.some((r, i) => r.max - numbers[i] > 1e-6);
  const limit = Number(transfer.shortage_limit_idr ?? 0);
  const waits = short && (limit <= 0 || lost > limit);

  async function submit() {
    setBusy(true);
    try {
      const done = unwrap(await api.post(`/inventory/transfers/${transfer.id}/receive`, {
        lines: rows.map((r, i) => ({ line_index: i, qty_received: numbers[i] })), ...(short ? { shortage_reason: reason.trim() } : {}),
      }));
      toast.success(done?.shortage_status === "awaiting_approval" ? "Barang diterima. Yang kurang menunggu keputusan manajer gudang." : "Transfer diterima");
      onDone();
    } catch (e) { toast.error(errorText(e, "Gagal menerima transfer")); } finally { setBusy(false); }
  }
  return (
    <Dialog open onOpenChange={(o) => !o && !busy && onClose()}>
      <DialogContent className="glass-card max-w-xl max-h-[90vh] overflow-y-auto" data-testid="trf-receive-dialog">
        <DialogHeader>
          <DialogTitle>Hitung & terima barang</DialogTitle>
          <DialogDescription>Hitung barangnya, lalu isi jumlah yang benar-benar sampai. Hanya yang diterima yang masuk stok toko tujuan.</DialogDescription>
        </DialogHeader>
        <div className="space-y-3">
          <QtyRows rows={rows} qtys={qtys} setQtys={setQtys} testId="trf-receive-qty" label="Dikirim" />
          {short && (
            <ReasonField value={reason} onChange={setReason}
              note={waits ? `Nilai yang kurang ${fmtRp(lost)}${limit > 0 ? `, di atas batas ${fmtRp(limit)}` : ""}: manajer gudang memutus dulu.`
                : `Nilai yang kurang ${fmtRp(lost)} dicatat sebagai kerugian.`} />
          )}
        </div>
        {problem && <p className={cn("text-xs", typing ? "text-destructive" : "text-muted-foreground")} aria-live="polite" data-testid="trf-receive-problem">{problem}</p>}
        <DialogFooter>
          <Button variant="outline" onClick={onClose} disabled={busy}>Batal</Button>
          <Button onClick={submit} disabled={busy || !!problem || (short && !reason.trim())} data-testid="trf-receive-confirm">
            <Inbox /> {busy ? "Menyimpan…" : "Terima"}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}

const SIDE_TEXT = { destination: "Ketemu di toko tujuan", origin: "Masih di toko asal" };

function FixDialog({ transfer, side, onClose, onDone }) {
  const rows = (transfer.lines || []).map((l, i) => ({ key: i, name: l.item_name || l.item_id, unit: l.unit || "", max: Number(l.qty_short || 0) }))
    .filter((r) => r.max > 0);
  const [qtys, setQtys] = useState(() => rows.map(() => 0));
  const [reason, setReason] = useState("");
  const [busy, setBusy] = useState(false);
  const numbers = qtys.map(parseQty);
  const problem = qtyProblem(rows, numbers, "melebihi yang kurang");
  const left = !problem && rows.some((r, i) => r.max - numbers[i] > 1e-6);

  async function submit() {
    setBusy(true);
    try {
      await api.post(`/inventory/transfers/${transfer.id}/shortage/fix`, {
        side, lines: rows.map((r, i) => ({ line_index: r.key, qty: numbers[i] })).filter((l) => l.qty > 0), reason: reason.trim() || null,
      });
      toast.success(left ? "Tersimpan. Sisanya menunggu keputusan manajer gudang." : "Semua barang sudah ketemu");
      onDone();
    } catch (e) { toast.error(errorText(e, "Perbaikan belum tersimpan")); } finally { setBusy(false); }
  }
  return (
    <Dialog open onOpenChange={(o) => !o && !busy && onClose()}>
      <DialogContent className="glass-card max-w-xl max-h-[90vh] overflow-y-auto" data-testid="trf-fix-dialog">
        <DialogHeader>
          <DialogTitle>{SIDE_TEXT[side]}</DialogTitle>
          <DialogDescription>Isi jumlah yang ketemu. Barangnya langsung masuk stok {side === "destination" ? transfer.to_outlet_name : transfer.from_outlet_name}.</DialogDescription>
        </DialogHeader>
        <div className="space-y-3">
          <QtyRows rows={rows} qtys={qtys} setQtys={setQtys} testId="trf-fix-qty" label="Kurang" />
          {left && <ReasonField value={reason} onChange={setReason} note="Sisa yang kurang diputus lagi oleh manajer gudang." />}
        </div>
        {problem && <p className="text-xs text-destructive" aria-live="polite">{problem}</p>}
        <DialogFooter>
          <Button variant="outline" onClick={onClose} disabled={busy}>Batal</Button>
          <Button onClick={submit} disabled={busy || !!problem || (left && !reason.trim())} data-testid="trf-fix-confirm">{busy ? "Menyimpan…" : "Simpan"}</Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}

const NOTE = {
  booked: "Nilainya tidak melewati batas, jadi langsung dicatat sebagai kerugian.",
  awaiting_approval: "Menunggu keputusan manajer gudang. Barang yang kurang belum dicatat sebagai kerugian.",
  posting: "Keputusannya sedang disimpan. Muat ulang halaman sebentar lagi.",
  approved: "Disetujui manajer gudang dan dicatat sebagai kerugian.",
  rejected: "Ditolak manajer gudang. Cari barangnya, lalu perbaiki jumlahnya di sini.",
  resolved: "Semua barang yang kurang sudah ketemu.",
};

/** Kartu barang kurang di halaman kiriman: alasan, keputusan, dan perbaikan. */
export function ShortageCard({ transfer, onChanged }) {
  const [busy, setBusy] = useState(false);
  const [fixing, setFixing] = useState(null);
  const st = transfer.shortage_status;
  if (!st) return null;
  const verdict = transfer.viewer?.shortage;
  const value = Number(transfer.shortage_value || 0);

  async function decide(action, body, done) {
    setBusy(true);
    try { await api.post(`/inventory/transfers/${transfer.id}/shortage/${action}`, body); toast.success(done); onChanged(); }
    catch (e) { toast.error(errorText(e, "Keputusan belum tersimpan")); } finally { setBusy(false); }
  }
  const approve = async () => {
    if (await confirmApprove({ label: "barang kurang", title: transfer.doc_no, outlet: `${transfer.from_outlet_name} ke ${transfer.to_outlet_name}`,
      summary: transfer.shortage_reason, amountLabel: "Nilai kurang", amount: value, effect: "Yang kurang dicatat sebagai kerugian." })) {
      await decide("approve", {}, "Barang kurang disetujui");
    }
  };
  const reject = async () => {
    const reason = await promptDialog({ title: "Tolak barang kurang ini?", description: "Pengirim dan penerima diminta mencari barangnya lalu memperbaiki jumlahnya.",
      label: "Alasan", placeholder: "Mis. cek lagi di mobil dan gudang belakang", required: true, multiline: true, destructive: true, confirmText: "Tolak", testId: "trf-short-reject-dialog" });
    if (reason != null) await decide("reject", { reason: reason.trim() }, "Ditolak. Pengirim dan penerima sudah diberi tahu.");
  };
  return (
    <section className="glass-card p-4 space-y-3" data-testid="trf-shortage-card">
      <div className="flex flex-wrap items-center gap-2">
        <h2 className="text-sm md:text-base font-semibold flex items-center gap-2 mr-auto"><AlertTriangle className="h-4 w-4" aria-hidden /> Barang kurang</h2>
        <StatusPill status={st} label={st === "booked" ? "Dicatat rugi" : st === "resolved" ? "Ketemu semua" : undefined} />
        <ApprovalButtons viewer={verdict} busy={busy} onApprove={approve} onReject={reject} prefix="trf-short" />
        {(transfer.viewer?.can_fix || []).map((side) => (
          <Button key={side} variant="outline" onClick={() => setFixing(side)} data-testid={`trf-fix-${side}`}><PackageSearch /> {SIDE_TEXT[side]}</Button>
        ))}
      </div>
      <p className="text-sm">{NOTE[st]}</p>
      <KeyFacts testId="trf-shortage-facts" items={[
        { label: "Nilai kurang", value: fmtRp(value), numeric: true },
        { label: "Alasan", value: transfer.shortage_reason },
        { label: "Diterima oleh", value: transfer.people?.received_by },
        { label: st === "rejected" ? "Ditolak oleh" : "Diputus oleh", value: transfer.people?.shortage_decided_by, hidden: !transfer.shortage_decided_at },
        { label: "Waktu keputusan", value: fmtDateTime(transfer.shortage_decided_at), hidden: !transfer.shortage_decided_at },
        { label: "Catatan manajer gudang", value: transfer.shortage_note, hidden: !transfer.shortage_note },
      ]} />
      {verdict && !verdict.can_approve && (viewerDecision(verdict).blocked || verdict.reason) && (
        <p className="text-xs text-muted-foreground">{viewerDecision(verdict).blocked || verdict.reason}</p>
      )}
      {fixing && <FixDialog transfer={transfer} side={fixing} onClose={() => setFixing(null)} onDone={() => { setFixing(null); onChanged(); }} />}
    </section>
  );
}
