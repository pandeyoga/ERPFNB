/** HR Portal shell — Navigation Restructuring: PortalSubNav removed, AppShell Sidebar+Subnav handles navigation.
 *
 * PART Q Phase 2 (2026-07-18): defense-in-depth route-level RBAC via `Gate`.
 * SUPER_ADMIN always passes. Non-sensitive shell pages remain accessible to any
 * user with the portal prefix (`hr.*`) — those are gated by App.js. */
import { Routes, Route, Navigate } from "react-router-dom";
import { useAuth } from "@/lib/auth";
import { makeGate } from "@/lib/portalGate";
import LegacyRedirect from "@/components/shared/LegacyRedirect";
import HRHome from "./hr/HRHome";
import LeaveRequests from "./hr/LeaveRequests";
import JobApplications from "./hr/JobApplications";
import JobListings from "./hr/JobListings";
import CompensationHub from "./hr/CompensationHub";
import VoucherList from "./hr/VoucherList";
import FOCList from "./hr/FOCList";
import LBFundLedger from "./hr/LBFundLedger";
import EmployeeRequests from "./hr/EmployeeRequests";
import MasterData from "@/portals/admin/MasterData";

export default function HRPortal() {
  const { user } = useAuth();
  if (!user) return null;
  const g = makeGate(user);
  return (
    <div data-testid="hr-portal">
      <Routes>
        <Route index element={<HRHome />} />
        {/* Compensation = gaji, insentif, kasbon, service charge. Voucher & FOC (menu Outlet) dan LB Fund (menu Keuangan)
            kini halaman sendiri (audit IA-11); ?tab=voucher|foc|lb-fund lama dialihkan oleh CompensationHub. */}
        <Route path="compensation" element={g(["hr.incentive", "hr.service_charge", "hr.advance", "hr.read", "hr.write"], <CompensationHub />)} />
        <Route path="advances" element={<LegacyRedirect to="/hr/compensation?tab=advances" />} />
        <Route path="service-charge" element={<LegacyRedirect to="/hr/compensation?tab=service-charge" />} />
        <Route path="incentive" element={<LegacyRedirect to="/hr/compensation?tab=incentive" />} />
        <Route path="voucher" element={g("hr.voucher", <VoucherList />)} />
        <Route path="foc" element={g("hr.foc", <FOCList />)} />
        <Route path="lb-fund" element={g("hr.lb_fund", <LBFundLedger />)} />
        <Route path="payroll" element={<LegacyRedirect to="/hr/compensation?tab=payroll" rename={{ tab: "view" }} />} />
        {/* Leaves: any authenticated user may see/manage their OWN leaves; deep
            data access is server-enforced by _assert_can_view_employee_leave. */}
        {/* Cuti pribadi pindah ke Pengajuan Saya (/me); di sini kelola cuti karyawan (audit 30 Nov F2). */}
        <Route path="leaves" element={g(["hr.leave.approve", "hr.leave.read", "hr.employee.read", "hr.read"], <LeaveRequests />)} />
        {/* Data karyawan dikelola di SDM (dulu hanya Admin › Master Data) — audit 30 Nov F2. */}
        <Route path="employees" element={g(["hr.employee.read", "hr.write", "hr.payroll.read", "admin.master_data"], <MasterData entity="employees" hideEntityTabs title="Karyawan" subtitle="Data karyawan, jabatan, toko & gaji pokok — dipakai payroll, cuti & Pengajuan Saya." />)} />
        <Route path="requests" element={g(["hr.reimburse.approve", "hr.overtime.approve", "hr.read"], <EmployeeRequests />)} />
        <Route path="approvals" element={<Navigate to="/my-approvals" replace />} />
        <Route path="job-applications" element={g(["hr.read", "hr.write"], <JobApplications />)} />
        <Route path="job-listings" element={g(["hr.read", "hr.write"], <JobListings />)} />
        <Route path="*" element={<Navigate to="/hr" replace />} />
      </Routes>
    </div>
  );
}
