/** navigationSchema/outlet.js — Outlet portal navigation. */

import { LayoutDashboard, Receipt, History, PiggyBank, Sparkles, Boxes, ChefHat } from "lucide-react";

export const outletNav = {
  id: "outlet",
  name: "Outlet",
  // Urutan mengikuti alur kerja harian outlet (design_guidelines → navigation_and_ia):
  // ringkasan → operasi harian → tutup hari → budget → CRM → inventori.
  sections: [
    {
      id: "dashboard",
      name: "Overview",
      icon: LayoutDashboard,
      items: [
        { id: "overview", name: "Overview", path: "/outlet" },
      ],
    },
    {
      id: "daily-ops",
      name: "Daily Operations",
      icon: Receipt,
      items: [
        { id: "daily-sales", name: "Daily Sales", path: "/outlet/daily-sales" },
        { id: "daily-orders", name: "Daily Orders", path: "/outlet/daily-orders",
          keywords: "pesan bahan pesanan barang belanja dapur kitchen bar floor kdo bdo fdo" },
        { id: "outlet-receiving", name: "Barang Datang", path: "/outlet/receiving",
          keywords: "terima barang datang penerimaan supplier kiriman surat jalan goods receipt gr po" },
        { id: "petty-cash", name: "Petty Cash", path: "/outlet/petty-cash" },
        { id: "urgent-purchase", name: "Urgent Purchase", path: "/outlet/urgent-purchase" },
      ],
    },
    {
      id: "closing",
      name: "End of Day",
      icon: History,
      items: [
        { id: "end-of-day", name: "End of Day", path: "/outlet/end-of-day" },
        { id: "outlet-workdays", name: "Hari Kerja", path: "/outlet/workdays",
          keywords: "hari kerja absensi kehadiran service charge pembagian karyawan tim" },
      ],
    },
    {
      // IA-5: hanya tampilan budget toko aktif (konteks TopNav) + ajukan tambahan. Penyusunan, alokasi, monitor &
      // persetujuan ada di Manajemen › Anggaran.
      id: "budget",
      name: "Budget Toko",
      icon: PiggyBank,
      items: [
        { id: "budget-tracker", name: "Budget Toko", path: "/outlet/budget" },
      ],
    },
    {
      // IA-7: satu tempat reservasi — Ringkasan Reservasi lintas toko (Eksekutif) digabung ke seksi ini.
      id: "crm-hub",
      name: "CRM & Reservasi",
      icon: Sparkles,
      items: [
        { id: "crm-hub", name: "Dashboard CRM", path: "/outlet/crm", matchPaths: ["/outlet/reservations", "/outlet/voucher-redeem", "/outlet/loyalty"] },
        { id: "site-messages", name: "Pesan dari Situs", path: "/outlet/site-messages" },
      ],
    },
    {
      id: "menu",
      name: "Menu & Resep",
      icon: ChefHat,
      items: [
        { id: "menu-recipe", name: "Menu & Resep", path: "/outlet/menu" },
      ],
    },
    {
      id: "inventory",
      name: "Outlet Inventory",
      icon: Boxes,
      items: [
        { id: "stock-check", name: "Stock Check", path: "/outlet/inventory/stock-check" },
        { id: "transfers", name: "Stock Transfers", path: "/outlet/inventory/transfers" },
        { id: "waste", name: "Bahan Terbuang", path: "/outlet/inventory/waste",
          keywords: "waste buang rusak tumpah kedaluwarsa expired salah masak" },
        { id: "usage", name: "Usage Log", path: "/outlet/inventory/usage" },
      ],
    },
  ],
};
