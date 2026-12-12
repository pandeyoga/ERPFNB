# Audit data putaran 1 · Sudut C — Fitur rencana/prototipe (POS API v1 dan rencana lain)

Repo `/home/user/ERPFNB` @ `e89753d` (baca-saja). Tanggal audit 12 Des 2026. Severity dinilai **untuk saat fitur dibangun sungguhan** (rubrik KONTEKS §9). Kode verifikasi: TK = terverifikasi di kode, DE = eksperimen, ST = bukti statis, DG = dugaan.

Skrip & keluaran mentah (atas SALINAN berkas) di `KERJA/putaran1/C/`:
`check_openapi.py` → `check_openapi.out` (rujukan silang OpenAPI ↔ kontrak ↔ enum), `check_example.py` → `check_example.out` (aritmetika contoh kontrak), `missing_endpoints.py` → `missing_endpoints.out` (frontend → route backend).

## 0. Ringkasan untuk pemilik

POS API v1 belum satu baris pun dibangun (tidak ada `routers/pos*`, tidak ada koleksi `pos_*`; `grep` nol). Kontraknya matang di sisi *transport* (envelope, idempotensi, offline-first, server sebagai sumber kebenaran uang), tetapi **model data di bawahnya masih "bentuk API", belum "bentuk data ERP"**. Tiga hal paling menentukan:

1. **Agregat `daily_sales` tidak mampu menampung apa yang dikirim POS** (pembulatan, diskon promo/manual, void, refund, pajak campuran, voucher banyak). Begitu POS sungguhan masuk, `submit` hari akan gagal atau angka dipaksa tangan — itu menggagalkan tujuan "server sumber kebenaran".
2. **Tidak ada aturan untuk order yang tiba setelah hari terkunci** (offline sampai 7 hari, `daily_sales` sudah `submitted`/`validated`/ditutup). Order diterima, struk tercetak, uang masuk, tetapi tidak pernah masuk GL.
3. **POS membuat model penjualan kedua** di samping yang sudah ada (`sales_transactions`/`sales_lines` milik Impor Cerdas, 4 kosakata channel, 3 sumber harga menu, 2 sumber cut-off hari bisnis). Ini mengulang pola AK5 (fitur baru dibangun di samping) yang justru diperingatkan audit 11 Des.

Jumlah temuan: **Kritis 1 · Tinggi 15 · Sedang 13 · Rendah 3** (total 32, C-01..C-32). Ada juga 9 hal yang diperiksa dan **tidak bermasalah** (§7).

## 1. Peta entitas rencana → sistem yang ada

| Entitas rencana (kontrak) | Nasib | Koleksi ada / baru | Catatan |
|---|---|---|---|
| Outlet + zona + cut-off + header/footer struk | **Perluas** | `outlets` | Ada `open_time/close_time`, `sales_tax_type`; **tidak ada** `timezone`, `business_day_cutoff`, struk. Zona waktu bisnis global `core/clock.py:6-8` |
| Terminal (T01, prefix struk) | **Baru** | `pos_terminals` | belum ada konsep terminal di mana pun |
| Perangkat, kode pairing, token | **Baru** | `pos_devices`, `pos_pairing_codes` | `refresh_tokens` milik pengguna (JWT), tidak cocok untuk perangkat |
| Kasir & PIN | **Baru** (kredensial) + pakai ulang `employees` | `pos_staff_credentials` | jangan menaruh PIN di `employees` (data sensitif disamarkan `routers/master.py:50-52`) |
| Master produk/harga/modifier | **Perluas** | `menu_items` (+ `pos_modifier_groups`) | `menu_items` tanpa SKU/pajak/modifier/harga per outlet; `brand_menu_items`/`public_menu_items` = 2 harga lain (D2) |
| Metode bayar | **Perluas** | `payment_methods` | `type` tak selaras dengan enum kontrak; belum ada flag POS/MDR |
| Kebijakan pajak PB1/SC | **Pakai ulang aturan** | `business_rules` (rule_type baru `tax_policy`) | SC sudah ada: `service_charge_policy` (`_business_rules/seeds.py:54`); PB1 belum ada di mana pun |
| Order/struk + baris | **Perluas** | `sales_transactions`, `sales_lines` | sudah ada, sudah dibaca AI (`ai/agent/datasets.py:98`), laporan menu (`routers/menu_master.py`); tanpa index selain `id` |
| Void / refund | **Baru + sambung** | `pos_refunds` → `credit_notes` (RFD) | refund penjualan yang ada per **daily_sales**, bukan per struk (`credit_note_service.py:187-206`) |
| Shift, cash movement, Z/X | **Baru** | `pos_shifts`, `pos_cash_movements` | pola `petty_cash_transactions` hanya acuan |
| Blok nomor struk | **Baru** | `pos_receipt_blocks` | `utils/number_series.next_doc_no(code)` tak punya lingkup outlet/terminal/blok |
| Idempotensi | **Baru** | `pos_idempotency` | tak ada mesin idempotensi generik di ERP |
| Agregat harian | **Perluas** | `daily_sales` | satu rekaman per outlet+tanggal (`core/db.py:342`); penulis ke-3 setelah form manual & Impor Cerdas |
| Member | **Pakai ulang** | `customers`, `loyalty_transactions` | `phone_key` unik sudah ada (`customer_service.py:138`); **belum ada** field persetujuan |
| Voucher | **Perluas** | `redemptions` (+ `rewards`) | klaim per `daily_sales`, bukan per order |
| Reservasi | **Pakai ulang** | `reservations` | DP/deposit tak punya jalur potong ke order |
| Stok per resep | **Baru penulis** | `inventory_movements` (tipe `sale`) | tipe `sale` terdaftar tetapi **tak ada penulisnya** (`inventory_service.py:149` hanya konstanta) |
| Log perubahan master (sync) | **Baru** | `pos_change_log` | `updated_at` master tidak andal (C-09) |
| Antrean efek samping | **Baru** | `pos_outbox` | tanpa transaksi multi-dokumen (standalone) |
| Event ERP→POS (SSE) | **Baru** | tanpa koleksi | proses tunggal; lihat C-24 |

Semua koleksi `pos_*` **wajib** didaftarkan di `core/collections.py` (CLAUDE.md "Data"); tes `test_collection_registry` akan gagal bila tidak.

## 2. Temuan Bagian 1 — konsistensi internal model rencana

### C-01 · Kritis · Order yang tiba setelah `daily_sales` terkunci/hari ditutup/periode terkunci tidak punya jalur masuk GL
- **Bukti:** kontrak `POS_API_CONTRACT.md:342` (order offline hingga 7 hari), `:212` (hanya `DAY_CLOSED` bila hari di-close), `:259` (daily_sales otomatis `submitted` setelah Z semua terminal). Kode: `outlet_service.py:140-146` (draft ditolak bila sudah `submitted/validating/validated`), `:274` (validasi hanya dari `submitted`), `services/smart_import/service.py:30,609-610` (`LOCKED` = dilewati). `assert_day_open` hanya memeriksa `daily_close_records` (`daily_close_service.py:354-359`), jadi hari yang `submitted` tetapi belum di-close lolos `DAY_CLOSED` namun agregat tak bisa diubah.
- **Verifikasi:** TK (alur dibaca penuh; belum ada kode POS untuk dieksekusi)
- **Akibat:** internet outlet putus sehari adalah hal rutin. Z-report ditutup dari order yang sudah terunggah, daily_sales ter-submit dan divalidasi finance; order offline susulan diterima server (`accepted`), struk sudah dicetak, uang sudah diterima, tetapi tidak masuk `daily_sales` maupun jurnal. Tidak ada rekonsiliasi Σ order ↔ daily_sales yang akan menangkapnya (rekonsiliasi `ai_finance/reconcile.py` membandingkan settlement, bukan jumlah struk). Pendapatan dan PB1 terutang kurang dicatat, tanpa terdeteksi.
- **Akar masalah:** teknis: agregat satu-rekaman-per-hari bersifat *terkunci*; desain: kontrak menganggap Z-report = akhir data; proses: tak ada penghalang kelengkapan (C-20).
- **Standar:** UU KUP pembukuan lengkap; PBJT dasar pengenaan = seluruh penerimaan (perlu dikonfirmasi ke konsultan/perda).
- **Kontrol ideal:** (a) shift tidak boleh `closed` sebelum semua order bernomor dalam blok shift itu terunggah (hitungan + rentang nomor + hash rantai dari perangkat); (b) order yang tiba untuk hari terkunci diterima ke status `late` + antrean "penyesuaian" yang **membuat dokumen koreksi** (daily_sales tambahan bertanda `adjustment_of` atau jurnal selisih), bukan ditolak dan bukan dibuang; (c) rekonsiliasi harian otomatis Σ order = Σ daily_sales; selisih → Anomaly Feed.
- **Perbaikan konkret:** tambahkan state `pos_orders.posting_status ∈ {pending, aggregated, late, adjusted}`; kolom `daily_sales.watermark` (jumlah & hash order yang masuk); izinkan `daily_sales` kedua per outlet+tanggal hanya dengan `kind="adjustment"` (index unik parsial `(outlet_id, sales_date)` untuk `kind="regular"`). **Perbaikan data:** n/a (belum ada data).
- **Tes yang membuktikan perbaikan:** kirim order hari D setelah daily_sales D `validated` → order `late`, `GET` Σ order(D) = Σ daily_sales(D) + adjustment(D); tes properti: untuk urutan acak {kirim, Z, submit, validate, kirim lagi}, selisih akhir = 0.
- **Terkait:** C-04, C-11, C-20

