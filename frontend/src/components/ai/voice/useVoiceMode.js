/** useVoiceMode — percakapan suara tanpa tangan untuk Asisten AI.
 *
 * Alur: dengar (auto, berhenti saat hening) → teks final → kirim (context.voice = true) → tunggu run selesai →
 * bacakan jawaban baru (toSpeech + "Ada N usulan aksi …") → selesai bicara → dengar lagi.
 *  - Tidak pernah mendengar saat membacakan (hindari gema). Lewati = hentikan bacaan lalu dengar.
 *  - Chat sibuk dari sumber lain (ketik manual, Setujui usulan → run lanjutan) → berhenti mendengar, tunggu jawaban.
 *  - Galat jawaban / kirim → tampilkan & jeda. Izin mikrofon ditolak → toast & keluar.
 *  - Keluar / unmount / pindah sesi → hentikan mikrofon & bacaan.
 * Persetujuan usulan aksi TIDAK pernah lewat suara — hanya disebutkan; pengguna tetap klik di kartu usulan.
 */
import { useCallback, useEffect, useRef, useState } from "react";
import { toast } from "sonner";
import { ttsEngine } from "./config";
import { speak, stopSpeaking, toSpeech, unlockSpeech } from "./speech";
import { useSpeechInput, voiceErrorMessage } from "./useSpeechInput";

const TTS_KEY = "aurora.ai.voice.tts";
const MAX_NO_SPEECH = 2; // giliran hening berturut-turut sebelum dijeda

function readTts() {
  try { return localStorage.getItem(TTS_KEY) !== "0"; } catch { return true; }
}

export const pendingActionsSentence = (n) => (n > 0 ? `Ada ${n} usulan aksi yang menunggu persetujuan Anda di layar.` : "");

