/** useVoiceMode — state machine Mode suara (Web Speech palsu): dengar → kirim → bacakan → dengar lagi; jeda,
 *  lewati, keluar, izin ditolak, hening berulang, run lanjutan setelah Setujui, pindah sesi, kirim gagal.
 *  Usulan aksi hanya disebutkan (tidak pernah disetujui lewat suara). */
import { act, createElement } from "react";
import { createRoot } from "react-dom/client";

jest.mock("@/lib/api", () => {
  const api = { get: jest.fn(() => Promise.reject(new Error("404"))), post: jest.fn(() => Promise.reject(new Error("no"))) };
  return { __esModule: true, default: api, unwrap: (r) => r?.data?.data ?? null, unwrapError: (e) => e.message };
});
jest.mock("sonner", () => ({ toast: { error: jest.fn(), info: jest.fn(), success: jest.fn() } }));

const { toast } = require("sonner");
const { useVoiceMode } = require("../useVoiceMode");
const { DEFAULT_VOICE_CONFIG } = require("../config");

globalThis.IS_REACT_ACT_ENVIRONMENT = true;
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

// ── Web Speech palsu ──
const recs = [];
class FakeSR {
  constructor() { recs.push(this); this.started = false; this.aborted = false; }
  start() { this.started = true; }
  stop() { this.onend?.(); }
  abort() { this.aborted = true; }
}
const say = (text) => {
  const r = recs[recs.length - 1];
  const res = [Object.assign([{ transcript: text }], { isFinal: true })];
  r.onresult?.({ results: res });
  r.onend?.();
};
const spoken = [];
window.SpeechRecognition = FakeSR;
window.SpeechSynthesisUtterance = class { constructor(t) { this.text = t; } };
window.speechSynthesis = {
  speaking: false, pending: false,
  getVoices: () => [{ lang: "en-US", name: "Alex" }, { lang: "id-ID", name: "Google Bahasa Indonesia" }],
  speak(u) { spoken.push(u); if (u.text.trim()) setTimeout(() => u.onend?.(), 5); },
  cancel() { const u = spoken[spoken.length - 1]; if (u && !u._done) { u._done = true; u.onerror?.({ error: "interrupted" }); } },
  resume() {}, addEventListener() {}, removeEventListener() {},
};
global.Audio = class { play() { return Promise.resolve(); } pause() {} };
global.URL.createObjectURL = () => "blob:x";
global.URL.revokeObjectURL = () => {};

let vm;
function Harness({ chat, onSubmit }) { vm = useVoiceMode({ chat, cfg: { ...DEFAULT_VOICE_CONFIG }, onSubmit }); return null; }

let root; let host;
const render = async (chat, onSubmit) => { await act(async () => { root.render(createElement(Harness, { chat, onSubmit })); }); };
beforeEach(() => { host = document.createElement("div"); root = createRoot(host); recs.length = 0; spoken.length = 0; toast.error.mockClear(); });
afterEach(async () => { await act(async () => root.unmount()); });

const user = { role: "user", text: "q" };
const answer = (text, extra = {}) => ({ role: "assistant", text, ui: [], ...extra });

test("loop: dengar → kirim (voice) → bacakan + kalimat usulan → dengar lagi", async () => {
  const onSubmit = jest.fn(async () => "s1");
  await render({ busy: false, session: null, sessionId: null }, onSubmit);
  await act(async () => { vm.start(); });
  expect(vm.phase).toBe("listening");
  expect(recs).toHaveLength(1);
  expect(recs[0].lang).toBe("id-ID");
  expect(recs[0].interimResults).toBe(true);
  expect(recs[0].continuous).toBe(false);
  await act(async () => { say("berapa sales hari ini"); });
  expect(onSubmit).toHaveBeenCalledWith("berapa sales hari ini");
  expect(vm.phase).toBe("thinking");
  expect(vm.heard).toBe("berapa sales hari ini");
  await render({ busy: true, session: { display: [user] }, sessionId: "s1" }, onSubmit);
  expect(vm.phase).toBe("thinking");
  const display = [user, answer("## Ringkasan\n**Sales** hari ini Rp 5.000.000 📈.\n\n| a | b |\n|---|---|", { ui: [{ type: "action", action_id: "a1" }, { type: "action", action_id: "a2" }] })];
  await render({ busy: false, session: { display, actions: { a1: { status: "pending" }, a2: { status: "approved" } } }, sessionId: "s1" }, onSubmit);
  await act(async () => { await sleep(20); });
  const said = spoken.filter((u) => u.text.trim()).map((u) => u.text).join(" ");
  expect(said).toBe("Ringkasan. Sales hari ini Rp 5.000.000. Rinciannya ada di layar. Ada 1 usulan aksi yang menunggu persetujuan Anda di layar.");
  expect(spoken.find((u) => u.text.trim()).lang).toBe("id-ID");
  expect(spoken.find((u) => u.text.trim()).voice.name).toMatch(/Google/);
  await act(async () => { await sleep(50); });
  expect(vm.phase).toBe("listening");
  expect(recs).toHaveLength(2);
});

