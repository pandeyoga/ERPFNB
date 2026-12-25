/** AR Invoice Dialogs — extracted from ARInvoiceList.jsx for maintainability */
import { useState, useEffect } from "react";
import {
  Plus, FileText, DollarSign, X, Loader2, Edit2, Send, Bell, Mail, MessageSquare,
} from "lucide-react";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { MoneyInput, QtyInput } from "@/components/shared/NumberInput";
import { Label } from "@/components/ui/label";
import { Badge } from "@/components/ui/badge";
import { Textarea } from "@/components/ui/textarea";
import DataTable from "@/components/shared/DataTable";
import StatusPill from "@/components/shared/StatusPill";
import { Dialog, DialogContent, DialogHeader, DialogTitle, DialogFooter, DialogDescription } from "@/components/ui/dialog";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import api from "@/lib/api";
import { newIdempotencyKey, idempotencyConfig } from "@/lib/idempotency";
import { toast } from "sonner";
import { formatCurrency, formatDateID, todayJakartaISO, fmtPct } from "@/lib/format";
import { useScope } from "@/contexts/ScopeContext";
import useOutletScope from "@/hooks/useOutletScope";
import SimpleSelect from "@/components/shared/SimpleSelect";
import { useAuth } from "@/lib/auth";
import { permitted } from "@/lib/portalGate";
import { canDecideOwn, hasSodOverride, isComposer } from "../cashBankShared";

/** Draf invoice dikirim pemegang izin kirim, dan selalu orang lain dari yang membuat atau mengubahnya (M-473; server: `enforce_sod`). */
export const canSendInvoice = (user, inv) => inv.status === "draft" && !inv.returned_at && permitted(user, "finance.ar.send") && canDecideOwn(user, inv);

/** Mengembalikan ke pembuatnya = hak yang sama dengan mengirim; draf buatan sendiri cukup diubah atau dibatalkan. */
export const canReturnDraft = (user, inv) => canSendInvoice(user, inv) && inv.created_by !== user?.id;
/** Diajukan lagi oleh penyusunnya; orang lain yang ingin memperbaiki mengubah drafnya dulu, jadi ikut menyusun. */
export const canResubmitDraft = (user, inv) => inv.status === "draft" && !!inv.returned_at && isComposer(user, inv)
  && permitted(user, ["finance.ar.create", "finance.ar.update"]);
export const canCancelDraft = (user, inv) => inv.status === "draft" && (isComposer(user, inv) || permitted(user, "finance.ar.send"));

/** Yang membuat draf belum layak ditagihkan (server: `_assert_billable`), atau null. */
function draftProblem(form, total) {
  if (!form.lines.length) return "Minimal 1 baris";
  if (!form.customer_name && !form.customer_id) return "Nama customer wajib diisi";
  const i = form.lines.findIndex((l) => !(l.description || "").trim());
  if (i >= 0) return `Baris ${i + 1}: deskripsi wajib diisi`;
  const noQty = form.lines.findIndex((l) => !(Number(l.qty) > 0));
  if (noQty >= 0) return `Isi jumlah baris ${noQty + 1} (lebih dari 0)`;
  return total > 0 ? null : "Total invoice masih Rp 0. Isi harga barisnya dulu";
}

/** Keterangan di draf untuk yang tidak bisa mengirimnya: siapa yang ditunggu. */
export function DraftWaitNote({ invoice, user }) {
  if (invoice.status === "draft" && invoice.returned_at) return (
    <p className="text-xs text-amber-800 dark:text-amber-400 break-words" data-testid={`draft-returned-${invoice.invoice_no}`}>
      Dikembalikan, perlu diperbaiki: {invoice.return_reason}
    </p>
  );
  if (invoice.status !== "draft" || canSendInvoice(user, invoice)) return null;
  return (
    <p className="text-xs text-muted-foreground" data-testid={`draft-wait-${invoice.invoice_no}`}>
      {permitted(user, "finance.ar.send") ? "Anda membuat atau mengubah draf ini. Menunggu dikirim manajer keuangan lain" : "Menunggu dikirim manajer keuangan"}
    </p>
  );
}


// ── PPN keluaran (P1-1; audit L-13): estimasi memakai ketentuan Profil Pajak pada tanggal invoice — angka final
// dihitung server (12% × DPP nilai lain 11/12, dibulatkan rupiah per dokumen). Non-PKP → baris PPN dimatikan.
function usePpnTerms(date) {
  const [terms, setTerms] = useState(null);
  useEffect(() => {
    if (!date) return;
    let alive = true;
    api.get("/tax/profile/terms", { params: { date } })
      .then((r) => { if (alive) setTerms(r.data?.data || null); })
      .catch(() => { if (alive) setTerms(null); });
    return () => { alive = false; };
  }, [date]);
  return terms;
}

function ppnFactor(terms) {
  const [n, d] = terms?.factor || [1, 1];
  return (terms?.rate ?? 0.12) * (n / d);
}

function estimatePpn(lines, terms) {
  const base = lines.reduce((s, l) => (l.include_ppn ? s + (l.qty * l.unit_price - (l.discount || 0)) : s), 0);
  return Math.round(base * ppnFactor(terms));
}

function ppnLabel(terms) {
  if (!terms) return "PPN";
  const pct = Math.round((terms.rate || 0) * 100);
  return terms.factor && terms.factor[0] !== terms.factor[1] ? `PPN ${fmtPct(pct, 2)} × DPP ${terms.factor[0]}/${terms.factor[1]}` : `PPN ${fmtPct(pct, 2)}`;
}

function useNonPkpGuard(terms, setForm) {
  useEffect(() => {
    if (terms?.is_pkp === false) {
      setForm((f) => (f.lines.some((l) => l.include_ppn) ? { ...f, lines: f.lines.map((l) => ({ ...l, include_ppn: false })) } : f));
    }
  }, [terms, setForm]);
}


const blankInvoice = (scope, user) => ({
  customer_id: "", customer_name: "", customer_npwp: "", customer_address: "",
  channel: "b2b", invoice_date: todayJakartaISO(),
  credit_terms_days: 30, notes: "", outlet_id: scope.level === "outlet" ? scope.outletId : "",
  auto_post: hasSodOverride(user),
  lines: [{ description: "", qty: 1, unit_price: 0, discount: 0, include_ppn: true, ppn_rate: 0.12 }],
});

