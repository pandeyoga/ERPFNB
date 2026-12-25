/**
 * Cash Position — saldo kas & bank menurut PEMBUKUAN (M-005) per jenis akun, di sampingnya saldo menurut bank + selisih;
 * uang toko yang tertahan (M-006); ramalan 30/60/90 hari dengan & tanpa perkiraan penjualan (M-002).
 */
import { useEffect, useState } from "react";
import {
  Wallet, Banknote, Coins, CreditCard, Smartphone, Building2, Link2,
  TrendingUp, TrendingDown, RefreshCw, FileSpreadsheet, Plus, History,
  AlertTriangle, CheckCircle2, AlertCircle,
} from "lucide-react";
import {
  ResponsiveContainer, LineChart, Line, XAxis, YAxis, Tooltip, ReferenceLine, CartesianGrid, Legend,
} from "recharts";
import api, { unwrap } from "@/lib/api";
import PageHeader from "@/components/shared/PageHeader";
import CompactStatCard from "@/components/shared/CompactStatCard";
import { ScopeNote } from "@/components/shared/ScopeControls";
import LoadingState from "@/components/shared/LoadingState";
import EmptyState from "@/components/shared/EmptyState";
import DataTable from "@/components/shared/DataTable";
import { GlassTooltip } from "@/components/shared/charts/chartKit";
import UpdateBalanceModal, { LinkAccountDialog } from "@/components/shared/UpdateBalanceModal";
import CashCsvUploader from "@/components/shared/CashCsvUploader";
import HeldMoneyAlert from "@/components/shared/HeldMoneyAlert";
import { Button } from "@/components/ui/button";
import SegmentedFilter from "@/components/shared/SegmentedFilter";
import { Badge } from "@/components/ui/badge";
import {
  Dialog, DialogContent, DialogHeader, DialogTitle,
} from "@/components/ui/dialog";
import { fmtRp, fmtDate, fmtDateTime, fmtNumber } from "@/lib/format";
import { toast } from "sonner";
import { cn } from "@/lib/utils";
import { useAuth } from "@/lib/auth";
import useOutletScope from "@/hooks/useOutletScope";

const TYPE_META = {
  bank:        { label: "Bank",       icon: Building2,  tone: "text-indigo-700 bg-indigo-50 dark:bg-indigo-950/40 dark:text-indigo-300" },
  cash:        { label: "Kas di tangan", icon: Coins, tone: "text-sky-700 bg-sky-50 dark:bg-sky-950/40 dark:text-sky-300" },
  petty_cash:  { label: "Petty Cash", icon: Banknote,   tone: "text-amber-700 bg-amber-50 dark:bg-amber-950/40 dark:text-amber-300" },
  ewallet:     { label: "E-Wallet",   icon: Smartphone, tone: "text-emerald-700 bg-emerald-50 dark:bg-emerald-950/40 dark:text-emerald-300" },
};

const HEALTH_TONE = {
  green: "bg-emerald-100 text-emerald-800 border-emerald-200 dark:border-emerald-500/30 dark:bg-emerald-950/40 dark:text-emerald-300",
  amber: "bg-amber-100 text-amber-800 border-amber-200 dark:border-amber-500/30 dark:bg-amber-950/40 dark:text-amber-300",
  red:   "bg-rose-100 text-rose-800 border-rose-200 dark:border-rose-500/30 dark:bg-rose-950/40 dark:text-rose-300",
};

const HEALTH_ICON = { green: CheckCircle2, amber: AlertCircle, red: AlertTriangle };

/** Saldo pembanding di bawah saldo pembukuan: tanggal, sumber, dan selisihnya. Kas toko & kas kecil tidak punya bank. */
function BankLine({ bank, code, inBank }) {
  if (!bank) return <div className="text-xs text-muted-foreground" data-testid={`cash-bank-${code}`}>Belum ada saldo dari bank</div>;
  const source = bank.source === "statement" ? "mutasi bank" : "diketik";
  return (
    <div className="text-xs text-muted-foreground" data-testid={`cash-bank-${code}`}>
      <div>{inBank ? "Menurut bank" : "Menurut catatan rekening"} {fmtRp(bank.balance)}{bank.date ? ` per ${fmtDate(bank.date)}` : ""} ({source})</div>
      {bank.difference
        ? <div className="font-medium text-amber-800 dark:text-amber-400">Selisih {fmtRp(bank.difference)}</div>
        : <div className="text-emerald-700 dark:text-emerald-400">Cocok dengan pembukuan</div>}
    </div>
  );
}

