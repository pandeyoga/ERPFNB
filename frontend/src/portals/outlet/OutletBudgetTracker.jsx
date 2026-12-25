/**
 * Outlet — Budget Tracker.
 *
 * Outlet manager view: current week + month budget vs actual,
 * rincian semua pembelian toko (M-082), gauge per bagian, PR terbaru, dan permintaan tambahan budget.
 */
import { useEffect, useState, useCallback } from "react";
import {
  Wallet, AlertCircle, Plus,
  RefreshCw, History, MessageSquare,
} from "lucide-react";
import { Card, CardHeader, CardTitle, CardContent, CardDescription } from "@/components/ui/card";
import { Button } from "@/components/ui/button";
import { Badge } from "@/components/ui/badge";
import { Progress } from "@/components/ui/progress";
import { Tabs, TabsList, TabsTrigger } from "@/components/ui/tabs";
import {
  Dialog, DialogContent, DialogHeader, DialogTitle, DialogFooter, DialogDescription,
} from "@/components/ui/dialog";
import { MoneyInput } from "@/components/shared/NumberInput";
import { Label } from "@/components/ui/label";
import { Textarea } from "@/components/ui/textarea";
import { toast } from "sonner";
import api, { unwrap } from "@/lib/api";
import { fmtRp, todayJakartaISO, fmtPct } from "@/lib/format";
import DataTable from "@/components/shared/DataTable";
import PageHeader from "@/components/shared/PageHeader";
import StatusPill from "@/components/shared/StatusPill";
import LoadingState from "@/components/shared/LoadingState";
import {
  BUCKETS, BUCKET_LABELS, BUCKET_COLORS, SPEND_PARTS, bucketLabel,
  paceColor, paceBg, fetchMyCurrent, submitIncreaseRequest,
  fetchIncreaseRequests, monthLabel, usableRemaining,
} from "@/lib/outletBudgetApi";
import dayjs from "dayjs";
import { useOutletScopeCtx } from "./OutletScopeContext";
import { useAuth } from "@/lib/auth";
import { linesTotal, withoutPrice } from "@/portals/procurement/zeroPrice";

