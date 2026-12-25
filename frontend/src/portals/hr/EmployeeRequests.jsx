/** EmployeeRequests — "Reimburse & Lembur" (/hr/requests): HR/atasan meninjau reimburse & lembur karyawan.
 *
 * Audit 30 Nov F2 (K5). Karyawan mengajukan dari Pengajuan Saya (/me); keputusan bisa di sini atau di Pusat
 * Persetujuan (sama-sama memanggil /api/hr/{reimbursements|overtime}/{id}/approve|reject). Reimburse yang disetujui
 * dibayar Finance lewat Kas & Bank. Rekap jam lembur per periode → bahan payroll.
 */
import { useCallback, useEffect, useMemo, useState } from "react";
import { useSearchParams } from "react-router-dom";
import { Inbox, Receipt, Clock, Check, X } from "lucide-react";
import api, { unwrap, errMsg } from "@/lib/api";
import { useAuth } from "@/lib/auth";
import { permitted } from "@/lib/portalGate";
import { fmtRp, fmtDate, periodJakarta, fmtNumber } from "@/lib/format";
import { Input } from "@/components/ui/input";
import { Tabs, TabsList, TabsTrigger, TabsContent } from "@/components/ui/tabs";
import { CardTitle } from "@/components/ui/card";
import PageHeader from "@/components/shared/PageHeader";
import DataTable from "@/components/shared/DataTable";
import EmptyState from "@/components/shared/EmptyState";
import StatusPill from "@/components/shared/StatusPill";
import SegmentedFilter from "@/components/shared/SegmentedFilter";
import RowActions from "@/components/shared/RowActions";
import { confirmDialog, promptDialog } from "@/components/shared/confirmDialog";
import { categoryLabel } from "@/pages/MyRequests";
import { toast } from "sonner";

const STATUS_OPTIONS = [
  { value: "submitted", label: "Menunggu" },
  { value: "approved", label: "Disetujui" },
  { value: "rejected", label: "Ditolak" },
  { value: "all", label: "Semua" },
];

const thisMonth = () => periodJakarta();

function useDecide(kind, reload) {
  return useCallback(async (row, approve) => {
    const isOvertime = kind === "overtime";
    const what = isOvertime ? "lembur" : "reimburse";
    const detail = isOvertime
      ? `${fmtDate(row.date)}, pukul ${row.start_time} sampai ${row.end_time} (${fmtNumber(row.hours, 2)} jam)`
      : `${fmtRp(row.amount)}, ${fmtDate(row.date)}`;
    const description = `${row.doc_no}, ${row.employee_name}: ${detail}.`;
    let note = null;
    if (approve) {
      const ok = await confirmDialog({
        title: `Setujui ${what}?`,
        description,
        confirmText: "Setujui",
      });
      if (!ok) return;
    } else {
      note = await promptDialog({
        title: `Tolak ${what}?`, description,
        label: "Alasan penolakan", required: true, multiline: true, confirmText: "Tolak", destructive: true,
        testId: "hr-request-reject",
      });
      if (note == null) return;
    }
    try {
      await api.post(`/hr/${kind}/${row.id}/${approve ? "approve" : "reject"}`, { note });
      toast.success(approve ? "Disetujui" : "Ditolak");
      reload();
    } catch (e) { toast.error(errMsg(e, "Gagal memproses")); }
  }, [kind, reload]);
}

function decisionActions(row, decide, canDecide, prefix) {
  if (!canDecide || row.status !== "submitted") return null;
  return (
    <RowActions
      testId={`${prefix}-actions-${row.id}`}
      primary={{ label: "Setujui", icon: Check, onClick: () => decide(row, true), testId: `${prefix}-approve-${row.id}` }}
      items={[{ label: "Tolak", icon: X, destructive: true, onSelect: () => decide(row, false), testId: `${prefix}-reject-${row.id}` }]}
    />
  );
}

