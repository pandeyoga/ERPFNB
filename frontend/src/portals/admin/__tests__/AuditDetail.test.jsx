/** Audit Log: baris yang diketuk menyebut alasan dan nilai sebelum → sesudah. */
import { render, screen } from "@testing-library/react";
import AuditDetail, { auditChanges } from "../AuditDetail";

test("hanya field yang berubah; cermin sen dan stempel sistem tidak ikut", () => {
  expect(auditChanges({ name: "A", amount: 1, amount_sen: 100, active: true, updated_at: "x" },
    { name: "A", amount: 2, amount_sen: 200, active: false, updated_at: "y" })).toEqual([
    { key: "amount", before: 1, after: 2 }, { key: "active", before: true, after: false }]);
  // `after` hanya berisi field yang diubah → field lain bukan perubahan
  expect(auditChanges({ name: "A", phone: "1" }, { phone: "2" })).toEqual([{ key: "phone", before: "1", after: "2" }]);
  expect(auditChanges(null, { points: 5 })).toEqual([{ key: "points", before: undefined, after: 5 }]);
});

test("alasan dan nilai tampil; entri tanpa rincian berkata jujur", () => {
  const { rerender } = render(<AuditDetail entry={{ id: "1", entity_type: "loyalty_customer", entity_id: "c1", reason: "Salah input kasir",
    before: { total_points: 1500 }, after: { total_points: 2500 } }} />);
  expect(screen.getByTestId("audit-detail-1")).toHaveTextContent("Alasan: Salah input kasir");
  expect(screen.getByTestId("audit-detail-1")).toHaveTextContent("1.500 → 2.500");
  rerender(<AuditDetail entry={{ id: "2", entity_type: "auth", action: "login" }} />);
  expect(screen.getByTestId("audit-detail-2")).toHaveTextContent("tidak mencatat rincian");
});
