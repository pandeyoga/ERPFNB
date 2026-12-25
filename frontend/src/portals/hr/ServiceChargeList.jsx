/** Service Charge — HR memeriksa hari kerja & menghitung (tab Compensation); manajer keuangan yang bukan penghitungnya
 *  menyetujui/menolak & membukukan (Keuangan › Uang Karyawan). Komponen yang sama, tombolnya menurut izin. */
import { useEffect, useMemo, useState, useCallback } from "react";
import { useSearchParams } from "react-router-dom";
import { Receipt, Calculator, ArrowUpCircle, CalendarCheck, CheckCircle2, XCircle } from "lucide-react";
import { InlineHelp } from "@/components/shared/InlineHelp";
import PageHeader from "@/components/shared/PageHeader";
import CompactStatCard from "@/components/shared/CompactStatCard";
import api, { unwrap, unwrapError } from "@/lib/api";
import { Button } from "@/components/ui/button";
import AsyncButton from "@/components/shared/AsyncButton";
import { Input } from "@/components/ui/input";
import { QtyInput } from "@/components/shared/NumberInput";
import { Label } from "@/components/ui/label";
import { Textarea } from "@/components/ui/textarea";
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
import { STAFF_PAY_EFFECT, confirmApprove } from "@/components/shared/approvalDecision";
import { confirmDialog, promptDialog } from "@/components/shared/confirmDialog";
import { fmtQty, fmtRp, periodJakarta, periodLabel, fmtPct } from "@/lib/format";
import { toast } from "sonner";
import { useAuth } from "@/lib/auth";
import useOutletScope from "@/hooks/useOutletScope";
import WorkdaysDialog from "./WorkdaysDialog";

const errOf = (e) => e?.response?.data?.errors?.[0] || {};

const tell = (title, description) => confirmDialog({ title, description, destructive: false, confirmText: "Mengerti", cancelText: null, testId: "staff-pay-held" });
const capital = (s) => `${s[0].toUpperCase()}${s.slice(1)}`;

/** Yang perlu diketahui sebelum diposting: payroll-nya sudah lewat, atau bulannya belum lengkap. */
const aheadOf = (doc) => doc?.post_blocked || (doc?.post_warnings || []).join(" ") || null;

/** Keadaan terbaru; yang ditahan (mis. penjualannya berubah sesudah dihitung) disebut sebabnya, tanpa pilihan lanjut. → null = ditahan. */
async function freshUnlessHeld(base, id, title) {
  const doc = unwrap(await api.get(`${base}/${id}`)) || {};
  if (!doc.approve_blocked) return doc;
  await tell(title, doc.approve_blocked);
  return null;
}

/** Sesudah dihitung: payroll bulan itu sudah lewat → harus dibaca dulu; bulan belum lengkap → ikut di kabar berhasilnya. */
export async function tellCalculated(doc, name) {
  if (doc?.post_blocked) return tell(`${capital(name)} dihitung, tetapi payroll-nya sudah lewat`, doc.post_blocked);
  const ahead = aheadOf(doc);
  return toast.success(`${capital(name)} dihitung`, ahead ? { description: ahead, duration: 10000 } : undefined);
}

/** Posting selalu ditanya dulu (jurnal + ikut payroll). M-363: bulan belum selesai → server menolak 409 berisi alasannya;
 *  hanya diulang bila pengguna memilih "Tetap posting" (dicatat server). Penjualan yang berubah atau sedang dibuka kembali tidak
 *  punya pilihan itu: disebut `freshUnlessHeld`, menunggu dihitung ulang. false = tidak jadi. */
export async function postWithConfirm(base, id) {
  const sc = base.endsWith("service-charges");
  const doc = await freshUnlessHeld(base, id, "Belum bisa diposting");
  if (!doc) return false;
  if (doc.post_blocked) { await tell("Tidak bisa diposting", doc.post_blocked); return false; }
  if (!(await confirmDialog({
    title: "Posting ke jurnal?",
    description: sc
      ? "Jurnal dibuat dan porsi karyawan ikut payroll bulan ini. Masih bisa dibatalkan selama payroll-nya belum disetujui."
      : "Jurnal dibuat dan insentif ikut payroll bulan ini. Masih bisa dibatalkan selama payroll-nya belum disetujui.",
    confirmText: "Posting", destructive: false, testId: "hr-post-confirm",
  }))) return false;
  try {
    await api.post(`${base}/${id}/post`);
  } catch (e) {
    if (!["SERVICE_CHARGE_INCOMPLETE", "INCENTIVE_INCOMPLETE"].includes(errOf(e).code)) throw e;
    if (!(await confirmDialog({
      title: sc ? "Service charge belum lengkap" : "Insentif belum lengkap", description: errOf(e).message, destructive: true,
      confirmText: "Tetap posting", cancelText: "Kembali", testId: "hr-sc-incomplete",
    }))) return false;
    await api.post(`${base}/${id}/post`, { confirm_incomplete: true });
  }
  return true;
}

