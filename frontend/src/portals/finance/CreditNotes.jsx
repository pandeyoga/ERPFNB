/** CreditNotes — Nota & Refund (audit 30 Nov F3c, K7). Satu komponen untuk tiga tempat:
 *   kind "ar_credit_note" → Piutang › Credit note & refund   (/finance/ar?tab=credit-notes)   CN-YYMM-0001
 *   kind "ap_debit_note"  → Hutang › Retur & debit note       (/finance/ap?tab=debit-notes)   DN-YYMM-0001
 *   kind "sales_refund"   → Penjualan › Refund penjualan      (/finance/sales-refunds)        RFD-YYMM-0001
 * Penyelesaian: "Potong tagihan" (mengurangi sisa piutang/hutang) atau "Refund" (uang keluar/masuk lewat rekening
 * Kas & Bank). Persetujuan & ambang sama dengan voucher kas/bank; disetujui → jurnal otomatis (+ stok keluar untuk
 * retur barang); batal setelah posting → jurnal pembalik, saldo & stok dikembalikan.
 */
import { useCallback, useEffect, useMemo, useState } from "react";
import { Link, useNavigate } from "react-router-dom";
import { Undo2, Plus, Check, X, Ban, BookOpen, FileMinus, RotateCcw } from "lucide-react";
import api, { unwrap } from "@/lib/api";
import { useAuth } from "@/lib/auth";
import { permitted } from "@/lib/portalGate";
import { fmtRp, fmtDate, todayJakartaISO, fmtQty } from "@/lib/format";
import useOutletScope from "@/hooks/useOutletScope";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { MoneyInput, QtyInput } from "@/components/shared/NumberInput";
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
import { postMoneyOut } from "@/components/shared/lowFunds";
import { toast } from "sonner";
import { SUBMIT_LABEL, SUBMIT_NOTE, canApproveAmount, canDecideOwn, canPostNow, errMsg, periodOptions } from "./cashBankShared";

const KINDS = {
  ar_credit_note: {
    title: "Credit note & refund", icon: FileMinus, tid: "cn-ar", create: "Buat Credit Note",
    subtitle: "Kurangi tagihan pelanggan (retur, diskon, keluhan) atau kembalikan uang atas invoice yang sudah dibayar.",
    sourceLabel: "AR invoice", party: "Pelanggan", emptyHint: "Belum ada credit note pelanggan.",
  },
  ap_debit_note: {
    title: "Retur & debit note", icon: RotateCcw, tid: "cn-ap", create: "Buat Debit Note",
    subtitle: "Retur barang ke supplier (stok keluar) atau koreksi harga — memotong hutang atau dicatat sebagai refund dari supplier.",
    sourceLabel: "Tagihan supplier (GR)", party: "Supplier", emptyHint: "Belum ada retur/debit note supplier.",
  },
  sales_refund: {
    title: "Refund penjualan", icon: Undo2, tid: "cn-sales", create: "Buat Refund",
    subtitle: "Refund ke pembeli toko (tunai/QRIS/kartu/marketplace) — membalik pendapatan & pajak penjualan.",
    sourceLabel: "Penjualan harian", party: "Metode bayar", emptyHint: "Belum ada refund penjualan.",
  },
};
const SETTLEMENT_OPTIONS = [
  { value: "offset", label: "Potong tagihan" },
  { value: "refund", label: "Refund (uang dikembalikan)" },
];
/** Angka di pilihan dokumen = yang masih bisa dibuatkan nota, bukan sisa tagihannya (nota juga bisa atas yang sudah dibayar). */
const ROOM = { ar_credit_note: "bisa di-credit", ap_debit_note: "bisa di-debit", sales_refund: "bisa di-refund" };
const CHANNELS = ["Tunai", "QRIS", "Kartu debit/kredit", "Transfer", "Marketplace/aplikasi"]
  .map((c) => ({ value: c, label: c }));
