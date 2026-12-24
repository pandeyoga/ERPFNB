/**
 * PR → draf PO (M-133/M-135): baris PO selalu membawa rujukan baris PR (`pr_refs`) supaya server tahu bagian mana yang
 * sudah dipesan, dan satu PO hanya untuk satu toko + satu vendor. Fungsi murni, dipakai PRConsolidation & POForm.
 */

/** Harga baris PR disimpan sebagai `est_cost` (PRForm); nama lain = data lama / draf restock. */
export const lineCost = (ln) => Number(ln.est_cost ?? ln.unit_cost ?? ln.estimated_price ?? 0);
export const lineName = (ln) => ln.item_name || ln.name || "";
const remainingOf = (ln) => Number(ln.qty_remaining ?? ln.qty ?? 0);
const sameText = (a, b) => (a || "").trim().toLowerCase() === (b || "").trim().toLowerCase();

/** Baris PR yang belum (habis) dipesan, siap jadi baris PO. */
export function openPrLines(pr) {
  return (pr.lines || [])
    .map((ln, i) => ({
      item_id: ln.item_id || null, item_name: lineName(ln), qty: remainingOf(ln), unit: ln.unit || "pcs",
      unit_cost: lineCost(ln), pr_refs: [{ pr_id: pr.id, line_index: i }],
    }))
    .filter((ln) => ln.qty > 0);
}

/** PR terpilih → satu kelompok per toko; barang & satuan yang sama dijumlahkan (beda satuan tidak dicampur). */
export function consolidateByOutlet(prs) {
  const groups = new Map();
  for (const pr of prs) {
    const key = pr.outlet_id || "";
    if (!groups.has(key)) groups.set(key, { outlet_id: pr.outlet_id || null, prs: [], byItem: new Map() });
    const g = groups.get(key);
    g.prs.push(pr);
    for (const ln of openPrLines(pr)) {
      const k = `${ln.item_id || lineName(ln).trim().toLowerCase()}|${ln.unit.trim().toLowerCase()}`;
      const cur = g.byItem.get(k) || { ...ln, qty: 0, total_cost: 0, pr_refs: [], sources: [] };
      cur.qty += ln.qty;
      cur.total_cost += ln.qty * ln.unit_cost;
      cur.pr_refs.push(...ln.pr_refs);
      cur.sources.push(pr.doc_no);
      g.byItem.set(k, cur);
    }
  }
  return [...groups.values()].map(({ byItem, ...g }) => {
    const lines = [...byItem.values()].map((l) => ({ ...l, unit_cost: l.qty > 0 ? l.total_cost / l.qty : 0 }));
    return { ...g, lines, total: lines.reduce((s, l) => s + l.total_cost, 0) };
  });
}

const refKey = (ln) => (ln.pr_refs || []).map((r) => `${r.pr_id}:${r.line_index}`).join(",");

/** Baris yang dihapus lalu ditambah lagi secara manual tetap dihitung sebagai barang PR yang sama. */
export function withPrRefs(lines, seed) {
  const used = new Set(lines.map(refKey).filter(Boolean));
  return lines.map((ln) => {
    if (ln.pr_refs?.length || !ln.item_name) return ln;
    const hit = seed.find((s) => !used.has(refKey(s))
      && (ln.item_id && s.item_id ? s.item_id === ln.item_id : sameText(s.item_name, ln.item_name)));
    if (!hit) return ln;
    used.add(refKey(hit));
    return { ...ln, pr_refs: hit.pr_refs };
  });
}

/** Barang PR yang tidak ikut atau dikurangi di PO ini → tetap terbuka di PR. */
export function leftOpen(lines, seed) {
  const now = new Map(withPrRefs(lines, seed).filter((l) => l.pr_refs?.length).map((l) => [refKey(l), l]));
  return seed.flatMap((s) => {
    const ln = now.get(refKey(s));
    if (!ln) return [{ ...s, left: s.qty }];
    const left = sameText(ln.unit, s.unit) ? s.qty - Number(ln.qty || 0) : 0;
    return left > 1e-6 ? [{ ...s, left }] : [];
  });
}

/** Satu PO per vendor: baris dengan vendor alternatif dipisah dari vendor utama. */
export function groupByVendor(form) {
  const groups = new Map();
  form.lines.forEach((ln, idx) => {
    const id = ln._alt_vendor_id || form.vendor_id;
    if (!groups.has(id)) groups.set(id, { vendor_id: id, vendor_name: ln._alt_vendor_id ? ln._alt_vendor_name : form.vendor_name, lines: [], idx: [] });
    groups.get(id).lines.push(ln);
    groups.get(id).idx.push(idx);
  });
  // vendor utama lebih dulu
  return [...groups.values()].sort((a, b) => (b.vendor_id === form.vendor_id) - (a.vendor_id === form.vendor_id));
}

export const prIdsOf = (lines) => [...new Set(lines.flatMap((l) => (l.pr_refs || []).map((r) => r.pr_id)))];
