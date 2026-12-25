/** MyRequests — "Pengajuan Saya" (/me): semua hal pribadi karyawan dalam satu halaman di zona Kerja Saya.
 *
 * Audit 30 Nov F2 (K5): cuti, kasbon, reimburse, lembur & slip gaji tidak lagi tersebar di modul manajemen HR.
 * Persetujuannya tetap lewat Pusat Persetujuan (/my-approvals); HR mengelola di /hr/requests & /hr/leaves.
 * API: /api/me/* (backend/routers/me.py). Cuti memakai /api/hr/leaves (LeaveRequests mode "self").
 */
import { useCallback, useEffect, useMemo, useState } from "react";
import { Link, useSearchParams } from "react-router-dom";
import {
  ClipboardList, CalendarDays, Wallet, Receipt, Clock, FileText, Plus, Download, UserX, Ban,
} from "lucide-react";
import api, { unwrap, errMsg } from "@/lib/api";
import { useAuth } from "@/lib/auth";
import { canOpenPath } from "@/lib/unifiedNav";
import { fmtRp, fmtDate, todayJakartaISO } from "@/lib/format";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Textarea } from "@/components/ui/textarea";
import { Tabs, TabsList, TabsTrigger, TabsContent } from "@/components/ui/tabs";
import { Dialog, DialogContent, DialogHeader, DialogTitle, DialogDescription, DialogFooter } from "@/components/ui/dialog";
import { CardTitle } from "@/components/ui/card";
import PageHeader from "@/components/shared/PageHeader";
import DataTable from "@/components/shared/DataTable";
import EmptyState from "@/components/shared/EmptyState";
import StatusPill, { advanceStatus } from "@/components/shared/StatusPill";
import SimpleSelect from "@/components/shared/SimpleSelect";
import FileDropZone from "@/components/shared/FileDropZone";
import { confirmDialog } from "@/components/shared/confirmDialog";
import LeaveRequests from "@/portals/hr/LeaveRequests";
import { toast } from "sonner";

const TABS = [
  { id: "cuti", label: "Cuti", icon: CalendarDays },
  { id: "kasbon", label: "Kasbon", icon: Wallet },
  { id: "reimburse", label: "Reimburse", icon: Receipt },
  { id: "lembur", label: "Lembur", icon: Clock },
  { id: "slip", label: "Slip Gaji", icon: FileText },
];

export const REIMBURSE_CATEGORIES = [
  { value: "transport", label: "Transport" },
  { value: "makan", label: "Makan" },
  { value: "belanja", label: "Belanja operasional" },
  { value: "kesehatan", label: "Kesehatan" },
  { value: "komunikasi", label: "Pulsa / komunikasi" },
  { value: "lainnya", label: "Lainnya" },
];
export const categoryLabel = (v) => REIMBURSE_CATEGORIES.find((c) => c.value === v)?.label || v || "-";

const today = () => todayJakartaISO();

/** Kartu satu daftar pengajuan: judul + aksi di kanan atas kartu, tabel di dalamnya. */
function ListCard({ title, action, children, testId }) {
  return (
    <div className="glass-card p-3 md:p-4 space-y-3" data-testid={testId}>
      <div className="flex items-center justify-between gap-2">
        <CardTitle className="text-base">{title}</CardTitle>
        {action}
      </div>
      {children}
    </div>
  );
}

/** M-339: sebut siapa yang bisa menautkan & di mana; HR sendiri mendapat tautan ke layarnya. */
function NotLinked({ contacts = [] }) {
  const { user } = useAuth();
  const who = contacts.length ? `Hubungi HR (${contacts.join(", ")})` : "Hubungi HR atau Admin";
  return (
    <div className="glass-card">
      <EmptyState
        icon={UserX}
        title="Akun belum tertaut ke data karyawan"
        description={`${who} dan minta akun ${user?.email || "Anda"} dipilih di SDM › Karyawan › Edit › Akun login. Setelah itu Anda bisa mengajukan cuti, kasbon, reimburse, lembur, dan melihat slip gaji.`}
        action={canOpenPath(user, "/hr/employees") && (
          <Button asChild variant="outline"><Link to="/hr/employees" data-testid="me-link-employees">Buka SDM › Karyawan</Link></Button>
        )}
        testId="me-not-linked"
      />
    </div>
  );
}

