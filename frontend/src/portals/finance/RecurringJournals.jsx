/** RecurringJournals — Buku Besar › Jurnal › Jurnal Berulang (/finance/recurring-journals). Audit 30 Nov F3d.
 *
 * Template jurnal (sewa, amortisasi prabayar, langganan, penyusutan manual) yang diposting otomatis tiap bulan/kuartal/
 * tahun oleh job harian, atas nama pembuat template. "Posting sekarang" memposting jadwal berikutnya tanpa menunggu.
 * SEC-1: template baru/diubah disetujui orang kedua dulu; tanpa itu tidak diposting (job maupun tombol). Template dari
 * sebelum aturan ini tetap jalan, ditandai "Belum diperiksa orang kedua" sampai disetujui.
 * Opsi jurnal pembalik otomatis (accrual) dibalik tanggal 1 bulan berikut.
 */
import { useCallback, useEffect, useMemo, useState } from "react";
import { Link, useNavigate } from "react-router-dom";
import { Repeat, Plus, Trash2, Play, Pause, Pencil, BookOpen, ArrowLeft, Check, X } from "lucide-react";
import api, { unwrap } from "@/lib/api";
import { useAuth } from "@/lib/auth";
import { permitted } from "@/lib/portalGate";
import { fmtRp, fmtDate, todayJakartaISO } from "@/lib/format";
import useOutletScope from "@/hooks/useOutletScope";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Checkbox } from "@/components/ui/checkbox";
import { Dialog, DialogContent, DialogHeader, DialogTitle, DialogDescription, DialogFooter } from "@/components/ui/dialog";
import PageHeader from "@/components/shared/PageHeader";
import DataTable from "@/components/shared/DataTable";
import EmptyState from "@/components/shared/EmptyState";
import StatusPill from "@/components/shared/StatusPill";
import SimpleSelect from "@/components/shared/SimpleSelect";
import RowActions from "@/components/shared/RowActions";
import { confirmDialog, promptDialog } from "@/components/shared/confirmDialog";
import { toast } from "sonner";
import JournalLines, { journalLinesText } from "./JournalLines";
import { coaOption, errMsg, hasSodOverride, usePostableCoa } from "./cashBankShared";

const FREQ_OPTIONS = [
  { value: "monthly", label: "Bulanan" },
  { value: "quarterly", label: "Kuartalan (3 bulan)" },
  { value: "yearly", label: "Tahunan" },
];
const DAY_OPTIONS = [
  ...Array.from({ length: 28 }, (_, i) => ({ value: String(i + 1), label: `Tanggal ${i + 1}` })),
  { value: "0", label: "Akhir bulan" },
];
const STATUS_LABEL = { active: "Aktif", paused: "Dijeda", ended: "Selesai" };
const RUNNABLE = ["approved", "legacy"];   // sama dengan recurring_journal_service.RUNNABLE
const APPROVAL = {
  pending: ["pending_approval", "Menunggu persetujuan"], approved: ["approved", "Disetujui"], rejected: ["rejected", "Ditolak"],
  legacy: ["pending_review", "Belum diperiksa orang kedua"],
};
const blankLine = () => ({ coa_id: "", dr: "", cr: "", memo: "" });
const num = (v) => Number(v) || 0;
const dayLabel = (d) => (Number(d) === 0 ? "akhir bulan" : `tgl ${d}`);

