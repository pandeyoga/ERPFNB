/** Asisten tutup buku: checklist kesiapan per periode (daftar cek yang sama dengan Closing Wizard, dihitung server),
 * fluktuasi akun vs bulan lalu (rentang hari yang sama selama bulannya masih berjalan; label dari server), dan ringkasan
 * AI opsional.
 * Backend: GET /ai/finance/close/{period}?ai=. */
import { useEffect, useMemo, useState } from "react";
import { useNavigate } from "react-router-dom";
import { ClipboardList, Sparkles, ArrowRight } from "lucide-react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { Card, CardTitle } from "@/components/ui/card";
import StatusPill from "@/components/shared/StatusPill";
import SimpleSelect from "@/components/shared/SimpleSelect";
import DataTable from "@/components/shared/DataTable";
import Markdown from "@/components/ai/Markdown";
import api, { unwrap, unwrapError } from "@/lib/api";
import { useAuth } from "@/lib/auth";
import { canOpenPath } from "@/lib/unifiedNav";
import { fmtRp } from "@/lib/format";
import { hasSodOverride } from "./cashBankShared";

const PILL = { beres: ["confirmed", "Beres"], info: ["submitted", "Perlu dilihat"], warning: ["pending", "Belum beres"], kritis: ["rejected", "Wajib"] };
const PERIOD_STATUS = { open: "terbuka", closed: "ditutup", locked: "terkunci" };

function lastMonths(n = 6) {
  const out = [];
  const d = new Date();
  for (let i = 0; i < n; i++) {
    const m = new Date(d.getFullYear(), d.getMonth() - i, 1);
    const v = `${m.getFullYear()}-${String(m.getMonth() + 1).padStart(2, "0")}`;
    out.push({ value: v, label: m.toLocaleDateString("id-ID", { month: "long", year: "numeric" }) });
  }
  return out;
}

