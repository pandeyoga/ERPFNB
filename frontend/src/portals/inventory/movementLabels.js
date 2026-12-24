/** Nama tampilan mutasi stok (kosakata server: `_inventory/movement_types.py`) dan dokumen asalnya. */
const TYPE = {
  receipt: "Penerimaan", opening: "Saldo awal", transfer_in: "Transfer masuk", transfer_out: "Transfer keluar",
  return_to_vendor: "Retur ke vendor", issue: "Pemakaian", adjustment: "Penyesuaian", opname_diff: "Selisih opname",
};
const REF = {
  goods_receipt: "Goods Receipt", urgent_purchase: "Urgent Purchase", transfer: "Transfer", adjustment: "Penyesuaian stok",
  opname: "Stock Opname", debit_note: "Debit Note", import_batch: "Impor Cerdas", batch_sync: "Penyelarasan batch",
};
const PAR = { explicit_outlet: "diatur per toko", explicit_default: "diatur di Items", computed: "dari pemakaian", none: "belum diatur" };

const tidy = (v) => (v ? String(v).replace(/_/g, " ") : "—");
export const movementLabel = (v) => TYPE[v] || tidy(v);
export const movementRef = (v) => REF[v] || tidy(v);
export const parSourceLabel = (v) => PAR[v] || tidy(v);
