/** M-382: batas kas kecil di Aturan Bisnis. Kotak kosong = tanpa batas (null), bukan Rp 0 yang membuat semua belanja menunggu. */
import { fireEvent, render, screen } from "@testing-library/react";
import PettyCashPolicyEditor from "../PettyCashPolicyEditor";

const mockSaved = {};
jest.mock("../RuleEditorShell", () => ({
  __esModule: true,
  default: function Shell({ renderBody, renderPreview, initial }) {
    const [ruleData, setRuleData] = require("react").useState(initial);
    mockSaved.data = ruleData;
    return <div>{renderBody({ ruleData, setRuleData })}<div data-testid="preview">{renderPreview({ ruleData })}</div></div>;
  },
}));

test("mengisi, mengosongkan, dan mematikan foto struk", () => {
  render(<PettyCashPolicyEditor initial={{ approval_threshold: 250000, max_per_txn: 500000, monthly_limit: null, require_receipt: true }} />);
  expect(screen.getByTestId("preview")).toHaveTextContent("Batas belanja sebulan per toko: tanpa batas");
  fireEvent.change(screen.getByTestId("pc-approval-threshold-input"), { target: { value: "0" } });
  fireEvent.change(screen.getByTestId("pc-max-per-txn-input"), { target: { value: "" } });
  fireEvent.change(screen.getByTestId("pc-monthly-limit-input"), { target: { value: "3000000" } });
  fireEvent.click(screen.getByTestId("pc-require-receipt-switch"));
  expect(mockSaved.data).toEqual({ approval_threshold: 0, max_per_txn: null, monthly_limit: 3000000, require_receipt: false });
  expect(screen.getByTestId("preview")).toHaveTextContent("Foto struk: tidak wajib");
});
