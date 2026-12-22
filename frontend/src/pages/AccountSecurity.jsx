/** AccountSecurity — "Keamanan Akun" (/account/security, menu pengguna): verifikasi 2 langkah (2FA TOTP) & password.
 *
 * API: GET /auth/mfa/status, POST /auth/mfa/setup|enable|disable|recovery-codes (backend services/mfa_service.py).
 * Kebijakan wajib 2FA per peran = setting MFA_REQUIRED_ROLES (Admin → Integrations → Lainnya). HP hilang & kode
 * pemulihan habis → admin memakai "Reset 2FA" di Admin → Users.
 */
import { useCallback, useEffect, useState } from "react";
import { useNavigate } from "react-router-dom";
import { KeyRound, RefreshCw, ShieldCheck, ShieldOff } from "lucide-react";
import { toast } from "sonner";
import api, { unwrap, unwrapError, MFA_ENROLL_PATH } from "@/lib/api";
import { useAuth } from "@/lib/auth";
import { formatDateID } from "@/lib/format";
import { Button } from "@/components/ui/button";
import { CardTitle } from "@/components/ui/card";
import PageHeader from "@/components/shared/PageHeader";
import StatusPill from "@/components/shared/StatusPill";
import KeyFacts from "@/components/shared/KeyFacts";
import LoadingState from "@/components/shared/LoadingState";
import ChangePasswordDialog from "@/components/shared/ChangePasswordDialog";
import MfaSetupFlow from "@/components/account/MfaSetupFlow";
import ConfirmFactorDialog from "@/components/account/ConfirmFactorDialog";
import RecoveryCodesPanel from "@/components/account/RecoveryCodesPanel";
import { confirmDialog } from "@/components/shared/confirmDialog";
import {
  Dialog, DialogContent, DialogHeader, DialogTitle, DialogDescription,
} from "@/components/ui/dialog";

