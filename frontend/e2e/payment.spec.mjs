// Alur uang: Payment baru → Simpan Draft. Mutasi uang membawa Idempotency-Key (lib/idempotency.js, kontrak
// backend core/idempotency.py); percobaan ulang setelah 5xx memakai kunci yang SAMA (server memutar ulang, bukan
// membuat voucher ganda), lalu halaman detail terbuka.
import { expect, test } from "@playwright/test";
import { fail, ok, openLoggedIn } from "./mockApi.mjs";

const PAGE = { page: 1, per_page: 200, total: 1 };
const PAY = {
  id: "pay-e2e-1", doc_no: "PAY-2612-0001", status: "draft", payee_type: "vendor", payee_id: "v-1",
  payee_name: "CV Sumber Segar", amount: 1250000, request_date: "2026-12-22", description: "Tagihan sayur minggu 51",
  gl_debit_id: "coa-5101", gl_debit_code: "5101", gl_debit_name: "Pembelian Bahan Baku", bank_account_id: "bank-1",
  bank_account_name: "BCA Operasional", approval_state: {},
};

test("Payment baru: Simpan Draft mengirim Idempotency-Key, coba lagi setelah 503 dengan kunci sama", async ({ page }) => {
  let attempts = 0;
  const { api, errors } = await openLoggedIn(page, "/finance/payments/new", {
    allow: [/status of 503/], // percobaan pertama sengaja gagal
    routes: [
      ["GET", "/master/vendors", () => ok([{ id: "v-1", code: "SUP-001", name: "CV Sumber Segar", active: true }], PAGE)],
      ["GET", "/master/employees", () => ok([], { ...PAGE, total: 0 })],
      ["GET", "/master/chart-of-accounts", () => ok([
        { id: "coa-5101", code: "5101", name: "Pembelian Bahan Baku", type: "expense", is_postable: true, active: true },
        { id: "coa-1000", code: "1000", name: "Aset (header)", type: "asset", is_postable: false, active: true },
      ], PAGE)],
      ["GET", "/master/bank-accounts", () => ok([{ id: "bank-1", bank: "BCA", account_number: "1234567890", name: "Operasional" }], PAGE)],
      ["GET", "/finance/payments/unpaid-grs", () => ok([])],
      ["GET", "/tax/config", () => ok({ pph23: { enabled: false }, pph42: { enabled: false } })],
      ["POST", "/finance/payments", () => {
        attempts += 1;
        return attempts === 1 ? fail(503, "SERVICE_UNAVAILABLE", "Server sibuk, coba lagi") : ok(PAY);
      }],
      // undefined → lanjut ke handler lain (path template ini juga cocok dengan /finance/payments/unpaid-grs)
      ["GET", "/finance/payments/{id}", ({ params }) => (params.id === PAY.id ? ok(PAY) : undefined)],
    ],
  });
  await expect(page.getByTestId("payment-form-page")).toBeVisible();

  await page.getByTestId("pay-vendor").click();
  await page.getByRole("option", { name: "CV Sumber Segar" }).click();
  await page.getByTestId("pay-amount").fill("1250000");
  await page.getByTestId("pay-bank").click();
  await page.getByRole("option", { name: /BCA 1234567890/ }).click();
  await page.getByTestId("pay-gldebit").click();
  await expect(page.getByRole("option", { name: /Aset \(header\)/ })).toHaveCount(0); // akun header tidak bisa dipilih
  await page.getByRole("option", { name: /5101 · Pembelian Bahan Baku/ }).click();
  await page.getByTestId("pay-outlet").click();
  await page.getByRole("option", { name: /Pusat/ }).click(); // toko penanggung biaya wajib dipilih (M-018)
  await page.getByTestId("pay-desc").fill("Tagihan sayur minggu 51");

  await page.getByTestId("pay-save-draft").click();
  await expect(page.getByText("Server sibuk, coba lagi")).toBeVisible();
  await expect(page).toHaveURL(/\/finance\/payments\/new$/);

  await page.getByTestId("pay-save-draft").click();
  await expect(page).toHaveURL(new RegExp(`/finance/payments/${PAY.id}$`));
  await expect(page.getByTestId("pay-doc-no")).toHaveText(PAY.doc_no);

  const posts = api.find("POST", "/finance/payments");
  expect(posts).toHaveLength(2);
  const [k1, k2] = posts.map((c) => c.headers["idempotency-key"]);
  expect(k1).toMatch(/^[0-9a-z-]{16,}$/i);
  expect(k2).toBe(k1);
  expect(posts[1].body).toMatchObject({
    payee_type: "vendor", payee_id: "v-1", amount: 1250000, bank_account_id: "bank-1", gl_debit_id: "coa-5101",
    description: "Tagihan sayur minggu 51",
  });
  expect(posts[1].body).not.toHaveProperty("wh_type"); // tanpa PPh → field potongan tidak dikirim
  expect(api.find("POST", "/finance/payments/{id}/submit")).toHaveLength(0); // Simpan Draft ≠ ajukan
  expect(errors).toEqual([]);
});

