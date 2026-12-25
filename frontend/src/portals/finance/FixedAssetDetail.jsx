/** Fixed Asset Detail — Sprint B */
import { useState, useEffect, useCallback } from "react";
import { useParams, useNavigate, Link } from "react-router-dom";
import {
  ArrowLeft, Building2, TrendingDown, Wallet, BookOpen, Settings2,
  AlertTriangle, RefreshCw, Trash2, Pencil,
  Loader2, FileText,
} from "lucide-react";
import { Card, CardHeader, CardTitle, CardDescription, CardContent } from "@/components/ui/card";
import { Button } from "@/components/ui/button";
import StatusPill from "@/components/shared/StatusPill";
import DataTable from "@/components/shared/DataTable";
import { Dialog, DialogContent, DialogHeader, DialogTitle, DialogFooter } from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { MoneyInput } from "@/components/shared/NumberInput";
import { Label } from "@/components/ui/label";
import { Textarea } from "@/components/ui/textarea";
import PageHeader from "@/components/shared/PageHeader";
import CompactStatCard from "@/components/shared/CompactStatCard";
import EmptyState from "@/components/shared/EmptyState";
import LoadingState from "@/components/shared/LoadingState";
import api from "@/lib/api";
import { toast } from "sonner";
import { formatCurrency, periodJakarta, fmtPct } from "@/lib/format";
import { useAuth } from "@/lib/auth";
import { permitted } from "@/lib/portalGate";
import { canOpenPath } from "@/lib/unifiedNav";
import useOutletScope from "@/hooks/useOutletScope";
import {
  AcquisitionFields, AssetStoreField, ProceedsAccountField, acquisitionPayload, proceedsAccountId, storeFromAsset,
  storeToPayload, useAcquisitionAccounts,
} from "./assetFormFields";
import { errMsg } from "./cashBankShared";

