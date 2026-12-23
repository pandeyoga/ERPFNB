/** useSpeechInput — satu antarmuka ucapan → teks untuk dua mesin (lihat ./config.js).
 *
 *   const sp = useSpeechInput({ cfg, onFinal: (text) => …, onError: (code, message) => … });
 *   sp.start({ auto })  // auto: berhenti sendiri saat hening (mode suara)
 *   sp.stop()           // selesai bicara → kenali ucapan (onFinal / onError)
 *   sp.cancel()         // batalkan tanpa callback
 *   sp.state            // "idle" | "listening" | "processing"
 *   sp.interim          // teks sementara (mesin browser)
 *
 * Mesin "browser": Web Speech API (lang id-ID, interimResults, continuous: false) — audio diproses layanan
 * pengenal suara browser. Mesin "server": MediaRecorder → POST /ai/agent/voice/transcribe (audio tidak disimpan).
 * Deteksi suara (AudioContext + AnalyserNode, RMS): bila auto, berhenti ±1,5 dtk hening setelah ucapan; tanpa ucapan
 * ±8 dtk → batal tanpa upload. Batas keras max_seconds. Server 409 VOICE_STT_NOT_CONFIGURED → mesin browser.
 * Halaman tersembunyi (pindah tab, layar terkunci) → mikrofon tidak dibiarkan menyala: `onHidden()` bila diberikan
 * (mode suara menjeda), selain itu rekaman diselesaikan seperti stop().
 * Track mikrofon, AudioContext & recognition SELALU dilepas saat selesai, batal, atau unmount.
 *
 * Kode galat onError: permission · no-mic · no-speech · network · too-large · invalid · stt-failed ·
 * stt-switched (beralih ke mesin browser, coba lagi) · unsupported · failed.
 */
import { useCallback, useEffect, useRef, useState } from "react";
import api, { unwrap, unwrapError } from "@/lib/api";
import { browserRecognition, errorCode, markServerUnavailable, sttEngine } from "./config";

const MIME_TYPES = ["audio/webm;codecs=opus", "audio/webm", "audio/mp4", "audio/ogg;codecs=opus"];
const TICK_MS = 100;
const SILENCE_MS = 1500;
const NO_SPEECH_MS = 8000;
const MIN_VOICED_MS = 200;

const MESSAGES = {
  permission: "Akses mikrofon ditolak — izinkan mikrofon untuk situs ini di pengaturan browser.",
  "no-mic": "Mikrofon tidak ditemukan atau sedang dipakai aplikasi lain.",
  "no-speech": "Tidak terdengar suara — coba lagi.",
  network: "Pengenal suara browser butuh koneksi internet.",
  "too-large": "Rekaman terlalu panjang — bicara lebih singkat.",
  invalid: "Format audio tidak diterima server.",
  "stt-failed": "Server pengenal suara gagal — coba lagi.",
  "stt-switched": "Pengenal suara server belum dikonfigurasi — memakai pengenal suara browser. Coba lagi.",
  unsupported: "Pengenalan suara tidak didukung di browser ini.",
  failed: "Pengenalan suara gagal — coba lagi.",
};
export const voiceErrorMessage = (code, message) => message || MESSAGES[code] || MESSAGES.failed;

function browserErrorCode(err) {
  if (err === "aborted") return null;
  if (err === "not-allowed" || err === "service-not-allowed") return "permission";
  if (err === "audio-capture") return "no-mic";
  if (err === "no-speech") return "no-speech";
  if (err === "network") return "network";
  if (err === "language-not-supported") return "unsupported";
  return "failed";
}

function mediaErrorCode(e) {
  const n = e?.name;
  if (n === "NotAllowedError" || n === "SecurityError" || n === "PermissionDeniedError") return "permission";
  if (n === "NotFoundError" || n === "OverconstrainedError" || n === "NotReadableError" || n === "DevicesNotFoundError") return "no-mic";
  return "failed";
}

const extFor = (type) => (/mp4|m4a|aac/.test(type) ? "m4a" : /ogg/.test(type) ? "ogg" : /wav/.test(type) ? "wav"
  : /mpeg|mp3/.test(type) ? "mp3" : "webm");

