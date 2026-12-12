/** BankReconRules — aturan rekonsiliasi bank (audit 30 Nov F3d). Dibuka dari Bank Reconciliation › "Aturan".
 * Aturan = kata kunci keterangan mutasi (+ arah, rentang nominal, rekening opsional) → akun lawan. "Jalankan aturan"
 * di sesi rekonsiliasi membuat jurnal untuk baris yang belum cocok (biaya adm, bunga, dll) dan mencocokkannya.
 */
import { useCallback, useEffect, useState } from "react";
import { ListChecks, Plus, Pencil, Trash2, Power, Wand2 } from "lucide-react";
import api, { unwrap } from "@/lib/api";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Dialog, DialogContent, DialogHeader, DialogTitle, DialogDescription, DialogFooter } from "@/components/ui/dialog";
import DataTable from "@/components/shared/DataTable";
import EmptyState from "@/components/shared/EmptyState";
import StatusPill from "@/components/shared/StatusPill";
import SimpleSelect from "@/components/shared/SimpleSelect";
import RowActions from "@/components/shared/RowActions";
import { confirmDialog } from "@/components/shared/confirmDialog";
import { toast } from "sonner";
import { coaOption, errMsg, usePostableCoa } from "./cashBankShared";

const DIRECTION_OPTIONS = [
  { value: "out", label: "Uang keluar" },
  { value: "in", label: "Uang masuk" },
  { value: "any", label: "Keduanya" },
];
const DIR_LABEL = Object.fromEntries(DIRECTION_OPTIONS.map((o) => [o.value, o.label]));

function RuleForm({ open, onOpenChange, initial, onSaved }) {
  const coas = usePostableCoa();
  const [form, setForm] = useState(null);
  const [saving, setSaving] = useState(false);
  const [lastOpen, setLastOpen] = useState(false);
  if (open !== lastOpen) {
    setLastOpen(open);
    if (open) {
      setForm(initial ? { ...initial, keywords: initial.keywords_text || "", min_amount: initial.min_amount ?? "",
        max_amount: initial.max_amount ?? "", memo: initial.memo || "" }
        : { name: "", keywords: "", direction: "out", coa_id: "", min_amount: "", max_amount: "", memo: "", priority: 100 });
    }
  }
  if (!form) return null;
  const set = (k) => (v) => setForm((f) => ({ ...f, [k]: v }));
  const save = async () => {
    setSaving(true);
    const body = { name: form.name, keywords: form.keywords, direction: form.direction, coa_id: form.coa_id,
      min_amount: form.min_amount === "" ? null : Number(form.min_amount),
      max_amount: form.max_amount === "" ? null : Number(form.max_amount), memo: form.memo, priority: Number(form.priority) || 100 };
    try {
      if (initial) await api.patch(`/finance/bank-recon/rules/${initial.id}`, body);
      else await api.post("/finance/bank-recon/rules", body);
      toast.success("Aturan disimpan");
      onOpenChange(false);
      onSaved();
    } catch (e) { toast.error(errMsg(e, "Gagal menyimpan aturan")); }
    finally { setSaving(false); }
  };
  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="max-w-xl" data-testid="brr-form">
        <DialogHeader>
          <DialogTitle>{initial ? "Ubah Aturan" : "Tambah Aturan"}</DialogTitle>
          <DialogDescription>Mutasi yang keterangannya mengandung salah satu kata kunci dibukukan ke akun lawan.</DialogDescription>
        </DialogHeader>
        <div className="space-y-3">
          <div className="space-y-1.5">
            <Label htmlFor="brr-name">Nama</Label>
            <Input id="brr-name" value={form.name} onChange={(e) => set("name")(e.target.value)} data-testid="brr-name" />
          </div>
          <div className="space-y-1.5">
            <Label htmlFor="brr-keywords">Kata kunci (pisahkan dengan |)</Label>
            <Input id="brr-keywords" value={form.keywords} onChange={(e) => set("keywords")(e.target.value)}
              placeholder="biaya adm|adm bank" data-testid="brr-keywords" />
          </div>
          <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
            <div className="space-y-1.5">
              <Label htmlFor="brr-direction">Arah</Label>
              <SimpleSelect id="brr-direction" value={form.direction} onValueChange={set("direction")}
                options={DIRECTION_OPTIONS} testId="brr-direction" />
            </div>
            <div className="space-y-1.5">
              <Label htmlFor="brr-coa">Akun lawan</Label>
              <SimpleSelect id="brr-coa" value={form.coa_id} onValueChange={set("coa_id")} testId="brr-coa"
                options={[{ value: "", label: "— pilih akun —" }, ...coas.map(coaOption)]} />
            </div>
          </div>
          <div className="grid grid-cols-2 sm:grid-cols-3 gap-3">
            <div className="space-y-1.5">
              <Label htmlFor="brr-min">Nominal min.</Label>
              <Input id="brr-min" type="number" min="0" inputMode="numeric" value={form.min_amount}
                onChange={(e) => set("min_amount")(e.target.value)} data-testid="brr-min" />
            </div>
            <div className="space-y-1.5">
              <Label htmlFor="brr-max">Nominal maks.</Label>
              <Input id="brr-max" type="number" min="0" inputMode="numeric" value={form.max_amount}
                onChange={(e) => set("max_amount")(e.target.value)} data-testid="brr-max" />
            </div>
            <div className="space-y-1.5">
              <Label htmlFor="brr-priority">Prioritas</Label>
              <Input id="brr-priority" type="number" min="1" inputMode="numeric" value={form.priority}
                onChange={(e) => set("priority")(e.target.value)} data-testid="brr-priority" />
            </div>
          </div>
        </div>
        <DialogFooter>
          <Button variant="outline" onClick={() => onOpenChange(false)}>Batal</Button>
          <Button onClick={save} disabled={saving} data-testid="brr-save">Simpan</Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}

