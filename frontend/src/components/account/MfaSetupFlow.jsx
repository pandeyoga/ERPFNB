/** MfaSetupFlow — aktivasi 2FA TOTP: (1) pindai QR / ketik kunci manual di aplikasi autentikator, (2) password akun,
 *  (3) kode 6 digit, lalu simpan 10 kode pemulihan (sekali tampil). API: POST /auth/mfa/setup → POST /auth/mfa/enable.
 *
 *  Password wajib (juga di alur wajib-enrol): sesi yang dibajak tidak boleh cukup untuk memasang autentikator orang lain.
 *  Setelah aktif server mengganti sesi ini (cookie baru) dan mengakhiri sesi lain. `onDone()` dipanggil setelah pengguna
 *  mengonfirmasi kode pemulihan sudah disimpan (profil dimuat ulang dulu lewat `refreshMe`). Dipakai di Keamanan Akun
 *  (pages/AccountSecurity) dan layar aktivasi wajib (pages/MfaEnrollRequired). */
import { useEffect, useRef, useState } from "react";
import { QRCodeSVG } from "qrcode.react";
import { Copy, Loader2, ShieldCheck, Smartphone } from "lucide-react";
import { toast } from "sonner";
import api, { unwrap, unwrapError } from "@/lib/api";
import { useAuth } from "@/lib/auth";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import OtpCodeInput, { OTP_LENGTH } from "./OtpCodeInput";
import RecoveryCodesPanel from "./RecoveryCodesPanel";

