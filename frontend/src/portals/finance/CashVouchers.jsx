/** CashVouchers — Kas & Bank › Voucher (/finance/cash-bank?tab=vouchers).
 *
 * Audit 30 Nov F3a (K6): Bukti Kas Masuk/Keluar (BKM/BKK) untuk rekening kas & kas kecil, Bukti Bank Masuk/Keluar
 * (BBM/BBK) untuk bank & e-wallet. Nomor `BKK-YYMM-0001`; voucher di atas ambang (bawaan Rp 5 jt) perlu Finance
 * Manager. Disetujui → jurnal otomatis; batal setelah posting → jurnal pembalik. "Bayar Reimburse" membayar reimburse
 * karyawan yang sudah disetujui (status reimburse → paid).
 */
import { useCallback, useEffect, useMemo, useState } from "react";
import { Link, useNavigate } from "react-router-dom";
import { FileText, Plus, Trash2, Check, X, Ban, BookOpen, Receipt, Banknote } from "lucide-react";
import api, { unwrap } from "@/lib/api";
import { newIdempotencyKey, idempotencyConfig } from "@/lib/idempotency";
import { useAuth } from "@/lib/auth";
import { permitted } from "@/lib/portalGate";
import { fmtRp, fmtDate, todayJakartaISO } from "@/lib/format";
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
import AsyncButton from "@/components/shared/AsyncButton";
import ListToolbar, { StatusTabs } from "@/components/shared/ListToolbar";
import { promptDialog } from "@/components/shared/confirmDialog";
import { confirmApprove } from "@/components/shared/approvalDecision";
import { postMoneyOut, withReason } from "@/components/shared/lowFunds";
import { categoryLabel } from "@/pages/MyRequests";
import { toast } from "sonner";
import { COST_OUTLET_REQUIRED, useCostOutlet } from "./costOutlet";
import useOutletScope from "@/hooks/useOutletScope";
import {
  KIND_LABEL, SUBMIT_LABEL, SUBMIT_NOTE, accountOption, canApproveAmount, canDecideOwn, canPostNow, coaOption, errMsg, fundsShort, periodOptions,
  useCashAccounts, usePostableCoa,
} from "./cashBankShared";

const STATUS_TABS = [
  { key: "submitted", label: "Menunggu" },
  { key: "posted", label: "Posted" },
  { key: "all", label: "Semua" },
  { key: "draft", label: "Draft" },
  { key: "rejected", label: "Ditolak" },
  { key: "void", label: "Void" },
];
const KIND_OPTIONS = [{ value: "all", label: "Semua jenis" },
  ...Object.entries(KIND_LABEL).map(([k, v]) => ({ value: k, label: `${k} · ${v}` }))];

const PERIODS = periodOptions();
const blankLine = () => ({ coa_id: "", amount: "", memo: "" });

