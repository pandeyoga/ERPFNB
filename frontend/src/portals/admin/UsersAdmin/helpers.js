/** Users/helpers.js — pure helpers + small display components. */
import {
  Store, Globe2,
} from "lucide-react";

/* ─── Access Level helper ──────────────────────────────────────────── */

function isFullAccess(user) {
  const perms = user?.permissions || [];
  return perms.includes("*");
}

function resolveAccessLevel(u, outlets = []) {
  // "full" = assigned to all outlets (or user has global perm)
  const allOutletIds = outlets.map((o) => o.id);
  const hasAll = allOutletIds.length > 0 && allOutletIds.every((id) => (u.outlet_ids || []).includes(id));
  if (!u.outlet_ids || u.outlet_ids.length === 0) return "none";
  if (hasAll || (u.outlet_ids || []).length >= allOutletIds.length) return "full";
  return "partial";
}

/* ─── Badge components ─────────────────────────────────────────────── */
function AccessBadge({ u, outlets = [], brands = [] }) {
  const lvl = resolveAccessLevel(u, outlets);
  if (lvl === "full")
    return (
      <span className="inline-flex items-center gap-1 text-xs px-2 py-0.5 rounded-full bg-green-500/10 text-green-800 dark:text-green-400 font-medium">
        <Globe2 className="h-3 w-3" /> Full Access
      </span>
    );
  if (lvl === "partial") {
    const names = (u.outlet_ids || [])
      .map((id) => outlets.find((o) => o.id === id)?.name)
      .filter(Boolean);
    return (
      <div className="flex flex-wrap gap-1">
        {names.slice(0, 2).map((n) => (
          <span key={n} className="inline-flex items-center gap-1 whitespace-nowrap text-xs px-2 py-0.5 rounded-full bg-amber-500/10 text-amber-800 dark:text-amber-400 font-medium">
            <Store className="h-3 w-3" /> {n}
          </span>
        ))}
        {names.length > 2 && (
          <span className="text-xs text-muted-foreground">+{names.length - 2}</span>
        )}
      </div>
    );
  }
  return (
    <span className="text-xs text-muted-foreground">Tidak ada outlet</span>
  );
}

/* ─── Main component ───────────────────────────────────────────────── */

export { isFullAccess, resolveAccessLevel, AccessBadge };
