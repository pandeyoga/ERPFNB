/** Formulir pesanan harian (KDO/BDO/FDO): buat baru, ubah draf (`order`), atau pesan lagi (`copyFrom`).
 *
 *  Dipasang saat dibuka dan dilepas saat ditutup, jadi isinya selalu dimulai dari dokumen yang diminta. Baris yang belum
 *  lengkap ditandai dan menahan simpan (tidak dibuang diam-diam); menutup form yang sudah diisi selalu ditanyakan dulu. */
import { useEffect, useState } from "react";
import { Plus, Save, Send, Star, Trash2 } from "lucide-react";
import { toast } from "sonner";
import api, { unwrap } from "@/lib/api";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Textarea } from "@/components/ui/textarea";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import SimpleSelect from "@/components/shared/SimpleSelect";
import ItemAutocomplete from "@/components/shared/ItemAutocomplete";
import { QtyInput } from "@/components/shared/NumberInput";
import { confirmDiscard, useDirtyState, useUnsavedChanges } from "@/components/shared/UnsavedChanges";
import { cn } from "@/lib/utils";
import { fmtQty, todayJakartaISO } from "@/lib/format";
import { dailyOrderKind, isBlankLine, lineProblem } from "./dailyOrderKinds";
import ItemUnitField, { useItemUnits } from "@/portals/procurement/ItemUnitField";
import useDailyOrderBudgetBlock from "./useDailyOrderBudgetBlock";

const emptyLine = () => ({ name: "", item_id: null, qty: "", unit: "pcs", note: "" });

/** Baris dokumen tersimpan → baris formulir. */
const toFormLine = (ln) => ({
  name: ln.item_name || ln.name || "", item_id: ln.item_id || null, qty: `${ln.qty ?? ""}`, unit: ln.unit || (ln.item_id ? "" : "pcs"),
  note: ln.note || ln.notes || "",
});

function initialForm({ order, copyFrom, outlets, defaultOutletId }) {
  const src = order || copyFrom;
  const wanted = src?.outlet_id || defaultOutletId || "";
  return {
    // Toko tidak ditebak bila pilihannya lebih dari satu: salah toko = barang datang ke tempat lain
    outlet_id: order || outlets.some((o) => o.id === wanted) ? wanted : outlets.length === 1 ? outlets[0].id : "",
    request_date: order?.request_date || todayJakartaISO(),
    needed_by: order?.needed_by || "",
    notes: src?.notes || "",
    lines: src?.lines?.length ? src.lines.map(toFormLine) : [emptyLine()],
  };
}

