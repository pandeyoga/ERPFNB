/** Kas & Bank — data bersama halaman Rekening, Voucher, Pemindahan Dana (audit 30 Nov F3a). */
import { useCallback, useEffect, useState } from "react";
import api, { unwrap, unwrapError, fetchAll } from "@/lib/api";
import { permitted } from "@/lib/portalGate";

export const ACCOUNT_TYPE_OPTIONS = [
  { value: "bank", label: "Bank" },
  { value: "cash", label: "Kas" },
  { value: "petty_cash", label: "Kas kecil" },
  { value: "ewallet", label: "E-wallet" },
];

export const KIND_LABEL = {
  BKM: "Bukti Kas Masuk", BKK: "Bukti Kas Keluar", BBM: "Bukti Bank Masuk", BBK: "Bukti Bank Keluar",
};

export const errMsg = (e, fallback) => unwrapError(e)?.message || fallback;

/** Rekening aktif (+ saldo buku). Rekening milik Group → tanpa konteks toko. */
export function useCashAccounts({ includeInactive = false } = {}) {
  const [accounts, setAccounts] = useState([]);
  const [loading, setLoading] = useState(true);
  const reload = useCallback(async () => {
    setLoading(true);
    try {
      const r = await api.get("/finance/cash-bank/accounts", {
        params: includeInactive ? { include_inactive: true } : {}, scope: false,
      });
      setAccounts(unwrap(r) || []);
    } catch (e) { setAccounts([]); }
    finally { setLoading(false); }
  }, [includeInactive]);
  useEffect(() => { reload(); }, [reload]);
  return { accounts, loading, reload };
}

/** Akun COA yang bisa diposting; `types` membatasi jenis akun (mis. ["asset"]). */
export function usePostableCoa(types) {
  const [coas, setCoas] = useState([]);
  const key = (types || []).join(",");
  useEffect(() => {
    let alive = true;
    fetchAll("/master/chart-of-accounts").then((r) => {
      if (!alive) return;
      const only = key ? key.split(",") : null;
      const rows = (unwrap(r) || []).filter((c) => c.is_postable !== false && c.active !== false && !c.deleted_at
        && (!only || only.includes(c.type)));
      setCoas(rows.sort((a, b) => String(a.code).localeCompare(String(b.code))));
    }).catch(() => {});
    return () => { alive = false; };
  }, [key]);
  return coas;
}

/** Filter periode: "Semua periode" + 12 bulan terakhir (YYYY-MM). */
export function periodOptions(count = 12) {
  const out = [{ value: "", label: "Semua periode" }];
  const d = new Date();
  for (let i = 0; i < count; i += 1) {
    const x = new Date(d.getFullYear(), d.getMonth() - i, 1);
    const v = `${x.getFullYear()}-${String(x.getMonth() + 1).padStart(2, "0")}`;
    out.push({ value: v, label: x.toLocaleDateString("id-ID", { month: "long", year: "numeric" }) });
  }
  return out;
}

export const coaOption = (c) => ({ value: c.id, label: `${c.code} — ${c.name}` });
export const accountOption = (a) => ({ value: a.id, label: `${a.name} (${a.type_label})` });

/** Izin menyetujui nominal tertentu (di atas ambang perlu approve_high). */
export function canApproveAmount(user, amount, threshold) {
  if (permitted(user, "finance.voucher.approve_high")) return true;
  return permitted(user, "finance.voucher.approve") && Number(amount) <= Number(threshold || 0);
}

/** SoD (audit P2-5 / L-42): pembuat dokumen keuangan tidak menyetujui/memposting dokumennya sendiri, kecuali izin
 *  EKSPLISIT `finance.sod.override` — `*` tidak termasuk (sama dengan server, `services/_approval/permissions.py`). */
export const SOD_OVERRIDE = "finance.sod.override";
export const hasSodOverride = (user) => ((user && user.permissions) || []).includes(SOD_OVERRIDE);
export const canDecideOwn = (user, doc) => !doc || !user || doc.created_by !== user.id || hasSodOverride(user);
