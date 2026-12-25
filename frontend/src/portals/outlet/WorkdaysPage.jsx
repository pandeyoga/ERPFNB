/** /outlet/workdays — hari kerja tim per bulan, diisi manajer toko lalu dikirim ke HR (M-362).
 *  `?period=YYYY-MM` dari tautan notifikasi; tanpa itu bulan yang terakhir dipilih di sesi ini, bawaannya bulan lalu sebab
 *  diisi sesudah bulannya selesai. */
import { useSearchParams } from "react-router-dom";
import { CalendarCheck, Store } from "lucide-react";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import EmptyState from "@/components/shared/EmptyState";
import PageHeader from "@/components/shared/PageHeader";
import { confirmDiscard } from "@/components/shared/UnsavedChanges";
import WorkdaysSheet from "@/components/shared/WorkdaysSheet";
import { periodJakarta } from "@/lib/format";
import { useOutletScopeCtx } from "./OutletScopeContext";

const SS_KEY = "outlet_workdays_period";
const remembered = () => { try { return sessionStorage.getItem(SS_KEY) || ""; } catch { return ""; } };
const remember = (value) => { try { sessionStorage.setItem(SS_KEY, value); } catch { /* mode privat */ } };

export default function WorkdaysPage() {
  const { outletId } = useOutletScopeCtx();
  const [params, setParams] = useSearchParams();
  const asked = params.get("period") || remembered();
  const period = /^\d{4}-(0[1-9]|1[0-2])$/.test(asked) ? asked : periodJakarta(1);
  const pick = async (value) => {
    if (!value || value > periodJakarta() || !(await confirmDiscard())) return;
    remember(value);
    setParams({ period: value }, { replace: true });
  };
  return (
    <div className="space-y-3 lg:space-y-4" data-testid="outlet-workdays-page">
      <PageHeader icon={CalendarCheck} title="Hari Kerja" subtitle="Isi berapa hari tiap orang bekerja. Service charge toko dibagi menurut angka ini" />
      <div className="flex items-center gap-2">
        <Label htmlFor="workdays-period">Bulan</Label>
        <Input id="workdays-period" type="month" className="w-44" value={period} max={periodJakarta()}
          onChange={(e) => pick(e.target.value)} data-testid="workdays-period" />
      </div>
      {outletId ? <WorkdaysSheet key={`${outletId}-${period}`} period={period} outletId={outletId} />
        : <EmptyState icon={Store} title="Pilih toko dulu" description="Pilih toko lewat pemilih toko di kanan atas halaman ini." />}
    </div>
  );
}
