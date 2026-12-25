/**
 * RFQ Detail Page — Sprint E
 * Shows RFQ detail, vendor quote entry, comparison matrix, and accept-to-PO flow.
 */
import { useState, useEffect, useCallback } from "react";
import { Link, useNavigate, useParams } from "react-router-dom";
import {
  ArrowLeft, Plus, Send, CheckCircle2, X, RefreshCw,
  Trophy, Clock, FileCheck, AlertCircle, AlertTriangle, FileSearch, Search,
} from "lucide-react";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { Button } from "@/components/ui/button";
import { Badge } from "@/components/ui/badge";
import { Input } from "@/components/ui/input";
import { MoneyInput, QtyInput } from "@/components/shared/NumberInput";
import { Label } from "@/components/ui/label";
import { Dialog, DialogContent, DialogHeader, DialogTitle, DialogFooter } from "@/components/ui/dialog";
import DataTable from "@/components/shared/DataTable";
import PageHeader from "@/components/shared/PageHeader";
import EmptyState from "@/components/shared/EmptyState";
import LoadingState from "@/components/shared/LoadingState";
import { Tabs, TabsList, TabsTrigger, TabsContent } from "@/components/ui/tabs";
import { Textarea } from "@/components/ui/textarea";
import { toast } from "sonner";
import api, { fetchAll, unwrap } from "@/lib/api";
import { formatCurrency, fmtQty } from "@/lib/format";
import { confirmDialog } from "@/components/shared/confirmDialog";
import StatusPill from "@/components/shared/StatusPill";
import SimpleSelect from "@/components/shared/SimpleSelect";
import ItemAutocomplete from "@/components/shared/ItemAutocomplete";
import KeyFacts from "@/components/shared/KeyFacts";
import { useAuth } from "@/lib/auth";
import useOutletScope from "@/hooks/useOutletScope";
import { fmtDate } from "@/lib/format";
import ItemUnitField, { rescale, useItemUnits } from "../ItemUnitField";

/** PPN di PO hasil RFQ mengikuti status PKP vendor (server: rfq_service._po_from_quote). */
const PPN_NOTE = {
  pkp: "Vendor ini PKP, jadi jumlah itu sudah termasuk PPN.",
  non_pkp: "Vendor ini bukan PKP, jadi PO tanpa PPN.",
  unknown: "Status PKP vendor ini belum diisi, jadi PO dibuat tanpa PPN. Bila vendor ini PKP, isi dulu statusnya di Master Data › Vendors.",
};
const BLANK_LINE = { item_id: null, item_name: "", qty: 1, uom: "pcs", est_unit_price: 0 };

