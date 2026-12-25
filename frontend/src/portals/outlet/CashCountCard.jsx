/** Hitung uang tunai di laci (M-228) — bagian dari tutup hari. Angka pembanding baru datang dari server SESUDAH hitungan
 *  disimpan, supaya yang diketik benar-benar hasil hitungan. Selisih wajib beralasan sebelum hari bisa ditutup. */
import { useState } from "react";
import api, { unwrap } from "@/lib/api";
import { Button } from "@/components/ui/button";
import { Label } from "@/components/ui/label";
import { Textarea } from "@/components/ui/textarea";
import CashCountSummary from "@/components/shared/CashCountSummary";
import { MoneyInput } from "@/components/shared/NumberInput";
import { fmtRp } from "@/lib/format";
import { toast } from "sonner";

/** `item`: butir checklist `cash_count` dari server. `onSaved(butir terbaru)`; `onStale()` bila orang lain lebih dulu menyimpan. */
export default function CashCountCard({ item, outletId, date, onSaved, onStale }) {
  const count = item.count;
  const [counting, setCounting] = useState(false);
  const [nominal, setNominal] = useState("");
  const [reason, setReason] = useState("");
  const [saving, setSaving] = useState(false);
  const typing = counting || !count;

  async function save(cashCounts, why) {
    if (saving) return;
    setSaving(true);
    try {
      const next = unwrap(await api.post("/outlet/daily-close/cash-count", { outlet_id: outletId, date, cash_counts: cashCounts, reason: why || null }));
      setCounting(false); setNominal(""); setReason("");
      if (next.ok) toast.success(next.count?.difference ? "Alasan disimpan. Finance diberi tahu." : "Uang laci cocok.");
      else toast.warning("Ada selisih. Hitung ulang, atau isi alasannya.");
      onSaved(next);
    } catch (e) {
      toast.error(e.response?.data?.errors?.[0]?.message || "Hitungan gagal disimpan. Coba lagi.");
      if (e.response?.status === 409) onStale?.();
    } finally {
      setSaving(false);
    }
  }

  return (
    <div className="glass-card p-4" data-testid="dc-cash-count">
      <div className="flex items-center justify-between gap-3 mb-3">
        <h3 className="text-sm md:text-base font-semibold">Hitung uang tunai di laci *</h3>
        {!typing && <Button size="sm" variant="outline" onClick={() => setCounting(true)} disabled={saving} data-testid="dc-cash-recount">Hitung ulang</Button>}
      </div>
      {typing ? (
        <form className="space-y-3" onSubmit={(e) => { e.preventDefault(); if (nominal !== "") save([{ counted_cash: Number(nominal) }]); }}>
          <p className="text-sm text-muted-foreground">
            Hitung semua uang tunai hasil hari ini. Jangan masukkan uang modal laci dan kas kecil. Pembandingnya tampil sesudah disimpan.
          </p>
          <div className="sm:max-w-xs">
            <Label className="text-xs md:text-sm font-medium" htmlFor="dc-cash-input">Uang tunai terhitung</Label>
            <MoneyInput id="dc-cash-input" value={nominal} onValueChange={setNominal} placeholder="Ketik 0 bila tidak ada" className="glass-input mt-1"
              aria-describedby="dc-cash-echo" data-testid="dc-cash-input" />
            <p id="dc-cash-echo" className="mt-1 text-xs text-muted-foreground">{nominal === "" ? "Belum diisi" : fmtRp(Number(nominal), { decimals: 2 })}</p>
          </div>
          <div className="flex flex-wrap gap-2">
            <Button type="submit" disabled={saving || nominal === "" || Number(nominal) < 0} data-testid="dc-cash-save">{saving ? "Menyimpan…" : "Simpan hitungan"}</Button>
            {counting && <Button type="button" variant="ghost" onClick={() => { setCounting(false); setNominal(""); }} disabled={saving}>Batal</Button>}
          </div>
        </form>
      ) : (
        <div className="space-y-3">
          <CashCountSummary count={count} />
          {!item.ok && (
            <div>
              <Label className="text-xs md:text-sm font-medium" htmlFor="dc-cash-reason">Alasan selisih *</Label>
              <Textarea id="dc-cash-reason" value={reason} onChange={(e) => setReason(e.target.value)} className="glass-input mt-1 min-h-[60px]"
                placeholder="Mis: salah memberi kembalian" data-testid="dc-cash-reason" />
              <Button className="mt-2" disabled={saving || !reason.trim()} data-testid="dc-cash-reason-save"
                onClick={() => save(count.counts.map(({ counted_cash, opening_float, label, shift_id, terminal_id }) => ({ counted_cash, opening_float, label, shift_id, terminal_id })), reason.trim())}>
                {saving ? "Menyimpan…" : "Simpan alasan"}
              </Button>
            </div>
          )}
        </div>
      )}
    </div>
  );
}
