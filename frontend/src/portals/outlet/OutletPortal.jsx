/** Outlet Portal shell. Approval outlet ada di Pusat Persetujuan (/my-approvals).
 *
 * PART Q Phase 2 (2026-07-18): defense-in-depth route-level RBAC via `Gate`.
 * Non-sensitive shell/hub/CRM pages remain open to anyone with `outlet.*`; sensitive
 * write flows (daily-close, daily-sales, KDO/BDO/FDO create, petty cash) are gated. */
import { Routes, Route, Navigate } from "react-router-dom";
import { useAuth } from "@/lib/auth";
import { makeGate } from "@/lib/portalGate";
import LegacyRedirect from "@/components/shared/LegacyRedirect";
import OutletHome from "./OutletHome";
import DailySalesList from "./DailySalesList";
import DailySalesForm from "./DailySalesForm";
import DailySalesDetail from "./DailySalesDetail";
import PettyCashList from "./PettyCashList";
import UrgentPurchaseList from "./UrgentPurchaseList";
import DailyOrdersHub from "./DailyOrdersHub";
import StockCheck from "./inventory/StockCheck";
import StockTransfers from "./inventory/StockTransfers";
import UsageLog from "./inventory/UsageLog";
import WasteReports from "./inventory/WasteReports";
import VoucherRedemption from "./VoucherRedemption";
import LoyaltyPointsEntry from "./LoyaltyPointsEntry";
import ReservationList from "./ReservationList";
import ReservationForm from "./ReservationForm";
import CRMHub from "./CRMHub";
import SiteMessages from "./SiteMessages";
import EndOfDayWorkflow from "./EndOfDayWorkflow";
import OutletBudgetTracker from "./OutletBudgetTracker";
import WorkdaysPage from "./WorkdaysPage";
import { OutletScopeProvider } from "./OutletScopeContext";
import { useLayoutEffect, useState } from "react";
import OutletScopeHeader, { OutletScopeCompact } from "./OutletScopeHeader";
import { PageHeaderExtrasProvider, usePageHeaderExtrasConsumed } from "@/components/shared/PageHeader";
import MenuRecipePage from "@/portals/outlet/MenuRecipePage";
import ReceivingList from "@/portals/procurement/ReceivingList";
import GRForm from "@/portals/procurement/GRForm";

/** Pemilih outlet tampil di header halaman (PageHeader). Bar penuh hanya untuk halaman tanpa PageHeader. */
function OutletScopeFallback() {
  const consumed = usePageHeaderExtrasConsumed();
  const [mounted, setMounted] = useState(false);
  useLayoutEffect(() => { setMounted(true); }, []);
  return mounted && consumed === 0 ? <OutletScopeHeader /> : null;
}

export default function OutletPortal() {
  const { user } = useAuth();
  if (!user) return null;
  const g = makeGate(user);
  return (
    <OutletScopeProvider>
      <PageHeaderExtrasProvider extras={<OutletScopeCompact />}>
      <div data-testid="outlet-portal">
        <OutletScopeFallback />
        <Routes>
        {/* Staf dapur/bar/floor tanpa izin penjualan: /outlet langsung ke pesanan hariannya */}
        <Route index element={g("outlet.daily_sales.read", <OutletHome />, "/outlet/daily-orders")} />
        {/* CRM hub memanggil reservasi & loyalty — tanpa izin itu halaman hanya berisi 403 */}
        <Route path="crm" element={g(["crm.view", "reservations.read"], <CRMHub />)} />
        <Route path="menu" element={g("menu.item.read", <MenuRecipePage />)} />
        <Route path="daily-sales" element={g("outlet.daily_sales.read", <DailySalesList />)} />
        <Route path="daily-sales/new" element={g("outlet.daily_sales.create", <DailySalesForm />)} />
        <Route path="daily-sales/:id" element={g("outlet.daily_sales.read", <DailySalesDetail />)} />
        <Route path="daily-sales/:id/edit" element={g("outlet.daily_sales.create", <DailySalesForm />)} />
        {/* Consolidated 2026-06: Sales Wizard merged into the full Daily Sales entry. */}
        <Route path="sales-wizard" element={<Navigate to="/outlet/daily-sales/new" replace />} />
        <Route path="petty-cash" element={g(["outlet.petty_cash.read", "finance.cash.update", "finance.cash.read", "outlet.daily_close.execute"], <PettyCashList />)} />
        <Route path="daily-orders" element={g(["outlet.kdo.create", "outlet.bdo.create", "outlet.fdo.create"], <DailyOrdersHub />)} />
        {/* M-160: barang datang dicatat manajer toko, untuk PO tokonya sendiri */}
        <Route path="receiving" element={g("procurement.gr.receive", <ReceivingList basePath="/outlet/receiving" />)} />
        <Route path="receiving/new" element={g("procurement.gr.receive", <GRForm receivingPath="/outlet/receiving" />)} />
        <Route path="kdo" element={<Navigate to="/outlet/daily-orders?type=kdo" replace />} />
        <Route path="bdo" element={<Navigate to="/outlet/daily-orders?type=bdo" replace />} />
        <Route path="fdo" element={<Navigate to="/outlet/daily-orders?type=fdo" replace />} />
        <Route path="urgent-purchase" element={g(["outlet.urgent_purchase.create", "finance.payment.approve"], <UrgentPurchaseList />)} />
        {/* Deprecated: Daily Close = Langkah 4 di End of Day (komponen yang sama). Rute dipertahankan
            untuk tautan lama; halaman menampilkan banner ke /outlet/end-of-day. */}
        <Route path="daily-close" element={<LegacyRedirect to="/outlet/end-of-day?step=3" />} />
        <Route path="end-of-day" element={g("outlet.daily_close.execute", <EndOfDayWorkflow />)} />
        {/* M-362: dasar pembagian service charge, diisi manajer toko sebulan sekali */}
        <Route path="workdays" element={g("outlet.manager", <WorkdaysPage />)} />
        <Route path="opname" element={<Navigate to="/inventory/opname" replace />} />
        <Route path="inventory/stock-check" element={g("inventory.balance.read", <StockCheck />)} />
        <Route path="inventory/transfers" element={g("inventory.transfer", <StockTransfers />)} />
        {/* M-194: semua staf toko mencatat; manajer toko/gudang mengesahkan */}
        <Route path="inventory/waste" element={g("outlet.waste", <WasteReports />)} />
        <Route path="inventory/usage" element={g("inventory.movement.read", <UsageLog />)} />
        <Route path="voucher-redeem" element={g("loyalty.redemption.create", g("loyalty.read", <VoucherRedemption />))} />
        <Route path="loyalty/input-poin" element={g("loyalty.transaction.create", <LoyaltyPointsEntry />)} />
        <Route path="site-messages" element={g("crm.site_message.manage", <SiteMessages />)} />
        <Route path="reservations" element={g(["reservations.read", "outlet.manager", "reservations.manage"], <ReservationList />)} />
        <Route path="reservations/new" element={g(["reservations.create", "outlet.manager", "reservations.manage"], <ReservationForm />)} />
        <Route path="reservations/:id/edit" element={g(["reservations.manage", "outlet.manager"], <ReservationForm />)} />
        {/* Phase 14 — Outlet Operational Budget tracker */}
        <Route path="budget" element={g("outlet_budget.read", <OutletBudgetTracker />)} />
        <Route path="*" element={<Navigate to="/outlet" replace />} />
        </Routes>
      </div>
      </PageHeaderExtrasProvider>
    </OutletScopeProvider>
  );
}
