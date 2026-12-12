/** Idempotency-Key untuk mutasi uang (audit data 2026-12-12 P0-15 / P1-15 / L-09; kontrak: backend/core/idempotency.py).
 *
 * Satu kunci per AKSI pengguna, bukan per percobaan: permintaan yang diulang (klik lagi setelah timeout, retry
 * interceptor) membawa kunci yang sama → server memutar ulang respons pertama, bukan membuat voucher/receipt/kas kecil
 * ganda. Percobaan yang ditolak server (4xx/5xx) tidak mengunci kuncinya.
 *
 * Dua cara:
 * - Dialog uang: `newIdempotencyKey()` saat form dibuka + `idempotencyConfig(key)` di POST (kunci per form).
 * - Otomatis (lib/api.js): setiap mutasi ke route uang (`moneyRoutes.generated.js`, dari backend/core/money_routes.py)
 *   tanpa kunci eksplisit diberi kunci per aksi = (metode, path, query, isi). Aksi yang sama dikirim ulang sebelum
 *   terbukti selesai (timeout/jaringan/5xx/masih diproses) memakai kunci yang sama; setelah server menjawab, aksi
 *   identik berikutnya = aksi baru (kunci baru).
 */
import { MONEY_ROUTES } from "./moneyRoutes.generated";

export const IDEMPOTENCY_HEADER = "Idempotency-Key";

export function newIdempotencyKey() {
  try {
    if (typeof crypto !== "undefined" && crypto.randomUUID) return crypto.randomUUID();
  } catch {
    /* konteks tidak aman (http) → pakai cadangan */
  }
  return `${Date.now().toString(36)}-${Math.random().toString(36).slice(2)}-${Math.random().toString(36).slice(2)}`;
}

/** Konfigurasi axios dengan header `Idempotency-Key` (kosong bila tidak ada kunci). */
export function idempotencyConfig(key) {
  return key ? { headers: { [IDEMPOTENCY_HEADER]: key } } : {};
}

// ── route uang ──────────────────────────────────────────────────────────────────────────────────────────────
const escapeRx = (s) => s.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
const ROUTES = MONEY_ROUTES.map(([method, tpl]) => [
  method,
  new RegExp(`^${tpl.split(/\{[^}/]+\}/).map(escapeRx).join("[^/]+")}$`),
]);

/** Path API absolut (`/api/...`, tanpa query) dari url axios (relatif ke baseURL `/api` atau absolut). */
export function apiPath(url = "") {
  let p = String(url || "");
  if (/^https?:\/\//i.test(p)) {
    try {
      p = new URL(p).pathname;
    } catch {
      return "";
    }
  }
  p = p.split("?")[0].split("#")[0];
  if (!p.startsWith("/")) p = `/${p}`;
  return p.startsWith("/api/") ? p : `/api${p}`;
}

export function isMoneyRequest(method, path) {
  const m = String(method || "").toUpperCase();
  return ROUTES.some(([rm, rx]) => rm === m && rx.test(path));
}

// ── kunci per aksi ──────────────────────────────────────────────────────────────────────────────────────────
const PENDING_TTL_MS = 10 * 60 * 1000;
const pending = new Map(); // slot (metode+path+query+isi) → { key, at }

function hash(str) {
  // cyrb53 — cukup untuk membedakan isi form; bukan keamanan
  let h1 = 0xdeadbeef;
  let h2 = 0x41c6ce57;
  for (let i = 0; i < str.length; i++) {
    const ch = str.charCodeAt(i);
    h1 = Math.imul(h1 ^ ch, 2654435761);
    h2 = Math.imul(h2 ^ ch, 1597334677);
  }
  h1 = Math.imul(h1 ^ (h1 >>> 16), 2246822507) ^ Math.imul(h2 ^ (h2 >>> 13), 3266489909);
  h2 = Math.imul(h2 ^ (h2 >>> 16), 2246822507) ^ Math.imul(h1 ^ (h1 >>> 13), 3266489909);
  return (4294967296 * (2097151 & h2) + (h1 >>> 0)).toString(36);
}

function bodyText(data) {
  if (data === undefined || data === null) return "";
  if (typeof FormData !== "undefined" && data instanceof FormData) return null; // tidak bisa disidik → kunci per panggilan
  if (typeof data === "string") return data;
  try {
    return JSON.stringify(data);
  } catch {
    return null;
  }
}

function actionKey(method, path, params, data) {
  const now = Date.now();
  for (const [slot, v] of pending) if (now - v.at > PENDING_TTL_MS) pending.delete(slot);
  const body = bodyText(data);
  if (body === null) return { key: newIdempotencyKey(), slot: null };
  let query = "";
  try {
    query = params ? JSON.stringify(params) : "";
  } catch {
    query = "";
  }
  const slot = `${method} ${path}?${query}#${hash(body)}`;
  const hit = pending.get(slot);
  if (hit) {
    hit.at = now;
    return { key: hit.key, slot };
  }
  const key = newIdempotencyKey();
  pending.set(slot, { key, at: now });
  return { key, slot };
}

function getHeader(config, name) {
  const h = config.headers;
  if (!h) return undefined;
  if (typeof h.get === "function") return h.get(name);
  const k = Object.keys(h).find((x) => x.toLowerCase() === name.toLowerCase());
  return k ? h[k] : undefined;
}

function setHeader(config, name, value) {
  if (config.headers && typeof config.headers.set === "function") config.headers.set(name, value);
  else config.headers = { ...(config.headers || {}), [name]: value };
}

/** Interceptor request (lib/api.js): beri kunci per aksi pada mutasi uang yang belum membawa kunci. */
export function attachMoneyIdempotencyKey(config) {
  const method = String(config.method || "get").toUpperCase();
  if (method === "GET" || method === "HEAD" || method === "OPTIONS") return config;
  if (getHeader(config, IDEMPOTENCY_HEADER)) return config; // kunci dialog, atau percobaan ulang interceptor (401/429)
  const path = apiPath(config.url);
  if (!isMoneyRequest(method, path)) return config;
  const { key, slot } = actionKey(method, path, config.params, config.data);
  setHeader(config, IDEMPOTENCY_HEADER, key);
  config._idemSlot = slot;
  return config;
}

/** Interceptor respons: server sudah menjawab (bukan 5xx/masih diproses) → aksi identik berikutnya = aksi baru. */
export function settleMoneyIdempotencyKey(config, status, code) {
  const slot = config?._idemSlot;
  if (!slot || !status || status >= 500 || code === "IDEMPOTENCY_IN_PROGRESS") return;
  pending.delete(slot);
}
