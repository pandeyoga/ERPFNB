/** AdvancePayouts — /finance/staff-pay?tab=advances: kasbon yang disetujui HR, uangnya dikeluarkan keuangan (M-357).
 *
 * Orang keuangan memilih rekening & tanggal lalu menandai dibayar; baru saat itu jurnal dan jadwal potongan dibuat.
 * Boleh tidaknya mencairkan dinilai server per baris (`can_pay`, `pay_blocked`): penyetuju, pembuat pengajuan, dan
 * penerimanya sendiri tidak boleh. */
import { useCallback, useEffect, useState } from "react";
import { Banknote, Wallet, XCircle } from "lucide-react";
import api, { fetchAll, unwrap } from "@/lib/api";
import { idempotencyConfig, newIdempotencyKey } from "@/lib/idempotency";
import { fmtDate, fmtRp, isoDateJakarta, todayJakartaISO } from "@/lib/format";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import AsyncButton from "@/components/shared/AsyncButton";
import DataTable from "@/components/shared/DataTable";
import EmptyState from "@/components/shared/EmptyState";
import ListToolbar, { StatusTabs } from "@/components/shared/ListToolbar";
import PageHeader from "@/components/shared/PageHeader";
import RowActions from "@/components/shared/RowActions";
import SimpleSelect from "@/components/shared/SimpleSelect";
import { promptDialog } from "@/components/shared/confirmDialog";
import { postMoneyOut } from "@/components/shared/lowFunds";
import { toast } from "sonner";
import { activeOnly, errMsg } from "./cashBankShared";

const TABS = [{ key: "waiting", label: "Menunggu dicairkan" }, { key: "paid", label: "Sudah dicairkan" }];

