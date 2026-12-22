import { useEffect, useState } from "react";
import api, { unwrap, MFA_ENROLL_PATH } from "@/lib/api";
import { Navigate, useNavigate, Link } from "react-router-dom";
import { ArrowLeft, Eye, EyeOff, Loader2, ShieldCheck } from "lucide-react";
import { useAuth } from "@/lib/auth";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import OtpCodeInput, { OTP_LENGTH } from "@/components/account/OtpCodeInput";

// Palet hangat brand FnB Group (sama dengan situs publik). Tipografi tetap Inter —
// font display situs publik (Cormorant/Azeret) tidak dimuat di app ERP.
const INK = "#2A231D";               // cokelat gelap lembut (dulu #1C1510 hampir hitam)
const PAPER = "#F8F5EF";
const inkA = (a) => `rgba(42,35,29,${a})`;   // teks: alfa ≥ 0.65 (4,7:1 di atas PAPER); 0.45–0.55 hanya 2,7–3,5:1

/** Tujuan setelah login: sesi yang wajib enrol 2FA (MFA_REQUIRED_ROLES) hanya boleh ke layar aktivasi. */
const afterLoginPath = (u) => (u?.mfa_enroll_required ? MFA_ENROLL_PATH : "/erp");

export default function Login() {
  const { user, login, verifyMfa, loading } = useAuth();
  const navigate = useNavigate();
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [show, setShow] = useState(false);
  const [submitting, setSubmitting] = useState(false);
  // Langkah 2 (2FA): token sementara dari /auth/login + kode 6 digit atau kode pemulihan
  const [mfa, setMfa] = useState(null);
  const [mfaCode, setMfaCode] = useState("");
  const [useRecovery, setUseRecovery] = useState(false);
  const [recoveryCode, setRecoveryCode] = useState("");
  // Panel akun demo hanya bila akun demo bawaan masih berpassword publik (data demo) — tidak di server produksi
  const [showDemo, setShowDemo] = useState(false);
  useEffect(() => {
    api.get("/auth/login-options", { scope: false })
      .then((r) => setShowDemo(!!unwrap(r)?.demo_accounts))
      .catch(() => setShowDemo(false));
  }, []);

  if (!loading && user) {
    return <Navigate to={afterLoginPath(user)} replace />;
  }

  const welcome = (u) => {
    toast.success(`Selamat datang, ${u.full_name}`);
    navigate(afterLoginPath(u), { replace: true });
  };

  const handleSubmit = async (e) => {
    e.preventDefault();
    if (!email || !password) { toast.error("Email dan password wajib diisi"); return; }
    setSubmitting(true);
    const result = await login(email, password);
    setSubmitting(false);
    if (result.ok) {
      welcome(result.user);
    } else if (result.mfa) {
      setMfa(result.mfa);
      setMfaCode("");
      setRecoveryCode("");
      setUseRecovery(false);
    } else {
      toast.error(result.error || "Login gagal");
    }
  };

  const backToPassword = () => {
    setMfa(null);
    setMfaCode("");
    setRecoveryCode("");
    setPassword("");
  };

  const handleVerify = async (e, codeOverride) => {
    e?.preventDefault?.();
    if (!mfa || submitting) return;
    const code = codeOverride ?? mfaCode;
    if (useRecovery ? !recoveryCode.trim() : code.length !== OTP_LENGTH) {
      toast.error(useRecovery ? "Masukkan kode pemulihan" : "Masukkan 6 digit kode dari aplikasi autentikator");
      return;
    }
    setSubmitting(true);
    const result = await verifyMfa(mfa.token, useRecovery ? { recoveryCode: recoveryCode.trim() } : { code });
    setSubmitting(false);
    if (result.ok) {
      welcome(result.user);
      return;
    }
    toast.error(result.error || "Verifikasi gagal");
    if (result.code === "MFA_TOKEN_EXPIRED" || result.code === "MFA_TOKEN_INVALID") backToPassword();
    else setMfaCode("");
  };

  const fillDemo = (which) => {
    const demos = {
      admin:        "admin@fnbgroup.id",
      executive:    "executive@fnbgroup.id",
      finance:      "finance@fnbgroup.id",
      procurement:  "procurement@fnbgroup.id",
      "the-coffeeshop":       "cfs.manager@fnbgroup.id",
    };
    setEmail(demos[which]);
    setPassword("Demo@2026");
  };

  return (
    <div className="min-h-screen flex flex-col items-center justify-center px-4 py-10" style={{ background: PAPER }} data-testid="login-page">
      {/* Very subtle back to website */}
      <div className="mb-6 text-center">
        <Link
          to="/"
          className="text-xs font-medium uppercase tracking-[0.1em] hover:underline transition-colors"
          style={{ color: inkA(0.65) }}
          data-testid="login-back-to-website"
        >
          &larr; fnbgroup.id
        </Link>
      </div>

      {/* Compact form card */}
      <div
        className="w-full max-w-sm bg-white rounded-xl shadow-sm border p-6"
        style={{ borderColor: inkA(0.08) }}
      >
        {/* Header — minimal */}
        <div className="mb-5">
          <p className="text-[11px] font-medium uppercase tracking-[0.2em] mb-2" style={{ color: inkA(0.65) }}>
            FnB Group ERP — Staff Portal
          </p>
          <h1 className="text-xl md:text-2xl font-semibold leading-tight" style={{ color: INK }}>
            {mfa ? "Verifikasi 2 langkah" : "Masuk"}
          </h1>
          <p className="text-xs md:text-sm mt-0.5" style={{ color: inkA(0.65) }}>
            {mfa
              ? (useRecovery
                ? "Masukkan salah satu kode pemulihan yang Anda simpan saat mengaktifkan 2FA."
                : "Buka aplikasi autentikator di HP Anda, lalu masukkan kode 6 digit yang tampil.")
              : "Akses khusus karyawan FnB Group"}
          </p>
        </div>

        {mfa ? (
          <form onSubmit={handleVerify} className="space-y-3" data-testid="login-mfa-step">
            {useRecovery ? (
              <div className="space-y-1">
                <Label htmlFor="login-mfa-recovery" className="text-xs md:text-sm font-medium" style={{ color: inkA(0.7) }}>
                  Kode pemulihan *
                </Label>
                <Input
                  id="login-mfa-recovery"
                  value={recoveryCode}
                  onChange={(e) => setRecoveryCode(e.target.value.toUpperCase())}
                  placeholder="XXXXX-XXXXX"
                  autoComplete="off"
                  autoCapitalize="characters"
                  spellCheck={false}
                  className="font-mono tracking-wider"
                  style={{ background: PAPER, borderColor: inkA(0.15), color: INK }}
                  data-testid="login-mfa-recovery-input"
                  autoFocus
                />
                <p className="text-xs" style={{ color: inkA(0.65) }}>Setiap kode pemulihan hanya bisa dipakai sekali.</p>
              </div>
            ) : (
              <div className="space-y-1">
                <Label htmlFor="login-mfa-code" className="text-xs md:text-sm font-medium" style={{ color: inkA(0.7) }}>
                  Kode 6 digit *
                </Label>
                <OtpCodeInput
                  id="login-mfa-code"
                  value={mfaCode}
                  onChange={setMfaCode}
                  onComplete={(v) => handleVerify(null, v)}
                  disabled={submitting}
                  autoFocus
                  testId="login-mfa-code"
                />
              </div>
            )}

            <Button
              type="submit"
              disabled={submitting}
              className="w-full font-semibold hover:opacity-90"
              style={{ background: INK, color: PAPER }}
              data-testid="login-mfa-submit"
            >
              {submitting ? <Loader2 className="animate-spin" /> : <ShieldCheck />}
              {submitting ? "Memverifikasi…" : "Verifikasi"}
            </Button>
            <div className="flex items-center justify-between gap-2">
              <Button
                type="button"
                variant="ghost"
                size="sm"
                onClick={backToPassword}
                className="hover:bg-black/5"
                style={{ color: inkA(0.65) }}
                data-testid="login-mfa-back"
              >
                <ArrowLeft /> Kembali
              </Button>
              <Button
                type="button"
                variant="link"
                size="sm"
                onClick={() => { setUseRecovery((v) => !v); setMfaCode(""); setRecoveryCode(""); }}
                style={{ color: INK }}
                aria-pressed={useRecovery}
                data-testid="login-mfa-recovery-toggle"
              >
                {useRecovery ? "Pakai kode aplikasi" : "Pakai kode pemulihan"}
              </Button>
            </div>
            <p className="text-xs" style={{ color: inkA(0.65) }}>
              HP hilang dan kode pemulihan habis? Hubungi admin untuk reset 2FA.
            </p>
          </form>
        ) : (
        <form onSubmit={handleSubmit} className="space-y-3">
          <div className="space-y-1">
            <Label htmlFor="login-email" className="text-xs md:text-sm font-medium" style={{ color: inkA(0.7) }}>Email *</Label>
            <Input
              id="login-email"
              type="email"
              autoComplete="username"
              value={email}
              onChange={(e) => setEmail(e.target.value)}
              placeholder="nama@fnbgroup.id"
              style={{ background: PAPER, borderColor: inkA(0.15), color: INK }}
              data-testid="login-email"
              autoFocus
              required
            />
          </div>
          <div className="space-y-1">
            <Label htmlFor="login-password" className="text-xs md:text-sm font-medium" style={{ color: inkA(0.7) }}>Password *</Label>
            <div className="relative">
              <Input
                id="login-password"
                type={show ? "text" : "password"}
                autoComplete="current-password"
                value={password}
                onChange={(e) => setPassword(e.target.value)}
                placeholder="••••••••"
                className="pr-10"
                style={{ background: PAPER, borderColor: inkA(0.15), color: INK }}
                data-testid="login-password"
                required
              />
              <Button
                type="button"
                variant="ghost"
                size="icon-sm"
                onClick={() => setShow((v) => !v)}
                className="absolute right-0.5 top-1/2 -translate-y-1/2 hover:bg-black/5"
                style={{ color: inkA(0.65) }}
                aria-label={show ? "Sembunyikan password" : "Tampilkan password"}
                aria-pressed={show}
                data-testid="login-toggle-password"
              >
                {show ? <EyeOff /> : <Eye />}
              </Button>
            </div>
          </div>

          <Button
            type="submit"
            disabled={submitting}
            className="w-full font-semibold hover:opacity-90"
            style={{ background: INK, color: PAPER }}
            data-testid="login-submit"
          >
            {submitting && <Loader2 className="animate-spin" />}
            {submitting ? "Memproses…" : "Masuk"}
          </Button>
        </form>
        )}

        {/* Demo accounts — hanya bila data demo (lihat showDemo) */}
        {showDemo && !mfa && (
          <div className="mt-4 pt-4" style={{ borderTop: `1px solid ${inkA(0.07)}` }}>
            <p className="text-[11px] font-medium uppercase tracking-[0.08em] mb-2" style={{ color: inkA(0.65) }}>
              Akun demo — password: Demo@2026
            </p>
            <div className="flex flex-wrap gap-1.5">
              {[
                { k: "admin", l: "Admin" },
                { k: "executive", l: "Executive" },
                { k: "finance", l: "Finance" },
                { k: "procurement", l: "Procurement" },
                { k: "the-coffeeshop", l: "Outlet" },
              ].map((d) => (
                <Button
                  key={d.k}
                  type="button"
                  variant="ghost"
                  size="sm"
                  onClick={() => fillDemo(d.k)}
                  className="hover:bg-black/5"
                  style={{ background: inkA(0.04), color: inkA(0.65) }}
                  aria-label={`Isi akun demo ${d.l}`}
                  data-testid={`demo-${d.k}`}
                >
                  {d.l}
                </Button>
              ))}
            </div>
          </div>
        )}
      </div>

      {/* Customer loyalty link */}
      <div className="mt-5 text-center">
        <p className="text-xs" style={{ color: inkA(0.65) }}>Pelanggan FnB Group?</p>
        <Link
          to="/loyalty/login"
          className="text-sm font-medium hover:underline mt-0.5 inline-block"
          style={{ color: INK }}
          data-testid="login-loyalty-link"
        >
          Bergabung Loyalty Program &rarr;
        </Link>
      </div>
    </div>
  );
}
