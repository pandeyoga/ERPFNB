// E2E Playwright — build produksi statis (e2e/serve.mjs) + API dipalsukan page.route (e2e/mockApi.mjs), tanpa backend.
//   yarn build && yarn e2e            (lokal: PW_CHROMIUM_PATH=/opt/pw-browsers/chromium bila browser sudah terpasang)
// CI: job "E2E (Playwright)" memakai artefak build dari job "Frontend (build)".
import { defineConfig, devices } from "@playwright/test";

const PORT = Number(process.env.E2E_PORT || 4173);
const executablePath = process.env.PW_CHROMIUM_PATH || undefined;

export default defineConfig({
  testDir: ".",
  testMatch: /.*\.spec\.mjs$/,
  timeout: 60_000,
  expect: { timeout: 10_000 },
  fullyParallel: true,
  forbidOnly: !!process.env.CI,
  retries: process.env.CI ? 1 : 0,
  workers: process.env.CI ? 2 : undefined,
  reporter: process.env.CI ? [["list"], ["github"]] : "list",
  outputDir: "../test-results/e2e",
  use: {
    baseURL: `http://127.0.0.1:${PORT}`,
    locale: "id-ID",
    timezoneId: "Asia/Jakarta",
    viewport: { width: 1366, height: 900 },
    trace: "off",
    screenshot: "only-on-failure",
    serviceWorkers: "block",
  },
  projects: [
    {
      name: "chromium",
      use: {
        ...devices["Desktop Chrome"],
        viewport: { width: 1366, height: 900 },
        launchOptions: {
          executablePath,
          // Mikrofon palsu (nada sinus) tanpa dialog izin — untuk dikte & Mode suara
          args: ["--use-fake-ui-for-media-stream", "--use-fake-device-for-media-stream"],
        },
        permissions: ["microphone"],
      },
    },
  ],
  webServer: {
    command: "node serve.mjs", // cwd = folder berkas konfigurasi ini (e2e/)
    url: `http://127.0.0.1:${PORT}/login`,
    reuseExistingServer: !process.env.CI,
    timeout: 30_000,
    env: { E2E_PORT: String(PORT) },
  },
});
