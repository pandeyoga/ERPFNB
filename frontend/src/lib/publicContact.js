/** Kontak toko di situs publik: tautan telepon & WhatsApp dari data toko (tanpa nomor cadangan — nomor contoh membuat
 * tamu menghubungi orang yang salah). */
const digits = (raw) => String(raw || "").replace(/\D/g, "");

/** Nomor internasional tanpa "+", mis. "0812…" → "62812…". */
const international = (raw) => {
  const d = digits(raw);
  if (d.startsWith("0")) return `62${d.slice(1)}`;
  return d.startsWith("8") ? `62${d}` : d;
};

export const telLink = (phone) => (digits(phone) ? `tel:${String(phone).trim().startsWith("+") ? "+" : ""}${digits(phone)}` : "");

/** Tautan WhatsApp toko: nomor WhatsApp-nya, atau nomor telepon bila itu nomor seluler. "" = toko tidak punya WhatsApp. */
export function waLink(outlet, text = "") {
  const mobile = international(outlet?.phone);
  const number = international(outlet?.whatsapp) || (mobile.startsWith("628") ? mobile : "");
  if (!number) return "";
  return `https://wa.me/${number}${text ? `?text=${encodeURIComponent(text)}` : ""}`;
}
