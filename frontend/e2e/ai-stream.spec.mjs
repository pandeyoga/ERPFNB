// Asisten AI mengikuti run lewat SSE GET /ai/agent/runs/{id}/stream (components/ai/useAgentChat.js; protokol backend
// services/ai/agent/live.py): `step` → langkah kerja, `text` {at, delta} → draf = draf.slice(0, at) + delta (teks pendek
// sebelum alat dihapus lagi), `: ping` → detak, `done` → sesi dimuat ulang (jawaban final). Tanpa `done` / galat →
// cadangan polling GET /runs/{id}. Polling tidak boleh berjalan selama aliran sehat.
import { expect, test } from "@playwright/test";
import { agentBackend } from "./agentMock.mjs";
import { fail, openLoggedIn } from "./mockApi.mjs";

const QUESTION = "Berapa stok ayam?";
const ANSWER = "Stok ayam **12 kg**, di bawah minimum. Saya siapkan PO.";
const FINAL = "Stok ayam 12 kg, di bawah minimum. Saya siapkan PO.";
const DRAFT = "Stok ayam 12 kg, di bawah minimum."; // draf akhir aliran (Markdown dirender)
const POLL_MS = 1200; // interval polling pertama di useAgentChat

/** Rekam setiap isi draf (`ai-draft`) yang pernah dirender, berurutan, beserta ada/tidaknya jawaban final saat itu —
 *  keadaan sesaat tidak bergantung pada interval polling `expect`. */
async function watchDrafts(page) {
  await page.evaluate(() => {
    const log = [];
    window.__aiDrafts = log;
    const check = () => {
      const el = document.querySelector('[data-testid="ai-draft"]');
      const text = el ? el.textContent.replace(/\s+/g, " ").trim() : "";
      if (text && log[log.length - 1]?.text !== text) {
        log.push({ text, final: !!document.querySelector('[data-testid="ai-msg-assistant"]') });
      }
    };
    new MutationObserver(check).observe(document.body, { subtree: true, childList: true, characterData: true });
  });
  return () => page.evaluate(() => window.__aiDrafts);
}

const ask = async (page) => {
  await page.getByTestId("ai-input").fill(QUESTION);
  await page.getByTestId("ai-send").click();
  await expect(page.getByTestId("ai-msg-user")).toContainText(QUESTION);
};
const polls = (api) => api.find("GET", "/ai/agent/runs/{id}");
const streams = (api) => api.find("GET", "/ai/agent/runs/{id}/stream");

test("SSE (body lengkap): langkah & draf tampil, jawaban final dari sesi, tanpa polling", async ({ page }) => {
  const be = agentBackend({
    answer: ANSWER, withAction: false, sessionDelayMs: 2000, // sesi final ditahan → draf aliran sempat terlihat
    stream: { events: [
      ["step", { i: 0, label: "Membaca data: stok ayam" }],
      ["text", { at: 0, delta: "Sebentar, saya cek stok dulu." }], // teks sebelum alat — dihapus event berikutnya
      ["step", { i: 1, label: "Menyusun jawaban" }],
      ["text", { at: 0, delta: "Stok ayam " }],
      ["text", { at: 10, delta: "**12 kg**, " }],
      [":", "ping"],
      ["text", { at: 21, delta: "di bawah minimum." }],
      ["done", { status: "done", error: null }],
    ] },
  });
  const { api, errors } = await openLoggedIn(page, "/erp", { routes: be.routes });
  const drafts = await watchDrafts(page);
  await ask(page);

  const working = page.getByTestId("ai-working");
  await expect(page.getByTestId("ai-draft")).toHaveText(DRAFT);
  await expect(working).toContainText("AI sedang menulis…");
  await expect(working).toContainText("Membaca data: stok ayam");
  await expect(working).toContainText("Menyusun jawaban");

  await expect(page.getByTestId("ai-msg-assistant")).toContainText(FINAL);
  await expect(page.getByTestId("ai-draft")).toHaveCount(0);
  await expect(working).toHaveCount(0);
  // Satu paket body → draf (dibatasi ±16 fps) berakhir di hasil akhir aliran; semua tampil sebelum jawaban final
  const log = await drafts();
  expect(log.at(-1)).toEqual({ text: DRAFT, final: false });
  expect(log.filter((d) => d.final)).toEqual([]);

  const [s] = streams(api);
  expect(streams(api)).toHaveLength(1);
  expect(s.path).toBe("/ai/agent/runs/run-1/stream");
  expect(s.headers.accept).toBe("text/event-stream");
  await page.waitForTimeout(POLL_MS + 800); // polling cadangan (bila salah terpicu) sudah pasti berjalan
  expect(polls(api)).toHaveLength(0);
  expect(errors).toEqual([]);
});

