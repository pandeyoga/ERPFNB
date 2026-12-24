/** Peringatan bulan tertutup menyebut bulan, alasannya, dan jalan keluarnya dalam satu bahasa. */
import { render, screen } from "@testing-library/react";
import PeriodLockBanner from "../PeriodLockBanner";

let mockInfo;
jest.mock("@/lib/api", () => ({ __esModule: true, default: { get: () => Promise.resolve({ data: { data: mockInfo } }) },
  unwrap: (r) => r?.data?.data }));

test("bulan yang dikunci", async () => {
  mockInfo = { period: "2026-10", status: "locked", locked: true, closed: true, lock_reason: "audit" };
  render(<PeriodLockBanner date="2026-10-14" action="mengajukan jurnal" />);
  expect(await screen.findByTestId("period-lock-banner")).toHaveTextContent(
    "Oktober 2026 sudah dikunciTidak bisa mengajukan jurnal. Alasan dikunci: “audit”.");
});
