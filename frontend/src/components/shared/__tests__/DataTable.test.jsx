/** DataTable — kosong/memuat/isi, urut kolom (asc → desc → asli), klik baris, aksi baris, baris expand. */
import { fireEvent, render, screen, within } from "@testing-library/react";
import DataTable from "../DataTable";
import EmptyState from "../EmptyState";

const columns = [
  { key: "doc_no", label: "No. Dokumen", sortable: true },
  { key: "vendor", label: "Vendor" },
  { key: "amount", label: "Nominal", numeric: true, sortable: true, render: (r) => `Rp ${r.amount}` },
];
const rows = [
  { id: "a", doc_no: "PO-0002", vendor: "Sumber Rejeki", amount: 250 },
  { id: "b", doc_no: "PO-0010", vendor: "Makmur Jaya", amount: 1000 },
  { id: "c", doc_no: "PO-0001", vendor: "Tani Segar", amount: 75 },
];

// Tampilan desktop (tabel) — tampilan kartu mobile memakai data yang sama
const desktopDocNos = () => Array.from(document.querySelectorAll("tbody tr[data-testid^='row-']"))
  .map((tr) => tr.querySelector("td").textContent);

describe("DataTable", () => {
  test("rows kosong → node `empty` (EmptyState) dirender, tanpa tabel", () => {
    render(<DataTable columns={columns} rows={[]} empty={<EmptyState title="Belum ada PO" testId="po-empty" />} />);
    expect(screen.getByTestId("po-empty")).toHaveTextContent("Belum ada PO");
    expect(document.querySelector("table")).toBeNull();
  });

  test("rows undefined & tanpa empty → tidak merender apa pun", () => {
    const { container } = render(<DataTable columns={columns} rows={undefined} />);
    expect(container).toBeEmptyDOMElement();
  });

  test("loading → skeleton ber-role status", () => {
    render(<DataTable columns={columns} rows={rows} loading loadingRows={3} rowTestIdPrefix="po" />);
    const s = screen.getByTestId("po-loading");
    expect(s).toHaveAttribute("role", "status");
    expect(s.children).toHaveLength(3);
  });

  test("isi: header, sel render(), kolom numerik rata kanan + tabular-nums, nomor dokumen tidak dilipat", () => {
    render(<DataTable columns={columns} rows={rows} />);
    const table = document.querySelector("table");
    expect(within(table).getAllByRole("columnheader").map((th) => th.textContent)).toEqual(["No. Dokumen", "Vendor", "Nominal"]);
    const cell = within(screen.getByTestId("row-b")).getByText("Rp 1000");
    expect(cell).toHaveClass("text-right", "tabular-nums", "whitespace-nowrap");
    expect(within(screen.getByTestId("row-b")).getByText("PO-0010")).toHaveClass("whitespace-nowrap");
    expect(desktopDocNos()).toEqual(["PO-0002", "PO-0010", "PO-0001"]);
    expect(screen.getByTestId("row-card-a")).toBeInTheDocument(); // kartu mobile ikut dirender
  });

  test("urut: asc → desc → kembali ke urutan asli; aria-sort mengikuti; angka dibanding numerik", () => {
    render(<DataTable columns={columns} rows={rows} />);
    const btn = screen.getByTestId("row-sort-amount");
    const th = btn.closest("th");
    expect(th).toHaveAttribute("aria-sort", "none");
    fireEvent.click(btn);
    expect(th).toHaveAttribute("aria-sort", "ascending");
    expect(desktopDocNos()).toEqual(["PO-0001", "PO-0002", "PO-0010"]);
    fireEvent.click(btn);
    expect(th).toHaveAttribute("aria-sort", "descending");
    expect(desktopDocNos()).toEqual(["PO-0010", "PO-0002", "PO-0001"]);
    fireEvent.click(btn);
    expect(th).toHaveAttribute("aria-sort", "none");
    expect(desktopDocNos()).toEqual(["PO-0002", "PO-0010", "PO-0001"]);
    fireEvent.click(screen.getByTestId("row-sort-doc_no")); // string, numeric-aware ("PO-0002" < "PO-0010")
    expect(desktopDocNos()).toEqual(["PO-0001", "PO-0002", "PO-0010"]);
  });

  test("klik baris & Enter → onRowClick; klik aksi baris tidak ikut memicu onRowClick", () => {
    const onRowClick = jest.fn();
    const onEdit = jest.fn();
    render(<DataTable columns={columns} rows={rows} onRowClick={onRowClick}
      rowAction={(r) => <button type="button" onClick={() => onEdit(r.id)}>{`Ubah ${r.id}`}</button>} />);
    fireEvent.click(screen.getByTestId("row-a"));
    expect(onRowClick).toHaveBeenCalledWith(rows[0]);
    fireEvent.keyDown(screen.getByTestId("row-c"), { key: "Enter" });
    expect(onRowClick).toHaveBeenLastCalledWith(rows[2]);
    fireEvent.click(within(screen.getByTestId("row-b")).getByText("Ubah b"));
    expect(onEdit).toHaveBeenCalledWith("b");
    expect(onRowClick).toHaveBeenCalledTimes(2);
  });

  test("renderExpanded → klik baris membuka & menutup rincian", () => {
    render(<DataTable columns={columns} rows={rows} rowTestIdPrefix="po" renderExpanded={(r) => <p>{`Rincian ${r.doc_no}`}</p>} />);
    expect(screen.queryByTestId("po-expanded-a")).toBeNull();
    fireEvent.click(screen.getByTestId("po-a"));
    expect(screen.getByTestId("po-expanded-a")).toHaveTextContent("Rincian PO-0002");
    fireEvent.click(screen.getByTestId("po-a"));
    // AnimatePresence menunda unmount sampai animasi keluar selesai — cukup pastikan tidak lagi "expanded"
    expect(screen.getByTestId("po-expand-a").getAttribute("class")).not.toMatch(/rotate-90/);
  });
});

describe("EmptyState", () => {
  test("actionLabel + onAction → Button dengan testid turunan", () => {
    const onAction = jest.fn();
    render(<EmptyState title="Belum ada vendor" description="Tambah vendor pertama." actionLabel="Tambah Vendor"
      onAction={onAction} testId="vendor-empty" />);
    expect(screen.getByRole("heading", { name: "Belum ada vendor" })).toBeInTheDocument();
    fireEvent.click(screen.getByTestId("vendor-empty-action"));
    expect(onAction).toHaveBeenCalledTimes(1);
  });
});
