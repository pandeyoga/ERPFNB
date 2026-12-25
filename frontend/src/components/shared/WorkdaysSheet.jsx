/** WorkdaysSheet — hari kerja satu toko & bulan, dasar pembagian service charge (M-362).
 *
 * Dipakai manajer toko (/outlet/workdays) dan HR (`review`, dari tab Service Charge). Kosong berarti belum diisi, bukan 0.
 * Sesudah dikirim hanya HR yang bisa membetulkan; server mencatat tiap perubahannya. Batas hari tiap orang dihitung server.
 */
import { useCallback, useEffect, useState } from "react";
import { Send, Undo2, Users } from "lucide-react";
import { toast } from "sonner";
import api, { unwrap, unwrapError } from "@/lib/api";
import { Button } from "@/components/ui/button";
import AsyncButton from "@/components/shared/AsyncButton";
import EmptyState from "@/components/shared/EmptyState";
import LoadingState from "@/components/shared/LoadingState";
import QtyInput from "@/components/shared/QtyInput";
import StatusPill from "@/components/shared/StatusPill";
import { FormActionBar } from "@/components/shared/UnsavedChanges";
import { confirmDialog, promptDialog } from "@/components/shared/confirmDialog";
import { fmtDateTime, fmtQty, parseQty, periodJakarta, periodLabel } from "@/lib/format";

/** Status lembar → [kunci StatusPill, label]. */
export const WORKDAYS_STATUS = {
  empty: ["pending", "Belum diisi"], draft: ["draft", "Belum dikirim"], submitted: ["submitted", "Sudah dikirim ke HR"],
  no_staff: ["warn", "Belum ada karyawan"], returned: ["returned", "Dikembalikan ke toko"],
};
/** Dikembalikan HR = masih draf, tetapi berbeda bagi yang membaca: ada yang harus dibetulkan toko. */
export const workdaysPill = (s) => WORKDAYS_STATUS[s.status === "draft" && s.return_reason ? "returned" : s.status];
const dayText = (d) => (d == null ? "kosong" : fmtQty(d));

function problemOf(value, row) {
  if (value == null) return null;
  if (Number.isNaN(value) || value < 0) return "Belum benar";
  if (value * 2 !== Math.round(value * 2)) return "Bulat atau setengah hari, mis. 12 atau 12,5";
  return value > row.max_days ? `Paling banyak ${row.max_days} hari` : null;
}

