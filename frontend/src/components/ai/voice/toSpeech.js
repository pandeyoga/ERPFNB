/** toSpeech — ubah jawaban markdown Asisten AI menjadi teks yang enak dibacakan (fungsi murni, tanpa import).
 *
 * Dibuang: blok kode, tabel (baris "|"), gambar, URL mentah, tag HTML, garis, tanda markdown (#, *, _, `, >), emoji.
 * Tautan [label](url) → label; judul & poin daftar → kalimat. Yang dibacakan hanya bagian awal: sampai sebelum tabel
 * pertama (bila bagian itu berisi kalimat) dan maks. ±maxChars, dipotong di batas kalimat. Bila ada yang dibuang
 * atau dipotong, ditambah "Rinciannya ada di layar." (total tetap ≤ maxChars).
 *
 * Jawaban yang masih ditulis (streaming): speakableSentences(draf) → kalimat yang sudah aman dibacakan (baris lengkap +
 * kalimat lengkap di baris terakhir, berhenti di tabel/blok kode pertama); remainderAfter(toSpeech(final), dibacakan)
 * → sisa yang belum dibacakan saat jawaban final tiba.
 */

export const MORE_ON_SCREEN = "Rinciannya ada di layar.";
const ONLY_ON_SCREEN = "Jawabannya ada di layar.";

let EMOJI_RE = null;
function emojiRe() {
  if (EMOJI_RE) return EMOJI_RE;
  try {
    // Lewat RegExp agar browser lama yang belum mengenal \p{…} tidak gagal saat memuat modul.
    // Pengubah warna kulit & tanda gabung (keycap, VS16, ZWJ) di kelas terpisah: hapus per code point, sama
    // dengan satu kelas gabungan (no-misleading-character-class).
    EMOJI_RE = new RegExp("[\\p{Extended_Pictographic}\\u{1F1E6}-\\u{1F1FF}]|[\\u{1F3FB}-\\u{1F3FF}]|[\\u20E3\\uFE0F\\u200D]", "gu");
  } catch {
    EMOJI_RE = /[\u2190-\u21FF\u2300-\u27BF\u2B00-\u2BFF]|[\uFE0F\u20E3\u200D]|\uD83C[\uDC00-\uDFFF]|\uD83D[\uDC00-\uDFFF]|\uD83E[\uDC00-\uDFFF]/g;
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

/** Teks kalimat → daftar kalimat. Batas = tanda akhir + spasi, jadi angka "Rp 1.250.000" tidak terpecah. */
export function splitSentences(text) {
  return String(text || "").replace(/([.!?…]+["')\]]*)\s+/g, "$1\u0000").split("\u0000").map((x) => x.trim()).filter(Boolean);
}

const isFence = (l) => /^\s*(```|~~~)/.test(l);

/** Jawaban yang SEDANG DITULIS → { sentences, stop }. Hanya baris yang sudah lengkap (diakhiri baris baru) dan kalimat
 *  lengkap (tanda akhir + spasi) di baris terakhir, sehingga kalimat yang sudah dikembalikan tidak berubah lagi saat teks
 *  bertambah. `stop` = bertemu tabel atau blok kode: bacaan awal berhenti di situ (seperti toSpeech). */
export function speakableSentences(markdown) {
  const src = String(markdown || "").replace(/\r\n?/g, "\n");
  const nl = src.lastIndexOf("\n");
  const complete = nl >= 0 ? src.slice(0, nl).split("\n") : [];
  const last = nl >= 0 ? src.slice(nl + 1) : src;
  const lines = [];
  let stop = false;
  for (const l of complete) {
    if (isTableLine(l) || isFence(l)) { stop = true; break; }
    lines.push(l);
  }
  if (!stop) {
    if (isTableLine(last) || isFence(last)) stop = true;
    else if (!/^\s*[`~]/.test(last)) { // "``" bisa jadi awal blok kode yang masih ditulis → tunggu baris lengkap
      // penanda judul/kutipan/poin ("1. ", "- ") dibuang dulu agar "1." tidak dianggap kalimat
      const body = last.replace(/^\s*#{1,6}\s+/, "").replace(/^\s*(>\s*)+/, "")
        .replace(/^\s*(?:[-*+•]|\d{1,3}[.)])\s+(\[[ xX]\]\s+)?/, "");
      const m = body.match(/^[\s\S]*[.!?…]["')\]]*(?=\s)/);
      if (m) lines.push(m[0]);
    }
  }
  return { sentences: splitSentences(linesToText(lines)), stop };
}

/** Sisa `full` (hasil toSpeech jawaban final) sesudah kalimat terakhir yang sudah dibacakan. Kalimat itu tidak ada di
 *  jawaban final (mis. teks pendek sebelum alat yang tidak ikut jawaban akhir) → seluruh `full`. */
export function remainderAfter(full, spoken) {
  const text = String(full || "");
  const lastSpoken = spoken?.length ? spoken[spoken.length - 1] : "";
  if (!lastSpoken) return text;
  const i = text.indexOf(lastSpoken);
  return i < 0 ? text : text.slice(i + lastSpoken.length).trim();
}

export default toSpeech;
