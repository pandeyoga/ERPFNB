/** Profit Walk & Period Compare: naik/turun dari server (rentang hari yang sama dengan Laba Rugi), bukan dihitung ulang
 *  dari kolom; HPP yang belum ada di rentangnya disebut, tanpa persentase yang menyesatkan. */
import { render, screen, within } from "@testing-library/react";
import ProfitWalk from "../ProfitWalk";
import PeriodCompare from "../PeriodCompare";

const mockGet = jest.fn();
jest.mock("@/lib/api", () => ({
  __esModule: true, default: { get: (...a) => mockGet(...a) }, unwrap: (res) => res?.data?.data ?? null,
}));
jest.mock("@/hooks/useOutletScope", () => ({ __esModule: true, default: () => ({ belowGroup: false }) }));
jest.mock("@/components/shared/ScopeControls", () => ({ ScopeNote: () => null }));
jest.mock("@/components/shared/PageHeader", () => ({ __esModule: true, default: ({ title }) => <h1>{title}</h1> }));
jest.mock("@/components/shared/charts/WaterfallChart", () => ({ __esModule: true, default: () => null }));

const COGS_NOTE = "HPP Des 2026 dicatat sesudah rentang 1–23 Des 2026, jadi HPP, laba kotor, dan laba bersih belum bisa dibandingkan.";
const COMPARE = { range_label: "1–23 Des vs 1–23 Nov", comparable: true, note: null, cogs_comparable: false, cogs_note: COGS_NOTE };
const reply = (data) => mockGet.mockResolvedValue({ data: { data } });

test("Profit Walk: Δ dari server, beban naik ditulis sebagai pengurang laba, HPP tanpa persen", async () => {
  const stage = (label, kind, value, compare, delta, pct) => ({ label, kind, value, compare, delta, delta_pct: pct, running: 0, breakdown: [] });
  reply({
    period: { kind: "mtd", label: "Des 2026" }, compare: { kind: "lmtd", label: "1–23 Nov 2026", ...COMPARE },
    summary: { revenue: 1000, gross_profit: 700, net_profit: 200, compare_net_profit: 500, net_delta_pct: null },
    stages: [stage("Revenue", "positive", 1000, 900, 50, 5.6), stage("COGS", "negative", -300, 0, null, null),
      stage("OPEX", "negative", -500, -400, -80, 20)],
    top_drivers: [],
  });
  render(<ProfitWalk />);
  const revenue = (await screen.findAllByTestId("stage-Revenue"))[0];
  expect(revenue).toHaveTextContent("+Rp 50");                   // bukan 1000 − 900
  expect(revenue).toHaveTextContent("+5,6%");
  expect(screen.getAllByTestId("stage-COGS")[0]).toHaveTextContent("—");
  const opex = within(screen.getAllByTestId("stage-OPEX")[0]);
  expect(opex.getByText("+20%").className).toMatch(/rose/);           // beban naik = merah
  expect(screen.getByTestId("compare-note")).toHaveTextContent("1–23 Des vs 1–23 Nov");
  expect(screen.getByTestId("compare-cogs-note")).toHaveTextContent("dicatat sesudah rentang");
});

test("Period Compare: kolom Δ menyebut rentangnya; metrik yang tidak sebanding ditulis —", async () => {
  reply({
    periods: [{ kind: "mtd", label: "Des 2026" }, { kind: "lmtd", label: "1–23 Nov 2026" }],
    metrics: [{ metric: "revenue", values: { mtd: 1000, lmtd: 900 }, delta: 50, delta_pct: 5.6 },
      { metric: "net_profit", values: { mtd: 200, lmtd: 500 }, delta: null, delta_pct: null }],
    compare: { kinds: ["mtd", "lmtd"], ...COMPARE },
  });
  render(<PeriodCompare />);
  const revenue = (await screen.findAllByTestId("compare-row-revenue"))[0];
  expect(revenue).toHaveTextContent("(+5,6%)");
  expect(screen.getAllByTestId("compare-row-net_profit")[0]).toHaveTextContent("—");
  expect(screen.getAllByText("Δ 1–23 Des vs 1–23 Nov").length).toBeGreaterThan(0);
});