function PayDialog({ row, accounts, onClose, onPaid }) {
  const [form, setForm] = useState({ bank_account_id: "", payment_date: todayJakartaISO(), payment_ref: "" });
  const [key] = useState(newIdempotencyKey);
  const approvedOn = row.approved_at ? isoDateJakarta(row.approved_at) : undefined;   // tidak bisa dibayar sebelum disetujui
  const set = (k) => (v) => setForm((f) => ({ ...f, [k]: v }));

  const pay = async () => {
    if (!form.bank_account_id) return toast.error("Pilih rekening yang dipakai membayar");
    if (!form.payment_date) return toast.error("Isi tanggal bayar");
    if (approvedOn && form.payment_date < approvedOn) {
      return toast.error(`Kasbon ini baru disetujui ${fmtDate(approvedOn)}. Pilih tanggal itu atau sesudahnya.`);
    }
    try {
      const saved = await postMoneyOut(`/hr/advances/${row.id}/disburse`, {
        bank_account_id: form.bank_account_id, payment_date: form.payment_date,
        ...(form.payment_ref.trim() && { payment_ref: form.payment_ref.trim() }),
      }, idempotencyConfig(key));
      if (!saved) return undefined;          // saldo rekening kurang dan pengguna batal menulis alasan
      toast.success(`Kasbon ${row.doc_no} ditandai dibayar`);
      return onPaid();
    } catch (e) {
      return toast.error(errMsg(e, "Gagal menandai kasbon dibayar"));
    }
  };

  return (
    <Dialog open onOpenChange={(o) => { if (!o) onClose(); }}>
      <DialogContent className="max-w-md" data-testid="advance-pay-dialog">
        <DialogHeader>
          <DialogTitle>Cairkan kasbon {fmtRp(row.principal)}</DialogTitle>
          <DialogDescription>
            {row.employee_name} · {row.doc_no}. Kirim dulu uangnya, lalu catat di sini. Potongan gajinya mulai bulan
            berikutnya.
          </DialogDescription>
        </DialogHeader>
        <div className="space-y-3">
          <div className="space-y-1.5">
            <Label htmlFor="adv-pay-account">Dibayar dari rekening</Label>
            <SimpleSelect id="adv-pay-account" value={form.bank_account_id} onValueChange={set("bank_account_id")}
              options={[{ value: "", label: "— pilih —" }, ...accounts.map((a) => ({ value: a.id, label: a.name }))]}
              testId="advance-pay-account" />
            {accounts.length === 0 && (
              <p className="text-xs text-amber-800 dark:text-amber-400">
                Belum ada rekening yang siap dipakai. Tambahkan di Keuangan › Kas &amp; Bank › Rekening.
              </p>
            )}
          </div>
          <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
            <div className="space-y-1.5">
              <Label htmlFor="adv-pay-date">Tanggal bayar</Label>
              <Input id="adv-pay-date" type="date" min={approvedOn} max={todayJakartaISO()} value={form.payment_date}
                onChange={(e) => set("payment_date")(e.target.value)} data-testid="advance-pay-date" />
            </div>
            <div className="space-y-1.5">
              <Label htmlFor="adv-pay-ref">No. Referensi (opsional)</Label>
              <Input id="adv-pay-ref" value={form.payment_ref} onChange={(e) => set("payment_ref")(e.target.value)}
                placeholder="No. bukti transfer" data-testid="advance-pay-ref" />
            </div>
          </div>
        </div>
        <DialogFooter>
          <Button variant="outline" onClick={onClose}>Batal</Button>
          <AsyncButton onClick={pay} busyText="Menyimpan…" data-testid="advance-pay-submit">Tandai Dibayar</AsyncButton>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}

/** Tab di StaffPayHub (judulnya mengisi header hub). */
export default function AdvancePayouts() {
  const [tab, setTab] = useState("waiting");
  const [rows, setRows] = useState([]);
  const [loading, setLoading] = useState(true);
  const [accounts, setAccounts] = useState([]);
  const [paying, setPaying] = useState(null);
  const paid = tab === "paid";

  const load = useCallback(async () => {
    setLoading(true);
    try { setRows(unwrap(await api.get("/hr/advances/to-pay", { params: paid ? { paid: true } : {}, scope: false })) || []); }
    catch (e) { setRows([]); toast.error(errMsg(e, "Gagal memuat kasbon")); }
    finally { setLoading(false); }
  }, [paid]);
  useEffect(() => { load(); }, [load]);
  useEffect(() => {
    fetchAll("/master/bank-accounts")
      .then((r) => setAccounts(activeOnly(unwrap(r)).filter((a) => a.gl_account_id)))
      .catch(() => setAccounts([]));
  }, []);

  const cancel = async (row) => {
    const reason = await promptDialog({
      title: "Batalkan kasbon ini?", label: "Alasan", confirmText: "Batalkan Kasbon", testId: "advance-cancel-dialog",
      description: `${row.doc_no} · ${row.employee_name} · ${fmtRp(row.principal)}. Uangnya belum keluar. Karyawan dan HR dikabari.`,
    });
    if (!reason) return;
    try {
      await api.post(`/hr/advances/${row.id}/cancel`, { reason });
      toast.success("Kasbon dibatalkan");
      load();
    } catch (e) { toast.error(errMsg(e, "Gagal membatalkan kasbon")); }
  };

  const columns = [
    { key: "employee_name", label: "Karyawan", primary: true, sortable: true,
      render: (r) => <div>{r.employee_name || "-"}<div className="text-xs text-muted-foreground">{r.doc_no}</div>
        {(r.low_funds_notes || []).map((n) => (
          <div key={n.at} className="text-xs text-muted-foreground whitespace-normal break-words">Saldo kurang, dilanjutkan {n.by_name}: {n.reason}</div>
        ))}</div> },
    { key: "outlet_name", label: "Toko", sortable: true, render: (r) => r.outlet_name || "-" },
    { key: "principal", label: "Nominal", numeric: true, sortable: true, render: (r) => <span className="whitespace-nowrap">{fmtRp(r.principal)}</span> },
    { key: "terms_months", label: "Lama Cicilan", render: (r) => `${r.terms_months || 1} bulan`, hideOnMobile: true },
    ...(paid ? [
      { key: "payment_date", label: "Tanggal Bayar", sortable: true, render: (r) => fmtDate(r.payment_date) },
      { key: "bank_account_name", label: "Rekening", render: (r) => r.bank_account_name || "-" },
      { key: "paid_by_name", label: "Dicairkan oleh", render: (r) => r.paid_by_name || "-", hideOnMobile: true },
    ] : [
      { key: "approved_at", label: "Disetujui HR", sortable: true,
        render: (r) => <div>{fmtDate(r.approved_at)}<div className="text-xs text-muted-foreground">{r.approved_by_name || ""}</div></div> },
    ]),
  ];

  const actions = (r) => (
    <RowActions
      testId={`advance-pay-actions-${r.id}`}
      primary={r.can_pay
        ? { label: "Cairkan", icon: Banknote, onClick: () => setPaying(r), testId: `advance-pay-${r.id}` }
        : <span className="text-xs text-muted-foreground" title={r.pay_blocked} data-testid={`advance-pay-blocked-${r.id}`}>Perlu orang lain</span>}
      items={[{ label: "Batalkan kasbon", icon: XCircle, destructive: true, onSelect: () => cancel(r), testId: `advance-cancel-${r.id}` }]}
    />
  );

  return (
    <div className="space-y-3 lg:space-y-4" data-testid="advance-payouts">
      <PageHeader icon={Wallet} title="Pencairan Kasbon"
        subtitle="Kasbon yang sudah disetujui HR. Uangnya dikeluarkan keuangan, bukan oleh yang menyetujui." />
      <div className="glass-card overflow-hidden">
        <ListToolbar>
          <StatusTabs value={tab} onChange={setTab} options={TABS} testId="advance-payouts-tabs" tabTestId={(k) => `advance-payouts-tab-${k}`} />
        </ListToolbar>
        <DataTable
          columns={columns} rows={rows} loading={loading} rowTestIdPrefix="advance-payout"
          rowAction={paid ? undefined : actions}
          empty={<EmptyState icon={Wallet} title={paid ? "Belum ada kasbon yang dicairkan" : "Tidak ada kasbon yang menunggu"}
            description={paid ? "Kasbon yang ditandai dibayar tampil di sini." : "Kasbon muncul di sini sesudah disetujui HR."} />}
        />
      </div>
      {paying && (
        <PayDialog key={paying.id} row={paying} accounts={accounts} onClose={() => setPaying(null)}
          onPaid={() => { setPaying(null); load(); }} />
      )}
    </div>
  );
}
