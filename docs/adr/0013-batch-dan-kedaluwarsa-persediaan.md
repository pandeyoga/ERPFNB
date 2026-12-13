# ADR-0013: Batch & kedaluwarsa persediaan sebagai sub-buku qty (FEFO), biaya tetap rata-rata bergerak

- Status: Diterima
- Tanggal: 2026-12-13
- Pemilik: pemilik (KP-10: batch + tanggal kedaluwarsa, tanpa halal) · Temuan: L-48 (A2-19, E-50), P2-6
- Kode: `backend/services/_inventory/batches.py`, `backend/services/_journal/procurement.py`

## Konteks
Item, GR dan mutasi tidak punya nomor batch/tanggal kedaluwarsa: penelusuran (recall) bahan per batch mustahil
(PP 86/2019), barang kedaluwarsa tidak terlihat sampai dibuang. Nilai persediaan sudah satu fungsi (ADR-0004);
menambah biaya per batch (FIFO/specific identification) akan memecah lagi angka HPP/GL yang baru disatukan.
Bagian pajak L-48: entitas non-PKP tidak bisa mengkreditkan PPN masukan, tetapi GR selalu membukukannya sebagai aset.

## Keputusan
- Pelacakan opsional per item: `items.track_batch` (nomor batch wajib saat GR) dan/atau `items.track_expiry` (tanggal
  kedaluwarsa wajib saat GR). Bawaan mati → alur item lama tidak berubah sama sekali.
- Koleksi `inventory_batches` = satu dokumen per (toko, item, nomor batch, tanggal kedaluwarsa) dengan `qty_remaining`
  (satuan dasar). Hanya qty & kedaluwarsa — **tanpa biaya**: nilai tetap rata-rata bergerak per (toko, item)
  (ADR-0004), sehingga Σ nilai = saldo GL tidak tersentuh; batch hanya menjawab "qty mana, kedaluwarsa kapan".
- Satu pintu: `valuation.record_movements` memanggil `batches.apply_movement` di dalam transaksi yang sama dengan
  mutasi; `reverse_movements` memanggil `batches.reverse_movement`. Alokasi disimpan di mutasi (`batches`) dan
  pembalikan mengembalikan ke batch yang sama (pembatalan masuk yang batch-nya sudah terpakai → sisa diambil FEFO).
- Keluar (transfer, retur vendor, penyesuaian, selisih opname, pemakaian): FEFO otomatis (kedaluwarsa terdekat dulu,
  tanpa tanggal paling akhir) lewat `$inc` bersyarat `qty_remaining ≥ ambil` — tidak pernah negatif; kurang →
  400 `BATCH_STOCK_SHORT`. Baris boleh menunjuk batch (`batch_id`/`batch_no`) → hanya dari batch itu.
- Masuk tanpa batch (saldo awal impor, kelebihan opname/penyesuaian, stok sebelum pelacakan dinyalakan) → batch
  "tanpa nomor" (tanpa tanggal). Transfer membawa alokasi kirim ke toko tujuan (susut dibebankan ke batch terakhir);
  batal transfer mengembalikannya ke asal.
- Menyalakan pelacakan / job harian `inventory_batch_expiry` menyelaraskan Σ batch = stok buku per (toko, item),
  menandai batch lewat tanggal `expired` (klaim atomik), dan mengirim peringatan hampir kedaluwarsa/kedaluwarsa per
  toko lewat outbox (`notification.push`). Ambang hari: setelan `BATCH_EXPIRY_WARN_DAYS` (bawaan 7) atau parameter
  `days` di `GET /api/inventory/batches/expiring`. Pembuangan = penyesuaian beralasan `expired` (dihitung waste).
- PPN masukan: profil pajak non-PKP pada tanggal GR → PPN masuk biaya perolehan (mutasi & Dr persediaan), GR ditandai
  `input_vat_capitalized` (retur/debit note mengikuti); PKP atau profil belum diatur → PPN masukan tetap aset.

## Konsekuensi
- Recall per nomor batch lintas toko (`GET /api/inventory/batches?batch_no=`, `…/{id}/movements`, dataset AI
  `inventory_batches`) dan halaman Persediaan › Hampir Kedaluwarsa tersedia tanpa mengubah HPP/GL.
- FEFO hanya alokasi qty; biaya keluar tetap rata-rata (bukan biaya batch).
- Opname per batch (P3/F4): sesi mencatat snapshot batch item terlacak; hitungan per `batch_id` (atau nomor +
  kedaluwarsa untuk batch yang baru ditemukan) dan selisih vs qty sisa batch itu saat submit dibukukan ke batch itu
  persis (mutasi `opname_diff` per batch, bukan FEFO); hitungan tingkat item untuk item ber-batch ditolak. Item tidak
  terlacak tetap per item. Impor saldo awal menerima nomor batch & kedaluwarsa (kunci impor per batch).
- Pemakaian resep/POS belum menulis mutasi (POS ditunda) — saat ditambah, otomatis FEFO lewat `record_movements`.
- Halal (sertifikat supplier) tidak dikerjakan (KP-10). Kapitalisasi PPN **perlu verifikasi konsultan pajak**.
