/**
 * FinancePaymentsHub — hub per area keuangan (audit 30 Nov F3a, IA §3.2). Dulu satu hub "Payments" berisi 8 tab
 * (AP, payment, run, rekonsiliasi bank, posisi kas, AR, deposit). Kini dipecah per fungsi:
 *   - area "ap"   → /finance/ap        Hutang: AP aging, payments, payment runs, run templates
 *   - area "cash" → /finance/cash-bank Kas & Bank: rekening, voucher BKM/BKK/BBM/BBK, pemindahan dana,
 *                                       rekonsiliasi bank, posisi kas
 *   - area "ar"   → /finance/ar        Piutang: AR invoices, credit note & refund (F3c), deposit reservasi
 *   (Hutang juga memuat Retur & debit note — F3c)
 * `/finance/payments-hub?tab=X` tetap berfungsi (redirect ke area pemilik tab, lihat PaymentsHubRedirect).
 *
 * Archetype "hub_with_tabs": PageHeader hub (satu-satunya <h1>) → Tabs → tiap tab merender halaman `embedded`.
 */
import { useState, useEffect } from "react";
import { Navigate, useSearchParams } from "react-router-dom";
import {
  Receipt, Banknote, Layers, ClipboardList, Landmark, FileSpreadsheet, CalendarCheck, Wallet, CreditCard,
  FileText, ArrowLeftRight, Building2, FileMinus, RotateCcw,
} from "lucide-react";
import HubTabs from "@/components/shared/HubTabs";
import PageHeader, { HubHeaderProvider } from "@/components/shared/PageHeader";
import { useVisibleTabs } from "@/lib/portalGate";
import { GroupLevelBadge } from "@/components/shared/ScopeControls";

import APAging from "./APAging";
import PaymentList from "./PaymentList";
import PaymentRunList from "./PaymentRunList";
import PaymentRunTemplateList from "./PaymentRunTemplateList";
import BankRecon from "./BankRecon";
import ARInvoiceList from "./ARInvoiceList";
import ReservationDeposits from "./ReservationDeposits";
import CashPosition from "./CashPosition";
import CashBankAccounts from "./CashBankAccounts";
import CashVouchers from "./CashVouchers";
import FundTransfers from "./FundTransfers";
import { ARCreditNotes, APDebitNotes } from "./CreditNotes";

const CASH_BANK_PERMS = ["finance.cash_bank.read", "finance.voucher"];
const REFUND_PERMS = ["finance.refund.read", "finance.refund.create"];

