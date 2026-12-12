/** Asisten AI (/ai) — percakapan layar penuh, persetujuan usulan aksi, Dashboard AI, dokumen (pustaka laporan & kotak
 * masuk email), Impor Cerdas, kualitas data, monitor & otomasi, WhatsApp, memori & pengetahuan, pemakaian & pengaturan.
 * Panel Asisten AI di TopNav memakai sesi yang sama. Rencana: docs/ai/AGENTIC_AI_PLAN_2026-11-25.md. */
import { Routes, Route, Navigate, useLocation } from "react-router-dom";
import { useAuth } from "@/lib/auth";
import { makeGate } from "@/lib/portalGate";
import AISettingsPage from "@/portals/ai/AISettingsPage";
import AIImportPage from "@/portals/ai/AIImportPage";
import AIWhatsAppPage from "@/portals/ai/AIWhatsAppPage";
import AIDataQualityPage from "@/portals/ai/AIDataQualityPage";
import AIKnowledgePage from "@/portals/ai/AIKnowledgePage";
import AIAutomationsPage from "@/portals/ai/AIAutomationsPage";

/** Chat, Dashboard AI & Dokumen AI kini di Beranda (/erp) + panel Hasil; Persetujuan AI di Pusat Persetujuan.
 *  Alamat lama dialihkan (bookmark, tautan WhatsApp/otomasi `?session=` tetap jalan). */
function ToHome({ panel }) {
  const { search } = useLocation();
  const p = new URLSearchParams(search);
  if (panel) p.set("panel", panel);
  const q = p.toString();
  return <Navigate to={`/erp${q ? `?${q}` : ""}`} replace />;
}

export default function AIPortal() {
  const { user } = useAuth();
  if (!user) return null;
  const g = makeGate(user);
  return (
    // "contents": halaman chat /ai mengisi tinggi layar (flex dari AppShell diteruskan ke halaman)
    <div data-testid="ai-portal" className="contents">
      <Routes>
        <Route index element={g("ai.agent.use", <ToHome />)} />
      <Route path="dashboard" element={g("ai.agent.use", <ToHome panel="dashboard" />)} />
      <Route path="import" element={g("import.smart.use", <AIImportPage />)} />
      <Route path="whatsapp" element={g("ai.wa.use", <AIWhatsAppPage />)} />
      <Route path="automations" element={g("ai.agent.automate", <AIAutomationsPage />)} />
      <Route path="documents" element={g("ai.agent.use", <ToHome panel="files" />)} />
      <Route path="knowledge" element={g("ai.agent.use", <AIKnowledgePage />)} />
      <Route path="data-quality" element={g(["admin.master_data.manage", "inventory.view", "procurement.vendor.read"], <AIDataQualityPage />)} />
      <Route path="approvals" element={g("ai.agent.use", <Navigate to="/my-approvals?view=ai" replace />)} />
      <Route path="settings" element={g("ai.agent.admin", <AISettingsPage />)} />
      <Route path="*" element={<Navigate to="/erp" replace />} />
      </Routes>
    </div>
  );
}
