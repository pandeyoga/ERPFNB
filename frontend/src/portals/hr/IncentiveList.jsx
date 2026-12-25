/** Incentive — skema & hitungan (HR, tab Compensation); manajer keuangan menyetujui & membukukan hitungannya (tab Finance ›
 *  Uang Karyawan, M-365). Tab Schemes, tombol buat, dan tombol hitung hanya untuk yang berizin menghitung. */
import { useCallback, useEffect, useState } from "react";
import { useSearchParams } from "react-router-dom";
import {
  Calculator, Pencil, Plus, Power, Trophy,
} from "lucide-react";
import api, { unwrap, unwrapError } from "@/lib/api";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { MoneyInput, QtyInput } from "@/components/shared/NumberInput";
import { Label } from "@/components/ui/label";
import {
  Tabs, TabsList, TabsTrigger, TabsContent,
} from "@/components/ui/tabs";
import {
  Select, SelectTrigger, SelectContent, SelectItem, SelectValue,
} from "@/components/ui/select";
import {
  Dialog, DialogContent, DialogFooter, DialogHeader, DialogTitle, DialogDescription,
} from "@/components/ui/dialog";
import StatusPill from "@/components/shared/StatusPill";
import EmptyState from "@/components/shared/EmptyState";
import LoadingState from "@/components/shared/LoadingState";
import DataTable from "@/components/shared/DataTable";
import { InlineHelp } from "@/components/shared/InlineHelp";
import PageHeader from "@/components/shared/PageHeader";
import CompactStatCard from "@/components/shared/CompactStatCard";
import RowActions from "@/components/shared/RowActions";
import { confirmDialog } from "@/components/shared/confirmDialog";
import { fmtQty, fmtRp, periodJakarta, periodLabel } from "@/lib/format";
import { toast } from "sonner";
import { useAuth } from "@/lib/auth";
import useOutletScope from "@/hooks/useOutletScope";
import { StaffPayActions, StaffPayCancel, StaffPayStatus, WorkflowButton } from "./ServiceChargeList";

import { fetchAll } from "@/lib/api";

/** Pecahan server (0.025) ↔ persen di layar (2,5). */
const toPercent = (rate) => Number((Number(rate || 0) * 100).toFixed(4));
const toRate = (percent) => Number((Number(percent || 0) / 100).toFixed(6));

/** Cara menghitung skema dalam satu kalimat. */
function ruleText({ rule_type: type, rule_data: d = {} }) {
  if (type === "pct_of_sales") return `${fmtQty(toPercent(d.pct))}% dari penjualan`;
  if (type === "flat_per_target") return `${fmtRp(d.flat_amount)} bila penjualan mencapai ${fmtRp(d.target_sales)}`;
  return `Bertingkat, ${d.tiers?.length || 0} jenjang`;
}

