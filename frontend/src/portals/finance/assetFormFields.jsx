/** Isian bersama aset tetap (Tambah Aset & Detail Aset): toko pemilik, cara perolehan → jurnal, rekening.
 *  UAT M-497 / M-498: dulu form tidak menanyakannya, jadi aset tidak masuk buku besar dan penyusutannya masuk Pusat. */
import { useEffect, useState } from "react";
import { Label } from "@/components/ui/label";
import SimpleSelect from "@/components/shared/SimpleSelect";
import useOutletScope from "@/hooks/useOutletScope";
import api from "@/lib/api";
import { useAuth } from "@/lib/auth";
import { hasSodOverride } from "./cashBankShared";

/** Nilai pilihan "Pusat" di layar; ke server dikirim "" (aset tanpa toko). */
export const PUSAT = "PUSAT";
export const storeToPayload = (v) => (v === PUSAT ? "" : v);
export const storeFromAsset = (asset) => asset?.outlet_id || PUSAT;

const METHODS = {
  paid: {
    label: "Sudah dibayar dari kas/bank", account: "Dibayar dari rekening", pick: "Pilih rekening yang dipakai membayar",
    hint: "Jurnal dibuat otomatis: aset tetap bertambah, saldo rekening ini berkurang.",
  },
  payable: {
    label: "Belum dibayar (hutang)", account: "Akun hutang", pick: "Pilih akun hutang",
    hint: "Jurnal dibuat otomatis: aset tetap dan hutang bertambah. Saat membayar nanti, buat voucher Kas & Bank ke akun hutang yang sama.",
  },
  opening: {
    label: "Aset lama (saldo awal)", account: "Akun modal / saldo awal", pick: "Pilih akun modal / saldo awal",
    hint: "Jurnal dibuat otomatis: aset tetap dan modal bertambah. Saldo kas/bank tidak berubah.",
  },
  recorded: {
    label: "Sudah dicatat di jurnal lain",
    hint: "Tidak ada jurnal yang dibuat. Pilih ini hanya bila harga aset sudah masuk akun Aset Tetap lewat voucher atau jurnal lain. Pembelian lewat PO/GR masuk akun Persediaan, jadi belum termasuk.",
  },
};
const METHOD_OPTIONS = [{ value: "", label: "Pilih cara perolehan...", disabled: true },
  ...Object.entries(METHODS).map(([value, m]) => ({ value, label: m.label }))];

const keyOf = (a) => a.bank_account_id || a.id;

/** Pilihan akun lawan dari server; `data` null = sedang dimuat. */
export function useAcquisitionAccounts(enabled) {
  const [data, setData] = useState(null);
  const [failed, setFailed] = useState(false);
  useEffect(() => {
    if (!enabled) return undefined;
    let alive = true;
    setFailed(false);
    api.get("/assets/acquisition-accounts", { scope: false })
      .then((r) => { if (alive) setData(r.data?.data || {}); })
      .catch(() => { if (alive) { setData({}); setFailed(true); } });
    return () => { alive = false; };
  }, [enabled]);
  return { data, failed };
}

/** Pilihan akun yang berlaku: satu-satunya akun langsung terpilih. */
function pickAccount(accounts, method, account) {
  const list = accounts?.[method] || [];
  return list.find((a) => keyOf(a) === account) || (list.length === 1 ? list[0] : null);
}

/** { error } bila belum lengkap, selain itu { payload } untuk API. */
export function acquisitionPayload({ method, account }, accounts) {
  if (!method) return { error: "Pilih cara perolehan aset" };
  if (method === "recorded") return { payload: { acquisition_method: method } };
  const picked = pickAccount(accounts, method, account);
  if (!picked) return { error: METHODS[method].pick };
  return { payload: { acquisition_method: method, acquisition_credit_id: picked.id } };
}

const Req = () => <span className="text-destructive">*</span>;

export function AssetStoreField({ value, onChange }) {
  const { scopedOutlets, isFullAccess } = useOutletScope("", { form: true });
  return (
    <div className="space-y-1.5">
      <Label htmlFor="asset-store-select">Toko <Req /></Label>
      <SimpleSelect id="asset-store-select" testId="asset-store-select" value={value} onValueChange={onChange}
        options={[
          { value: "", label: "Pilih toko...", disabled: true },
          ...(isFullAccess ? [{ value: PUSAT, label: "Pusat (dipakai bersama)" }] : []),
          ...scopedOutlets.map((o) => ({ value: o.id, label: o.name })),
        ]} />
      <p className="text-xs text-muted-foreground">Penyusutan aset menjadi beban toko ini.</p>
    </div>
  );
}

function AccountSelect({ id, label, list, value, onChange, loading, failed, emptyText }) {
  return (
    <div className="space-y-1.5">
      <Label htmlFor={id}>{label} <Req /></Label>
      <SimpleSelect id={id} testId={id} value={value ? keyOf(value) : ""} onValueChange={onChange} disabled={loading}
        options={[{ value: "", label: loading ? "Memuat akun..." : "Pilih akun...", disabled: true },
          ...list.map((a) => ({ value: keyOf(a), label: a.label }))]} />
      {!loading && list.length === 0 && (
        <p className="text-xs text-muted-foreground" data-testid={`${id}-empty`}>
          {failed ? "Daftar akun gagal dimuat. Tutup lalu buka lagi jendela ini." : emptyText}
        </p>
      )}
    </div>
  );
}

const NO_BANK = "Belum ada rekening yang terhubung ke akun GL. Tambahkan di Kas & Bank › Rekening.";

export function AcquisitionFields({ value, onChange, accounts, failed }) {
  const { user } = useAuth();
  const m = METHODS[value.method];
  return (
    <>
      <div className="space-y-1.5">
        <Label htmlFor="asset-acquisition-method">Cara Perolehan <Req /></Label>
        <SimpleSelect id="asset-acquisition-method" testId="asset-acquisition-method" value={value.method}
          onValueChange={(method) => onChange({ method, account: "" })} options={METHOD_OPTIONS} />
      </div>
      {m?.account ? (
        <AccountSelect id="asset-acquisition-account" label={m.account} list={accounts?.[value.method] || []}
          value={pickAccount(accounts, value.method, value.account)} loading={accounts === null} failed={failed}
          onChange={(account) => onChange({ ...value, account })}
          emptyText={value.method === "paid" ? NO_BANK : "Belum ada akun yang cocok. Tambahkan di COA."} />
      ) : <div className="hidden sm:block" />}
      {m && (
        <p className="text-sm text-muted-foreground sm:col-span-2" data-testid="asset-acquisition-hint">
          {m.hint}{m.account && !hasSodOverride(user) ? " Jurnalnya diajukan dulu dan baru masuk buku besar setelah diposting orang lain." : ""}
        </p>
      )}
    </>
  );
}

/** Rekening penerima hasil penjualan aset (Pelepasan Aset). `value` = id rekening. */
export function ProceedsAccountField({ value, onChange, accounts, failed }) {
  return <AccountSelect id="disposal-account" label="Rekening penerima" list={accounts?.paid || []} loading={accounts === null}
    failed={failed} value={pickAccount(accounts, "paid", value)} onChange={onChange} emptyText={NO_BANK} />;
}
/** id rekening terpilih, atau "" bila belum dipilih. */
export const proceedsAccountId = (accounts, value) => pickAccount(accounts, "paid", value)?.bank_account_id || "";