export default function OutletBudgetTracker() {
  const { outletId: scopeOutletId } = useOutletScopeCtx();
  const mayRequest = useAuth().can("outlet_budget.request_increase");
  const [view, setView] = useState("monthly");
  const [data, setData] = useState(null); // { outlet_id, weekly, monthly }
  const [loading, setLoading] = useState(true);
  const [recentPRs, setRecentPRs] = useState([]);
  const [myRequests, setMyRequests] = useState([]);
  const [openRequest, setOpenRequest] = useState(null); // { bucket } object
  const [reqAmount, setReqAmount] = useState("");
  const [reqReason, setReqReason] = useState("");
  const [submitting, setSubmitting] = useState(false);

  const load = useCallback(async () => {
    setLoading(true);
    try {
      const res = await fetchMyCurrent();
      const items = res.items || [];
      // Pick the budget data for the scope-selected outlet, fallback to first
      let target = null;
      if (scopeOutletId) {
        target = items.find(i => i.outlet_id === scopeOutletId) || null;
      }
      if (!target) target = items[0] || null;
      setData(target);
      const oid = target?.outlet_id;
      if (oid) {
        const prRes = await api.get("/procurement/prs", {
          params: { per_page: 10, outlet_id: oid },
        });
        setRecentPRs((unwrap(prRes) || []).slice(0, 10));
      } else {
        setRecentPRs([]);
      }
      // my pending+recent requests (filtered by outlet if scope selected)
      const reqRes = await fetchIncreaseRequests(scopeOutletId ? { outletId: scopeOutletId } : {});
      setMyRequests((reqRes.items || []).slice(0, 10));
    } catch (e) {
      toast.error("Gagal memuat budget");
    } finally {
      setLoading(false);
    }
  }, [scopeOutletId]);
  useEffect(() => { load(); }, [load]);

  const current = view === "weekly" ? data?.weekly : data?.monthly;
  const summary = current?.pace?.summary;
  const thisMonth = todayJakartaISO().slice(0, 7);
  const waiting = myRequests.find((r) => r.new_budget && r.status === "pending" && r.outlet_id === data?.outlet_id && r.period_key === thisMonth);
  const ask = (bucket) => { setOpenRequest({ bucket }); setReqAmount(""); setReqReason(""); };

  const submitReq = async () => {
    if (!openRequest) return;
    const amt = parseFloat(reqAmount);
    if (!amt || amt <= 0) {
      toast.error("Jumlah harus > 0");
      return;
    }
    if (reqReason.trim().length < 10) {
      toast.error("Alasan minimal 10 karakter");
      return;
    }
    setSubmitting(true);
    try {
      await submitIncreaseRequest({
        outlet_id: data.outlet_id,
        ...(current ? { budget_id: current.id } : { budget_id: null, period_key: thisMonth }),
        bucket: openRequest.bucket,
        requested_amount: amt,
        reason: reqReason,
      });
      toast.success("Pengajuan terkirim ke Executive.");
      setOpenRequest(null);
      setReqAmount("");
      setReqReason("");
      await load();
    } catch (e) {
      toast.error(e.response?.data?.errors?.[0]?.message || "Gagal mengirim pengajuan");
    } finally {
      setSubmitting(false);
    }
  };

  return (
    <div className="space-y-3 lg:space-y-4" data-testid="outlet-budget-tracker">
      <PageHeader
        icon={Wallet}
        title="Budget Toko"
        subtitle={`Cost control budget dari Executive — tanpa carryover (sisa hangus).${data?.outlet_name ? ` · ${data.outlet_name}` : ""}`}
        className="mb-0 md:mb-0"
        actions={
          <Button variant="outline" onClick={load} data-testid="obt-refresh">
            <RefreshCw className="h-4 w-4" /> Muat ulang
          </Button>
        }
      />

      <Tabs value={view} onValueChange={setView}>
        <TabsList aria-label="Periode budget">
          <TabsTrigger value="weekly" data-testid="tab-weekly">Mingguan</TabsTrigger>
          <TabsTrigger value="monthly" data-testid="tab-monthly">Bulanan</TabsTrigger>
        </TabsList>
      </Tabs>

      {loading ? (
        <LoadingState rows={4} />
      ) : !current ? (
        <NoBudgetCard view={view} other={view === "weekly" ? data?.monthly : data?.weekly} month={thisMonth} waiting={waiting}
          onRequest={mayRequest && data?.outlet_id ? () => ask("combined") : null} />
      ) : (
        <>
          {/* Hero summary */}
          <Card data-testid="obt-hero">
            <CardContent className="pt-4">
              <div className="flex flex-wrap items-end justify-between gap-4">
                <div>
                  <div className="text-xs uppercase tracking-wide text-muted-foreground flex items-center gap-2">
                    <span>{view === "weekly" ? "Minggu Berjalan" : "Bulan Berjalan"}</span>
                    {current.budget_mode === "combined" ? (
                      <Badge variant="outline" className="border-sky-500/40 text-sky-700 dark:text-sky-400 text-xs px-1.5 py-0">
                        Mode Gabungan
                      </Badge>
                    ) : (
                      <Badge variant="outline" className="border-emerald-500/40 text-emerald-700 dark:text-emerald-400 text-xs px-1.5 py-0">
                        Mode Per-Bucket
                      </Badge>
                    )}
                  </div>
                  <div className="text-2xl font-semibold tabular-nums mt-1" data-testid="hero-total-budget">
                    {fmtRp(summary?.total_budget)}
                  </div>
                  <div className="text-sm text-muted-foreground tabular-nums">
                    {dayjs(current.period_start).format("DD MMM YYYY")} – {dayjs(current.period_end).format("DD MMM YYYY")}
                  </div>
                  <div className="text-xs text-muted-foreground">
                    {summary?.days_elapsed}/{summary?.days_total} hari • sisa {summary?.days_remaining} hari
                  </div>
                </div>
                <div className="flex flex-wrap gap-x-6 gap-y-2 sm:text-right">
                  <div>
                    <div className="text-xs uppercase tracking-wide text-muted-foreground">Terpakai</div>
                    <div className="text-xl font-semibold tabular-nums">
                      {fmtRp(summary?.total_actual)}
                    </div>
                  </div>
                  <div>
                    <div className="text-xs uppercase tracking-wide text-muted-foreground">Sisa total toko</div>
                    <div className={`text-xl font-semibold tabular-nums ${paceColor(current.pace?.combined?.status)}`} data-testid="hero-total-remaining">
                      {fmtRp(current.pace?.combined?.remaining || 0)}
                    </div>
                  </div>
                </div>
              </div>
              <div className="mt-3">
                <Progress
                  value={Math.min(100, ((summary?.total_actual || 0) / Math.max(1, summary?.total_budget || 1)) * 100)}
                  className="h-2"
                />
              </div>
              {/* M-082: semua pembelian toko; jumlah kelimanya = Terpakai */}
              <div className="mt-3 grid grid-cols-1 lg:grid-cols-5 gap-2 text-xs" data-testid="obt-breakdown">
                {SPEND_PARTS.map((p) => (
                  <BreakdownPill key={p.key} label={p.label} value={current.actuals?.[p.key] || 0} color={BUCKET_COLORS[p.key]} testId={`obt-spend-${p.key}`} />
                ))}
              </div>
              <div className="mt-3 flex flex-wrap items-center justify-between gap-2">
                <p className="text-xs text-muted-foreground">Dihitung di periode saat diajukan, sebelum pajak; tanggal mundur tidak memindahkannya. Kas kecil tidak termasuk.</p>
                {current.budget_mode !== "combined" && mayRequest && (
                  <Button size="sm" variant="outline" onClick={() => ask("other")} data-testid="btn-request-increase-other">
                    <Plus /> Ajukan tambahan budget toko
                  </Button>
                )}
              </div>
            </CardContent>
          </Card>

          {/* Bucket cards — adaptive by mode */}
          {current.budget_mode === "combined" ? (
            <CombinedBudgetCard
              pace={current.pace?.combined}
              onRequestIncrease={mayRequest ? () => ask("combined") : null}
            />
          ) : (
            <div className="grid grid-cols-1 md:grid-cols-3 gap-3 lg:gap-4">
              {BUCKETS.map((bk) => (
                <BucketCard
                  key={bk}
                  bucket={bk}
                  pace={current.pace?.[bk]}
                  usable={usableRemaining(current.pace, bk)}
                  onRequestIncrease={mayRequest ? () => ask(bk) : null}
                />
              ))}
            </div>
          )}

          {/* Recent PRs */}
          <Card>
            <CardHeader>
              <CardTitle className="flex items-center gap-2">
                <History className="h-4 w-4" /> PR Terbaru
              </CardTitle>
              <CardDescription>10 pesanan dan purchase request toko ini yang terakhir.</CardDescription>
            </CardHeader>
            <CardContent className="overflow-x-auto">
              <DataTable
                rows={recentPRs.map((pr) => ({ ...pr, _total: linesTotal(pr.lines), _unpriced: withoutPrice(pr.lines).length > 0 }))}
                keyField="id"
                stickyHeader={false}
                rowTestIdPrefix="obt-pr-row"
                empty={<div className="py-6 text-center text-muted-foreground text-sm">Belum ada PR.</div>}
                columns={[
                  { key: "date", label: "Tanggal", primary: true,
                    render: (pr) => <span className="text-xs">{pr.request_date || dayjs(pr.created_at).format("YYYY-MM-DD")}</span> },
                  { key: "doc_no", label: "No. Dokumen",
                    render: (pr) => <span className="text-xs font-medium tabular-nums">{pr.doc_no}</span> },
                  { key: "source", label: "Sumber",
                    render: (pr) => (
                      <Badge variant="outline" style={{ borderColor: BUCKET_COLORS[(pr.source || "").toLowerCase()] || BUCKET_COLORS.other }}>
                        {BUCKETS.includes((pr.source || "").toLowerCase()) ? pr.source.toUpperCase() : "Permintaan lain"}
                      </Badge>
                    ) },
                  { key: "status", label: "Status",
                    render: (pr) => <StatusPill status={pr.status} /> },
                  { key: "_total", label: "Total", numeric: true, sortable: true,
                    render: (pr) => (pr._unpriced ? "Harga belum diketahui" : fmtRp(pr._total)) },
                ]}
              />
            </CardContent>
          </Card>

          {/* My increase requests */}
          <Card>
            <CardHeader>
              <CardTitle className="flex items-center gap-2">
                <MessageSquare className="h-4 w-4" /> Pengajuan Penambahan Saya
              </CardTitle>
              <CardDescription>Status pengajuan penambahan budget yang Anda kirim ke Executive.</CardDescription>
            </CardHeader>
            <CardContent className="overflow-x-auto">
              <DataTable
                rows={myRequests}
                keyField="id"
                stickyHeader={false}
                rowTestIdPrefix="obt-req-row"
                empty={<div className="py-6 text-center text-muted-foreground text-sm">Belum ada pengajuan.</div>}
                columns={[
                  { key: "requested_at", label: "Tanggal", primary: true, sortable: true,
                    render: (r) => <span className="text-xs whitespace-nowrap">{dayjs(r.requested_at).format("DD MMM HH:mm")}</span> },
                  { key: "bucket", label: "Bucket",
                    render: (r) => (
                      <Badge variant="outline" style={{ borderColor: BUCKET_COLORS[r.bucket] }}>
                        {bucketLabel(r.bucket)}
                      </Badge>
                    ) },
                  { key: "requested_amount", label: "Diminta", numeric: true, sortable: true,
                    render: (r) => fmtRp(r.requested_amount) },
                  { key: "approved_amount", label: "Disetujui", numeric: true,
                    render: (r) => r.approved_amount != null ? fmtRp(r.approved_amount) : "—" },
                  { key: "status", label: "Status",
                    render: (r) => <StatusPill status={r.status} /> },
                  { key: "reason", label: "Alasan",
                    render: (r) => <span className="text-xs max-w-[260px] truncate inline-block align-middle">{r.reason}</span> },
                ]}
              />
            </CardContent>
          </Card>
        </>
      )}

      {/* Increase request dialog */}
      <Dialog open={!!openRequest} onOpenChange={(o) => !o && setOpenRequest(null)}>
        <DialogContent>
          <DialogHeader>
            <DialogTitle>
              {current ? `Ajukan Penambahan Budget ${bucketLabel(openRequest?.bucket)}` : `Minta budget toko ${monthLabel(thisMonth)}`}
            </DialogTitle>
            <DialogDescription>
              {current
                ? "Executive akan meninjau pengajuan ini. Jika disetujui, budget langsung bertambah dan pembelian bisa diteruskan."
                : "Isi budget untuk seluruh pembelian toko bulan ini, termasuk yang sudah dibelanjakan. Budget berlaku setelah disetujui Executive."}
            </DialogDescription>
          </DialogHeader>
          <div className="space-y-3">
            <div>
              <Label htmlFor="req-amount" className="text-xs md:text-sm font-medium">Jumlah yang dibutuhkan (Rp) *</Label>
              <MoneyInput
                id="req-amount"
                value={reqAmount} onValueChange={setReqAmount}
                placeholder="Misal: 5.000.000" className="mt-1"
                data-testid="input-req-amount"
              />
            </div>
            <div>
              <Label htmlFor="req-reason" className="text-xs md:text-sm font-medium">Alasan * (minimal 10 karakter)</Label>
              <Textarea
                id="req-reason" rows={3} value={reqReason}
                onChange={(e) => setReqReason(e.target.value)}
                placeholder="Misal: Promo akhir pekan menambah demand sayur dan daging 30%…"
                className="mt-1"
                data-testid="input-req-reason"
              />
            </div>
          </div>
          <DialogFooter>
            <Button variant="outline" onClick={() => setOpenRequest(null)} disabled={submitting}>Batal</Button>
            <Button onClick={submitReq} disabled={submitting} data-testid="btn-submit-request">
              {submitting ? "Mengirim…" : "Kirim Pengajuan"}
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </div>
  );
}

