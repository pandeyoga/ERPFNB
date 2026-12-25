/** Setujui & posting payroll — satu alur untuk ikon baris dan dialog detail. Selalu ditanya dulu (uji lapangan IJ no. 3:
 *  dulu satu klik langsung membukukan gaji sebulan), lalu bertanya lagi bila server menemukan service charge/insentif
 *  yang belum diposting (409 VARIABLE_PAY_NOT_POSTED, IJ no. 1). */
import { confirmDialog } from "@/components/shared/confirmDialog";
import { dayjs, fmtRp } from "@/lib/format";
import api, { unwrap } from "@/lib/api";

const TEXT = {
  approve: {
    title: "Setujui payroll ini?", confirm: "Setujui", force: "Tetap setujui",
    note: "Setelah disetujui, karyawan bisa melihat slip gajinya. Masih bisa dibatalkan selama belum diposting.",
  },
  post: {
    title: "Posting payroll ke jurnal?", confirm: "Posting", force: "Tetap posting",
    note: "Jurnal gaji dibuat dan cicilan kasbon dicatat lunas. Payroll yang sudah diposting tidak bisa dibatalkan.",
  },
};

/** Nama toko payroll; tanpa toko = payroll untuk semua toko. */
export const payrollOutletName = (cycle, outlets) => (cycle?.outlet_id
  ? outlets.find((o) => o.id === cycle.outlet_id)?.name || "Toko lain" : "Semua toko");

/** @returns data payroll terbaru, atau null bila pengguna tidak jadi. */
export async function runPayrollAction({ id }, action, outletName) {
  const t = TEXT[action];
  const url = `/hr/payroll/${id}/${action}`;
  const cycle = unwrap(await api.get(`/hr/payroll/${id}`));     // baris daftar tidak memuat peringatannya
  if (cycle.negative_pay?.length) {       // server menolak juga (PAYROLL_NEGATIVE_PAY); di sini sebabnya disebut sebelum bertanya
    await confirmDialog({
      title: "Ada gaji bersih yang minus", description: cycle.negative_pay.map((r) => r.message).join("\n\n"), destructive: false,
      confirmText: "Mengerti", cancelText: null, testId: "hr-payroll-negative-dialog",
    });
    return null;
  }
  if (!(await confirmDialog({
    title: t.title,
    description: [
      `Toko: ${outletName}`,
      `Periode: ${dayjs(`${cycle.period}-01`).format("MMMM YYYY")}`,
      `Karyawan: ${(cycle.employees || []).length} orang`,
      `Total bruto: ${fmtRp(cycle.total_gross)}`,
      `Dibayarkan ke karyawan: ${fmtRp(cycle.total_take_home)}`,
      "", t.note,
    ].join("\n"),
    confirmText: t.confirm, cancelText: "Kembali", destructive: false, testId: `hr-payroll-${action}-dialog`,
  }))) return null;
  try {
    return unwrap(await api.post(url));
  } catch (e) {
    const err = e?.response?.data?.errors?.[0] || {};
    if (err.code !== "VARIABLE_PAY_NOT_POSTED") throw e;
    if (!(await confirmDialog({
      title: "Ada yang tidak ikut dibayar", description: err.message, destructive: true,
      confirmText: t.force, cancelText: "Kembali", testId: "hr-payroll-unposted-dialog",
    }))) return null;
    return unwrap(await api.post(url, { confirm_unposted_variable: true }));
  }
}
