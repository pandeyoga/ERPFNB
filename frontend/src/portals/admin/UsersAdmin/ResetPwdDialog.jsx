/** ResetPwdDialog — password reset modal. */
import { useState } from "react";
import api from "@/lib/api";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import {
  Dialog, DialogContent, DialogHeader, DialogTitle, DialogFooter, DialogDescription,
} from "@/components/ui/dialog";
import { toast } from "sonner";
import { cn } from "@/lib/utils";

/* ─── Access Level helper ──────────────────────────────────────────── */

function ResetPwdDialog({ target, onClose }) {
  const [pw, setPw] = useState("");
  const [saving, setSaving] = useState(false);
  if (!target) return null;
  const submit = async () => {
    if (pw.length < 8) { toast.error("Min 8 karakter"); return; }
    setSaving(true);
    try {
      await api.post(`/admin/users/${target.id}/reset-password`, { new_password: pw });
      toast.success("Password direset");
      setPw("");
      onClose();
    } catch (e) {
      toast.error("Gagal reset");
    } finally {
      setSaving(false);
    }
  };
  return (
    <Dialog open={!!target} onOpenChange={(o) => !o && onClose()}>
      <DialogContent className="glass-card max-w-md" data-testid="reset-pwd-dialog">
        <DialogHeader>
          <DialogTitle>Reset Password</DialogTitle>
          <DialogDescription>Untuk: {target.full_name} ({target.email})</DialogDescription>
        </DialogHeader>
        <Field label="Password Baru (min 8) *" htmlFor="reset-pwd-input">
          <Input id="reset-pwd-input" type="password" value={pw} onChange={(e) => setPw(e.target.value)}
                 className="glass-input" autoFocus data-testid="reset-pwd-input" />
        </Field>
        <DialogFooter>
          <Button variant="outline" onClick={onClose} data-testid="reset-pwd-cancel">Batal</Button>
          <Button onClick={submit} disabled={saving} data-testid="reset-pwd-save">
            {saving ? "Menyimpan…" : "Reset Password"}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}

/* ─── Helpers ──────────────────────────────────────────────────────── */
function Section({ title, children, badge }) {
  return (
    <div className="space-y-2">
      <div className="flex items-center gap-2">
        <h3 className="text-sm font-semibold">{title}</h3>
        {badge}
      </div>
      {children}
    </div>
  );
}

function Field({ label, children, className, htmlFor }) {
  return (
    <div className={cn("space-y-1.5", className)}>
      <Label htmlFor={htmlFor} className="text-xs md:text-sm font-medium">{label}</Label>
      {children}
    </div>
  );
}

export default ResetPwdDialog;
export { Section, Field };
