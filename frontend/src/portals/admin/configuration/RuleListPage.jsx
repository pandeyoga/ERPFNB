/** RuleListPage — reusable list shell used by all 4 self-service config types.
 * Loads /admin/business-rules?rule_type=... + scope filters from URL.
 * Renders a table on the left and history panel on the right (lg+).
 * Editor is a child component passed via render prop.
 */
import PageHeader from "@/components/shared/PageHeader";
import ListToolbar from "@/components/shared/ListToolbar";
import { useCallback, useEffect, useMemo, useState } from "react";
import { Plus, RefreshCw, Sparkles, Pencil, Copy, Archive, Power, AlertCircle } from "lucide-react";
import { toast } from "sonner";

import api, { unwrap, unwrapError } from "@/lib/api";
import { useAuth } from "@/lib/auth";
import { permitted } from "@/lib/portalGate";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import DataTable from "@/components/shared/DataTable";
import {
  Select, SelectContent, SelectItem, SelectTrigger, SelectValue,
} from "@/components/ui/select";
import StatusPill from "@/components/shared/StatusPill";
import EmptyState from "@/components/shared/EmptyState";
import LoadingState from "@/components/shared/LoadingState";
import RuleHistoryPanel from "@/components/shared/RuleHistoryPanel";
import { useScope } from "@/components/shared/ScopePicker";
import { effectiveText, ruleStatus } from "@/components/shared/ruleFields";
import { RULE_LABELS, sendRule } from "./configHelpers";
import EffectiveNow from "./EffectiveNow";
import { confirmDialog } from "@/components/shared/confirmDialog";
import { todayJakartaISO } from "@/lib/format";

