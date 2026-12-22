// Tiap modul utama di sidebar terbuka tanpa galat konsol / ErrorBoundary (API kosong dari mockApi), lalu satu
// halaman lain di grup yang sama lewat pohon menu. Pengguna "*" → semua grup tampil (lib/navGroups.js NAV_GROUPS).
import { expect, test } from "@playwright/test";
import { openLoggedIn } from "./mockApi.mjs";

const GROUPS = ["outlet", "procurement", "inventory", "finance", "hr", "executive", "budget", "reports", "admin", "website"];

// Endpoint yang dibaca sebagai objek (bukan daftar) — bentuk minimal seperti backend
const SHAPES = [
  // routers/admin_loyalty.py analytics_overview: objek mentah tanpa envelope
  ["GET", "/admin/loyalty/analytics/overview", () => ({ json: {
    total_customers: 0, active_customers: 0, inactive_customers: 0, total_points_outstanding: 0, points_earned_30d: 0,
    redemptions_30d: 0, active_rewards: 0, total_rewards: 0, tier_distribution: {}, top_rewards: [],
  } })],
];

const urlRx = (href) => new RegExp(`${href.split("?")[0].replace(/[.*+?^${}()|[\]\\]/g, "\\$&")}(\\?|$)`);
const clickHref = async (loc) => {
  const href = await loc.getAttribute("href");
  await loc.click();
  return href;
};

/** Beranda (/erp) menciutkan sidebar → rail ikon: grup = `sidebar-portal-group-<id>`, tautan = `nav-<id>`. */
async function openFromRail(page, id) {
  const rail = page.getByRole("navigation", { name: "Navigasi ringkas" });
  await expect(rail).toBeVisible();
  return clickHref(rail.locator(`[data-testid="sidebar-portal-group-${id}"], [data-testid="nav-${id}"]`).first());
}

async function expectHealthy(page, errors, where) {
  await page.waitForLoadState("networkidle");
  await expect(page.locator("h1").first(), `${where}: judul halaman`).toBeVisible();
  await expect(page.getByTestId("error-boundary-fallback"), `${where}: ErrorBoundary`).toHaveCount(0);
  expect(errors, `${where}: galat konsol`).toEqual([]);
}

for (const id of GROUPS) {
  test(`sidebar → ${id}`, async ({ page }) => {
    const { errors } = await openLoggedIn(page, "/erp", { routes: SHAPES });
    await expect(page.getByTestId("ai-composer")).toBeVisible(); // Beranda AI siap (sidebar sudah diciutkan)
    const href = await openFromRail(page, id);
    await expect(page).toHaveURL(urlRx(href));
    await expectHealthy(page, errors, href);

    // Keluar dari Beranda → sidebar terbuka lagi, grup aktif terbuka: buka halaman lain di grup itu
    const tree = page.getByTestId("main-navigation");
    await expect(tree).toBeVisible();
    const group = tree.getByTestId(`sidebar-portal-group-${id}`);
    if (!(await group.count())) return; // grup satu halaman (tautan langsung, mis. Laporan)
    const toggle = group.getByTestId(`nav-group-toggle-${id}`);
    if ((await toggle.getAttribute("aria-expanded")) !== "true") await toggle.click();
    const links = await group.locator("a").evaluateAll((as) => as.map((a) => a.getAttribute("href")));
    const next = links.find((h) => h && h.split("?")[0] !== href.split("?")[0]);
    if (!next) return;
    await clickHref(group.locator(`a[href="${next}"]`).first());
    await expect(page).toHaveURL(urlRx(next));
    await expectHealthy(page, errors, next);
  });
}

// Audit IA-5/6/7/11: halaman yang pindah grup menu tetap di URL lamanya; tab Compensation lama dialihkan ke halaman
// barunya (bookmark/tautan lama tidak 404) dan halaman itu aktif di grup barunya.
const MOVED = [
  ["/hr/compensation?tab=voucher", "/hr/voucher", "outlet"],
  ["/hr/compensation?tab=foc", "/hr/foc", "outlet"],
  ["/hr/compensation?tab=lb-fund", "/hr/lb-fund", "finance"],
  ["/executive/reservations", "/executive/reservations", "outlet"],
  ["/finance/budget-hub", "/finance/budget-hub", "budget"],
  ["/finance/reports", "/finance/reports", "reports"],
];
for (const [from, to, groupId] of MOVED) {
  test(`pindah menu: ${from} → ${to} (grup ${groupId})`, async ({ page }) => {
    const { errors } = await openLoggedIn(page, from, { routes: SHAPES });
    await expect(page).toHaveURL(urlRx(to));
    await expectHealthy(page, errors, to);
    const group = page.getByTestId("main-navigation").getByTestId(`sidebar-portal-group-${groupId}`);
    await expect(group.locator(`a[href="${to}"][aria-current="page"]`)).toHaveCount(1);
  });
}
