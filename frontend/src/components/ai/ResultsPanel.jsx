/** Panel "Hasil" di Beranda — hasil kerja AI tanpa pindah halaman (audit 30 Nov, F1):
 *  Dashboard (grafik yang disematkan), File (laporan buatan AI & kotak masuk email), Usulan (aksi menunggu persetujuan).
 *  Isi tiap tab = halaman yang sama dalam mode `embedded`; dimuat ulang saat chat menghasilkan sesuatu
 *  (event "aurora-ai-results"). */
import { X } from "lucide-react";
import { Button } from "@/components/ui/button";
import SegmentedFilter from "@/components/shared/SegmentedFilter";
import AIDashboardPage from "@/portals/ai/AIDashboardPage";
import AIDocumentsPage from "@/portals/ai/AIDocumentsPage";
import AIActionsPage from "@/portals/ai/AIActionsPage";

export const RESULT_TABS = [
  { value: "dashboard", label: "Dashboard" },
  { value: "files", label: "File" },
  { value: "usulan", label: "Usulan" },
];

export default function ResultsPanel({ tab, onTab, onClose }) {
  return (
    <div className="flex h-full min-h-0 flex-col" data-testid="ai-results-panel">
      <div className="h-12 shrink-0 flex items-center gap-2 px-3 border-b border-border">
        <SegmentedFilter value={tab} onChange={onTab} options={RESULT_TABS} ariaLabel="Hasil Asisten AI" testId="ai-results-tabs" />
        <Button size="icon-sm" variant="ghost" className="ml-auto" onClick={onClose} aria-label="Tutup panel hasil" data-testid="ai-results-close">
          <X className="h-4 w-4" />
        </Button>
      </div>
      <div className="flex-1 min-h-0 overflow-y-auto overflow-x-hidden p-3">
        {tab === "dashboard" && <AIDashboardPage embedded />}
        {tab === "files" && <AIDocumentsPage embedded />}
        {tab === "usulan" && <AIActionsPage embedded />}
      </div>
    </div>
  );
}
