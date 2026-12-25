/**
 * UpdateBalanceModal — isi SALDO MENURUT BANK untuk rekening yang mutasinya tidak diunggah (M-005). Hanya pembanding: saldo
 * resmi selalu dari pembukuan. `account` = baris Cash Position; `linked_coa_id`/`outlet_id` ikut disimpan saat baru dibuat.
 * LinkAccountDialog = hubungkan saldo ketikan lama ke akun di pembukuan.
 */
import { useState } from "react";
import {
  Dialog, DialogContent, DialogHeader, DialogTitle, DialogFooter,
} from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Button } from "@/components/ui/button";
import { Textarea } from "@/components/ui/textarea";
import {
  Select, SelectContent, SelectItem, SelectTrigger, SelectValue,
} from "@/components/ui/select";
import SimpleSelect from "@/components/shared/SimpleSelect";
import { MoneyInput } from "@/components/shared/NumberInput";
import api from "@/lib/api";
import { fmtDate, fmtRp } from "@/lib/format";
import { toast } from "sonner";
import { Save } from "lucide-react";

const TYPES = [
  { v: "bank",       l: "Bank" },
  { v: "petty_cash", l: "Petty Cash" },
  { v: "ewallet",    l: "E-Wallet" },
  { v: "other",      l: "Lainnya" },
];

/** Pilihan akun kas/bank di pembukuan = baris yang tampil di Cash Position (akun yang dipakai banyak toko tampil per toko). */
const accountRows = (position) => Object.values(position?.by_type || {}).flatMap((g) => g.accounts || []);
const rowLabel = (a) => `${[a.gl_code, a.name].filter(Boolean).join(" ")} · ${a.outlet_name || "Pusat"}`;

