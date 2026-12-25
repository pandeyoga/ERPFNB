/** Analisis AI untuk sesi Rekonsiliasi Bank: mengelompokkan mutasi yang belum cocok (payout marketplace banyak-ke-satu,
 * settlement QRIS/EDC − MDR, setoran tunai, biaya & bunga bank), menjelaskan sisanya dengan Claude, lalu membukukan
 * jurnal penyesuaian terpilih & menandai mutasi cocok. Settlement yang cocok dengan beberapa penjualan (toko/jenis/hari)
 * tidak ditebak: pengguna memilih dulu. Jurnal di atas batas kecil (server: Rp 100.000 per usulan) DIAJUKAN dan baru
 * masuk buku besar setelah diposting orang lain (SEC-2). Backend: POST /ai/finance/recon/{id}/analyze | /choose | /apply. */
import { useCallback, useEffect, useMemo, useState } from "react";
import { Sparkles, Bot } from "lucide-react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import DataTable from "@/components/shared/DataTable";
import StatusPill from "@/components/shared/StatusPill";
import CompactStatCard from "@/components/shared/CompactStatCard";
import SegmentedFilter from "@/components/shared/SegmentedFilter";
import EmptyState from "@/components/shared/EmptyState";
import api, { unwrap, unwrapError } from "@/lib/api";
import { useAuth } from "@/lib/auth";
import { fmtRp, fmtDate, fmtPct } from "@/lib/format";
import { confirmDialog } from "@/components/shared/confirmDialog";
import { hasSodOverride } from "./cashBankShared";

const STATUS = { cocok: ["confirmed", "Sudah cocok"], usulan: ["pending", "Usulan"], pilihan: ["pending", "Perlu dipilih"],
  belum: ["draft", "Belum"], diajukan: ["submitted", "Menunggu posting"] };
const SMALL_POST_LIMIT = 100000;   // cadangan bila respons lama belum memuat `batas_langsung`; hanya untuk teks konfirmasi

/** Berapa dari usulan ini yang harus diposting orang lain — urutan & jatah sama dengan server (journal_link.Allowance). */
function countSecond(rows, limit) {
  let room = limit?.sisa_hari_ini ?? Infinity;
  const per = limit?.per_jurnal ?? SMALL_POST_LIMIT;
  return rows.filter((r) => {
    const total = totalDr(r);
    if (total > Math.min(per, room)) return true;
    room -= total;
    return false;
  }).length;
}
const totalDr = (r) => (r.lines || []).reduce((n, ln) => n + (Number(ln.dr) || 0), 0);

/** Ringkasan dihitung ulang di layar sesudah memilih/membukukan (tanpa analisis ulang → tanpa biaya AI tambahan). */
function summarize(rows) {
  const n = (st) => rows.filter((r) => r.status === st).length;
  const ring = { baris: rows.length, sudah_cocok: n("cocok"), usulan: n("usulan"), pilihan: n("pilihan"), diajukan: n("diajukan"), belum: n("belum") };
  ring.persen_tertangani = rows.length ? Math.round(((ring.sudah_cocok + ring.usulan + ring.diajukan) / rows.length) * 1000) / 10 : 0;
  return ring;
}

const humanize = (s) => (s ? s.charAt(0).toUpperCase() + s.slice(1).replace(/_/g, " ") : "");

function Options({ row, busy, onChoose }) {
  const list = (row.options || []).filter((o) => row.status === "pilihan" || o.id !== row.chosen);
  if (!list.length || row.status === "cocok") return null;
  return (
    <div className="space-y-2" data-testid={`br-ai-options-${row.row_id}`}>
      <p className="font-medium">{row.status === "pilihan" ? "Pilih penjualan yang dibayar mutasi ini" : "Kemungkinan lain"}</p>
      <ul className="divide-y divide-border">
        {list.map((o) => (
          <li key={o.id} className="flex items-center justify-between gap-3 py-2">
            <span className="min-w-0">{o.explanation}</span>
            <Button size="sm" variant="outline" disabled={busy} onClick={() => onChoose(row, o)} aria-label={`Pilih ${o.explanation}`}
              data-testid={`br-ai-choose-${row.row_id}-${o.id}`}>Pilih</Button>
          </li>
        ))}
      </ul>
    </div>
  );
}

