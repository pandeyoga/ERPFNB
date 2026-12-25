/** /outlet/inventory/waste — bahan terbuang (M-194): semua staf toko mencatat, stok berkurang setelah manajer toko mengesahkan.
 * `?new=1` membuka isian (pintasan beranda), `?id=` membuka satu catatan (tautan notifikasi). Nilai rupiah hanya dikirim
 * server ke pengguna yang mengesahkan. */
import { useCallback, useEffect, useState } from "react";
import { useSearchParams } from "react-router-dom";
import { AlertTriangle, Plus, RefreshCw, Trash2, X } from "lucide-react";
import { toast } from "sonner";
import api, { unwrap, unwrapError } from "@/lib/api";
import { useAuth } from "@/lib/auth";
import { Button } from "@/components/ui/button";
import { Label } from "@/components/ui/label";
import { Textarea } from "@/components/ui/textarea";
import {
  Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle,
} from "@/components/ui/dialog";
import DataTable from "@/components/shared/DataTable";
import EmptyState from "@/components/shared/EmptyState";
import FileDropZone from "@/components/shared/FileDropZone";
import ItemAutocomplete from "@/components/shared/ItemAutocomplete";
import KeyFacts from "@/components/shared/KeyFacts";
import ListToolbar from "@/components/shared/ListToolbar";
import PageHeader from "@/components/shared/PageHeader";
import QtyInput from "@/components/shared/QtyInput";
import ReceiptThumb from "@/components/shared/ReceiptThumb";
import SegmentedFilter from "@/components/shared/SegmentedFilter";
import SimpleSelect from "@/components/shared/SimpleSelect";
import StatusPill from "@/components/shared/StatusPill";
import TablePager from "@/components/shared/TablePager";
import { ApprovalButtons, confirmApprove, viewerDecision } from "@/components/shared/approvalDecision";
import { confirmDialog, promptDialog } from "@/components/shared/confirmDialog";
import { fmtDateTime, fmtQty, fmtRp, parseQty } from "@/lib/format";
import { useOutletScopeCtx } from "../OutletScopeContext";

/** Sama dengan CAUSES di backend/services/_inventory/store_waste.py. */
const CAUSES = [
  { value: "rusak", label: "Rusak" }, { value: "tumpah", label: "Tumpah" }, { value: "kedaluwarsa", label: "Kedaluwarsa" },
  { value: "salah_masak", label: "Salah masak" }, { value: "lainnya", label: "Lainnya" },
];
const STATUS = [
  { value: "", label: "Semua" }, { value: "submitted", label: "Menunggu" }, { value: "approved", label: "Disahkan" },
  { value: "rejected", label: "Ditolak" },
];
const PER_PAGE = 20;
const PILL = { submitted: "Menunggu disahkan", approved: "Disahkan", rejected: "Ditolak" };
const emptyLine = () => ({ key: Math.random().toString(36).slice(2), item: null, text: "", qty: "", unit: "" });
const itemsText = (r) => r.lines.map((l) => `${l.item_name} ${fmtQty(l.qty)} ${l.unit || ""}`.trim()).join(", ");