/** Status + alasan penolakannya, supaya karyawan tidak perlu bertanya ke HR. */
function StatusCell({ row, status = row.status }) {
  const reason = (row.status === "rejected" && (row.rejected_reason || row.decision_note)) || (row.status === "cancelled" && row.cancel_reason);
  return (
    <div className="space-y-1">
      <StatusPill status={status} />
      {reason && <p className="max-w-[260px] text-xs text-muted-foreground break-words" data-testid={`me-reject-reason-${row.id}`}>Alasan: {reason}</p>}
    </div>
  );
}

function CancelButton({ row, url, onDone }) {
  if (!["submitted", "awaiting_approval"].includes(row.status)) return null;
  const cancel = async () => {
    const ok = await confirmDialog({
      title: "Batalkan pengajuan?",
      description: `${row.doc_no || "Pengajuan"} dibatalkan dan keluar dari antrean persetujuan.`,
      confirmText: "Batalkan pengajuan", cancelText: "Kembali", destructive: true,
    });
    if (!ok) return;
    try {
      await api.post(url);
      toast.success("Pengajuan dibatalkan");
      onDone?.();
    } catch (e) { toast.error(errMsg(e, "Gagal membatalkan")); }
  };
  return (
    <Button size="sm" variant="ghost" onClick={cancel} data-testid={`me-cancel-${row.id}`}>
      <Ban /> Batalkan
    </Button>
  );
}

/* ---------------- Kasbon ---------------- */
function AdvanceTab() {
  const [rows, setRows] = useState([]);
  const [loading, setLoading] = useState(true);
  const [open, setOpen] = useState(false);
  const [form, setForm] = useState({ principal: "", terms_months: "1", reason: "" });
  const [saving, setSaving] = useState(false);

  const load = useCallback(async () => {
    setLoading(true);
    try { setRows(unwrap(await api.get("/me/advances", { scope: false })) || []); }
    catch (e) { toast.error(errMsg(e, "Gagal memuat kasbon")); }
    finally { setLoading(false); }
  }, []);
  useEffect(() => { load(); }, [load]);

  const submit = async () => {
    const principal = Number(form.principal);
    if (!principal || principal <= 0) return toast.error("Isi nominal kasbon");
    if (!form.reason.trim()) return toast.error("Isi alasan kasbon");
    setSaving(true);
    try {
      await api.post("/me/advances", { principal, terms_months: Number(form.terms_months) || 1, reason: form.reason.trim() });
      toast.success("Kasbon diajukan — menunggu persetujuan");
      setOpen(false); setForm({ principal: "", terms_months: "1", reason: "" });
      load();
    } catch (e) { toast.error(errMsg(e, "Gagal mengajukan kasbon")); }
    finally { setSaving(false); }
  };

  const columns = useMemo(() => [
    { key: "doc_no", label: "No. Dokumen", primary: true, render: (r) => r.doc_no || "-" },
    { key: "advance_date", label: "Tanggal", render: (r) => fmtDate(r.advance_date || r.created_at) },
    { key: "principal", label: "Nominal", numeric: true, render: (r) => fmtRp(r.principal) },
    { key: "terms_months", label: "Lama Cicilan", render: (r) => `${r.terms_months || 1} bulan`, hideOnMobile: true },
    { key: "monthly_installment", label: "Cicilan / Bulan", numeric: true, render: (r) => fmtRp(r.monthly_installment || 0), hideOnMobile: true },
    { key: "status", label: "Status", render: (r) => <StatusCell row={r} status={advanceStatus(r.status)} /> },
  ], []);

  return (
    <ListCard
      title="Kasbon saya"
      testId="me-advances"
      action={<Button size="sm" onClick={() => setOpen(true)} data-testid="me-request-advance-btn"><Plus /> Ajukan Kasbon</Button>}
    >
      <DataTable
        columns={columns} rows={rows} loading={loading} rowTestIdPrefix="me-advance"
        rowAction={(r) => <CancelButton row={r} url={`/me/advances/${r.id}/cancel`} onDone={load} />}
        empty={<EmptyState icon={Wallet} title="Belum ada kasbon" description="Kasbon dipotong dari gaji sesuai jumlah cicilan." />}
      />
      <Dialog open={open} onOpenChange={setOpen}>
        <DialogContent className="max-w-md" data-testid="me-advance-dialog">
          <DialogHeader>
            <DialogTitle>Ajukan Kasbon</DialogTitle>
            <DialogDescription>Disetujui HR, uangnya dicairkan keuangan, lalu dipotong dari gaji per bulan.</DialogDescription>
          </DialogHeader>
          <div className="space-y-3">
            <div className="space-y-1.5">
              <Label htmlFor="adv-principal">Nominal (Rp)</Label>
              <Input id="adv-principal" type="number" inputMode="numeric" min="0" value={form.principal}
                onChange={(e) => setForm((f) => ({ ...f, principal: e.target.value }))} data-testid="me-advance-amount" />
            </div>
            <div className="space-y-1.5">
              <Label htmlFor="adv-terms">Lama cicilan</Label>
              <SimpleSelect id="adv-terms" value={form.terms_months} onValueChange={(v) => setForm((f) => ({ ...f, terms_months: v }))}
                options={[1, 2, 3, 4, 6, 12].map((n) => ({ value: String(n), label: `${n} bulan` }))} testId="me-advance-terms" />
            </div>
            <div className="space-y-1.5">
              <Label htmlFor="adv-reason">Alasan</Label>
              <Textarea id="adv-reason" rows={3} value={form.reason}
                onChange={(e) => setForm((f) => ({ ...f, reason: e.target.value }))} data-testid="me-advance-reason" />
            </div>
          </div>
          <DialogFooter>
            <Button variant="outline" onClick={() => setOpen(false)}>Batal</Button>
            <Button onClick={submit} disabled={saving} data-testid="me-advance-submit">Ajukan</Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </ListCard>
  );
}