function VoucherDialog({ open, onOpenChange, preset, accounts, threshold, onSaved }) {
  const { user } = useAuth();
  const coas = usePostableCoa();
  const [form, setForm] = useState(null);
  const [saving, setSaving] = useState(false);
  const [lastOpen, setLastOpen] = useState(false);
  const [idemKey, setIdemKey] = useState(null); // P0-15: satu kunci per buka dialog → klik ulang/retry = 1 voucher
  if (open !== lastOpen) {
    setLastOpen(open);
    if (open) {
      setIdemKey(newIdempotencyKey());
      setForm({
        direction: "out", account_id: accounts[0]?.id || "", date: todayJakartaISO(), counterparty: "",
        description: "", outlet_id: "", lines: [blankLine()], source: null, ...(preset || {}),
      });
    }
  }
  const store = useCostOutlet(form?.outlet_id, { fallback: accounts.find((a) => a.id === form?.account_id)?.outlet_id });
  if (!form) return null;
  const set = (k) => (v) => setForm((f) => ({ ...f, [k]: v }));
  const setLine = (i, k, v) => setForm((f) => ({ ...f, lines: f.lines.map((l, j) => (j === i ? { ...l, [k]: v } : l)) }));
  const acc = accounts.find((a) => a.id === form.account_id);
  const kind = acc ? `${acc.type === "cash" || acc.type === "petty_cash" ? "BK" : "BB"}${form.direction === "in" ? "M" : "K"}` : null;
  const total = form.lines.reduce((s, l) => s + (Number(l.amount) || 0), 0);
  const needsHigh = total > Number(threshold || 0);
  const lowFunds = form.direction === "out" ? fundsShort(acc, total) : null;
  const canPost = canPostNow(user, total, threshold, "finance.voucher.create");
  const lockedLines = form.source?.type === "reimbursement";

  const submit = async (postNow) => {
    if (!form.account_id) return toast.error("Pilih rekening");
    if (!store.current) return toast.error(COST_OUTLET_REQUIRED);
    if (form.lines.some((l) => !l.coa_id || !(Number(l.amount) > 0))) return toast.error("Lengkapi akun & nominal tiap baris");
    setSaving(true);
    try {
      const saved = await postMoneyOut("/finance/cash-bank/vouchers", {
        direction: form.direction, account_id: form.account_id, date: form.date, counterparty: form.counterparty,
        description: form.description, source: form.source, post_now: postNow, outlet_id: store.apiValue,
        lines: form.lines.map((l) => ({ coa_id: l.coa_id, amount: Number(l.amount), memo: l.memo || null })),
      }, idempotencyConfig(idemKey));
      if (!saved) return;
      const res = unwrap(saved);
      toast.success(postNow ? `${res.doc_no} diposting` : `${res.doc_no} diajukan — menunggu persetujuan`);
      onOpenChange(false);
      onSaved();
    } catch (e) { toast.error(errMsg(e, "Gagal menyimpan voucher")); }
    finally { setSaving(false); }
  };

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="max-w-2xl" data-testid="cb-voucher-dialog">
        <DialogHeader>
          <DialogTitle>{lockedLines ? "Bayar Reimburse" : "Buat Voucher"}</DialogTitle>
          <DialogDescription>
            {kind ? `${kind} · ${KIND_LABEL[kind]}` : "Pilih rekening"} — nomor dibuat otomatis saat disimpan.
          </DialogDescription>
        </DialogHeader>
        <div className="space-y-3">
          <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
            <div className="space-y-1.5">
              <Label htmlFor="cb-v-dir">Arah</Label>
              <SimpleSelect id="cb-v-dir" value={form.direction} onValueChange={set("direction")} disabled={lockedLines}
                options={[{ value: "out", label: "Keluar (bayar)" }, { value: "in", label: "Masuk (terima)" }]}
                testId="cb-voucher-direction" />
            </div>
            <div className="space-y-1.5">
              <Label htmlFor="cb-v-acc">Rekening</Label>
              <SimpleSelect id="cb-v-acc" value={form.account_id} onValueChange={set("account_id")}
                options={[{ value: "", label: "— pilih —" }, ...accounts.map(accountOption)]} testId="cb-voucher-account" />
            </div>
            <div className="space-y-1.5">
              <Label htmlFor="cb-v-date">Tanggal</Label>
              <Input id="cb-v-date" type="date" value={form.date} onChange={(e) => set("date")(e.target.value)}
                data-testid="cb-voucher-date" />
            </div>
            <div className="space-y-1.5">
              <Label htmlFor="cb-v-outlet">Toko</Label>
              <SimpleSelect id="cb-v-outlet" value={store.current} onValueChange={set("outlet_id")} options={store.options}
                testId="cb-voucher-outlet" />
            </div>
          </div>
          <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
            <div className="space-y-1.5">
              <Label htmlFor="cb-v-party">{form.direction === "in" ? "Diterima dari" : "Dibayar ke"}</Label>
              <Input id="cb-v-party" value={form.counterparty} onChange={(e) => set("counterparty")(e.target.value)}
                data-testid="cb-voucher-counterparty" />
            </div>
            <div className="space-y-1.5">
              <Label htmlFor="cb-v-desc">Keterangan</Label>
              <Input id="cb-v-desc" value={form.description} onChange={(e) => set("description")(e.target.value)}
                data-testid="cb-voucher-description" />
            </div>
          </div>
          <div className="space-y-2" data-testid="cb-voucher-lines">
            <Label>Akun lawan</Label>
            {form.lines.map((l, i) => (
              <div key={i} className="grid grid-cols-[1fr_120px_auto] sm:grid-cols-[1fr_140px_1fr_auto] gap-2 items-center">
                <SimpleSelect value={l.coa_id} onValueChange={(v) => setLine(i, "coa_id", v)}
                  options={[{ value: "", label: "— pilih akun —" }, ...coas.filter((c) => c.id !== acc?.gl_account_id).map(coaOption)]}
                  ariaLabel={`Akun baris ${i + 1}`} testId={`cb-voucher-line-coa-${i}`} />
                <MoneyInput value={l.amount} disabled={lockedLines}
                  onValueChange={(v) => setLine(i, "amount", v)} className="text-right tabular-nums"
                  aria-label={`Nominal baris ${i + 1}`} data-testid={`cb-voucher-line-amount-${i}`} />
                <Input value={l.memo} onChange={(e) => setLine(i, "memo", e.target.value)} placeholder="Memo"
                  className="hidden sm:block" aria-label={`Memo baris ${i + 1}`} data-testid={`cb-voucher-line-memo-${i}`} />
                <Button variant="ghost" size="icon-sm" disabled={form.lines.length <= 1 || lockedLines}
                  onClick={() => setForm((f) => ({ ...f, lines: f.lines.filter((_, j) => j !== i) }))}
                  aria-label={`Hapus baris ${i + 1}`} data-testid={`cb-voucher-line-remove-${i}`}>
                  <Trash2 className="h-3.5 w-3.5" />
                </Button>
              </div>
            ))}
            <div className="flex items-center justify-between gap-2 flex-wrap">
              {!lockedLines ? (
                <Button variant="outline" size="sm" onClick={() => setForm((f) => ({ ...f, lines: [...f.lines, blankLine()] }))}
                  data-testid="cb-voucher-add-line">
                  <Plus className="h-4 w-4" />Tambah baris
                </Button>
              ) : <span />}
              <span className="text-sm">Total <span className="font-semibold tabular-nums" data-testid="cb-voucher-total">{fmtRp(total)}</span></span>
            </div>
            {lowFunds && (
              <p className="text-xs text-amber-800 dark:text-amber-400" data-testid="cb-voucher-low-funds">
                {lowFunds.message} Penyetuju harus menulis alasan.
              </p>
            )}
            {needsHigh && (
              <p className="text-xs text-amber-800 dark:text-amber-400" data-testid="cb-voucher-high">
                Di atas {fmtRp(threshold)} — perlu persetujuan Finance Manager.
              </p>
            )}
            {!canPost && <p className="text-xs text-muted-foreground" data-testid="cb-voucher-submit-note">{SUBMIT_NOTE}</p>}
          </div>
        </div>
        <DialogFooter>
          <Button variant="outline" onClick={() => onOpenChange(false)}>Batal</Button>
          {canPost && (
            <Button variant="secondary" onClick={() => submit(true)} disabled={saving} data-testid="cb-voucher-post">
              Simpan & Posting
            </Button>
          )}
          <Button onClick={() => submit(false)} disabled={saving} data-testid="cb-voucher-submit">{SUBMIT_LABEL}</Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}