export default function IncentiveList() {
  const { can } = useAuth();
  const [searchParams, setSearchParams] = useSearchParams();
  const [tab, setTab] = useState("runs");
  const [schemes, setSchemes] = useState([]);
  const [runs, setRuns] = useState([]);
  const [employees, setEmployees] = useState([]);
  const [loading, setLoading] = useState(true);
  const [schemeForm, setSchemeForm] = useState(null);          // null = tertutup; {} = skema baru; skema = ubah
  const [showCalc, setShowCalc] = useState(false);
  const [detailRunId, setDetailRunId] = useState(null);
  // Bug fix 2026-05-26: useOutletScope was imported but never invoked.
  const { scopedOutlets: outlets } = useOutletScope("", { form: true }); // dropdown form: semua toko dalam akses

  const canCalc = can("hr.incentive.calculate");

  useEffect(() => {
    if (canCalc && searchParams.get("new") === "1") {
      setShowCalc(true);
      const next = new URLSearchParams(searchParams);
      next.delete("new");
      setSearchParams(next, { replace: true });
    }
  }, [searchParams, setSearchParams, canCalc]);

  const load = async () => {
    setLoading(true);
    try {
      const [s, r] = await Promise.all([
        canCalc ? api.get("/hr/incentive-schemes") : null,
        api.get("/hr/incentive-runs"),
      ]);
      setSchemes((s && unwrap(s)) || []);
      setRuns(unwrap(r) || []);
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    if (canCalc) {
      fetchAll("/master/employees")
        .then((e) => setEmployees((unwrap(e) || []).filter(x => x.status === "active")))
        .catch(() => {});
    }
    load();
  // eslint-disable-next-line react-hooks/exhaustive-deps -- sekali saat dibuka; izin tidak berubah selama halaman terbuka
  }, []);

  const toggleScheme = async (s) => {
    if (s.active && !(await confirmDialog({
      title: `Matikan ${s.name}?`, destructive: false, confirmText: "Matikan", testId: "hr-inc-scheme-off",
      description: "Skema ini tidak bisa dipakai menghitung lagi. Hitungan yang sudah ada tetap berjalan, dan skemanya bisa dihidupkan kembali.",
    }))) return;
    try {
      await api.patch(`/hr/incentive-schemes/${s.id}`, { active: !s.active });
      toast.success(s.active ? "Skema dimatikan" : "Skema dihidupkan");
      await load();
    } catch (e) { toast.error(unwrapError(e)); }
  };

  const primaryAction = !canCalc ? undefined : tab === "schemes" ? (
    <Button onClick={() => setSchemeForm({})} data-testid="hr-inc-scheme-create">
      <Plus /> Tambah Scheme
    </Button>
  ) : (
    <Button onClick={() => setShowCalc(true)} data-testid="hr-inc-calc-btn">
      <Calculator /> Hitung Insentif
    </Button>
  );

  return (
    <div className="space-y-3 lg:space-y-4" data-testid="hr-incentive-page">
      <PageHeader icon={Trophy} title="Incentive"
          subtitle={canCalc ? "Skema insentif karyawan dan hitungannya per bulan" : "Hitungan HR yang menunggu persetujuan dan pembukuan"}
          actions={primaryAction} />
      <Tabs value={tab} onValueChange={setTab}>
        <div className="flex items-center justify-between flex-wrap gap-3">
          <div className="flex items-center gap-2">
            <TabsList>
              <TabsTrigger value="runs" data-testid="hr-inc-tab-runs">Runs</TabsTrigger>
              {canCalc && <TabsTrigger value="schemes" data-testid="hr-inc-tab-schemes">Schemes</TabsTrigger>}
            </TabsList>
            {tab === "runs" && <InlineHelp id="hr-incentive-runs" size="sm" />}
            {tab === "schemes" && <InlineHelp id="hr-incentive-schemes" size="sm" />}
          </div>
        </div>
        <TabsContent value="runs">
          <div className="glass-card" data-testid="hr-inc-runs-card">
            <DataTable
              columns={[
                { key: "doc_no", label: "Doc No", primary: true, sortable: true, render: r => <span className="font-mono text-xs">{r.doc_no}</span> },
                { key: "period", label: "Periode", sortable: true, render: r => <span className="font-mono">{r.period}</span> },
                { key: "scheme_name", label: "Scheme", sortable: true },
                { key: "base_sales", label: "Dasar Penjualan", numeric: true, sortable: true, render: r => <span className="whitespace-nowrap">{fmtRp(r.base_sales)}</span> },
                { key: "total_amount", label: "Total", numeric: true, sortable: true, render: r => <span className="font-semibold whitespace-nowrap">{fmtRp(r.total_amount)}</span> },
                { key: "status", label: "Status", align: "center", sortable: true, render: r => <StaffPayStatus item={r} /> },
              ]}
              rows={runs}
              loading={loading}
              defaultSort={{ key: "period", dir: "desc" }}
              onRowClick={(r) => setDetailRunId(r.id)}
              empty={<EmptyState icon={Trophy} title="Belum ada incentive run"
                description={canCalc ? "Buat skema di tab Schemes, lalu tekan Hitung Insentif." : "Hitungan HR yang menunggu persetujuan muncul di sini."} />}
              rowAction={(r) => (
                <WorkflowButton base="/hr/incentive-runs" item={r} name="insentif" testPrefix="hr-inc" onDone={load}
                  outletName={outlets.find(o => o.id === r.outlet_id)?.name} />
              )}
              rowTestIdPrefix="hr-inc-run-row"
            />
          </div>
        </TabsContent>
        <TabsContent value="schemes">
          <div className="glass-card" data-testid="hr-inc-schemes-card">
            <DataTable
              columns={[
                { key: "code", label: "Kode", primary: true, sortable: true, render: s => <span className="font-mono">{s.code}</span> },
                { key: "name", label: "Nama", sortable: true },
                { key: "scope", label: "Scope", render: s => (
                  <span className="text-xs text-muted-foreground">
                    {s.scope_type}{s.scope_id ? `: ${(outlets.find(o => o.id === s.scope_id)?.name || s.scope_id.slice(0,8))}` : ""}
                  </span>
                ) },
                { key: "rule_type", label: "Perhitungan", sortable: true, render: s => <span className="text-xs">{ruleText(s)}</span> },
                { key: "employees", label: "Employees", align: "center", sortable: true, sortAccessor: s => s.employee_ids?.length || 0, render: s => s.employee_ids?.length || 0 },
                { key: "active", label: "Aktif", align: "center", render: s => <StatusPill status={s.active ? "active" : "disabled"} /> },
              ]}
              rows={schemes}
              loading={loading}
              empty={<EmptyState icon={Trophy} title="Belum ada incentive scheme"
                description="Buat scheme dengan rule % of sales atau flat per target."
                action={<Button size="sm" onClick={() => setSchemeForm({})}><Plus /> Tambah Scheme</Button>} />}
              rowAction={(s) => (
                <RowActions testId={`hr-inc-scheme-actions-${s.id}`}
                  primary={s.rule_type === "tiered_sales" ? null : { label: "Ubah", icon: Pencil, onClick: () => setSchemeForm(s), testId: `hr-inc-scheme-edit-${s.id}` }}
                  items={[{ label: s.active ? "Matikan" : "Hidupkan", icon: Power, onSelect: () => toggleScheme(s), testId: `hr-inc-scheme-toggle-${s.id}` }]} />
              )}
              rowTestIdPrefix="hr-inc-scheme"
            />
          </div>
        </TabsContent>
      </Tabs>

      {schemeForm && (
        <SchemeFormDialog scheme={schemeForm.id ? schemeForm : null} onClose={() => setSchemeForm(null)}
          employees={employees} outlets={outlets}
          onSaved={async () => { setSchemeForm(null); await load(); }} />
      )}
      <RunCalcDialog open={showCalc} onOpenChange={setShowCalc}
        schemes={schemes.filter((s) => s.active)}
        onCalculated={async () => { setShowCalc(false); await load(); }} />
      <RunDetailDialog runId={detailRunId} open={!!detailRunId}
        onOpenChange={(v) => !v && setDetailRunId(null)}
        onChanged={load} />
    </div>
  );
}

