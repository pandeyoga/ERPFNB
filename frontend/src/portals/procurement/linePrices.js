/** Harga perkiraan di form PR = hitungan server yang juga dipakai saat PR disimpan (M-126): pembelian terakhir toko itu dulu.
 *  Dulu form memakai pembelian toko mana pun, jadi harga di layar berbeda dari yang tersimpan dan dari dialog anggaran. */
import { useEffect, useRef } from "react";
import api, { unwrap } from "@/lib/api";

/** Penanda di form saja (tidak dikirim): barang baru dipilih, harganya sedang ditanyakan ke server. */
export const PRICE_PENDING = "pending";
const AUTO = [PRICE_PENDING, "last_purchase", "reference", "offer", "unknown"];
/** Harganya dari server, bukan ketikan pembuat PR → boleh diganti saat toko atau satuannya berubah. */
export const isAutoPrice = (l) => Boolean(l?.item_id) && AUTO.includes(l.price_source);
export const sentPriceSource = (l) => (l.price_source && l.price_source !== PRICE_PENDING ? l.price_source : null);
const keyOf = (l) => `${l.item_id}|${l.unit || ""}`;

/** Panggil `onPrices(isi)` setiap harga perkiraan selesai dibaca; `isi(baris)` = baris dengan harga servernya. */
export function useLinePrices(lines, outletId, onPrices) {
  const apply = useRef(onPrices);
  apply.current = onPrices;
  const wanted = JSON.stringify([...new Map(lines.filter(isAutoPrice).map((l) => [keyOf(l), [l.item_id, l.unit || ""]])).values()].sort());
  useEffect(() => {
    const pairs = JSON.parse(wanted);
    if (!pairs.length) return undefined;
    let alive = true;
    api.get("/procurement/line-prices", { scope: false, params: {
      outlet_id: outletId || undefined, item_ids: pairs.map((p) => p[0]).join(","), units: pairs.map((p) => p[1]).join(","),
    } }).then((r) => {
      if (!alive) return;
      const found = new Map((unwrap(r) || []).map((p) => [keyOf(p), p]));
      apply.current((l) => {
        const p = isAutoPrice(l) && found.get(keyOf(l));
        return p ? { ...l, est_cost: p.unit_cost || "", price_source: p.price_source } : l;
      });
    }).catch(() => {});       // gagal dibaca → kolomnya kosong ("Otomatis"); server tetap mengisinya saat disimpan
    return () => { alive = false; };
  }, [wanted, outletId]);
}