/* ---------------- Reimburse ---------------- */
function ReimburseTab() {
  const [rows, setRows] = useState([]);
  const [loading, setLoading] = useState(true);
  const [open, setOpen] = useState(false);
  const empty = { date: today(), category: "transport", amount: "", description: "", attachment: null };
  const [form, setForm] = useState(empty);
  const [saving, setSaving] = useState(false);

  const load = useCallback(async () => {
    setLoading(true);
    try { setRows(unwrap(await api.get("/me/reimbursements", { scope: false })) || []); }
    catch (e) { toast.error(errMsg(e, "Gagal memuat reimburse")); }
    finally { setLoading(false); }
  }, []);
  useEffect(() => { load(); }, [load]);

  const submit = async () => {
    const amount = Number(form.amount);
    if (!amount || amount <= 0) return toast.error("Isi nominal");
    if (!form.description.trim()) return toast.error("Isi keterangan");
    setSaving(true);
    try {
      await api.post("/me/reimbursements", {
        date: form.date, category: form.category, amount, description: form.description.trim(),
        attachment_ids: form.attachment?.id ? [form.attachment.id] : [],
      });
      toast.success("Reimburse diajukan — menunggu persetujuan");
      setOpen(false); setForm(empty);
      load();
    } catch (e) { toast.error(errMsg(e, "Gagal mengajukan reimburse")); }
    finally { setSaving(false); }
  };

  const columns = useMemo(() => [
    { key: "doc_no", label: "No. Dokumen", primary: true },
    { key: "date", label: "Tanggal", render: (r) => fmtDate(r.date) },
    { key: "category", label: "Kategori", render: (r) => categoryLabel(r.category) },
    { key: "description", label: "Keterangan", hideOnMobile: true, className: "max-w-[260px] truncate" },
    { key: "amount", label: "Nominal", numeric: true, render: (r) => fmtRp(r.amount) },
    { key: "status", label: "Status", render: (r) => <StatusCell row={r} /> },
  ], []);

  return (
    <ListCard
      title="Reimburse saya"
      testId="me-reimbursements"
      action={<Button size="sm" onClick={() => setOpen(true)} data-testid="me-request-reimburse-btn"><Plus /> Ajukan Reimburse</Button>}
    >
      <DataTable
        columns={columns} rows={rows} loading={loading} rowTestIdPrefix="me-reimburse"
        rowAction={(r) => <CancelButton row={r} url={`/me/reimbursements/${r.id}/cancel`} onDone={load} />}
        empty={<EmptyState icon={Receipt} title="Belum ada reimburse" description="Ganti uang pribadi yang dipakai untuk keperluan perusahaan — lampirkan struk." />}
      />
      <Dialog open={open} onOpenChange={setOpen}>
        <DialogContent className="max-w-md" data-testid="me-reimburse-dialog">
          <DialogHeader>
            <DialogTitle>Ajukan Reimburse</DialogTitle>
            <DialogDescription>Setelah disetujui, Finance membayar lewat Kas & Bank.</DialogDescription>
          </DialogHeader>
          <div className="space-y-3">
            <div className="grid grid-cols-2 gap-3">
              <div className="space-y-1.5">
                <Label htmlFor="rb-date">Tanggal</Label>
                <Input id="rb-date" type="date" value={form.date} max={today()}
                  onChange={(e) => setForm((f) => ({ ...f, date: e.target.value }))} data-testid="me-reimburse-date" />
              </div>
              <div className="space-y-1.5">
                <Label htmlFor="rb-cat">Kategori</Label>
                <SimpleSelect id="rb-cat" value={form.category} onValueChange={(v) => setForm((f) => ({ ...f, category: v }))}
                  options={REIMBURSE_CATEGORIES} testId="me-reimburse-category" />
              </div>
            </div>
            <div className="space-y-1.5">
              <Label htmlFor="rb-amount">Nominal (Rp)</Label>
              <Input id="rb-amount" type="number" inputMode="numeric" min="0" value={form.amount}
                onChange={(e) => setForm((f) => ({ ...f, amount: e.target.value }))} data-testid="me-reimburse-amount" />
            </div>
            <div className="space-y-1.5">
              <Label htmlFor="rb-desc">Keterangan</Label>
              <Textarea id="rb-desc" rows={2} value={form.description}
                onChange={(e) => setForm((f) => ({ ...f, description: e.target.value }))} data-testid="me-reimburse-desc" />
            </div>
            <FileDropZone
              category="receipt" compact label="Unggah struk / bukti" testId="me-reimburse-file"
              value={form.attachment}
              onUploaded={(att) => setForm((f) => ({ ...f, attachment: att }))}
              onCleared={() => setForm((f) => ({ ...f, attachment: null }))}
            />
          </div>
          <DialogFooter>
            <Button variant="outline" onClick={() => setOpen(false)}>Batal</Button>
            <Button onClick={submit} disabled={saving} data-testid="me-reimburse-submit">Ajukan</Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </ListCard>
  );
}

