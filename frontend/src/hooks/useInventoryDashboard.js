/**
 * useInventoryDashboard - React Query hooks for Inventory Portal
 */
import { useQuery } from "@tanstack/react-query";
import api, { unwrap } from "@/lib/api";

/** 403 = peran ini tidak boleh melihat angkanya → null (layar menulis "—", bukan 0); galat lain tetap dilempar. */
const denied = (p) => p.catch((e) => { if (e?.response?.status === 403) return null; throw e; });

/**
 * Fetch Inventory home dashboard data with outlet scope
 */
export function useInventoryHome(outletId, { canMarketList = true } = {}) {
  return useQuery({
    queryKey: ["inventory", "home", { outletId, canMarketList }],
    queryFn: async () => {
      const params = outletId ? { outlet_id: outletId } : {};
      const [v, mov, opn, low, mkt] = await Promise.all([
        denied(api.get("/inventory/valuation", { params })),
        denied(api.get("/inventory/movements", { params: { per_page: 8, ...params } })),
        denied(api.get("/inventory/opname", { params: { status: "in_progress", per_page: 1, ...params } })),
        denied(api.get("/inventory/low-stock", { params: { include_zero: true, include_negative: true, limit: 8, ...params } })),
        // Market list butuh inventory.view — peran tanpa izin itu tidak memanggilnya (widget tersembunyi bila 0)
        canMarketList
          ? api.get("/market-list/items", { params: { ml_status: "pending_review", per_page: 5 } }).catch(() => ({ data: { data: [], meta: { total: 0 } } }))
          : Promise.resolve({ data: { data: [], meta: { total: 0 } } }),
      ]);
      
      return {
        valuation: v && unwrap(v),
        recent: (mov && unwrap(mov)) || [],
        pendingOpname: opn ? opn.data?.meta?.total || 0 : null,
        lowStock: low && unwrap(low),
        pendingMarket: {
          count: mkt.data?.meta?.total || 0,
          items: unwrap(mkt) || [],
        },
      };
    },
    staleTime: 30 * 1000,
  });
}
