/** M-309: formulir kontak benar-benar mengirim; staf membaca, membalas, dan menandai pesannya. */
import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import Contact from "@/pages/public/Contact";
import SiteMessages, { SiteMessagesNotice } from "../SiteMessages";

const mockApi = { get: jest.fn(), post: jest.fn() };
let mockOpen = null;
let mockUser = { permissions: ["crm.site_message.manage", "outlet.manager"] };
jest.mock("react-router-dom", () => ({
  Link: ({ to, children, ...rest }) => <a href={to} {...rest}>{children}</a>,
  useSearchParams: () => [new URLSearchParams(mockOpen ? { open: mockOpen } : {}), jest.fn()], useLocation: () => ({ pathname: "/" }),
}), { virtual: true });
jest.mock("@/lib/api", () => ({
  __esModule: true, default: { get: (...a) => mockApi.get(...a), post: (...a) => mockApi.post(...a) },
  errMsg: (e, f) => e?.response?.data?.errors?.[0]?.message || f,
}));
jest.mock("@/lib/auth", () => ({ useAuth: () => ({ user: mockUser }) }));
jest.mock("sonner", () => ({ toast: { error: jest.fn(), success: jest.fn() } }));
jest.mock("@/components/shared/PageSEO", () => () => null);
jest.mock("@/components/shared/PageHeader", () => ({ __esModule: true, default: ({ title, actions }) => <div><h1>{title}</h1>{actions}</div> }));
jest.mock("../OutletScopeContext", () => ({ useOutletScopeCtx: () => ({ outletId: "o-1" }) }));

const msg = { id: "p-1", subject: "Kopi dingin", message: "Mohon dicek", name: "Budi", phone: "+6281234567890", email: null,
  outlet_name: "Toko Satu", status: "new", history: [], created_at: "2026-12-25T03:00:00+00:00" };

beforeEach(() => {
  mockOpen = null;
  mockUser = { permissions: ["crm.site_message.manage", "outlet.manager"] };
  mockApi.post.mockReset();
  mockApi.get.mockReset().mockImplementation((url) => Promise.resolve({ data: url.endsWith("/p-1") ? { data: msg }
    : { data: [msg], meta: { total: 1, counts: { new: 1, replied: 0, done: 0 } } } }));
});

describe("formulir kontak", () => {
  const type = (id, value) => fireEvent.change(screen.getByTestId(id), { target: { value } });
  const fill = () => { type("contact-form-name-input", "Budi"); type("contact-form-subject-input", "Kopi"); type("contact-form-message-textarea", "Dingin"); };
  const reply = (status, body) => { global.fetch = jest.fn((url) => Promise.resolve(url.endsWith("/outlets")
    ? { status: 200, json: async () => ({ data: [{ id: "s-1", name: "Toko Satu" }] }) } : { status, json: async () => body })); };
  const sent = () => global.fetch.mock.calls.filter(([u]) => u === "/api/public/contact");

  test("terkirim hanya bila server menyimpannya", async () => {
    reply(200, { data: { saved: true } });
    render(<Contact />);
    fireEvent.change(await screen.findByTestId("contact-form-outlet-select"), { target: { value: "s-1" } });
    fill();
    fireEvent.submit(screen.getByTestId("contact-form"));
    expect(screen.getByTestId("contact-form-error")).toHaveTextContent("nomor WhatsApp atau email");
    expect(sent()).toHaveLength(0);
    type("contact-form-phone-input", "081234567890");
    fireEvent.submit(screen.getByTestId("contact-form"));
    expect(await screen.findByTestId("contact-form-sent")).toBeInTheDocument();
    expect(JSON.parse(sent()[0][1].body)).toEqual({ name: "Budi", phone: "081234567890", outlet_id: "s-1", subject: "Kopi", message: "Dingin" });
  });

  test("gagal: alasan tampil dan isian tetap ada", async () => {
    reply(500, null);
    render(<Contact />);
    fill();
    type("contact-form-email-input", "a@b.co");
    fireEvent.submit(screen.getByTestId("contact-form"));
    expect(await screen.findByTestId("contact-form-error")).toHaveTextContent("belum terkirim");
    expect(screen.queryByTestId("contact-form-sent")).toBeNull();
    expect(screen.getByTestId("contact-form-message-textarea")).toHaveValue("Dingin");
  });
});

test("dari notifikasi: pesan terbuka, balas lewat WhatsApp, lalu ditandai", async () => {
  mockOpen = "p-1";
  mockApi.post.mockResolvedValue({ data: { data: { ...msg, status: "replied", history: [{ status: "replied", by_name: "Sari", at: msg.created_at }] } } });
  render(<SiteMessages />);
  const dialog = within(await screen.findByTestId("site-message-dialog"));
  expect(dialog.getByTestId("site-message-body")).toHaveTextContent("Mohon dicek");
  expect(dialog.getByTestId("site-message-wa").getAttribute("href")).toMatch(/^https:\/\/wa\.me\/6281234567890\?text=/);
  expect(dialog.queryByTestId("site-message-email")).toBeNull();
  // S5: tautan panjang dari tamu dipatahkan; `break-words` tidak cukup karena dialognya grid (melebar sampai keluar layar HP)
  for (const el of [dialog.getByTestId("site-message-body"), dialog.getByText(msg.subject)]) expect(el.className).toContain("[overflow-wrap:anywhere]");
  fireEvent.click(dialog.getByTestId("site-message-done"));
  expect(dialog.getByTestId("site-message-error")).toHaveTextContent("belum dibalas");
  expect(mockApi.post).not.toHaveBeenCalled();
  fireEvent.click(dialog.getByTestId("site-message-replied"));
  await waitFor(() => expect(screen.getByTestId("site-message-history")).toHaveTextContent("Ditandai dibalas oleh Sari"));
  expect(mockApi.post).toHaveBeenCalledWith("/outlet/site-messages/p-1/status", { status: "replied" });
  expect(screen.getByTestId("site-messages-status-new")).toHaveTextContent("Belum dibalas (1)");
});

test("pengingat di Dashboard CRM hanya untuk yang berizin dan selama ada yang belum dibalas", async () => {
  const { unmount } = render(<SiteMessagesNotice />);
  expect(await screen.findByTestId("crm-site-messages-notice")).toHaveTextContent("1 pesan tamu");
  unmount();
  mockApi.get.mockClear();
  mockUser = { permissions: ["crm.view"] };
  render(<SiteMessagesNotice />);
  expect(mockApi.get).not.toHaveBeenCalled();
});
