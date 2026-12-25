/** Opname Session — active counting form.
 *
 * Optimized 2026-05-26:
 *   - Extracted OpnameLineRow as React.memo to prevent unnecessary re-renders
 *     of all 50-100 rows whenever the user types in a single input.
 *   - Stabilized setCount / setNote callbacks via useCallback.
 *   - Memoized derived data (filtered + variance summary).
 *   - Added AI Variance Explainer panel (non-blocking).
 *
 * M-189: hitungan yang jauh dari stok sistem ditandai saat diketik dan dikonfirmasi per barang sebelum dibukukan
 * (OpnameSubmitDialog); server menolak bila belum dikonfirmasi.
 *
 * M-030: opname bulan lalu dicatat per hari terakhir bulan itu; "Dihitung" dan "Dicatat per" tampil terpisah (opnamePeriod.js).
 *
 * M-187, M-188: tim toko atau gudang menghitung & mengajukan; selisih di atas batas menunggu disahkan orang lain (OpnameOutcome).
 */
import { useCallback, useEffect, useMemo, useState } from "react";
import { useNavigate, useParams } from "react-router-dom";
import { ArrowLeft, Save, Send, Search, AlertTriangle, ClipboardCheck, XCircle } from "lucide-react";
import api, { unwrap } from "@/lib/api";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import StatusPill from "@/components/shared/StatusPill";
import { promptDialog } from "@/components/shared/confirmDialog";
import LoadingState from "@/components/shared/LoadingState";
import PageHeader from "@/components/shared/PageHeader";
import { FormActionBar, confirmDiscard } from "@/components/shared/UnsavedChanges";
import EmptyState from "@/components/shared/EmptyState";
import DataTable from "@/components/shared/DataTable";
import useOutletScope from "@/hooks/useOutletScope";
import SimpleSelect from "@/components/shared/SimpleSelect";
import { fmtRp, fmtDate, fmtQty, parseQty, periodLabel } from "@/lib/format";
import { toast } from "sonner";
import { useAuth } from "@/lib/auth";
import { cn } from "@/lib/utils";
import AIVariancePanel from "./AIVariancePanel";
import QtyInput from "@/components/shared/QtyInput";
import OpnameSubmitDialog from "./OpnameSubmitDialog";
import OpnameOutcome, { canCount } from "./OpnameOutcome";
import { ApprovalButtons, confirmApprove, viewerDecision } from "@/components/shared/approvalDecision";
import { batchKey, batchesLeft, collectUpdates, countsOf, filled, isFar, keepUnsaved, lineVariance, mergeSaved, recountOf, unreadableItems } from "./opnameLines";
import { bookingNote, periodOptions } from "./opnamePeriod";

