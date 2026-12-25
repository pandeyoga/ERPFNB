/** navigationSchema/inventory.js — Inventory portal navigation. */

import { LayoutDashboard, Boxes, Package } from "lucide-react";

export const inventoryNav = {
  id: "inventory",
  name: "Persediaan",
  sections: [
    {
      id: "dashboard",
      name: "Overview",
      icon: LayoutDashboard,
      items: [
        { id: "overview", name: "Overview", path: "/inventory" },
      ],
    },
    {
      id: "stock",
      name: "Stock",
      icon: Boxes,
      items: [
        { id: "balance", name: "Stock Balance", path: "/inventory/balance" },
        { id: "receiving", name: "Barang Datang", path: "/inventory/receiving",
          keywords: "terima barang datang penerimaan supplier kiriman surat jalan goods receipt gr po" },
        { id: "movements-hub", name: "Stock Movements", path: "/inventory/movements-hub", matchPaths: ["/inventory/transfers"] },
        { id: "low-stock", name: "Low Stock Alert", path: "/inventory/low-stock" },
        { id: "batches", name: "Hampir Kedaluwarsa", path: "/inventory/batches" },
        { id: "opname", name: "Stock Opname", path: "/inventory/opname" },
        { id: "valuation", name: "Stock Valuation", path: "/inventory/valuation" },
        { id: "usage", name: "Pemakaian & Waste", path: "/inventory/usage" },
      ],
    },
    {
      id: "inventory-config",
      name: "Item Catalog",
      icon: Package,
      items: [
        { id: "items", name: "Item Catalog", path: "/admin/master/items" },
      ],
    },
  ],
};