### C-02 · Tinggi · `daily_sales` tidak punya tempat untuk pembulatan, diskon promo/manual, void, refund, tips — hari tak bisa di-submit atau diisi tangan
- **Bukti:** kontrak `:252-259` (pemetaan hanya 7 field); `outlet_service.py:394-397` (`grand_total = revenue + SC + pajak − voucher`, tanpa pembulatan), `:251` (Σ pembayaran harus = grand_total ±1), `_journal/outlet.py:48-52` (satu-satunya diskon = `voucher_discount_amount`), `_journal/_common.py:152` (selisih jurnal > ±(n+1)//2 sen ditolak). Order contoh membawa `rounding` ±Rp 100 dan `order_discounts` tipe `promotion|manual` (`openapi:740-745`).
- **Verifikasi:** TK + ST (`check_example.out`: contoh punya `rounding: -200`)
- **Akibat:** dengan pembulatan ke Rp 100 per order, Σ pembayaran ≠ buckets+SC+pajak−voucher dengan selisih ribuan rupiah per hari → `submit` gagal (`ValidationError` toleransi Rp 1) setiap hari; orang akan menyunting `payment_breakdown`/bucket tangan agar lolos — menggugurkan "server sumber kebenaran" dan merusak jejak audit. Diskon promo/manual order-level tak punya akun; bila dimasukkan ke bucket (neto) maka laporan diskon hilang.
- **Akar masalah:** agregat dirancang untuk rekap manual outlet (revenue per bucket), bukan untuk penerimaan per struk.
- **Kontrol ideal:** identitas pembukuan per hari: `Σ payments(net) = Σ revenue_gross − Σ diskon(semua jenis) + SC + pajak + pembulatan`. Semua suku disimpan eksplisit dan masing-masing punya akun GL (diskon penjualan, pembulatan, retur).
- **Perbaikan konkret:** tambah field `daily_sales.discount_breakdown[{type: voucher|promo|manual|staff}]`, `rounding_amount`, `refund_amount`, `void_amount`, `net_receipts`; ubah `_calc_grand_total` + `post_for_daily_sales` + `submit` memakai identitas di atas; akun GL baru `pembulatan_penjualan` & `diskon_penjualan` di `gl_mapping`. Bucket = **bruto sebelum diskon order-level**, diskon baris bisa neto (pilih satu, dokumentasikan).
- **Tes:** tes kontrak lewat produsen asli (agregator) → `submit` → `validate`; jurnal seimbang untuk 1.000 order acak dengan pembulatan/diskon campuran.
- **Terkait:** C-03, C-05, C-10

### C-03 · Tinggi · Contoh kontrak saling bertentangan dan menolak dirinya sendiri; semantik `payments.amount` (tunai) ambigu
- **Bukti:** `POS_API_CONTRACT.md:199` (CASH `amount 150000`, `tendered 150000`, `change 5000`, total `:198` = 145000) vs aturan `:211` ("Σ amount = total tanpa kembalian"); `check_example.out`: Σ amount = 150.000 ≠ 145.000 (selisih = kembalian); SC 6.000 + pajak 13.200 + pembulatan −200 mengimplikasikan subtotal 126.000 yang tak cocok dengan kebijakan 5% SC + PB1 10% pada baris contoh (8 variasi dihitung: 115.920–138.600); respons server `§7.3` (subtotal 128.000, total 147.800) untuk **order yang sama** berbeda 2.800 dari klaim klien, jauh di atas toleransi Rp 100 → akan `422 TOTAL_MISMATCH`; pembulatan klien −200 vs server −40.
- **Verifikasi:** DE (`check_example.py`)
- **Akibat:** contoh ini pasti jadi fixture/uji kontrak tim aplikasi POS dan tes penerimaan. Bila implementator mengikuti contoh (`amount = tendered`), penjualan tunai tercatat lebih besar sebesar kembalian (kas "seharusnya" Z-report salah, `payment_breakdown` kas > uang nyata). Bila mengikuti aturan, contoh salah.
- **Kontrol ideal:** pisahkan **nilai terpakai** (`applied_amount`, masuk agregat) dari `tendered`/`change` (hanya informasi laci). Satu contoh yang lulus aturan sendiri, dijalankan sebagai tes di CI.
- **Perbaikan:** definisikan `payments[].amount` = nilai terpakai ke tagihan; `tendered`/`change` hanya untuk `cash`; tolak bila `amount>total` untuk non-tunai; perbaiki contoh dan jadikan tes: `scripts/audit_pos_contract.py` mengevaluasi contoh terhadap fungsi hitung server.
- **Tes:** contoh di dokumen ≡ fixture tes unit hitung harga (`quote`) → hasil sama persis.
- **Terkait:** C-02, C-21

### C-04 · Tinggi · Tiga penulis `daily_sales` (form manual, Impor Cerdas, agregator POS) tanpa penanda sumber → hitung ganda / tindih / pembaruan hilang
- **Bukti:** `outlet_service.py:124-216` (satu draf per outlet+tanggal, `$set` penuh), `smart_import/service.py:603-623` (`_apply_day`: baca semua `sales_transactions` hari itu lalu tulis; `_merge` menambahkan ke angka lama bila draf bukan `import_managed`, `:617-618,641-660`), `:396-415` (`_classify`: "ganti" bila file lebih besar). Tidak ada field `source`. Pemulihan sidik transaksi `_fp_tx` memakai `outlet|receipt_no|tanggal` (`:122-128`) — nomor struk POS tidak akan sama dengan nomor pesanan platform/ekspor.
- **Verifikasi:** TK; kondisi balapan: ST (aggregator = baca-semua-lalu-tulis, `:610-619`, dengan `yield` antar `await`)
- **Akibat:** (1) Dua order diproses bersamaan: A membaca baris tanpa B, B membaca keduanya dan menulis, A menulis belakangan → agregat tanpa B (pembaruan hilang). (2) Outlet yang mengimpor ekspor penjualan delivery (GoFood dsb.) sementara POS mengirim order `gofood` yang sama → pendapatan ganda; pencocokan lapis-4 hanya membandingkan sesama impor (`:303-318`). (3) Manajer menyunting draf yang dikelola POS dengan form manual → ditimpa agregator berikutnya tanpa jejak.
- **Kontrol ideal:** satu pemilik per hari per sumber: `daily_sales.source ∈ {manual, import, pos}` dan hari berstatus `pos` hanya ditulis agregator; rekalkulasi **serial per kunci (outlet, tanggal)** dengan flag `dirty` + job tunggal (pola `scheduler_locks`), bukan baca-semua-lalu-tulis dalam handler; delta `$inc` atau hitung ulang di bawah kunci.
- **Perbaikan konkret:** field `source`, `pos_managed`, `recomputed_at`, `watermark`; form manual dan Impor Cerdas menolak hari `pos` (atau membuat `adjustment` terpisah); kunci identitas lintas sumber untuk channel delivery (`external_order_ref`).
- **Tes:** 50 order serentak (harness `yield_ops`) → agregat = Σ order; impor delivery + order POS channel sama → tidak ganda.
- **Terkait:** C-01, C-12, C-30

### C-05 · Tinggi · Voucher: satu kode per daily_sales, diklaim saat validasi finance, nilai diskon tidak dari order
- **Bukti:** `outlet_service.py:337-370` (satu `voucher_code` per rekaman; "satu voucher = satu daily sales"; `_claim_voucher` saat validasi `:362-372`), `voucher_service.py:178-187` (nilai default Rp 10.000 bila reward tak punya `discount_value`; temuan POS-06 disebut `POS_API_CONTRACT.md:182`), kontrak `:208,255` (klaim atomik per `order.id`; `voucher_discount_amount = Σ diskon voucher`).
- **Verifikasi:** TK
- **Akibat:** satu hari POS bisa punya puluhan voucher; model sekarang menampung satu. Nilai diskon dihitung ulang server dari `validate_voucher` pada saat draf (`:154`) → menimpa Σ diskon per order → agregat ≠ Σ pembayaran. Voucher baru terklaim saat finance validasi — antara itu kode yang sama bisa dipakai di outlet lain (kasir A dan B sama-sama `validate` hijau).
- **Perbaikan:** klaim per order di `redemptions` (`claimed_reference_type="pos_order"`, `claimed_reference_id=order.id`, `status` atomik `pending→claimed` lewat `find_one_and_update`), `daily_sales.voucher_discount_amount` = Σ order (bukan dihitung ulang), kolom `voucher_codes[]`; `discount_value` wajib di `rewards` (hapus default 10.000).
- **Tes:** voucher sama dikirim dari 2 outlet serentak → tepat satu klaim; 30 voucher dalam sehari → Σ benar.
- **Terkait:** C-02, C-18

### C-06 · Tinggi · Metode bayar: enum kontrak ≠ `payment_methods.type`; `voucher`/`other` jatuh ke Kas di Tangan; `method_code` vs `payment_method_id`
- **Bukti:** `openapi:636` (`cash|card|qris|ewallet|transfer|voucher|other`); `_journal/_common.py:229-241` (`resolve_receipt_target`: yang tidak dikenal, termasuk `voucher`, `other`, `gift`, jatuh ke `cash_on_hand`; `marketplace` yang dibuat otomatis oleh Impor Cerdas `smart_import/service.py:529` tidak ada di enum kontrak); `daily_sales.payment_breakdown` memakai `payment_method_id` (`:100-112`), POS memakai `method_code`; `payment_methods.code` unik tetapi mudah diganti admin (`routers/master.py:31`).
- **Verifikasi:** TK
- **Akibat:** tender non-kas (voucher kertas, kartu hadiah, "other") dijurnal sebagai **kas** → kas buku lebih besar dari laci; terdeteksi hanya saat rekon kas/bank. Order `gofood` dibayar lewat apa? Kontrak diam (tidak ada tipe `marketplace`) → implementator memilih sendiri → Piutang Marketplace tak terbentuk.
- **Perbaikan:** satu daftar tipe bersama (`cash|card|qris|ewallet|transfer|marketplace|voucher|other`) di `payment_methods` dengan `settlement_account_ref` eksplisit; `resolve_receipt_target` **menolak** tipe tak dikenal (bukan default ke kas); kunci rujukan = `payment_method_id` (kode hanya tampilan); flag `pos_enabled`, `requires_reference`, `opens_drawer`, `mdr_pct`.
- **Tes:** tiap nilai enum → akun jurnal yang benar; tipe tak dikenal → 400 saat terima order, bukan kas.
- **Terkait:** C-02

### C-07 · Sedang · Kosakata channel/jenis order/status/bucket terpecah di 5 tempat
- **Bukti:** POS `walk_in|gofood|grabfood|shopeefood|reservation|other` + `order_type dine_in|takeaway|delivery` (`openapi:722-723`); form manual `dine_in|take_away|gofood|grabfood|shopeefood|other` (`frontend/.../DailySalesFormPkg/constants.js:4-9`); Impor Cerdas `Dine-in|Take-Away|Delivery|GoFood|GrabFood|ShopeeFood` (`smart_import/engine.py:21-29`); aturan bawaan `DINEIN|TAKEAWAY|GOFOOD...` (`_business_rules/seeds.py:15-19`); model `models/transactions.py:35`. Bucket: aturan bawaan punya `BAR` (`seeds.py:27`), jurnal hanya `food|beverage|other` (`_journal/outlet.py:55-58`; `bar` → `revenue_other` diam-diam). Status: klien `closed|voided`, server `accepted|voided|refunded|partially_refunded`, `sales_transactions.void:bool` (`service.py:552`).
- **Verifikasi:** TK + DE (`check_openapi.out`)
- **Akibat:** dataset `sales_channels`, dashboard dan Anomaly Feed mengelompokkan per string → channel yang sama terbelah ("Dine-in" vs "dine_in"); laporan channel POS tidak menyatu dengan impor.
- **Perbaikan:** satu kamus kanonik (kode snake_case) di `business_rules.sales_input_schema` + tabel pemetaan alias → kanonik dipakai Impor Cerdas, form, POS; bucket `bar` dipetakan eksplisit atau dihapus; satu enum status order (`closed`, `voided`, `refunded`, `partially_refunded`) dengan pemisahan status klien/server hanya di transport.
- **Tes:** semua jalur menulis kode kanonik; dataset `sales_channels` satu nilai per channel.
- **Terkait:** C-30

### C-08 · Sedang · Hari bisnis: zona global, cut-off ada di dua tempat, `business_date` bisa berubah pada data lama
- **Bukti:** kontrak `:41` (zona & cut-off per outlet, server memutuskan) vs `core/clock.py:6-18` (satu `settings.timezone` untuk seluruh grup) dan `outlet_service.py:88-89` (`sales_date` > hari ini WIB ditolak); cut-off Impor Cerdas = opsi impor, bawaan 4 (`engine.py:188`), dipakai pada jam teks lokal file (`:206`). `outlets` tak punya field zona/cut-off (`§6.3 kontrak`; `seed_demo.py:428` hanya `open_time/close_time`).
- **Verifikasi:** TK
- **Akibat:** outlet WITA/WIT: `business_date` bisa lebih maju dari "hari ini" WIB sehingga order sah ditolak; mengubah cut-off outlet memindahkan struk antar hari bila `business_date` dihitung ulang; impor dan POS memakai cut-off berbeda untuk outlet sama → struk yang sama jatuh di dua hari bisnis berbeda.
- **Perbaikan:** `outlets.timezone`, `business_day_cutoff` (efektif-bertanggal, riwayat), `business_date` **dihitung sekali saat order diterima dan disimpan tak berubah**; Impor Cerdas membaca cut-off outlet; `core/clock` menerima zona outlet (`today_for(outlet)`). Simpan **instan UTC + offset asli + business_date**.
- **Tes:** order 01:30 cut-off 04:00 → hari sebelumnya; ubah cut-off → order lama tetap; outlet WITA pukul 00:30 tidak ditolak.
- **Terkait:** C-01

### C-09 · Tinggi · Sinkron master: `updated_at` tak andal, harga menu 3 sumber, tanpa SKU/pajak/modifier/harga per outlet
- **Bukti:** `menu_recipe_service.py:136-137` (harga menu diubah tanpa `updated_at`); `smart_import/service.py:~590-600` (menu auto-dibuat `needs_review`, `price` dari file/null); `customers`/`loyalty_transactions` memakai `datetime` BSON, sebagian besar koleksi ISO string (`customer_service.py:50,219`; 154 pemakaian `.isoformat()` vs 42 objek langsung) — P4 belum dikerjakan (57 definisi `_now()` terpisah, `repositories/base.py` dipakai 1 file); D2 audit lama: `menu_items` vs `brand_menu_items` vs `public_menu_items` = 3 harga (`AUDIT_DATA_SCHEMA_2026-12-11.md:162`); kontrak `:171-172,§6.3` mengakui produk tanpa SKU/pajak/modifier.
- **Verifikasi:** TK
- **Akibat:** kursor `since=` berbasis `updated_at` melewatkan perubahan harga (POS menjual harga lama → `422 PRICE_MISMATCH` yang tak pernah sembuh sampai bootstrap penuh) atau salah urut karena tipe campur; penghapusan lunak (`deleted_at`) tak punya tombstone; item hasil impor yang belum ditinjau (`needs_review`) bisa terjual.
- **Perbaikan:** `pos_change_log` (seq monoton, entity, op, version, outlet-scope) ditulis oleh **satu fungsi** yang dipanggil semua jalur tulis master (harga, ketersediaan 86, pajak, metode bayar, staf); kursor = seq (bukan waktu); `410 CURSOR_EXPIRED` → bootstrap penuh; harga POS dari `menu_items` + `menu_prices(menu_item_id, outlet_id|brand_id, price, effective_from)`; `pos_enabled` + `needs_review=false` syarat tampil. Selesaikan P4 (helper stempel) **sebelum** menambah koleksi POS.
- **Tes:** ubah harga lewat layar Menu & Resep → muncul di `sync/changes`; hapus item → tombstone; kursor lebih tua dari retensi log → `CURSOR_EXPIRED`.
- **Terkait:** C-30, C-10

### C-10 · Tinggi · Kebijakan pajak: PB1 tidak punya entitas, `tax_type` per outlet (bukan per produk), pembulatan & dasar pajak tak terdefinisi
- **Bukti:** kontrak `:127-129,§6.3` ("belum ada kebijakan PB1 dan SC per outlet"); `outlet_service.py:118-121` (`tax_type` satu per outlet, `ppn` hanya bila di-set), `daily_sales.tax_amount` satu angka (`:174`); `openapi:649` `tax_category pb1|ppn|exempt` per produk; `price_includes_tax`, `sc_taxable`, pembulatan per baris/per order tidak dijelaskan. Akun PB1 = 2116 (`gl_mapping.py:68`).
- **Verifikasi:** TK
- **Akibat:** campuran produk (mis. roti kemasan/merchandise kena PPN, makanan kena PBJT) tak bisa dipisah di agregat → PPN keluaran (e-Faktur `efaktur_service.py:75`) atau PB1 salah dasar; pembulatan per baris vs per order mengubah pajak harian selisih ribuan; harga "termasuk pajak" tak didukung model.
- **Standar:** UU 1/2022 HKPD (PBJT maks 10%; perda), PMK 131/2024 (DPP nilai lain) — **perlu dikonfirmasi ke konsultan pajak** untuk dasar pengenaan (termasuk SC), pengecualian omzet kecil, pembulatan, dan kewajiban nomor struk berurutan.
- **Perbaikan:** rule_type `tax_policy` di `business_rules` (efektif-bertanggal, scope outlet→brand→group, sama dengan `resolve_rule`) berisi `pbjt_rate`, `sc_in_base`, `inclusive`, `rounding{level,mode,unit}`; `daily_sales.tax_breakdown[{type,base,amount}]`; jurnal memecah PB1/PPN per tipe; MVP: batasi `price_includes_tax=false`, `tax_category` satu per outlet (tolak campuran), buka P1.
- **Tes:** kuoter server untuk 200 kombinasi (inklusif/eksklusif × SC kena/tidak × pembulatan) = hitung ulang referensi independen; jurnal PB1 + PPN terpisah.
- **Terkait:** C-02, C-03

### C-11 · Tinggi · Void/refund/koreksi setelah agregasi dan setelah jurnal: tak ada jalur yang menjaga satu angka
- **Bukti:** kontrak `:226` (void hanya hari bisnis "masih terbuka"), `:227` (refund), `§11` batasan "tidak ada void/refund setelah validasi"; `credit_note_service.py:187-206` (RFD per **daily_sales**, pajak dibagi proporsional `amount*tax/gt`, hanya hari berstatus `validated` `:516-523`); `openapi:355-371` body refund tanpa `shift_id`, `staff_id`, waktu kejadian, nilai, alokasi SC/pajak/pembulatan; tak ada pembalikan poin loyalty (indeks unik `(reference_type, reference_id)` `core/db.py:345` membuat pembalikan dengan rujukan sama gagal; tipe transaksi `earn/redeem/adjustment/expire` `loyalty_service.py:35`).
- **Verifikasi:** TK
- **Akibat:** (1) refund tunai tak dapat dihubungkan ke shift → "kas seharusnya" Z-report salah (`kontrak:350 uji-8` mensyaratkan − cash refund). (2) Void pada hari yang sudah `submitted` ditolak ("hari terbuka" tak didefinisikan: hari bisnis terbuka menurut siapa?) sementara pelanggan sudah dikembalikan uang. (3) Refund parsial memakai pajak proporsional rata → PB1 salah bila baris kena pajak berbeda. (4) Poin loyalty tidak ditarik.
- **Perbaikan:** `pos_refunds` (append-only; `order_id`, baris, `amount`, `tax`, `service_charge`, `rounding`, `method_payment_id`, `shift_id`, `staff_id`, `approved_by`, `occurred_at`); refund sebelum submit → mengurangi agregat (netting) dan setelah submit/validate → otomatis membuat RFD/`credit_note` dengan `ref.type="pos_order"` dan mengalokasikan pajak per baris; `loyalty_transactions` tipe `reversal` dengan `reference_type="pos_refund"`; void hanya valid selama `posting_status=pending` atau lewat refund penuh.
- **Tes:** refund di tiga fase (sebelum submit, setelah submit, setelah validasi/periode terkunci) → total harian & PB1 tetap konsisten; poin ditarik tepat sekali.
- **Terkait:** C-01, C-02, C-20

### C-12 · Tinggi · Efek samping order "asinkron" tanpa outbox pada MongoDB standalone, proses tunggal
- **Bukti:** kontrak `:213-217,340` (poin, stok, daily_sales berjalan asinkron setelah simpan); topologi KONTEKS §2 (tanpa transaksi multi-dokumen, 1 proses); `smart_import/service.py:610-619` (`to_list(100000)`, hitung ulang hari penuh tiap commit).
- **Verifikasi:** ST (rancangan), DG untuk titik kegagalan
- **Akibat:** proses restart di antara "order disimpan" dan "poin/stok/agregat" → order tanpa efek samping tanpa penanda; kontrak sendiri tak menyebut cara mengulang. Hitung ulang hari penuh tiap order = O(n²) (1.000 order/jam × 12 jam).
- **Perbaikan:** `pos_outbox(kind, ref_id, status, attempts, next_attempt_at)` unik `(kind, ref_id)`, ditulis **sebelum** menjawab 201 (satu dokumen order memuat `posting_status` + `outbox_done[]`); job `pos_outbox` (pola `scheduler_locks`) idempoten per `kind`; agregat lewat flag `dirty` per `(outlet,tanggal)` (lihat C-04).
- **Tes:** matikan proses di tiap titik (harness) → setelah job, efek tepat sekali; laporan "order tanpa efek" kosong.
- **Terkait:** C-04, C-13

### C-13 · Tinggi · Stok per resep & HPP: tidak ada penulis `sale`, tidak ada jurnal HPP, pembukuan ganda dengan opname
- **Bukti:** `inventory_service.py:149`, `ai_domain/inventory.py:21` (tipe `sale` hanya dibaca; `grep` tak menemukan penulis); `_journal/` tidak memuat HPP penjualan (hanya `cogs` untuk selisih opname `_journal/inventory.py:39-57`); kontrak `:215` & uji penerimaan #10 (`:357`) mensyaratkan keduanya; resep per brand `menu_items` (`menu_recipe_service.py:3`), konversi satuan `ai_purchasing/units.py`.
- **Verifikasi:** TK
- **Akibat:** uji penerimaan #10 tak mungkin lulus; bila hanya stok dikurangi tanpa jurnal HPP maka saldo persediaan GL ≠ kartu stok; bila jurnal HPP dibuat **dan** selisih opname tetap dijurnal ke COGS → HPP dihitung dua kali. Menu tanpa resep/ber-`needs_review` → stok tak berkurang tanpa peringatan.
- **Perbaikan:** putuskan metode HPP (K-07); penulis tunggal `inventory_service.post_sale_consumption(order)` dengan `unit_cost` dari GR rata-rata (sudah ada `menu_recipe_service.item_costs`), `ref_type="pos_order"`; jurnal HPP harian di agregator (bukan per order); laporan "menu terjual tanpa resep".
- **Tes:** Σ stok keluar × biaya = HPP jurnal; opname setelah penjualan tidak menggandakan.
- **Terkait:** C-12

### C-14 · Tinggi · PIN supervisor ikut dalam badan permintaan/entitas yang disimpan; verifikasi PIN offline mengharuskan salinan verifikator di perangkat
- **Bukti:** `openapi:699,744` (`supervisor_pin` di baris diskon & `order_discounts`, ikut `OrderIn`), `:341,371,416` (void/refund/cash-movement); kontrak `:119` ("`supervisor_pin` di body"), `:93` (idempotensi menyimpan `hash body`, tetapi tidak melarang `payload` tersimpan); `openapi:105` PIN kasir 4–8 digit; ERP lain memakai PIN 6 digit non-trivial (`wa_bot/service.py:103-108`) dan kunci akun setelah 5 gagal (`auth_service.py:69-72`).
- **Verifikasi:** TK (rancangan) / DG (penyimpanan, karena belum ada kode)
- **Akibat:** PIN polos akan tersimpan di `sales_transactions`/log/`audit_log` bila payload disalin utuh (kebiasaan di ERP ini: `$set` dari body); PIN 4 digit = 10.000 kombinasi; kasir offline hanya bisa masuk bila perangkat memegang hash PIN (bcrypt 4 digit pecah dalam detik bila perangkat dicuri) — atau offline tak bisa login (bertentangan prinsip offline-first).
- **Perbaikan:** PIN **hanya** untuk otorisasi lokal; yang dikirim server adalah *bukti otorisasi*: `approval{approver_staff_id, approved_at, method:"pin_local", sig}` dengan `sig` HMAC memakai kunci perangkat; supervisor override butuh PIN ≥ 6 digit + lockout; hash PIN di perangkat memakai KDF lambat + salt per staf + batas percobaan lokal; larang field `*_pin` disimpan (daftar putih penyimpan).
- **Tes:** `grep` hasil di DB = tanpa `pin`; 6 PIN salah → kunci; order dengan `approval` tak valid → 422.
- **Terkait:** C-15, C-16

### C-15 · Sedang · Kredensial perangkat: `device_secret` tak dipakai di mana pun, kode pairing, `X-POS-Device-Id`, jendela pencabutan
- **Bukti:** `openapi:54` (`device_secret` dikembalikan, tetapi `/auth/token` meminta `device_id+refresh_token` saja `:63-70`; kontrak `§5.1` langkah 3 menyebut "kredensial" tanpa rincian); `kontrak:39` header `X-POS-Device-Id` dikirim klien; token akses 15 menit; `DEVICE_REVOKED` "request berikutnya"; kode pairing 8 karakter tanpa alfabet/percobaan; `/devices/register` `security: []`.
- **Verifikasi:** ST
- **Akibat:** rahasia yang tak punya fungsi = permukaan serangan dan kebingungan implementator; `device_id` dari header bisa dipalsukan bila server memakainya alih-alih klaim token; perangkat dicabut tetap boleh bekerja ≤ 15 menit (atau selamanya bila cek hanya saat refresh); brute force kode pairing 8 karakter tanpa batas percobaan per IP.
- **Perbaikan:** jelaskan: `refresh_token` berputar (one-time, hash disimpan, `token_version`), `device_secret` dihapus atau dipakai sebagai kunci HMAC penandatangan (C-14); `device_id` selalu dari klaim token; `pos_pairing_codes` menyimpan **hash** kode, TTL 15 menit, sekali pakai, 5 percobaan/IP; cek `status != revoked` di setiap permintaan (satu `find_one` per request atau cache 30 dtk); order dari perangkat dicabut diterima bila `closed_at ≤ revoked_at`, ditandai `post_revocation=true` untuk tinjauan.
- **Tes:** replay refresh lama → 401 dan perangkat dikunci; kode pairing salah ×6 → 429.
- **Terkait:** C-14, C-16

### C-16 · Sedang · Prinsipal perangkat belum dikenal pada RBAC/audit ERP; kunci kepemilikan di body order tak dipaksa
- **Bukti:** `core/security.py:178-215` (`scoped_outlet_ids/enforce_outlet_scope` mengandalkan dict pengguna `outlet_ids`/`permissions`); `outlet_service.py` (`created_by=user["id"]`, SoD `:274-277`); `core/audit.log(user_id=…)`; kontrak `:30,§5.2` (izin `pos.*` pada pengguna, tetapi token adalah **perangkat**); `OrderIn` memuat `outlet_id`, `terminal_id`, `shift_id`, `staff_id` dari klien (`openapi:~717-720`). Katalog agen otomatis mengekspos setiap route `require_perm` (`ai/agent/catalog.py:24-36`, `EXCLUDED_PREFIXES`) — `/api/pos/v1/admin/pairing-codes|devices/{id}/revoke` akan masuk katalog AI.
- **Verifikasi:** TK
- **Akibat:** tanpa prinsipal sintetis (`{kind:"device", id, outlet_ids:[X], permissions:[pos.*]}`) setiap service lama (`created_by`, audit, SoD) gagal atau mengisi `None`; body yang menyebut `outlet_id`≠ token harus ditolak (`OUTLET_OUT_OF_SCOPE`), `staff_id` harus staf outlet itu dan punya sesi aktif, `shift_id` milik terminal & terbuka pada `closed_at`. Agen AI bisa membuat kode pairing/mencabut perangkat atas nama pengguna (lewat usulan → persetujuan).
- **Perbaikan:** dependency `current_device()` yang menghasilkan prinsipal sintetis berbentuk pengguna; validasi silang kunci kepemilikan di satu fungsi `assert_ownership(order, device)`; `/api/pos/v1` perangkat tidak punya `require_perm` (tak masuk katalog), rute admin pairing/revoke → `EXCLUDED_PREFIXES` atau `READ_ONLY_PREFIXES` bila belum ada kebutuhan agen; izin baru `pos.device.manage`, `pos.order.read` di `core/perms_catalog.py` + `GRANTS` `rbac_sync`.
- **Tes:** body dengan outlet lain → 403; `tests/test_ai_action_coverage` tetap lulus dengan rute POS.
- **Terkait:** C-15

### C-17 · Tinggi · Data pelanggan di POS: tanpa persetujuan (UU PDP), pembuatan member otomatis, nomor telepon di perangkat/order
- **Bukti:** `openapi:~840` `consent_marketing` (POST /members) — `customers` tidak punya field persetujuan (`grep consent|opt_in|marketing` di `models/customer.py`, `routers/loyalty.py`: nihil); `routers/outlet.py:610-646` (member dibuat otomatis dari telepon + WA otomatis berisi total poin tanpa persetujuan); `customer_service.py:219-229` (nama "Member XXXX", email placeholder); order membawa `customer.phone` (`kontrak:188`), `sales_transactions.customer` menyimpan teks pelanggan (`smart_import/service.py:552`) tanpa retensi (registri `core/collections.py:87`, tanpa `retention=`).
- **Verifikasi:** TK
- **Akibat:** pemrosesan data pribadi tanpa dasar hukum/persetujuan terdokumentasi; kebocoran perangkat = daftar telepon pelanggan. Minimisasi: perangkat cukup menyimpan `member_id`/hash telepon, bukan nomor penuh, dan order cukup `member_id`.
- **Standar:** UU 27/2022 PDP (dasar pemrosesan, minimisasi, retensi, hak subjek, notifikasi 3×24 jam) — rincian kewajiban **perlu dikonfirmasi ke konsultan**.
- **Perbaikan:** `customers.consents[{purpose, granted_at, source, outlet_id, version_text}]`; earn poin boleh tanpa persetujuan pemasaran tetapi WA hanya bila `consents.wa=true`; order menyimpan `member_id` (+ `phone_key` hash bila perlu), nomor penuh hanya di `customers`; retensi `sales_transactions.customer` & PII sesuai registri; fungsi "data saya" (`ai/privacy.py`) diperluas ke POS.
- **Tes:** POST /members tanpa persetujuan → tak ada WA; hapus data subjek → `sales_transactions` kehilangan rujukan pribadi.
- **Terkait:** C-26

### C-18 · Tinggi · Idempotensi: cakupan kunci, masa simpan, dan tabrakan makna `409 CONFLICT`; `422` skema ikut dianggap "kirim ulang"
- **Bukti:** kontrak `:93` (kunci `(device_id, key)` 7 hari) & `:342` (umur order offline 7 hari) → kunci habis tepat saat order tertua dikirim; `:68-74` (409 CONFLICT = "anggap sukses"); `server.py:252-255` (`DuplicateKeyError` → 409 `CONFLICT` "Data yang sama sudah diproses"); `server.py:228-241` (validasi Pydantic → **422** `VALIDATION_ERROR`) vs kontrak 400 `VALIDATION_ERROR` dan 422 = "sinkronkan master lalu kirim ulang"; batch memakai satu `Idempotency-Key` sekaligus idempoten per-order (`:97`); middleware batas laju memakai kode `RATE_LIMIT_EXCEEDED` (`core/middleware.py:169`) vs kontrak `RATE_LIMITED`; `ForbiddenError` bawaan `FORBIDDEN` (`core/exceptions.py:32`).
- **Verifikasi:** TK
- **Akibat:** unik-index lain yang bentrok (mis. `(outlet_id, receipt_no)` untuk order **berbeda** setelah perangkat dipasang ulang dengan prefix sama) menghasilkan 409 CONFLICT yang oleh klien dianggap sukses → **order dibuang dari antrean POS tanpa tersimpan di server**. Kesalahan skema 422 memicu antrean mengulang selamanya. Kunci batch yang sama dengan isi batch berbeda (klien menyusun ulang setelah kegagalan sebagian) → `IDEMPOTENCY_MISMATCH` yang menahan order sah.
- **Perbaikan:** kode khusus `ORDER_DUPLICATE` (hanya jika `(outlet_id, id)` sama dan hash isi sama) vs `RECEIPT_NO_TAKEN`; masa simpan idempotensi ≥ 30 hari (> batas offline); batch tanpa kunci batch — idempotensi hanya per `order.id`; pemetaan kode galat server-wide untuk router POS (handler khusus agar 422 skema → `400 VALIDATION_ERROR`); sebut `FORBIDDEN`/`RATE_LIMIT_EXCEEDED`/`HTTP_ERROR`/426 pada daftar kode atau seragamkan.
- **Tes:** receipt_no sama + id beda → bukan "duplikat"; kirim 10× serentak → 1 order; 422 skema tidak diulang klien.
- **Terkait:** C-19, C-27

### C-19 · Sedang · Penomoran struk: `next_doc_no` tak punya lingkup outlet/terminal/blok; celah nomor; makna `YYMMDD`
- **Bukti:** kontrak `:243-246` ("memakai `utils/number_series` dengan scope outlet+terminal"); `utils/number_series.py:21-47` (`next_doc_no(code)` global, reset per bulan/tahun, tidak ada blok/scope); `openapi:/number-blocks` (`size ≤ 2000`, `expires_on`), contoh bootstrap `block_size 500`; prefix memuat tanggal blok (`CFS-T01-261024-`).
- **Verifikasi:** TK
- **Akibat:** blok yang tak terpakai "dikembalikan" saat shift ditutup → celah nomor (auditor pajak/perda dapat meminta penjelasan; kewajiban nomor urut perlu dikonfirmasi). Nomor yang dicetak pada tanggal kalender vs `business_date` (setelah tengah malam) berbeda → dua struk "berurutan" memiliki tanggal beda. Pemasangan ulang terminal memakai prefix sama → tabrakan (C-18).
- **Perbaikan:** `pos_receipt_blocks(terminal_id, first, last, status, used[])`; nomor = `{OUTLET}-{TERMINAL}-{seq}` **tanpa tanggal** (tanggal dari `business_date` di dokumen), seq monoton per terminal sepanjang usia terminal; blok tak terpakai ditandai `void` dengan alasan (bukan "dikembalikan"); deteksi celah di Z-report.
- **Tes:** 2 terminal × 3 blok paralel tanpa tabrakan; celah terdeteksi di Z.
- **Terkait:** C-18, C-20

### C-20 · Tinggi · Z-report/penutupan shift tanpa penghalang kelengkapan order; Z menjadi pemicu auto-submit
- **Bukti:** kontrak `§8` (`/shifts/{id}/close {counted_cash, counted_by, blind}` tanpa `order_count`/rentang nomor/`closed_at`), `:259` (daily_sales `submitted` setelah Z semua terminal); `kontrak:350-357` uji #8–9; tidak ada daftar terminal/shift yang diwajibkan untuk hari itu (tidak ada entitas terminal); shift melintasi cut-off (18:00 → 05:00) menghasilkan order pada 2 `business_date` dalam satu Z.
- **Verifikasi:** ST
- **Akibat:** Z dihitung dari order yang sudah terunggah; order offline tertinggal tidak ikut → kas seharusnya & penjualan di Z kurang; auto-submit memicu C-01. Terminal rusak/lupa tutup shift → hari tak pernah ter-submit (daily close macet tanpa batas/override).
- **Perbaikan:** `close` membawa `order_count`, `first_seq`, `last_seq`, `chain_hash` dari perangkat; server menahan shift di `closing` sampai tiap nomor dalam rentang terunggah (atau dinyatakan void bernomor); batas waktu + override manajer berjejak; Z dikelompokkan per `business_date`.
- **Tes:** Z dengan 1 order belum terunggah → `closing`, tidak ada auto-submit.
- **Terkait:** C-01, C-19, C-21

### C-21 · Sedang · Hitung buta bocor lewat X-report; selisih kas tak punya akun/checklist; hanya tunai yang dihitung
- **Bukti:** `openapi:798-806` `ShiftReport.expected_cash` ikut X-report (tersedia sebelum close; izin `pos.report.x`); kontrak `§8` ("dicatat sebagai temuan di checklist daily close"); `daily_close_service.get_status` hanya 4 butir (sales, petty cash, KDO/BDO, slip setoran `:93-97`), tidak ada kas POS; tak ada akun GL "selisih kas".
- **Verifikasi:** TK
- **Akibat:** kasir yang ingin menutupi selisih membaca `expected_cash` dari X-report lalu "menghitung" angka itu; selisih tidak pernah dijurnal (kas buku ≠ kas fisik tetap).
- **Perbaikan:** X-report tidak memuat `expected_cash`/`variance` sebelum `counted_cash` terkirim (`blind=true`); selisih di atas ambang → jurnal ke akun selisih kas (pola `petty_cash adjustment`), butir checklist "kas POS cocok", dan setoran bank (slip) dibandingkan dengan `counted_cash`.
- **Tes:** X-report tanpa expected; selisih −5.000 → jurnal dan anomali.
- **Terkait:** C-11, C-20

### C-22 · Sedang · Koleksi order tanpa index, retensi, dan registri; retensi audit 180 hari vs otorisasi void
- **Bukti:** `grep sales_transactions|sales_lines core/db.py` → nihil (hanya unik `id` otomatis); `core/collections.py:87-88` tanpa `retention=` (penyimpanan selamanya, tanpa batas kapasitas); `audit_log` retensi 180 hari (`collections.py:213`) padahal otorisasi void/diskon manual mestinya bertahan selama masa simpan dokumen pajak (UU KUP/UU 8/1997: 10 tahun — perlu dikonfirmasi); `smart_import/service.py:610-613` mengambil `to_list(100000)` per hari.
- **Verifikasi:** TK
- **Akibat:** 20 outlet × ≥1.000 order/jam → >100 jt dokumen/tahun (+baris); query laporan & agregator tanpa index `(outlet_id, business_date)` penuh scan; bukti otorisasi void hilang setelah 180 hari.
- **Perbaikan:** index `(outlet_id, business_date, status)`, unik `(outlet_id, client_id)` dan `(outlet_id, receipt_no)` parsial `source="pos"`; retensi eksplisit (arsip, bukan hapus) untuk order; `pos_approvals` terpisah dengan retensi 10 tahun; partisi arsip bulanan.
- **Tes:** `test_db_indexes`, `test_retention` diperluas; EXPLAIN agregator memakai index.
- **Terkait:** C-12

### C-23 · Sedang · Konvensi uang: integer Rupiah (kontrak) vs float rupiah (ERP) vs sen (jurnal); kuantitas pecahan × harga
- **Bukti:** kontrak `:43` ("Server menyimpan sampai sen"); `daily_sales` memakai `float` (`outlet_service.py:172-176`, `_num`), jurnal memakai `_to_sen` half-up lalu `/100` float (`_journal/_common.py:60-65,166-170`); kuantitas 0,250 kg × harga (kontrak `:44`) menghasilkan pecahan rupiah; toleransi Rp 1 per baris tak menyebut aturan pembulatan per baris vs per order.
- **Verifikasi:** TK
- **Akibat:** akumulasi float di agregat (≥ 1.000 order/hari) menyisakan selisih sub-rupiah yang ditelan `rounding_adjustment` jurnal (±(n+1)//2 sen) — tak tampak, tetapi hanya sampai batas; di atas itu `Journal tidak balance`.
- **Perbaikan:** simpan uang POS sebagai **integer rupiah** (atau sen) di `sales_transactions/lines`; agregasi integer; definisikan satu aturan pembulatan (per baris setelah diskon, half-up) di satu fungsi `pricing.compute()` yang dipakai `quote`, `orders`, dan tes; konversi ke float hanya di batas `daily_sales`.
- **Tes:** properti: Σ baris = Σ agregat dengan 10.000 order acak.
- **Terkait:** C-02, C-10

### C-24 · Rendah · Event ERP→POS (SSE) pada proses tunggal tanpa change streams
- **Bukti:** kontrak `§10`; topologi: 1 proses, tanpa replica set (KONTEKS §2); Caddy sebagai proxy.
- **Verifikasi:** ST
- **Akibat:** koneksi SSE hilang saat deploy/restart; tanpa buffer, event terlewat — **kontrak sudah menyatakan event hanya hint dan data ditarik via `/sync/changes`**, jadi dampak kecil. Risiko: 200 perangkat × koneksi panjang menghabiskan worker tunggal.
- **Perbaikan:** MVP cukup polling 60 detik; SSE di P2 dengan batas koneksi; sumber event = `pos_change_log` (bukan memori).
- **Terkait:** C-09

### C-25 · Sedang · Reservasi dan deposit tak terhubung ke order; telepon reservasi tidak memakai `phone_key`
- **Bukti:** `openapi:OrderIn.reservation_id`, kontrak `:187`; `services/_reservation/crud.py:121-122` (`deposit_amount/deposit_status` hanya angka di reservasi; `reports.py:114-126` agregasi), tidak ada jurnal DP (grep `deposit` pada `_journal/`: nihil); `core/db.py:491` index `customer_phone` string mentah; `_reservation/_common.py:44-57` varian telepon manual vs `phone_key` (`customer_service.py:138`).
- **Verifikasi:** TK
- **Akibat:** DP yang sudah dibayar tidak otomatis memotong tagihan di POS (double charge atau DP hilang); status `completed` reservasi tidak tersinkron dengan order; pencarian reservasi dari kasir memakai format telepon berbeda dengan member.
- **Perbaikan:** `payments[]` tipe `deposit_offset{reservation_id, amount}` yang menutup `deposit_status` (`paid → applied`) sekali (idempoten) dan menjurnal Dr uang muka / Cr piutang kartu atau kas; tambah `reservations.phone_key` dan index; keputusan akuntansi DP (K-09).
- **Tes:** order dari reservasi ber-DP → total dibayar + DP = tagihan; DP tidak dipakai dua kali.
- **Terkait:** C-06

### C-26 · Sedang · Poin loyalty: dasar perhitungan tak terdefinisi; pembalikan tak ada; member auto-create
- **Bukti:** `routers/outlet.py:556-606` (poin dari `amount_idr` yang dikirim kasir, `Rp 10.000 = 1 poin` `loyalty_service.py:86-100`); kontrak `:236` (poin dihitung server dari order, satu kali per `order.id`) tanpa menyebut basis (neto, bruto, termasuk SC/pajak/voucher); referensi unik `(reference_type, reference_id)` (`core/db.py:345`) menjaga earn ganda tetapi pembalikan butuh rujukan berbeda; `ConflictError` ketika sudah ada → klien menganggap sukses.
- **Verifikasi:** TK
- **Akibat:** poin dihitung dari angka berbeda di POS vs interim; refund tak mencabut poin; tier multiplier berubah antara earn dan refund.
- **Perbaikan:** basis = neto setelah diskon, sebelum SC & pajak (keputusan K-08), disimpan di order (`loyalty_base`, `points_earned`, `tier_multiplier_applied`); `reference_id = pos_order.id` (bukan nomor struk); tipe `reversal`.
- **Tes:** refund penuh mengembalikan poin tepat; refund parsial proporsional.
- **Terkait:** C-11, C-17

### C-27 · Sedang · OpenAPI tidak lengkap/selaras kontrak: endpoint admin & event tak ada; respons uang tak berskema; kode galat; `uuid` dan versi
- **Bukti:** `check_openapi.out`: semua `$ref` resolve (0 yatim) — **baik**; tetapi `admin/pairing-codes`, `admin/devices/{id}/revoke`, `events/stream` ada di kontrak (`:104,:112,§10`) dan tidak ada di OpenAPI; respons `void` (`openapi:343 '200': Voided`), `refunds` (`:373`), `shifts/open` (`:394`), `cash-movements` (`:418`) tanpa skema; `POST /auth/staff-login` dan `/orders/quote` tanpa `Idempotency-Key` (wajar untuk quote), `/number-blocks`, `/orders/batch`, `/shifts/{id}/close`, `/members` tanpa respons galat 4xx; ErrorItem enum tanpa 426 `UPGRADE_REQUIRED` (`kontrak:367`) dan tanpa `FORBIDDEN`/`RATE_LIMIT_EXCEEDED`/`HTTP_ERROR` yang nyata dikirim backend; `id` klien tertulis UUID v7 tetapi `type: string` tanpa pola; `Product.required` memuat `sku`, `tax_category`, `revenue_bucket` yang belum ada di master; `OrderIn.status` menerima `voided` dari klien padahal OrderResult tak punya `closed`; `changes[].version` tak didefinisikan (per entitas atau global).
- **Verifikasi:** DE (`check_openapi.py`)
- **Akibat:** endpoint yang memindahkan uang (void, refund, kas) tak punya kontrak respons → bentuk de facto ditentukan implementator; klien dibuat dari OpenAPI (generator) tidak punya admin & 426.
- **Perbaikan:** lengkapi, tambahkan `pattern` UUID v7, skema respons seluruh endpoint, `additionalProperties:false` pada permintaan, jalankan `check_openapi.py` + uji contoh terhadap skema di CI (`scripts/audit_pos_contract.py`).
- **Terkait:** C-03, C-18

## 3. Temuan Bagian 2 — kecocokan dengan sistem yang ada

### C-28 · Tinggi · Fitur dibangun di samping sistem lama (AK5): model order kedua, dua cut-off, 3 sumber harga
- **Bukti:** kontrak mendefinisikan "orders" baru (`:177-205`) sementara `sales_transactions/sales_lines` sudah ada dengan `fingerprint`, `business_date`, `channel`, `payment_split`, `void`, `refund`, `commission`, `payout` (`smart_import/service.py:545-557`) dan dibaca oleh dataset AI (`ai/agent/datasets.py:98-117`), laporan menu (`routers/menu_master.py`), rekonsiliasi (`ai_finance/recon.py`); registri hanya memberi pemilik `services/smart_import/` (`collections.py:87-88`) — `baseline` akses lintas-domain `tests/collection_access_baseline.json` hanya boleh turun.
- **Verifikasi:** TK
- **Akibat:** bila POS membuat `pos_orders` terpisah, semua laporan penjualan per struk/menu/channel (AI Analis, menu engineering, rekonsiliasi marketplace) buta terhadap POS atau terpaksa membaca dua koleksi (menambah utang lintas-domain, melanggar "satu angka satu fungsi").
- **Perbaikan:** satu koleksi struk (`sales_transactions`) + satu paket pemilik `services/sales_ledger/` (fungsi tulis tunggal untuk impor & POS, `source ∈ {pos, import:<nama>}`), fungsi baca resmi `sales_ledger.iter_receipts/recap_for_day`; migrasikan `smart_import` memakainya; tambahkan field POS secara aditif (lihat §4). `pos_orders` hanya bila dibutuhkan sebagai bukti mentah tak berubah (P1) tanpa PIN.
- **Tes:** dataset `sales_transactions` memuat order POS; `test_collection_registry` lulus; baseline tidak naik.
- **Terkait:** C-04, C-07, C-09

### C-29 · Sedang · Konteks AI: dataset, katalog aksi, dan impor harus mengenal koleksi POS
- **Bukti:** CLAUDE.md ("Koleksi transaksi baru… tambah dataset … di `agent/datasets.py`"; "endpoint baru wajib lolos `tests/test_ai_action_coverage.py`"); `ai/agent/catalog.py:24-36` (`EXCLUDED_PREFIXES` terdaftar manual).
- **Verifikasi:** TK
- **Akibat:** analis AI tak melihat void/refund/shift; endpoint admin POS terekspos ke agen (C-16).
- **Perbaikan:** dataset `pos_shifts`, `pos_refunds` (field whitelist + izin), `EXCLUDED_PREFIXES` untuk `/api/pos/v1/admin`; `body_hints` bila perlu; jalankan `scripts/gen_ai_guide.py` setelah menu/route guard berubah.
- **Terkait:** C-16, C-28

## 4. Rencana lain & utang audit lama (P4/P5)

### C-30 · Sedang · P4 (helper stempel) dan P5/D1–D10 belum dikerjakan — POS menambah gaya ke-58 dan bergantung pada D2/D3/D4
- **Bukti:** `AUDIT_DATA_SCHEMA_2026-12-11.md:243` ("Sisa… P4… P5"); HEAD: 57 file mendefinisikan `_now()` sendiri, `repositories/base.py` dipakai 1 file, 154 stempel ISO string vs 42 objek `datetime` (customers/loyalty); D2 harga menu 3 sumber (`:162`), D3 `outlets` vs `public_outlets` (`:163`), D4 `customers` vs `ar_customers` (`:164`), D7 pengaturan 3 tempat (`:167`), D8 berkas 5 indeks (`:168` — `image_url` produk & logo struk).
- **Verifikasi:** TK
- **Akibat:** kursor sinkron (C-09), retensi/`updated_at`, dan kunci idempotensi bergantung pada stempel seragam; D2 menentukan harga mana yang benar di kasir; menaruh kebijakan pajak/struk di `system_settings` vs `system_configs` (D7) mengulang kekacauan.
- **Perbaikan:** urutan wajib: **P4 sebelum koleksi POS** (helper stempel `core/stamp.py` + cek yang melarang `_now()` manual pada modul baru); D2 diputuskan (K-04) sebelum master POS; pengaturan POS ke `business_rules` dan `outlets`, bukan `system_settings` baru.
- **Terkait:** C-07, C-09

### C-31 · Rendah · Rencana AGENTIC_AI_PLAN: tidak ada pekerjaan data yang belum dibangun; sisa opsional
- **Bukti:** `AGENTIC_AI_PLAN_2026-11-25.md` §13: T1–T9, agen domain, F1 Beranda AI selesai; "Opsional yang butuh server pemilik: kotak masuk email (IMAP), voice note (STT), gateway WhatsApp"; K6 "simpan detail transaksi" sudah ada (`sales_transactions`, `sales_lines`).
- **Verifikasi:** ST
- **Akibat:** tidak ada utang skema baru dari rencana AI, kecuali butir dataset POS (C-29) dan retensi PII POS ke mesin `privacy.py` (C-17).

### C-32 · Rendah · Fitur frontend bertanda tiruan: tidak berkaitan data; bukan celah skema
- **Bukti:** `frontend/src/pages/public/publicContent.js:3` ("Placeholder data for all public pages"), `frontend/src/portals/procurement/PODetail.jsx:174` ("(mock)" saat email PO belum terkonfigurasi), `ComingSoonPage.jsx`; `missing_endpoints.out`: 732 route backend, hanya `/api/data`/`/api/users` (logger.js) tak cocok statis → **tidak ada layar yang memanggil endpoint yang belum ada**.
- **Verifikasi:** DE (skrip statis, perkiraan)
- **Akibat:** tidak ada.

## 5. Skema target bertahap (usulan)

Semua koleksi baru: daftarkan di `core/collections.py` (`domain="sales"`, backup `outlet`, `owners=("services/pos/",)`), `id` unik otomatis, uang **integer rupiah**, waktu = ISO UTC string **lewat helper stempel P4**, plus `business_date` string YYYY-MM-DD yang dihitung sekali.

### 5.1 MVP (pilot satu brand: order + agregasi + shift dasar)

| Koleksi | Field inti | Index (unik/parsial) | Invarian |
|---|---|---|---|
| `outlets` (+) | `timezone`, `business_day_cutoff`, `receipt_header/footer` | — | cut-off efektif-bertanggal (riwayat di `business_rules`) |
| `pos_terminals` | `outlet_id`, `code`, `receipt_prefix`, `active` | unik `(outlet_id, code)`; unik `receipt_prefix` | prefix tak dipakai ulang |
| `pos_devices` | `outlet_id`, `terminal_id`, `name`, `platform`, `status(active|revoked)`, `paired_at/by`, `revoked_at/by/reason`, `refresh_hash`, `token_version`, `last_seen_at` | unik parsial `(terminal_id)` `status=active`; `(outlet_id,status)` | satu perangkat aktif per terminal; revoke tak dapat dibatalkan |
| `pos_pairing_codes` | `code_hash`, `outlet_id`, `terminal_id`, `expires_at`(TTL), `used_at`, `attempts`, `created_by` | unik `code_hash` parsial `used_at=None`; TTL `expires_at` | sekali pakai; hash saja |
| `pos_staff_credentials` | `employee_id`, `outlet_ids`, `pin_hash`, `failed_count`, `locked_until`, `supervisor`(bool) | unik `employee_id` | PIN tidak pernah keluar server; lockout |
| `pos_idempotency` | `device_id`, `key`, `body_sha256`, `status`, `response`, `expires_at`(TTL 30 hr) | unik `(device_id, key)` | respons diputar ulang; tanpa PIN |
| `sales_transactions` (+) | `source:"pos"`, `client_id`(uuid7), `receipt_no`, `terminal_id`, `shift_id`, `device_id`, `staff_id`, `order_type`, `channel`(kanonik), `opened_at`,`closed_at`(UTC), `closed_at_offset`, `business_date`, `lines`(ref `sales_lines`), `discounts[{type,amount,promotion_id,approved_by}]`, `service_charge`, `tax_breakdown[]`, `rounding`, `total`, `payments[{payment_method_id, method_code_snapshot, applied, tendered, change, reference}]`, `status(closed|voided|refunded|partially_refunded)`, `posting_status(pending|aggregated|late|adjusted)`, `member_id`, `server_totals`, `payload_sha256` | unik parsial `(outlet_id, client_id)` & `(outlet_id, receipt_no)` untuk `source=pos`; `(outlet_id, business_date, status)`; `(shift_id)`; `(posting_status, outlet_id, business_date)` | Σ applied = total; total = Σ baris − diskon + SC + pajak + pembulatan (dihitung server, selisih klien ≤ toleransi disimpan); `business_date` tak berubah; append-only (koreksi lewat refund) |
| `sales_lines` (+) | `product_id`, `sku_snapshot`, `price_snapshot`, `modifiers[]`, `discount`, `tax_category`, `bucket` | `(transaction_id)`, `(outlet_id, business_date)` | snapshot harga/pajak saat transaksi |
| `daily_sales` (+) | `source`, `pos_managed`, `kind(regular|adjustment)`, `adjustment_of`, `discount_breakdown[]`, `rounding_amount`, `refund_amount`, `void_amount`, `tax_breakdown[]`, `order_count`, `watermark{last_seq,hash}`, `recomputed_at`, `dirty` | unik parsial `(outlet_id, sales_date)` untuk `kind=regular` | Σ payments = revenue_bruto − Σ diskon + SC + pajak + pembulatan − refund; satu pemilik penulis per `source` |
| `pos_shifts` | `outlet_id`, `terminal_id`, `device_id`, `opened_by`, `opened_at`, `opening_float`, `status(open|closing|closed)`, `first_seq`, `last_seq`, `order_count_claimed`, `chain_hash`, `counted_cash`, `expected_cash`, `variance`, `z_snapshot` | unik parsial `(terminal_id)` `status∈{open,closing}` | tutup hanya setelah semua nomor dalam rentang terunggah |
| `pos_receipt_blocks` | `terminal_id`, `first`, `last`, `status`, `void_reasons{}` | unik `(terminal_id, first)` | blok tak tumpang tindih; celah dijelaskan |
| `pos_outbox` | `kind`, `ref_id`, `status`, `attempts`, `next_attempt_at`, `error` | unik `(kind, ref_id)` | efek tepat sekali |
| `business_rules` rule_type `tax_policy` | `pbjt_rate`, `sc_in_base`, `inclusive=false`, `rounding` | — (pakai mesin yang ada) | satu aturan aktif per scope+tanggal |
| `payment_methods` (+) | `type`(enum bersama), `pos_enabled`, `requires_reference`, `opens_drawer`, `settlement_account_ref` | unik `code` (ada) | tipe tak dikenal ditolak |
| `menu_items` (+) | `sku`, `tax_category`, `service_charge`, `bucket`(eksplisit), `pos_enabled` | unik parsial `(brand_id, sku)` | `needs_review=false` syarat tampil |
| `pos_change_log` | `seq`(monoton), `outlet_id|null`, `entity`, `entity_id`, `op`, `version`, `at` (TTL 60 hr) | unik `seq`; `(outlet_id, seq)` | satu fungsi penulis; kursor kadaluarsa → bootstrap |

### 5.2 P1 (setelah pilot)
`pos_refunds` (+ sambung RFD dan pembalikan poin), `pos_cash_movements`, `pos_approvals` (bukti otorisasi, retensi 10 th), `pos_modifier_groups`, `menu_prices` (harga per outlet efektif-bertanggal), `customers.consents[]`, `reservations.phone_key`, tipe `deposit_offset`, jurnal HPP + penulis `inventory_movements` tipe `sale`, akun GL pembulatan/diskon/selisih kas, rekonsiliasi harian Σ order = Σ daily_sales, `payload` mentah tak berPIN (`pos_orders_raw`, arsip).

### 5.3 P2
`promotions` (rule engine: waktu, outlet, kombinasi, batas pakai atomik), event SSE dari `pos_change_log`, laporan selisih kas lintas shift, rekon payout marketplace per struk, tarif PB1 per produk campuran dan harga inklusif pajak.

## 6. Keputusan pemilik (dengan rekomendasi)

| # | Keputusan | Rekomendasi |
|---|---|---|
| K-01 | Order terlambat ke hari terkunci (C-01): ditolak, atau diterima sebagai penyesuaian? | Diterima ke `late` + dokumen penyesuaian; tidak boleh ditolak (uang sudah masuk). Batas umur 7 hari → perlu persetujuan manajer di atasnya |
| K-02 | Satu koleksi struk bersama impor & POS? (C-28) | Ya: perluas `sales_transactions` + paket `services/sales_ledger/` |
| K-03 | Siapa pemilik `daily_sales` per sumber (C-04) | Hari ber-`source=pos` hanya ditulis agregator; koreksi manual lewat dokumen penyesuaian |
| K-04 | Sumber harga menu (D2) dan harga per outlet | `menu_items` master + `menu_prices`; e-menu/website menyimpan `menu_item_id` |
| K-05 | Kebijakan pajak (C-10): PB1 tarif, SC masuk dasar pajak, inklusif/eksklusif, produk PPN campuran | **Konfirmasi ke konsultan pajak/perda**; MVP: eksklusif, satu jenis pajak per outlet |
| K-06 | Pembulatan tunai: akun GL & aturan | Akun "Pembulatan penjualan" (pendapatan lain-lain), pembulatan per order setelah pajak, hanya pada pembayaran tunai |
| K-07 | HPP penjualan: periodik (opname) atau per transaksi (resep)? | Per resep harian di agregator, opname hanya selisih; putuskan sebelum menyalakan pengurangan stok |
| K-08 | Basis poin loyalty | Neto setelah diskon, sebelum SC/pajak; dasar disimpan di order |
| K-09 | Akuntansi DP reservasi | Uang muka (kewajiban) → dikompensasi saat order; konfirmasi ke akuntan |
| K-10 | Persetujuan pelanggan (PDP) & minimisasi | Persetujuan tertulis per tujuan; perangkat menyimpan `member_id`, bukan nomor penuh; konsultasi hukum |
| K-11 | Penomoran struk: boleh ada celah (blok kadaluarsa)? | Nomor per terminal tanpa tanggal, celah wajib dijelaskan; **konfirmasi ke konsultan pajak/perda** apakah nomor urut wajib tanpa celah |
| K-12 | Perangkat dicabut: order yang sudah dibuat offline sebelum pencabutan | Diterima bila `closed_at ≤ revoked_at`, ditandai tinjau |
| K-13 | Selisih kas Z-report: ambang & akun | Akun selisih kas; ambang per outlet di `business_rules`; manajer menyetujui di atas ambang |
| K-14 | Urutan kerja: kerjakan P4 (helper stempel) dahulu? | Ya — blok pendahulu bagi `pos_change_log`, retensi dan idempotensi |

## 7. Diperiksa dan tidak bermasalah / terbantah

1. Semua `$ref` OpenAPI terselesaikan dan tidak ada skema yatim (`check_openapi.out`).
2. Envelope kontrak = envelope nyata backend (`core/exceptions.py:55-63`); `INSUFFICIENT_PERMISSION` dan `PERIOD_LOCKED` memang dipakai backend (`core/security.py:117`, `_journal/_common.py:38`).
3. Klaim "daily_sales unik per outlet+hari": benar, `ds_outlet_date_unique` (`core/db.py:342`), draf idempoten memakai `DuplicateKeyError` (`outlet_service.py:217-225`).
4. Klaim "PB1 diposting ke 2116 (bukan PPN)": benar (`gl_mapping.py:68`, `_journal/outlet.py:79-86`).
5. Normalisasi telepon (`phone_key`) dan unik `phone_key`: ada (`customer_service.py:138-150`), earn poin idempoten per `(outlet, struk)` (`routers/outlet.py:583-587`, `core/db.py:345`).
6. Klaim interim `§11` tepat: validasi draf, SoD validasi, klaim voucher atomik, toleransi Rp 1 (`outlet_service.py:251,274,287`).
7. Pemetaan metode bayar non-tunai sudah benar untuk `card/qris/ewallet/edc/marketplace/transfer` (`_journal/_common.py:229-241`); masalahnya hanya tipe di luar daftar (C-06).
8. Frontend: tidak ada pemanggilan endpoint yang belum ada (`missing_endpoints.out`, analisis statis perkiraan).
9. Pemisahan "event hanya hint" di kontrak (`§10`) sudah menutup risiko kehilangan event (turunkan C-24 ke Rendah).

## 8. Batasan audit

- Tidak ada kode POS untuk dieksekusi; semua temuan C-xx adalah analisis rancangan terhadap kode ERP yang ada (TK/ST). Titik "DG" disebut eksplisit.
- Skrip dijalankan atas salinan berkas; frontend→route hanya regex statis (tidak mengenal rute yang dibangun dinamis).
- Klaim hukum/pajak (PBJT, nomor struk berurutan, retensi, PDP) **perlu dikonfirmasi ke konsultan**; tidak ada regulasi baru diunduh.
