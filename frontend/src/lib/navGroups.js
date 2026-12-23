/**
 * navGroups.js — zona & grup sidebar (fungsi kerja), dipisah dari unifiedNav.js agar bisa dibaca tanpa alias impor
 * (scripts/gen_ai_guide.py memakai ini untuk nama modul di pengetahuan AI Pemandu).
 *
 * Grup sidebar = fungsi kerja. Satu grup memuat seksi dari satu atau beberapa portal. Route, guard & tour TIDAK
 * berubah — hanya penyajian (halaman tetap di URL portal asalnya, mis. /finance/budget-hub tampil di grup Anggaran).
 *
 * `parts`: [{ portal, only?: Set<sectionId>, exclude?: Set<sectionId>, borrowed?: true }]
 *   - Seksi ber-id sama dari part berikutnya DIGABUNG ke seksi yang sudah ada (mis. Ringkasan Reservasi Eksekutif masuk
 *     seksi Outlet › CRM & Reservasi).
 *   - `borrowed`: seksi titipan dari modul lain. Bila pengguna hanya melihat item titipan dan grup tinggal satu
 *     halaman, tautan memakai nama halaman (bukan nama modul yang tidak bisa ia buka).
 * Portal "ai" tidak punya grup: Asisten AI ada di Beranda + Admin › Asisten AI & Data (audit 30 Nov F1).
 *
 * Audit IA 30 Nov (docs/audit/AUDIT_IA_AI_FIRST_UI_2026-11-30.md §2.2), satu konsep satu tempat:
 *   IA-5  Anggaran   → Manajemen › Anggaran (Budget per COA Finance + Budget Outlet Eksekutif); Outlet › Budget Toko
 *                      hanya tampilan budget toko aktif (konteks TopNav).
 *   IA-6  Laporan    → Manajemen › Laporan (Report Center + Laporan Keuangan).
 *   IA-7  Reservasi  → Outlet › CRM & Reservasi (+ Ringkasan Reservasi lintas toko).
 *   IA-11 Compensation → Voucher & FOC ke Outlet, LB Fund ke Keuangan; SDM › Compensation = gaji, insentif, kasbon,
 *                      service charge.
 */
import { LayoutDashboard, Settings, Globe, PiggyBank } from "lucide-react";

/** Zona sidebar — urutan tetap (audit 30 Nov §2.2: menu per fungsi kerja, bukan per portal). */
export const NAV_ZONES = [
  { id: "kerja", label: "Kerja Saya" },
  { id: "operasional", label: "Operasional" },
  { id: "manajemen", label: "Manajemen" },
  { id: "pengaturan", label: "Pengaturan" },
];

/** Seksi Admin yang tampil sebagai grup "Website" (CMS, SEO, Loyalty). */
const WEBSITE_SECTIONS = new Set(["cms", "seo", "loyalty-admin"]);
/** IA-5: seksi anggaran dari Keuangan & Eksekutif. */
const FINANCE_BUDGET = new Set(["budget"]);
const EXEC_BUDGET = new Set(["outlet-budget"]);
/** IA-6: Laporan Keuangan (Finance) tampil di grup Laporan. */
const FINANCE_REPORTS = new Set(["reports"]);
/** IA-7: Ringkasan Reservasi (Eksekutif) digabung ke Outlet › CRM & Reservasi. */
const EXEC_RESERVATIONS = new Set(["crm-hub"]);
/** IA-11: halaman Compensation lama yang pindah modul. */
const HR_TO_OUTLET = new Set(["voucher-foc"]);
const HR_TO_FINANCE = new Set(["lb-fund"]);

export const NAV_GROUPS = [
  { id: "outlet", zone: "operasional", name: "Outlet", parts: [
    { portal: "outlet" },
    { portal: "executive", only: EXEC_RESERVATIONS, borrowed: true },
    { portal: "hr", only: HR_TO_OUTLET, borrowed: true },
  ] },
  { id: "procurement", zone: "operasional", name: "Pembelian", parts: [{ portal: "procurement" }] },
  { id: "inventory", zone: "operasional", name: "Persediaan", parts: [{ portal: "inventory" }] },
  { id: "finance", zone: "operasional", name: "Keuangan", parts: [
    { portal: "finance", exclude: new Set([...FINANCE_BUDGET, ...FINANCE_REPORTS]) },
    { portal: "hr", only: HR_TO_FINANCE, borrowed: true },
  ] },
  { id: "hr", zone: "operasional", name: "SDM", parts: [{ portal: "hr", exclude: new Set([...HR_TO_OUTLET, ...HR_TO_FINANCE]) }] },
  { id: "executive", zone: "manajemen", name: "Eksekutif", icon: LayoutDashboard, parts: [
    { portal: "executive", exclude: new Set([...EXEC_BUDGET, ...EXEC_RESERVATIONS]) },
    { portal: "owner" },
  ] },
  { id: "budget", zone: "manajemen", name: "Anggaran", icon: PiggyBank, path: "/finance/budget-hub", parts: [
    { portal: "finance", only: FINANCE_BUDGET },
    { portal: "executive", only: EXEC_BUDGET },
  ] },
  { id: "reports", zone: "manajemen", name: "Laporan", parts: [
    { portal: "reports" },
    { portal: "finance", only: FINANCE_REPORTS },
  ] },
  { id: "admin", zone: "pengaturan", name: "Admin", icon: Settings, parts: [{ portal: "admin", exclude: WEBSITE_SECTIONS }] },
  { id: "website", zone: "pengaturan", name: "Website", icon: Globe, path: "/admin/cms/brands", parts: [
    { portal: "admin", only: WEBSITE_SECTIONS, byItem: true },
  ] },
];

/** True bila seksi `sectionId` dari part ini ikut grup. */
export function partHas(pt, sectionId) {
  return (!pt.only || pt.only.has(sectionId)) && !(pt.exclude && pt.exclude.has(sectionId));
}

/** Seksi yang tampil mengikuti izin halamannya walau menu portal asalnya tidak tampil (sidebar & pencarian global). */
export const isStandalone = (pt) => Boolean(pt.byItem || pt.borrowed);

/** Grup sidebar tempat seksi `sectionId` dari portal `portalId` ditampilkan. */
export function navGroupOf(portalId, sectionId) {
  return NAV_GROUPS.find((g) => g.parts.some((pt) => pt.portal === portalId && partHas(pt, sectionId))) || null;
}