export function LinkAccountDialog({ account, position, onClose, onSaved }) {
  const rows = accountRows(position);
  const [key, setKey] = useState("");
  const [busy, setBusy] = useState(false);

  async function save() {
    const row = rows.find((r) => r.key === key);
    if (!row) { toast.error("Pilih akun di pembukuan dulu"); return; }
    setBusy(true);
    try {
      await api.patch(`/finance/cash/accounts/${account.id}`, { linked_coa_id: row.coa_id, outlet_id: row.outlet_id });
      toast.success(`${account.name} dihubungkan ke ${row.name}`);
      onSaved?.();
    } catch (e) {
      toast.error(e?.response?.data?.errors?.[0]?.message || "Gagal menghubungkan akun");
    } finally {
      setBusy(false);
    }
  }

  return (
    <Dialog open onOpenChange={(v) => !v && onClose?.()}>
      <DialogContent className="max-w-md" data-testid="cash-link-dialog">
        <DialogHeader><DialogTitle>Hubungkan {account.name}</DialogTitle></DialogHeader>
        <div>
          <Label htmlFor="cash-link-account">Akun di pembukuan *</Label>
          <SimpleSelect id="cash-link-account" value={key} onValueChange={setKey} className="mt-1 w-full" testId="cash-link-account"
            options={[{ value: "", label: "Pilih akun" }, ...rows.map((r) => ({ value: r.key, label: rowLabel(r) }))]} />
          <p className="mt-1 text-xs text-muted-foreground">
            Akunnya belum ada di daftar? Tambahkan dulu di Kas &amp; Bank › Rekening.
          </p>
        </div>
        <DialogFooter>
          <Button variant="outline" onClick={onClose} disabled={busy}>Batal</Button>
          <Button onClick={save} disabled={busy} data-testid="cash-link-save">{busy ? "Menyimpan…" : "Hubungkan"}</Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}

export default function UpdateBalanceModal({ account, createMode = false, onClose, onSaved }) {
  const isCreate = createMode || !account;
  const [busy, setBusy] = useState(false);
  const [form, setForm] = useState(() => ({
    code: "",
    name: account?.name || "",
    type: account?.type || "bank",
    bank_name: account?.bank_name || "",
    bank_account_no: account?.bank_account_no || "",
    current_balance: "",
    opening_balance: "0",
    notes: "",
  }));

  function updateField(k, v) {
    setForm((f) => ({ ...f, [k]: v }));
  }

  async function save() {
    setBusy(true);
    try {
      if (isCreate) {
        if (!form.name.trim()) { toast.error("Nama wajib"); return; }
        if (!form.current_balance) { toast.error("Saldo menurut bank wajib diisi"); return; }
        await api.post("/finance/cash/accounts", {
          code: form.code || undefined,
          name: form.name,
          type: form.type,
          bank_name: form.bank_name || null,
          bank_account_no: form.bank_account_no || null,
          current_balance: Number(form.current_balance.toString().replace(/,/g, "")),
          opening_balance: Number((form.opening_balance || "0").toString().replace(/,/g, "")),
          notes: form.notes || null,
          linked_coa_id: account?.coa_id || null,
          outlet_id: account?.outlet_id || null,
        });
        toast.success(account ? "Saldo menurut bank disimpan" : "Saldo bank ditambahkan. Hubungkan ke akun di pembukuan supaya bisa dibandingkan.");
      } else {
        const balance = Number(form.current_balance.toString().replace(/,/g, ""));
        if (Number.isNaN(balance)) { toast.error("Saldo invalid"); return; }
        await api.post(`/finance/cash/accounts/${account.id}/balance`, {
          balance,
          source: "manual",
          notes: form.notes || null,
        });
        toast.success("Saldo menurut bank diperbarui");
      }
      onSaved?.();
    } catch (e) {
      toast.error(e?.response?.data?.errors?.[0]?.message || "Gagal simpan");
    } finally {
      setBusy(false);
    }
  }

  return (
    <Dialog open onOpenChange={(v) => !v && onClose?.()}>
      <DialogContent className="max-w-md" data-testid="cash-modal">
        <DialogHeader>
          <DialogTitle>
            {account ? `Saldo menurut bank — ${account.name}` : "Tambah saldo bank"}
          </DialogTitle>
        </DialogHeader>

        <div className="text-xs text-muted-foreground mb-3" data-testid="cash-modal-last-balance">
          Isi saldo yang tampil di aplikasi bank hari ini. Angka ini hanya pembanding; saldo resmi tetap dari pembukuan.
          {account?.bank_compare && (
            <> Terakhir diisi <span className="font-semibold tabular-nums">{fmtRp(account.bank_compare.balance)}</span> per {fmtDate(account.bank_compare.date)}.</>
          )}
        </div>

        <div className="space-y-3">
          {isCreate && !account && (
            <>
              <div className="grid grid-cols-2 gap-3">
                <div>
                  <Label htmlFor="cash-code">Kode (opsional)</Label>
                  <Input id="cash-code" value={form.code} onChange={(e) => updateField("code", e.target.value)} placeholder="auto" data-testid="cash-modal-code" />
                </div>
                <div>
                  <Label htmlFor="cash-type">Tipe *</Label>
                  <Select value={form.type} onValueChange={(v) => updateField("type", v)}>
                    <SelectTrigger id="cash-type" data-testid="cash-modal-type"><SelectValue /></SelectTrigger>
                    <SelectContent>
                      {TYPES.map((t) => <SelectItem key={t.v} value={t.v}>{t.l}</SelectItem>)}
                    </SelectContent>
                  </Select>
                </div>
              </div>
              <div>
                <Label htmlFor="cash-name">Nama Akun *</Label>
                <Input id="cash-name" value={form.name} onChange={(e) => updateField("name", e.target.value)} placeholder="BCA Operasional" data-testid="cash-modal-name" />
              </div>
              {form.type === "bank" && (
                <div className="grid grid-cols-2 gap-3">
                  <div>
                    <Label htmlFor="cash-bank-name">Bank</Label>
                    <Input id="cash-bank-name" value={form.bank_name} onChange={(e) => updateField("bank_name", e.target.value)} placeholder="BCA" data-testid="cash-modal-bank-name" />
                  </div>
                  <div>
                    <Label htmlFor="cash-bank-no">No. Rekening</Label>
                    <Input id="cash-bank-no" value={form.bank_account_no} onChange={(e) => updateField("bank_account_no", e.target.value)} data-testid="cash-modal-bank-account-no" />
                  </div>
                </div>
              )}
              <div>
                <Label htmlFor="cash-opening">Saldo pembukaan</Label>
                <MoneyInput id="cash-opening" value={form.opening_balance} onValueChange={(v) => updateField("opening_balance", v)} data-testid="cash-modal-opening-balance" />
                <p className="mt-1 text-xs text-muted-foreground">Saldo pada awal pencatatan (untuk riwayat). Kosongkan bila sama dengan 0.</p>
              </div>
            </>
          )}

          <div>
            <Label htmlFor="cash-current">Saldo menurut bank *</Label>
            <MoneyInput id="cash-current" value={form.current_balance} onValueChange={(v) => updateField("current_balance", v)} data-testid="cash-modal-current-balance" />
          </div>

          <div>
            <Label htmlFor="cash-notes">Catatan (opsional)</Label>
            <Textarea id="cash-notes" value={form.notes} onChange={(e) => updateField("notes", e.target.value)} rows={2} data-testid="cash-modal-notes" />
          </div>
        </div>

        <DialogFooter>
          <Button variant="outline" onClick={onClose} disabled={busy} data-testid="cash-modal-cancel">
            Batal
          </Button>
          <Button onClick={save} disabled={busy} data-testid="cash-modal-save">
            <Save /> {busy ? "Menyimpan…" : "Simpan"}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
