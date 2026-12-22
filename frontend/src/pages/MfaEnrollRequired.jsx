/** MfaEnrollRequired — layar aktivasi 2FA WAJIB (/mfa-setup), di luar AppShell.
 *
 * Peran pengguna termasuk setting MFA_REQUIRED_ROLES tetapi 2FA belum aktif → server hanya melayani /api/auth/* (kode
 * MFA_ENROLL_REQUIRED; lib/api.js & RequireAuth mengarahkan ke sini). Setelah aktif + kode pemulihan disimpan → /erp.
 */
import { Navigate, useNavigate } from "react-router-dom";
import { LogOut, ShieldCheck } from "lucide-react";
import { useAuth } from "@/lib/auth";
import { Button } from "@/components/ui/button";
import MfaSetupFlow from "@/components/account/MfaSetupFlow";

export default function MfaEnrollRequired() {
  const { user, loading, logout } = useAuth();
  const navigate = useNavigate();

  if (loading) return null;
  if (!user) return <Navigate to="/login" replace />;
  // Profil baru dimuat ulang (refreshMe) setelah kode pemulihan dikonfirmasi tersimpan → aman dialihkan.
  if (!user.mfa_enroll_required) return <Navigate to="/erp" replace />;

  const signOut = async () => {
    await logout();
    navigate("/login", { replace: true });
  };

  return (
    <div className="min-h-screen bg-background flex items-center justify-center px-4 py-10" data-testid="mfa-enroll-page">
      <main className="w-full max-w-lg glass-card p-4 space-y-4">
        <div className="flex items-start gap-3">
          <div className="h-9 w-9 rounded-lg bg-muted flex items-center justify-center shrink-0">
            <ShieldCheck className="h-5 w-5" />
          </div>
          <div className="space-y-1 min-w-0">
            <h1 className="text-xl font-semibold leading-tight">Aktifkan verifikasi 2 langkah</h1>
            <p className="text-xs md:text-sm text-muted-foreground">
              Peran Anda wajib memakai 2FA. Selesaikan aktivasi untuk membuka ERP — siapkan HP dengan aplikasi
              autentikator (Google Authenticator, Microsoft Authenticator, Aegis, atau 1Password).
            </p>
          </div>
        </div>
        <div className="space-y-3">
          <p className="text-sm font-medium">Akun: {user.email}</p>
          <MfaSetupFlow
            startLabel="Mulai aktivasi"
            onDone={() => navigate("/erp", { replace: true })}
            testId="mfa-enroll"
          />
        </div>
        <div className="flex justify-end border-t border-border pt-3">
          <Button variant="ghost" size="sm" onClick={signOut} data-testid="mfa-enroll-logout">
            <LogOut /> Keluar
          </Button>
        </div>
      </main>
    </div>
  );
}
