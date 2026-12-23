/** useSpeechInput mesin server: MediaRecorder palsu + AnalyserNode (deteksi hening) → upload multipart
 *  /ai/agent/voice/transcribe; mic & AudioContext selalu dilepas; 409 → beralih ke mesin browser. */
import { act, createElement } from "react";
import { createRoot } from "react-dom/client";

const mockPost = jest.fn();
jest.mock("@/lib/api", () => ({
  __esModule: true,
  default: { get: jest.fn(() => Promise.reject(new Error("404"))), post: (...a) => mockPost(...a) },
  unwrap: (r) => r?.data?.data ?? null,
  unwrapError: (e) => e.message,
}));

const { useSpeechInput } = require("../useSpeechInput");
const config = require("../config");

globalThis.IS_REACT_ACT_ENVIRONMENT = true;

// ── media palsu ──
let level = 0; // amplitudo sinyal (0..1)
const tracks = [];
const ctxs = [];
const gumCalls = [];
navigator.mediaDevices = { getUserMedia: async (c) => { gumCalls.push(c); const t = { stopped: false, stop() { this.stopped = true; } }; tracks.push(t); return { getTracks: () => [t] }; } };
class FakeMR {
  static isTypeSupported(m) { return m === "audio/webm;codecs=opus"; }
  constructor(stream, opts) { this.mimeType = opts?.mimeType || ""; this.state = "inactive"; FakeMR.last = this; }
  start() { this.state = "recording"; }
  stop() { this.state = "inactive"; this.ondataavailable?.({ data: new Blob(["abc"], { type: this.mimeType }) }); this.onstop?.(); }
}
window.MediaRecorder = FakeMR;
window.AudioContext = class {
  constructor() { this.state = "running"; ctxs.push(this); }
  createMediaStreamSource() { return { connect() {}, disconnect() {} }; }
  createAnalyser() { return { fftSize: 1024, getByteTimeDomainData(buf) { for (let i = 0; i < buf.length; i += 1) buf[i] = 128 + Math.round((i % 2 ? 1 : -1) * level * 127); } }; }
  resume() { this.state = "running"; return Promise.resolve(); }
  close() { this.state = "closed"; return Promise.resolve(); }
};
window.webkitSpeechRecognition = class { start() {} stop() {} abort() {} };

const cfg = { ...config.DEFAULT_VOICE_CONFIG, stt: { engine: "server" } };
let sp; const finals = []; const errors = [];
function H() { sp = useSpeechInput({ cfg, onFinal: (t) => finals.push(t), onError: (c) => errors.push(c) }); return null; }
let root;
beforeEach(async () => {
  jest.useFakeTimers();
  finals.length = 0; errors.length = 0; tracks.length = 0; ctxs.length = 0; mockPost.mockReset(); level = 0;
  root = createRoot(document.createElement("div"));
  await act(async () => root.render(createElement(H)));
});
afterEach(async () => { await act(async () => root.unmount()); jest.useRealTimers(); });
const flush = async () => { await act(async () => { await Promise.resolve(); await Promise.resolve(); }); };
const advance = async (ms) => { await act(async () => { jest.advanceTimersByTime(ms); await Promise.resolve(); }); };

test("auto: ucapan lalu hening 1,5 dtk → upload voice.webm → onFinal; mic & AudioContext dilepas", async () => {
  expect(sp.engine).toBe("server");
  mockPost.mockResolvedValue({ data: { data: { text: " cek stok ayam " } } });
  await act(async () => { sp.start({ auto: true }); });
  await flush();
  expect(gumCalls[gumCalls.length - 1]).toEqual({ audio: expect.objectContaining({ echoCancellation: true, noiseSuppression: true }) });
  expect(FakeMR.last.mimeType).toBe("audio/webm;codecs=opus");
  expect(sp.state).toBe("listening");
  await advance(500);          // hening awal (lantai derau)
  level = 0.3; await advance(800); // bicara
  level = 0; await advance(1000);
  expect(mockPost).not.toHaveBeenCalled();
  await advance(700);           // > 1,5 dtk hening
  await flush();
  expect(mockPost).toHaveBeenCalledTimes(1);
  const [url, fd, opts] = mockPost.mock.calls[0];
  expect(url).toBe("/ai/agent/voice/transcribe");
  expect(fd.get("file").name).toBe("voice.webm");
  expect(fd.get("file").type).toBe("audio/webm;codecs=opus");
  expect(opts).toMatchObject({ scope: false, timeout: 120000 });
  await flush();
  expect(finals).toEqual(["cek stok ayam"]);
  expect(sp.state).toBe("idle");
  expect(tracks.every((t) => t.stopped)).toBe(true);
  expect(ctxs.every((c) => c.state === "closed")).toBe(true);
});

test("auto: tanpa ucapan ±8 dtk → no-speech tanpa upload", async () => {
  await act(async () => { sp.start({ auto: true }); });
  await flush();
  await advance(8200);
  expect(mockPost).not.toHaveBeenCalled();
  expect(errors).toEqual(["no-speech"]);
  expect(tracks[0].stopped).toBe(true);
});

test("dikte (auto=false): tidak berhenti sendiri; stop() → upload; batas keras max_seconds", async () => {
  mockPost.mockResolvedValue({ data: { data: { text: "halo" } } });
  await act(async () => { sp.start({ auto: false }); });
  await flush();
  await advance(10000);
  expect(mockPost).not.toHaveBeenCalled();
  await act(async () => { sp.stop(); });
  await flush(); await flush();
  expect(mockPost).toHaveBeenCalledTimes(1);
  expect(finals).toEqual(["halo"]);
  await act(async () => { sp.start({ auto: false }); });
  await flush();
  await advance(60000);
  await flush();
  expect(mockPost).toHaveBeenCalledTimes(2);
});

test("cancel saat merekam → mic dilepas, tanpa upload & callback; unmount aman", async () => {
  await act(async () => { sp.start({ auto: true }); });
  await flush();
  await act(async () => { sp.cancel(); });
  expect(tracks[0].stopped).toBe(true);
  await advance(10000);
  expect(mockPost).not.toHaveBeenCalled();
  expect(errors).toEqual([]);
  expect(sp.state).toBe("idle");
});

test("dikte: pindah tab saat merekam → mikrofon dilepas, yang sudah terucap tetap dikenali", async () => {
  mockPost.mockResolvedValue({ data: { data: { text: "beli ayam" } } });
  await act(async () => { sp.start(); });
  await flush();
  expect(tracks[0].stopped).toBe(false);
  Object.defineProperty(document, "hidden", { value: true, configurable: true });
  await act(async () => { document.dispatchEvent(new Event("visibilitychange")); });
  delete document.hidden;
  expect(tracks[0].stopped).toBe(true);
  await flush();
  expect(finals).toEqual(["beli ayam"]);
});

test("409 VOICE_STT_NOT_CONFIGURED → stt-switched, mesin jadi browser", async () => {
  mockPost.mockRejectedValue({ response: { status: 409, data: { errors: [{ code: "VOICE_STT_NOT_CONFIGURED", message: "x" }] } } });
  await act(async () => { sp.start({ auto: false }); });
  await flush();
  await act(async () => { sp.stop(); });
  await flush(); await flush();
  expect(errors).toEqual(["stt-switched"]);
  expect(config.sttEngine(cfg)).toBe("browser");
});

