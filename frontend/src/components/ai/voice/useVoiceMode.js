/** useVoiceMode — percakapan suara tanpa tangan untuk Asisten AI.
 *
 * Alur: dengar (auto, berhenti saat hening) → teks final → kirim (context.voice = true) → selama AI menulis, kalimat
 * yang sudah lengkap di `chat.draft` (streaming) langsung dibacakan berurutan (speakableSentences; berhenti di tabel /
 * blok kode / batas panjang) → saat run selesai, sisa jawaban final (toSpeech, remainderAfter) + "Ada N usulan aksi …"
 * di akhir → selesai bicara → dengar lagi.
 *  - Tidak pernah mendengar saat membacakan (hindari gema). Lewati = hentikan bacaan lalu dengar.
 *  - Chat sibuk dari sumber lain (ketik manual, Setujui usulan → run lanjutan) → berhenti mendengar, tunggu jawaban.
 *  - Galat jawaban / kirim → tampilkan & jeda. Izin mikrofon ditolak → toast & keluar.
 *  - Halaman tersembunyi (pindah tab, layar terkunci) → mikrofon dimatikan & dijeda; tidak mendengar lagi sampai Lanjut.
 *  - Keluar / unmount / pindah sesi → hentikan mikrofon & bacaan.
 * Persetujuan usulan aksi TIDAK pernah lewat suara — hanya disebutkan; pengguna tetap klik di kartu usulan.
 */
import { useCallback, useEffect, useRef, useState } from "react";
import { toast } from "sonner";
import { ttsEngine } from "./config";
import { speak, stopSpeaking, unlockSpeech } from "./speech";
import { MORE_ON_SCREEN, remainderAfter, speakableSentences, toSpeech } from "./toSpeech";
import { useSpeechInput, voiceErrorMessage } from "./useSpeechInput";

