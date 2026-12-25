/** PATCH data master. Perubahan yang berakibat ke data lain ditolak server (409) sampai pengguna menyetujui akibatnya; keputusannya
 *  dicatat di server. → respons, atau null bila pengguna batal. */
import api from "@/lib/api";
import { confirmDialog } from "@/components/shared/confirmDialog";

const CONFIRMABLE = {
  EMPLOYEE_HAS_ADVANCE: { title: "Karyawan masih punya kasbon", testId: "employee-advance-confirm", flag: "confirm_open_advance" },   // M-341
  ACCOUNT_IN_USE: { title: "Akun masih dipakai", testId: "account-in-use-confirm", flag: "confirm_in_use" },                         // M-240
};

export default async function patchMaster(url, payload) {
  try {
    return await api.patch(url, payload);
  } catch (e) {
    const err = e.response?.data?.errors?.[0];
    const ask = CONFIRMABLE[err?.code];
    if (!ask) throw e;
    const { flag, ...dialog } = ask;
    const yes = await confirmDialog({ ...dialog, description: err.message, destructive: true, confirmText: "Tetap nonaktifkan", cancelText: "Kembali" });
    return yes ? api.patch(url, { ...payload, [flag]: true }) : null;
  }
}
