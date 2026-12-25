/** ConfigurationLayout — nested admin sub-portal at /admin/configuration/*
 * PageHeader ("Business Rules" = nama menu) + Tabs standar per jenis aturan + scope picker bersama.
 * Renders the right child page via <Outlet />.
 *
 * Catatan: pindah tab mempertahankan query `scope_type`/`scope_id` (sebelumnya hilang saat
 * pindah tab sehingga scope kembali ke Group).
 */
import { Outlet, useLocation, useNavigate } from "react-router-dom";
import { Gauge, Wallet, Sparkles, CalendarDays, Settings2, Shield } from "lucide-react";
import PageHeader, { HubHeaderProvider } from "@/components/shared/PageHeader";
import { Tabs, TabsList, TabsTrigger } from "@/components/ui/tabs";
import EmptyState from "@/components/shared/EmptyState";
import ScopePicker, { SCOPE_NOUN, useScope } from "@/components/shared/ScopePicker";
import { useVisibleTabs } from "@/lib/portalGate";

const SUB = [
  { path: "control-limits",          label: "Control limits",     icon: Gauge,        hint: "Batas yang butuh orang kedua", perm: ["admin.business_rules", "admin.control_limits"] },
  { path: "petty-cash-policies",     label: "Petty cash",         icon: Wallet,       hint: "Batas belanja & foto struk", perm: "admin.business_rules" },
  { path: "service-charge-policies", label: "Service charge",     icon: Sparkles,     hint: "Potongan L&B dan L&D", perm: "admin.business_rules" },
  { path: "anomaly-thresholds",      label: "Anomaly thresholds", icon: Shield,       hint: "Threshold deteksi anomali", perm: "admin.business_rules" },
  { path: "effective-dating",        label: "Effective dating",   icon: CalendarDays, hint: "Timeline efektif & bentrok", perm: "admin.business_rules" },
];

export default function ConfigurationLayout() {
  const location = useLocation();
  const navigate = useNavigate();
  const base = "/admin/configuration";
  const current = location.pathname.replace(base, "").replace(/^\//, "");
  const { scope_type, scope_id } = useScope();
  const tabs = useVisibleTabs(SUB);       // pemilik hanya memegang Control limits
  const active = SUB.find((r) => current === r.path || current.startsWith(`${r.path}/`))?.path;

  return (
    <HubHeaderProvider>
      <div className="space-y-3" data-testid="admin-configuration-page">
        <PageHeader hub
          icon={Settings2}
          title="Business Rules"
          subtitle="Atur aturan operasional tanpa tim teknis. Setiap aturan punya scope dan periode berlaku."
        />

        <Tabs value={active || ""} onValueChange={(v) => navigate(`${base}/${v}${location.search}`)}>
          <TabsList data-testid="config-tabs">
            {tabs.map((r) => {
              const Icon = r.icon;
              return (
                <TabsTrigger key={r.path} value={r.path} title={r.hint} data-testid={`config-tab-${r.path}`}>
                  <Icon /> {r.label}
                </TabsTrigger>
              );
            })}
          </TabsList>
        </Tabs>

        <div className="glass-card p-3 sticky top-2 z-20 backdrop-blur-md">
          <ScopePicker />
        </div>

        {scope_id ? <Outlet /> : (
          <div className="glass-card" data-testid="config-scope-needed">
            <EmptyState title={`Pilih ${SCOPE_NOUN[scope_type]} dulu`} description={`Aturan ditampilkan sesudah ${SCOPE_NOUN[scope_type]} dipilih di atas.`} />
          </div>
        )}
      </div>
    </HubHeaderProvider>
  );
}
