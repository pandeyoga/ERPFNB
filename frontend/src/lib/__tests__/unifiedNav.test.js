/** IA satu konsep satu tempat (audit IA 30 Nov: IA-5 Anggaran, IA-6 Laporan, IA-7 Reservasi, IA-11 Compensation):
 *  grup sidebar, nama tautan titipan, crumb hanya bertaut bila guard route + guard portal lolos. Izin peran diambil
 *  dari peran bawaan (backend/seed/seed_demo.py + services/rbac_sync.py GRANTS), dipersingkat ke yang relevan. */
import { approvalDocPath, buildUnifiedNav, canOpenPath, resolveNavContext } from "@/lib/unifiedNav";

const SUPER = { permissions: ["*"] };
const FINANCE_MANAGER = { permissions: [
  "finance.ap.read", "finance.journal_entry.read", "finance.budget.read", "finance.budget.update",
  "finance.report.profit_loss", "finance.report.balance_sheet", "finance.asset.read",
] };
const GM = { permissions: ["executive.dashboard.read", "executive.view", "outlet_budget.read", "outlet_budget.monitor",
  "reservations.reports", "finance.report.profit_loss"] };
const HR_OFFICER = { permissions: ["hr.advance.read", "hr.voucher.issue", "hr.foc.create", "hr.lb_fund.read", "hr.read"] };
const OUTLET_MANAGER = { permissions: ["outlet.daily_sales.read", "outlet_budget.read", "reservations.read", "crm.view"] };

const group = (user, id) => buildUnifiedNav(user).find((e) => e.id === id);
const paths = (entry) => (entry?.type === "group" ? entry.sections.flatMap((s) => s.items.map((i) => i.path))
  : entry ? [entry.path] : []);

describe("IA-5 Anggaran satu pintu", () => {
  test("Budget per COA & Budget Outlet di grup Anggaran (Manajemen), tidak di Keuangan/Eksekutif", () => {
    expect(paths(group(SUPER, "budget"))).toEqual(expect.arrayContaining([
      "/finance/budget-hub", "/executive/outlet-budgets", "/executive/budget-monitor",
      "/executive/budget-approvals", "/executive/budget-increase-requests",
    ]));
    expect(paths(group(SUPER, "finance"))).not.toContain("/finance/budget-hub");
    expect(paths(group(SUPER, "executive")).some((p) => p.includes("budget"))).toBe(false);
    // Outlet hanya tampilan budget toko aktif
    expect(paths(group(SUPER, "outlet"))).toContain("/outlet/budget");
  });

  test("Finance tanpa akses Eksekutif tetap melihat Anggaran (tautan langsung)", () => {
    const b = group(FINANCE_MANAGER, "budget");
    expect(b).toMatchObject({ type: "link", name: "Anggaran", path: "/finance/budget-hub" });
  });

  test("breadcrumb budget: Anggaran › Budget per COA", () => {
    const ctx = resolveNavContext("/finance/budget-hub");
    expect(ctx.portal.name).toBe("Anggaran");
    expect(ctx.item.name).toBe("Budget per COA");
    expect(resolveNavContext("/executive/budget-monitor").portal.name).toBe("Anggaran");
  });
});

describe("IA-6 Laporan satu pintu", () => {
  test("Report Center + Laporan Keuangan di grup Laporan, tidak di Keuangan", () => {
    expect(paths(group(SUPER, "reports"))).toEqual(["/reports", "/finance/reports"]);
    expect(paths(group(SUPER, "finance"))).not.toContain("/finance/reports");
    expect(resolveNavContext("/finance/reports").portal.name).toBe("Laporan");
  });
});