export default function CloseAssistantCard() {
  const { user, can } = useAuth();
  const navigate = useNavigate();
  const months = useMemo(() => lastMonths(), []);
  const [period, setPeriod] = useState(months[0].value);
  const [data, setData] = useState(null);
  const [aiBusy, setAiBusy] = useState(false);
  const [accr, setAccr] = useState(null);
  const [posting, setPosting] = useState("");

  useEffect(() => {
    setData(null);
    api.get(`/ai/finance/close/${period}`, { scope: false }).then((r) => setData(unwrap(r)))
      .catch((e) => { toast.error(unwrapError(e)); setData({ checklist: [], fluktuasi: [] }); });
    setAccr(null);
    api.get(`/ai/finance/close/${period}/accruals`, { scope: false }).then((r) => setAccr(unwrap(r))).catch(() => setAccr({ usulan: [] }));
  }, [period]);

  // accrual + jurnal balik awal bulan berikutnya → dua jurnal manual (izin & validasi jurnal tetap berlaku)
  const book = async (p) => {
    setPosting(p.journal.description);
    try {
      // SoD P3 / L-42: tanpa izin override, jurnal diajukan dan diposting pengguna lain
      const extra = hasSodOverride(user) ? {} : { submit: true };
      await api.post("/finance/journals/manual", { ...p.journal, ...extra });
      await api.post("/finance/journals/manual", { ...p.reversal, ...extra });
      toast.success(extra.submit ? "Accrual & jurnal balik diajukan — menunggu diposting" : "Accrual & jurnal balik dibukukan");
      setAccr((a) => ({ ...a, usulan: a.usulan.map((x) => (x === p ? { ...x, sudah_dibukukan: true } : x)) }));
    } catch (e) { toast.error(unwrapError(e)); } finally { setPosting(""); }
  };

  const explain = async () => {
    setAiBusy(true);
    try { setData(unwrap(await api.get(`/ai/finance/close/${period}`, { params: { ai: true }, scope: false }))); }
    catch (e) { toast.error(unwrapError(e)); } finally { setAiBusy(false); }
  };
  const open = (path) => path && canOpenPath(user, path.split("?")[0]);

  return (
    <Card className="p-4 space-y-3" data-testid="close-assistant">
      <div className="flex flex-wrap items-center gap-2">
        <ClipboardList className="h-4 w-4 text-muted-foreground" aria-hidden />
        <CardTitle className="text-base flex-1 min-w-0">Kesiapan tutup buku</CardTitle>
        <SimpleSelect value={period} onValueChange={setPeriod} options={months} ariaLabel="Periode" className="w-44" />
        <Button size="sm" variant="outline" onClick={explain} disabled={aiBusy || !data} data-testid="close-ai-explain">
          <Sparkles className="h-3.5 w-3.5" /> {aiBusy ? "Menganalisis…" : "Ringkasan AI"}
        </Button>
      </div>
      {!data ? <p className="text-sm text-muted-foreground">Memuat…</p> : (
        <>
          <p className="text-sm">
            Periode <b>{PERIOD_STATUS[data.status_periode] || "—"}</b> ·{" "}
            {data.siap_tutup ? <span className="text-emerald-700 dark:text-emerald-400">semua cek beres</span>
              : <span className="text-amber-800 dark:text-amber-400">{data.belum_beres ?? "—"} hal belum beres</span>}
            {data.perlu_dilihat > 0 && <span className="text-muted-foreground"> · {data.perlu_dilihat} perlu dilihat</span>}
          </p>
          <ul className="divide-y divide-border" data-testid="close-checklist">
            {(data.checklist || []).map((i) => (
              <li key={i.key} className="flex items-center gap-3 py-2">
                <StatusPill status={PILL[i.status]?.[0] || "draft"} label={PILL[i.status]?.[1] || i.status} />
                <div className="flex-1 min-w-0">
                  <div className="text-sm font-medium">{i.judul}{i.jumlah ? ` (${i.jumlah})` : ""}</div>
                  {(i.rincian || i.nominal) && (
                    <div className="text-xs text-muted-foreground truncate">{[i.rincian, i.nominal ? fmtRp(i.nominal) : null].filter(Boolean).join(" · ")}</div>
                  )}
                </div>
                {i.status !== "beres" && open(i.halaman) && (
                  <Button size="sm" variant="ghost" onClick={() => navigate(i.halaman)} aria-label={`Buka: ${i.judul}`}>
                    Buka <ArrowRight className="h-3.5 w-3.5" />
                  </Button>
                )}
              </li>
            ))}
          </ul>
          {(data.fluktuasi || []).length > 0 && (
            <div className="space-y-2">
              <h4 className="text-sm font-medium">
                Fluktuasi akun {data.pembanding?.label || "vs bulan lalu"} (≥ 20% & ≥ Rp1 jt)
              </h4>
              <DataTable keyField="akun" rows={data.fluktuasi} rowTestIdPrefix="close-flux" loading={!data}
                empty={<p className="p-3 text-sm text-muted-foreground">Tidak ada fluktuasi besar.</p>}
                columns={[
                  { key: "akun", label: "Akun", primary: true },
                  { key: "periode_ini", label: data.pembanding?.current_label || "Periode ini", numeric: true, render: (r) => fmtRp(r.periode_ini) },
                  { key: "periode_lalu", label: data.pembanding?.previous_label || "Bulan lalu", numeric: true, hideOnMobile: true, render: (r) => fmtRp(r.periode_lalu) },
                  { key: "persen", label: "Perubahan", numeric: true, render: (r) => (r.persen != null ? `${r.persen > 0 ? "+" : ""}${r.persen}%` : "baru") },
                ]} />
            </div>
          )}
          {(accr?.usulan || []).length > 0 && (
            <div className="space-y-2" data-testid="close-accruals">
              <h4 className="text-sm font-medium">Usulan accrual (beban rutin & gaji belum tercatat) · {fmtRp(accr.total)}</h4>
              <DataTable rows={accr.usulan.map((p, i) => ({ ...p, _k: i }))} keyField="_k" rowTestIdPrefix="close-accrual" loading={!accr}
                empty={<p className="p-3 text-sm text-muted-foreground">Tidak ada usulan.</p>}
                columns={[
                  { key: "akun", label: "Akun", primary: true, render: (r) => <span>{r.akun}{r.toko ? ` · ${r.toko}` : ""}</span> },
                  { key: "nominal", label: "Nominal", numeric: true, render: (r) => fmtRp(r.nominal) },
                  { key: "dasar", label: "Dasar", hideOnMobile: true, render: (r) => <span className="text-xs">{r.dasar}</span> },
                ]}
                rowAction={(r) => (r.sudah_dibukukan ? <StatusPill status="posted" label="Dibukukan" />
                  : can("finance.journal_entry.create") ? (
                    <Button size="sm" variant="outline" onClick={() => book(accr.usulan[r._k])} disabled={!!posting} data-testid={`close-accrual-book-${r._k}`}>
                      {posting === r.journal.description ? "Membukukan…" : "Bukukan"}
                    </Button>) : null)} />
            </div>
          )}
          {data.penjelasan_ai && (
            <div className="rounded-md bg-muted/50 p-3 text-sm" data-testid="close-ai-text">
              <Markdown text={data.penjelasan_ai} onNavigate={(p) => navigate(p)} />
            </div>
          )}
        </>
      )}
    </Card>
  );
}
