/** Barang diketik bebas (tidak dipilih dari daftar): boleh, tetapi pemakai harus tahu akibatnya ke stok (M-130). */
export default function UnlinkedItemNote({ line, testId }) {
  if (!line.item_name || line.item_id) return null;
  return (
    <p className="mt-0.5 text-xs font-normal text-amber-800 dark:text-amber-400" data-testid={testId}>
      Belum dipilih dari daftar item: penerimaannya tidak menambah stok.
    </p>
  );
}
