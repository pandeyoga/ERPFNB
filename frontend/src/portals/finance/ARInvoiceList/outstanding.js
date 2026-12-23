/** Piutang dari daftar invoice AR: draft (belum dijurnal) & batal bukan piutang — aturan yang sama dengan buku
 * pembantu backend (`core/enums.ArStatus.NOT_IN_SUBLEDGER`), Finance Home, dan AR Aging. */
const NOT_RECEIVABLE = new Set(["draft", "cancelled"]);

export function arOutstanding(invoices) {
  return invoices.reduce((s, i) => (NOT_RECEIVABLE.has(i.status) ? s : s + (i.outstanding || 0)), 0);
}
