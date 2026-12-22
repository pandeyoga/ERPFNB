// Suara Asisten AI dengan mesin server (/voice/config engine "server"): mikrofon palsu Chromium
// (--use-fake-device-for-media-stream) → MediaRecorder → upload multipart /voice/transcribe → teks.
//  - Dikte: transkrip masuk kotak tulis, TIDAK terkirim otomatis.
//  - Mode suara: ucapan → kirim (context.voice) → jawaban dibacakan lewat /voice/speak → mendengar lagi.
//    Usulan aksi hanya disebutkan; tidak pernah disetujui lewat suara (services/ai/voice.py, CLAUDE.md bagian AI).
import { expect, test } from "@playwright/test";
import { agentBackend } from "./agentMock.mjs";
import { ok, openLoggedIn } from "./mockApi.mjs";

const SERVER_VOICE = ["GET", "/ai/agent/voice/config", () => ok({
  enabled: true, lang: "id-ID", stt: { engine: "server" }, tts: { engine: "server" },
  max_seconds: 60, max_bytes: 10485760, speak_max_chars: 1500,
})];

/** WAV PCM 8 kHz 8-bit hening ±0,3 dtk — audio jawaban dari /voice/speak palsu. */
function silentWav(ms = 300) {
  const n = Math.round(8 * ms);
  const b = Buffer.alloc(44 + n, 128);
  b.write("RIFF", 0); b.writeUInt32LE(36 + n, 4); b.write("WAVE", 8); b.write("fmt ", 12);
  b.writeUInt32LE(16, 16); b.writeUInt16LE(1, 20); b.writeUInt16LE(1, 22); b.writeUInt32LE(8000, 24);
  b.writeUInt32LE(8000, 28); b.writeUInt16LE(1, 32); b.writeUInt16LE(8, 34); b.write("data", 36); b.writeUInt32LE(n, 40);
  return b;
}

/** Isi multipart dari permintaan /voice/transcribe: header bagian "file" + ukuran isi audio. */
function multipartFile(call) {
  const ct = call.headers["content-type"] || "";
  const buf = call.request.postDataBuffer() || Buffer.alloc(0);
  const text = buf.toString("latin1");
  const head = /Content-Disposition: form-data; name="file"; filename="([^"]+)"\r\nContent-Type: ([^\r\n]+)\r\n\r\n/.exec(text);
  return { contentType: ct, filename: head?.[1], partType: head?.[2], size: buf.length };
}

test("dikte (STT server): rekam → upload multipart → teks di kotak tulis, tidak terkirim otomatis", async ({ page }) => {
  const { api, errors } = await openLoggedIn(page, "/erp", {
    routes: [SERVER_VOICE, ["POST", "/ai/agent/voice/transcribe", () => ok({ text: " cek stok ayam hari ini " })]],
  });
  await page.getByTestId("ai-input").fill("Tolong");
  const mic = page.getByTestId("ai-voice-dictate");
  await mic.click();
  await expect(page.getByTestId("ai-voice-interim")).toHaveText("Mendengarkan… klik mikrofon lagi bila selesai.");
  await expect(mic).toHaveAttribute("aria-pressed", "true");
  await page.waitForTimeout(800); // beberapa potongan audio dari mikrofon palsu
  await mic.click();

  const up = multipartFile(await api.waitFor("POST", "/ai/agent/voice/transcribe"));
  expect(up.contentType).toMatch(/^multipart\/form-data; boundary=/);
  expect(up.filename).toMatch(/^voice\.(webm|ogg|m4a)$/);
  expect(up.partType).toMatch(/^audio\//);
  expect(up.size).toBeGreaterThan(500);
  await expect(page.getByTestId("ai-input")).toHaveValue("Tolong cek stok ayam hari ini");
  await expect(page.getByTestId("ai-voice-interim")).toHaveCount(0);
  expect(api.find("POST", "/ai/agent/chat")).toHaveLength(0);
  expect(errors).toEqual([]);
});

test("Mode suara: ucapan → kirim (voice) → jawaban dibacakan server → dengar lagi; usulan tidak disetujui lewat suara", async ({ page }) => {
  const be = agentBackend({ answer: "## Stok\nStok ayam **12 kg**, di bawah minimum. Saya siapkan PO.\n\n| Item | Qty |\n|---|---|\n| Ayam | 12 |" });
  const { api, errors } = await openLoggedIn(page, "/erp", {
    routes: [
      SERVER_VOICE, ...be.routes,
      ["POST", "/ai/agent/voice/transcribe", () => ok({ text: "berapa stok ayam" })],
      ["POST", "/ai/agent/voice/speak", () => ({ contentType: "audio/wav", body: silentWav() })],
    ],
  });
  await page.getByTestId("ai-voice-mode").click();
  const bar = page.getByTestId("ai-voice-bar");
  const status = page.getByTestId("ai-voice-status");
  await expect(bar).toBeVisible();
  await expect(status).toHaveText("Mendengarkan…");
  await expect(bar).toContainText("Audio tidak disimpan.");
  await page.waitForTimeout(800);
  // Mikrofon palsu berbunyi "bip" berkala → deteksi hening bisa saja mengirim sendiri; selain itu tombol Kirim
  const sendNow = page.getByTestId("ai-voice-send-now");
  if (await sendNow.isVisible()) await sendNow.click();

  const up = multipartFile(await api.waitFor("POST", "/ai/agent/voice/transcribe"));
  expect(up.contentType).toMatch(/^multipart\/form-data; boundary=/);
  expect(up.filename).toMatch(/^voice\./);
  const chat = (await api.waitFor("POST", "/ai/agent/chat")).body;
  expect(chat.message).toBe("berapa stok ayam");
  expect(chat.context.voice).toBe(true);
  await expect(page.getByTestId("ai-voice-heard")).toContainText("berapa stok ayam");

  const speak = await api.waitFor("POST", "/ai/agent/voice/speak", { timeout: 15_000 });
  expect(speak.body.text).toBe("Stok. Stok ayam 12 kg, di bawah minimum. Saya siapkan PO. Rinciannya ada di layar. "
    + "Ada 1 usulan aksi yang menunggu persetujuan Anda di layar.");
  await expect(status).toHaveText("Mendengarkan…", { timeout: 15_000 }); // bacaan selesai → giliran berikutnya

  // Usulan tetap menunggu klik di kartu — suara tidak pernah menyetujui
  await expect(page.getByTestId(`ai-action-approve-${be.action.id}`)).toBeVisible();
  expect(be.st.approved).toBe(0);
  expect(api.find("POST", "/ai/agent/actions/{id}/approve")).toHaveLength(0);

  await page.getByTestId("ai-voice-exit").click();
  await expect(bar).toHaveCount(0);
  expect(errors).toEqual([]);
});
