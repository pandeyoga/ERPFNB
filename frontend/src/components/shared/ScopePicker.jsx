/** ScopePicker — reusable scope selector for /admin/configuration/* pages.
 * Persists scope_type + scope_id in URL query string for shareable links.
 * Scope types: group | brand | outlet. For 'group' scope_id is implicitly '*'.
 *
 * Toko pada alamat tidak pernah diganti toko lain: selama daftar dimuat (atau gagal dimuat) pilihan di alamat dibiarkan; toko yang
 * memang tidak ada dikosongkan dan pengguna diminta memilih.
 */
import { useCallback, useEffect, useMemo, useState } from "react";
import { useSearchParams } from "react-router-dom";
import { Globe2, Building2, Store, Loader2 } from "lucide-react";
import {
  Select, SelectContent, SelectItem, SelectTrigger, SelectValue,
} from "@/components/ui/select";
import { Button } from "@/components/ui/button";
import { cn } from "@/lib/utils";
import SegmentedFilter from "@/components/shared/SegmentedFilter";

import { fetchAll, unwrap } from "@/lib/api";
const TYPES = [
  { value: "group", label: "Group", icon: Globe2 },
  { value: "brand", label: "Brand", icon: Building2 },
  { value: "outlet", label: "Outlet", icon: Store },
];
export const SCOPE_NOUN = { brand: "brand", outlet: "toko" };

export default function ScopePicker({ className }) {
  const [params, setParams] = useSearchParams();
  const { scope_type: scopeType, scope_id: scopeId } = useScope();
  const noun = SCOPE_NOUN[scopeType];

  const [brands, setBrands] = useState([]);
  const [outlets, setOutlets] = useState([]);
  const [listState, setListState] = useState("loading");     // loading | ready | failed
  const [unknown, setUnknown] = useState("");                 // jenis lingkup yang pilihannya di alamat tidak ditemukan

  const load = useCallback(async () => {
    setListState("loading");
    try {
      const [b, o] = await Promise.all([
        fetchAll("/master/brands", { active: true }),
        fetchAll("/master/outlets", { active: true }),
      ]);
      setBrands(unwrap(b) || []);
      setOutlets(unwrap(o) || []);
      setListState("ready");
    } catch (e) { setListState("failed"); }
  }, []);
  useEffect(() => { load(); }, [load]);

  const options = useMemo(() => {
    if (scopeType === "brand")
      return brands.map((b) => ({ value: b.id, label: b.name, code: b.code }));
    if (scopeType === "outlet")
      return outlets.map((o) => ({
        value: o.id, label: o.name, code: o.code,
        sub: brands.find((b) => b.id === o.brand_id)?.name,
      }));
    return [];
  }, [scopeType, brands, outlets]);

  const select = useCallback((type, id) => setParams((prev) => {
    const next = new URLSearchParams(prev);
    next.set("scope_type", type);
    if (id) next.set("scope_id", id); else next.delete("scope_id");
    return next;
  }, { replace: true }), [setParams]);

  useEffect(() => {
    if (listState !== "ready" || scopeType === "group" || !params.get("scope_id")) return;
    if (options.some((o) => o.value === scopeId)) return;
    setUnknown(scopeType);
    select(scopeType, "");
  }, [listState, scopeType, scopeId, options, params, select]);

  const setType = (type) => { setUnknown(""); select(type, type === "group" ? "*" : ""); };
  const setId = (id) => { setUnknown(""); select(scopeType, id); };

  return (
    <div
      className={cn(
        "flex flex-wrap items-center gap-2 sm:gap-3",
        className,
      )}
      data-testid="config-scope-picker"
    >
      <span className="text-xs uppercase tracking-wide text-muted-foreground mr-1">Scope</span>
      <SegmentedFilter
        value={scopeType}
        onChange={setType}
        ariaLabel="Scope"
        testId="config-scope-type-toggle"
        options={TYPES.map((t) => {
          const Icon = t.icon;
          return { value: t.value, label: <><Icon /> {t.label}</>, testId: `config-scope-type-${t.value}` };
        })}
      />

      {scopeType !== "group" && (
        <div className="min-w-[220px]">
          <Select value={scopeId} onValueChange={setId}>
            <SelectTrigger aria-label={`Pilih ${noun}`} data-testid="config-scope-id-select">
              <SelectValue placeholder={listState === "loading" ? "Memuat…" : `Pilih ${noun}`} />
            </SelectTrigger>
            <SelectContent>
              {listState === "loading" ? (
                <div className="flex items-center gap-2 px-3 py-2 text-sm text-muted-foreground">
                  <Loader2 className="h-3 w-3 animate-spin" /> Memuat…
                </div>
              ) : options.length === 0 ? (
                <div className="px-3 py-2 text-sm text-muted-foreground">Belum ada {noun} aktif</div>
              ) : (
                options.map((o) => (
                  <SelectItem key={o.value} value={o.value} data-testid={`scope-option-${o.value}`}>
                    <div className="flex flex-col">
                      <span>{o.label}</span>
                      {o.sub && (
                        <span className="text-xs text-muted-foreground">{o.sub}</span>
                      )}
                    </div>
                  </SelectItem>
                ))
              )}
            </SelectContent>
          </Select>
        </div>
      )}

      {scopeType !== "group" && listState === "failed" && (
        <span className="inline-flex items-center gap-2 text-xs text-destructive" role="alert" data-testid="config-scope-error">
          Daftar {noun} gagal dimuat.
          <Button size="sm" variant="outline" onClick={load}>Coba lagi</Button>
        </span>
      )}
      {unknown === scopeType && (
        <span className="text-xs text-amber-800 dark:text-amber-400" role="alert" data-testid="config-scope-unknown">
          {noun === "toko" ? "Toko" : "Brand"} pada tautan ini tidak ditemukan atau sudah tidak aktif. Pilih {noun} lain.
        </span>
      )}

      {scopeType === "group" && (
        <span
          className="text-xs px-3 py-1.5 rounded-full bg-foreground/[0.04] text-muted-foreground"
          data-testid="config-scope-summary"
        >
          Berlaku untuk semua group
        </span>
      )}
    </div>
  );
}

/** Lingkup dari alamat. `scope_id` kosong = brand/toko belum dipilih. */
export function useScope() {
  const [params] = useSearchParams();
  const scope_type = SCOPE_NOUN[params.get("scope_type")] ? params.get("scope_type") : "group";
  const id = params.get("scope_id");
  return { scope_type, scope_id: scope_type === "group" ? "*" : id && id !== "*" ? id : "" };
}
