/** PayrollList/index.jsx — payroll list orchestrator. */
/**
 * Payroll List — Sprint G Enhanced
 * Tabs: Siklus Payroll | Salary Master
 * Features: BPJS breakdown, PPh21, payslip PDF, salary Excel import
 */
import { useState } from "react";
import { useSearchParams } from "react-router-dom";
import { useQuery } from "@tanstack/react-query";
import {
  Plus, CalendarClock, ArrowUpCircle, Upload, Users, CheckCircle2, Edit3, X, Download, DollarSign,
} from "lucide-react";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { Button } from "@/components/ui/button";
import { Badge } from "@/components/ui/badge";
import StatusPill from "@/components/shared/StatusPill";
import EmptyState from "@/components/shared/EmptyState";
import LoadingState from "@/components/shared/LoadingState";
import DataTable from "@/components/shared/DataTable";
import { InlineHelp } from "@/components/shared/InlineHelp";
import PageHeader from "@/components/shared/PageHeader";
import { fmtDate, fmtRp } from "@/lib/format";
import { toast } from "sonner";
import { useAuth } from "@/lib/auth";
import api, { unwrap, unwrapError } from "@/lib/api";
import useOutletScope from "@/hooks/useOutletScope";



import PayrollFormDialog from "./PayrollFormDialog";
import PayrollDetailDialog from "./PayrollDetailDialog";
import { payrollOutletName, runPayrollAction } from "./payrollActions";
import { SalaryMasterDialog, SalaryImportDialog } from "./SalaryDialogs";
import useExcelExport from "@/hooks/useExcelExport";

