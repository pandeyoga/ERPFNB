/** DailySalesForm/index.jsx — daily sales entry wizard. */
/** Daily Sales Form — Phase 9C: 5-step wizard + autosave.
 *  Steps: 1) Channel · 2) Revenue · 3) Service & Tax · 4) Payment · 5) Review.
 *  Each step validates locally; final Review step shows reconciliation diff.
 *  Autosaves draft every 5 seconds (debounced) to /api/outlet/daily-sales/draft.
 *
 *  Ajukan (M-460): SELALU menyimpan isi layar dulu (menunggu simpan otomatis yang sedang berjalan), lalu mengajukan
 *  dokumen jawaban server beserta nominal yang tampil. Simpan gagal → tidak diajukan. Hanya di langkah Review dan hanya
 *  bila semua pemeriksaan lolos; Rp 0 hanya lewat pernyataan "Toko tutup / tidak ada penjualan" (M-461).
 */
import { useEffect, useMemo, useRef, useState } from "react";
import { useNavigate, useParams, useSearchParams } from "react-router-dom";
import {
  Save, Send, ArrowLeft, ArrowRight,
  AlertTriangle, CheckCircle2, Receipt,
  Loader2, X, Store,
} from "lucide-react";
import api, { unwrap, fetchAll } from "@/lib/api";
import { Button } from "@/components/ui/button";
import SimpleSelect from "@/components/shared/SimpleSelect";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import PeriodLockBanner from "@/components/shared/PeriodLockBanner";
import { fmtDate, fmtDateTime, fmtRp, todayJakartaISO, fmtPct } from "@/lib/format";
import { newIdempotencyKey } from "@/lib/idempotency";
import StatusPill from "@/components/shared/StatusPill";
import PageHeader from "@/components/shared/PageHeader";
import { FormActionBar, confirmDiscard } from "@/components/shared/UnsavedChanges";
import { promptDialog } from "@/components/shared/confirmDialog";
import { toast } from "sonner";
import { useAuth } from "@/lib/auth";
import { cn } from "@/lib/utils";
import { useOutletScopeCtx } from "../OutletScopeContext";
import { Stepper, AutosaveBadge, ChannelStep, RevenueStep, TaxStep, PaymentStep, ReviewStep, mergeChannels, mergeBuckets } from "../DailySalesFormSteps";

import { DEFAULT_CHANNELS, DEFAULT_BUCKETS, STEPS, VOUCHER_STATUS_LABEL } from "./constants";

const REVIEW_IDX = STEPS.length - 1;
const sen = (v) => Math.round(Number(v || 0) * 100);

/** Isi layar → body simpan draf. */
const draftPayload = (form) => ({
  outlet_id: form.outlet_id,
  brand_id: form.brand_id || null,
  sales_date: form.sales_date,
  channels: form.channels,
  revenue_buckets: form.revenue_buckets,
  payment_breakdown: form.payment_breakdown,
  service_charge: Number(form.service_charge || 0),
  tax_amount: Number(form.tax_amount || 0),
  transaction_count: Number(form.transaction_count || 0),
  notes: form.notes,
  voucher_code: form.voucher_code || null,
  voucher_discount_amount: Number(form.voucher_discount_amount || 0),
  voucher_meta: form.voucher_meta || null,
});
/** Isi laporan dalam satu baris. Grand total saja tidak cukup: masih Rp 0 selama Food/Beverage belum diisi, walau channel
 *  sudah terisi, sehingga pengguna memilih tanpa tahu isian mana yang hilang. */
const summary = (d) => {
  const sum = (rows, key) => (rows || []).reduce((s, r) => s + Number(r[key] || 0), 0);
  return `channel ${fmtRp(sum(d.channels, "net"))}, revenue ${fmtRp(sum(d.revenue_buckets, "amount"))}, pembayaran ${fmtRp(sum(d.payment_breakdown, "amount"))}`;
};
/** Simpan ditolak karena laporan yang sama sudah berubah atau diajukan di tempat lain. */
const CONFLICT_CODES = ["DRAFT_CHANGED", "DAILY_SALES_SUBMITTED"];
/** Sidik isi draf untuk menandai "belum disimpan". Diskon voucher dihitung server, jadi tidak ikut dibandingkan. */
const draftKey = (form) => JSON.stringify({ ...draftPayload(form), voucher_discount_amount: 0 });
/** Formulir baru yang belum diisi apa pun tidak disimpan otomatis — dulu membuka halaman saja membuat laporan Rp 0. */
const hasContent = (f) => f.channels.some(c => sen(c.gross) || sen(c.discount)) || f.revenue_buckets.some(b => sen(b.amount))
  || f.payment_breakdown.length > 0 || !!sen(f.service_charge) || !!sen(f.tax_amount) || !!Number(f.transaction_count)
  || !!f.notes || !!f.voucher_code;
/** Tanggal dari tautan End of Day (`?date=`); tanpa itu, atau tanggal yang belum terjadi → hari ini. */
const linkedDate = (d) => (/^\d{4}-\d{2}-\d{2}$/.test(d || "") && d <= todayJakartaISO() ? d : todayJakartaISO());
const errMsg = (e, fallback) => e?.response?.data?.errors?.[0]?.message || fallback;