const STATUS_TABS = [
  { key: "submitted", label: "Menunggu" },
  { key: "posted", label: "Posted" },
  { key: "all", label: "Semua" },
  { key: "rejected", label: "Ditolak" },
  { key: "void", label: "Void" },
];
const PERIODS = periodOptions();
const num = (v) => Number(v) || 0;

function NoteDialog({ open, onOpenChange, kind, meta, onSaved }) {
  const cfg = KINDS[kind];
  const { user } = useAuth();
  const { scopedOutlets: outlets } = useOutletScope("", { form: true });
  const [sources, setSources] = useState([]);
  const [form, setForm] = useState(null);
  const [saving, setSaving] = useState(false);
  const [lastOpen, setLastOpen] = useState(false);
  if (open !== lastOpen) {
    setLastOpen(open);
    if (open) {
      setForm({ source_id: "", settlement: "offset", amount: "", tax_amount: "", refund_account_id: "", date: todayJakartaISO(),
        reason: "", outlet_id: "", payment_channel: "Tunai", qty: {} });
    }
  }
  useEffect(() => {
    if (!open) return;
    api.get("/finance/credit-notes/sources", { params: { kind }, scope: false })
      .then((r) => setSources(unwrap(r) || [])).catch((e) => toast.error(errMsg(e, "Gagal memuat dokumen sumber")));
  }, [open, kind]);
  const src = useMemo(() => sources.find((s) => s.id === form?.source_id), [sources, form?.source_id]);
  if (!form) return null;
  const set = (k) => (v) => setForm((f) => ({ ...f, [k]: v }));
  const pickSource = (id) => {
    const s = sources.find((x) => x.id === id);
    setForm((f) => ({ ...f, source_id: id, qty: {},
      settlement: kind === "sales_refund" ? "refund" : (num(s?.outstanding) > 0.01 ? "offset" : "refund"),
      outlet_id: s?.outlet_id || f.outlet_id }));
  };
  const settlement = kind === "sales_refund" ? "refund" : form.settlement;
  const apLines = kind === "ap_debit_note" ? (src?.lines || []) : [];
  const returnTotal = apLines.reduce((s, l) => {
    const q = num(form.qty[l.line_index]);
    return s + q * num(l.unit_cost) * (1 + num(l.tax_rate));
  }, 0);
  const hasReturn = apLines.some((l) => num(form.qty[l.line_index]) > 0);
  const total = hasReturn ? Math.round(returnTotal) : num(form.amount);
  const threshold = meta?.approval_threshold ?? 5000000;
  const canPost = canPostNow(user, total, threshold, "finance.refund.create");
  const accounts = (meta?.refund_accounts || [])
    .filter((a) => kind !== "sales_refund" || !a.outlet_id || !form.outlet_id || a.outlet_id === form.outlet_id);

  const submit = async (postNow) => {
    if (kind !== "sales_refund" && !form.source_id) return toast.error(`Pilih ${cfg.sourceLabel}`);
    if (kind === "sales_refund" && !form.source_id && !form.outlet_id) return toast.error("Pilih toko");
    if (!(total > 0)) return toast.error(kind === "ap_debit_note" ? "Isi qty retur atau nominal koreksi" : "Isi nominal");
    if (settlement === "refund" && !form.refund_account_id) return toast.error("Pilih rekening refund");
    if (!form.reason.trim()) return toast.error("Alasan wajib diisi");
    const body = { kind, reason: form.reason, date: form.date, settlement, post_now: postNow,
      ...(settlement === "refund" ? { refund_account_id: form.refund_account_id } : {}) };
    if (kind === "ar_credit_note") Object.assign(body, { invoice_id: form.source_id, amount: num(form.amount) });
    if (kind === "ap_debit_note") {
      Object.assign(body, { ap_id: form.source_id });
      if (hasReturn) body.lines = apLines.filter((l) => num(form.qty[l.line_index]) > 0)
        .map((l) => ({ line_index: l.line_index, qty: num(form.qty[l.line_index]) }));
      else body.amount = num(form.amount);
    }
    if (kind === "sales_refund") Object.assign(body, { amount: num(form.amount), payment_channel: form.payment_channel,
      ...(form.source_id ? { daily_sales_id: form.source_id } : { outlet_id: form.outlet_id, tax_amount: num(form.tax_amount) }) });
    setSaving(true);
    try {
      const saved = await postMoneyOut("/finance/credit-notes", body);
      if (!saved) return;
      const res = unwrap(saved);
      toast.success(postNow ? `${res.doc_no} diposting` : `${res.doc_no} diajukan — menunggu persetujuan`);
      onOpenChange(false);
      onSaved();
    } catch (e) { toast.error(errMsg(e, "Gagal menyimpan")); }
    finally { setSaving(false); }
  };

  const tid = cfg.tid;
  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="max-w-2xl" data-testid={`${tid}-dialog`}>
        <DialogHeader>
          <DialogTitle>{cfg.create}</DialogTitle>
          <DialogDescription>Nomor dibuat otomatis saat disimpan.</DialogDescription>
        </DialogHeader>
        <div className="space-y-3">
          <div className="space-y-1.5">
            <Label htmlFor={`${tid}-source`}>{cfg.sourceLabel}{kind === "sales_refund" ? " (opsional)" : ""}</Label>
            <SimpleSelect id={`${tid}-source`} value={form.source_id} onValueChange={pickSource} testId={`${tid}-source`}
              options={[{ value: "", label: kind === "sales_refund" ? "— tanpa referensi —" : "— pilih —" },
                ...sources.map((s) => ({ value: s.id, disabled: !!s.blocked,
                  label: `${s.doc_no || "—"} · ${s.party || ""} · ${s.blocked || `${ROOM[kind]} ${fmtRp(s.creditable)}`}` }))]} />
            {src && kind !== "sales_refund" && (
              <p className="text-xs text-muted-foreground" data-testid={`${tid}-source-info`}>
                Total {fmtRp(src.total)} · sisa tagihan {fmtRp(src.outstanding)} · {ROOM[kind]} {fmtRp(src.creditable)}
              </p>
            )}
          </div>
          {kind === "sales_refund" && !form.source_id && (
            <div className="space-y-1.5">
              <Label htmlFor={`${tid}-outlet`}>Toko</Label>
              <SimpleSelect id={`${tid}-outlet`} value={form.outlet_id} onValueChange={set("outlet_id")} testId={`${tid}-outlet`}
                options={[{ value: "", label: "— pilih toko —" }, ...outlets.map((o) => ({ value: o.id, label: o.name }))]} />
            </div>
          )}
          {apLines.length > 0 && (
            <div className="space-y-2" data-testid={`${tid}-lines`}>
              <Label>Barang diretur (kosongkan untuk koreksi harga)</Label>
              {apLines.map((l) => (
                <div key={l.line_index} className="grid grid-cols-[1fr_110px] gap-2 items-center text-sm">
                  <span className="truncate">
                    {l.item_name} <span className="text-xs text-muted-foreground">· maks {fmtQty(l.returnable)} {l.unit} @ {fmtRp(l.unit_cost)}</span>
                  </span>
                  <QtyInput
                    value={form.qty[l.line_index] ?? ""} disabled={!(l.returnable > 0)}
                    onValueChange={(v) => setForm((f) => ({ ...f, qty: { ...f.qty, [l.line_index]: v } }))}
                    className="text-right tabular-nums" aria-label={`Qty retur ${l.item_name}`}
                    data-testid={`${tid}-qty-${l.line_index}`} />
                </div>
              ))}
            </div>
          )}
          <div className="grid grid-cols-1 sm:grid-cols-3 gap-3">
            {kind !== "sales_refund" && (
              <div className="space-y-1.5">
                <Label htmlFor={`${tid}-settlement`}>Penyelesaian</Label>
                <SimpleSelect id={`${tid}-settlement`} value={form.settlement} onValueChange={set("settlement")}
                  options={SETTLEMENT_OPTIONS} testId={`${tid}-settlement`} />
              </div>
            )}
            {kind === "sales_refund" && (
              <div className="space-y-1.5">
                <Label htmlFor={`${tid}-channel`}>Metode bayar asal</Label>
                <SimpleSelect id={`${tid}-channel`} value={form.payment_channel} onValueChange={set("payment_channel")}
                  options={CHANNELS} testId={`${tid}-channel`} />
              </div>
            )}
            <div className="space-y-1.5">
              <Label htmlFor={`${tid}-amount`}>Nominal (termasuk pajak)</Label>
              <MoneyInput id={`${tid}-amount`} className="text-right tabular-nums"
                value={hasReturn ? String(total) : form.amount} disabled={hasReturn}
                onValueChange={set("amount")} data-testid={`${tid}-amount`} />
            </div>
            <div className="space-y-1.5">
              <Label htmlFor={`${tid}-date`}>Tanggal</Label>
              <Input id={`${tid}-date`} type="date" value={form.date} onChange={(e) => set("date")(e.target.value)}
                data-testid={`${tid}-date`} />
            </div>
          </div>
          <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
            {settlement === "refund" && (
              <div className="space-y-1.5">
                <Label htmlFor={`${tid}-account`}>{kind === "ap_debit_note" ? "Rekening penerima" : "Rekening pembayar refund"}</Label>
                <SimpleSelect id={`${tid}-account`} value={form.refund_account_id} onValueChange={set("refund_account_id")}
                  testId={`${tid}-account`}
                  options={[{ value: "", label: accounts.length ? "— pilih rekening —" : "Belum ada rekening (Kas & Bank)" },
                    ...accounts.map((a) => ({ value: a.id, label: `${a.name}${a.code ? ` (${a.code})` : ""}` }))]} />
              </div>
            )}
            {kind === "sales_refund" && !form.source_id && (
              <div className="space-y-1.5">
                <Label htmlFor={`${tid}-tax`}>Pajak termasuk (PB1)</Label>
                <MoneyInput id={`${tid}-tax`} className="text-right tabular-nums"
                  value={form.tax_amount} onValueChange={set("tax_amount")} data-testid={`${tid}-tax`} />
              </div>
            )}
          </div>
          <div className="space-y-1.5">
            <Label htmlFor={`${tid}-reason`}>Alasan</Label>
            <Input id={`${tid}-reason`} value={form.reason} onChange={(e) => set("reason")(e.target.value)}
              placeholder={kind === "ap_debit_note" ? "mis. barang rusak / tidak sesuai PO" : "mis. pesanan salah / komplain"}
              data-testid={`${tid}-reason`} />
          </div>
          <div className="flex items-center justify-between gap-2 text-sm">
            <span className="text-muted-foreground">
              {settlement === "refund" ? "Uang dikembalikan lewat rekening" : "Mengurangi sisa tagihan"}
            </span>
            <span>Total <span className="font-semibold tabular-nums" data-testid={`${tid}-total`}>{fmtRp(total)}</span></span>
          </div>
          {total > threshold && (
            <p className="text-xs text-amber-800 dark:text-amber-400" data-testid={`${tid}-high`}>
              Di atas {fmtRp(threshold)} — perlu persetujuan Finance Manager.
            </p>
          )}
          {!canPost && <p className="text-xs text-muted-foreground" data-testid={`${tid}-submit-note`}>{SUBMIT_NOTE}</p>}
        </div>
        <DialogFooter>
          <Button variant="outline" onClick={() => onOpenChange(false)}>Batal</Button>
          {canPost && (
            <Button variant="secondary" onClick={() => submit(true)} disabled={saving} data-testid={`${tid}-post`}>
              Simpan & Posting
            </Button>
          )}
          <Button onClick={() => submit(false)} disabled={saving} data-testid={`${tid}-submit`}>{SUBMIT_LABEL}</Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}

