/**
 * unifiedNav.js — Unified Information Architecture (IA v3, 2026-07).
 *
 * Menggantikan alur "Pilih Portal" dengan SATU sidebar yang memuat semua modul
 * (mengikuti pola hub-and-zone: Kerja Saya · Modul · Alat).
 *
 * PENTING: Ini hanya lapisan presentasi. Route, permission (RBAC), navigationSchema
 * per-portal, dan tourMap TIDAK berubah — semua path yang dirender di sini adalah
 * path yang sama persis dengan sebelumnya, sehingga tour tetap valid.
 */
import { Home, Inbox, Settings, ClipboardList, LayoutDashboard, Globe } from "lucide-react";
import { PORTALS, visiblePortalsFor } from "@/lib/portals";
import { getPortalSections } from "@/lib/navigationSchema";
import { ROUTE_PERMS } from "@/lib/routePerms.generated";

/** Zona sidebar — urutan tetap (audit 30 Nov §2.2: menu per fungsi kerja, bukan per portal). */
export const NAV_ZONES = [
  { id: "kerja", label: "Kerja Saya" },
  { id: "operasional", label: "Operasional" },
  { id: "manajemen", label: "Manajemen" },
  { id: "pengaturan", label: "Pengaturan" },
];

/** Seksi Admin yang tampil sebagai grup "Website" (CMS, SEO, Loyalty). */
const WEBSITE_SECTIONS = new Set(["cms", "seo", "loyalty-admin"]);

/**
 * Grup sidebar = fungsi kerja. Satu grup memuat seksi dari satu atau beberapa portal (Owner + Executive →
 * "Eksekutif"; Admin dipecah menjadi Admin & Website). Route, guard & tour TIDAK berubah — hanya penyajian.
 * `parts`: [{ portal, only?: Set<sectionId>, exclude?: Set<sectionId> }]. Portal "ai" tidak punya grup:
 * Asisten AI ada di Beranda + Admin › Asisten AI & Data (audit 30 Nov F1).
 */
export const NAV_GROUPS = [
  { id: "outlet", zone: "operasional", name: "Outlet", parts: [{ portal: "outlet" }] },
  { id: "procurement", zone: "operasional", name: "Pembelian", parts: [{ portal: "procurement" }] },
  { id: "inventory", zone: "operasional", name: "Persediaan", parts: [{ portal: "inventory" }] },
  { id: "finance", zone: "operasional", name: "Keuangan", parts: [{ portal: "finance" }] },
  { id: "hr", zone: "operasional", name: "SDM", parts: [{ portal: "hr" }] },
  { id: "executive", zone: "manajemen", name: "Eksekutif", icon: LayoutDashboard, parts: [{ portal: "executive" }, { portal: "owner" }] },
  { id: "reports", zone: "manajemen", name: "Laporan", parts: [{ portal: "reports" }] },
  { id: "admin", zone: "pengaturan", name: "Admin", icon: Settings, parts: [{ portal: "admin", exclude: WEBSITE_SECTIONS }] },
  { id: "website", zone: "pengaturan", name: "Website", icon: Globe, path: "/admin/cms/brands", parts: [{ portal: "admin", only: WEBSITE_SECTIONS }] },
];

/** Halaman awal grup (breadcrumb): `path` eksplisit atau path portal pertama. */
export function groupPath(g) {
  return g.path || PORTALS.find((p) => p.id === g.parts[0].portal)?.path || null;
}

/** Grup sidebar tempat seksi `sectionId` dari portal `portalId` ditampilkan. */
export function navGroupOf(portalId, sectionId) {
  return NAV_GROUPS.find((g) => g.parts.some((pt) => pt.portal === portalId
    && (!pt.only || pt.only.has(sectionId)) && !(pt.exclude && pt.exclude.has(sectionId)))) || null;
}

/** Returns true if `perms` grants access to `reqPerm` (sama dengan Sidebar lama). */
export function hasPerm(perms, reqPerm) {
  if (!reqPerm) return true;
  if (perms.includes("*")) return true;
  return perms.some((p) => p === reqPerm || p.startsWith(reqPerm + "."));
}

/** Kunci favorit yang unik lintas portal. */
export const favKeyOf = (portalId, item) => `${portalId}:${item.path}`;