function WasteForm({ open, onClose, onSaved }) {
  const { scopedOutlets, outletId } = useOutletScopeCtx();
  const [store, setStore] = useState("");
  const [lines, setLines] = useState([emptyLine()]);
  const [cause, setCause] = useState("");
  const [notes, setNotes] = useState("");
  const [photo, setPhoto] = useState(null);
  const [busy, setBusy] = useState(false);
  useEffect(() => {
    if (open) { setStore(outletId || ""); setLines([emptyLine()]); setCause(""); setNotes(""); setPhoto(null); }
  }, [open, outletId]);

  const setLine = (key, patch) => setLines((ls) => ls.map((l) => (l.key === key ? { ...l, ...patch } : l)));
  const qtyOk = (l) => { const n = parseQty(l.qty); return n !== null && !Number.isNaN(n) && n > 0; };
  const problem = !store ? "Pilih tokonya." : lines.some((l) => !l.item) ? "Pilih barang dari daftar yang muncul."
    : !lines.every(qtyOk) ? "Isi jumlah tiap barang." : !cause ? "Pilih sebabnya."
      : cause === "lainnya" && !notes.trim() ? "Tulis keterangannya." : "";

  async function save() {
    setBusy(true);
    const body = {
      outlet_id: store, cause, notes: notes.trim() || null, photo_id: photo?.id || null,
      lines: lines.map((l) => ({ item_id: l.item.id, qty: parseQty(l.qty), unit: l.unit })),
    };
    try {
      try { await api.post("/inventory/waste", body); }
      catch (e) {
        // lebih banyak dari stok tercatat: diperingatkan, tetapi tetap bisa dicatat
        if (e?.response?.data?.errors?.[0]?.code !== "WASTE_OVER_STOCK") throw e;
        if (!(await confirmDialog({ title: "Jumlahnya sudah benar?", description: unwrapError(e), confirmText: "Ya, tetap catat", cancelText: "Periksa lagi",
          destructive: false, testId: "waste-over-stock" }))) return;
        await api.post("/inventory/waste", { ...body, confirmed_item_ids: body.lines.map((l) => l.item_id) });
      }
      toast.success("Tercatat. Stok berkurang setelah manajer toko mengesahkan.");
      onSaved();
    } catch (e) { toast.error(unwrapError(e)); } finally { setBusy(false); }
  }
  return (
    <Dialog open={open} onOpenChange={(o) => !o && !busy && onClose()}>
      <DialogContent className="glass-card max-w-lg max-h-[90vh] overflow-y-auto" data-testid="waste-form">
        <DialogHeader>
          <DialogTitle>Catat bahan terbuang</DialogTitle>
          <DialogDescription>Stok berkurang setelah manajer toko mengesahkan catatan ini.</DialogDescription>
        </DialogHeader>
        <div className="space-y-4">
          {!outletId && (
            <div>
              <Label htmlFor="waste-store">Toko</Label>
              <SimpleSelect id="waste-store" value={store} onValueChange={setStore} placeholder="Pilih toko" className="w-full mt-1" testId="waste-store"
                options={scopedOutlets.map((o) => ({ value: o.id, label: o.name }))} />
            </div>
          )}
          <div className="space-y-3">
            {lines.map((l, i) => (
              <div key={l.key} className="space-y-2">
                <div className="flex items-end gap-2">
                  <div className="flex-1 min-w-0">
                    <Label htmlFor={`waste-item-${i}`}>Barang</Label>
                    <ItemAutocomplete id={`waste-item-${i}`} value={l.text} outletId={store || undefined} showLastPrice={false} showVendorHint={false}
                      placeholder="Ketik nama barang" className="mt-1" dataTestId={`waste-item-${i}`}
                      onChange={(v) => setLine(l.key, { text: v, item: null })}
                      onSelect={(it) => setLine(l.key, { item: it, text: it.name, unit: it.unit || it.units?.[0] || "" })} />
                  </div>
                  {lines.length > 1 && (
                    <Button type="button" variant="ghost" size="icon" aria-label={`Hapus barang ${i + 1}`}
                      onClick={() => setLines((ls) => ls.filter((x) => x.key !== l.key))}><X /></Button>
                  )}
                </div>
                <div className="flex items-start gap-2">
                  <QtyInput className="w-28" value={l.qty} placeholder="Jumlah" aria-label={`Jumlah barang ${i + 1}`}
                    onChange={(v) => setLine(l.key, { qty: v })} testId={`waste-qty-${i}`} />
                  {(l.item?.units?.length || 0) > 1
                    ? <SimpleSelect value={l.unit} onValueChange={(v) => setLine(l.key, { unit: v })} ariaLabel={`Satuan barang ${i + 1}`} className="w-32"
                        testId={`waste-unit-${i}`} options={l.item.units.map((u) => ({ value: u, label: u }))} />
                    : <span className="text-sm text-muted-foreground h-9 flex items-center">{l.unit}</span>}
                </div>
              </div>
            ))}
            <Button type="button" size="sm" variant="outline" onClick={() => setLines((ls) => [...ls, emptyLine()])} data-testid="waste-add-line">
              <Plus /> Tambah barang
            </Button>
          </div>
          <div>
            <p id="waste-cause-label" className="text-sm font-medium">Kenapa terbuang?</p>
            <div className="flex flex-wrap gap-2 mt-1" role="group" aria-labelledby="waste-cause-label">
              {CAUSES.map((c) => (
                <Button key={c.value} type="button" size="sm" variant="outline" aria-pressed={cause === c.value} onClick={() => setCause(c.value)}
                  data-testid={`waste-cause-${c.value}`}>{c.label}</Button>
              ))}
            </div>
          </div>
          <div>
            <Label htmlFor="waste-notes">Keterangan{cause === "lainnya" ? "" : " (opsional)"}</Label>
            <Textarea id="waste-notes" rows={2} value={notes} onChange={(e) => setNotes(e.target.value)} className="glass-input mt-1"
              placeholder="Mis. susu tumpah waktu dituang" data-testid="waste-notes" />
          </div>
          <FileDropZone compact category="general" accept="image/jpeg,image/png,image/webp" maxSizeMB={8} label="Foto (opsional)"
            description="JPG, PNG, atau WEBP, maks 8 MB" value={photo} onUploaded={setPhoto} onCleared={() => setPhoto(null)} testId="waste-photo" />
        </div>
        <DialogFooter className="items-center gap-2">
          {problem && <p className="text-xs text-muted-foreground sm:mr-auto" aria-live="polite" data-testid="waste-problem">{problem}</p>}
          <Button variant="outline" onClick={onClose} disabled={busy}>Batal</Button>
          <Button onClick={save} disabled={busy || !!problem} data-testid="waste-save">{busy ? "Menyimpan…" : "Simpan catatan"}</Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}

function WasteDetail({ row, outletName, busy, onClose, onDecide }) {
  if (!row) return null;
  const { blocked } = viewerDecision(row.viewer);
  const decided = row.status === "approved" ? row.approved_by_name : row.rejected_by_name;
  return (
    <Dialog open onOpenChange={(o) => !o && onClose()}>
      <DialogContent className="glass-card max-w-lg max-h-[90vh] overflow-y-auto" data-testid="waste-detail">
        <DialogHeader>
          <DialogTitle className="flex flex-wrap items-center gap-2">{row.doc_no} <StatusPill status={row.status} label={PILL[row.status]} /></DialogTitle>
          <DialogDescription>{outletName}</DialogDescription>
        </DialogHeader>
        <ul className="divide-y divide-border/50">
          {row.lines.map((l) => (
            <li key={l.item_id} className="py-2 flex justify-between gap-3 text-sm">
              <span className="min-w-0 break-words">{l.item_name}</span>
              <span className="tabular-nums whitespace-nowrap">{fmtQty(l.qty)} {l.unit}</span>
            </li>
          ))}
        </ul>
        <KeyFacts testId="waste-facts" items={[
          { label: "Sebab", value: row.cause_label },
          { label: "Keterangan", value: row.notes, hidden: !row.notes },
          { label: "Dicatat oleh", value: row.created_by_name },
          { label: "Waktu", value: fmtDateTime(row.created_at) },
          { label: "Nilai", value: fmtRp(row.value || 0), numeric: true, hidden: row.value === undefined },
          { label: row.status === "approved" ? "Disahkan oleh" : "Ditolak oleh", value: decided, hidden: !decided },
          { label: "Alasan ditolak", value: row.rejected_reason, hidden: !row.rejected_reason },
        ]} />
        <ReceiptThumb url={row.photo_url} title="Foto bahan terbuang" label={row.doc_no} testId="waste-photo-view" />
        {row.status === "submitted" && (
          <p className="text-xs text-muted-foreground" data-testid="waste-waiting">{blocked || "Stok belum berubah. Menunggu disahkan manajer toko."}</p>
        )}
        <DialogFooter className="gap-2">
          <Button variant="outline" onClick={onClose}>Tutup</Button>
          <ApprovalButtons viewer={row.viewer} busy={busy} onApprove={() => onDecide(row, "approve")} onReject={() => onDecide(row, "reject")} prefix="waste" />
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}

export default function WasteReports() {
  const { can } = useAuth();
  const canCreate = can("outlet.waste.create");
  const { allOutlets, scopedOutlets, outletId, currentOutlet } = useOutletScopeCtx();
  const [params, setParams] = useSearchParams();
  const openId = params.get("id");
  const [status, setStatus] = useState("");
  const [page, setPage] = useState(1);
  const [data, setData] = useState({ rows: [], total: 0, loading: true, error: null });
  const [detail, setDetail] = useState(null);
  const [busy, setBusy] = useState(false);
  const outletName = (id) => allOutlets.find((o) => o.id === id)?.name || "";
  const setQuery = useCallback((next) => setParams(next, { replace: true }), [setParams]);

  const load = useCallback(async () => {
    setData((d) => ({ ...d, loading: true, error: null }));
    try {
      const res = await api.get("/inventory/waste", { params: { page, per_page: PER_PAGE, ...(outletId ? { outlet_id: outletId } : {}), ...(status ? { status } : {}) } });
      setData({ rows: unwrap(res) || [], total: res.data?.meta?.total || 0, loading: false, error: null });
    } catch (e) { setData({ rows: [], total: 0, loading: false, error: unwrapError(e) }); }
  }, [page, outletId, status]);
  useEffect(() => { load(); }, [load]);
  useEffect(() => { setPage(1); }, [outletId, status]);

  useEffect(() => {
    if (!openId) { setDetail(null); return; }
    api.get(`/inventory/waste/${openId}`).then((r) => setDetail(unwrap(r))).catch((e) => { toast.error(unwrapError(e)); setQuery({}); });
  }, [openId, setQuery]);

  async function decide(row, action) {
    let body = {};
    if (action === "approve") {
      if (!(await confirmApprove({
        label: "bahan terbuang", title: row.doc_no, requester: row.created_by_name, outlet: outletName(row.outlet_id), summary: `${itemsText(row)} (${row.cause_label})`,
        amountLabel: "Nilai", amount: row.value, effect: "Stok berkurang dan nilainya dicatat sebagai kerugian.",
      }))) return;
    } else {
      const reason = await promptDialog({
        title: "Tolak catatan ini?", description: "Stok tidak berubah. Pencatat diberi tahu alasannya.", label: "Alasan",
        placeholder: "Mis. jumlahnya salah, catat ulang", required: true, multiline: true, destructive: true, confirmText: "Tolak", testId: "waste-reject-dialog",
      });
      if (reason == null) return;
      body = { reason: reason.trim() };
    }
    setBusy(true);
    try {
      await api.post(`/inventory/waste/${row.id}/${action}`, body);
      toast.success(action === "approve" ? "Disahkan. Stok sudah dikurangi." : "Catatan ditolak");
      setQuery({});
    } catch (e) { toast.error(unwrapError(e)); } finally { setBusy(false); }
    load();
  }

  const add = canCreate && (
    <Button onClick={() => setQuery({ new: "1" })} data-testid="waste-new"><Plus /> Catat bahan terbuang</Button>
  );
  return (
    <div className="space-y-3 lg:space-y-4" data-testid="outlet-waste-page">
      <PageHeader icon={Trash2} title="Bahan Terbuang" className="mb-0 md:mb-0"
        subtitle={`Barang rusak, tumpah, atau kedaluwarsa · ${currentOutlet ? currentOutlet.name : `Semua Outlet (${scopedOutlets.length})`}`}
        actions={<>
          <Button variant="outline" onClick={load} data-testid="waste-refresh"><RefreshCw /> Muat ulang</Button>
          {add}
        </>} />
      <div className="glass-card overflow-hidden">
        <ListToolbar testId="waste-toolbar">
          <SegmentedFilter value={status} onChange={setStatus} options={STATUS} ariaLabel="Status" testId="waste-status" />
        </ListToolbar>
        <DataTable rows={data.rows} keyField="id" loading={data.loading} onRowClick={(r) => setQuery({ id: r.id })} rowTestIdPrefix="waste-row"
          columns={[
            { key: "lines", label: "Barang", primary: true, render: (r) => <span className="font-medium">{itemsText(r)}</span> },
            { key: "cause_label", label: "Sebab" },
            ...(outletId ? [] : [{ key: "outlet_id", label: "Toko", render: (r) => outletName(r.outlet_id) }]),
            { key: "created_by_name", label: "Dicatat", render: (r) => <span>{r.created_by_name}<span className="block text-xs text-muted-foreground">{fmtDateTime(r.created_at)}</span></span> },
            { key: "status", label: "Status", render: (r) => <StatusPill status={r.status} label={PILL[r.status]} /> },
          ]}
          empty={data.error
            ? <EmptyState icon={AlertTriangle} title="Gagal memuat catatan" description={data.error}
                action={<Button size="sm" variant="outline" onClick={load}>Coba lagi</Button>} />
            : <EmptyState icon={Trash2} title="Belum ada catatan" description="Catat bahan yang rusak, tumpah, atau kedaluwarsa supaya stok tetap cocok." />} />
        <TablePager page={page} pageSize={PER_PAGE} total={data.total} shown={data.rows.length} onPage={setPage} disabled={data.loading} testId="waste-pager" />
      </div>
      <WasteForm open={canCreate && params.get("new") === "1"} onClose={() => setQuery({})} onSaved={() => { setQuery({}); load(); }} />
      <WasteDetail row={detail} outletName={outletName(detail?.outlet_id)} busy={busy} onClose={() => setQuery({})} onDecide={decide} />
    </div>
  );
}
