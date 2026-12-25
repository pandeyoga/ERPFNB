/** Goods Receipt — daftar GR yang sudah di-posting (stok + jurnal AP otomatis). /procurement/gr/:id = satu GR saja
 *  (tautan dari Payment & notifikasi selisih harga).
 *  Filter: outlet, vendor, rentang tanggal terima, cari no. GR / invoice. */
import { useEffect, useMemo, useState } from "react";
import { Link, useParams } from "react-router-dom";
import { Plus, PackageOpen, FileText, Search, CheckCircle2, Undo2 } from "lucide-react";
import { useQueryClient } from "@tanstack/react-query";
import { toast } from "sonner";
import { usePaginatedList } from "@/hooks/useListQuery";
import { useDebounce } from "@/hooks/useDebounce";
import api, { unwrap, fetchAll } from "@/lib/api";
import { useAuth } from "@/lib/auth";
import { permitted } from "@/lib/portalGate";
import { canOpenPath } from "@/lib/unifiedNav";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import PageHeader from "@/components/shared/PageHeader";
import SimpleSelect from "@/components/shared/SimpleSelect";
import OutletScopePicker from "@/components/shared/OutletScopePicker";
import { InlineHelp } from "@/components/shared/InlineHelp";
import useOutletScope from "@/hooks/useOutletScope";
import StatusPill from "@/components/shared/StatusPill";
import EmptyState from "@/components/shared/EmptyState";
import ErrorState from "@/components/shared/ErrorState";
import DataTable from "@/components/shared/DataTable";
import { fmtRp, fmtDate, fmtQty } from "@/lib/format";
import ListToolbar, { StatusTabs } from "@/components/shared/ListToolbar";
import RowActions from "@/components/shared/RowActions";
import { promptDialog } from "@/components/shared/confirmDialog";
import { GRLineCondition } from "./GRCondition";
import { canDecideOwn } from "@/portals/finance/cashBankShared";