/* ----------------------------------- Page ----------------------------------- */
export default function OpnameSession() {
  const { id } = useParams();
  const navigate = useNavigate();
  const { can } = useAuth();
  const { allOutlets } = useOutletScope();
  const [sess, setSess] = useState(null);
  const [loading, setLoading] = useState(true);
  const [saving, setSaving] = useState(false);
  const [submitting, setSubmitting] = useState(false);
  const [preview, setPreview] = useState(null);     // ringkasan sebelum diajukan (OpnameSubmitDialog)
  const [q, setQ] = useState("");
  // { item_id: { counted_qty, notes, batches?: { batch_key: counted_qty } } } — item ber-batch dihitung per batch (ADR-0013)
  const [counts, setCounts] = useState({});

  const load = useCallback(async () => {
    setLoading(true);
    try {
      const found = unwrap(await api.get(`/inventory/opname/${id}`));
      setSess(found || null);
      setCounts(countsOf(found?.lines));
    } catch (e) {
      // UI-07: unknown/forbidden session → render the empty state instead of an uncaught rejection
      setSess(null);
    } finally { setLoading(false); }
  }, [id]);

  useEffect(() => { load(); }, [load]);
  // ada yang belum tersimpan = isi kotak berbeda dari baris server (hitungan orang lain yang ikut dimuat tidak dihitung)
  const dirty = useMemo(() => !!sess && collectUpdates(sess.lines, counts).length > 0, [sess, counts]);

  const filtered = useMemo(() => {
    if (!sess) return [];
    const lines = sess.lines || [];
    if (!q) return lines;
    const s = q.toLowerCase();
    return lines.filter(ln => (ln.item_name || "").toLowerCase().includes(s));
  }, [sess, q]);

  // Stabilized callbacks so memoized OpnameLineRow does not re-render on parent typing
  const setCount = useCallback((itemId, val) => {
    setCounts((c) => ({ ...c, [itemId]: { ...(c[itemId] || {}), counted_qty: val } }));
  }, []);
  const setNote = useCallback((itemId, val) => {
    setCounts((c) => ({ ...c, [itemId]: { ...(c[itemId] || {}), notes: val } }));
  }, []);
  const setBatchCount = useCallback((itemId, key, val) => {
    setCounts((c) => ({ ...c, [itemId]: { ...(c[itemId] || {}), batches: { ...(c[itemId]?.batches || {}), [key]: val } } }));
  }, []);

  /** Simpan hitungan yang berubah. true = tersimpan (atau tidak ada yang perlu disimpan); false = jangan lanjut mengajukan. */
  async function saveProgress({ quiet = false } = {}) {
    const bad = unreadableItems(sess.lines, counts);
    if (bad.length) {
      toast.error(`Jumlah ${bad.slice(0, 3).join(", ")}${bad.length > 3 ? ` dan ${bad.length - 3} barang lain` : ""} belum benar. Lihat keterangan di bawah kotak isiannya.`);
      return false;
    }
    const updates = collectUpdates(sess.lines, counts);
    if (updates.length === 0) { if (!quiet) toast.info("Belum ada perubahan"); return true; }
    setSaving(true);
    try {
      const saved = unwrap(await api.patch(`/inventory/opname/${id}/lines`, { lines: updates }));
      setSess(saved);
      setCounts((cur) => mergeSaved(cur, counts, saved.lines));
      if (!quiet) toast.success("Progres disimpan");
      return true;
    } catch (e) {
      toast.error(e.response?.data?.errors?.[0]?.message || "Gagal menyimpan progres");
      return false;
    } finally { setSaving(false); }
  }

  function refreshed(saved) {
    setCounts((cur) => keepUnsaved(cur, sess.lines, saved.lines));
    setSess(saved);
  }

  /** Barang yang tercatat keluar-masuk sesudah dihitung ternyata sudah ikut terhitung → pakai stok sekarang sebagai pembanding. */
  async function includeMoved(itemId) {
    setSubmitting(true);
    try {
      const saved = unwrap(await api.patch(`/inventory/opname/${id}/lines`, { lines: recountOf(sess.lines.find((ln) => ln.item_id === itemId)) }));
      refreshed(saved);
      setPreview(unwrap(await api.get(`/inventory/opname/${id}/submit-preview`)));
    } catch (e) {
      toast.error(e.response?.data?.errors?.[0]?.message || "Gagal memperbarui hitungan");
    } finally { setSubmitting(false); }
  }

  /** Ganti bulan opname; hitungan yang sudah diisi (termasuk yang belum disimpan) tetap. */
  async function changePeriod(period) {
    if (!period || period === sess.period) return;
    setSubmitting(true);
    try {
      const saved = unwrap(await api.patch(`/inventory/opname/${id}/period`, { period }));
      refreshed(saved);
      toast.success(`Periode opname sekarang ${periodLabel(period)}`);
    } catch (e) {
      toast.error(e.response?.data?.errors?.[0]?.message || "Periode belum terganti");
    } finally { setSubmitting(false); }
  }

  /** Simpan → ringkasan dari server (terhadap stok saat dihitung) → konfirmasi di OpnameSubmitDialog. */
  async function reviewSubmit() {
    setSubmitting(true);
    try {
      if (!(await saveProgress({ quiet: true }))) return;
      setPreview(unwrap(await api.get(`/inventory/opname/${id}/submit-preview`)));
    } catch (e) {
      toast.error(e.response?.data?.errors?.[0]?.message || "Gagal menyiapkan ringkasan opname");
    } finally { setSubmitting(false); }
  }

  async function submitOpname(confirmedItemIds) {
    setSubmitting(true);
    try {
      const done = unwrap(await api.post(`/inventory/opname/${id}/submit`, { confirmed_item_ids: confirmedItemIds }));
      toast.success(done?.status === "awaiting_approval" ? "Opname diajukan. Stok berubah setelah disahkan manajer gudang atau keuangan."
        : "Opname dibukukan. Stok sudah disesuaikan.");
      setPreview(null);
      load();
    } catch (e) {
      const err = e.response?.data?.errors?.[0];
      toast.error(err?.message || "Gagal mengajukan opname");
      // stok berubah sejak ringkasan dibuka → tampilkan ringkasan baru untuk dikonfirmasi
      if (["OPNAME_LARGE_VARIANCE", "OPNAME_PARTIAL_BATCHES"].includes(err?.code)) await reviewSubmit();
    } finally { setSubmitting(false); }
  }

  /** Sahkan / tolak selisih yang menunggu (M-187). */
  async function decide(action, body, done) {
    setSubmitting(true);
    try {
      await api.post(`/inventory/opname/${id}/${action}`, body);
      toast.success(done);
    } catch (e) {
      toast.error(e.response?.data?.errors?.[0]?.message || "Keputusan belum tersimpan");
    } finally { setSubmitting(false); }
    load();
  }
  async function approveOpname() {
    if (!(await confirmApprove({
      label: "selisih opname", title: sess.doc_no, outlet: allOutlets.find((o) => o.id === sess.outlet_id)?.name,
      requester: sess.people?.submitted_by, amountLabel: "Besar selisih", amount: Number(sess.variance_abs_value || 0),
      effect: `Stok dan jurnal disesuaikan per ${fmtDate(sess.booking?.date || sess.opname_date)}.`, warning: viewerDecision(sess.viewer).warning,
    }))) return;
    await decide("approve", {}, "Opname disahkan. Stok sudah disesuaikan.");
  }
  async function rejectOpname() {
    const reason = await promptDialog({
      title: "Tolak selisih opname ini?", description: "Opname kembali ke tim toko untuk dihitung ulang. Stok tidak berubah.",
      label: "Alasan", placeholder: "Mis. hitung ulang kopi di gudang belakang", required: true, multiline: true, destructive: true,
      confirmText: "Tolak", testId: "opn-reject-dialog",
    });
    if (reason != null) await decide("reject", { reason: reason.trim() }, "Opname ditolak dan kembali ke tim toko");
  }

  async function cancelOpname() {
    const reason = await promptDialog({
      title: "Batalkan sesi opname ini?", description: "Hitungannya tidak dibukukan dan stok tidak berubah. Riwayatnya tetap tersimpan.",
      label: "Alasan (opsional)", placeholder: "Mis. salah pilih toko", confirmText: "Batalkan sesi", cancelText: "Kembali",
      required: false, destructive: true, testId: "opn-cancel-dialog",
    });
    if (reason === null) return;
    setSubmitting(true);
    try {
      await api.post(`/inventory/opname/${id}/cancel`, { reason: reason || null });
      toast.success("Sesi opname dibatalkan");
    } catch (e) {
      toast.error(e.response?.data?.errors?.[0]?.message || "Gagal membatalkan sesi opname");
    } finally { setSubmitting(false); }
    load();
  }

  // Detect if session has any variance (to enable AI explainer)
  const hasVariance = useMemo(() => {
    if (!sess) return false;
    return (sess.lines || []).some((ln) => {
      if (ln.counted_qty == null) return false;
      if (ln.batches?.length) return Number(ln.variance || 0) !== 0;
      return Number(ln.counted_qty) !== Number(ln.system_qty || 0);
    });
  }, [sess]);

  const backButton = (
    <Button variant="ghost" size="sm" className="-ml-2 mb-1" onClick={async () => { if (await confirmDiscard()) navigate("/inventory/opname"); }} data-testid="opn-sess-back">
      <ArrowLeft /> Kembali ke Stock Opname
    </Button>
  );

  if (loading) return <LoadingState rows={8} />;
  if (!sess) {
    return (
      <div className="space-y-3" data-testid="opname-session-page">
        <div>{backButton}</div>
        <div className="glass-card">
          <EmptyState icon={ClipboardCheck} title="Sesi opname tidak ditemukan" description="Sesi mungkin sudah dihapus atau Anda tidak punya akses ke outlet ini." />
        </div>
      </div>
    );
  }

  const outletName = allOutlets.find(o => o.id === sess.outlet_id)?.name || sess.outlet_id;
  const counting = sess.status === "in_progress";
  const editable = counting && canCount(can);
  const booking = sess.booking || {};
  const choice = (booking.choices || []).find((c) => c.period === sess.period);
  // bukunya sudah ditutup: tidak bisa disahkan sampai dibuka lagi, tetapi masih bisa ditolak supaya dipindah ke bulan ini
  const viewer = booking.problem && sess.viewer ? { ...sess.viewer, can_approve: false, reason: booking.problem } : sess.viewer;
  const anyCounted = (sess.lines || []).some((ln) => lineVariance(ln, counts[ln.item_id]) !== null);
  // sesudah diajukan: selisih yang tercatat di server (terhadap stok saat dihitung), bukan hitungan ulang di layar
  const varianceOf = (ln) => (counting ? lineVariance(ln, counts[ln.item_id]) : ln.counted_qty == null ? null : Number(ln.variance || 0));

  return (
    <div data-testid="opname-session-page" className="space-y-3 lg:space-y-4">
      <div>{backButton}</div>
      <div data-testid="opn-sess-header">
        <PageHeader
          icon={ClipboardCheck}
          title={`Opname ${sess.doc_no || sess.id.slice(0, 8)}`}
          subtitle={`${outletName} · periode ${periodLabel(sess.period)}`}
          className="mb-0 md:mb-0"
          actions={<>
            <StatusPill status={sess.status} />
            {editable && (
              <Button variant="outline" onClick={cancelOpname} disabled={submitting || saving} className="text-destructive hover:text-destructive" data-testid="opn-cancel">
                <XCircle /> Batalkan sesi
              </Button>
            )}
            <ApprovalButtons viewer={viewer} busy={submitting} onApprove={approveOpname} onReject={rejectOpname} prefix="opn" />
          </>}
        />
      </div>

      <div data-testid="opn-sess-info" className="glass-card p-4 space-y-3 text-sm">
        <div className="grid grid-cols-2 md:grid-cols-3 xl:grid-cols-6 gap-3">
          <Field label="Outlet" value={outletName} />
          <Field label="Periode" value={editable && booking.choices ? (
            <SimpleSelect value={sess.period} onValueChange={changePeriod} options={periodOptions(booking.choices, sess.period)}
              disabled={submitting || saving} className="glass-input rounded-lg w-full px-3 h-8 text-sm" testId="opn-period" ariaLabel="Periode" />
          ) : periodLabel(sess.period)} />
          <Field label="Dihitung" value={fmtDate(sess.counted_on)} />
          <Field label={counting || sess.status === "awaiting_approval" ? "Akan dicatat per" : "Dicatat per"} value={
            <span data-testid="opn-book-date">{sess.status === "cancelled" ? "Tidak dicatat" : booking.problem ? "Belum bisa dicatat" : fmtDate(booking.date || sess.opname_date)}</span>} />
          <Field label="Sudah dihitung" value={`${sess.counted_items || 0}/${sess.total_items || 0}`} />
          <Field label="Nilai variance" value={
            <span className={sess.total_variance_value < 0 ? "text-red-700 dark:text-red-400" : "text-emerald-700 dark:text-emerald-400"}>
              {fmtRp(sess.total_variance_value || 0)}
            </span>
          } />
        </div>
        {counting && booking.problem ? (
          <p className="flex items-start gap-2 text-amber-800 dark:text-amber-400" role="alert" data-testid="opn-booking-problem">
            <AlertTriangle className="h-4 w-4 shrink-0 mt-0.5" aria-hidden /> {booking.problem}
          </p>
        ) : counting && choice && !choice.current && (
          <p className="text-xs text-muted-foreground" data-testid="opn-booking-note">{bookingNote(choice)}</p>
        )}
      </div>

      <OpnameOutcome sess={{ ...sess, viewer }} />

      {/* AI Variance Explainer — Phase 9C+ */}
      <AIVariancePanel
        sessionId={sess.id}
        hasVariance={hasVariance}
        disabled={false}
      />

      <div data-testid="opn-sess-search" className="glass-card p-3 flex items-center gap-3">
        <div className="relative flex-1">
          <Search className="h-4 w-4 absolute left-3 top-1/2 -translate-y-1/2 text-muted-foreground" aria-hidden />
          <Input value={q} onChange={e => setQ(e.target.value)} placeholder="Cari item…" aria-label="Cari item" className="glass-input pl-9" data-testid="opn-search" />
        </div>
        <span className="text-xs text-muted-foreground shrink-0">Total {filtered.length} item</span>
      </div>

      <div data-testid="opn-sess-table-card" className="glass-card overflow-hidden">
        <div data-testid="opn-sess-table">
          <DataTable
            rows={filtered}
            keyField="item_id"
            rowTestIdPrefix="opn-row"
            empty={<EmptyState title="Tidak ada item" description={q ? "Tidak ada item yang cocok dengan pencarian." : "Sesi ini tidak memiliki item."} />}
            columns={[
              { key: "item", label: "Item", primary: true, render: (ln) => (
                <div>
                  <div className="font-medium">{ln.item_name}</div>
                  <div className="text-xs text-muted-foreground">{ln.unit} · cost {fmtRp(ln.unit_cost || 0)}</div>
                </div>
              ) },
              { key: "system_qty", label: "Sistem", numeric: true,
                render: (ln) => fmtQty((counting ? null : ln.system_qty_at_submit) ?? ln.system_qty ?? 0) },
              { key: "counted", label: "Fisik", numeric: true, render: (ln) => {
                if (ln.batches?.length) {
                  return (
                    <div className="flex flex-col items-end gap-1.5">
                      {ln.batches.map((r) => {
                        const k = batchKey(r);
                        const label = `${r.batch_no || "Tanpa nomor"}${r.expiry_date ? ` · exp ${fmtDate(r.expiry_date)}` : ""}`;
                        return (
                          <label key={k} className="flex items-center gap-2 text-xs text-muted-foreground">
                            <span className="text-right">{label} · sistem {fmtQty(r.system_qty || 0)}</span>
                            <QtyInput
                              value={counts[ln.item_id]?.batches?.[k]}
                              onChange={(v) => setBatchCount(ln.item_id, k, v)}
                              disabled={!editable}
                              placeholder="—"
                              aria-label={`Qty fisik ${ln.item_name || ""} batch ${r.batch_no || "tanpa nomor"}`}
                              className="w-28 ml-auto"
                              testId={`opn-count-${ln.item_id}-${k}`}
                            />
                          </label>
                        );
                      })}
                      <BatchesNote ln={ln} counts={counts[ln.item_id]} />
                      <FarNote ln={ln} counts={counts[ln.item_id]} rule={sess.large_variance_rule} />
                    </div>
                  );
                }
                const cur = counts[ln.item_id]?.counted_qty;
                return (
                  <div className="flex flex-col items-end gap-1">
                    <QtyInput
                      value={cur}
                      onChange={(v) => setCount(ln.item_id, v)}
                      disabled={!editable}
                      placeholder="—"
                      aria-label={`Qty fisik ${ln.item_name || ""}`.trim()}
                      className="w-28 ml-auto"
                      testId={`opn-count-${ln.item_id}`}
                    />
                    <FarNote ln={ln} counts={counts[ln.item_id]} rule={sess.large_variance_rule} />
                  </div>
                );
              } },
              { key: "variance", label: "Variance", numeric: true, render: (ln) => {
                const variance = varianceOf(ln);
                return (
                  <span className={cn("font-semibold",
                    variance == null ? "text-muted-foreground" :
                      variance < 0 ? "text-red-700 dark:text-red-400" :
                      variance > 0 ? "text-emerald-700 dark:text-emerald-400" : "")}>
                    {variance == null ? "—" : `${variance > 0 ? "+" : ""}${fmtQty(variance)}`}
                  </span>
                );
              } },
              { key: "variance_value", label: "Nilai variance", numeric: true, render: (ln) => {
                const variance = varianceOf(ln);
                const varValue = variance != null ? variance * Number(ln.unit_cost || 0) : 0;
                return (
                  <span className={cn(variance != null && variance < 0 ? "text-red-700 dark:text-red-400" : "")}>
                    {variance != null && variance !== 0 ? fmtRp(varValue) : "—"}
                  </span>
                );
              } },
              { key: "note", label: "Catatan", render: (ln) => {
                const note = counts[ln.item_id]?.notes;
                return (
                  <Input value={note ?? ln.notes ?? ""}
                    onChange={(e) => setNote(ln.item_id, e.target.value)}
                    disabled={!editable}
                    placeholder="—" aria-label={`Catatan ${ln.item_name || ""}`.trim()} className="glass-input" />
                );
              } },
            ]}
          />
        </div>
      </div>

      {/* Simpan/Ajukan selalu terlihat di bawah tabel hitung (DESIGN_SYSTEM §10.4). */}
      {editable && (
        <FormActionBar dirty={dirty} hint={anyCounted ? `${sess.counted_items || 0}/${sess.total_items || 0} item sudah dihitung`
          : "Belum ada yang dihitung. Isi kolom Fisik minimal satu barang untuk bisa mengajukan."}>
          <Button onClick={() => saveProgress()} disabled={saving} variant="outline" data-testid="opn-save">
            <Save /> {saving ? "Menyimpan…" : "Simpan progres"}
          </Button>
          <Button onClick={reviewSubmit} disabled={submitting || saving || !anyCounted} data-testid="opn-submit">
            <Send /> {submitting ? "Menyiapkan…" : "Ajukan opname"}
          </Button>
        </FormActionBar>
      )}

      <OpnameSubmitDialog preview={preview} busy={submitting} onClose={() => setPreview(null)} onConfirm={submitOpname} onIncludeMoved={includeMoved} />
    </div>
  );
}