test("tanpa TTS: langsung dengar lagi; galat jawaban → jeda; Lanjut → dengar", async () => {
  const onSubmit = jest.fn(async () => "s1");
  await render({ busy: false, session: { display: [] }, sessionId: "s1" }, onSubmit);
  await act(async () => { vm.start(); });
  await act(async () => { vm.setTts(false); });
  await act(async () => { say("halo"); });
  await render({ busy: true, session: { display: [user] }, sessionId: "s1" }, onSubmit);
  await render({ busy: false, session: { display: [user, answer("Halo juga")] }, sessionId: "s1" }, onSubmit);
  expect(spoken.filter((u) => u.text.trim())).toHaveLength(0);
  expect(vm.phase).toBe("listening");
  await act(async () => { say("lagi"); });
  await render({ busy: true, session: { display: [user, answer("Halo juga"), user] }, sessionId: "s1" }, onSubmit);
  await render({ busy: false, session: { display: [user, answer("Halo juga"), user, answer("Maaf", { error: "Terhenti: server dimulai ulang" })] }, sessionId: "s1" }, onSubmit);
  expect(vm.phase).toBe("paused");
  expect(vm.error).toMatch(/Terhenti/);
  await act(async () => { vm.resume(); });
  expect(vm.phase).toBe("listening");
  await act(async () => { vm.setTts(true); });
});

test("Lewati menghentikan bacaan lalu mendengar; Jeda tidak mendengar; Selesai mematikan semuanya", async () => {
  const onSubmit = jest.fn(async () => "s1");
  // ujaran tidak selesai sendiri → bisa dilewati
  const origSpeak = window.speechSynthesis.speak;
  window.speechSynthesis.speak = (u) => { spoken.push(u); };
  await render({ busy: false, session: { display: [] }, sessionId: "s1" }, onSubmit);
  await act(async () => { vm.start(); });
  await act(async () => { say("tes"); });
  await render({ busy: true, session: { display: [user] }, sessionId: "s1" }, onSubmit);
  await render({ busy: false, session: { display: [user, answer("Jawaban panjang sekali.")] }, sessionId: "s1" }, onSubmit);
  await act(async () => { await sleep(10); });
  expect(vm.phase).toBe("speaking");
  const before = recs.length;
  await act(async () => { vm.skip(); await sleep(5); });
  expect(vm.phase).toBe("listening");
  expect(recs.length).toBe(before + 1);
  await act(async () => { vm.pause(); });
  expect(vm.phase).toBe("paused");
  expect(recs[recs.length - 1].aborted).toBe(true);
  await act(async () => { vm.resume(); });
  await act(async () => { vm.exit(); });
  expect(vm.phase).toBe("off");
  expect(vm.active).toBe(false);
  expect(recs[recs.length - 1].aborted).toBe(true);
  window.speechSynthesis.speak = origSpeak;
});

test("izin mikrofon ditolak → toast & keluar", async () => {
  await render({ busy: false, session: { display: [] }, sessionId: "s1" }, jest.fn());
  await act(async () => { vm.start(); });
  await act(async () => { const r = recs[0]; r.onerror({ error: "not-allowed" }); r.onend(); });
  expect(toast.error).toHaveBeenCalledWith(expect.stringMatching(/Akses mikrofon ditolak/));
  expect(vm.phase).toBe("off");
});

