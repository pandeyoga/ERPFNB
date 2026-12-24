import { useEffect, useState } from "react";
import api, { unwrap } from "@/lib/api";
import EmptyState from "@/components/shared/EmptyState";
import DataTable from "@/components/shared/DataTable";
import { fmtRelative, fmtDateTime } from "@/lib/format";
import { RefreshCw, ScrollText } from "lucide-react";
import { Input } from "@/components/ui/input";
import { Button } from "@/components/ui/button";
import { InlineHelp } from "@/components/shared/InlineHelp";
import PageHeader from "@/components/shared/PageHeader";
import ListToolbar from "@/components/shared/ListToolbar";
import { cn } from "@/lib/utils";
import { AUDIT_ACTION_CODES, auditActionClass, auditActionLabel } from "@/lib/auditLabels";
import AuditDetail from "./AuditDetail";

export default function AuditLog({ embedded = false } = {}) {
  const [items, setItems] = useState([]);
  const [loading, setLoading] = useState(true);
  const [q, setQ] = useState({ entity_type: "", action: "" });
  const [page, setPage] = useState(1);
  const [meta, setMeta] = useState({ total: 0, per_page: 50 });

  async function load() {
    setLoading(true);
    try {
      const params = { page, per_page: 50 };
      if (q.entity_type) params.entity_type = q.entity_type;
      if (q.action) params.action = q.action;
      const res = await api.get("/admin/audit-log", { params });
      setItems(unwrap(res) || []);
      setMeta(res.data?.meta || {});
    } finally { setLoading(false); }
  }
  // eslint-disable-next-line react-hooks/exhaustive-deps -- filter q diterapkan lewat tombol (applyFilter), bukan tiap ketikan
  useEffect(() => { load(); }, [page]);

  const totalPages = Math.max(1, Math.ceil((meta.total || 0) / (meta.per_page || 50)));

  // Enter di kolom filter = terapkan filter (sebelumnya hanya lewat tombol)
  const applyFilter = () => { if (page === 1) load(); else setPage(1); };
  const onFilterKey = (e) => { if (e.key === "Enter") applyFilter(); };

  return (
    <div className="space-y-3" data-testid="audit-log-page">
      <PageHeader
          icon={ScrollText}
          title="Audit Log"
          subtitle="Jejak aktivitas user: login, 2FA, perubahan data, persetujuan, posting, dsb. Ketuk baris untuk melihat isi perubahannya."
        />
      <div className="glass-card overflow-hidden" data-testid="audit-table-card">
        {/* Filter di dalam kartu tabel (DESIGN_SYSTEM §10.3) */}
        <ListToolbar testId="audit-toolbar">
          <Input placeholder="Entitas (mis. auth, daily_sales)" value={q.entity_type}
                 aria-label="Filter entitas"
                 onChange={e => setQ({...q, entity_type: e.target.value})}
                 onKeyDown={onFilterKey}
                 className="glass-input max-w-[220px]"
                 data-testid="audit-filter-entity" />
          {/* Kode aksi mentah (mis. mfa_enable); daftar saran menampilkan labelnya */}
          <Input placeholder="Aksi (mis. login, mfa_enable)" value={q.action}
                 aria-label="Filter aksi"
                 list="audit-action-codes"
                 onChange={e => setQ({...q, action: e.target.value})}
                 onKeyDown={onFilterKey}
                 className="glass-input max-w-[220px]"
                 data-testid="audit-filter-action" />
          <datalist id="audit-action-codes">
            {AUDIT_ACTION_CODES.map((c) => <option key={c} value={c}>{auditActionLabel(c)}</option>)}
          </datalist>
          <Button variant="outline" onClick={applyFilter}
                  data-testid="audit-refresh">
            <RefreshCw /> Terapkan &amp; muat ulang
          </Button>
          <InlineHelp id="audit-log-filter" size="xs" placement="right" />
        </ListToolbar>
        <DataTable
          columns={[
            { key: "timestamp", label: "Waktu", primary: true, sortable: true, render: (e) => (<div className="text-xs whitespace-nowrap"><div>{fmtDateTime(e.timestamp)}</div><div className="text-muted-foreground">{fmtRelative(e.timestamp)}</div></div>) },
            { key: "user_id", label: "User", render: (e) => e.user_name
                ? <span className="text-sm font-medium" title={e.user_id}>{e.user_name}</span>
                : <span className="text-xs font-medium tabular-nums text-muted-foreground" title={e.user_id || ""}>{e.user_id ? `${e.user_id.slice(0, 8)}…` : "Sistem"}</span> },
            { key: "entity_type", label: "Entitas", sortable: true, render: (e) => <span className="text-xs">{e.entity_type}</span> },
            { key: "action", label: "Aksi", sortable: true, sortAccessor: (e) => auditActionLabel(e.action), render: (e) => (
                <span className={cn("text-xs px-2 py-0.5 rounded-full font-medium whitespace-nowrap", auditActionClass(e.action))}
                      title={e.action} data-testid={`audit-action-${e.id || e.action}`}>
                  {auditActionLabel(e.action)}
                </span>
              ) },
            { key: "entity_id", label: "ID", render: (e) => <span className="text-xs font-medium tabular-nums text-muted-foreground" title={e.entity_id || ""}>{(e.entity_id || "—").slice(0, 8)}…</span> },
          ]}
          rows={items}
          loading={loading}
          defaultSort={{ key: "timestamp", dir: "desc" }}
          empty={<EmptyState title="Belum ada audit entry" />}
          rowTestIdPrefix="audit-row"
          renderExpanded={(e) => <AuditDetail entry={e} />}
        />
        {totalPages > 1 && (
          <div className="px-4 py-2.5 border-t border-border/50 flex items-center justify-between text-xs text-muted-foreground">
            <span>Total: {meta.total}</span>
            <div className="flex items-center gap-2">
              <Button variant="outline" size="sm" disabled={page <= 1} onClick={() => setPage(p => p - 1)} data-testid="audit-prev">Sebelumnya</Button>
              <span className="px-1 tabular-nums">{page}/{totalPages}</span>
              <Button variant="outline" size="sm" disabled={page >= totalPages} onClick={() => setPage(p => p + 1)} data-testid="audit-next">Berikutnya</Button>
            </div>
          </div>
        )}
      </div>
    </div>
  );
}