/**
 * Path default "Beranda" untuk user:
 *  1. modul terakhir yang dikunjungi (jika masih boleh diakses & preferensi tidak dimatikan)
 *  2. modul pertama yang boleh diakses (urutan PORTALS)
 */
export function defaultHomePath(user) {
  const portals = visiblePortalsFor(user);
  if (!portals.length) return null;
  const remember = localStorage.getItem("aurora_remember_last_portal") !== "false";
  // Per-user key (fallback ke key legacy) — agar user berbeda di browser yang sama
  // tidak saling "mewarisi" modul terakhir.
  const lastId = localStorage.getItem(lastPortalKey(user));
  if (remember && lastId) {
    const last = portals.find((p) => p.id === lastId);
    if (last) return last.path;
  }
  return portals[0].path;
}

export const lastPortalKey = (user) => `aurora_last_portal_${user?.email || "anon"}`;

/** Izin guard route untuk sebuah path menu (lib/routePerms.generated.js; "/x/*" = prefix). null = tanpa guard. */
export function routeNeed(path) {
  const clean = String(path || "").split(/[?#]/)[0].replace(/\/$/, "") || "/";
  if (ROUTE_PERMS[clean]) return ROUTE_PERMS[clean];
  // pola ":param" (mis. /admin/master/:entity) dulu, lalu prefix "/x/*" terpanjang
  const param = Object.keys(ROUTE_PERMS).find((k) => k.includes(":") && !k.endsWith("/*")
    && new RegExp(`^${k.replace(/:[^/]+/g, "[^/]+")}$`).test(clean));
  if (param) return ROUTE_PERMS[param];
  let best = null;
  Object.keys(ROUTE_PERMS).forEach((k) => {
    if (!k.endsWith("/*")) return;
    const base = k.slice(0, -2);
    if ((clean === base || clean.startsWith(base + "/")) && (!best || k.length > best.length)) best = k;
  });
  return best ? ROUTE_PERMS[best] : null;
}

/** True bila guard route `path` meloloskan user — untuk tautan/kartu di halaman (sama dengan aturan menu). */
export function canOpenPath(user, path) {
  const need = routeNeed(path);
  return !need || need.some((n) => hasPerm((user && user.permissions) || [], n));
}

/** Item menu hanya tampil bila guard route-nya akan meloloskan user (tidak ada menu yang berujung /no-access). */
export function itemVisible(perms, item) {
  const need = routeNeed(item.path);
  return !need || need.some((n) => hasPerm(perms, n));
}

/**
 * Bangun pohon navigasi terpadu.
 * Output: array entri bertipe `zone` | `link` | `group`.
 *   group = { type, id, name, icon, path, sections: [{ id, name, icon, items:[{id,name,path,badge}] }] }
 */
export function buildUnifiedNav(user) {
  if (!user) return [];
  const perms = user.permissions || [];
  const visible = new Set(visiblePortalsFor(user).map((p) => p.id));
  const out = [];

  // ── Zona: Kerja Saya ─────────────────────────────────────────────────────
  out.push({ type: "zone", id: "zone-kerja", label: "Kerja Saya" });
  out.push({ type: "link", id: "home", name: "Beranda", icon: Home, path: "/erp", matchPaths: [] });
  out.push({ type: "link", id: "approval-inbox", name: "Pusat Persetujuan", icon: Inbox, path: "/my-approvals" });
  out.push({ type: "link", id: "my-requests", name: "Pengajuan Saya", icon: ClipboardList, path: "/me" });

  NAV_ZONES.filter((z) => z.id !== "kerja").forEach((zone) => {
    const groups = NAV_GROUPS.filter((g) => g.zone === zone.id)
      .map((g) => navGroup(g, perms, visible))
      .filter(Boolean);
    if (!groups.length) return;
    out.push({ type: "zone", id: `zone-${zone.id}`, label: zone.label });
    out.push(...groups);
  });

  return out;
}

function navGroup(group, perms, visible) {
  const portals = group.parts.filter((pt) => visible.has(pt.portal));
  if (!portals.length) return null;
  const sections = portals.flatMap((pt) => getPortalSections(pt.portal)
    .filter((s) => (!pt.only || pt.only.has(s.id)) && !(pt.exclude && pt.exclude.has(s.id)))
    .filter((s) => hasPerm(perms, s.reqPerm))
    .map((s) => ({ ...s, items: s.items.filter((i) => itemVisible(perms, i)) }))
    .filter((s) => s.items.length > 0));
  const items = sections.flatMap((s) => s.items);
  if (!items.length) return null;
  const first = PORTALS.find((p) => p.id === portals[0].portal);
  const icon = group.icon || first?.icon;
  // Grup dengan satu halaman (mis. Laporan) → link langsung, bukan grup berisi satu item bernama sama.
  if (items.length === 1) {
    return { type: "link", id: group.id, portalId: group.id, name: group.name, icon, path: items[0].path };
  }
  return { type: "group", id: group.id, name: group.name, icon, path: items[0].path, sections };
}

/** Semua leaf item (untuk favorit & pencarian) → { key, portalId, portalName, ...item } */
export function flattenNavItems(user) {
  const idx = {};
  buildUnifiedNav(user).forEach((entry) => {
    if (entry.type !== "group") return;
    entry.sections.forEach((section) => {
      section.items.forEach((item) => {
        const key = favKeyOf(entry.id, item);
        idx[key] = { key, portalId: entry.id, portalName: entry.name, sectionName: section.name, icon: section.icon, ...item };
      });
    });
  });
  return idx;
}

/**
 * Konteks lokasi untuk breadcrumb TopNav & item aktif sidebar:
 * { portal, section, item, match } — `match` = "exact" | "alias" | "prefix".
 *  - exact : path sama persis dengan item
 *  - alias : path termasuk `matchPaths` item (sub-halaman/tab sebuah hub)
 *  - prefix: halaman detail di bawah path item (mis. /procurement/pr/123)
 * Dipilih kecocokan terpanjang sehingga hanya SATU item yang aktif.
 */
export function resolveNavContext(pathname) {
  const under = (p) => pathname === p || pathname.startsWith(p + "/");
  if (pathname === "/erp" || pathname === "/erp/") {
    return { portal: null, section: null, item: { name: "Beranda", path: "/erp" }, match: "exact" };
  }
  const portal = PORTALS.find((p) => under(p.path));
  if (!portal) {
    if (pathname === "/my-approvals" || pathname === "/approvals") {
      return { portal: null, section: null, item: { name: "Pusat Persetujuan", path: pathname }, match: "exact" };
    }
    if (pathname === "/me") {
      return { portal: null, section: null, item: { name: "Pengajuan Saya", path: "/me" }, match: "exact" };
    }
    if (pathname === "/account/security") {
      return { portal: null, section: null, item: { name: "Keamanan Akun", path: pathname }, match: "exact" };
    }
    return { portal: null, section: null, item: null, match: null };
  }
  const own = matchInPortal(portal, pathname, under);
  // Item boleh tinggal di grup portal lain (mis. /ai/settings di Admin › Asisten AI & Data, /admin/master/items di
  // Persediaan). Urutan: persis di portal sendiri > persis di portal lain > alias sendiri > alias lain > prefix.
  let best = own;
  if (own.match !== "exact") {
    const others = PORTALS.filter((p) => p.id !== portal.id).map((p) => matchInPortal(p, pathname, under));
    best = others.find((o) => o.match === "exact")
      || (own.match === "alias" ? own : others.find((o) => o.match === "alias"))
      || own;
  }
  return toGroupContext(best);
}

/** `portal` pada konteks = grup sidebar (Eksekutif, Website, …) — dipakai breadcrumb & sorotan menu. */
function toGroupContext(ctx) {
  if (!ctx.portal) return ctx;
  const g = navGroupOf(ctx.portal.id, ctx.section?.id);
  const portal = g ? { id: g.id, name: g.name, path: groupPath(g) } : ctx.portal;
  return { ...ctx, portal, portalId: ctx.portal.id };
}

function matchInPortal(portal, pathname, under) {
  const sections = getPortalSections(portal.id);
  let best = null;
  const offer = (section, item, score, match) => {
    if (!best || score > best.score) best = { section, item, score, match };
  };
  sections.forEach((section) => {
    section.items.forEach((item) => {
      if (pathname === item.path) offer(section, item, 10000, "exact");
      (item.matchPaths || []).forEach((mp) => {
        if (under(mp)) offer(section, item, 5000 + mp.length, "alias");
      });
      if (item.path !== portal.path && pathname.startsWith(item.path + "/")) {
        offer(section, item, item.path.length, "prefix");
      }
    });
  });
  return { portal, section: best?.section || null, item: best?.item || null, match: best?.match || null };
}
