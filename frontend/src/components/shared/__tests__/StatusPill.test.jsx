/** StatusPill & statusLabel — satu kamus status (label ID/EN sesuai DESIGN_SYSTEM §10.5 + tone warna). */
import { render, screen } from "@testing-library/react";
import StatusPill, { statusLabel } from "../StatusPill";

describe("StatusPill", () => {
  test("status terdaftar → label kamus + tone + data-status", () => {
    render(<StatusPill status="approved" />);
    const pill = screen.getByText("Disetujui");
    expect(pill).toHaveAttribute("data-status", "approved");
    expect(pill).toHaveClass("status-approved");
    expect(pill.className).toMatch(/text-emerald-800/);
  });

  test("istilah akuntansi tetap EN, huruf besar dinormalkan", () => {
    render(<StatusPill status="POSTED" />);
    expect(screen.getByText("Posted")).toHaveAttribute("data-status", "posted");
  });

  test("status asing di-humanize (bukan enum mentah) dengan warna netral; akronim kapital", () => {
    render(<StatusPill status="partially_shipped_po" />);
    const pill = screen.getByText("Partially shipped PO");
    expect(pill.className).toMatch(/bg-muted/);
  });

  test("tanpa status → tanda pisah", () => {
    const { container } = render(<StatusPill status={null} />);
    expect(container).toHaveTextContent("—");
    expect(container.querySelector("[data-status]")).toBeNull();
  });

  test("prop label menimpa label kamus tetapi tone tetap", () => {
    render(<StatusPill status="rejected" label="Tolak" />);
    const pill = screen.getByText("Tolak");
    expect(pill.className).toMatch(/text-rose-800/);
  });
});

describe("statusLabel", () => {
  test("sama dengan label pill (untuk tab/filter)", () => {
    expect(statusLabel("pending_approval")).toBe("Menunggu Approval");
    expect(statusLabel("overdue")).toBe("Overdue");
    expect(statusLabel("converted_to_po")).toBe("Dikonversi ke PO");
    expect(statusLabel("on_hold")).toBe("On hold");
    expect(statusLabel("")).toBe("—");
    expect(statusLabel(undefined)).toBe("—");
  });
});