function TemplateDialog({ open, onOpenChange, initial, onSaved }) {
  const coas = usePostableCoa();
  const { scopedOutlets: outlets } = useOutletScope("", { form: true });
  const [form, setForm] = useState(null);
  const [saving, setSaving] = useState(false);
  const [lastOpen, setLastOpen] = useState(false);
  if (open !== lastOpen) {
    setLastOpen(open);
    if (open) {
      setForm(initial ? {
        ...initial, day: String(initial.day ?? 1), end_date: initial.end_date || "", max_runs: initial.max_runs || "",
        outlet_id: initial.outlet_id || "", description: initial.description || "",
        lines: (initial.lines || []).map((l) => ({ coa_id: l.coa_id, dr: l.dr || "", cr: l.cr || "", memo: l.memo || "" })),
      } : {
        name: "", description: "", frequency: "monthly", day: "1", start_date: todayJakartaISO(), end_date: "",
        max_runs: "", outlet_id: "", auto_reverse: false, lines: [blankLine(), blankLine()],
      });
    }
  }
  if (!form) return null;
  const set = (k) => (v) => setForm((f) => ({ ...f, [k]: v }));
  const setLine = (i, k, v) => setForm((f) => ({ ...f, lines: f.lines.map((l, j) => (j === i ? { ...l, [k]: v } : l)) }));
  const dr = form.lines.reduce((s, l) => s + num(l.dr), 0);
  const cr = form.lines.reduce((s, l) => s + num(l.cr), 0);
  const balanced = dr > 0 && Math.abs(dr - cr) < 0.01;

  const save = async () => {
    if (!form.name.trim()) return toast.error("Nama wajib diisi");
    if (!balanced) return toast.error("Debit dan kredit harus sama dan lebih dari 0");
    setSaving(true);
    const body = {
      name: form.name, description: form.description, frequency: form.frequency, day: Number(form.day),
      start_date: form.start_date, end_date: form.end_date || null, max_runs: form.max_runs ? Number(form.max_runs) : null,
      outlet_id: form.outlet_id || null, auto_reverse: !!form.auto_reverse,
      lines: form.lines.filter((l) => l.coa_id && (num(l.dr) || num(l.cr)))
        .map((l) => ({ coa_id: l.coa_id, dr: num(l.dr), cr: num(l.cr), memo: l.memo })),
    };
    try {
      const res = unwrap(initial ? await api.patch(`/finance/recurring-journals/${initial.id}`, body)
        : await api.post("/finance/recurring-journals", body));
      toast.success(RUNNABLE.includes(res.approval_status)
        ? `${res.name} disimpan — posting berikutnya ${fmtDate(res.next_run_date)}`
        : `${res.name} disimpan — diposting setelah disetujui orang lain`);
      onOpenChange(false);
      onSaved();
    } catch (e) { toast.error(errMsg(e, "Gagal menyimpan")); }
    finally { setSaving(false); }
  };

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="max-w-3xl" data-testid="rj-dialog">
        <DialogHeader>
          <DialogTitle>{initial ? "Ubah Jurnal Berulang" : "Buat Jurnal Berulang"}</DialogTitle>
          <DialogDescription>
            Diposting otomatis sesuai jadwal atas nama Anda, setelah disetujui orang lain. Mengubah isinya perlu persetujuan lagi.
          </DialogDescription>
        </DialogHeader>
        <div className="space-y-3">
          <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
            <div className="space-y-1.5">
              <Label htmlFor="rj-name">Nama</Label>
              <Input id="rj-name" value={form.name} onChange={(e) => set("name")(e.target.value)}
                placeholder="mis. Sewa toko Senopati" data-testid="rj-name" />
            </div>
            <div className="space-y-1.5">
              <Label htmlFor="rj-desc">Keterangan</Label>
              <Input id="rj-desc" value={form.description} onChange={(e) => set("description")(e.target.value)}
                data-testid="rj-description" />
            </div>
          </div>
          <div className="grid grid-cols-2 sm:grid-cols-4 gap-3">
            <div className="space-y-1.5">
              <Label htmlFor="rj-freq">Frekuensi</Label>
              <SimpleSelect id="rj-freq" value={form.frequency} onValueChange={set("frequency")} options={FREQ_OPTIONS}
                testId="rj-frequency" />
            </div>
            <div className="space-y-1.5">
              <Label htmlFor="rj-day">Tanggal posting</Label>
              <SimpleSelect id="rj-day" value={form.day} onValueChange={set("day")} options={DAY_OPTIONS} testId="rj-day" />
            </div>
            <div className="space-y-1.5">
              <Label htmlFor="rj-start">Mulai</Label>
              <Input id="rj-start" type="date" value={form.start_date} onChange={(e) => set("start_date")(e.target.value)}
                data-testid="rj-start" />
            </div>
            <div className="space-y-1.5">
              <Label htmlFor="rj-end">Sampai (opsional)</Label>
              <Input id="rj-end" type="date" value={form.end_date} onChange={(e) => set("end_date")(e.target.value)}
                data-testid="rj-end" />
            </div>
          </div>
          <div className="grid grid-cols-2 sm:grid-cols-4 gap-3">
            <div className="space-y-1.5">
              <Label htmlFor="rj-max">Maks. posting</Label>
              <Input id="rj-max" type="number" min="0" inputMode="numeric" value={form.max_runs}
                onChange={(e) => set("max_runs")(e.target.value)} placeholder="tanpa batas" data-testid="rj-max-runs" />
            </div>
            <div className="space-y-1.5 col-span-1 sm:col-span-2">
              <Label htmlFor="rj-outlet">Toko (opsional)</Label>
              <SimpleSelect id="rj-outlet" value={form.outlet_id} onValueChange={set("outlet_id")} testId="rj-outlet"
                options={[{ value: "", label: "Tingkat Group" }, ...outlets.map((o) => ({ value: o.id, label: o.name }))]} />
            </div>
          </div>
          <div className="space-y-2" data-testid="rj-lines">
            <Label>Baris jurnal</Label>
            {form.lines.map((l, i) => (
              <div key={i} className="grid grid-cols-[1fr_100px_100px_auto] sm:grid-cols-[1fr_120px_120px_1fr_auto] gap-2 items-center">
                <SimpleSelect value={l.coa_id} onValueChange={(v) => setLine(i, "coa_id", v)}
                  options={[{ value: "", label: "— pilih akun —" }, ...coas.map(coaOption)]}
                  ariaLabel={`Akun baris ${i + 1}`} testId={`rj-line-coa-${i}`} />
                <Input type="number" min="0" inputMode="numeric" placeholder="Debit" value={l.dr}
                  onChange={(e) => setLine(i, "dr", e.target.value)} className="text-right tabular-nums"
                  aria-label={`Debit baris ${i + 1}`} data-testid={`rj-line-dr-${i}`} />
                <Input type="number" min="0" inputMode="numeric" placeholder="Kredit" value={l.cr}
                  onChange={(e) => setLine(i, "cr", e.target.value)} className="text-right tabular-nums"
                  aria-label={`Kredit baris ${i + 1}`} data-testid={`rj-line-cr-${i}`} />
                <Input value={l.memo} onChange={(e) => setLine(i, "memo", e.target.value)} placeholder="Memo"
                  className="hidden sm:block" aria-label={`Memo baris ${i + 1}`} data-testid={`rj-line-memo-${i}`} />
                <Button variant="ghost" size="icon-sm" disabled={form.lines.length <= 2}
                  onClick={() => setForm((f) => ({ ...f, lines: f.lines.filter((_, j) => j !== i) }))}
                  aria-label={`Hapus baris ${i + 1}`} data-testid={`rj-line-remove-${i}`}>
                  <Trash2 className="h-3.5 w-3.5" />
                </Button>
              </div>
            ))}
            <div className="flex items-center justify-between gap-2 flex-wrap">
              <Button variant="outline" size="sm" onClick={() => setForm((f) => ({ ...f, lines: [...f.lines, blankLine()] }))}
                data-testid="rj-add-line">
                <Plus className="h-4 w-4" />Tambah baris
              </Button>
              <span className={balanced ? "text-sm" : "text-sm text-amber-800 dark:text-amber-400"} data-testid="rj-balance">
                Debit <span className="font-semibold tabular-nums">{fmtRp(dr)}</span> · Kredit{" "}
                <span className="font-semibold tabular-nums">{fmtRp(cr)}</span>
              </span>
            </div>
          </div>
          <div className="flex items-start gap-2">
            <Checkbox id="rj-auto-reverse" checked={!!form.auto_reverse}
              onCheckedChange={(v) => set("auto_reverse")(v === true)} data-testid="rj-auto-reverse" />
            <div className="space-y-0.5">
              <Label htmlFor="rj-auto-reverse" className="text-sm font-medium">Jurnal pembalik otomatis</Label>
              <p className="text-xs text-muted-foreground">Untuk akrual: tiap posting dibalik tanggal 1 bulan berikutnya.</p>
            </div>
          </div>
        </div>
        <DialogFooter>
          <Button variant="outline" onClick={() => onOpenChange(false)}>Batal</Button>
          <Button onClick={save} disabled={saving} data-testid="rj-save">Simpan</Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}

