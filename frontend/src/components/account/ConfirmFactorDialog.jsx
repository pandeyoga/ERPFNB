/** ConfirmFactorDialog — pemilik akun membuktikan diri sebelum aksi 2FA sensitif (nonaktifkan, buat ulang kode
 *  pemulihan): kode 6 digit aplikasi autentikator ATAU password. `onConfirm(body)` → Promise; galat = tetap terbuka. */
import { useEffect, useState } from "react";
import { Loader2 } from "lucide-react";
import {
  Dialog, DialogContent, DialogHeader, DialogTitle, DialogDescription, DialogFooter,
} from "@/components/ui/dialog";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import OtpCodeInput, { OTP_LENGTH } from "./OtpCodeInput";

export default function ConfirmFactorDialog({
  open, onOpenChange, title, description, confirmLabel = "Konfirmasi", destructive = false, onConfirm,
  testId = "mfa-confirm-dialog", children,
}) {
  const [mode, setMode] = useState("code");      // code | password
  const [code, setCode] = useState("");
  const [password, setPassword] = useState("");
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    if (!open) { setCode(""); setPassword(""); setMode("code"); setBusy(false); }
  }, [open]);

  const ready = mode === "code" ? code.length === OTP_LENGTH : password.length > 0;

  const submit = async (e, codeOverride) => {
    e?.preventDefault?.();
    const c = codeOverride ?? code;
    if (busy || (mode === "code" ? c.length !== OTP_LENGTH : !password)) return;
    setBusy(true);
    try {
      await onConfirm(mode === "code" ? { code: c } : { password });
    } catch {
      setCode("");   // pemanggil sudah menampilkan pesan galat
    } finally {
      setBusy(false);
    }
  };

  return (
    <Dialog open={open} onOpenChange={(v) => !busy && onOpenChange(v)}>
      <DialogContent className="max-w-md" data-testid={testId}>
        <DialogHeader>
          <DialogTitle>{title}</DialogTitle>
          {description && <DialogDescription>{description}</DialogDescription>}
        </DialogHeader>
        {children}
        <form onSubmit={submit} className="space-y-3">
          {mode === "code" ? (
            <div className="space-y-1.5">
              <Label htmlFor={`${testId}-code`}>Kode 6 digit dari aplikasi autentikator</Label>
              <OtpCodeInput id={`${testId}-code`} value={code} onChange={setCode} autoFocus disabled={busy}
                            onComplete={(v) => submit(null, v)} testId={`${testId}-code`} />
            </div>
          ) : (
            <div className="space-y-1.5">
              <Label htmlFor={`${testId}-password`}>Password akun</Label>
              <Input id={`${testId}-password`} type="password" autoComplete="current-password" value={password}
                     onChange={(e) => setPassword(e.target.value)} autoFocus disabled={busy}
                     data-testid={`${testId}-password`} />
            </div>
          )}
          <Button type="button" variant="link" size="sm" className="px-0"
                  onClick={() => { setMode((m) => (m === "code" ? "password" : "code")); setCode(""); setPassword(""); }}
                  aria-pressed={mode === "password"} data-testid={`${testId}-toggle`}>
            {mode === "code" ? "Pakai password" : "Pakai kode aplikasi"}
          </Button>
          <DialogFooter>
            <Button type="button" variant="outline" onClick={() => onOpenChange(false)} disabled={busy}
                    data-testid={`${testId}-cancel`}>
              Batal
            </Button>
            <Button type="submit" variant={destructive ? "destructive" : "default"} disabled={busy || !ready}
                    data-testid={`${testId}-submit`}>
              {busy && <Loader2 className="animate-spin" />}
              {confirmLabel}
            </Button>
          </DialogFooter>
        </form>
      </DialogContent>
    </Dialog>
  );
}
