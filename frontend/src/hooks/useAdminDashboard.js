/**
 * useAdminDashboard - React Query hooks for Admin Portal
 */
import { useQuery } from "@tanstack/react-query";
import api from "@/lib/api";

/** Tile master data di Admin home — satu sumber untuk hook ini dan AdminHome.jsx.
 *  `readPerms` = izin baca khusus entitas itu (cermin `_READ_PERMS` di backend routers/master.py); tanpa salah
 *  satunya GET /master/<entitas> pasti 403, jadi tile-nya tidak ditampilkan & tidak dimuat (DESIGN_SYSTEM §10.7). */
export const MASTER_TILES = [
  { entity: "items",             label: "Items" },
  { entity: "vendors",           label: "Vendors" },
  { entity: "employees",         label: "Employees" },
  { entity: "chart-of-accounts", label: "COA" },
  { entity: "brands",            label: "Brands" },
  { entity: "outlets",           label: "Outlets" },
  { entity: "categories",        label: "Categories" },
  { entity: "payment-methods",   label: "Metode bayar" },
  { entity: "bank-accounts",     label: "Bank Accounts",
    readPerms: ["admin.master_data.manage", "finance.bank_reconciliation", "finance.payment.create",
                "finance.payment.approve", "finance.ap.read"] },
  { entity: "tax-codes",         label: "Tax Codes" },
];

/** Tile master yang boleh dibaca user dengan daftar izin `perms` ("*" = semua). */
export function visibleMasterTiles(perms = []) {
  const set = new Set(perms || []);
  return MASTER_TILES.filter((t) => !t.readPerms || set.has("*") || t.readPerms.some((p) => set.has(p)));
}

/**
 * Fetch Admin home dashboard stats
 * access.masterTiles = entitas tile yang ditampilkan (kosong → tidak ada panggilan /master/*).
 */
export function useAdminHome(access = {}) {
  const { users = false, roles = false, audit = false, masterTiles = MASTER_TILES.map((t) => t.entity) } = access;
  return useQuery({
    queryKey: ["admin", "home", { users, roles, audit, masterTiles }],
    queryFn: async () => {
      const tiles = masterTiles;
      // Hanya endpoint yang diizinkan peran ini (lihat AdminHome) — tidak ada 403 yang pasti.
      const extra = [
        users && ["users", api.get("/admin/users", { params: { per_page: 1 } }), (r) => r.data?.meta?.total || 0],
        roles && ["roles", api.get("/admin/roles"), (r) => (r.data?.data || []).length],
        audit && ["audit", api.get("/admin/audit-log", { params: { per_page: 1 } }), (r) => r.data?.meta?.total || 0],
      ].filter(Boolean);
      const results = await Promise.allSettled([
        // Cukup meta.total — per_page=1, tidak perlu memuat semua baris.
        ...tiles.map(e => api.get(`/master/${e}`, { params: { per_page: 1 } })),
        ...extra.map(([, req]) => req),
      ]);

      const result = {};
      tiles.forEach((e, i) => {
        if (results[i].status === "fulfilled") {
          result[e] = results[i].value.data?.meta?.total || 0;
        }
      });
      extra.forEach(([key, , pick], j) => {
        const r = results[tiles.length + j];
        if (r?.status === "fulfilled") result[key] = pick(r.value);
      });

      return result;
    },
    staleTime: 60 * 1000, // 1 minute - admin stats don't change frequently
  });
}