export function useSpeechInput({ cfg, onFinal, onError, onHidden } = {}) {
  const [state, setStateRaw] = useState("idle");
  const [interim, setInterimRaw] = useState("");
  const cb = useRef({});
  cb.current = { onFinal, onError, onHidden, cfg };
  const sess = useRef(null); // { id, stop(), cancel() }
  const shared = useRef(null); // AudioContext yang dibuka di gestur klik (Safari iOS) — lihat prime()
  const seq = useRef(0);
  const mounted = useRef(true);

  const setState = (s) => { if (mounted.current) setStateRaw(s); };
  const setInterim = (t) => { if (mounted.current) setInterimRaw(t); };
  const isCurrent = (id) => sess.current?.id === id;
  const closeShared = () => {
    const c = shared.current;
    shared.current = null;
    try { if (c && c.state !== "closed") c.close(); } catch { /* abaikan */ }
  };
  const emitFinal = (text) => { if (mounted.current) cb.current.onFinal?.(text); };
  const emitError = (code, msg) => { if (mounted.current && code) cb.current.onError?.(code, msg); };

  useEffect(() => {
    mounted.current = true;
    const onVisibility = () => {
      if (!document.hidden || !sess.current) return;
      if (cb.current.onHidden) cb.current.onHidden(); else sess.current.stop();
    };
    document.addEventListener("visibilitychange", onVisibility);
    return () => {
      document.removeEventListener("visibilitychange", onVisibility);
      mounted.current = false;
      const s = sess.current;
      sess.current = null;
      try { s?.cancel(); } catch { /* abaikan */ }
      closeShared();
    };
  }, []);

  // ── Mesin browser (Web Speech API) ────────────────────────────────────────────────────────────────────
  const startBrowser = (id, c) => {
    const SR = browserRecognition();
    if (!SR) { sess.current = null; setState("idle"); emitError("unsupported"); return; }
    let rec;
    try { rec = new SR(); } catch { sess.current = null; setState("idle"); emitError("unsupported"); return; }
    rec.lang = c.lang || "id-ID";
    rec.interimResults = true;
    rec.continuous = false;
    rec.maxAlternatives = 1;
    let finalText = "";
    let lastText = "";
    let err = null;
    let canceled = false;
    const hard = setTimeout(() => { try { rec.stop(); } catch { /* abaikan */ } }, (c.max_seconds || 60) * 1000);
    const release = () => {
      clearTimeout(hard);
      rec.onresult = null; rec.onerror = null; rec.onend = null;
    };
    rec.onresult = (ev) => {
      let fin = "";
      let tmp = "";
      for (let i = 0; i < ev.results.length; i += 1) {
        const r = ev.results[i];
        const t = r?.[0]?.transcript || "";
        if (r.isFinal) fin += t; else tmp += t;
      }
      finalText = fin;
      lastText = `${fin} ${tmp}`.trim();
      if (isCurrent(id)) setInterim(lastText);
    };
    rec.onerror = (e) => { err = browserErrorCode(e?.error); };
    rec.onend = () => {
      release();
      if (canceled || !isCurrent(id)) return;
      sess.current = null;
      setInterim("");
      setState("idle");
      // Safari kadang mengakhiri sesi tanpa menandai hasil isFinal → pakai teks terakhir
      const text = (finalText || (err ? "" : lastText)).trim();
      if (text) emitFinal(text); else emitError(err || "no-speech");
    };
    const cancel = () => {
      canceled = true;
      release();
      try { rec.abort(); } catch { /* abaikan */ }
    };
    sess.current = { id, stop: () => { try { rec.stop(); } catch { cancel(); } }, cancel };
    try {
      rec.start();
    } catch {
      cancel();
      if (isCurrent(id)) sess.current = null;
      setState("idle");
      emitError("failed");
    }
  };

  // ── Mesin server (MediaRecorder → /voice/transcribe) ──────────────────────────────────────────────────
  const startServer = async (id, c, auto) => {
    const local = { stream: null, ctx: null, src: null, rec: null, tick: null, hard: null, ctrl: null, done: false };
    const releaseMedia = () => {
      clearInterval(local.tick); clearTimeout(local.hard);
      local.tick = null; local.hard = null;
      try { local.stream?.getTracks().forEach((t) => t.stop()); } catch { /* abaikan */ }
      local.stream = null;
      try { local.src?.disconnect(); } catch { /* abaikan */ }
      local.src = null;
      // AudioContext bersama (prime) dipakai ulang antar-giliran; yang dibuat sendiri langsung ditutup
      try { if (local.ctx && local.ctx !== shared.current && local.ctx.state !== "closed") local.ctx.close(); } catch { /* abaikan */ }
      local.ctx = null;
    };
    const cancel = () => {
      local.done = true;
      if (local.rec) { local.rec.ondataavailable = null; local.rec.onstop = null; }
      try { if (local.rec && local.rec.state !== "inactive") local.rec.stop(); } catch { /* abaikan */ }
      releaseMedia();
      try { local.ctrl?.abort(); } catch { /* abaikan */ }
    };
    const fail = (code, msg) => {
      cancel();
      if (!isCurrent(id)) return;
      sess.current = null;
      setState("idle");
      emitError(code, msg);
    };
    let finish = () => fail(null); // berhenti sebelum mikrofon siap → batal tanpa upload
    sess.current = { id, stop: () => finish(), cancel };

    let stream;
    try {
      stream = await navigator.mediaDevices.getUserMedia({ audio: { echoCancellation: true, noiseSuppression: true, autoGainControl: true } });
    } catch (e) {
      if (isCurrent(id)) fail(mediaErrorCode(e));
      return;
    }
    if (!isCurrent(id) || local.done) { stream.getTracks().forEach((t) => t.stop()); return; }
    local.stream = stream;

    const MR = window.MediaRecorder;
    const mime = MIME_TYPES.find((m) => { try { return MR.isTypeSupported?.(m); } catch { return false; } });
    let rec;
    try { rec = mime ? new MR(stream, { mimeType: mime }) : new MR(stream); } catch {
      try { rec = new MR(stream); } catch { fail("unsupported"); return; }
    }
    local.rec = rec;
    const chunks = [];
    rec.ondataavailable = (e) => { if (e.data && e.data.size) chunks.push(e.data); };
    rec.onerror = () => fail("failed");

    const upload = async () => {
      const type = rec.mimeType || mime || chunks[0]?.type || "audio/webm";
      const blob = new Blob(chunks, { type });
      if (!blob.size) { fail("no-speech"); return; }
      if (c.max_bytes && blob.size > c.max_bytes) { fail("too-large"); return; }
      const fd = new FormData();
      fd.append("file", blob, `voice.${extFor(type)}`);
      local.ctrl = typeof AbortController !== "undefined" ? new AbortController() : null;
      try {
        const res = await api.post("/ai/agent/voice/transcribe", fd, {
          headers: { "Content-Type": "multipart/form-data" }, scope: false, timeout: 120000, signal: local.ctrl?.signal,
        });
        if (!isCurrent(id)) return;
        sess.current = null;
        setState("idle");
        const text = String(unwrap(res)?.text || "").trim();
        if (text) emitFinal(text); else emitError("no-speech");
      } catch (e) {
        if (!isCurrent(id)) return;
        const code = errorCode(e);
        const st = e?.response?.status;
        if (code === "VOICE_STT_NOT_CONFIGURED" || (st === 409 && !code)) {
          markServerUnavailable("stt");
          fail(browserRecognition() ? "stt-switched" : "unsupported");
        } else if (code === "VOICE_AUDIO_TOO_LARGE" || st === 413) fail("too-large");
        else if (code === "VOICE_AUDIO_INVALID" || st === 422) fail("invalid");
        else if (code === "VOICE_STT_FAILED" || st === 502) fail("stt-failed");
        else fail("failed", e?.response ? unwrapError(e) : undefined);
      }
    };

    finish = () => {
      if (local.done || !isCurrent(id)) return;
      local.done = true;
      clearInterval(local.tick); clearTimeout(local.hard);
      setState("processing");
      rec.onstop = () => { releaseMedia(); if (isCurrent(id)) upload(); };
      try {
        if (rec.state !== "inactive") rec.stop(); else rec.onstop();
      } catch { releaseMedia(); upload(); }
    };

    // Deteksi suara (RMS) — lantai derau mengikuti nilai minimum, naik perlahan
    let analyser = null;
    let buf = null;
    try {
      const AC = window.AudioContext || window.webkitAudioContext;
      const sh = shared.current && shared.current.state !== "closed" ? shared.current : null;
      if (sh || AC) {
        local.ctx = sh || new AC();
        local.src = local.ctx.createMediaStreamSource(stream);
        analyser = local.ctx.createAnalyser();
        analyser.fftSize = 1024;
        local.src.connect(analyser);
        buf = new Uint8Array(analyser.fftSize);
        if (local.ctx.state === "suspended") local.ctx.resume().catch(() => {});
      }
    } catch { analyser = null; }

    try { rec.start(); } catch { fail("failed"); return; }
    setState("listening");

    const startedAt = Date.now();
    let noise = null;
    let voicedMs = 0;
    let heard = false;
    let lastVoice = 0;
    let vadWorks = false;
    local.tick = setInterval(() => {
      if (local.done) return;
      const now = Date.now();
      if (analyser && local.ctx?.state === "running") {
        analyser.getByteTimeDomainData(buf);
        let sum = 0;
        for (let i = 0; i < buf.length; i += 1) { const x = (buf[i] - 128) / 128; sum += x * x; }
        const rms = Math.sqrt(sum / buf.length);
        noise = noise == null ? rms : Math.min(noise * 1.002, Math.max(rms, 0.002));
        const thr = Math.min(0.06, Math.max(0.012, noise * 3));
        vadWorks = true;
        if (rms > thr) {
          voicedMs += TICK_MS;
          lastVoice = now;
          if (voicedMs >= MIN_VOICED_MS) heard = true;
        } else {
          voicedMs = Math.max(0, voicedMs - TICK_MS / 2);
        }
      }
      if (!auto) return;
      if (heard && now - lastVoice > SILENCE_MS) finish();
      else if (!heard && vadWorks && now - startedAt > NO_SPEECH_MS) fail("no-speech");
    }, TICK_MS);
    local.hard = setTimeout(() => finish(), (c.max_seconds || 60) * 1000);
  };

  const start = useCallback(({ auto = false } = {}) => {
    const c = cb.current.cfg;
    const engine = sttEngine(c);
    const prev = sess.current;
    sess.current = null;
    try { prev?.cancel(); } catch { /* abaikan */ }
    setInterim("");
    if (!engine) { setState("idle"); emitError("unsupported"); return; }
    seq.current += 1;
    const id = seq.current;
    sess.current = { id, stop: () => {}, cancel: () => {} };
    setState("listening");
    if (engine === "server") startServer(id, c, auto);
    else startBrowser(id, c);
  // eslint-disable-next-line react-hooks/exhaustive-deps -- start stabil; startServer/startBrowser hanya membaca ref
  }, []);

  const stop = useCallback(() => { try { sess.current?.stop(); } catch { /* abaikan */ } }, []);

  const cancel = useCallback(() => {
    const s = sess.current;
    sess.current = null;
    try { s?.cancel(); } catch { /* abaikan */ }
    setInterim("");
    setState("idle");
  }, []);

  /** Panggil di handler klik sebelum percakapan suara: AudioContext yang dibuat di gestur tetap "running" di
   *  Safari iOS sehingga deteksi hening bekerja pada giliran berikutnya. Ditutup oleh dispose()/unmount. */
  const prime = useCallback(() => {
    if (sttEngine(cb.current.cfg) !== "server") return;
    try {
      const AC = window.AudioContext || window.webkitAudioContext;
      if (!AC) return;
      if (!shared.current || shared.current.state === "closed") shared.current = new AC();
      if (shared.current.state === "suspended") shared.current.resume().catch(() => {});
    } catch { shared.current = null; }
  }, []);

  /** Batalkan sesi & tutup AudioContext bersama (keluar mode suara). */
  const dispose = useCallback(() => { cancel(); closeShared(); }, [cancel]);

  return { state, interim, start, stop, cancel, prime, dispose, engine: sttEngine(cfg), listening: state === "listening", processing: state === "processing" };
}

export default useSpeechInput;
