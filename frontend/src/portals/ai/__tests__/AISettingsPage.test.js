/** AISettingsPage — simpan kebijakan: hanya field yang berubah + versi yang dilihat; 409 basi → pesan & muat ulang. */
import { act, createElement } from "react";
import { createRoot } from "react-dom/client";

const mockGet = jest.fn();
const mockPut = jest.fn();
jest.mock("@/lib/api", () => ({
  __esModule: true,
  default: { get: (...a) => mockGet(...a), put: (...a) => mockPut(...a) },
  unwrap: (r) => r?.data?.data ?? null,
  unwrapError: (e) => e.response?.data?.errors?.[0]?.message || e.message,
}));
jest.mock("@/lib/auth", () => ({ useAuth: () => ({ user: { permissions: [] }, can: () => false }) }));
jest.mock("@/lib/unifiedNav", () => ({ canOpenPath: () => false }));
jest.mock("react-router-dom", () => ({
  Link: ({ children }) => children, useLocation: () => ({ pathname: "/ai/settings", search: "" }), useNavigate: () => () => {},
}), { virtual: true });
jest.mock("@/contexts/tour", () => ({ useTour: () => ({}) }));
jest.mock("@/components/shared/PageHeader", () => ({ __esModule: true, default: ({ title }) => title }));
jest.mock("sonner", () => ({ toast: { error: jest.fn(), success: jest.fn(), warning: jest.fn() } }));

const { toast } = require("sonner");
const { default: AISettingsPage, changedPayload, toForm } = require("../AISettingsPage");

globalThis.IS_REACT_ACT_ENVIRONMENT = true;
globalThis.ResizeObserver = globalThis.ResizeObserver || class { observe() {} unobserve() {} disconnect() {} };

const POLICY = {
  version: 7, enabled: true, write_actions_enabled: true, monthly_budget_usd: 50, alert_pct: 80, agent_effort: "xhigh",
  agent_max_steps: 15, practice_mode: false, mask_pii: true, retention_days: null, user_monthly_budget_usd: 4,
  feature_budgets_usd: { agent: 20 }, role_overrides: [{ role_id: "r1", role_name: "Kasir", enabled: false, write_actions_enabled: true, budget_mode: "inherit" }],
  quiet_hours: { enabled: true, start: "21:00", end: "07:00" }, roles: [{ id: "r1", name: "Kasir" }], features: [],
};

test("changedPayload: hanya yang berubah + expected_version", () => {
  const form = toForm(POLICY);
  expect(changedPayload(POLICY, form)).toEqual({ expected_version: 7 });
  expect(changedPayload(POLICY, { ...form, enabled: false })).toEqual({ enabled: false, expected_version: 7 });
  expect(changedPayload(POLICY, { ...form, alert_pct: "60", role_overrides: [] })).toEqual({ alert_pct: 60, role_overrides: [], expected_version: 7 });
  expect(changedPayload({ ...POLICY, version: undefined }, form)).toEqual({ expected_version: 0 });
});

describe("halaman", () => {
  let host; let root; let policy;
  const q = (id) => host.querySelector(`[data-testid="${id}"]`);
  const click = async (el) => { await act(async () => { el.click(); }); };
  beforeEach(async () => {
    policy = POLICY;
    mockPut.mockReset();
    mockGet.mockImplementation((url) => (url === "/ai/policy" ? Promise.resolve({ data: { data: policy } })
      : url === "/ai/policy/versions" ? Promise.resolve({ data: { data: [] } }) : Promise.reject(new Error("tidak dipakai"))));
    host = document.createElement("div");
    document.body.appendChild(host);
    root = createRoot(host);
    await act(async () => { root.render(createElement(AISettingsPage)); });
  });
  afterEach(async () => { await act(async () => root.unmount()); host.remove(); });

  test("tombol darurat mengirim enabled saja", async () => {
    mockPut.mockResolvedValue({ data: { data: { ...POLICY, enabled: false, version: 8 } } });
    await click(q("ai-policy-enabled"));
    await click(q("ai-policy-save"));
    expect(mockPut).toHaveBeenCalledWith("/ai/policy", { enabled: false, expected_version: 7 });
    expect(toast.success).toHaveBeenCalled();
  });

  test("versi basi → pesan tetap terlihat, Muat ulang mengambil versi terkini", async () => {
    mockPut.mockRejectedValue({ response: { status: 409, data: { errors: [{ code: "AI_POLICY_STALE", message: "Pengaturan AI sudah diubah admin lain" }] } } });
    await click(q("ai-policy-writes"));
    await click(q("ai-policy-save"));
    expect(q("ai-policy-stale").textContent).toMatch(/sudah diubah admin lain/);
    policy = { ...POLICY, version: 9, enabled: false };
    await click(q("ai-policy-reload"));
    expect(q("ai-policy-stale")).toBeNull();
    expect(q("ai-policy-enabled").getAttribute("aria-checked")).toBe("false");
    await click(q("ai-policy-writes"));
    await click(q("ai-policy-save"));
    expect(mockPut).toHaveBeenLastCalledWith("/ai/policy", { write_actions_enabled: false, expected_version: 9 });
  });

  test("perubahan lain yang tidak ikut tersimpan saat mematikan AI dilaporkan", async () => {
    mockPut.mockResolvedValue({ data: { data: { ...POLICY, enabled: false, version: 8, ignored_fields: ["alert_pct"] } } });
    await click(q("ai-policy-enabled"));
    await click(q("ai-policy-save"));
    expect(toast.warning.mock.calls[0][0]).toMatch(/Ambang peringatan/);
  });
});