export default function DailySalesForm() {
  const { id } = useParams();
  const navigate = useNavigate();
  const [searchParams] = useSearchParams();
  const { user } = useAuth();
  const { outletId: scopeOutletId, scopedOutlets } = useOutletScopeCtx();
  const isEdit = !!id;
  const [brands, setBrands] = useState([]);
  const [paymentMethods, setPaymentMethods] = useState([]);
  const [saving, setSaving] = useState(false);
  const [submitting, setSubmitting] = useState(false);
  const [autosaveStatus, setAutosaveStatus] = useState("idle"); // idle|saving|saved|error
  const [autosaveError, setAutosaveError] = useState("");
  const [stepIdx, setStepIdx] = useState(0);
  const [periodLocked, setPeriodLocked] = useState(false);

  const [form, setForm] = useState({
    id: null,
    outlet_id: "",
    brand_id: "",
    sales_date: linkedDate(searchParams.get("date")),
    channels: DEFAULT_CHANNELS.map(c => ({ ...c, gross: 0, discount: 0, net: 0 })),
    revenue_buckets: DEFAULT_BUCKETS.map(b => ({ ...b, amount: 0 })),
    payment_breakdown: [],
    service_charge: 0,
    tax_amount: 0,
    transaction_count: 0,
    notes: "",
    status: "draft",
    rejected_reason: null,
    reopened_reason: null,
    voucher_code: "",
    voucher_discount_amount: 0,
    voucher_meta: null,
  });
  const formRef = useRef(form);
  formRef.current = form;                       // isi layar terbaru untuk simpan yang berjalan di belakang
  const draftRef = useRef(newIdempotencyKey()); // tanda formulir ini; server membedakan simpanannya dari perangkat lain
  const conflictRef = useRef(null);             // spanduk konflik, digulir ke layar saat muncul
  const versionRef = useRef(null);              // `updated_at` laporan yang isinya ada di layar
  const [conflict, setConflict] = useState(null); // laporan yang sama tersimpan dari perangkat lain (isi layar belum tersimpan)
  const savingRef = useRef(null);               // simpan yang sedang berjalan (otomatis/manual)
  const [savedKey, setSavedKey] = useState(null); // sidik isi terakhir yang ada di server (null = belum pernah disimpan)
  const loading = !!id && form.id !== id;       // belum termuat (atau gagal): jangan izinkan menimpa dengan isian kosong

  // Sprint C — Voucher state
  const [voucherInput, setVoucherInput] = useState("");
  const [voucherValidating, setVoucherValidating] = useState(false);
  const [voucherStatus, setVoucherStatus] = useState(null); // null | { valid, status, discount_value, message, ... }
  const [voucherRules] = useState(null);

  // ----- Load masters -----
  // Outlets datang dari OutletScopeContext. Brand & metode pembayaran sebelumnya tidak
  // pernah dimuat (state kosong) → dropdown Brand & "Metode" di langkah Payment selalu
  // kosong sehingga langkah 4 tidak bisa dilewati.
  useEffect(() => {
    fetchAll("/master/brands").then(r => setBrands(unwrap(r) || [])).catch(() => {});
    fetchAll("/master/payment-methods").then(r => setPaymentMethods(unwrap(r) || [])).catch(() => {});
  }, []);

  // Default outlet_id from outlet picker context (or single-outlet user)
  useEffect(() => {
    if (form.outlet_id) return;
    if (scopeOutletId) { setForm(f => ({ ...f, outlet_id: scopeOutletId })); return; }
    const userOutlets = user?.outlet_ids || [];
    if (userOutlets.length === 1) setForm(f => ({ ...f, outlet_id: userOutlets[0] }));
    else if (scopedOutlets.length === 1) setForm(f => ({ ...f, outlet_id: scopedOutlets[0].id }));
  // eslint-disable-next-line react-hooks/exhaustive-deps -- isi default toko selama form.outlet_id kosong; daftar dibaca saat itu
  }, [user, scopeOutletId, scopedOutlets.length]);

  // ----- Load existing -----
  /** Isi laporan di server → layar (dan versinya, untuk mengenali perubahan dari perangkat lain). */
  function applyServer(ds) {
    versionRef.current = ds.updated_at || null;
    const loaded = {
      ...formRef.current,
      id: ds.id,
      outlet_id: ds.outlet_id,
      brand_id: ds.brand_id || "",
      sales_date: ds.sales_date,
      channels: mergeChannels(ds.channels || [], DEFAULT_CHANNELS),
      revenue_buckets: mergeBuckets(ds.revenue_buckets || [], DEFAULT_BUCKETS),
      payment_breakdown: ds.payment_breakdown || [],
      service_charge: ds.service_charge || 0,
      tax_amount: ds.tax_amount || 0,
      transaction_count: ds.transaction_count || 0,
      notes: ds.notes || "",
      status: ds.status,
      rejected_reason: ds.rejected_reason,
      reopened_reason: ds.reopened_reason,
      voucher_code: ds.voucher_code || "",
      voucher_discount_amount: ds.voucher_discount_amount || 0,
      voucher_meta: ds.voucher_meta || null,
    };
    setForm(loaded);
    setSavedKey(draftKey(loaded));

    // Restore voucher if exists
    if (ds.voucher_code) {
      setVoucherInput(ds.voucher_code);
      if (ds.voucher_meta) {
        setVoucherStatus({
          valid: true,
          status: "valid",
          discount_value: ds.voucher_discount_amount || 0,
          message: `Voucher applied: ${ds.voucher_meta.reward_name || "Discount"}`,
          ...ds.voucher_meta,
        });
      }
    } else { setVoucherInput(""); setVoucherStatus(null); }
  }

  useEffect(() => {
    // Simpan pertama mengganti URL ke /:id/edit; isi layar lebih baru dari server, jadi jangan dimuat ulang (M-460).
    if (!id || formRef.current.id === id) return;
    api.get(`/outlet/daily-sales/${id}`).then(res => { const ds = unwrap(res); if (ds) applyServer(ds); })
      .catch((e) => toast.error(errMsg(e, "Draft gagal dimuat. Muat ulang halaman ini.")));
  }, [id]);

  // Satu laporan per toko per tanggal: simpan pada tanggal yang sudah punya laporan lain akan MENIMPA isinya.
  // Laporan lain ditemukan → isian dikunci dan pengguna diarahkan membuka laporan itu.
  const [existing, setExisting] = useState(null);
  useEffect(() => {
    setExisting(null); setConflict(null);
    if (loading || !form.outlet_id || !form.sales_date) return undefined;
    let alive = true;
    api.get("/outlet/daily-sales", { params: { outlet_id: form.outlet_id, date_from: form.sales_date, date_to: form.sales_date, per_page: 1 } })
      .then(r => { const row = (unwrap(r) || [])[0]; if (alive && row && row.id !== form.id) setExisting(row); })
      .catch(() => {});
    return () => { alive = false; };
  }, [loading, form.id, form.outlet_id, form.sales_date]);

  // ----- Computed totals -----
  const grossTotal = useMemo(() => form.channels.reduce((s, c) => s + Number(c.gross || 0), 0), [form.channels]);
  const netTotal = useMemo(() => form.channels.reduce((s, c) => s + Number(c.net || 0), 0), [form.channels]);
  const revenueTotal = useMemo(() => form.revenue_buckets.reduce((s, b) => s + Number(b.amount || 0), 0), [form.revenue_buckets]);
  const grandTotal = useMemo(
    () => Number(revenueTotal) + Number(form.service_charge || 0) + Number(form.tax_amount || 0)
      - Number(form.voucher_discount_amount || 0),
    [revenueTotal, form.service_charge, form.tax_amount, form.voucher_discount_amount],
  );
  const paymentTotal = useMemo(() => form.payment_breakdown.reduce((s, p) => s + Number(p.amount || 0), 0), [form.payment_breakdown]);
  // Server menolak submit bila Σ pembayaran ≠ grand total persis ke sen (ADR-0012 F3; dulu toleransi Rp 1).
  const balanced = Math.abs(grandTotal - paymentTotal) < 0.005;
  const channelNetVsRevenue = Math.abs(netTotal - revenueTotal);
  const channelRevenueAligned = channelNetVsRevenue < 1 && revenueTotal > 0;
  const reviewOk = balanced && channelRevenueAligned && netTotal > 0 && form.payment_breakdown.length > 0
    && form.payment_breakdown.every(p => p.payment_method_id);

  // ----- Mutators -----
  function setChannelVal(i, key, val) {
    setForm(f => {
      const c = [...f.channels];
      c[i] = { ...c[i], [key]: val };
      if (key === "gross" || key === "discount") {
        c[i].net = Math.max(0, Number(c[i].gross || 0) - Number(c[i].discount || 0));
      }
      return { ...f, channels: c };
    });
  }
  function setBucketVal(i, val) {
    setForm(f => {
      const b = [...f.revenue_buckets];
      b[i] = { ...b[i], amount: val };
      return { ...f, revenue_buckets: b };
    });
  }
  function addPayment() {
    setForm(f => ({
      ...f,
      payment_breakdown: [...f.payment_breakdown, { payment_method_id: "", payment_method_name: "", amount: 0 }],
    }));
  }
  function setPaymentVal(i, key, val) {
    setForm(f => {
      const p = [...f.payment_breakdown];
      p[i] = { ...p[i], [key]: val };
      if (key === "payment_method_id") {
        const pm = paymentMethods.find(x => x.id === val);
        if (pm) p[i].payment_method_name = pm.name;
      }
      return { ...f, payment_breakdown: p };
    });
  }
  function removePayment(i) {
    setForm(f => ({ ...f, payment_breakdown: f.payment_breakdown.filter((_, idx) => idx !== i) }));
  }

  // ----- Sprint C: Voucher validation -----
  async function validateVoucher() {
    const code = voucherInput.trim();
    if (!code) {
      setVoucherStatus({ valid: false, status: "invalid", message: "Masukkan kode voucher" });
      return;
    }
    setVoucherValidating(true);
    setVoucherStatus({ valid: false, status: "checking", message: "Memvalidasi..." });
    try {
      const res = await api.post("/outlet/vouchers/validate", {
        code,
        outlet_id: form.outlet_id,
        sales_date: form.sales_date,
      });
      const result = unwrap(res);
      setVoucherStatus(result);
      if (result.valid) {
        // Apply voucher to form
        setForm(f => ({
          ...f,
          voucher_code: code.trim().toUpperCase(),
          // perkiraan di layar; angka final dihitung server saat disimpan (persen dibatasi `max_discount_amount`)
          voucher_discount_amount: Math.min(result.discount_type === "percentage"
            ? Math.round(Number(revenueTotal || 0) * Number(result.discount_value || 0) / 100)
            : Number(result.discount_value || 0), Number(result.max_discount_amount) || Infinity),
          voucher_meta: {
            reward_name: result.reward_name,
            discount_type: result.discount_type,
            discount_value: result.discount_value,
            expiry: result.expiry,
            redemption_id: result.redemption_id,
            validated_at: new Date().toISOString(),
          },
        }));
        toast.success(result.message || "Voucher valid!");
      } else {
        toast.error(result.message || "Voucher tidak valid");
      }
    } catch (e) {
      const msg = e.response?.data?.errors?.[0]?.message || "Gagal validasi voucher";
      setVoucherStatus({ valid: false, status: "invalid", message: msg });
      toast.error(msg);
    } finally {
      setVoucherValidating(false);
    }
  }

  function clearVoucher() {
    setVoucherInput("");
    setVoucherStatus(null);
    setForm(f => ({
      ...f,
      voucher_code: "",
      voucher_discount_amount: 0,
      voucher_meta: null,
    }));
  }

  // ----- Save / Submit -----
  const status = form.status || "draft";
  const canPickDay = (status === "draft" || status === "rejected") && !submitting && !loading;   // dikunci selama diajukan
  const editable = canPickDay && !existing && !conflict;
  const dirty = savedKey === null ? hasContent(form) : draftKey(form) !== savedKey;
  const autosaveTimer = useRef(null);

  /** Kirim isi layar terbaru ke server → dokumen tersimpan. Melempar galat bila gagal. Satu simpan pada satu waktu:
   *  simpan yang sedang berjalan ditunggu dulu, supaya jawaban lama tidak menimpa isian baru. */
  async function persistDraft() {
    if (autosaveTimer.current) clearTimeout(autosaveTimer.current);
    while (savingRef.current) await savingRef.current.catch(() => {});
    const sent = formRef.current;
    const run = api.post("/outlet/daily-sales/draft", { ...draftPayload(sent), draft_ref: draftRef.current, base_version: versionRef.current }).then(unwrap);
    savingRef.current = run;
    setAutosaveStatus("saving");
    try {
      const saved = await run;
      if (!saved?.id) throw new Error("Jawaban server tidak lengkap");
      versionRef.current = saved.updated_at || null;
      setSavedKey(draftKey(sent));
      setForm(f => ({
        ...f, id: saved.id, status: saved.status,
        // diskon voucher dihitung server dari pendapatan terbaru
        ...(sent.voucher_code && f.voucher_code === sent.voucher_code
          ? { voucher_discount_amount: saved.voucher_discount_amount || 0 } : {}),
      }));
      formRef.current = { ...formRef.current, id: saved.id };
      if (saved.id !== id) navigate(`/outlet/daily-sales/${saved.id}/edit`, { replace: true });
      setAutosaveStatus("saved");
      return saved;
    } catch (e) {
      setAutosaveStatus("error");
      setAutosaveError(errMsg(e, "koneksi ke server terputus."));
      if (CONFLICT_CODES.includes(e?.response?.data?.errors?.[0]?.code)) await showConflict(sent);
      throw e;
    } finally {
      savingRef.current = null;
    }
  }

  async function showConflict(sent) {
    const res = await api.get("/outlet/daily-sales", { params: { outlet_id: sent.outlet_id, date_from: sent.sales_date, date_to: sent.sales_date, per_page: 1 } }).then(unwrap).catch(() => null);
    const row = res?.[0];
    if (!row) return;
    setConflict(row);
    toast.warning("Laporan ini berubah di perangkat lain. Pilih isian yang dipakai di bagian atas layar.");
    requestAnimationFrame(() => conflictRef.current?.scrollIntoView({ block: "center" }));   // kolom terkunci: sebabnya harus terlihat
  }

  /** Buang isi layar, pakai laporan yang tersimpan. */
  async function openSaved() {
    const ds = await api.get(`/outlet/daily-sales/${conflict.id}`).then(unwrap).catch(() => null);
    if (!ds) { toast.error("Laporan tersimpan gagal dimuat. Periksa koneksi, lalu coba lagi."); return; }
    applyServer(ds);
    formRef.current = { ...formRef.current, id: ds.id };
    setConflict(null);
    setAutosaveStatus("idle");
    if (ds.id !== id) navigate(`/outlet/daily-sales/${ds.id}/edit`, { replace: true });
  }

  /** Simpan isi layar di atas laporan yang tersimpan (pilihan sadar pengguna). */
  async function overwriteSaved() {
    versionRef.current = conflict.updated_at || null;
    setConflict(null);
    try { await persistDraft(); toast.success("Isian di layar ini disimpan"); }
    catch (e) { toast.error(errMsg(e, "Draft gagal disimpan. Periksa koneksi, lalu coba lagi.")); }
  }

  async function saveDraft() {
    if (!form.outlet_id || !form.sales_date) { toast.error("Outlet & tanggal wajib"); return; }
    setSaving(true);
    try {
      await persistDraft();
      toast.success("Draft disimpan");
    } catch (e) {
      toast.error(errMsg(e, "Draft gagal disimpan. Periksa koneksi, lalu coba lagi."));
    } finally { setSaving(false); }
  }

  /** Simpan dulu, lalu ajukan dokumen jawaban server. `extra` = pernyataan tidak ada penjualan. */
  async function submitForValidation(extra = {}) {
    if (submitting) return;
    const shown = sen(grandTotal);
    setSubmitting(true);
    let saved;
    try {
      saved = await persistDraft();
    } catch (e) {
      toast.error(`Belum diajukan karena isian gagal disimpan: ${errMsg(e, "koneksi ke server terputus")}. Perbaiki, lalu ajukan lagi.`);
      setSubmitting(false);
      return;
    }
    if (sen(saved.grand_total) !== shown) {
      toast.error(`Belum diajukan: total diterima menurut server ${fmtRp(saved.grand_total)}, di layar ${fmtRp(shown / 100)}. Periksa diskon voucher dan pembayaran, lalu ajukan lagi.`);
      setSubmitting(false);
      return;
    }
    try {
      await api.post(`/outlet/daily-sales/${saved.id}/submit`, { grand_total: shown / 100, ...extra });
      toast.success(extra.no_sales ? "Laporan tanpa penjualan diajukan ke Finance" : `Daily sales ${fmtRp(shown / 100)} diajukan ke Finance`);
      navigate(`/outlet/daily-sales/${saved.id}`);
    } catch (e) {
      toast.error(errMsg(e, "Gagal mengajukan. Isian sudah tersimpan sebagai draft; coba ajukan lagi."));
    } finally { setSubmitting(false); }
  }

  async function submitNoSales() {
    const reason = await promptDialog({
      title: "Tidak ada penjualan pada tanggal ini?",
      description: `Laporan ${fmtDate(form.sales_date)} diajukan ke Finance dengan penjualan Rp 0. Pakai ini hanya bila toko tutup atau memang tidak ada penjualan.`,
      label: "Alasan", placeholder: "mis. toko tutup, listrik padam", confirmText: "Ajukan tanpa penjualan",
      destructive: false, testId: "ds-no-sales-dialog",
    });
    if (reason) await submitForValidation({ no_sales: true, no_sales_reason: reason });
  }

  // ----- Autosave (5s debounce) -----
  const autosaveKey = draftKey(form);
  useEffect(() => {
    if (!editable || !dirty) return undefined;
    if (!form.outlet_id || !form.sales_date) return undefined;
    autosaveTimer.current = setTimeout(() => { persistDraft().catch(() => {}); }, 5000);
    return () => clearTimeout(autosaveTimer.current);
  // eslint-disable-next-line react-hooks/exhaustive-deps -- dipicu perubahan isi (autosaveKey); persistDraft membaca formRef
  }, [autosaveKey, dirty, editable]);

  // ----- Step gating -----
  function canGoNext(idx = stepIdx) {
    const step = STEPS[idx];
    if (step.key === "channel") {
      if (!form.outlet_id) return { ok: false, msg: "Pilih outlet dulu" };
      if (!form.sales_date) return { ok: false, msg: "Tanggal wajib diisi" };
      if (grossTotal <= 0) return { ok: false, msg: "Isi minimal 1 channel dengan gross > 0" };
      return { ok: true };
    }
    if (step.key === "revenue") {
      if (revenueTotal <= 0) return { ok: false, msg: "Isi minimal 1 revenue bucket" };
      if (!channelRevenueAligned) {
        return { ok: false, msg: `Net channel (${fmtRp(netTotal)}) ≠ revenue bucket total (${fmtRp(revenueTotal)}) — selisih ${fmtRp(channelNetVsRevenue)}` };
      }
      return { ok: true };
    }
    if (step.key === "tax") {
      // Service & Tax are optional — but transaction_count > 0 is helpful
      return { ok: true };
    }
    if (step.key === "payment") {
      if (form.payment_breakdown.length === 0) return { ok: false, msg: "Tambahkan minimal 1 metode pembayaran" };
      if (form.payment_breakdown.some(p => !p.payment_method_id)) return { ok: false, msg: "Lengkapi semua metode pembayaran" };
      return { ok: true };
    }
    return { ok: true };
  }

  const nextCheck = canGoNext();

  function handleNext() {
    const c = canGoNext();
    if (!c.ok) { toast.error(c.msg); return; }
    setStepIdx(i => Math.min(i + 1, STEPS.length - 1));
  }

  function handlePrev() {
    setStepIdx(i => Math.max(i - 1, 0));
  }

  const conflictOpen = conflict && ["draft", "rejected"].includes(conflict.status);   // masih bisa diubah

  // ----- Render -----
  return (
    <div className="space-y-3 lg:space-y-4 max-w-5xl mx-auto">
      <div>
        <Button variant="ghost" size="sm" onClick={async () => { if (await confirmDiscard()) navigate(isEdit ? `/outlet/daily-sales/${id}` : "/outlet/daily-sales"); }} className="-ml-2 mb-1" data-testid="ds-form-back">
          <ArrowLeft className="h-4 w-4" /> {isEdit ? "Kembali ke detail" : "Kembali ke Daily Sales"}
        </Button>
        <PageHeader
          icon={Receipt}
          title={isEdit ? "Edit Daily Sales" : "Daily Sales Baru"}
          subtitle="Isi per langkah — draft tersimpan otomatis setiap 5 detik."
          className="mb-0 md:mb-0"
        >
          {(form.status || autosaveStatus !== "idle") && (
            <div className="flex items-center gap-2 flex-wrap">
              {form.status && <StatusPill status={form.status} />}
              <AutosaveBadge status={autosaveStatus} reason={conflict ? "" : autosaveError} />
            </div>
          )}
        </PageHeader>
      </div>

      <PeriodLockBanner
        date={form.sales_date}
        action="mengajukan atau memvalidasi Daily Sales"
        onLockState={({ locked, closed }) => setPeriodLocked(locked || closed)}
      />

      {form.rejected_reason && (
        <div className="glass-card border-l-4 border-red-500 p-4">
          <div className="flex items-start gap-2">
            <AlertTriangle className="h-4 w-4 text-red-700 dark:text-red-400 mt-0.5" />
            <div>
              <div className="text-sm font-semibold text-red-700 dark:text-red-400">{form.reopened_reason ? "Daily sales ini dibuka kembali Finance" : "Daily sales ini ditolak Finance"}</div>
              <div className="text-sm mt-0.5">{form.rejected_reason}</div>
              <div className="text-xs text-muted-foreground mt-1">Perbaiki, lalu ajukan ulang.</div>
            </div>
          </div>
        </div>
      )}

      {existing && (
        <div className="glass-card border-l-4 border-amber-500 p-4 flex items-center justify-between gap-3 flex-wrap" data-testid="ds-existing">
          <div className="text-sm">
            <div className="font-semibold">Laporan toko ini untuk {fmtDate(existing.sales_date)} sudah ada ({fmtRp(existing.grand_total)}).</div>
            <div className="text-muted-foreground">
              {["draft", "rejected"].includes(existing.status) ? "Lanjutkan laporan itu agar isinya tidak tertimpa, atau pilih tanggal lain."
                : "Laporannya sudah diajukan ke Finance. Pilih tanggal lain untuk membuat laporan baru."}
            </div>
          </div>
          <Button size="sm" onClick={() => navigate(`/outlet/daily-sales/${existing.id}${["draft", "rejected"].includes(existing.status) ? "/edit" : ""}`, { replace: true })}
            data-testid="ds-existing-open">Buka laporan itu</Button>
        </div>
      )}

      {conflict && (
        <div ref={conflictRef} className="glass-card border-l-4 border-amber-500 p-4 flex items-center justify-between gap-3 flex-wrap" role="alert" data-testid="ds-conflict">
          <div className="text-sm">
            <div className="font-semibold">
              {conflictOpen
                ? `Laporan ini diubah di perangkat lain (${fmtDateTime(conflict.updated_at)}). Isian di layar ini belum tersimpan.`
                : `Laporan ini sudah diajukan ke Finance dari perangkat lain (${fmtDateTime(conflict.submitted_at || conflict.updated_at)}). Isian di layar ini tidak tersimpan.`}
            </div>
            <div className="text-muted-foreground">Yang tersimpan: {summary(conflict)}.</div>
            <div className="text-muted-foreground">Di layar ini: {summary(form)}.</div>
            <div className="text-muted-foreground">
              {conflictOpen ? "Pilih salah satu; yang lain hilang." : "Bila yang diajukan salah, minta Finance menolaknya supaya bisa diperbaiki."}
            </div>
          </div>
          <div className="flex gap-2 flex-wrap">
            {conflictOpen ? (
              <>
                <Button size="sm" onClick={openSaved} data-testid="ds-conflict-open">Pakai yang tersimpan</Button>
                <Button size="sm" variant="outline" onClick={overwriteSaved} data-testid="ds-conflict-overwrite">Pakai isian layar ini</Button>
              </>
            ) : (
              <Button size="sm" onClick={() => navigate(`/outlet/daily-sales/${conflict.id}`, { replace: true })} data-testid="ds-conflict-view">Buka laporan itu</Button>
            )}
          </div>
        </div>
      )}

      {/* Stepper */}
      <Stepper steps={STEPS} currentIdx={stepIdx} onJump={(idx) => {
        // Mundur bebas; maju sejauh langkah-langkah sebelumnya sudah benar (draf impor bisa langsung ke Review)
        for (let i = stepIdx; i < idx; i += 1) {
          const c = canGoNext(i);
          if (!c.ok) { toast.error(c.msg); setStepIdx(i); return; }
        }
        setStepIdx(idx);
      }} />

      {/* Header (always visible) */}
      <div className="glass-card p-4 grid grid-cols-1 md:grid-cols-3 gap-3 lg:gap-4">
        <div>
          <Label htmlFor="ds-date-input" className="text-xs md:text-sm font-medium">Tanggal *</Label>
          <Input id="ds-date-input" type="date" value={form.sales_date}
            onChange={e => setForm(f => ({ ...f, sales_date: e.target.value }))}
            disabled={!canPickDay}
            className="glass-input mt-1" data-testid="ds-date" />
        </div>
        <div>
          <Label className="text-xs md:text-sm font-medium">Outlet *</Label>
          <SimpleSelect
            value={form.outlet_id}
            onValueChange={v => setForm(f => ({ ...f, outlet_id: v }))}
            disabled={!canPickDay}
            options={[{ value: "", label: "-- Pilih outlet --" }, ...scopedOutlets.filter(o =>
                !user.outlet_ids?.length
                || user.outlet_ids.includes(o.id)
                || (user.permissions || []).includes("*")
            ).map(o => ({ value: o.id, label: o.name }))]}
            placeholder="-- Pilih outlet --"
            className="glass-input w-full mt-1"
            ariaLabel="Outlet"
            testId="ds-outlet"
          />
        </div>
        <div>
          <Label className="text-xs md:text-sm font-medium">Brand</Label>
          <SimpleSelect
            value={form.brand_id}
            onValueChange={v => setForm(f => ({ ...f, brand_id: v }))}
            disabled={!editable}
            options={[{ value: "", label: "-- (opsional) --" }, ...brands.map(b => ({ value: b.id, label: b.name }))]}
            placeholder="-- (opsional) --"
            className="glass-input w-full mt-1"
            ariaLabel="Brand"
            testId="ds-brand"
          />
        </div>
      </div>

      {/* Sprint C — Voucher Redemption Card */}
      {editable && (
        <div className="glass-card p-4 border border-dashed border-amber-500/30">
          <div className="flex items-center gap-2 mb-3 flex-wrap">
            <Receipt className="h-4 w-4 text-amber-800 dark:text-amber-400" />
            <h3 className="text-sm md:text-base font-semibold">Voucher</h3>
            <span className="text-xs text-muted-foreground">Voucher member atau voucher perusahaan yang belum dipakai di layar Voucher Redemption.</span>
          </div>
          {voucherStatus?.valid ? (
            <div className="space-y-3">
              <div className="flex items-center gap-3 flex-wrap">
                <div className="flex items-center gap-2 bg-emerald-500/15 border border-emerald-500/30 rounded-full px-3 py-1.5">
                  <CheckCircle2 className="h-4 w-4 text-emerald-700 dark:text-emerald-400" />
                  <span className="text-sm font-medium">{voucherStatus.reward_name}</span>
                  <span className="text-xs tracking-wider text-muted-foreground">{form.voucher_code}</span>
                </div>
                <Button size="icon-sm" variant="ghost" onClick={clearVoucher}
                  aria-label="Hapus voucher" title="Hapus voucher" data-testid="ds-clear-voucher">
                  <X className="h-4 w-4" />
                </Button>
              </div>
              <div className="mt-3 flex items-center justify-between rounded-lg border border-emerald-500/30 bg-emerald-500/10 px-3 py-2"
                data-testid="daily-sales-voucher-discount-value">
                <span className="text-xs font-medium text-emerald-700 dark:text-emerald-300">Diskon diterapkan</span>
                <span className="text-sm font-semibold tabular-nums text-emerald-800 dark:text-emerald-200">
                  {form.voucher_meta?.discount_type === "percentage" && !(revenueTotal > 0)
                    ? `${fmtPct(form.voucher_meta.discount_value, 2)}, dihitung setelah penjualan diisi` : fmtRp(form.voucher_discount_amount)}
                </span>
              </div>
            </div>
          ) : (
            <div className="space-y-2">
              <div className="flex items-center gap-2 flex-wrap">
                <Input
                  placeholder={voucherRules?.accepted_formats_hint || "Masukkan kode voucher (contoh: VCH12345)"}
                  value={voucherInput}
                  onChange={e => { setVoucherInput(e.target.value.toUpperCase()); setVoucherStatus(null); }}
                  onKeyDown={e => e.key === "Enter" && validateVoucher()}
                  className="glass-input max-w-xs tracking-wider"
                  aria-label="Kode voucher"
                  data-testid="daily-sales-voucher-code-input"
                  disabled={voucherValidating}
                />
                <Button onClick={validateVoucher} disabled={voucherValidating || !voucherInput.trim()}
                  variant="outline" data-testid="daily-sales-validate-voucher-button">
                  {voucherValidating ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : <CheckCircle2 className="h-3.5 w-3.5" />}
                  Validasi
                </Button>
              </div>
              {voucherStatus && !voucherStatus.valid && (
                <div className={cn(
                  "inline-flex items-center gap-1.5 text-xs px-2.5 py-1 rounded-lg ring-1 ring-inset",
                  voucherStatus.status === "checking" && "bg-blue-500/15 text-blue-800 dark:text-blue-400 ring-blue-500/30",
                  voucherStatus.status === "invalid" && "bg-red-500/15 text-red-800 dark:text-red-400 ring-red-500/30",
                  ["expired", "customer_mismatch", "not_allowed", "ambiguous"].includes(voucherStatus.status) && "bg-amber-500/15 text-amber-800 dark:text-amber-400 ring-amber-500/30",
                  voucherStatus.status === "used" && "bg-zinc-500/15 text-foreground dark:text-zinc-300 ring-zinc-500/30",
                )}
                data-testid="daily-sales-voucher-status-pill">
                  {voucherStatus.status === "checking" && <Loader2 className="h-3 w-3 animate-spin" />}
                  {voucherStatus.status !== "checking" && <AlertTriangle className="h-3 w-3 shrink-0" />}
                  <span className="font-medium">{VOUCHER_STATUS_LABEL[voucherStatus.status] || "Tidak valid"}</span>
                  <span data-testid="daily-sales-voucher-error-text">— {voucherStatus.message}</span>
                </div>
              )}
            </div>
          )}
        </div>
      )}

      {/* Step content */}
      <div data-testid={`ds-step-${STEPS[stepIdx].key}`}>
        {STEPS[stepIdx].key === "channel" && (
          <ChannelStep form={form} setChannelVal={setChannelVal} editable={editable}
            grossTotal={grossTotal} netTotal={netTotal} />
        )}
        {STEPS[stepIdx].key === "channel" && editable && !hasContent({ ...form, notes: "" }) && (
          <div className="mt-3 flex items-center justify-between gap-3 flex-wrap text-sm text-muted-foreground">
            <span>Toko tutup atau tidak ada transaksi pada tanggal ini?</span>
            <Button variant="outline" size="sm" onClick={submitNoSales} disabled={periodLocked || !form.outlet_id || !form.sales_date}
              data-testid="ds-no-sales">
              <Store className="h-3.5 w-3.5" /> Toko tutup / tidak ada penjualan
            </Button>
          </div>
        )}
        {STEPS[stepIdx].key === "revenue" && (
          <RevenueStep form={form} setBucketVal={setBucketVal} editable={editable}
            revenueTotal={revenueTotal} netTotal={netTotal}
            channelRevenueAligned={channelRevenueAligned}
            diff={channelNetVsRevenue} />
        )}
        {STEPS[stepIdx].key === "tax" && (
          <TaxStep form={form} setForm={setForm} editable={editable}
            revenueTotal={revenueTotal} grandTotal={grandTotal} />
        )}
        {STEPS[stepIdx].key === "payment" && (
          <PaymentStep form={form} addPayment={addPayment}
            setPaymentVal={setPaymentVal} removePayment={removePayment}
            paymentMethods={paymentMethods} editable={editable}
            grandTotal={grandTotal} paymentTotal={paymentTotal} balanced={balanced} />
        )}
        {STEPS[stepIdx].key === "review" && (
          <ReviewStep form={form} setForm={setForm} editable={editable}
            grossTotal={grossTotal} netTotal={netTotal}
            revenueTotal={revenueTotal} grandTotal={grandTotal}
            paymentTotal={paymentTotal} balanced={balanced}
            channelRevenueAligned={channelRevenueAligned}
            diff={channelNetVsRevenue} allOk={reviewOk} />
        )}
      </div>

      {/* Navigasi langkah + simpan/submit: satu bar sticky di bawah (DESIGN_SYSTEM §10.4). */}
      <FormActionBar dirty={dirty && editable} hint={`Langkah ${stepIdx + 1} / ${STEPS.length} — ${STEPS[stepIdx].label}`} testId="ds-step-nav">
        <Button variant="ghost" disabled={stepIdx === 0} onClick={handlePrev} data-testid="ds-step-prev">
          <ArrowLeft className="h-3.5 w-3.5" /> Sebelumnya
        </Button>
        <Button onClick={saveDraft} disabled={!editable || saving} variant="outline" data-testid="ds-save-draft">
          <Save className="h-4 w-4" /> {saving ? "Menyimpan…" : "Simpan Draft"}
        </Button>
        {stepIdx < STEPS.length - 1 && (
          <Button onClick={handleNext} disabled={!nextCheck.ok} title={nextCheck.ok ? "" : nextCheck.msg} data-testid="ds-step-next">
            Lanjut <ArrowRight className="h-3.5 w-3.5" />
          </Button>
        )}
        {stepIdx === REVIEW_IDX && (
          <Button onClick={() => submitForValidation()} disabled={!editable || !reviewOk || periodLocked}
            title={reviewOk ? "" : "Perbaiki pemeriksaan yang masih merah dulu"} data-testid="ds-submit">
            <Send className="h-4 w-4" /> {submitting ? "Mengajukan…" : "Ajukan"}
          </Button>
        )}
      </FormActionBar>
    </div>
  );
}

// ===================== STEPPER =====================
