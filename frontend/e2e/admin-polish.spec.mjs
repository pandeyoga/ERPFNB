// Admin (W2 polish) di browser nyata — hal yang tidak bisa dibuktikan jsdom:
// - IG Posts: panel Sheet + dialog Tambah bertumpuk (Radix): fokus terkunci di lapisan teratas, Esc menutup satu lapis.
// - Redemptions: paginasi server — satu permintaan per klik, filter di dalam kartu tabel.
import { expect, test } from "@playwright/test";
import { ok, openLoggedIn } from "./mockApi.mjs";

const BRAND = { id: "b1", name: "The Coffeeshop", code: "TCS", status: "published", tags: [], instagram: "@coffeeshop" };
const GIF = "data:image/gif;base64,R0lGODlhAQABAIAAAAAAAP///yH5BAEAAAAALAAAAAABAAEAAAIBRAA7";   // 1×1, tanpa jaringan
const POST = { id: "p1", caption: "Kopi pagi", image_url: GIF, thumbnail_url: GIF, likes: 3, comments: 1,
  active: true, is_pinned: false, posted_at: "2026-12-01T00:00:00Z" };

test("IG Posts: Sheet + Dialog Tambah — fokus di dialog, Esc menutup per lapis, simpan mengirim POST", async ({ page }) => {
  const { api, errors } = await openLoggedIn(page, "/admin/cms/brands", {
    routes: [
      ["GET", "/admin/cms/brands", () => ok([BRAND])],
      ["GET", "/admin/cms/brands/{id}/instagram", () => ok([POST])],
      ["POST", "/admin/cms/brands/{id}/instagram", () => ok({ id: "p2" })],
    ],
  });
  await page.getByTestId("brand-actions-b1-more").click();
  await page.getByTestId("ig-brand-b1").click();
  const panel = page.getByRole("dialog", { name: "Instagram Posts" });
  await expect(panel).toBeVisible();
  await expect(panel).toHaveAttribute("data-testid", "ig-posts-panel");
  await expect(panel.getByText("Kopi pagi")).toBeVisible();

  await panel.getByTestId("ig-posts-add").click();
  const form = page.getByRole("dialog", { name: /Tambah Instagram Post — The Coffeeshop/ });
  await expect(form).toBeVisible();
  // fokus terkunci di dialog teratas (Tab berkali-kali tetap di dalam form)
  for (let i = 0; i < 12; i += 1) await page.keyboard.press("Tab");
  expect(await form.evaluate((el) => el.contains(document.activeElement))).toBe(true);

  await page.keyboard.press("Escape");                 // tutup form saja
  await expect(form).toHaveCount(0);
  await expect(panel).toBeVisible();

  await panel.getByTestId("ig-posts-add").click();
  await form.getByLabel("URL Gambar Utama *").fill(GIF);   // pratinjau gambar tanpa akses jaringan
  await form.getByLabel("Caption *").fill("Menu baru");
  await form.getByTestId("ig-post-save").click();
  const post = await api.waitFor("POST", "/admin/cms/brands/{id}/instagram");
  expect(post.body).toMatchObject({ image_url: GIF, thumbnail_url: GIF, caption: "Menu baru", likes: 0, post_type: "photo" });
  await expect(form).toHaveCount(0);

  await page.keyboard.press("Escape");                 // lalu panel
  await expect(panel).toHaveCount(0);
  expect(errors).toEqual([]);
});

test("Redemptions: filter di kartu tabel, Berikutnya = tepat satu permintaan skip 50", async ({ page }) => {
  const items = (skip, n) => Array.from({ length: n }, (_, k) => ({
    id: `r${skip + k}`, customer_name: `Customer ${skip + k}`, customer_email: null, reward_name: "Kopi gratis",
    points_used: 100, voucher_code: `V${skip + k}`, status: "pending", created_at: "2026-12-01T03:00:00Z", expires_at: null,
  }));
  const { api, errors } = await openLoggedIn(page, "/admin/loyalty?tab=redemptions", {
    routes: [["GET", "/admin/loyalty/redemptions", ({ query }) => {
      const skip = Number(query.skip || 0); const limit = Number(query.limit || 50);
      return { json: { items: items(skip, Math.max(0, Math.min(limit, 120 - skip))), total: 120, limit, skip } };
    }]],
  });
  const root = page.getByTestId("admin-loyalty-redemptions");
  await expect(root.getByTestId("redemption-row-r0")).toBeVisible();
  // toolbar filter berada di dalam kartu tabel yang sama dengan tabel
  await expect(root.locator(".glass-card").filter({ has: page.getByTestId("redemptions-toolbar") })
    .getByTestId("redemption-row-r0")).toBeVisible();
  await expect(root.getByTestId("redemptions-page")).toHaveText("1/3");

  await root.getByTestId("redemptions-next").click();
  await expect(root.getByTestId("redemption-row-r50")).toBeVisible();
  await expect(root.getByTestId("redemptions-page")).toHaveText("2/3");
  await page.waitForTimeout(600);                       // lewat masa debounce pencarian: tidak ada muat ulang
  expect(api.find("GET", "/admin/loyalty/redemptions").map((c) => c.query.skip)).toEqual(["0", "50"]);
  expect(errors).toEqual([]);
});
