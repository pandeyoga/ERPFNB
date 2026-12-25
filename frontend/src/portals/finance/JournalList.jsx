/** Journal List with filters: period, source_type, search, COA, dim_outlet. (7E mobile-card polish) */
import { useEffect, useMemo, useState } from "react";
import { Link } from "react-router-dom";
import { Plus, BookOpenCheck, Search, Eye, Download, ChevronLeft, ChevronRight, ScanText, Repeat, Send, X } from "lucide-react";
import { useQueryClient } from "@tanstack/react-query";
import { useAuth } from "@/lib/auth";
import ReceiptJournalDialog from "./ReceiptJournalDialog";
import JournalLines, { journalLinesText } from "./JournalLines";
import { usePaginatedList } from "@/hooks/useListQuery";
import api, { unwrap } from "@/lib/api";
import useExcelExport from "@/hooks/useExcelExport";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import SimpleSelect from "@/components/shared/SimpleSelect";
import StatusPill from "@/components/shared/StatusPill";
import EmptyState from "@/components/shared/EmptyState";
import DataTable from "@/components/shared/DataTable";
import PageHeader from "@/components/shared/PageHeader";
import { fmtRp, fmtDate, todayJakartaISO } from "@/lib/format";
import useOutletScope from "@/hooks/useOutletScope";
import { useScope } from "@/contexts/ScopeContext";
import { InlineHelp } from "@/components/shared/InlineHelp";
import ListToolbar from "@/components/shared/ListToolbar";
import RowActions from "@/components/shared/RowActions";
import AsyncButton from "@/components/shared/AsyncButton";
import { CardTitle } from "@/components/ui/card";
import { confirmDialog, promptDialog } from "@/components/shared/confirmDialog";
import { toast } from "sonner";
import { canDecideOwn } from "./cashBankShared";

const SOURCE_TYPES = [
  { v: "",                l: "Semua sumber" },
  { v: "sales",           l: "Daily Sales" },
  { v: "petty_cash",      l: "Petty Cash" },
  { v: "urgent_purchase", l: "Urgent Purchase" },
  { v: "goods_receipt",   l: "Goods Receipt" },
  { v: "adjustment",      l: "Stock Adjustment" },
  { v: "opname",          l: "Opname Variance" },
  { v: "manual",          l: "Manual JE" },
  { v: "reversal",        l: "Reversal" },
];

// Label sumber jurnal yang rapi (mis. "ar_invoice" → "AR Invoice", bukan "Ar Invoice").
const SOURCE_LABEL = {
  ...Object.fromEntries(SOURCE_TYPES.filter(t => t.v).map(t => [t.v, t.l])),
  ar_invoice: "AR Invoice",
  ar_receipt: "AR Receipt",
  ar_write_off: "AR Write-off",
  payment_request: "Payment",
  payment_run: "Payment Run",
  payment_cancellation: "Pembatalan Payment",
  transfer: "Transfer",
};
function sourceLabel(v) {
  if (!v) return "—";
  return SOURCE_LABEL[v] || v.replace(/_/g, " ").replace(/\b\w/g, c => c.toUpperCase());
}