const TTS_KEY = "aurora.ai.voice.tts";
const MAX_NO_SPEECH = 2; // giliran hening berturut-turut sebelum dijeda
const HIDDEN_MSG = "Dijeda karena halaman tidak terlihat — klik Lanjut untuk bicara lagi.";
const TAIL_RESERVE = 90; // ruang untuk kalimat usulan aksi saat membacakan bertahap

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
  // bacaan satu jawaban: kalimat yang sudah diantrekan dari draf (aligned = sejajar draf kini; spoken = semua yang
  // diantrekan), antrean, status pompa, stop (tabel/batas), skipped (Lewati), final (jawaban final sudah diantrekan)
  const answer = useRef(null);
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
    onHidden: () => handlers.current.onHidden?.(),
  });
  const spRef = useRef(sp);
  spRef.current = sp;

  const newAnswer = () => {
    answer.current = { tok: token.current, aligned: [], spoken: [], queue: [], running: false, stop: false,
      skipped: false, final: false, chars: 0 };
    return answer.current;
  };
  const waitForAnswer = () => { baseline.current = displayLen(); newAnswer(); setPhase("thinking"); };
  const ttsReady = () => {
    const { cfg: conf, tts: on } = live.current;
    const engine = ttsEngine(conf);
    return on && engine ? engine : null;
  };

  const listen = () => {
    if (phaseRef.current === "off") return;
    if (live.current.chat?.busy) { waitForAnswer(); return; }
    if (document.hidden) { pause(HIDDEN_MSG); return; }   // jawaban selesai dibacakan saat halaman tersembunyi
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
    answer.current = null;
    phaseRef.current = "off";
    spRef.current.dispose();
    stopSpeaking();
    setPhaseState("off");
    setError("");
    setHeard("");
  }, []);

  // Bacakan antrean berurutan (kalimat yang datang selama membaca digabung ke giliran berikutnya). Antrean habis:
  // jawaban final sudah diantrekan → dengar lagi; belum → tunggu kalimat berikutnya.
  const pump = async (a) => {
    if (a.running) return;
    a.running = true;
    try {
      while (a.queue.length && a.tok === token.current && !a.skipped) {
        const engine = ttsReady();
        if (!engine) { a.queue = []; break; }
        const text = a.queue.splice(0).join(" ");
        setPhase("speaking");
        await speak(text, { engine, lang: live.current.cfg?.lang || "id-ID" });
      }
    } finally {
      a.running = false;
    }
    if (a.tok !== token.current || answer.current !== a) return;
    if (phaseRef.current !== "speaking" && phaseRef.current !== "thinking") return;
    if (a.final) listen(); else setPhase("thinking");
  };

  // Streaming: kalimat lengkap baru di draf → antrean (sebelum tabel/blok kode, dalam batas panjang)
  const draft = chat?.draft || "";
  useEffect(() => {
    const a = answer.current;
    if (!a || a.final || a.stop || a.skipped || a.tok !== token.current || !draft) return;
    if (phaseRef.current !== "thinking" && phaseRef.current !== "speaking") return;
    if (!ttsReady()) return;
    const { sentences, stop } = speakableSentences(draft);
    // draf bisa menyusut (teks pendek sebelum langkah alat dibuang) → sejajarkan ulang dengan awal yang sama
    let k = 0;
    while (k < a.aligned.length && k < sentences.length && a.aligned[k] === sentences[k]) k += 1;
    a.aligned = a.aligned.slice(0, k);
    const budget = (live.current.cfg?.speak_max_chars || 1500) - TAIL_RESERVE - MORE_ON_SCREEN.length;
    for (const sentence of sentences.slice(k)) {
      if (a.chars + sentence.length + 1 > budget) { a.stop = true; break; }
      a.aligned.push(sentence); a.spoken.push(sentence); a.queue.push(sentence);
      a.chars += sentence.length + 1;
    }
    if (stop) a.stop = true;
    if (a.queue.length) pump(a);
  // eslint-disable-next-line react-hooks/exhaustive-deps -- bereaksi pada draf streaming saja; pump membaca ref
  }, [draft]);

  // Jawaban final: sisa yang belum dibacakan + kalimat usulan aksi di akhir
  const speakAnswer = (d) => {
    const { chat: c, cfg: conf } = live.current;
    let a = answer.current;
    if (!a || a.tok !== token.current) a = newAnswer();
    a.final = true;
    if (!ttsReady() || a.skipped) { if (!a.running) listen(); return; }
    const pendingN = (d.ui || []).filter((u) => u.type === "action")
      .map((u) => c?.session?.actions?.[u.action_id]).filter((x) => x?.status === "pending").length;
    const tail = pendingActionsSentence(pendingN);
    const max = conf?.speak_max_chars || 1500;
    const body = toSpeech(d.text || "", tail ? max - tail.length - 1 : max);
    a.queue.push(...[remainderAfter(body, a.spoken), tail].filter(Boolean));
    if (!a.queue.length && !a.running) { listen(); return; }
    pump(a);
  };

  const finishWithoutAnswer = () => {
    const a = answer.current;
    if (a && a.tok === token.current) a.final = true;
    if (!a?.running) listen();
  };

  const onAnswer = () => {
    const c = live.current.chat;
    if (c?.error) { pause(c.error); return; }
    const fresh = (c?.session?.display || []).slice(baseline.current).filter((d) => d.role === "assistant");
    const last = fresh[fresh.length - 1];
    if (!last) { finishWithoutAnswer(); return; }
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

  handlers.current.onHidden = () => { if (phaseRef.current === "listening") pause(HIDDEN_MSG); };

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
    } else if (phaseRef.current === "thinking"
      || (phaseRef.current === "speaking" && answer.current && !answer.current.final && answer.current.tok === token.current)) {
      onAnswer(); // juga saat masih membacakan kalimat awal (streaming) — sisanya menyusul di antrean
    }
  // eslint-disable-next-line react-hooks/exhaustive-deps -- bereaksi pada transisi busy saja; handler membaca ref
  }, [busy]);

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

  // Lewati = hentikan bacaan jawaban ini (termasuk kalimat yang belum dibacakan), lalu dengar lagi saat jawaban selesai
  const skip = () => {
    if (phaseRef.current !== "speaking") return;
    if (answer.current) { answer.current.skipped = true; answer.current.queue = []; }
    stopSpeaking();
  };
  const sendNow = () => { if (phaseRef.current === "listening") spRef.current.stop(); };

  const setTts = (v) => {
    setTtsState(v);
    live.current.tts = v;
    try { localStorage.setItem(TTS_KEY, v ? "1" : "0"); } catch { /* abaikan */ }
    if (!v && phaseRef.current === "speaking") stopSpeaking(); // pompa bacaan berhenti → dengar lagi / tunggu jawaban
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
