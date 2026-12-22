/** CompensationHub — Phase D4 UX consolidation 2026-05-26.
 *
 * URL: /hr/compensation         → default Payroll tab
 *      /hr/compensation?tab=...  → deep link
 *
 * Isi (audit IA-11, 2026-12): Payroll · Incentive · Advances · Service Charge. Voucher & FOC (operasional outlet/
 * marketing → menu Outlet) dan LB Fund (dana → menu Keuangan) kini halaman sendiri /hr/voucher, /hr/foc, /hr/lb-fund;
 * ?tab=voucher|foc|lb-fund lama dialihkan ke sana. Route lama (/hr/payroll, /hr/service-charge, /hr/incentive,
 * /hr/advances) tetap jalan.
 *
 * Hub memiliki SATU <h1> (PageHeader "Compensation"); tiap tab dirender `embedded` (tanpa PageHeader sendiri).
 */
import { Navigate, useSearchParams } from "react-router-dom";
import { DollarSign, Receipt, Gift, Wallet } from "lucide-react";
import HubTabs, { groupTabs } from "@/components/shared/HubTabs";
import PageHeader, { HubHeaderProvider } from "@/components/shared/PageHeader";
import { InlineHelp } from "@/components/shared/InlineHelp";
import PayrollList from "./PayrollList";
import ServiceChargeList from "./ServiceChargeList";
import IncentiveList from "./IncentiveList";
import AdvancesList from "./AdvancesList";
import { useVisibleTabs } from "@/lib/portalGate";

// perm = izin route lama tab tersebut (route lama kini redirect ke tab ini)
const TABS = [
  { id: "payroll",        name: "Payroll",        icon: DollarSign, desc: "Penggajian bulanan & salary master karyawan", render: () => <PayrollList embedded />, perm: ["hr.read", "hr.write"] },
  { id: "service-charge", name: "Service Charge", icon: Receipt,    desc: "Distribusi service charge per outlet & periode", render: () => <ServiceChargeList embedded />, perm: "hr.service_charge" },
  { id: "incentive",      name: "Incentive",      icon: Gift,       desc: "Program insentif & bonus karyawan", render: () => <IncentiveList embedded />, perm: "hr.incentive" },
  { id: "advances",       name: "Advances",       icon: Wallet,     desc: "Kasbon karyawan & jadwal cicilan", render: () => <AdvancesList embedded />, perm: "hr.advance" },
];

// Kasbon dipotong saat payroll. Kelompok satu halaman (Service charge) tampil sebagai tab biasa.
const GROUPS = [
  { id: "pay", label: "Penggajian", icon: DollarSign, ids: ["payroll", "incentive", "advances"] },
  { id: "sc", label: "Service charge", icon: Receipt, ids: ["service-charge"] },
];

/** Tab lama yang kini halaman sendiri (audit IA-11) — deep link & bookmark tetap jalan. */
const MOVED_TABS = { voucher: "/hr/voucher", foc: "/hr/foc", "lb-fund": "/hr/lb-fund" };

export default function CompensationHub() {
  const tabs = useVisibleTabs(TABS);
  const [searchParams, setSearchParams] = useSearchParams();
  const tab = (searchParams.get("tab") || "payroll").toLowerCase();
  const activeTab = tabs.find(t => t.id === tab) || tabs[0];

  const setTab = (id) => setSearchParams({ tab: id }, { replace: true });

  if (MOVED_TABS[tab]) return <Navigate to={MOVED_TABS[tab]} replace />;
  if (!activeTab) return <Navigate to="/no-access" replace />;

  return (
    <HubHeaderProvider>
      <div data-testid="compensation-hub">
        <PageHeader hub
          icon={activeTab.icon}
          title="Compensation"
          subtitle={activeTab.desc}
          actions={<InlineHelp id="hr-compensation-hub" size="sm" />}
        />
        {/* 4 halaman → 2 kelompok + sub-tab (DESIGN_SYSTEM §10.8) */}
        <HubTabs
          groups={groupTabs(tabs.map(t => ({ ...t, label: t.name })), GROUPS)}
          value={activeTab.id}
          onChange={setTab}
          testId="comp-tabs"
          itemTestId={(id) => `comp-tab-${id}`}
          groupTestId={(id) => `comp-group-${id}`}
        />
        <div className="mt-3" data-testid={`comp-content-${activeTab.id}`} role="tabpanel" aria-label={activeTab.name}>
          {activeTab.render()}
        </div>
      </div>
    </HubHeaderProvider>
  );
}