export default function JournalList() {
  const [period, setPeriod] = useState(() => todayJakartaISO().slice(0, 7));
  const [sourceType, setSourceType] = useState("");
  const { outletId, setOutletId, scopedOutlets, params: scopeParams, isFullAccess, allLabel } = useOutletScope();
  const { scope } = useScope();
  const { can } = useAuth();
  const qc = useQueryClient();
  const [receiptOpen, setReceiptOpen] = useState(false);
  // "Pusat" = jurnal tanpa toko & brand (AR, payroll, payment run); hanya bermakna di konteks Semua brand.
  const canPusat = isFullAccess && scope.level === "group";
  const [pusat, setPusat] = useState(false);
  const storeOptions = [
    { value: "", label: allLabel },
    ...(scopedOutlets.length > 1 ? scopedOutlets.map(o => ({ value: o.id, label: o.name })) : []),
    ...(canPusat ? [{ value: "__pusat__", label: "Pusat (tanpa toko)" }] : []),
  ];
  const [search, setSearch] = useState("");
  const [page, setPage] = useState(1);

  const filters = useMemo(() => {
    const f = {};
    if (period) f.period = period;
    if (sourceType) f.source_type = sourceType;
    Object.assign(f, pusat ? { unallocated: true } : scopeParams);
    if (search) f.search = search;
    return f;
  // eslint-disable-next-line react-hooks/exhaustive-deps -- scopeParams objek baru tiap render; outletId = pemicu
  }, [period, sourceType, outletId, pusat, search]);

  const { data, isLoading: loading } = usePaginatedList("/finance/journals", filters, page, 20);
  const items = data?.data || [];
  const meta = data?.meta || { total: 0, per_page: 20 };

  const totalPages = Math.max(1, Math.ceil((meta.total || 0) / (meta.per_page || 20)));

  // Excel export — Journal Ledger (GET /reports/finance/journal-ledger.xlsx)
  const { downloading, exportXlsx } = useExcelExport();
  function handleExportExcel() {
    const exParams = {};
    if (period) {
      const [y, m] = period.split("-").map(Number);
      const lastDay = new Date(y, m, 0).getDate();
      exParams.period_from = `${period}-01`;
      exParams.period_to = `${period}-${String(lastDay).padStart(2, "0")}`;
    }
    if (sourceType) exParams.source_type = sourceType;
    if (outletId) exParams.outlet_ids = outletId;
    exportXlsx("/reports/finance/journal-ledger.xlsx", `journal_ledger_${period || "all"}.xlsx`, exParams);
  }

  return (
    <div data-testid="journal-list-page" className="space-y-3 lg:space-y-4">
      <ReceiptJournalDialog open={receiptOpen} onOpenChange={setReceiptOpen}
        onPosted={() => qc.invalidateQueries({ queryKey: ["/finance/journals"] })} />
      <PageHeader
        icon={BookOpenCheck}
        title="Jurnal"
        subtitle="Semua journal entry — otomatis dari operasional, voucher kas/bank, maupun manual. Klik baris untuk melihat baris jurnal."
        actions={
          <>
            <Button
              variant="outline"
              onClick={handleExportExcel}
              disabled={downloading}
              data-testid="je-export-excel"
            >
              <Download className="h-4 w-4" /> {downloading ? "Mengunduh..." : "Ekspor Excel"}
            </Button>
            {can("finance.journal_entry.create") && can("ai.agent.use") && (
              <Button variant="outline" onClick={() => setReceiptOpen(true)} data-testid="je-receipt-ai">
                <ScanText className="h-4 w-4" /> Dari foto struk
              </Button>
            )}
            <Button variant="outline" asChild data-testid="je-recurring">
              <Link to="/finance/recurring-journals">
                <Repeat className="h-4 w-4" /> Jurnal Berulang
              </Link>
            </Button>
            {can("finance.journal_entry.create") && (
              <Button asChild data-testid="je-new">
                <Link to="/finance/manual-journal">
                  <Plus className="h-4 w-4" /> Buat Jurnal
                </Link>
              </Button>
            )}
          </>
        }
      />

      <JournalRequestsCard onPosted={() => qc.invalidateQueries({ queryKey: ["/finance/journals"] })} />

      <div data-testid="je-list-card" className="glass-card">
        {/* Filter menempel pada tabel yang difilternya (DESIGN_SYSTEM §10.3). */}
        <ListToolbar testId="je-filter-card">
          <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-4 gap-3 w-full">
            <div>
              <Label className="text-xs md:text-sm font-medium" htmlFor="je-period">Periode</Label>
              <Input id="je-period" type="month" value={period} onChange={e => { setPeriod(e.target.value); setPage(1); }}
                className="glass-input mt-1" data-testid="je-period" />
            </div>
            <div>
              <Label className="text-xs md:text-sm font-medium flex items-center gap-1">
                Sumber <InlineHelp id="journal-source" size="xs" placement="bottom-start" />
              </Label>
              <SimpleSelect
                value={sourceType}
                onValueChange={(v) => { setSourceType(v); setPage(1); }}
                options={SOURCE_TYPES.map(t => ({ value: t.v, label: t.l }))}
                className="glass-input w-full mt-1"
                ariaLabel="Sumber"
                testId="je-source"
              />
            </div>
            {storeOptions.length > 1 && (
            <div>
              <Label className="text-xs md:text-sm font-medium">Toko</Label>
              <SimpleSelect
                value={pusat ? "__pusat__" : outletId}
                onValueChange={(v) => { setPusat(v === "__pusat__"); setOutletId(v === "__pusat__" ? "" : v); setPage(1); }}
                options={storeOptions}
                placeholder={allLabel}
                className="glass-input w-full mt-1"
                ariaLabel="Toko"
                testId="je-outlet"
              />
            </div>
            )}
            <div>
              <Label className="text-xs md:text-sm font-medium" htmlFor="je-search">Cari</Label>
              <div className="relative mt-1">
                <Search className="h-4 w-4 absolute left-3 top-1/2 -translate-y-1/2 text-muted-foreground" aria-hidden="true" />
                <Input id="je-search" value={search} onChange={e => { setSearch(e.target.value); setPage(1); }}
                  placeholder="Doc no / deskripsi…" className="glass-input pl-9" data-testid="je-search" />
              </div>
            </div>
          </div>
        </ListToolbar>
        <DataTable
          columns={[
            {
              key: "doc_no", label: "Doc No", primary: true, sortable: true,
              render: je => <span className="font-mono text-xs whitespace-nowrap">{je.doc_no || je.je_number || je.id.slice(0, 8)}</span>,
            },
            { key: "entry_date", label: "Tanggal", sortable: true, render: je => fmtDate(je.entry_date) },
            { key: "source_type", label: "Sumber", sortable: true, render: je => <span>{sourceLabel(je.source_type)}</span> },
            {
              key: "description", label: "Deskripsi",
              render: je => <span className="line-clamp-2 max-w-[280px] block">{je.description}</span>,
            },
            {
              key: "total_dr", label: "Total Dr", numeric: true, sortable: true,
              render: je => <span className="font-semibold">{fmtRp(je.total_dr || 0)}</span>,
            },
            { key: "status", label: "Status", render: je => <StatusPill status={je.status} /> },
          ]}
          rows={items}
          loading={loading}
          defaultSort={{ key: "entry_date", dir: "desc" }}
          renderExpanded={(je) => <JournalLinesDrilldown je={je} />}
          empty={<EmptyState icon={BookOpenCheck} title="Tidak ada journal entry" description="Coba ubah filter atau buat manual journal." />}
          rowAction={(je) => (
            <Button asChild variant="ghost" size="sm">
              <Link to={`/finance/journals/${je.id}`} data-testid={`je-view-${je.id}`} aria-label={`Lihat detail journal ${je.doc_no || je.id}`} onClick={(e) => e.stopPropagation()}>
                <Eye className="h-3.5 w-3.5" /> Lihat detail
              </Link>
            </Button>
          )}
          rowTestIdPrefix="je"
        />
        {totalPages > 1 && (
          <div data-testid="je-pagination" className="px-4 py-3 border-t border-border/50 flex items-center justify-between text-xs text-muted-foreground">
            <span>Total: {meta.total} jurnal</span>
            <div className="flex items-center gap-2">
              <Button variant="outline" size="sm" disabled={page <= 1} onClick={() => setPage(p => p - 1)} aria-label="Halaman sebelumnya" data-testid="je-page-prev">
                <ChevronLeft className="h-4 w-4" />Sebelumnya
              </Button>
              <span className="px-1 tabular-nums">{page}/{totalPages}</span>
              <Button variant="outline" size="sm" disabled={page >= totalPages} onClick={() => setPage(p => p + 1)} aria-label="Halaman berikutnya" data-testid="je-page-next">
                Berikutnya<ChevronRight className="h-4 w-4" />
              </Button>
            </div>
          </div>
        )}
      </div>
    </div>
  );
}