describe("IA-7 Reservasi satu tempat", () => {
  test("Ringkasan Reservasi digabung ke Outlet › CRM & Reservasi", () => {
    const outlet = group(SUPER, "outlet");
    const crm = outlet.sections.find((s) => s.id === "crm-hub");
    expect(crm.name).toBe("CRM & Reservasi");
    expect(crm.items.map((i) => i.path)).toEqual(["/outlet/crm", "/outlet/site-messages", "/executive/reservations"]);
    expect(paths(group(SUPER, "executive"))).not.toContain("/executive/reservations");
    expect(resolveNavContext("/executive/reservations").portal.name).toBe("Outlet");
  });

  test("GM (tanpa portal Outlet) melihat tautan bernama halaman, bukan 'Outlet'", () => {
    expect(group(GM, "outlet")).toMatchObject({ type: "link", name: "Ringkasan Reservasi", path: "/executive/reservations" });
  });

  test("Outlet manager: CRM & Reservasi tanpa ringkasan eksekutif", () => {
    expect(paths(group(OUTLET_MANAGER, "outlet"))).toContain("/outlet/crm");
    expect(paths(group(OUTLET_MANAGER, "outlet"))).not.toContain("/executive/reservations");
  });
});

describe("IA-11 Compensation", () => {
  test("Voucher & FOC di Outlet, LB Fund di Keuangan, tidak lagi di SDM", () => {
    expect(paths(group(SUPER, "outlet"))).toEqual(expect.arrayContaining(["/hr/voucher", "/hr/foc"]));
    expect(paths(group(SUPER, "finance"))).toContain("/hr/lb-fund");
    const hr = paths(group(SUPER, "hr"));
    expect(hr).toContain("/hr/compensation");
    ["/hr/voucher", "/hr/foc", "/hr/lb-fund"].forEach((p) => expect(hr).not.toContain(p));
  });

  test("staf HR: LB Fund tampil sebagai tautan 'LB Fund', crumb Keuangan tidak bertaut", () => {
    expect(group(HR_OFFICER, "finance")).toMatchObject({ type: "link", name: "LB Fund", path: "/hr/lb-fund" });
    expect(resolveNavContext("/hr/lb-fund").portal).toMatchObject({ name: "Keuangan", path: "/finance" });
    expect(canOpenPath(HR_OFFICER, "/finance")).toBe(false);
    expect(canOpenPath(HR_OFFICER, "/hr/lb-fund")).toBe(true);
  });
});

describe("canOpenPath memeriksa guard portal", () => {
  test("guard portal App.js ikut dihitung", () => {
    expect(canOpenPath(FINANCE_MANAGER, "/finance")).toBe(true);
    expect(canOpenPath(FINANCE_MANAGER, "/executive")).toBe(false);
    expect(canOpenPath(FINANCE_MANAGER, "/reports")).toBe(true); // finance.report.profit_loss ∈ REPORT_CENTER_PERMS
    expect(canOpenPath(SUPER, "/admin/settings")).toBe(true);
    expect(canOpenPath(OUTLET_MANAGER, "/outlet/crm")).toBe(true);
  });
});

describe("temuan anomali untuk pembaca tanpa akses Finance (GKM-8)", () => {
  const FEED = "/finance/period-closing?phase=1&id=a-1";
  test("Finance → Anomaly Feed; General Manager → Anomaly Detection; selain itu tidak ada tautan", () => {
    expect(approvalDocPath({ permissions: ["finance.journal_entry.read"] }, FEED)).toBe(FEED);
    expect(approvalDocPath({ permissions: ["executive.dashboard.read"] }, FEED)).toBe("/executive/anomaly?id=a-1");
    expect(approvalDocPath({ permissions: ["executive.dashboard.read"] }, "/finance/period-closing?phase=1")).toBe("/executive/anomaly");
    expect(approvalDocPath({ permissions: ["procurement.pr.approve"] }, FEED)).toBeNull();
  });
  test("dokumen Pusat Persetujuan tetap terbuka untuk penyetuju", () => {
    expect(approvalDocPath({ permissions: ["executive.view"] }, "/procurement/pr/p1")).toBe("/my-approvals/pr/p1");
  });
});

