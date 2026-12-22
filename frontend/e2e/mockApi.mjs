/** API palsu untuk E2E (page.route "**\/api/**") — tanpa backend. Bentuk respons = envelope app
 * `{ success, data, meta }` (backend core/responses). Tiap tes menambah handler sendiri; sisanya bawaan aman:
 * GET → daftar kosong, mutasi → `{}`. Semua permintaan dicatat di `api.calls` untuk diperiksa tes.
 * Handler mengembalikan `{ json }`, `{ body, contentType }`, `{ abort }`, atau `{ continueTo: "/__e2e/…" }` (permintaan
 * diteruskan ke e2e/serve.mjs dengan URL lain — untuk respons yang harus mengalir bertahap, mis. SSE).
 *
 *   const api = await mockApi(page, { loggedIn: false, routes: [["POST", "/finance/payments", () => ok({ id: "p1" })]] });
 */
import { expect } from "@playwright/test";

export const E2E_USER = Object.freeze({
  id: "u-e2e",
  email: "e2e.admin@contoh.test",
  full_name: "Admin E2E",
  status: "active",
  role_ids: ["r-e2e"],
  roles: ["Super Admin"],
  outlet_ids: ["*"],
  brand_ids: [],
  permissions: ["*"],
});

export const ok = (data, meta) => ({ json: meta ? { success: true, data, meta } : { success: true, data } });
export const fail = (status, code, message = code) => ({ status, json: { success: false, data: null, errors: [{ code, message }] } });
const EMPTY_PAGE = { page: 1, per_page: 50, total: 0 };

/** Cocokkan path template "/a/{id}/b" atau RegExp; kembalikan parameter. */
function matchPath(pattern, path) {
  if (pattern instanceof RegExp) {
    const m = pattern.exec(path);
    return m ? { ...m.groups, _m: m } : null;
  }
  const names = [];
  const rx = new RegExp(`^${pattern.replace(/[.*+?^$()|[\]\\]/g, "\\$&").replace(/\{(\w+)\}/g, (_, n) => { names.push(n); return "([^/]+)"; })}$`);
  const m = rx.exec(path);
  if (!m) return null;
  return Object.fromEntries(names.map((n, i) => [n, decodeURIComponent(m[i + 1])]));
}

export async function mockApi(page, { loggedIn = true, user = E2E_USER, routes = [] } = {}) {
  const api = { loggedIn, user, calls: [], unhandled: [] };

  const builtins = [
    ["GET", "/auth/me", () => (api.loggedIn ? ok(api.user) : fail(401, "UNAUTHORIZED", "Not authenticated"))],
    ["POST", "/auth/refresh", () => (api.loggedIn ? ok({}) : fail(401, "UNAUTHORIZED", "Not authenticated"))],
    ["POST", "/auth/login", ({ body }) => {
      if (!body?.email || !body?.password) return fail(422, "VALIDATION_ERROR", "Email dan password wajib");
      api.loggedIn = true;
      return ok({ access_token: "e2e-access", token_type: "bearer", user: api.user });
    }],
    ["POST", "/auth/logout", () => { api.loggedIn = false; return ok({}); }],
    ["GET", "/auth/login-options", () => ok({ demo_accounts: false })],
    // Suara: bawaan mesin browser; tes suara menimpa dengan engine "server"
    ["GET", "/ai/agent/voice/config", () => ok({ enabled: true, lang: "id-ID", stt: { engine: "browser" }, tts: { engine: "browser" },
      max_seconds: 60, max_bytes: 10485760, speak_max_chars: 1500 })],
  ];

  await page.route("**/api/**", async (route) => {
    const req = route.request();
    const url = new URL(req.url());
    const path = url.pathname.replace(/^\/api/, "") || "/";
    const method = req.method();
    let body = null;
    const raw = req.postData();
    if (raw && (req.headers()["content-type"] || "").includes("application/json")) {
      try { body = JSON.parse(raw); } catch { body = raw; }
    }
    const call = { method, path, query: Object.fromEntries(url.searchParams), headers: req.headers(), body, request: req };
    api.calls.push(call);

    // handler tes dulu (yang ditambah belakangan menang), lalu bawaan
    for (const [m, pattern, fn] of [...routes].reverse().concat(builtins)) {
      if (m !== "*" && m !== method) continue;
      const params = matchPath(pattern, path);
      if (!params) continue;
      const res = await fn({ ...call, params, api });
      if (res === undefined) continue;
      if (res.abort) return route.abort(res.abort);
      if (res.continueTo) return route.continue({ url: new URL(res.continueTo, req.url()).href });
      const headers = { "access-control-allow-credentials": "true", ...(res.headers || {}) };
      if (res.json !== undefined) {
        return route.fulfill({ status: res.status || 200, contentType: "application/json", headers, body: JSON.stringify(res.json) });
      }
      return route.fulfill({ status: res.status || 200, contentType: res.contentType || "application/octet-stream", headers, body: res.body ?? "" });
    }
    api.unhandled.push(`${method} ${path}`);
    if (method === "GET") {
      return route.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify({ success: true, data: [], meta: EMPTY_PAGE }) });
    }
    return route.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify({ success: true, data: {} }) });
  });

  /** Panggilan yang cocok (metode + path template/RegExp). */
  api.find = (method, pattern) => api.calls.filter((c) => c.method === method && matchPath(pattern, c.path));
  /** Tunggu sampai ada panggilan yang cocok, kembalikan yang pertama. */
  api.waitFor = async (method, pattern, { timeout = 10_000 } = {}) => {
    await expect.poll(() => api.find(method, pattern).length, { timeout, message: `${method} ${pattern}` }).toBeGreaterThan(0);
    return api.find(method, pattern)[0];
  };
  return api;
}

/** Kumpulkan galat konsol & exception halaman. Panggil SEBELUM page.goto. `allow`: RegExp galat yang memang
 *  diharapkan tes (mis. "status of 401" saat belum login — Chromium mencatat respons 4xx sebagai console.error). */
export function collectErrors(page, { allow = [] } = {}) {
  const errors = [];
  page.on("pageerror", (e) => errors.push(`pageerror: ${e.message}`));
  page.on("console", (msg) => {
    if (msg.type() !== "error") return;
    const text = msg.text();
    if (allow.some((rx) => rx.test(text))) return;
    errors.push(`console.error: ${text}`);
  });
  return errors;
}

/** Sesi masuk tanpa melewati form login (cookie httpOnly dipalsukan lewat /auth/me). */
export async function openLoggedIn(page, path, { allow, ...opts } = {}) {
  const errors = collectErrors(page, { allow });
  const api = await mockApi(page, { loggedIn: true, ...opts });
  await page.addInitScript(() => {
    try {
      // Banner "Pasang aplikasi" (PWA) tidak menutupi layar saat tes
      localStorage.setItem("aurora-pwa-install-dismissed", "1");
    } catch { /* abaikan */ }
  });
  await page.goto(path);
  return { api, errors };
}