/** Pengajuan jurnal menunggu posting (SoD P3 / L-42): pembuat ≠ pemosting; juga dari rekonsiliasi bank (SEC-2) & impor
 *  saldo awal (SEC-3). Disembunyikan bila tidak ada pengajuan. */
function JournalRequestsCard({ onPosted }) {
  const { user, can } = useAuth();
  const [rows, setRows] = useState([]);
  const [rejected, setRejected] = useState([]);
  const canPost = can("finance.journal_entry.post");
  const load = () => {
    api.get("/finance/journals/requests", { scope: false })
      .then(r => setRows(unwrap(r) || [])).catch(() => setRows([]));
    // pembuat melihat pengajuannya yang ditolak orang lain beserta alasannya — dulu hilang begitu saja dari layarnya
    api.get("/finance/journals/requests", { scope: false, params: { status: "rejected", mine: true } })
      .then(r => setRejected((unwrap(r) || []).filter(x => x.rejected_by !== x.created_by && isRecent(x.rejected_at))))
      .catch(() => setRejected([]));
  };
  useEffect(() => { load(); }, []);

  const errText = (e) => e?.response?.data?.errors?.[0]?.message || "Gagal memproses pengajuan";
  const post = async (r) => {
    const ok = await confirmDialog({
      title: "Posting jurnal ini?", destructive: false, confirmText: "Posting", testId: "je-req-post-confirm",
      description: [
        `${r.description || "Jurnal manual"} — ${fmtRp(r.total)}`,
        `Tanggal ${fmtDate(r.entry_date)} · diajukan ${r.created_by_name || "—"}`,
        "", journalLinesText(r.lines),
        ...(r.auto_reverse ? ["", "Dibalik otomatis tanggal 1 bulan berikutnya."] : []),
      ].join("\n"),
    });
    if (!ok) return;
    try {
      const out = unwrap(await api.post(`/finance/journals/requests/${r.id}/post`, {}));
      toast.success(`Jurnal ${out?.journal?.doc_no || ""} diposting`);
      if (out?.peringatan) toast.warning(out.peringatan, { duration: 10000 });
      load(); onPosted?.();
    } catch (e) { toast.error(errText(e)); }
  };
  const reject = async (r) => {
    const own = r.created_by === user?.id;
    const reason = await promptDialog({ title: own ? "Tarik pengajuan?" : "Tolak pengajuan?", description: r.description,
      label: "Alasan", required: true, multiline: true, destructive: true, confirmText: own ? "Tarik" : "Tolak",
      testId: "je-req-reject" });
    if (reason == null) return;
    try {
      await api.post(`/finance/journals/requests/${r.id}/reject`, { reason });
      toast.success(own ? "Pengajuan ditarik" : "Pengajuan ditolak");
      load();
    } catch (e) { toast.error(errText(e)); }
  };

  if (!rows.length) return <RejectedRequests rows={rejected} />;
  return (
    <>
    <RejectedRequests rows={rejected} />
    <div className="glass-card p-4 space-y-3" data-testid="je-requests-card">
      <div className="space-y-1">
        <CardTitle className="text-base">Pengajuan jurnal menunggu posting</CardTitle>
        <p className="text-sm text-muted-foreground">Klik baris untuk memeriksa akun debit/kredit sebelum memposting.</p>
      </div>
      <DataTable
        columns={[
          { key: "entry_date", label: "Tanggal", render: r => fmtDate(r.entry_date) },
          { key: "description", label: "Deskripsi", primary: true,
            render: r => <span className="line-clamp-2 max-w-[280px] block">{r.description || "—"}</span> },
          { key: "created_by_name", label: "Diajukan oleh", render: r => r.created_by_name || "—" },
          { key: "total", label: "Nominal", numeric: true, render: r => fmtRp(r.total || 0) },
          { key: "status", label: "Status", render: r => <StatusPill status={r.status} /> },
        ]}
        rows={rows}
        rowTestIdPrefix="je-req"
        renderExpanded={(r) => <JournalLines lines={r.lines} testId={`je-req-lines-${r.id}`} />}
        rowAction={(r) => (
          <RowActions
            primary={canPost && canDecideOwn(user, r) ? (
              <AsyncButton size="sm" variant="outline" onClick={() => post(r)} data-testid={`je-req-post-${r.id}`}>
                <Send className="h-3.5 w-3.5" /> Posting
              </AsyncButton>
            ) : null}
            items={[{ label: r.created_by === user?.id ? "Tarik" : "Tolak", icon: X, destructive: true,
              hidden: !(canPost || r.created_by === user?.id), onSelect: () => reject(r), testId: `je-req-reject-${r.id}` }]}
            promote={false}
          />
        )}
      />
    </div>
    </>
  );
}

