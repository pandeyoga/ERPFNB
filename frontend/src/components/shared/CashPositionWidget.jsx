/**
 * Compact Cash Position widget for embedding on Executive Home + Owner Cockpit.
 * Saldo menurut pembukuan (M-005), rincian jenis, runway tanpa penjualan, dan uang toko yang tertahan (M-006).
 */
import { useEffect, useState } from "react";
import { Link } from "react-router-dom";
import {
  Wallet, ArrowRight, CheckCircle2, AlertCircle, AlertTriangle,
} from "lucide-react";
import api, { unwrap } from "@/lib/api";
import HeldMoneyAlert from "@/components/shared/HeldMoneyAlert";
import { fmtRp, fmtNumber } from "@/lib/format";
import { cn } from "@/lib/utils";

const TYPES = [["bank", "Bank"], ["cash", "Kas"], ["petty_cash", "Petty"], ["ewallet", "E-Wallet"]];

/** Saldo menurut bank di samping pembukuan, satu kalimat dari server (M-005); kuning bila ada selisih. */
export function BankSummary({ summary, className }) {
  if (!summary?.text) return null;
  return (
    <p data-testid="bank-summary" className={cn("text-xs", summary.differs ? "text-amber-800 dark:text-amber-400" : "text-muted-foreground", className)}>
      {summary.text}
    </p>
  );
}

const HEALTH_PILL = {
  green: { tone: "bg-emerald-100 text-emerald-700 dark:bg-emerald-950/40 dark:text-emerald-300", icon: CheckCircle2, label: "Sehat" },
  amber: { tone: "bg-amber-100 text-amber-800 dark:bg-amber-950/40 dark:text-amber-300", icon: AlertCircle, label: "Watch" },
  red:   { tone: "bg-rose-100 text-rose-800 dark:bg-rose-950/40 dark:text-rose-300", icon: AlertTriangle, label: "Critical" },
};

/**
 * `groupLevel` = saldo seluruh Group, tidak mengikuti konteks Brand/Toko (Owner Cockpit: sama dengan KPI kas di atasnya).
 * `params` = filter lokal halaman ({ brand_ids?, outlet_ids? }); kosong → konteks TopNav (lib/api.js).
 */
export default function CashPositionWidget({ to = "/finance/cash-bank?tab=cash-position", showLink = true, groupLevel = false, params }) {
  const [position, setPosition] = useState(null);
  const [loading, setLoading] = useState(true);

  const outletId = params?.outlet_ids;
  const brandId = outletId ? undefined : params?.brand_ids;
  useEffect(() => {
    let alive = true;
    api.get("/finance/cash/position", groupLevel ? { scope: false } : { params: { outlet_id: outletId, brand_id: brandId } })
      .then((r) => { if (alive) setPosition(unwrap(r)); })
      .catch(() => {})
      .finally(() => { if (alive) setLoading(false); });
    return () => { alive = false; };
  }, [groupLevel, outletId, brandId]);

  if (loading) return <div className="glass-card p-4 animate-pulse h-40" />;
  if (!position) return null;

  const health = HEALTH_PILL[position.health || "green"];
  const HealthIcon = health.icon;
  const types = position.by_type || {};

  return (
    <div className="glass-card p-4">
      <div className="flex items-center justify-between mb-3">
        <div className="flex items-center gap-2">
          <span className="h-9 w-9 rounded-xl bg-aurora-1/15 text-aurora-1 flex items-center justify-center">
            <Wallet className="h-4 w-4" />
          </span>
          <div>
            <div className="text-sm font-semibold">Cash Position</div>
            <div className="text-xs text-muted-foreground">
              Saldo menurut pembukuan
            </div>
          </div>
        </div>
        <span title="Lama kas cukup bila tidak ada penjualan" className={cn("px-2 py-1 rounded-full text-xs font-semibold flex items-center gap-1", health.tone)}>
          <HealthIcon className="h-3 w-3" />
          {health.label}
          {position.days_runway && ` • ${fmtNumber(position.days_runway, 1)} hari`}
        </span>
      </div>
      <div className="text-2xl font-bold tracking-tight">
        {fmtRp(position.net_liquid_cash)}
      </div>
      <BankSummary summary={position.bank_summary} className="mt-1 mb-4" />
      <div className="grid grid-cols-2 gap-2 text-center">
        {TYPES.map(([t, label]) => (
          <div key={t} className="rounded-lg bg-muted/40 p-2">
            <div className="text-[11px] uppercase tracking-wide text-muted-foreground">
              {label}
            </div>
            <div className="text-xs font-bold mt-0.5">
              Rp {fmtNumber((types[t]?.total || 0) / 1_000_000, 1)} jt
            </div>
            <div className="text-xs text-muted-foreground">
              {types[t]?.count || 0} saldo
            </div>
          </div>
        ))}
      </div>
      <HeldMoneyAlert rows={position.held_money?.rows} max={2} className="mt-3" />
      {showLink && (
        <Link
          to={to}
          className="flex items-center justify-center gap-1 mt-3 text-xs text-primary font-semibold hover:underline"
          data-testid="cash-widget-link"
        >
          Buka Cash Position <ArrowRight className="h-3 w-3" />
        </Link>
      )}
    </div>
  );
}