export default function AccountSecurity() {
  const { user, refreshMe } = useAuth();
  const navigate = useNavigate();
  const [status, setStatus] = useState(null);
  const [loading, setLoading] = useState(true);
  const [setupOpen, setSetupOpen] = useState(false);
  const [dialog, setDialog] = useState(null);        // 'disable' | 'regen' | 'password' | null
  const [newCodes, setNewCodes] = useState(null);

  const load = useCallback(async () => {
    setLoading(true);
    try {
      setStatus(unwrap(await api.get("/auth/mfa/status")));
    } catch (e) {
      toast.error(unwrapError(e));
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => { load(); }, [load]);

  const disable = async (body) => {
    try {
      const data = unwrap(await api.post("/auth/mfa/disable", body));
      toast.success("2FA dinonaktifkan");
      setDialog(null);
      await refreshMe?.();
      if (data?.mfa_enroll_required) { navigate(MFA_ENROLL_PATH, { replace: true }); return; }
      load();
    } catch (e) {
      toast.error(unwrapError(e));
      throw e;
    }
  };

  const regenerate = async (body) => {
    try {
      const data = unwrap(await api.post("/auth/mfa/recovery-codes", body));
      setDialog(null);
      setNewCodes(data.recovery_codes || []);
    } catch (e) {
      toast.error(unwrapError(e));
      throw e;
    }
  };

  const closeNewCodes = async () => {
    const ok = await confirmDialog({
      title: "Tutup tanpa menyimpan?",
      description: "Kode pemulihan ini tidak bisa ditampilkan lagi. Pastikan sudah disalin atau diunduh.",
      confirmText: "Tutup", cancelText: "Kembali", destructive: true,
    });
    if (ok) { setNewCodes(null); load(); }
  };

  const enabled = !!status?.enabled;
  const left = status?.recovery_codes_left ?? 0;

  return (
    <div className="space-y-3 max-w-3xl" data-testid="account-security-page">
      <PageHeader
        icon={ShieldCheck}
        title="Keamanan Akun"
        subtitle="Verifikasi 2 langkah (2FA) dan password untuk akun Anda."
      />

      <div className="glass-card p-3 md:p-4 space-y-3" data-testid="account-security-mfa-card">
        {/* Aksi kartu di kanan atas (DESIGN_SYSTEM §10.1); langkah aktivasi punya tombolnya sendiri di bawah form */}
        <div className="flex flex-wrap items-start justify-between gap-2">
          <div className="space-y-1 min-w-0">
            <div className="flex flex-wrap items-center gap-2">
              <CardTitle className="text-base">Verifikasi 2 langkah (2FA)</CardTitle>
              {status && <StatusPill status={enabled ? "active" : "inactive"} />}
            </div>
            <p className="text-xs md:text-sm text-muted-foreground">
              Setelah password, login meminta kode 6 digit dari aplikasi autentikator di HP Anda — akun tetap aman walau
              password bocor.
            </p>
          </div>
          {status && enabled && (
            <div className="flex flex-wrap items-center gap-2">
              <Button variant="outline" size="sm" onClick={() => setDialog("regen")} data-testid="account-security-regen">
                <RefreshCw /> Buat ulang kode pemulihan
              </Button>
              <Button variant="outline" size="sm" onClick={() => setDialog("disable")}
                      className="text-destructive hover:text-destructive" data-testid="account-security-disable">
                <ShieldOff /> Nonaktifkan 2FA
              </Button>
            </div>
          )}
          {status && !enabled && !setupOpen && (
            <Button size="sm" onClick={() => setSetupOpen(true)} data-testid="account-security-enable">
              <ShieldCheck /> Aktifkan 2FA
            </Button>
          )}
        </div>

        {loading && !status ? (
          <LoadingState rows={2} />
        ) : enabled ? (
          <>
            <KeyFacts
              testId="account-security-mfa-facts"
              items={[
                { label: "Aktif sejak", value: status.enabled_at ? formatDateID(status.enabled_at) : "—" },
                { label: "Sisa kode pemulihan", value: `${left} dari 10`, numeric: true,
                  testId: "account-security-recovery-left" },
                { label: "Kebijakan", value: status.required_by_policy ? "Wajib untuk peran Anda" : "Opsional" },
              ]}
            />
            {left <= 3 && (
              <p className="text-xs md:text-sm text-amber-800 dark:text-amber-400" data-testid="account-security-low-codes">
                Kode pemulihan tinggal {left}. Buat ulang agar tetap bisa masuk bila HP hilang.
              </p>
            )}
          </>
        ) : (
          <>
            {status?.required_by_policy && (
              <p className="text-xs md:text-sm text-amber-800 dark:text-amber-400">
                2FA wajib untuk peran Anda. Aktifkan sekarang.
              </p>
            )}
            {setupOpen && (
              // Langsung ke langkah QR (tombol "Aktifkan 2FA" di kanan atas kartu sudah menjadi konfirmasi mulai)
              <MfaSetupFlow
                autoStart
                onDone={() => { setSetupOpen(false); load(); }}
                onCancel={() => setSetupOpen(false)}
                testId="account-security-setup"
              />
            )}
          </>
        )}
      </div>

      <div className="glass-card p-3 md:p-4 space-y-3" data-testid="account-security-password-card">
        <div className="flex flex-wrap items-start justify-between gap-2">
          <div className="space-y-1 min-w-0">
            <CardTitle className="text-base">Password</CardTitle>
            <p className="text-xs md:text-sm text-muted-foreground">
              Mengganti password mengakhiri sesi di perangkat lain.{user?.email ? ` Akun: ${user.email}.` : ""}
            </p>
          </div>
          <Button variant="outline" size="sm" onClick={() => setDialog("password")} data-testid="account-security-change-password">
            <KeyRound /> Ubah Password
          </Button>
        </div>
      </div>

      <ConfirmFactorDialog
        open={dialog === "disable"}
        onOpenChange={(v) => setDialog(v ? "disable" : null)}
        title="Nonaktifkan 2FA?"
        description={status?.required_by_policy
          ? "2FA wajib untuk peran Anda: setelah dinonaktifkan Anda langsung diminta mengaktifkannya lagi (mis. di HP baru)."
          : "Login hanya akan memakai password. Sesi di perangkat lain berakhir."}
        confirmLabel="Nonaktifkan"
        destructive
        onConfirm={disable}
        testId="mfa-disable-dialog"
      />
      <ConfirmFactorDialog
        open={dialog === "regen"}
        onOpenChange={(v) => setDialog(v ? "regen" : null)}
        title="Buat ulang kode pemulihan"
        description="10 kode baru dibuat; semua kode lama tidak berlaku lagi."
        confirmLabel="Buat kode baru"
        onConfirm={regenerate}
        testId="mfa-regen-dialog"
      />
      <ChangePasswordDialog open={dialog === "password"} onOpenChange={(v) => setDialog(v ? "password" : null)} />

      <Dialog open={!!newCodes} onOpenChange={(v) => { if (!v) closeNewCodes(); }}>
        <DialogContent className="max-w-md" data-testid="mfa-new-codes-dialog">
          <DialogHeader>
            <DialogTitle>Kode pemulihan baru</DialogTitle>
            <DialogDescription>Kode lama sudah tidak berlaku.</DialogDescription>
          </DialogHeader>
          <RecoveryCodesPanel
            codes={newCodes || []}
            account={user?.email}
            onDone={() => { setNewCodes(null); load(); }}
            testId="mfa-new-codes"
          />
        </DialogContent>
      </Dialog>
    </div>
  );
}
