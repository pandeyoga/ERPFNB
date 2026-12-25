/** FundTransfers — Kas & Bank › Pemindahan Dana (/finance/cash-bank?tab=transfers).
 *
 * Audit 30 Nov F3a: setor kas ke bank, antar-bank, top-up kas kecil — nomor `TRF-YYMM-0001`, biaya transfer dibukukan
 * ke Biaya Administrasi Bank. Disetujui → jurnal (Dr rekening tujuan, Cr rekening asal + biaya); ambang persetujuan sama
 * dengan voucher.
 */
import { useCallback, useEffect, useMemo, useState } from "react";
import { useNavigate } from "react-router-dom";
import { ArrowLeftRight, Plus, Check, X, Ban, BookOpen } from "lucide-react";
import api, { unwrap } from "@/lib/api";
import { useAuth } from "@/lib/auth";
import { permitted } from "@/lib/portalGate";
import { fmtRp, fmtDate, todayJakartaISO } from "@/lib/format";
import useOutletScope from "@/hooks/useOutletScope";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { MoneyInput } from "@/components/shared/NumberInput";
import { Label } from "@/components/ui/label";
import { Dialog, DialogContent, DialogHeader, DialogTitle, DialogDescription, DialogFooter } from "@/components/ui/dialog";
import PageHeader from "@/components/shared/PageHeader";
import DataTable from "@/components/shared/DataTable";
import EmptyState from "@/components/shared/EmptyState";
import StatusPill from "@/components/shared/StatusPill";
import SimpleSelect from "@/components/shared/SimpleSelect";
import RowActions from "@/components/shared/RowActions";
import ListToolbar, { StatusTabs } from "@/components/shared/ListToolbar";
import { promptDialog } from "@/components/shared/confirmDialog";
import { confirmApprove } from "@/components/shared/approvalDecision";
import { postMoneyOut, withReason } from "@/components/shared/lowFunds";
import { toast } from "sonner";
import {
  SUBMIT_LABEL, SUBMIT_NOTE, accountOption, canApproveAmount, canDecideOwn, canPostNow, errMsg, fundsShort, periodOptions, useCashAccounts,
} from "./cashBankShared";

const PERIODS = periodOptions();
const STATUS_TABS = [
  { key: "submitted", label: "Menunggu" },
  { key: "posted", label: "Posted" },
  { key: "all", label: "Semua" },
  { key: "rejected", label: "Ditolak" },
  { key: "void", label: "Void" },
];

