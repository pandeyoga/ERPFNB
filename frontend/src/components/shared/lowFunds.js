/** Uang keluar melebihi saldo buku rekening (M-019): boleh dilanjutkan, tetapi alasannya wajib ditulis.
 *
 * - Saldo kurang sudah diketahui layar (`funds.message` dari server) → alasan diminta di dialog setujui
 *   (`confirmApprove({ funds })` mengembalikan teksnya) lalu dikirim lewat `withReason(ok, body)`.
 * - Baru diketahui server saat menyimpan (409 `INSUFFICIENT_FUNDS`) → `postMoneyOut` menanyakan alasan, lalu mengirim ulang
 *   (`sendMoneyOut(kirim, body)` bila bukan POST).
 */
import api from "@/lib/api";
import { promptDialog } from "@/components/shared/confirmDialog";

const LOW_FUNDS = "INSUFFICIENT_FUNDS";

/** `ok` = hasil `confirmApprove`: true, atau alasan yang ditulis. */
export const withReason = (ok, body = {}) => (typeof ok === "string" ? { ...body, low_funds_reason: ok } : body);

/** POST yang mengeluarkan uang. → respons, atau null bila pengguna batal menulis alasan. */
export const postMoneyOut = (url, body = {}, ...config) => sendMoneyOut((b) => api.post(url, b, ...config), body);

export async function sendMoneyOut(send, body = {}) {
  try {
    return await send(body);
  } catch (e) {
    const err = e?.response?.data?.errors?.[0];
    if (err?.code !== LOW_FUNDS) throw e;
    const reason = await promptDialog({ title: "Saldo rekening tidak cukup", description: err.message, destructive: false,
      label: "Alasan tetap dilanjutkan", confirmText: "Tetap lanjutkan", testId: "low-funds-dialog" });
    return reason ? send(withReason(reason, body)) : null;
  }
}
