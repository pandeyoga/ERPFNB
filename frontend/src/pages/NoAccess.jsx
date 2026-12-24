import { useState } from "react";
import { Home, Lock, LogOut, RefreshCw } from "lucide-react";
import { Button } from "@/components/ui/button";
import { useAuth } from "@/lib/auth";
import { defaultHomePath } from "@/lib/unifiedNav";

/** No Access — akun belum punya portal apa pun, atau punya portal lain tetapi tidak berizin atas halaman yang dibuka. */
export default function NoAccess() {
  const { logout, user } = useAuth();
  const [busy, setBusy] = useState(false);
  const home = defaultHomePath(user);
  const akun = <>Akun {user?.email ? <span className="font-medium text-foreground">{user.email}</span> : "Anda"}</>;

  const handleLogout = async () => {
    setBusy(true);
    try { await logout(); } finally { window.location.href = "/login"; }
  };

  return (
    <div className="min-h-screen flex items-center justify-center px-4 bg-background" data-testid="no-access-page">
      <div className="glass-card p-6 w-full max-w-md text-center">
        <div className="h-12 w-12 mx-auto rounded-[calc(var(--radius)-2px)] bg-amber-500/15 flex items-center justify-center mb-3">
          <Lock className="h-6 w-6 text-amber-800 dark:text-amber-400" />
        </div>
        <h1 className="text-xl md:text-2xl font-semibold leading-tight">{home ? "Halaman Ini Di Luar Akses Anda" : "Akses Belum Tersedia"}</h1>
        <p className="text-sm text-muted-foreground mt-1.5" data-testid="no-access-reason">
          {home
            ? <>{akun} tidak punya izin untuk halaman yang baru dibuka. Menu lain tetap bisa dipakai. Bila memang perlu halaman itu, minta administrator menambah izinnya.</>
            : <>{akun} belum memiliki akses ke portal mana pun. Hubungi administrator untuk meminta akses.</>}
        </p>
        <div className="mt-4 flex flex-col-reverse sm:flex-row items-center justify-center gap-2">
          {home ? (
            <Button onClick={() => window.location.assign(home)} data-testid="no-access-home"><Home /> Kembali ke menu Anda</Button>
          ) : (
            <Button variant="outline" onClick={() => window.location.assign("/erp")} data-testid="no-access-reload">
              <RefreshCw /> Muat ulang
            </Button>
          )}
          <Button variant={home ? "outline" : "default"} onClick={handleLogout} disabled={busy} data-testid="no-access-logout">
            <LogOut /> Keluar &amp; kembali ke Login
          </Button>
        </div>
      </div>
    </div>
  );
}
