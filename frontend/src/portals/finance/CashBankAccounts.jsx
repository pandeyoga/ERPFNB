/** CashBankAccounts — Kas & Bank › Rekening (/finance/cash-bank?tab=accounts).
 *
 * Audit 30 Nov F3a: rekening kas, kas kecil, bank & e-wallet; tiap rekening wajib tertaut ke akun COA aset sehingga
 * saldo buku = saldo jurnal akun itu. Dipakai voucher BKM/BKK/BBM/BBK, pemindahan dana, payment & rekonsiliasi bank.
 */
import { useMemo, useState } from "react";
import { Landmark, Plus, Pencil, Wallet, Banknote } from "lucide-react";
import api from "@/lib/api";
import { useAuth } from "@/lib/auth";
import { permitted } from "@/lib/portalGate";
import { fmtDate, fmtRp } from "@/lib/format";
import useOutletScope from "@/hooks/useOutletScope";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Dialog, DialogContent, DialogHeader, DialogTitle, DialogDescription, DialogFooter } from "@/components/ui/dialog";
import PageHeader from "@/components/shared/PageHeader";
import DataTable from "@/components/shared/DataTable";
import EmptyState from "@/components/shared/EmptyState";
import StatusPill from "@/components/shared/StatusPill";
import CompactStatCard from "@/components/shared/CompactStatCard";
import SimpleSelect from "@/components/shared/SimpleSelect";
import { toast } from "sonner";
import { confirmDialog } from "@/components/shared/confirmDialog";
import { ACCOUNT_TYPE_OPTIONS, activeOnly, cashLikeCoas, coaOption, errMsg, sumBookBalance, useCashAccounts, usePostableCoa } from "./cashBankShared";

const EMPTY = { code: "", name: "", type: "bank", bank: "", account_number: "", account_holder: "", gl_account_id: "",
  outlet_id: "", active: true };

