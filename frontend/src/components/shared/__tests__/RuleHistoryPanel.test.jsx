/** Riwayat Aturan: tiap perubahan batas terlihat sebagai nilai lama → baru, siapa, dan kapan. */
import { fireEvent, render, screen } from "@testing-library/react";
import RuleHistoryPanel from "../RuleHistoryPanel";

const entry = (day, before, after, extra = {}) => ({
  at: `2026-12-${day}T03:00:00+00:00`, by: "u1", by_name: "Rina",
  changes: [{ field: "rule_data.opname_approval_idr", before, after }], ...extra,
});
const rule = (change_log, rule_type = "control_limits_policy") => ({ id: "r1", rule_type, name: "Batas Group", version: 1, active: true, change_log });
const text = () => screen.getByTestId("config-rule-changes-r1").textContent.replace(/\u00A0/g, " ");

test("nilai lama, nilai baru, nama, dan waktu terlihat", () => {
  render(<RuleHistoryPanel items={[rule([entry("25", 500000, 1000000)])]} />);
  expect(text()).toContain("25 Des 2026 10:00 · Rina");
  expect(text()).toContain("Selisih opname yang harus disahkan: Rp 500.000 → Rp 1.000.000");
  expect(screen.getByTestId("config-rule-history-panel")).toHaveTextContent("1 versi · 1 perubahan");
});

test("persen, tanpa batas, bawaan, dan status dibaca sebagai kalimat", () => {
  render(<RuleHistoryPanel items={[rule([entry("25", 0, 0, { by_name: null, changes: [
    { field: "rule_data.incentive_max_pct", before: 0.05, after: 0.075 },
    { field: "rule_data.advance_max_salary_multiple", before: 1, after: null },
    { field: "rule_data.cash_deposit_days", after: 4 },
    { field: "active", before: true, after: false },
  ] })])]} />);
  expect(text()).toContain("Insentif paling tinggi: 5% → 7,5%");
  expect(text()).toContain("Kasbon paling tinggi: 1 kali gaji → tanpa batas");
  expect(text()).toContain("Peringatan setoran tunai: bawaan → 4 hari");
  expect(text()).toContain("Status: Aktif → Diarsipkan");
  expect(text()).toContain("Pengguna yang sudah dihapus");
});

test("hanya tiga terbaru sampai diminta semua", () => {
  render(<RuleHistoryPanel items={[rule(["25", "24", "23", "22"].map((d) => entry(d, 1, 2)))]} />);
  expect(text()).not.toContain("22 Des 2026");
  fireEvent.click(screen.getByTestId("config-rule-changes-toggle-r1"));
  expect(text()).toContain("22 Des 2026");
});

test("aturan tanpa perubahan tampil seperti biasa", () => {
  render(<RuleHistoryPanel items={[rule(undefined)]} />);
  expect(screen.queryByTestId("config-rule-changes-r1")).toBeNull();
  expect(screen.getByTestId("config-rule-history-panel")).toHaveTextContent("1 versi");
});
