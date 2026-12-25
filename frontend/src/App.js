import "@/App.css";
import { BrowserRouter, Routes, Route, Navigate } from "react-router-dom";
import { QueryClientProvider } from "@tanstack/react-query";
// ReactQueryDevtools disabled - locale issue in this environment
import { queryClient } from "@/lib/queryClient"; // Use our optimized config
import { ThemeProvider } from "@/lib/theme";
import { Toaster } from "@/components/ui/sonner";
import { Suspense, useEffect } from "react";
// Bug fix RC-2/RC-3 (2026-05-26): replace native lazy() with retry-aware version.
import { lazyWithRetry } from "@/lib/lazyWithRetry";

// Auth
import { AuthProvider } from "@/lib/auth";
import { useAuth } from "@/lib/auth";
import { LoyaltyAuthProvider } from "@/contexts/LoyaltyAuthContext";

// Error Boundary (Phase 5)
import ErrorBoundary from "@/components/shared/ErrorBoundary";

// PWA Install Banner (Sprint F)
import PWAInstallBanner from "@/components/shared/PWAInstallBanner";

import { MFA_ENROLL_PATH } from "@/lib/api";
import { REPORT_CENTER_PERMS } from "@/lib/portals";
import { ConfirmDialogHost } from "@/components/shared/confirmDialog";
import { UnsavedChangesGuard } from "@/components/shared/UnsavedChanges";
import RequireLoyaltyAuth from "@/components/loyalty/RequireLoyaltyAuth";

// Bundle awal (main.js) hanya berisi provider, guard & host global. Semua halaman — termasuk kerangka ERP
// (AppShell + TourProvider: TopNav, sidebar, definisi tour, Asisten AI), Login, Beranda & Loyalty — dimuat saat
// rutenya dibuka, agar situs publik / loyalty / login tidak mengunduh kode ERP. Batas ukuran dijaga CI
// (scripts/check_bundle_size.mjs). Tour hanya dipakai di dalam AppShell (HelpTourButton, InlineHelp, AgentChat).
const preloadErpLayout = () => Promise.all([import("@/contexts/tour"), import("@/components/layout/AppShell")]);
const ErpLayout = lazyWithRetry(
  () => preloadErpLayout().then(([tour, shell]) => {
    const { TourProvider } = tour;
    const AppShell = shell.default;
    return {
      default: function ErpLayout() {
        return <TourProvider><AppShell /></TourProvider>;
      },
    };
  }),
  "AppShell",
);
const Login = lazyWithRetry(() => import("@/pages/Login"), "Login");
const Home = lazyWithRetry(() => import("@/pages/Home"), "Home");
const NoAccess = lazyWithRetry(() => import("@/pages/NoAccess"), "NoAccess");
const NotFound = lazyWithRetry(() => import("@/pages/NotFound"), "NotFound");
const MyApprovals = lazyWithRetry(() => import("@/pages/MyApprovals"), "MyApprovals");
const PRDetail = lazyWithRetry(() => import("@/portals/procurement/PRDetail"), "PRDetail");
const PODetail = lazyWithRetry(() => import("@/portals/procurement/PODetail"), "PODetail");
const PaymentDetail = lazyWithRetry(() => import("@/portals/finance/PaymentDetail"), "PaymentDetail");
const MyRequests = lazyWithRetry(() => import("@/pages/MyRequests"), "MyRequests");
const AccountSecurity = lazyWithRetry(() => import("@/pages/AccountSecurity"), "AccountSecurity");
const MfaEnrollRequired = lazyWithRetry(() => import("@/pages/MfaEnrollRequired"), "MfaEnrollRequired");

// Loyalty Pages
const LoyaltyRegister = lazyWithRetry(() => import("@/pages/loyalty/LoyaltyRegister"), "LoyaltyRegister");
const LoyaltyLogin = lazyWithRetry(() => import("@/pages/loyalty/LoyaltyLogin"), "LoyaltyLogin");
const LoyaltyPassword = lazyWithRetry(() => import("@/pages/loyalty/LoyaltyPassword"), "LoyaltyPassword");
const LoyaltyDashboard = lazyWithRetry(() => import("@/pages/loyalty/LoyaltyDashboard"), "LoyaltyDashboard");
const LoyaltyCard = lazyWithRetry(() => import("@/pages/loyalty/LoyaltyCard"), "LoyaltyCard");
const LoyaltyRewards = lazyWithRetry(() => import("@/pages/loyalty/LoyaltyRewards"), "LoyaltyRewards");
const LoyaltyHistory = lazyWithRetry(() => import("@/pages/loyalty/LoyaltyHistory"), "LoyaltyHistory");
const LoyaltyProfile = lazyWithRetry(() => import("@/pages/loyalty/LoyaltyProfile"), "LoyaltyProfile");