function TransferDialog({ open, onOpenChange, accounts, threshold, onSaved }) {
  const { user } = useAuth();
  const { scopedOutlets, outletId: contextOutlet } = useOutletScope("", { form: true });
  const [form, setForm] = useState(null);
  const [saving, setSaving] = useState(false);
  const [lastOpen, setLastOpen] = useState(false);
  if (open !== lastOpen) {
    setLastOpen(open);
    if (open) {
      const bank = accounts.find((a) => a.type === "bank") || accounts[0];
      const cash = accounts.find((a) => a.id !== bank?.id && (a.type === "petty_cash" || a.type === "cash"))
        || accounts.find((a) => a.id !== bank?.id);
      setForm({ from_account_id: bank?.id || "", to_account_id: cash?.id || "", amount: "", fee: "",
        date: todayJakartaISO(), description: "", reference: "", outlet_id: contextOutlet || "" });
    }
  }
  if (!form) return null;
  const set = (k) => (v) => setForm((f) => ({ ...f, [k]: v }));
  const from = accounts.find((a) => a.id === form.from_account_id);
  const amount = Number(form.amount) || 0;
  // Setoran kas toko: tokonya dicatat supaya umur uang tunai per toko terhitung benar (M-006)
  const isDeposit = from?.type === "cash" && scopedOutlets.length > 1;
  const lowFunds = amount > 0 ? fundsShort(from, amount + (Number(form.fee) || 0)) : null;
  const canPost = canPostNow(user, amount, threshold, "finance.voucher.create");

  const submit = async (postNow) => {
    if (!form.from_account_id || !form.to_account_id) return toast.error("Pilih rekening asal & tujuan");
    if (form.from_account_id === form.to_account_id) return toast.error("Rekening asal dan tujuan harus berbeda");
    if (!(amount > 0)) return toast.error("Isi nominal");
    setSaving(true);
    try {
      const saved = await postMoneyOut("/finance/cash-bank/transfers", {
        from_account_id: form.from_account_id, to_account_id: form.to_account_id, amount, fee: Number(form.fee) || 0,
        date: form.date, description: form.description, reference: form.reference, post_now: postNow,
        ...(isDeposit && form.outlet_id ? { outlet_id: form.outlet_id } : {}),
      });
      if (!saved) return;
      const res = unwrap(saved);
      toast.success(postNow ? `${res.doc_no} diposting` : `${res.doc_no} diajukan — menunggu persetujuan`);
      onOpenChange(false);
      onSaved();
    } catch (e) { toast.error(errMsg(e, "Gagal menyimpan pemindahan dana")); }
    finally { setSaving(false); }
  };

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="max-w-lg" data-testid="cb-transfer-dialog">
        <DialogHeader>
          <DialogTitle>Pindahkan Dana</DialogTitle>
          <DialogDescription>Setor kas ke bank, antar-bank, atau isi ulang kas kecil.</DialogDescription>
        </DialogHeader>
        <div className="space-y-3">
          <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
            <div className="space-y-1.5">
              <Label htmlFor="cb-t-from">Dari rekening</Label>
              <SimpleSelect id="cb-t-from" value={form.from_account_id} onValueChange={set("from_account_id")}
                options={[{ value: "", label: "— pilih —" }, ...accounts.map(accountOption)]} testId="cb-transfer-from" />
              {from?.balance != null && <p className="text-xs text-muted-foreground">Saldo buku {fmtRp(from.balance)}</p>}
            </div>
            <div className="space-y-1.5">
              <Label htmlFor="cb-t-to">Ke rekening</Label>
              <SimpleSelect id="cb-t-to" value={form.to_account_id} onValueChange={set("to_account_id")}
                options={[{ value: "", label: "— pilih —" }, ...accounts.filter((a) => a.id !== form.from_account_id).map(accountOption)]}
                testId="cb-transfer-to" />
            </div>
          </div>
          {isDeposit && (
            <div className="space-y-1.5">
              <Label htmlFor="cb-t-outlet">Toko yang menyetor</Label>
              <SimpleSelect id="cb-t-outlet" value={form.outlet_id} onValueChange={set("outlet_id")} testId="cb-transfer-outlet"
                options={[{ value: "", label: "Beberapa toko / tidak ditentukan" }, ...scopedOutlets.map((o) => ({ value: o.id, label: o.name }))]} />
              <p className="text-xs text-muted-foreground">Tanpa toko, setoran dianggap melunasi uang tunai yang paling lama dari semua toko.</p>
            </div>
          )}
          <div className="grid grid-cols-2 sm:grid-cols-3 gap-3">
            <div className="space-y-1.5">
              <Label htmlFor="cb-t-amount">Nominal (Rp)</Label>
              <MoneyInput id="cb-t-amount" value={form.amount}
                onValueChange={set("amount")} data-testid="cb-transfer-amount" />
            </div>
            <div className="space-y-1.5">
              <Label htmlFor="cb-t-fee">Biaya Transfer</Label>
              <MoneyInput id="cb-t-fee" value={form.fee}
                onValueChange={set("fee")} data-testid="cb-transfer-fee" />
            </div>
            <div className="space-y-1.5 col-span-2 sm:col-span-1">
              <Label htmlFor="cb-t-date">Tanggal</Label>
              <Input id="cb-t-date" type="date" value={form.date} onChange={(e) => set("date")(e.target.value)}
                data-testid="cb-transfer-date" />
            </div>
          </div>
          <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
            <div className="space-y-1.5">
              <Label htmlFor="cb-t-desc">Keterangan</Label>
              <Input id="cb-t-desc" value={form.description} onChange={(e) => set("description")(e.target.value)}
                data-testid="cb-transfer-description" />
            </div>
            <div className="space-y-1.5">
              <Label htmlFor="cb-t-ref">No. Referensi</Label>
              <Input id="cb-t-ref" value={form.reference} onChange={(e) => set("reference")(e.target.value)}
                placeholder="No. slip / bukti transfer" data-testid="cb-transfer-reference" />
            </div>
          </div>
          {lowFunds && (
            <p className="text-xs text-amber-800 dark:text-amber-400" data-testid="cb-transfer-low-funds">
              {lowFunds.message} Penyetuju harus menulis alasan.
            </p>
          )}
          {amount > Number(threshold || 0) && (
            <p className="text-xs text-amber-800 dark:text-amber-400">Di atas {fmtRp(threshold)} — perlu persetujuan Finance Manager.</p>
          )}
          {!canPost && <p className="text-xs text-muted-foreground" data-testid="cb-transfer-submit-note">{SUBMIT_NOTE}</p>}
        </div>
        <DialogFooter>
          <Button variant="outline" onClick={() => onOpenChange(false)}>Batal</Button>
          {canPost && (
            <Button variant="secondary" onClick={() => submit(true)} disabled={saving} data-testid="cb-transfer-post">
              Simpan & Posting
            </Button>
          )}
          <Button onClick={() => submit(false)} disabled={saving} data-testid="cb-transfer-submit">{SUBMIT_LABEL}</Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}

