/** PettyCashPolicyEditor — batas belanja kas kecil toko, dijalankan server setiap kali belanja disimpan
 *  (`services/petty_cash_rules.py`, M-382). Kosong = tanpa batas, 0 = semua menunggu persetujuan. */
import RuleEditorShell from "./RuleEditorShell";
import RuleFieldGrid from "./RuleFieldGrid";

export default function PettyCashPolicyEditor(props) {
  return <RuleEditorShell {...props} variant="dialog" size="max-w-2xl" renderBody={(form) => <RuleFieldGrid ruleType="petty_cash_policy" form={form} />} />;
}
