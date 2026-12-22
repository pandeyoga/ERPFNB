/**
 * Pelaporan galat klien → POST /api/errors/client (backend `services/client_errors.py`, hanya dicatat ke log server).
 *
 * - URL relatif bila REACT_APP_BACKEND_URL kosong — di produksi frontend & API satu origin (Caddy), dan dulu laporan
 *   ErrorBoundary tidak pernah terkirim karena hanya dikirim bila variabel itu terisi.
 * - Pembatasan: maks. MAX_PER_WINDOW laporan per 60 dtk per tab, laporan identik (scope + pesan) sekali per 60 dtk —
 *   di bawah kuota server (bucket `public_form` 5/menit per IP, dipakai bersama form publik).
 * - Tanpa PII: hanya path URL (tanpa query/hash), tanpa user agent, email & deret angka panjang (telepon/NIK/rekening)
 *   disamarkan, teks dipotong. `fetch` langsung (bukan lib/api.js) agar galat pelaporan tidak memicu laporan lagi.
 */
const WINDOW_MS = 60 * 1000;
export const MAX_PER_WINDOW = 3;

let sentAt = [];
const recent = new Map();

const EMAIL_RE = /[\w.+-]+@[\w-]+\.[\w.]+/g;
const LONG_DIGITS_RE = /\+?\d[\d .-]{7,}\d/g;

/** Potong & samarkan teks bebas sebelum dikirim. */
export function scrubText(value, max = 500) {
  if (value === null || value === undefined) return undefined;
  const text = String(value)
    .replace(EMAIL_RE, "[email]")
    .replace(LONG_DIGITS_RE, "[angka]")
    .replace(/[\t\r\f\v]+/g, " ");   // karakter kontrol lain dibuang server (services/client_errors.py)
  return text.length > max ? `${text.slice(0, max - 1)}…` : text;
}

function firstLines(value, n) {
  if (!value) return undefined;
  return String(value).split("\n").map((l) => l.trim()).filter(Boolean).slice(0, n).join("\n");
}

/** Reset pembatas (dipakai tes). */
export function _resetReporter() {
  sentAt = [];
  recent.clear();
}

/**
 * Kirim satu laporan (fire-and-forget). Mengembalikan true bila dikirim, false bila ditahan pembatas / tidak ada fetch.
 * @param {{errorRef?: string, scope?: string, source?: string, message?: string, stack?: string, componentStack?: string}} report
 */
export function reportClientError(report = {}) {
  try {
    if (typeof window === "undefined" || typeof fetch !== "function") return false;
    const now = Date.now();
    sentAt = sentAt.filter((t) => now - t < WINDOW_MS);
    const message = scrubText(report.message || "Unknown error", 500);
    const scope = scrubText(report.scope || "unknown", 64);
    const key = `${scope}|${message}`;
    const last = recent.get(key);
    if (last && now - last < WINDOW_MS) return false;
    if (sentAt.length >= MAX_PER_WINDOW) return false;
    sentAt.push(now);
    recent.set(key, now);
    if (recent.size > 50) recent.delete(recent.keys().next().value);

    const body = {
      error_ref: scrubText(report.errorRef, 64),
      scope,
      source: scrubText(report.source || "boundary", 32),
      message,
      stack: scrubText(firstLines(report.stack, 5), 1500),
      component_stack: scrubText(firstLines(report.componentStack, 5), 1000),
      path: window.location?.pathname || "/",
      timestamp: new Date().toISOString(),
    };
    const base = (process.env.REACT_APP_BACKEND_URL || "").replace(/\/+$/, "");
    fetch(`${base}/api/errors/client`, {
      method: "POST",
      credentials: "same-origin",
      keepalive: true,
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    }).catch(() => {});
    return true;
  } catch (_) {
    return false;
  }
}
