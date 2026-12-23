// Login: form → Beranda (/erp); login gagal tetap di /login dengan pesan dari server; aktivasi 2FA wajib (/mfa-setup).
import { expect, test } from "@playwright/test";
import { collectErrors, E2E_USER, fail, mockApi, ok } from "./mockApi.mjs";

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

test("wajib 2FA: aktivasi mengirim password + kode, lalu kode pemulihan", async ({ page }) => {
  const errors = collectErrors(page, { allow: [/status of 401/] }); // password salah pada percobaan pertama
  let enabled = false;
  const user = { ...E2E_USER, mfa_enroll_required: true };
  const api = await mockApi(page, {
    user,
    routes: [
      ["GET", "/auth/me", () => ok({ ...user, mfa_enroll_required: !enabled, mfa_enabled: enabled })],
      ["POST", "/auth/mfa/setup", () => ok({ secret: "JBSWY3DPEHPK3PXP", secret_display: "JBSW Y3DP EHPK 3PXP",
        otpauth_uri: "otpauth://totp/ERP:e2e?secret=JBSWY3DPEHPK3PXP&issuer=ERP", issuer: "ERP", account: E2E_USER.email })],
      ["POST", "/auth/mfa/enable", ({ body }) => {
        if (body.password !== "sandi-uji-e2e") return fail(401, "INVALID_CREDENTIALS", "Password salah");
        enabled = true;
        return ok({ recovery_codes: ["AAAA-1111", "BBBB-2222"] });
      }],
    ],
  });
  await page.goto("/erp");
  await expect(page).toHaveURL(/\/mfa-setup$/);
  await page.getByTestId("mfa-enroll-start").click();
  await expect(page.getByTestId("mfa-enroll-password")).toBeFocused();

  await page.getByTestId("mfa-enroll-password").fill("salah");
  await page.getByTestId("mfa-enroll-code").pressSequentially("123456");     // terkirim otomatis saat 6 digit
  await expect(page.getByText("Password salah")).toBeVisible();
  await expect(page.getByTestId("mfa-enroll-password")).toHaveValue("");

  await page.getByTestId("mfa-enroll-password").fill("sandi-uji-e2e");
  await page.getByTestId("mfa-enroll-code").pressSequentially("654321");
  await expect(page.getByTestId("mfa-enroll-recovery-list")).toContainText("AAAA-1111");
  expect(api.find("POST", "/auth/mfa/enable").map((c) => c.body)).toEqual([
    { password: "salah", code: "123456" }, { password: "sandi-uji-e2e", code: "654321" },
  ]);

  await page.getByTestId("mfa-enroll-recovery-saved").click();
  await page.getByTestId("mfa-enroll-recovery-done").click();
  await expect(page).toHaveURL(/\/erp$/);
  expect(errors).toEqual([]);
});
