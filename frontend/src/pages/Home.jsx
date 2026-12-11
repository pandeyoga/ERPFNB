/** /erp — Beranda (audit 30 Nov, F1: AI-native untuk semua peran).
 *  Pengguna dengan Asisten AI → ruang kerja AI (AIChatPage: chat + perlu tindakan + checklist + panel Hasil).
 *  Tanpa izin AI → Beranda ringan (perlu tindakan + checklist) tanpa chat. */
import { useEffect, useState } from "react";
import { Home as HomeIcon } from "lucide-react";
import PageHeader from "@/components/shared/PageHeader";
import HomeWelcome from "@/components/ai/HomeWelcome";
import AIChatPage from "@/portals/ai/AIChatPage";
import api, { unwrap } from "@/lib/api";
import { useAuth } from "@/lib/auth";
import { canOpenPath } from "@/lib/unifiedNav";

export const canUseAIHome = (user) => canOpenPath(user, "/ai");

function HomeLite({ user }) {
  const [summary, setSummary] = useState(null);
  useEffect(() => {
    api.get("/home/summary", { scope: false }).then((r) => setSummary(unwrap(r))).catch(() => setSummary({ perlu_tindakan: [], setup: [] }));
  }, []);
  return (
    <div className="space-y-3 md:space-y-4" data-testid="home-lite">
      <PageHeader icon={HomeIcon} title="Beranda" subtitle={`Halo, ${user?.full_name || "Anda"} — ringkasan yang perlu Anda tindak lanjuti`} />
      <HomeWelcome summary={summary} />
    </div>
  );
}

export default function Home() {
  const { user } = useAuth();
  return canUseAIHome(user) ? <AIChatPage /> : <HomeLite user={user} />;
}
