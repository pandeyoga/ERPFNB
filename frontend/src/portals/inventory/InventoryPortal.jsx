/** Inventory Portal shell — Navigation Restructuring: PortalSubNav removed, AppShell Sidebar+Subnav handles navigation.
 *
 * PART Q Phase 2 (2026-07-18): defense-in-depth route-level RBAC via `Gate`. */
import { Routes, Route, Navigate } from "react-router-dom";
import { useAuth } from "@/lib/auth";
import { makeGate } from "@/lib/portalGate";
import LegacyRedirect from "@/components/shared/LegacyRedirect";
import InventoryHome from "./InventoryHome";
import StockBalance from "./StockBalance";
import StockMovementsHub from "./StockMovementsHub";
import TransferDetail from "./TransferDetail";
import OpnameList from "./OpnameList";
import OpnameSession from "./OpnameSession";
import Valuation from "./Valuation";
import LowStockAlert from "./LowStockAlert";
import ExpiringBatches from "./ExpiringBatches";
import UsageAnalysisPage from "./UsageAnalysisPage";
import ReceivingList from "@/portals/procurement/ReceivingList";
import GRForm from "@/portals/procurement/GRForm";

export default function InventoryPortal() {
  const { user } = useAuth();
  if (!user) return null;
  const g = makeGate(user);
  return (
    <div data-testid="inventory-portal">
      <Routes>
        <Route index element={<InventoryHome />} />
      <Route path="balance" element={g(["inventory.balance.read", "inventory.view"], <StockBalance />)} />
      <Route path="low-stock" element={g(["inventory.balance.read", "inventory.view"], <LowStockAlert />)} />
      <Route path="batches" element={g("inventory.balance.read", <ExpiringBatches />)} />
      {/* M-160: barang datang dicatat gudang, untuk PO lokasinya sendiri */}
      <Route path="receiving" element={g("procurement.gr.receive", <ReceivingList basePath="/inventory/receiving" />)} />
      <Route path="receiving/new" element={g("procurement.gr.receive", <GRForm receivingPath="/inventory/receiving" />)} />
      <Route path="movements-hub" element={g(["inventory.movement.read", "inventory.view", "inventory.transfer", "inventory.adjustment"], <StockMovementsHub />)} />
      <Route path="movements" element={<Navigate to="/inventory/movements-hub?type=history" replace />} />
      <Route path="transfers" element={<LegacyRedirect to="/inventory/movements-hub?type=transfers" />} />
      <Route path="transfers/:id" element={g("inventory.transfer", <TransferDetail />)} />
      <Route path="adjustments" element={<LegacyRedirect to="/inventory/movements-hub?type=adjustments" />} />
      {/* M-188: tim toko (outlet.opname.execute) menghitung, tim gudang menghitung & mengesahkan — sama dengan server */}
      <Route path="opname" element={g(["inventory.opname", "outlet.opname.execute"], <OpnameList />)} />
      <Route path="opname/:id" element={g(["inventory.opname", "outlet.opname.execute"], <OpnameSession />)} />
      <Route path="valuation" element={g("inventory.valuation.read", <Valuation />)} />
      <Route path="usage" element={g(["inventory.view", "inventory.balance.read"], <UsageAnalysisPage />)} />
      {/* Market Price List pindah ke Procurement › Sourcing › Harga acuan (review item baru ada di sana) */}
      <Route path="market-list" element={<Navigate to="/procurement/sourcing?tab=benchmarks" replace />} />
      <Route path="*" element={<Navigate to="/inventory" replace />} />
      </Routes>
    </div>
  );
}