function Lines({ row, busy, onChoose }) {
  return (
    <div className="space-y-2 text-sm">
      {row.explanation && <p>{row.explanation}</p>}
      {row.ai?.penjelasan && row.ai.penjelasan !== row.explanation && (
        <p className="text-muted-foreground"><Bot className="inline h-3.5 w-3.5 mr-1" aria-hidden />{row.ai.penjelasan}{row.ai.akun ? ` — akun ${row.ai.akun}` : ""}</p>
      )}
      {row.window?.length > 0 && <p className="text-xs text-muted-foreground">Tanggal penjualan: {row.window.map((d) => fmtDate(d)).join(", ")}</p>}
      {(row.lines || []).length > 0 && (
        <ul className="text-xs tabular-nums space-y-0.5">
          {row.lines.map((ln, i) => (
            <li key={i} className="flex justify-between gap-3">
              <span className="min-w-0 truncate">{ln.coa_label || ln.coa_id}</span>
              <span>{ln.dr ? `Dr ${fmtRp(ln.dr)}` : `Cr ${fmtRp(ln.cr)}`}</span>
            </li>
          ))}
        </ul>
      )}
      <Options row={row} busy={busy} onChoose={onChoose} />
    </div>
  );
}

export default function AIReconPanel({ sessionId, open, onOpenChange, onApplied }) {
  const { user } = useAuth();
  const [res, setRes] = useState(null);
  const [busy, setBusy] = useState(false);
  const [filter, setFilter] = useState("usulan");
  const [picked, setPicked] = useState(() => new Set());

  const analyze = useCallback(async () => {
    setBusy(true); setRes(null);
    try {
      const r = unwrap(await api.post(`/ai/finance/recon/${sessionId}/analyze`, { use_ai: true }));
      setRes(r);
      setPicked(new Set(r.rows.filter((x) => x.status === "usulan" && (x.confidence ?? 0) >= 0.8).map((x) => x.row_id)));
      setFilter(r.ringkasan.usulan ? "usulan" : r.ringkasan.pilihan ? "pilihan" : "belum");
    } catch (e) { toast.error(unwrapError(e)); } finally { setBusy(false); }
  }, [sessionId]);
  useEffect(() => { if (open && sessionId) analyze(); }, [open, sessionId, analyze]);

  const choose = async (row, option) => {
    setBusy(true);
    try {
      const got = unwrap(await api.post(`/ai/finance/recon/${sessionId}/choose`,
        { analysis_id: res.analysis_id, row_id: row.row_id, option_id: option.id }));
      const rowsNew = res.rows.map((r) => (r.row_id === row.row_id ? got : r));
      const ringkasan = summarize(rowsNew);
      setRes({ ...res, rows: rowsNew, ringkasan });
      if (!ringkasan.pilihan) setFilter("usulan");
      setPicked((s) => new Set(s).add(row.row_id));
      toast.success(`${option.label} dipilih — masuk ke Usulan, tinggal dibukukan`);
    } catch (e) { toast.error(unwrapError(e)); } finally { setBusy(false); }
  };

  const apply = async () => {
    const chosen = res.rows.filter((r) => picked.has(r.row_id));
    const limit = res.batas_langsung;
    const large = countSecond(chosen, limit);
    const ok = await confirmDialog({
      title: `Bukukan ${chosen.length} jurnal penyesuaian?`, destructive: false, testId: "br-ai-apply-dialog",
      confirmText: large && !hasSodOverride(user) ? "Bukukan / ajukan" : "Bukukan",
      description: [
        `Total ${fmtRp(chosen.reduce((n, r) => n + totalDr(r), 0))}.`,
        ...(large && !hasSodOverride(user)
          ? [`${large} jurnal diajukan dulu dan baru masuk buku besar setelah diposting orang lain di Finance › Jurnal (di atas ${fmtRp(limit?.per_jurnal ?? SMALL_POST_LIMIT)}${limit ? `, atau melewati jatah langsung Anda hari ini: sisa ${fmtRp(limit.sisa_hari_ini)} dari ${fmtRp(limit.per_hari)}` : ""}).`]
          : []),
        "", ...chosen.slice(0, 5).map((r) => `• ${r.description} — ${fmtRp(totalDr(r))}`),
        ...(chosen.length > 5 ? [`• dan ${chosen.length - 5} lainnya`] : []),
      ].join("\n"),
    });
    if (!ok) return;
    setBusy(true);
    try {
      const out = unwrap(await api.post(`/ai/finance/recon/${sessionId}/apply`, { row_ids: [...picked], analysis_id: res.analysis_id }));
      if (out.posted.length) toast.success(`${out.posted.length} jurnal penyesuaian dibukukan & mutasi ditandai cocok`);
      const submitted = out.submitted || [];
      if (submitted.length) toast.info(`${submitted.length} jurnal diajukan — menunggu diposting orang lain di Finance › Jurnal`);
      if (out.failed.length) toast.error(`${out.failed.length} gagal: ${out.failed[0].error}`);
      onApplied?.();
      const done = Object.fromEntries(out.posted.map((x) => [x.row_id, x.journal]));
      const asked = new Set(submitted.map((x) => x.row_id));
      setRes((cur) => {
        const rowsNew = cur.rows.map((r) => (done[r.row_id] ? { ...r, status: "cocok", match: done[r.row_id] }
          : asked.has(r.row_id) ? { ...r, status: "diajukan" } : r));
        const spent = cur.rows.filter((r) => done[r.row_id]).reduce((n, r) => n + totalDr(r), 0);
        const left = cur.batas_langsung && { ...cur.batas_langsung, sisa_hari_ini: Math.max(cur.batas_langsung.sisa_hari_ini - spent, 0) };
        return { ...cur, rows: rowsNew, ringkasan: summarize(rowsNew), batas_langsung: left };
      });
      setPicked(new Set());
    } catch (e) { toast.error(unwrapError(e)); } finally { setBusy(false); }
  };

  const rows = useMemo(() => (res?.rows || []).filter((r) => filter === "all" || r.status === filter), [res, filter]);
  const toggle = (id) => setPicked((s) => { const n = new Set(s); n.has(id) ? n.delete(id) : n.add(id); return n; });
  const s = res?.ringkasan || {};
  const cols = [
    { key: "pick", label: "", render: (r) => (r.status === "usulan"
      ? <Checkbox checked={picked.has(r.row_id)} onCheckedChange={() => toggle(r.row_id)} onClick={(e) => e.stopPropagation()}
          aria-label={`Pilih ${r.description}`} data-testid={`br-ai-pick-${r.row_id}`} />
      : null) },
    { key: "date", label: "Tanggal", render: (r) => fmtDate(r.date) },
    { key: "description", label: "Keterangan", primary: true, render: (r) => <span className="line-clamp-2">{r.description}</span> },
    { key: "amount", label: "Nominal", numeric: true, render: (r) => fmtRp(r.amount) },
    { key: "kind", label: "Jenis", hideOnMobile: true, render: (r) => r.kind_label || humanize(r.ai?.jenis) || (r.status === "cocok" ? r.match || "—" : "—") },
    { key: "confidence", label: "Yakin", numeric: true, hideOnMobile: true, render: (r) => (r.confidence != null ? `${Math.round(r.confidence * 100)}%` : "—") },
    { key: "status", label: "Status", render: (r) => <StatusPill status={STATUS[r.status][0]} label={STATUS[r.status][1]} /> },
  ];

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="sm:max-w-5xl max-h-[90vh] overflow-y-auto" data-testid="br-ai-dialog">
        <DialogHeader>
          <DialogTitle>Analisis AI rekonsiliasi</DialogTitle>
          <DialogDescription>Usulan pencocokan & jurnal penyesuaian (komisi platform, MDR, biaya/bunga bank). Klik baris untuk melihat rincian atau memilih
            penjualannya. Tidak ada yang dibukukan sebelum Anda konfirmasi; jurnal di atas {fmtRp(SMALL_POST_LIMIT)} diajukan dan diposting orang lain.</DialogDescription>
        </DialogHeader>
        {!res ? (
          <p className="text-sm text-muted-foreground py-6 text-center">{busy ? "Menganalisis mutasi…" : "—"}</p>
        ) : (
          <div className="space-y-3">
            <div className="grid grid-cols-2 md:grid-cols-4 gap-3">
              <CompactStatCard label="Baris" value={s.baris} />
              <CompactStatCard label="Sudah cocok" value={s.sudah_cocok} tone="success" />
              <CompactStatCard label="Usulan" value={s.usulan} tone="info" />
              <CompactStatCard label="Tertangani" value={fmtPct(s.persen_tertangani, 2)} tone={s.belum || s.pilihan ? "warning" : "success"}
                sub={[s.pilihan && `${s.pilihan} perlu dipilih`, `${s.belum} belum`, s.diajukan && `${s.diajukan} diajukan`].filter(Boolean).join(" · ")} />
            </div>
            <SegmentedFilter value={filter} onChange={setFilter} ariaLabel="Filter status"
              options={[{ value: "usulan", label: `Usulan (${s.usulan})` },
                ...(s.pilihan || filter === "pilihan" ? [{ value: "pilihan", label: `Perlu dipilih (${s.pilihan})` }] : []),
                ...(s.diajukan ? [{ value: "diajukan", label: `Menunggu posting (${s.diajukan})` }] : []), { value: "belum", label: `Belum (${s.belum})` },
                { value: "cocok", label: `Cocok (${s.sudah_cocok})` }, { value: "all", label: "Semua" }]} />
            <DataTable columns={cols} rows={rows} keyField="row_id" rowTestIdPrefix="br-ai-row" loading={busy && !res} renderExpanded={(r) => <Lines row={r} busy={busy} onChoose={choose} />}
              empty={<EmptyState icon={Sparkles} title="Tidak ada baris" description="Tidak ada mutasi pada filter ini." />} />
          </div>
        )}
        <DialogFooter className="gap-2">
          <Button variant="outline" onClick={() => onOpenChange(false)}>Tutup</Button>
          <Button onClick={apply} disabled={busy || !picked.size} data-testid="br-ai-apply">
            {busy && res ? "Membukukan…" : `Bukukan ${picked.size} usulan`}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
