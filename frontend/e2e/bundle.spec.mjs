// Bundle: tiap rute utama memuat chunk-nya tanpa gagal (semua /static/js 200, tanpa layar "Gagal Memuat Halaman" dari
// lib/lazyWithRetry, tanpa ErrorBoundary / galat konsol) dan total JS yang diunduh rute itu (gzip berkas build) tetap
// di bawah ambang scripts/check_bundle_size.mjs (BUDGETS.routes — cara menaikkan ambang ada di kepala skrip itu).
import { expect, test } from "@playwright/test";
import { readFileSync } from "node:fs";
import { join } from "node:path";
import { fileURLToPath } from "node:url";
import { BUDGETS, fmtKb, gzipSize } from "../../scripts/check_bundle_size.mjs";
import { collectErrors, mockApi, openLoggedIn } from "./mockApi.mjs";

const BUILD = fileURLToPath(new URL("../build", import.meta.url));
const PNG_1PX = Buffer.from("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNkYAAAAAYAAjCB0C8AAAAASUVORK5CYII=", "base64");

/** Catat semua JS/CSS build yang diminta halaman beserta status/galatnya; host luar (font, gambar demo) dipalsukan. */
async function trackAssets(page) {
  const assets = new Map();
  await page.route((url) => !/^https?:\/\/127\.0\.0\.1[:/]/.test(url.href), (route) => {
    const type = route.request().resourceType();
    if (type === "image") return route.fulfill({ status: 200, contentType: "image/png", body: PNG_1PX });
    return route.fulfill({ status: 200, contentType: type === "stylesheet" ? "text/css" : "text/plain", body: "" });
  });
  page.on("response", (r) => {
    const { pathname } = new URL(r.url());
    if (pathname.startsWith("/static/")) assets.set(pathname, `${r.status()} ${r.headers()["content-type"] || ""}`);
  });
  page.on("requestfailed", (r) => {
    const { pathname } = new URL(r.url());
    if (pathname.startsWith("/static/")) assets.set(pathname, `gagal: ${r.failure()?.errorText}`);
  });
  return assets;
}

const ROUTES = [
  { path: "/", ready: (page) => expect(page.getByTestId("public-header")).toBeVisible() },
  { path: "/login", ready: (page) => expect(page.getByTestId("login-page")).toBeVisible() },
  { path: "/loyalty/login", ready: (page) => expect(page.getByTestId("loyalty-login-email-tab")).toBeVisible() },
  { path: "/erp", loggedIn: true, ready: (page) => expect(page.getByTestId("ai-composer")).toBeVisible() },
  { path: "/me", loggedIn: true, ready: (page) => expect(page.locator("h1").first()).toBeVisible() },
  { path: "/finance", loggedIn: true, ready: (page) => expect(page.locator("h1").first()).toBeVisible() },
];

for (const { path, loggedIn, ready } of ROUTES) {
  test(`chunk ${path} termuat tanpa gagal${BUDGETS.routes[path] ? " & JS ≤ ambang" : ""}`, async ({ page }) => {
    const assets = await trackAssets(page);
    let errors;
    if (loggedIn) {
      ({ errors } = await openLoggedIn(page, path));
    } else {
      errors = collectErrors(page, { allow: [/status of 401/] }); // /auth/me & /auth/refresh saat belum login
      await mockApi(page, { loggedIn: false });
      await page.goto(path);
    }
    await ready(page);
    await page.waitForLoadState("networkidle");

    await expect(page.getByTestId("chunk-error-reload")).toHaveCount(0);
    await expect(page.getByTestId("error-boundary-fallback")).toHaveCount(0);
    const js = [...assets.keys()].filter((p) => p.endsWith(".js"));
    expect(js.some((p) => /\/static\/js\/main\.[0-9a-f]+\.js$/.test(p)), "main.js dimuat").toBe(true);
    const bad = [...assets].filter(([p, s]) => !(s.startsWith("200 ") && (!p.endsWith(".js") || s.includes("javascript"))));
    expect(bad, "aset build gagal dimuat").toEqual([]);
    expect(errors).toEqual([]);

    const total = js.reduce((a, p) => a + gzipSize(BUILD, p), 0);
    const note = `${path}: ${js.length} berkas JS, ${fmtKb(total)} gzip`;
    test.info().annotations.push({ type: "bundle", description: note });
    console.log(`[bundle] ${note}`);
    const budget = BUDGETS.routes[path];
    if (budget) {
      expect(total, `JS rute ${path} ${fmtKb(total)} > ambang ${fmtKb(budget)} (scripts/check_bundle_size.mjs)`).toBeLessThanOrEqual(budget);
    }
  });
}

// recharts (±125 kB gzip) hanya diunduh saat grafik AI pertama tampil (components/ai/LazyChartBlock.jsx), bukan saat
// Beranda / panel Asisten AI dibuka. Penanda: nama kelas "recharts-wrapper" di chunk recharts.
const hasRecharts = (paths) => paths.some((p) => p.endsWith(".js") && readFileSync(join(BUILD, p), "utf8").includes("recharts-wrapper"));