function CombinedBudgetCard({ pace, onRequestIncrease }) {
  const pct = pace?.pct_used || 0;
  const status = pace?.status || "green";
  return (
    <Card className={`border ${paceBg(status)}`} data-testid="bucket-card-combined">
      <CardHeader>
        <CardTitle className="flex items-center justify-between">
          <span className="text-sky-700 dark:text-sky-400">Budget Gabungan</span>
          <Badge variant="outline" className={paceColor(status)}>{fmtPct(pct, 0)}</Badge>
        </CardTitle>
        <CardDescription className="text-xs">
          Satu budget yang dipakai bersama oleh semua pembelian toko.
        </CardDescription>
      </CardHeader>
      <CardContent className="space-y-3">
        <div className="flex items-end justify-between gap-4 flex-wrap">
          <div>
            <div className="text-2xl font-semibold tabular-nums text-sky-700 dark:text-sky-400">
              {fmtRp(pace?.remaining || 0)}
            </div>
            <div className="text-xs text-muted-foreground">sisa dari {fmtRp(pace?.budget || 0)}</div>
          </div>
          <div className="text-right">
            <div className="text-xs uppercase tracking-wide text-muted-foreground">Aktual</div>
            <div className="text-lg font-semibold tabular-nums">{fmtRp(pace?.actual || 0)}</div>
            <div className="text-xs text-muted-foreground">Proyeksi: {fmtRp(pace?.projected_eop || 0)}</div>
          </div>
        </div>
        <Progress value={Math.min(100, pct)} className="h-2.5" />
        {onRequestIncrease && (
          <Button
            size="sm" variant="outline" className="w-full gap-1 mt-1"
            onClick={onRequestIncrease}
            data-testid="btn-request-increase-combined"
          >
            <Plus className="h-3.5 w-3.5" /> Ajukan Penambahan
          </Button>
        )}
      </CardContent>
    </Card>
  );
}

