/** GR Form — post Goods Receipt against PO (or direct).
 *  Phase 3: PeriodLockBanner blocks submit when target receive_date period is locked.
 *  Outlet Scope: auto-selects user default outlet; restricted staff see only their outlets.
 */
import { useEffect, useMemo, useState } from "react";
import { useNavigate, useSearchParams } from "react-router-dom";
import { ArrowLeft, Save, Plus, Trash2, PackageOpen } from "lucide-react";
import api, { unwrap } from "@/lib/api";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { MoneyInput, QtyInput } from "@/components/shared/NumberInput";
import { Label } from "@/components/ui/label";
import { Textarea } from "@/components/ui/textarea";
import PageHeader from "@/components/shared/PageHeader";
import ItemAutocomplete from "@/components/shared/ItemAutocomplete";
import VendorAutocomplete from "@/components/shared/VendorAutocomplete";
import DataTable from "@/components/shared/DataTable";
import EmptyState from "@/components/shared/EmptyState";
import PeriodLockBanner from "@/components/shared/PeriodLockBanner";
import OutletScopePicker from "@/components/shared/OutletScopePicker";
import { FormActionBar, confirmDiscard, useDirtyState } from "@/components/shared/UnsavedChanges";
import useOutletScope from "@/hooks/useOutletScope";
import useOutletScopeGuard from "@/hooks/useOutletScopeGuard";
import { fmtNumber, fmtQty, fmtRp, todayJakartaISO } from "@/lib/format";
import { toast } from "sonner";
import GRConditionCell from "./GRCondition";
import UnlinkedItemNote from "./UnlinkedItemNote";
import ItemUnitField, { rescale, useItemUnits } from "./ItemUnitField";
import { TaxPercentInput, docTotals, taxFraction, taxPercent } from "./docTax";

/** Baris dengan qty diterima/ditolak. Baris PO tanpa qty = barang belum datang: tidak dikirim, sisanya tetap terbuka. */
const arrived = (l) => Number(l.qty_received) > 0 || Number(l.qty_rejected) > 0;
/** Nilai baris yang dibukukan: harga PO (GR tanpa PO: harga di form) dikurangi diskon PO sebanding qty diterima. */
const lineDiscount = (l) => (l.po_qty ? (Number(l.po_discount) || 0) * (Number(l.qty_received) || 0) / l.po_qty : 0);
const lineNet = (l) => (Number(l.qty_received) || 0) * Number(l.po_unit_cost ?? l.unit_cost ?? 0) - lineDiscount(l);
const pctDiff = (a, b) => (b ? ((Number(a) - Number(b)) / Number(b)) * 100 : 0);