function AccountDialog({ open, onOpenChange, initial, onSaved }) {
  const [form, setForm] = useState(EMPTY);
  const [saving, setSaving] = useState(false);
  const assetCoas = usePostableCoa(["asset"]);
  const { scopedOutlets: outlets } = useOutletScope("", { form: true });
  const isEdit = Boolean(initial?.id);
  const set = (k) => (v) => setForm((f) => ({ ...f, [k]: v }));

  // isi ulang tiap kali dialog dibuka
  const [lastOpen, setLastOpen] = useState(false);
  if (open !== lastOpen) {
    setLastOpen(open);
    if (open) setForm({ ...EMPTY, ...(initial || {}), outlet_id: initial?.outlet_id || "" });
  }

  const needsNumber = form.type === "bank" || form.type === "ewallet";
  const submit = async () => {
    if (!form.code.trim() || !form.name.trim()) return toast.error("Isi kode dan nama rekening");
    if (!form.gl_account_id) return toast.error("Pilih akun COA");
    if (needsNumber && !String(form.account_number || "").trim()) return toast.error("Isi no. rekening");
    // jurnal lama tidak ikut pindah: saldo buku rekening akan berubah menjadi saldo akun yang baru
    if (isEdit && initial.gl_account_id && initial.gl_account_id !== form.gl_account_id && initial.has_journal
      && !(await confirmDialog({ title: "Ganti akun COA rekening ini?", testId: "cb-account-gl-change",
        description: `Akun ${initial.gl_account_code || "lama"} sudah berjurnal dengan saldo ${fmtRp(initial.balance)}. Jurnal itu tetap di akun lama `
          + "dan tidak ikut pindah; saldo rekening ini akan mengikuti akun baru. Pindahkan sisa saldonya lewat jurnal bila perlu.",
        confirmText: "Ganti akun" }))) return undefined;
    setSaving(true);
    const body = {
      code: form.code.trim(), name: form.name.trim(), type: form.type, bank: form.bank || null,
      account_number: form.account_number || null, account_holder: form.account_holder || null,
      gl_account_id: form.gl_account_id, outlet_id: form.outlet_id || null, active: form.active !== false,
    };
    try {
      if (isEdit) await api.patch(`/finance/cash-bank/accounts/${initial.id}`, body);
      else await api.post("/finance/cash-bank/accounts", body);
      toast.success(isEdit ? "Rekening diperbarui" : "Rekening ditambahkan");
      onOpenChange(false);
      onSaved();
    } catch (e) { toast.error(errMsg(e, "Gagal menyimpan rekening")); }
    finally { setSaving(false); }
  };

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="max-w-lg" data-testid="cb-account-dialog">
        <DialogHeader>
          <DialogTitle>{isEdit ? "Ubah Rekening" : "Tambah Rekening"}</DialogTitle>
          <DialogDescription>Saldo buku rekening diambil dari jurnal akun COA yang ditautkan.</DialogDescription>
        </DialogHeader>
        <div className="space-y-3">
          <div className="grid grid-cols-2 gap-3">
            <div className="space-y-1.5">
              <Label htmlFor="cb-acc-code">Kode</Label>
              <Input id="cb-acc-code" value={form.code} onChange={(e) => set("code")(e.target.value)}
                placeholder="BCA-OPS" data-testid="cb-account-code" />
            </div>
            <div className="space-y-1.5">
              <Label htmlFor="cb-acc-type">Jenis</Label>
              <SimpleSelect id="cb-acc-type" value={form.type} onValueChange={set("type")} options={ACCOUNT_TYPE_OPTIONS}
                testId="cb-account-type" />
            </div>
          </div>
          <div className="space-y-1.5">
            <Label htmlFor="cb-acc-name">Nama Rekening</Label>
            <Input id="cb-acc-name" value={form.name} onChange={(e) => set("name")(e.target.value)}
              placeholder="BCA Operasional" data-testid="cb-account-name" />
          </div>
          {needsNumber && (
            <div className="grid grid-cols-2 gap-3">
              <div className="space-y-1.5">
                <Label htmlFor="cb-acc-bank">{form.type === "ewallet" ? "Penyedia" : "Bank"}</Label>
                <Input id="cb-acc-bank" value={form.bank || ""} onChange={(e) => set("bank")(e.target.value)}
                  placeholder={form.type === "ewallet" ? "GoPay / OVO" : "BCA"} data-testid="cb-account-bank" />
              </div>
              <div className="space-y-1.5">
                <Label htmlFor="cb-acc-number">No. Rekening</Label>
                <Input id="cb-acc-number" value={form.account_number || ""} inputMode="numeric"
                  onChange={(e) => set("account_number")(e.target.value)} data-testid="cb-account-number" />
              </div>
            </div>
          )}
          {needsNumber && (
            <div className="space-y-1.5">
              <Label htmlFor="cb-acc-holder">Atas Nama</Label>
              <Input id="cb-acc-holder" value={form.account_holder || ""}
                onChange={(e) => set("account_holder")(e.target.value)} data-testid="cb-account-holder" />
            </div>
          )}
          <div className="space-y-1.5">
            <Label htmlFor="cb-acc-gl">Akun COA (kas/bank)</Label>
            <SimpleSelect id="cb-acc-gl" value={form.gl_account_id} onValueChange={set("gl_account_id")}
              options={[{ value: "", label: "— pilih akun —" }, ...cashLikeCoas(assetCoas, initial?.gl_account_id).map(coaOption)]} testId="cb-account-gl" />
            <p className="text-xs text-muted-foreground">
              Satu akun untuk satu rekening bank. Belum ada akunnya? Buat dulu di Master Data › COA dengan tipe Asset dan kode berawalan 11.
            </p>
          </div>
          <div className="grid grid-cols-2 gap-3">
            <div className="space-y-1.5">
              <Label htmlFor="cb-acc-outlet">Toko</Label>
              <SimpleSelect id="cb-acc-outlet" value={form.outlet_id} onValueChange={set("outlet_id")}
                options={[{ value: "", label: "Pusat (Group)" }, ...(outlets || []).map((o) => ({ value: o.id, label: o.name }))]}
                testId="cb-account-outlet" />
            </div>
            {isEdit && (
              <div className="space-y-1.5">
                <Label htmlFor="cb-acc-active">Status</Label>
                <SimpleSelect id="cb-acc-active" value={form.active === false ? "no" : "yes"}
                  onValueChange={(v) => set("active")(v === "yes")}
                  options={[{ value: "yes", label: "Aktif" }, { value: "no", label: "Nonaktif" }]} testId="cb-account-active" />
              </div>
            )}
          </div>
        </div>
        <DialogFooter>
          <Button variant="outline" onClick={() => onOpenChange(false)}>Batal</Button>
          <Button onClick={submit} disabled={saving} data-testid="cb-account-save">Simpan</Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}