// Portals — lazy loaded for code splitting (Phase 4 performance)
// Bug fix RC-2 (2026-05-26): use lazyWithRetry — retries failed chunks 3x
// with backoff, then renders a friendly "Reload" fallback instead of
// freezing Suspense forever with a poisoned promise.
const ExecutivePortal = lazyWithRetry(() => import("@/portals/ExecutivePortal"), "ExecutivePortal");
const FinancePortal = lazyWithRetry(() => import("@/portals/FinancePortal"), "FinancePortal");
const HRPortal = lazyWithRetry(() => import("@/portals/HRPortal"), "HRPortal");
const InventoryPortal = lazyWithRetry(() => import("@/portals/InventoryPortal"), "InventoryPortal");
const OutletPortal = lazyWithRetry(() => import("@/portals/OutletPortal"), "OutletPortal");
const OwnerPortal = lazyWithRetry(() => import("@/portals/OwnerPortal"), "OwnerPortal");
const ProcurementPortal = lazyWithRetry(() => import("@/portals/ProcurementPortal"), "ProcurementPortal");
const AdminPortal = lazyWithRetry(() => import("@/portals/admin/AdminPortal"), "AdminPortal");
const ReportsPortal = lazyWithRetry(() => import("@/portals/ReportsPortal"), "ReportsPortal");
const AIPortal = lazyWithRetry(() => import("@/portals/AIPortal"), "AIPortal");

// Public Compro Pages — lazy loaded (heavy, not critical path)
const PublicLayout = lazyWithRetry(() => import("@/pages/public/PublicLayout"), "PublicLayout");
const PublicHome = lazyWithRetry(() => import("@/pages/public/PublicHome"), "PublicHome");
const Brands = lazyWithRetry(() => import("@/pages/public/Brands"), "Brands");
const BrandDetail = lazyWithRetry(() => import("@/pages/public/BrandDetail"), "BrandDetail");
const Menu = lazyWithRetry(() => import("@/pages/public/Menu"), "Menu");
const Locations = lazyWithRetry(() => import("@/pages/public/Locations"), "Locations");
const About = lazyWithRetry(() => import("@/pages/public/About"), "About");
const NewsPage = lazyWithRetry(() => import("@/pages/public/News"), "News");
const NewsDetailPage = lazyWithRetry(() => import("@/pages/public/NewsDetail"), "NewsDetail");
const Careers = lazyWithRetry(() => import("@/pages/public/Careers"), "Careers");
const Contact = lazyWithRetry(() => import("@/pages/public/Contact"), "Contact");
const Reservation = lazyWithRetry(() => import("@/pages/public/Reservation"), "Reservation");
const PublicPage = lazyWithRetry(() => import("@/pages/public/PublicPage"), "PublicPage");

// Loading fallback for Suspense (minimal, no layout shift)
function PageLoader() {
  return (
    <div className="flex h-full min-h-[40vh] w-full items-center justify-center">
      <div className="flex flex-col items-center gap-3">
        <div className="h-9 w-9 animate-spin rounded-full border-[3px] border-primary border-t-transparent" />
        <span className="text-xs text-muted-foreground animate-pulse">Memuat…</span>
      </div>
    </div>
  );
}

/** Full-page loader untuk auth state, bukan di dalam AppShell */
function FullPageLoader() {
  return (
    <div className="flex min-h-screen items-center justify-center bg-background">
      <div className="flex flex-col items-center gap-3">
        <div className="h-9 w-9 animate-spin rounded-full border-[3px] border-primary border-t-transparent" />
        <span className="text-xs text-muted-foreground animate-pulse">Memuat…</span>
      </div>
    </div>
  );
}

/** Halaman lazy di dalam AppShell: Suspense sendiri agar kerangka (TopNav/sidebar, panel Asisten AI) tidak ikut
 *  diganti loader — tanpa ini Suspense terdekat adalah milik <Routes> dan AppShell ter-unmount saat chunk dimuat. */