describe("Seksi berdiri sendiri mengikuti izin halamannya (keputusan 2026-12-23)", () => {
  const paths = (permissions) => [...JSON.stringify(buildUnifiedNav({ permissions })).matchAll(/"path":"([^"]+)"/g)].map((m) => m[1]);
  test("izin admin.cms.* → grup Website & halaman CMS, tanpa grup Admin", () => {
    const cms = { permissions: ["admin.cms.read", "admin.cms.write"] };
    ["/admin/cms/analytics", "/admin/cms/brands", "/admin/cms/careers"].forEach((p) => expect(canOpenPath(cms, p)).toBe(true));
    expect(paths(cms.permissions)).toEqual(expect.arrayContaining(["/admin/cms/brands"]));
    expect(buildUnifiedNav(cms).find((g) => g.id === "admin")).toBeUndefined();
    expect(canOpenPath(cms, "/admin/user-management")).toBe(false);
  });
  test("Finance Manager dengan hr.lb_fund.read → LB Fund di Keuangan, tanpa grup SDM", () => {
    const fm = ["finance.ap.read", "finance.payment.approve", "hr.lb_fund.read"];
    const nav = buildUnifiedNav({ permissions: fm });
    expect(JSON.stringify(nav.find((g) => g.id === "finance"))).toContain("/hr/lb-fund");
    expect(nav.find((g) => g.id === "hr")).toBeUndefined();
  });
  test("tanpa izinnya → tidak ada menu titipan", () => {
    const p = paths(["finance.ap.read", "owner.cockpit.access"]);
    ["/hr/lb-fund", "/admin/cms/brands", "/hr/vouchers"].forEach((x) => expect(p).not.toContain(x));
  });
});

describe("Staf dapur/bar/floor (M-214): menu mengikuti izin route pesanannya", () => {
  // Peran bawaan KITCHEN_STAFF / BAR_STAFF / OUTLET_STAFF (backend/seed/seed_demo.py)
  const KITCHEN = { permissions: ["outlet.kdo.create", "inventory.view", "ai.autocomplete.use", "search.global.use"] };
  const OUTLET_STAFF = { permissions: ["outlet.daily_sales.read", "outlet.kdo.create", "outlet_budget.read", "inventory.balance.read", "inventory.view"] };
  test("Daily Orders langsung terlihat dengan namanya sendiri; tidak ada menu jebakan", () => {
    expect(group(KITCHEN, "outlet")).toMatchObject({ type: "link", name: "Daily Orders", path: "/outlet/daily-orders" });
    expect(canOpenPath(KITCHEN, "/outlet/daily-orders?type=kdo&new=1")).toBe(true);
    ["/outlet", "/outlet/budget", "/outlet/inventory/stock-check", "/outlet/inventory/usage"].forEach((p) => expect(canOpenPath(KITCHEN, p)).toBe(false));
  });
  test("tiap izin bagian cukup untuk menunya", () => {
    ["kdo", "bdo", "fdo"].forEach((k) => expect(paths(group({ permissions: [`outlet.${k}.create`] }, "outlet"))).toEqual(["/outlet/daily-orders"]));
  });
  test("staf toko dengan izin penjualan: grup Outlet lengkap seperti sebelumnya", () => {
    expect(group(OUTLET_STAFF, "outlet")).toMatchObject({ type: "group", name: "Outlet" });
    expect(paths(group(OUTLET_STAFF, "outlet"))).toEqual(expect.arrayContaining(["/outlet", "/outlet/daily-sales", "/outlet/daily-orders", "/outlet/budget", "/outlet/inventory/stock-check"]));
  });
});

test("Voucher Redemption dan Input Poin terkunci untuk staf tanpa izin loyalty (GKM-25)", () => {
  const staff = { permissions: ["outlet.daily_sales.read"] };
  const kasir = { permissions: ["outlet.daily_sales.read", "loyalty.redemption.create", "loyalty.transaction.create"] };
  for (const path of ["/outlet/voucher-redeem", "/outlet/loyalty/input-poin"]) {
    expect(canOpenPath(staff, path)).toBe(false);
    expect(canOpenPath(kasir, path)).toBe(true);
  }
});