// ──── RFQ Create Form (when navigating to /rfq/new)
export function RFQForm() {
  const navigate = useNavigate();
  const [vendors, setVendors] = useState([]);
  const [vendorQuery, setVendorQuery] = useState("");
  const { scopedOutlets, outletId: contextOutletId } = useOutletScope("", { form: true });
  const [outletId, setOutletId] = useState("");
  const targetOutlet = outletId || contextOutletId; // awal = toko konteks TopNav; tetap harus terisi (M-149)
  const [saving, setSaving] = useState(false);
  const [form, setForm] = useState({
    title: "",
    vendor_ids: [],
    deadline: "",
    notes: "",
  });
  const [lines, setLines] = useState([BLANK_LINE]);

  useEffect(() => {
    // Semua vendor aktif (bukan hanya halaman pertama) — dipilih lewat pencarian di bawah.
    fetchAll("/master/vendors", { active: true }).then(r => setVendors(unwrap(r) || [])).catch(() => {});
  }, []);

  const vq = vendorQuery.trim().toLowerCase();
  const shownVendors = vendors.filter(v =>
    form.vendor_ids.includes(v.id) || !vq || `${v.name} ${v.code || ""}`.toLowerCase().includes(vq));

  const itemUnits = useItemUnits(lines.map(l => l.item_id));
  const addLine = () => setLines(l => [...l, BLANK_LINE]);
  const removeLine = (i) => setLines(l => l.filter((_, idx) => idx !== i));
  const patchLine = (i, patch) => setLines(l => l.map((ln, idx) => idx === i ? { ...ln, ...patch } : ln));
  const updateLine = (i, key, val) => patchLine(i, { [key]: val });

  const handleSubmit = async () => {
    if (!form.title) return toast.error("Judul RFQ wajib diisi");
    if (!targetOutlet) return toast.error("Pilih toko tujuan — PO hasil RFQ dikirim ke toko itu");
    if (form.vendor_ids.length === 0) return toast.error("Pilih setidaknya 1 vendor");
    const filled = lines.filter(l => l.item_name);
    if (!filled.length) return toast.error("Tambahkan setidaknya 1 item");
    const noQty = filled.find(l => !(Number(l.qty) > 0));
    if (noQty) return toast.error(`Isi qty ${noQty.item_name} (lebih dari 0)`);
    setSaving(true);
    try {
      const payload = {
        ...form,
        outlet_id: targetOutlet,
        items: filled.map((l, i) => ({ ...l, line_no: i + 1 })),
      };
      const res = await api.post("/rfq", payload);
      toast.success(`RFQ ${res.data.data.rfq_no} dibuat`);
      navigate(`/procurement/rfq/${res.data.data.id}`);
    } catch (err) {
      toast.error(err.response?.data?.errors?.[0]?.message || "Gagal membuat RFQ");
    } finally {
      setSaving(false);
    }
  };

  return (
    <div className="space-y-3 lg:space-y-4 max-w-3xl mx-auto" data-testid="rfq-form-page">
      <div>
        <Button variant="ghost" size="sm" onClick={() => navigate("/procurement/rfq")} className="-ml-2 mb-1" data-testid="rfq-form-back">
          <ArrowLeft /> Kembali ke RFQ
        </Button>
        <PageHeader
          icon={FileSearch}
          title="RFQ Baru"
          subtitle="Request for Quotation — kirim permintaan penawaran harga ke beberapa vendor."
          className="mb-0 md:mb-0"
        />
      </div>

      <Card data-testid="rfq-form-info-card">
        <CardHeader><CardTitle>Informasi RFQ</CardTitle></CardHeader>
        <CardContent className="space-y-3">
          <div className="space-y-1">
            <Label htmlFor="rfq-form-title" className="text-xs md:text-sm font-medium">Judul RFQ *</Label>
            <Input id="rfq-form-title" value={form.title} onChange={e => setForm(f => ({ ...f, title: e.target.value }))} placeholder="Mis: Permintaan Harga Bahan Baku Mei 2026" data-testid="rfq-form-title" />
          </div>
          <div className="space-y-1">
            <Label htmlFor="rfq-form-outlet" className="text-xs md:text-sm font-medium">Toko tujuan *</Label>
            <SimpleSelect
              id="rfq-form-outlet"
              value={targetOutlet}
              onValueChange={setOutletId}
              options={[{ value: "", label: "Pilih toko tujuan" }, ...scopedOutlets.map(o => ({ value: o.id, label: o.name }))]}
              className="glass-input w-full"
              testId="rfq-form-outlet"
            />
            <p className="text-xs text-muted-foreground">PO hasil RFQ dikirim dan dibebankan ke toko ini. Untuk beberapa toko, buat RFQ terpisah.</p>
          </div>
          <div className="space-y-1">
            <Label htmlFor="rfq-form-deadline" className="text-xs md:text-sm font-medium">Batas waktu balasan</Label>
            <Input id="rfq-form-deadline" type="date" value={form.deadline} onChange={e => setForm(f => ({ ...f, deadline: e.target.value }))} data-testid="rfq-form-deadline" />
          </div>
          <div className="space-y-1">
            <Label htmlFor="rfq-form-notes" className="text-xs md:text-sm font-medium">Catatan</Label>
            <Textarea id="rfq-form-notes" value={form.notes} onChange={e => setForm(f => ({ ...f, notes: e.target.value }))} rows={2} placeholder="Syarat pengiriman, spesifikasi khusus..." data-testid="rfq-form-notes" />
          </div>
        </CardContent>
      </Card>

      <Card data-testid="rfq-form-vendors-card">
        <CardHeader>
          <div className="flex items-center justify-between">
            <CardTitle>Vendor *</CardTitle>
            <Badge variant="outline" data-testid="rfq-form-vendor-count">{form.vendor_ids.length} dipilih</Badge>
          </div>
        </CardHeader>
        <CardContent className="space-y-3">
          <div className="relative">
            <Search className="absolute left-3 top-1/2 -translate-y-1/2 h-4 w-4 text-muted-foreground pointer-events-none" />
            <Input
              value={vendorQuery}
              onChange={e => setVendorQuery(e.target.value)}
              placeholder={`Cari dari ${vendors.length} vendor…`}
              aria-label="Cari vendor"
              className="glass-input pl-9"
              data-testid="rfq-form-vendor-search"
            />
          </div>
          <div className="grid grid-cols-2 gap-2 max-h-72 overflow-y-auto pr-1" data-testid="rfq-form-vendor-list">
            {shownVendors.length === 0 && (
              <p className="col-span-2 text-sm text-muted-foreground py-2">Tidak ada vendor yang cocok.</p>
            )}
            {shownVendors.map(v => (
              <button
                key={v.id}
                type="button"
                aria-pressed={form.vendor_ids.includes(v.id)}
                onClick={() => setForm(f => ({ ...f, vendor_ids: f.vendor_ids.includes(v.id) ? f.vendor_ids.filter(x => x !== v.id) : [...f.vendor_ids, v.id] }))}
                className={`flex items-center gap-2 rounded-md border px-3 py-2 text-left text-sm transition-colors ${
                  form.vendor_ids.includes(v.id) ? "border-primary bg-primary/10 text-primary" : "border-border hover:bg-muted/50"
                }`}
                data-testid={`rfq-form-vendor-${v.id}`}
              >
                <div className="h-2 w-2 rounded-full" style={{ background: form.vendor_ids.includes(v.id) ? "currentColor" : "transparent", border: "1.5px solid currentColor" }} />
                {v.name}
              </button>
            ))}
          </div>
        </CardContent>
      </Card>

      <Card data-testid="rfq-form-items-card">
        <CardHeader>
          <div className="flex items-center justify-between">
            <CardTitle>Item yang diminta</CardTitle>
            <Button size="sm" variant="outline" onClick={addLine} data-testid="rfq-form-add-line"><Plus /> Tambah item</Button>
          </div>
        </CardHeader>
        <CardContent className="space-y-3">
          {lines.map((line, i) => (
            <div key={i} className="flex flex-wrap sm:flex-nowrap gap-2 items-start" data-testid={`rfq-form-line-${i}`}>
              <div className="w-full sm:w-auto sm:flex-1 space-y-1">
                <ItemAutocomplete placeholder="Cari item…" ariaLabel={`Nama item baris ${i + 1}`} value={line.item_name}
                  outletId={targetOutlet || undefined}
                  onChange={v => patchLine(i, { item_name: v, item_id: null })}
                  onSelect={it => patchLine(i, { item_name: it.name, item_id: it.id, uom: it.unit || line.uom })}
                  dataTestId={`rfq-form-line-${i}-name`} />
                {line.item_name && !line.item_id && (
                  <p className="text-xs text-amber-800 dark:text-amber-400" data-testid={`rfq-form-line-${i}-unlinked`}>
                    Belum dipilih dari daftar item: penerimaannya tidak menambah stok dan harganya tidak masuk Sourcing.
                  </p>
                )}
              </div>
              <div className="w-20">
                <QtyInput placeholder="Qty" aria-label={`Qty baris ${i + 1}`} value={line.qty} onValueChange={(v) => updateLine(i, "qty", Number(v))} data-testid={`rfq-form-line-${i}-qty`} />
              </div>
              <div className="min-w-20">
                <ItemUnitField units={itemUnits[line.item_id]} value={line.uom} ariaLabel={`Unit baris ${i + 1}`}
                  onChange={(uom, ratio) => patchLine(i, { uom, ...(ratio !== 1 ? { est_unit_price: rescale(line.est_unit_price, ratio) } : {}) })}
                  testId={`rfq-form-line-${i}-uom`} />
              </div>
              <div className="w-28">
                <MoneyInput placeholder="Est. harga" aria-label={`Estimasi harga baris ${i + 1}`} value={line.est_unit_price || ""} onValueChange={(v) => updateLine(i, "est_unit_price", Number(v))} data-testid={`rfq-form-line-${i}-price`} />
              </div>
              <Button size="icon" variant="ghost" aria-label={`Hapus baris ${i + 1}`} onClick={() => removeLine(i)} data-testid={`rfq-form-line-${i}-remove`}><X /></Button>
            </div>
          ))}
        </CardContent>
      </Card>

      <div className="flex justify-end gap-2">
        <Button variant="outline" onClick={() => navigate("/procurement/rfq")} data-testid="rfq-form-cancel">Batal</Button>
        <Button onClick={handleSubmit} disabled={saving} data-testid="rfq-form-submit">
          {saving ? <RefreshCw className="animate-spin" /> : <Plus />}
          Buat RFQ
        </Button>
      </div>
    </div>
  );
}