function BreakdownPill({ label, value, color, testId }) {
  return (
    <div className="flex items-center justify-between gap-2 rounded-md px-2 py-1.5 bg-muted/30 lg:flex-col lg:items-start lg:gap-0.5" data-testid={testId}>
      <span className="inline-flex items-center gap-1.5 text-muted-foreground">
        <span className="h-2 w-2 rounded-full shrink-0" style={{ backgroundColor: color }} aria-hidden />{label}
      </span>
      <span className="tabular-nums font-medium">{fmtRp(value)}</span>
    </div>
  );
}

function BucketCard({ bucket, pace, usable, onRequestIncrease }) {
  const color = BUCKET_COLORS[bucket];
  const label = BUCKET_LABELS[bucket];
  const pct = pace?.pct_used || 0;
  const status = pace?.status || "green";
  return (
    <Card className={`border ${paceBg(status)}`} data-testid={`bucket-card-${bucket}`}>
      <CardHeader>
        <CardTitle className="flex items-center justify-between">
          <span className="inline-flex items-center gap-2 uppercase tracking-wide">
            <span className="h-2.5 w-2.5 rounded-full" style={{ backgroundColor: color }} aria-hidden />{bucket}
          </span>
          <Badge variant="outline" className={paceColor(status)}>{fmtPct(pct, 0)}</Badge>
        </CardTitle>
        <CardDescription className="text-xs">{label}</CardDescription>
      </CardHeader>
      <CardContent className="space-y-2">
        <div>
          <div className="text-xl font-semibold tabular-nums" data-testid={`bucket-remaining-${bucket}`}>
            {fmtRp(usable.value)}
          </div>
          <div className="text-xs text-muted-foreground">
            sisa dari {fmtRp(pace?.budget || 0)}{usable.limited && <span className="text-amber-800 dark:text-amber-400">, dibatasi sisa total toko</span>}
          </div>
        </div>
        <Progress value={Math.min(100, pct)} className="h-2" />
        <div className="text-xs flex items-center justify-between text-muted-foreground">
          <span>Aktual: {fmtRp(pace?.actual || 0)}</span>
          <span>Proyeksi: {fmtRp(pace?.projected_eop || 0)}</span>
        </div>
        {onRequestIncrease && (
          <Button
            size="sm" variant="outline" className="w-full gap-1 mt-1"
            onClick={onRequestIncrease}
            data-testid={`btn-request-increase-${bucket}`}
          >
            <Plus className="h-3.5 w-3.5" /> Ajukan Penambahan
          </Button>
        )}
      </CardContent>
    </Card>
  );
}

