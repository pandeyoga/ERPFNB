/** Kas kecil toko: saldo, daftar transaksi, dan formulirnya. Staf memilih kategori, akunnya ditentukan server (M-240); belanja di
 *  atas batas Aturan Bisnis menunggu persetujuan keuangan dan formulir memberi tahu sebabnya sebelum disimpan (M-382).
 *  `embedded` = dirender di dalam langkah End of Day → tanpa PageHeader. */
import { useEffect, useMemo, useState } from "react";
import { useQuery } from "@tanstack/react-query";
import {
  Plus, Wallet, ArrowDownCircle, ArrowUpCircle, ArrowLeftRight,
  AlertTriangle, Store, XCircle,
} from "lucide-react";
import api, { unwrap, unwrapError } from "@/lib/api";
import { useAuth } from "@/lib/auth";
import { newIdempotencyKey, idempotencyConfig } from "@/lib/idempotency";
import AsyncButton from "@/components/shared/AsyncButton";
import { Button } from "@/components/ui/button";
import SimpleSelect from "@/components/shared/SimpleSelect";
import { Input } from "@/components/ui/input";
import { MoneyInput } from "@/components/shared/NumberInput";
import { Label } from "@/components/ui/label";
import { Textarea } from "@/components/ui/textarea";
import {
  Dialog, DialogContent, DialogFooter, DialogHeader, DialogTitle, DialogDescription,
} from "@/components/ui/dialog";
import EmptyState from "@/components/shared/EmptyState";
import PageHeader from "@/components/shared/PageHeader";
import CompactStatCard from "@/components/shared/CompactStatCard";
import DataTable from "@/components/shared/DataTable";
import RowActions from "@/components/shared/RowActions";
import StatusPill from "@/components/shared/StatusPill";
import { promptDialog } from "@/components/shared/confirmDialog";
import { approveBlockedNote, confirmApprove, viewerDecision } from "@/components/shared/approvalDecision";
import ItemAutocomplete from "@/components/shared/ItemAutocomplete";
import VendorAutocomplete from "@/components/shared/VendorAutocomplete";
import ReceiptCapture from "@/components/shared/ReceiptCapture";
import ReceiptThumb from "@/components/shared/ReceiptThumb";
import { fmtRp, fmtDate, todayJakartaISO } from "@/lib/format";
import { toast } from "sonner";
import { cn } from "@/lib/utils";
import { useOutletScopeCtx } from "./OutletScopeContext";

/** `date` = tanggal yang sedang ditutup di End of Day: transaksi baru memakai tanggal itu. `onChanged` dipanggil sesudah
 *  transaksi dibuat, disetujui, atau ditolak, supaya saldo di judul langkah ikut baru (GKM-21). */