export default function MfaSetupFlow({ onDone, onCancel, autoStart = false, startLabel = "Aktifkan 2FA", testId = "mfa-setup" }) {
  const { refreshMe } = useAuth();
  const [setup, setSetup] = useState(null);       // {secret, secret_display, otpauth_uri, issuer, account}
  const [password, setPassword] = useState("");
  const [code, setCode] = useState("");
  const passwordRef = useRef(null);
  const [busy, setBusy] = useState(false);
  const [codes, setCodes] = useState(null);

  const start = async () => {
    setBusy(true);
    try {
      setSetup(unwrap(await api.post("/auth/mfa/setup")));
      setCode("");
    } catch (e) {
      toast.error(unwrapError(e));
    } finally {
      setBusy(false);
    }
  };

  const enable = async (e, codeOverride) => {
    e?.preventDefault?.();
    const c = codeOverride ?? code;
    if (busy || c.length !== OTP_LENGTH) return;
    if (!password) { passwordRef.current?.focus(); return; }   // kode terisi dulu: jangan kirim tanpa password
    setBusy(true);
    try {
      const data = unwrap(await api.post("/auth/mfa/enable", { password, code: c }));
      setPassword("");
      setCodes(data.recovery_codes || []);
      toast.success("2FA aktif. Simpan kode pemulihan Anda.");
    } catch (err) {
      const errCode = err.response?.data?.errors?.[0]?.code;
      toast.error(unwrapError(err));
      setCode("");   // kode hanya berlaku ±30 detik → selalu diketik ulang
      if (errCode === "INVALID_CREDENTIALS") setPassword("");
      if (errCode === "MFA_SETUP_EXPIRED") setSetup(null);
    } finally {
      setBusy(false);
    }
  };

  // autoStart: langsung buat rahasia (sekali per mount — StrictMode tidak boleh membuat dua rahasia)
  const started = useRef(false);
  useEffect(() => {
    if (autoStart && !started.current) { started.current = true; start(); }
  }, [autoStart]);

  const finish = async () => {
    await refreshMe?.();
    onDone?.();
  };

  const copyKey = async () => {
    try {
      await navigator.clipboard.writeText(setup.secret);
      toast.success("Kunci disalin");
    } catch {
      toast.error("Gagal menyalin — ketik kunci secara manual");
    }
  };

  if (codes) {
    return <RecoveryCodesPanel codes={codes} account={setup?.account} onDone={finish} testId={`${testId}-recovery`} />;
  }

  if (!setup) {
    if (autoStart && busy) {
      return (
        <div className="flex items-center gap-2 text-sm text-muted-foreground" data-testid={testId}>
          <Loader2 className="h-4 w-4 animate-spin" /> Menyiapkan kode QR…
        </div>
      );
    }
    return (
      <div className="flex flex-wrap items-center gap-2" data-testid={testId}>
        <Button onClick={start} disabled={busy} data-testid={`${testId}-start`}>
          {busy ? <Loader2 className="animate-spin" /> : <ShieldCheck />} {startLabel}
        </Button>
        {onCancel && (
          <Button variant="ghost" onClick={onCancel} disabled={busy} data-testid={`${testId}-cancel`}>Batal</Button>
        )}
      </div>
    );
  }

  return (
    <form onSubmit={enable} className="space-y-4" data-testid={testId}>
      <ol className="space-y-4 text-sm">
        <li className="space-y-2">
          <div className="flex items-center gap-2 font-medium">
            <Smartphone className="h-4 w-4 text-muted-foreground" />
            1. Pindai kode QR dengan aplikasi autentikator
          </div>
          <p className="text-xs md:text-sm text-muted-foreground">
            Mis. Google Authenticator, Microsoft Authenticator, Aegis, atau 1Password. Tidak bisa memindai? Ketik kunci di
            bawah (tipe: berbasis waktu).
          </p>
          <div className="flex flex-wrap items-center gap-4">
            <div className="rounded-lg border border-border bg-background p-2" data-testid={`${testId}-qr`}>
              {/* QR butuh latar terang agar terbaca kamera, juga di mode gelap */}
              <QRCodeSVG value={setup.otpauth_uri} size={160} marginSize={2} bgColor="#ffffff" fgColor="#000000"
                         title={`QR 2FA ${setup.issuer}`} />
            </div>
            <div className="space-y-1 min-w-0">
              <div className="text-[11px] uppercase tracking-wide text-muted-foreground font-semibold">Kunci manual</div>
              <code className="block font-mono text-sm tracking-wider break-all select-all" data-testid={`${testId}-secret`}>
                {setup.secret_display}
              </code>
              <div className="text-xs text-muted-foreground">Akun: {setup.account} · {setup.issuer}</div>
              <Button type="button" variant="outline" size="sm" onClick={copyKey} data-testid={`${testId}-copy-key`}>
                <Copy /> Salin kunci
              </Button>
            </div>
          </div>
        </li>
        <li className="space-y-2">
          <Label htmlFor={`${testId}-password`} className="font-medium">2. Masukkan password akun Anda</Label>
          <Input ref={passwordRef} id={`${testId}-password`} type="password" autoComplete="current-password" value={password}
                 onChange={(e) => setPassword(e.target.value)} disabled={busy} autoFocus className="max-w-xs"
                 data-testid={`${testId}-password`} />
        </li>
        <li className="space-y-2">
          <Label htmlFor={`${testId}-code`} className="font-medium">3. Masukkan kode 6 digit yang tampil di aplikasi</Label>
          <OtpCodeInput id={`${testId}-code`} value={code} onChange={setCode} onComplete={(v) => enable(null, v)}
                        disabled={busy} testId={`${testId}-code`} />
        </li>
      </ol>
      <div className="flex flex-wrap items-center gap-2">
        <Button type="submit" disabled={busy || !password || code.length !== OTP_LENGTH}
                data-testid={`${testId}-enable`}>
          {busy && <Loader2 className="animate-spin" />} Verifikasi &amp; aktifkan
        </Button>
        <Button type="button" variant="ghost" onClick={() => { setSetup(null); setPassword(""); onCancel?.(); }} disabled={busy}
                data-testid={`${testId}-cancel`}>
          Batal
        </Button>
      </div>
    </form>
  );
}