/** Status uang karyawan hitungan HR: "calculated" = menunggu manajer keuangan. Tanpa penerima: service charge ditahan sampai
 *  tokonya punya karyawan (M-364); insentif berarti targetnya tidak tercapai. */
export function StaffPayStatus({ item }) {
  if (["calculated", "approved"].includes(item.status) && !item.allocations?.length) {
    return item.scheme_id ? <StatusPill status="closed" label="Tidak ada insentif" /> : <StatusPill status="warn" label="Ditahan" />;
  }
  return <StatusPill status={item.status} label={item.status === "calculated" ? "Menunggu persetujuan" : undefined} />;
}

/** Ringkasan lalu setujui. → true bila jadi. `name` = "service charge" | "insentif". */
async function approveStaffPay(base, item, name, outletName) {
  const doc = await freshUnlessHeld(base, item.id, "Belum bisa disetujui");
  if (!doc) return false;
  if (!(await confirmApprove({
    label: name, title: [item.doc_no, item.scheme_name].filter(Boolean).join(" · "), outlet: outletName,
    amount: item.distributable ?? item.total_amount, amountLabel: "Untuk karyawan",
    summary: `${periodLabel(item.period)}, ${item.allocations?.length || 0} orang`,
    effect: doc.post_blocked ? null : STAFF_PAY_EFFECT, warning: aheadOf(doc),
  }))) return false;
  await api.post(`${base}/${item.id}/approve`);
  toast.success("Disetujui, siap diposting");
  return true;
}

/** Kembalikan ke HR beserta alasannya. → true bila jadi. */
async function rejectStaffPay(base, item, name) {
  const reason = await promptDialog({
    title: `Tolak ${name}?`, label: "Alasan penolakan", multiline: true, minLength: 5, destructive: true, testId: "staff-pay-reject-dialog",
    description: "HR menerima alasannya, membetulkan, lalu menghitung ulang.", confirmText: "Tolak", cancelText: "Kembali",
  });
  if (!reason) return false;
  await api.post(`${base}/${item.id}/reject`, { reason });
  toast.success("Ditolak dan dikembalikan ke HR");
  return true;
}

/** Kotak catatan di dialog detail: mengapa ditahan atau ditolak, apa yang menunggu di depan, dan mengapa dibatalkan. */
export function StaffPayNotes({ data, testPrefix }) {
  const notes = [
    ["held", data.approve_blocked],
    ["rejected", data.reject_reason && `Ditolak keuangan: ${data.reject_reason}. Betulkan, lalu hitung ulang.`],
    ["blocked", data.post_blocked],
    ...(data.post_blocked ? [] : data.post_warnings || []).map((w, i) => [`warning-${i}`, w]),
    ["confirmed", data.status !== "cancelled" && data.incomplete_confirm
      && `Diposting dengan sadar walau belum lengkap: ${data.incomplete_confirm.reasons.join(" ")}`],
    ["cancelled", data.cancel_reason && `Dibatalkan sesudah diposting: ${data.cancel_reason}`],
    ["manual", data.pct_manual && "Persen potongan diubah tangan, tidak mengikuti aturan admin."],
  ].filter(([, text]) => text);
  if (!notes.length) return null;
  return (
    <div className="rounded-lg border border-amber-500/40 bg-amber-500/10 p-3 text-xs text-amber-800 dark:text-amber-400 space-y-1"
      data-testid={`${testPrefix}-notes`}>
      {notes.map(([id, text]) => <p key={id} data-testid={`${testPrefix}-${id}`}>{text}</p>)}
    </div>
  );
}

