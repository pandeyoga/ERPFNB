/** Form penyesuaian stok (M-193): pilih jenis dulu, isi jumlah positif. Akibat tiap baris ditulis sebelum diajukan
 * ("Stok 12 kg menjadi 9 kg"); tanda plus/minus ditentukan jenisnya. */
import { useEffect, useState } from "react";
import { Plus, Trash2 } from "lucide-react";
import api, { unwrap } from "@/lib/api";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Textarea } from "@/components/ui/textarea";
import {
  Dialog, DialogContent, DialogFooter, DialogHeader, DialogTitle, DialogDescription,
} from "@/components/ui/dialog";
import SimpleSelect from "@/components/shared/SimpleSelect";
import ItemAutocomplete from "@/components/shared/ItemAutocomplete";
import QtyInput from "@/components/shared/QtyInput";
import { fmtQty, parseQty, qtyError, todayJakartaISO } from "@/lib/format";
import { useAuth } from "@/lib/auth";
import { cn } from "@/lib/utils";
import { toast } from "sonner";
import { ADJUSTMENT_TYPES } from "./adjustmentTypes";

const newLine = () => ({ item_name: "", item_id: null, qty: "", unit: "", notes: "" });
const emptyForm = (outletId = "") => ({ outlet_id: outletId, type: "", adjustment_date: todayJakartaISO(), lines: [newLine()], notes: "" });
const sameUnit = (a, b) => (a || "").trim().toLowerCase() === (b || "").trim().toLowerCase();

/** Stok toko saat ini per barang di form: { item_id: { qty, unit } }; barang yang gagal dimuat tidak ada di sini. */
function useStock(outletId, itemIds, enabled) {
  const key = [...new Set(itemIds)].sort().join(",");
  const [stock, setStock] = useState({});
  useEffect(() => { setStock({}); }, [outletId]);
  useEffect(() => {
    if (!enabled || !outletId || !key) return undefined;
    let alive = true;
    key.split(",").forEach(async (id) => {
      try {
        const row = (unwrap(await api.get("/inventory/balance", { params: { outlet_id: outletId, item_id: id } })) || [])
          .find((r) => r.item_id === id && (!r.outlet_id || r.outlet_id === outletId));
        if (alive) setStock((s) => ({ ...s, [id]: { qty: Number(row?.qty || 0), unit: row?.unit || null } }));
      } catch { /* tanpa angka stok form tetap bisa diajukan; server memeriksa saat disetujui */ }
    });
    return () => { alive = false; };
  }, [outletId, key, enabled]);
  return stock;
}

/** Kalimat akibat satu baris. `before` = stok sesudah baris-baris sebelumnya untuk barang yang sama. */
function LineEffect({ line, stock, before, direction, testId }) {
  if (!line.item_id || !stock) return null;
  const unit = stock.unit || line.unit || "";
  const qty = parseQty(line.qty);
  const convertible = !stock.unit || !line.unit || sameUnit(line.unit, stock.unit);
  let text = `Stok saat ini ${fmtQty(stock.qty)} ${unit}`;
  let short = false;
  if (direction && qty > 0) {
    const after = before + (direction === "out" ? -qty : qty);
    if (!convertible) text += `. Jumlah dalam ${line.unit} dihitung ke ${unit} bila konversinya terdaftar pada barang ini.`;
    else if (after < -1e-6) {
      short = true;
      text = `Stok hanya ${fmtQty(before)} ${unit}, kurang ${fmtQty(-after)} ${unit}. Penyesuaian ini tidak bisa disetujui sebelum stoknya cukup: periksa jumlahnya atau catat dulu penerimaan barangnya.`;
    } else text = `Stok ${fmtQty(before)} ${unit} menjadi ${fmtQty(after)} ${unit}`;
  }
  return <p className={cn("col-span-12 text-xs", short ? "text-rose-700 dark:text-rose-400" : "text-muted-foreground")} aria-live="polite" data-testid={testId}>{text}</p>;
}

