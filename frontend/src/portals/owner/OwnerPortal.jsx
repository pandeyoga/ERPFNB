/** Owner Portal shell — Navigation Restructuring: PortalSubNav removed, AppShell Sidebar+Subnav handles navigation.
 *
 * PART Q Phase 2 (2026-07-18): defense-in-depth route-level RBAC via `Gate`.
 * Owner-only surfaces (cockpit, digest settings) gate on `owner.cockpit.access` /
 * `owner.digest.manage`. Approvals → Pusat Persetujuan; AI assistant → Beranda (/erp), satu Asisten AI. */
import { Routes, Route, Navigate } from "react-router-dom";
import { useAuth } from "@/lib/auth";
import { makeGate } from "@/lib/portalGate";
import OwnerCockpit from "./OwnerCockpit";
import DigestSettings from "./DigestSettings";
import CashPosition from "@/portals/finance/CashPosition";

export default function OwnerPortal() {
  const { user } = useAuth();
  if (!user) return null;
  const g = makeGate(user);
  return (
    <div data-testid="owner-portal">
      <Routes>
        {/* Satu URL untuk cockpit: index di-gate sama seperti /owner/cockpit sebelumnya
            (sebelumnya index terbuka, cockpit di-gate → RBAC tidak konsisten). */}
        <Route index element={g("owner.cockpit.access", <OwnerCockpit />)} />
      <Route path="cockpit" element={<Navigate to="/owner" replace />} />
      {/* Briefing harian kini di Beranda (AI-native, audit 30 Nov F1) */}
      <Route path="briefing" element={<Navigate to="/erp" replace />} />
      <Route path="cash" element={g(["finance.cash.read", "owner.cockpit.access"], <CashPosition />)} />
      <Route path="approvals" element={<Navigate to="/my-approvals" replace />} />
      {/* Satu Asisten AI untuk seluruh aplikasi: Beranda (audit 30 Nov F1). */}
      <Route path="ai-assistant" element={<Navigate to="/erp" replace />} />
      <Route path="digest-settings" element={g("owner.digest.manage", <DigestSettings />)} />
      <Route path="*" element={<Navigate to="/owner" replace />} />
      </Routes>
    </div>
  );
}