/** @param {{ embedded?: boolean }} props — embedded=true saat dirender sebagai tab di CompensationHub (tanpa PageHeader). */
export default function PayrollList({ embedded = false }) {
  const { user } = useAuth();
  const { allOutlets: outlets } = useOutletScope();
  const [searchParams] = useSearchParams();
  // ?view=salary membuka Salary Master (?tab dipakai hub Compensation untuk memilih tab Payroll)
  const [tab, setTab] = useState(searchParams.get("view") === "salary" ? "salary" : "cycles");
  const [showForm, setShowForm] = useState(false);
  const [detailId, setDetailId] = useState(null);
  const [editSm, setEditSm] = useState(null); // employee data being edited
  const [importOpen, setImportOpen] = useState(false);

  // Sama dengan izin route: membuat & membatalkan (manage) berbeda dari menyetujui & memposting (approve)
  const can = (...codes) => ["*", "hr.advance.approve", ...codes].some((p) => (user?.permissions || []).includes(p));
  const canManage = can("hr.payroll.manage");
  const canApprove = can("hr.payroll.approve");
  const outletName = (it) => payrollOutletName(it, outlets);
  const { downloading, exportXlsx } = useExcelExport();

  // Payroll cycles — always loaded
  const {
    data: items = [],
    isLoading: loading,
    refetch: refetchCycles,
  } = useQuery({
    queryKey: ["hr", "payroll-cycles", { per_page: 30 }],
    queryFn: async () => {
      const r = await api.get("/hr/payroll", { params: { per_page: 30 } });
      return unwrap(r) || [];
    },
    staleTime: 30 * 1000,
  });

  // Salary masters — only loaded when on "salary" tab
  const {
    data: salaryMasters = [],
    isLoading: smLoading,
    refetch: refetchSalaryMasters,
  } = useQuery({
    queryKey: ["hr", "salary-master", { per_page: 200 }],
    queryFn: async () => {
      try {
        const r = await api.get("/hr/salary-master", { params: { per_page: 200 } });
        return unwrap(r) || [];
      } catch (e) {
        toast.error(unwrapError(e));
        throw e;
      }
    },
    enabled: tab === "salary",
    staleTime: 30 * 1000,
  });

  const actions = (
    <>
      {tab === "cycles" && (
        <Button
          variant="outline"
          onClick={() => exportXlsx("/hr/payroll/export/xlsx", "payroll_cycles.xlsx")}
          disabled={downloading}
          data-testid="hr-payroll-export-xlsx"
        >
          <Download />
          {downloading ? "Mengunduh…" : "Ekspor Excel"}
        </Button>
      )}
      {tab === "cycles" && canManage && (
        <Button onClick={() => setShowForm(true)} data-testid="hr-payroll-create">
          <Plus /> Buat Payroll
        </Button>
      )}
      {tab === "salary" && canManage && (
        <Button variant="outline" onClick={() => setImportOpen(true)} data-testid="salary-import-btn">
          <Upload /> Impor Excel/CSV
        </Button>
      )}
    </>
  );

  return (
    <div className="space-y-3 lg:space-y-4" data-testid="hr-payroll-page">
      <PageHeader icon={DollarSign} title="Payroll"
          subtitle="Siklus penggajian bulanan & salary master — gaji + service share + incentive − kasbon − BPJS − PPh21."
          actions={actions} />
      <Tabs value={tab} onValueChange={setTab}>
        <div className="flex items-center justify-between flex-wrap gap-3">
          <div className="flex items-center gap-2">
            <TabsList>
              <TabsTrigger value="cycles" data-testid="hr-payroll-tab-cycles">
                <CalendarClock /> Siklus Payroll
              </TabsTrigger>
              <TabsTrigger value="salary" data-testid="hr-payroll-tab-salary">
                <Users /> Salary Master
              </TabsTrigger>
            </TabsList>
            {tab === "cycles" && <InlineHelp id="hr-payroll-cycles" size="sm" />}
            {tab === "salary" && <InlineHelp id="hr-salary-master" size="sm" />}
          </div>
        </div>

        {/* ─── Cycles Tab ─── */}
        <TabsContent value="cycles">
          {loading ? (
            <LoadingState rows={5} />
          ) : items.length === 0 ? (
            <EmptyState icon={CalendarClock} title="Belum ada payroll cycle"
              description="Generate payroll bulanan untuk membuat draft, lalu posting ke jurnal."
              action={canManage ? <Button size="sm" onClick={() => setShowForm(true)}><Plus /> Buat Payroll</Button> : null} />
          ) : (
            <div className="glass-card overflow-hidden" data-testid="payroll-cycles-table">
              <DataTable
                rows={items}
                keyField="id"
                rowTestIdPrefix="hr-payroll-row"
                onRowClick={(it) => setDetailId(it.id)}
                columns={[
                  { key: "doc_no", label: "Doc No", primary: true, render: (it) => <span className="font-mono text-xs whitespace-nowrap">{it.doc_no}</span> },
                  { key: "period", label: "Period", render: (it) => <span className="font-mono whitespace-nowrap">{it.period}</span> },
                  { key: "outlet", label: "Outlet", render: (it) => <span className="text-sm whitespace-nowrap">{outletName(it)}</span> },
                  { key: "total_gross", label: "Gross", numeric: true, sortable: true, render: (it) => <span className="text-sm whitespace-nowrap">{fmtRp(it.total_gross)}</span> },
                  { key: "total_bpjs_employee", label: "BPJS", numeric: true, render: (it) => <span className="text-xs text-amber-800 dark:text-amber-400 whitespace-nowrap">{it.total_bpjs_employee ? fmtRp(it.total_bpjs_employee) : "-"}</span> },
                  { key: "total_pph21", label: "PPh21", numeric: true, render: (it) => <span className="text-xs text-red-700 dark:text-red-400 whitespace-nowrap">{it.total_pph21 ? fmtRp(it.total_pph21) : "-"}</span> },
                  { key: "total_take_home", label: "Take Home", numeric: true, sortable: true, render: (it) => <span className="font-semibold whitespace-nowrap">{fmtRp(it.total_take_home)}</span> },
                  { key: "status", label: "Status", align: "center", render: (it) => <StatusPill status={it.status} /> },
                ]}
                rowAction={(it) => {
                  const action = canApprove && ({ draft: "approve", approved: "post" })[it.status];
                  if (!action || (action === "approve" && it.created_by === user?.id)) return null;   // pembuat ≠ penyetuju
                  const label = action === "post" ? "Posting payroll ke jurnal" : "Setujui payroll";
                  return (
                    // aksi per baris = tombol ikon outline (9 kolom harus muat di 1280px);
                    // aksi primer halaman hanya "Buat Payroll"
                    <Button size="icon-sm" variant="outline" aria-label={label} title={label}
                      onClick={async (e) => {
                        e.stopPropagation();
                        try {
                          if (!(await runPayrollAction(it, action, outletName(it)))) return;
                          toast.success(action === "post" ? "Payroll diposting ke jurnal" : "Payroll disetujui");
                          await refetchCycles();
                        } catch (err) { toast.error(unwrapError(err)); }
                      }}
                      data-testid={`hr-payroll-${action}-${it.id}`}>
                      {action === "post" ? <ArrowUpCircle /> : <CheckCircle2 />}
                    </Button>
                  );
                }}
              />
            </div>
          )}
        </TabsContent>

        {/* ─── Salary Master Tab ─── */}
        <TabsContent value="salary">
          <p className="text-xs md:text-sm text-muted-foreground mb-3">
            Satu-satunya sumber data gaji: gaji pokok, tunjangan, BPJS, dan status PTKP untuk PPh21. Karyawan aktif &amp; cuti ikut payroll; yang belum diatur akan memblokir generate payroll. Yang sudah keluar tetap tampil sampai gaji terakhirnya diposting.
          </p>
          {smLoading ? (
            <LoadingState rows={5} />
          ) : salaryMasters.length === 0 ? (
            <EmptyState icon={Users} title="Belum ada salary master"
              description="Impor file Excel/CSV atau atur gaji pokok, tunjangan, dan BPJS per karyawan." />
          ) : (
            <div className="glass-card overflow-hidden">
              <DataTable
                rows={salaryMasters}
                keyField="employee_id"
                rowTestIdPrefix="salary-master-row"
                columns={[
                  { key: "employee_name", label: "Karyawan", primary: true, render: (sm) => (
                    <div>
                      <div className="font-medium text-sm flex items-center gap-1.5">
                        {sm.employee_name}
                        {sm.employee_status === "leave" && <Badge variant="outline" className="text-xs border-amber-500 text-amber-800 dark:text-amber-400" data-testid={`sm-leave-${sm.employee_id}`}>Cuti</Badge>}
                        {sm.left_on && <Badge variant="outline" className="text-xs" data-testid={`sm-left-${sm.employee_id}`}>Keluar {fmtDate(sm.left_on)}</Badge>}
                        {sm.is_mine && <Badge variant="outline" className="text-xs" title="Diubah orang HR lain" data-testid={`sm-mine-${sm.employee_id}`}>Gaji Anda</Badge>}
                        {!sm.has_master && <Badge variant="outline" className="text-xs border-red-400 text-red-700 dark:text-red-400" data-testid={`sm-missing-${sm.employee_id}`}>Belum diatur</Badge>}
                      </div>
                      <div className="text-xs text-muted-foreground">{sm.employee_code}</div>
                    </div>
                  ) },
                  { key: "outlet", label: "Outlet", render: (sm) => <span className="text-sm">{outlets.find(o => o.id === sm.outlet_id)?.name || "-"}</span> },
                  { key: "basic_salary", label: "Gaji Pokok", numeric: true, sortable: true, render: (sm) => <span className="whitespace-nowrap">{fmtRp(sm.basic_salary)}</span> },
                  { key: "allowances_total", label: "Tunjangan", numeric: true, render: (sm) => <span className="text-sm whitespace-nowrap">{fmtRp(sm.allowances_total)}</span> },
                  { key: "bpjs_employee", label: "BPJS (EE)", numeric: true, render: (sm) => <span className="text-xs text-amber-800 dark:text-amber-400 whitespace-nowrap">{fmtRp(sm.bpjs_employee)}</span> },
                  { key: "pph21_monthly", label: "PPh21/bln", numeric: true, render: (sm) => <span className="text-xs text-red-700 dark:text-red-400 whitespace-nowrap">{fmtRp(sm.pph21_monthly)}</span> },
                  { key: "ptkp_status", label: "PTKP", align: "center", render: (sm) => <Badge variant="outline" className="text-xs">{sm.ptkp_status}</Badge> },
                  { key: "bpjs_enrolled", label: "BPJS", align: "center", render: (sm) => sm.bpjs_enrolled
                    ? <CheckCircle2 className="h-4 w-4 text-green-700 dark:text-green-400 mx-auto" aria-label="Terdaftar BPJS" />
                    : <X className="h-4 w-4 text-muted-foreground mx-auto" aria-label="Tidak terdaftar BPJS" /> },
                ]}
                rowAction={(sm) => (
                  canManage && !sm.is_mine ? (
                    <Button size="icon-sm" variant="ghost" onClick={() => setEditSm(sm)}
                            aria-label={`Ubah salary master ${sm.employee_name}`} title="Ubah salary master"
                            data-testid={`edit-sm-${sm.employee_id}`}>
                      <Edit3 />
                    </Button>
                  ) : null
                )}
              />
            </div>
          )}
        </TabsContent>
      </Tabs>

      {/* Dialogs */}
      <PayrollFormDialog open={showForm} onOpenChange={setShowForm}
        onOpenSalary={() => { setShowForm(false); setTab("salary"); }}
        outlets={outlets} onCreated={async (p) => {
          setShowForm(false);
          if (p?.unposted_variable?.length || p?.negative_pay?.length) setDetailId(p.id); // peringatannya dibaca sebelum disetujui
          await refetchCycles();
        }} />
      <PayrollDetailDialog pid={detailId} open={!!detailId}
        onOpenChange={(v) => !v && setDetailId(null)}
        outlets={outlets} canApprove={canApprove} canManage={canManage}
        onPosted={async () => { setDetailId(null); await refetchCycles(); }}
        onChanged={refetchCycles} />
      {editSm && (
        <SalaryMasterDialog smData={editSm} outlets={outlets}
          onClose={() => setEditSm(null)}
          onSaved={() => { setEditSm(null); refetchSalaryMasters(); }} />
      )}
      <SalaryImportDialog open={importOpen} onOpenChange={setImportOpen}
        onImported={() => { setImportOpen(false); refetchSalaryMasters(); }} />
    </div>
  );
}

// ── Payroll Form Dialog ─────────────────────────────────────────────────────────