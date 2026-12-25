/** Shared editor shell used by all 4 self-service rule editors.
 * Wraps a Sheet (default) or Dialog (compact) with header + footer +
 * scope/effective-dating fields, and slots a custom editor body.
 *
 * `rule_data` hanya berisi yang diatur di lingkup ini. Nilai lain diambil dari server (`/effective`) supaya formulir menampilkan
 * angka yang berlaku beserta asalnya tanpa menyimpannya; body memakainya lewat `form.get(key)` / `set` / `unset` (RuleField).
 */
import { useEffect, useMemo, useState } from "react";
import { CalendarIcon, Save, AlertTriangle, Eye } from "lucide-react";
import { toast } from "sonner";

import api, { unwrap, unwrapError } from "@/lib/api";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Switch } from "@/components/ui/switch";
import { Textarea } from "@/components/ui/textarea";
import { Sheet, SheetContent, SheetHeader, SheetTitle, SheetDescription } from "@/components/ui/sheet";
import {
  Dialog, DialogContent, DialogHeader, DialogTitle, DialogDescription,
} from "@/components/ui/dialog";
import { cn } from "@/lib/utils";
import LoadingState from "@/components/shared/LoadingState";
import { todayJakartaISO } from "@/lib/format";
import { RULE_LABELS, sendRule } from "./configHelpers";

/** Nilai di `rule_data` untuk kunci datar ("detektor.isian"); undefined = tidak diatur di sini. */
const read = (data, key) => key.split(".").reduce((d, k) => d?.[k], data);

function write(data, key, value) {
  const [section, name] = key.split(".");
  const next = { ...data };
  if (!name) {
    if (value === undefined) delete next[section]; else next[section] = value;
    return next;
  }
  const inner = { ...(data[section] || {}) };
  if (value === undefined) delete inner[name]; else inner[name] = value;
  if (Object.keys(inner).length) next[section] = inner; else delete next[section];
  return next;
}