export function InvoiceCreateDialog({ open, onOpenChange, onCreated }) {
  const [customers, setCustomers] = useState([]);
  const { scopedOutlets: outlets } = useOutletScope("", { form: true }); // toko Master Data, bukan toko situs publik (M-475)
  const { scope } = useScope(); // konteks satu toko = nilai awal field Outlet
  const { user } = useAuth();
  // SoD (P2-5 / L-42): terbit langsung = pembuat memposting invoicenya sendiri → hanya dengan izin pengecualian;
  // selain itu tersimpan sebagai draft dan diterbitkan ("Kirim invoice") pengguna keuangan lain
  const [form, setForm] = useState(() => blankInvoice(scope, user));
  const [submitting, setSubmitting] = useState(false);
  const [loadingRefs, setLoadingRefs] = useState(false);
  const ppnTerms = usePpnTerms(form.invoice_date);
  useNonPkpGuard(ppnTerms, setForm);

  useEffect(() => {
    if (!open) return;
    setLoadingRefs(true);
    api.get("/ar/customers")
      .then((cr) => setCustomers(cr.data?.data?.items || []))
      .catch(() => setCustomers([]))
      .finally(() => setLoadingRefs(false));
  }, [open]);

  function addLine() {
    setForm(f => ({ ...f, lines: [...f.lines, { description: "", qty: 1, unit_price: 0, discount: 0, include_ppn: true, ppn_rate: 0.12 }] }));
  }
  function removeLine(i) {
    setForm(f => ({ ...f, lines: f.lines.filter((_, idx) => idx !== i) }));
  }
  function updateLine(i, k, v) {
    setForm(f => ({ ...f, lines: f.lines.map((l, idx) => idx === i ? { ...l, [k]: v } : l) }));
  }

  const subtotal = form.lines.reduce((s, l) => {
    const dpp = l.qty * l.unit_price - (l.discount || 0);
    return s + dpp;
  }, 0);
  const taxAmt = estimatePpn(form.lines, ppnTerms);
  const total = subtotal + taxAmt;

  async function handleSubmit() {
    const problem = draftProblem(form, total);
    if (problem) { toast.error(problem); return; }
    setSubmitting(true);
    try {
      await api.post("/ar/invoices", form);
      toast.success(form.auto_post ? "Invoice berhasil dibuat"
        : "Invoice tersimpan sebagai draf. Menunggu dikirim manajer keuangan (orang lain dari pembuatnya)");
      setForm(blankInvoice(scope, user));      // dibuka lagi = tagihan baru, bukan salinan yang baru tersimpan
      onCreated();
    } catch (e) {
      toast.error(e.response?.data?.errors?.[0]?.message || "Gagal membuat invoice");
    } finally { setSubmitting(false); }
  }

  function handleCustomerSelect(id) {
    const c = customers.find(x => x.id === id);
    if (!c) { setForm(f => ({ ...f, customer_id: "", customer_name: "" })); return; }
    setForm(f => ({
      ...f,
      customer_id: c.id,
      customer_name: c.name,
      customer_npwp: c.npwp || "",
      customer_address: c.address || "",
      channel: c.channel || "b2b",
      credit_terms_days: c.credit_terms_days || 30,
    }));
  }

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="max-w-3xl max-h-[90vh] overflow-y-auto" data-testid="invoice-create-dialog">
        <DialogHeader>
          <DialogTitle>Invoice AR Baru</DialogTitle>
        </DialogHeader>

        <div className="space-y-4">
          {/* Customer */}
          <div className="grid grid-cols-2 gap-4">
            <div className="space-y-1">
              <Label htmlFor="ar-invoice-customer-select">Customer (dari daftar)</Label>
              <Select value={form.customer_id} onValueChange={handleCustomerSelect}>
                <SelectTrigger id="ar-invoice-customer-select" data-testid="invoice-customer-select">
                  <SelectValue placeholder={loadingRefs ? "Memuat customer..." : "Pilih customer..."} />
                </SelectTrigger>
                <SelectContent>
                  {customers.map(c => <SelectItem key={c.id} value={c.id}>{c.name}</SelectItem>)}
                </SelectContent>
              </Select>
            </div>
            <div className="space-y-1">
              <Label htmlFor="ar-invoice-customer-name">Nama Customer <span className="text-red-700 dark:text-red-400">*</span></Label>
              <Input id="ar-invoice-customer-name" value={form.customer_name} onChange={e => setForm(f => ({ ...f, customer_name: e.target.value }))}
                placeholder="Nama customer" data-testid="invoice-customer-name" />
            </div>
          </div>

          <div className="grid grid-cols-3 gap-4">
            <div className="space-y-1">
              <Label htmlFor="ar-invoice-channel">Channel</Label>
              <Select value={form.channel} onValueChange={v => setForm(f => ({ ...f, channel: v }))}>
                <SelectTrigger id="ar-invoice-channel" data-testid="invoice-channel"><SelectValue /></SelectTrigger>
                <SelectContent>
                  {[
                    { code: "b2b", name: "B2B / Catering" },
                    { code: "gofood", name: "GoFood" },
                    { code: "grabfood", name: "GrabFood" },
                    { code: "shopee", name: "ShopeeFood" },
                    { code: "other", name: "Lainnya" },
                  ].map(c => <SelectItem key={c.code} value={c.code}>{c.name}</SelectItem>)}
                </SelectContent>
              </Select>
            </div>
            <div className="space-y-1">
              <Label htmlFor="ar-invoice-date">Tanggal Invoice <span className="text-red-700 dark:text-red-400">*</span></Label>
              <Input id="ar-invoice-date" type="date" value={form.invoice_date}
                onChange={e => setForm(f => ({ ...f, invoice_date: e.target.value }))}
                data-testid="invoice-date" />
            </div>
            <div className="space-y-1">
              <Label htmlFor="ar-invoice-terms">Terms (hari)</Label>
              <Input id="ar-invoice-terms" type="number" value={form.credit_terms_days}
                onChange={e => setForm(f => ({ ...f, credit_terms_days: parseInt(e.target.value) || 30 }))}
                data-testid="invoice-terms" />
            </div>
          </div>

          <div className="grid grid-cols-2 gap-4">
            <div className="space-y-1">
              <Label htmlFor="ar-invoice-customer-npwp">NPWP Customer</Label>
              <Input id="ar-invoice-customer-npwp" value={form.customer_npwp} onChange={e => setForm(f => ({ ...f, customer_npwp: e.target.value }))}
                placeholder="00.000.000.0-000.000" data-testid="invoice-customer-npwp" />
            </div>
            <div className="space-y-1">
              <Label htmlFor="ar-invoice-outlet">Toko</Label>
              <Select value={form.outlet_id || "no_outlet"} onValueChange={v => setForm(f => ({ ...f, outlet_id: v === "no_outlet" ? "" : v }))}>
                <SelectTrigger id="ar-invoice-outlet" data-testid="invoice-outlet"><SelectValue placeholder="Pilih toko..." /></SelectTrigger>
                <SelectContent>
                  <SelectItem value="no_outlet">— Pusat (tanpa toko) —</SelectItem>
                  {outlets.map(o => <SelectItem key={o.id} value={o.id}>{o.name}</SelectItem>)}
                </SelectContent>
              </Select>
            </div>
          </div>

          {/* Lines */}
          <div className="space-y-2">
            <div className="flex items-center justify-between">
              <Label className="text-sm font-semibold">Baris Invoice</Label>
              <Button size="sm" variant="outline" onClick={addLine} data-testid="invoice-add-line">
                <Plus className="h-3 w-3 mr-1" /> Tambah Baris
              </Button>
            </div>
            <div className="border rounded-md overflow-hidden">
              <DataTable
                rows={form.lines.map((ln, i) => ({ ...ln, _idx: i }))}
                keyField="_idx"
                loading={loadingRefs}
                loadingRows={2}
                stickyHeader={false}
                rowTestIdPrefix="invoice-line"
                empty={<div className="p-4 text-center text-sm text-muted-foreground">Belum ada baris. Tambah baris invoice.</div>}
                columns={[
                  { key: "description", label: "Deskripsi", primary: true,
                    render: (ln) => (
                      <Input value={ln.description}
                        onChange={e => updateLine(ln._idx, "description", e.target.value)}
                        placeholder="Deskripsi item" className="text-sm"
                        aria-label={`Deskripsi baris ${ln._idx + 1}`} data-testid={`line-desc-${ln._idx}`} />
                    ) },
                  { key: "qty", label: "Qty", numeric: true,
                    render: (ln) => (
                      <QtyInput value={ln.qty}
                        onValueChange={(v) => updateLine(ln._idx, "qty", v === "" ? "" : Number(v))}
                        className="text-sm text-right tabular-nums w-16"
                        aria-label={`Qty baris ${ln._idx + 1}`} data-testid={`line-qty-${ln._idx}`} />
                    ) },
                  { key: "unit_price", label: "Harga", numeric: true,
                    render: (ln) => (
                      <MoneyInput value={ln.unit_price}
                        onValueChange={(v) => updateLine(ln._idx, "unit_price", parseFloat(v) || 0)}
                        className="text-sm text-right tabular-nums w-28" aria-label={`Harga baris ${ln._idx + 1}`} data-testid={`line-price-${ln._idx}`} />
                    ) },
                  { key: "discount", label: "Diskon", numeric: true,
                    render: (ln) => (
                      <MoneyInput value={ln.discount}
                        onValueChange={(v) => updateLine(ln._idx, "discount", parseFloat(v) || 0)}
                        className="text-sm text-right tabular-nums w-24"
                        aria-label={`Diskon baris ${ln._idx + 1}`} data-testid={`line-discount-${ln._idx}`} />
                    ) },
                  { key: "include_ppn", label: "PPN", align: "center",
                    render: (ln) => (
                      <input type="checkbox" checked={ln.include_ppn} disabled={ppnTerms?.is_pkp === false}
                        title={ppnTerms?.is_pkp === false ? "Entitas non-PKP — tidak memungut PPN" : undefined}
                        onChange={e => updateLine(ln._idx, "include_ppn", e.target.checked)}
                        className="rounded"
                        aria-label={`PPN baris ${ln._idx + 1}`} data-testid={`line-ppn-${ln._idx}`} />
                    ) },
                  { key: "total", label: "Total", numeric: true,
                    render: (ln) => {
                      const dpp = ln.qty * ln.unit_price - (ln.discount || 0);
                      const ppn = ln.include_ppn ? Math.round(dpp * ppnFactor(ppnTerms)) : 0;
                      return <span className="font-medium" data-testid={`line-total-${ln._idx}`}>{formatCurrency(dpp + ppn)}</span>;
                    } },
                ]}
                rowAction={(ln) => (
                  form.lines.length > 1
                    ? <Button size="icon-sm" variant="ghost" aria-label="Hapus baris" onClick={() => removeLine(ln._idx)} data-testid={`line-remove-${ln._idx}`}><X className="h-3.5 w-3.5" /></Button>
                    : null
                )}
              />
            </div>
            {/* Subtotal */}
            <div className="text-right tabular-nums text-sm space-y-1 pr-2" data-testid="invoice-totals">
              <div className="text-muted-foreground">Subtotal: <span className="font-medium" data-testid="invoice-subtotal">{formatCurrency(subtotal)}</span></div>
              <div className="text-muted-foreground">{ppnLabel(ppnTerms)}: <span className="font-medium" data-testid="invoice-tax">{formatCurrency(taxAmt)}</span></div>
              <div className="font-bold text-base" data-testid="invoice-total">Total: {formatCurrency(total)}</div>
            </div>
          </div>

          <div className="space-y-1">
            <Label htmlFor="ar-invoice-notes">Catatan</Label>
            <Textarea id="ar-invoice-notes" value={form.notes} onChange={e => setForm(f => ({ ...f, notes: e.target.value }))}
              placeholder="Catatan..." rows={2} data-testid="invoice-notes" />
          </div>
        </div>

        <DialogFooter>
          <Button variant="outline" onClick={() => onOpenChange(false)} data-testid="invoice-cancel">Batal</Button>
          <Button onClick={handleSubmit} disabled={submitting} data-testid="confirm-create-invoice">
            {submitting && <Loader2 className="h-4 w-4 mr-2 animate-spin" />}
            Buat Invoice
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}