// perm = izin route lama tab tersebut; group: true = tab tingkat Group (tidak mengikuti konteks brand/toko).
export const AREAS = {
  ap: {
    path: "/finance/ap", title: "Hutang (AP)", icon: CreditCard, testId: "finance-payments-hub", defaultTab: "payments",
    subtitle: "Umur hutang, pembayaran ke vendor & pihak lain, payment run terjadwal, serta retur & debit note.",
    tabs: [
      { id: "ap-aging",      label: "AP aging",      icon: Receipt,       component: APAging,                perm: "finance.ap.read", group: true },
      { id: "payments",      label: "Payments",      icon: Banknote,      component: PaymentList,            perm: "finance.payment", group: true },
      { id: "payment-runs",  label: "Payment runs",  icon: Layers,        component: PaymentRunList,         perm: "finance.payment", group: true },
      { id: "run-templates", label: "Run templates", icon: ClipboardList, component: PaymentRunTemplateList, perm: "finance.payment", group: true },
      { id: "debit-notes",   label: "Retur & debit note", icon: RotateCcw, component: APDebitNotes,         perm: REFUND_PERMS, group: true },
    ],
  },
  cash: {
    path: "/finance/cash-bank", title: "Kas & Bank", icon: Wallet, testId: "finance-cash-bank", defaultTab: "accounts",
    subtitle: "Rekening, voucher kas/bank, pemindahan dana, rekonsiliasi bank, dan posisi kas.",
    tabs: [
      { id: "accounts",      label: "Rekening",            icon: Building2,      component: CashBankAccounts, perm: CASH_BANK_PERMS, group: true },
      { id: "vouchers",      label: "Voucher",             icon: FileText,       component: CashVouchers,     perm: CASH_BANK_PERMS, group: true },
      { id: "transfers",     label: "Pemindahan dana",     icon: ArrowLeftRight, component: FundTransfers,    perm: CASH_BANK_PERMS, group: true },
      { id: "bank-recon",    label: "Bank reconciliation", icon: Landmark,       component: BankRecon,        perm: "finance.bank_reconciliation", group: true },
      { id: "cash-position", label: "Cash position",       icon: Wallet,         component: CashPosition,     perm: "finance.cash.read" },
    ],
  },
  ar: {
    path: "/finance/ar", title: "Piutang (AR)", icon: FileSpreadsheet, testId: "finance-ar-hub", defaultTab: "ar-invoices",
    subtitle: "Invoice ke customer, penerimaan, credit note & refund, dan deposit reservasi.",
    tabs: [
      { id: "ar-invoices", label: "AR invoices",          icon: FileSpreadsheet, component: ARInvoiceList,       perm: "finance.ar", group: true },
      { id: "credit-notes", label: "Credit note & refund", icon: FileMinus,      component: ARCreditNotes,       perm: REFUND_PERMS, group: true },
      { id: "deposits",    label: "Reservation deposits", icon: CalendarCheck,   component: ReservationDeposits, perm: "finance.ar" },
    ],
  },
};

/** Tab lama hub Payments → area pemiliknya. */
export function areaOfTab(tab) {
  return Object.keys(AREAS).find((k) => AREAS[k].tabs.some((t) => t.id === tab)) || "ap";
}

/** /finance/payments-hub?tab=X → /finance/{ap|cash-bank|ar}?tab=X (tautan & bookmark lama). */
export function PaymentsHubRedirect() {
  const [params] = useSearchParams();
  const tab = params.get("tab");
  const area = AREAS[areaOfTab(tab)];
  return <Navigate to={tab ? `${area.path}?tab=${tab}` : area.path} replace />;
}

export default function FinancePaymentsHub({ area = "ap" }) {
  const cfg = AREAS[area] || AREAS.ap;
  const tabs = useVisibleTabs(cfg.tabs);
  const [searchParams, setSearchParams] = useSearchParams();
  const [activeTab, setActiveTab] = useState(() => searchParams.get("tab") || cfg.defaultTab);

  useEffect(() => {
    const p = searchParams.get("tab");
    if (p && p !== activeTab) setActiveTab(p);
  }, [searchParams]); // eslint-disable-line

  function handleTabChange(id) {
    setActiveTab(id);
    setSearchParams({ tab: id }, { replace: true });
  }

  const current = tabs.find(t => t.id === activeTab) || tabs.find(t => t.id === cfg.defaultTab) || tabs[0];
  if (!current) return null;
  const ActiveComponent = current.component;

  return (
    <HubHeaderProvider>
      <div className="space-y-3 lg:space-y-4" data-testid={cfg.testId}>
        <PageHeader hub
          icon={cfg.icon}
          title={cfg.title}
          subtitle={cfg.subtitle}
          actions={current.group ? <GroupLevelBadge /> : null}
        />

        <HubTabs
          groups={tabs.map((t) => ({ id: t.id, label: t.label, icon: t.icon, items: [t] }))}
          value={current.id}
          onChange={handleTabChange}
          testId="payments-hub-tabs"
          itemTestId={(id) => `payments-tab-${id}`}
        />

        <div data-testid="payments-hub-content" role="tabpanel" aria-label={current.label}>
          <ActiveComponent embedded />
        </div>
      </div>
    </HubHeaderProvider>
  );
}
