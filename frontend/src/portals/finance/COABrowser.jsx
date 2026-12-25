/** Chart of Accounts — Keuangan › Buku Besar. Finance (`finance.coa.manage`) atau admin data master bisa menambah &
 *  mengubah akun di sini (audit 30 Nov F3b); jenis/saldo normal akun yang sudah punya jurnal dikunci di server. */
import { useCallback, useEffect, useMemo, useState } from "react";
import { Link } from "react-router-dom";
import { Search, Wallet, BookOpen, Plus, Pencil, Link2 } from "lucide-react";
import api, { unwrap } from "@/lib/api";
import { Dialog, DialogContent, DialogHeader, DialogTitle, DialogDescription, DialogFooter } from "@/components/ui/dialog";
import StatusPill from "@/components/shared/StatusPill";
import { toast } from "sonner";
import { errMsg } from "./cashBankShared";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import PageHeader from "@/components/shared/PageHeader";
import { GroupLevelBadge } from "@/components/shared/ScopeControls";
import SimpleSelect from "@/components/shared/SimpleSelect";
import EmptyState from "@/components/shared/EmptyState";
import DataTable from "@/components/shared/DataTable";
import { useAuth } from "@/lib/auth";
import { cn } from "@/lib/utils";

import { fetchAll } from "@/lib/api";
import patchMaster from "@/lib/patchMaster";
import ListToolbar from "@/components/shared/ListToolbar";
const TYPES = [
  { v: "",          l: "Semua tipe" },
  { v: "asset",     l: "Asset" },
  { v: "liability", l: "Liability" },
  { v: "equity",    l: "Equity" },
  { v: "revenue",   l: "Revenue" },
  { v: "cogs",      l: "COGS" },
  { v: "expense",   l: "Expense" },
];

const NORMAL_OF = { asset: "Dr", expense: "Dr", cogs: "Dr", liability: "Cr", equity: "Cr", revenue: "Cr" };
const EMPTY = { code: "", name: "", type: "expense", normal_balance: "Dr", parent_id: "", is_postable: true, active: true };