function PayableReimbursements({ open, onOpenChange, onPick }) {
  const [rows, setRows] = useState([]);
  const [loading, setLoading] = useState(false);
  useEffect(() => {
    if (!open) return;
    setLoading(true);
    api.get("/finance/cash-bank/reimbursements-payable", { scope: false })
      .then((r) => setRows(unwrap(r) || [])).catch((e) => toast.error(errMsg(e, "Gagal memuat reimburse")))
      .finally(() => setLoading(false));
  }, [open]);
  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="max-w-2xl" data-testid="cb-reimburse-dialog">
        <DialogHeader>
          <DialogTitle>Reimburse Siap Dibayar</DialogTitle>
          <DialogDescription>Reimburse karyawan yang sudah disetujui dan belum punya voucher pembayaran.</DialogDescription>
        </DialogHeader>
        <DataTable
          rows={rows} loading={loading} rowTestIdPrefix="cb-reimburse"
          columns={[
            { key: "doc_no", label: "No. Dokumen", nowrap: true },
            { key: "employee_name", label: "Karyawan", primary: true },
            { key: "category", label: "Kategori", hideOnMobile: true, render: (r) => categoryLabel(r.category) },
            { key: "amount", label: "Nominal", numeric: true, render: (r) => fmtRp(r.amount) },
          ]}
          rowAction={(r) => (
            <Button size="sm" variant="outline" onClick={() => onPick(r)} data-testid={`cb-reimburse-pay-${r.doc_no}`}>
              Bayar
            </Button>
          )}
          empty={<EmptyState icon={Receipt} title="Tidak ada reimburse" description="Semua reimburse yang disetujui sudah dibayar." />}
        />
      </DialogContent>
    </Dialog>
  );
}

