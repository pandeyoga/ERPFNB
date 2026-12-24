/** Satuan baris PR / RFQ / PO (M-162). Barang dari daftar item → pilihan satuan yang bisa diterima gudang; ketikan bebas
 *  → isian bebas. Dulu selalu isian bebas: "dus" lolos sampai barang datang, lalu seluruh penerimaan ditolak. */
import { useEffect, useState } from "react";
import api, { unwrap } from "@/lib/api";
import { fmtQty } from "@/lib/format";
import { Input } from "@/components/ui/input";
import SimpleSelect from "@/components/shared/SimpleSelect";

const same = (a, b) => (a || "").trim().toLowerCase() === (b || "").trim().toLowerCase();

/** { [item_id]: [{ unit, factor }] } — satuan pertama = satuan dasar. */
export function useItemUnits(itemIds) {
  const [units, setUnits] = useState({});
  const missing = [...new Set(itemIds.filter((id) => id && !(id in units)))].sort().join(",");
  useEffect(() => {
    if (!missing) return undefined;
    let alive = true;
    const put = (found) => alive && setUnits((u) => ({ ...u, ...Object.fromEntries(missing.split(",").map((id) => [id, found[id] || []])) }));
    // gagal dimuat → isian bebas; server tetap memeriksa saat disimpan
    api.get("/procurement/item-units", { params: { item_ids: missing } }).then((r) => put(unwrap(r) || {})).catch(() => put({}));
    return () => { alive = false; };
  }, [missing]);
  return units;
}

/** onChange(satuan, rasio): rasio = isi satuan baru ÷ satuan lama, supaya harga per satuan ikut (kg → karung 25 kg = ×25). */
export default function ItemUnitField({ units, value, onChange, testId, ariaLabel }) {
  if (!units?.length) {
    return (
      <Input value={value || ""} aria-label={ariaLabel} onChange={(e) => onChange(e.target.value, 1)}
        className="glass-input h-9 w-20" data-testid={testId} />
    );
  }
  const base = units[0].unit;
  const current = units.find((u) => same(u.unit, value));
  const options = units.map((u) => ({ value: u.unit, label: u.factor > 1 ? `${u.unit} (${fmtQty(u.factor)} ${base})` : u.unit }));
  if (value && !current) options.push({ value, label: value });
  return (
    <SimpleSelect value={current?.unit || value || base} options={options} ariaLabel={ariaLabel} testId={testId}
      className="glass-input min-w-[5rem]"
      onValueChange={(u) => onChange(u, current ? units.find((x) => x.unit === u).factor / current.factor : 1)} />
  );
}

/** Harga per satuan `from` → per satuan `to` barang ini (`units` dari useItemUnits). null = satuannya tidak sebanding:
 *  harganya tidak boleh dipakai (dulu harga per kg masuk ke baris gram, PO menjadi 1.000 kali lipat). */
export function priceIn(units, price, from, to) {
  if (same(from, to)) return Number(price || 0);
  const factor = (u) => units?.find((x) => same(x.unit, u))?.factor;
  return factor(from) && factor(to) ? rescale(price, factor(to) / factor(from)) : null;
}

/** Harga per satuan setelah satuan diganti. */
export const rescale = (price, ratio) => Math.round(Number(price || 0) * ratio * 100) / 100;
