/** Urgent Purchase — list + create dialog + finance approve.
 *  Phase 9D: AI Categorize chip on the justification/notes field.
 */
import { useEffect, useState, useCallback } from "react";
import { Plus, ShoppingBag, Trash2, CheckCircle2, XCircle } from "lucide-react";
import api, { unwrap } from "@/lib/api";
import { newIdempotencyKey, idempotencyConfig } from "@/lib/idempotency";
import { Button } from "@/components/ui/button";
import SimpleSelect from "@/components/shared/SimpleSelect";
import { Input } from "@/components/ui/input";
import { MoneyInput, QtyInput } from "@/components/shared/NumberInput";
import { Label } from "@/components/ui/label";
import { Textarea } from "@/components/ui/textarea";
import {
  Dialog, DialogContent, DialogFooter, DialogHeader, DialogTitle, DialogDescription,
} from "@/components/ui/dialog";
import StatusPill from "@/components/shared/StatusPill";
import EmptyState from "@/components/shared/EmptyState";
import DataTable from "@/components/shared/DataTable";
import PageHeader from "@/components/shared/PageHeader";
import { Tabs, TabsList, TabsTrigger } from "@/components/ui/tabs";
import ItemAutocomplete from "@/components/shared/ItemAutocomplete";
import VendorAutocomplete from "@/components/shared/VendorAutocomplete";
import ReceiptCapture from "@/components/shared/ReceiptCapture";
import ForecastGuardBanner from "@/components/shared/ForecastGuardBanner";
import AICategorizeChip from "@/components/shared/AICategorizeChip";
import { fmtRp, fmtDate, todayJakartaISO } from "@/lib/format";
import { toast } from "sonner";
import { useAuth } from "@/lib/auth";
import useBudgetBlock from "@/hooks/useBudgetBlock";
import { cn } from "@/lib/utils";
import { useOutletScopeCtx } from "./OutletScopeContext";
import { promptDialog } from "@/components/shared/confirmDialog";
import { approveBlockedNote, viewerDecision } from "@/components/shared/approvalDecision";
import RowActions from "@/components/shared/RowActions";
import ReceiptThumb from "@/components/shared/ReceiptThumb";
import UrgentPurchaseReview from "@/components/shared/UrgentPurchaseReview";

import { fetchAll } from "@/lib/api";
const STATUS_TABS = [
  { key: "",          label: "Semua" },
  { key: "submitted", label: "Menunggu Approval" },
  { key: "approved",  label: "Disetujui" },
  { key: "rejected",  label: "Ditolak" },
];