export default function RecurringJournals() {
  const { user } = useAuth();
  const navigate = useNavigate();
  const canManage = permitted(user, "finance.journal_entry.create");
  const canPost = permitted(user, "finance.journal_entry.post");
  const [rows, setRows] = useState([]);
  const [loading, setLoading] = useState(true);
  const [dialog, setDialog] = useState({ open: false, initial: null });

  const load = useCallback(async () => {
    setLoading(true);
    try { setRows(unwrap(await api.get("/finance/recurring-journals", { scope: false }))?.items || []); }
    catch (e) { toast.error(errMsg(e, "Gagal memuat jurnal berulang")); }
    finally { setLoading(false); }
  }, []);
  useEffect(() => { load(); }, [load]);

  const act = useCallback(async (row, action) => {
    if (action === "run" || action === "delete") {
      const ok = await confirmDialog(action === "run"
        ? { title: `Posting ${row.name} sekarang?`, description: `Jadwal ${fmtDate(row.next_run_date)} — ${fmtRp(row.amount)}`, confirmText: "Posting" }
        : { title: `Hapus ${row.name}?`, description: "Jurnal yang sudah terposting tetap ada.", confirmText: "Hapus", destructive: true });
      if (!ok) return;
    }
    try {
      if (action === "delete") await api.delete(`/finance/recurring-journals/${row.id}`);
      else {
        const res = unwrap(await api.post(`/finance/recurring-journals/${row.id}/${action}`));
        if (action === "run") toast.success(`${res.doc_no} diposting (${fmtDate(res.date)})`);
      }
      if (action !== "run") toast.success({ pause: "Dijeda", resume: "Dilanjutkan", delete: "Dihapus" }[action]);
      load();
    } catch (e) { toast.error(errMsg(e, "Gagal memproses")); }
  }, [load]);

  const decide = useCallback(async (row, approve) => {
    const body = { rev: row.content_rev };
    if (approve) {
      const ok = await confirmDialog({
        title: `Setujui jurnal berulang ${row.name}?`, destructive: false, confirmText: "Setujui", testId: "rj-approve-dialog",
        description: [
          `${fmtRp(row.amount)} · ${row.frequency_label}, ${dayLabel(row.day)}${row.max_runs ? ` · maks. ${row.max_runs}×` : ""} · dibuat ${row.created_by_name || "—"}`,
          "", journalLinesText(row.lines), "",
          "Setelah disetujui, jurnal ini diposting otomatis tiap jadwal tanpa ditanya lagi.",
        ].join("\n"),
      });
      if (!ok) return;
    } else {
      body.reason = await promptDialog({ title: `Tolak jurnal berulang ${row.name}?`, label: "Alasan", required: true, multiline: true,
        destructive: true, confirmText: "Tolak", testId: "rj-reject-dialog",
        description: "Tidak diposting lagi sampai pembuatnya memperbaiki dan orang lain menyetujuinya." });
      if (body.reason == null) return;
    }
    try {
      await api.post(`/finance/recurring-journals/${row.id}/${approve ? "approve" : "reject"}`, body);
      toast.success(approve ? `${row.name} disetujui` : `${row.name} ditolak`);
    } catch (e) { toast.error(errMsg(e, "Gagal memproses")); }
    load();
  }, [load]);

  // Penyusun (pembuat/penyunting) tidak menyetujui templatnya sendiri — sama dengan server.
  const isMaker = useCallback((r) => r.created_by === user?.id || (r.edited_by || []).includes(user?.id), [user?.id]);
  const waiting = rows.filter((r) => ["pending", "legacy"].includes(r.approval_status));
  const held = rows.filter((r) => r.held).length;

  const columns = useMemo(() => [
    { key: "name", label: "Nama", primary: true, sortable: true,
      render: (r) => (
        <div className="max-w-[280px]">
          <div className="truncate">{r.name}</div>
          {r.approval_status === "rejected"
            ? <div className="text-xs text-red-700 dark:text-red-400 truncate" title={r.rejected_reason}>Ditolak: {r.rejected_reason}</div>
            : r.held
            ? <div className="text-xs text-amber-800 dark:text-amber-400">Tertahan sejak {fmtDate(r.next_run_date)} — menunggu persetujuan</div>
            : r.last_error
            ? <div className="text-xs text-red-700 dark:text-red-400 truncate" title={r.last_error}>Gagal: {r.last_error}</div>
            : r.description && <div className="text-xs text-muted-foreground truncate">{r.description}</div>}
        </div>
      ) },
    { key: "frequency", label: "Jadwal", hideOnMobile: true,
      render: (r) => `${r.frequency_label} · ${dayLabel(r.day)}${r.auto_reverse ? " · dibalik" : ""}` },
    { key: "next_run_date", label: "Posting berikutnya", sortable: true,
      render: (r) => (r.status === "ended" ? "—" : fmtDate(r.next_run_date)) },
    { key: "run_count", label: "Terposting", numeric: true, hideOnMobile: true,
      render: (r) => `${r.run_count || 0}${r.max_runs ? `/${r.max_runs}` : ""}` },
    { key: "amount", label: "Nominal", numeric: true, sortable: true, render: (r) => fmtRp(r.amount) },
    { key: "status", label: "Status", render: (r) => <StatusPill status={r.status} label={STATUS_LABEL[r.status]} /> },
    { key: "approval_status", label: "Persetujuan",
      render: (r) => {
        const [st, label] = APPROVAL[r.approval_status] || APPROVAL.pending;
        return <span data-testid={`rj-approval-${r.id}`}><StatusPill status={st} label={label} /></span>;
      } },
  ], []);

  const rowAction = (r) => {
    const undecided = ["pending", "legacy"].includes(r.approval_status);
    const canApprove = canPost && undecided && r.status !== "ended" && (!isMaker(r) || hasSodOverride(user));
    const canRun = canManage && r.status === "active" && RUNNABLE.includes(r.approval_status);
    const run = { label: "Posting sekarang", icon: Play, testId: `rj-run-${r.id}` };
    return (
    <RowActions
      testId={`rj-actions-${r.id}`}
      primary={canApprove ? { label: "Setujui", icon: Check, onClick: () => decide(r, true), testId: `rj-approve-${r.id}` }
        : canRun ? { ...run, onClick: () => act(r, "run") } : null}
      items={[
        { ...run, hidden: !(canApprove && canRun), onSelect: () => act(r, "run") },
        { label: "Tolak", icon: X, destructive: true, hidden: !(canPost && undecided), onSelect: () => decide(r, false),
          testId: `rj-reject-${r.id}` },
        { label: "Ubah", icon: Pencil, hidden: !canManage, onSelect: () => setDialog({ open: true, initial: r }),
          testId: `rj-edit-${r.id}` },
        { label: "Jeda", icon: Pause, hidden: !canManage || r.status !== "active", onSelect: () => act(r, "pause"),
          testId: `rj-pause-${r.id}` },
        { label: "Lanjutkan", icon: Play, hidden: !canManage || r.status !== "paused", onSelect: () => act(r, "resume"),
          testId: `rj-resume-${r.id}` },
        { label: "Jurnal terakhir", icon: BookOpen, hidden: !r.last_je_id,
          onSelect: () => navigate(`/finance/journals/${r.last_je_id}`), testId: `rj-last-je-${r.id}` },
        { label: "Hapus", icon: Trash2, destructive: true, hidden: !canManage, onSelect: () => act(r, "delete"),
          testId: `rj-delete-${r.id}` },
      ]}
    />
    );
  };

  return (
    <div className="space-y-3 lg:space-y-4" data-testid="recurring-journals-page">
      <Button variant="ghost" size="sm" className="-ml-2" asChild data-testid="rj-back">
        <Link to="/finance/journals"><ArrowLeft className="h-4 w-4" />Jurnal</Link>
      </Button>
      <PageHeader
        icon={Repeat}
        title="Jurnal Berulang"
        subtitle="Sewa, amortisasi, langganan & akrual rutin — diposting otomatis sesuai jadwal setelah disetujui orang kedua."
        actions={canManage ? (
          <Button onClick={() => setDialog({ open: true, initial: null })} data-testid="rj-new">
            <Plus className="h-4 w-4" />Buat Jurnal Berulang
          </Button>
        ) : null}
      />
      {!loading && waiting.length > 0 && (
        <p className="text-sm text-amber-800 dark:text-amber-400" data-testid="rj-waiting-note">
          {waiting.length} jurnal berulang perlu diperiksa orang kedua{held ? ` — ${held} sudah lewat jadwal dan tertahan` : ""}.
          {" "}Pembuat dan pengubahnya tidak bisa menyetujui sendiri.
        </p>
      )}
      <div className="glass-card overflow-hidden" data-testid="rj-card">
        <DataTable
          columns={columns} rows={rows} loading={loading} rowTestIdPrefix="rj" rowAction={rowAction}
          defaultSort={{ key: "next_run_date", dir: "asc" }}
          renderExpanded={(r) => (
            <div className="px-4 py-3 text-sm space-y-1" data-testid={`rj-detail-${r.id}`}>
              <JournalLines lines={r.lines} testId={`rj-lines-${r.id}`} />
              <div className="text-xs text-muted-foreground pt-1">
                Mulai {fmtDate(r.start_date)}{r.end_date ? ` s.d. ${fmtDate(r.end_date)}` : ""} · dibuat {r.created_by_name}
                {r.approved_by_name ? ` · disetujui ${r.approved_by_name} ${fmtDate(r.approved_at)}` : ""}
                {r.last_je_doc_no && <> · terakhir <Link className="underline" to={`/finance/journals/${r.last_je_id}`}>{r.last_je_doc_no}</Link></>}
              </div>
            </div>
          )}
          empty={<EmptyState icon={Repeat} title="Belum ada jurnal berulang"
            description="Buat template untuk sewa, amortisasi atau langganan — tidak perlu input jurnal yang sama tiap bulan." />}
        />
      </div>
      <TemplateDialog open={dialog.open} initial={dialog.initial} onOpenChange={(o) => setDialog((d) => ({ ...d, open: o }))}
        onSaved={load} />
    </div>
  );
}
