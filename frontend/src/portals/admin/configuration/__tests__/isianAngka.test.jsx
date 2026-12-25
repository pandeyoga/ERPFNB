/** Batas kontrol & service charge: angka ditulis seperti orang Indonesia menulisnya. "500.000" bukan 500, "2,5" bukan 25. */
import { fireEvent, render, screen } from "@testing-library/react";
import ControlLimitsEditor from "../ControlLimitsEditor";
import ServiceChargePolicyEditor from "../ServiceChargePolicyEditor";

let mockData;
jest.mock("../RuleEditorShell", () => {
  const { useState: mockState } = require("react");
  return function Shell({ rule, renderBody }) {
    const [ruleData, setRuleData] = mockState(rule.rule_data);
    mockData = ruleData;
    return renderBody({ ruleData, setRuleData, errors: {} });
  };
});
const isi = (id, value) => fireEvent.change(screen.getByTestId(id), { target: { value } });

test("batas kontrol: rupiah bertitik ribuan, persen berkoma, 0 dan kosong tetap berbeda", () => {
  render(<ControlLimitsEditor rule={{ rule_data: { opname_approval_idr: 100000, incentive_max_pct: 0.05, advance_max_salary_multiple: 1 } }} />);
  expect(screen.getByTestId("cl-opname-approval-idr-input")).toHaveValue("100.000");
  expect(screen.getByTestId("cl-incentive-max-pct-input")).toHaveValue("5");
  isi("cl-opname-approval-idr-input", "500.000");
  isi("cl-incentive-max-pct-input", "2,5");
  isi("cl-advance-max-salary-multiple-input", "1,5");
  expect(mockData).toEqual({ opname_approval_idr: 500000, incentive_max_pct: 0.025, advance_max_salary_multiple: 1.5 });
  isi("cl-opname-approval-idr-input", "0");
  isi("cl-advance-max-salary-multiple-input", "");
  expect(mockData).toMatchObject({ opname_approval_idr: 0, advance_max_salary_multiple: null });
  expect(screen.getByTestId("cl-advance-max-salary-multiple-input")).toHaveAttribute("placeholder", "Tanpa batas");
});

test("service charge 0,05 tersimpan 0,05", () => {
  render(<ServiceChargePolicyEditor rule={{ rule_data: {} }} />);
  isi("sc-service-charge-pct", "0,075");
  expect(mockData.service_charge_pct).toBe(0.075);
});
