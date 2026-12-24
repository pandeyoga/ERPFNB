/** Procurement → PR Consolidation
 * Gabungkan beberapa PR disetujui menjadi draf PO: barang yang sama dijumlahkan, SATU PO per toko tujuan (M-133),
 * hanya sisa yang belum dipesan (M-135).
 */
import { useEffect, useMemo, useState, useCallback } from "react";
import { useNavigate } from "react-router-dom";
import { ClipboardList, ShoppingCart, CheckSquare, Square, ArrowRight, Package } from "lucide-react";
import { fetchAll, unwrap } from "@/lib/api";
import { encodePrefill } from "@/lib/prefill";
import PageHeader from "@/components/shared/PageHeader";
import LoadingState from "@/components/shared/LoadingState";
import EmptyState from "@/components/shared/EmptyState";
import StatusPill from "@/components/shared/StatusPill";
import { Button } from "@/components/ui/button";
import SimpleSelect from "@/components/shared/SimpleSelect";
import DataTable from "@/components/shared/DataTable";
import { fmtRp, fmtDate, fmtQty } from "@/lib/format";
import { toast } from "sonner";
import useOutletScope from "@/hooks/useOutletScope";
import { consolidateByOutlet, openPrLines } from "./poDraft";
import { useItemUnits } from "./ItemUnitField";