// ── Customer Create Dialog ────────────────────────────────────

export function CustomerCreateDialog({ open, onOpenChange, onCreated }) {
  const [form, setForm] = useState({
    name: "", channel: "b2b", npwp: "", nik: "", address: "",
    contact_person: "", phone: "", email: "", credit_terms_days: 30, notes: "",
  });
  const [submitting, setSubmitting] = useState(false);

  async function handleSubmit() {
    if (!form.name) { toast.error("Nama customer wajib diisi"); return; }
    setSubmitting(true);
    try {
      await api.post("/ar/customers", form);
      toast.success("Customer berhasil ditambahkan");
      onCreated();
      setForm({ name: "", channel: "b2b", npwp: "", nik: "", address: "", contact_person: "", phone: "", email: "", credit_terms_days: 30, notes: "" });
    } catch (e) {
      toast.error(e.response?.data?.errors?.[0]?.message || "Gagal menambahkan customer");
    } finally { setSubmitting(false); }
  }

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="max-w-md" data-testid="customer-create-dialog">
        <DialogHeader>
          <DialogTitle>Customer AR Baru</DialogTitle>
        </DialogHeader>
        <div className="space-y-3">
          <div className="space-y-1">
            <Label htmlFor="ar-customer-name-input">Nama Customer <span className="text-red-700 dark:text-red-400">*</span></Label>
            <Input id="ar-customer-name-input" value={form.name} onChange={e => setForm(f => ({ ...f, name: e.target.value }))}
              placeholder="Nama perusahaan / individu" data-testid="customer-name-input" />
          </div>
          <div className="grid grid-cols-2 gap-3">
            <div className="space-y-1">
              <Label htmlFor="ar-customer-channel">Channel</Label>
              <Select value={form.channel} onValueChange={v => setForm(f => ({ ...f, channel: v }))}>
                <SelectTrigger id="ar-customer-channel" data-testid="customer-channel"><SelectValue /></SelectTrigger>
                <SelectContent>
                  {[
                    { code: "b2b", name: "B2B / Catering" },
                    { code: "gofood", name: "GoFood" },
                    { code: "grabfood", name: "GrabFood" },
                    { code: "shopee", name: "ShopeeFood" },
                    { code: "other", name: "Lainnya" },
                  ].map(c => <SelectItem key={c.code} value={c.code}>{c.name}</SelectItem>)}
                </SelectContent>
              </Select>
            </div>
            <div className="space-y-1">
              <Label htmlFor="ar-customer-terms">Terms (hari)</Label>
              <Input id="ar-customer-terms" type="number" value={form.credit_terms_days}
                onChange={e => setForm(f => ({ ...f, credit_terms_days: parseInt(e.target.value) || 30 }))}
                data-testid="customer-terms" />
            </div>
          </div>
          <div className="space-y-1">
            <Label htmlFor="ar-customer-npwp">NPWP</Label>
            <Input id="ar-customer-npwp" value={form.npwp} onChange={e => setForm(f => ({ ...f, npwp: e.target.value }))}
              placeholder="00.000.000.0-000.000" data-testid="customer-npwp" />
          </div>
          <div className="space-y-1">
            <Label htmlFor="ar-customer-nik">NIK (bila tanpa NPWP)</Label>
            <Input id="ar-customer-nik" inputMode="numeric" value={form.nik} onChange={e => setForm(f => ({ ...f, nik: e.target.value }))}
              placeholder="16 digit — wajib untuk Faktur Pajak pembeli tanpa NPWP" data-testid="customer-nik" />
          </div>
          <div className="space-y-1">
            <Label htmlFor="ar-customer-address">Alamat</Label>
            <Textarea id="ar-customer-address" value={form.address} onChange={e => setForm(f => ({ ...f, address: e.target.value }))}
              rows={2} placeholder="Alamat lengkap" data-testid="customer-address" />
          </div>
          <div className="grid grid-cols-2 gap-3">
            <div className="space-y-1">
              <Label htmlFor="ar-customer-contact-person">Nama Kontak</Label>
              <Input id="ar-customer-contact-person" value={form.contact_person} onChange={e => setForm(f => ({ ...f, contact_person: e.target.value }))} data-testid="customer-contact-person" />
            </div>
            <div className="space-y-1">
              <Label htmlFor="ar-customer-phone">Telepon</Label>
              <Input id="ar-customer-phone" value={form.phone} onChange={e => setForm(f => ({ ...f, phone: e.target.value }))} data-testid="customer-phone" />
            </div>
          </div>
          <div className="space-y-1">
            <Label htmlFor="ar-customer-email">Email</Label>
            <Input id="ar-customer-email" type="email" value={form.email} onChange={e => setForm(f => ({ ...f, email: e.target.value }))}
              placeholder="email@domain.com" data-testid="customer-email" />
          </div>
        </div>
        <DialogFooter>
          <Button variant="outline" onClick={() => onOpenChange(false)} data-testid="customer-cancel">Batal</Button>
          <Button onClick={handleSubmit} disabled={submitting} data-testid="confirm-create-customer">
            {submitting && <Loader2 className="h-4 w-4 mr-2 animate-spin" />}
            Simpan Customer
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}


