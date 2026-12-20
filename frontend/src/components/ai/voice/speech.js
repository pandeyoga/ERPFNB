/** Membacakan jawaban Asisten AI (TTS).
 *
 * speak(text, {engine, lang}) → Promise yang selesai saat bacaan selesai ATAU dihentikan (stopSpeaking).
 *  - "server": POST /ai/agent/voice/speak → audio (blob) diputar lewat satu elemen <audio> bersama; galat/409 →
 *    jatuh ke suara browser (409 VOICE_TTS_NOT_CONFIGURED → server tidak dicoba lagi sampai halaman dimuat ulang).
 *  - "browser": speechSynthesis, suara id-ID (utamakan Google / Damayanti / Gadis / Andika), dipecah per kalimat
 *    (Chrome memotong ujaran panjang ±15 dtk). Tanpa suara id-ID → suara default dengan lang "id-ID".
 * Safari iOS hanya mengizinkan audio/speechSynthesis yang dipicu gestur: panggil unlockSpeech() di handler klik
 * tombol Mode suara agar bacaan pertama (yang terjadi setelah AI menjawab) tidak diblok.
 */
import api from "@/lib/api";
import { errorCode, markServerUnavailable } from "./config";

export { toSpeech } from "./toSpeech";

const synth = () => (typeof window !== "undefined" ? window.speechSynthesis : null);

let current = null;   // { stop() } bacaan yang sedang berjalan
let audioEl = null;   // satu <audio> bersama (sudah "dibuka" oleh gestur di iOS)
const keep = new Set(); // referensi ujaran agar tidak di-GC sebelum onend (bug Chrome)

/** WAV hening 0,05 dtk — diputar saat gestur untuk membuka izin audio di iOS. */
function silentWavUrl() {
  const n = 400;
  const buf = new ArrayBuffer(44 + n);
  const v = new DataView(buf);
  const str = (o, s) => { for (let i = 0; i < s.length; i += 1) v.setUint8(o + i, s.charCodeAt(i)); };
  str(0, "RIFF"); v.setUint32(4, 36 + n, true); str(8, "WAVE"); str(12, "fmt ");
  v.setUint32(16, 16, true); v.setUint16(20, 1, true); v.setUint16(22, 1, true);
  v.setUint32(24, 8000, true); v.setUint32(28, 8000, true); v.setUint16(32, 1, true); v.setUint16(34, 8, true);
  str(36, "data"); v.setUint32(40, n, true);
  for (let i = 0; i < n; i += 1) v.setUint8(44 + i, 128);
  return URL.createObjectURL(new Blob([buf], { type: "audio/wav" }));
}

/** Panggil di dalam handler klik (gestur) sebelum mode suara dimulai. */
export function unlockSpeech() {
  try {
    const s = synth();
    if (s && window.SpeechSynthesisUtterance) {
      const u = new window.SpeechSynthesisUtterance(" ");
      u.volume = 0;
      s.speak(u);
    }
  } catch { /* abaikan */ }
  try {
    if (typeof Audio === "undefined") return;
    if (!audioEl) audioEl = new Audio();
    const url = silentWavUrl();
    audioEl.src = url;
    const p = audioEl.play();
    const done = () => setTimeout(() => URL.revokeObjectURL(url), 1000);
    if (p?.then) p.then(done, done); else done();
  } catch { /* abaikan */ }
}

/** Hentikan bacaan apa pun (server & browser). */
export function stopSpeaking() {
  const c = current;
  current = null;
  try { c?.stop(); } catch { /* abaikan */ }
  try { synth()?.cancel(); } catch { /* abaikan */ }
}

export const isSpeaking = () => !!current;

// ── Browser (speechSynthesis) ────────────────────────────────────────────────────────────────────────────
function voicesReady(timeout = 600) {
  const s = synth();
  if (!s) return Promise.resolve([]);
  const now = s.getVoices();
  if (now.length) return Promise.resolve(now);
  return new Promise((resolve) => {
    let t = null;
    const fin = () => { clearTimeout(t); s.removeEventListener?.("voiceschanged", fin); resolve(s.getVoices()); };
    s.addEventListener?.("voiceschanged", fin);
    t = setTimeout(fin, timeout);
  });
}

function pickVoice(voices, lang) {
  const base = String(lang || "id-ID").slice(0, 2).toLowerCase();
  const own = voices.filter((v) => String(v.lang || "").replace("_", "-").toLowerCase().startsWith(base));
  if (!own.length) return null;
  return own.find((v) => /google|damayanti|gadis|andika/i.test(v.name)) || own.find((v) => v.localService) || own[0];
}