export default function UrgentPurchaseList() {
  const { can } = useAuth();
  const canCreate = can("outlet.urgent_purchase.create");   // penyetuju (finance) membuka halaman ini tanpa izin membuat
  const { scopedOutlets: userOutlets, outletId } = useOutletScopeCtx();
  const [items, setItems] = useState([]);
  const [paymentMethods, setPaymentMethods] = useState([]);
  const [loading, setLoading] = useState(true);
  const [status, setStatus] = useState("");
  const [showForm, setShowForm] = useState(false);
  const [reviewId, setReviewId] = useState(null);   // rincian + keputusan (struk & akun GL per barang)
  const [page, setPage] = useState(1);
  const [meta, setMeta] = useState({ total: 0, per_page: 20 });

  useEffect(() => {
    fetchAll("/master/payment-methods")
      .then(p => setPaymentMethods(unwrap(p) || [])).catch(() => {});
  }, []);

  const load = useCallback(async () => {
    setLoading(true);
    try {
      const params = { page, per_page: 20 };
      if (status) params.status = status;
      if (outletId) params.outlet_id = outletId;
      const res = await api.get("/outlet/urgent-purchases", { params });
      setItems(unwrap(res) || []);
      setMeta(res.data?.meta || {});
    } catch (e) {
      toast.error("Gagal load data");
    } finally {
      setLoading(false);
    }
  }, [page, status, outletId]);
  useEffect(() => { load(); }, [load]);

  const totalPages = Math.max(1, Math.ceil((meta.total || 0) / (meta.per_page || 20)));

  async function reject(up) {
    const reason = await promptDialog({
      title: "Tolak urgent purchase",
      description: `${up.doc_no || up.id} · ${fmtRp(up.total || 0)}. Jurnal tidak dibuat dan kas kecil tidak dipotong.`,
      label: "Alasan penolakan",
      placeholder: "Mis. struk tidak sesuai",
      required: true,
      multiline: true,
      destructive: true,
      confirmText: "Tolak",
      testId: "up-reject-dialog",
    });
    if (!reason) return;
    try {
      await api.post(`/outlet/urgent-purchases/${up.id}/reject`, { reason });
      toast.success("Urgent purchase ditolak");
      load();
    } catch (e) {
      toast.error(e.response?.data?.errors?.[0]?.message || "Gagal menolak");
    }
  }

  return (
    <div className="space-y-3 lg:space-y-4" data-testid="urgent-purchase-page">
      <PageHeader
        icon={ShoppingBag}
        title="Urgent Purchase"
        subtitle="Pembelian mendadak di luar PR normal — disetujui finance."
        className="mb-0 md:mb-0"
        actions={canCreate && (
          <Button onClick={() => setShowForm(true)} data-testid="up-new">
            <Plus className="h-4 w-4" /> Buat Urgent Purchase
          </Button>
        )}
      />

      <Tabs value={status || "all"} onValueChange={(v) => { setStatus(v === "all" ? "" : v); setPage(1); }}>
        <TabsList aria-label="Filter status">
          {STATUS_TABS.map(t => (
            <TabsTrigger key={t.key || "all"} value={t.key || "all"} data-testid={`up-tab-${t.key || "all"}`}>
              {t.label}
            </TabsTrigger>
          ))}
        </TabsList>
      </Tabs>

      <div className="glass-card">
        <DataTable
          columns={[
            {
              key: "doc_no", label: "No. Dokumen", primary: true,
              render: up => <span className="text-xs font-medium tabular-nums">{up.doc_no || up.id.slice(0, 8)}</span>,
            },
            { key: "purchase_date", label: "Tanggal", render: up => fmtDate(up.purchase_date) },
            {
              key: "outlet", label: "Outlet",
              render: up => userOutlets.find(o => o.id === up.outlet_id)?.name || up.outlet_id,
            },
            {
              key: "vendor", label: "Vendor",
              render: up => up.vendor_text || up.vendor_id || "—",
            },
            {
              key: "receipt", label: "Struk",
              render: up => <ReceiptThumb url={up.receipt_url} label={up.doc_no || ""} testId={`up-receipt-${up.id}`} showEmpty />,
            },
            {
              key: "total", label: "Total", numeric: true,
              render: up => <span className="font-semibold">{fmtRp(up.total || 0)}</span>,
            },
            {
              key: "status", label: "Status",
              render: up => (
                <div className="space-y-0.5">
                  <StatusPill status={up.status} />
                  {up.status === "rejected" && up.rejected_reason && (
                    <div className="text-xs text-muted-foreground max-w-[220px]">{up.rejected_reason}</div>
                  )}
                </div>
              ),
            },
          ]}
          rows={items}
          loading={loading}
          onRowClick={(up) => setReviewId(up.id)}
          empty={<EmptyState icon={ShoppingBag} title="Belum ada urgent purchase" description="Buat ketika ada kebutuhan mendadak yang tidak bisa lewat PR normal."
            action={canCreate && <Button size="sm" variant="outline" onClick={() => setShowForm(true)}>Buat Urgent Purchase</Button>} />}
          rowAction={(up) => (
            viewerDecision(up.viewer).canReject && (
              <RowActions
                testId={`up-actions-${up.id}`}
                primary={approveBlockedNote(up.viewer, `up-approve-blocked-${up.id}`) || (
                  <Button onClick={() => setReviewId(up.id)} size="sm" variant="outline" data-testid={`up-approve-${up.id}`}>
                    <CheckCircle2 className="h-3.5 w-3.5" /> Setujui
                  </Button>
                )}
                items={[{ label: "Tolak", icon: XCircle, destructive: true, testId: `up-reject-${up.id}`, onSelect: () => reject(up) }]}
              />
            )
          )}
          rowTestIdPrefix="up"
        />
        {totalPages > 1 && (
          <div className="px-4 py-3 border-t border-border/50 flex items-center justify-between text-xs text-muted-foreground">
            <span>Total: {meta.total}</span>
            <div className="flex items-center gap-2">
              <Button size="sm" variant="outline" disabled={page <= 1} onClick={() => setPage(p => p - 1)} aria-label="Halaman sebelumnya">Sebelumnya</Button>
              <span className="px-1 tabular-nums">{page}/{totalPages}</span>
              <Button size="sm" variant="outline" disabled={page >= totalPages} onClick={() => setPage(p => p + 1)} aria-label="Halaman berikutnya">Berikutnya</Button>
            </div>
          </div>
        )}
      </div>

      <UrgentPurchaseReview
        id={reviewId}
        onClose={() => setReviewId(null)}
        onApproved={() => { setReviewId(null); load(); }}
        onReject={(up) => { setReviewId(null); reject(up); }}
      />
      <UrgentPurchaseForm
        open={showForm} userOutlets={userOutlets} paymentMethods={paymentMethods}
        defaultOutletId={outletId}
        onClose={() => setShowForm(false)}
        onSaved={() => { setShowForm(false); load(); }}
      />
    </div>
  );
}

