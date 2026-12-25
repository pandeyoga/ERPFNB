/** StaffPayHub — /finance/staff-pay: uang karyawan yang menunggu keputusan keuangan (keputusan pemilik 2026-12-25).
 *
 *  - Kasbon: sudah disetujui HR, keuangan memilih rekening lalu menandai dibayar (M-357).
 *  - Service charge & insentif: dihitung HR, disetujui dan dibukukan manajer keuangan (M-364, M-365).
 */
import { useSearchParams } from "react-router-dom";
import { Gift, Receipt, Users, Wallet } from "lucide-react";
import HubTabs from "@/components/shared/HubTabs";
import PageHeader, { HubHeaderProvider } from "@/components/shared/PageHeader";
import { useVisibleTabs } from "@/lib/portalGate";
import ServiceChargeList from "@/portals/hr/ServiceChargeList";
import IncentiveList from "@/portals/hr/IncentiveList";
import AdvancePayouts from "./AdvancePayouts";

const TABS = [
  { id: "advances", label: "Kasbon", icon: Wallet, component: AdvancePayouts, perm: "finance.advance.disburse",
    desc: "Kasbon yang sudah disetujui HR dan menunggu uangnya dikeluarkan" },
  { id: "service-charge", label: "Service Charge", icon: Receipt, component: ServiceChargeList, perm: "finance.staff_pay.approve",
    desc: "Hitungan HR yang menunggu persetujuan dan pembukuan" },
  { id: "incentive", label: "Insentif", icon: Gift, component: IncentiveList, perm: "finance.staff_pay.approve",
    desc: "Hitungan HR yang menunggu persetujuan dan pembukuan" },
];

export default function StaffPayHub() {
  const tabs = useVisibleTabs(TABS);
  const [params, setParams] = useSearchParams();
  const current = tabs.find((t) => t.id === params.get("tab")) || tabs[0];
  if (!current) return null;
  const Active = current.component;
  return (
    <HubHeaderProvider>
      <div className="space-y-3 lg:space-y-4" data-testid="finance-staff-pay">
        <PageHeader hub icon={Users} title="Uang Karyawan" subtitle={current.desc} />
        {tabs.length > 1 && (
          <HubTabs
            groups={tabs.map((t) => ({ id: t.id, label: t.label, icon: t.icon, items: [t] }))}
            value={current.id}
            onChange={(id) => setParams({ tab: id }, { replace: true })}
            testId="staff-pay-tabs"
            itemTestId={(id) => `staff-pay-tab-${id}`}
          />
        )}
        <div role="tabpanel" aria-label={current.label}><Active /></div>
      </div>
    </HubHeaderProvider>
  );
}