/** Pecah teks menjadi potongan ±180 karakter di batas kalimat (lalu koma/spasi untuk kalimat yang sangat panjang). */
export function chunkText(text, size = 180) {
  // batas kalimat = tanda akhir + spasi (angka "Rp 1.234.567" tidak terpecah); tanpa lookbehind (Safari lama)
  const sentences = String(text || "").replace(/([.!?…]+["')\]]*)\s+/g, "$1\u0000").split("\u0000").map((x) => `${x} `);
  const out = [];
  let buf = "";
  const push = (s) => { const t = s.trim(); if (t) out.push(t); };
  for (const raw of sentences) {
    let s = raw;
    while (s.length > size) {
      let cut = s.lastIndexOf(", ", size);
      if (cut < size * 0.4) cut = s.lastIndexOf(" ", size);
      if (cut <= 0) cut = size;
      push(buf); buf = "";
      push(s.slice(0, cut + 1));
      s = s.slice(cut + 1);
    }
    if ((buf + s).length > size) { push(buf); buf = s; } else buf += s;
  }
  push(buf);
  return out;
}

function speakBrowser(text, lang) {
  const s = synth();
  if (!s || !window.SpeechSynthesisUtterance) return Promise.resolve();
  return new Promise((resolve) => {
    let stopped = false;
    let parts = [];
    let voice = null;
    let i = 0;
    let watchdog = null;
    const finish = () => {
      clearTimeout(watchdog);
      if (current === handle) current = null;
      resolve();
    };
    // handle dipasang SEBELUM menunggu daftar suara → Lewati/Jeda saat memuat tetap menghentikan bacaan
    const handle = { stop: () => { stopped = true; try { s.cancel(); } catch { /* abaikan */ } finish(); } };
    current = handle;
    const next = () => {
      clearTimeout(watchdog);
      if (stopped) return;
      if (i >= parts.length) { finish(); return; }
      const part = parts[i];
      i += 1;
      const u = new window.SpeechSynthesisUtterance(part);
      u.lang = voice?.lang || lang || "id-ID";
      if (voice) u.voice = voice;
      u.rate = 1;
      keep.add(u);
      let ended = false;
      const done = () => { if (ended) return; ended = true; keep.delete(u); next(); };
      u.onend = done;
      u.onerror = (e) => {
        if (e?.error === "interrupted" || e?.error === "canceled") { keep.delete(u); if (!stopped) finish(); return; }
        done();
      };
      // Pengaman: sebagian browser tidak memanggil onend (mis. ujaran di-GC / tab di latar)
      const guard = () => {
        if (ended || stopped) return;
        if (s.speaking || s.pending) { watchdog = setTimeout(guard, 2000); return; }
        done();
      };
      watchdog = setTimeout(guard, 4000 + part.length * 120);
      try { s.resume?.(); s.speak(u); } catch { done(); }
    };
    voicesReady().then((voices) => {
      if (stopped) return;
      voice = pickVoice(voices, lang);
      parts = chunkText(text);
      // cancel() tepat sebelum speak() kadang membuat ujaran berikutnya hilang (Safari/Chrome) → hanya bila perlu
      try { if (s.speaking || s.pending) s.cancel(); } catch { /* abaikan */ }
      next();
    });
  });
}

// ── Server (/ai/agent/voice/speak) ───────────────────────────────────────────────────────────────────────
async function speakServer(text, lang) {
  const ctrl = typeof AbortController !== "undefined" ? new AbortController() : null;
  let stopped = false;
  const pre = { stop: () => { stopped = true; ctrl?.abort(); } };
  current = pre;
  let blob;
  try {
    const res = await api.post("/ai/agent/voice/speak", { text: text.slice(0, 1500) },
      { responseType: "blob", scope: false, timeout: 60000, signal: ctrl?.signal });
    blob = res.data;
  } catch (e) {
    if (stopped) return;
    if (current === pre) current = null;
    if (e?.response?.status === 409 || errorCode(e) === "VOICE_TTS_NOT_CONFIGURED") markServerUnavailable("tts");
    await speakBrowser(text, lang);
    return;
  }
  if (stopped) return;
  if (!blob || !blob.size) { if (current === pre) current = null; await speakBrowser(text, lang); return; }
  const url = URL.createObjectURL(blob);
  if (!audioEl) audioEl = new Audio();
  const el = audioEl;
  await new Promise((resolve) => {
    let settled = false;
    const fin = (fallback) => {
      if (settled) return;
      settled = true;
      el.onended = null; el.onerror = null;
      try { URL.revokeObjectURL(url); } catch { /* abaikan */ }
      if (current === handle) current = null;
      if (fallback && !stopped) speakBrowser(text, lang).then(resolve); else resolve();
    };
    const handle = { stop: () => { stopped = true; try { el.pause(); } catch { /* abaikan */ } fin(false); } };
    current = handle;
    el.onended = () => fin(false);
    el.onerror = () => fin(true);
    el.src = url;
    const p = el.play();
    if (p?.catch) p.catch(() => fin(true)); // diblok autoplay → suara browser
  });
}

/** Bacakan teks. Promise selesai saat bacaan selesai/dihentikan; tidak pernah reject. */
export async function speak(text, { engine = "browser", lang = "id-ID" } = {}) {
  const t = String(text || "").trim();
  stopSpeaking();
  if (!t) return;
  try {
    if (engine === "server") await speakServer(t, lang);
    else await speakBrowser(t, lang);
  } catch { /* bacaan opsional — jangan memutus percakapan */ }
}