const inShell = (el) => <Suspense fallback={<PageLoader />}>{el}</Suspense>;
/** Halaman lazy layar penuh (login, aktivasi 2FA, loyalty, 404). */
const fullPage = (el) => <Suspense fallback={<FullPageLoader />}>{el}</Suspense>;

// ERP auth guard — sesi yang wajib enrol 2FA (MFA_REQUIRED_ROLES) hanya boleh ke layar aktivasi (server menolak
// route lain dengan MFA_ENROLL_REQUIRED), jadi AppShell tidak dimuat sama sekali.
function RequireAuth({ children }) {
  const { user, loading } = useAuth();
  // Kerangka ERP mulai diunduh bersamaan dengan cek sesi (/auth/me), bukan sesudahnya. Gagal → diulang oleh ErpLayout.
  useEffect(() => { preloadErpLayout().catch(() => {}); }, []);
  if (loading) return <FullPageLoader />;
  if (!user) return <Navigate to="/login" replace />;
  if (user.mfa_enroll_required) return <Navigate to={MFA_ENROLL_PATH} replace />;
  return children;
}

/**
 * Portal-level permission guard.
 * permPrefix: e.g. "admin", "finance", "outlet"
 * Wildcards: "*" gives access to everything.
 * Access is granted if user.permissions includes "*" OR any perm starting with permPrefix + "."
 * or equal to permPrefix.
 */
function RequirePortal({ permPrefix, anyPerms = [], children }) {
  const { user, loading } = useAuth();
  if (loading) return <FullPageLoader />;
  if (!user) return <Navigate to="/login" replace />;

  const perms = user.permissions || [];

  // Wildcard (super admin)
  if (perms.includes("*")) return children;

  // Check if user has any permission in this portal's namespace — or one of the
  // explicit permissions (portal lintas modul seperti Report Center tidak punya
  // namespace "reports.*"; aksesnya mengikuti permission baca laporan di backend).
  const hasAccess = perms.some(
    (p) => p === permPrefix || p.startsWith(permPrefix + ".") ||
      anyPerms.some((a) => p === a || p.startsWith(a + "."))
  );

  if (!hasAccess) return <Navigate to="/no-access" replace />;
  return children;
}

