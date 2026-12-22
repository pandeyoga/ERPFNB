/** navigationSchema/executive.js — Executive portal navigation. */

import { LayoutDashboard, LineChart, PiggyBank, Brain, CalendarCheck } from "lucide-react";

export const executiveNav = {
  id: "executive",
  name: "Eksekutif",
  sections: [
    {
      id: "dashboard",
      name: "Overview",
      icon: LayoutDashboard,
      items: [
        { id: "owner-home", name: "Overview", path: "/executive" },
      ],
    },
    {
      id: "performance",
      name: "Analytics",
      icon: LineChart,
      items: [
        { id: "analytics-dashboard", name: "Sales Analytics", path: "/executive/analytics" },
        { id: "analytics-hub", name: "Performance Analytics", path: "/executive/analytics-hub", matchPaths: ["/executive/brand", "/executive/outlet"] },
        // Brand Mix · Profit Walk · Period Compare are in-page TABS of
        // /executive/analytics-hub (consolidated to keep Executive sidebar <=12 items).
      ],
    },
    {
      // IA-5: tampil di Manajemen › Anggaran (lib/navGroups.js) bersama Budget per COA dari Keuangan.
      id: "outlet-budget",
      name: "Budget Outlet",
      icon: PiggyBank,
      items: [
        { id: "outlet-budget-set", name: "Budget Allocation", path: "/executive/outlet-budgets" },
        { id: "outlet-budget-monitor", name: "Budget Monitor", path: "/executive/budget-monitor" },
        { id: "budget-approvals", name: "Budget Approvals", path: "/executive/budget-approvals" },
        { id: "outlet-budget-increase", name: "Increase Requests", path: "/executive/budget-increase-requests" },
      ],
    },
    {
      // Executive Q&A digantikan Asisten AI di Beranda (audit 30 Nov F1); temuan AI Auditor & anomali di sini.
      id: "ai-insights",
      name: "Temuan",
      icon: Brain,
      items: [
        { id: "anomaly", name: "Temuan & Anomali", path: "/executive/anomaly" },
      ],
    },
    {
      // IA-7: reservasi satu tempat — id seksi sama dengan Outlet › CRM & Reservasi sehingga digabung di sana
      // (lib/navGroups.js); halaman tetap /executive/reservations (guard & izin tidak berubah).
      id: "crm-hub",
      name: "CRM & Reservasi",
      icon: CalendarCheck,
      items: [
        { id: "reservation-summary", name: "Ringkasan Reservasi", path: "/executive/reservations" },
      ],
    },
  ],
};