test("hening berulang → jeda setelah 3 giliran", async () => {
  await render({ busy: false, session: { display: [] }, sessionId: "s1" }, jest.fn());
  await act(async () => { vm.start(); });
  for (let i = 0; i < 3; i += 1) {
    await act(async () => { const r = recs[recs.length - 1]; r.onerror({ error: "no-speech" }); r.onend(); });
  }
  expect(recs).toHaveLength(3);
  expect(vm.phase).toBe("paused");
});

test("chat sibuk dari sumber lain (Setujui → run lanjutan) → berhenti mendengar, bacakan jawaban lanjutan", async () => {
  const d0 = [user, answer("Ada usulan")];
  await render({ busy: false, session: { display: d0 }, sessionId: "s1" }, jest.fn());
  await act(async () => { vm.start(); });
  expect(vm.phase).toBe("listening");
  await render({ busy: true, session: { display: d0 }, sessionId: "s1" }, jest.fn());
  expect(recs[0].aborted).toBe(true);
  expect(vm.phase).toBe("thinking");
  await render({ busy: false, session: { display: [...d0, answer("PO sudah dibuat.")] }, sessionId: "s1" }, jest.fn());
  await act(async () => { await sleep(20); });
  expect(spoken.map((u) => u.text).join(" ")).toMatch(/PO sudah dibuat\./);
});

test("pindah sesi → keluar; sesi baru dari pesan pertama → tetap jalan", async () => {
  const onSubmit = jest.fn(async () => "new");
  await render({ busy: false, session: null, sessionId: null }, onSubmit);
  await act(async () => { vm.start(); });
  await act(async () => { say("halo"); });
  await render({ busy: true, session: { display: [user] }, sessionId: "new" }, onSubmit);
  expect(vm.active).toBe(true);
  await render({ busy: false, session: { display: [] }, sessionId: "other" }, onSubmit);
  expect(vm.active).toBe(false);
});

test("kirim gagal → jeda dengan pesan", async () => {
  const onSubmit = jest.fn(async () => null);
  await render({ busy: false, session: { display: [] }, sessionId: "s1", error: "" }, onSubmit);
  await act(async () => { vm.start(); });
  await act(async () => { say("halo"); await sleep(1); });
  expect(vm.phase).toBe("paused");
  expect(vm.error).toBe("Pesan gagal dikirim.");
});

// ── halaman tersembunyi: mikrofon tidak boleh menyala tanpa terlihat pengguna ──
const setHidden = async (v) => {
  Object.defineProperty(document, "hidden", { value: v, configurable: true });
  await act(async () => { document.dispatchEvent(new Event("visibilitychange")); });
};
afterEach(() => { delete document.hidden; });

test("halaman tersembunyi saat mendengar → mikrofon dimatikan & dijeda; Lanjut mendengar lagi", async () => {
  await render({ busy: false, session: null, sessionId: null }, jest.fn());
  await act(async () => { vm.start(); });
  expect(vm.phase).toBe("listening");
  await setHidden(true);
  expect(recs[0].aborted).toBe(true);
  expect(vm.phase).toBe("paused");
  expect(vm.error).toMatch(/tidak terlihat/);
  await setHidden(false);
  expect(vm.phase).toBe("paused"); // tidak menyala sendiri saat kembali
  await act(async () => { vm.resume(); });
  expect(vm.phase).toBe("listening");
  expect(recs).toHaveLength(2);
});

test("jawaban selesai dibacakan saat halaman tersembunyi → tidak mendengar lagi", async () => {
  await render({ busy: false, session: null, sessionId: "s1" }, jest.fn(async () => "s1"));
  await act(async () => { vm.start(); });
  await act(async () => { say("sales hari ini"); });
  await render({ busy: true, session: { display: [user] }, sessionId: "s1" }, jest.fn());
  await setHidden(true);
  expect(vm.phase).toBe("thinking"); // jawaban tetap ditunggu & dibacakan
  await render({ busy: false, session: { display: [user, answer("Rp 5 juta.")] }, sessionId: "s1" }, jest.fn());
  await act(async () => { await sleep(20); });
  expect(spoken.some((u) => /5 juta/.test(u.text))).toBe(true);
  expect(vm.phase).toBe("paused");
  expect(recs).toHaveLength(1);
});