/** Tombol keputusan di dialog detail. Penghitungnya tidak memutus hitungannya sendiri (server menolak juga). */
export function StaffPayActions({ base, item, name, outletName, blocked, onDone, testPrefix }) {
  const { user, can } = useAuth();
  const [busy, setBusy] = useState(false);
  if (!item || !can("finance.staff_pay.approve") || !["calculated", "approved"].includes(item.status)) return null;
  if (item.calculated_by === user?.id) {
    return <span className="text-xs text-muted-foreground self-center" data-testid={`${testPrefix}-other`}>Anda yang menghitung, jadi harus diputuskan orang lain.</span>;
  }
  const run = (fn) => async () => {
    setBusy(true);
    try { if (await fn()) await onDone(); } catch (e) { toast.error(unwrapError(e)); } finally { setBusy(false); }
  };
  return item.status === "calculated" ? (
    <>
      <Button variant="outline" className="text-destructive hover:text-destructive" disabled={busy}
        onClick={run(() => rejectStaffPay(base, item, name))} data-testid={`${testPrefix}-reject`}><XCircle /> Tolak</Button>
      <Button disabled={busy || !!blocked} title={blocked || undefined}
        onClick={run(() => approveStaffPay(base, item, name, outletName))} data-testid={`${testPrefix}-approve`}><CheckCircle2 /> Setujui</Button>
    </>
  ) : (
    <Button disabled={busy || !!blocked} title={blocked || undefined}
      onClick={run(async () => (await postWithConfirm(base, item.id)) && !!toast.success("Diposting ke jurnal"))}
      data-testid={`${testPrefix}-post`}><ArrowUpCircle /> Posting ke Jurnal</Button>
  );
}

/** Batalkan yang sudah diposting (M-363, M-462): alasan wajib. `effect` = kalimat pertama tentang akibatnya. */
export function StaffPayCancel({ base, item, name, effect, placeholder, onDone, testPrefix }) {
  const { can } = useAuth();
  const [busy, setBusy] = useState(false);
  if (item?.status !== "posted" || !(can("finance.staff_pay.approve") || can("hr.service_charge.post"))) return null;
  const cancel = async () => {
    setBusy(true);
    try {
      const reason = await promptDialog({
        title: `Batalkan ${name}?`, label: "Alasan pembatalan", multiline: true, minLength: 5, destructive: true,
        description: `${effect} Sesudah itu bulan ini bisa dihitung ulang. Tidak bisa bila payroll-nya sudah disetujui.`,
        placeholder, confirmText: `Batalkan ${name}`, cancelText: "Kembali", testId: `${testPrefix}-cancel-dialog`,
      });
      if (!reason) return;
      await api.post(`${base}/${item.id}/cancel`, { reason });
      toast.success(`${capital(name)} dibatalkan dan bisa dihitung ulang`);
      await onDone();
    } catch (e) {
      toast.error(unwrapError(e));
    } finally {
      setBusy(false);
    }
  };
  return (
    <Button variant="destructive" onClick={cancel} disabled={busy} data-testid={`${testPrefix}-detail-cancel`}>
      {busy ? "Membatalkan…" : "Batalkan"}
    </Button>
  );
}