export default function CashVouchers() {
  const { user } = useAuth();
  const navigate = useNavigate();
  const canCreate = permitted(user, "finance.voucher.create");
  const { accounts, reload: reloadAccounts } = useCashAccounts();
  const [threshold, setThreshold] = useState(5000000);
  const [status, setStatus] = useState("submitted");
  const [kind, setKind] = useState("all");
  const [period, setPeriod] = useState("");
  const [rows, setRows] = useState([]);
  const [loading, setLoading] = useState(true);
  const [dialog, setDialog] = useState({ open: false, preset: null });
  const [rbOpen, setRbOpen] = useState(false);
  const { allOutlets } = useOutletScope();

  useEffect(() => {
    api.get("/finance/cash-bank/settings", { scope: false })
      .then((r) => setThreshold(unwrap(r)?.approval_threshold ?? 5000000)).catch(() => {});
  }, []);
  const load = useCallback(async () => {
    setLoading(true);
    const params = { ...(status !== "all" ? { status } : {}), ...(kind !== "all" ? { kind } : {}), ...(period ? { period } : {}) };
    try { setRows(unwrap(await api.get("/finance/cash-bank/vouchers", { params, scope: false })) || []); }
    catch (e) { toast.error(errMsg(e, "Gagal memuat voucher")); }
    finally { setLoading(false); }
  }, [status, kind, period]);
  useEffect(() => { load(); }, [load]);

  const act = useCallback(async (row, action) => {
    let body = {};
    if (action === "approve") {
      const ok = await confirmApprove({ label: KIND_LABEL[row.kind] || "Voucher Kas/Bank", title: row.doc_no,
        party: row.counterparty, summary: row.description, amount: Number(row.total || 0), effect: "Jurnal langsung diposting.",
        funds: row.direction === "out" ? fundsShort(accounts.find((a) => a.id === row.account_id), row.total) : null });
      if (!ok) return;
      body = withReason(ok);
    } else {
      const reason = await promptDialog({
        title: action === "reject" ? "Tolak voucher?" : "Batalkan voucher?",
        description: action === "void" && row.status === "posted"
          ? `${row.doc_no} sudah diposting — jurnalnya akan dibalik dengan jurnal pembalik.` : row.doc_no,
        label: "Alasan", required: true, multiline: true, destructive: true,
        confirmText: action === "reject" ? "Tolak" : "Batalkan voucher", testId: `cb-voucher-${action}`,
      });
      if (reason == null) return;
      body = { reason };
    }
    try {
      if (!(await postMoneyOut(`/finance/cash-bank/vouchers/${row.id}/${action}`, body))) return;
      toast.success({ approve: "Voucher diposting", reject: "Voucher ditolak", void: "Voucher dibatalkan" }[action]);
      load(); reloadAccounts();
    } catch (e) { toast.error(errMsg(e, "Gagal memproses voucher")); }
  }, [load, accounts, reloadAccounts]);

  const columns = useMemo(() => [
    { key: "doc_no", label: "No. Voucher", sortable: true, nowrap: true },
    { key: "date", label: "Tanggal", sortable: true, render: (v) => fmtDate(v.date) },
    { key: "account_name", label: "Rekening", hideOnMobile: true },
    { key: "counterparty", label: "Pihak / Keterangan", primary: true,
      render: (v) => (
        <div className="max-w-[260px]">
          <div className="truncate">{v.counterparty || v.description || "—"}</div>
          {v.counterparty && v.description && <div className="text-xs text-muted-foreground truncate">{v.description}</div>}
        </div>
      ) },
    { key: "total", label: "Nominal", numeric: true, sortable: true,
      render: (v) => <span className={v.direction === "in" ? "text-emerald-700 dark:text-emerald-400" : ""}>
        {v.direction === "in" ? "+" : "−"}{fmtRp(v.total)}</span> },
    { key: "status", label: "Status", render: (v) => <StatusPill status={v.status} /> },
  ], []);

  const rowAction = (v) => {
    const canDecide = canApproveAmount(user, v.total, threshold);
    return (
      <RowActions
        testId={`cb-voucher-actions-${v.doc_no}`}
        primary={v.status === "submitted" && canDecide && canDecideOwn(user, v)
          ? (
            <AsyncButton size="sm" variant="outline" busyText="Memproses…" onClick={() => act(v, "approve")}
              data-testid={`cb-voucher-approve-${v.doc_no}`}>
              <Check /> Setujui
            </AsyncButton>
          ) : null}
        items={[
          { label: "Tolak", icon: X, destructive: true, hidden: !(v.status === "submitted" && canDecide),
            onSelect: () => act(v, "reject"), testId: `cb-voucher-reject-${v.doc_no}` },
          { label: "Lihat jurnal", icon: BookOpen, hidden: !v.journal_entry_id,
            onSelect: () => navigate(`/finance/journals/${v.journal_entry_id}`), testId: `cb-voucher-je-${v.doc_no}` },
          { label: "Batalkan", icon: Ban, destructive: true,
            hidden: ["void", "rejected"].includes(v.status) || !(canCreate || canDecide),
            onSelect: () => act(v, "void"), testId: `cb-voucher-void-${v.doc_no}` },
        ]}
      />
    );
  };

  const pickReimbursement = (r) => {
    setRbOpen(false);
    const pc = accounts.find((a) => a.type === "petty_cash") || accounts.find((a) => a.type === "cash") || accounts[0];
    setDialog({ open: true, preset: {
      direction: "out", account_id: pc?.id || "", counterparty: r.employee_name || "",
      description: `Reimburse ${r.doc_no} — ${r.description || categoryLabel(r.category)}`,
      lines: [{ coa_id: "", amount: String(r.amount), memo: `${r.doc_no} ${categoryLabel(r.category)}` }],
      source: { type: "reimbursement", id: r.id }, outlet_id: r.outlet_id || "",
    } });
  };

  return (
    <div className="space-y-3 lg:space-y-4" data-testid="cb-vouchers">
      <PageHeader
        icon={FileText}
        title="Voucher"
        subtitle={`BKM/BKK (kas) & BBM/BBK (bank). Di atas ${fmtRp(threshold)} perlu Finance Manager; disetujui → jurnal otomatis.`}
        actions={canCreate ? (
          <div className="flex items-center gap-2 flex-wrap">
            <Button variant="outline" onClick={() => setRbOpen(true)} data-testid="cb-voucher-reimburse">
              <Banknote className="h-4 w-4" />Bayar Reimburse
            </Button>
            <Button onClick={() => setDialog({ open: true, preset: null })} disabled={!accounts.length}
              data-testid="cb-voucher-new">
              <Plus className="h-4 w-4" />Buat Voucher
            </Button>
          </div>
        ) : null}
      />
      <div className="glass-card overflow-hidden" data-testid="cb-vouchers-card">
        <ListToolbar testId="cb-voucher-toolbar">
          <StatusTabs value={status} onChange={setStatus} options={STATUS_TABS} ariaLabel="Filter status voucher"
            testId="cb-voucher-status" tabTestId={(k) => `cb-voucher-tab-${k}`} />
          <SimpleSelect value={kind} onValueChange={setKind} options={KIND_OPTIONS} className="w-[200px]"
            ariaLabel="Jenis voucher" testId="cb-voucher-kind" />
          <SimpleSelect value={period} onValueChange={setPeriod} options={PERIODS} className="w-[170px]"
            ariaLabel="Periode" testId="cb-voucher-period" />
        </ListToolbar>
        <DataTable
          columns={columns} rows={rows} loading={loading} rowTestIdPrefix="cb-voucher" rowAction={rowAction}
          defaultSort={{ key: "date", dir: "desc" }}
          renderExpanded={(v) => (
            <div className="px-4 py-3 text-sm space-y-1" data-testid={`cb-voucher-detail-${v.doc_no}`}>
              {(v.lines || []).map((l, i) => (
                <div key={i} className="flex justify-between gap-3">
                  <span>{l.coa_code} {l.coa_name}{l.memo ? <span className="text-muted-foreground"> · {l.memo}</span> : null}</span>
                  <span className="tabular-nums">{fmtRp(l.amount)}</span>
                </div>
              ))}
              <div className="text-xs text-muted-foreground pt-1">
                Toko: {v.outlet_id ? allOutlets.find((o) => o.id === v.outlet_id)?.name || "—" : "Pusat"}
              </div>
              {v.journal_doc_no && (
                <div className="text-xs text-muted-foreground pt-1">
                  Jurnal <Link className="underline" to={`/finance/journals/${v.journal_entry_id}`}>{v.journal_doc_no}</Link>
                </div>
              )}
              {(v.rejection_reason || v.void_reason) && (
                <div className="text-xs text-muted-foreground">Alasan: {v.rejection_reason || v.void_reason}</div>
              )}
              {(v.low_funds_notes || []).map((n) => (
                <div key={n.at} className="text-xs text-muted-foreground">Saldo kurang, dilanjutkan {n.by_name}: {n.reason}</div>
              ))}
            </div>
          )}
          empty={
            <EmptyState icon={FileText} title="Belum ada voucher"
              description={accounts.length ? "Catat kas/bank masuk & keluar dengan voucher bernomor — jurnal dibuat otomatis."
                : "Tambahkan rekening dulu di tab Rekening."} />
          }
        />
      </div>
      <VoucherDialog open={dialog.open} preset={dialog.preset} accounts={accounts} threshold={threshold}
        onOpenChange={(o) => setDialog((d) => ({ ...d, open: o }))} onSaved={load} />
      <PayableReimbursements open={rbOpen} onOpenChange={setRbOpen} onPick={pickReimbursement} />
    </div>
  );
}