test("SSE bertahap: draf bertambah per potongan sebelum done, lalu jawaban final, tanpa polling", async ({ page }) => {
  const be = agentBackend({
    answer: ANSWER, withAction: false,
    // [jeda ms sebelum potongan, event, data] — ditulis bertahap oleh e2e/serve.mjs (/__e2e/sse)
    stream: { live: true, events: [
      [200, "step", { i: 0, label: "Membaca data: stok ayam" }],
      [800, "text", { at: 0, delta: "Stok ayam " }],
      [1000, "text", { at: 10, delta: "**12 kg**, " }],
      [1000, ":", "ping"],
      [0, "text", { at: 21, delta: "di bawah minimum." }],
      [1000, "done", { status: "done", error: null }],
    ] },
  });
  const { api, errors } = await openLoggedIn(page, "/erp", { routes: be.routes });
  const drafts = await watchDrafts(page);
  await ask(page);

  const working = page.getByTestId("ai-working");
  await expect(working).toContainText("Membaca data: stok ayam");
  await expect(working).toContainText("AI sedang menulis…");
  await expect(page.getByTestId("ai-draft")).toHaveText(DRAFT);

  await expect(page.getByTestId("ai-msg-assistant")).toContainText(FINAL);
  await expect(page.getByTestId("ai-draft")).toHaveCount(0);
  await expect(working).toHaveCount(0);
  // Tiap potongan `text` dirender sendiri-sendiri, berurutan, semuanya sebelum jawaban final
  expect(await drafts()).toEqual([
    { text: "Stok ayam", final: false },
    { text: "Stok ayam 12 kg,", final: false },
    { text: DRAFT, final: false },
  ]);
  expect(streams(api)).toHaveLength(1);
  await page.waitForTimeout(POLL_MS + 800);
  expect(polls(api)).toHaveLength(0);
  expect(errors).toEqual([]);
});

const FAILURES = [
  ["503 dari proxy", { fail: fail(503, "UPSTREAM_UNAVAILABLE", "Service unavailable") }, [/status of 503/]],
  ["aliran berakhir tanpa done", { events: [
    ["step", { i: 0, label: "Membaca data: stok ayam" }],
    ["text", { at: 0, delta: "Stok ayam " }],
  ] }, []],
];
for (const [name, stream, allow] of FAILURES) {
  test(`stream gagal (${name}) → polling GET /runs/{id} → jawaban tetap tampil`, async ({ page }) => {
    const be = agentBackend({ answer: ANSWER, withAction: false, stream });
    const { api, errors } = await openLoggedIn(page, "/erp", { routes: be.routes, allow });
    await ask(page);

    await expect(page.getByTestId("ai-msg-assistant")).toContainText(FINAL);
    await expect(page.getByTestId("ai-working")).toHaveCount(0);
    expect(streams(api)).toHaveLength(1);
    expect(be.st.runPolls).toBeGreaterThanOrEqual(2); // running → done lewat polling
    expect(polls(api)[0].path).toBe("/ai/agent/runs/run-1");
    expect(errors).toEqual([]);
  });
}
