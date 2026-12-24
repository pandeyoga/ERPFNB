/** Kasbon saya: alasan penolakan terlihat dan kasbon yang belum diputuskan bisa dibatalkan (uji lapangan IJ). */
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import MyRequests from "../MyRequests";

const mockPost = jest.fn(() => Promise.resolve({ data: { data: {} } }));
jest.mock("@/lib/api", () => ({
  __esModule: true,
  default: {
    get: (url) => Promise.resolve({ data: { data: url === "/me/profile" ? { tertaut: true, karyawan: { id: "e-1" } } : [
      { id: "k1", doc_no: "EA-1", principal: 500000, status: "awaiting_approval", advance_date: "2026-12-10" },
      { id: "k2", doc_no: "EA-2", principal: 300000, status: "rejected", rejected_reason: "Masih ada cicilan", advance_date: "2026-12-11" },
    ] } }),
    post: (...a) => mockPost(...a),
  },
  unwrap: (r) => r.data.data,
  errMsg: (e, d) => d,
}));
jest.mock("@/lib/auth", () => ({ useAuth: () => ({ user: { email: "staf@contoh.com", permissions: [] } }) }));
jest.mock("react-router-dom", () => ({
  Link: ({ to, children, ...p }) => <a href={to} {...p}>{children}</a>,
  useSearchParams: () => [new URLSearchParams({ tab: "kasbon" }), () => {}],
}), { virtual: true });
jest.mock("@/portals/hr/LeaveRequests", () => ({ __esModule: true, default: () => null }));
jest.mock("@/components/shared/FileDropZone", () => ({ __esModule: true, default: () => null }));
jest.mock("@/components/shared/PageHeader", () => ({ __esModule: true, default: ({ title }) => <h1>{title}</h1> }));
jest.mock("@/components/shared/confirmDialog", () => ({ confirmDialog: () => Promise.resolve(true) }));

test("alasan penolakan tampil, hanya yang belum diputuskan punya tombol Batalkan", async () => {
  render(<MyRequests />);
  expect((await screen.findAllByTestId("me-reject-reason-k2"))[0]).toHaveTextContent("Masih ada cicilan");
  expect(screen.queryByTestId("me-cancel-k2")).toBeNull();
  fireEvent.click(screen.getAllByTestId("me-cancel-k1")[0]);
  await waitFor(() => expect(mockPost).toHaveBeenCalledWith("/me/advances/k1/cancel"));
});