/** Penanda penawaran belum lengkap: barang yang tidak ditawar tidak ikut ke PO (M-148). */
function QuoteCompleteness({ quote, testId }) {
  if (quote.complete !== false || !quote.missing_items?.length) return null;
  return (
    <p className="flex items-start gap-1.5 text-xs text-amber-800 dark:text-amber-400" data-testid={testId}>
      <AlertTriangle className="mt-0.5 h-3.5 w-3.5 shrink-0" />
      <span>Belum lengkap: tidak menawar {quote.missing_items.join(", ")}</span>
    </p>
  );
}

// ──── RFQ Detail
export default function RFQDetail() {
  const { id } = useParams();
  const navigate = useNavigate();
  const { can } = useAuth();
  const { scopedOutlets, allOutlets } = useOutletScope("", { form: true });
  const [rfq, setRfq] = useState(null);
  const [matrix, setMatrix] = useState(null);
  const [loading, setLoading] = useState(true);
  const [quoteDialog, setQuoteDialog] = useState(false);
  const [quoteVendorId, setQuoteVendorId] = useState("");
  const [quoteForm, setQuoteForm] = useState({ lines: [], notes: "" });
  const [saving, setSaving] = useState(false);
  const [accepting, setAccepting] = useState("");
  const [activeTab, setActiveTab] = useState("overview");

  const load = useCallback(async () => {
    setLoading(true);
    try {
      const [rfqRes, matRes] = await Promise.all([
        api.get(`/rfq/${id}`),
        api.get(`/rfq/${id}/compare`).catch(() => ({ data: { data: null } })),
      ]);
      setRfq(rfqRes.data.data);
      setMatrix(matRes.data.data);
    } catch {
      toast.error("Gagal memuat RFQ");
    } finally {
      setLoading(false);
    }
  }, [id]);

  useEffect(() => { load(); }, [load]);

  const handleSendRFQ = async () => {
    try {
      await api.post(`/rfq/${id}/send`);
      toast.success("RFQ ditandai sudah dikirim");
      load();
    } catch {
      toast.error("Gagal mengubah status RFQ");
    }
  };

  const handleChangeOutlet = async (outletId) => {
    if (!outletId) return;
    try {
      await api.put(`/rfq/${id}`, { outlet_id: outletId });
      toast.success("Toko tujuan disimpan");
      load();
    } catch (err) {
      toast.error(err.response?.data?.errors?.[0]?.message || "Gagal mengubah toko tujuan");
    }
  };

  // Baris penawaran selalu per baris RFQ (line_id), harga kosong = vendor tidak menawar barang itu (M-147/M-148)
  const openQuoteDialog = (vendorId) => {
    setQuoteVendorId(vendorId);
    const existingQuote = rfq?.quotes?.find(q => q.vendor_id === vendorId);
    setQuoteForm({
      lines: (rfq?.items || []).map(item => {
        const existingLine = existingQuote?.lines?.find(l => l.line_id === item.line_id);
        return {
          line_id: item.line_id,
          item_name: item.item_name,
          label: `${item.item_name} — ${fmtQty(item.qty)} ${item.uom}`,
          unit_price: existingLine?.unit_price ?? "",
          moq: existingLine?.moq || 1,
          lead_time_days: existingLine?.lead_time_days || 3,
          notes: existingLine?.notes || "",
        };
      }),
      notes: existingQuote?.notes || "",
    });
    setQuoteDialog(true);
  };

  const handleSaveQuote = async () => {
    const minus = quoteForm.lines.find(l => Number(l.unit_price) < 0);
    if (minus) return toast.error(`Harga ${minus.item_name} tidak boleh kurang dari 0. Kosongkan bila vendor tidak menawar barang itu.`);
    setSaving(true);
    try {
      await api.post(`/rfq/${id}/quotes/${quoteVendorId}`, {
        notes: quoteForm.notes,
        lines: quoteForm.lines.map(({ label, unit_price, ...l }) => ({ ...l, moq: Number(l.moq) || 1, unit_price: Number(unit_price) > 0 ? Number(unit_price) : null })),
      });
      toast.success("Penawaran disimpan");
      setQuoteDialog(false);
      load();
    } catch (err) {
      toast.error(err.response?.data?.errors?.[0]?.message || "Gagal menyimpan penawaran");
    } finally {
      setSaving(false);
    }
  };

  const handleAccept = async (vendorId) => {
    const outletName = allOutlets.find(o => o.id === rfq.outlet_id)?.name || "toko tujuan RFQ";
    if (!rfq.outlet_id) { setActiveTab("overview"); toast.error("Pilih toko tujuan RFQ dulu — PO dikirim ke toko itu"); return; }
    const quote = rfq.quotes?.find(q => q.vendor_id === vendorId);
    const missing = quote?.missing_items || [];
    const poTotal = (quote?.total_est || 0) * (1 + (rfq.vendor_pkp?.[vendorId] === "pkp" ? rfq.ppn_rate || 0 : 0));
    if (!(await confirmDialog({
      title: `Terima penawaran ${quote?.vendor_name || "vendor ini"}?`,
      description: `PO draft ${formatCurrency(poTotal)} dibuat untuk ${outletName}. ${PPN_NOTE[rfq.vendor_pkp?.[vendorId]] || PPN_NOTE.unknown}`
        + (missing.length ? ` Vendor ini tidak menawar ${missing.join(", ")}, jadi barang itu tidak ikut ke PO dan harus dibeli terpisah.` : ""),
      confirmText: missing.length ? "Terima tanpa barang itu" : "Terima & buat PO",
      testId: "rfq-accept-confirm",
    }))) return;
    setAccepting(vendorId);
    try {
      const res = await api.post(`/rfq/${id}/accept/${vendorId}`, null, missing.length ? { params: { allow_incomplete: true } } : undefined);
      toast.success(`PO ${res.data.data?.po?.doc_no || ""} dibuat untuk ${outletName}`);
      load();
    } catch (err) {
      toast.error(err.response?.data?.errors?.[0]?.message || "Gagal menerima penawaran");
    } finally {
      setAccepting("");
    }
  };

  if (loading) return <div data-testid="rfq-detail-loading"><LoadingState rows={6} /></div>;
  if (!rfq) return (
    <div className="glass-card" data-testid="rfq-detail-not-found">
      <EmptyState icon={FileSearch} title="RFQ tidak ditemukan" description="RFQ mungkin sudah dihapus atau Anda tidak punya akses."
        action={<Button variant="outline" onClick={() => navigate("/procurement/rfq")}><ArrowLeft /> Kembali ke RFQ</Button>} />
    </div>
  );


  const quotedVendorIds = (rfq.quotes || []).map(q => q.vendor_id);
  const vendorMap = rfq.vendor_map || {};
  const isOpen = !["accepted", "accepting", "cancelled"].includes(rfq.status);
  const outletName = allOutlets.find(o => o.id === rfq.outlet_id)?.name || "";
  const outletOptions = [{ value: "", label: "Pilih toko tujuan" }, ...scopedOutlets.map(o => ({ value: o.id, label: o.name }))];

  return (
    <div className="space-y-3 lg:space-y-4" data-testid="rfq-detail-page">
      {/* Header */}
      <div>
        <Button variant="ghost" size="sm" onClick={() => navigate("/procurement/rfq")} className="-ml-2 mb-1" data-testid="rfq-detail-back">
          <ArrowLeft /> Kembali ke RFQ
        </Button>
        <PageHeader
          icon={FileSearch}
          title={<span data-testid="rfq-detail-no">{rfq.rfq_no}</span>}
          subtitle={
            <span className="inline-flex items-center gap-2 flex-wrap">
              <span data-testid="rfq-detail-status"><StatusPill status={rfq.status} /></span>
              <span data-testid="rfq-detail-title">{rfq.title}</span>
            </span>
          }
          className="mb-0 md:mb-0"
          actions={
            <>
              {rfq.po_id && (
                <Button asChild variant="outline" data-testid="rfq-detail-po-badge">
                  <Link to={`/procurement/po/${rfq.po_id}`}><FileCheck /> Lihat PO</Link>
                </Button>
              )}
              <Button variant="outline" size="icon" onClick={load} aria-label="Muat ulang RFQ" data-testid="rfq-detail-refresh"><RefreshCw /></Button>
              {rfq.status === "draft" && (
                <Button onClick={handleSendRFQ} data-testid="rfq-detail-send">
                  <Send /> Tandai dikirim
                </Button>
              )}
            </>
          }
        >
          <KeyFacts testId="rfq-key-facts" items={[
            { label: "Toko tujuan", testId: "rfq-detail-outlet", value: isOpen && can("procurement.rfq.create")
              ? <SimpleSelect value={rfq.outlet_id || ""} onValueChange={handleChangeOutlet} options={outletOptions}
                  ariaLabel="Toko tujuan" className="glass-input w-[220px]" testId="rfq-detail-outlet-select" />
              : outletName || "Belum dipilih" },
            { label: "Batas waktu balasan", value: rfq.deadline ? fmtDate(rfq.deadline) : "" },
          ]} />
        </PageHeader>
      </div>

      <Tabs value={activeTab} onValueChange={setActiveTab}>
        <TabsList data-testid="rfq-detail-tabs">
          <TabsTrigger value="overview" data-testid="rfq-tab-overview">Ringkasan</TabsTrigger>
          <TabsTrigger value="quotes" data-testid="rfq-tab-quotes">Penawaran ({rfq.quotes?.length || 0})</TabsTrigger>
          <TabsTrigger value="compare" data-testid="rfq-tab-compare">Perbandingan</TabsTrigger>
        </TabsList>

        {/* Overview Tab */}
        <TabsContent value="overview" className="space-y-3" data-testid="rfq-overview-content">
          <div className="grid gap-3 lg:gap-4 sm:grid-cols-2">
            <Card data-testid="rfq-overview-items">
              <CardHeader><CardTitle>Item diminta</CardTitle></CardHeader>
              <CardContent>
                <div className="space-y-2">
                  {(rfq.items || []).map((item, i) => (
                    <div key={i} className="flex items-center justify-between text-sm" data-testid={`rfq-overview-item-${i}`}>
                      <span>
                        {item.item_name}
                        {!item.item_id && <span className="block text-xs text-amber-800 dark:text-amber-400">Tidak terhubung ke daftar item: tidak menambah stok, harga tidak masuk Sourcing</span>}
                      </span>
                      <span className="text-muted-foreground">{fmtQty(item.qty)} {item.uom}</span>
                    </div>
                  ))}
                </div>
              </CardContent>
            </Card>
            <Card data-testid="rfq-overview-vendors">
              <CardHeader><CardTitle>Vendor yang dikirimi</CardTitle></CardHeader>
              <CardContent>
                <div className="space-y-2">
                  {(rfq.vendor_ids || []).map(vid => (
                    <div key={vid} className="flex items-center justify-between text-sm" data-testid={`rfq-overview-vendor-${vid}`}>
                      <span>{vendorMap[vid] || vid}</span>
                      {quotedVendorIds.includes(vid)
                        ? <Badge variant="outline" className="bg-emerald-500/10 text-emerald-800 dark:text-emerald-400 border-emerald-500/20 text-xs">Sudah menawar</Badge>
                        : <Badge variant="outline" className="text-xs">Belum menawar</Badge>}
                    </div>
                  ))}
                </div>
              </CardContent>
            </Card>
          </div>
          {rfq.notes && (
            <Card data-testid="rfq-overview-notes"><CardContent className="pt-4"><p className="text-sm"><span className="font-medium">Catatan:</span> {rfq.notes}</p></CardContent></Card>
          )}
        </TabsContent>

        {/* Quotes Tab */}
        <TabsContent value="quotes" className="space-y-3" data-testid="rfq-quotes-content">
          <div className="flex items-center justify-between">
            <p className="text-sm text-muted-foreground">{rfq.quotes?.length || 0} dari {rfq.vendor_ids?.length || 0} vendor sudah memberikan penawaran</p>
          </div>
          {/* Vendor cards - enter/view quotes */}
          <div className="grid gap-3 lg:gap-4 sm:grid-cols-2" data-testid="rfq-quote-cards">
            {(rfq.vendor_ids || []).map(vid => {
              const vname = vendorMap[vid] || vid;
              const quote = rfq.quotes?.find(q => q.vendor_id === vid);
              return (
                <Card key={vid} data-testid={`rfq-quote-card-${vid}`}>
                  <CardHeader className="pb-3">
                    <div className="flex items-center justify-between">
                      <CardTitle>{vname}</CardTitle>
                      {quote
                        ? <Badge variant="outline" className="bg-emerald-500/10 text-emerald-800 dark:text-emerald-400 border-emerald-500/20"><CheckCircle2 className="h-3 w-3 mr-1" />Sudah menawar</Badge>
                        : <Badge variant="outline"><Clock className="h-3 w-3 mr-1" />Menunggu</Badge>
                      }
                    </div>
                  </CardHeader>
                  <CardContent>
                    {quote && (
                      <div className="mb-3 space-y-1">
                        {quote.lines?.map((ln, i) => (
                          <div key={i} className="flex justify-between text-sm">
                            <span className="text-muted-foreground">{ln.item_name || ln.item_id}</span>
                            {ln.unit_price == null
                              ? <span className="text-amber-800 dark:text-amber-400">Tidak menawar</span>
                              : <span className="font-medium tabular-nums">{formatCurrency(ln.unit_price)}</span>}
                          </div>
                        ))}
                        <div className="flex justify-between text-sm font-semibold border-t pt-1 mt-1">
                          <span>Total estimasi</span>
                          <span className="tabular-nums">{formatCurrency(quote.total_est || 0)}</span>
                        </div>
                        <QuoteCompleteness quote={quote} testId={`rfq-quote-incomplete-${vid}`} />
                      </div>
                    )}
                    <div className="flex gap-2">
                      <Button
                        size="sm"
                        variant={quote ? "outline" : "default"}
                        className="flex-1"
                        onClick={() => openQuoteDialog(vid)}
                        disabled={!isOpen}
                        data-testid={`rfq-quote-edit-${vid}`}
                      >
                        {quote ? "Ubah penawaran" : "Input penawaran"}
                      </Button>
                      {quote && isOpen && (
                        <Button
                          size="sm"
                          variant="success"
                          className="flex-1"
                          onClick={() => handleAccept(vid)}
                          disabled={accepting === vid || !quote.quoted_items}
                          data-testid={`rfq-quote-accept-${vid}`}
                        >
                          {accepting === vid
                            ? <RefreshCw className="animate-spin" />
                            : <Trophy />}
                          Terima
                        </Button>
                      )}
                    </div>
                  </CardContent>
                </Card>
              );
            })}
          </div>
        </TabsContent>

        {/* Compare Tab */}
        <TabsContent value="compare" data-testid="rfq-compare-content">
          {!matrix || !matrix.vendors?.length ? (
            <div className="glass-card" data-testid="rfq-compare-empty">
              <EmptyState icon={AlertCircle} title="Belum ada penawaran untuk dibandingkan"
                description="Input penawaran vendor di tab Penawaran terlebih dahulu." />
            </div>
          ) : (
            <div className="space-y-3">
              <Card>
                <CardContent className="p-0">
                  <DataTable
                    rows={matrix.items}
                    keyField="line_id"
                    rowTestIdPrefix="rfq-compare-row"
                    columns={[
                      { key: "item_name", label: "Item", primary: true, headerClassName: "min-w-[140px]",
                        render: (item) => <span className="font-medium text-sm">{item.item_name}</span> },
                      { key: "qty", label: "Qty",
                        render: (item) => <span className="text-sm text-muted-foreground">{fmtQty(item.qty)} {item.uom}</span> },
                      ...matrix.vendors.map((v) => ({
                        key: `v_${v.vendor_id}`,
                        label: v.vendor_name,
                        align: "center",
                        render: (item) => {
                          const q = item.quotes[v.vendor_id];
                          return q?.unit_price != null ? (
                            <div className={`rounded px-2 py-0.5 text-sm inline-block ${q.is_cheapest ? "bg-emerald-500/15 text-emerald-800 dark:text-emerald-400 font-semibold" : ""}`}>
                              {formatCurrency(q.unit_price)}
                              {q.is_cheapest && <Trophy className="inline h-3 w-3 ml-1" />}
                            </div>
                          ) : (
                            <span className="text-xs text-muted-foreground">Tidak menawar</span>
                          );
                        },
                      })),
                    ]}
                    footer={
                      <tr className="font-semibold bg-muted/30" data-testid="rfq-compare-total-row">
                        <td className="px-4 py-2.5">Total Estimasi</td>
                        <td className="px-4 py-2.5" />
                        {matrix.vendors.map((v) => (
                          <td key={v.vendor_id} className="px-4 py-2.5 text-center tabular-nums">
                            {formatCurrency(v.total_est)}
                            {v.is_lowest_total && matrix.vendors.length > 1 && <Trophy className="inline h-3 w-3 ml-1" aria-label="Total termurah" />}
                            {!v.complete && <span className="block text-xs font-normal text-amber-800 dark:text-amber-400">Belum lengkap ({v.quoted_items}/{v.item_count})</span>}
                          </td>
                        ))}
                      </tr>
                    }
                  />
                </CardContent>
              </Card>

              {isOpen && (
                <Card data-testid="rfq-compare-accept-buttons">
                  <CardHeader><CardTitle>Pilih vendor</CardTitle></CardHeader>
                  <CardContent className="divide-y divide-border/50">
                    {matrix.vendors.map(v => (
                      <div key={v.vendor_id} className="flex flex-wrap items-center justify-between gap-2 py-2 first:pt-0 last:pb-0">
                        <div className="min-w-0 text-sm">
                          <span className="font-medium">{v.vendor_name}</span>
                          <span className="ml-2 tabular-nums text-muted-foreground">{formatCurrency(v.total_est)}</span>
                          <QuoteCompleteness quote={v} testId={`rfq-compare-incomplete-${v.vendor_id}`} />
                        </div>
                        <Button
                          size="sm"
                          onClick={() => handleAccept(v.vendor_id)}
                          disabled={accepting === v.vendor_id || !v.quoted_items}
                          variant="outline"
                          data-testid={`rfq-compare-accept-${v.vendor_id}`}
                        >
                          {accepting === v.vendor_id
                            ? <RefreshCw className="animate-spin" />
                            : <Trophy />}
                          Terima {v.vendor_name}
                        </Button>
                      </div>
                    ))}
                  </CardContent>
                </Card>
              )}
            </div>
          )}
        </TabsContent>
      </Tabs>

      {/* Quote Entry Dialog */}
      <Dialog open={quoteDialog} onOpenChange={setQuoteDialog}>
        <DialogContent className="max-w-xl" data-testid="quote-dialog">
          <DialogHeader><DialogTitle>Penawaran — {vendorMap[quoteVendorId] || quoteVendorId}</DialogTitle></DialogHeader>
          <div className="space-y-4 py-2">
            <p className="text-xs text-muted-foreground">Kosongkan harga bila vendor tidak menawar barang itu.</p>
            {quoteForm.lines.map((line, i) => (
              <div key={i} className="space-y-2" data-testid={`quote-line-${i}`}>
                <p className="text-sm font-medium">{line.label || `Item ${i + 1}`}</p>
                <div className="grid grid-cols-3 gap-2">
                  <div className="space-y-1">
                    <Label htmlFor={`quote-line-${i}-price`} className="text-xs">Harga satuan (Rp)</Label>
                    <MoneyInput id={`quote-line-${i}-price`} value={line.unit_price}
                      onValueChange={(v) => setQuoteForm(f => ({ ...f, lines: f.lines.map((l, idx) => idx === i ? { ...l, unit_price: v } : l) }))}
                      placeholder="Tidak menawar"
                      data-testid={`quote-line-${i}-price`}
                    />
                  </div>
                  <div className="space-y-1">
                    <Label htmlFor={`quote-line-${i}-moq`} className="text-xs">Min. order</Label>
                    <QtyInput id={`quote-line-${i}-moq`} value={line.moq}
                      onValueChange={(v) => setQuoteForm(f => ({ ...f, lines: f.lines.map((l, idx) => idx === i ? { ...l, moq: v } : l) }))}
                      data-testid={`quote-line-${i}-moq`}
                    />
                  </div>
                  <div className="space-y-1">
                    <Label htmlFor={`quote-line-${i}-lead`} className="text-xs">Lead time (hari)</Label>
                    <Input id={`quote-line-${i}-lead`} type="number" min="1" value={line.lead_time_days || 3}
                      onChange={e => setQuoteForm(f => ({ ...f, lines: f.lines.map((l, idx) => idx === i ? { ...l, lead_time_days: Number(e.target.value) } : l) }))}
                      data-testid={`quote-line-${i}-lead-time`}
                    />
                  </div>
                </div>
              </div>
            ))}
            <div className="space-y-1">
              <Label htmlFor="quote-notes" className="text-xs md:text-sm font-medium">Catatan vendor</Label>
              <Textarea id="quote-notes" rows={2} value={quoteForm.notes}
                onChange={e => setQuoteForm(f => ({ ...f, notes: e.target.value }))}
                placeholder="Kondisi pembayaran, syarat khusus..."
                data-testid="quote-notes"
              />
            </div>
          </div>
          <DialogFooter>
            <Button variant="outline" onClick={() => setQuoteDialog(false)} data-testid="quote-cancel">Batal</Button>
            <Button onClick={handleSaveQuote} disabled={saving} data-testid="quote-save">
              {saving ? <RefreshCw className="animate-spin" /> : null}
              Simpan penawaran
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </div>
  );
}