function ReimburseList({ canDecide }) {
  const [status, setStatus] = useState("submitted");
  const [rows, setRows] = useState([]);
  const [loading, setLoading] = useState(true);
  const load = useCallback(async () => {
    setLoading(true);
    try { setRows(unwrap(await api.get("/hr/reimbursements", { params: status !== "all" ? { status } : {}, scope: false })) || []); }
    catch (e) { toast.error(errMsg(e, "Gagal memuat reimburse")); }
    finally { setLoading(false); }
  }, [status]);
  useEffect(() => { load(); }, [load]);
  const decide = useDecide("reimbursements", load);

  const columns = useMemo(() => [
    { key: "doc_no", label: "No. Dokumen" },
    { key: "employee_name", label: "Karyawan", primary: true },
    { key: "date", label: "Tanggal", render: (r) => fmtDate(r.date) },
    { key: "category", label: "Kategori", render: (r) => categoryLabel(r.category), hideOnMobile: true },
    { key: "description", label: "Keterangan", hideOnMobile: true, className: "max-w-[240px] truncate" },
    { key: "amount", label: "Nominal", numeric: true, sortable: true, render: (r) => fmtRp(r.amount) },
    { key: "status", label: "Status", render: (r) => <StatusPill status={r.status} /> },
  ], []);

  return (
    <div className="glass-card p-3 md:p-4 space-y-3" data-testid="hr-reimbursements">
      <div className="flex items-center justify-between gap-2 flex-wrap">
        <CardTitle className="text-base">Reimburse karyawan</CardTitle>
        <SegmentedFilter value={status} onChange={setStatus} options={STATUS_OPTIONS} ariaLabel="Status reimburse" testId="hr-reimburse-status" />
      </div>
      <DataTable
        columns={columns} rows={rows} loading={loading} rowTestIdPrefix="hr-reimburse"
        rowAction={(r) => decisionActions(r, decide, canDecide, "hr-reimburse")}
        empty={<EmptyState icon={Receipt} title="Tidak ada reimburse" description={status === "submitted" ? "Tidak ada yang menunggu keputusan." : "Belum ada data untuk filter ini."} />}
      />
    </div>
  );
}

