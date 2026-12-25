/** Isi Beranda di bawah kotak chat (audit 30 Nov, F1): tombol "Pesan bahan" (M-214) & "Bahan terbuang" (M-194) untuk staf toko, "Perlu tindakan" (persetujuan, usulan AI, temuan) dan
 *  checklist "Siapkan perusahaan" untuk admin di instalasi baru. Data: GET /api/home/summary (tanpa biaya model). */
import { Link } from "react-router-dom";
import { CheckCircle2, ChevronRight, Circle, ClipboardList, Plus, Sparkles, Trash2 } from "lucide-react";
import { useAuth } from "@/lib/auth";
import { canOpenPath } from "@/lib/unifiedNav";
import { cn } from "@/lib/utils";
import { Button } from "@/components/ui/button";
import { DAILY_ORDER_KINDS } from "@/portals/outlet/dailyOrderKinds";

const TONE = {
  danger: "bg-rose-600",
  warning: "bg-amber-500",
  info: "bg-blue-600",
};

/** Bagian yang pesanannya dibuat pengguna ini. Super admin (`*`) tidak dihitung: ia bisa membukanya, tetapi bukan pemesan. */
const ownOrderKinds = (user) => DAILY_ORDER_KINDS.filter((k) => (user?.permissions || []).includes(k.perm));

/** Pekerjaan utama staf dapur/bar/floor: satu ketukan dari Beranda ke formulir pesanan & catatan bahan terbuangnya.
 *  ds-ok: tombol besar (`lg`) karena dipakai di HP di dapur (M-214). */
function OrderShortcut({ kinds, canWaste }) {
  const list = `/outlet/daily-orders?type=${kinds[0].id}`;
  return (
    <div className="grid gap-2 sm:grid-cols-2" data-testid="home-order">
      <Button asChild size="lg">
        <Link to={kinds.length === 1 ? `${list}&new=1` : list} data-testid="home-order-new"><Plus aria-hidden /> Pesan bahan</Link>
      </Button>
      <Button asChild size="lg" variant="outline">
        <Link to={list} data-testid="home-order-list"><ClipboardList aria-hidden /> Lihat pesanan</Link>
      </Button>
      {canWaste && (
        <Button asChild size="lg" variant="outline" className="sm:col-span-2">
          <Link to="/outlet/inventory/waste?new=1" data-testid="home-waste-new"><Trash2 aria-hidden /> Catat bahan terbuang</Link>
        </Button>
      )}
    </div>
  );
}

function ActionList({ items }) {
  return (
    <section className="glass-card p-3" aria-labelledby="home-todo-title" data-testid="home-todo">
      <h3 id="home-todo-title" className="text-sm font-semibold mb-2">Perlu tindakan</h3>
      {!items.length ? (
        <p className="text-sm text-muted-foreground" data-testid="home-todo-empty">Tidak ada yang menunggu Anda saat ini.</p>
      ) : (
        <ul className="divide-y divide-border/60">
          {items.map((it) => (
            <li key={it.id}>
              <Link to={it.path} className="flex items-center gap-2.5 py-2 text-sm hover:text-foreground group" data-testid={`home-todo-${it.id}`}>
                <span className={cn("h-2 w-2 rounded-full shrink-0", TONE[it.tone] || TONE.info)} aria-hidden />
                <span className="flex-1 min-w-0">{it.label}</span>
                <ChevronRight className="h-4 w-4 text-muted-foreground group-hover:text-foreground" aria-hidden />
              </Link>
            </li>
          ))}
        </ul>
      )}
    </section>
  );
}

function SetupChecklist({ steps }) {
  const { user } = useAuth();
  const done = steps.filter((s) => s.done).length;
  const next = steps.find((s) => !s.done);
  return (
    <section className="glass-card p-3" aria-labelledby="home-setup-title" data-testid="home-setup">
      <div className="flex items-baseline justify-between gap-2 mb-2">
        <h3 id="home-setup-title" className="text-sm font-semibold">Siapkan perusahaan</h3>
        <span className="text-xs text-muted-foreground tabular-nums">{done}/{steps.length} selesai</span>
      </div>
      <div className="h-1.5 rounded-full bg-muted overflow-hidden mb-2" aria-hidden>
        <div className="h-full bg-emerald-600" style={{ width: `${Math.round((done / steps.length) * 100)}%` }} />
      </div>
      <ul className="space-y-0.5">
        {steps.map((s) => {
          const open = canOpenPath(user, s.path);
          const body = (
            <>
              {s.done
                ? <CheckCircle2 className="h-4 w-4 text-emerald-700 dark:text-emerald-400 shrink-0" aria-label="Selesai" />
                : <Circle className="h-4 w-4 text-muted-foreground shrink-0" aria-label="Belum" />}
              <span className="flex-1 min-w-0">
                <span className={cn("block", s.done ? "text-muted-foreground line-through decoration-border" : "font-medium")}>{s.label}</span>
                {!s.done && s === next && <span className="block text-xs text-muted-foreground">{s.hint}</span>}
              </span>
              {!s.done && open && <ChevronRight className="h-4 w-4 text-muted-foreground" aria-hidden />}
            </>
          );
          return (
            <li key={s.id}>
              {!s.done && open
                ? <Link to={s.path} className="flex items-start gap-2 rounded-md px-1 py-1.5 text-sm hover:bg-muted" data-testid={`home-setup-${s.id}`}>{body}</Link>
                : <div className="flex items-start gap-2 px-1 py-1.5 text-sm" data-testid={`home-setup-${s.id}`}>{body}</div>}
            </li>
          );
        })}
      </ul>
    </section>
  );
}

export default function HomeWelcome({ summary }) {
  const { user } = useAuth();
  const orderKinds = ownOrderKinds(user);
  const shortcut = orderKinds.length > 0 && (
    <OrderShortcut kinds={orderKinds} canWaste={(user?.permissions || []).includes("outlet.waste.create")} />
  );
  // Tombol pesan tidak menunggu ringkasan: koneksi di dapur bisa lambat
  if (!summary) return shortcut ? <div className="w-full max-w-3xl mx-auto">{shortcut}</div> : null;
  const setup = summary.setup || [];
  const aiOff = summary.ai?.izin && !summary.ai?.aktif;
  return (
    <div className="w-full max-w-3xl mx-auto space-y-3" data-testid="home-welcome">
      {shortcut}
      {aiOff && (
        <p className="flex items-start gap-2 rounded-lg border border-amber-500/30 bg-amber-500/10 px-3 py-2 text-sm text-amber-800 dark:text-amber-400" role="status">
          <Sparkles className="h-4 w-4 mt-0.5 shrink-0" aria-hidden />
          <span>
            Asisten AI belum aktif — kunci Claude (ANTHROPIC_API_KEY) belum diisi.{" "}
            {canOpenPath(user, "/ai/settings")
              ? <Link to="/ai/settings" className="underline underline-offset-2">Buka Pengaturan AI</Link>
              : "Hubungi admin."}
          </span>
        </p>
      )}
      <div className={cn("grid gap-3", setup.length ? "md:grid-cols-2" : "")}>
        <ActionList items={summary.perlu_tindakan || []} />
        {setup.length > 0 && <SetupChecklist steps={setup} />}
      </div>
    </div>
  );
}