export default function App() {
  return (
    <ThemeProvider defaultTheme="light" storageKey="aurora-theme">
      <QueryClientProvider client={queryClient}>
        <BrowserRouter>
          {/* Menahan klik menu/link saat ada perubahan form yang belum disimpan (DESIGN_SYSTEM §10.4). */}
          <UnsavedChangesGuard />
          <AuthProvider>
            {/* Global top-level error boundary — catches anything that slips through */}
              <ErrorBoundary scope="Aplikasi FnB Group ERP">
                <Suspense fallback={<PageLoader />}>
                <Routes>
                  {/* ================================================
                      PUBLIC COMPRO ROUTES — No auth required
                  ================================================ */}
                  <Route
                    element={
                      <ErrorBoundary scope="Halaman Publik">
                        <PublicLayout />
                      </ErrorBoundary>
                    }
                  >
                    <Route index element={<PublicHome />} />
                    <Route path="brands" element={<Brands />} />
                    <Route path="brands/:brandId" element={<BrandDetail />} />
                    <Route path="menu" element={<Menu />} />
                    <Route path="locations" element={<Locations />} />
                    <Route path="about" element={<About />} />
                    <Route path="news" element={<NewsPage />} />
                    <Route path="news/:id" element={<NewsDetailPage />} />
                    <Route path="careers" element={<Careers />} />
                    <Route path="contact" element={<Contact />} />
                    <Route path="reservation" element={<Reservation />} />
                  </Route>

                  {/* ================================================
                      CUSTOM PAGES (Page Builder) — Sprint L
                  ================================================ */}
                  <Route path="pages/:slug" element={<PublicPage />} />

                  {/* ================================================
                      ERP AUTH ROUTE
                  ================================================ */}
                  <Route path="/login" element={fullPage(<Login />)} />
                  {/* Aktivasi 2FA wajib — di luar AppShell (sesi dibatasi ke /api/auth/* sampai enrol) */}
                  <Route path={MFA_ENROLL_PATH} element={fullPage(<MfaEnrollRequired />)} />
                  <Route path="/no-access" element={fullPage(<NoAccess />)} />

                  {/* ================================================
                      LOYALTY / CRM ROUTES
                  ================================================ */}
                  <Route
                    path="/loyalty/register"
                    element={
                      <ErrorBoundary scope="Loyalty Register">
                        <LoyaltyAuthProvider>{fullPage(<LoyaltyRegister />)}</LoyaltyAuthProvider>
                      </ErrorBoundary>
                    }
                  />
                  <Route
                    path="/loyalty/login"
                    element={
                      <ErrorBoundary scope="Loyalty Login">
                        <LoyaltyAuthProvider>{fullPage(<LoyaltyLogin />)}</LoyaltyAuthProvider>
                      </ErrorBoundary>
                    }
                  />
                  <Route
                    path="/loyalty/password"
                    element={<ErrorBoundary scope="Loyalty Password">{fullPage(<LoyaltyPassword />)}</ErrorBoundary>}
                  />
                  <Route
                    path="/loyalty"
                    element={
                      <ErrorBoundary scope="Loyalty Dashboard">
                        <LoyaltyAuthProvider><RequireLoyaltyAuth>{fullPage(<LoyaltyDashboard />)}</RequireLoyaltyAuth></LoyaltyAuthProvider>
                      </ErrorBoundary>
                    }
                  />
                  <Route
                    path="/loyalty/card"
                    element={
                      <LoyaltyAuthProvider><RequireLoyaltyAuth>{fullPage(<LoyaltyCard />)}</RequireLoyaltyAuth></LoyaltyAuthProvider>
                    }
                  />
                  <Route
                    path="/loyalty/rewards"
                    element={
                      <LoyaltyAuthProvider><RequireLoyaltyAuth>{fullPage(<LoyaltyRewards />)}</RequireLoyaltyAuth></LoyaltyAuthProvider>
                    }
                  />
                  <Route
                    path="/loyalty/history"
                    element={
                      <LoyaltyAuthProvider><RequireLoyaltyAuth>{fullPage(<LoyaltyHistory />)}</RequireLoyaltyAuth></LoyaltyAuthProvider>
                    }
                  />
                  <Route
                    path="/loyalty/profile"
                    element={
                      <LoyaltyAuthProvider><RequireLoyaltyAuth>{fullPage(<LoyaltyProfile />)}</RequireLoyaltyAuth></LoyaltyAuthProvider>
                    }
                  />

                  {/* ================================================
                      ERP PROTECTED ROUTES — each portal wrapped in its own ErrorBoundary
                  ================================================ */}
                  <Route
                    element={
                      <RequireAuth>
                        {fullPage(<ErpLayout />)}
                      </RequireAuth>
                    }
                  >
                    <Route path="/erp" element={inShell(<Home />)} />
                    {/* IA v3 (2026-07): halaman "Pilih Portal" dihapus — semua modul ada di
                        sidebar terpadu. Alias dipertahankan untuk bookmark lama. */}
                    <Route path="/portal-select" element={<Navigate to="/erp" replace />} />
                    {/* Satu halaman persetujuan kanonik: /my-approvals ("Pusat Persetujuan").
                        Path lama per portal di-redirect agar tidak ada 8 URL untuk halaman
                        yang sama (bookmark & link lama tetap jalan). */}
                    <Route path="/my-approvals" element={inShell(<MyApprovals />)} />
                    {/* Dokumen untuk penyetujunya, tanpa guard modul (M-110): hak baca diputuskan server per dokumen. */}
                    <Route path="/my-approvals/pr/:id" element={inShell(<PRDetail />)} />
                    <Route path="/my-approvals/po/:id" element={inShell(<PODetail />)} />
                    <Route path="/my-approvals/payment/:id" element={inShell(<PaymentDetail />)} />
                    {/* Pengajuan Saya: cuti, kasbon, reimburse, lembur, slip gaji (audit 30 Nov F2). */}
                    <Route path="/me" element={inShell(<MyRequests />)} />
                    {/* Keamanan Akun: 2FA TOTP & password (menu pengguna) — semua staf, tanpa izin khusus */}
                    <Route path="/account/security" element={inShell(<AccountSecurity />)} />
                    <Route path="/approvals" element={<Navigate to="/my-approvals" replace />} />
                    <Route path="/hr/approvals" element={<Navigate to="/my-approvals" replace />} />
                    <Route path="/finance/approvals" element={<Navigate to="/my-approvals" replace />} />
                    <Route path="/procurement/approvals" element={<Navigate to="/my-approvals" replace />} />
                    <Route path="/outlet/approvals" element={<Navigate to="/my-approvals" replace />} />
                    <Route path="/owner/approvals" element={<Navigate to="/my-approvals" replace />} />
                    <Route path="/executive/approvals" element={<Navigate to="/my-approvals" replace />} />
                    {/* NOTE: `/admin/approvals` intentionally NOT aliased here — it
                        resolves to the Approval Matrix Builder inside AdminPortal.
                        Admins reach their personal queue via `/my-approvals`. */}
                    {/* Convenience redirects for common bookmarks */}
                    <Route path="/master" element={<Navigate to="/admin/master/items" replace />} />
                    <Route path="/master/*" element={<Navigate to="/admin/master/items" replace />} />
                    <Route
                      path="/executive/*"
                      element={
                        <RequirePortal permPrefix="executive">
                          <ErrorBoundary scope="Executive Portal">
                            <Suspense fallback={<PageLoader />}>
                              <ExecutivePortal />
                            </Suspense>
                          </ErrorBoundary>
                        </RequirePortal>
                      }
                    />
                    <Route
                      path="/finance/*"
                      element={
                        <RequirePortal permPrefix="finance">
                          <ErrorBoundary scope="Finance Portal">
                            <Suspense fallback={<PageLoader />}>
                              <FinancePortal />
                            </Suspense>
                          </ErrorBoundary>
                        </RequirePortal>
                      }
                    />
                    <Route
                      path="/reports/*"
                      element={
                        <RequirePortal permPrefix="reports" anyPerms={REPORT_CENTER_PERMS}>
                          <ErrorBoundary scope="Reports Portal">
                            <Suspense fallback={<PageLoader />}>
                              <ReportsPortal />
                            </Suspense>
                          </ErrorBoundary>
                        </RequirePortal>
                      }
                    />
                    <Route
                      path="/ai/*"
                      element={
                        <RequirePortal permPrefix="ai.agent">
                          <ErrorBoundary scope="Asisten AI">
                            <Suspense fallback={<PageLoader />}>
                              <AIPortal />
                            </Suspense>
                          </ErrorBoundary>
                        </RequirePortal>
                      }
                    />
                    <Route
                      path="/hr/*"
                      element={
                        <RequirePortal permPrefix="hr">
                          <ErrorBoundary scope="HR Portal">
                            <Suspense fallback={<PageLoader />}>
                              <HRPortal />
                            </Suspense>
                          </ErrorBoundary>
                        </RequirePortal>
                      }
                    />
                    <Route
                      path="/inventory/*"
                      element={
                        <RequirePortal permPrefix="inventory">
                          <ErrorBoundary scope="Inventory Portal">
                            <Suspense fallback={<PageLoader />}>
                              <InventoryPortal />
                            </Suspense>
                          </ErrorBoundary>
                        </RequirePortal>
                      }
                    />
                    <Route
                      path="/outlet/*"
                      element={
                        <RequirePortal permPrefix="outlet">
                          <ErrorBoundary scope="Outlet Portal">
                            <Suspense fallback={<PageLoader />}>
                              <OutletPortal />
                            </Suspense>
                          </ErrorBoundary>
                        </RequirePortal>
                      }
                    />
                    <Route
                      path="/owner/*"
                      element={
                        <RequirePortal permPrefix="owner">
                          <ErrorBoundary scope="Owner Portal">
                            <Suspense fallback={<PageLoader />}>
                              <OwnerPortal />
                            </Suspense>
                          </ErrorBoundary>
                        </RequirePortal>
                      }
                    />
                    <Route
                      path="/procurement/*"
                      element={
                        <RequirePortal permPrefix="procurement">
                          <ErrorBoundary scope="Procurement Portal">
                            <Suspense fallback={<PageLoader />}>
                              <ProcurementPortal />
                            </Suspense>
                          </ErrorBoundary>
                        </RequirePortal>
                      }
                    />
                    <Route
                      path="/admin/*"
                      element={
                        <RequirePortal permPrefix="admin">
                          <ErrorBoundary scope="Admin Portal">
                            <Suspense fallback={<PageLoader />}>
                              <AdminPortal />
                            </Suspense>
                          </ErrorBoundary>
                        </RequirePortal>
                      }
                    />
                  </Route>

                  {/* 404 */}
                  <Route path="*" element={fullPage(<NotFound />)} />
                </Routes>
              </Suspense>
            </ErrorBoundary>
          </AuthProvider>
        </BrowserRouter>
        <Toaster position="top-right" />
        <ConfirmDialogHost />
        <PWAInstallBanner />
      </QueryClientProvider>
    </ThemeProvider>
  );
}
