/** Fixed Assets List — Sprint B (complete: add form + row click + register summary) */
import { useState, useEffect, useCallback } from "react";
import { useNavigate } from "react-router-dom";
import { Building2, Plus, Loader2, Wallet, BookOpen, TrendingDown } from "lucide-react";
import { Card, CardContent } from "@/components/ui/card";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { MoneyInput } from "@/components/shared/NumberInput";
import { Label } from "@/components/ui/label";
import { Badge } from "@/components/ui/badge";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import DataTable from "@/components/shared/DataTable";
import { Dialog, DialogContent, DialogDescription, DialogHeader, DialogTitle, DialogFooter } from "@/components/ui/dialog";
import { Textarea } from "@/components/ui/textarea";
import PageHeader from "@/components/shared/PageHeader";
import CompactStatCard from "@/components/shared/CompactStatCard";
import EmptyState from "@/components/shared/EmptyState";
import StatusPill, { statusLabel } from "@/components/shared/StatusPill";
import api from "@/lib/api";
import { toast } from "sonner";
import { fmtDate, formatCurrency, periodJakarta, fmtPct } from "@/lib/format";
import { useAuth } from "@/lib/auth";
import { permitted } from "@/lib/portalGate";
import ListToolbar from "@/components/shared/ListToolbar";
import useOutletScope from "@/hooks/useOutletScope";
import { AcquisitionFields, AssetStoreField, acquisitionPayload, storeToPayload, useAcquisitionAccounts } from "./assetFormFields";
import { errMsg } from "./cashBankShared";

/** Status aset — label & warna dari kamus global StatusPill. */
const ASSET_STATUSES = ["active", "fully_depreciated", "disposed", "revalued"];

const EMPTY_FORM = {
  name: "", category: "MACH", purchase_date: "", purchase_cost: "",
  salvage_value: 0, useful_life_years: 5, dep_method: "straight_line",
  location: "", invoice_no: "", notes: "", store: "",
};
const EMPTY_ACQUISITION = { method: "", account: "" };