const REJECTED_DAYS = 14;
const isRecent = (at) => !!at && Date.now() - new Date(at).getTime() < REJECTED_DAYS * 86400000;

/** Layar tempat pengajuan ini dibuat: jurnal dari rekonsiliasi & aset harus diulang di sana supaya baris bank/asetnya ikut. */
function RedoLink({ link }) {
  const [to, label] = link?.type === "bank_recon_row" ? ["/finance/cash-bank?tab=bank-recon", "Rekonsiliasi Bank"]
    : link?.type === "fixed_asset" ? [`/finance/assets/${link.asset_id}`, "Detail aset"]
      : ["/finance/manual-journal", "Buat Jurnal"];
  return <Link to={to} className="underline underline-offset-4">{label}</Link>;
}

/** Pengajuan jurnal milik pengguna ini yang ditolak dalam 14 hari terakhir. */
function RejectedRequests({ rows }) {
  if (!rows.length) return null;
  return (
    <div className="glass-card p-4 space-y-3" data-testid="je-rejected-card">
      <div className="space-y-1">
        <CardTitle className="text-base">Pengajuan jurnal Anda yang ditolak</CardTitle>
        <p className="text-sm text-muted-foreground">Belum masuk buku besar. Perbaiki sesuai alasannya, lalu ajukan ulang dari layar asalnya.</p>
      </div>
      <DataTable
        columns={[
          { key: "entry_date", label: "Tanggal", render: r => fmtDate(r.entry_date) },
          { key: "description", label: "Deskripsi", primary: true,
            render: r => <span className="line-clamp-2 max-w-[280px] block">{r.description || "—"}</span> },
          { key: "total", label: "Nominal", numeric: true, render: r => fmtRp(r.total || 0) },
          { key: "rejected_by_name", label: "Ditolak oleh", render: r => r.rejected_by_name || "—" },
          { key: "rejected_reason", label: "Alasan", render: r => <span className="block max-w-[360px]">{r.rejected_reason || "—"}</span> },
          { key: "redo", label: "Ajukan ulang di", render: r => <RedoLink link={r.link} /> },
        ]}
        rows={rows}
        rowTestIdPrefix="je-rejected"
        renderExpanded={(r) => <JournalLines lines={r.lines} testId={`je-rejected-lines-${r.id}`} />}
      />
    </div>
  );
}

function JournalLinesDrilldown({ je }) {
  const [lines, setLines] = useState(null);
  const [loadingD, setLoadingD] = useState(true);
  useEffect(() => {
    let active = true;
    api.get(`/finance/journals/${je.id}`)
      .then(r => { if (active) setLines(unwrap(r)?.lines || []); })
      .catch(() => { if (active) setLines([]); })
      .finally(() => { if (active) setLoadingD(false); });
    return () => { active = false; };
  }, [je.id]);

  if (loadingD) return <div className="text-xs text-muted-foreground py-2">Memuat baris jurnal…</div>;
  return <JournalLines lines={lines} testId={`je-lines-${je.id}`} />;
}