/* ---------------- Lembur ---------------- */
function OvertimeTab() {
  const [rows, setRows] = useState([]);
  const [loading, setLoading] = useState(true);
  const [open, setOpen] = useState(false);
  const empty = { date: today(), start_time: "17:00", end_time: "20:00", reason: "" };
  const [form, setForm] = useState(empty);
  const [saving, setSaving] = useState(false);

  const load = useCallback(async () => {
    setLoading(true);
    try { setRows(unwrap(await api.get("/me/overtime", { scope: false })) || []); }
    catch (e) { toast.error(errMsg(e, "Gagal memuat lembur")); }
    finally { setLoading(false); }
  }, []);
  useEffect(() => { load(); }, [load]);

  const submit = async () => {
    if (!form.reason.trim()) return toast.error("Isi pekerjaan / alasan lembur");
    setSaving(true);
    try {
      await api.post("/me/overtime", { ...form, reason: form.reason.trim() });
      toast.success("Lembur diajukan — menunggu persetujuan");
      setOpen(false); setForm(empty);
      load();
    } catch (e) { toast.error(errMsg(e, "Gagal mengajukan lembur")); }
    finally { setSaving(false); }
  };

  const columns = useMemo(() => [
    { key: "doc_no", label: "No. Dokumen", primary: true },
    { key: "date", label: "Tanggal", render: (r) => fmtDate(r.date) },
    { key: "jam", label: "Jam", render: (r) => `${r.start_time}–${r.end_time}`, nowrap: true },
    { key: "hours", label: "Durasi", numeric: true, render: (r) => `${r.hours} jam` },
    { key: "reason", label: "Pekerjaan", hideOnMobile: true, className: "max-w-[260px] truncate" },
    { key: "status", label: "Status", render: (r) => <StatusCell row={r} /> },
  ], []);

  return (
    <ListCard
      title="Lembur saya"
      testId="me-overtime"
      action={<Button size="sm" onClick={() => setOpen(true)} data-testid="me-request-overtime-btn"><Plus /> Ajukan Lembur</Button>}
    >
      <DataTable
        columns={columns} rows={rows} loading={loading} rowTestIdPrefix="me-overtime"
        rowAction={(r) => <CancelButton row={r} url={`/me/overtime/${r.id}/cancel`} onDone={load} />}
        empty={<EmptyState icon={Clock} title="Belum ada lembur" description="Lembur yang disetujui masuk ke perhitungan payroll periode itu." />}
      />
      <Dialog open={open} onOpenChange={setOpen}>
        <DialogContent className="max-w-md" data-testid="me-overtime-dialog">
          <DialogHeader>
            <DialogTitle>Ajukan Lembur</DialogTitle>
            <DialogDescription>Sebaiknya diajukan sebelum atau paling lambat sehari setelah lembur. Lembur yang lebih lama tetap bisa diajukan, atasan yang memutuskan.</DialogDescription>
          </DialogHeader>
          <div className="space-y-3">
            <div className="space-y-1.5">
              <Label htmlFor="ot-date">Tanggal</Label>
              <Input id="ot-date" type="date" value={form.date}
                onChange={(e) => setForm((f) => ({ ...f, date: e.target.value }))} data-testid="me-overtime-date" />
            </div>
            <div className="grid grid-cols-2 gap-3">
              <div className="space-y-1.5">
                <Label htmlFor="ot-start">Mulai</Label>
                <Input id="ot-start" type="time" value={form.start_time}
                  onChange={(e) => setForm((f) => ({ ...f, start_time: e.target.value }))} data-testid="me-overtime-start" />
              </div>
              <div className="space-y-1.5">
                <Label htmlFor="ot-end">Selesai</Label>
                <Input id="ot-end" type="time" value={form.end_time}
                  onChange={(e) => setForm((f) => ({ ...f, end_time: e.target.value }))} data-testid="me-overtime-end" />
              </div>
            </div>
            <div className="space-y-1.5">
              <Label htmlFor="ot-reason">Pekerjaan / alasan</Label>
              <Textarea id="ot-reason" rows={2} value={form.reason}
                onChange={(e) => setForm((f) => ({ ...f, reason: e.target.value }))} data-testid="me-overtime-reason" />
            </div>
          </div>
          <DialogFooter>
            <Button variant="outline" onClick={() => setOpen(false)}>Batal</Button>
            <Button onClick={submit} disabled={saving} data-testid="me-overtime-submit">Ajukan</Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </ListCard>
  );
}

