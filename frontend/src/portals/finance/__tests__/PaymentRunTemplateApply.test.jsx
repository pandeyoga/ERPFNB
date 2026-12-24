/** Template Payment Run di-Apply dua kali untuk bulan yang sama: layar menanyakan dulu, baru mengirim `again`. */
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import PaymentRunTemplateList from "../PaymentRunTemplateList";
import { ConfirmDialogHost } from "@/components/shared/confirmDialog";

const mockPost = jest.fn();
const mockNavigate = jest.fn();
const mockSuccess = jest.fn();
const TMPL = { id: "t-1", name: "Sewa", schedule_day: 5, item_count: 1, total_amount: 300000, bank_account_name: "BCA",
  last_applied_at: "2026-12-05T02:00:00+00:00", last_applied_by_name: "Staf Finance", auto_approve: true };
jest.mock("@/lib/api", () => ({
  __esModule: true, default: { get: () => Promise.resolve({ data: { data: [TMPL] } }), post: (...a) => mockPost(...a) },
  unwrap: (r) => r?.data?.data, unwrapWithMeta: (r) => ({ data: r.data.data }),
}));
jest.mock("react-router-dom", () => ({ useNavigate: () => mockNavigate, Link: ({ children }) => <span>{children}</span> }), { virtual: true });
jest.mock("sonner", () => ({ toast: { error: jest.fn(), success: (...a) => mockSuccess(...a) } }));
jest.mock("@/components/shared/InlineHelp", () => ({ __esModule: true, default: () => null, InlineHelp: () => null }));

test("Apply kedua di bulan yang sama butuh konfirmasi, lalu dikirim dengan again", async () => {
  mockPost
    .mockRejectedValueOnce({ response: { data: { errors: [{ code: "TEMPLATE_ALREADY_APPLIED", message: "Template ini sudah dibuat untuk Des 2026 (PAY-1)" }] } } })
    .mockResolvedValueOnce({ data: { data: { pr_ids: ["p-2"], pr_doc_nos: ["PAY-2"] } } });
  render(<><PaymentRunTemplateList /><ConfirmDialogHost /></>);
  fireEvent.click(await screen.findByTestId("prn-tmpl-apply-t-1"));
  expect(screen.getByTestId("apply-dialog-last")).toHaveTextContent("oleh Staf Finance");
  expect(document.body).not.toHaveTextContent(/auto-approve/i);         // server selalu meminta persetujuan orang lain
  fireEvent.change(screen.getByTestId("apply-dialog-date"), { target: { value: "2026-12-20" } });
  fireEvent.click(screen.getByTestId("apply-dialog-submit"));
  expect(await screen.findByTestId("apply-again")).toHaveTextContent("PAY-1");
  expect(mockPost).toHaveBeenCalledTimes(1);
  expect(mockPost.mock.calls[0][1]).not.toHaveProperty("again");
  fireEvent.click(screen.getByTestId("apply-again-confirm"));
  await waitFor(() => expect(mockSuccess).toHaveBeenCalledWith("1 Payment dibuat dan menunggu persetujuan"));
  expect(mockPost.mock.calls[1][1]).toMatchObject({ payment_date: "2026-12-20", again: true });
});