function UrgentPurchaseForm({ open, userOutlets, paymentMethods, defaultOutletId, onClose, onSaved }) {
  const [form, setForm] = useState(emptyUP());
  const [saving, setSaving] = useState(false);
  const [guardVerdict, setGuardVerdict] = useState(null);
  const [confirmReason, setConfirmReason] = useState("");
  const [idemKey, setIdemKey] = useState(null); // P0-15: satu kunci per buka form → klik ulang/retry = 1 dokumen
  const [receiptBusy, setReceiptBusy] = useState(false);
  const budget = useBudgetBlock();

  useEffect(() => {
    if (open) {
      setIdemKey(newIdempotencyKey());
      setForm({
        ...emptyUP(),
        purchase_date: todayJakartaISO(),
        outlet_id: defaultOutletId || userOutlets[0]?.id || "",
      });
      setGuardVerdict(null);
      setConfirmReason("");
    }
  }, [open, userOutlets, defaultOutletId]);

  if (!open) return null;

  function setLine(i, key, val) {
    setForm(f => {
      const lines = [...f.items];
      lines[i] = { ...lines[i], [key]: val };
      const qty = Number(lines[i].qty || 0);
      const cost = Number(lines[i].cost || 0);
      lines[i].total = Math.round(qty * cost * 100) / 100;
      return { ...f, items: lines };
    });
  }
  function addLine() {
    setForm(f => ({
      ...f, items: [...f.items, { name: "", qty: "", unit: "pcs", cost: "", total: 0 }],
    }));
  }
  function removeLine(i) {
    setForm(f => ({ ...f, items: f.items.filter((_, idx) => idx !== i) }));
  }
  const total = form.items.reduce((s, l) => s + Number(l.total || 0), 0);

  const hasSevereGuard = guardVerdict?.severity === "severe";
  const hasMildGuard = guardVerdict?.severity === "mild";
  const needsReason = hasSevereGuard || hasMildGuard;

  const submit = async () => {
    if (!form.outlet_id) { toast.error("Outlet wajib"); return; }
    if (form.items.length === 0) { toast.error("Tambahkan minimal 1 item"); return; }
    const bad = form.items.findIndex(it => !it.name || !(Number(it.qty) > 0) || !(Number(it.cost) > 0));
    if (bad >= 0) {
      const it = form.items[bad];
      const what = !it.name ? "nama barang belum diisi" : !(Number(it.qty) > 0) ? "jumlah harus lebih dari 0" : "harga belum diisi";
      toast.error(`Baris ${bad + 1}${it.name ? ` (${it.name})` : ""}: ${what}. Perbaiki, atau hapus barisnya.`);
      return;
    }
    if (needsReason && !confirmReason.trim()) {
      toast.error("Pengeluaran melewati forecast — wajib isi alasan/justifikasi");
      return;
    }
    setSaving(true);
    try {
      const payload = {
        outlet_id: form.outlet_id,
        purchase_date: form.purchase_date,
        vendor_id: form.vendor_id || null,
        vendor_text: form.vendor_text || null,
        items: form.items.map(it => ({
          item_id: it.item_id || null, name: it.name, qty: Number(it.qty), unit: it.unit, cost: Number(it.cost || 0),
          total: Number(it.total || 0),
        })),
        payment_method_id: form.payment_method_id || null,
        paid_by: form.paid_by || null,
        receipt_url: form.receipt_url || null,
        notes: form.notes,
        forecast_guard_reason: needsReason ? confirmReason.trim() : null,
        suggested_gl_id: form.suggested_gl_id || null,
        suggested_gl_code: form.suggested_gl_code || null,
        suggested_cost_center_outlet_id: form.suggested_outlet_id || null,
      };
      await api.post("/outlet/urgent-purchases", payload, idempotencyConfig(idemKey));
      toast.success("Urgent purchase dibuat");
      onSaved();
    } catch (e) {
      if (await budget.handle(e, { outlet_id: form.outlet_id, source: "urgent", request_date: form.purchase_date,
        lines: [{ qty: 1, unit_cost: total }] })) return;       // M-082: isi form tetap ada
      toast.error(e.response?.data?.errors?.[0]?.message || "Gagal simpan");
    } finally {
      setSaving(false);
    }
  };

  const handleOCRExtracted = (data) => {
    setForm(f => {
      const next = { ...f };
      if (!f.vendor_text && data.vendor_name) {
        next.vendor_text = data.vendor_name;
      }
      if (data.receipt_date) {
        next.purchase_date = data.receipt_date;
      }
      // Replace items if user has only the empty single line and OCR returned items
      const existing = f.items;
      const isSingleEmpty = existing.length === 1 && !existing[0].name && !Number(existing[0].cost);
      if (isSingleEmpty && data.items?.length) {
        next.items = data.items.map(it => ({
          name: it.name || "",
          qty: Number(it.qty || 1),
          unit: it.unit || "pcs",
          cost: Number(it.price || 0),
          total: Number(it.total || (Number(it.qty || 1) * Number(it.price || 0))),
        }));
      }
      return next;
    });
  };

  return (
    <Dialog open={open} onOpenChange={(o) => !o && onClose()}>
      <DialogContent className="glass-card max-w-3xl">
        <DialogHeader>
          <DialogTitle>Urgent Purchase Baru</DialogTitle>
          <DialogDescription>Untuk pembelian mendadak yang tidak melalui PR normal.</DialogDescription>
        </DialogHeader>

        <div className="mb-3">
          <ReceiptCapture
            onExtracted={handleOCRExtracted}
            onUploaded={(att) => setForm(f => ({ ...f, receipt_url: att ? `${process.env.REACT_APP_BACKEND_URL || ""}${att.url}` : "" }))}
            onBusyChange={setReceiptBusy}
            sourceType="urgent_purchase"
            compact
          />
        </div>

        <div className="grid grid-cols-2 gap-3">
          <div>
            <Label className="text-xs md:text-sm font-medium">Outlet *</Label>
            <SimpleSelect
              value={form.outlet_id}
              onValueChange={v => setForm(f => ({ ...f, outlet_id: v }))}
              options={[{ value: "", label: "-- pilih outlet --" }, ...userOutlets.map(o => ({ value: o.id, label: o.name }))]}
              placeholder="-- pilih outlet --"
              className="glass-input w-full mt-1"
              ariaLabel="Outlet"
              testId="up-form-outlet"
            />
          </div>
          <div>
            <Label htmlFor="up-form-date-input" className="text-xs md:text-sm font-medium">Tanggal *</Label>
            <Input id="up-form-date-input" type="date" value={form.purchase_date}
              onChange={e => setForm(f => ({ ...f, purchase_date: e.target.value }))}
              className="glass-input mt-1" data-testid="up-form-date"
            />
          </div>
          <div className="col-span-2">
            <Label className="text-xs md:text-sm font-medium">Vendor</Label>
            <VendorAutocomplete
              value={form.vendor_text}
              onChange={v => setForm(f => ({ ...f, vendor_text: v, vendor_id: null }))}
              onSelect={(v) => setForm(f => ({ ...f, vendor_text: v.name, vendor_id: v.id }))}
              dataTestId="up-form-vendor"
            />
          </div>
          <div>
            <Label className="text-xs md:text-sm font-medium">Metode Pembayaran</Label>
            <SimpleSelect
              value={form.payment_method_id}
              onValueChange={v => setForm(f => ({ ...f, payment_method_id: v }))}
              options={[{ value: "", label: "-- pilih --" }, ...paymentMethods.map(pm => ({ value: pm.id, label: pm.name }))]}
              placeholder="-- pilih --"
              className="glass-input w-full mt-1"
              ariaLabel="Metode pembayaran"
              testId="up-form-pm"
            />
          </div>
          <div>
            <Label htmlFor="up-form-paidby-input" className="text-xs md:text-sm font-medium">Dibayar oleh</Label>
            <Input id="up-form-paidby-input" value={form.paid_by}
              onChange={e => setForm(f => ({ ...f, paid_by: e.target.value }))}
              placeholder="Nama pegawai/keterangan"
              className="glass-input mt-1"
            />
          </div>
        </div>

        <div className="mt-3">
          <div className="flex items-center justify-between mb-2">
            <h3 className="text-sm md:text-base font-semibold">Item</h3>
            <Button type="button" onClick={addLine} variant="outline" size="sm" data-testid="up-add-line">
              <Plus className="h-3.5 w-3.5" /> Tambah
            </Button>
          </div>
          {form.items.length === 0 && (
            <div className="text-sm text-muted-foreground italic py-3 text-center">
              Belum ada item. Klik Tambah untuk mulai.
            </div>
          )}
          {form.items.map((ln, i) => (
            <div key={i} className="grid grid-cols-12 gap-2 items-center mb-2">
              <div className="col-span-12 sm:col-span-5">
                <ItemAutocomplete
                  value={ln.name}
                  onChange={v => setForm(f => ({   // diketik ulang = bukan lagi barang master yang tadi dipilih
                    ...f, items: f.items.map((l, idx) => (idx === i ? { ...l, name: v, item_id: null } : l)),
                  }))}
                  onSelect={(it) => {
                    setForm(f => {
                      const lines = [...f.items];
                      lines[i] = {
                        ...lines[i], name: it.name, item_id: it.id,
                        unit: it.unit || lines[i].unit,
                        cost: it.last_price ?? lines[i].cost,
                      };
                      lines[i].total = Number(lines[i].qty || 0) * Number(lines[i].cost || 0);
                      return { ...f, items: lines };
                    });
                  }}
                  placeholder="Nama item…"
                  dataTestId={`up-line-name-${i}`}
                />
              </div>
              <QtyInput
                value={ln.qty}
                onValueChange={v => setLine(i, "qty", v)}
                className="glass-input col-span-3 sm:col-span-2"
                aria-label={`Jumlah item ${i + 1}`} data-testid={`up-line-qty-${i}`}
              />
              <Input
                value={ln.unit}
                onChange={e => setLine(i, "unit", e.target.value)}
                className="glass-input col-span-3 sm:col-span-1 px-2"
                placeholder="unit"
                aria-label={`Satuan item ${i + 1}`}
              />
              <MoneyInput
                value={ln.cost}
                onValueChange={v => setLine(i, "cost", v)}
                className="glass-input col-span-6 sm:col-span-2"
                placeholder="Harga" aria-label={`Harga item ${i + 1}`} data-testid={`up-line-cost-${i}`}
              />
              <div className="col-span-10 sm:col-span-1 text-right text-sm tabular-nums font-medium">{fmtRp(ln.total || 0)}</div>
              <Button type="button" variant="ghost" size="icon" onClick={() => removeLine(i)}
                aria-label={`Hapus item ${i + 1}`} data-testid={`up-line-remove-${i}`}
                className="col-span-2 sm:col-span-1 justify-self-end hover:bg-destructive/10 hover:text-destructive">
                <Trash2 className="h-3.5 w-3.5" />
              </Button>
            </div>
          ))}
          <div className="flex justify-between pt-3 border-t border-border/50 text-sm font-semibold">
            <span>Grand Total</span>
            <span className="tabular-nums">{fmtRp(total)}</span>
          </div>
        </div>

        <div>
          <Label htmlFor="up-form-notes-input" className="text-xs md:text-sm font-medium">Catatan / Justifikasi</Label>
          <Textarea id="up-form-notes-input" value={form.notes}
            onChange={e => setForm(f => ({ ...f, notes: e.target.value }))}
            className="glass-input mt-1 min-h-[60px]" />
          {form.notes && form.notes.trim().length >= 4 && (
            <div className="mt-1.5">
              <AICategorizeChip
                description={form.notes}
                amount={total}
                outletId={form.outlet_id}
                testId="up-ai-categ"
                onApply={(s) => {
                  // Persist suggested gl + cost center on the form (used at backend posting)
                  setForm(f => ({
                    ...f,
                    suggested_gl_id: s.gl_id,
                    suggested_gl_code: s.gl_code,
                    suggested_outlet_id: s.cost_center_outlet_id || f.outlet_id,
                  }));
                  toast.success(`COA ${s.gl_code} disarankan untuk Urgent Purchase ini.`);
                }}
              />
              {form.suggested_gl_code && (
                <div className="text-xs text-emerald-700 dark:text-emerald-300 mt-1 inline-flex items-center gap-1">
                  <CheckCircle2 className="h-3 w-3" /> COA {form.suggested_gl_code} akan diterapkan saat approval.
                </div>
              )}
            </div>
          )}
        </div>

        {/* Forecast Guard banner — auto-checks total amount vs outlet forecast */}
        {form.outlet_id && total > 0 && (
          <div className="mt-3">
            <ForecastGuardBanner
              amount={total}
              outletId={form.outlet_id}
              kind="expense"
              period={form.purchase_date?.slice(0, 7)}
              onChange={setGuardVerdict}
            />
          </div>
        )}

        {needsReason && (
          <div className={cn(
            "mt-3 rounded-lg p-3 border-2",
            hasSevereGuard ? "border-red-500/40" : "border-amber-500/40",
          )}>
            <Label htmlFor="up-guard-reason-input" className="text-xs md:text-sm font-medium">
              Alasan / Justifikasi * (wajib karena {hasSevereGuard ? "jauh " : ""}di atas forecast)
            </Label>
            <Textarea
              id="up-guard-reason-input"
              value={confirmReason}
              onChange={e => setConfirmReason(e.target.value)}
              placeholder="mis. Vendor langganan habis stok, terpaksa beli langsung di pasar untuk operasional malam ini, dll."
              className="glass-input mt-1 min-h-[60px]"
              data-testid="up-guard-reason"
            />
            <div className="text-xs text-muted-foreground mt-1.5">
              Alasan akan disimpan sebagai bukti audit untuk approver.
            </div>
          </div>
        )}

        <DialogFooter>
          <Button variant="outline" onClick={onClose}>Batal</Button>
          <Button
            onClick={submit}
            disabled={saving || receiptBusy || (needsReason && !confirmReason.trim())}
            data-testid="up-save"
          >
            {saving ? "Mengirim…" : receiptBusy ? "Menunggu struk…" : (needsReason ? "Submit dengan alasan" : "Submit")}
          </Button>
        </DialogFooter>
      </DialogContent>
      {budget.dialog}
    </Dialog>
  );
}

function emptyUP() {
  return {
    outlet_id: "",
    purchase_date: todayJakartaISO(),
    vendor_id: null, vendor_text: "",
    items: [{ name: "", qty: "", unit: "pcs", cost: "", total: 0 }],
    payment_method_id: "", paid_by: "",
    receipt_url: "",
    notes: "",
  };
}