function OvertimeList({ canDecide }) {
  const [status, setStatus] = useState("submitted");
  const [period, setPeriod] = useState(thisMonth());
  const [rows, setRows] = useState([]);
  const [summary, setSummary] = useState([]);
  const [loading, setLoading] = useState(true);
  const load = useCallback(async () => {
    setLoading(true);
    const params = { ...(status !== "all" ? { status } : {}), ...(period ? { period } : {}) };
    try {
      const [list, sum] = await Promise.all([
        api.get("/hr/overtime", { params, scope: false }),
        period ? api.get("/hr/overtime/summary", { params: { period }, scope: false }) : Promise.resolve(null),
      ]);
      setRows(unwrap(list) || []);
      setSummary(sum ? unwrap(sum) || [] : []);
    } catch (e) { toast.error(errMsg(e, "Gagal memuat lembur")); }
    finally { setLoading(false); }
  }, [status, period]);
  useEffect(() => { load(); }, [load]);
  const decide = useDecide("overtime", load);

  const columns = useMemo(() => [
    { key: "doc_no", label: "No. Dokumen" },
    { key: "employee_name", label: "Karyawan", primary: true },
    { key: "date", label: "Tanggal", render: (r) => fmtDate(r.date) },
    { key: "jam", label: "Jam", render: (r) => `${r.start_time}–${r.end_time}`, nowrap: true },
    { key: "hours", label: "Durasi", numeric: true, sortable: true, render: (r) => `${fmtNumber(r.hours, 2)} jam` },
    { key: "reason", label: "Pekerjaan", hideOnMobile: true, className: "max-w-[240px] truncate" },
    { key: "status", label: "Status", render: (r) => <StatusPill status={r.status} /> },
  ], []);
  const sumColumns = useMemo(() => [
    { key: "employee_name", label: "Karyawan", primary: true },
    { key: "jumlah", label: "Jumlah Pengajuan", numeric: true },
    { key: "jam", label: "Total Jam", numeric: true, sortable: true, render: (r) => `${fmtNumber(r.jam, 2)} jam` },
  ], []);

  return (
    <div className="space-y-3 lg:space-y-4">
      <div className="glass-card p-3 md:p-4 space-y-3" data-testid="hr-overtime">
        <div className="flex items-center justify-between gap-2 flex-wrap">
          <CardTitle className="text-base">Lembur karyawan</CardTitle>
          <div className="flex items-center gap-2 flex-wrap">
            <Input type="month" value={period} onChange={(e) => setPeriod(e.target.value)} className="w-[150px]"
              aria-label="Periode" data-testid="hr-overtime-period" />
            <SegmentedFilter value={status} onChange={setStatus} options={STATUS_OPTIONS} ariaLabel="Status lembur" testId="hr-overtime-status" />
          </div>
        </div>
        <DataTable
          columns={columns} rows={rows} loading={loading} rowTestIdPrefix="hr-overtime"
          rowAction={(r) => decisionActions(r, decide, canDecide, "hr-overtime")}
          empty={<EmptyState icon={Clock} title="Tidak ada lembur" description="Belum ada data untuk filter ini." />}
        />
      </div>
      {period && (
        <div className="glass-card p-3 md:p-4 space-y-3" data-testid="hr-overtime-summary">
          <CardTitle className="text-base">Rekap lembur disetujui · {period}</CardTitle>
          <DataTable
            columns={sumColumns} rows={summary} keyField="employee_id" rowTestIdPrefix="hr-overtime-sum"
            empty={<p className="text-sm text-muted-foreground">Belum ada lembur disetujui pada periode ini.</p>}
          />
        </div>
      )}
    </div>
  );
}

export default function EmployeeRequests() {
  const { user } = useAuth();
  const canReimburse = permitted(user, "hr.reimburse.approve");
  const canOvertimeDecide = permitted(user, "hr.overtime.approve");
  const canOvertimeView = canOvertimeDecide || permitted(user, "hr.read");
  const tabs = [
    canReimburse && { id: "reimburse", label: "Reimburse", icon: Receipt },
    canOvertimeView && { id: "overtime", label: "Lembur", icon: Clock },
  ].filter(Boolean);
  const [params, setParams] = useSearchParams();
  const tab = tabs.some((t) => t.id === params.get("tab")) ? params.get("tab") : tabs[0]?.id;
  const setTab = (t) => setParams((p) => { const n = new URLSearchParams(p); n.set("tab", t); return n; }, { replace: true });

  return (
    <div className="space-y-3 lg:space-y-4" data-testid="employee-requests">
      <PageHeader
        icon={Inbox}
        title="Reimburse & Lembur"
        subtitle="Pengajuan karyawan dari Pengajuan Saya. Cuti: menu Cuti Karyawan · kasbon: Compensation."
      />
      {tabs.length === 0 ? (
        <div className="glass-card"><EmptyState title="Tidak ada akses" description="Butuh izin persetujuan reimburse atau lembur." /></div>
      ) : (
        <Tabs value={tab} onValueChange={setTab}>
          <TabsList data-testid="employee-requests-tabs" aria-label="Jenis pengajuan">
            {tabs.map((t) => (
              <TabsTrigger key={t.id} value={t.id} data-testid={`hr-requests-tab-${t.id}`}>
                <t.icon className="h-4 w-4" /> {t.label}
              </TabsTrigger>
            ))}
          </TabsList>
          {canReimburse && <TabsContent value="reimburse"><ReimburseList canDecide={canReimburse} /></TabsContent>}
          {canOvertimeView && <TabsContent value="overtime"><OvertimeList canDecide={canOvertimeDecide} /></TabsContent>}
        </Tabs>
      )}
    </div>
  );
}
