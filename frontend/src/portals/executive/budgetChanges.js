/** Ringkasan perubahan matriks budget sebelum disimpan (UAT M-230): budget langsung berlaku, jadi nol yang kelebihan harus
 *  terlihat dulu. Hanya toko yang berubah yang dikirim; toko yang tidak disentuh tidak ikut dibuatkan budget Rp 0. */
import { fmtRp } from "@/lib/format";
import { BUCKETS } from "@/lib/outletBudgetApi";

const FIELDS = [...BUCKETS.map((b) => [`${b}_budget`, b.toUpperCase()]), ["other_budget", "Lain"], ["combined_budget", "Gabungan"]];
const MODE = { per_bucket: "Per-Bucket", combined: "Gabungan" };
const JUMP = 5; // naik/turun ≥ 5 kali lipat → minta periksa jumlah nolnya

const modeOf = (b) => b?.budget_mode || "per_bucket";
const num = (b, key) => Number(b?.[key] || 0);

function jump(from, to) {
  if (!from || !to) return "";
  const x = to > from ? to / from : from / to;
  return x < JUMP ? "" : ` — ${to > from ? "naik" : "turun"} ${Number(x.toFixed(1)).toLocaleString("id-ID")} kali lipat, periksa jumlah nolnya`;
}

/** → [{ outlet, item, lines }] untuk toko yang berubah. `item` = isi kiriman, `lines` = kalimat ringkasan. */
export function budgetChanges(outlets, saved, budgets) {
  return outlets.flatMap((ol) => {
    const before = saved[ol.id];
    const after = budgets[ol.id];
    if (!after) return [];
    const lines = [];
    if (modeOf(before) !== modeOf(after)) lines.push(`Mode ${MODE[modeOf(before)]} → ${MODE[modeOf(after)]}`);
    FIELDS.forEach(([key, label]) => {
      const [from, to] = [num(before, key), num(after, key)];
      if (from !== to) lines.push(`${label} ${fmtRp(from)} → ${fmtRp(to)}${jump(from, to)}`);
    });
    if (!lines.length) return [];
    const item = { outlet_id: ol.id, brand_id: ol.brand_id, budget_mode: modeOf(after) };
    // "Lain" yang tidak diketahui tidak dikirim: server mempertahankan yang sudah ada
    FIELDS.forEach(([key]) => { if (key !== "other_budget" || after[key] != null) item[key] = num(after, key); });
    return [{ outlet: ol, item, lines }];
  });
}
