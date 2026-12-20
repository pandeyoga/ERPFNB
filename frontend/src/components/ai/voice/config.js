/** Konfigurasi suara Asisten AI — GET /ai/agent/voice/config, diambil sekali per sesi halaman (cache modul).
 *
 * Claude hanya menerima teks: ucapan → teks (STT) & teks → suara (TTS) memakai mesin terpisah.
 *  - STT "server" (STT_API_URL terisi) → rekam di browser (MediaRecorder) lalu kirim ke /voice/transcribe;
 *    selain itu pengenal suara bawaan browser (Web Speech API).
 *  - TTS "server" (TTS_API_URL terisi) → audio dari /voice/speak; gagal → suara browser (speechSynthesis).
 * Endpoint belum ada / galat → semua mesin "browser". Server menjawab 409 *_NOT_CONFIGURED → mesin server
 * ditandai tidak tersedia sampai halaman dimuat ulang.
 */
import { useEffect, useState } from "react";
import api, { unwrap } from "@/lib/api";

export const DEFAULT_VOICE_CONFIG = Object.freeze({
  enabled: true,
  lang: "id-ID",
  stt: { engine: "browser" },
  tts: { engine: "browser" },
  max_seconds: 60,
  max_bytes: 10485760,
  speak_max_chars: 1500,
});

let cached = null;   // konfigurasi yang sudah dinormalkan
let inflight = null; // Promise pengambilan pertama
const serverDown = { stt: false, tts: false };

function normalize(raw) {
  const d = raw && typeof raw === "object" ? raw : {};
  const num = (v, def, min, max) => {
    const n = Number(v);
    return Number.isFinite(n) && n >= min ? Math.min(n, max) : def;
  };
  return {
    enabled: d.enabled !== false,
    lang: typeof d.lang === "string" && d.lang ? d.lang : DEFAULT_VOICE_CONFIG.lang,
    stt: { engine: d.stt?.engine === "server" ? "server" : "browser" },
    tts: { engine: d.tts?.engine === "server" ? "server" : "browser" },
    max_seconds: num(d.max_seconds, DEFAULT_VOICE_CONFIG.max_seconds, 5, 300),
    max_bytes: num(d.max_bytes, DEFAULT_VOICE_CONFIG.max_bytes, 1024, 52428800),
    speak_max_chars: num(d.speak_max_chars, DEFAULT_VOICE_CONFIG.speak_max_chars, 100, 1500),
  };
}

export function loadVoiceConfig() {
  if (cached) return Promise.resolve(cached);
  if (!inflight) {
    inflight = api.get("/ai/agent/voice/config", { scope: false })
      .then((r) => normalize(unwrap(r)))
      .catch(() => normalize(DEFAULT_VOICE_CONFIG))
      .then((c) => { cached = c; return c; });
  }
  return inflight;
}

/** Konfigurasi suara (null selama dimuat). */
export function useVoiceConfig() {
  const [cfg, setCfg] = useState(cached);
  useEffect(() => {
    let alive = true;
    if (!cached) loadVoiceConfig().then((c) => { if (alive) setCfg(c); });
    return () => { alive = false; };
  }, []);
  return cfg;
}

const w = () => (typeof window === "undefined" ? {} : window);
export const browserRecognition = () => w().SpeechRecognition || w().webkitSpeechRecognition || null;
const canRecord = () => !!(typeof navigator !== "undefined" && navigator.mediaDevices?.getUserMedia && w().MediaRecorder);
const canSynthesize = () => !!(w().speechSynthesis && w().SpeechSynthesisUtterance);

/** Mesin STT efektif: "server" | "browser" | null (tidak didukung → sembunyikan mic & mode suara). */
export function sttEngine(cfg) {
  if (!cfg || cfg.enabled === false) return null;
  if (cfg.stt?.engine === "server" && !serverDown.stt && canRecord()) return "server";
  if (browserRecognition()) return "browser";
  return null;
}

/** Mesin TTS efektif: "server" | "browser" | null (tidak bisa membacakan). */
export function ttsEngine(cfg) {
  if (!cfg || cfg.enabled === false) return null;
  if (cfg.tts?.engine === "server" && !serverDown.tts && typeof Audio !== "undefined") return "server";
  return canSynthesize() ? "browser" : null;
}

export const canBrowserSpeak = canSynthesize;

/** Server menjawab VOICE_STT_NOT_CONFIGURED / VOICE_TTS_NOT_CONFIGURED → pakai mesin browser selama sesi halaman. */
export function markServerUnavailable(kind) {
  if (kind === "stt" || kind === "tts") serverDown[kind] = true;
}

/** Kode galat standar app (`errors[0].code`) dari galat axios. */
export function errorCode(e) {
  const d = e?.response?.data;
  return d?.errors?.[0]?.code || d?.code || d?.detail?.code || null;
}