/** Barang ber-batch belum selesai selama masih ada batch yang kosong. */
function BatchesNote({ ln, counts }) {
  const left = batchesLeft(ln, counts);
  if (!left) return null;
  return (
    <p className="text-xs text-amber-800 dark:text-amber-400 text-right" data-testid={`opn-batches-left-${ln.item_id}`}>
      {left.missing} dari {left.total} batch belum dihitung
    </p>
  );
}

/** Tanda di bawah isian bila hitungan jauh dari stok sistem: hampir selalu salah letak koma. */
function FarNote({ ln, counts, rule }) {
  const far = ln.batches?.length
    ? ln.batches.some((r) => { const v = counts?.batches?.[batchKey(r)]; return filled(v) && isFar(r.system_qty, parseQty(v), ln.unit_cost, rule); })
    : filled(counts?.counted_qty) && isFar(ln.system_qty, parseQty(counts.counted_qty), ln.unit_cost, rule);
  if (!far) return null;
  return (
    <p className="text-xs text-amber-800 dark:text-amber-400 flex items-center gap-1 whitespace-normal text-right" data-testid={`opn-far-${ln.item_id}`}>
      <AlertTriangle className="h-3 w-3 shrink-0" aria-hidden /> Jauh dari stok sistem, periksa komanya
    </p>
  );
}

function Field({ label, value }) {
  return (
    <div>
      <div className="text-[11px] uppercase tracking-wide text-muted-foreground">{label}</div>
      <div className="font-medium mt-0.5">{value}</div>
    </div>
  );
}
