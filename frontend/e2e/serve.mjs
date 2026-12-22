// Server statis kecil untuk E2E: menyajikan build produksi (frontend/build) dengan fallback SPA (index.html).
// Tanpa dependensi. /api/* tidak pernah sampai ke sini (dipalsukan page.route di tes) → 404 JSON bila bocor.
import { createReadStream, existsSync, statSync } from "node:fs";
import { createServer } from "node:http";
import { extname, join, normalize, resolve } from "node:path";
import { fileURLToPath } from "node:url";

const ROOT = resolve(fileURLToPath(new URL("../build", import.meta.url)));
const PORT = Number(process.env.E2E_PORT || 4173);
const TYPES = {
  ".html": "text/html; charset=utf-8", ".js": "application/javascript", ".css": "text/css", ".json": "application/json",
  ".svg": "image/svg+xml", ".png": "image/png", ".jpg": "image/jpeg", ".ico": "image/x-icon", ".webp": "image/webp",
  ".woff2": "font/woff2", ".woff": "font/woff", ".txt": "text/plain", ".webmanifest": "application/manifest+json",
};

if (!existsSync(join(ROOT, "index.html"))) {
  console.error(`build/index.html tidak ada — jalankan "yarn build" dulu (${ROOT})`);
  process.exit(1);
}

createServer((req, res) => {
  const url = new URL(req.url, "http://localhost");
  if (url.pathname.startsWith("/api/")) {
    res.writeHead(404, { "Content-Type": "application/json" });
    res.end(JSON.stringify({ success: false, errors: [{ code: "E2E_UNMOCKED", message: `tidak dipalsukan: ${url.pathname}` }] }));
    return;
  }
  let file = normalize(join(ROOT, decodeURIComponent(url.pathname)));
  if (!file.startsWith(ROOT) || !existsSync(file) || statSync(file).isDirectory()) file = join(ROOT, "index.html");
  res.writeHead(200, { "Content-Type": TYPES[extname(file)] || "application/octet-stream" });
  createReadStream(file).pipe(res);
}).listen(PORT, "127.0.0.1", () => console.log(`E2E: build disajikan di http://127.0.0.1:${PORT}`));
