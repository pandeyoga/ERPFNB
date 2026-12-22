/** speech.speak — TTS server (blob → <audio>, URL di-revoke) & jatuh ke suara browser; stopSpeaking.
 *  Urutan tes penting: tes 409 menandai mesin server tidak tersedia (state modul) untuk sisa berkas. */
const mockPost = jest.fn();
jest.mock("@/lib/api", () => ({ __esModule: true, default: { post: (...a) => mockPost(...a) } }));
const speech = require("../speech");
const config = require("../config");

const spoken = [];
window.SpeechSynthesisUtterance = class { constructor(t) { this.text = t; } };
window.speechSynthesis = { speaking: false, pending: false, getVoices: () => [], speak(u) { spoken.push(u); setTimeout(() => u.onend?.(), 1); }, cancel() {}, resume() {} };
const audios = [];
global.Audio = class { constructor() { audios.push(this); } play() { this.playing = true; if (this.src !== "blob:silent") setTimeout(() => this.onended?.(), 5); return Promise.resolve(); } pause() { this.playing = false; } };
let n = 0; const revoked = [];
global.URL.createObjectURL = () => `blob:${++n}`;
global.URL.revokeObjectURL = (u) => revoked.push(u);

beforeEach(() => { spoken.length = 0; mockPost.mockReset(); });

test("server: blob diputar lewat <audio>, URL di-revoke, request benar", async () => {
  mockPost.mockResolvedValue({ data: new Blob(["mp3"], { type: "audio/mpeg" }) });
  await speech.speak("Halo semua.", { engine: "server" });
  expect(mockPost).toHaveBeenCalledWith("/ai/agent/voice/speak", { text: "Halo semua." }, expect.objectContaining({ responseType: "blob", scope: false }));
  expect(revoked.length).toBeGreaterThan(0);
  expect(spoken).toHaveLength(0);
});

test("server galat 502 → suara browser (lang id-ID tanpa voice id)", async () => {
  mockPost.mockRejectedValue({ response: { status: 502 } });
  await speech.speak("Satu. Dua.", { engine: "server" });
  expect(spoken.map((u) => u.text)).toEqual(["Satu. Dua."]);
  expect(spoken[0].lang).toBe("id-ID");
  expect(spoken[0].voice).toBeUndefined();
  expect(config.ttsEngine({ ...config.DEFAULT_VOICE_CONFIG, tts: { engine: "server" } })).toBe("server");
});

test("server 409 → browser & server tidak dipakai lagi", async () => {
  mockPost.mockRejectedValue({ response: { status: 409, data: new Blob([]) } });
  await speech.speak("Tes.", { engine: "server" });
  expect(spoken).toHaveLength(1);
  expect(config.ttsEngine({ ...config.DEFAULT_VOICE_CONFIG, tts: { engine: "server" } })).toBe("browser");
});

test("stopSpeaking menyelesaikan promise bacaan browser", async () => {
  window.speechSynthesis.speak = (u) => { spoken.push(u); }; // tidak pernah selesai sendiri
  const p = speech.speak("Panjang sekali.", { engine: "browser" });
  await new Promise((r) => setTimeout(r, 5));
  expect(speech.isSpeaking()).toBe(true);
  speech.stopSpeaking();
  await p;
  expect(speech.isSpeaking()).toBe(false);
});