test("PPh: daftar jenis gagal dimuat → galat & tombol simpan terkunci; muat lagi → jenis & tarif terkirim", async ({ page }) => {
  let taxUp = false;
  const { api, errors } = await openLoggedIn(page, "/finance/payments/new", {
    allow: [/status of 503/], // /tax/types sengaja gagal lebih dulu
    routes: [
      ["GET", "/master/vendors", () => ok([{ id: "v-1", code: "SUP-001", name: "CV Sumber Segar", active: true }], PAGE)],
      ["GET", "/master/employees", () => ok([], { ...PAGE, total: 0 })],
      ["GET", "/master/chart-of-accounts", () => ok([
        { id: "coa-5304", code: "5304", name: "Jasa Kebersihan", type: "expense", is_postable: true, active: true }], PAGE)],
      ["GET", "/master/bank-accounts", () => ok([{ id: "bank-1", bank: "BCA", account_number: "1234567890", name: "Operasional" }], PAGE)],
      ["GET", "/finance/payments/unpaid-grs", () => ok([])],
      ["GET", "/tax/config", () => ok({ pph23: { enabled: true }, pph42: { enabled: true } })],
      ["GET", "/tax/types", () => (taxUp ? ok({
        pph23_service_types: [{ code: "jasa", label: "Jasa lain (umum)", rate_pct: 2, catatan: "" }], pph42_service_types: [],
      }) : fail(503, "SERVICE_UNAVAILABLE", "Server sibuk"))],
      ["POST", "/finance/payments", () => ok(PAY)],
      ["GET", "/finance/payments/{id}", ({ params }) => (params.id === PAY.id ? ok(PAY) : undefined)],
    ],
  });
  await page.getByTestId("pay-vendor").click();
  await page.getByRole("option", { name: "CV Sumber Segar" }).click();
  await page.getByTestId("pay-amount").fill("1000000");
  await page.getByTestId("pay-bank").click();
  await page.getByRole("option", { name: /BCA 1234567890/ }).click();
  await page.getByTestId("pay-gldebit").click();
  await page.getByRole("option", { name: /5304/ }).click();
  await page.getByTestId("pay-outlet").click();
  await page.getByRole("option", { name: /Pusat/ }).click(); // toko penanggung biaya wajib dipilih (M-018)
  await page.getByTestId("pay-desc").fill("Jasa kebersihan Desember");

  await expect(page.getByTestId("pay-wh-notice")).toContainText("gagal dimuat");
  await expect(page.getByTestId("pay-save-draft")).toBeEnabled(); // tanpa PPh tidak tertahan
  await page.getByTestId("pay-wh-toggle").click();
  await page.getByTestId("pay-wh-type").click();
  await page.getByRole("option", { name: /PPh 23/ }).click();
  await expect(page.getByTestId("pay-save-draft")).toBeDisabled();
  await expect(page.getByTestId("pay-save-submit")).toBeDisabled();

  taxUp = true;
  await page.getByTestId("pay-wh-notice-reload").click();
  await expect(page.getByTestId("pay-wh-notice")).toContainText("Pilih Jenis Transaksi");
  await page.getByTestId("pay-wh-subtype").click();
  await page.getByRole("option", { name: /Jasa lain/ }).click();
  await expect(page.getByTestId("pay-wh-notice")).toHaveCount(0);
  await expect(page.getByTestId("pay-wh-amount")).toContainText("20.000");
  if (process.env.E2E_SHOT) await page.screenshot({ path: process.env.E2E_SHOT, fullPage: true });
  await page.getByTestId("pay-save-draft").click();
  await expect(page).toHaveURL(new RegExp(`/finance/payments/${PAY.id}$`));
  expect(api.find("POST", "/finance/payments")[0].body).toMatchObject({ wh_type: "pph23", wh_subtype: "jasa", wh_rate: 2, wh_amount: 20000 });
  expect(errors).toEqual([]);
});