function AccountDialog({ open, onOpenChange, initial, headers, onSaved }) {
  const [form, setForm] = useState(EMPTY);
  const [saving, setSaving] = useState(false);
  const [lastOpen, setLastOpen] = useState(false);
  if (open !== lastOpen) {
    setLastOpen(open);
    if (open) setForm({ ...EMPTY, ...(initial || {}), parent_id: initial?.parent_id || "" });
  }
  const isEdit = Boolean(initial?.id);
  const set = (k) => (v) => setForm((f) => ({ ...f, [k]: v }));
  const submit = async () => {
    if (!form.code.trim() || !form.name.trim()) return toast.error("Isi kode dan nama akun");
    setSaving(true);
    const body = { code: form.code.trim(), name: form.name.trim(), type: form.type, normal_balance: form.normal_balance,
      parent_id: form.parent_id || null, is_postable: form.is_postable !== false, active: form.active !== false };
    try {
      if (isEdit) { if (!(await patchMaster(`/master/chart-of-accounts/${initial.id}`, body))) return; }
      else await api.post("/master/chart-of-accounts", body);
      toast.success(isEdit ? "Akun diperbarui" : "Akun ditambahkan");
      onOpenChange(false); onSaved();
    } catch (e) { toast.error(errMsg(e, "Gagal menyimpan akun")); }
    finally { setSaving(false); }
  };
  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="max-w-lg" data-testid="coa-dialog">
        <DialogHeader>
          <DialogTitle>{isEdit ? "Ubah Akun" : "Tambah Akun"}</DialogTitle>
          <DialogDescription>Akun yang sudah punya jurnal tidak bisa diganti jenis & saldo normalnya.</DialogDescription>
        </DialogHeader>
        <div className="space-y-3">
          <div className="grid grid-cols-3 gap-3">
            <div className="space-y-1.5">
              <Label htmlFor="coa-f-code">Kode</Label>
              <Input id="coa-f-code" value={form.code} onChange={(e) => set("code")(e.target.value)} data-testid="coa-form-code" />
            </div>
            <div className="space-y-1.5 col-span-2">
              <Label htmlFor="coa-f-name">Nama Akun</Label>
              <Input id="coa-f-name" value={form.name} onChange={(e) => set("name")(e.target.value)} data-testid="coa-form-name" />
            </div>
          </div>
          <div className="grid grid-cols-2 gap-3">
            <div className="space-y-1.5">
              <Label htmlFor="coa-f-type">Jenis</Label>
              <SimpleSelect id="coa-f-type" value={form.type}
                onValueChange={(v) => setForm((f) => ({ ...f, type: v, normal_balance: NORMAL_OF[v] || f.normal_balance }))}
                options={TYPES.filter((t) => t.v).map((t) => ({ value: t.v, label: t.l }))} testId="coa-form-type" />
            </div>
            <div className="space-y-1.5">
              <Label htmlFor="coa-f-normal">Saldo Normal</Label>
              <SimpleSelect id="coa-f-normal" value={form.normal_balance} onValueChange={set("normal_balance")}
                options={[{ value: "Dr", label: "Debit (Dr)" }, { value: "Cr", label: "Kredit (Cr)" }]} testId="coa-form-normal" />
            </div>
          </div>
          <div className="space-y-1.5">
            <Label htmlFor="coa-f-parent">Induk (akun header)</Label>
            <SimpleSelect id="coa-f-parent" value={form.parent_id} onValueChange={set("parent_id")}
              options={[{ value: "", label: "— tanpa induk —" }, ...headers.map((h) => ({ value: h.id, label: `${h.code} — ${h.name}` }))]}
              testId="coa-form-parent" />
          </div>
          <div className="flex flex-wrap gap-4">
            <div className="flex items-center gap-2">
              <Checkbox id="coa-f-postable" checked={form.is_postable !== false} onCheckedChange={(v) => set("is_postable")(v === true)}
                data-testid="coa-form-postable" />
              <Label htmlFor="coa-f-postable" className="text-sm">Bisa diposting (bukan header)</Label>
            </div>
            <div className="flex items-center gap-2">
              <Checkbox id="coa-f-active" checked={form.active !== false} onCheckedChange={(v) => set("active")(v === true)}
                data-testid="coa-form-active" />
              <Label htmlFor="coa-f-active" className="text-sm">Aktif</Label>
            </div>
          </div>
        </div>
        <DialogFooter>
          <Button variant="outline" onClick={() => onOpenChange(false)}>Batal</Button>
          <Button onClick={submit} disabled={saving} data-testid="coa-form-save">Simpan</Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}

