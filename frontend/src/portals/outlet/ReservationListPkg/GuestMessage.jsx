/** Kabar WhatsApp ke tamu (M-258): hasil sebenarnya dari server, tidak pernah dianggap terkirim. */
import { useState } from "react";
import { MessageCircle } from "lucide-react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import api from "@/lib/api";
import { fmtDateTime } from "@/lib/format";

const EVENT = { received: "reservasi diterima", confirmed: "konfirmasi", changed: "perubahan", rescheduled: "jadwal baru", cancelled: "pembatalan" };
const CALL = "Hubungi tamunya langsung.";

/** → { text, ok } untuk satu reservasi; null = reservasi lama sebelum fitur ini. */
export function guestMessageInfo(r) {
  const m = r?.guest_message;
  if (!m) return null;
  const what = EVENT[m.event] || "reservasi";
  if (m.status === "sent") return { ok: true, text: `Kabar ${what} terkirim lewat WhatsApp, ${fmtDateTime(m.at)}` };
  if (m.status === "not_configured") return { ok: false, text: `WhatsApp belum aktif, tamu belum dikabari. ${CALL}` };
  if (m.status === "queued") return { ok: false, text: `Kabar ${what} belum terkirim, dicoba lagi otomatis.${m.error ? ` ${m.error}` : ""}` };
  return { ok: false, text: `Kabar ${what} gagal terkirim. ${m.error || ""} ${CALL}` };
}

/** Toast sesudah reservasi berubah. Tamu belum dikabari → peringatan yang tampil lebih lama, bukan tanda berhasil. */
export function toastWithGuestMessage(title, r) {
  const info = guestMessageInfo(r);
  if (!info || info.ok) toast.success(title, { description: info?.text });
  else toast.warning(title, { description: `${info.text}${r.customer_phone ? ` Nomornya ${r.customer_phone}.` : ""}`, duration: 12000 });
}

/** Toast sesudah status diganti; hanya konfirmasi dan pembatalan yang dikabarkan ke tamu. */
export const toastStatusChanged = (title, status, r) =>
  (["confirmed", "cancelled"].includes(status) ? toastWithGuestMessage(title, r) : toast.success(title));

/** Tanda di daftar: tamu reservasi yang belum lewat belum menerima kabar terakhir. */
export function GuestMessageFlag({ reservation: r, today }) {
  const status = r.guest_message?.status;
  if (!["failed", "queued"].includes(status) || r.reservation_date < today || ["completed", "no_show"].includes(r.status)) return null;
  return (
    <p className="mt-1 flex items-center gap-1 text-xs text-amber-800 dark:text-amber-400" title={guestMessageInfo(r).text}
      data-testid={`guest-message-flag-${r.id}`}>
      <MessageCircle className="h-3.5 w-3.5 shrink-0" /> {status === "failed" ? "Tamu belum dikabari" : "Kabar belum terkirim"}
    </p>
  );
}

export default function GuestMessage({ reservation, canResend, onSent }) {
  const [busy, setBusy] = useState(false);
  const info = guestMessageInfo(reservation);
  const off = reservation.guest_message?.status === "not_configured";

  const resend = async () => {
    setBusy(true);
    try {
      const { data } = await api.post(`/reservations/${reservation.id}/notify`);
      const res = data?.data || {};
      (res.success ? toast.success : toast.error)(res.message || "Pesan belum terkirim");
      if (res.guest_message) onSent({ ...reservation, guest_message: res.guest_message });
    } catch (e) {
      toast.error(e.response?.data?.errors?.[0]?.message || "Pesan belum terkirim. Coba lagi.");
    } finally { setBusy(false); }
  };

  return (
    <div className="flex flex-wrap items-center gap-2 text-xs" data-testid="guest-message">
      <MessageCircle className="h-4 w-4 shrink-0 text-muted-foreground" />
      <p className={`flex-1 min-w-[12rem] ${!info || info.ok ? "text-muted-foreground" : "text-amber-800 dark:text-amber-400"}`}>
        {info?.text || "Belum ada kabar WhatsApp yang dikirim ke tamu."}
      </p>
      {canResend && !["completed", "no_show"].includes(reservation.status) && (
        <Button size="sm" variant="outline" onClick={resend} disabled={busy} data-testid="btn-resend-guest-message">
          {busy ? "Mengirim…" : info?.ok ? "Kirim ulang" : off ? "Coba kirim" : "Kirim WhatsApp"}
        </Button>
      )}
    </div>
  );
}