export default function WorkdaysSheet({ period, outletId, review = false, onSaved }) {
  const [sheet, setSheet] = useState(null);
  const [error, setError] = useState(null);
  const [edits, setEdits] = useState({});

  const load = useCallback(() => {
    let off = false;
    setSheet(null); setError(null); setEdits({});
    api.get("/hr/workdays", { params: { period, outlet_id: outletId }, scope: false })
      .then((r) => { if (!off) setSheet(unwrap(r)); })
      .catch((e) => { if (!off) setError(unwrapError(e)); });
    return () => { off = true; };
  }, [period, outletId]);
  useEffect(load, [load]);

  if (error) return <EmptyState icon={Users} title="Hari kerja tidak bisa dimuat" description={error} action={<Button size="sm" variant="outline" onClick={load}>Coba lagi</Button>} />;
  if (!sheet) return <LoadingState rows={5} />;
  if (!sheet.rows.length) {
    return (
      <EmptyState icon={Users} title={`${sheet.outlet_name} belum punya karyawan di ${periodLabel(period)}`}
        description={review ? "Isi Karyawan toko ini dulu. Sampai diisi, service charge-nya ditahan."
          : "Minta HR mendaftarkan karyawan toko ini. Sampai didaftarkan, service charge-nya ditahan."} />
    );
  }

  const sent = sheet.status === "submitted";
  const readOnly = sheet.booked || (sent && !review);
  const rows = sheet.rows.map((r) => {
    const text = edits[r.employee_id] ?? r.days ?? "";
    const value = parseQty(text);
    return { ...r, text, value, problem: problemOf(value, r) };
  });
  const changed = rows.filter((r) => r.value !== r.days);
  const wrong = rows.some((r) => r.problem);
  const missing = rows.filter((r) => r.value == null).length;
  const total = rows.reduce((s, r) => s + (r.problem ? 0 : r.value || 0), 0);

  const save = async (submit) => {
    if (submit && !(await confirmDialog({
      title: review ? "Tandai hari kerja lengkap?" : "Kirim hari kerja ke HR?", destructive: false,
      description: `${rows.length} orang, ${fmtQty(total)} hari kerja di ${periodLabel(period)}. ${period >= periodJakarta()
        ? `${periodLabel(period)} belum selesai, jadi hari kerja sampai akhir bulan belum tentu benar. Sebaiknya kirim sesudah bulannya habis. ` : ""}${review
        ? "Sesudah ini service charge bisa dihitung." : "Sesudah dikirim, hanya HR yang bisa mengubahnya."}`,
      confirmText: review ? "Tandai lengkap" : "Kirim ke HR", testId: "workdays-send-confirm",
    }))) return;
    try {
      const saved = unwrap(await api.put("/hr/workdays", {
        period, outlet_id: outletId, submit, rows: changed.map((r) => ({ employee_id: r.employee_id, days: r.value })),
      }));
      setSheet(saved); setEdits({});
      toast.success(submit && !review ? "Hari kerja dikirim ke HR" : "Hari kerja disimpan");
      onSaved?.(saved);
    } catch (e) { toast.error(unwrapError(e)); }
  };

  const giveBack = async () => {
    const reason = await promptDialog({
      title: "Kembalikan ke toko?", label: "Apa yang harus dibetulkan", multiline: true, minLength: 5, destructive: false,
      description: "Manajer toko dikabari dan bisa mengubah lagi. Service charge bulan ini ditahan sampai dikirim ulang.",
      confirmText: "Kembalikan", cancelText: "Kembali", testId: "workdays-return-dialog",
    });
    if (!reason) return;
    try {
      const saved = unwrap(await api.post("/hr/workdays/return", { period, outlet_id: outletId, reason }));
      setSheet(saved); setEdits({});
      toast.success("Hari kerja dikembalikan ke toko");
      onSaved?.(saved);
    } catch (e) { toast.error(unwrapError(e)); }
  };

  const [pill, label] = workdaysPill(sheet);
  const hint = missing ? `${missing} orang belum diisi. Isi 0 bila tidak bekerja sama sekali.` : `${rows.length} orang, ${fmtQty(total)} hari kerja.`;
  return (
    <div className="space-y-3" data-testid="workdays-sheet">
      {!sent && sheet.return_reason && (
        <p className="rounded-lg border border-amber-500/40 bg-amber-500/10 p-3 text-xs text-amber-800 dark:text-amber-400" data-testid="workdays-returned">
          Dikembalikan {sheet.returned_by_name || "HR"}: {sheet.return_reason}. {review ? "Menunggu manajer toko mengirim lagi." : "Betulkan, lalu kirim lagi."}
        </p>
      )}
      <div className="glass-card overflow-hidden">
        <div className="flex flex-wrap items-center gap-x-3 gap-y-1 p-3 border-b border-border/50 text-sm">
          <StatusPill status={sheet.booked ? "posted" : pill} label={sheet.booked ? "Sudah dibukukan" : label} />
          <span className="text-muted-foreground" data-testid="workdays-hint">
            {sheet.booked ? "Service charge bulan ini sudah dibukukan, jadi hari kerjanya terkunci."
              : sent && !review ? "Bila ada yang keliru, minta HR membetulkannya atau mengembalikannya." : hint}
          </span>
        </div>
        <ul className="divide-y divide-border/50">
          {rows.map((r) => (
            <li key={r.employee_id} className="flex items-center gap-3 px-3 py-2">
              <div className="min-w-0 flex-1">
                <p className="text-sm font-medium break-words" id={`wd-${r.employee_id}`}>{r.employee_name}</p>
                <p className="text-xs text-muted-foreground">
                  {[r.position, r.note && `${r.note}${r.note === "cuti" ? "" : `, paling banyak ${r.max_days} hari`}`].filter(Boolean).join(" · ")}
                </p>
                {r.problem && <p className="text-xs text-destructive" data-testid={`workdays-problem-${r.employee_id}`}>{r.problem}</p>}
              </div>
              {readOnly ? <span className="text-sm tabular-nums whitespace-nowrap">{dayText(r.days)} hari</span> : (
                <div className="flex items-center gap-2">
                  <QtyInput className="w-20" value={r.text} aria-labelledby={`wd-${r.employee_id}`} aria-invalid={!!r.problem}
                    onChange={(v) => setEdits((s) => ({ ...s, [r.employee_id]: v }))} testId={`workdays-${r.employee_id}`} />
                  <span className="text-sm text-muted-foreground">hari</span>
                </div>
              )}
            </li>
          ))}
        </ul>
      </div>
      {sheet.gone?.length > 0 && (
        <p className="text-xs text-amber-800 dark:text-amber-400">
          Pernah diisi tetapi sekarang tidak tercatat di toko ini, jadi tidak ikut dibagi: {sheet.gone.join(", ")}.
        </p>
      )}
      {sheet.submitted_at && (
        <p className="text-xs text-muted-foreground">Dikirim {sheet.submitted_by_name || ""} {fmtDateTime(sheet.submitted_at)}.</p>
      )}
      {sheet.changes?.length > 0 && (
        <ul className="text-xs text-muted-foreground space-y-1" aria-label="Pembetulan HR" data-testid="workdays-changes">
          {sheet.changes.map((c, i) => (
            <li key={i}>{fmtDateTime(c.at)} · {c.by_name || "HR"}: {c.employee_name} {dayText(c.from)} menjadi {dayText(c.to)} hari</li>
          ))}
        </ul>
      )}
      {!readOnly && (
        <FormActionBar dirty={changed.length > 0 || wrong} hint={hint} testId="workdays-actions">
          {sent && (
            <AsyncButton variant="outline" onClick={giveBack} data-testid="workdays-return"><Undo2 /> Kembalikan ke toko</AsyncButton>
          )}
          <AsyncButton variant={sent ? "default" : "outline"} disabled={!changed.length || wrong || (sent && missing > 0)}
            onClick={() => save(false)} data-testid="workdays-save">{sent ? "Simpan pembetulan" : "Simpan"}</AsyncButton>
          {!sent && (
            <AsyncButton disabled={wrong || missing > 0} title={missing ? hint : undefined} onClick={() => save(true)} data-testid="workdays-send">
              <Send /> {review ? "Tandai lengkap" : "Kirim ke HR"}
            </AsyncButton>
          )}
        </FormActionBar>
      )}
    </div>
  );
}