/* ---------------- Slip gaji ---------------- */
function PayslipTab() {
  const [rows, setRows] = useState([]);
  const [loading, setLoading] = useState(true);
  const [busy, setBusy] = useState(null);

  useEffect(() => {
    api.get("/me/payslips", { scope: false })
      .then((r) => setRows(unwrap(r) || []))
      .catch((e) => toast.error(errMsg(e, "Gagal memuat slip gaji")))
      .finally(() => setLoading(false));
  }, []);

  const download = async (row) => {
    setBusy(row.cycle_id);
    try {
      const d = unwrap(await api.get(`/me/payslips/${row.cycle_id}`, { scope: false }));
      const emp = d.employee || {};
      // jspdf (±125 KB gzip) baru diunduh saat slip diunduh — halaman ini juga diimpor portal Finance
      const { generatePayslipPDF } = await import("@/portals/hr/PayrollListPkg/pdfHelper");
      generatePayslipPDF(d, emp, d.company_name, [{ id: emp.outlet_id, name: d.outlet_name || "-" }]);
    } catch (e) { toast.error(errMsg(e, "Gagal membuat slip gaji")); }
    finally { setBusy(null); }
  };

  const columns = useMemo(() => [
    { key: "period", label: "Periode", primary: true },
    { key: "doc_no", label: "No. Payroll", hideOnMobile: true },
    { key: "payroll_date", label: "Tanggal Bayar", render: (r) => (r.payroll_date ? fmtDate(r.payroll_date) : "-") },
    { key: "net_pay", label: "Take Home Pay", numeric: true, render: (r) => fmtRp(r.net_pay || 0) },
    { key: "status", label: "Status", render: (r) => <StatusCell row={r} /> },
  ], []);

  return (
    <ListCard title="Slip gaji saya" testId="me-payslips">
      <DataTable
        columns={columns} rows={rows} loading={loading} keyField="cycle_id" rowTestIdPrefix="me-payslip"
        rowAction={(r) => (
          <Button size="sm" variant="outline" onClick={() => download(r)} disabled={busy === r.cycle_id}
            data-testid={`me-payslip-pdf-${r.cycle_id}`}>
            <Download /> PDF
          </Button>
        )}
        empty={<EmptyState icon={FileText} title="Belum ada slip gaji" description="Slip muncul setelah payroll periode itu disetujui." />}
      />
    </ListCard>
  );
}