export default function FundTransfers() {
  const { user } = useAuth();
  const navigate = useNavigate();
  const canCreate = permitted(user, "finance.voucher.create");
  const { accounts, reload: reloadAccounts } = useCashAccounts();
  const [threshold, setThreshold] = useState(5000000);
  const [status, setStatus] = useState("submitted");
  const [period, setPeriod] = useState("");
  const [rows, setRows] = useState([]);
  const [loading, setLoading] = useState(true);
  const [open, setOpen] = useState(false);

  useEffect(() => {
    api.get("/finance/cash-bank/settings", { scope: false })
      .then((r) => setThreshold(unwrap(r)?.approval_threshold ?? 5000000)).catch(() => {});
  }, []);
  const load = useCallback(async () => {
    setLoading(true);
    const params = { ...(status !== "all" ? { status } : {}), ...(period ? { period } : {}) };
    try { setRows(unwrap(await api.get("/finance/cash-bank/transfers", { params, scope: false })) || []); }
    catch (e) { toast.error(errMsg(e, "Gagal memuat pemindahan dana")); }
    finally { setLoading(false); }
  }, [status, period]);
  useEffect(() => { load(); }, [load]);
  const refresh = () => { load(); reloadAccounts(); };

  const act = useCallback(async (row, action) => {
    let body = {};
    if (action === "approve") {
      const ok = await confirmApprove({ label: "Pemindahan Dana", title: row.doc_no, amount: Number(row.amount || 0),
        party: `${row.from_account_name} → ${row.to_account_name}`, effect: "Jurnal langsung diposting.",
        funds: fundsShort(accounts.find((a) => a.id === row.from_account_id), Number(row.amount || 0) + Number(row.fee || 0)) });
      if (!ok) return;
      body = withReason(ok);
    } else {
      const reason = await promptDialog({
        title: action === "reject" ? "Tolak pemindahan dana?" : "Batalkan pemindahan dana?",
        description: action === "void" && row.status === "posted"
          ? `${row.doc_no} sudah diposting — jurnalnya akan dibalik.` : row.doc_no,
        label: "Alasan", required: true, multiline: true, destructive: true,
        confirmText: action === "reject" ? "Tolak" : "Batalkan", testId: `cb-transfer-${action}`,
      });
      if (reason == null) return;
      body = { reason };
    }
    try {
      if (!(await postMoneyOut(`/finance/cash-bank/transfers/${row.id}/${action}`, body))) return;
      toast.success({ approve: "Pemindahan dana diposting", reject: "Ditolak", void: "Dibatalkan" }[action]);
      load(); reloadAccounts();
    } catch (e) { toast.error(errMsg(e, "Gagal memproses")); }
  }, [load, accounts, reloadAccounts]);

  const columns = useMemo(() => [
    { key: "doc_no", label: "No. Dokumen", sortable: true, nowrap: true },
    { key: "date", label: "Tanggal", sortable: true, render: (t) => fmtDate(t.date) },
    { key: "route", label: "Dari → Ke", primary: true,
      render: (t) => (
        <div className="max-w-[280px]">
          <div className="truncate">{t.from_account_name} → {t.to_account_name}</div>
          {(t.description || t.reference) && (
            <div className="text-xs text-muted-foreground truncate">{[t.description, t.reference].filter(Boolean).join(" · ")}</div>
          )}
          {(t.low_funds_notes || []).map((n) => (
            <div key={n.at} className="text-xs text-muted-foreground whitespace-normal break-words">Saldo kurang, dilanjutkan {n.by_name}: {n.reason}</div>
          ))}
        </div>
      ) },
    { key: "amount", label: "Nominal", numeric: true, sortable: true, render: (t) => fmtRp(t.amount) },
    { key: "fee", label: "Biaya", numeric: true, hideOnMobile: true, render: (t) => (t.fee ? fmtRp(t.fee) : "—") },
    { key: "status", label: "Status", render: (t) => <StatusPill status={t.status} /> },
  ], []);

  const rowAction = (t) => {
    const canDecide = canApproveAmount(user, t.amount, threshold);
    return (
      <RowActions
        testId={`cb-transfer-actions-${t.doc_no}`}
        primary={t.status === "submitted" && canDecide && canDecideOwn(user, t)
          ? { label: "Setujui", icon: Check, onClick: () => act(t, "approve"), testId: `cb-transfer-approve-${t.doc_no}` } : null}
        items={[
          { label: "Tolak", icon: X, destructive: true, hidden: !(t.status === "submitted" && canDecide),
            onSelect: () => act(t, "reject"), testId: `cb-transfer-reject-${t.doc_no}` },
          { label: "Lihat jurnal", icon: BookOpen, hidden: !t.journal_entry_id,
            onSelect: () => navigate(`/finance/journals/${t.journal_entry_id}`), testId: `cb-transfer-je-${t.doc_no}` },
          { label: "Batalkan", icon: Ban, destructive: true,
            hidden: ["void", "rejected"].includes(t.status) || !(canCreate || canDecide),
            onSelect: () => act(t, "void"), testId: `cb-transfer-void-${t.doc_no}` },
        ]}
      />
    );
  };

  return (
    <div className="space-y-3 lg:space-y-4" data-testid="cb-transfers">
      <PageHeader
        icon={ArrowLeftRight}
        title="Pemindahan Dana"
        subtitle="Setor kas ke bank, antar-bank, isi ulang kas kecil — biaya transfer otomatis ke Biaya Administrasi Bank."
        actions={canCreate ? (
          <Button onClick={() => setOpen(true)} disabled={accounts.length < 2} data-testid="cb-transfer-new">
            <Plus className="h-4 w-4" />Pindahkan Dana
          </Button>
        ) : null}
      />
      <div className="glass-card overflow-hidden" data-testid="cb-transfers-card">
        <ListToolbar testId="cb-transfer-toolbar">
          <StatusTabs value={status} onChange={setStatus} options={STATUS_TABS} ariaLabel="Filter status pemindahan dana"
            testId="cb-transfer-status" tabTestId={(k) => `cb-transfer-tab-${k}`} />
          <SimpleSelect value={period} onValueChange={setPeriod} options={PERIODS} className="w-[170px]"
            ariaLabel="Periode" testId="cb-transfer-period" />
        </ListToolbar>
        <DataTable
          columns={columns} rows={rows} loading={loading} rowTestIdPrefix="cb-transfer" rowAction={rowAction}
          defaultSort={{ key: "date", dir: "desc" }}
          empty={
            <EmptyState icon={ArrowLeftRight} title="Belum ada pemindahan dana"
              description={accounts.length >= 2 ? "Catat perpindahan uang antar rekening agar saldo kas & bank tetap cocok."
                : "Perlu minimal dua rekening — tambahkan di tab Rekening."} />
          }
        />
      </div>
      <TransferDialog open={open} onOpenChange={setOpen} accounts={accounts} threshold={threshold} onSaved={refresh} />
    </div>
  );
}
