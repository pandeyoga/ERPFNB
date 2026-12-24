/** Impor Excel: alasan tiap baris yang gagal dan yang perlu ditindaklanjuti tampil di layar (uji lapangan IJ no. 6). */
import { fireEvent, render, screen } from "@testing-library/react";
import BulkImport from "../BulkImportAdmin";

const PREVIEW = { total_rows: 3, sample_skipped: true, invalid_rows: [], summary: { valid: 3, invalid: 0 } };
const RESULT = {
  created: 1, updated: 0, skipped: 1,
  errors: [{ row_num: 3, data: { code: "S2", full_name: "Staf 2" }, error: "Kode toko 'X' tidak ditemukan." }],
  warnings: [{ row_num: 2, data: { code: "S1", full_name: "Staf 1" }, message: "Email a@contoh.com belum punya akun login." }],
};
jest.mock("@/lib/api", () => ({
  __esModule: true,
  default: {
    get: () => Promise.resolve({ data: { data: { items: [
      { value: "employees", label: "Employees", unique_key: "code", required_fields: ["code"] }] } } }),
    post: (url) => Promise.resolve({ data: { data: url.includes("/preview/") ? PREVIEW : { import_result: RESULT } } }),
  },
}));
jest.mock("@/components/shared/PageHeader", () => ({ __esModule: true, default: ({ title }) => <h1>{title}</h1> }));

test("baris gagal menyebut nomor baris, data, dan alasannya", async () => {
  render(<BulkImport />);
  fireEvent.click(await screen.findByTestId("entity-card-employees"));
  fireEvent.click(screen.getByTestId("btn-skip-template"));
  fireEvent.change(screen.getByTestId("file-input"), { target: { files: [new File(["x"], "staf.xlsx")] } });
  fireEvent.click(screen.getByTestId("btn-preview"));
  expect(await screen.findByTestId("preview-sample-skipped")).toBeInTheDocument();
  fireEvent.click(screen.getByTestId("btn-commit"));
  const errors = await screen.findByTestId("result-errors");
  for (const t of ["Baris 3", "S2 Staf 2", "Kode toko 'X' tidak ditemukan."]) expect(errors).toHaveTextContent(t);
  expect(screen.getByTestId("result-warnings")).toHaveTextContent("a@contoh.com belum punya akun login");
  expect(screen.queryByText(/log sistem/)).toBeNull();
});