/** `other` = budget periode lainnya (bulanan bila tab mingguan, dan sebaliknya): bila ada, itulah yang dipakai. */
function NoBudgetCard({ view, other, month, waiting, onRequest }) {
  if (other) {
    return (
      <Card data-testid="no-budget-card">
        <CardContent className="pt-4 text-center text-sm text-muted-foreground">
          Toko ini memakai budget {view === "weekly" ? "bulanan" : "mingguan"}. Buka tab {view === "weekly" ? "Bulanan" : "Mingguan"} untuk melihat sisanya.
        </CardContent>
      </Card>
    );
  }
  return (
    <Card className="border-amber-500/30 bg-amber-500/5" data-testid="no-budget-card">
      <CardContent className="pt-4 text-center space-y-2">
        <AlertCircle className="h-8 w-8 text-amber-800 dark:text-amber-400 mx-auto" />
        <div className="text-base font-semibold">
          Budget {monthLabel(month)} belum ditetapkan
        </div>
        <div className="text-sm text-muted-foreground max-w-md mx-auto">
          Pesanan dapur, bar, dan floor ditahan sampai budget ditetapkan, begitu juga pembelian lain bila toko ini sudah
          pernah dianggarkan.{!waiting && !onRequest && " Minta manajer toko mengajukan budgetnya di layar ini."}
        </div>
        {waiting ? (
          <div className="text-sm font-medium" data-testid="no-budget-waiting">
            Permintaan budget {fmtRp(waiting.requested_amount)} sudah dikirim dan menunggu keputusan Executive.
          </div>
        ) : onRequest && (
          <Button onClick={onRequest} data-testid="btn-request-first-budget"><Plus /> Minta budget bulan ini</Button>
        )}
      </CardContent>
    </Card>
  );
}