test("grafik AI: recharts dimuat lazy saat grafik tampil", async ({ page }) => {
  const assets = await trackAssets(page);
  const spec = { type: "bar", title: "Penjualan per hari", x_key: "hari", unit: "rp",
    series: [{ key: "nominal", label: "Nominal" }], data: [{ hari: "Sen", nominal: 1200000 }, { hari: "Sel", nominal: 1500000 }] };
  const session = { id: "s-chart", title: "Grafik", running_run_id: null, actions: {}, display: [
    { role: "user", text: "Grafik penjualan" },
    { role: "assistant", text: "Berikut grafiknya.", run_id: "r-1", ui: [{ type: "chart", spec }] },
  ] };
  const { errors } = await openLoggedIn(page, "/erp");
  await expect(page.getByTestId("ai-composer")).toBeVisible();
  await page.waitForLoadState("networkidle");
  expect(hasRecharts([...assets.keys()]), "recharts tidak ikut dimuat Beranda").toBe(false);

  await page.unroute("**/api/**");
  await openLoggedIn(page, "/erp?session=s-chart", { routes: [["GET", "/ai/agent/sessions/{id}", () => ({ json: { success: true, data: session } })]] });
  await expect(page.getByTestId("ai-chart-card")).toContainText("Penjualan per hari");
  await expect(page.locator('[data-testid="ai-chart"] svg').first()).toBeVisible();
  expect(hasRecharts([...assets.keys()]), "chunk recharts dimuat saat grafik tampil").toBe(true);
  await expect(page.getByTestId("chunk-error-reload")).toHaveCount(0);
  expect(errors).toEqual([]);
});

// jspdf (+ html2canvas) diunduh saat PDF dibuat (`await import()` di handler), bukan saat halaman dibuka.
const hasJsPdf = (paths) => paths.some((p) => p.endsWith(".js") && readFileSync(join(BUILD, p), "utf8").includes("Invalid argument passed to jsPDF"));
const PAYSLIP = {
  cycle_id: "cyc-1", period: "2026-11", doc_no: "PAY-2611-0001", payroll_date: "2026-11-28", net_pay: 4500000, status: "posted",
};
const PAYSLIP_DETAIL = {
  ...PAYSLIP, company_name: "PT Contoh Uji", outlet_name: "Outlet Uji",
  employee: { name: "Karyawan Uji", outlet_id: "o-1", basic: 5000000, gross: 5000000, deductions: 500000, take_home: 4500000,
    pph21: 0, bpjs_employee: 0, allowances_total: 0, advance_repayment: 0 },
  slip: { status: "posted", npwp: "", earnings: [{ label: "Gaji Pokok", amount: 5000000 }], total_earnings: 5000000,
    deductions: [{ label: "Cicilan Kasbon", amount: 500000 }], total_deductions: 500000 },
};

test("PDF lazy: slip gaji /me memuat jspdf saat diunduh", async ({ page }) => {
  const assets = await trackAssets(page);
  const { errors } = await openLoggedIn(page, "/me?tab=slip", { routes: [
    ["GET", "/me/profile", () => ({ json: { success: true, data: { tertaut: true, karyawan: { id: "e-1", name: "Karyawan Uji" } } } })],
    ["GET", "/me/payslips", () => ({ json: { success: true, data: [PAYSLIP] } })],
    ["GET", "/me/payslips/{id}", () => ({ json: { success: true, data: PAYSLIP_DETAIL } })],
  ] });
  const btn = page.getByTestId("me-payslip-pdf-cyc-1").filter({ visible: true }); // DataTable: tabel + kartu mobile
  await expect(btn).toBeVisible();
  await page.waitForLoadState("networkidle");
  expect(hasJsPdf([...assets.keys()]), "jspdf tidak ikut dimuat /me").toBe(false);
  const [download] = await Promise.all([page.waitForEvent("download"), btn.click()]);
  expect(download.suggestedFilename()).toBe("Payslip_Karyawan_Uji_2026-11.pdf");
  expect(hasJsPdf([...assets.keys()])).toBe(true);
  expect(errors).toEqual([]);
});

test("PDF lazy: ekspor dashboard Executive memuat html2canvas + jspdf saat diklik", async ({ page }) => {
  const assets = await trackAssets(page);
  const { errors } = await openLoggedIn(page, "/executive/analytics");
  const btn = page.getByTestId("exec-export-pdf");
  await expect(btn).toBeEnabled();
  await page.waitForLoadState("networkidle");
  expect(hasJsPdf([...assets.keys()]), "jspdf tidak ikut dimuat /executive/analytics").toBe(false);
  const [download] = await Promise.all([page.waitForEvent("download"), btn.click()]);
  expect(download.suggestedFilename()).toMatch(/^sales-analytics-.+\.pdf$/);
  expect(hasJsPdf([...assets.keys()])).toBe(true);
  expect(errors).toEqual([]);
});