/** Keterangan ramalan: apa yang dihitung dan dari data tanggal berapa. */
function estimateText(est) {
  if (!est) return null;
  if (est.available) {
    return `Perkiraan penjualan ${fmtRp(est.daily)}/hari = rata-rata ${fmtDate(est.date_from)} s.d. ${fmtDate(est.date_to)} (${est.days} hari), tanpa service charge & pajak. Ini perkiraan, bukan uang yang sudah pasti.`;
  }
  return `Penjualan belum diperkirakan: baru ${est.reported_days} hari yang laporannya lengkap, minimal ${est.min_days} hari. Sementara ini hanya uang keluar yang dihitung.`;
}

/**
 * Dipakai di /finance/cash-position, /owner/cash, dan tab "Cash position" Payments hub.
 * `embedded` → tanpa PageHeader (hub sudah punya <h1>), aksi pindah ke toolbar ringkas.
 */
export default function CashPosition({ embedded = false }) {
  const { can } = useAuth();
  const canUpdate = can("finance.cash.update");
  const { belowGroup } = useOutletScope();
  const [position, setPosition] = useState(null);
  const [projection, setProjection] = useState(null);
  const [loading, setLoading] = useState(true);
  const [days, setDays] = useState(30);
  const [selected, setSelected] = useState(null);
  const [linking, setLinking] = useState(null);
  const [showCsv, setShowCsv] = useState(false);
  const [showCreate, setShowCreate] = useState(false);
  const [historyAcc, setHistoryAcc] = useState(null);
  const [historyRows, setHistoryRows] = useState([]);

  async function load() {
    setLoading(true);
    try {
      const [posRes, projRes] = await Promise.all([
        api.get("/finance/cash/position"),
        api.get("/finance/cash/position/projection", { params: { days } }),
      ]);
      setPosition(unwrap(posRes));
      setProjection(unwrap(projRes));
    } catch (e) {
      toast.error("Gagal memuat Cash Position");
    } finally {
      setLoading(false);
    }
  }

  // eslint-disable-next-line react-hooks/exhaustive-deps -- muat penuh sekali saat mount; perubahan days hanya memuat ulang proyeksi (efek di bawah)
  useEffect(() => { load(); }, []);
  useEffect(() => {
    api.get("/finance/cash/position/projection", { params: { days } })
      .then((r) => setProjection(unwrap(r)))
      .catch(() => {});
  }, [days]);

  async function loadHistory(acc) {
    setHistoryAcc(acc);
    try {
      const r = await api.get(`/finance/cash/accounts/${acc.id}/history`, { params: { days: 60 } });
      setHistoryRows(unwrap(r) || []);
    } catch {
      setHistoryRows([]);
    }
  }

  const HealthIcon = position?.health ? HEALTH_ICON[position.health] : CheckCircle2;

  const subtitle = "Saldo kas & bank menurut pembukuan, dibanding saldo bank, plus hutang, runway, dan ramalan kas 30/60/90 hari.";
  const actions = (
    <>
      <Button variant="outline" onClick={load} data-testid="cash-refresh-btn">
        <RefreshCw className="h-4 w-4" /> Muat ulang
      </Button>
      {canUpdate && (
        <>
          <Button variant="outline" onClick={() => setShowCsv(true)} data-testid="cash-csv-btn">
            <FileSpreadsheet className="h-4 w-4" /> Unggah saldo bank
          </Button>
          <Button onClick={() => setShowCreate(true)} data-testid="cash-create-btn">
            <Plus className="h-4 w-4" /> Tambah saldo bank
          </Button>
        </>
      )}
    </>
  );
  const header = <PageHeader icon={Wallet} title="Cash Position" subtitle={subtitle} actions={actions} />;

  if (loading && !position) return (
    <div className="space-y-3 lg:space-y-4" data-testid="cash-position-page">
      {header}
      <LoadingState variant="kpi" />
    </div>
  );

  const runwayTone = position?.health === "red" ? "danger" : position?.health === "amber" ? "warning" : "success";

  return (
    <div className="space-y-3 lg:space-y-4" data-testid="cash-position-page">
      {header}

      <ScopeNote show={belowGroup}>
        Saldo mengikuti brand/toko di bagian atas; AP exposure, rata-rata pengeluaran, dan runway tetap dihitung untuk seluruh Group.
      </ScopeNote>

      {/* Top KPIs */}
      <div className="grid grid-cols-2 lg:grid-cols-4 gap-3" data-testid="cash-kpi-strip">
        <div data-testid="cash-kpi-net">
          <CompactStatCard
            label="Net liquid cash"
            value={fmtRp(position?.net_liquid_cash || 0)}
            icon={Wallet}
            color="aurora-1"
            sub={`Menurut pembukuan · ${position?.account_count || 0} saldo`}
          />
        </div>
        <div data-testid="cash-kpi-ap">
          <CompactStatCard
            label="AP exposure"
            value={fmtRp(position?.ap_exposure || 0)}
            icon={CreditCard}
            color="aurora-2"
            sub="Invoice outstanding"
          />
        </div>
        <div data-testid="cash-kpi-after-ap">
          <CompactStatCard
            label="Net after AP"
            value={fmtRp(position?.net_after_ap || 0)}
            icon={position?.net_after_ap >= 0 ? TrendingUp : TrendingDown}
            color={position?.net_after_ap >= 0 ? "aurora-4" : "aurora-6"}
            tone={position?.net_after_ap >= 0 ? "success" : "danger"}
            sub={position?.net_after_ap >= 0 ? "Sehat" : "Defisit"}
          />
        </div>
        <div data-testid="cash-kpi-runway">
          <CompactStatCard
            label="Runway tanpa penjualan"
            value={position?.days_runway ? `${fmtNumber(position.days_runway, 1)} hari` : "—"}
            icon={HealthIcon}
            color={runwayTone === "danger" ? "aurora-6" : runwayTone === "warning" ? "aurora-5" : "aurora-4"}
            tone={position?.days_runway ? runwayTone : "default"}
            sub={`Burn rate Rp ${fmtNumber(position?.daily_burn || 0)}/hari`}
          />
        </div>
      </div>

      {/* Health banner */}
      {position?.days_runway != null && (
        <div className={cn(
          "glass-card p-4 flex items-center gap-3 border",
          HEALTH_TONE[position.health],
        )} data-testid="cash-health-banner">
          <HealthIcon className="h-5 w-5 flex-shrink-0" />
          <div className="text-sm">
            <span className="font-semibold">
              {position.health === "red"   && "Critical — cash runway < 14 hari. "}
              {position.health === "amber" && "Watch — cash runway antara 14–45 hari. "}
              {position.health === "green" && "Sehat — cash runway > 45 hari. "}
            </span>
            Saldo pembukuan {fmtRp(position.net_liquid_cash)} cukup untuk {fmtNumber(position.days_runway, 1)} hari beban bila tidak ada penjualan.
          </div>
        </div>
      )}

      <HeldMoneyAlert rows={position?.held_money?.rows} max={20} />

      {/* Toolbar */}
      <div className="flex flex-wrap items-center justify-between gap-3" data-testid="cash-toolbar">
        <h2 className="text-base md:text-lg font-semibold">Saldo per akun</h2>
        <span className="text-xs text-muted-foreground">
          Angka tebal = pembukuan. Saldo menurut bank diambil dari mutasi yang diunggah di Rekonsiliasi Bank.
        </span>
      </div>

      {/* By type breakdown */}
      <div className="grid grid-cols-1 lg:grid-cols-2 gap-3 lg:gap-4" data-testid="cash-by-type">
        {Object.keys(TYPE_META).map((type) => {
          const meta = TYPE_META[type];
          const Icon = meta.icon;
          const { accounts: list = [], total = 0 } = position?.by_type?.[type] || {};
          return (
            <div key={type} className="glass-card p-4" data-testid={`cash-type-${type}`}>
              <div className="flex items-center justify-between mb-3">
                <div className="flex items-center gap-2">
                  <span className={cn("h-9 w-9 rounded-[calc(var(--radius)-2px)] flex items-center justify-center", meta.tone)}>
                    <Icon className="h-4 w-4" />
                  </span>
                  <div>
                    <div className="text-sm font-semibold">{meta.label}</div>
                    <div className="text-xs text-muted-foreground">{list.length} saldo</div>
                  </div>
                </div>
                <div className="text-right tabular-nums">
                  <div className="text-base font-semibold" data-testid={`cash-type-total-${type}`}>{fmtRp(total)}</div>
                </div>
              </div>
              <ul className="space-y-1.5" data-testid={`cash-accounts-${type}`}>
                {list.length === 0 && (
                  <li className="text-xs text-muted-foreground italic" data-testid={`cash-empty-${type}`}>Belum ada akun</li>
                )}
                {list.map((a) => (
                  <li key={a.key}
                      className="flex items-start justify-between gap-2 text-sm py-1.5 px-2 rounded hover:bg-muted/50"
                      data-testid={`cash-account-${a.key}`}>
                    <div className="flex flex-col min-w-0">
                      <span className="font-medium line-clamp-2 break-words" title={a.name}>{a.name}</span>
                      <span className="text-xs text-muted-foreground truncate">
                        {[a.outlet_name || "Pusat", a.gl_code].filter(Boolean).join(" · ")}
                      </span>
                    </div>
                    <div className="flex items-start gap-1">
                      <div className="text-right tabular-nums">
                        <div className="font-semibold whitespace-nowrap" data-testid={`cash-balance-${a.key}`}>{fmtRp(a.balance)}</div>
                        {(a.bank_compare || type === "bank" || type === "ewallet") && <BankLine bank={a.bank_compare} code={a.key} inBank={type === "bank" || type === "ewallet"} />}
                        {canUpdate && a.bank_compare?.source !== "statement" && (a.manual_account_id || type === "bank" || type === "ewallet") && (
                          <Button variant="link" size="sm" onClick={() => setSelected(a)} className="px-0"
                            data-testid={`cash-update-${a.key}`}>
                            Isi saldo menurut bank
                          </Button>
                        )}
                      </div>
                      {a.manual_account_id && (
                        <Button variant="ghost" size="icon-sm" onClick={() => loadHistory({ id: a.manual_account_id, name: a.name })}
                          aria-label={`Riwayat saldo menurut bank ${a.name}`} title="Riwayat saldo menurut bank"
                          data-testid={`cash-history-${a.key}`}>
                          <History className="h-4 w-4" />
                        </Button>
                      )}
                    </div>
                  </li>
                ))}
              </ul>
            </div>
          );
        })}
      </div>

      {/* Saldo ketikan tanpa akun di pembukuan: ditampilkan, tidak dijumlahkan */}
      {position?.unlinked?.length > 0 && (
        <div className="glass-card p-4" data-testid="cash-unlinked">
          <h3 className="text-sm md:text-base font-semibold">Belum dihubungkan ke akun</h3>
          <p className="mb-2 text-xs text-muted-foreground">
            Saldo ini diketik tangan dan belum punya akun di pembukuan, jadi tidak ikut dijumlahkan. Hubungkan ke akun kas atau bank
            supaya bisa dibandingkan.
          </p>
          <ul className="divide-y divide-border/40">
            {position.unlinked.map((a) => (
              <li key={a.id} className="flex flex-wrap items-center justify-between gap-2 py-2 text-sm" data-testid={`cash-unlinked-${a.code}`}>
                <div className="min-w-0">
                  <div className="font-medium">{a.name}</div>
                  <div className="text-xs text-muted-foreground">{a.outlet_name || "Pusat"} · diketik {fmtDateTime(a.last_updated_at)}</div>
                </div>
                <div className="flex items-center gap-2">
                  <span className="tabular-nums text-muted-foreground">{fmtRp(a.current_balance)}</span>
                  {canUpdate && (
                    <Button variant="outline" size="sm" onClick={() => setLinking(a)} data-testid={`cash-link-${a.code}`}>
                      <Link2 /> Hubungkan
                    </Button>
                  )}
                </div>
              </li>
            ))}
          </ul>
        </div>
      )}

      {/* Projection chart */}
      <div className="glass-card p-4" data-testid="cash-projection-card">
        <div className="flex flex-wrap items-center justify-between gap-2 mb-3">
          <div>
            <h3 className="text-sm md:text-base font-semibold">Ramalan kas {days} hari</h3>
            <p className="text-xs text-muted-foreground" data-testid="cash-projection-note">
              {estimateText(projection?.sales_estimate)} Hutang (AP) dipotong pada tanggal jatuh temponya; yang sudah lewat dianggap
              keluar hari ini. Beban harian = rata-rata 30 hari terakhir. Hutang, beban, dan penjualan dihitung untuk seluruh Group.
              Belanja bahan yang belum ditagih dan piutang pelanggan belum dihitung.
            </p>
          </div>
          <SegmentedFilter
            value={days}
            onChange={(v) => setDays(Number(v))}
            ariaLabel="Horizon proyeksi"
            testId="cash-projection-days"
            options={[30, 60, 90].map((d) => ({ value: d, label: `${d} hari`, testId: `cash-days-${d}` }))}
          />
        </div>
        {projection?.series?.length ? (
          <div style={{ height: 260 }} data-testid="cash-projection-chart">
            <ResponsiveContainer width="100%" height="100%">
              <LineChart data={projection.series}>
                <CartesianGrid strokeDasharray="3 3" stroke="var(--border)" opacity={0.4} />
                <XAxis dataKey="date" tick={{ fontSize: 12 }}
                       tickFormatter={(d) => d.slice(5)}
                       interval={Math.max(1, Math.floor((projection.series.length - 1) / 8))} />
                <YAxis tick={{ fontSize: 12 }} tickFormatter={(v) => `${fmtNumber(v / 1_000_000)}M`} />
                <Tooltip content={<GlassTooltip valueFormatter={fmtRp} labelFormatter={(d) => `Tanggal: ${d}`} />} />
                <ReferenceLine y={0} stroke="hsl(var(--destructive))" strokeDasharray="3 3" />
                <Legend wrapperStyle={{ fontSize: 12 }} />
                {projection.sales_estimate?.available && (
                  <Line type="monotone" dataKey="balance" name="Dengan perkiraan penjualan" stroke="hsl(var(--aurora-1))"
                    strokeWidth={2.5} dot={false} />
                )}
                <Line type="monotone" dataKey="balance_no_sales" name="Tanpa penjualan" stroke="hsl(var(--muted-foreground))"
                  strokeWidth={2} strokeDasharray="6 4" dot={false} />
              </LineChart>
            </ResponsiveContainer>
          </div>
        ) : (
          <EmptyState title="Belum ada proyeksi" description="Proyeksi muncul setelah ada saldo akun dan histori pengeluaran." />
        )}
        <div className="grid grid-cols-2 md:grid-cols-4 gap-2 mt-4" data-testid="cash-projection-summary">
          <div className="text-xs space-y-0.5">
            <div className="text-muted-foreground">Saldo hari ini</div>
            <div className="font-semibold" data-testid="cash-proj-start">{fmtRp(projection?.start_balance || 0)}</div>
          </div>
          <div className="text-xs space-y-0.5">
            <div className="text-muted-foreground">Akhir periode{projection?.sales_estimate?.available ? " (perkiraan)" : ""}</div>
            <div className="font-semibold" data-testid="cash-proj-end">{fmtRp(projection?.end_balance || 0)}</div>
            {projection?.sales_estimate?.available && (
              <div className="text-muted-foreground" data-testid="cash-proj-end-no-sales">
                tanpa penjualan {fmtRp(projection.end_balance_no_sales)}
              </div>
            )}
          </div>
          <div className="text-xs space-y-0.5">
            <div className="text-muted-foreground">Naik/turun</div>
            <div className={cn("font-semibold", (projection?.end_change || 0) < 0 ? "text-rose-700 dark:text-rose-400" : "text-emerald-700 dark:text-emerald-400")} data-testid="cash-proj-change">
              {(projection?.end_change || 0) >= 0 ? "+" : ""}{fmtRp(projection?.end_change || 0)}
            </div>
          </div>
          <div className="text-xs space-y-0.5">
            <div className="text-muted-foreground">Total AP {days} hari</div>
            <div className="font-semibold" data-testid="cash-proj-ap">{fmtRp(projection?.ap_total || 0)}</div>
            {projection?.ap_overdue > 0 && (
              <div className="text-red-700 dark:text-red-400" data-testid="cash-proj-ap-overdue">
                termasuk {fmtRp(projection.ap_overdue)} ({projection.ap_overdue_count} hutang) lewat jatuh tempo
              </div>
            )}
          </div>
        </div>
      </div>

      {selected && (
        <UpdateBalanceModal
          createMode={!selected.manual_account_id}
          account={{ ...selected, id: selected.manual_account_id }}
          onClose={() => setSelected(null)}
          onSaved={() => { setSelected(null); load(); }}
        />
      )}
      {linking && (
        <LinkAccountDialog account={linking} position={position} onClose={() => setLinking(null)}
          onSaved={() => { setLinking(null); load(); }} />
      )}
      {showCsv && (
        <CashCsvUploader
          onClose={() => setShowCsv(false)}
          onDone={() => { setShowCsv(false); load(); }}
        />
      )}
      {showCreate && (
        <UpdateBalanceModal
          createMode
          onClose={() => setShowCreate(false)}
          onSaved={() => { setShowCreate(false); load(); }}
        />
      )}

      {/* History dialog */}
      <Dialog open={!!historyAcc} onOpenChange={(v) => !v && setHistoryAcc(null)}>
        <DialogContent className="max-w-2xl" data-testid="cash-history-dialog">
          <DialogHeader>
            <DialogTitle className="flex items-center gap-2">
              <History className="h-4 w-4" /> Riwayat saldo menurut bank — {historyAcc?.name}
            </DialogTitle>
          </DialogHeader>
          {historyRows.length === 0 ? (
            <EmptyState title="Belum ada riwayat" description="Belum ada perubahan saldo dalam 60 hari terakhir." />
          ) : (
            <div className="max-h-96 overflow-y-auto">
              <DataTable
                rows={historyRows}
                keyField="id"
                rowTestIdPrefix="cash-history-row"
                columns={[
                  { key: "recorded_at", label: "Tanggal", sortable: true, primary: true,
                    render: (h) => <span className="text-xs">{fmtDateTime(h.recorded_at)}</span> },
                  { key: "source", label: "Source",
                    render: (h) => <Badge variant="outline" className="text-xs">{h.source}</Badge> },
                  { key: "balance", label: "Saldo", numeric: true, sortable: true,
                    render: (h) => <span className="font-medium">{fmtRp(h.balance)}</span> },
                  { key: "delta", label: "Delta", numeric: true,
                    render: (h) => (
                      <span className={cn("text-xs", (h.delta || 0) > 0 ? "text-emerald-700 dark:text-emerald-400" : (h.delta || 0) < 0 ? "text-rose-700 dark:text-rose-400" : "text-muted-foreground")}>
                        {h.delta > 0 ? "+" : ""}{fmtRp(h.delta || 0)}
                      </span>
                    ) },
                ]}
              />
            </div>
          )}
        </DialogContent>
      </Dialog>
    </div>
  );
}
