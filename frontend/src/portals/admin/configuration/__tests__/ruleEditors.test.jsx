/** Formulir & daftar aturan bisnis (M-382): angka yang berlaku beserta asalnya terlihat, hanya yang diubah yang tersimpan, dan aturan
 *  yang bentrok menggantikan yang lama sesudah pengguna diberi tahu. */
import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import api from "@/lib/api";
import { ConfirmDialogHost } from "@/components/shared/confirmDialog";
import AnomalyThresholdEditor from "../AnomalyThresholdEditor";
import ControlLimitsEditor from "../ControlLimitsEditor";
import ControlLimitsPage from "../ControlLimitsPage";
import PettyCashPolicyEditor from "../PettyCashPolicyEditor";
import ConfigurationLayout from "../ConfigurationLayout";
import ServiceChargePolicyEditor from "../ServiceChargePolicyEditor";

let mockPerms = ["*"];
jest.mock("@/lib/auth", () => ({ useAuth: () => ({ user: { permissions: mockPerms } }) }));

jest.mock("react-router-dom", () => ({
  Link: ({ to, children, ...rest }) => <a href={to} {...rest}>{children}</a>,
  useLocation: () => ({ pathname: "/admin/configuration/control-limits" }),
  useSearchParams: () => [new URLSearchParams(""), () => {}],
  useNavigate: () => () => {},
  Outlet: () => null,
}), { virtual: true });
jest.mock("@/lib/api", () => ({
  __esModule: true,
  default: { get: jest.fn(), post: jest.fn(), patch: jest.fn() },
  unwrap: (r) => r.data.data,
  unwrapError: (e) => e.message,
}));

const GROUP = { scope_type: "group", scope_name: "Group", rule_name: "Batas Group" };
const field = (key, value, extra = {}) => ({ field: key, value, above: value, source: GROUP, above_source: GROUP, looser: false, unlimited_ok: false, looser_if: "higher", ...extra });
const LIMITS = [
  field("opname_approval_idr", 100000), field("transfer_loss_approval_idr", 50000), field("incentive_max_pct", 0.03),
  field("advance_max_salary_multiple", 0.5, { unlimited_ok: true }),
  field("cash_deposit_days", 2, { source: null, above_source: null }), field("card_settlement_days", 3, { source: null, above_source: null }),
];
const PETTY = ["approval_threshold", "max_per_txn", "monthly_limit"].map((k) => field(k, null, { unlimited_ok: true, above_source: null, looser_if: null }))
  .concat(field("require_receipt", true, { above_source: null, looser_if: null }));
const overview = (fields, extra = {}) => ({ scope_type: "outlet", scope_id: "o1", scope_name: "Kemang", own_rule: null, applies: true, fields, looser_below: [], ...extra });
const ok = (data) => ({ data: { data } });
const isi = (id, value) => fireEvent.change(screen.getByTestId(id), { target: { value } });
const teks = (id) => screen.getByTestId(id).textContent.replace(/\u00A0/g, " ");

async function buka(Editor, fields, ruleType, rule = {}) {
  api.get.mockResolvedValue(ok(overview(fields)));
  const onSaved = jest.fn();
  render(<><ConfirmDialogHost /><Editor open rule={{ rule_type: ruleType, rule_data: {}, active: true, name: "Kemang", ...rule }}
    scope={{ scope_type: "outlet", scope_id: "o1", name: "Kemang" }} onSaved={onSaved} onClose={jest.fn()} /></>);
  await waitFor(() => expect(screen.getByTestId("config-editor-save-schedule-button")).toBeEnabled());
  return onSaved;
}
const simpan = async () => { fireEvent.click(screen.getByTestId("config-editor-save-schedule-button")); };

beforeEach(() => { jest.clearAllMocks(); api.post.mockResolvedValue(ok({ id: "r9" })); api.patch.mockResolvedValue(ok({ id: "r1" })); });

test("aturan toko baru: angka Group terlihat, hanya yang diubah yang tersimpan", async () => {
  await buka(ControlLimitsEditor, LIMITS, "control_limits_policy");
  expect(screen.getByTestId("config-editor-scope")).toHaveTextContent("Berlaku untuk: Kemang");
  expect(screen.getByTestId("cl-opname-approval-idr-input")).toHaveValue("100.000");
  expect(teks("cl-opname-approval-idr-input-source")).toBe("Mengikuti Group.");
  expect(teks("cl-cash-deposit-days-input-source")).toBe("Mengikuti bawaan aplikasi.");
  isi("cl-cash-deposit-days-input", "4");
  isi("cl-incentive-max-pct-input", "2,5");
  expect(teks("cl-incentive-max-pct-input-source")).toContain("Diatur di sini. Tanpa ini: 3% (Group).");
  await simpan();
  await waitFor(() => expect(api.post).toHaveBeenCalled());
  expect(api.post.mock.calls[0][1].rule_data).toEqual({ cash_deposit_days: 4, incentive_max_pct: 0.025 });
});

