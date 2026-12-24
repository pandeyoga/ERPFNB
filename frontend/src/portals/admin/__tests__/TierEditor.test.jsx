/** Approval Matrix (UAT M-230): batas nominal tier tampil bertitik ribuan; kosong di Nominal Maks tetap "tanpa batas". */
import { fireEvent, render, screen } from "@testing-library/react";
import TierEditor from "../ApprovalMatrixBuilder/TierEditor";

const buka = (tier, onChange) => render(<TierEditor idx={0} tier={{ steps: [], ...tier }} total={1} onChange={onChange}
  users={[]} roles={[]} perms={[]} outlets={[]} brands={[]} />);

test("nominal min/maks bertitik ribuan dan disimpan sebagai angka", () => {
  const onChange = jest.fn();
  buka({ min_amount: 1000000, max_amount: 10000000 }, onChange);
  expect(screen.getByTestId("tier-0-min")).toHaveValue("1.000.000");
  expect(screen.getByTestId("tier-0-max")).toHaveValue("10.000.000");
  fireEvent.change(screen.getByTestId("tier-0-max"), { target: { value: "25000000" } });
  expect(onChange).toHaveBeenLastCalledWith({ max_amount: 25000000 });
  fireEvent.change(screen.getByTestId("tier-0-max"), { target: { value: "" } });
  expect(onChange).toHaveBeenLastCalledWith({ max_amount: null });
  fireEvent.change(screen.getByTestId("tier-0-min"), { target: { value: "" } });
  expect(onChange).toHaveBeenLastCalledWith({ min_amount: 0 });
});
