/** DP reservasi berstatus Lunas (UAT M-264): cara bayar wajib dan tujuan uangnya terlihat — dulu tersimpan tanpa metode dan
 * dibukukan ke Kas di Tangan. */
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import ReservationForm from "../ReservationForm";
import DepositPanel from "../ReservationListPkg/DepositPanel";

const mockPost = jest.fn();
const mockPatch = jest.fn();
jest.mock("@/lib/api", () => ({
  __esModule: true, default: { get: jest.fn(), post: (...a) => mockPost(...a), patch: (...a) => mockPatch(...a) },
}));
jest.mock("react-router-dom", () => ({ useNavigate: () => jest.fn(), useParams: () => ({}) }), { virtual: true });
jest.mock("../OutletScopeContext", () => {
  const ctx = { outletId: "o-1", scopedOutlets: [{ id: "o-1", name: "Toko A" }] };
  return { useOutletScopeCtx: () => ctx };
});
jest.mock("@/components/shared/PageHeader", () => ({ __esModule: true, default: () => null }));
jest.mock("sonner", () => ({ toast: { error: jest.fn(), success: jest.fn() } }));
jest.mock("@/components/ui/select", () => {
  const React = require("react");
  const walk = (nodes, out) => {
    React.Children.forEach(nodes, (n) => {
      if (!n?.props) return;
      if (n.type === "mock-item") out.items.push(n.props);
      else if (n.type === "mock-trigger") out.trigger = n.props;
      else walk(n.props.children, out);
    });
    return out;
  };
  const Select = ({ value, onValueChange, disabled, children }) => {
    const { items, trigger } = walk(children, { items: [], trigger: {} });
    return React.createElement("select",
      { value, disabled, "data-testid": trigger["data-testid"], onChange: (e) => onValueChange(e.target.value) },
      <option value="" />, items.map((i) => <option key={i.value} value={i.value}>{i.children}</option>));
  };
  const Pass = ({ children }) => <>{children}</>;
  return { Select, SelectContent: Pass, SelectValue: () => null, SelectItem: "mock-item", SelectTrigger: "mock-trigger" };
});

const set = (id, value) => fireEvent.change(screen.getByTestId(id), { target: { value } });

beforeEach(() => { jest.clearAllMocks(); mockPost.mockResolvedValue({ data: {} }); mockPatch.mockResolvedValue({ data: { data: {} } }); });

test("Buat Reservasi: DP lunas tanpa metode tidak terkirim; sesudah dipilih tujuan uang terlihat dan terkirim", async () => {
  const { container } = render(<ReservationForm />);
  fireEvent.change(container.querySelector("#res-date"), { target: { value: "2027-01-10" } });
  set("reservation-form-time", "19:00");
  fireEvent.change(container.querySelector("#res-name"), { target: { value: "Sari" } });
  fireEvent.change(container.querySelector("#res-phone"), { target: { value: "0812000" } });
  set("reservation-form-dp-amount", "300000");
  set("reservation-form-dp-status", "paid");
  expect(screen.getByTestId("reservation-form-dp-target")).toHaveTextContent("Wajib dipilih");
  expect(screen.getByTestId("reservation-form-dp-method")).not.toHaveTextContent("Lainnya");
  fireEvent.submit(screen.getByTestId("reservation-form"));
  expect(await screen.findByText(/Pilih metode pembayaran DP/)).toBeInTheDocument();
  expect(mockPost).not.toHaveBeenCalled();

  set("reservation-form-dp-method", "transfer_bank");
  expect(screen.getByTestId("reservation-form-dp-target")).toHaveTextContent("rekening bank utama");
  fireEvent.submit(screen.getByTestId("reservation-form"));
  await waitFor(() => expect(mockPost).toHaveBeenCalledTimes(1));
  expect(mockPost.mock.calls[0][1]).toMatchObject({ deposit_status: "paid", dp_payment_method: "transfer_bank" });
});

test("panel DP: Tandai DP Lunas menunggu metode dipilih", async () => {
  render(<DepositPanel reservation={{ id: "r1", deposit_status: "pending", deposit_amount: 100000, status: "confirmed" }} onUpdated={() => {}} />);
  fireEvent.click(screen.getByTestId("btn-tandai-dp-lunas"));
  expect(await screen.findByTestId("btn-save-dp")).toBeDisabled();
  set("dp-method-select", "cash");
  expect(screen.getByTestId("dp-method-target")).toHaveTextContent("Kas di Tangan");
  fireEvent.click(screen.getByTestId("btn-save-dp"));
  await waitFor(() => expect(mockPatch).toHaveBeenCalledTimes(1));
});
