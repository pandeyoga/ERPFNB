// Login: form → Beranda (/erp); login gagal tetap di /login dengan pesan dari server.
import { expect, test } from "@playwright/test";
import { collectErrors, E2E_USER, fail, mockApi } from "./mockApi.mjs";

test("login lewat form → Beranda, sesi dari /auth/me", async ({ page }) => {
  const errors = collectErrors(page, { allow: [/status of 401/] }); // /auth/me & /auth/refresh sebelum login
  const api = await mockApi(page, { loggedIn: false });
  await page.goto("/erp");
  await expect(page).toHaveURL(/\/login$/);           // belum masuk → dialihkan
  await expect(page.getByTestId("login-page")).toBeVisible();

  await page.getByTestId("login-email").fill(E2E_USER.email);
  await page.getByTestId("login-password").fill("sandi-uji-e2e");
  await page.getByTestId("login-submit").click();

  await expect(page).toHaveURL(/\/erp$/);
  await expect(page.getByTestId("sidebar")).toBeVisible();
  await expect(page.getByText(`Selamat datang, ${E2E_USER.full_name}`)).toBeVisible();
  const login = await api.waitFor("POST", "/auth/login");
  expect(login.body).toEqual({ email: E2E_USER.email, password: "sandi-uji-e2e" });
  expect(errors).toEqual([]);
});

test("login ditolak → pesan server, tetap di /login", async ({ page }) => {
  await mockApi(page, {
    loggedIn: false,
    routes: [["POST", "/auth/login", () => fail(401, "INVALID_CREDENTIALS", "Email atau password salah")]],
  });
  await page.goto("/login");
  await page.getByTestId("login-email").fill(E2E_USER.email);
  await page.getByTestId("login-password").fill("salah");
  await page.getByTestId("login-submit").click();
  await expect(page.getByText("Email atau password salah")).toBeVisible();
  await expect(page).toHaveURL(/\/login$/);
});
