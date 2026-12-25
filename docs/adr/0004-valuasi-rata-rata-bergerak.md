# ADR-0004: HPP persediaan = rata-rata tertimbang bergerak, satu fungsi valuasi

- Status: Diterima
- Tanggal: 2026-12-12
- Pemilik: pemilik + akuntan (KP-03) · Temuan: L-15, L-16, L-40 (E-21, E-22, E-23), P1-3
- Kode: `backend/services/_inventory/valuation.py`, `backend/services/_inventory/units.py`, `backend/services/_inventory/movement_types.py`

## Konteks
Ada ≥ 5 cara menilai stok (biaya mutasi terakhir, rata-rata sepanjang masa, Σ total_cost, harga ketikan klien,
rata-rata GR 90 hari). Satu mutasi Rp 0/Rp 1 menjatuhkan nilai item; laporan, eksekutif, AI dan GL tidak pernah
sepakat. Satuan qty juga campur (pak vs gram). Pemilik memilih metode rata-rata tertimbang bergerak.

## Keputusan
- Semua penulis mutasi stok (GR, transfer, penyesuaian, opname, retur vendor, saldo awal) memanggil
  `record_movements`; pembatalan lewat `reverse_movements`. `inventory_movements` tidak ditulis langsung.
- Qty dikonversi ke satuan dasar item (`_inventory/units.py`); jenis mutasi dari kosakata tunggal
  (`_inventory/movement_types.py`): `COST_BEARING` dinilai dari dokumen sumber, `AVG_VALUED` dinilai pada rata-rata
  berjalan — nilai kiriman klien diabaikan.
- Saldo biaya per (toko, item) di `inventory_cost_balances`, diperbarui atomik dengan update berversi (diulang bila
  kalah balapan; ikut transaksi ADR-0001). Saldo = turunan buku mutasi; `rebuild_balances` menghitung ulang
  (migrasi startup idempoten).
- Selisih opname bulan lalu dinilai pada rata-rata per akhir bulan itu. Bila akibatnya harga stok sekarang keluar dari
  rentang harga belinya, koreksinya dicatat per hari dibukukan sebagai mutasi tanpa qty (`price_fix`) dan masuk HPP.
- Pembaca nilai stok hanya `stock_rows`, `unit_cost(s)`, `item_avg_costs` (HPP resep) — tidak menghitung sendiri.

## Konsekuensi
- Σ total_cost = qty × rata-rata = saldo GL persediaan; satu angka untuk laporan, AI dan jurnal.
- Nilai historis berubah saat migrasi (selisih terlihat di `audit_impact.py` E-21); koreksi lewat jurnal di
  periode berjalan (KP-07).
- FIFO/batch/kedaluwarsa tidak didukung (KP-10 ditunda) — perlu ADR baru bila diputuskan.