export default function MyRequests() {
  const [params, setParams] = useSearchParams();
  const tab = TABS.some((t) => t.id === params.get("tab")) ? params.get("tab") : "cuti";
  const setTab = (t) => setParams((p) => { const n = new URLSearchParams(p); n.set("tab", t); return n; }, { replace: true });
  const [profile, setProfile] = useState(null);

  useEffect(() => {
    api.get("/me/profile", { scope: false }).then((r) => setProfile(unwrap(r)))
      .catch((e) => { toast.error(errMsg(e, "Gagal memuat data karyawan Anda — muat ulang halaman")); });
  }, []);

  const emp = profile?.karyawan;
  const linked = profile?.tertaut;
  const subtitle = emp
    ? [emp.full_name, emp.position, emp.code].filter(Boolean).join(" · ")
    : "Cuti, kasbon, reimburse, lembur & slip gaji Anda — persetujuan lewat Pusat Persetujuan.";
  const needLink = (node) => (profile === null ? null : linked ? node : <NotLinked contacts={profile.hubungi} />);

  return (
    <div className="space-y-3 lg:space-y-4" data-testid="my-requests">
      <PageHeader icon={ClipboardList} title="Pengajuan Saya" subtitle={subtitle} />
      <Tabs value={tab} onValueChange={setTab}>
        <TabsList data-testid="my-requests-tabs" aria-label="Jenis pengajuan">
          {TABS.map((t) => (
            <TabsTrigger key={t.id} value={t.id} data-testid={`me-tab-${t.id}`}>
              <t.icon className="h-4 w-4" /> {t.label}
            </TabsTrigger>
          ))}
        </TabsList>
        <TabsContent value="cuti">{needLink(<LeaveRequests mode="self" />)}</TabsContent>
        <TabsContent value="kasbon">{needLink(<AdvanceTab />)}</TabsContent>
        <TabsContent value="reimburse">{needLink(<ReimburseTab />)}</TabsContent>
        <TabsContent value="lembur">{needLink(<OvertimeTab />)}</TabsContent>
        <TabsContent value="slip">{needLink(<PayslipTab />)}</TabsContent>
      </Tabs>
    </div>
  );
}