export default function COABrowser() {
  const { can } = useAuth();
  const canManage = can("finance.coa.manage") || can("admin.master_data.manage");
  const [coas, setCoas] = useState([]);
  const [loading, setLoading] = useState(true);
  const [type, setType] = useState("");
  const [q, setQ] = useState("");
  const [postableOnly, setPostableOnly] = useState(false);
  const [dialog, setDialog] = useState({ open: false, initial: null });

  const load = useCallback(() => {
    setLoading(true);
    fetchAll("/master/chart-of-accounts")
      .then(r => setCoas(unwrap(r) || []))
      .catch(() => {})
      .finally(() => setLoading(false));
  }, []);
  useEffect(() => { load(); }, [load]);
  const headers = useMemo(() => coas.filter((c) => c.is_postable === false && !c.deleted_at)
    .sort((a, b) => (a.code || "").localeCompare(b.code || "")), [coas]);

  const filtered = useMemo(() => {
    let rows = coas;
    if (type) rows = rows.filter(r => r.type === type);
    if (postableOnly) rows = rows.filter(r => r.is_postable);
    if (q) {
      const s = q.toLowerCase();
      rows = rows.filter(r =>
        (r.code || "").toLowerCase().includes(s) ||
        (r.name || "").toLowerCase().includes(s) ||
        (r.name_id || "").toLowerCase().includes(s),
      );
    }
    return rows.sort((a, b) => (a.code || "").localeCompare(b.code || ""));
  }, [coas, type, q, postableOnly]);

  return (
    <div data-testid="coa-browser-page">
      <PageHeader
        icon={BookOpen}
        title="Chart of Accounts"
        subtitle={`Daftar akun — ${filtered.length} dari ${coas.length} akun. Akun untuk jurnal otomatis diatur di Pemetaan Akun.`}
        actions={(
          <>
            <GroupLevelBadge />
            <Button variant="outline" asChild>
              <Link to="/finance/gl-mapping" data-testid="coa-glmap-link"><Link2 />Pemetaan Akun</Link>
            </Button>
            {canManage && (
              <Button onClick={() => setDialog({ open: true, initial: null })} data-testid="coa-new">
                <Plus />Tambah Akun
              </Button>
            )}
          </>
        )}
      />
      <div className="space-y-3 lg:space-y-4">
      <div data-testid="coa-table-card" className="glass-card overflow-hidden">
        {/* Filter menempel pada tabel yang difilternya (DESIGN_SYSTEM §10.3). */}
        <ListToolbar testId="coa-filter-card" className="items-end">
          <div className="min-w-[160px]">
            <Label className="text-xs font-medium text-muted-foreground">Tipe</Label>
            <SimpleSelect value={type} onValueChange={setType} ariaLabel="Tipe akun"
              options={TYPES.map(t => ({ value: t.v, label: t.l }))}
              className="glass-input rounded-lg w-full h-9 text-sm mt-1" testId="coa-type" />
          </div>
          <div className="flex-1 min-w-[200px]">
            <Label htmlFor="coa-search" className="text-xs font-medium text-muted-foreground">Cari COA</Label>
            <div className="relative mt-1">
              <Search className="h-4 w-4 absolute left-3 top-1/2 -translate-y-1/2 text-muted-foreground" />
              <Input id="coa-search" value={q} onChange={e => setQ(e.target.value)}
                placeholder="Kode / nama akun…" className="glass-input pl-9 h-9" data-testid="coa-search" />
            </div>
          </div>
          <div className="flex items-center gap-2 h-9" data-testid="coa-postable-toggle">
            <Checkbox id="coa-postable-only" checked={postableOnly} onCheckedChange={v => setPostableOnly(!!v)} />
            <Label htmlFor="coa-postable-only" className="text-xs md:text-sm font-medium cursor-pointer select-none">Postable saja</Label>
          </div>
        </ListToolbar>
        <DataTable
          rows={filtered}
          keyField="code"
          loading={loading}
          rowTestIdPrefix="coa-row"
          empty={<EmptyState icon={Wallet} title="COA tidak ditemukan" description="Ubah tipe atau kata kunci pencarian." />}
          columns={[
            { key: "code", label: "Kode", sortable: true, primary: true,
              render: (c) => <span className={cn("text-xs font-medium tabular-nums", !c.is_postable && "text-muted-foreground")}>{c.code}</span> },
            { key: "name", label: "Nama", sortable: true,
              render: (c) => (
                <div className={cn(!c.is_postable && "text-muted-foreground")}>
                  <div className="font-medium">{c.name}</div>
                  {c.name_id && <div className="text-xs text-muted-foreground">{c.name_id}</div>}
                </div>
              ) },
            { key: "type", label: "Tipe", sortable: true,
              render: (c) => <span className="capitalize">{c.type}</span> },
            { key: "normal_balance", label: "Normal" },
            { key: "is_postable", label: "Postable",
              render: (c) => (c.is_postable
                ? <StatusPill status="active" label="Ya" />
                : <StatusPill status="inactive" label="Header" />) },
            { key: "active", label: "Status",
              render: (c) => <StatusPill status={c.active === false ? "inactive" : "active"} /> },
          ]}
          rowAction={canManage ? (c) => (
            <Button variant="ghost" size="sm" onClick={() => setDialog({ open: true, initial: c })} data-testid={`coa-edit-${c.code}`}>
              <Pencil className="h-3.5 w-3.5" />Ubah
            </Button>
          ) : undefined}
        />
      </div>
      </div>
      <AccountDialog open={dialog.open} initial={dialog.initial} headers={headers}
        onOpenChange={(o) => setDialog((d) => ({ ...d, open: o }))} onSaved={load} />
    </div>
  );
}
