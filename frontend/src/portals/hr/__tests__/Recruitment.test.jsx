/** Rekrutmen (SEC-13): pemegang izin lihat bisa membaca lowongan & lamaran, hanya pemegang izin kelola yang mengubah. */
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { canOpenPath } from "@/lib/unifiedNav";
import JobApplications from "../JobApplications";
import JobListings from "../JobListings";

const mockApi = { get: jest.fn(), patch: jest.fn() };
let mockPerms = [];
let mockQuery = "";
jest.mock("@/lib/api", () => ({
  __esModule: true,
  default: { get: (...a) => mockApi.get(...a), patch: (...a) => mockApi.patch(...a) },
  unwrap: (r) => r.data,
  unwrapError: (e) => e.message,
}));
jest.mock("@/lib/auth", () => ({ useAuth: () => ({ user: { permissions: mockPerms } }) }));
jest.mock("sonner", () => ({ toast: { error: jest.fn(), success: jest.fn() } }));
jest.mock("@/components/shared/InlineHelp", () => ({ InlineHelp: () => null }));
// react-router-dom v7 memakai subpath "exports" yang belum dibaca Jest 27
jest.mock("react-router-dom", () => ({ Navigate: () => null, useNavigate: () => jest.fn(), useSearchParams: () => [new URLSearchParams(mockQuery), () => {}] }), { virtual: true });

const app = { id: "a1", name: "Pelamar Contoh", email: "pelamar@contoh.com", job_title: "Barista", job_dept: "Beverage",
  status: "new", applied_at: "2026-12-01T03:00:00Z", notes: "" };
const job = { id: "j1", title: "Barista", department: "Beverage", job_type: "Full-time", is_active: true };

beforeEach(() => {
  mockQuery = "";
  mockApi.get.mockReset().mockImplementation(async (url) => (url === "/hr/job-listings"
    ? { data: [job] } : { data: { items: [app], total: 1, status_counts: { new: 1 } } }));
  mockApi.patch.mockReset().mockResolvedValue({ data: { ...app, status: "reviewed" } });
});

const openApplication = async () => {
  render(<JobApplications />);
  fireEvent.click((await screen.findAllByTestId("app-view-a1"))[0]);
  return screen.findByTestId("status-btn-reviewed");
};

test("izin lihat: detail lamaran terbaca, status & catatan terkunci", async () => {
  mockPerms = ["hr.recruitment.read"];
  expect(await openApplication()).toBeDisabled();
  expect(screen.getByTestId("notes-textarea")).toBeDisabled();
  expect(screen.getByTestId("application-read-only")).toBeInTheDocument();
  expect(screen.queryByTestId("save-notes-btn")).toBeNull();
});

test("izin kelola: status lamaran bisa diubah", async () => {
  mockPerms = ["hr.recruitment.manage"];
  fireEvent.click(await openApplication());
  await waitFor(() => expect(mockApi.patch).toHaveBeenCalledWith("/hr/job-applications/a1", { status: "reviewed", notes: "" }));
});

test("lowongan: tombol ubah hanya untuk izin kelola", async () => {
  mockPerms = ["hr.recruitment.read"];
  const { unmount } = render(<JobListings />);
  expect(await screen.findByTestId("job-card-j1")).toBeInTheDocument();
  for (const id of ["create-job-btn", "edit-job-j1", "toggle-job-j1"]) expect(screen.queryByTestId(id)).toBeNull();
  unmount();
  mockPerms = ["hr.recruitment.manage"];
  render(<JobListings />);
  expect(await screen.findByTestId("edit-job-j1")).toBeInTheDocument();
  expect(screen.getByTestId("create-job-btn")).toBeInTheDocument();
});

test("menu rekrutmen mengikuti izin rekrutmen, bukan izin kasbon", () => {
  const can = (...permissions) => ["/hr/job-applications", "/hr/job-listings"].every((p) => canOpenPath({ permissions }, p));
  expect(can("hr.advance.read", "hr.advance.approve", "hr.read")).toBe(false);
  expect(can("hr.recruitment.read")).toBe(true);
  expect(can("hr.recruitment.manage")).toBe(true);
});

test("tautan notifikasi (?id=) langsung membuka lamaran itu; tanpa departemen tidak menyisakan tanda baca", async () => {
  mockPerms = ["hr.recruitment.read"];
  mockQuery = "id=a9";
  mockApi.get.mockImplementation(async (url) => ({ data: url === "/hr/job-applications/a9"
    ? { ...app, id: "a9", name: "Dari Notifikasi", job_dept: null, job_brand: null } : { items: [app], total: 1, status_counts: {} } }));
  render(<JobApplications />);
  expect(await screen.findByText(/Melamar untuk/)).toHaveTextContent(/^Melamar untuk Barista$/);
});