// ── Receipt Dialog ────────────────────────────────────────────

const CASH_TYPES = ["cash", "petty_cash"];

/** Rekening yang cocok untuk metode bayar: tunai → kas, "Lainnya" → semua, selain itu → bank/e-wallet. */
export function receiptAccountOptions(accounts, method) {
  if (method === "other") return accounts;
  return accounts.filter((a) => CASH_TYPES.includes(a.type) === (method === "cash"));
}

export function ReceiptDialog({ invoice, onClose, onRecorded }) {
  const [form, setForm] = useState({
    receipt_date: todayJakartaISO(),
    amount: invoice.outstanding || 0,
    payment_method: "bank_transfer",
    bank_account_id: "",
    reference: "",
    notes: "",
  });
  const [accounts, setAccounts] = useState(null); // null = belum termuat
  useEffect(() => {
    api.get("/ar/receipt-accounts", { scope: false })
      .then((r) => setAccounts(r.data?.data || []))
      .catch(() => { setAccounts([]); toast.error("Gagal memuat daftar rekening"); });
  }, []);
  const isCash = form.payment_method === "cash";
  const accountOptions = receiptAccountOptions(accounts || [], form.payment_method);
  // Satu-satunya rekening langsung terpilih; tunai boleh kosong (= akun Kas di Tangan bawaan).
  const accountId = accountOptions.some((a) => a.id === form.bank_account_id) ? form.bank_account_id
    : (!isCash && accountOptions.length === 1 ? accountOptions[0].id : "");
  const [submitting, setSubmitting] = useState(false);
  const [idemKey] = useState(newIdempotencyKey); // P0-15: klik ulang/retry dialog ini = 1 receipt

  async function handleSubmit() {
    if (!form.amount || form.amount <= 0) { toast.error("Jumlah harus > 0"); return; }
    if (!accountId && !isCash && accountOptions.length > 0) { toast.error("Pilih rekening yang menerima uang ini"); return; }
    if (submitting) return;
    setSubmitting(true);
    try {
      await api.post(`/ar/invoices/${invoice.id}/receipt`, { ...form, bank_account_id: accountId || undefined },
        idempotencyConfig(idemKey));
      toast.success("Pembayaran berhasil dicatat");
      onRecorded();
    } catch (e) {
      toast.error(e.response?.data?.errors?.[0]?.message || "Gagal mencatat pembayaran");
    } finally { setSubmitting(false); }
  }

  return (
    <Dialog open onOpenChange={onClose}>
      <DialogContent className="max-w-md" data-testid="receipt-dialog">
        <DialogHeader>
          <DialogTitle>Catat Pembayaran AR</DialogTitle>
          <DialogDescription>
            Invoice {invoice.invoice_no} — {invoice.customer_name}
          </DialogDescription>
        </DialogHeader>
        <div className="space-y-4">
          <div className="bg-muted/40 rounded-lg p-3 text-sm" data-testid="receipt-summary">
            <div className="flex justify-between">
              <span className="text-muted-foreground">Total Invoice</span>
              <span className="font-medium" data-testid="receipt-total-invoice">{formatCurrency(invoice.total_amount)}</span>
            </div>
            <div className="flex justify-between mt-1">
              <span className="text-muted-foreground">Sudah Dibayar</span>
              <span className="text-green-700 dark:text-green-400" data-testid="receipt-paid">{formatCurrency(invoice.paid_amount || 0)}</span>
            </div>
            <div className="flex justify-between mt-1 font-semibold">
              <span>Outstanding</span>
              <span className="text-orange-800 dark:text-orange-400" data-testid="receipt-outstanding">{formatCurrency(invoice.outstanding)}</span>
            </div>
          </div>

          <div className="space-y-1">
            <Label htmlFor="ar-receipt-date">Tanggal Terima <span className="text-red-700 dark:text-red-400">*</span></Label>
            <Input id="ar-receipt-date" type="date" value={form.receipt_date}
              onChange={e => setForm(f => ({ ...f, receipt_date: e.target.value }))}
              data-testid="receipt-date" />
          </div>
          <div className="space-y-1">
            <Label htmlFor="ar-receipt-amount">Jumlah Diterima <span className="text-red-700 dark:text-red-400">*</span></Label>
            <MoneyInput id="ar-receipt-amount" value={form.amount}
              onValueChange={(v) => setForm(f => ({ ...f, amount: parseFloat(v) || 0 }))}
              data-testid="receipt-amount" />
          </div>
          <div className="space-y-1">
            <Label htmlFor="ar-receipt-method">Metode Pembayaran</Label>
            <Select value={form.payment_method} onValueChange={v => setForm(f => ({ ...f, payment_method: v }))}>
              <SelectTrigger id="ar-receipt-method" data-testid="receipt-method"><SelectValue /></SelectTrigger>
              <SelectContent>
                <SelectItem value="bank_transfer">Bank Transfer</SelectItem>
                <SelectItem value="cash">Tunai</SelectItem>
                <SelectItem value="giro">Giro</SelectItem>
                <SelectItem value="virtual_account">Virtual Account</SelectItem>
                <SelectItem value="other">Lainnya</SelectItem>
              </SelectContent>
            </Select>
          </div>
          <div className="space-y-1">
            <Label htmlFor="ar-receipt-account">
              Rekening penerima {!isCash && <span className="text-red-700 dark:text-red-400">*</span>}
            </Label>
            <SimpleSelect id="ar-receipt-account" testId="receipt-account" value={accountId} disabled={accounts === null}
              onValueChange={v => setForm(f => ({ ...f, bank_account_id: v }))}
              placeholder={accounts === null ? "Memuat rekening..." : "Pilih rekening..."}
              options={[
                { value: "", label: isCash ? "Kas di Tangan" : "Pilih rekening...", disabled: !isCash },
                ...accountOptions.map(a => ({ value: a.id, label: `${a.name} (${a.type_label})` })),
              ]} />
            {accounts !== null && !isCash && accountOptions.length === 0 && (
              <p className="text-xs text-muted-foreground" data-testid="receipt-account-empty">
                Belum ada rekening bank yang terhubung ke akun GL. Tambahkan di Kas &amp; Bank › Rekening agar uang masuk
                tercatat di rekening yang benar.
              </p>
            )}
          </div>
          <div className="space-y-1">
            <Label htmlFor="ar-receipt-reference">No Referensi / Bukti</Label>
            <Input id="ar-receipt-reference" value={form.reference}
              onChange={e => setForm(f => ({ ...f, reference: e.target.value }))}
              placeholder="No transfer / referensi" data-testid="receipt-reference" />
          </div>
          <div className="space-y-1">
            <Label htmlFor="ar-receipt-notes">Catatan</Label>
            <Textarea id="ar-receipt-notes" value={form.notes}
              onChange={e => setForm(f => ({ ...f, notes: e.target.value }))}
              rows={2} data-testid="receipt-notes" />
          </div>
        </div>
        <DialogFooter>
          <Button variant="outline" onClick={onClose} data-testid="receipt-cancel">Batal</Button>
          <Button onClick={handleSubmit} disabled={submitting} data-testid="confirm-receipt">
            {submitting && <Loader2 className="h-4 w-4 mr-2 animate-spin" />}
            Catat Pembayaran
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}


// ── Invoice Detail Dialog ─────────────────────────────────────

export function InvoiceDetailDialog({ invoice, onClose, onSend, onReturn, onPayment }) {
  const { user } = useAuth();
  return (
    <Dialog open onOpenChange={onClose}>
      <DialogContent className="max-w-2xl max-h-[90vh] overflow-y-auto" data-testid="invoice-detail-dialog">
        <DialogHeader>
          <DialogTitle className="flex items-center gap-2">
            <FileText className="h-5 w-5" />
            {invoice.invoice_no}
            <StatusPill status={invoice.status} />
          </DialogTitle>
        </DialogHeader>
        <div className="space-y-4 text-sm">
          <DraftWaitNote invoice={invoice} user={user} />
          {invoice.status === "cancelled" && invoice.cancelled_reason && (
            <p className="break-words" data-testid="invoice-detail-cancelled">Dibatalkan: {invoice.cancelled_reason}</p>
          )}
          <div className="grid grid-cols-2 gap-4" data-testid="invoice-detail-summary">
            <div>
              <div className="text-muted-foreground">Customer</div>
              <div className="font-medium" data-testid="invoice-detail-customer-name">{invoice.customer_name}</div>
              {invoice.customer_npwp && <div className="text-xs text-muted-foreground" data-testid="invoice-detail-customer-npwp">NPWP: {invoice.customer_npwp}</div>}
            </div>
            <div>
              <div className="text-muted-foreground">Channel</div>
              <Badge variant="outline" data-testid="invoice-detail-channel">{invoice.channel}</Badge>
            </div>
            <div>
              <div className="text-muted-foreground">Tanggal Invoice</div>
              <div data-testid="invoice-detail-date">{formatDateID(invoice.invoice_date)}</div>
            </div>
            <div>
              <div className="text-muted-foreground">Jatuh Tempo</div>
              <div className={invoice.status === "overdue" ? "text-red-700 dark:text-red-400 font-medium" : ""} data-testid="invoice-detail-due-date">
                {formatDateID(invoice.due_date)}
              </div>
            </div>
          </div>

          <DataTable
            rows={(invoice.lines || []).map((ln, i) => ({ ...ln, _idx: i }))}
            keyField="_idx"
            stickyHeader={false}
            rowTestIdPrefix="invoice-detail-line"
            empty={<div className="p-4 text-center text-sm text-muted-foreground">Tidak ada baris invoice.</div>}
            columns={[
              { key: "description", label: "Deskripsi", primary: true, render: (ln) => ln.description },
              { key: "qty", label: "Qty", numeric: true },
              { key: "unit_price", label: "Harga", numeric: true, render: (ln) => formatCurrency(ln.unit_price) },
              { key: "dpp", label: "DPP", numeric: true, render: (ln) => formatCurrency(ln.dpp) },
              { key: "ppn", label: "PPN", numeric: true, render: (ln) => formatCurrency(ln.ppn || 0) },
              { key: "total", label: "Total", numeric: true,
                render: (ln) => <span className="font-medium">{formatCurrency(ln.dpp + (ln.ppn || 0))}</span> },
            ]}
            footer={
              <>
                <tr className="border-t-2 font-semibold">
                  <td colSpan={5} className="px-4 py-2 text-right tabular-nums">Subtotal</td>
                  <td className="px-4 py-2 text-right tabular-nums">{formatCurrency(invoice.subtotal)}</td>
                </tr>
                <tr>
                  <td colSpan={5} className="px-4 py-2 text-right tabular-nums text-muted-foreground">PPN</td>
                  <td className="px-4 py-2 text-right tabular-nums">{formatCurrency(invoice.tax_amount)}</td>
                </tr>
                <tr className="font-bold">
                  <td colSpan={5} className="px-4 py-2 text-right tabular-nums">TOTAL</td>
                  <td className="px-4 py-2 text-right tabular-nums">{formatCurrency(invoice.total_amount)}</td>
                </tr>
                {invoice.paid_amount > 0 && (
                  <tr className="text-green-700 dark:text-green-400">
                    <td colSpan={5} className="px-4 py-2 text-right tabular-nums">Dibayar</td>
                    <td className="px-4 py-2 text-right tabular-nums">({formatCurrency(invoice.paid_amount)})</td>
                  </tr>
                )}
                {invoice.outstanding > 0 && (
                  <tr className="text-orange-800 dark:text-orange-400 font-bold">
                    <td colSpan={5} className="px-4 py-2 text-right tabular-nums">Outstanding</td>
                    <td className="px-4 py-2 text-right tabular-nums">{formatCurrency(invoice.outstanding)}</td>
                  </tr>
                )}
              </>
            }
          />

          {invoice.notes && (
            <div className="text-muted-foreground text-xs italic">Catatan: {invoice.notes}</div>
          )}
        </div>
        <DialogFooter>
          <Button variant="outline" onClick={onClose} data-testid="invoice-detail-close">Tutup</Button>
          {canReturnDraft(user, invoice) && (
            <Button variant="outline" onClick={onReturn} data-testid="invoice-detail-return">Kembalikan ke pembuat</Button>
          )}
          {canSendInvoice(user, invoice) && (
            <Button onClick={onSend} data-testid="invoice-detail-send">
              <Send className="h-4 w-4 mr-2" /> Kirim Invoice
            </Button>
          )}
          {invoice.outstanding > 0 && invoice.status !== "draft" && (
            <Button onClick={onPayment} data-testid="detail-record-payment">
              <DollarSign className="h-4 w-4 mr-2" /> Catat Pembayaran
            </Button>
          )}
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}


// ── Customer Edit Dialog ──────────────────────────────────────
// Parity gap (PARITY_AUDIT Kategori A, P1): PUT /ar/customers/{id}

const CHANNELS = [
  { code: "b2b", name: "B2B / Catering" },
  { code: "gofood", name: "GoFood" },
  { code: "grabfood", name: "GrabFood" },
  { code: "shopee", name: "ShopeeFood" },
  { code: "other", name: "Lainnya" },
];

export function CustomerEditDialog({ customer, onClose, onSaved }) {
  const [form, setForm] = useState({
    name: customer.name || "",
    channel: customer.channel || "b2b",
    npwp: customer.npwp || "",
    nik: customer.nik || "",
    address: customer.address || "",
    contact_person: customer.contact_person || "",
    phone: customer.phone || "",
    email: customer.email || "",
    credit_terms_days: customer.credit_terms_days || 30,
    notes: customer.notes || "",
  });
  const [submitting, setSubmitting] = useState(false);

  async function handleSubmit() {
    if (!form.name) { toast.error("Nama customer wajib diisi"); return; }
    setSubmitting(true);
    try {
      await api.put(`/ar/customers/${customer.id}`, form);
      toast.success("Customer berhasil diperbarui");
      onSaved();
    } catch (e) {
      toast.error(e.response?.data?.errors?.[0]?.message || "Gagal memperbarui customer");
    } finally { setSubmitting(false); }
  }

  return (
    <Dialog open onOpenChange={onClose}>
      <DialogContent className="max-w-md" data-testid="customer-edit-dialog">
        <DialogHeader>
          <DialogTitle className="flex items-center gap-2"><Edit2 className="h-4 w-4" /> Edit Customer AR</DialogTitle>
          <DialogDescription>{customer.name}</DialogDescription>
        </DialogHeader>
        <div className="space-y-3">
          <div className="space-y-1">
            <Label htmlFor="ar-customer-edit-name">Nama Customer <span className="text-red-700 dark:text-red-400">*</span></Label>
            <Input id="ar-customer-edit-name" value={form.name} onChange={e => setForm(f => ({ ...f, name: e.target.value }))}
              placeholder="Nama perusahaan / individu" data-testid="customer-edit-name" />
          </div>
          <div className="grid grid-cols-2 gap-3">
            <div className="space-y-1">
              <Label htmlFor="ar-customer-edit-channel">Channel</Label>
              <Select value={form.channel} onValueChange={v => setForm(f => ({ ...f, channel: v }))}>
                <SelectTrigger id="ar-customer-edit-channel" data-testid="customer-edit-channel"><SelectValue /></SelectTrigger>
                <SelectContent>
                  {CHANNELS.map(c => <SelectItem key={c.code} value={c.code}>{c.name}</SelectItem>)}
                </SelectContent>
              </Select>
            </div>
            <div className="space-y-1">
              <Label htmlFor="ar-customer-edit-terms">Terms (hari)</Label>
              <Input id="ar-customer-edit-terms" type="number" value={form.credit_terms_days}
                onChange={e => setForm(f => ({ ...f, credit_terms_days: parseInt(e.target.value) || 30 }))}
                data-testid="customer-edit-terms" />
            </div>
          </div>
          <div className="space-y-1">
            <Label htmlFor="ar-customer-edit-npwp">NPWP</Label>
            <Input id="ar-customer-edit-npwp" value={form.npwp} onChange={e => setForm(f => ({ ...f, npwp: e.target.value }))}
              placeholder="00.000.000.0-000.000" data-testid="customer-edit-npwp" />
          </div>
          <div className="space-y-1">
            <Label htmlFor="ar-customer-edit-nik">NIK (bila tanpa NPWP)</Label>
            <Input id="ar-customer-edit-nik" inputMode="numeric" value={form.nik} onChange={e => setForm(f => ({ ...f, nik: e.target.value }))}
              placeholder="16 digit — wajib untuk Faktur Pajak pembeli tanpa NPWP" data-testid="customer-edit-nik" />
          </div>
          <div className="space-y-1">
            <Label htmlFor="ar-customer-edit-address">Alamat</Label>
            <Textarea id="ar-customer-edit-address" value={form.address} onChange={e => setForm(f => ({ ...f, address: e.target.value }))}
              rows={2} placeholder="Alamat lengkap" data-testid="customer-edit-address" />
          </div>
          <div className="grid grid-cols-2 gap-3">
            <div className="space-y-1">
              <Label htmlFor="ar-customer-edit-contact-person">Nama Kontak</Label>
              <Input id="ar-customer-edit-contact-person" value={form.contact_person} onChange={e => setForm(f => ({ ...f, contact_person: e.target.value }))} data-testid="customer-edit-contact-person" />
            </div>
            <div className="space-y-1">
              <Label htmlFor="ar-customer-edit-phone">Telepon</Label>
              <Input id="ar-customer-edit-phone" value={form.phone} onChange={e => setForm(f => ({ ...f, phone: e.target.value }))} data-testid="customer-edit-phone" />
            </div>
          </div>
          <div className="space-y-1">
            <Label htmlFor="ar-customer-edit-email">Email</Label>
            <Input id="ar-customer-edit-email" type="email" value={form.email} onChange={e => setForm(f => ({ ...f, email: e.target.value }))}
              placeholder="email@domain.com" data-testid="customer-edit-email" />
          </div>
        </div>
        <DialogFooter>
          <Button variant="outline" onClick={onClose} data-testid="customer-edit-cancel">Batal</Button>
          <Button onClick={handleSubmit} disabled={submitting} data-testid="confirm-edit-customer">
            {submitting && <Loader2 className="h-4 w-4 mr-2 animate-spin" />}
            Simpan Perubahan
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}


// ── Invoice Edit Dialog (draft only) ──────────────────────────
// Parity gap (PARITY_AUDIT Kategori A, P1): PUT /ar/invoices/{id}

export function InvoiceEditDialog({ invoice, onClose, onSaved }) {
  const { user } = useAuth();
  const losesSend = canSendInvoice(user, invoice) && !hasSodOverride(user);
  const { scopedOutlets: outlets, loaded: outletsLoaded } = useOutletScope("", { form: true });
  const [form, setForm] = useState({
    customer_name: invoice.customer_name || "",
    customer_npwp: invoice.customer_npwp || "",
    customer_address: invoice.customer_address || "",
    channel: invoice.channel || "b2b",
    invoice_date: (invoice.invoice_date || "").slice(0, 10),
    due_date: (invoice.due_date || "").slice(0, 10),
    outlet_id: invoice.outlet_id || "",
    notes: invoice.notes || "",
    lines: (invoice.lines || []).map((l) => ({
      description: l.description || "",
      qty: l.qty ?? 1,
      unit_price: l.unit_price ?? 0,
      discount: l.discount ?? 0,
      include_ppn: l.include_ppn ?? ((l.ppn_rate || l.ppn || 0) > 0),
      ppn_rate: l.ppn_rate || 0.12,
    })),
  });
  const [submitting, setSubmitting] = useState(false);
  const ppnTerms = usePpnTerms(form.invoice_date);
  // Draft lama bisa membawa id toko situs publik yang tidak ada di Master Data (M-475) → terbit ke Pusat bila dibiarkan.
  const unknownOutlet = outletsLoaded && !!form.outlet_id && !outlets.some(o => o.id === form.outlet_id);

  function addLine() {
    setForm(f => ({ ...f, lines: [...f.lines, { description: "", qty: 1, unit_price: 0, discount: 0, include_ppn: true, ppn_rate: 0.12 }] }));
  }
  function removeLine(i) { setForm(f => ({ ...f, lines: f.lines.filter((_, idx) => idx !== i) })); }
  function updateLine(i, k, v) { setForm(f => ({ ...f, lines: f.lines.map((l, idx) => idx === i ? { ...l, [k]: v } : l) })); }

  const subtotal = form.lines.reduce((s, l) => s + (l.qty * l.unit_price - (l.discount || 0)), 0);
  const taxAmt = estimatePpn(form.lines, ppnTerms);
  const total = subtotal + taxAmt;

  async function handleSubmit() {
    const problem = draftProblem(form, total);
    if (problem) { toast.error(problem); return; }
    setSubmitting(true);
    try {
      await api.put(`/ar/invoices/${invoice.id}`, form);
      toast.success(invoice.returned_at ? "Perubahan tersimpan. Pilih Ajukan lagi supaya manajer keuangan mengirimnya" : "Invoice berhasil diperbarui");
      onSaved();
    } catch (e) {
      toast.error(e.response?.data?.errors?.[0]?.message || "Gagal memperbarui invoice");
    } finally { setSubmitting(false); }
  }

  return (
    <Dialog open onOpenChange={onClose}>
      <DialogContent className="max-w-3xl max-h-[90vh] overflow-y-auto" data-testid="invoice-edit-dialog">
        <DialogHeader>
          <DialogTitle className="flex items-center gap-2"><Edit2 className="h-4 w-4" /> Edit Invoice (Draft)</DialogTitle>
          <DialogDescription>
            {invoice.invoice_no} <Badge variant="secondary" className="ml-1">Draft</Badge>
            {losesSend && <span className="block mt-1" data-testid="invoice-edit-sender-note">Bila Anda menyimpan perubahan, draf ini harus dikirim manajer keuangan lain.</span>}
          </DialogDescription>
        </DialogHeader>

        <div className="space-y-4">
          <div className="grid grid-cols-2 gap-4">
            <div className="space-y-1">
              <Label htmlFor="ar-invoice-edit-customer-name">Nama Customer <span className="text-red-700 dark:text-red-400">*</span></Label>
              <Input id="ar-invoice-edit-customer-name" value={form.customer_name} onChange={e => setForm(f => ({ ...f, customer_name: e.target.value }))}
                placeholder="Nama customer" data-testid="invoice-edit-customer-name" />
            </div>
            <div className="space-y-1">
              <Label htmlFor="ar-invoice-edit-npwp">NPWP Customer</Label>
              <Input id="ar-invoice-edit-npwp" value={form.customer_npwp} onChange={e => setForm(f => ({ ...f, customer_npwp: e.target.value }))}
                placeholder="00.000.000.0-000.000" data-testid="invoice-edit-npwp" />
            </div>
          </div>

          <div className="grid grid-cols-3 gap-4">
            <div className="space-y-1">
              <Label htmlFor="ar-invoice-edit-channel">Channel</Label>
              <Select value={form.channel} onValueChange={v => setForm(f => ({ ...f, channel: v }))}>
                <SelectTrigger id="ar-invoice-edit-channel" data-testid="invoice-edit-channel"><SelectValue /></SelectTrigger>
                <SelectContent>
                  {CHANNELS.map(c => <SelectItem key={c.code} value={c.code}>{c.name}</SelectItem>)}
                </SelectContent>
              </Select>
            </div>
            <div className="space-y-1">
              <Label htmlFor="ar-invoice-edit-date">Tanggal Invoice <span className="text-red-700 dark:text-red-400">*</span></Label>
              <Input id="ar-invoice-edit-date" type="date" value={form.invoice_date}
                onChange={e => setForm(f => ({ ...f, invoice_date: e.target.value }))}
                data-testid="invoice-edit-date" />
            </div>
            <div className="space-y-1">
              <Label htmlFor="ar-invoice-edit-due-date">Jatuh Tempo</Label>
              <Input id="ar-invoice-edit-due-date" type="date" value={form.due_date}
                onChange={e => setForm(f => ({ ...f, due_date: e.target.value }))}
                data-testid="invoice-edit-due-date" />
            </div>
          </div>

          <div className="space-y-1">
            <Label htmlFor="ar-invoice-edit-outlet">Toko</Label>
            <Select value={form.outlet_id || "no_outlet"} onValueChange={v => setForm(f => ({ ...f, outlet_id: v === "no_outlet" ? "" : v }))}>
              <SelectTrigger id="ar-invoice-edit-outlet" data-testid="invoice-edit-outlet"><SelectValue placeholder="Pilih toko..." /></SelectTrigger>
              <SelectContent>
                <SelectItem value="no_outlet">— Pusat (tanpa toko) —</SelectItem>
                {outlets.map(o => <SelectItem key={o.id} value={o.id}>{o.name}</SelectItem>)}
              </SelectContent>
            </Select>
            {unknownOutlet && (
              <p className="text-xs text-amber-800 dark:text-amber-400" data-testid="invoice-edit-outlet-unknown">
                Toko di draft ini tidak ada di Master Data. Pilih toko yang benar; bila dibiarkan, invoice dicatat di Pusat.
              </p>
            )}
          </div>

          {/* Lines */}
          <div className="space-y-2">
            <div className="flex items-center justify-between">
              <Label className="text-sm font-semibold">Baris Invoice</Label>
              <Button size="sm" variant="outline" onClick={addLine} data-testid="invoice-edit-add-line">
                <Plus className="h-3 w-3 mr-1" /> Tambah Baris
              </Button>
            </div>
            <div className="border rounded-md overflow-hidden">
              <DataTable
                rows={form.lines.map((ln, i) => ({ ...ln, _idx: i }))}
                keyField="_idx"
                stickyHeader={false}
                rowTestIdPrefix="invoice-edit-line"
                empty={<div className="p-4 text-center text-sm text-muted-foreground">Belum ada baris.</div>}
                columns={[
                  { key: "description", label: "Deskripsi", primary: true,
                    render: (ln) => (
                      <Input value={ln.description} onChange={e => updateLine(ln._idx, "description", e.target.value)}
                        placeholder="Deskripsi item" className="text-sm" aria-label={`Deskripsi baris ${ln._idx + 1}`} data-testid={`edit-line-desc-${ln._idx}`} />
                    ) },
                  { key: "qty", label: "Qty", numeric: true,
                    render: (ln) => (
                      <QtyInput value={ln.qty} onValueChange={(v) => updateLine(ln._idx, "qty", v === "" ? "" : Number(v))}
                        className="text-sm text-right tabular-nums w-16" aria-label={`Qty baris ${ln._idx + 1}`} data-testid={`edit-line-qty-${ln._idx}`} />
                    ) },
                  { key: "unit_price", label: "Harga", numeric: true,
                    render: (ln) => (
                      <MoneyInput value={ln.unit_price} onValueChange={(v) => updateLine(ln._idx, "unit_price", parseFloat(v) || 0)}
                        className="text-sm text-right tabular-nums w-28" aria-label={`Harga baris ${ln._idx + 1}`} data-testid={`edit-line-price-${ln._idx}`} />
                    ) },
                  { key: "discount", label: "Diskon", numeric: true,
                    render: (ln) => (
                      <MoneyInput value={ln.discount} onValueChange={(v) => updateLine(ln._idx, "discount", parseFloat(v) || 0)}
                        className="text-sm text-right tabular-nums w-24" aria-label={`Diskon baris ${ln._idx + 1}`} data-testid={`edit-line-discount-${ln._idx}`} />
                    ) },
                  { key: "include_ppn", label: "PPN", align: "center",
                    render: (ln) => (
                      <input type="checkbox" checked={ln.include_ppn} onChange={e => updateLine(ln._idx, "include_ppn", e.target.checked)}
                        className="rounded" aria-label={`PPN baris ${ln._idx + 1}`} data-testid={`edit-line-ppn-${ln._idx}`} />
                    ) },
                  { key: "total", label: "Total", numeric: true,
                    render: (ln) => {
                      const dpp = ln.qty * ln.unit_price - (ln.discount || 0);
                      const ppn = ln.include_ppn ? Math.round(dpp * ppnFactor(ppnTerms)) : 0;
                      return <span className="font-medium">{formatCurrency(dpp + ppn)}</span>;
                    } },
                ]}
                rowAction={(ln) => (
                  form.lines.length > 1
                    ? <Button size="icon-sm" variant="ghost" aria-label="Hapus baris" onClick={() => removeLine(ln._idx)} data-testid={`edit-line-remove-${ln._idx}`}><X className="h-3.5 w-3.5" /></Button>
                    : null
                )}
              />
            </div>
            <div className="text-right tabular-nums text-sm space-y-1 pr-2" data-testid="invoice-edit-totals">
              <div className="text-muted-foreground">Subtotal: <span className="font-medium">{formatCurrency(subtotal)}</span></div>
              <div className="text-muted-foreground">{ppnLabel(ppnTerms)}: <span className="font-medium">{formatCurrency(taxAmt)}</span></div>
              <div className="font-bold text-base">Total: {formatCurrency(total)}</div>
            </div>
          </div>

          <div className="space-y-1">
            <Label htmlFor="ar-invoice-edit-notes">Catatan</Label>
            <Textarea id="ar-invoice-edit-notes" value={form.notes} onChange={e => setForm(f => ({ ...f, notes: e.target.value }))}
              placeholder="Catatan..." rows={2} data-testid="invoice-edit-notes" />
          </div>
        </div>

        <DialogFooter>
          <Button variant="outline" onClick={onClose} data-testid="invoice-edit-cancel">Batal</Button>
          <Button onClick={handleSubmit} disabled={submitting} data-testid="confirm-edit-invoice">
            {submitting && <Loader2 className="h-4 w-4 mr-2 animate-spin" />}
            Simpan Perubahan
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}


// ── Reminder Dialog ───────────────────────────────────────────
// Parity gap (PARITY_AUDIT Kategori A, P2): POST /ar/invoices/{id}/remind
// NOTE: backend attempts real Telegram/Email but gracefully reports if the
// channel is not configured (sent:false + error). We surface that honestly.

export function ReminderDialog({ invoice, onClose, onSent }) {
  const [channel, setChannel] = useState("email");
  const [submitting, setSubmitting] = useState(false);

  async function handleSend() {
    setSubmitting(true);
    try {
      const res = await api.post(`/ar/invoices/${invoice.id}/remind`, { channel });
      const result = res.data?.data || {};
      if (result.sent) {
        toast.success(`Pengingat terkirim via ${channel}`);
      } else {
        toast.warning(
          `Pengingat dicatat, tapi belum terkirim via ${channel}` +
          (result.error ? ` — ${result.error}` : " (channel belum dikonfigurasi)")
        );
      }
      onSent();
    } catch (e) {
      toast.error(e.response?.data?.errors?.[0]?.message || "Gagal mengirim pengingat");
    } finally { setSubmitting(false); }
  }

  return (
    <Dialog open onOpenChange={onClose}>
      <DialogContent className="max-w-md" data-testid="reminder-dialog">
        <DialogHeader>
          <DialogTitle className="flex items-center gap-2"><Bell className="h-5 w-5" /> Kirim Pengingat Pembayaran</DialogTitle>
          <DialogDescription>
            Invoice {invoice.invoice_no} — {invoice.customer_name}
          </DialogDescription>
        </DialogHeader>

        <div className="space-y-4">
          <div className="bg-muted/40 rounded-lg p-3 text-sm" data-testid="reminder-summary">
            <div className="flex justify-between">
              <span className="text-muted-foreground">Outstanding</span>
              <span className="font-semibold text-orange-800 dark:text-orange-400">{formatCurrency(invoice.outstanding)}</span>
            </div>
            <div className="flex justify-between mt-1">
              <span className="text-muted-foreground">Jatuh Tempo</span>
              <span className="font-medium">{formatDateID(invoice.due_date)}</span>
            </div>
            {invoice.reminders_sent > 0 && (
              <div className="flex justify-between mt-1">
                <span className="text-muted-foreground">Pengingat Terkirim</span>
                <span className="font-medium">{invoice.reminders_sent}x</span>
              </div>
            )}
          </div>

          <div className="space-y-1.5">
            <Label htmlFor="ar-reminder-channel">Channel Pengingat</Label>
            <Select value={channel} onValueChange={setChannel}>
              <SelectTrigger id="ar-reminder-channel" data-testid="reminder-channel"><SelectValue /></SelectTrigger>
              <SelectContent>
                <SelectItem value="email"><span className="flex items-center gap-2"><Mail className="h-3.5 w-3.5" /> Email</span></SelectItem>
                <SelectItem value="telegram"><span className="flex items-center gap-2"><MessageSquare className="h-3.5 w-3.5" /> Telegram</span></SelectItem>
              </SelectContent>
            </Select>
            <p className="text-xs text-muted-foreground">
              Pengingat dikirim ke {channel === "email" ? "email customer" : "Telegram"}. Jika channel belum dikonfigurasi, sistem akan memberi tahu.
            </p>
          </div>
        </div>

        <DialogFooter>
          <Button variant="outline" onClick={onClose} data-testid="reminder-cancel">Batal</Button>
          <Button onClick={handleSend} disabled={submitting} data-testid="confirm-reminder">
            {submitting ? <Loader2 className="h-4 w-4 mr-2 animate-spin" /> : <Send className="h-4 w-4 mr-2" />}
            Kirim Pengingat
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