export default function RuleListPage({
  ruleType,
  title,
  description,
  emptyTitle,
  emptyDescription,
  EditorComponent, // ({ open, onClose, rule, scope, onSaved }) => JSX
  testIdPrefix = "config",
}) {
  const { scope_type, scope_id } = useScope();
  const canSeed = permitted(useAuth().user, "admin.business_rules");     // "Buat Default" mengisi semua jenis aturan
  const [rules, setRules] = useState([]);
  const [now, setNow] = useState(null);       // nilai yang berlaku & asalnya (/effective)
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [search, setSearch] = useState("");
  const [statusFilter, setStatusFilter] = useState("all");
  const [editing, setEditing] = useState(null); // {open: bool, rule: rule|null}
  const [seeding, setSeeding] = useState(false);

  const load = useCallback(async () => {
    setLoading(true); setError("");
    try {
      const params = { rule_type: ruleType, scope_type, scope_id };
      const [r, eff] = await Promise.all([api.get("/admin/business-rules", { params }), api.get("/admin/business-rules/effective", { params })]);
      setRules(unwrap(r) || []);
      setNow(unwrap(eff));
    } catch (e) {
      setError(unwrapError(e));
    } finally {
      setLoading(false);
    }
  }, [ruleType, scope_type, scope_id]);

  useEffect(() => { load(); }, [load]);

  const filtered = useMemo(() => {
    let arr = rules;
    if (statusFilter !== "all") {
      arr = arr.filter((r) => ruleStatus(r) === statusFilter);
    }
    if (search.trim()) {
      const s = search.toLowerCase();
      arr = arr.filter((r) => (r.name || "").toLowerCase().includes(s) || JSON.stringify(r.rule_data || {}).toLowerCase().includes(s));
    }
    return arr;
  }, [rules, statusFilter, search]);

  /** Aturan baru mulai kosong (semua mengikuti aturan di atasnya). Bila lingkup ini sudah punya aturan aktif, aturan baru
   *  menggantikannya: isinya disalin supaya batas yang tidak disentuh tidak ikut hilang. */
  function openCreate() {
    const own = now?.own_rule;
    setEditing({
      open: true,
      rule: {
        rule_type: ruleType,
        scope_type, scope_id,
        rule_data: own?.rule_data || {},
        active: true,
        effective_from: own ? todayJakartaISO() : null,
        effective_to: null,
        name: own?.name || "",
        replaces: own?.name,
      },
    });
  }

  function openEdit(rule) {
    setEditing({ open: true, rule });
  }

  async function duplicate(rule) {
    try {
      const res = await api.post(`/admin/business-rules/${rule.id}/duplicate`, {});
      toast.success("Salinan dibuat, belum aktif");
      const dup = unwrap(res);
      load();
      if (dup) setEditing({ open: true, rule: dup });
    } catch (e) { toast.error(unwrapError(e)); }
  }

  async function archive(rule) {
    if (!(await confirmDialog(`Arsipkan aturan "${rule.name || rule.rule_type}"? Sesudah ini berlaku aturan di atasnya, bukan aturan sebelumnya.`))) return;
    try {
      await api.post(`/admin/business-rules/${rule.id}/archive`);
      toast.success("Diarsipkan");
      load();
    } catch (e) { toast.error(unwrapError(e)); }
  }

  async function activate(rule) {
    try {
      const res = await sendRule((params) => api.post(`/admin/business-rules/${rule.id}/activate`, null, { params }));
      if (!res) return;
      toast.success("Aturan diaktifkan");
      load();
    } catch (e) { toast.error(unwrapError(e)); }
  }

  async function seedDefaults() {
    if (!(await confirmDialog("Buat aturan default jika belum ada?"))) return;
    try {
      setSeeding(true);
      await api.post("/admin/business-rules/seed-defaults", { rule_type: "config" });
      toast.success("Aturan default dibuat");
      load();
    } catch (e) { toast.error(unwrapError(e)); }
    finally { setSeeding(false); }
  }

  const Editor = EditorComponent;

  return (
    <div className="grid grid-cols-1 lg:grid-cols-12 gap-3 lg:gap-4">
      <div className="lg:col-span-8 space-y-3">
        {/* Di dalam Business Rules (hub), PageHeader mengisi subtitle & aksi header hub (DESIGN_SYSTEM §10.1). */}
        <PageHeader
          title={title}
          subtitle={description}
          actions={<>
            {canSeed && <Button
              variant="outline"
              onClick={seedDefaults}
              disabled={seeding}
              title="Buat aturan default jika belum ada"
              data-testid={`${testIdPrefix}-seed-defaults-btn`}
            >
              <Sparkles />
              {seeding ? "Memproses…" : "Buat Default"}
            </Button>}
            <Button
              onClick={openCreate}
              data-testid={`${testIdPrefix}-create-rule-button`}
            >
              <Plus /> Buat Aturan
            </Button>
          </>}
        />

        {!error && now && <EffectiveNow ruleType={ruleType} now={now} noRuleText={emptyDescription} />}

        {/* Satu kartu: toolbar + isi daftar (DESIGN_SYSTEM §10.3). */}
        <div className="glass-card overflow-hidden">
          <ListToolbar search={(
            <Input
              placeholder="Cari aturan…"
              aria-label="Cari aturan"
              value={search}
              onChange={(e) => setSearch(e.target.value)}
              className="w-full sm:w-64"
              data-testid="config-list-search-input"
            />
          )}>
            <Select value={statusFilter} onValueChange={setStatusFilter}>
              <SelectTrigger className="w-[160px]" aria-label="Filter status aturan" data-testid="config-list-status-filter">
                <SelectValue />
              </SelectTrigger>
              <SelectContent>
                <SelectItem value="all">Semua status</SelectItem>
                <SelectItem value="active">Aktif</SelectItem>
                <SelectItem value="scheduled">Terjadwal</SelectItem>
                <SelectItem value="ended">Berakhir</SelectItem>
                <SelectItem value="disabled">Nonaktif</SelectItem>
              </SelectContent>
            </Select>
            <Button variant="ghost" onClick={load} className="ml-auto" data-testid="config-list-reload-btn">
              <RefreshCw /> Muat ulang
            </Button>
          </ListToolbar>

        {error && (
          <div className="p-4 border-b border-destructive/40 flex items-start gap-3" data-testid="config-list-error">
            <AlertCircle className="h-4 w-4 text-destructive mt-0.5" />
            <div className="flex-1">
              <p className="font-medium text-sm">Gagal memuat data</p>
              <p className="text-xs text-muted-foreground">{error}</p>
            </div>
            <Button size="sm" variant="outline" onClick={load}>Coba Lagi</Button>
          </div>
        )}

        {loading ? (
          <div className="p-3"><LoadingState rows={6} /></div>
        ) : filtered.length === 0 ? (
          <div>
            <EmptyState
              title={rules.length ? "Tidak ada aturan yang cocok" : emptyTitle}
              description={rules.length ? "Ubah pencarian atau filter status." : now?.applies === false ? emptyDescription : "Angka di atas berlaku. Buat aturan hanya bila di sini harus berbeda."}
              action={(
                <Button onClick={openCreate} data-testid={`${testIdPrefix}-empty-create-btn`}>
                  <Plus /> Buat Aturan
                </Button>
              )}
            />
          </div>
        ) : (
          <div>
            <DataTable
              rows={filtered}
              keyField="id"
              rowTestIdPrefix="config-rule-row"
              columns={[
                { key: "name", label: "Nama", primary: true, render: (r) => (
                  <div>
                    <div className="font-medium text-sm">{r.name || RULE_LABELS[r.rule_type] || r.rule_type}</div>
                    {r.description && (
                      <div className="text-xs text-muted-foreground line-clamp-1">{r.description}</div>
                    )}
                  </div>
                ) },
                { key: "version", label: "Versi", render: (r) => (
                  <span className="text-xs tabular-nums px-2 py-0.5 rounded-full bg-foreground/[0.04]">v{r.version}</span>
                ) },
                { key: "effective", label: "Periode Berlaku", render: (r) => (
                  <span className="text-xs text-muted-foreground">{effectiveText(r)}</span>
                ) },
                { key: "status", label: "Status", render: (r) => (
                  <div>
                    <StatusPill status={ruleStatus(r)} />
                    {r.overridden_by && <p className="text-xs text-muted-foreground mt-1">Yang dipakai: {r.overridden_by.name} (v{r.overridden_by.version})</p>}
                  </div>
                ) },
              ]}
              rowAction={(r) => (
                <div className="flex items-center justify-end gap-1">
                  <Button
                    size="icon-sm" variant="ghost"
                    onClick={() => openEdit(r)}
                    data-testid={`config-rule-edit-${r.id}`}
                    title="Edit" aria-label={`Edit aturan ${r.name || r.rule_type}`}
                  >
                    <Pencil className="h-3.5 w-3.5" />
                  </Button>
                  <Button
                    size="icon-sm" variant="ghost"
                    onClick={() => duplicate(r)}
                    data-testid={`config-rule-duplicate-${r.id}`}
                    title="Duplikasi" aria-label={`Duplikasi aturan ${r.name || r.rule_type}`}
                  >
                    <Copy className="h-3.5 w-3.5" />
                  </Button>
                  {r.active ? (
                    <Button
                      size="icon-sm" variant="ghost"
                      onClick={() => archive(r)}
                      data-testid={`config-rule-archive-${r.id}`}
                      title="Arsipkan" aria-label={`Arsipkan aturan ${r.name || r.rule_type}`}
                    >
                      <Archive className="h-3.5 w-3.5" />
                    </Button>
                  ) : (
                    <Button
                      size="icon-sm" variant="ghost"
                      onClick={() => activate(r)}
                      data-testid={`config-rule-activate-${r.id}`}
                      title="Aktifkan" aria-label={`Aktifkan aturan ${r.name || r.rule_type}`}
                    >
                      <Power className="h-3.5 w-3.5" />
                    </Button>
                  )}
                </div>
              )}
            />
          </div>
        )}
        </div>
      </div>

      <div className="lg:col-span-4">
        <RuleHistoryPanel
          items={rules}
          currentId={editing?.rule?.id}
          onSelect={openEdit}
          emptyHint="Belum ada aturan di sini."
        />
      </div>

      {Editor && editing?.open && (
        <Editor
          open={editing.open}
          rule={editing.rule}
          scope={{ scope_type, scope_id, name: now?.scope_name }}
          onClose={() => setEditing(null)}
          onSaved={() => { setEditing(null); load(); }}
        />
      )}
    </div>
  );
}