export default function ServiceChargeList() {
  const { can } = useAuth();
  const [searchParams, setSearchParams] = useSearchParams();
  const [items, setItems] = useState([]);
  const [loading, setLoading] = useState(true);
  const [showCalc, setShowCalc] = useState(false);
  const [detailId, setDetailId] = useState(null);
  const [workdays, setWorkdays] = useState(null);          // { period, outletId } = dialog hari kerja terbuka
  const [periodFilter, setPeriodFilter] = useState("");
  // Bug fix 2026-05-26: useOutletScope was imported but never invoked → `outlets`
  // was an undefined identifier causing ReferenceError that crashed the entire
  // HR portal (ErrorBoundary). Destructure `scopedOutlets` aliased as `outlets`.
  const { scopedOutlets: outlets } = useOutletScope("", { form: true }); // dropdown form: semua toko dalam akses

  const outletMap = useMemo(
    () => Object.fromEntries((outlets || []).map(o => [o.id, o])),
    [outlets],
  );

  const canCalc = can("hr.service_charge.calculate");
  const canDecide = can("finance.staff_pay.approve");

  // ?new=1 = formulir hitung; ?workdays=<toko>&period= = lembar hari kerja (tautan notifikasi)
  useEffect(() => {
    const store = searchParams.get("workdays");
    if (!canCalc || (searchParams.get("new") !== "1" && !store)) return;
    if (store) setWorkdays({ outletId: store, period: searchParams.get("period") || "" });
    else setShowCalc(true);
    const next = new URLSearchParams(searchParams);
    ["new", "workdays", "period"].forEach((k) => next.delete(k));
    setSearchParams(next, { replace: true });
  }, [searchParams, setSearchParams, canCalc]);

  const load = useCallback(async () => {
    setLoading(true);
    try {
      const r = await api.get("/hr/service-charges", { params: { period: periodFilter || undefined, per_page: 50 } });
      setItems(unwrap(r) || []);
    } finally {
      setLoading(false);
    }
  }, [periodFilter]);
  useEffect(() => { load(); }, [load]);

  const calcBtn = canCalc && (
    <>
      <Button variant="outline" onClick={() => setWorkdays({ period: periodFilter })} data-testid="hr-sc-workdays-btn">
        <CalendarCheck /> Hari Kerja
      </Button>
      <Button onClick={() => setShowCalc(true)} data-testid="hr-sc-calc-btn">
        <Calculator /> Hitung Service Charge
      </Button>
    </>
  );

  return (
    <div className="space-y-3 lg:space-y-4" data-testid="hr-service-charge-page">
      <PageHeader icon={Receipt} title="Service Charge"
          subtitle={canDecide && !canCalc ? "Hitungan HR yang menunggu persetujuan dan pembukuan" : "Dibagi ke karyawan toko menurut hari kerjanya"}
          actions={calcBtn || undefined} />
      <div className="flex items-center justify-between flex-wrap gap-3">
        <div className="flex items-center gap-2">
          <Label htmlFor="hr-sc-period-filter" className="text-xs md:text-sm font-medium text-muted-foreground">Periode</Label>
          <Input id="hr-sc-period-filter" type="month" value={periodFilter}
                  onChange={(e) => setPeriodFilter(e.target.value)}
                  className="w-44"
                  data-testid="hr-sc-period-filter" />
          {periodFilter && (
            <Button size="sm" variant="ghost" onClick={() => setPeriodFilter("")} data-testid="hr-sc-period-reset">Reset</Button>
          )}
          <InlineHelp id="hr-service-charge-list" size="sm" />
        </div>
      </div>

      <div className="glass-card" data-testid="hr-sc-table-card">
        <DataTable
          columns={[
            { key: "period", label: "Periode", primary: true, sortable: true, render: it => <span className="font-mono">{it.period}</span> },
            { key: "outlet", label: "Outlet", render: it => outletMap[it.outlet_id]?.name || it.outlet_id?.slice(0, 8) },
            { key: "gross_service", label: "Service Charge", numeric: true, sortable: true, render: it => <span className="whitespace-nowrap">{fmtRp(it.gross_service)}</span> },
            { key: "lb_ld", label: "L&B / L&D", numeric: true, render: it => <span className="text-xs whitespace-nowrap">{fmtRp(it.lb_amount)} / {fmtRp(it.ld_amount)}</span> },
            { key: "distributable", label: "Untuk Karyawan", numeric: true, sortable: true, render: it => <span className="font-semibold whitespace-nowrap">{fmtRp(it.distributable)}</span> },
            { key: "status", label: "Status", align: "center", sortable: true, render: it => <StaffPayStatus item={it} /> },
          ]}
          rows={items}
          loading={loading}
          defaultSort={{ key: "period", dir: "desc" }}
          onRowClick={(it) => setDetailId(it.id)}
          empty={<EmptyState icon={Receipt} title="Belum ada data service charge"
            description={canCalc ? "Periksa Hari Kerja kiriman toko, lalu tekan Hitung Service Charge." : "Hitungan HR yang menunggu persetujuan muncul di sini."} />}
          rowAction={(it) => (
            <WorkflowButton base="/hr/service-charges" item={it} name="service charge" outletName={outletMap[it.outlet_id]?.name}
              testPrefix="hr-sc" onDone={load} />
          )}
          rowTestIdPrefix="hr-sc-row"
        />
      </div>

      <CalculateDialog
        open={showCalc}
        onOpenChange={setShowCalc}
        outlets={outlets}
        onWorkdays={(at) => { setShowCalc(false); setWorkdays(at); }}
        onCalculated={async () => { setShowCalc(false); await load(); }}
      />
      <WorkdaysDialog start={workdays} onClose={() => setWorkdays(null)} />
      <DetailDialog
        scId={detailId}
        open={!!detailId}
        outlets={outlets}
        onOpenChange={(v) => !v && setDetailId(null)}
        onChanged={load}
        onPosted={async () => { setDetailId(null); await load(); }}
      />
    </div>
  );
}

