/** Jenis objek PPh 23 / 4(2) beserta tarifnya untuk form Payment & template Payment Run.
 *
 * Satu sumber: `GET /tax/types?date=<tanggal bayar>` (backend `services/tax_rules_id.WITHHOLDING_OBJECTS`, berlaku
 * menurut tanggal). Status muat dibedakan dari "daftar kosong": dulu kegagalan memuat tampil sebagai daftar kosong,
 * sehingga Payment "ber-PPh" bisa tersimpan dengan tarif 0% dan vendor dibayar penuh.
 */
import { useCallback, useEffect, useState } from "react";
import api, { unwrap } from "@/lib/api";
import { todayJakartaISO, fmtPct } from "@/lib/format";

const EMPTY = { pph23: [], pph42: [] };

/** → { status: "loading" | "ready" | "error", types: { pph23, pph42 }, reload } */
export function useWithholdingTypes(date) {
  const day = date || todayJakartaISO();
  const [state, setState] = useState({ status: "loading", types: EMPTY });
  const [attempt, setAttempt] = useState(0);
  useEffect(() => {
    let alive = true;
    // daftar tanggal sebelumnya tetap tampil selama memuat (tanpa kedip); `status` yang menahan simpan
    setState(s => ({ ...s, status: "loading" }));
    api.get(`/tax/types?date=${encodeURIComponent(day)}`)
      .then(res => {
        const d = unwrap(res);
        if (!Array.isArray(d?.pph23_service_types) || !Array.isArray(d?.pph42_service_types)) throw new Error("respons /tax/types tidak lengkap");
        if (alive) setState({ status: "ready", types: { pph23: d.pph23_service_types, pph42: d.pph42_service_types } });
      })
      .catch(() => { if (alive) setState({ status: "error", types: EMPTY }); });
    return () => { alive = false; };
  }, [day, attempt]);
  const reload = useCallback(() => setAttempt(n => n + 1), []);
  return { ...state, reload };
}

/** Alasan potongan PPh belum bisa disimpan; null = boleh. `rate` dalam persen, `selected` = jenis objek terpilih. */
export function withholdingProblem({ whType, status, selected, rate }) {
  if (!whType) return null;
  // PPh 21 (template lama) tidak punya daftar jenis objek di sini — cukup bertarif
  if (whType !== "pph23" && whType !== "pph42") return rate > 0 ? null : "Tarif PPh wajib lebih dari 0%.";
  if (status === "loading") return "Memuat jenis & tarif PPh…";
  if (status === "error") return "Jenis & tarif PPh gagal dimuat, jadi potongan belum bisa dihitung. Coba muat lagi, atau pilih \"Tidak ada withholding\".";
  if (!selected) return "Pilih Jenis Transaksi PPh yang berlaku pada tanggal pembayaran.";
  if (!(rate > 0) && selected.rate_pct > 0) return `Tarif PPh wajib lebih dari 0% (${selected.label}: ${fmtPct(selected.rate_pct, 2)}).`;
  return null;
}
