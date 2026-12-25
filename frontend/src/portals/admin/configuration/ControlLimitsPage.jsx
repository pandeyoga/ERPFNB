import RuleListPage from "./RuleListPage";
import ControlLimitsEditor from "./ControlLimitsEditor";

// Sama dengan DEFAULT_LIMITS di backend/services/control_limits.py (dijaga tests/test_control_limits.py).
export const DEFAULT_DATA = {
  opname_approval_idr: 500_000,
  transfer_loss_approval_idr: 500_000,
  incentive_max_pct: 0.05,
  advance_max_salary_multiple: 1,
  cash_deposit_days: 2,
  card_settlement_days: 3,
};

export default function ControlLimitsPage() {
  return (
    <RuleListPage
      ruleType="control_limits_policy"
      title="Control Limits"
      description="Batas yang butuh orang kedua, batas insentif dan kasbon, dan hari peringatan uang yang belum masuk bank."
      emptyTitle="Belum ada batas khusus di sini"
      emptyDescription="Batas bawaan berlaku: opname dan kiriman antar toko Rp 500.000, insentif 5%, kasbon 1 kali gaji, setoran tunai 2 hari, kartu/QRIS 3 hari."
      EditorComponent={ControlLimitsEditor}
      defaultRuleData={DEFAULT_DATA}
      testIdPrefix="control-limits"
    />
  );
}