test("lebih longgar dari Group diberi tahu, dan bisa kembali mengikuti Group", async () => {
  await buka(ControlLimitsEditor, LIMITS, "control_limits_policy");
  isi("cl-opname-approval-idr-input", "500.000");
  expect(teks("cl-opname-approval-idr-input-source")).toContain("Lebih longgar dari Group (Rp 100.000).");
  isi("cl-advance-max-salary-multiple-input", "");
  expect(teks("cl-advance-max-salary-multiple-input-source")).toContain("Lebih longgar dari Group (0,5 kali gaji).");
  expect(screen.getByTestId("cl-advance-max-salary-multiple-input")).toHaveAttribute("placeholder", "Tanpa batas");
  for (const id of ["cl-opname-approval-idr-input", "cl-advance-max-salary-multiple-input"]) fireEvent.click(screen.getByTestId(`${id}-follow`));
  expect(screen.getByTestId("cl-opname-approval-idr-input")).toHaveValue("100.000");
  await simpan();
  expect(screen.getByTestId("config-editor-data-error")).toHaveTextContent("Belum ada yang diubah");
  expect(api.post).not.toHaveBeenCalled();
});

test("angka yang dikosongkan tidak diam-diam menjadi bawaan", async () => {
  await buka(ControlLimitsEditor, LIMITS, "control_limits_policy", { id: "r1", rule_data: { opname_approval_idr: 80000 } });
  isi("cl-opname-approval-idr-input", "");
  expect(teks("cl-opname-approval-idr-input-source")).toContain("Isi angkanya, atau ikuti Group.");
  await simpan();
  expect(api.patch).not.toHaveBeenCalled();
  isi("cl-opname-approval-idr-input", "0");
  await simpan();
  await waitFor(() => expect(api.patch).toHaveBeenCalled());
  expect(api.patch.mock.calls[0][1].rule_data).toEqual({ opname_approval_idr: 0 });
});

test("kas kecil: 0, kosong (tanpa batas), dan foto struk", async () => {
  await buka(PettyCashPolicyEditor, PETTY, "petty_cash_policy", { rule_data: { approval_threshold: 250000, max_per_txn: 500000 } });
  expect(screen.getByTestId("pc-monthly-limit-input")).toHaveAttribute("placeholder", "Tanpa batas");
  isi("pc-approval-threshold-input", "0");
  isi("pc-max-per-txn-input", "");
  isi("pc-monthly-limit-input", "3.000.000");
  fireEvent.click(screen.getByTestId("pc-require-receipt-switch"));
  await simpan();
  await waitFor(() => expect(api.post).toHaveBeenCalled());
  expect(api.post.mock.calls[0][1].rule_data).toEqual({ approval_threshold: 0, max_per_txn: null, monthly_limit: 3000000, require_receipt: false });
});

test("service charge: hanya potongan L&B/L&D, diketik sebagai persen", async () => {
  await buka(ServiceChargePolicyEditor, [field("lb_pct", 0.05, { looser_if: null }), field("ld_pct", 0, { looser_if: null })], "service_charge_policy");
  expect(screen.queryByTestId("sc-service-charge-pct")).toBeNull();        // belum berpengaruh ke mana pun → tidak ditawarkan
  isi("sc-ld-pct", "1,5");
  expect(teks("sc-preview")).toContain("Dibagi ke karyawan: Rp 4.675.000");
  await simpan();
  await waitFor(() => expect(api.post).toHaveBeenCalled());
  expect(api.post.mock.calls[0][1].rule_data).toEqual({ ld_pct: 0.015 });
});

test("ambang anomali: mematikan satu deteksi tidak menyalin ambang lain", async () => {
  await buka(AnomalyThresholdEditor, [field("sales_deviation.enabled", true, { looser_if: "off" }), field("sales_deviation.sigma_mild", 1.5)], "anomaly_threshold_policy");
  fireEvent.click(screen.getByTestId("sec-sales_deviation-enabled"));
  expect(screen.queryByTestId("sd-sigma-mild")).toBeNull();
  expect(teks("sec-sales_deviation-enabled-source")).toContain("Lebih longgar dari Group (aktif).");
  await simpan();
  await waitFor(() => expect(api.post).toHaveBeenCalled());
  expect(api.post.mock.calls[0][1].rule_data).toEqual({ sales_deviation: { enabled: false } });
});

