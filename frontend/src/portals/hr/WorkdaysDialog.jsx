/** WorkdaysDialog — HR memeriksa hari kerja kiriman toko sebelum menghitung service charge (M-362).
 *  Daftar toko satu bulan → buka satu toko untuk memeriksa, mengisi, atau membetulkan. */
import { useCallback, useEffect, useState } from "react";
import { ArrowLeft, Users } from "lucide-react";
import api, { unwrap, unwrapError } from "@/lib/api";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Dialog, DialogContent, DialogDescription, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import DataTable from "@/components/shared/DataTable";
import EmptyState from "@/components/shared/EmptyState";
import StatusPill from "@/components/shared/StatusPill";
import { confirmDiscard } from "@/components/shared/UnsavedChanges";
import WorkdaysSheet, { WORKDAYS_STATUS } from "@/components/shared/WorkdaysSheet";
import { fmtQty, periodJakarta, periodLabel } from "@/lib/format";

/** `start` = { period, outletId } saat dibuka (dari tautan notifikasi atau formulir hitung); null = tertutup. */
export default function WorkdaysDialog({ start, onClose }) {
  const [period, setPeriod] = useState("");
  const [outletId, setOutletId] = useState("");
  const [rows, setRows] = useState([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState(null);

  useEffect(() => {
    if (start) { setPeriod(start.period || periodJakarta(1)); setOutletId(start.outletId || ""); }
  }, [start]);

  const load = useCallback(async () => {
    if (!start || !period) return;
    setLoading(true);
    try {
      setRows(unwrap(await api.get("/hr/workdays/summary", { params: { period } })) || []);
      setError(null);
    } catch (e) { setError(unwrapError(e)); } finally { setLoading(false); }
  }, [start, period]);
  useEffect(() => { load(); }, [load]);

  const leave = async (then) => { if (await confirmDiscard()) then(); };
  const outlet = rows.find((r) => r.outlet_id === outletId);
  return (
    <Dialog open={!!start} onOpenChange={(o) => { if (!o) leave(onClose); }}>
      <DialogContent className="max-w-2xl max-h-[90vh] overflow-y-auto" data-testid="hr-workdays-dialog">
        <DialogHeader>
          <DialogTitle>{outletId ? `Hari kerja ${outlet?.outlet_name || "toko"}` : "Hari kerja per toko"}</DialogTitle>
          <DialogDescription>
            {outletId ? `${periodLabel(period)}. Tiap pembetulan tercatat, dan manajer toko dikabari.`
              : "Diisi manajer toko di portal Outlet, menu Hari Kerja. Service charge baru bisa dihitung sesudah dikirim."}
          </DialogDescription>
        </DialogHeader>
        {outletId ? (
          <>
            <div>
              <Button size="sm" variant="ghost" onClick={() => leave(() => setOutletId(""))} data-testid="hr-workdays-back">
                <ArrowLeft /> Semua toko
              </Button>
            </div>
            {period && <WorkdaysSheet key={`${outletId}-${period}`} review period={period} outletId={outletId} onSaved={load} />}
          </>
        ) : (
          <>
            <div className="flex items-center gap-2">
              <Label htmlFor="hr-workdays-period">Bulan</Label>
              <Input id="hr-workdays-period" type="month" className="w-44" value={period} max={periodJakarta()}
                onChange={(e) => e.target.value && setPeriod(e.target.value)} data-testid="hr-workdays-period" />
            </div>
            <DataTable
              columns={[
                { key: "outlet_name", label: "Toko", primary: true, sortable: true },
                { key: "staff", label: "Orang", numeric: true, render: (r) => (r.missing && r.status !== "empty" ? `${r.staff} (${r.missing} kosong)` : r.staff) },
                { key: "total_days", label: "Hari kerja", numeric: true, render: (r) => fmtQty(r.total_days) },
                { key: "status", label: "Status", align: "center", sortable: true,
                  render: (r) => <StatusPill status={WORKDAYS_STATUS[r.status][0]} label={WORKDAYS_STATUS[r.status][1]} /> },
              ]}
              rows={rows.map((r) => ({ ...r, id: r.outlet_id }))}
              loading={loading}
              onRowClick={(r) => setOutletId(r.outlet_id)}
              rowTestIdPrefix="hr-workdays-row"
              empty={<EmptyState icon={Users} title={error ? "Daftar tidak bisa dimuat" : "Belum ada toko"} description={error || undefined} />}
            />
          </>
        )}
      </DialogContent>
    </Dialog>
  );
}
