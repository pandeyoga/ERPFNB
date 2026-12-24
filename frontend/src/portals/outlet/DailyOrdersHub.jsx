/** Daily Orders — pesanan harian per bagian: Kitchen (KDO), Bar (BDO), Floor (FDO).
 *
 *  Tab hanya bagian yang boleh dibuat pengguna; tanpa `?type` (atau bagian yang bukan miliknya) = bagian pertamanya.
 *    /outlet/daily-orders?type=bdo          → daftar Bar
 *    /outlet/daily-orders?type=bdo&id=…     → langsung membuka pesanannya (tautan notifikasi)
 *    /outlet/daily-orders?type=bdo&new=1    → langsung membuka formulir (tombol "Pesan bahan" di Beranda)
 *  Rute lama /outlet/kdo, /bdo, /fdo dialihkan ke sini (OutletPortal.jsx). */
import { useMemo } from "react";
import { useSearchParams } from "react-router-dom";
import { ClipboardList } from "lucide-react";
import { Tabs, TabsList, TabsTrigger } from "@/components/ui/tabs";
import PageHeader from "@/components/shared/PageHeader";
import { useAuth } from "@/lib/auth";
import KdoBdoList from "./KdoBdoList";
import { allowedDailyOrderKinds } from "./dailyOrderKinds";

export default function DailyOrdersHub() {
  const { can } = useAuth();
  const [searchParams, setSearchParams] = useSearchParams();
  const tabs = allowedDailyOrderKinds(can);
  const type = (searchParams.get("type") || "").toLowerCase();
  const active = (tabs.find((t) => t.id === type) || tabs[0])?.id;
  const id = searchParams.get("id");
  const isNew = searchParams.get("new") === "1";
  const openTarget = useMemo(() => (id ? { id } : isNew && active ? { kind: active } : null), [id, isNew, active]);

  const setTab = (next) => setSearchParams({ type: next }, { replace: true });
  if (!active) return null; // guard route sudah menolak pengguna tanpa satu pun izin pesanan

  return (
    <div className="space-y-3 lg:space-y-4" data-testid="daily-orders-hub">
      <PageHeader
        icon={ClipboardList}
        title="Daily Orders"
        subtitle="Pesan bahan harian per bagian. Ketuk pesanan untuk melihat isi dan statusnya."
        className="mb-0 md:mb-0"
      />

      <Tabs value={active} onValueChange={setTab}>
        <TabsList aria-label="Bagian" data-testid="daily-orders-tabs">
          {tabs.map(({ id: kind, name, icon: Icon }) => (
            <TabsTrigger key={kind} value={kind} data-testid={`tab-${kind}`}>
              <Icon /> {name}
            </TabsTrigger>
          ))}
        </TabsList>
      </Tabs>

      <div data-testid={`daily-orders-content-${active}`}>
        <KdoBdoList key={active} kind={active} openTarget={openTarget} onDialogClosed={openTarget ? () => setTab(active) : undefined} />
      </div>
    </div>
  );
}