test("aturan yang bentrok: akibatnya ditanyakan dulu, baru menggantikan", async () => {
  const bentrok = { message: "x", response: { data: { errors: [{ code: "RULE_OVERLAP", message: 'Sudah ada aturan aktif. "Lama" tidak berlaku lagi.' }] } } };
  api.post.mockRejectedValueOnce(bentrok).mockRejectedValueOnce(bentrok);
  const onSaved = await buka(ControlLimitsEditor, LIMITS, "control_limits_policy", { rule_data: { cash_deposit_days: 4 } });
  await simpan();
  expect(await screen.findByTestId("rule-replace-dialog")).toHaveTextContent('"Lama" tidak berlaku lagi.');
  fireEvent.click(screen.getByTestId("rule-replace-dialog-cancel"));
  await waitFor(() => expect(screen.getByTestId("config-editor-save-schedule-button")).toBeEnabled());
  expect(api.post).toHaveBeenCalledTimes(1);
  expect(onSaved).not.toHaveBeenCalled();
  await simpan();
  fireEvent.click(await screen.findByTestId("rule-replace-dialog-confirm"));
  await waitFor(() => expect(onSaved).toHaveBeenCalled());
  expect(api.post.mock.calls.map((c) => c[2].params)).toEqual([{}, {}, { replace: true }]);
});

test("daftar aturan: yang berlaku, asalnya, toko yang lebih longgar, dan aturan lama yang disalin saat diganti", async () => {
  const own = { id: "r1", name: "Batas lama", scope_type: "group", scope_id: "*", rule_type: "control_limits_policy", version: 1, active: true,
    rule_data: { opname_approval_idr: 100000 } };
  api.get.mockImplementation((url) => Promise.resolve(ok(url.endsWith("/effective") ? overview(LIMITS, {
    scope_type: "group", scope_id: "*", scope_name: "Group", own_rule: own,
    looser_below: [{ scope_type: "outlet", scope_id: "o1", scope_name: "Kemang", fields: [{ field: "opname_approval_idr", value: 500000, above: 100000, above_source: GROUP }] }],
  }) : [own, { ...own, id: "r2", name: "Tahun depan", version: 2, effective_from: "2099-01-01" }, { ...own, id: "r3", name: "Kalah", overridden_by: own }])));
  render(<ControlLimitsPage />);
  expect(await screen.findByTestId("config-effective-now")).toHaveTextContent("Yang berlaku sekarang di Group");
  expect(screen.getByTestId("control-limits-seed-defaults-btn")).toBeInTheDocument();
  expect(teks("effective-opname-approval-idr")).toContain("Rp 100.000 · dari Group");
  expect(teks("effective-cash-deposit-days")).toContain("2 hari · dari bawaan aplikasi");
  expect(teks("looser-o1")).toContain("Selisih opname yang harus disahkan: Rp 500.000, sedangkan Group Rp 100.000");
  expect(within(screen.getByTestId("looser-o1")).getByRole("link")).toHaveAttribute("href", "/admin/configuration/control-limits?scope_type=outlet&scope_id=o1");
  expect(screen.getByTestId("config-rule-history-r2")).toHaveTextContent("Terjadwal");
  expect(screen.getByTestId("config-rule-history-r3")).toHaveTextContent("Tidak Dipakai");
  fireEvent.click(screen.getByTestId("control-limits-create-rule-button"));
  expect(await screen.findByTestId("config-editor-replaces")).toHaveTextContent('menggantikan "Batas lama"');
  expect(await screen.findByTestId("cl-opname-approval-idr-input")).toHaveValue("100.000");
  expect(screen.getByTestId("config-editor-effective-from-input")).not.toHaveValue("");
});

test("pemilik: hanya tab Control limits, tanpa tombol yang pasti ditolak", async () => {
  mockPerms = ["admin.control_limits.manage"];
  api.get.mockImplementation((url) => Promise.resolve(ok(url.endsWith("/effective") ? overview(LIMITS, { scope_type: "group", scope_id: "*" }) : [])));
  render(<><ConfigurationLayout /><ControlLimitsPage /></>);
  expect(await screen.findByTestId("control-limits-create-rule-button")).toBeInTheDocument();
  expect(screen.queryByTestId("control-limits-seed-defaults-btn")).toBeNull();
  expect(within(screen.getByTestId("config-tabs")).getAllByRole("tab").map((e) => e.textContent.trim())).toEqual(["Control limits"]);
  mockPerms = ["*"];
});
