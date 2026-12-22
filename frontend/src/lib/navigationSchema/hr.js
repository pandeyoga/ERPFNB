/** navigationSchema/hr.js — SDM (HR) navigation.
 *
 * Audit 30 Nov F2: modul SDM untuk MENGELOLA karyawan. Hal pribadi (cuti saya, kasbon saya, reimburse, lembur,
 * slip gaji) pindah ke Kerja Saya › Pengajuan Saya (/me). Data karyawan dikelola di sini (/hr/employees).
 */

import { LayoutDashboard, CalendarDays, Wallet, Briefcase, Users, Ticket, PiggyBank } from "lucide-react";

export const hrNav = {
  id: "hr",
  name: "SDM",
  sections: [
    {
      id: "dashboard",
      name: "Overview",
      icon: LayoutDashboard,
      items: [
        { id: "overview", name: "Overview", path: "/hr" },
      ],
    },
    {
      id: "people",
      name: "Karyawan",
      icon: Users,
      items: [
        { id: "employees", name: "Karyawan", path: "/hr/employees" },
      ],
    },
    {
      id: "leave",
      name: "Cuti & Pengajuan",
      icon: CalendarDays,
      items: [
        { id: "leave-requests", name: "Cuti Karyawan", path: "/hr/leaves" },
        { id: "employee-requests", name: "Reimburse & Lembur", path: "/hr/requests" },
      ],
    },
    {
      id: "compensation",
      name: "Compensation",
      icon: Wallet,
      items: [
        // Payroll · Incentive · Advances · Service Charge = tab di /hr/compensation.
        { id: "comp-hub", name: "Compensation", path: "/hr/compensation" },
      ],
    },
    {
      // IA-11: Voucher & FOC = operasional outlet/marketing → tampil di Outlet (lib/navGroups.js); URL & izin tetap /hr.
      id: "voucher-foc",
      name: "Voucher & FOC",
      icon: Ticket,
      items: [
        { id: "voucher", name: "Voucher", path: "/hr/voucher" },
        { id: "foc", name: "FOC", path: "/hr/foc" },
      ],
    },
    {
      // IA-11: LB Fund = dana (keuangan) → tampil di Keuangan; URL & izin tetap /hr.
      id: "lb-fund",
      name: "LB Fund",
      icon: PiggyBank,
      items: [
        { id: "lb-fund", name: "LB Fund", path: "/hr/lb-fund" },
      ],
    },
    {
      id: "hr-config",
      name: "Rekrutmen",
      icon: Briefcase,
      items: [
        { id: "job-listings", name: "Job Listings", path: "/hr/job-listings" },
        { id: "job-applications", name: "Job Applications", path: "/hr/job-applications" },
      ],
    },
  ],
};