export default function FixedAssetList() {
  const navigate = useNavigate();
  const [assets, setAssets] = useState([]);
  const [loading, setLoading] = useState(true);
  const [categories, setCategories] = useState([]);
  const [filter, setFilter] = useState({ category: "all", status: "all" });
  const [, setSummary] = useState(null); // register aset belum ditampilkan

  // Add form dialog
  const [addOpen, setAddOpen] = useState(false);
  const [form, setForm] = useState(EMPTY_FORM);
  const [acquisition, setAcquisition] = useState(EMPTY_ACQUISITION);
  const [submitting, setSubmitting] = useState(false);
  const [depPeriod, setDepPeriod] = useState(null); // null = dialog penyusutan tertutup
  const { user } = useAuth();
  const { data: accounts, failed: accountsFailed } = useAcquisitionAccounts(addOpen);
  const { allOutlets, outletId: contextStore } = useOutletScope("", { form: true });
  const storeName = (id) => (id ? allOutlets.find((o) => o.id === id)?.name || "Toko tidak dikenal" : "Pusat");
  const store = form.store || contextStore; // konteks satu toko di TopNav → langsung terisi

  async function loadCategories() {
    try {
      const res = await api.get("/assets/categories");
      if (res.data.success) setCategories(res.data.data.categories);
    } catch {}
  }

  const loadAssets = useCallback(async () => {
    setLoading(true);
    try {
      const params = {};
      if (filter.category && filter.category !== "all") params.category = filter.category;
      if (filter.status && filter.status !== "all") params.status = filter.status;
      const res = await api.get("/assets", { params });
      if (res.data.success) setAssets(res.data.data.items);
    } catch { toast.error("Gagal memuat aset"); }
    finally { setLoading(false); }
  }, [filter]);
  // Setelah deklarasi loadAssets (deps dievaluasi saat render → hindari TDZ)
  useEffect(() => { loadCategories(); loadAssets(); loadSummary(); }, [loadAssets]);

  async function loadSummary() {
    try {
      const res = await api.get("/assets/register");
      if (res.data.success) setSummary(res.data.data);
    } catch {}
  }

  async function handleCreate() {
    if (!form.name || !form.purchase_date || !form.purchase_cost) {
      toast.error("Nama, tanggal perolehan, dan harga wajib diisi");
      return;
    }
    if (!store) { toast.error("Pilih toko pemilik aset ini"); return; }
    const acq = acquisitionPayload(acquisition, accounts);
    if (acq.error) { toast.error(acq.error); return; }
    setSubmitting(true);
    try {
      const { store: _store, ...fields } = form;
      const res = await api.post("/assets", {
        ...fields,
        ...acq.payload,
        outlet_id: storeToPayload(store),
        purchase_cost: parseFloat(form.purchase_cost),
        salvage_value: parseFloat(form.salvage_value || 0),
        useful_life_years: parseInt(form.useful_life_years || 5),
      });
      toast.success(res.data?.data?.acquisition_request_id
        ? "Aset ditambahkan. Jurnal perolehannya diajukan dan masuk buku besar setelah diposting orang lain di Finance › Jurnal"
        : res.data?.data?.acquisition_je_id
        ? "Aset ditambahkan dan jurnal perolehannya sudah dibuat"
        : "Aset ditambahkan tanpa jurnal baru, karena perolehannya sudah dicatat di jurnal lain");
      setAddOpen(false);
      setForm(EMPTY_FORM);
      setAcquisition(EMPTY_ACQUISITION);
      loadAssets();
      loadSummary();
    } catch (e) {
      toast.error(errMsg(e, "Gagal menambah aset"));
    } finally { setSubmitting(false); }
  }

  async function handleDepreciateAll() {
    if (!depPeriod) { toast.error("Pilih periode"); return; }
    setSubmitting(true);
    try {
      const out = (await api.post("/assets/depreciation/post", { period: depPeriod })).data?.data || {};
      const rest = [[out.already_posted, "sudah diposting sebelumnya"], [out.waiting_acquisition, "menunggu jurnal perolehannya diposting"],
        [out.skipped, "tidak perlu disusutkan"]].filter(([n]) => n > 0).map(([n, why]) => `${n} ${why}`);
      const text = `Penyusutan ${fmtDate(`${depPeriod}-01`, "MMMM YYYY")}: ${[`${out.posted || 0} aset diposting`, ...rest].join(", ")}`;
      if (out.posted) toast.success(text); else toast.info(text);
      setDepPeriod(null);
    } catch (e) {
      toast.error(errMsg(e, "Gagal menjalankan penyusutan"));
    } finally { setSubmitting(false); loadAssets(); }
  }

  const totalCost = assets.reduce((s, a) => s + (a.purchase_cost || 0), 0);
  const totalBook = assets.reduce((s, a) => s + (a.book_value || 0), 0);
  const depPct = totalCost > 0 ? Math.round(((totalCost - totalBook) / totalCost) * 100) : 0;

  return (
    <div data-testid="fixed-asset-list">
      <PageHeader
        icon={Building2}
        title="Fixed Assets"
        subtitle="Register aset tetap, depresiasi, dan disposal"
        actions={(
          <>
            {permitted(user, "finance.asset.depreciate") && (
              <Button variant="outline" onClick={() => setDepPeriod(periodJakarta())} data-testid="depreciate-all-btn">
                <TrendingDown /> Jalankan Penyusutan
              </Button>
            )}
            {permitted(user, "finance.asset.create") && (
              <Button onClick={() => setAddOpen(true)} data-testid="add-asset-btn">
                <Plus /> Tambah Aset
              </Button>
            )}
          </>
        )}
      />

      <div className="space-y-3 lg:space-y-4">
      {/* Summary Bar */}
      {assets.length > 0 && (
        <div className="grid grid-cols-1 sm:grid-cols-3 gap-3" data-testid="asset-summary-cards">
          <CompactStatCard testId="asset-summary-cost" label="Total harga perolehan" icon={Wallet} color="aurora-1"
            value={<span data-testid="asset-total-cost">{formatCurrency(totalCost)}</span>}
            sub={`${assets.length} aset`} />
          <CompactStatCard testId="asset-summary-book" label="Total nilai buku" icon={BookOpen} color="aurora-4" tone="success"
            value={<span data-testid="asset-total-book">{formatCurrency(totalBook)}</span>}
            sub={`${fmtPct(100 - depPct, 2)} dari harga perolehan`} />
          <CompactStatCard testId="asset-summary-dep" label="Total akum. depresiasi" icon={TrendingDown} color="aurora-6" tone="danger"
            value={<span data-testid="asset-total-dep">({formatCurrency(totalCost - totalBook)})</span>}
            sub={`${fmtPct(depPct, 2)} telah disusutkan`} />
        </div>
      )}

      {/* Filters */}
      <Card data-testid="assets-table-card" className="overflow-hidden">
        {/* Filter menempel pada tabel yang difilternya (DESIGN_SYSTEM §10.3). */}
        <ListToolbar testId="asset-filters-card">
            <Select value={filter.category || "all"} onValueChange={(v) => setFilter(f => ({ ...f, category: v === "all" ? "" : v }))}>
              <SelectTrigger className="w-full sm:w-60" aria-label="Filter kategori" data-testid="category-filter">
                <SelectValue placeholder="Semua Kategori" />
              </SelectTrigger>
              <SelectContent>
                <SelectItem value="all">Semua Kategori</SelectItem>
                {categories.map((c) => (
                  <SelectItem key={c.code} value={c.code}>{c.name}</SelectItem>
                ))}
              </SelectContent>
            </Select>
            <Select value={filter.status || "all"} onValueChange={(v) => setFilter(f => ({ ...f, status: v === "all" ? "" : v }))}>
              <SelectTrigger className="w-full sm:w-52" aria-label="Filter status" data-testid="status-filter">
                <SelectValue placeholder="Semua Status" />
              </SelectTrigger>
              <SelectContent>
                <SelectItem value="all">Semua Status</SelectItem>
                {ASSET_STATUSES.map(v => (
                  <SelectItem key={v} value={v}>{statusLabel(v)}</SelectItem>
                ))}
              </SelectContent>
            </Select>
        </ListToolbar>
        <CardContent className="p-0">
          <DataTable
            columns={[
              { key: "asset_code", label: "Kode", primary: true, sortable: true,
                render: (a) => <span className="text-sm font-medium tabular-nums" data-testid={`asset-code-${a.asset_code}`}>{a.asset_code}</span> },
              { key: "name", label: "Nama", sortable: true,
                render: (a) => <span className="font-medium" data-testid={`asset-name-${a.asset_code}`}>{a.name}</span> },
              { key: "category", label: "Kategori", render: (a) => <Badge variant="outline">{a.category}</Badge> },
              { key: "outlet_id", label: "Toko",
                render: (a) => <span data-testid={`asset-store-${a.asset_code}`}>{storeName(a.outlet_id)}</span> },
              { key: "purchase_cost", label: "Harga Perolehan", numeric: true, sortable: true,
                render: (a) => <span data-testid={`asset-cost-${a.asset_code}`}>{formatCurrency(a.purchase_cost)}</span> },
              { key: "book_value", label: "Nilai Buku", numeric: true, sortable: true,
                render: (a) => <span className="font-semibold" data-testid={`asset-book-${a.asset_code}`}>{formatCurrency(a.book_value)}</span> },
              { key: "status", label: "Status",
                render: (a) => <span data-testid={`asset-status-${a.asset_code}`}><StatusPill status={a.status} /></span> },
            ]}
            rows={assets}
            keyField="id"
            loading={loading}
            onRowClick={(a) => navigate(`/finance/assets/${a.id}`)}
            rowTestIdPrefix="asset-row"
            defaultSort={{ key: "book_value", dir: "desc" }}
            empty={
              <div data-testid="assets-empty">
                <EmptyState
                  icon={Building2}
                  title={(filter.category && filter.category !== "all") || (filter.status && filter.status !== "all")
                    ? "Tidak ada aset untuk filter ini" : "Belum ada aset tetap"}
                  description="Registrasikan aset tetap untuk mulai menghitung depresiasi otomatis."
                  action={<Button variant="outline" size="sm" onClick={() => setAddOpen(true)} data-testid="add-first-asset-btn">Tambah Aset Pertama</Button>}
                />
              </div>
            }
          />
        </CardContent>
      </Card>
      </div>

      <Dialog open={depPeriod !== null} onOpenChange={(o) => { if (!o) setDepPeriod(null); }}>
        <DialogContent className="max-w-md" data-testid="depreciate-all-dialog">
          <DialogHeader>
            <DialogTitle>Jalankan Penyusutan Semua Aset</DialogTitle>
            <DialogDescription>
              Satu jurnal penyusutan dibuat untuk tiap aset yang masih punya nilai untuk disusutkan. Aset yang sudah
              diposting pada periode ini tidak dihitung dua kali.
            </DialogDescription>
          </DialogHeader>
          <div className="space-y-1.5">
            <Label htmlFor="depreciate-all-period">Periode</Label>
            <Input id="depreciate-all-period" type="month" value={depPeriod || ""} onChange={e => setDepPeriod(e.target.value)}
              data-testid="depreciate-all-period" />
          </div>
          <DialogFooter>
            <Button variant="outline" onClick={() => setDepPeriod(null)} data-testid="depreciate-all-cancel">Batal</Button>
            <Button onClick={handleDepreciateAll} disabled={submitting || !depPeriod} data-testid="depreciate-all-confirm">
              {submitting && <Loader2 className="animate-spin" />} Jalankan
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>

      {/* Add Asset Dialog */}
      <Dialog open={addOpen} onOpenChange={setAddOpen}>
        <DialogContent className="max-w-2xl" data-testid="add-asset-dialog">
          <DialogHeader>
            <DialogTitle>Tambah Aset Tetap</DialogTitle>
          </DialogHeader>
          <div className="grid grid-cols-1 sm:grid-cols-2 gap-3 py-1">
            <div className="space-y-1.5 sm:col-span-2">
              <Label htmlFor="asset-name-input">Nama Aset *</Label>
              <Input value={form.name} onChange={e => setForm(f => ({ ...f, name: e.target.value }))}
                placeholder="Contoh: Espresso Machine" id="asset-name-input" data-testid="asset-name-input" />
            </div>
            <div className="space-y-1.5">
              <Label htmlFor="asset-category-select">Kategori *</Label>
              <Select value={form.category} onValueChange={v => setForm(f => ({ ...f, category: v }))}>
                <SelectTrigger id="asset-category-select" data-testid="asset-category-select">
                  <SelectValue />
                </SelectTrigger>
                <SelectContent>
                  {categories.map(c => (
                    <SelectItem key={c.code} value={c.code}>{c.name}</SelectItem>
                  ))}
                </SelectContent>
              </Select>
            </div>
            <div className="space-y-1.5">
              <Label htmlFor="dep-method-select">Metode Depresiasi</Label>
              <Select value={form.dep_method} onValueChange={v => setForm(f => ({ ...f, dep_method: v }))}>
                <SelectTrigger id="dep-method-select" data-testid="dep-method-select">
                  <SelectValue />
                </SelectTrigger>
                <SelectContent>
                  <SelectItem value="straight_line">Garis Lurus (Straight Line)</SelectItem>
                  <SelectItem value="declining_balance">Saldo Menurun (Declining Balance)</SelectItem>
                  <SelectItem value="sum_of_years_digits">Jumlah Angka Tahun (SYD)</SelectItem>
                </SelectContent>
              </Select>
            </div>
            <div className="space-y-1.5">
              <Label htmlFor="asset-purchase-date">Tanggal Perolehan *</Label>
              <Input type="date" value={form.purchase_date} onChange={e => setForm(f => ({ ...f, purchase_date: e.target.value }))}
                id="asset-purchase-date" data-testid="asset-purchase-date" />
            </div>
            <div className="space-y-1.5">
              <Label htmlFor="asset-useful-life-input">Masa Manfaat (tahun)</Label>
              <Input type="number" value={form.useful_life_years} onChange={e => setForm(f => ({ ...f, useful_life_years: e.target.value }))}
                min={1} max={50} id="asset-useful-life-input" data-testid="asset-useful-life-input" />
            </div>
            <div className="space-y-1.5">
              <Label htmlFor="asset-cost-input">Harga Perolehan (Rp) *</Label>
              <MoneyInput value={form.purchase_cost} onValueChange={(v) => setForm(f => ({ ...f, purchase_cost: v }))}
                placeholder="0" id="asset-cost-input" data-testid="asset-cost-input" />
            </div>
            <div className="space-y-1.5">
              <Label htmlFor="asset-salvage-input">Nilai Residu (Rp)</Label>
              <MoneyInput value={form.salvage_value} onValueChange={(v) => setForm(f => ({ ...f, salvage_value: v }))}
                placeholder="0" id="asset-salvage-input" data-testid="asset-salvage-input" />
            </div>
            <AcquisitionFields value={acquisition} onChange={setAcquisition} accounts={accounts} failed={accountsFailed} />
            <AssetStoreField value={store} onChange={v => setForm(f => ({ ...f, store: v }))} />
            <div className="space-y-1.5">
              <Label htmlFor="asset-location-input">Lokasi</Label>
              <Input value={form.location} onChange={e => setForm(f => ({ ...f, location: e.target.value }))}
                placeholder="Contoh: Kitchen - Bar Area" id="asset-location-input" data-testid="asset-location-input" />
            </div>
            <div className="space-y-1.5">
              <Label htmlFor="asset-invoice-input">No. Invoice</Label>
              <Input value={form.invoice_no} onChange={e => setForm(f => ({ ...f, invoice_no: e.target.value }))}
                placeholder="INV/2024/001" id="asset-invoice-input" data-testid="asset-invoice-input" />
            </div>
            <div className="space-y-1.5 sm:col-span-2">
              <Label htmlFor="asset-notes-input">Catatan</Label>
              <Textarea value={form.notes} onChange={e => setForm(f => ({ ...f, notes: e.target.value }))}
                placeholder="Catatan tambahan..." id="asset-notes-input" data-testid="asset-notes-input" />
            </div>
          </div>
          <DialogFooter>
            <Button variant="outline" onClick={() => setAddOpen(false)} data-testid="cancel-add-asset">Batal</Button>
            <Button onClick={handleCreate} disabled={submitting} data-testid="confirm-add-asset">
              {submitting && <Loader2 className="animate-spin" />}
              Simpan Aset
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </div>
  );
}
