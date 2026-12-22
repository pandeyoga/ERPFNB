#!/usr/bin/env node
// Batas ukuran bundle frontend (gzip) — dijalankan job CI "Frontend (build)" setelah `yarn build`. Tanpa dependensi
// (gzip lewat zlib Node, level 9 = angka "File sizes after gzip" CRA; kB = 1000 byte).
//
//   node scripts/check_bundle_size.mjs                     # dari root; build di frontend/build
//   yarn bundle:size                                       # dari frontend/ (CI, = node ../scripts/check_bundle_size.mjs)
//   node scripts/check_bundle_size.mjs --build <dir> --json
//   node scripts/check_bundle_size.mjs --explain main      # isi main.js per paket/folder (butuh source map:
//                                                          #   cd frontend && GENERATE_SOURCEMAP=true yarn build)
//   node scripts/check_bundle_size.mjs --explain 3685      # sama, untuk chunk lain (awalan nama berkas di static/js)
//
// Yang dijaga:
//   main      — static/js/main.*.js: provider, guard & host global saja (frontend/src/App.js). Halaman, kerangka ERP
//               (AppShell + tour), Login & Loyalty dimuat lazy saat rutenya dibuka.
//   initial   — total JS yang dimuat index.html sebelum aplikasi bisa tampil (entrypoints asset-manifest + <script>
//               di index.html). Mencegah "mengecilkan main" dengan memecahnya menjadi chunk awal lain.
//   routes    — total JS yang benar-benar diunduh saat membuka rute itu di Chromium (API palsu); diperiksa E2E
//               frontend/e2e/bundle.spec.mjs (job "E2E (Playwright)"), angkanya di sini agar satu tempat.
//
// MENAIKKAN AMBANG = keputusan sadar, bukan cara meloloskan CI:
//   1. Cari dulu penyebabnya: `--explain main` (atau chunk rute). Pustaka berat (recharts, jspdf, html2canvas, tiptap,
//      leaflet, …) dimuat saat dipakai: `lazyWithRetry(() => import(...))` + <Suspense> lokal (contoh
//      components/ai/LazyChartBlock.jsx) atau `await import("…")` di handler (ekspor PDF). Jangan impor halaman/portal
//      secara statis dari App.js atau dari komponen kerangka (TopNav, AppShell).
//   2. Bila pertumbuhan memang perlu: ubah angka di BUDGETS di bawah DALAM PR yang sama, tulis di deskripsi PR apa
//      yang bertambah (keluaran --explain sebelum/sesudah) dan mengapa tidak bisa lazy. Ambang = ukuran baru + ±10 %.
//   3. Bila ukuran turun jauh (> 10 %), turunkan ambangnya juga agar penghematan tidak hilang diam-diam.
import { gzipSync } from "node:zlib";
import { existsSync, readFileSync, readdirSync } from "node:fs";
import { dirname, join, resolve } from "node:path";
import { fileURLToPath, pathToFileURL } from "node:url";

const KB = 1000;

/** Ambang gzip (byte) = ukuran 2026-12-22 (setelah lazy-load kerangka ERP) + ±10 %: main 175,1 kB (sebelumnya
 *  728,9 kB); JS awal 175,1 kB (= main); /login 182,8 kB; /erp 420,6 kB (sebelumnya ±729 kB). */
export const BUDGETS = Object.freeze({
  main: 193 * KB,
  initial: 193 * KB,
  routes: Object.freeze({
    "/login": 202 * KB,
    "/erp": 465 * KB,
  }),
});

export const DEFAULT_BUILD = resolve(dirname(fileURLToPath(import.meta.url)), "..", "frontend", "build");

const sizeCache = new Map();
/** Ukuran gzip (level 9) berkas di build; `rel` boleh diawali "/" (path URL). */
export function gzipSize(buildDir, rel) {
  const file = join(buildDir, rel.replace(/^\/+/, ""));
  if (!sizeCache.has(file)) sizeCache.set(file, gzipSync(readFileSync(file), { level: 9 }).length);
  return sizeCache.get(file);
}

export const fmtKb = (n) => `${(n / KB).toFixed(1)} kB`;

/** Berkas JS build: main, JS awal (entrypoints + <script src> index.html), semua chunk. Path relatif build. */
export function readBuild(buildDir = DEFAULT_BUILD) {
  const manifestPath = join(buildDir, "asset-manifest.json");
  if (!existsSync(manifestPath)) throw new Error(`${manifestPath} tidak ada — jalankan "yarn build" dulu`);
  const manifest = JSON.parse(readFileSync(manifestPath, "utf8"));
  const main = (manifest.files?.["main.js"] || "").replace(/^\/+/, "");
  if (!main) throw new Error("asset-manifest.json tanpa files[\"main.js\"]");
  const initial = new Set((manifest.entrypoints || []).filter((f) => f.endsWith(".js")).map((f) => f.replace(/^\/+/, "")));
  const html = readFileSync(join(buildDir, "index.html"), "utf8");
  for (const m of html.matchAll(/<script\b[^>]*\bsrc="([^"]+\.js)"/g)) {
    if (!/^(https?:)?\/\//.test(m[1])) initial.add(m[1].replace(/^\/+/, ""));
  }
  initial.add(main);
  const jsDir = join(buildDir, "static", "js");
  const all = readdirSync(jsDir).filter((f) => f.endsWith(".js")).map((f) => `static/js/${f}`);
  return { main, initial: [...initial], all };
}

