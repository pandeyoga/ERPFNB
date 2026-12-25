/** POForm/index.jsx — purchase order form. */
/** PO Form — create new Purchase Order. Optionally seed from approved PR.
 *  Phase 9B: Adds VendorComparisonPanel right-rail when items selected.
 *  Phase 9D: Adds AI Vendor Recommendation modal trigger near vendor field.
 *  Smart Procurement: Adds vendor availability check, market ref price, alt vendor suggestion.
 *  Outlet Scope: auto-selects user default outlet; restricted staff see only their outlets. */
import { useEffect, useMemo, useState, useCallback } from "react";
import { Link, useNavigate, useSearchParams } from "react-router-dom";
import { ArrowLeft, Save, Plus, Trash2, AlertTriangle, XCircle, ChevronRight, FileCheck } from "lucide-react";
import api, { errMsg, unwrap } from "@/lib/api";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { MoneyInput, QtyInput } from "@/components/shared/NumberInput";
import { Label } from "@/components/ui/label";
import { Textarea } from "@/components/ui/textarea";
import PageHeader from "@/components/shared/PageHeader";
import { FormActionBar, useDirtyState, confirmDiscard } from "@/components/shared/UnsavedChanges";
import ItemAutocomplete from "@/components/shared/ItemAutocomplete";
import VendorAutocomplete from "@/components/shared/VendorAutocomplete";
import VendorComparisonPanel from "@/components/shared/VendorComparisonPanel";
import OutletScopePicker from "@/components/shared/OutletScopePicker";
import useOutletScope from "@/hooks/useOutletScope";
import useOutletScopeGuard from "@/hooks/useOutletScopeGuard";
import { AIVendorRecommendationModal } from "@/components/shared/AIVendorRecommendation";
import DataTable from "@/components/shared/DataTable";
import EmptyState from "@/components/shared/EmptyState";
import { fmtRp, todayJakartaISO, fmtNumber, fmtPct, fmtPctChange } from "@/lib/format";
import { toast } from "sonner";
import { useAuth } from "@/lib/auth";
import {
  Dialog, DialogContent, DialogHeader, DialogTitle
} from "@/components/ui/dialog";

import { fetchAll } from "@/lib/api";
import { decodePrefill } from "@/lib/prefill";
import { groupByVendor, leftOpen, openPrLines, prIdsOf, withPrRefs } from "../poDraft";
import ItemUnitField, { priceIn, rescale, useItemUnits } from "../ItemUnitField";
import UnlinkedItemNote from "../UnlinkedItemNote";
import { namesOf } from "../zeroPrice";
import { TaxPercentInput, docTotals, taxFraction } from "../docTax";
import { usePriceCheck, PriceCheckNote, priceCheckSummary } from "../priceCheck";
const fmt = (n) => fmtNumber(n); // DUP-10: shared formatter

const needsPrice = (l) => Boolean(l.item_name) && !(Number(l.unit_cost) > 0);      // M-126: PO tidak boleh Rp 0
const lineNet = (l) => Number(l.qty || 0) * Number(l.unit_cost || 0) - Number(l.discount || 0);
const BLANK_LINE = { item_name: "", item_id: null, qty: 1, unit: "pcs", unit_cost: 0, discount: 0, tax_rate: 0, availability_status: null, ref_price: null, ref_quarter: null };