export function useVoiceMode({ chat, cfg, onSubmit }) {
  const [phase, setPhaseState] = useState("off"); // off | listening | thinking | speaking | paused
  const [heard, setHeard] = useState("");
  const [error, setError] = useState("");
  const [tts, setTtsState] = useState(readTts);

  const phaseRef = useRef("off");
  const token = useRef(0);      // naik setiap transisi yang membatalkan kelanjutan async lama
  const baseline = useRef(0);   // panjang display saat menunggu jawaban
  const noSpeech = useRef(0);
  const live = useRef({});
  live.current = { chat, cfg, onSubmit, tts };

  const setPhase = (p) => { phaseRef.current = p; setPhaseState(p); };
  const displayLen = () => (live.current.chat?.session?.display || []).length;
  const ttsAvailable = !!ttsEngine(cfg);

  const handlers = useRef({});
  const sp = useSpeechInput({
    cfg,
    onFinal: (t) => handlers.current.onFinal?.(t),
    onError: (code, msg) => handlers.current.onError?.(code, msg),
  });
  const spRef = useRef(sp);
  spRef.current = sp;

  const waitForAnswer = () => { baseline.current = displayLen(); setPhase("thinking"); };

  const listen = () => {
    if (phaseRef.current === "off") return;
    if (live.current.chat?.busy) { waitForAnswer(); return; }
    setPhase("listening");
    spRef.current.start({ auto: true });
  };

  const pause = (msg = "") => {
    token.current += 1;
    spRef.current.cancel();
    stopSpeaking();
    setError(msg);
    setPhase("paused");
  };

  const exit = useCallback(() => {
    token.current += 1;
    phaseRef.current = "off";
    spRef.current.dispose();
    stopSpeaking();
    setPhaseState("off");
    setError("");
    setHeard("");
  }, []);

  const speakAnswer = async (d) => {
    const { chat: c, cfg: conf, tts: on } = live.current;
    const engine = ttsEngine(conf);
    if (!on || !engine) { listen(); return; }
    const pendingN = (d.ui || []).filter((u) => u.type === "action")
      .map((u) => c?.session?.actions?.[u.action_id]).filter((a) => a?.status === "pending").length;
    const tail = pendingActionsSentence(pendingN);
    const max = conf?.speak_max_chars || 1500;
    const body = toSpeech(d.text || "", tail ? max - tail.length - 1 : max);
    const text = [body, tail].filter(Boolean).join(" ");
    if (!text) { listen(); return; }
    token.current += 1;
    const tok = token.current;
    setPhase("speaking");
    await speak(text, { engine, lang: conf?.lang || "id-ID" });
    if (tok !== token.current || phaseRef.current !== "speaking") return;
    listen();
  };

  const onAnswer = () => {
    const c = live.current.chat;
    if (c?.error) { pause(c.error); return; }
    const fresh = (c?.session?.display || []).slice(baseline.current).filter((d) => d.role === "assistant");
    const last = fresh[fresh.length - 1];
    if (!last) { listen(); return; }
    if (last.error) { pause(last.error); return; }
    speakAnswer(last);
  };

  handlers.current.onFinal = async (text) => {
    if (phaseRef.current !== "listening") return;
    noSpeech.current = 0;
    setHeard(text);
    setError("");
    waitForAnswer();
    const tok = token.current;
    const sid = await live.current.onSubmit(text);
    // kirim gagal tanpa sempat membuat chat sibuk → jeda di sini (bila belum ditangani efek busy)
    if (sid == null && tok === token.current && phaseRef.current === "thinking") {
      pause(live.current.chat?.error || "Pesan gagal dikirim.");
    }
  };

  handlers.current.onError = (code, msg) => {
    if (phaseRef.current !== "listening") return;
    const text = voiceErrorMessage(code, msg);
    if (code === "permission" || code === "unsupported") {
      toast.error(text);
      exit();
    } else if (code === "no-speech") {
      noSpeech.current += 1;
      if (noSpeech.current <= MAX_NO_SPEECH) listen();
      else { noSpeech.current = 0; pause("Tidak terdengar suara — klik Lanjut untuk bicara lagi."); }
    } else if (code === "stt-switched") {
      toast.info(text);
      listen();
    } else {
      pause(text);
    }
  };

  // Chat sibuk / selesai — sumber apa pun (pesan suara, ketik manual, run lanjutan setelah Setujui)
  const busy = !!chat?.busy;
  useEffect(() => {
    if (phaseRef.current === "off") return;
    if (busy) {
      if (phaseRef.current === "listening") { spRef.current.cancel(); waitForAnswer(); }
    } else if (phaseRef.current === "thinking") {
      onAnswer();
    }
  }, [busy]); // eslint-disable-line react-hooks/exhaustive-deps

  // Pindah / tutup percakapan → keluar mode suara (null → id baru = sesi dibuat oleh pesan pertama, tetap jalan)
  const sid = chat?.sessionId || null;
  const prevSid = useRef(sid);
  useEffect(() => {
    const prev = prevSid.current;
    prevSid.current = sid;
    if (phaseRef.current !== "off" && prev !== sid && (prev || !sid)) exit();
  }, [sid, exit]);

  useEffect(() => () => {
    token.current += 1;
    phaseRef.current = "off";
    stopSpeaking();
  }, []);

  /** Mulai — dipanggil dari klik (gestur) agar audio & mikrofon diizinkan di Safari iOS. */
  const start = () => {
    unlockSpeech();
    spRef.current.prime();
    noSpeech.current = 0;
    setError("");
    setHeard("");
    token.current += 1;
    phaseRef.current = "starting";
    if (live.current.chat?.busy) waitForAnswer(); else listen();
  };

  const resume = () => {
    if (phaseRef.current !== "paused") return;
    unlockSpeech();
    spRef.current.prime();
    noSpeech.current = 0;
    setError("");
    token.current += 1;
    if (live.current.chat?.busy) waitForAnswer(); else listen();
  };

  const skip = () => { if (phaseRef.current === "speaking") stopSpeaking(); };
  const sendNow = () => { if (phaseRef.current === "listening") spRef.current.stop(); };

  const setTts = (v) => {
    setTtsState(v);
    live.current.tts = v;
    try { localStorage.setItem(TTS_KEY, v ? "1" : "0"); } catch { /* abaikan */ }
    if (!v && phaseRef.current === "speaking") stopSpeaking(); // kelanjutan bacaan → dengar lagi
  };

  const active = phase !== "off";
  const shown = phase === "listening" && sp.processing ? "processing" : phase;
  return {
    active, phase: shown, heard, interim: sp.interim, error, engine: sp.engine,
    tts: tts && ttsAvailable, ttsAvailable, setTts,
    start, exit, pause: () => pause(""), resume, skip, sendNow,
  };
}

export default useVoiceMode;
