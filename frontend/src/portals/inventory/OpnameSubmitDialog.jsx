/** Ringkasan sebelum opname dibukukan (M-189): berapa barang dihitung, nilai selisih, per tanggal berapa dicatat (M-030),
 * barang yang keluar-masuk sesudah dihitung, dan barang yang hitungannya jauh dari stok sistem. Tiap barang jauh dicentang
 * satu per satu; angkanya dari server (`submit-preview`) terhadap stok saat dihitung. */
import { useEffect, useState } from "react";
import { AlertTriangle } from "lucide-react";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import {
  Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle,
} from "@/components/ui/dialog";
import { fmtDate, fmtQty, fmtRp, periodLabel } from "@/lib/format";
import { signedQty } from "./adjustmentTypes";

export default function OpnameSubmitDialog({ preview, busy, onClose, onConfirm, onIncludeMoved }) {
  const [sure, setSure] = useState({});
  useEffect(() => { setSure({}); }, [preview]);
  if (!preview) return null;
  const { counted_items: counted, total_items: total, gain_value: gain, loss_value: loss, net_value: net, large,
    needs_approval: waits, abs_value: size, approval_limit_idr: limit, unpriced = [], pending_waste: waste = [],
    book_date: bookDate, counted_on: countedOn, period, today, late_items: lateItems = 0, late_value: lateValue = 0, moved = [],
    price_fix_value: priceFix = 0, partial_batches: partial = [] } = preview;
  const left = total - counted - partial.length;
  const pending = large.filter((r) => !sure[r.item_id]).length + partial.filter((r) => !sure[`batch:${r.item_id}`]).length;
  const later = waits ? "pada hari disahkan" : `per ${fmtDate(today)}`;
  return (
    <Dialog open onOpenChange={(o) => !o && !busy && onClose()}>
      <DialogContent className="glass-card max-w-2xl max-h-[90vh] overflow-y-auto" data-testid="opn-submit-dialog">
        <DialogHeader>
          <DialogTitle>Ajukan opname?</DialogTitle>
          <DialogDescription>
            <b className="text-foreground">{counted} dari {total} barang dihitung, selisih {fmtRp(net)}</b>
            {gain > 0 && loss > 0 && <> (lebih {fmtRp(gain)}, kurang {fmtRp(loss)})</>}.
            {" "}{waits
              ? "Hitungan tidak bisa diubah selama menunggu disahkan."
              : "Selisih langsung dibukukan ke stok dan jurnal, dan hitungan tidak bisa diubah lagi."}
          </DialogDescription>
        </DialogHeader>
        {bookDate && (
          <div className="text-sm space-y-1" data-testid="opn-submit-booking">
            <p><b>Selisihnya dicatat per {fmtDate(bookDate)}</b> (periode {periodLabel(period)}{countedOn && countedOn !== bookDate ? `, dihitung ${fmtDate(countedOn)}` : ""}).</p>
            {lateItems > 0 && (
              <p className="text-muted-foreground" data-testid="opn-submit-late">
                Kecuali kekurangan {fmtRp(lateValue)} dari {lateItems} barang, yang dicatat {later}: per
                {" "}{fmtDate(bookDate)} stoknya belum sebanyak itu, jadi pasti habis sesudahnya.
              </p>
            )}
            {priceFix !== 0 && (
              <p className="text-muted-foreground" data-testid="opn-submit-price-fix">
                Koreksi harga {fmtRp(Math.abs(priceFix))} {priceFix > 0 ? "menambah" : "mengurangi"} HPP, dicatat {later}: barang yang keluar
                sesudah {fmtDate(bookDate)} telanjur dinilai dengan harga campuran.
              </p>
            )}
          </div>
        )}
        {waits && (
          <p className="text-sm rounded-lg border border-amber-500/40 bg-amber-500/10 p-3" data-testid="opn-submit-waits">
            Besar selisih (lebih + kurang) <b>{fmtRp(size)}</b>{limit > 0 ? <>, di atas batas {fmtRp(limit)}</> : null}. Menunggu disahkan
            manajer gudang atau keuangan. <b>Stok belum berubah sampai disahkan.</b>
          </p>
        )}
        {waste.length > 0 && (
          <p className="text-sm text-amber-800 dark:text-amber-400" data-testid="opn-submit-waste">
            {waste.slice(0, 5).join(", ")} punya penyesuaian stok atau catatan barang terbuang yang belum disahkan. Minta disahkan dulu
            lewat Pusat Persetujuan supaya tidak ikut tampak sebagai selisih.
          </p>
        )}
        {unpriced.length > 0 && (
          <p className="text-sm text-muted-foreground" data-testid="opn-submit-unpriced">
            {unpriced.slice(0, 5).join(", ")} belum punya harga, jadi selisihnya dihitung Rp 0.
          </p>
        )}
        {left > 0 && (
          <p className="text-sm rounded-lg border border-amber-500/40 bg-amber-500/10 p-3" data-testid="opn-submit-uncounted">
            <b>{left} barang belum dihitung.</b> Jumlahnya dianggap sama dengan catatan, jadi stoknya tidak berubah. Pilih
            {" "}<b>Periksa lagi</b> bila masih ada yang harus dihitung.
          </p>
        )}
        {partial.length > 0 && (
          <section aria-labelledby="opn-partial-title" data-testid="opn-submit-partial">
            <h3 id="opn-partial-title" className="text-sm font-semibold flex items-center gap-1.5 text-amber-800 dark:text-amber-400">
              <AlertTriangle className="h-4 w-4" aria-hidden /> {partial.length} barang baru dihitung sebagian batchnya
            </h3>
            <p className="text-xs text-muted-foreground mt-0.5">
              Batch yang kosong dianggap sama dengan catatan, dan barangnya belum dihitung selesai. Isi 0 bila batchnya sudah habis. Centang bila memang
              tidak dihitung sekarang.
            </p>
            <ul className="mt-2 divide-y divide-border/50 border-y border-border/50">
              {partial.map((r) => (
                <li key={r.item_id}>
                  <label className="flex items-start gap-3 py-2 cursor-pointer text-sm">
                    <Checkbox className="mt-0.5" checked={!!sure[`batch:${r.item_id}`]} disabled={busy}
                      onCheckedChange={(v) => setSure((s) => ({ ...s, [`batch:${r.item_id}`]: v === true }))}
                      aria-label={`Batch ${r.item_name} yang lain tidak dihitung sekarang`} data-testid={`opn-partial-${r.item_id}`} />
                    <span className="min-w-0 flex-1">
                      <span className="font-medium">{r.item_name}: {r.missing} dari {r.total} batch belum dihitung</span>
                      <span className="block text-xs text-muted-foreground tabular-nums">
                        {r.batches.map((b) => `${b.batch_no || "Tanpa nomor"}${b.expiry_date ? ` (exp ${fmtDate(b.expiry_date)})` : ""}, catatan ${fmtQty(b.system_qty)} ${r.unit || ""}`.trim()).join("; ")}
                      </span>
                    </span>
                  </label>
                </li>
              ))}
            </ul>
          </section>
        )}
        {moved.length > 0 && (
          <section aria-labelledby="opn-moved-title" data-testid="opn-submit-moved">
            <h3 id="opn-moved-title" className="text-sm font-semibold">{moved.length} barang tercatat keluar atau masuk sesudah dihitung</h3>
            <p className="text-xs text-muted-foreground mt-0.5">
              Tidak dianggap selisih. Pilih <b>Sudah ikut terhitung</b> bila waktu menghitung barangnya memang sudah datang atau sudah diambil.
            </p>
            <ul className="mt-2 max-h-48 overflow-y-auto divide-y divide-border/50 border-y border-border/50">
              {moved.map((r) => (
                <li key={r.item_id} className="flex items-center gap-3 py-1.5 text-sm">
                  <span className="min-w-0 flex-1"><span className="font-medium">{r.item_name}</span> <span className="tabular-nums">{signedQty(r.qty)} {r.unit || ""}</span></span>
                  <Button size="sm" variant="outline" disabled={busy} onClick={() => onIncludeMoved(r.item_id)}
                    aria-label={`${r.item_name} sudah ikut terhitung`} data-testid={`opn-moved-${r.item_id}`}>Sudah ikut terhitung</Button>
                </li>
              ))}
            </ul>
          </section>
        )}
        {large.length > 0 && (
          <section aria-labelledby="opn-large-title">
            <h3 id="opn-large-title" className="text-sm font-semibold flex items-center gap-1.5 text-amber-800 dark:text-amber-400">
              <AlertTriangle className="h-4 w-4" aria-hidden /> {large.length} hitungan jauh dari stok sistem
            </h3>
            <p className="text-xs text-muted-foreground mt-0.5">Periksa letak komanya. Centang bila hitungannya memang benar, atau kembali untuk membetulkan.</p>
            <ul className="mt-2 divide-y divide-border/50 border-y border-border/50">
              {large.map((r) => (
                <li key={r.item_id}>
                  <label className="flex items-start gap-3 py-2 cursor-pointer">
                    <Checkbox className="mt-0.5" checked={!!sure[r.item_id]} disabled={busy}
                      onCheckedChange={(v) => setSure((s) => ({ ...s, [r.item_id]: v === true }))}
                      aria-label={`Hitungan ${r.item_name} benar`} data-testid={`opn-large-${r.item_id}`} />
                    <span className="min-w-0 flex-1 text-sm">
                      <span className="font-medium">{r.item_name}</span>
                      <span className="block text-xs text-muted-foreground tabular-nums">
                        Stok sistem {fmtQty(r.system_qty)} {r.unit || ""}, hitungan <b className="text-foreground">{fmtQty(r.counted_qty)} {r.unit || ""}</b>
                      </span>
                    </span>
                    <span className="text-right text-sm tabular-nums whitespace-nowrap">
                      <span className="font-semibold">{signedQty(r.variance)} {r.unit || ""}</span>
                      <span className="block text-xs text-muted-foreground">{fmtRp(r.variance_value)}</span>
                    </span>
                  </label>
                </li>
              ))}
            </ul>
          </section>
        )}
        <DialogFooter className="items-center">
          {pending > 0 && <span className="text-xs text-muted-foreground sm:mr-auto">{pending} barang belum dicentang</span>}
          <Button variant="outline" onClick={onClose} disabled={busy} data-testid="opn-submit-cancel">Periksa lagi</Button>
          <Button onClick={() => onConfirm([...new Set([...large, ...partial].map((r) => r.item_id))])} disabled={busy || pending > 0} data-testid="opn-submit-confirm">
            {busy ? "Mengajukan…" : waits === false ? "Bukukan opname" : "Ajukan opname"}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