export default function POForm() {
  const navigate = useNavigate();
  const [search] = useSearchParams();
  const fromPRIds = search.getAll("pr");
  const qVendorId = search.get("vendor_id") || "";
  const { can } = useAuth();

  const { outletId, setOutletId, scopedOutlets, allOutlets, isFullAccess, isRestricted, loaded: outletsLoaded } = useOutletScope("", { form: true }); // form: semua toko dalam akses, nilai awal dari konteks
  const [vendors, setVendors] = useState([]);
  const [saving, setSaving] = useState(false);
  const [form, setForm] = useState({
    vendor_id: "", vendor_name: "",
    outlet_id: "",
    pr_ids: [],
    order_date: todayJakartaISO(),
    expected_delivery_date: "",
    payment_terms_days: 30,
    lines: [BLANK_LINE],
    notes: "",
  });
  // Baris PR saat form dibuka: pembanding untuk memberi tahu barang PR yang tidak ikut ke PO ini (M-135)
  const [prSeed, setPrSeed] = useState([]);
  const [prDocs, setPrDocs] = useState({}); // {pr_id: nomor dokumen}

  const { dirty, markSaved } = useDirtyState(form);
  // Cek harga per baris: acuan wilayah toko (satuan sama), penawaran vendor ini & termurah; ambang dari Pengaturan Sourcing
  const { checks, alertPct } = usePriceCheck({ lines: form.lines, outletId: form.outlet_id, vendorId: form.vendor_id, on: form.order_date });
  const priceSummary = priceCheckSummary(checks, alertPct);

  // Guard: warn if pre-filled outlet (from PR) is not in user's scope
  useOutletScopeGuard({
    requestedOutletId: form.outlet_id,
    setOutletId,
    scopedOutlets,
    isRestricted,
    loaded: outletsLoaded,
  });

  // Sync outletId → form.outlet_id (auto-select on load)
  useEffect(() => {
    if (outletId) {
      setForm(f => (f.outlet_id ? f : { ...f, outlet_id: outletId }));
    }
  }, [outletId]);

  // Smart Procurement state
  const [vendorCatalog, setVendorCatalog] = useState({}); // {item_id: vendor_item_doc}
  const [loadingCatalog, setLoadingCatalog] = useState(false);
  const [showAltVendor, setShowAltVendor] = useState(false);
  const [altVendorLineIdx, setAltVendorLineIdx] = useState(null);
  const [altVendors, setAltVendors] = useState([]);
  const [loadingAlt, setLoadingAlt] = useState(false);

  useEffect(() => {
    // Load vendors only — outlets are provided by useOutletScope
    fetchAll("/master/vendors")
      .then((v) => setVendors(unwrap(v) || []))
      .catch(() => {});
  }, []);

  // Fetch vendor catalog when vendor changes
  const fetchVendorCatalog = useCallback(async (vendorId) => {
    if (!vendorId) { setVendorCatalog({}); return; }
    setLoadingCatalog(true);
    try {
      const res = await api.get(`/vendor-items/vendor/${vendorId}?per_page=200`);
      const items = res.data.data || [];
      const map = {};
      items.forEach(vi => { map[vi.item_id] = vi; });
      setVendorCatalog(map);
    } catch (_) {
      setVendorCatalog({});
    } finally { setLoadingCatalog(false); }
  }, []);

  const seedFromPr = useCallback(({ outlet_id, lines, notes }) => {
    const seed = lines.map(l => ({ ...BLANK_LINE, ...l }));
    setPrSeed(seed.filter(l => l.pr_refs?.length));
    setForm(f => ({ ...f, outlet_id: outlet_id || f.outlet_id, pr_ids: prIdsOf(seed), lines: seed, notes: notes || f.notes }));
    if (outlet_id) setOutletId(outlet_id); // picker toko ikut toko PR
  // eslint-disable-next-line react-hooks/exhaustive-deps -- setOutletId dari useOutletScope (setter state)
  }, []);

  // Optional: seed from approved PRs — hanya sisa yang belum dipesan
  useEffect(() => {
    if (fromPRIds.length === 0) return;
    Promise.all(fromPRIds.map(pid => api.get(`/procurement/prs/${pid}`).then(unwrap)))
      .then(prs => {
        const outlet_id = prs[0]?.outlet_id || null;
        const same = prs.filter(p => (p.outlet_id || null) === outlet_id);
        if (same.length < prs.length) toast.warning("PR dari toko lain tidak ikut — buat PO terpisah untuk tiap toko");
        const lines = same.flatMap(openPrLines);
        if (lines.length === 0) { toast.info("Semua barang PR ini sudah dipesan"); return; }
        setPrDocs(Object.fromEntries(same.map(p => [p.id, p.doc_no])));
        seedFromPr({ outlet_id, lines });
      }).catch(e => toast.error(e.response?.data?.errors?.[0]?.message || "Gagal memuat PR — muat ulang halaman"));
  // eslint-disable-next-line react-hooks/exhaustive-deps -- prefill dari PR sekali (jumlah PR dari URL)
  }, [fromPRIds.length]);

  // Prefill dari PR Consolidation: ?prefill=<base64 JSON {outlet_id, lines, note}>
  // (sebelumnya param ini dikirim tapi tidak pernah dibaca → form PO kosong)
  useEffect(() => {
    const data = decodePrefill(search.get("prefill"));
    if (!data || !Array.isArray(data.lines) || data.lines.length === 0) return;
    setPrDocs(data.pr_docs || {});
    seedFromPr({
      outlet_id: data.outlet_id, notes: data.note,
      lines: data.lines.map(l => ({
        item_name: l.item_name || "", item_id: l.item_id || null,
        qty: Number(l.qty || 1), unit: l.unit || "pcs",
        unit_cost: Number(l.unit_cost || 0), pr_refs: l.pr_refs || [],
      })),
    });
    toast.success(`Form PO diisi dari konsolidasi (${data.lines.length} item)`);
  // eslint-disable-next-line react-hooks/exhaustive-deps -- prefill dari URL sekali saat mount
  }, []);

  // Deep-link dari Vendor Recommendation: ?vendor_id=<id> memilih vendor otomatis
  useEffect(() => {
    if (!qVendorId) return;
    const v = vendors.find(x => x.id === qVendorId);
    if (v) setForm(f => (f.vendor_id ? f : { ...f, vendor_id: v.id, vendor_name: v.name }));
  }, [qVendorId, vendors]);

  // Fetch vendor catalog when vendor changes
  useEffect(() => {
    if (form.vendor_id) {
      fetchVendorCatalog(form.vendor_id);
    }
  }, [form.vendor_id, fetchVendorCatalog]);

  function setLine(i, key, val) {
    setForm(f => {
      const lines = [...f.lines];
      lines[i] = { ...lines[i], [key]: val };
      return { ...f, lines };
    });
  }
  function addLine() {
    setForm(f => ({ ...f, lines: [...f.lines, BLANK_LINE] }));
  }
  function removeLine(i) {
    setForm(f => ({ ...f, lines: f.lines.filter((_, idx) => idx !== i) }));
  }

  // Mark line item as unavailable from current vendor
  const handleMarkUnavailable = async (i, itemId) => {
    if (!form.vendor_id || !itemId) return;
    try {
      await api.post(`/vendor-items/vendor/${form.vendor_id}/item/${itemId}/unavailable`, {});
      toast.warning("Item ditandai tidak tersedia dari vendor ini");
      // Refresh catalog
      fetchVendorCatalog(form.vendor_id);
    } catch (e) { toast.error(errMsg(e, "Gagal menandai barang tidak tersedia")); }
  };

  // Open alternative vendor modal for a line
  const openAltVendor = async (i) => {
    const line = form.lines[i];
    if (!line.item_id) return;
    setAltVendorLineIdx(i);
    setLoadingAlt(true);
    setShowAltVendor(true);
    try {
      const res = await api.get(`/market-list/items/${line.item_id}/vendors?include_unavailable=false`);
      const allVendors = res.data.data || [];
      // Exclude current vendor
      setAltVendors(allVendors.filter(v => v.vendor_id !== form.vendor_id));
    } finally { setLoadingAlt(false); }
  };

  // Vendor alternatif untuk satu baris → saat disimpan baris itu menjadi PO terpisah (lihat groupByVendor)
  const selectAltVendorForLine = (altVendor) => {
    const i = altVendorLineIdx;
    if (i === null) return;
    // Update the unit_cost with alt vendor's price
    setForm(f => {
      const lines = [...f.lines];
      lines[i] = {
        ...lines[i],
        unit_cost: priceIn(itemUnits[lines[i].item_id], altVendor.current_price, altVendor.unit, lines[i].unit) || lines[i].unit_cost,
        _alt_vendor_id: altVendor.vendor_id,
        _alt_vendor_name: altVendor.vendor_name,
        _needs_split: true,
      };
      return { ...f, lines };
    });
    toast.info(`Vendor alternatif dipilih: ${altVendor.vendor_name}. Item ini dibuatkan PO terpisah saat disimpan.`);
    setShowAltVendor(false);
  };

  const undoSplit = (i) => setForm(f => ({
    ...f, lines: f.lines.map((l, idx) => (idx === i ? { ...l, _alt_vendor_id: null, _alt_vendor_name: null, _needs_split: false } : l)),
  }));

  const itemUnits = useItemUnits(form.lines.map(l => l.item_id));
  const vendorGroups = useMemo(() => groupByVendor(form), [form]);
  const notOrdered = useMemo(() => leftOpen(form.lines, prSeed), [form.lines, prSeed]);

  const totals = useMemo(() => docTotals(form.lines.map(l => ({ net: lineNet(l), rate: taxFraction(l.tax_rate) }))), [form.lines]);

  // Phase 9B: collect item_ids for vendor comparison panel
  const selectedItemIds = useMemo(
    () => form.lines.map(l => l.item_id).filter(Boolean),
    [form.lines],
  );

  function applyVendorPriceToLine(vendorId, item, vendor) {
    const mine = form.lines.filter(ln => ln.item_id === item.item_id);
    if (!mine.some(ln => priceIn(itemUnits[ln.item_id], vendor.last_unit_cost, item.unit, ln.unit) != null)) {
      toast.error(`Harga ${vendor.vendor_name} per ${item.unit}, sedangkan barisnya ${mine[0]?.unit || "tanpa satuan"}. Samakan satuannya dulu.`);
      return;
    }
    setForm(f => {
      const lines = f.lines.map(ln => {
        const cost = ln.item_id === item.item_id ? priceIn(itemUnits[ln.item_id], vendor.last_unit_cost, item.unit, ln.unit) : null;
        return cost == null ? ln : { ...ln, unit_cost: cost };
      });
      // also set vendor on form if not yet picked
      const v = vendors.find(x => x.id === vendorId);
      return {
        ...f,
        lines,
        vendor_id: f.vendor_id || vendorId,
        vendor_name: f.vendor_name || (v?.name || ""),
      };
    });
    toast.success(`${vendor.vendor_name}: harga ${fmtRp(vendor.last_unit_cost)} per ${item.unit} diterapkan`);
  }

  async function save() {
    if (!form.vendor_id) { toast.error("Vendor wajib"); return; }
    if (form.lines.length === 0) { toast.error("Tambah minimal satu item"); return; }
    const bad = form.lines.findIndex(l => !l.item_name || !(Number(l.qty) > 0));
    if (bad >= 0) {
      const name = form.lines[bad].item_name;
      toast.error(name ? `Isi jumlah lebih dari 0 untuk ${name} (baris ${bad + 1}), atau hapus barisnya` : `Isi nama item di baris ${bad + 1}, atau hapus barisnya`); return;
    }
    const unpriced = form.lines.filter(needsPrice);
    if (unpriced.length) {
      toast.error(`Harga ${namesOf(unpriced)} belum diisi, jadi PO belum bisa disimpan. Isi harga dari supplier, atau hapus barisnya.`); return;
    }
    const taxed = form.lines.findIndex(l => taxFraction(l.tax_rate) > 0.5);
    if (taxed >= 0) { toast.error(`Pajak baris ${taxed + 1} (${form.lines[taxed].item_name}) terlalu besar. Isi dalam persen, mis. 11 untuk 11%.`); return; }
    if (!form.outlet_id) { toast.error("Pilih outlet tujuan PO"); return; }
    setSaving(true);
    const saved = [];
    try {
      const linked = { ...form, lines: withPrRefs(form.lines, prSeed) };
      for (const g of groupByVendor(linked)) {
        const res = await api.post("/procurement/pos", {
          vendor_id: g.vendor_id,
          outlet_id: form.outlet_id,
          pr_ids: prIdsOf(g.lines),
          order_date: form.order_date,
          expected_delivery_date: form.expected_delivery_date || null,
          payment_terms_days: Number(form.payment_terms_days || 30),
          lines: g.lines.map(l => ({
            item_id: l.item_id, item_name: l.item_name,
            qty: Number(l.qty), unit: l.unit,
            unit_cost: Number(l.unit_cost || 0),
            discount: Number(l.discount || 0),
            tax_rate: taxFraction(l.tax_rate),
            ...(l.pr_refs?.length ? { pr_refs: l.pr_refs } : {}),
          })),
          notes: form.notes,
        });
        saved.push({ po: unwrap(res), idx: g.idx });
      }
      markSaved();
      toast.success(saved.length > 1 ? `${saved.length} PO dibuat: ${saved.map(x => x.po.doc_no).join(", ")}` : "PO dibuat");
      navigate(saved.length > 1 ? "/procurement/po" : `/procurement/po/${saved[0].po.id}`);
    } catch (e) {
      const msg = e.response?.data?.errors?.[0]?.message || "Gagal simpan";
      if (saved.length) {
        // PO yang sudah tersimpan dikeluarkan dari form supaya tidak terkirim dua kali saat disimpan lagi
        const done = new Set(saved.flatMap(x => x.idx));
        setForm(f => ({ ...f, lines: f.lines.filter((_, i) => !done.has(i)) }));
        setPrSeed(seed => leftOpen(form.lines.filter((_, i) => done.has(i)), seed).map(({ left, ...l }) => ({ ...l, qty: left })));
        toast.error(`${saved.map(x => x.po.doc_no).join(", ")} sudah dibuat, tetapi sisanya gagal: ${msg}`);
      } else toast.error(msg);
    } finally { setSaving(false); }
  }

  return (
    <>
    <div className="space-y-3 lg:space-y-4 max-w-7xl mx-auto" data-testid="po-form-page">
      <div>
        <Button variant="ghost" size="sm" onClick={async () => { if (await confirmDiscard()) navigate(-1); }} className="-ml-2 mb-1" data-testid="po-back">
          <ArrowLeft /> Kembali
        </Button>
        <PageHeader
          icon={FileCheck}
          title="PO Baru"
          subtitle="Pilih vendor, isi item & harga. PO tersimpan sebagai draft sebelum diajukan/dikirim."
          className="mb-0 md:mb-0"
        />
      </div>

      <div className="grid grid-cols-1 2xl:grid-cols-3 gap-3 lg:gap-4">
        {/* MAIN COLUMN */}
        <div className="space-y-3 lg:space-y-4 2xl:col-span-2">

      <div className="glass-card p-4 grid grid-cols-1 md:grid-cols-3 gap-3 lg:gap-4" data-testid="po-form-header-card">
        <div className="md:col-span-2 space-y-1">
          <Label className="text-xs md:text-sm font-medium">Vendor *</Label>
          <div className="flex items-center gap-2">
            <div className="flex-1">
              <VendorAutocomplete
                value={form.vendor_name}
                onChange={v => setForm(f => ({ ...f, vendor_name: v, vendor_id: null }))}
                onSelect={v => setForm(f => ({ ...f, vendor_name: v.name, vendor_id: v.id }))}
                placeholder="Cari vendor…"
                dataTestId="po-vendor"
              />
            </div>
            {can("ai.vendor_recommend.use") && (form.lines || []).some(l => l.item_id) && (
              <AIVendorRecommendationModal
                itemId={(form.lines || []).find(l => l.item_id)?.item_id}
                triggerLabel="Rekomendasi"
                onSelect={(c) => {
                  setForm(f => ({ ...f, vendor_id: c.vendor_id, vendor_name: c.vendor_name }));
                  toast.success(`Vendor "${c.vendor_name}" dipilih dari rekomendasi.`);
                }}
              />
            )}
            {can("ai.vendor_recommend.use") && fromPRIds.length > 0 && (
              <AIVendorRecommendationModal
                prId={fromPRIds[0]}
                triggerLabel="Rekomendasi PR"
                onSelect={(c) => {
                  setForm(f => ({ ...f, vendor_id: c.vendor_id, vendor_name: c.vendor_name }));
                  toast.success(`Vendor "${c.vendor_name}" dipilih dari konsensus PR.`);
                }}
              />
            )}
          </div>
        </div>
        <div className="space-y-1">
          <Label className="text-xs md:text-sm font-medium">Outlet tujuan *</Label>
          <div>
            {prSeed.length > 0 && form.outlet_id ? (
              <p className="flex h-9 items-center text-sm font-medium" data-testid="po-outlet-locked">
                {allOutlets.find(o => o.id === form.outlet_id)?.name || "Toko PR"}
                <span className="ml-2 text-xs font-normal text-muted-foreground">sesuai PR</span>
              </p>
            ) : <OutletScopePicker
              value={form.outlet_id}
              onChange={(id) => {
                setOutletId(id);
                setForm(f => ({ ...f, outlet_id: id }));
              }}
              outlets={scopedOutlets}
              isFullAccess={isFullAccess}
              allowAll={false}
              placeholder="Pilih toko"
              className="[&>button]:min-w-0 [&>button]:flex-1"
              data-testid="po-outlet"
            />}
          </div>
        </div>
        <div className="space-y-1">
          <Label htmlFor="po-order-date" className="text-xs md:text-sm font-medium">Tanggal order</Label>
          <Input id="po-order-date" type="date" value={form.order_date}
            onChange={e => setForm(f => ({ ...f, order_date: e.target.value }))}
            className="glass-input" data-testid="po-order-date" />
        </div>
        <div className="space-y-1">
          <Label htmlFor="po-expected-delivery" className="text-xs md:text-sm font-medium">Estimasi tiba</Label>
          <Input id="po-expected-delivery" type="date" value={form.expected_delivery_date}
            onChange={e => setForm(f => ({ ...f, expected_delivery_date: e.target.value }))}
            className="glass-input" data-testid="po-expected-delivery" />
        </div>
        <div className="space-y-1">
          <Label htmlFor="po-payment-terms" className="text-xs md:text-sm font-medium">Termin pembayaran (hari)</Label>
          <Input id="po-payment-terms" type="number" min="0" value={form.payment_terms_days}
            onChange={e => setForm(f => ({ ...f, payment_terms_days: e.target.value }))}
            className="glass-input" data-testid="po-payment-terms" />
        </div>
      </div>

      {form.pr_ids.length > 0 && (
        <div className="glass-card p-3 text-sm flex flex-wrap items-center gap-x-3 gap-y-1" data-testid="po-source-prs">
          <span className="font-medium">Dari {form.pr_ids.length} PR:</span>
          {form.pr_ids.map(p => (
            <Link key={p} to={`/procurement/pr/${p}`} target="_blank" rel="noopener noreferrer"
              className="text-xs text-primary hover:underline" data-testid={`po-source-pr-${p}`}>
              {prDocs[p] || "Buka PR"}
            </Link>
          ))}
          {notOrdered.length > 0 && (
            <p className="w-full text-amber-800 dark:text-amber-400" data-testid="po-pr-left-open">
              <AlertTriangle className="inline h-3.5 w-3.5 mr-1 -mt-0.5" />
              Tidak ikut di PO ini dan tetap terbuka di PR: {notOrdered.map(l => `${l.item_name} ${fmtNumber(l.left, 3)} ${l.unit}`).join(", ")}
            </p>
          )}
        </div>
      )}

      <div className="glass-card p-4" data-testid="po-lines-card">
        <div className="flex items-center justify-between mb-3" data-testid="po-lines-toolbar">
          <h3 className="text-sm md:text-base font-semibold">Item</h3>
          <Button onClick={addLine} variant="outline" size="sm" data-testid="po-add-line">
            <Plus /> Tambah item
          </Button>
        </div>
        <DataTable
          rows={form.lines.map((ln, i) => ({ ...ln, _idx: i }))}
          keyField="_idx"
          loading={loadingCatalog}
          loadingRows={2}
          stickyHeader={false}
          rowTestIdPrefix="po-line-row"
          rowClassName={(ln) => (ln.item_id && vendorCatalog[ln.item_id]?.availability_status === "unavailable") ? "bg-red-50" : ""}
          empty={<EmptyState title="Belum ada item" description="Tambah line item untuk Purchase Order." />}
          columns={[
            { key: "item", label: "Item", primary: true, nowrap: false, className: "min-w-[220px]",
              render: (ln) => {
                const i = ln._idx;
                const vendorItem = ln.item_id ? vendorCatalog[ln.item_id] : null;
                const isUnavailable = vendorItem?.availability_status === "unavailable";
                return (
                  <div>
                    <ItemAutocomplete
                      value={ln.item_name}
                      onChange={v => setForm(f => ({ ...f, lines: f.lines.map((l, i) => (i === ln._idx ? { ...l, item_name: v, item_id: null } : l)) }))}
                      onSelect={(it) => {
                        setForm(f => {
                          const lines = [...f.lines];
                          const vi = vendorCatalog[it.id]?.current_price > 0 ? vendorCatalog[it.id] : null;   // harga vendor berlaku untuk satuannya sendiri
                          lines[i] = {
                            ...lines[i], item_name: it.name, item_id: it.id,
                            unit: vi?.unit || it.unit || lines[i].unit,
                            unit_cost: vi?.current_price ?? it.last_price ?? lines[i].unit_cost,
                            availability_status: vendorCatalog[it.id]?.availability_status || null,
                          };
                          return { ...f, lines };
                        });
                      }}
                      dataTestId={`po-line-item-${i}`}
                    />
                    <UnlinkedItemNote line={ln} testId={`po-line-unlinked-${i}`} />
                    <PriceCheckNote check={checks[i]} alertPct={alertPct} unitCost={ln.unit_cost} testId={`po-line-price-check-${i}`} />
                    {isUnavailable && (
                      <div className="flex items-center gap-1 mt-1">
                        <span className="text-xs text-red-700 dark:text-red-400 flex items-center gap-1">
                          <AlertTriangle className="h-3 w-3" />Tidak tersedia dari vendor ini
                        </span>
                        <Button size="sm" variant="link" className="h-auto p-0 text-xs" onClick={() => openAltVendor(i)} data-testid={`po-line-alt-link-${i}`}>
                          Cari vendor alternatif
                        </Button>
                      </div>
                    )}
                    {ln._needs_split && (
                      <div className="text-xs mt-1 text-orange-800 dark:text-orange-400 flex items-center gap-1">
                        <AlertTriangle className="h-3 w-3" />
                        Split ke: <strong>{ln._alt_vendor_name}</strong>
                        <span className="text-muted-foreground">(PO terpisah)</span>
                        <Button size="sm" variant="link" className="p-0 text-xs" onClick={() => undoSplit(i)} data-testid={`po-line-unsplit-${i}`}>Batalkan</Button>
                      </div>
                    )}
                    {vendorItem && !isUnavailable && vendorItem.current_price > 0 && !ln._needs_split && (
                      <div className="text-xs mt-0.5 text-green-700 dark:text-green-400">
                        Harga vendor: Rp {fmt(vendorItem.current_price)}{vendorItem.unit ? `/${vendorItem.unit}` : ""}
                        {vendorItem.last_gr_date && <span className="text-muted-foreground ml-1">(GR {vendorItem.last_gr_date})</span>}
                      </div>
                    )}
                  </div>
                );
              } },
            { key: "qty", label: "Qty", numeric: true,
              render: (ln) => (
                <QtyInput value={ln.qty} aria-label={`Qty baris ${ln._idx + 1}`} onValueChange={v => setLine(ln._idx, "qty", v)}
                  className="glass-input w-20" data-testid={`po-line-qty-${ln._idx}`} />
              ) },
            { key: "unit", label: "Unit",
              render: (ln) => (
                <ItemUnitField units={itemUnits[ln.item_id]} value={ln.unit} ariaLabel={`Unit baris ${ln._idx + 1}`}
                  onChange={(unit, ratio) => setForm(f => ({ ...f, lines: f.lines.map((l, i) => (i === ln._idx
                    ? { ...l, unit, ...(ratio !== 1 ? { unit_cost: rescale(l.unit_cost, ratio) } : {}) } : l)) }))}
                  testId={`po-line-unit-${ln._idx}`} />
              ) },
            { key: "unit_cost", label: "Harga satuan", numeric: true,
              render: (ln) => (
                <div>
                  <MoneyInput value={ln.unit_cost} aria-label={`Harga satuan baris ${ln._idx + 1}`} onValueChange={v => setLine(ln._idx, "unit_cost", v)}
                    aria-invalid={needsPrice(ln) || undefined}
                    className={`glass-input w-32${needsPrice(ln) ? " border-destructive" : ""}`} data-testid={`po-line-unit-cost-${ln._idx}`} />
                  {needsPrice(ln) && <p className="mt-1 text-xs text-destructive" data-testid={`po-line-price-missing-${ln._idx}`}>Harga belum diisi</p>}
                </div>
              ) },
            { key: "discount", label: "Diskon", numeric: true,
              render: (ln) => (
                <MoneyInput value={ln.discount} aria-label={`Diskon baris ${ln._idx + 1}`} onValueChange={v => setLine(ln._idx, "discount", v)}
                  className="glass-input w-24" data-testid={`po-line-discount-${ln._idx}`} />
              ) },
            { key: "tax_rate", label: "Pajak (%)", numeric: true,
              render: (ln) => (
                <TaxPercentInput value={ln.tax_rate} aria-label={`Pajak (persen) baris ${ln._idx + 1}`}
                  onChange={v => setLine(ln._idx, "tax_rate", v)} testId={`po-line-tax-${ln._idx}`} />
              ) },
            { key: "subtotal", label: "Subtotal", numeric: true,
              render: (ln) => {
                const total = lineNet(ln) * (1 + taxFraction(ln.tax_rate));
                return <span className="font-medium" data-testid={`po-line-subtotal-${ln._idx}`}>{fmtRp(total)}</span>;
              } },
          ]}
          rowAction={(ln) => {
            const i = ln._idx;
            const vendorItem = ln.item_id ? vendorCatalog[ln.item_id] : null;
            const isUnavailable = vendorItem?.availability_status === "unavailable";
            return (
              <div className="flex gap-1 justify-end">
                {ln.item_id && form.vendor_id && !isUnavailable && (
                  <Button variant="ghost" size="icon-sm" onClick={() => handleMarkUnavailable(i, ln.item_id)}
                    className="text-muted-foreground hover:bg-destructive/10 hover:text-destructive"
                    title="Tandai tidak tersedia" aria-label={`Tandai item baris ${i + 1} tidak tersedia dari vendor`}
                    data-testid={`po-line-unavailable-${i}`}>
                    <XCircle />
                  </Button>
                )}
                {ln.item_id && isUnavailable && (
                  <Button variant="ghost" size="icon-sm" onClick={() => openAltVendor(i)}
                    className="text-orange-800 dark:text-orange-400"
                    title="Cari vendor alternatif" aria-label={`Cari vendor alternatif untuk baris ${i + 1}`}
                    data-testid={`po-line-alt-${i}`}>
                    <ChevronRight />
                  </Button>
                )}
                <Button variant="ghost" size="icon-sm" onClick={() => removeLine(i)}
                  className="hover:bg-destructive/10 hover:text-destructive"
                  aria-label={`Hapus baris ${i + 1}`}
                  data-testid={`po-line-remove-${i}`}>
                  <Trash2 />
                </Button>
              </div>
            );
          }}
        />
        <div className="mt-4 max-w-sm ml-auto space-y-1.5 text-sm" data-testid="po-totals">
          <div className="flex justify-between"><span className="text-muted-foreground">Subtotal</span><span className="tabular-nums" data-testid="po-subtotal">{fmtRp(totals.subtotal)}</span></div>
          <div className="flex justify-between"><span className="text-muted-foreground">Pajak</span><span className="tabular-nums" data-testid="po-tax">{fmtRp(totals.tax)}</span></div>
          <div className="flex justify-between pt-2 border-t border-border/50 text-base font-semibold"><span>Grand Total</span><span className="tabular-nums" data-testid="po-grand-total">{fmtRp(totals.grand)}</span></div>
        </div>
      </div>

      <div className="glass-card p-4 space-y-1" data-testid="po-notes-card">
        <Label htmlFor="po-notes" className="text-xs md:text-sm font-medium">Catatan</Label>
        <Textarea id="po-notes" value={form.notes}
          onChange={e => setForm(f => ({ ...f, notes: e.target.value }))}
          className="glass-input min-h-[80px]" data-testid="po-notes" />
      </div>
        </div>
        {/* /MAIN COLUMN */}

        {/* RIGHT COLUMN — Vendor Comparison Panel */}
        <div className="2xl:col-span-1">
          <div className="2xl:sticky 2xl:top-4">
            <VendorComparisonPanel
              itemIds={selectedItemIds}
              days={180}
              compact
              onSelectVendor={applyVendorPriceToLine}
            />
          </div>
        </div>
      </div>

      {/* Simpan selalu terlihat di bawah form (DESIGN_SYSTEM §10.4). */}
      <FormActionBar dirty={dirty} hint="PO tersimpan sebagai draft sebelum diajukan/dikirim.">
        {(priceSummary.above > 0 || priceSummary.overOffer > 0) && (
          <span className="text-xs text-amber-800 dark:text-amber-400 mr-2" data-testid="po-price-warning">
            <AlertTriangle className="inline h-3.5 w-3.5 mr-1 -mt-0.5" />
            {[priceSummary.above > 0 && `${priceSummary.above} baris > acuan +${fmtPct(alertPct, 2)}`,
              priceSummary.overOffer > 0 && `${priceSummary.overOffer} baris di atas penawaran vendor`].filter(Boolean).join(" · ")}
          </span>
        )}
        {vendorGroups.length > 1 && form.vendor_id && (
          <span className="text-xs text-muted-foreground mr-2" data-testid="po-split-note">
            {vendorGroups.map(g => `${g.vendor_name} (${g.lines.length} item)`).join(" · ")}
          </span>
        )}
        <Button onClick={save} disabled={saving} data-testid="po-save">
          <Save /> {saving ? "Menyimpan…" : vendorGroups.length > 1 && form.vendor_id ? `Simpan ${vendorGroups.length} PO` : "Simpan PO"}
        </Button>
      </FormActionBar>
    </div>

    {/* Alternative Vendor Modal */}
    <Dialog open={showAltVendor} onOpenChange={setShowAltVendor}>
      <DialogContent className="max-w-lg" data-testid="po-alt-vendor-dialog">
        <DialogHeader>
          <DialogTitle className="flex items-center gap-2">
            <AlertTriangle className="h-5 w-5 text-orange-800 dark:text-orange-400" />
            Cari Vendor Alternatif
          </DialogTitle>
        </DialogHeader>
        <div className="py-2">
          {altVendorLineIdx !== null && (
            <div className="bg-red-50 border border-red-200 rounded p-3 mb-4 text-sm" data-testid="po-alt-context">
              <strong>{form.lines[altVendorLineIdx]?.item_name}</strong> tidak tersedia dari{" "}
              <strong>{form.vendor_name}</strong>. Pilih vendor alternatif:
            </div>
          )}
          {loadingAlt ? (
            <div className="text-center py-6 text-muted-foreground" data-testid="po-alt-loading">Mencari vendor alternatif...</div>
          ) : altVendors.length === 0 ? (
            <div className="text-center py-6 text-muted-foreground" data-testid="po-alt-empty">
              <AlertTriangle className="h-10 w-10 mx-auto mb-2 opacity-30" />
              <div>Tidak ada vendor lain yang menyuplai item ini</div>
              <div className="text-xs mt-1">Pertimbangkan Urgent Purchase atau tambah vendor baru</div>
            </div>
          ) : altVendors.map(v => (
            <div key={v.vendor_id} className="flex items-center justify-between p-3 border rounded-lg mb-2 hover:bg-blue-50 cursor-pointer" onClick={() => selectAltVendorForLine(v)}
              data-testid={`po-alt-vendor-${v.vendor_id}`}>
              <div>
                <div className="font-medium text-sm">{v.vendor_name}</div>
                <div className="text-xs text-muted-foreground">{v.vendor_code}</div>
                {v.ref_price && (
                  <div className="text-xs text-muted-foreground mt-0.5">
                    Ref: Rp {fmt(v.ref_price)}
                  </div>
                )}
              </div>
              <div className="text-right">
                <div className="font-semibold text-foreground">
                  {v.current_price > 0 ? `Rp ${fmt(v.current_price)}${v.unit ? `/${v.unit}` : ""}` : "Harga belum ada"}
                </div>
                {v.deviation_pct != null && (
                  <div className={`text-xs font-medium ${v.deviation_pct > 10 ? "text-red-700 dark:text-red-400" : v.deviation_pct < 0 ? "text-green-700 dark:text-green-400" : "text-orange-800 dark:text-orange-400"}`}>
                    {fmtPctChange(v.deviation_pct)} vs ref
                  </div>
                )}
                <div className={`text-xs mt-0.5 ${v.availability_status === "available" ? "text-green-700 dark:text-green-400" : "text-red-700 dark:text-red-400"}`}>
                  {v.availability_status === "available" ? "✓ Tersedia" : "✗ Tidak Tersedia"}
                </div>
              </div>
            </div>
          ))}
          <div className="mt-4 pt-3 border-t flex gap-2">
            <Button variant="outline" className="flex-1" onClick={() => setShowAltVendor(false)} data-testid="po-alt-cancel">
              Batal
            </Button>
            <Button
              variant="outline"
              className="flex-1 border-orange-300 dark:border-orange-500/30 text-orange-700 dark:text-orange-400 hover:bg-orange-50 dark:hover:bg-orange-500/10"
              data-testid="po-alt-return-pr"
              onClick={() => {
                if (form.lines[altVendorLineIdx]?.pr_refs?.length) toast.info("Item dikeluarkan dari PO ini dan tetap terbuka di PR");
                removeLine(altVendorLineIdx);
                setShowAltVendor(false);
              }}
            >
              Hapus dari PO ini
            </Button>
          </div>
        </div>
      </DialogContent>
    </Dialog>
    </>
  );
}