/** `scheme` = skema yang diubah (kode, cakupan, dan jenisnya tetap); null = skema baru. */
function SchemeFormDialog({ scheme, onClose, employees, outlets, onSaved }) {
  const [form, setForm] = useState(() => ({
    code: scheme?.code || "", name: scheme?.name || "", scope_type: scheme?.scope_type || "global", scope_id: scheme?.scope_id || "",
    rule_type: scheme?.rule_type || "pct_of_sales", pct: scheme ? toPercent(scheme.rule_data?.pct) : 1,
    target_sales: scheme?.rule_data?.target_sales || 0, flat_amount: scheme?.rule_data?.flat_amount || 0,
    employee_ids: scheme?.employee_ids || [],
  }));
  const [submitting, setSubmitting] = useState(false);

  const handleSubmit = async () => {
    if (!form.code || !form.name) return toast.error("Isi kode dan nama skema");
    if (form.scope_type === "outlet" && !form.scope_id) return toast.error("Pilih outlet");
    if (!form.employee_ids.length) return toast.error("Pilih paling sedikit satu karyawan penerima");
    let rule_data = {};
    if (form.rule_type === "pct_of_sales") rule_data = { pct: toRate(form.pct) };
    if (form.rule_type === "flat_per_target") rule_data = {
      target_sales: Number(form.target_sales) || 0,
      flat_amount: Number(form.flat_amount) || 0,
    };
    setSubmitting(true);
    try {
      if (scheme) await api.patch(`/hr/incentive-schemes/${scheme.id}`, { name: form.name, rule_data, employee_ids: form.employee_ids });
      else await api.post("/hr/incentive-schemes", {
        code: form.code, name: form.name,
        scope_type: form.scope_type,
        scope_id: form.scope_id || undefined,
        rule_type: form.rule_type,
        rule_data,
        employee_ids: form.employee_ids,
      });
      toast.success(scheme ? "Skema disimpan. Hitungan yang sudah ada berubah sesudah dihitung ulang" : "Scheme dibuat");
      await onSaved();
    } catch (e) {
      toast.error(unwrapError(e));
    } finally {
      setSubmitting(false);
    }
  };

  const toggleEmp = (id) => {
    setForm(f => ({
      ...f,
      employee_ids: f.employee_ids.includes(id)
        ? f.employee_ids.filter(x => x !== id)
        : [...f.employee_ids, id],
    }));
  };

  const unseen = employees.length ? form.employee_ids.filter((id) => !employees.some((e) => e.id === id)).length : 0;

  return (
    <Dialog open onOpenChange={(o) => { if (!o) onClose(); }}>
      <DialogContent className="max-w-xl flex flex-col gap-0 p-0 overflow-hidden" data-testid="hr-inc-scheme-dialog">
        <DialogHeader className="px-5 pt-5 pb-3">
          <DialogTitle>{scheme ? "Ubah Incentive Scheme" : "Incentive Scheme Baru"}</DialogTitle>
          <DialogDescription>Tentukan cara menghitung dan karyawan penerimanya. Total insentif per bulan dibatasi persen dari penjualan yang diatur pemilik.</DialogDescription>
        </DialogHeader>
        <div className="flex-1 min-h-0 overflow-y-auto px-5 pb-4 space-y-3">
          <div className="grid grid-cols-2 gap-3">
            <div className="space-y-1">
              <Label htmlFor="hr-inc-scheme-code">Code *</Label>
              <Input id="hr-inc-scheme-code" value={form.code} disabled={!!scheme} onChange={(e) => setForm(f => ({ ...f, code: e.target.value.toUpperCase() }))}
                      placeholder="PCT-1" data-testid="hr-inc-scheme-code" />
            </div>
            <div className="space-y-1">
              <Label htmlFor="hr-inc-scheme-name">Nama *</Label>
              <Input id="hr-inc-scheme-name" value={form.name} onChange={(e) => setForm(f => ({ ...f, name: e.target.value }))}
                      placeholder="1% of Sales" data-testid="hr-inc-scheme-name" />
            </div>
          </div>
          <div className="grid grid-cols-2 gap-3">
            <div className="space-y-1">
              <Label htmlFor="hr-inc-scheme-scope">Scope</Label>
              <Select value={form.scope_type} disabled={!!scheme} onValueChange={(v) => setForm(f => ({ ...f, scope_type: v }))}>
                <SelectTrigger id="hr-inc-scheme-scope" data-testid="hr-inc-scheme-scope"><SelectValue /></SelectTrigger>
                <SelectContent>
                  <SelectItem value="global">Global</SelectItem>
                  <SelectItem value="outlet">Outlet</SelectItem>
                </SelectContent>
              </Select>
            </div>
            {form.scope_type === "outlet" && (
              <div className="space-y-1">
                <Label htmlFor="hr-inc-scheme-outlet">Outlet</Label>
                <Select value={form.scope_id} disabled={!!scheme} onValueChange={(v) => setForm(f => ({ ...f, scope_id: v }))}>
                  <SelectTrigger id="hr-inc-scheme-outlet" data-testid="hr-inc-scheme-outlet"><SelectValue placeholder="Pilih outlet" /></SelectTrigger>
                  <SelectContent>
                    {outlets.map(o => (<SelectItem key={o.id} value={o.id}>{o.name}</SelectItem>))}
                  </SelectContent>
                </Select>
              </div>
            )}
          </div>
          <div className="space-y-1">
            <Label htmlFor="hr-inc-scheme-rule-type">Rule Type</Label>
            <Select value={form.rule_type} disabled={!!scheme} onValueChange={(v) => setForm(f => ({ ...f, rule_type: v }))}>
              <SelectTrigger id="hr-inc-scheme-rule-type" data-testid="hr-inc-scheme-rule-type"><SelectValue /></SelectTrigger>
              <SelectContent>
                <SelectItem value="pct_of_sales">% of sales</SelectItem>
                <SelectItem value="flat_per_target">Flat per target</SelectItem>
              </SelectContent>
            </Select>
          </div>
          {form.rule_type === "pct_of_sales" && (
            <div className="space-y-1">
              <Label htmlFor="hr-inc-scheme-pct">Persen dari penjualan (%), mis. 2,5</Label>
              <QtyInput decimals={4} placeholder="0" id="hr-inc-scheme-pct" value={form.pct}
                      onValueChange={(v) => setForm(f => ({ ...f, pct: v }))}
                      data-testid="hr-inc-scheme-pct" />
            </div>
          )}
          {form.rule_type === "flat_per_target" && (
            <div className="grid grid-cols-2 gap-3">
              <div className="space-y-1">
                <Label htmlFor="hr-inc-scheme-target">Target Sales</Label>
                <MoneyInput id="hr-inc-scheme-target" value={form.target_sales}
                        onValueChange={(v) => setForm(f => ({ ...f, target_sales: v }))}
                        data-testid="hr-inc-scheme-target" />
              </div>
              <div className="space-y-1">
                <Label htmlFor="hr-inc-scheme-flat">Nominal Flat (Rp)</Label>
                <MoneyInput id="hr-inc-scheme-flat" value={form.flat_amount}
                        onValueChange={(v) => setForm(f => ({ ...f, flat_amount: v }))}
                        data-testid="hr-inc-scheme-flat" />
              </div>
            </div>
          )}
          <div className="space-y-1">
            <Label id="hr-inc-scheme-emp-label">Penerima * ({form.employee_ids.length} dipilih)</Label>
            <div className="rounded-md border border-input p-2 max-h-48 overflow-y-auto space-y-1"
                  role="group" aria-labelledby="hr-inc-scheme-emp-label"
                  data-testid="hr-inc-scheme-emp-picker">
              {employees.map(e => (
                <label key={e.id} className="flex items-center gap-2 px-2 py-1 hover:bg-white/5 rounded cursor-pointer">
                  <input type="checkbox" checked={form.employee_ids.includes(e.id)}
                          onChange={() => toggleEmp(e.id)} />
                  <span className="text-sm">{e.full_name} <span className="text-xs text-muted-foreground">({e.code})</span></span>
                </label>
              ))}
            </div>
            {unseen > 0 && (
              <p className="text-xs text-muted-foreground">{unseen} penerima sedang cuti atau sudah keluar, jadi tidak ada di daftar ini. Yang sudah keluar tidak ikut dihitung.</p>
            )}
          </div>
        </div>
        <DialogFooter className="px-5 py-3 border-t border-border/60">
          <Button variant="outline" onClick={onClose}>Batal</Button>
          <Button onClick={handleSubmit} disabled={submitting}
                  data-testid="hr-inc-scheme-submit">
            {submitting ? "Menyimpan…" : "Simpan Scheme"}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}

function RunCalcDialog({ open, onOpenChange, schemes, onCalculated }) {
  const [form, setForm] = useState({ scheme_id: "", period: periodJakarta() });
  const [submitting, setSubmitting] = useState(false);

  const handleSubmit = async () => {
    if (!form.scheme_id) return toast.error("Pilih scheme");
    setSubmitting(true);
    try {
      await api.post("/hr/incentive-runs/calculate", {
        scheme_id: form.scheme_id, period: form.period,
      });
      toast.success("Incentive dihitung");
      await onCalculated();
    } catch (e) {
      toast.error(unwrapError(e));
    } finally {
      setSubmitting(false);
    }
  };

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="max-w-md" data-testid="hr-inc-calc-dialog">
        <DialogHeader>
          <DialogTitle>Hitung Insentif</DialogTitle>
          <DialogDescription>Hitung alokasi insentif per karyawan untuk scheme & periode terpilih.</DialogDescription>
        </DialogHeader>
        <div className="space-y-3">
          <div className="space-y-1">
            <Label htmlFor="hr-inc-calc-scheme">Scheme *</Label>
            <Select value={form.scheme_id} onValueChange={(v) => setForm(f => ({ ...f, scheme_id: v }))}>
              <SelectTrigger id="hr-inc-calc-scheme" data-testid="hr-inc-calc-scheme"><SelectValue placeholder="Pilih scheme" /></SelectTrigger>
              <SelectContent>
                {schemes.map(s => (<SelectItem key={s.id} value={s.id}>{s.name} ({s.code})</SelectItem>))}
              </SelectContent>
            </Select>
          </div>
          <div className="space-y-1">
            <Label htmlFor="hr-inc-calc-period">Periode *</Label>
            <Input id="hr-inc-calc-period" type="month" value={form.period}
                    onChange={(e) => setForm(f => ({ ...f, period: e.target.value }))}
                    data-testid="hr-inc-calc-period" />
          </div>
        </div>
        <DialogFooter>
          <Button variant="outline" onClick={() => onOpenChange(false)}>Batal</Button>
          <Button onClick={handleSubmit} disabled={submitting}
                  data-testid="hr-inc-calc-submit">
            {submitting ? "Menghitung…" : "Hitung"}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}

function RunDetailDialog({ runId, open, onOpenChange, onChanged }) {
  const [data, setData] = useState(null);

  const load = useCallback(async () => {
    if (!runId) { setData(null); return; }
    try { setData(unwrap(await api.get(`/hr/incentive-runs/${runId}`))); } catch (e) { toast.error(unwrapError(e)); }
  }, [runId]);
  useEffect(() => { load(); }, [load]);

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="max-w-2xl flex flex-col gap-0 p-0 overflow-hidden" data-testid="hr-inc-run-detail">
        <DialogHeader className="px-5 pt-5 pb-3">
          <DialogTitle>Detail Incentive Run</DialogTitle>
          {data && (
            <DialogDescription>
              {data.scheme_name} · {periodLabel(data.period)}{data.outlet_name ? ` · ${data.outlet_name}` : ""} · <StaffPayStatus item={data} />
            </DialogDescription>
          )}
        </DialogHeader>
        <div className="flex-1 min-h-0 overflow-y-auto px-5 pb-4">
        {!data ? (<LoadingState rows={5} />) : (
          <div className="space-y-3">
            {data.approve_blocked && (
              <p className="rounded-lg border border-amber-500/40 bg-amber-500/10 p-3 text-xs text-amber-800 dark:text-amber-400" data-testid="hr-inc-detail-held">
                {data.approve_blocked}
              </p>
            )}
            {data.cancel_reason && (
              <p className="rounded-lg border border-amber-500/40 bg-amber-500/10 p-3 text-xs text-amber-800 dark:text-amber-400" data-testid="hr-inc-detail-cancelled">
                Dibatalkan sesudah diposting: {data.cancel_reason}
              </p>
            )}
            {data.reject_reason && (
              <p className="rounded-lg border border-amber-500/40 bg-amber-500/10 p-3 text-xs text-amber-800 dark:text-amber-400" data-testid="hr-inc-detail-rejected">
                Ditolak keuangan: {data.reject_reason}. Betulkan, lalu hitung ulang.
              </p>
            )}
            <div className="grid grid-cols-2 gap-3">
              <CompactStatCard size="sm" label="Dasar penjualan" value={fmtRp(data.base_sales)} testId="hr-inc-detail-base" />
              <CompactStatCard size="sm" label="Total insentif" value={fmtRp(data.total_amount)} tone="success" testId="hr-inc-detail-total" />
            </div>
            <div className="glass-card overflow-hidden">
              <table className="w-full text-sm">
                <thead className="text-xs uppercase text-muted-foreground border-b border-white/10">
                  <tr>
                    <th className="text-left px-3 py-2">Karyawan</th>
                    <th className="text-left px-3 py-2">Formula</th>
                    <th className="text-right px-3 py-2">Nominal</th>
                  </tr>
                </thead>
                <tbody>
                  {(data.allocations || []).map((a, idx) => (
                    <tr key={idx} className="border-b border-white/5">
                      <td className="px-3 py-2">{a.employee_name || a.employee_id?.slice(0,8)}</td>
                      <td className="px-3 py-2 text-xs text-muted-foreground">{a.formula_detail}</td>
                      <td className="px-3 py-2 text-right tabular-nums font-medium">{fmtRp(a.amount)}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </div>
        )}
        </div>
        <DialogFooter className="px-5 py-3 border-t border-border/60">
          <Button variant="outline" onClick={() => onOpenChange(false)}>Tutup</Button>
          <StaffPayActions base="/hr/incentive-runs" item={data} name="insentif" outletName={data?.outlet_name} testPrefix="hr-inc-detail"
            blocked={data && !data.allocations?.length ? "Tidak ada nilai yang bisa dibayar" : data?.approve_blocked}
            onDone={async () => { await load(); await onChanged(); }} />
          <StaffPayCancel base="/hr/incentive-runs" item={data} name="insentif" testPrefix="hr-inc" effect="Jurnalnya dibalik."
            placeholder="Mis. penjualan bulan itu perlu dibetulkan" onDone={async () => { await load(); await onChanged(); }} />
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
