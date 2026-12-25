/** Tautan aturan satu toko tidak boleh pindah ke toko lain: rule yang dibaca/disimpan mengikuti toko di alamat. */
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { fetchAll } from "@/lib/api";
import ScopePicker, { useScope } from "../ScopePicker";

// Alamat tiruan yang dipakai bersama semua komponen (react-router-dom v7 belum dibaca Jest 27)
const mockUrl = { query: "", listeners: new Set() };
jest.mock("react-router-dom", () => {
  const { useSyncExternalStore: mockUse, useMemo: mockMemo, useCallback: mockCallback } = require("react");
  return {
    useSearchParams: () => {
      const query = mockUse((l) => { mockUrl.listeners.add(l); return () => mockUrl.listeners.delete(l); }, () => mockUrl.query);
      const params = mockMemo(() => new URLSearchParams(query), [query]);
      const set = mockCallback((next) => {
        mockUrl.query = String(typeof next === "function" ? next(new URLSearchParams(mockUrl.query)) : next);
        mockUrl.listeners.forEach((l) => l());
      }, []);
      return [params, set];
    },
  };
}, { virtual: true });
jest.mock("@/lib/api", () => ({ fetchAll: jest.fn(), unwrap: (r) => r }));

const OUTLETS = [{ id: "o1", name: "Alam Sutera" }, { id: "o2", name: "Kemang" }];
const seen = [];
function Lihat() {
  const scope = useScope();
  seen.push(scope.scope_id);
  return <output data-testid="scope">{JSON.stringify(scope)}</output>;
}
const buka = (query) => { mockUrl.query = query; return render(<><ScopePicker /><Lihat /></>); };
const scope = () => JSON.parse(screen.getByTestId("scope").textContent);

beforeEach(() => {
  seen.length = 0;
  fetchAll.mockImplementation((url) => Promise.resolve(url.includes("outlets") ? OUTLETS : [{ id: "b1", name: "Aurora" }]));
});

test("memuat ulang tautan satu toko tetap di toko itu", async () => {
  buka("scope_type=outlet&scope_id=o2");
  expect(await screen.findByText("Kemang")).toBeInTheDocument();
  expect(scope()).toMatchObject({ scope_type: "outlet", scope_id: "o2" });
  expect(new Set(seen)).toEqual(new Set(["o2"]));
});

test("daftar toko gagal dimuat: toko di alamat dibiarkan, bisa dicoba lagi", async () => {
  fetchAll.mockRejectedValueOnce(new Error("putus"));
  buka("scope_type=outlet&scope_id=o2");
  expect(await screen.findByTestId("config-scope-error")).toHaveTextContent("Daftar toko gagal dimuat");
  expect(scope().scope_id).toBe("o2");
  fireEvent.click(screen.getByText("Coba lagi"));
  expect(await screen.findByText("Kemang")).toBeInTheDocument();
});

test("toko yang tidak ada dikosongkan dan diberi tahu, bukan diganti toko pertama", async () => {
  buka("scope_type=outlet&scope_id=hilang");
  expect(await screen.findByTestId("config-scope-unknown")).toHaveTextContent("Toko pada tautan ini tidak ditemukan atau sudah tidak aktif");
  await waitFor(() => expect(scope().scope_id).toBe(""));
  expect(seen).not.toContain("o1");
});

test("memilih jenis lingkup lain tidak memilihkan toko", async () => {
  buka("");
  await waitFor(() => expect(fetchAll).toHaveBeenCalledTimes(2));
  const tab = screen.getByTestId("config-scope-type-outlet");
  fireEvent.mouseDown(tab, { button: 0 }); fireEvent.click(tab);
  await waitFor(() => expect(scope()).toMatchObject({ scope_type: "outlet", scope_id: "" }));
  expect(screen.getByTestId("config-scope-id-select")).toHaveTextContent("Pilih toko");
});
