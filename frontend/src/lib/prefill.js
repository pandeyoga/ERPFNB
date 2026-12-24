/** Isi awal form lewat URL (`?prefill=`): JSON → base64 yang aman di URL. Dipakai Low Stock → PR dan PR Consolidation → PO. */
export function encodePrefill(payload) {
  return encodeURIComponent(btoa(unescape(encodeURIComponent(JSON.stringify(payload)))));
}

export function decodePrefill(raw) {
  if (!raw) return null;
  try {
    // "+" yang lolos tanpa encode terbaca sebagai spasi oleh URLSearchParams
    return JSON.parse(decodeURIComponent(escape(atob(raw.replace(/ /g, "+")))));
  } catch {
    return null;
  }
}