const POLICY_SOURCE = { outlet: "aturan toko ini", brand: "aturan brand", group: "aturan Group", default: "bawaan sistem" };
const pctText = (v) => fmtPct(Number(v || 0) * 100, 2);

/** Potongan yang berlaku + asalnya; keduanya bisa berasal dari aturan yang berbeda (toko → brand → Group → bawaan). */
function policyText({ lb_pct: lb, ld_pct: ld, source, sources }) {
  const [a, b] = [sources?.lb_pct || source, sources?.ld_pct || source].map((s) => POLICY_SOURCE[s] || POLICY_SOURCE.default);
  if (a !== b) return `Berlaku: L&B ${pctText(lb)} dari ${a}, L&D ${pctText(ld)} dari ${b}.`;
  const none = a === POLICY_SOURCE.default ? " (belum ada aturan di Admin › Configuration › Service Charge)" : "";
  return `Berlaku: L&B ${pctText(lb)}, L&D ${pctText(ld)} — dari ${a}${none}.`;
}

/** Keadaan hari kerja toko terpilih: belum siap → sebab & tombol membukanya, supaya tidak baru tahu saat ditolak. */
function WorkdaysReady({ sheet, onOpen }) {
  if (!sheet?.rows) return null;
  const blank = sheet.rows.filter((r) => r.days == null).map((r) => r.employee_name);
  const ready = sheet.status === "submitted" && !blank.length;
  const text = ready ? `Hari kerja sudah dikirim: ${sheet.rows.length} orang, ${fmtQty(sheet.total_days)} hari.`
    : !sheet.rows.length ? "Toko ini belum punya karyawan. Service charge-nya bisa dihitung, tetapi ditahan sampai karyawannya diisi."
    : blank.length ? `Hari kerja belum diisi untuk ${blank.slice(0, 5).join(", ")}${blank.length > 5 ? `, dan ${blank.length - 5} lainnya` : ""}.`
    : "Hari kerja sudah diisi tetapi belum dikirim manajer toko.";
  return (
    <div className="flex items-start justify-between gap-2" data-testid="hr-sc-workdays-state">
      <p className={ready ? "text-xs text-muted-foreground" : "text-xs text-amber-800 dark:text-amber-400"}>{text}</p>
      {sheet.rows.length > 0 && <Button size="sm" variant="outline" onClick={onOpen} data-testid="hr-sc-workdays-open">Buka</Button>}
    </div>
  );
}

