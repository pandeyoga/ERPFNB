/** Static portal config — used by TopNav + RBAC. */
import {
  LayoutDashboard,
  Store,
  ShoppingCart,
  Package,
  Banknote,
  Users as UsersIcon,
  Settings,
  Crown,
  FileSpreadsheet,
  Bot,
} from "lucide-react";

/** Report Center (/reports) — sama dengan _REPORT_READ_PERMS di backend routers/reports.py. */
export const REPORT_CENTER_PERMS = [
  "finance.report.profit_loss",
  "executive.dashboard.read",
  "procurement.vendor.scorecard",
];

export const PORTALS = [
  {
    id: "owner",
    name: "Owner",
    path: "/owner",
    icon: Crown,
    perms: ["owner.cockpit.access"],
  },
  {
    id: "executive",
    name: "Eksekutif",
    path: "/executive",
    icon: LayoutDashboard,
    perms: ["executive.dashboard.read"],
  },
  {
    id: "outlet",
    name: "Outlet",
    path: "/outlet",
    icon: Store,
    // Staf dapur/bar/floor hanya punya izin pesanan harian: grup Outlet tetap tampil berisi Daily Orders (M-214)
    perms: ["outlet.daily_sales.read", "outlet.kdo.create", "outlet.bdo.create", "outlet.fdo.create"],
  },
  {
    id: "procurement",
    name: "Pembelian",
    path: "/procurement",
    icon: ShoppingCart,
    perms: ["procurement.pr.read"],
  },
  {
    id: "inventory",
    name: "Persediaan",
    path: "/inventory",
    icon: Package,
    perms: ["inventory.balance.read"],
  },
  {
    id: "finance",
    name: "Keuangan",
    path: "/finance",
    icon: Banknote,
    perms: ["finance.ap.read", "finance.sales.validate", "finance.journal_entry.read"],
  },
  {
    // Katalog laporan Excel lintas modul. Sebelumnya tidak ada di navigasi sama sekali
    // (hanya bisa dibuka lewat URL) dan diblokir untuk semua role selain Super Admin.
    id: "reports",
    name: "Laporan",
    path: "/reports",
    icon: FileSpreadsheet,
    perms: REPORT_CENTER_PERMS,
  },
  {
    // Asisten AI: percakapan layar penuh, persetujuan usulan aksi, pemakaian & pengaturan (panel juga di TopNav).
    id: "ai",
    name: "Asisten AI",
    path: "/ai",
    icon: Bot,
    perms: ["ai.agent.use"],
  },
  {
    id: "hr",
    name: "SDM",
    path: "/hr",
    icon: UsersIcon,
    perms: ["hr.advance.read", "hr.recruitment.read", "hr.recruitment.manage"],
  },
  {
    id: "admin",
    name: "Admin",
    path: "/admin",
    icon: Settings,
    perms: [
      "admin.user.read",
      "admin.role.manage",
      "admin.master_data.manage",
      "admin.audit_log.read",
    ],
  },
];

export function visiblePortalsFor(user) {
  if (!user) return [];
  const perms = new Set(user.permissions || []);
  if (perms.has("*")) return PORTALS;
  return PORTALS.filter((p) => p.perms.some((perm) => perms.has(perm)));
}
