/** Hari Kerja: bulan yang dipilih diingat selama sesi, supaya tidak kembali ke bulan lalu saat halaman dibuka lagi. */
import { act, fireEvent, render, screen } from "@testing-library/react";
import { periodJakarta } from "@/lib/format";
import WorkdaysPage from "../WorkdaysPage";

let mockParams = new URLSearchParams();
jest.mock("react-router-dom", () => ({ useSearchParams: () => [mockParams, (p) => { mockParams = new URLSearchParams(p); }] }), { virtual: true });
jest.mock("../OutletScopeContext", () => ({ useOutletScopeCtx: () => ({ outletId: "o1" }) }));
jest.mock("@/components/shared/PageHeader", () => ({ __esModule: true, default: () => null }));
jest.mock("@/components/shared/UnsavedChanges", () => ({ confirmDiscard: () => Promise.resolve(true) }));
jest.mock("@/components/shared/WorkdaysSheet", () => ({ __esModule: true, default: ({ period }) => <p data-testid="lembar">{period}</p> }));

test("bawaannya bulan lalu; pilihan diingat, tautan notifikasi tetap menang", async () => {
  const { unmount } = render(<WorkdaysPage />);
  expect(screen.getByTestId("lembar")).toHaveTextContent(periodJakarta(1));
  await act(async () => { fireEvent.change(screen.getByTestId("workdays-period"), { target: { value: periodJakarta(2) } }); });
  unmount();
  mockParams = new URLSearchParams();          // dibuka lagi dari menu, tanpa ?period
  const again = render(<WorkdaysPage />);
  expect(screen.getByTestId("lembar")).toHaveTextContent(periodJakarta(2));
  again.unmount();
  mockParams = new URLSearchParams({ period: periodJakarta(3) });
  render(<WorkdaysPage />);
  expect(screen.getByTestId("lembar")).toHaveTextContent(periodJakarta(3));
});
