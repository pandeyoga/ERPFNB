/** Kas & Bank — data bersama halaman Rekening, Voucher, Pemindahan Dana (audit 30 Nov F3a). */
import { useCallback, useEffect, useState } from "react";
import api, { unwrap, errMsg, fetchAll } from "@/lib/api";
import { fmtRp } from "@/lib/format";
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

export { errMsg };

/** Rekening aktif (+ saldo buku). Rekening milik Group → tanpa konteks toko. `compareBank` = layar Rekening: + saldo menurut
 *  bank dan akun kas/bank di pembukuan yang belum didaftarkan sebagai rekening (`unregistered`), supaya totalnya lengkap. */
export function useCashAccounts({ includeInactive = false, compareBank = false } = {}) {
  const [accounts, setAccounts] = useState([]);
  const [loading, setLoading] = useState(true);
  const reload = useCallback(async () => {
    setLoading(true);
    try {
      const r = await api.get("/finance/cash-bank/accounts", {
        params: { ...(includeInactive ? { include_inactive: true } : {}), ...(compareBank ? { compare_bank: true } : {}) }, scope: false,
      });
      setAccounts(unwrap(r) || []);
    } catch (e) { setAccounts([]); }
    finally { setLoading(false); }
  }, [includeInactive, compareBank]);
  useEffect(() => { reload(); }, [reload]);
  return { accounts, loading, reload };
}

/** Baris master yang masih aktif — rekening nonaktif ditolak server saat dipakai membayar, jadi tidak ditawarkan. */
export const activeOnly = (rows) => (rows || []).filter((r) => r.active !== false);

/** Total saldo buku: rekening yang berbagi satu akun GL menampilkan saldo yang sama, jadi akunnya dihitung sekali. */
export function sumBookBalance(accounts) {
  const byGl = new Map((accounts || []).filter((a) => a.gl_account_id).map((a) => [a.gl_account_id, Number(a.balance) || 0]));
  return [...byGl.values()].reduce((s, n) => s + n, 0);
}

/** Saldo buku rekening tidak cukup untuk uang keluar `amount` (M-019) → { short, message }, selain itu null. Hitungan
 *  sama dengan server (`cash_bank_service.funds_statuses`): saldo − Payment yang disetujui dan belum dibayar. */
export function fundsShort(account, amount) {
  if (!account || account.balance == null || !(Number(amount) > 0)) return null;
  const committed = Number(account.committed) || 0;
  const short = Number(amount) - (Number(account.balance) - committed);
  if (short <= 0) return null;
  return { short: true, message: `Saldo buku ${account.name} ${fmtRp(account.balance)}${committed
    ? `, dikurangi Payment lain yang sudah disetujui dan belum dibayar ${fmtRp(committed)}` : ""}. Saldo kurang ${fmtRp(short)}.` };
}

const isCashCode = (c) => /^11[01]/.test(String(c.code || ""));   // = backend `cashflow_service._cash_coa_ids`

/** Akun aset yang layak menjadi akun rekening: kelompok Kas & Bank (kode 11xx, atau seinduk dengan akun kas/bank) tanpa akun
 *  piutang, + akun yang sudah terpasang. COA dengan pengkodean lain (tidak ada 110x/111x) → semua akun aset. */
export function cashLikeCoas(coas, currentId) {
  const rows = (coas || []).filter((c) => c.type === "asset");
  const groups = new Set(rows.filter(isCashCode).map((c) => c.parent_id).filter(Boolean));
  if (!rows.some(isCashCode)) return rows;
  return rows.filter((c) => c.id === currentId
    || ((/^11/.test(String(c.code || "")) || groups.has(c.parent_id)) && !/piutang|receivable/i.test(c.name || "")));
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
/** "Simpan & Posting" = membuat, menyetujui, sekaligus dikecualikan dari aturan dua orang. Yang lain hanya mengajukan. */
export const canPostNow = (user, amount, threshold, createPerm) => permitted(user, createPerm) && canApproveAmount(user, amount, threshold)
  && hasSodOverride(user);
export const SUBMIT_LABEL = "Ajukan untuk disetujui";
export const SUBMIT_NOTE = "Sesudah diajukan, dokumen ini baru masuk pembukuan bila disetujui orang lain yang berwenang.";
/** Pembuat, atau yang ikut menyusunnya (`sod_user_ids`: pengubah draf invoice, M-473). */
export const isComposer = (user, doc) => [doc.created_by, ...(doc.sod_user_ids || [])].includes(user?.id);
export const canDecideOwn = (user, doc) => !doc || !user || !isComposer(user, doc) || hasSodOverride(user);