function CalculateDialog({ open, onOpenChange, outlets, onCalculated, onWorkdays }) {
  // lb_pct/ld_pct null = ikut aturan admin (M-383); hanya angka yang diubah tangan yang dikirim
  const [form, setForm] = useState({ period: periodJakarta(), outlet_id: "", lb_pct: null, ld_pct: null, notes: "" });
  const [policy, setPolicy] = useState(null);
  const [sheet, setSheet] = useState(null);
  const [submitting, setSubmitting] = useState(false);
  const { period, outlet_id: outletId } = form;

  useEffect(() => {
    setPolicy(null); setSheet(null);
    setForm((f) => ({ ...f, lb_pct: null, ld_pct: null }));
    if (!open || !outletId || !period) return undefined;
    let off = false;
    api.get("/hr/service-charges/policy", { params: { outlet_id: outletId, period }, scope: false })
      .then((r) => { if (!off) setPolicy(unwrap(r)); })
      .catch(() => { /* angka tetap mengikuti aturan di server */ });
    api.get("/hr/workdays", { params: { outlet_id: outletId, period }, scope: false })
      .then((r) => { if (!off) setSheet(unwrap(r)); })
      .catch(() => { /* server tetap menolak menghitung bila hari kerjanya belum siap */ });
    return () => { off = true; };
  }, [open, outletId, period]);

  const shown = (k) => (form[k] ?? policy?.[k] ?? "");
  const changed = (k) => (form[k] === null || form[k] === "" || Number(form[k]) === policy?.[k] ? undefined : Number(form[k]));
  const manual = changed("lb_pct") !== undefined || changed("ld_pct") !== undefined;
  const origin = !outletId ? "Pilih outlet untuk melihat potongan yang berlaku."
    : !policy ? "Potongan mengikuti aturan yang diatur admin."
    : `${policyText(policy)}${manual ? " Anda mengubahnya untuk hitungan ini saja." : ""}`;

  const handleSubmit = async () => {
    if (!form.outlet_id) return toast.error("Pilih outlet");
    setSubmitting(true);
    try {
      const res = await api.post("/hr/service-charges/calculate", {
        period: form.period,
        outlet_id: form.outlet_id,
        lb_pct: changed("lb_pct"),
        ld_pct: changed("ld_pct"),
        notes: form.notes || undefined,
      });
      await onCalculated();
      await tellCalculated(unwrap(res), "service charge");
    } catch (e) {
      toast.error(unwrapError(e));
    } finally {
      setSubmitting(false);
    }
  };

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="max-w-md" data-testid="hr-sc-calc-dialog">
        <DialogHeader>
          <DialogTitle>Hitung Service Charge</DialogTitle>
          <DialogDescription>
            Diambil dari penjualan harian yang sudah divalidasi Finance untuk toko & bulan ini.
          </DialogDescription>
        </DialogHeader>
        <div className="space-y-3">
          <div className="space-y-1">
            <Label htmlFor="hr-sc-period">Periode *</Label>
            <Input id="hr-sc-period" type="month" value={form.period}
                    onChange={(e) => setForm(f => ({ ...f, period: e.target.value }))}
                    data-testid="hr-sc-period" />
          </div>
          <div className="space-y-1">
            <Label htmlFor="hr-sc-outlet">Outlet *</Label>
            <Select value={form.outlet_id} onValueChange={(v) => setForm(f => ({ ...f, outlet_id: v }))}>
              <SelectTrigger id="hr-sc-outlet" data-testid="hr-sc-outlet"><SelectValue placeholder="Pilih outlet" /></SelectTrigger>
              <SelectContent>
                {outlets.map(o => (<SelectItem key={o.id} value={o.id}>{o.name}</SelectItem>))}
              </SelectContent>
            </Select>
            <WorkdaysReady sheet={sheet} onOpen={() => onWorkdays({ period, outletId })} />
          </div>
          <div className="grid grid-cols-2 gap-3">
            <div className="space-y-1">
              <Label htmlFor="hr-sc-lb">L&amp;B % (0.05 = 5%)</Label>
              <QtyInput decimals={4} placeholder="0" id="hr-sc-lb" value={shown("lb_pct")}
                      onValueChange={(v) => setForm(f => ({ ...f, lb_pct: v }))}
                      data-testid="hr-sc-lb" />
            </div>
            <div className="space-y-1">
              <Label htmlFor="hr-sc-ld">L&amp;D %</Label>
              <QtyInput decimals={4} placeholder="0" id="hr-sc-ld" value={shown("ld_pct")}
                      onValueChange={(v) => setForm(f => ({ ...f, ld_pct: v }))}
                      data-testid="hr-sc-ld" />
            </div>
            <p className="col-span-2 text-xs text-muted-foreground" data-testid="hr-sc-policy-origin">{origin}</p>
          </div>
          <div className="space-y-1">
            <Label htmlFor="hr-sc-notes">Catatan</Label>
            <Textarea id="hr-sc-notes" rows={2} value={form.notes}
                       onChange={(e) => setForm(f => ({ ...f, notes: e.target.value }))} />
          </div>
        </div>
        <DialogFooter>
          <Button variant="outline" onClick={() => onOpenChange(false)}>Batal</Button>
          <Button onClick={handleSubmit} disabled={submitting}
                  data-testid="hr-sc-calc-submit">
            {submitting ? "Menghitung…" : "Hitung"}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}