// ---------- --explain: atribusi byte hasil minify per sumber dari source map (dekoder VLQ kecil) ----------
const B64 = Object.fromEntries([..."ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/"].map((c, i) => [c, i]));
function decodeVlq(seg) {
  const out = [];
  let shift = 0;
  let value = 0;
  for (const ch of seg) {
    const d = B64[ch];
    value += (d & 31) << shift;
    if (d & 32) { shift += 5; continue; }
    out.push(value & 1 ? -(value >>> 1) : value >>> 1);
    shift = 0; value = 0;
  }
  return out;
}

function groupOf(src) {
  const nm = src.lastIndexOf("node_modules/");
  if (nm >= 0) {
    const p = src.slice(nm + 13).split("/");
    return `npm:${p[0].startsWith("@") ? `${p[0]}/${p[1]}` : p[0]}`;
  }
  const s = src.replace(/^.*?\bsrc\//, "src/").split("/");
  return s.slice(0, Math.min(s.length, 3)).join("/");
}

export function explain(buildDir, rel, top = 25) {
  const file = join(buildDir, rel);
  if (!existsSync(`${file}.map`)) {
    throw new Error(`${rel}.map tidak ada — build ulang dengan GENERATE_SOURCEMAP=true (cd frontend && GENERATE_SOURCEMAP=true yarn build)`);
  }
  const code = readFileSync(file, "utf8").split("\n");
  const map = JSON.parse(readFileSync(`${file}.map`, "utf8"));
  const bytes = new Map();
  let src = 0;
  map.mappings.split(";").forEach((line, li) => {
    const lineLen = (code[li] || "").length;
    let col = 0;
    const segs = line ? line.split(",").map(decodeVlq) : [];
    segs.forEach((seg, i) => {
      col += seg[0];
      if (seg.length > 1) src += seg[1];
      const end = i + 1 < segs.length ? col + segs[i + 1][0] : lineLen;
      const key = seg.length > 1 ? groupOf(map.sources[src] || "?") : "(tanpa sumber)";
      bytes.set(key, (bytes.get(key) || 0) + Math.max(0, end - col));
    });
  });
  const total = [...bytes.values()].reduce((a, b) => a + b, 0) || 1;
  const gz = gzipSize(buildDir, rel);
  console.log(`${rel}: ${fmtKb(gz)} gzip; minify ${fmtKb(total)} — perkiraan gzip per kelompok (proporsional):`);
  [...bytes.entries()].sort((a, b) => b[1] - a[1]).slice(0, top).forEach(([k, v]) => {
    console.log(`  ${fmtKb((v / total) * gz).padStart(10)}  ${k}`);
  });
}

function main(argv) {
  const arg = (name) => { const i = argv.indexOf(name); return i >= 0 ? argv[i + 1] : undefined; };
  const buildDir = resolve(arg("--build") || DEFAULT_BUILD);
  const build = readBuild(buildDir);
  const target = arg("--explain");
  if (target) {
    const rel = target === "main" ? build.main : build.all.find((f) => f.startsWith(`static/js/${target}`));
    if (!rel) throw new Error(`chunk "${target}" tidak ditemukan di ${buildDir}/static/js`);
    explain(buildDir, rel);
    return 0;
  }
  const mainSize = gzipSize(buildDir, build.main);
  const initialSize = build.initial.reduce((a, f) => a + gzipSize(buildDir, f), 0);
  const chunks = build.all.filter((f) => !build.initial.includes(f)).map((f) => [f, gzipSize(buildDir, f)]).sort((a, b) => b[1] - a[1]);
  const totalSize = chunks.reduce((a, [, s]) => a + s, 0) + initialSize;
  const checks = [
    ["main", build.main, mainSize, BUDGETS.main],
    ["JS awal", build.initial.join(" + "), initialSize, BUDGETS.initial],
  ];
  if (argv.includes("--json")) {
    console.log(JSON.stringify({ main: mainSize, initial: initialSize, total: totalSize, budgets: BUDGETS,
      chunks: Object.fromEntries(chunks.slice(0, 10)) }, null, 2));
  } else {
    console.log("Ukuran bundle (gzip):");
    for (const [label, what, size, budget] of checks) {
      console.log(`  ${label.padEnd(8)} ${fmtKb(size).padStart(10)}  / ambang ${fmtKb(budget).padStart(9)}  ${size > budget ? "MELEBIHI" : "ok"}  (${what})`);
    }
    console.log(`  chunk lazy terbesar: ${chunks.slice(0, 5).map(([f, s]) => `${f.replace("static/js/", "")} ${fmtKb(s)}`).join(", ")}`);
    console.log(`  total JS ${fmtKb(totalSize)} dalam ${build.all.length} berkas`);
  }
  const over = checks.filter(([, , size, budget]) => size > budget);
  for (const [label, , size, budget] of over) {
    console.error(`::error::Bundle ${label} ${fmtKb(size)} melebihi ambang ${fmtKb(budget)} — lihat komentar kepala `
      + "scripts/check_bundle_size.mjs (lazy-load dulu; menaikkan ambang = keputusan sadar di PR).");
  }
  return over.length ? 1 : 0;
}

if (process.argv[1] && import.meta.url === pathToFileURL(resolve(process.argv[1])).href) {
  try {
    process.exitCode = main(process.argv.slice(2));
  } catch (e) {
    console.error(`::error::${e.message}`);
    process.exitCode = 2;
  }
}