export default function RuleEditorShell({
  variant = "sheet", // 'sheet' | 'dialog'
  size = "max-w-3xl",
  open,
  onClose,
  rule, // {id?, rule_type, scope_type, scope_id, rule_data, name, replaces?, ...}
  scope, // {scope_type, scope_id, name}
  onSaved,
  renderBody, // (form) => JSX
  renderPreview, // (form) => JSX
}) {
  const isEdit = !!rule?.id;
  const [name, setName] = useState(rule?.name || "");
  const [description, setDescription] = useState(rule?.description || "");
  const [active, setActive] = useState(rule?.active ?? true);
  const [effFrom, setEffFrom] = useState(rule?.effective_from || "");
  const [effTo, setEffTo] = useState(rule?.effective_to || "");
  const [ruleData, setRuleData] = useState(rule?.rule_data || {});
  const [errors, setErrors] = useState({});
  const [saving, setSaving] = useState(false);
  const [serverWarn, setServerWarn] = useState("");
  const [fields, setFields] = useState(null);   // {kunci: {above, above_source, unlimited_ok, looser_if}} dari server
  const [loadError, setLoadError] = useState("");
  const [attempt, setAttempt] = useState(0);

  // Aturan di atasnya dibaca pada tanggal aturan ini mulai berlaku (yang sudah lewat = hari ini)
  const today = todayJakartaISO();
  const onDate = effFrom > today ? effFrom : today;
  useEffect(() => {
    if (!open || !rule?.rule_type) return undefined;
    let off = false;
    setLoadError("");
    api.get("/admin/business-rules/effective", {
      params: { rule_type: rule.rule_type, scope_type: scope.scope_type, scope_id: scope.scope_id, on_date: onDate } })
      .then((r) => { if (!off) setFields(Object.fromEntries(unwrap(r).fields.map((f) => [f.field, f]))); })
      .catch((e) => { if (!off) { setFields(null); setLoadError(unwrapError(e)); } });
    return () => { off = true; };
  }, [open, rule?.rule_type, scope.scope_type, scope.scope_id, onDate, attempt]);

  const form = {
    get: (key) => {
      const mine = read(ruleData, key);
      const info = fields?.[key] || {};
      return { own: mine !== undefined, value: mine !== undefined ? mine : info.above, info };
    },
    set: (key, value) => setRuleData((d) => write(d, key, value)),
    unset: (key) => setRuleData((d) => write(d, key, undefined)),
  };

  useEffect(() => {
    if (!open) return;
    setName(rule?.name || "");
    setDescription(rule?.description || "");
    setActive(rule?.active ?? true);
    setEffFrom(rule?.effective_from || "");
    setEffTo(rule?.effective_to || "");
    setRuleData(rule?.rule_data || {});
    setErrors({});
    setServerWarn("");
  }, [open, rule]);

  const ruleTypeLabel = useMemo(
    () => RULE_LABELS[rule?.rule_type] || rule?.rule_type || "",
    [rule?.rule_type],
  );

  function validate() {
    const errs = {};
    if (!name.trim()) errs.name = "Nama wajib diisi";
    if (effFrom && effTo && effFrom > effTo) errs.effective_to = "Tanggal akhir tidak boleh sebelum tanggal mulai";
    const mine = Object.keys(fields || {}).map(form.get).filter((f) => f.own);
    if (mine.some((f) => f.value === null && !f.info.unlimited_ok)) errs.rule_data = "Ada angka yang masih kosong. Isi, atau ikuti aturan di atasnya.";
    else if (active && mine.length === 0) errs.rule_data = "Belum ada yang diubah. Ubah minimal satu isian, atau tutup formulir ini.";
    setErrors(errs);
    return Object.keys(errs).length === 0;
  }

  async function save() {
    if (!validate()) {
      toast.error("Periksa kembali isian aturan");
      return;
    }
    const payload = {
      rule_type: rule.rule_type,
      scope_type: scope.scope_type,
      scope_id: scope.scope_id,
      rule_data: ruleData,
      name,
      description,
      active,
      effective_from: effFrom || null,
      effective_to: effTo || null,
    };
    setSaving(true); setServerWarn("");
    try {
      const res = await sendRule((params) => (isEdit
        ? api.patch(`/admin/business-rules/${rule.id}`, payload, { params })
        : api.post("/admin/business-rules", payload, { params })));
      if (!res) return;
      toast.success(isEdit ? "Perubahan disimpan" : "Aturan dibuat");
      onSaved?.(unwrap(res));
    } catch (e) {
      const msg = unwrapError(e);
      setServerWarn(msg);
      toast.error(msg);
    } finally {
      setSaving(false);
    }
  }

  const Body = (
    <div className="flex flex-col gap-5 pb-3">
      {serverWarn && (
        <div className="flex items-start gap-2 rounded-lg border border-destructive/40 bg-destructive/10 px-3 py-2 text-xs">
          <AlertTriangle className="h-4 w-4 text-destructive mt-0.5 shrink-0" />
          <span data-testid="config-editor-server-warning">{serverWarn}</span>
        </div>
      )}

      {rule?.replaces && (
        <p className="rounded-lg border border-amber-500/40 bg-amber-500/10 px-3 py-2 text-xs text-amber-800 dark:text-amber-300" data-testid="config-editor-replaces">
          Aturan ini menggantikan &quot;{rule.replaces}&quot; yang sedang berlaku mulai tanggal di bawah. Isinya disalin dari sana; ubah seperlunya.
        </p>
      )}

      <section className="space-y-3">
        <div className="flex items-center justify-between gap-3">
          <h4 className="text-sm font-semibold">Identitas</h4>
          <span className="text-xs text-muted-foreground" data-testid="config-editor-scope">
            Berlaku untuk: <span className="font-medium text-foreground/80">{scope.name || scope.scope_type}</span>
          </span>
        </div>
        <div>
          <Label htmlFor="rule-name" className="text-xs md:text-sm font-medium">Nama Aturan <span className="text-destructive">*</span></Label>
          <Input
            id="rule-name"
            value={name}
            onChange={(e) => setName(e.target.value)}
            placeholder={`Contoh: ${ruleTypeLabel} ${scope.name || ""}`.trim()}
            data-testid="config-editor-name-input"
          />
          {errors.name && <p className="text-xs text-destructive mt-1">{errors.name}</p>}
        </div>
        <div>
          <Label htmlFor="rule-desc" className="text-xs md:text-sm font-medium">Deskripsi (opsional)</Label>
          <Textarea
            id="rule-desc"
            rows={2}
            value={description}
            onChange={(e) => setDescription(e.target.value)}
            placeholder="Catatan singkat untuk tim…"
            data-testid="config-editor-description-input"
          />
        </div>
      </section>

      <section className="space-y-3">
        <h4 className="text-sm font-semibold flex items-center gap-2">
          <CalendarIcon className="h-4 w-4" /> Periode Berlaku
        </h4>
        <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
          <div>
            <Label htmlFor="rule-eff-from" className="text-xs md:text-sm font-medium">Mulai</Label>
            <Input
              id="rule-eff-from"
              type="date"
              value={effFrom || ""}
              onChange={(e) => setEffFrom(e.target.value)}
              data-testid="config-editor-effective-from-input"
            />
          </div>
          <div>
            <Label htmlFor="rule-eff-to" className="text-xs md:text-sm font-medium">Berakhir</Label>
            <Input
              id="rule-eff-to"
              type="date"
              value={effTo || ""}
              onChange={(e) => setEffTo(e.target.value)}
              data-testid="config-editor-effective-to-input"
            />
            {errors.effective_to && <p className="text-xs text-destructive mt-1">{errors.effective_to}</p>}
          </div>
        </div>
        <p className="text-xs text-muted-foreground">Kosongkan untuk berlaku tanpa batas.</p>
        <div className="flex items-center gap-2 pt-1">
          <Switch
            id="rule-active"
            checked={active}
            onCheckedChange={setActive}
            data-testid="config-editor-active-switch"
          />
          <Label htmlFor="rule-active" className="text-xs md:text-sm font-medium">
            {active ? "Aktif (akan diberlakukan sesuai jadwal)" : "Diarsipkan (tidak diberlakukan)"}
          </Label>
        </div>
      </section>

      <section className="space-y-3">
        <h4 className="text-sm font-semibold">Konfigurasi {ruleTypeLabel}</h4>
        {errors.rule_data && <p className="text-xs text-destructive" data-testid="config-editor-data-error">{errors.rule_data}</p>}
        {fields ? renderBody(form) : loadError ? (
          <p className="text-xs text-destructive" data-testid="config-editor-above-error">
            Angka yang berlaku belum termuat: {loadError}{" "}
            <Button type="button" size="sm" variant="outline" onClick={() => setAttempt((n) => n + 1)}>Coba lagi</Button>
          </p>
        ) : <LoadingState rows={3} />}
      </section>

      {renderPreview && fields && (
        <section className="space-y-2" data-testid="config-editor-preview-panel">
          <h4 className="text-sm font-semibold flex items-center gap-2">
            <Eye className="h-4 w-4" /> Pratinjau
          </h4>
          <div className="rounded-xl border border-border/50 grad-aurora-soft p-3">
            {renderPreview(form)}
          </div>
        </section>
      )}
    </div>
  );

  // Footer sticky agar tombol Simpan selalu terjangkau di editor yang panjang
  const Footer = (
    <div className={cn(
      "sticky bottom-0 z-10 py-3 mt-3 flex items-center justify-between gap-2 border-t border-border/40 bg-background/95 backdrop-blur-sm",
      variant === "dialog" ? "-mx-5 px-5" : "-mx-6 px-6",
    )}>
      <div className="text-xs text-muted-foreground">
        {isEdit ? `v${rule.version || "?"} — ID: ${rule.id?.slice(0, 8)}…` : "Aturan baru"}
      </div>
      <div className="flex items-center gap-2">
        <Button variant="outline" onClick={onClose} disabled={saving} data-testid="config-editor-cancel-btn">Batal</Button>
        <Button onClick={save} disabled={saving || !fields} data-testid="config-editor-save-schedule-button">
          <Save />
          {saving ? "Menyimpan…" : (isEdit ? "Simpan Perubahan" : "Simpan & Jadwalkan")}
        </Button>
      </div>
    </div>
  );

  if (variant === "dialog") {
    return (
      <Dialog open={open} onOpenChange={(v) => !v && onClose?.()}>
        <DialogContent className={cn("glass-card pb-0", size)} data-testid="config-editor-dialog">
          <DialogHeader>
            {/* Tombol tutup bawaan Dialog sudah ada di pojok kanan atas — tombol X kedua dihapus */}
            <DialogTitle>{isEdit ? "Edit" : "Buat"} {ruleTypeLabel}</DialogTitle>
            <DialogDescription>Atur kebijakan dan periode berlaku.</DialogDescription>
          </DialogHeader>
          {Body}
          {Footer}
        </DialogContent>
      </Dialog>
    );
  }

  return (
    <Sheet open={open} onOpenChange={(v) => !v && onClose?.()}>
      <SheetContent
        side="right"
        className={cn("glass-card !w-full sm:!w-[640px] sm:!max-w-[640px] overflow-y-auto pb-0")}
        data-testid="config-editor-dialog"
      >
        <SheetHeader>
          <SheetTitle>{isEdit ? "Edit" : "Buat"} {ruleTypeLabel}</SheetTitle>
          <SheetDescription>Atur kebijakan dan periode berlaku.</SheetDescription>
        </SheetHeader>
        <div className="mt-4">
          {Body}
          {Footer}
        </div>
      </SheetContent>
    </Sheet>
  );
}