/** `receivingPath` (M-160): formulir dibuka dari Barang Datang di portal Persediaan/Outlet — sesudah simpan kembali ke sana. */
export default function GRForm({ receivingPath }) {
  const navigate = useNavigate();
  const [search] = useSearchParams();
  const fromPO = search.get("po");

  const { outletId, setOutletId, scopedOutlets, isFullAccess, isRestricted, loaded: outletsLoaded } = useOutletScope("", { form: true }); // form: semua toko dalam akses, nilai awal dari konteks
  const [saving, setSaving] = useState(false);
  const [loadingPO, setLoadingPO] = useState(Boolean(fromPO));
  const [periodLocked, setPeriodLocked] = useState(false);
  const [poInfo, setPoInfo] = useState(null);
  const [loadError, setLoadError] = useState("");
  const [trackFlags, setTrackFlags] = useState({});
  const [form, setForm] = useState({
    po_id: fromPO || "",
    vendor_id: "", vendor_name: "",
    outlet_id: "",
    receive_date: todayJakartaISO(),
    invoice_no: "", invoice_date: "",
    tax_rate: 0,
    payment_terms_days: 30,
    lines: [{ item_name: "", item_id: null, qty_ordered: 0, qty_received: 1, unit: "pcs", unit_cost: 0, condition_note: "", qty_rejected: 0, reject_reason: "" }],
    notes: "",
  });
  const { dirty, markSaved } = useDirtyState(form, !loadingPO && outletsLoaded && (!outletId || Boolean(form.outlet_id)));

  // Sync outletId → form.outlet_id (auto-select on load)
  useEffect(() => {
    if (outletId) {
      setForm(f => (f.outlet_id ? f : { ...f, outlet_id: outletId }));
    }
  }, [outletId, setOutletId]);

  // Guard: warn if pre-filled outlet (from PO) is not in user's scope
  useOutletScopeGuard({
    requestedOutletId: form.outlet_id,
    setOutletId,
    scopedOutlets,
    isRestricted,
    loaded: outletsLoaded,
  });

  // Remove manual outlet fetch — handled by useOutletScope above

  // Dari PO: baris yang masih ditunggu + sisanya (M-160: bacaan sempit, tanpa izin baca PO)
  useEffect(() => {
    if (!fromPO) return;
    setLoadingPO(true);
    setLoadError("");
    api.get(`/procurement/receivable-pos/${encodeURIComponent(fromPO)}`)
      .then(res => {
        const po = unwrap(res);
        setPoInfo(po);
        setTrackFlags(Object.fromEntries(po.lines.map(ln => [ln.item_id, { batch: ln.track_batch, expiry: ln.track_expiry }])));
        setForm(f => ({
          ...f,
          po_id: po.id,
          vendor_id: po.vendor_id,
          vendor_name: po.vendor_name || "",
          outlet_id: po.outlet_id || "",
          payment_terms_days: po.payment_terms_days ?? 30,
          lines: po.lines.map(ln => ({
            po_line_index: ln.po_line_index,
            item_id: ln.item_id, item_name: ln.item_name,
            qty_ordered: ln.qty, qty_remaining: ln.qty_remaining, qty_received: ln.qty_remaining,
            unit: ln.unit, unit_cost: ln.unit_cost, po_unit_cost: ln.unit_cost,
            po_qty: ln.qty, po_discount: ln.discount, po_tax_rate: ln.tax_rate,
            condition_note: "", qty_rejected: 0, reject_reason: "",
          })),
        }));
        if (po.outlet_id) setOutletId(po.outlet_id);
      })
      .catch(e => {
        setForm(f => ({ ...f, lines: [] }));
        setLoadError(e.response?.data?.errors?.[0]?.message || "PO gagal dimuat. Periksa jaringan, lalu buka lagi.");
      })
      .finally(() => setLoadingPO(false));
  }, [fromPO, setOutletId]);

  // L-48 / ADR-0013: item dengan pelacakan batch/kedaluwarsa (master item) wajib No. Batch / Tanggal Kedaluwarsa.
  const lineItemIds = form.lines.map(l => l.item_id).filter(Boolean).join(",");
  useEffect(() => {
    const missing = [...new Set(lineItemIds.split(",").filter(id => id && !(id in trackFlags)))];
    if (!missing.length) return undefined;
    let alive = true;
    Promise.all(missing.map(id => api.get(`/master/items/${encodeURIComponent(id)}`).then(unwrap).catch(() => null)))
      .then(docs => {
        if (!alive) return;
        setTrackFlags(prev => {
          const next = { ...prev };
          missing.forEach((id, i) => { next[id] = { batch: Boolean(docs[i]?.track_batch), expiry: Boolean(docs[i]?.track_expiry) }; });
          return next;
        });
      });
    return () => { alive = false; };
  // eslint-disable-next-line react-hooks/exhaustive-deps -- hanya saat daftar item berubah; trackFlags = cache
  }, [lineItemIds]);
  const anyTracked = form.lines.some(l => trackFlags[l.item_id]?.batch || trackFlags[l.item_id]?.expiry);

  function setLine(i, key, val) {
    setForm(f => {
      const lines = [...f.lines];
      lines[i] = { ...lines[i], [key]: val };
      return { ...f, lines };
    });
  }
  function addLine() {
    setForm(f => ({
      ...f, lines: [...f.lines, { item_name: "", item_id: null, qty_ordered: 0, qty_received: 1, unit: "pcs", unit_cost: 0, condition_note: "", qty_rejected: 0, reject_reason: "" }],
    }));
  }
  function removeLine(i) {
    setForm(f => ({ ...f, lines: f.lines.filter((_, idx) => idx !== i) }));
  }

  const itemUnits = useItemUnits(fromPO ? [] : form.lines.map(l => l.item_id));
  const totals = useMemo(() => {
    // Dari PO: dibukukan dengan harga, diskon & pajak tiap baris PO (sama dengan server); harga invoice hanya dibandingkan.
    const rows = form.lines.map(l => ({ net: lineNet(l), rate: taxFraction(l.po_tax_rate ?? form.tax_rate) }));
    const rates = [...new Set(rows.filter(r => r.net && r.rate).map(r => r.rate))];
    return { ...docTotals(rows), discount: form.lines.reduce((s, l) => s + lineDiscount(l), 0),
      taxLabel: rates.length === 1 ? `Pajak (${fmtNumber(taxPercent(rates[0]), 2)}%)` : "Pajak" };
  }, [form.lines, form.tax_rate]);

  async function save() {
    if (!form.vendor_id) { toast.error("Vendor wajib"); return; }
    if (!form.outlet_id) { toast.error("Outlet wajib"); return; }
    const lines = form.po_id ? form.lines.filter(arrived) : form.lines;
    if (lines.length === 0) {
      toast.error(form.po_id ? "Isi qty diterima minimal untuk satu barang yang datang" : "Tambah minimal satu item"); return;
    }
    const minus = form.lines.findIndex(l => Number(l.qty_received) < 0 || Number(l.qty_rejected) < 0);
    if (minus >= 0) { toast.error(`Baris ${minus + 1}: jumlah tidak boleh minus`); return; }
    const incomplete = lines.findIndex(l => !l.item_name || !arrived(l));
    if (incomplete >= 0) { toast.error(`Lengkapi nama item dan qty diterima di baris ${incomplete + 1}`); return; }
    const noReason = lines.find(l => Number(l.qty_rejected) > 0 && !l.reject_reason);
    if (noReason) { toast.error(`Pilih alasan barang ditolak untuk ${noReason.item_name}`); return; }
    const received = lines.filter(l => Number(l.qty_received) > 0);
    const noBatch = received.find(l => trackFlags[l.item_id]?.batch && !String(l.batch_no || "").trim());
    if (noBatch) { toast.error(`Isi No. Batch untuk ${noBatch.item_name}`); return; }
    const noExpiry = received.find(l => trackFlags[l.item_id]?.expiry && !l.expiry_date);
    if (noExpiry) { toast.error(`Isi Tanggal Kedaluwarsa untuk ${noExpiry.item_name}`); return; }
    setSaving(true);
    try {
      const payload = {
        po_id: form.po_id || null,
        vendor_id: form.vendor_id,
        outlet_id: form.outlet_id,
        receive_date: form.receive_date,
        invoice_no: form.invoice_no,
        invoice_date: form.invoice_date || null,
        tax_rate: form.po_id ? undefined : taxFraction(form.tax_rate),      // dari PO: tarif tiap baris PO
        payment_terms_days: receivingPath ? undefined : Number(form.payment_terms_days === "" ? 30 : form.payment_terms_days),      // penerima barang: termin ikut PO
        lines: lines.map(l => ({
          po_line_index: l.po_line_index,
          item_id: l.item_id, item_name: l.item_name,
          qty_ordered: Number(l.qty_ordered || 0),
          qty_received: Number(l.qty_received),
          unit: l.unit, unit_cost: Number(l.unit_cost || 0),
          condition_note: l.condition_note,
          qty_rejected: Number(l.qty_rejected || 0),
          reject_reason: Number(l.qty_rejected) > 0 ? l.reject_reason : null,
          photo_id: Number(l.qty_rejected) > 0 ? l.photo_id || null : null,
          batch_no: String(l.batch_no || "").trim() || null,
          expiry_date: l.expiry_date || null,
        })),
        notes: form.notes,
      };
      const res = await api.post("/procurement/grs", payload);
      const gr = unwrap(res);
      if (gr.status === "rejected") toast.warning(`GR ${gr.doc_no}: seluruh kiriman ditolak — dicatat tanpa stok, jurnal, dan tagihan.`);
      else if (gr.match_status === "variance") toast.warning(`GR ${gr.doc_no} di-posting, tetapi harga invoice berbeda dari PO. Hutangnya belum bisa dibayar sampai Finance menyetujui selisihnya.`);
      else toast.success(`GR ${gr.doc_no} di-posting. Stok & jurnal terbuat.`);
      markSaved();
      navigate(receivingPath || "/procurement/gr");
    } catch (e) {
      toast.error(e.response?.data?.errors?.[0]?.message || "Gagal posting");
    } finally { setSaving(false); }
  }

  return (
    <div className="space-y-3 lg:space-y-4 max-w-5xl mx-auto" data-testid="gr-form-page">
      <div data-testid="gr-form-header">
        <Button variant="ghost" size="sm" onClick={async () => { if (await confirmDiscard()) navigate(receivingPath || -1); }} className="-ml-2 mb-1" data-testid="gr-form-back">
          <ArrowLeft /> Kembali
        </Button>
        <PageHeader
          icon={PackageOpen}
          title={receivingPath ? "Terima Barang" : "Posting Goods Receipt"}
          subtitle={poInfo ? undefined : "Catat barang yang diterima dari vendor. Stok & jurnal AP terbentuk otomatis."}
          className="mb-0 md:mb-0"
          testId="gr-form-page-header"
        >
          {poInfo && (
            <span className="inline-flex items-center text-xs px-2 py-1 rounded-full glass-input" data-testid="gr-form-po-badge">
              Dari PO {poInfo.doc_no || poInfo.id.slice(0, 8)}
            </span>
          )}
        </PageHeader>
      </div>

      <PeriodLockBanner
        date={form.receive_date}
        action="memposting Goods Receipt"
        onLockState={({ locked, closed }) => setPeriodLocked(locked || closed)}
      />

      <div className="glass-card p-4 grid grid-cols-1 md:grid-cols-3 gap-3 lg:gap-4" data-testid="gr-form-header-card">
        <div className="md:col-span-2 space-y-1">
          <Label htmlFor="gr-vendor-input" className="text-xs md:text-sm font-medium">Vendor *</Label>
          {fromPO ? (
            <Input id="gr-vendor-input" disabled value={form.vendor_name || (loadingPO ? "Memuat…" : "—")} className="glass-input" data-testid="gr-vendor-locked" />
          ) : (
            <VendorAutocomplete
              value={form.vendor_name}
              onChange={v => setForm(f => ({ ...f, vendor_name: v, vendor_id: null }))}
              onSelect={v => setForm(f => ({ ...f, vendor_name: v.name, vendor_id: v.id }))}
              placeholder="Cari vendor…"
              dataTestId="gr-vendor"
            />
          )}
        </div>
        <div className="space-y-1">
          <Label className="text-xs md:text-sm font-medium">Outlet tujuan *</Label>
          {fromPO ? (
            <Input disabled aria-label="Outlet tujuan" value={poInfo?.outlet_name || (loadingPO ? "Memuat…" : "—")} className="glass-input" data-testid="gr-outlet-locked" />
          ) : <OutletScopePicker
            value={form.outlet_id}
            onChange={(id) => {
              setOutletId(id);
              setForm(f => ({ ...f, outlet_id: id }));
            }}
            outlets={scopedOutlets}
            isFullAccess={isFullAccess}
            allowAll={false}
            placeholder="Pilih outlet"
            className="[&>button]:min-w-0 [&>button]:flex-1"
            data-testid="gr-outlet"
          />}
        </div>
        <div className="space-y-1">
          <Label htmlFor="gr-receive-date" className="text-xs md:text-sm font-medium">Tanggal terima</Label>
          <Input id="gr-receive-date" type="date" value={form.receive_date}
            onChange={e => setForm(f => ({ ...f, receive_date: e.target.value }))}
            className="glass-input" data-testid="gr-receive-date" />
        </div>
        <div className="space-y-1">
          <Label htmlFor="gr-invoice-no" className="text-xs md:text-sm font-medium">No. invoice</Label>
          <Input id="gr-invoice-no" value={form.invoice_no}
            onChange={e => setForm(f => ({ ...f, invoice_no: e.target.value }))}
            placeholder="INV-2026-001"
            className="glass-input" data-testid="gr-invoice-no" />
        </div>
        <div className="space-y-1">
          <Label htmlFor="gr-invoice-date" className="text-xs md:text-sm font-medium">Tanggal invoice</Label>
          <Input id="gr-invoice-date" type="date" value={form.invoice_date}
            onChange={e => setForm(f => ({ ...f, invoice_date: e.target.value }))}
            className="glass-input" data-testid="gr-invoice-date" />
        </div>
        {!fromPO && (
          <div className="space-y-1">
            <Label htmlFor="gr-tax-rate" className="text-xs md:text-sm font-medium">Pajak (%)</Label>
            <div>
              <TaxPercentInput id="gr-tax-rate" value={form.tax_rate} className="w-28" testId="gr-tax-rate"
                onChange={v => setForm(f => ({ ...f, tax_rate: v }))} />
            </div>
          </div>
        )}
        {!receivingPath && (
          <div className="space-y-1">
            <Label htmlFor="gr-terms-days" className="text-xs md:text-sm font-medium">Termin pembayaran (hari)</Label>
            <Input id="gr-terms-days" type="number" min="0" value={form.payment_terms_days}
              onChange={e => setForm(f => ({ ...f, payment_terms_days: e.target.value }))}
              className="glass-input" data-testid="gr-terms-days" />
          </div>
        )}
      </div>

      <div className="glass-card p-4" data-testid="gr-lines-card">
        <div className="flex items-center justify-between mb-3" data-testid="gr-lines-toolbar">
          <h3 className="text-sm md:text-base font-semibold">Item diterima {fromPO && <span className="text-xs font-normal text-muted-foreground">(dari PO)</span>}</h3>
          {!fromPO && (
            <Button onClick={addLine} variant="outline" size="sm" data-testid="gr-add-line">
              <Plus /> Tambah item
            </Button>
          )}
        </div>
        <DataTable
          rows={form.lines.map((ln, i) => ({ ...ln, _idx: i }))}
          keyField="_idx"
          loading={loadingPO}
          loadingRows={2}
          stickyHeader={false}
          rowTestIdPrefix="gr-line-row"
          empty={fromPO
            ? <EmptyState title="PO ini tidak bisa diterima" description={loadError || "Semua barang PO ini sudah diterima."} />
            : <EmptyState title="Belum ada item" description="Tambah line item untuk Goods Receipt." />}
          columns={[
            { key: "item", label: "Item", primary: true, nowrap: false,
              render: (ln) => fromPO ? (
                <div className="text-sm font-medium" data-testid={`gr-line-name-${ln._idx}`}>{ln.item_name}</div>
              ) : (<>
                <ItemAutocomplete
                  value={ln.item_name}
                  onChange={v => setForm(f => ({ ...f, lines: f.lines.map((l, i) => (i === ln._idx ? { ...l, item_name: v, item_id: null } : l)) }))}
                  onSelect={(it) => {
                    setForm(f => {
                      const lines = [...f.lines];
                      lines[ln._idx] = { ...lines[ln._idx], item_name: it.name, item_id: it.id, unit: it.unit || lines[ln._idx].unit, unit_cost: it.last_price ?? lines[ln._idx].unit_cost };
                      return { ...f, lines };
                    });
                  }}
                  dataTestId={`gr-line-item-${ln._idx}`}
                />
                <UnlinkedItemNote line={ln} testId={`gr-line-unlinked-${ln._idx}`} />
              </>) },
            { key: "qty_ordered", label: "Qty Order", numeric: true,
              render: (ln) => <span className="text-muted-foreground" data-testid={`gr-line-ordered-${ln._idx}`}>
                {fmtQty(ln.qty_ordered || 0)}{fromPO && ln.qty_remaining < ln.qty_ordered && ` (sisa ${fmtQty(ln.qty_remaining)})`}
              </span> },
            { key: "qty_received", label: "Qty Diterima", numeric: true,
              render: (ln) => {
                const variance = Number(ln.qty_remaining ?? ln.qty_ordered ?? 0) - Number(ln.qty_received || 0);
                return (
                  <div className="flex flex-col items-end gap-0.5">
                    <QtyInput value={ln.qty_received}
                      aria-label={`Qty diterima baris ${ln._idx + 1}`}
                      onValueChange={(v) => setLine(ln._idx, "qty_received", v)}
                      className={`glass-input h-9 text-right tabular-nums w-24 ${variance !== 0 ? "ring-1 ring-amber-500/50" : ""}`}
                      data-testid={`gr-line-qty-${ln._idx}`} />
                    {fromPO && !arrived(ln) && (
                      <span className="text-xs text-amber-800 dark:text-amber-400 whitespace-nowrap" data-testid={`gr-line-not-arrived-${ln._idx}`}>Belum datang</span>
                    )}
                  </div>
                );
              } },
            { key: "unit", label: "Unit",
              render: (ln) => (fromPO ? <span className="text-muted-foreground">{ln.unit}</span> : (
                <ItemUnitField units={itemUnits[ln.item_id]} value={ln.unit} ariaLabel={`Unit baris ${ln._idx + 1}`}
                  onChange={(unit, ratio) => setForm(f => ({ ...f, lines: f.lines.map((l, i) => (i === ln._idx
                    ? { ...l, unit, ...(ratio !== 1 ? { unit_cost: rescale(l.unit_cost, ratio) } : {}) } : l)) }))}
                  testId={`gr-line-unit-${ln._idx}`} />
              )) },
            { key: "unit_cost", label: "Harga satuan", numeric: true,
              render: (ln) => {
                // Harga invoice vs harga PO: GR tetap dibukukan dengan harga PO; selisih ditandai untuk dicek.
                const diff = ln.po_unit_cost ? pctDiff(ln.unit_cost, ln.po_unit_cost) : 0;
                const off = Math.abs(diff) >= 0.5;
                return (
                  <div className="flex flex-col items-end gap-0.5">
                    <MoneyInput value={ln.unit_cost}
                      aria-label={`Harga satuan baris ${ln._idx + 1}`}
                      onValueChange={(v) => setLine(ln._idx, "unit_cost", v)}
                      className={`glass-input h-9 text-right tabular-nums w-32 ${off ? "ring-1 ring-amber-500/60" : ""}`} data-testid={`gr-line-cost-${ln._idx}`} />
                    {off && (
                      <span className="text-xs text-amber-800 dark:text-amber-400 whitespace-nowrap" data-testid={`gr-line-price-diff-${ln._idx}`}
                        title="GR dibukukan dengan harga PO. Selisih dengan invoice perlu dicek ke vendor.">
                        PO {fmtRp(ln.po_unit_cost)} ({diff > 0 ? "+" : ""}{diff.toFixed(1)}%)
                      </span>
                    )}
                  </div>
                );
              } },
            { key: "total", label: "Total", numeric: true,
              render: (ln) => {
                const extra = [lineDiscount(ln) > 0 && `Diskon ${fmtRp(lineDiscount(ln))}`,
                  ln.po_tax_rate > 0 && `Pajak ${fmtNumber(taxPercent(ln.po_tax_rate), 2)}%`].filter(Boolean).join(" · ");
                return (
                  <div data-testid={`gr-line-total-${ln._idx}`}>
                    <div className="font-medium">{fmtRp(lineNet(ln))}</div>
                    {extra && <div className="text-xs text-muted-foreground">{extra}</div>}
                  </div>
                );
              } },
            ...(anyTracked ? [{ key: "batch", label: "Batch / Kedaluwarsa",
              render: (ln) => {
                const t = trackFlags[ln.item_id] || {};
                if (!t.batch && !t.expiry) return <span className="text-xs text-muted-foreground">—</span>;
                return (
                  <div className="flex flex-col gap-1 min-w-[150px]" data-testid={`gr-line-batch-cell-${ln._idx}`}>
                    {t.batch && (
                      <Input value={ln.batch_no || ""} maxLength={100} placeholder="No. Batch"
                        aria-label={`No. Batch baris ${ln._idx + 1}`}
                        onChange={e => setLine(ln._idx, "batch_no", e.target.value)}
                        className="glass-input h-9" data-testid={`gr-line-batch-${ln._idx}`} />
                    )}
                    {t.expiry && (
                      <Input type="date" value={ln.expiry_date || ""} min={form.receive_date || undefined}
                        aria-label={`Tanggal kedaluwarsa baris ${ln._idx + 1}`}
                        onChange={e => setLine(ln._idx, "expiry_date", e.target.value)}
                        className="glass-input h-9" data-testid={`gr-line-expiry-${ln._idx}`} />
                    )}
                  </div>
                );
              } }] : []),
            { key: "condition", label: "Kondisi",
              render: (ln) => <GRConditionCell line={ln} index={ln._idx} onChange={setLine} /> },
          ]}
          rowAction={(ln) => !fromPO ? (
            <Button variant="ghost" size="icon-sm" onClick={() => removeLine(ln._idx)}
              className="hover:bg-destructive/10 hover:text-destructive"
              aria-label={`Hapus baris ${ln._idx + 1}`}
              data-testid={`gr-line-remove-${ln._idx}`}>
              <Trash2 />
            </Button>
          ) : null}
        />
        {fromPO && form.lines.length > 0 && (
          <p className="mt-3 text-xs text-muted-foreground" data-testid="gr-not-arrived-hint">
            Barang yang belum datang: isi 0. Sisanya tetap terbuka di PO dan bisa diterima lewat GR berikutnya.
            Samakan harga satuan dengan faktur; bila berbeda dari PO, selisihnya disetujui Finance.
          </p>
        )}
        <div className="mt-3 max-w-sm ml-auto space-y-1 text-sm" data-testid="gr-totals">
          <div className="flex justify-between"><span className="text-muted-foreground">Subtotal{totals.discount > 0 ? " (sesudah diskon)" : ""}</span><span className="tabular-nums" data-testid="gr-subtotal">{fmtRp(totals.subtotal)}</span></div>
          <div className="flex justify-between"><span className="text-muted-foreground" data-testid="gr-tax-label">{totals.taxLabel}</span><span className="tabular-nums" data-testid="gr-tax-amount">{fmtRp(totals.tax)}</span></div>
          <div className="flex justify-between pt-2 border-t border-border/50 text-base font-semibold"><span>Grand Total</span><span className="tabular-nums" data-testid="gr-grand-total">{fmtRp(totals.grand)}</span></div>
        </div>
      </div>

      <div className="glass-card p-4 space-y-1" data-testid="gr-notes-card">
        <Label htmlFor="gr-notes" className="text-xs md:text-sm font-medium">Catatan</Label>
        <Textarea id="gr-notes" value={form.notes}
          onChange={e => setForm(f => ({ ...f, notes: e.target.value }))}
          className="glass-input min-h-[80px]" data-testid="gr-notes" />
      </div>

      <FormActionBar dirty={dirty} testId="gr-actions">
        <Button onClick={save} disabled={saving || periodLocked || loadingPO || Boolean(loadError)} data-testid="gr-save">
          <Save /> {saving ? "Memposting…" : "Posting GR"}
        </Button>
      </FormActionBar>
    </div>
  );
}