export default function FixedAssetDetail() {
  const { id } = useParams();
  const navigate = useNavigate();
  const [asset, setAsset] = useState(null);
  const [schedule, setSchedule] = useState([]);
  const [loading, setLoading] = useState(true);

  // Modals
  const [disposeOpen, setDisposeOpen] = useState(false);
  const [revalueOpen, setRevalueOpen] = useState(false);
  const [postDepOpen, setPostDepOpen] = useState(false);
  const [submitting, setSubmitting] = useState(false);

  // Forms
  const [disposeForm, setDisposeForm] = useState({ disposal_date: "", disposal_proceeds: 0, notes: "", account: "" });
  const [revalueForm, setRevalueForm] = useState({ new_fair_value: 0, revaluation_date: "", notes: "" });
  const [postDepForm, setPostDepForm] = useState({ period: periodJakarta() });
  const [editForm, setEditForm] = useState(null); // null = dialog Ubah tertutup
  const [acqForm, setAcqForm] = useState(null); // null = dialog Catat perolehan tertutup

  const { user } = useAuth();
  const { allOutlets } = useOutletScope("", { form: true });
  const { data: accounts, failed: accountsFailed } = useAcquisitionAccounts(!!acqForm || disposeOpen);

  const load = useCallback(async () => {
    setLoading(true);
    try {
      const [aRes, sRes] = await Promise.all([
        api.get(`/assets/${id}`),
        api.get(`/assets/${id}/schedule`),
      ]);
      if (aRes.data.success) setAsset(aRes.data.data);
      if (sRes.data.success) setSchedule(sRes.data.data.schedule || []);
    } catch (e) {
      toast.error("Gagal memuat data aset");
    } finally {
      setLoading(false);
    }
  }, [id]);

  useEffect(() => { load(); }, [load]);

  const backBtn = (
    <Button variant="ghost" size="sm" className="-ml-2 mb-1 text-muted-foreground" onClick={() => navigate("/finance/assets")}
      data-testid="asset-detail-back">
      <ArrowLeft /> Kembali ke Fixed Assets
    </Button>
  );

  if (loading) return (
    <div data-testid="fixed-asset-detail">
      {backBtn}
      <LoadingState rows={6} />
    </div>
  );

  if (!asset) return (
    <div data-testid="fixed-asset-detail">
      {backBtn}
      <EmptyState icon={AlertTriangle} title="Aset tidak ditemukan"
        description="Aset mungkin sudah dihapus atau tautan tidak valid."
        action={<Button variant="outline" size="sm" onClick={() => navigate("/finance/assets")}>Lihat daftar aset</Button>} />
    </div>
  );

  const depPct = asset.purchase_cost > 0
    ? Math.min(100, Math.round((asset.accumulated_dep / asset.purchase_cost) * 100))
    : 0;

  const storeName = asset.outlet_id
    ? allOutlets.find((o) => o.id === asset.outlet_id)?.name || "Toko tidak dikenal (perbaiki lewat Ubah)" : "Pusat";
  const journalPath = asset.acquisition_je_id && `/finance/journals/${asset.acquisition_je_id}`;
  const waitingPost = !asset.acquisition_je_id && !!asset.acquisition_request_id;
  const needsAcquisition = !asset.acquisition_je_id && !waitingPost && asset.acquisition_method !== "recorded";

  async function submit(request, success, fallback, close) {
    setSubmitting(true);
    try {
      const res = await request();
      toast.success(typeof success === "function" ? success(res?.data?.data || {}) : success);
      close();
      load();
    } catch (e) {
      toast.error(errMsg(e, fallback));
    } finally { setSubmitting(false); }
  }

  function handleEdit() {
    if (!editForm.name.trim()) { toast.error("Nama aset wajib diisi"); return; }
    const { store, ...fields } = editForm;
    submit(() => api.put(`/assets/${id}`, { ...fields, outlet_id: storeToPayload(store) }),
      "Informasi aset disimpan", "Gagal menyimpan informasi aset", () => setEditForm(null));
  }

  function handleAcquisition() {
    const acq = acquisitionPayload(acqForm, accounts);
    if (acq.error) { toast.error(acq.error); return; }
    const recorded = acqForm.method === "recorded";
    if (!recorded && !acqForm.entry_date) { toast.error("Isi tanggal jurnal"); return; }
    submit(() => api.post(`/assets/${id}/acquisition`, { ...acq.payload, ...(recorded ? {} : { entry_date: acqForm.entry_date }) }),
      recorded ? "Aset ditandai sudah dicatat di jurnal lain" : (out) => (out.acquisition_request_id && !out.acquisition_je_id
        ? "Jurnal perolehan diajukan. Masuk buku besar setelah diposting orang lain di Finance › Jurnal" : "Jurnal perolehan aset dibuat"),
      "Gagal mencatat perolehan aset", () => setAcqForm(null));
  }

  async function handleDispose() {
    const { account, ...body } = disposeForm;
    if (body.disposal_proceeds > 0) {
      const bankId = proceedsAccountId(accounts, account);
      if (!bankId && (accounts === null || accounts.paid?.length)) { toast.error("Pilih rekening yang menerima hasil penjualan"); return; }
      if (bankId) body.bank_account_id = bankId;
    }
    setSubmitting(true);
    try {
      await api.post(`/assets/${id}/dispose`, body);
      toast.success("Pelepasan aset berhasil diposting");
      setDisposeOpen(false);
      load();
    } catch (e) {
      toast.error(e.response?.data?.errors?.[0]?.message || "Pelepasan aset gagal");
    } finally { setSubmitting(false); }
  }

  async function handleRevalue() {
    setSubmitting(true);
    try {
      await api.post(`/assets/${id}/revalue`, revalueForm);
      toast.success("Revaluasi berhasil");
      setRevalueOpen(false);
      load();
    } catch (e) {
      toast.error(e.response?.data?.errors?.[0]?.message || "Revaluasi gagal");
    } finally { setSubmitting(false); }
  }

  async function handlePostDep() {
    setSubmitting(true);
    try {
      await api.post(`/assets/${id}/depreciation/post`, postDepForm);
      toast.success(`Depresiasi ${postDepForm.period} berhasil diposting`);
      setPostDepOpen(false);
      load();
    } catch (e) {
      toast.error(e.response?.data?.errors?.[0]?.message || "Posting gagal");
    } finally { setSubmitting(false); }
  }

  return (
    <div data-testid="fixed-asset-detail">
      {backBtn}
      <PageHeader
        icon={Building2}
        testId="asset-detail-header"
        title={<span data-testid="asset-detail-name">{asset.name}</span>}
        subtitle={<span className="font-medium tabular-nums" data-testid="asset-detail-code">{asset.asset_code}</span>}
        actions={["active", "revalued"].includes(asset.status) && !waitingPost && (
          <div className="flex flex-wrap gap-2" data-testid="asset-detail-actions">
            <Button variant="outline" onClick={() => setPostDepOpen(true)} data-testid="post-dep-btn">
              <TrendingDown /> Posting Depresiasi
            </Button>
            <Button variant="outline" onClick={() => setRevalueOpen(true)} data-testid="revalue-btn">
              <RefreshCw /> Revaluasi
            </Button>
            <Button variant="destructive" onClick={() => setDisposeOpen(true)} data-testid="dispose-btn">
              <Trash2 /> Lepas Aset
            </Button>
          </div>
        )}
      >
        <span data-testid="asset-detail-status"><StatusPill status={asset.status} /></span>
      </PageHeader>

      <div className="space-y-3 lg:space-y-4">
      {/* Summary Cards */}
      <div className="grid grid-cols-2 lg:grid-cols-4 gap-3" data-testid="asset-summary-grid">
        <CompactStatCard testId="asset-summary-cost" label="Harga perolehan" icon={Wallet} color="aurora-1"
          value={<span data-testid="asset-purchase-cost">{formatCurrency(asset.purchase_cost)}</span>}
          sub={`Tanggal: ${asset.purchase_date || "-"}`} />
        <CompactStatCard testId="asset-summary-accum-dep" label="Akumulasi depresiasi" icon={TrendingDown} color="aurora-6" tone="danger"
          value={<span data-testid="asset-accumulated-dep">({formatCurrency(asset.accumulated_dep)})</span>}
          sub={`${fmtPct(depPct, 2)} dari harga perolehan`} />
        <CompactStatCard testId="asset-summary-book" label="Nilai buku" icon={BookOpen} color="aurora-4" tone="success"
          value={<span data-testid="asset-book-value">{formatCurrency(asset.book_value)}</span>}
          sub={`Masa manfaat: ${asset.useful_life_years} tahun`} />
        <CompactStatCard testId="asset-summary-method" label="Metode depresiasi" icon={Settings2} color="aurora-2"
          value={(
            <span data-testid="asset-dep-method">
              {asset.dep_method === "straight_line"
                ? "Garis Lurus"
                : asset.dep_method === "sum_of_years_digits"
                ? "Jumlah Angka Tahun"
                : "Saldo Menurun"}
            </span>
          )}
          sub={`Depresiasi terakhir: ${asset.last_dep_period || "-"}`} />
      </div>

      {/* Info */}
      <Card data-testid="asset-info-card">
        <CardHeader className="flex-row items-center justify-between space-y-0">
          <CardTitle>Informasi Aset</CardTitle>
          {permitted(user, "finance.asset.update") && (
            <Button variant="outline" size="sm" data-testid="asset-edit-btn"
              onClick={() => setEditForm({ name: asset.name || "", store: storeFromAsset(asset), location: asset.location || "",
                invoice_no: asset.invoice_no || "", notes: asset.notes || "" })}>
              <Pencil /> Ubah
            </Button>
          )}
        </CardHeader>
        <CardContent>
          <div className="grid grid-cols-1 sm:grid-cols-2 md:grid-cols-3 gap-y-3 gap-x-6 text-sm">
            <div><span className="text-muted-foreground">Toko: </span><span className="font-medium" data-testid="asset-info-store">{storeName}</span></div>
            <div>
              <span className="text-muted-foreground">Jurnal perolehan: </span>
              <span className="font-medium" data-testid="asset-info-acquisition">
                {journalPath ? (canOpenPath(user, journalPath)
                  ? <Link to={journalPath} className="text-primary underline-offset-4 hover:underline" data-testid="asset-acquisition-journal">Lihat jurnal</Link>
                  : "Sudah dibuat") : waitingPost ? "Menunggu diposting orang lain" : needsAcquisition ? "Belum ada" : "Dicatat di jurnal lain"}
              </span>
            </div>
            <div><span className="text-muted-foreground">Kategori: </span><span className="font-medium" data-testid="asset-info-category">{asset.category}</span></div>
            <div><span className="text-muted-foreground">Nilai Residu: </span><span className="font-medium" data-testid="asset-info-salvage">{formatCurrency(asset.salvage_value)}</span></div>
            <div><span className="text-muted-foreground">Lokasi: </span><span className="font-medium" data-testid="asset-info-location">{asset.location || "-"}</span></div>
            <div><span className="text-muted-foreground">No. Invoice: </span><span className="font-medium" data-testid="asset-info-invoice">{asset.invoice_no || "-"}</span></div>
            <div><span className="text-muted-foreground">Catatan: </span><span className="font-medium" data-testid="asset-info-notes">{asset.notes || "-"}</span></div>
          </div>
          {waitingPost && (
            <p className="mt-4 border-t border-border pt-3 text-sm text-amber-800 dark:text-amber-400" data-testid="asset-waiting-post">
              <AlertTriangle className="mr-1 inline h-4 w-4" />
              Jurnal perolehan aset ini sudah diajukan, tetapi belum masuk buku besar sampai orang lain mempostingnya
              {canOpenPath(user, "/finance/journals")
                ? <> di <Link to="/finance/journals" className="font-medium underline underline-offset-4">Finance › Jurnal</Link>.</>
                : " di Finance › Jurnal."}
              {" "}Penyusutan, revaluasi, dan pelepasan baru bisa dicatat sesudah itu.
            </p>
          )}
          {needsAcquisition && (
            <div className="mt-4 flex flex-wrap items-center justify-between gap-3 border-t border-border pt-3 text-sm" data-testid="asset-no-journal">
              <p className="max-w-2xl text-amber-800 dark:text-amber-400">
                <AlertTriangle className="mr-1 inline h-4 w-4" />
                Aset ini disimpan tanpa jurnal perolehan. Bila harganya belum masuk akun Aset Tetap di buku besar, buat
                jurnalnya sekarang. Bila sudah, tandai sudah dicatat.
              </p>
              {permitted(user, "finance.asset.create") && (
                <Button variant="outline" size="sm" data-testid="asset-record-acquisition-btn"
                  onClick={() => setAcqForm({ method: "", account: "", entry_date: (asset.purchase_date || "").slice(0, 10) })}>
                  Catat Perolehan
                </Button>
              )}
            </div>
          )}
        </CardContent>
      </Card>

      {/* Depreciation Schedule */}
      <Card data-testid="dep-schedule-card">
        <CardHeader>
          <CardTitle className="flex items-center gap-2">
            <FileText className="h-4 w-4" /> Jadwal Depresiasi
          </CardTitle>
          <CardDescription>Proyeksi {schedule.length} bulan ke depan</CardDescription>
        </CardHeader>
        <CardContent className="max-h-80 overflow-y-auto p-0">
          <DataTable
            rows={schedule}
            keyField="period"
            rowTestIdPrefix="dep-row"
            rowClassName={(row) => row.period === asset.last_dep_period ? "bg-primary/5" : ""}
            empty={<p className="text-center text-sm text-muted-foreground py-6" data-testid="dep-schedule-empty">Tidak ada jadwal (aset tidak dapat disusutkan)</p>}
            columns={[
              { key: "period", label: "Periode", primary: true,
                render: (row) => <span className="text-sm font-medium tabular-nums">{row.period}</span> },
              { key: "dep_amount", label: "Depresiasi", numeric: true,
                render: (row) => <span className="text-sm">{formatCurrency(row.dep_amount)}</span> },
              { key: "accumulated_dep", label: "Akum. Dep.", numeric: true,
                render: (row) => <span className="text-sm text-red-700 dark:text-red-400">({formatCurrency(row.accumulated_dep)})</span> },
              { key: "book_value", label: "Nilai Buku", numeric: true,
                render: (row) => <span className="text-sm font-semibold">{formatCurrency(row.book_value)}</span> },
            ]}
          />
        </CardContent>
      </Card>
      </div>

      {/* Ubah informasi aset */}
      <Dialog open={!!editForm} onOpenChange={(open) => { if (!open) setEditForm(null); }}>
        <DialogContent data-testid="asset-edit-dialog">
          <DialogHeader><DialogTitle>Ubah Informasi Aset</DialogTitle></DialogHeader>
          {editForm && (
            <div className="space-y-4 py-2">
              <div className="space-y-1.5">
                <Label htmlFor="asset-edit-name">Nama Aset <span className="text-destructive">*</span></Label>
                <Input id="asset-edit-name" value={editForm.name} data-testid="asset-edit-name"
                  onChange={e => setEditForm(f => ({ ...f, name: e.target.value }))} />
              </div>
              <AssetStoreField value={editForm.store} onChange={v => setEditForm(f => ({ ...f, store: v }))} />
              {editForm.store !== storeFromAsset(asset) && (
                <p className="text-sm text-muted-foreground" data-testid="asset-edit-store-note">
                  Toko baru dipakai mulai penyusutan berikutnya. Jurnal yang sudah diposting tidak berubah.
                </p>
              )}
              <div className="space-y-1.5">
                <Label htmlFor="asset-edit-location">Lokasi</Label>
                <Input id="asset-edit-location" value={editForm.location} data-testid="asset-edit-location"
                  onChange={e => setEditForm(f => ({ ...f, location: e.target.value }))} />
              </div>
              <div className="space-y-1.5">
                <Label htmlFor="asset-edit-invoice">No. Invoice</Label>
                <Input id="asset-edit-invoice" value={editForm.invoice_no} data-testid="asset-edit-invoice"
                  onChange={e => setEditForm(f => ({ ...f, invoice_no: e.target.value }))} />
              </div>
              <div className="space-y-1.5">
                <Label htmlFor="asset-edit-notes">Catatan</Label>
                <Textarea id="asset-edit-notes" value={editForm.notes} data-testid="asset-edit-notes"
                  onChange={e => setEditForm(f => ({ ...f, notes: e.target.value }))} />
              </div>
            </div>
          )}
          <DialogFooter>
            <Button variant="outline" onClick={() => setEditForm(null)} data-testid="cancel-asset-edit">Batal</Button>
            <Button onClick={handleEdit} disabled={submitting} data-testid="confirm-asset-edit">
              {submitting && <Loader2 className="animate-spin" />}
              Simpan
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>

      {/* Catat perolehan aset yang tersimpan tanpa jurnal */}
      <Dialog open={!!acqForm} onOpenChange={(open) => { if (!open) setAcqForm(null); }}>
        <DialogContent data-testid="asset-acquisition-dialog">
          <DialogHeader>
            <DialogTitle>Catat Perolehan Aset</DialogTitle>
          </DialogHeader>
          {acqForm && (
            <div className="grid grid-cols-1 gap-3 py-1 sm:grid-cols-2">
              <p className="text-sm sm:col-span-2">
                {asset.name}: <span className="font-medium tabular-nums">{formatCurrency(asset.purchase_cost)}</span>
              </p>
              <AcquisitionFields value={acqForm} onChange={(v) => setAcqForm(f => ({ ...f, ...v }))} accounts={accounts} failed={accountsFailed} />
              {acqForm.method !== "recorded" && (
                <div className="space-y-1.5 sm:col-span-2">
                  <Label htmlFor="asset-acquisition-date">Tanggal Jurnal <span className="text-destructive">*</span></Label>
                  <Input id="asset-acquisition-date" type="date" value={acqForm.entry_date} data-testid="asset-acquisition-date"
                    onChange={e => setAcqForm(f => ({ ...f, entry_date: e.target.value }))} />
                  <p className="text-xs text-muted-foreground">Bila bulan perolehannya sudah ditutup, pakai tanggal di bulan yang masih terbuka.</p>
                </div>
              )}
            </div>
          )}
          <DialogFooter>
            <Button variant="outline" onClick={() => setAcqForm(null)} data-testid="cancel-asset-acquisition">Batal</Button>
            <Button onClick={handleAcquisition} disabled={submitting} data-testid="confirm-asset-acquisition">
              {submitting && <Loader2 className="animate-spin" />}
              {acqForm?.method === "recorded" ? "Tandai Sudah Dicatat" : "Buat Jurnal"}
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>

      {/* Post Depreciation Modal */}
      <Dialog open={postDepOpen} onOpenChange={setPostDepOpen}>
        <DialogContent data-testid="post-dep-dialog">
          <DialogHeader>
            <DialogTitle>Posting Depresiasi</DialogTitle>
          </DialogHeader>
          <div className="space-y-4 py-2">
            <div className="space-y-2">
              <Label htmlFor="dep-period-input">Periode <span className="text-destructive">*</span></Label>
              <Input id="dep-period-input" type="month" value={postDepForm.period}
                onChange={e => setPostDepForm({ period: e.target.value })} data-testid="dep-period-input" />
            </div>
            <div className="p-3 bg-muted rounded-md text-sm text-muted-foreground">
              Akan memposting jurnal depresiasi untuk {asset.name} periode {postDepForm.period}.
              Idempoten — tidak akan double-post jika sudah ada.
            </div>
          </div>
          <DialogFooter>
            <Button variant="outline" onClick={() => setPostDepOpen(false)} data-testid="cancel-post-dep">Batal</Button>
            <Button onClick={handlePostDep} disabled={submitting} data-testid="confirm-post-dep">
              {submitting && <Loader2 className="animate-spin" />}
              Posting Depresiasi
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>

      {/* Revalue Modal */}
      <Dialog open={revalueOpen} onOpenChange={setRevalueOpen}>
        <DialogContent data-testid="revalue-dialog">
          <DialogHeader>
            <DialogTitle>Revaluasi Aset</DialogTitle>
          </DialogHeader>
          <div className="space-y-4 py-2">
            <div className="space-y-2">
              <Label htmlFor="fair-value-input">Nilai Wajar Baru (Rp) <span className="text-destructive">*</span></Label>
              <MoneyInput id="fair-value-input" placeholder="0" value={revalueForm.new_fair_value}
                onValueChange={(v) => setRevalueForm(f => ({ ...f, new_fair_value: parseFloat(v) || 0 }))}
                data-testid="fair-value-input" />
            </div>
            <div className="space-y-2">
              <Label htmlFor="revalue-date-input">Tanggal Revaluasi <span className="text-destructive">*</span></Label>
              <Input id="revalue-date-input" type="date" value={revalueForm.revaluation_date}
                onChange={e => setRevalueForm(f => ({ ...f, revaluation_date: e.target.value }))}
                data-testid="revalue-date-input" />
            </div>
            <div className="space-y-2">
              <Label htmlFor="revalue-notes">Catatan</Label>
              <Textarea id="revalue-notes" value={revalueForm.notes}
                onChange={e => setRevalueForm(f => ({ ...f, notes: e.target.value }))}
                placeholder="Alasan revaluasi..." data-testid="revalue-notes" />
            </div>
          </div>
          <DialogFooter>
            <Button variant="outline" onClick={() => setRevalueOpen(false)} data-testid="cancel-revalue">Batal</Button>
            <Button onClick={handleRevalue} disabled={submitting} data-testid="confirm-revalue">
              {submitting && <Loader2 className="animate-spin" />}
              Simpan Revaluasi
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>

      {/* Dispose Modal */}
      <Dialog open={disposeOpen} onOpenChange={setDisposeOpen}>
        <DialogContent data-testid="dispose-dialog">
          <DialogHeader>
            <DialogTitle className="text-red-700 dark:text-red-400">Pelepasan Aset</DialogTitle>
          </DialogHeader>
          <div className="space-y-4 py-2">
            <div className="p-3 bg-red-500/10 border border-red-500/25 rounded-md text-sm text-red-800 dark:text-red-300" data-testid="dispose-warning">
              <AlertTriangle className="inline h-4 w-4 mr-1" />
              Aksi ini permanen. Aset akan dikeluarkan dari register dan jurnal disposal akan diposting.
            </div>
            <div className="space-y-2">
              <Label htmlFor="disposal-date-input">Tanggal Pelepasan <span className="text-destructive">*</span></Label>
              <Input id="disposal-date-input" type="date" value={disposeForm.disposal_date}
                onChange={e => setDisposeForm(f => ({ ...f, disposal_date: e.target.value }))}
                data-testid="disposal-date-input" />
            </div>
            <div className="space-y-2">
              <Label htmlFor="disposal-proceeds-input">Hasil Penjualan (Rp)</Label>
              <MoneyInput id="disposal-proceeds-input" placeholder="0 jika tidak ada" value={disposeForm.disposal_proceeds}
                onValueChange={(v) => setDisposeForm(f => ({ ...f, disposal_proceeds: parseFloat(v) || 0 }))}
                data-testid="disposal-proceeds-input" />
            </div>
            {disposeForm.disposal_proceeds > 0 && (
              <ProceedsAccountField value={disposeForm.account} accounts={accounts} failed={accountsFailed}
                onChange={v => setDisposeForm(f => ({ ...f, account: v }))} />
            )}
            <div className="space-y-2">
              <Label htmlFor="dispose-notes">Catatan</Label>
              <Textarea id="dispose-notes" value={disposeForm.notes}
                onChange={e => setDisposeForm(f => ({ ...f, notes: e.target.value }))}
                placeholder="Alasan pelepasan aset…" data-testid="dispose-notes" />
            </div>
          </div>
          <DialogFooter>
            <Button variant="outline" onClick={() => setDisposeOpen(false)} data-testid="cancel-dispose">Batal</Button>
            <Button variant="destructive" onClick={handleDispose} disabled={submitting} data-testid="confirm-dispose">
              {submitting && <Loader2 className="animate-spin" />}
              Konfirmasi Pelepasan
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </div>
  );
}