export default function PettyCashList({ embedded = false, date, onChanged }) {
  const { scopedOutlets, outletId, currentOutlet, setOutletId } = useOutletScopeCtx();
  const [showForm, setShowForm] = useState(false);
  const [pickOutlet, setPickOutlet] = useState(false);
  const [page, setPage] = useState(1);

  const { can } = useAuth();
  const canDecide = can("finance.payment.approve") && can("outlet.daily_sales.validate"); // = guard approve/reject

  const aggregateMode = !outletId;
  const outletMap = useMemo(
    () => Object.fromEntries(scopedOutlets.map(o => [o.id, o])),
    [scopedOutlets],
  );

  // Petty cash list
  const listQuery = useQuery({
    queryKey: ["outlet", "petty-cash", { outletId, page }],
    queryFn: async () => {
      const listParams = { page, per_page: 20 };
      if (outletId) listParams.outlet_id = outletId;
      const res = await api.get("/outlet/petty-cash", { params: listParams });
      return {
        items: unwrap(res) || [],
        meta: res.data?.meta || { total: 0, per_page: 20 },
      };
    },
    staleTime: 30 * 1000,
    keepPreviousData: true,
    onError: () => toast.error("Gagal load petty cash"),
  });
  const items = listQuery.data?.items || [];
  const meta = listQuery.data?.meta || { total: 0, per_page: 20 };
  const loading = listQuery.isLoading;

  // Balance(s) — single outlet OR aggregate Promise.all
  const balanceKey = aggregateMode
    ? scopedOutlets.map(o => o.id).sort().join(",")
    : outletId;
  const balanceQuery = useQuery({
    queryKey: ["outlet", "petty-cash", "balance", { outletId, balanceKey }],
    queryFn: async () => {
      if (outletId) {
        const r = await api.get("/outlet/petty-cash/balance", { params: { outlet_id: outletId } });
        return { mode: "single", balance: unwrap(r)?.balance || 0, balances: {} };
      }
      if (scopedOutlets.length === 0) {
        return { mode: "aggregate", balance: 0, balances: {} };
      }
      const arr = await Promise.all(
        scopedOutlets.map(o =>
          api.get("/outlet/petty-cash/balance", { params: { outlet_id: o.id } })
            .then(b => ({ outlet_id: o.id, balance: unwrap(b)?.balance || 0 }))
            .catch(() => ({ outlet_id: o.id, balance: 0 })),
        ),
      );
      const map = Object.fromEntries(arr.map(b => [b.outlet_id, b.balance]));
      return {
        mode: "aggregate",
        balance: Object.values(map).reduce((s, v) => s + (v || 0), 0),
        balances: map,
      };
    },
    enabled: aggregateMode ? scopedOutlets.length > 0 : !!outletId,
    staleTime: 30 * 1000,
  });
  const balance = balanceQuery.data?.balance || 0;
  const balances = balanceQuery.data?.balances || {};

  const loadList = () => { listQuery.refetch(); balanceQuery.refetch(); onChanged?.(); };

  const reject = async (t) => {
    const reason = await promptDialog({
      title: "Tolak transaksi kas kecil",
      description: `${fmtRp(t.amount || 0)} · ${t.description || fmtDate(t.txn_date)}. Saldo dan jurnal tidak berubah.`,
      label: "Alasan penolakan",
      placeholder: "Mis. nominal salah input",
      required: true,
      multiline: true,
      destructive: true,
      confirmText: "Tolak",
      testId: "pc-reject-dialog",
    });
    if (!reason) return;
    try { await api.post(`/outlet/petty-cash/${t.id}/reject`, { reason }); toast.success("Transaksi ditolak"); loadList(); }
    catch (e) { toast.error(unwrapError(e)); }
  };

  const totalPages = Math.max(1, Math.ceil((meta.total || 0) / (meta.per_page || 20)));

  const lowBalance = !aggregateMode && balance > 0 && balance < 500000;
  const newButton = (
    <Button
      onClick={() => (outletId ? setShowForm(true) : setPickOutlet(true))}
      disabled={scopedOutlets.length === 0}
      data-testid="pc-new"
      title={!outletId ? "Pilih outlet untuk transaksi" : ""}
    >
      <Plus className="h-4 w-4" /> Buat Transaksi
    </Button>
  );

  return (
    <div className="space-y-3 lg:space-y-4" data-testid="petty-cash-page">
      {!embedded && (
        <PageHeader
          icon={Wallet}
          title="Petty Cash"
          subtitle="Kas kecil outlet — catat pengeluaran, replenish, dan penyesuaian saldo."
          actions={newButton}
          className="mb-0 md:mb-0"
        />
      )}

      {/* Saldo — total + per outlet (agregat) atau satu outlet. Outlet picker ada di header. */}
      <div className="grid grid-cols-2 md:grid-cols-3 lg:grid-cols-6 gap-3" data-testid="pc-balance-strip">
        <CompactStatCard
          label={aggregateMode ? "Saldo Total" : `Saldo · ${currentOutlet?.name || "—"}`}
          value={<span data-testid="pc-balance">{fmtRp(balance)}</span>}
          sub={aggregateMode ? `Agregat ${scopedOutlets.length} toko` : lowBalance ? "Saldo rendah" : balance >= 500000 ? "Saldo cukup" : undefined}
          tone={lowBalance ? "warning" : "default"}
          icon={lowBalance ? AlertTriangle : Wallet}
          color="aurora-3"
          loading={balanceQuery.isLoading}
          testId="pc-balance-card"
          className="col-span-2 md:col-span-1"
        />
        {aggregateMode && Object.entries(balances).map(([oid, bal]) => (
          <CompactStatCard
            key={oid}
            label={outletMap[oid]?.name || oid}
            value={fmtRp(bal)}
            tone={bal > 0 && bal < 500000 ? "warning" : "default"}
            sub={bal > 0 && bal < 500000 ? "Saldo rendah" : undefined}
            size="sm"
            testId={`pc-balance-${oid}`}
          />
        ))}
        {embedded && <div className="col-span-2 md:col-span-1 flex items-center">{newButton}</div>}
      </div>

      {/* Responsive list */}
      <div className="glass-card">
        <DataTable
          columns={[
            { key: "txn_date", label: "Tanggal", primary: true, render: t => fmtDate(t.txn_date) },
            { key: "outlet", label: "Outlet", render: t => outletMap[t.outlet_id]?.name || t.outlet_id || "—" },
            { key: "type", label: "Tipe", render: t => <TypePill type={t.type} /> },
            {
              key: "description", label: "Deskripsi",
              render: t => (
                <div className="flex items-center gap-2">
                  <ReceiptThumb url={t.receipt_url} label={t.description || ""} testId={`pc-receipt-${t.id}`} className="shrink-0" />
                  <div>
                    <div className="font-medium">{t.description}</div>
                    {(t.category_name || t.item_text || t.vendor_text) && (
                      <div className="text-xs text-muted-foreground">
                        {[t.category_name, t.item_text, t.vendor_text].filter(Boolean).join(" · ")}
                      </div>
                    )}
                  </div>
                </div>
              ),
            },
            {
              key: "amount", label: "Nominal", numeric: true,
              render: t => (
                <span className={cn(
                  "font-semibold",
                  isInflow(t) ? "text-emerald-700 dark:text-emerald-400" : "text-red-700 dark:text-red-400",
                )}>
                  {isInflow(t) ? "+" : "−"} {fmtRp(t.amount || 0)}
                </span>
              ),
            },
            {
              key: "balance_after", label: "Saldo Setelah", numeric: true,
              render: t => <span className="text-muted-foreground">{t.balance_after == null ? "—" : fmtRp(t.balance_after)}</span>,
            },
            {
              key: "status", label: "Status",
              render: t => (
                <div className="space-y-0.5">
                  <StatusPill status={t.status} />
                  {t.status === "pending_approval" && t.approval_reasons?.length > 0 && (
                    <div className="text-xs text-muted-foreground max-w-[220px]">{t.approval_reasons.join(". ")}</div>
                  )}
                  {t.status === "rejected" && t.rejected_reason && (
                    <div className="text-xs text-muted-foreground max-w-[220px]">{t.rejected_reason}</div>
                  )}
                </div>
              ),
            },
            ...(canDecide ? [{
              key: "actions", label: "Aksi",
              render: t => !viewerDecision(t.viewer).canReject ? null : (
                <RowActions
                  testId={`pc-actions-${t.id}`}
                  primary={approveBlockedNote(t.viewer, `pc-approve-blocked-${t.id}`) || (
                    <AsyncButton size="sm" variant="outline" busyText="Menyetujui…"
                      data-testid={`pc-approve-${t.id}`}
                      onClick={async () => {
                        if (!(await confirmApprove({
                          label: "Kas Kecil", title: [fmtDate(t.txn_date), t.description].filter(Boolean).join(" · "),
                          outlet: outletMap[t.outlet_id]?.name, amount: Number(t.amount || 0),
                          effect: [...(t.approval_reasons || []), "Jurnal langsung dibuat."].join(". "),
                        }))) return;
                        try { await api.post(`/outlet/petty-cash/${t.id}/approve`); toast.success("Disetujui & dijurnal"); loadList(); }
                        catch (e) { toast.error(unwrapError(e)); }
                      }}>Setujui</AsyncButton>
                  )}
                  promote={false}
                  items={[{ label: "Tolak", icon: XCircle, destructive: true, testId: `pc-reject-${t.id}`, onSelect: () => reject(t) }]}
                />
              ),
            }] : []),
          ]}
          rows={items}
          loading={loading}
          empty={
            <EmptyState
              icon={Wallet}
              title="Belum ada transaksi"
              description={aggregateMode
                ? "Pilih outlet spesifik di header untuk mulai mencatat petty cash, atau lanjut catat dari outlet manapun."
                : "Mulai catat pengeluaran kecil di sini."}
              action={<Button size="sm" variant="outline" onClick={() => (outletId ? setShowForm(true) : setPickOutlet(true))} disabled={scopedOutlets.length === 0}>Buat Transaksi</Button>}
            />
          }
          rowTestIdPrefix="pc"
        />
        {totalPages > 1 && (
          <div className="px-4 py-3 border-t border-border/50 flex items-center justify-between text-xs text-muted-foreground">
            <span>Total: {meta.total}</span>
            <div className="flex items-center gap-2">
              <Button size="sm" variant="outline" disabled={page <= 1} onClick={() => setPage(p => p - 1)} aria-label="Halaman sebelumnya" data-testid="pc-page-prev">Sebelumnya</Button>
              <span className="px-1 tabular-nums">{page}/{totalPages}</span>
              <Button size="sm" variant="outline" disabled={page >= totalPages} onClick={() => setPage(p => p + 1)} aria-label="Halaman berikutnya" data-testid="pc-page-next">Berikutnya</Button>
            </div>
          </div>
        )}
      </div>

      <PettyCashForm
        open={showForm} outletId={outletId} date={date}
        onClose={() => setShowForm(false)}
        onSaved={() => { setShowForm(false); loadList(); }}
      />
      <OutletPickDialog
        open={pickOutlet}
        outlets={scopedOutlets}
        onClose={() => setPickOutlet(false)}
        onPick={(id) => { setOutletId(id); setPickOutlet(false); setShowForm(true); }}
      />
    </div>
  );
}

