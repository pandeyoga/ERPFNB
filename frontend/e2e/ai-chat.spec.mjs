// Asisten AI (Beranda /erp): kirim pesan → polling run → jawaban + kartu usulan aksi → "Setujui & jalankan"
// dikirim ke POST /ai/agent/actions/{id}/approve (aksi tulis SELALU lewat persetujuan pengguna — agent/actions.py).
import { expect, test } from "@playwright/test";
import { agentBackend } from "./agentMock.mjs";
import { openLoggedIn } from "./mockApi.mjs";

const QUESTION = "Buatkan PO ayam 20 kg ke CV Sumber Segar";

test("kirim pesan → jawaban & kartu usulan → Setujui dikirim ke endpoint approve", async ({ page }) => {
  const be = agentBackend();
  const { api, errors } = await openLoggedIn(page, "/erp", { routes: be.routes });
  await page.getByTestId("ai-input").fill(QUESTION);
  await page.getByTestId("ai-send").click();

  await expect(page.getByTestId("ai-msg-user")).toContainText(QUESTION);
  await expect(page.getByTestId("ai-working")).toContainText("AI sedang bekerja");
  await expect(page.getByTestId("ai-msg-assistant")).toContainText("Saya siapkan PO berikut");
  await expect(page).toHaveURL(/[?&]session=s-e2e/);
  const chat = (await api.waitFor("POST", "/ai/agent/chat")).body;
  expect(chat).toMatchObject({ message: QUESTION, session_id: null, attachments: [] });
  expect(chat.context).toMatchObject({ path: "/erp" });
  expect(chat.context.voice).toBeUndefined();

  const card = page.getByTestId(`ai-action-${be.action.id}`);
  await expect(card).toContainText("Buat PO ke CV Sumber Segar");
  await expect(card.getByText("Menunggu", { exact: true })).toBeVisible();
  expect(be.st.approved).toBe(0); // belum ada yang dijalankan tanpa klik
  await page.getByTestId(`ai-action-approve-${be.action.id}`).click();

  const approve = await api.waitFor("POST", "/ai/agent/actions/{id}/approve");
  expect(approve.path).toBe(`/ai/agent/actions/${be.action.id}/approve`);
  expect(approve.body).toEqual({}); // isi tidak diubah pengguna
  await expect(card).toContainText("Berhasil · PO-2612-0007");
  await expect(page.getByTestId(`ai-action-approve-${be.action.id}`)).toHaveCount(0);
  expect(api.find("POST", "/ai/agent/actions/{id}/reject")).toHaveLength(0);
  expect(errors).toEqual([]);
});
