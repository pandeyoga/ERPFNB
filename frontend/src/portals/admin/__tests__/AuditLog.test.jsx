/** Audit Log — aksi tampil berlabel Indonesia (kode mentah di tooltip), filter di dalam kartu tabel. */
import { render, screen, within } from "@testing-library/react";
import AuditLog from "../AuditLog";

const mockGet = jest.fn();
jest.mock("@/lib/api", () => ({
  __esModule: true,
  default: { get: (...a) => mockGet(...a) },
  unwrap: (res) => res?.data?.data,
}));
jest.mock("@/components/shared/InlineHelp", () => ({ InlineHelp: () => null }));

const row = (id, action, entity = "auth") => ({ id, action, entity_type: entity, entity_id: `e-${id}`, user_id: "u1",
  user_name: "Admin", timestamp: "2026-12-20T03:00:00Z" });

test("aksi 2FA & kebijakan AI berlabel; kode mentah di title; toolbar di dalam kartu tabel", async () => {
  mockGet.mockResolvedValue({ data: { data: [row("a1", "mfa_enable"), row("a2", "mfa_reset", "user"),
    row("a3", "update", "ai_policy"), row("a4", "aksi_baru_x")], meta: { total: 4, per_page: 50 } } });
  render(<AuditLog />);
  // tabel desktop (kartu mobile memuat pill yang sama)
  const pill = (id) => within(screen.getByTestId(`audit-row-${id}`)).getByTestId(`audit-action-${id}`);
  await screen.findByTestId("audit-row-a1");
  expect(pill("a1")).toHaveTextContent("2FA diaktifkan");
  expect(pill("a1")).toHaveAttribute("title", "mfa_enable");
  expect(pill("a2")).toHaveTextContent("2FA direset admin");
  expect(pill("a2").className).toMatch(/text-red-800/);
  expect(pill("a3")).toHaveTextContent("Diedit");
  expect(pill("a4")).toHaveTextContent("Aksi baru x");

  const card = screen.getByTestId("audit-table-card");
  expect(within(card).getByTestId("audit-toolbar")).toBeInTheDocument();
  expect(within(card).getByTestId("audit-filter-action")).toHaveAttribute("list", "audit-action-codes");
  expect(document.querySelector("#audit-action-codes option[value='mfa_verify_failed']")).toHaveTextContent("Kode 2FA salah");
});