export default function GRList() {
  const { user } = useAuth();
  const { id: grId } = useParams();
  const canCreate = permitted(user, "procurement.gr.create");
  const canSeeJournal = permitted(user, "finance.journal_entry.read");
  const canReverse = permitted(user, "procurement.gr.reverse");
  const canApproveMatch = permitted(user, "procurement.gr.match_approve");
  const queryClient = useQueryClient();
  const [acting, setActing] = useState(false);

  // P1-17: selisih three-way match (harga invoice vs PO) memblokir pembayaran sampai disetujui
  async function approveMatch(gr) {
    const m = gr.match || {};
    const unitOf = (l) => (gr.lines || []).find((x) => x.po_line_index === l.po_line_index)?.unit || "";
    const diffs = (m.lines || []).map((l) => `${l.item_name || "Barang"} (${fmtQty(l.qty)} ${unitOf(l)}): harga PO ${fmtRp(l.po_unit_cost)}, `
      + `harga invoice ${fmtRp(l.invoice_unit_cost)}, selisih ${fmtRp(l.diff)}.`);
    if (m.total_variance) diffs.push(`Total invoice ${fmtRp(m.invoice_total)}, total GR ${fmtRp(m.gr_total)}, selisih ${fmtRp(m.diff_total)}.`);
    const note = await promptDialog({
      title: `Setujui selisih harga ${gr.doc_no}?`, label: "Catatan persetujuan", required: true, multiline: true, destructive: false,
      description: [...diffs, "Hutang tetap sebesar harga PO. Selisih dengan invoice vendor diselesaikan lewat nota debit/kredit."].join("\n"),
      confirmText: "Setujui", testId: "gr-approve-match-dialog",
    });
    if (!note) return;
    await act(() => api.post(`/procurement/grs/${gr.id}/approve-match`, { note }), "Selisih disetujui — hutang bisa dibayar");
  }
  async function reverseGr(gr) {
    const reason = await promptDialog({
      title: `Batalkan ${gr.doc_no || "GR"}?`, label: "Alasan pembatalan", required: true, multiline: true,
      description: "Stok dikeluarkan lagi, hutang dibatalkan, dan jurnal GR dibalik. Hanya untuk GR yang belum dibayar.",
      confirmText: "Batalkan GR", destructive: true, testId: "gr-reverse-dialog",
    });
    if (!reason) return;
    await act(() => api.post(`/procurement/grs/${gr.id}/reverse`, { reason }), "GR dibatalkan");
  }
  async function act(fn, okMsg) {
    try {
      setActing(true);
      await fn();
      toast.success(okMsg);
      queryClient.invalidateQueries({ queryKey: ["/procurement/grs"] });
    } catch (e) {
      toast.error(e.response?.data?.errors?.[0]?.message || "Gagal memproses GR");
    } finally { setActing(false); }
  }
  const { allOutlets, outletId, setOutletId, scopedOutlets, isFullAccess } = useOutletScope();
  const [vendors, setVendors] = useState([]);
  const [vendorId, setVendorId] = useState("");
  const [dateFrom, setDateFrom] = useState("");
  const [dateTo, setDateTo] = useState("");
  const [search, setSearch] = useState("");
  const debouncedSearch = useDebounce(search.trim(), 350);
  const [match, setMatch] = useState("");
  const [page, setPage] = useState(1);

  useEffect(() => { setPage(1); }, [debouncedSearch]);

  const filters = useMemo(() => {
    if (grId) return { gr_id: grId };
    const f = {};
    if (match) f.match_status = match;
    if (outletId) f.outlet_id = outletId;
    if (vendorId) f.vendor_id = vendorId;
    if (dateFrom) f.date_from = dateFrom;
    if (dateTo) f.date_to = dateTo;
    if (debouncedSearch) f.search = debouncedSearch;
    return f;
  }, [grId, match, outletId, vendorId, dateFrom, dateTo, debouncedSearch]);
  const hasFilter = Object.keys(filters).length > 0;

  const { data, isLoading: loading, error, refetch } = usePaginatedList("/procurement/grs", filters, page, 20, grId ? { scope: false } : {});
  const items = data?.data || [];
  const meta = data?.meta || { total: 0, per_page: 20 };

  const outletMap = useMemo(
    () => Object.fromEntries((allOutlets || []).map(o => [o.id, o])),
    [allOutlets],
  );
  const vendorMap = useMemo(() => Object.fromEntries(vendors.map(v => [v.id, v])), [vendors]);

  useEffect(() => {
    fetchAll("/master/vendors")
      .then(v => setVendors(unwrap(v) || [])).catch(() => {});
  }, []);

  const totalPages = Math.max(1, Math.ceil((meta.total || 0) / (meta.per_page || 20)));
  const dash = <span className="text-muted-foreground">—</span>;

  const columns = [
    { key: "doc_no", label: "No. GR", primary: true, sortable: true, sortAccessor: (gr) => gr.doc_no || gr.id,
      render: (gr) => <span className="font-mono text-xs" data-testid={`gr-docno-${gr.id}`}>{gr.doc_no || gr.id.slice(0, 8)}</span> },
    { key: "receive_date", label: "Tanggal", sortable: true, render: (gr) => fmtDate(gr.receive_date) },
    { key: "vendor", label: "Vendor", sortable: true, sortAccessor: (gr) => vendorMap[gr.vendor_id]?.name || "",
      render: (gr) => vendorMap[gr.vendor_id]?.name || dash },
    { key: "outlet", label: "Outlet", render: (gr) => outletMap[gr.outlet_id]?.name || dash },
    { key: "invoice_no", label: "Invoice", render: (gr) => gr.invoice_no || dash },
    { key: "grand_total", label: "Grand Total", numeric: true, sortable: true,
      render: (gr) => <span className="font-semibold" data-testid={`gr-total-${gr.id}`}>{fmtRp(gr.grand_total || 0)}</span> },
    { key: "status", label: "Status", render: (gr) => (
      <span className="inline-flex flex-wrap items-center gap-1">
        <StatusPill status={gr.status} />
        {["variance", "variance_approved"].includes(gr.match_status) && <StatusPill status={gr.match_status} />}
      </span>
    ) },
    { key: "je", label: "Jurnal", render: (gr) => {
      if (!gr.journal_entry_id) return dash;
      const cls = "text-xs inline-flex items-center gap-1 text-emerald-700 dark:text-emerald-400";
      return canSeeJournal ? (
        <Link to={`/finance/journals/${gr.journal_entry_id}`} className={`${cls} hover:underline`} title="Buka jurnal AP" data-testid={`gr-je-${gr.id}`}>
          <FileText className="h-3.5 w-3.5" /> JE
        </Link>
      ) : (
        <span className={cls} title="Jurnal AP sudah terbentuk" data-testid={`gr-je-${gr.id}`}>
          <FileText className="h-3.5 w-3.5" /> JE
        </span>
      );
    } },
  ];
  // Aksi baris (DESIGN_SYSTEM §10.1): maks. 1 tombol + "⋯"
  const rowAction = (gr) => (
    <RowActions testId={`gr-actions-${gr.id}`} items={[
      { label: "Setujui selisih", icon: CheckCircle2, disabled: acting, testId: `gr-approve-match-${gr.id}`,
        // SoD (P2-5 / L-42): pencatat GR/invoice vendor tidak menyetujui selisihnya sendiri
        hidden: !(canApproveMatch && canDecideOwn(user, gr) && gr.status === "posted" && gr.match_status === "variance"),
        onSelect: () => approveMatch(gr) },
      { label: "Batalkan GR", icon: Undo2, destructive: true, disabled: acting, testId: `gr-reverse-${gr.id}`,
        hidden: !(canReverse && gr.status === "posted" && !(gr.paid_amount > 0)),
        onSelect: () => reverseGr(gr) },
    ]} />
  );

  return (
    <div className="space-y-3 lg:space-y-4" data-testid="gr-list-page">
      <PageHeader
        icon={PackageOpen}
        title="Goods Receipt"
        subtitle="Posting GR akan otomatis menambah stok & membuat jurnal AP."
        testId="gr-list-header"
        actions={
          <>
            <InlineHelp id="gr-je-link" placement="bottom-end" />
            {canCreate && (
              <Button asChild data-testid="gr-new">
                <Link to="/procurement/gr/new"><Plus /> Posting GR</Link>
              </Button>
            )}
          </>
        }
      />

      <div className="glass-card overflow-hidden" data-testid="gr-table-card">
        {/* Filter menempel pada tabel yang difilternya (DESIGN_SYSTEM §10.3). */}
        {grId ? (
          <ListToolbar testId="gr-single-bar">
            <span className="text-sm text-muted-foreground">Menampilkan satu GR.</span>
            <Button asChild variant="outline" size="sm" data-testid="gr-show-all"><Link to="/procurement/gr">Lihat semua GR</Link></Button>
          </ListToolbar>
        ) : (
        <ListToolbar testId="gr-filters-card">
          <StatusTabs value={match || "all"} onChange={(v) => { setMatch(v === "all" ? "" : v); setPage(1); }}
            options={[{ key: "all", label: "Semua" }, { key: "variance", label: "Selisih Harga" }]}
            ariaLabel="Filter selisih harga" testId="gr-filter-match" tabTestId={(k) => `gr-filter-match-${k}`} />
          <div className="relative w-full sm:w-64">
            <Search className="absolute left-3 top-1/2 -translate-y-1/2 h-4 w-4 text-muted-foreground pointer-events-none" />
            <Input
              placeholder="Cari no. GR atau invoice…"
              aria-label="Cari GR"
              value={search}
              onChange={e => setSearch(e.target.value)}
              className="glass-input pl-9"
              data-testid="gr-filter-search"
            />
          </div>
          <OutletScopePicker
            value={outletId}
            onChange={(id) => { setOutletId(id); setPage(1); }}
            outlets={scopedOutlets}
            isFullAccess={isFullAccess}
            data-testid="gr-filter-outlet"
          />
          <SimpleSelect
            value={vendorId}
            onValueChange={(v) => { setVendorId(v); setPage(1); }}
            options={[{ value: "", label: "Semua vendor" }, ...vendors.map(v => ({ value: v.id, label: v.name }))]}
            placeholder="Semua vendor"
            ariaLabel="Filter vendor"
            className="glass-input w-[180px]"
            testId="gr-filter-vendor"
          />
          <div className="flex items-center gap-1.5">
            <Input type="date" value={dateFrom} max={dateTo || undefined}
              onChange={e => { setDateFrom(e.target.value); setPage(1); }}
              aria-label="Tanggal terima dari" className="glass-input w-[136px]" data-testid="gr-filter-date-from" />
            <span className="text-xs text-muted-foreground">s/d</span>
            <Input type="date" value={dateTo} min={dateFrom || undefined}
              onChange={e => { setDateTo(e.target.value); setPage(1); }}
              aria-label="Tanggal terima sampai" className="glass-input w-[136px]" data-testid="gr-filter-date-to" />
          </div>
          {hasFilter && (
            <Button variant="ghost" size="sm" data-testid="gr-filter-reset"
              onClick={() => { setSearch(""); setOutletId(""); setVendorId(""); setDateFrom(""); setDateTo(""); setMatch(""); setPage(1); }}>
              Reset
            </Button>
          )}
        </ListToolbar>
        )}
        <DataTable
          columns={columns}
          rows={items}
          keyField="id"
          loading={loading}
          rowTestIdPrefix="gr-row"
          rowAction={rowAction}
          defaultSort={{ key: "receive_date", dir: "desc" }}
          renderExpanded={(gr) => (
            <div className="space-y-2 text-sm" data-testid={`gr-detail-${gr.id}`}>
              <div className="flex flex-wrap gap-x-6 gap-y-1 text-xs text-muted-foreground">
                {gr.po_id && canOpenPath(user, `/procurement/po/${gr.po_id}`) && <span>PO: <Link to={`/procurement/po/${gr.po_id}`} className="text-foreground hover:underline" data-testid={`gr-po-link-${gr.id}`}>{gr.po_doc_no || "Lihat PO"}</Link></span>}
                {gr.invoice_date && <span>Tgl invoice: <span className="text-foreground">{fmtDate(gr.invoice_date)}</span></span>}
                {gr.payment_terms_days != null && <span>Termin: <span className="text-foreground">{gr.payment_terms_days} hari</span></span>}
                {gr.notes && <span>Catatan: <span className="text-foreground">{gr.notes}</span></span>}
              </div>
              <table className="w-full text-xs">
                <thead className="text-muted-foreground">
                  <tr className="border-b border-border/50">
                    <th className="text-left font-medium py-1.5">Item</th>
                    <th className="text-right font-medium py-1.5">Dipesan</th>
                    <th className="text-right font-medium py-1.5">Diterima</th>
                    <th className="text-right font-medium py-1.5">Harga</th>
                    <th className="text-right font-medium py-1.5">Total</th>
                  </tr>
                </thead>
                <tbody className="tabular-nums">
                  {(gr.lines || []).map((ln, i) => (
                    <tr key={i} className="border-b border-border/30 last:border-0">
                      <td className="py-1.5">
                        {ln.item_name || "—"}
                        <GRLineCondition line={ln} />
                      </td>
                      <td className="text-right py-1.5">{ln.qty_ordered == null ? "—" : fmtQty(ln.qty_ordered)} {ln.unit}</td>
                      <td className={`text-right py-1.5 ${ln.qty_variance ? "text-amber-700 dark:text-amber-400 font-medium" : ""}`}>{fmtQty(ln.qty_received)} {ln.unit}</td>
                      <td className="text-right py-1.5">
                        {fmtRp(ln.invoice_unit_cost ?? ln.unit_cost ?? 0)}
                        {ln.invoice_unit_cost != null && ln.invoice_unit_cost !== ln.unit_cost && (
                          <div className="text-amber-800 dark:text-amber-400" data-testid={`gr-line-po-price-${gr.id}-${i}`}>Harga PO {fmtRp(ln.unit_cost)}</div>
                        )}
                      </td>
                      <td className="text-right py-1.5 font-medium">{fmtRp(ln.total_cost ?? ln.total ?? 0)}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
          empty={
            <div data-testid="gr-empty">
              {error ? (
                <ErrorState onRetry={refetch} message={error.response?.status === 403
                  ? "Anda tidak punya izin melihat daftar GR. Minta admin menambahkannya di layar Peran."
                  : "Daftar GR gagal dimuat. Periksa koneksi, lalu coba lagi."} />
              ) : hasFilter ? (
                <EmptyState icon={PackageOpen} title={match ? "Tidak ada selisih harga yang menunggu" : "Tidak ada GR yang cocok"}
                  description={grId ? "GR ini tidak ada atau milik toko di luar akses Anda." : "Ubah atau reset filter untuk melihat GR lain."} />
              ) : (
              <EmptyState icon={PackageOpen} title="Belum ada GR"
                description="Posting GR setelah barang diterima dari vendor."
                action={canCreate && <Button asChild data-testid="gr-empty-new-btn"><Link to="/procurement/gr/new"><Plus /> Posting GR</Link></Button>}
              />
              )}
            </div>
          }
        />
        {totalPages > 1 && (
          <div className="px-4 py-2.5 border-t border-border/50 flex items-center justify-between text-xs text-muted-foreground" data-testid="gr-pagination">
            <span data-testid="gr-pagination-total">Total: {meta.total}</span>
            <div className="flex items-center gap-2">
              <Button variant="outline" size="sm" disabled={page <= 1} onClick={() => setPage(p => p - 1)} aria-label="Halaman sebelumnya" data-testid="gr-prev">Sebelumnya</Button>
              <span className="tabular-nums" data-testid="gr-page-info">{page}/{totalPages}</span>
              <Button variant="outline" size="sm" disabled={page >= totalPages} onClick={() => setPage(p => p + 1)} aria-label="Halaman berikutnya" data-testid="gr-next">Berikutnya</Button>
            </div>
          </div>
        )}
      </div>
    </div>
  );
}
