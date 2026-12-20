/** toSpeech — ubah jawaban markdown Asisten AI menjadi teks yang enak dibacakan (fungsi murni, tanpa import).
 *
 * Dibuang: blok kode, tabel (baris "|"), gambar, URL mentah, tag HTML, garis, tanda markdown (#, *, _, `, >), emoji.
 * Tautan [label](url) → label; judul & poin daftar → kalimat. Yang dibacakan hanya bagian awal: sampai sebelum tabel
 * pertama (bila bagian itu berisi kalimat) dan maks. ±maxChars, dipotong di batas kalimat. Bila ada yang dibuang
 * atau dipotong, ditambah "Rinciannya ada di layar." (total tetap ≤ maxChars).
 */

export const MORE_ON_SCREEN = "Rinciannya ada di layar.";
const ONLY_ON_SCREEN = "Jawabannya ada di layar.";

let EMOJI_RE = null;
function emojiRe() {
  if (EMOJI_RE) return EMOJI_RE;
  try {
    // Lewat RegExp agar browser lama yang belum mengenal \p{…} tidak gagal saat memuat modul.
    EMOJI_RE = new RegExp("[\\p{Extended_Pictographic}\\u{1F1E6}-\\u{1F1FF}\\u{1F3FB}-\\u{1F3FF}\\u20E3\\uFE0F\\u200D]", "gu");
  } catch {
    EMOJI_RE = /[\u2190-\u21FF\u2300-\u27BF\u2B00-\u2BFF\uFE0F\u200D\u20E3]|\uD83C[\uDC00-\uDFFF]|\uD83D[\uDC00-\uDFFF]|\uD83E[\uDC00-\uDFFF]/g;
  }
  return EMOJI_RE;
}

const WORDY = /[0-9A-Za-z\u00C0-\u024F\u0370-\u1FFF\u3040-\u9FFF]/;
const isTableLine = (l) => /^\s*\|/.test(l) || /^\s*:?-{3,}:?\s*\|/.test(l);
const endsSentence = (s) => /[.!?…:;]["')\]]*$/.test(s);

function cleanInline(s) {
  return s
    .replace(/!\[[^\]]*\]\([^)]*\)/g, " ")                    // gambar
    .replace(/\[([^\]]+)\]\([^)]*\)/g, "$1")                  // tautan → label
    .replace(/<\/?[a-z][^>]*>/gi, " ")                        // tag HTML
    .replace(/\bhttps?:\/\/\S+/gi, " ")                       // URL mentah
    .replace(/`([^`]*)`/g, "$1")                              // kode inline → isi
    .replace(/(\*\*|__)(.+?)\1/g, "$2")                       // tebal
    .replace(/(^|[^\w*])\*(?!\s)([^*\n]+?)\*(?!\w)/g, "$1$2") // miring *x*
    .replace(/(^|[^\w])_(?!\s)([^_\n]+?)_(?!\w)/g, "$1$2")    // miring _x_
    .replace(/~~/g, "")                                       // coret
    .replace(/~(?=\s?\d)/g, " sekitar ")                      // ~50 → sekitar 50
    .replace(/[*`#>~|]/g, " ")                                // sisa tanda markdown
    .replace(/_/g, " ")                                       // snake_case → kata terpisah
    .replace(emojiRe(), " ")
    .replace(/\s+/g, " ")
    .trim();
}

/** Baris markdown (tanpa kode/tabel) → teks kalimat. Model tidak memotong baris paragraf, jadi tiap baris
 *  (judul, poin daftar, paragraf) diakhiri tanda baca agar dibacakan dengan jeda. */
function linesToText(lines) {
  const out = [];
  for (const raw of lines) {
    const l = raw.trim()
      .replace(/^#{1,6}\s+/, "")                               // judul
      .replace(/^(>\s*)+/, "")                                 // kutipan
      .replace(/^(?:[-*+•]|\d{1,3}[.)])\s+(\[[ xX]\]\s+)?/, ""); // poin daftar / checklist
    if (!l || /^([-*_=]\s*){3,}$/.test(l)) continue;           // baris kosong / garis
    const t = cleanInline(l);
    if (!t || !WORDY.test(t)) continue;
    out.push(endsSentence(t) ? t : `${t}.`);
  }
  return out.join(" ").replace(/\s+([.,!?;:])/g, "$1").replace(/([.!?])\.+/g, "$1").replace(/\s+/g, " ").trim();
}

function truncate(text, maxChars) {
  if (text.length <= maxChars) return { text, cut: false };
  const head = text.slice(0, maxChars);
  let cutAt = -1;
  const re = /[.!?…](?=\s|$)/g;
  let m;
  while ((m = re.exec(head))) cutAt = m.index + 1;
  if (cutAt < maxChars * 0.4) {
    const sp = head.lastIndexOf(" ");
    return { text: `${head.slice(0, sp > 0 ? sp : maxChars - 1).replace(/[\s,;:]+$/, "")}…`, cut: true };
  }
  return { text: head.slice(0, cutAt).trim(), cut: true };
}

export function toSpeech(markdown, maxChars = 1500) {
  const src = String(markdown || "").replace(/\r\n?/g, "\n");
  if (!src.trim()) return "";
  const max = Math.max(80, Number(maxChars) || 1500);
  let dropped = false;
  // blok kode ``` / ~~~ (termasuk yang belum ditutup)
  const noCode = src.replace(/(^|\n)[ \t]*(```|~~~)[^\n]*(?:\n[\s\S]*?)?(?:\n[ \t]*\2[^\n]*(?=\n|$)|$)/g, () => {
    dropped = true;
    return "\n";
  });
  const lines = noCode.split("\n");
  const firstTable = lines.findIndex(isTableLine);
  let text;
  if (firstTable >= 0) {
    dropped = true;
    text = linesToText(lines.slice(0, firstTable));
    if (!text) text = linesToText(lines.filter((l) => !isTableLine(l))); // jawaban dibuka langsung dengan tabel
  } else {
    text = linesToText(lines);
  }
  if (!text) return dropped ? ONLY_ON_SCREEN : "";
  const needsMore = dropped || text.length > max;
  const t = truncate(text, needsMore ? max - MORE_ON_SCREEN.length - 1 : max);
  return needsMore ? `${t.text} ${MORE_ON_SCREEN}` : t.text;
}

export default toSpeech;