export default function PRConsolidation() {
  const navigate = useNavigate();
  const { scopedOutlets: outlets, allOutlets, allLabel } = useOutletScope(); // toko dalam konteks TopNav
  const [prs, setPrs] = useState([]);
  const [loading, setLoading] = useState(true);
  const [filters, setFilters] = useState({ status: "approved", outlet_id: "" });
  const [selectedIds, setSelectedIds] = useState(new Set());

  const load = useCallback(async () => {
    setLoading(true);
    try {
      const pRes = await fetchAll("/procurement/prs", { status: filters.status, outlet_id: filters.outlet_id }, 100);
      setPrs(unwrap(pRes) || []);
    } catch (e) {
      toast.error("Gagal memuat PR");
    } finally { setLoading(false); }
  }, [filters.status, filters.outlet_id]);
  useEffect(() => { load(); }, [load]);

  function toggle(id) {
    setSelectedIds((prev) => {
      const next = new Set(prev);
      next.has(id) ? next.delete(id) : next.add(id);
      return next;
    });
  }
  // Hanya PR disetujui yang bisa jadi PO; status lain tampil untuk dilihat saja
  const selectable = useMemo(() => prs.filter((p) => p.status === "approved"), [prs]);
  const allSelected = selectable.length > 0 && selectable.every((p) => selectedIds.has(p.id));
  function toggleAll() {
    setSelectedIds(allSelected ? new Set() : new Set(selectable.map((p) => p.id)));
  }

  const units = useItemUnits(selectable.filter((p) => selectedIds.has(p.id)).flatMap((p) => (p.lines || []).map((ln) => ln.item_id)));
  const groups = useMemo(
    () => consolidateByOutlet(selectable.filter((p) => selectedIds.has(p.id)), units),
    [selectable, selectedIds, units],
  );
  const itemCount = groups.reduce((n, g) => n + g.lines.length, 0);
  const outletName = (id) => (allOutlets || outlets).find((o) => o.id === id)?.name || "Tanpa toko (pusat)";

  function generatePO(g) {
    navigate(`/procurement/po/new?prefill=${encodePrefill({
      source: "consolidation",
      outlet_id: g.outlet_id,
      lines: g.lines.map(({ item_id, item_name, qty, unit, unit_cost, pr_refs }) => ({ item_id, item_name, qty, unit, unit_cost, pr_refs })),
      pr_ids: g.prs.map((p) => p.id),
      pr_docs: Object.fromEntries(g.prs.map((p) => [p.id, p.doc_no])),
      note: `Konsolidasi dari ${g.prs.length} PR: ${g.prs.map((p) => p.doc_no).join(", ")}.`,
    })}`);
  }

  return (
    <div className="space-y-3 lg:space-y-4" data-testid="pr-consolidation-page">
      <PageHeader
        icon={ClipboardList}
        title="PR Consolidation"
        subtitle="Gabungkan beberapa Purchase Request menjadi satu PO per toko — item yang sama dijumlahkan otomatis."
        actions={groups.length <= 1 && (
          <Button onClick={() => generatePO(groups[0])} disabled={itemCount === 0} data-testid="cons-generate-po">
            {groups.length === 1 ? `Buat PO dari ${groups[0].prs.length} PR` : "Buat PO"} <ArrowRight />
          </Button>
        )}
      />

      {/* Filters */}
      <div className="flex flex-wrap gap-2 items-center" data-testid="cons-filters">
        <SimpleSelect
          value={filters.status}
          onValueChange={(v) => setFilters((f) => ({ ...f, status: v }))}
          options={[
            { value: "approved", label: "Disetujui" },
            { value: "submitted", label: "Diajukan" },
            { value: "", label: "Semua status" },
          ]}
          placeholder="Semua status"
          ariaLabel="Filter status"
          className="glass-input w-[160px]"
          testId="cons-filter-status"
        />
        {outlets.length > 1 && (
          <SimpleSelect
            value={filters.outlet_id}
            onValueChange={(v) => setFilters((f) => ({ ...f, outlet_id: v }))}
            options={[{ value: "", label: allLabel }, ...outlets.map(o => ({ value: o.id, label: o.name }))]}
            placeholder={allLabel}
            ariaLabel="Toko"
            className="glass-input w-[180px]"
            testId="cons-filter-outlet"
          />
        )}
        <span className="text-xs text-muted-foreground ml-auto" data-testid="cons-pr-count">{prs.length} PR</span>
      </div>

      {/* Grid: PR list + Consolidated preview */}
      <div className="grid grid-cols-1 lg:grid-cols-2 gap-3 lg:gap-4 lg:items-start">
        {/* PR List */}
        <div className="glass-card overflow-hidden" data-testid="cons-pr-list-card">
          <div className="px-4 py-3 border-b border-border/50 flex items-center justify-between">
            <h3 className="text-sm md:text-base font-semibold flex items-center gap-2">
              <ClipboardList className="h-4 w-4" /> Purchase Requests
            </h3>
            <Button variant="ghost" size="sm" onClick={toggleAll} disabled={selectable.length === 0} data-testid="cons-toggle-all">
              {allSelected ? <CheckSquare /> : <Square />}
              {allSelected ? "Batal pilih semua" : "Pilih semua"}
            </Button>
          </div>
          <div className="max-h-[500px] overflow-y-auto">
            {loading ? (
              <div className="p-4" data-testid="cons-loading"><LoadingState rows={4} /></div>
            ) : prs.length === 0 ? (
              <div data-testid="cons-empty"><EmptyState icon={ClipboardList} title="Tidak ada PR" description="Coba ubah filter status atau outlet." /></div>
            ) : (
              <div className="divide-y divide-border/30" data-testid="cons-pr-list">
                {prs.map((p) => {
                  const checked = selectedIds.has(p.id);
                  const canPick = p.status === "approved";
                  const open = openPrLines(p);
                  const total = open.reduce((s, l) => s + l.qty * l.unit_cost, 0);
                  return (
                    <button
                      key={p.id}
                      type="button"
                      role="checkbox"
                      aria-checked={checked}
                      disabled={!canPick}
                      onClick={() => toggle(p.id)}
                      className={`w-full flex items-start gap-3 px-4 py-3 text-left enabled:hover:bg-foreground/5 disabled:cursor-not-allowed ${checked ? "bg-primary/5" : ""}`}
                      data-testid={`cons-pr-row-${p.id}`}
                    >
                      {checked ? <CheckSquare className="h-4 w-4 text-primary mt-0.5" /> : <Square className="h-4 w-4 text-muted-foreground mt-0.5" />}
                      <div className="flex-1 min-w-0">
                        <div className="flex items-center gap-2">
                          <span className="font-mono text-xs" data-testid={`cons-pr-doc-${p.id}`}>{p.doc_no || p.id.slice(0, 8)}</span>
                          <StatusPill status={p.status} />
                          {p.order_progress === "partial" && <StatusPill status="partial" label={`Partial: sisa ${open.length} item`} />}
                        </div>
                        <div className="text-xs text-muted-foreground mt-0.5">
                          {outletName(p.outlet_id)} · {open.length} item · {fmtRp(total)}
                        </div>
                        {!canPick && <div className="text-xs text-muted-foreground">Belum bisa dibuat PO: PR harus disetujui dulu.</div>}
                        <div className="text-xs text-muted-foreground">{fmtDate(p.request_date || p.created_at)}</div>
                      </div>
                    </button>
                  );
                })}
              </div>
            )}
          </div>
        </div>

        {/* Consolidated preview */}
        <div className="glass-card overflow-hidden" data-testid="cons-preview-card">
          <div className="px-4 py-3 border-b border-border/50 flex items-center justify-between">
            <h3 className="text-sm md:text-base font-semibold flex items-center gap-2">
              <Package className="h-4 w-4" /> Hasil konsolidasi (<span data-testid="cons-unique-count">{itemCount}</span> item)
            </h3>
          </div>
          <div className="max-h-[500px] overflow-y-auto">
            {itemCount === 0 ? (
              <div data-testid="cons-preview-empty"><EmptyState icon={ShoppingCart} title="Belum ada PR yang dipilih" description="Pilih beberapa PR di kolom kiri untuk melihat konsolidasi item." /></div>
            ) : (
              <>
                {groups.length > 1 && (
                  <p className="px-4 py-3 text-sm text-amber-800 dark:text-amber-400 border-b border-border/50" data-testid="cons-multi-outlet-note">
                    PR terpilih dari {groups.length} toko. Satu PO hanya untuk satu toko tujuan, jadi buat PO satu per satu di bawah ini.
                  </p>
                )}
                {groups.map((g) => (
                  <section key={g.outlet_id || "pusat"} className="border-b border-border/50 last:border-0" data-testid={`cons-group-${g.outlet_id || "pusat"}`}>
                    <div className="px-4 py-2.5 flex flex-wrap items-center justify-between gap-2 bg-foreground/[0.03]">
                      <div className="text-sm">
                        <span className="font-semibold">{outletName(g.outlet_id)}</span>
                        <span className="ml-2 text-muted-foreground">{g.prs.length} PR · <span className="tabular-nums" data-testid={`cons-group-total-${g.outlet_id || "pusat"}`}>{fmtRp(g.total)}</span></span>
                      </div>
                      {groups.length > 1 && (
                        <Button size="sm" onClick={() => generatePO(g)} data-testid={`cons-generate-po-${g.outlet_id || "pusat"}`}>
                          Buat PO toko ini <ArrowRight />
                        </Button>
                      )}
                    </div>
                    <DataTable
                      rows={g.lines.map((c, i) => ({ ...c, _idx: i }))}
                      keyField="_idx"
                      stickyHeader={false}
                      rowTestIdPrefix={`cons-preview-row-${g.outlet_id || "pusat"}`}
                      columns={[
                        { key: "item_name", label: "Item", primary: true, sortable: true },
                        { key: "qty", label: "Qty", numeric: true, sortable: true,
                          render: (c) => <span>{fmtQty(c.qty)} {c.unit}</span> },
                        { key: "total_cost", label: "Subtotal", numeric: true, sortable: true,
                          render: (c) => <span className="font-semibold">{fmtRp(c.total_cost)}</span> },
                        { key: "sources", label: "Sumber",
                          render: (c) => (
                            <span className="text-xs text-muted-foreground">
                              {c.sources.slice(0, 3).join(", ")}
                              {c.sources.length > 3 && ` +${c.sources.length - 3}`}
                            </span>
                          ) },
                      ]}
                    />
                  </section>
                ))}
              </>
            )}
          </div>
        </div>
      </div>
    </div>
  );
}