function OutletPickDialog({ open, outlets, onClose, onPick }) {
  return (
    <Dialog open={open} onOpenChange={(o) => !o && onClose()}>
      <DialogContent className="glass-card max-w-md" data-testid="pc-outlet-picker">
        <DialogHeader>
          <DialogTitle>Pilih Outlet</DialogTitle>
          <DialogDescription>Transaksi petty cash dicatat per outlet. Pilih outlet untuk melanjutkan.</DialogDescription>
        </DialogHeader>
        <div className="grid gap-2 max-h-[50vh] overflow-y-auto py-1">
          {outlets.map(o => (
            <button
              key={o.id} type="button" onClick={() => onPick(o.id)}
              className="glass-input rounded-xl px-3 py-2.5 text-sm flex items-center gap-2 text-left transition-colors hover:bg-foreground/5"
              data-testid={`pc-outlet-option-${o.id}`}
            >
              <Store className="h-4 w-4 text-muted-foreground" />
              <span className="font-medium">{o.name}</span>
              {o.code && <span className="ml-auto text-xs text-muted-foreground">{o.code}</span>}
            </button>
          ))}
        </div>
        <DialogFooter>
          <Button variant="outline" onClick={onClose}>Batal</Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}

function isInflow(t) {
  return t.type === "replenish" || (t.type === "adjustment" && t.direction !== "out");
}

function TypePill({ type }) {
  const map = {
    purchase:    { Icon: ArrowDownCircle, label: "Purchase",   color: "red" },
    replenish:   { Icon: ArrowUpCircle,   label: "Replenish",  color: "emerald" },
    adjustment:  { Icon: ArrowLeftRight,  label: "Adjustment", color: "sky" },
  };
  const cfg = map[type] || map.purchase;
  const Icon = cfg.Icon;
  return (
    <span className={`text-xs px-2 py-0.5 rounded-full font-medium inline-flex items-center gap-1 bg-${cfg.color}-500/15 text-${cfg.color}-700 dark:text-${cfg.color}-400`}>
      <Icon className="h-3 w-3" />
      {cfg.label}
    </span>
  );
}

const over = (limit, v) => limit != null && v > limit;

/** Sebab belanja ini akan menunggu persetujuan; aturannya sama dengan server (`petty_cash_rules.approval_reasons`). */
function approvalReasons(policy, spent, amount) {
  if (!policy || !(amount > 0)) return [];
  const out = [];
  if (over(policy.max_per_txn, amount)) out.push(`di atas maksimum per transaksi ${fmtRp(policy.max_per_txn)}`);
  else if (over(policy.approval_threshold, amount)) out.push(`di atas batas tanpa persetujuan ${fmtRp(policy.approval_threshold)}`);
  if (over(policy.monthly_limit, Number(spent || 0) + amount)) {
    out.push(`belanja bulan ini menjadi ${fmtRp(Number(spent || 0) + amount)}, di atas batas sebulan ${fmtRp(policy.monthly_limit)}`);
  }
  return out;
}

function PettyCashForm({ open, outletId, date, onClose, onSaved }) {
  const [form, setForm] = useState(emptyForm());
  const [saving, setSaving] = useState(false);
  const [receiptBusy, setReceiptBusy] = useState(false);
  const [idemKey, setIdemKey] = useState(null); // P0-15: satu kunci per buka form → klik ulang/retry = 1 transaksi

  useEffect(() => {
    if (open) {
      setForm({ ...emptyForm(), txn_date: date || todayJakartaISO() });
      setIdemKey(newIdempotencyKey());
    }
  }, [open, date]);

  const purchase = form.type === "purchase";
  const { data: info, isError: infoFailed } = useQuery({
    queryKey: ["outlet", "petty-cash", "form-info", { outletId, date: form.txn_date }],
    queryFn: async () => unwrap(await api.get("/outlet/petty-cash/form-info", { params: { outlet_id: outletId, txn_date: form.txn_date } })),
    enabled: open && purchase && !!outletId && !!form.txn_date,
    staleTime: 0,
  });

  if (!open) return null;

  const reasons = purchase ? approvalReasons(info?.policy, info?.month_spent, Number(form.amount)) : [];
  const willWait = !purchase || reasons.length > 0;
  const receiptRequired = purchase && !!info?.policy?.require_receipt;

  const submit = async () => {
    if (!form.description) { toast.error("Deskripsi wajib"); return; }
    if (!form.amount || Number(form.amount) <= 0) { toast.error("Nominal harus > 0"); return; }
    if (purchase && !form.category_id) { toast.error("Pilih kategori pengeluaran"); return; }
    if (receiptRequired && !form.receipt_url) { toast.error("Foto struk wajib dilampirkan"); return; }
    setSaving(true);
    try {
      const payload = {
        outlet_id: outletId,
        txn_date: form.txn_date,
        type: form.type,
        amount: Number(form.amount),
        description: form.description,
        item_text: form.item_text || null,
        item_id: form.item_id || null,
        vendor_text: form.vendor_text || null,
        vendor_id: form.vendor_id || null,
        category_id: purchase ? form.category_id : null,
        receipt_url: form.receipt_url || null,
        notes: form.notes || null,
        direction: form.type === "adjustment" ? (form.direction || "in") : null,
      };
      const saved = unwrap(await api.post("/outlet/petty-cash", payload, idempotencyConfig(idemKey)));
      toast.success(saved?.status === "posted" ? "Petty cash dicatat" : "Diajukan. Menunggu persetujuan keuangan");
      onSaved();
    } catch (e) {
      toast.error(e.response?.data?.errors?.[0]?.message || "Gagal simpan");
    } finally {
      setSaving(false);
    }
  };

  const handleOCRExtracted = (data) => {
    setForm(f => {
      const next = { ...f };
      // Use total as amount when not already filled
      if ((!f.amount || Number(f.amount) === 0) && data.total > 0) {
        next.amount = String(data.total);
      }
      // Build description from vendor + first item if blank
      if (!f.description) {
        const firstItem = data.items?.[0]?.name;
        if (data.vendor_name && firstItem) {
          next.description = `${firstItem} \u2014 ${data.vendor_name}`;
        } else if (firstItem) {
          next.description = firstItem;
        } else if (data.vendor_name) {
          next.description = data.vendor_name;
        }
      }
      // Vendor text if blank
      if (!f.vendor_text && data.vendor_name) {
        next.vendor_text = data.vendor_name;
      }
      // Date if blank or different
      if (data.receipt_date) {
        next.txn_date = data.receipt_date;
      }
      return next;
    });
  };

  return (
    <Dialog open={open} onOpenChange={(o) => !o && onClose()}>
      <DialogContent className="glass-card max-w-xl">
        <DialogHeader>
          <DialogTitle>Transaksi Petty Cash Baru</DialogTitle>
          <DialogDescription>Catat pengeluaran, isi ulang, atau penyesuaian kas kecil.</DialogDescription>
        </DialogHeader>
        <div className="space-y-3">
          <div className="grid grid-cols-3 gap-2" role="radiogroup" aria-label="Tipe transaksi">
            {[
              { v: "purchase",   l: "Pengeluaran", Icon: ArrowDownCircle },
              { v: "replenish",  l: "Replenish",   Icon: ArrowUpCircle },
              { v: "adjustment", l: "Adjustment",  Icon: ArrowLeftRight },
            ].map(t => {
              const Icon = t.Icon;
              return (
                <button
                  key={t.v}
                  type="button"
                  role="radio"
                  aria-checked={form.type === t.v}
                  onClick={() => setForm(f => ({ ...f, type: t.v }))}
                  className={cn(
                    "glass-input rounded-lg h-9 px-3 text-sm flex items-center justify-center gap-2 transition-colors",
                    form.type === t.v ? "pill-active" : "hover:bg-foreground/5",
                  )}
                  data-testid={`pc-type-${t.v}`}
                >
                  <Icon className="h-3.5 w-3.5" />
                  {t.l}
                </button>
              );
            })}
          </div>

          {form.type === "adjustment" && (
            <div className="flex gap-2" data-testid="pc-direction" role="radiogroup" aria-label="Arah penyesuaian">
              {[{ v: "in", l: "Masuk (+)" }, { v: "out", l: "Keluar (−)" }].map(d => (
                <button key={d.v} type="button" role="radio" aria-checked={(form.direction || "in") === d.v} onClick={() => setForm(f => ({ ...f, direction: d.v }))}
                  className={cn("glass-input rounded-lg h-8 px-2.5 text-[13px]", (form.direction || "in") === d.v ? "pill-active" : "")}
                  data-testid={`pc-direction-${d.v}`}>{d.l}</button>
              ))}
            </div>
          )}
          <div className="grid grid-cols-2 gap-3">
            <div>
              <Label htmlFor="pc-date-input" className="text-xs md:text-sm font-medium">Tanggal *</Label>
              <Input
                id="pc-date-input"
                type="date" value={form.txn_date}
                onChange={e => setForm(f => ({ ...f, txn_date: e.target.value }))}
                className="glass-input mt-1" data-testid="pc-date"
              />
            </div>
            <div>
              <Label htmlFor="pc-amount-input" className="text-xs md:text-sm font-medium">Nominal *</Label>
              <MoneyInput
                id="pc-amount-input"
                value={form.amount}
                onValueChange={v => setForm(f => ({ ...f, amount: v }))}
                className="glass-input mt-1" data-testid="pc-amount"
              />
            </div>
          </div>

          <div>
            <Label htmlFor="pc-desc-input" className="text-xs md:text-sm font-medium">Deskripsi *</Label>
            <Input
              id="pc-desc-input"
              value={form.description}
              onChange={e => setForm(f => ({ ...f, description: e.target.value }))}
              placeholder="mis: Beli galon untuk operational"
              className="glass-input mt-1" data-testid="pc-desc"
            />
          </div>

          {purchase && (
            <>
              <div>
                <Label className="text-xs md:text-sm font-medium">Kategori *</Label>
                <SimpleSelect
                  value={form.category_id}
                  onValueChange={v => setForm(f => ({ ...f, category_id: v }))}
                  options={[{ value: "", label: "Pilih kategori" }, ...(info?.categories || []).map(c => ({ value: c.id, label: c.name }))]}
                  placeholder="Pilih kategori"
                  className="glass-input w-full mt-1"
                  ariaLabel="Kategori pengeluaran"
                  testId="pc-category"
                />
                {infoFailed && (
                  <p className="text-xs text-red-700 dark:text-red-400 mt-1">Kategori gagal dimuat. Tutup formulir ini lalu buka lagi.</p>
                )}
                {info && info.categories.length === 0 && (
                  <p className="text-xs text-amber-800 dark:text-amber-400 mt-1">
                    Belum ada kategori yang bisa dipakai. Minta keuangan mengaturnya di Pemetaan Akun.
                  </p>
                )}
              </div>
              {reasons.length > 0 && (
                <p className="text-sm text-amber-800 dark:text-amber-400 flex items-start gap-2" role="status" data-testid="pc-needs-approval">
                  <AlertTriangle className="h-4 w-4 shrink-0 mt-0.5" />
                  <span>Pengeluaran ini akan menunggu persetujuan keuangan: {reasons.join("; ")}.</span>
                </p>
              )}
              {receiptRequired && !form.receipt_url && (
                <p className="text-xs text-muted-foreground" data-testid="pc-receipt-required">Foto struk wajib dilampirkan.</p>
              )}
              <ReceiptCapture
                onExtracted={handleOCRExtracted}
                onUploaded={(att) => setForm(f => ({ ...f, receipt_url: att ? `${process.env.REACT_APP_BACKEND_URL || ""}${att.url}` : "" }))}
                onBusyChange={setReceiptBusy}
                sourceType="petty_cash"
                compact
              />
              <div className="grid grid-cols-2 gap-3">
                <div>
                  <Label className="text-xs md:text-sm font-medium">Item (opsional)</Label>
                  <ItemAutocomplete
                    value={form.item_text}
                    onChange={(v) => setForm(f => ({ ...f, item_text: v, item_id: null }))}
                    onSelect={(it) => setForm(f => ({ ...f, item_text: it.name, item_id: it.id }))}
                    dataTestId="pc-item"
                  />
                </div>
                <div>
                  <Label className="text-xs md:text-sm font-medium">Vendor (opsional)</Label>
                  <VendorAutocomplete
                    value={form.vendor_text}
                    onChange={(v) => setForm(f => ({ ...f, vendor_text: v, vendor_id: null }))}
                    onSelect={(v) => setForm(f => ({ ...f, vendor_text: v.name, vendor_id: v.id }))}
                    dataTestId="pc-vendor"
                  />
                </div>
              </div>
            </>
          )}

          <div>
            <Label htmlFor="pc-notes-input" className="text-xs md:text-sm font-medium">Catatan</Label>
            <Textarea
              id="pc-notes-input"
              value={form.notes}
              onChange={e => setForm(f => ({ ...f, notes: e.target.value }))}
              className="glass-input mt-1 min-h-[60px]"
            />
          </div>
        </div>
        <DialogFooter>
          <Button variant="outline" onClick={onClose}>Batal</Button>
          <Button onClick={submit} disabled={saving || receiptBusy} data-testid="pc-save">
            {saving ? "Menyimpan…" : receiptBusy ? "Menunggu struk…" : willWait ? "Ajukan" : "Simpan"}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}

function emptyForm() {
  return {
    type: "purchase",
    txn_date: todayJakartaISO(),
    amount: "",
    description: "",
    item_text: "", item_id: null,
    vendor_text: "", vendor_id: null,
    category_id: "",
    receipt_url: "",
    notes: "",
  };
}
