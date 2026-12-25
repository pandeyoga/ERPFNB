/** ControlLimitsEditor — Dialog editor untuk control_limits_policy (batas kontrol lintas modul).
 * Nilai disimpan apa adanya di backend/services/control_limits.py; persen disimpan sebagai rasio (5% → 0,05). */
import { Label } from "@/components/ui/label";
import { QtyInput } from "@/components/shared/NumberInput";
import RuleEditorShell from "./RuleEditorShell";
import { fmtRp } from "@/lib/format";

const FIELDS = [
  { key: "opname_approval_idr", label: "Selisih opname yang harus disahkan (Rp)", rp: true, decimals: 0,
    help: "Selisih di atas nilai ini menunggu disahkan sebelum stok dan pembukuan berubah. Isi 0 bila semua opname harus disahkan." },
  { key: "transfer_loss_approval_idr", label: "Barang kurang antar toko yang harus disetujui (Rp)", rp: true, decimals: 0,
    help: "Alasan selalu wajib. Di atas nilai ini, kekurangan juga harus disetujui manajer gudang." },
  { key: "incentive_max_pct", label: "Insentif paling tinggi (% dari penjualan)", pct: true, decimals: 2,
    help: "Insentif di atas persentase ini ditolak." },
  { key: "advance_max_salary_multiple", label: "Kasbon paling tinggi (kali gaji sebulan)", nullable: true, decimals: 2,
    help: "Dihitung bersama kasbon yang belum lunas. Kosongkan bila tidak ada batas." },
  { key: "cash_deposit_days", label: "Peringatan setoran tunai (hari)", decimals: 0,
    help: "Uang tunai toko yang belum disetor lebih lama dari ini diperingatkan." },
  { key: "card_settlement_days", label: "Peringatan uang kartu/QRIS (hari)", decimals: 0,
    help: "Uang kartu/QRIS yang belum masuk bank lebih lama dari ini diperingatkan." },
];

const shown = (f, v) => (v === null || v === undefined ? "" : f.pct ? Number((v * 100).toFixed(4)) : v);

function parse(f, raw) {
  if (raw === "") return null;
  const n = Number(raw);
  return f.pct ? Number((n / 100).toFixed(6)) : n;
}

export default function ControlLimitsEditor(props) {
  return (
    <RuleEditorShell
      {...props}
      variant="dialog"
      size="max-w-2xl"
      renderBody={({ ruleData, setRuleData }) => (
        <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
          {FIELDS.map((f) => {
            const id = `cl-${f.key.replaceAll("_", "-")}-input`;
            return (
              <div key={f.key}>
                <Label htmlFor={id} className="text-xs md:text-sm font-medium">{f.label}</Label>
                {/* 0 tampil kosong berpetunjuk "0"; belum diisi/tanpa batas dibedakan lewat petunjuknya */}
                <QtyInput
                  id={id}
                  decimals={f.decimals}
                  placeholder={ruleData[f.key] === 0 ? "0" : f.nullable ? "Tanpa batas" : "Belum diisi"}
                  value={shown(f, ruleData[f.key])}
                  onValueChange={(v) => setRuleData({ ...ruleData, [f.key]: parse(f, v) })}
                  data-testid={id}
                />
                <p className="text-xs text-muted-foreground mt-1">
                  {f.rp && ruleData[f.key] > 0 ? <span className="tabular-nums">{fmtRp(ruleData[f.key])}. </span> : null}
                  {f.help}
                </p>
              </div>
            );
          })}
        </div>
      )}
    />
  );
}