export default function AdjustmentForm({ open, outlets, defaultOutletId, onClose, onSaved }) {
  const { can } = useAuth();
  const [form, setForm] = useState(() => emptyForm());
  const [saving, setSaving] = useState(false);
  useEffect(() => {
    if (open) setForm(emptyForm(defaultOutletId || (outlets?.length === 1 ? outlets[0].id : "")));   // toko tidak ditebak
  }, [open, defaultOutletId, outlets]);
  const stock = useStock(form.outlet_id, form.lines.map((l) => l.item_id).filter(Boolean), open && can("inventory.balance.read"));
  if (!open) return null;

  const type = ADJUSTMENT_TYPES.find((t) => t.value === form.type);
  const sign = type?.direction === "out" ? -1 : 1;
  const patchLine = (i, patch) => setForm((f) => ({ ...f, lines: f.lines.map((l, idx) => (idx === i ? { ...l, ...patch } : l)) }));
  // stok sebelum baris i = stok toko ± baris-baris di atasnya untuk barang yang sama
  const stockBefore = (i) => form.lines.slice(0, i).reduce((s, l) => {
    const st = stock[l.item_id];
    return l.item_id === form.lines[i].item_id && st && (!st.unit || !l.unit || sameUnit(l.unit, st.unit)) ? s + sign * (parseQty(l.qty) || 0) : s;
  }, stock[form.lines[i].item_id]?.qty || 0);

  function problem() {
    if (!form.outlet_id) return "Pilih toko dulu";
    if (!type) return "Pilih jenis penyesuaian dulu: terbuang, rusak, koreksi kurang, atau koreksi tambah";
    for (let i = 0; i < form.lines.length; i += 1) {
      const l = form.lines[i];
      if (!l.item_id) return `Baris ${i + 1}: pilih barang dari daftar`;
      if (qtyError(l.qty)) return `Baris ${i + 1}: jumlah ${l.item_name} belum benar. ${qtyError(l.qty)}`;
      if (!(parseQty(l.qty) > 0)) return `Baris ${i + 1}: isi jumlah ${l.item_name} lebih dari 0`;
    }
    return null;
  }

  async function submit() {
    const why = problem();
    if (why) { toast.error(why); return; }
    setSaving(true);
    try {
      await api.post("/inventory/adjustments", {
        outlet_id: form.outlet_id,
        adjustment_date: form.adjustment_date,
        reason: type.reason,
        direction: type.direction,
        lines: form.lines.map((l) => ({
          item_id: l.item_id, item_name: l.item_name, qty_delta: sign * parseQty(l.qty), unit: l.unit || undefined, notes: l.notes,
        })),
        notes: form.notes,
      });
      toast.success("Adjustment diajukan");
      onSaved();
    } catch (e) {
      toast.error(e.response?.data?.errors?.[0]?.message || "Gagal menyimpan adjustment");
    } finally { setSaving(false); }
  }

  return (
    <Dialog open={open} onOpenChange={(o) => !o && onClose()}>
      <DialogContent className="glass-card max-w-3xl max-h-[90vh] overflow-y-auto">
        <DialogHeader>
          <DialogTitle>Adjustment Baru</DialogTitle>
          <DialogDescription>Stok dan jurnal berubah setelah disetujui. Nilai rupiah dihitung sistem dari harga rata-rata toko.</DialogDescription>
        </DialogHeader>
        <div className="grid grid-cols-1 sm:grid-cols-3 gap-3">
          <div>
            <Label className="text-xs md:text-sm font-medium">Jenis <span className="text-destructive">*</span></Label>
            <SimpleSelect
              value={form.type}
              onValueChange={(v) => setForm((f) => ({ ...f, type: v }))}
              options={[{ value: "", label: "Pilih jenis dulu" }, ...ADJUSTMENT_TYPES]}
              placeholder="Pilih jenis dulu"
              className="glass-input w-full mt-1"
              testId="adj-reason"
              ariaLabel="Jenis penyesuaian"
            />
          </div>
          <div>
            <Label className="text-xs md:text-sm font-medium">Toko <span className="text-destructive">*</span></Label>
            <SimpleSelect
              value={form.outlet_id}
              onValueChange={(v) => setForm((f) => ({ ...f, outlet_id: v }))}
              options={[{ value: "", label: "Pilih toko" }, ...outlets.map((o) => ({ value: o.id, label: o.name }))]}
              placeholder="Pilih toko"
              className="glass-input w-full mt-1"
              testId="adj-outlet"
              ariaLabel="Toko"
            />
          </div>
          <div>
            <Label htmlFor="adj-date" className="text-xs md:text-sm font-medium">Tanggal <span className="text-destructive">*</span></Label>
            <Input id="adj-date" type="date" value={form.adjustment_date}
              onChange={(e) => setForm((f) => ({ ...f, adjustment_date: e.target.value }))}
              className="glass-input mt-1" data-testid="adj-date" />
          </div>
        </div>

        <div className="mt-3">
          <div className="flex items-center justify-between gap-2 mb-2">
            <h3 className="text-sm font-semibold">Item{" "}
              <span className="text-xs font-normal text-muted-foreground" data-testid="adj-direction-hint">
                {!type ? "(pilih jenis dulu, lalu isi jumlahnya)" : type.direction === "out" ? "(isi jumlah yang dikurangi dari stok)" : "(isi jumlah yang ditambahkan ke stok)"}
              </span>
            </h3>
            <Button onClick={() => setForm((f) => ({ ...f, lines: [...f.lines, newLine()] }))} variant="outline" size="sm" data-testid="adj-add-line">
              <Plus /> Tambah baris
            </Button>
          </div>
          {form.lines.map((ln, i) => (
            <div key={i} className="grid grid-cols-12 gap-x-2 gap-y-1 items-start mb-3">
              <div className="col-span-12 sm:col-span-6">
                <ItemAutocomplete
                  value={ln.item_name}
                  onChange={(v) => patchLine(i, { item_name: v, item_id: null })}
                  onSelect={(it) => patchLine(i, { item_name: it.name, item_id: it.id, unit: it.unit || "" })}
                  dataTestId={`adj-line-item-${i}`}
                />
              </div>
              <div className="col-span-6 sm:col-span-3">
                <QtyInput value={ln.qty} onChange={(v) => patchLine(i, { qty: v })} placeholder="Jumlah"
                  aria-label={`Jumlah baris ${i + 1}`} testId={`adj-line-qty-${i}`} />
              </div>
              <Input value={ln.unit} onChange={(e) => patchLine(i, { unit: e.target.value })} className="glass-input col-span-4 sm:col-span-2"
                placeholder="Satuan" aria-label={`Satuan baris ${i + 1}`} />
              <Button type="button" variant="ghost" size="icon" onClick={() => setForm((f) => ({ ...f, lines: f.lines.filter((_, idx) => idx !== i) }))}
                disabled={form.lines.length <= 1}
                className="col-span-2 sm:col-span-1 hover:bg-destructive/10 hover:text-destructive" aria-label={`Hapus baris ${i + 1}`} data-testid={`adj-line-remove-${i}`}>
                <Trash2 />
              </Button>
              <LineEffect line={ln} stock={stock[ln.item_id]} before={stockBefore(i)} direction={type?.direction} testId={`adj-line-effect-${i}`} />
            </div>
          ))}
        </div>

        <div>
          <Label htmlFor="adj-notes" className="text-xs md:text-sm font-medium">Catatan</Label>
          <Textarea id="adj-notes" value={form.notes} onChange={(e) => setForm((f) => ({ ...f, notes: e.target.value }))} className="glass-input mt-1 min-h-[60px]" />
        </div>

        <DialogFooter>
          <Button variant="outline" onClick={onClose}>Batal</Button>
          <Button onClick={submit} disabled={saving} data-testid="adj-save">{saving ? "Mengajukan…" : "Ajukan"}</Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