export default function BankReconRules({ open, onOpenChange }) {
  const [rows, setRows] = useState([]);
  const [loading, setLoading] = useState(false);
  const [form, setForm] = useState({ open: false, initial: null });
  const load = useCallback(async () => {
    setLoading(true);
    try { setRows(unwrap(await api.get("/finance/bank-recon/rules"))?.rules || []); }
    catch (e) { toast.error(errMsg(e, "Gagal memuat aturan")); }
    finally { setLoading(false); }
  }, []);
  useEffect(() => { if (open) load(); }, [open, load]);

  const addDefaults = async () => {
    try {
      const res = unwrap(await api.post("/finance/bank-recon/rules/defaults"));
      toast.success(res.added?.length ? `Ditambahkan: ${res.added.join(", ")}` : "Aturan bawaan sudah ada");
      load();
    } catch (e) { toast.error(errMsg(e, "Gagal menambah aturan bawaan")); }
  };
  const toggle = async (r) => {
    try { await api.patch(`/finance/bank-recon/rules/${r.id}`, { active: !r.active }); load(); }
    catch (e) { toast.error(errMsg(e, "Gagal mengubah aturan")); }
  };
  const remove = async (r) => {
    if (!(await confirmDialog({ title: `Hapus aturan ${r.name}?`, confirmText: "Hapus", destructive: true }))) return;
    try { await api.delete(`/finance/bank-recon/rules/${r.id}`); load(); }
    catch (e) { toast.error(errMsg(e, "Gagal menghapus aturan")); }
  };

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="max-w-4xl" data-testid="brr-dialog">
        <DialogHeader>
          <DialogTitle>Aturan Rekonsiliasi</DialogTitle>
          <DialogDescription>
            Mutasi tanpa pasangan (biaya administrasi, biaya transfer, bunga) dijurnal & dicocokkan otomatis lewat
            "Jalankan aturan" di sesi rekonsiliasi.
          </DialogDescription>
        </DialogHeader>
        <div className="flex gap-2 flex-wrap justify-end">
          <Button variant="outline" size="sm" onClick={addDefaults} data-testid="brr-defaults">
            <Wand2 className="h-4 w-4" />Tambah aturan bawaan
          </Button>
          <Button size="sm" onClick={() => setForm({ open: true, initial: null })} data-testid="brr-new">
            <Plus className="h-4 w-4" />Tambah Aturan
          </Button>
        </div>
        <DataTable
          rows={rows} loading={loading} rowTestIdPrefix="brr"
          columns={[
            { key: "name", label: "Nama", primary: true,
              render: (r) => (
                <div className="max-w-[240px]">
                  <div className="truncate">{r.name}</div>
                  <div className="text-xs text-muted-foreground truncate">{r.keywords_text}</div>
                </div>
              ) },
            { key: "direction", label: "Arah", hideOnMobile: true, render: (r) => DIR_LABEL[r.direction] || r.direction },
            { key: "coa", label: "Akun", render: (r) => `${r.coa_code || ""} ${r.coa_name || ""}`.trim() || "—" },
            { key: "hit_count", label: "Dipakai", numeric: true, hideOnMobile: true },
            { key: "active", label: "Status", render: (r) => <StatusPill status={r.active ? "active" : "inactive"}
              label={r.active ? "Aktif" : "Nonaktif"} /> },
          ]}
          rowAction={(r) => (
            <RowActions
              testId={`brr-actions-${r.id}`}
              primary={{ label: "Ubah", icon: Pencil, onClick: () => setForm({ open: true, initial: r }), testId: `brr-edit-${r.id}` }}
              items={[
                { label: r.active ? "Nonaktifkan" : "Aktifkan", icon: Power, onSelect: () => toggle(r), testId: `brr-toggle-${r.id}` },
                { label: "Hapus", icon: Trash2, destructive: true, onSelect: () => remove(r), testId: `brr-delete-${r.id}` },
              ]}
            />
          )}
          empty={<EmptyState icon={ListChecks} title="Belum ada aturan"
            description="Mulai dengan aturan bawaan: biaya administrasi, biaya transfer, dan bunga bank." />}
        />
        <RuleForm open={form.open} initial={form.initial} onOpenChange={(o) => setForm((f) => ({ ...f, open: o }))}
          onSaved={load} />
      </DialogContent>
    </Dialog>
  );
}