function DetailDialog({ scId, open, onOpenChange, outlets, onChanged, onPosted }) {
  const [data, setData] = useState(null);

  const load = useCallback(async () => {
    if (!scId) { setData(null); return; }
    try { setData(unwrap(await api.get(`/hr/service-charges/${scId}`))); } catch (e) { toast.error(unwrapError(e)); }
  }, [scId]);
  useEffect(() => { load(); }, [load]);

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="max-w-2xl flex flex-col gap-0 p-0 overflow-hidden" data-testid="hr-sc-detail-dialog">
        <DialogHeader className="px-5 pt-5 pb-3">
          <DialogTitle>Detail Service Charge</DialogTitle>
          {data && (
            <DialogDescription>
              {periodLabel(data.period)} · {data.outlet_name || outlets.find(o => o.id === data.outlet_id)?.name || data.outlet_id?.slice(0,8)}
              {' '}· <StaffPayStatus item={data} />
            </DialogDescription>
          )}
        </DialogHeader>
        <div className="flex-1 min-h-0 overflow-y-auto px-5 pb-4">
        {!data ? (
          <LoadingState rows={5} />
        ) : (
          <div className="space-y-3">
            <StaffPayNotes data={data} testPrefix="hr-sc-detail" />
            <div className="grid grid-cols-2 md:grid-cols-4 gap-3">
              <CompactStatCard size="sm" label="Service charge" value={fmtRp(data.gross_service)} testId="hr-sc-detail-gross" />
              <CompactStatCard size="sm" label={`L&B (${fmtPct(data.lb_pct*100)})`} value={fmtRp(data.lb_amount)} testId="hr-sc-detail-lb" />
              <CompactStatCard size="sm" label={`L&D (${fmtPct(data.ld_pct*100)})`} value={fmtRp(data.ld_amount)} testId="hr-sc-detail-ld" />
              <CompactStatCard size="sm" label="Untuk karyawan" value={fmtRp(data.distributable)} tone="success" testId="hr-sc-detail-distributable" />
            </div>
            <div>
              <h3 className="text-sm font-semibold mb-2">
                Pembagian per Karyawan ({data.allocations?.length || 0})
              </h3>
              <div className="glass-card overflow-hidden">
                <table className="w-full text-sm">
                  <thead className="text-xs uppercase text-muted-foreground border-b border-white/10">
                    <tr>
                      <th className="text-left px-3 py-2">Karyawan</th>
                      <th className="text-center px-3 py-2">Hari Kerja</th>
                      <th className="text-right px-3 py-2">Porsi</th>
                      <th className="text-right px-3 py-2">Nominal</th>
                    </tr>
                  </thead>
                  <tbody>
                    {(data.allocations || []).map((a, idx) => (
                      <tr key={idx} className="border-b border-white/5">
                        <td className="px-3 py-2">{a.employee_name || a.employee_id?.slice(0,8)}</td>
                        <td className="px-3 py-2 text-center">{fmtQty(a.days_worked)}</td>
                        <td className="px-3 py-2 text-right text-xs">{fmtPct(a.share_pct || 0, 2)}</td>
                        <td className="px-3 py-2 text-right tabular-nums font-medium">{fmtRp(a.amount)}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </div>
          </div>
        )}
        </div>
        <DialogFooter className="px-5 py-3 border-t border-border/60">
          <Button variant="outline" onClick={() => onOpenChange(false)}>Tutup</Button>
          <StaffPayActions base="/hr/service-charges" item={data} name="service charge" outletName={data?.outlet_name}
            blocked={data?.approve_blocked} testPrefix="hr-sc-detail" onDone={async () => { await load(); await onChanged(); }} />
          <StaffPayCancel base="/hr/service-charges" item={data} name="service charge" testPrefix="hr-sc" onDone={onPosted}
            effect="Jurnalnya dibalik dan potongan L&B dikembalikan." placeholder="Mis. penjualan sisa bulan belum ikut" />
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}

/** Aksi baris manajer keuangan: calculated → Setujui, approved → Posting. Menolak dan rinciannya di dialog detail. */
export function WorkflowButton({ base, item, name, outletName, testPrefix, onDone }) {
  const { user, can } = useAuth();
  const action = ({ calculated: "approve", approved: "post" })[item.status];
  if (!action || !can("finance.staff_pay.approve") || !item.allocations?.length) return null;
  if (item.calculated_by === user?.id) {
    return <span className="text-xs text-muted-foreground" title="Penghitungnya tidak boleh menyetujui hitungannya sendiri">Perlu orang lain</span>;
  }
  const run = async (e) => {
    e.stopPropagation();
    try {
      if (action === "post") {
        if (!(await postWithConfirm(base, item.id))) return;
        toast.success("Diposting ke jurnal");
      } else if (!(await approveStaffPay(base, item, name, outletName))) return;
      await onDone();
    } catch (err) { toast.error(unwrapError(err)); }
  };
  return (
    <AsyncButton size="sm" variant="outline" /* aksi baris = outline; tombol penuh hanya aksi layar (§10.1) */
            onClick={run} data-testid={`${testPrefix}-${action}-${item.id}`}>
      {action === "post"
        ? <><ArrowUpCircle /> Posting</>
        : <><CheckCircle2 /> Setujui</>}
    </AsyncButton>
  );
}