export default function CreditNotes({ kind = "ar_credit_note" }) {
  const cfg = KINDS[kind];
  const tid = cfg.tid;
  const { user } = useAuth();
  const navigate = useNavigate();
  const canCreate = permitted(user, "finance.refund.create");
  const [meta, setMeta] = useState(null);
  const [status, setStatus] = useState("submitted");
  const [period, setPeriod] = useState("");
  const [rows, setRows] = useState([]);
  const [loading, setLoading] = useState(true);
  const [open, setOpen] = useState(false);
  const threshold = meta?.approval_threshold ?? 5000000;

  useEffect(() => {
    api.get("/finance/credit-notes/meta", { scope: false }).then((r) => setMeta(unwrap(r))).catch(() => {});
  }, []);
  const load = useCallback(async () => {
    setLoading(true);
    const params = { kind, ...(status !== "all" ? { status } : {}), ...(period ? { period } : {}) };
    try { setRows(unwrap(await api.get("/finance/credit-notes", { params, scope: false })) || []); }
    catch (e) { toast.error(errMsg(e, "Gagal memuat data")); }
    finally { setLoading(false); }
  }, [kind, status, period]);
  useEffect(() => { load(); }, [load]);

  const act = useCallback(async (row, action) => {
    let body = {};
    if (action === "approve") {
      const ok = await confirmApprove({ label: cfg.title, title: row.doc_no, party: row.counterparty,
        summary: [row.reason, row.payment_channel].filter(Boolean).join(" · "),
        amount: Number(row.total || 0), effect: "Jurnal langsung diposting." });
      if (!ok) return;
    } else {
      const reason = await promptDialog({
        title: action === "reject" ? `Tolak ${row.doc_no}?` : `Batalkan ${row.doc_no}?`,
        description: action === "void" && row.status === "posted"
          ? "Sudah diposting — jurnalnya dibalik, sisa tagihan/hutang dan stok retur dikembalikan." : row.reason,
        label: "Alasan", required: true, multiline: true, destructive: true,
        confirmText: action === "reject" ? "Tolak" : "Batalkan", testId: `${tid}-${action}`,
      });
      if (reason == null) return;
      body = { reason };
    }
    try {
      if (!(await postMoneyOut(`/finance/credit-notes/${row.id}/${action}`, body))) return;
      toast.success({ approve: "Diposting", reject: "Ditolak", void: "Dibatalkan" }[action]);
      load();
    } catch (e) { toast.error(errMsg(e, "Gagal memproses")); }
  }, [load, tid, cfg.title]);

  const columns = useMemo(() => [
    { key: "doc_no", label: "No. Dokumen", sortable: true, nowrap: true },
    { key: "date", label: "Tanggal", sortable: true, render: (r) => fmtDate(r.date) },
    { key: "ref", label: cfg.sourceLabel, hideOnMobile: true, render: (r) => r.ref?.doc_no || "—" },
    { key: "counterparty", label: `${cfg.party} / Alasan`, primary: true,
      render: (r) => (
        <div className="max-w-[260px]">
          <div className="truncate">{r.counterparty || r.payment_channel || "—"}</div>
          <div className="text-xs text-muted-foreground truncate">{r.reason}</div>
        </div>
      ) },
    { key: "settlement", label: "Penyelesaian", hideOnMobile: true,
      render: (r) => (r.settlement === "refund" ? `Refund · ${r.refund_account_name || ""}` : "Potong tagihan") },
    { key: "total", label: "Nominal", numeric: true, sortable: true, render: (r) => fmtRp(r.total) },
    { key: "status", label: "Status", render: (r) => <StatusPill status={r.status} /> },
  ], [cfg]);

  const rowAction = (r) => {
    const canDecide = canApproveAmount(user, r.total, threshold);
    return (
      <RowActions
        testId={`${tid}-actions-${r.doc_no}`}
        primary={r.status === "submitted" && canDecide && canDecideOwn(user, r)
          ? { label: "Setujui", icon: Check, onClick: () => act(r, "approve"), testId: `${tid}-approve-${r.doc_no}` } : null}
        items={[
          { label: "Tolak", icon: X, destructive: true, hidden: !(r.status === "submitted" && canDecide),
            onSelect: () => act(r, "reject"), testId: `${tid}-reject-${r.doc_no}` },
          { label: "Lihat jurnal", icon: BookOpen, hidden: !r.journal_entry_id,
            onSelect: () => navigate(`/finance/journals/${r.journal_entry_id}`), testId: `${tid}-je-${r.doc_no}` },
          { label: "Batalkan", icon: Ban, destructive: true,
            hidden: ["void", "rejected"].includes(r.status) || !(canCreate || canDecide),
            onSelect: () => act(r, "void"), testId: `${tid}-void-${r.doc_no}` },
        ]}
      />
    );
  };

  return (
    <div className="space-y-3 lg:space-y-4" data-testid="credit-notes-page" data-kind={kind}>
      <PageHeader
        icon={cfg.icon}
        title={cfg.title}
        subtitle={cfg.subtitle}
        actions={canCreate ? (
          <Button onClick={() => setOpen(true)} data-testid={`${tid}-new`}>
            <Plus className="h-4 w-4" />{cfg.create}
          </Button>
        ) : null}
      />
      <div className="glass-card overflow-hidden" data-testid={`${tid}-card`}>
        <ListToolbar testId="credit-notes-toolbar">
          <StatusTabs value={status} onChange={setStatus} options={STATUS_TABS} ariaLabel="Filter status"
            testId={`${tid}-status`} tabTestId={(k) => `${tid}-tab-${k}`} />
          <SimpleSelect value={period} onValueChange={setPeriod} options={PERIODS} className="w-[170px]"
            ariaLabel="Periode" testId={`${tid}-period`} />
        </ListToolbar>
        <DataTable
          columns={columns} rows={rows} loading={loading} rowTestIdPrefix={tid} rowAction={rowAction}
          defaultSort={{ key: "date", dir: "desc" }}
          renderExpanded={(r) => (
            <div className="px-4 py-3 text-sm space-y-1" data-testid={`${tid}-detail-${r.doc_no}`}>
              {(r.lines || []).map((l) => (
                <div key={l.line_index} className="flex justify-between gap-3">
                  <span>{l.item_name} · {fmtQty(l.qty)} {l.unit} @ {fmtRp(l.unit_cost)}</span>
                  <span className="tabular-nums">{fmtRp(l.net + l.tax)}</span>
                </div>
              ))}
              <div className="flex justify-between gap-3 text-muted-foreground">
                <span>DPP {fmtRp(r.net_amount)} · pajak {fmtRp(r.tax_amount)}</span>
                <span>{r.created_by_name}</span>
              </div>
              {r.journal_doc_no && (
                <div className="text-xs text-muted-foreground">
                  Jurnal <Link className="underline" to={`/finance/journals/${r.journal_entry_id}`}>{r.journal_doc_no}</Link>
                </div>
              )}
              {(r.rejection_reason || r.void_reason) && (
                <div className="text-xs text-muted-foreground">Alasan: {r.rejection_reason || r.void_reason}</div>
              )}
              {(r.low_funds_notes || []).map((n) => (
                <div key={n.at} className="text-xs text-muted-foreground">Saldo kurang, dilanjutkan {n.by_name}: {n.reason}</div>
              ))}
            </div>
          )}
          empty={<EmptyState icon={cfg.icon} title={cfg.emptyHint}
            description="Dokumen bernomor otomatis; disetujui → jurnal dibuat otomatis." />}
        />
      </div>
      <NoteDialog open={open} onOpenChange={setOpen} kind={kind} meta={meta} onSaved={load} />
    </div>
  );
}

export const ARCreditNotes = () => <CreditNotes kind="ar_credit_note" />;
export const APDebitNotes = () => <CreditNotes kind="ap_debit_note" />;

/** Halaman Penjualan › Refund penjualan (/finance/sales-refunds). */
export function SalesRefunds() {
  return <CreditNotes kind="sales_refund" />;
}