export default function CashBankAccounts() {
  const { user } = useAuth();
  const canManage = permitted(user, "finance.cash_bank.manage");
  const { accounts, loading, reload } = useCashAccounts({ includeInactive: true, compareBank: true });
  const [dialog, setDialog] = useState({ open: false, initial: null });

  const totals = useMemo(() => {
    const act = accounts.filter((a) => a.active !== false || a.balance);      // rekening nonaktif yang masih bersaldo ikut
    const cash = sumBookBalance(act.filter((a) => a.type === "cash" || a.type === "petty_cash"));
    const all = sumBookBalance(act);
    return { all, cash, bank: all - cash, count: act.length };
  }, [accounts]);
  // rekening aktif lain dengan akun GL yang sama: saldonya saldo gabungan, bukan milik rekening ini saja
  const sharedWith = useMemo(() => {
    const act = activeOnly(accounts);
    return Object.fromEntries(act.filter((a) => a.gl_account_id).map((a) => [a.id,
      act.filter((b) => b.id !== a.id && b.gl_account_id === a.gl_account_id).map((b) => b.code)]).filter(([, codes]) => codes.length));
  }, [accounts]);

  const columns = useMemo(() => [
    { key: "code", label: "Kode", sortable: true, nowrap: true },
    { key: "name", label: "Rekening", primary: true, sortable: true,
      render: (a) => (
        <div>
          <div>{a.name}</div>
          {(a.bank || a.account_number) && (
            <div className="text-xs text-muted-foreground">{[a.bank, a.account_number].filter(Boolean).join(" · ")}</div>
          )}
        </div>
      ) },
    { key: "type_label", label: "Jenis" },
    { key: "gl_account_code", label: "Akun COA", hideOnMobile: true,
      render: (a) => (a.gl_account_id
        ? `${a.gl_account_code || ""} ${a.gl_account_name || ""}`.trim()
        : <span className="text-amber-800 dark:text-amber-400">Belum ditautkan</span>) },
    { key: "outlet_name", label: "Toko", hideOnMobile: true, render: (a) => a.outlet_name || "Pusat" },
    { key: "balance", label: "Saldo Buku", numeric: true, sortable: true,
      render: (a) => (a.balance == null ? "—" : (
        <div>
          <div>{fmtRp(a.balance)}</div>
          {sharedWith[a.id] && (
            <div className="text-xs text-amber-800 dark:text-amber-400" data-testid={`cb-account-shared-${a.code}`}>
              Gabungan dengan {sharedWith[a.id].join(", ")}
            </div>
          )}
        </div>
      )) },
    { key: "bank_compare", label: "Menurut bank", numeric: true,
      render: (a) => (!a.bank_compare ? "—" : (
        <div data-testid={`cb-account-bank-${a.code}`}>
          <div>{fmtRp(a.bank_compare.balance)}</div>
          <div className="text-xs text-muted-foreground">{a.bank_compare.date ? `per ${fmtDate(a.bank_compare.date)}` : ""}</div>
          {!!a.bank_compare.difference && <div className="text-xs text-amber-800 dark:text-amber-400">Selisih {fmtRp(a.bank_compare.difference)}</div>}
        </div>
      )) },
    { key: "active", label: "Status", render: (a) => (a.unregistered
      ? <span className="text-xs text-amber-800 dark:text-amber-400">Belum didaftarkan sebagai rekening</span>
      : <StatusPill status={a.active === false ? "inactive" : "active"} />) },
  ], [sharedWith]);

  return (
    <div className="space-y-3 lg:space-y-4" data-testid="cb-accounts">
      <PageHeader
        icon={Landmark}
        title="Rekening"
        subtitle="Rekening kas, kas kecil, bank & e-wallet — tiap rekening tertaut ke akun COA; saldo buku dari jurnal."
        actions={canManage ? (
          <Button onClick={() => setDialog({ open: true, initial: null })} data-testid="cb-account-new">
            <Plus className="h-4 w-4" />Tambah Rekening
          </Button>
        ) : null}
      />
      <div className="grid grid-cols-1 sm:grid-cols-3 gap-3" data-testid="cb-accounts-kpi">
        <CompactStatCard label="Total saldo buku" icon={Wallet} value={fmtRp(totals.all)}
          sub={`${totals.count} akun · sama dengan Cash Position`} testId="cb-kpi-total" />
        <CompactStatCard label="Kas & kas kecil" icon={Banknote} color="aurora-2" value={fmtRp(totals.cash)} testId="cb-kpi-cash" />
        <CompactStatCard label="Bank & e-wallet" icon={Landmark} color="aurora-4" value={fmtRp(totals.bank)} testId="cb-kpi-bank" />
      </div>
      <div className="glass-card overflow-hidden" data-testid="cb-accounts-card">
        <DataTable
          columns={columns} rows={accounts} loading={loading} rowTestIdPrefix="cb-account"
          rowAction={canManage ? (a) => !a.unregistered && (
            <Button variant="ghost" size="sm" onClick={() => setDialog({ open: true, initial: a })}
              data-testid={`cb-account-edit-${a.code}`}>
              <Pencil className="h-3.5 w-3.5" />Ubah
            </Button>
          ) : undefined}
          empty={
            <EmptyState icon={Landmark} title="Belum ada rekening"
              description="Tambahkan rekening kas, kas kecil, bank, atau e-wallet dan tautkan ke akun COA."
              action={canManage ? (
                <Button size="sm" onClick={() => setDialog({ open: true, initial: null })} data-testid="cb-account-empty-new">
                  <Plus className="h-4 w-4" />Tambah Rekening
                </Button>
              ) : null} />
          }
        />
      </div>
      <AccountDialog open={dialog.open} initial={dialog.initial}
        onOpenChange={(o) => setDialog((d) => ({ ...d, open: o }))} onSaved={reload} />
    </div>
  );
}
