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
 */
import { useCallback, useEffect, useMemo, useState } from "react";
import { useNavigate, useParams } from "react-router-dom";
import { ArrowLeft, Save, Send, Search, AlertTriangle, ClipboardCheck } from "lucide-react";
import api, { unwrap } from "@/lib/api";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import StatusPill from "@/components/shared/StatusPill";
import LoadingState from "@/components/shared/LoadingState";
import PageHeader from "@/components/shared/PageHeader";
import { FormActionBar, confirmDiscard, useDirtyState } from "@/components/shared/UnsavedChanges";
import EmptyState from "@/components/shared/EmptyState";
import DataTable from "@/components/shared/DataTable";
import useOutletScope from "@/hooks/useOutletScope";
import { fmtRp, fmtDate, fmtQty, parseQty } from "@/lib/format";
import { toast } from "sonner";
import { useAuth } from "@/lib/auth";
import { cn } from "@/lib/utils";
import AIVariancePanel from "./AIVariancePanel";
import QtyInput from "@/components/shared/QtyInput";
import OpnameSubmitDialog from "./OpnameSubmitDialog";
import { batchKey, collectUpdates, filled, isFar, lineVariance, unreadableItems } from "./opnameLines";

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
      const init = {};
      (found?.lines || []).forEach(ln => {
        if (ln.batches?.length) {
          const b = {};
          ln.batches.forEach((r) => { if (r.counted_qty != null) b[batchKey(r)] = r.counted_qty; });
          if (Object.keys(b).length) init[ln.item_id] = { batches: b, notes: ln.notes || "" };
        } else if (ln.counted_qty != null) {
          init[ln.item_id] = { counted_qty: ln.counted_qty, notes: ln.notes || "" };
        }
      });
      setCounts(init);
    } catch (e) {
      // UI-07: unknown/forbidden session → render the empty state instead of an uncaught rejection
      setSess(null);
    } finally { setLoading(false); }
  }, [id]);

  useEffect(() => { load(); }, [load]);
  const { dirty, markSaved } = useDirtyState(counts, !loading && !!sess);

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
      const res = await api.patch(`/inventory/opname/${id}/lines`, { lines: updates });
      setSess(unwrap(res));
      markSaved();
      if (!quiet) toast.success("Progres disimpan");
      return true;
    } catch (e) {
      toast.error(e.response?.data?.errors?.[0]?.message || "Gagal menyimpan progres");
      return false;
    } finally { setSaving(false); }
  }

  /** Simpan → ringkasan dari server (terhadap stok saat ini) → konfirmasi di OpnameSubmitDialog. */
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
      await api.post(`/inventory/opname/${id}/submit`, { confirmed_item_ids: confirmedItemIds });
      toast.success("Opname diajukan");
      setPreview(null);
      load();
    } catch (e) {
      const err = e.response?.data?.errors?.[0];
      toast.error(err?.message || "Gagal mengajukan opname");
      // stok berubah sejak ringkasan dibuka → tampilkan ringkasan baru untuk dikonfirmasi
      if (err?.code === "OPNAME_LARGE_VARIANCE") await reviewSubmit();
    } finally { setSubmitting(false); }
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
  const editable = sess.status === "in_progress" && can("outlet.opname.execute");

  return (
    <div data-testid="opname-session-page" className="space-y-3 lg:space-y-4">
      <div>{backButton}</div>
      <div data-testid="opn-sess-header">
        <PageHeader
          icon={ClipboardCheck}
          title={`Opname ${sess.doc_no || sess.id.slice(0, 8)}`}
          subtitle={`${outletName} · periode ${sess.period || "—"}`}
          className="mb-0 md:mb-0"
          actions={<StatusPill status={sess.status} />}
        />
      </div>

      <div data-testid="opn-sess-info" className="glass-card p-4 grid grid-cols-2 md:grid-cols-5 gap-3 text-sm">
        <Field label="Outlet" value={outletName} />
        <Field label="Tanggal" value={fmtDate(sess.opname_date)} />
        <Field label="Periode" value={sess.period} />
        <Field label="Sudah dihitung" value={`${sess.counted_items || 0}/${sess.total_items || 0}`} />
        <Field label="Nilai variance" value={
          <span className={sess.total_variance_value < 0 ? "text-red-700 dark:text-red-400" : "text-emerald-700 dark:text-emerald-400"}>
            {fmtRp(sess.total_variance_value || 0)}
          </span>
        } />
      </div>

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
                render: (ln) => fmtQty(ln.system_qty || 0) },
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
                const variance = lineVariance(ln, counts[ln.item_id]);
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
                const variance = lineVariance(ln, counts[ln.item_id]);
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
        <FormActionBar dirty={dirty} hint={`${sess.counted_items || 0}/${sess.total_items || 0} item sudah dihitung`}>
          <Button onClick={() => saveProgress()} disabled={saving} variant="outline" data-testid="opn-save">
            <Save /> {saving ? "Menyimpan…" : "Simpan progres"}
          </Button>
          <Button onClick={reviewSubmit} disabled={submitting || saving} data-testid="opn-submit">
            <Send /> {submitting ? "Menyiapkan…" : "Ajukan opname"}
          </Button>
        </FormActionBar>
      )}

      <OpnameSubmitDialog preview={preview} busy={submitting} onClose={() => setPreview(null)} onConfirm={submitOpname} />

      {sess.status !== "in_progress" && (
        <div className="glass-card p-4 border-l-4 border-emerald-500 text-sm flex items-center gap-2">
          <AlertTriangle className="h-4 w-4" />
          Sesi opname ini sudah {sess.status}. Tidak bisa diedit lagi.
        </div>
      )}
    </div>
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