export default function DailyOrderForm({ kind, order = null, copyFrom = null, outlets, defaultOutletId, onClose, onSaved }) {
  const meta = dailyOrderKind(kind);
  const Icon = meta.icon;
  const [form, setForm] = useState(() => initialForm({ order, copyFrom, outlets, defaultOutletId }));
  const [saving, setSaving] = useState(false);
  const [showProblems, setShowProblems] = useState(false);
  const [favorites, setFavorites] = useState([]);
  const { dirty } = useDirtyState(form);
  useUnsavedChanges(dirty);
  const budget = useDailyOrderBudgetBlock();
  const itemUnits = useItemUnits(form.lines.map((l) => l.item_id));
  /** Satuan baris; kosong pada barang terdaftar = satuan dasarnya (pilihan pertama). */
  const unitOf = (l) => l.unit || itemUnits[l.item_id]?.[0]?.unit || "pcs";

  useEffect(() => {
    if (!form.outlet_id) { setFavorites([]); return; }
    api.get(meta.favPath, { params: { outlet_id: form.outlet_id, limit: 12 } })
      .then((r) => setFavorites(unwrap(r) || []))
      .catch(() => setFavorites([]));
  }, [form.outlet_id, meta.favPath]);

  const close = async () => { if (await confirmDiscard()) onClose(); };
  const setLine = (i, patch) => setForm((f) => ({ ...f, lines: f.lines.map((l, x) => (x === i ? { ...l, ...patch } : l)) }));
  const addLine = () => setForm((f) => ({ ...f, lines: [...f.lines, emptyLine()] }));
  const removeLine = (i) => setForm((f) => ({ ...f, lines: f.lines.length > 1 ? f.lines.filter((_, x) => x !== i) : [emptyLine()] }));
  const addFavorite = (fav) => setForm((f) => {
    const line = { ...emptyLine(), name: fav.name, item_id: fav.item_id || null, qty: `${Number(fav.last_qty) || ""}`, unit: fav.unit || (fav.item_id ? "" : "pcs") };
    const blank = f.lines.findIndex(isBlankLine);
    return { ...f, lines: blank >= 0 ? f.lines.map((l, x) => (x === blank ? line : l)) : [...f.lines, line] };
  });

  const save = async (status) => {
    if (!form.outlet_id) { toast.error("Pilih outlet dulu."); return; }
    const bad = form.lines.findIndex(lineProblem);
    if (bad >= 0) {
      setShowProblems(true);
      const ln = form.lines[bad];
      toast.error(`Baris ${bad + 1}${ln.name ? ` (${ln.name})` : ""}: ${lineProblem(ln)}`);
      return;
    }
    const lines = form.lines.filter((l) => !isBlankLine(l)).map((l) => ({
      name: l.name.trim(), item_id: l.item_id || null, qty: Number(l.qty), unit: unitOf(l), note: l.note || null,
    }));
    if (!lines.length) { toast.error("Belum ada barang. Isi minimal satu barang dan jumlahnya."); return; }
    const payload = {
      outlet_id: form.outlet_id, request_date: form.request_date, needed_by: form.needed_by || null,
      notes: form.notes || null, status, lines,
    };
    setSaving(true);
    try {
      const res = order
        ? await api.put(`/outlet/daily-orders/${order.id}`, payload)
        : await api.post(meta.apiPath, payload);
      toast.success(status === "draft"
        ? "Disimpan sebagai draf. Belum dikirim, jangan lupa diajukan."
        : "Pesanan dikirim. Menunggu disetujui.");
      onSaved(unwrap(res));
    } catch (e) {
      if (await budget.handle(e, { ...payload, source: kind })) return;
      toast.error(e.response?.data?.errors?.[0]?.message || "Pesanan gagal disimpan. Periksa jaringan, lalu coba lagi.");
    } finally {
      setSaving(false);
    }
  };

  const outletOptions = outlets.map((o) => ({ value: o.id, label: o.name }));
  if (order && !outlets.some((o) => o.id === order.outlet_id)) outletOptions.push({ value: order.outlet_id, label: order.outlet_name || "Toko pesanan ini" });
  const title = order ? `Ubah ${order.doc_no || meta.doc}` : copyFrom ? `Pesan lagi (${meta.doc})` : `${meta.doc} Baru`;

  return (
    <Dialog open onOpenChange={(o) => { if (!o) close(); }}>
      <DialogContent className="glass-card max-w-2xl" data-testid={`${kind}-form-dialog`}>
        <DialogHeader>
          <DialogTitle className="flex items-center gap-2"><Icon className="h-4 w-4" /> {title}</DialogTitle>
          <DialogDescription>
            {copyFrom ? "Isi disalin dari pesanan sebelumnya. Periksa jumlahnya, lalu ajukan." : meta.description}
          </DialogDescription>
        </DialogHeader>

        <div className="grid grid-cols-2 gap-3">
          <div>
            <Label className="text-xs md:text-sm font-medium">Outlet *</Label>
            <SimpleSelect
              value={form.outlet_id}
              onValueChange={(v) => setForm((f) => ({ ...f, outlet_id: v }))}
              options={[{ value: "", label: "-- pilih --" }, ...outletOptions]}
              placeholder="-- pilih --"
              className="glass-input w-full mt-1"
              ariaLabel="Outlet"
              testId={`${kind}-form-outlet`}
            />
          </div>
          <div>
            <Label htmlFor={`${kind}-form-date-input`} className="text-xs md:text-sm font-medium">Tanggal *</Label>
            <Input
              id={`${kind}-form-date-input`} type="date" value={form.request_date}
              onChange={(e) => setForm((f) => ({ ...f, request_date: e.target.value }))}
              className="glass-input mt-1" data-testid={`${kind}-form-date`}
            />
          </div>
          <div className="col-span-2">
            <Label htmlFor={`${kind}-form-needed-input`} className="text-xs md:text-sm font-medium">Dibutuhkan pada (opsional)</Label>
            <Input
              id={`${kind}-form-needed-input`} type="date" value={form.needed_by}
              onChange={(e) => setForm((f) => ({ ...f, needed_by: e.target.value }))}
              className="glass-input mt-1"
            />
          </div>
        </div>

        {favorites.length > 0 && (
          <div>
            <div className="flex items-center gap-1.5 mb-2 text-xs md:text-sm font-medium">
              <Star className="h-3.5 w-3.5 text-amber-800 dark:text-amber-400" /> Sering dipesan (30 hari terakhir)
            </div>
            <div className="flex flex-wrap gap-2" data-testid={`${kind}-favorites`}>
              {favorites.map((fav) => (
                <Button key={fav.key} type="button" size="sm" variant="outline" onClick={() => addFavorite(fav)}
                  data-testid={`${kind}-fav-${fav.key.slice(0, 16)}`}>
                  <Plus className="h-3 w-3" /> {fav.name}
                  <span className="text-muted-foreground font-normal">{fmtQty(fav.last_qty)} {fav.unit}</span>
                </Button>
              ))}
            </div>
          </div>
        )}

        <div>
          <h3 className="text-sm md:text-base font-semibold mb-2">Barang</h3>
          {form.lines.map((ln, i) => {
            const problem = showProblems ? lineProblem(ln) : null;
            return (
              <div key={i} data-testid={`${kind}-line-${i}`}
                className={cn("grid grid-cols-12 gap-2 items-center mb-2", problem && "rounded-lg border border-destructive p-2")}>
                <div className="col-span-12 sm:col-span-7">
                  <ItemAutocomplete
                    showMarketRef
                    value={ln.name}
                    // Mengetik ulang nama = barang lain; id lama tidak boleh ikut terkirim
                    onChange={(v) => setLine(i, { name: v, item_id: null })}
                    onSelect={(it) => setLine(i, { name: it.name, item_id: it.id, unit: it.unit || "" })}
                    placeholder="Nama barang…"
                    ariaLabel={`Barang baris ${i + 1}`}
                    dataTestId={`${kind}-line-name-${i}`}
                  />
                </div>
                <QtyInput
                  value={ln.qty}
                  onValueChange={(v) => setLine(i, { qty: v })}
                  className="glass-input col-span-5 sm:col-span-2"
                  aria-label={`Jumlah baris ${i + 1}`}
                  aria-invalid={Boolean(problem)}
                  data-testid={`${kind}-line-qty-${i}`}
                />
                {/* Barang terdaftar: satuan dipilih dari yang dikenal gudang; barang baru: diketik (M-162) */}
                <div className="col-span-5 sm:col-span-2">
                  <ItemUnitField units={itemUnits[ln.item_id]} value={ln.unit} onChange={(unit) => setLine(i, { unit })}
                    ariaLabel={`Satuan baris ${i + 1}`} testId={`${kind}-line-unit-${i}`} />
                </div>
                <Button type="button" variant="ghost" size="icon" onClick={() => removeLine(i)}
                  className="col-span-2 sm:col-span-1 justify-self-center hover:bg-destructive/10 hover:text-destructive"
                  aria-label={`Hapus baris ${i + 1}`} data-testid={`${kind}-line-remove-${i}`}>
                  <Trash2 className="h-4 w-4" />
                </Button>
                {problem && (
                  <p className="col-span-12 text-xs text-destructive" role="alert" data-testid={`${kind}-line-problem-${i}`}>{problem}</p>
                )}
              </div>
            );
          })}
          <Button type="button" onClick={addLine} variant="outline" className="w-full" data-testid={`${kind}-add-line`}>
            <Plus className="h-4 w-4" /> Tambah barang
          </Button>
        </div>

        <div>
          <Label htmlFor={`${kind}-form-notes-input`} className="text-xs md:text-sm font-medium">Catatan</Label>
          <Textarea
            id={`${kind}-form-notes-input`} value={form.notes}
            onChange={(e) => setForm((f) => ({ ...f, notes: e.target.value }))}
            className="glass-input mt-1 min-h-[60px]" placeholder="Catatan tambahan (opsional)…" data-testid={`${kind}-form-notes`}
          />
        </div>

        <DialogFooter className="gap-2 sm:space-x-0">
          <Button variant="ghost" onClick={close} data-testid={`${kind}-form-cancel`}>Batal</Button>
          <Button variant="outline" onClick={() => save("draft")} disabled={saving} data-testid={`${kind}-save-draft`}>
            <Save className="h-4 w-4" /> Simpan draf
          </Button>
          <Button onClick={() => save("submitted")} disabled={saving} data-testid={`${kind}-submit`}>
            <Send className="h-4 w-4" /> Ajukan
          </Button>
        </DialogFooter>
      </DialogContent>
      {budget.dialog}
    </Dialog>
  );
}
