# Audit data putaran 2 · Sudut R5 — Desain ideal fitur rencana (POS API v1 dan sekitarnya)

Repo `/home/user/ERPFNB` @ `e89753d` (baca-saja). Tanggal 12 Des 2026. Dokumen ini **desain**, bukan temuan kode: POS belum satu baris pun dibangun (C §0). Severity R5-xx = akibat **bila desain ini tidak dipakai saat membangun** (rubrik KONTEKS §9). Ditautkan ke C-01..C-32 (putaran 1) dan K-11..K-23 (keputusan C yang dinomori ulang).

Kode verifikasi: **TK** terverifikasi di kode ERP, **ST** bukti statis/dokumen, **DG** dugaan/rekomendasi desain, **S** sumber sekunder (berita/artikel), **P** sumber primer (teks regulasi dibaca).

## 0. Ringkasan untuk pemilik

POS adalah fitur pertama di ERP ini yang menaruh **uang per struk, dari perangkat yang offline, di MongoDB standalone tanpa transaksi, dengan satu proses**. Semua kelemahan sistem berjalan (tanpa validator, penulis ganda tanpa compare-and-set, tanpa idempotensi, uang float, tanggal string campur, jejak audit dihapus) akan langsung mengenai fitur ini. Desain di bawah menutupnya sejak awal dengan lima keputusan kunci:

1. **Penjualan yang sudah terjadi tidak boleh ditolak karena alasan bisnis; ia diterima lalu ditandai** (hari terkunci, periode terkunci, harga beda, perangkat dicabut, terlalu lama offline). Yang ditolak hanya: tidak terautentikasi/di luar lingkup, skema rusak, id yang sama dengan isi berbeda. Kontrak lama (kontrak §3.2 dan §7.2: `409 DAY_CLOSED`, `422 *_MISMATCH`) membuang uang nyata dari antrean klien. (R5-01)
2. **Dua tanggal dan dua jendela terpisah:** `business_date`/masa pajak PBJT (tak berubah, dihitung sekali) versus `accounting_period` (posting GL, selalu periode terbuka). Order terlambat dan refund pasca-validasi menjadi **dokumen penyesuaian di periode terbuka**, tanpa membuka kunci periode dan tanpa menimpa angka lama. (R5-02)
3. **Buku pembantu uang POS yang append-only dan seimbang** (`pos_ledger`), agregasi ke `daily_sales`/GL hanya **proyeksi turunan** yang bisa dibangun ulang. `daily_sales` bukan lagi tempat kebenaran untuk hari ber-POS. (R5-03)
4. **Skema dulu:** setiap koleksi `pos_*` lahir dengan `$jsonSchema` + `$expr` invarian + index unik di registri; satu penulis per status; semua transisi CAS; uang integer, kuantitas milli, tarif basis-poin, waktu BSON Date. (R5-04..R5-08)
5. **Regulasi mengubah model data di tiga tempat:** pelaporan/perekaman transaksi PBJT ke Pemda (entitas yurisdiksi pajak + antrean umpan pajak), uang service (kewajiban, bukan pendapatan; pool per periode), dan PDP (buku persetujuan + minimisasi + penghapusan yang tidak merusak arsip pajak 10 tahun). (R5-14..R5-16)

### 0.1 Lima risiko desain teratas

| # | Risiko bila tidak ditangani | R5 | C |
|---|---|---|---|
| 1 | Order offline tiba setelah hari/periode terkunci → uang masuk, struk tercetak, tidak pernah ke GL/PBJT | R5-01, R5-02 | C-01 |
| 2 | Agregat harian `daily_sales` tidak sanggup menampung pembulatan/diskon/void/refund; orang menyunting tangan; tiga penulis tanpa penanda sumber | R5-03, R5-21 | C-02, C-04 |
| 3 | Idempotensi bocor: kunci kedaluwarsa (7 hari) sebelum order offline tertua tiba; `409 CONFLICT` dianggap sukses → order dibuang di klien | R5-06 | C-18 |
| 4 | Perangkat = prinsipal baru: BOLA lintas outlet, PIN di payload/audit, refresh tidak berputar, perangkat dicuri tetap hidup | R5-17..R5-19 | C-14..C-16 |
| 5 | Regulasi PBJT/PDP/uang service diabaikan di model: tidak ada NPWPD/jalur umpan Pemda, nomor/struk tak dapat dipertanggungjawabkan, PII ikut di perangkat | R5-14..R5-16, R5-24 | C-10, C-17, C-19 |

### 0.2 Batasan riset regulasi (jujur)

Sesi ini hanya dapat memakai **WebSearch**; `WebFetch` ke `peraturan.bpk.go.id`, `bapenda.jakarta.go.id`, `bi.go.id`, `hukumonline.com` gagal (`ENOTFOUND`: host di luar daftar jaringan yang diizinkan). Akibatnya **teks pasal primer tidak terbaca**; rujukan di §1 memakai hasil pencarian (URL primer ditautkan sebagai lokasi yang harus dibuka konsultan, status "P-belum-dibaca") dan sumber sekunder (diberi tanda **S**). Semua butir berstatus **perlu dikonfirmasi ke konsultan hukum/pajak**. Nomor pasal hanya disebut bila muncul di hasil pencarian atau dikenal luas; sisanya tidak disebut.

---

## 1. Regulasi yang mengubah model data (dengan sumber)

| # | Regulasi/standar | Apa yang dikatakan (yang terkonfirmasi) | Dampak pada model data | Status | Sumber |
|---|---|---|---|---|---|
| G1 | UU 1/2022 HKPD + PP 35/2023: **PBJT makanan/minuman**, kewenangan kab/kota; tarif ditetapkan perda maks 10%; pengecualian bila peredaran usaha ≤ batas perda (DKI: Rp 42 jt/bulan); toko swalayan/pabrik non-resto dikenai PPN, bukan PBJT | Objek, tarif maks, pengecualian ambang (S dari DDTC, snippet pencarian) | Pajak per **yurisdiksi** (bukan per grup): `tax_jurisdictions` efektif-bertanggal (tarif, ambang omzet, apakah SC masuk dasar, aturan pembulatan, jenis pelaporan). Satu outlet = satu yurisdiksi pada satu waktu. Produk non-resto (kemasan retail) bisa PPN → `tax_category` per produk, bukan per outlet | S; P-belum-dibaca | https://peraturan.bpk.go.id/Details/252130/pp-no-35-tahun-2023 · https://news.ddtc.co.id/apa-itu-pbjt-atas-makanan-dan-minuman-1802052 · https://news.ddtc.co.id/berita/daerah/1799846/threshold-pajak-restoran-di-dki-jakarta-naik-jadi-rp42-juta-per-bulan · https://news.ddtc.co.id/berita/nasional/35108/uu-hkpd-sah-pajak-hotel-restoran-hingga-parkir-digabung-jadi-satu |
| G2 | **Bon penjualan = bukti pembayaran dari subjek PBJT kepada wajib pajak sekaligus bukti pungutan pajak** (Pergub — daerah tidak terlihat di snippet; judul "PERGUB 35/2024") | Struk adalah dokumen pajak daerah → tidak boleh diubah, harus bernomor dan dapat dipertanggungjawabkan | Order immutable; reprint = salinan bertanda `COPY` (`print_count`); nomor struk diakui (digunakan/void/rusak), tak ada celah tanpa penjelasan; simpan `receipt_text_sha256` | P-belum-dibaca (snippet) | https://peraturan.bpk.go.id/Download/366577/PERGUB%20No.%2035%20Tahun%202024.pdf |
| G3 | **Perekaman/pelaporan transaksi ke Pemda** (tapping box / alat perekam: dikenal di banyak daerah — mis. Cirebon, Tanah Bumbu "PEDATI"). Tidak ditemukan satu pasal nasional; diatur perda/perkada tiap daerah. DKI menyediakan pelaporan SPTPD online | PBJT = self-assessment; Pemda memverifikasi dengan alat rekam/pemeriksaan. Kewajiban real-time & standar teknis **tidak terkonfirmasi** | Entitas `tax_feeds` (mode: none/tapping_box/api_push/file) + `tax_feed_outbox` (ack, retry) per outlet; identitas wajib pajak daerah: `npwpd`, `nopd` per outlet; kanonik ekspor struk; kemampuan POS menjadi *sumber umpan* (device→box lokal bila diwajibkan) | S; **DG** | https://kalimantansmart.info/bapenda-tanah-bumbu-tekankan-pentingnya-pemahaman-pajak-daerah-bagi-pelaku-usaha/ · https://bapenda.jakarta.go.id/peraturan-perpajakan/unduh/buku-saku-pbjt-makanan-dan-minuman |
| G4 | **Masa pajak PBJT** bulanan (SPTPD per masa, DKI via pajakonline) | SPTPD per masa; koreksi masa lalu = pembetulan (rincian perda) | Order memuat `tax_masa` (YYYY-MM dari `business_date`); `tax_masa_status` (open/reported) per outlet; order/refund yang jatuh ke masa terlapor membuat **`tax_correction_items`** untuk ditinjau konsultan, bukan mengubah angka lama | S | https://news.ddtc.co.id/literasi/tips-trik/1819975/cara-lapor-sptpd-untuk-pbjt-makananminuman-secara-online-di-jakarta |
| G5 | **Uang service**: PP 36/2021 jo PP 51/2023; PP 49/2025 tercatat sebagai perubahan kedua PP 36/2021. Prinsip yang tersurat di sumber sekunder: pengusaha mengumpulkan dan mengelola uang service, mengumumkan hasil kepada pekerja secara tertulis sebelum dibagikan; PP 51/2023 terutama soal upah minimum (tidak terlihat menyentuh uang service) | Uang service titipan untuk pekerja | `service_charge_ledger` (kewajiban, bukan pendapatan) → pool per outlet+periode → pembagian lewat payroll (modul sudah ada `service_charge_periods`). Struk memisahkan `service_charge` dari harga. Perlu cek apakah PP 49/2025 mengubah pasal terkait | S; P-belum-dibaca; cek PP 49/2025 | https://peraturan.go.id/files3/pp-no-36-tahun-2021_asli.pdf · https://peraturan.bpk.go.id/Details/270269/pp-no-51-tahun-2023 · https://www.peraturan.go.id/files/pp-no-49-tahun-2025.pdf · https://www.hukumonline.com/klinik/a/uang-servis-lt551202697bedb |
| G6 | **QRIS & MDR** (BI): MDR ditanggung merchant, tidak boleh dibebankan ke konsumen; tarif **berjenjang menurut kategori merchant & nominal**, dan berubah-ubah (siaran pers BI 17 Agt 2026: MDR 0% s.d. Rp 100 rb untuk semua kategori mulai 1 Okt 2026; di atas itu mis. 0,7% — angka final dari siaran pers resmi) | MDR bukan konstanta | `payment_methods.mdr_rules[]` efektif-bertanggal `{category, amount_from, amount_to, bp}`; `settlement` mencatat MDR **aktual** per transaksi (hasil penyedia), bukan hasil hitung ulang; larangan "surcharge QRIS" ke pelanggan sebagai validator (tidak ada baris tambahan tipe `payment_fee` ke konsumen) | S (BI via pencarian; teks tak dibaca) | https://www.bi.go.id/id/publikasi/ruang-media/news-release/Pages/sp_2815926.aspx · https://www.bi.go.id/id/publikasi/ruang-media/cerita-bi/Pages/mdr-QRIS.aspx · https://www.bi.go.id/id/fungsi-utama/sistem-pembayaran/ritel/kanal-layanan/qris/default.aspx |
| G7 | **Uang elektronik / stored value**: PBI 23/6/PBI/2021 (PJP) mengatur penerbit uang elektronik; batas saldo (unregistered Rp 2 jt; registered Rp 10 jt; arus masuk Rp 20 jt/bulan) tercatat di PBI 20/6/2018 dan dikutip Hukumonline sebagai Pasal 160 PBI 23/2021 (atribusi tidak konsisten). Apakah *closed-loop* milik restoran (deposit/saldo kartu) wajib izin: **tidak terkonfirmasi** | Menerima setoran pelanggan untuk saldo yang dapat dipakai berulang berisiko menjadi penerbitan uang elektronik | MVP **tanpa saldo isi-ulang**. Voucher/gift card nominal tetap, sekali pakai (`gift_vouchers`), poin = loyalty (tidak dapat ditarik/dipindah). Entitas `stored_value_*` ditunda sampai ada opini hukum; bila nanti dibuat wajib `balance_cap`, `kyc_level`, ledger append-only | S; **konsultan hukum (BI)** | https://www.bi.go.id/id/publikasi/peraturan/Pages/PBI_230621.aspx · https://www.bi.go.id/id/publikasi/peraturan/Pages/PBI-200618.aspx · https://www.hukumonline.com/klinik/a/dasar-hukum-uang-elektronik-lt693236a46bba3/ |
| G8 | **PPN** untuk restoran: makan di restoran = objek PBJT, bukan PPN (S). PPN muncul hanya untuk penyerahan non-restoran (kemasan retail, merchandise) bila PKP | `tax_category` per produk (`pbjt`/`ppn`/`exempt`); tarif/DPP PPN mengikuti PMK 131/2024 (KONTEKS §6) | S | https://news.ddtc.co.id/ingat-makan-di-restoran-jadi-objek-pajak-daerah-tak-kena-ppn-11-39211 |
| G9 | **UU PDP 27/2022**: pengendali wajib dasar pemrosesan (persetujuan eksplisit bila dasarnya persetujuan), pelaksanaan hak subjek, notifikasi kegagalan pelindungan (3×24 jam per KONTEKS §6); Pasal 20 ayat (1), 28, 46 muncul sebagai dasar sanksi administratif (isi pasal tidak terbaca); Putusan MK 151/PUU-XXII/2024 mengubah Pasal 53 ayat (1) huruf b (tak terkait data POS) | Data pelanggan di perangkat/struk/loyalty | `consent_ledger` (append-only: tujuan, versi teks, kanal, outlet, waktu, penarikan); order hanya `member_id`; nomor telepon penuh hanya di `customers`; pencarian di perangkat lewat HMAC-hash; log akses PII; penghapusan = hapus PII di `customers`, order tetap (pseudonim) | S; **konsultan hukum** | https://jdih.komdigi.go.id/produk_hukum/view/id/832/t/undangundang%2Bnomor%2B27%2Btahun%2B2022 · https://jdih.kemenkeu.go.id/download/46c17b53-4a45-411c-9b76-c6799e5769fc/UU_Nomor_27_Tahun_2022%20Perlindungan%20Data%20Pribadi.pdf |
| G10 | **Retensi**: UU KUP (pembukuan/dokumen 10 tahun) dan UU 8/1997 Dokumen Perusahaan (10 tahun) — dari KONTEKS §6 | Order/struk, jurnal, persetujuan override: 10 tahun, tidak boleh dihapus | `retention` di registri = **arsip** (pindah ke koleksi dingin), bukan hapus, 10 tahun; `audit_log` 180 hari **tidak boleh** menjadi satu-satunya bukti override (C-22) | KONTEKS; konsultan | — |
| G11 | **PSAK 115** (= IFRS 15; menggantikan ISAK 10 program loyalitas): sebagian harga transaksi dialokasikan ke poin sebagai **liabilitas kontrak** sampai ditukar; estimasi penebusan diperbarui berkala (contoh praktik KFC Indonesia) | Poin bukan beban promosi saat diberikan | `loyalty_ledger` bernilai rupiah (`points`, `alloc_value_idr` snapshot), akun `loyalty_liability`, estimasi `breakage` per periode (job), voucher/gift card = liabilitas sampai dipakai/kedaluwarsa | S; akuntan | https://www.pwc.com/id/en/publications/assurance/psak-pocket-guide-2026.pdf · https://annual-reports.kfcku.com/2022/files/basic-html/page270.html |
| G12 | **PSAK 202** (persediaan) / PP 86/2019 keamanan pangan | Pemakaian bahan menurut resep = HPP | Konsumen outbox `sale_consume` menulis `inventory_movements` tipe `sale`, `cogs` snapshot di baris order (biaya saat transaksi) | KONTEKS | — |

Catatan akurasi: tidak ada klaim di tabel ini yang berasal dari pembacaan teks primer. Prioritas konfirmasi konsultan: **G3** (apa yang wajib pada kota/kab mana outlet berada), **G1** (SC masuk dasar? pembulatan?), **G2** (nomor urut/celah), **G7** (saldo/gift card), **G5** (PP 49/2025).

---

## 2. Konvensi data (berlaku untuk semua koleksi `pos_*` dan ledger)

| Aspek | Aturan ideal | Alasan / pelajaran sistem lama |
|---|---|---|
| **Uang** | **Integer Rupiah** (BSON `int`/`long`; validator melarang `double`/`decimal`). Pecahan sen tidak ada. Satu fungsi `pricing.compute()` (per baris, setelah diskon, half-up ke rupiah; urutan: baris → diskon → SC → pajak → pembulatan order) dipakai `quote`, intake, tes, dan perangkat (vektor uji bersama). Konversi ke float hanya di tepi `daily_sales` lama | C-23: float di `daily_sales`, sen di jurnal |
| **Kuantitas** | `qty_milli` integer (0,250 kg = 250). Harga satuan integer per satuan dasar; `line_gross = round_half_up(qty_milli × unit_price / 1000)` | pecahan rupiah dari qty desimal |
| **Tarif** | `rate_bp` integer basis poin (10% = 1000), `Decimal128` hanya bila perda memakai tarif tak bulat | float 0.1 |
| **Instan waktu** | **BSON Date (UTC)** untuk `*_at` pada koleksi baru. (Alasan teknis: index TTL MongoDB hanya bekerja pada tipe Date; skema target C §5 memakai ISO string **dengan** TTL → TTL tidak akan pernah menghapus: cacat desain. Lihat R5-05.) Serialisasi ke string ISO hanya di tepi API | C-30 gaya ke-58; string campur sistem lama |
| **Tanggal bisnis** | `business_date` string `YYYY-MM-DD` (validator regex), dihitung **sekali** server dari `effective_at`, zona & cut-off outlet **yang berlaku pada saat itu** (`outlet_calendar` efektif-bertanggal); **tidak pernah dihitung ulang**. Koreksi hanya lewat penyesuaian. Selain itu: `tax_masa` (YYYY-MM) dan `accounting_period` (YYYY-MM, diisi saat posting) | C-08 |
| **Waktu perangkat** | Simpan `device_closed_at` (klaim) + `received_at` (server) + `effective_at` (dipakai) + `clock_flag ∈ {ok, skew, future, ancient}`. `effective_at = device_closed_at` jika selisih terhadap `received_at − upload_delay_plausible` masuk batas; selain itu `received_at` dan `clock_flag`. UUID v7 memuat timestamp buatan klien → **jangan dipakai sebagai waktu atau urutan tepercaya** | RFC 9562 |
| **ID** | `id` server = UUID v4/ULID; `client_order_id` = UUID v7 (regex di validator, unik per outlet). Referensi lintas koleksi pakai `id`, bukan nomor struk/kode | C-19, C-26 |
| **Idempotensi (dua lapis)** | (1) **Kunci alami permanen** pada dokumen bisnis: unik `(outlet_id, client_order_id)` — hidup selama dokumennya hidup (10 tahun); (2) **`Idempotency-Key`** hanya untuk operasi non-dokumen (open shift, cash movement, refund request) dengan simpanan `pos_idempotency` TTL ≥ 45 hari (> batas umur offline 30 hari) berisi hash isi kanonik + ringkasan respons. Respons replay order **dibentuk ulang dari dokumen order** (`server_totals`, `status`), tidak disimpan terpisah → tak ada kondisi "kunci habis, order masih ada" | C-18; IETF idempotency-key draft |
| **Ringkas isi** | `payload_sha256` = SHA-256 dari JSON kanonik (RFC 8785-style) **setelah membuang field rahasia**; payload mentah tidak disimpan (hanya field daftar putih) | C-14 |
| **Kosakata** | Satu modul enum (`pos/enums.py`) → diekspor ke validator JSON Schema, OpenAPI, tes; channel/order_type/payment type/status. Tipe tak dikenal = 400, tidak pernah default ke kas | C-06, C-07 |
| **Soft-delete** | Master tak pernah dihapus keras bila direferensikan; `archived_at` + tombstone di change log | C-09 |

---

## 3. Model data ideal

### 3.1 Hierarki lingkup dan identitas

```
grup (tunggal, DB ini)
 └─ brand
     └─ outlet  ── lifecycle: planned → active → closing → closed   (tak pernah dihapus)
         ├─ outlet_calendar[]  (efektif-bertanggal: timezone, cutoff, tax_jurisdiction_id, receipt header/footer)
         ├─ terminal           (kode, receipt_prefix tak dipakai ulang, active)
         │    └─ device        (satu aktif per terminal; kunci publik; token_version; revoked_at tak dapat dibatalkan)
         │         └─ shift    (satu open|closing per terminal)
         │              └─ order/struk (immutable) ── adjustments (void/refund/chargeback) 
         └─ staff_assignment[] (employee ↔ outlet, peran POS, masa berlaku `valid_from/valid_to`)
```

Aturan identitas dengan masa berlaku:
- **Perangkat**: `paired_at`, `revoked_at`, `revoked_reason`; kepemilikan terminal efektif-bertanggal (pemasangan ulang = perangkat baru, terminal sama, `receipt_prefix` tetap tapi **seq melanjutkan**, tidak mulai dari 1).
- **Kasir/supervisor**: kredensial (`pos_staff_credentials`) terpisah dari `employees`; peran POS efektif-bertanggal di `pos_staff_roles{employee_id, outlet_id, role, valid_from, valid_to}`. Verifikasi otorisasi order offline memakai peran **pada `approved_at`**, bukan sekarang (resign/mutasi tidak membatalkan struk lama; K-21).
- **Pelanggan**: `customers` tetap pemilik PII; `consent_ledger` mencatat persetujuan; duplikat digabung lewat `customer_merges` (append-only, `survivor_id`, `merged_ids[]`, tanpa menulis ulang order — order menyimpan `member_id` lama dan resolver mengikuti rantai merge).

### 3.2 Mermaid ER (ideal)

```mermaid
erDiagram
    OUTLET ||--o{ OUTLET_CALENDAR : "efektif-bertanggal"
    OUTLET }o--|| TAX_JURISDICTION : "pada tanggal T"
    TAX_JURISDICTION ||--o{ TAX_POLICY_VERSION : "tarif/ambang/SC-in-base"
    OUTLET ||--o{ TERMINAL : has
    TERMINAL ||--o{ DEVICE : "satu aktif"
    DEVICE ||--o{ PAIRING_CODE : "dibuat admin, hash"
    TERMINAL ||--o{ RECEIPT_BLOCK : "blok nomor"
    TERMINAL ||--o{ SHIFT : opens
    SHIFT ||--o{ POS_ORDER : contains
    POS_ORDER ||--o{ ORDER_ADJUSTMENT : "void/refund/chargeback"
    POS_ORDER ||--o{ PAYMENT_ATTEMPT : "tender non-tunai"
    PAYMENT_ATTEMPT ||--o{ PROVIDER_EVENT : "callback mentah append-only"
    PAYMENT_ATTEMPT }o--o| SETTLEMENT_BATCH : "dicocokkan"
    POS_ORDER ||--o{ OUTBOX : "efek samping"
    POS_ORDER ||--o{ LEDGER_TXN : "posting tender/pendapatan/pajak"
    ORDER_ADJUSTMENT ||--o{ LEDGER_TXN : "reversal"
    SHIFT ||--o{ CASH_MOVEMENT : "buku laci"
    CASH_MOVEMENT ||--o{ LEDGER_TXN : ""
    LEDGER_TXN ||--o{ DAILY_PROJECTION : "dirollup per outlet+business_date"
    DAILY_PROJECTION ||--o| DAILY_SALES : "source=pos (turunan)"
    DAILY_PROJECTION ||--o{ GL_JOURNAL_ENTRY : "1 JE per hari (+ penyesuaian)"
    POS_ORDER }o--o| CUSTOMER : member_id
    CUSTOMER ||--o{ CONSENT_LEDGER : ""
    CUSTOMER ||--o{ LOYALTY_LEDGER : "append-only"
    POS_ORDER }o--o{ VOUCHER_REDEMPTION : "klaim per order"
    DEVICE ||--o{ STAFF_SESSION : ""
    OUTLET ||--o{ TAX_FEED_OUTBOX : "umpan Pemda"
    MASTER_CHANGE_LOG }o--|| OUTLET : "seq monoton"
```

### 3.3 Buku uang POS (`pos_ledger`) dan nasib `daily_sales`

**Mengapa buku sendiri:** ERP punya `journal_entries` GL (dengan kunci periode, 1 JE per dokumen). 1.000 order/jam × 20 outlet tidak boleh jadi 1 JE per struk. Tetapi angka harian harus dapat ditelusuri ke struk dengan identitas yang selalu seimbang. Jadi:

- **`pos_ledger`** (buku pembantu operasional; *append-only*, tak ada update/delete; koreksi = txn pembalik baru). Satu dokumen `txn` = satu kejadian uang dengan `lines[]` tertanam (atomik karena satu dokumen — tidak butuh transaksi multi-dokumen). Validator `$expr`: Σ`debit` = Σ`credit`.
- **Akun pembantu** (kamus tetap, dipetakan ke GL lewat `gl_mapping` saat rollup): `cash_drawer`, `clearing:{qris|card|ewallet|transfer}`, `marketplace_receivable:{channel}`, `voucher_liability`, `deposit_liability`, `loyalty_liability`, `revenue:{food|beverage|other}`, `discount:{voucher|promo|manual|staff}`, `service_charge_payable`, `tax_payable:{pbjt|ppn}`, `rounding`, `refund_contra`, `cash_over_short`, `mdr_expense`, `voucher_conflict_loss`.
- **Posting order** (dibuat oleh konsumen outbox `post_order`, kunci unik `(source_type="order", source_id, kind="sale")` → tepat sekali): Dr tender (kas = `applied` bukan `tendered`; non-kas ke `clearing:*`/`marketplace_receivable`) + Dr diskon; Cr `revenue:{bucket}` (**bruto sebelum diskon order**) + Cr `service_charge_payable` + Cr `tax_payable` ± `rounding`. Identitas yang juga menjadi invarian: `Σ applied = Σ revenue_gross − Σ diskon + SC + pajak + rounding` (C-02).
- **Proyeksi harian** `pos_daily_projection(outlet_id, business_date)`: dihitung ulang dari ledger oleh **satu** job (kunci `scheduler_locks` + flag `dirty`), menyimpan `watermark{ledger_seq, txn_count, hash}`. **`daily_sales` untuk hari `source=pos` ditulis hanya oleh proyektor ini**; form manual dan Impor Cerdas menolak hari ber-`source=pos` (K-13).
- **Penyesuaian:** bila `daily_sales(D)` sudah `submitted/validated` atau periode D terkunci, selisih ledger (late order, refund, void) menjadi dokumen `daily_sales` ber-`kind="adjustment"`, `adjustment_of`, `business_date=D` (tetap, untuk PBJT/laporan), `accounting_period=periode terbuka sekarang` (untuk GL). JE-nya lewat `post_for_daily_sales` yang sama (satu jalur). Unik: `(outlet_id, sales_date)` parsial `kind="regular"`; `(outlet_id, sales_date, adjust_seq)` untuk `adjustment`.
- **Rekonsiliasi harian otomatis** (job): `Σ pos_orders(D, accepted) − Σ adjustments = Σ ledger(D) = daily_sales(D) + Σ adjustment(D) (+ Σ held)`; selisih ≠ 0 → Anomaly Feed (jalur `services/_anomaly`).

### 3.4 `daily_sales` lama: apa yang berubah

| Hal | Ideal |
|---|---|
| Kunci unik | tetap `(outlet_id, sales_date)` untuk `kind=regular`; tambah `source ∈ {manual, import, pos}`, `pos_managed`, `kind`, `adjustment_of`, `watermark` |
| Isi | tambah `discount_breakdown[]`, `rounding_amount`, `refund_amount`, `void_amount`, `tax_breakdown[]`, `net_receipts` (C-02) — **diisi proyektor**, bukan diketik |
| Status | `draft→submitted→validated` tetap, tetapi hari POS: `submitted` otomatis **hanya bila semua shift hari itu `closed` dan rekonsiliasi hijau** (C-20) |
| Penulis | tabel §6.3 |

---

## 4. Diagram status (satu penulis per status)

Semua transisi = `update_one({id, status: <from>, version: n}, {$set:{status:<to>}, $inc:{version:1}})` dan efek samping **hanya jika `matched_count==1`** (pola P0-7 `claim_transition`).

### 4.1 Order

```mermaid
stateDiagram-v2
    [*] --> accepted: intake (struk valid, belum ada flag berat)
    [*] --> held: intake (varians besar / outlet mismatch ringan / perangkat dicabut / > umur lunak)
    held --> accepted: review manajer/finance (setuju)
    held --> voided_review: review menolak (void bernomor, uang dikembalikan)
    accepted --> voided: void (hanya sebelum settle & dalam shift yang sama) 
    accepted --> partially_refunded: refund parsial
    partially_refunded --> partially_refunded: refund lanjutan
    partially_refunded --> refunded: refund total
    accepted --> refunded: refund total
    voided --> [*]
    refunded --> [*]
    voided_review --> [*]
```
Dimensi lain (`posting_status`: `pending→posted→late_pending_adjustment→adjusted`) milik **posting**, bukan intake — field berbeda, penulis berbeda, tidak pernah saling menimpa.

### 4.2 Percobaan pembayaran non-tunai (QRIS/kartu/e-wallet)

```mermaid
stateDiagram-v2
    [*] --> created: kasir minta QR/EDC (id percobaan = idempotency)
    created --> pending: diteruskan ke penyedia / QR statis ditampilkan
    pending --> paid: event callback sah (sig + jumlah cocok) ATAU konfirmasi manual berjejak
    pending --> expired: TTL lewat tanpa event
    pending --> failed: penyedia menolak
    pending --> cancelled: kasir batal
    expired --> paid_late: event "paid" tiba setelah expired
    paid_late --> matched: dicocokkan ke order/percobaan baru
    paid_late --> refund_pending: tak ada order → kembalikan dana
    cancelled --> paid_late: event "paid" tiba setelah cancel
    paid --> settled: masuk settlement_batch (neto MDR) & cocok
    paid --> mismatch: jumlah settle ≠ jumlah dibayar
    mismatch --> settled: dijelaskan (MDR/biaya)
    paid --> refund_pending: refund
    refund_pending --> refunded: konfirmasi penyedia
    settled --> chargeback: sengketa kartu
```

### 4.3 Shift / cash drawer

```mermaid
stateDiagram-v2
    [*] --> open: open (float awal; unik per terminal)
    open --> closing: close diminta (counted_cash buta + first/last_seq + chain_hash)
    closing --> closing: menunggu order dalam rentang diunggah / dinyatakan void
    closing --> closed: kelengkapan lolos → hitung selisih → jurnal over/short
    closing --> force_closed: batas waktu + override manajer (alasan, jejak)
    open --> abandoned: terminal hilang/dicabut; manajer menutup dari ERP
    abandoned --> force_closed
    closed --> [*]
    force_closed --> [*]
```

### 4.4 Void / refund / chargeback (`pos_adjustments`)

```mermaid
stateDiagram-v2
    [*] --> requested: kasir (butuh bukti otorisasi supervisor bila lewat ambang)
    requested --> approved: supervisor/manajer (peran efektif pada waktu itu)
    requested --> rejected
    approved --> executed: tender dikembalikan (kas keluar laci / refund QRIS)
    executed --> posted: ledger txn pembalik (tepat sekali, kunci unik)
    posted --> tax_flagged: jatuh ke masa pajak terlapor → tax_correction_item
    posted --> [*]
    rejected --> [*]
```
`void` hanya sah selama order masih `accepted`, dalam shift yang sama dan belum ada penyelesaian non-tunai; selebihnya selalu `refund`.

### 4.5 Pairing dan siklus perangkat

```mermaid
stateDiagram-v2
    [*] --> code_issued: admin buat kode (CSPRNG, hash, TTL 10 mnt)
    code_issued --> code_used: register (sekali pakai, ≤5 percobaan/kode, rate-limit IP)
    code_issued --> code_expired
    code_used --> active: perangkat kirim kunci publik; token pertama
    active --> suspended: admin (sementara) / anomali
    suspended --> active: admin
    active --> revoked: admin / hilang / kasir resign (token_version++)
    suspended --> revoked
    revoked --> [*]: tak dapat dibatalkan (pasang ulang = perangkat baru)
```

### 4.6 Sinkron master

```mermaid
stateDiagram-v2
    [*] --> bootstrap_required
    bootstrap_required --> synced: bootstrap (snapshot @ seq=N)
    synced --> synced: changes?since=seq (≥ seq terakhir)
    synced --> stale: kursor < seq terendah di log (410 CURSOR_EXPIRED)
    stale --> bootstrap_required
    synced --> bootstrap_required: schema_version naik
```

---

## 5. Jalur tidak bahagia — perilaku ideal dan data yang dibutuhkan

Prinsip: **tangkap dulu, putuskan kemudian.** Setiap kasus menghasilkan data yang bisa ditinjau, bukan galat yang membuat klien membuang transaksi.

| # | Kasus | Perilaku ideal | Data yang dibutuhkan | C |
|---|---|---|---|---|
| U1 | **Callback QRIS hilang** | Percobaan tetap `pending`; poller + tombol "cek status" + konfirmasi manual berjejak (`manual_confirm{by, evidence_ref}`); order tidak diblok bila kasir memilih "bayar terkonfirmasi" (varian: tender ditandai `unverified`); rekonsiliasi harian menandai `unverified` > 24 jam | `pos_payment_attempts.status`, `verified_by ∈ {callback, poll, manual}`, `provider_ref` | C-06 |
| U2 | **Callback ganda** | `provider_events` unik `(provider, provider_event_id)` (dan hash isi); pemroses transisi CAS `pending→paid` sekali; sisanya dicatat `duplicate` | event mentah append-only, tanpa pembaruan | C-18 |
| U3 | **Callback terlambat** (setelah expired/cancelled/order lain) | `paid_late` → antrean `unmatched_payments`: cocokkan ke order terbuka, atau refund; uang jangan hilang/diam | `unmatched_payments` (provider_ref, amount, age) → Anomaly Feed | C-06 |
| U4 | **Jumlah callback ≠ tagihan** (kurang/lebih) | Kurang: tender parsial, sisa harus ditutup tender lain (order tidak boleh `closed` dengan Σ `applied` < total); Lebih: selisih `overpay` → kembalikan/`tip` sesuai kebijakan; semua tercatat | `applied`, `provider_amount`, `variance` | C-03 |
| U5 | **Settlement tak cocok** | Rekon per `provider_ref`; cocok = `settled` + MDR aktual; kurang/lebih → `mismatch` + tugas; batch tak punya transaksi → `unmatched_settlement` | `settlement_batches{gross, mdr, net, lines[]}`, `mdr_actual` | G6 |
| U6 | **Bayar kurang/lebih/split/pembulatan tunai** | Aturan hitung tunggal server+perangkat; pembulatan hanya tunai (K-16), baris `rounding` terpisah, akun sendiri; kembalian bukan bagian `applied`; split = banyak tender, tiap non-tunai punya attempt sendiri; Σ `applied` = total (validator + invarian) | `tendered`, `change`, `applied`, `rounding` | C-02,C-03 |
| U7 | **Order offline tiba setelah hari ditutup / `daily_sales` validated / periode terkunci** | Diterima (`accepted`, `posting_status=late_pending_adjustment`); proyektor membuat `adjustment`; GL di periode terbuka; `business_date` asli tetap; bila `tax_masa` sudah terlapor → `tax_correction_item`; > 7 hari → `held` (review manajer), > 30 hari → review finance; tidak pernah dibuang | `tax_masa`, `posting_status`, `adjustment_of`, `late_age_days` | C-01 |
| U8 | **Refund/void/chargeback setelah agregasi/jurnal** | `pos_adjustments` → ledger pembalik; fase: sebelum submit (proyeksi dihitung ulang), setelah submit/validate (adjustment + RFD/credit note `ref.type=pos_order`), setelah periode terkunci (adjustment di periode terbuka). Pajak & SC dialokasikan **per baris**; poin dibalik lewat `loyalty_ledger` tipe `reversal`; stok tidak otomatis balik (keputusan per refund: `restock: bool`) | `adjustment.lines[{line_id, qty_milli, amount, tax, sc}]`, `original_business_date`, `original_tax_masa` | C-11 |
| U9 | **Jam perangkat salah/zona** | Server memakai `received_at` bila `device_closed_at` di masa depan (> 5 mnt) atau lebih tua dari log perangkat; `clock_flag`; perangkat wajib mengirim `monotonic_ms` + `boot_id` dalam rantai agar urutan lokal tetap terbukti; cut-off dihitung server; shift melewati cut-off menghasilkan order di dua `business_date` | `clock_flag`, `device_closed_at`, `received_at`, `utc_offset_min` | C-08 |
| U10 | **Perangkat hilang/HP dicuri** | Admin `revoke` → `token_version++` + daftar tolak di memori (efek < 30 dtk); data lokal terenkripsi (kunci di Keystore, wipe jarak jauh bila online berikutnya); order `closed_at ≤ revoked_at` diterima `held`; order setelah → `quarantine` (tidak masuk GL; tinjau); kunci publik perangkat lama tak bisa dipakai ulang | `devices.revoked_at`, `post_revocation`, `quarantine` | C-15, K-21 |
| U11 | **Kasir resign** | `valid_to` pada `pos_staff_roles`; sesi aktif dihentikan; kredensial `locked`; order lama tetap sah; override yang ia berikan sebelum `valid_to` tetap sah | `valid_to`, `staff_session.revoked_at` | C-16 |
| U12 | **Harga berubah di tengah shift** | Perangkat memakai snapshot katalog `catalog_seq`; harga berlaku = harga pada `effective_at` dari `menu_prices` efektif-bertanggal; server membandingkan, bila beda → **tidak menolak**: catat `price_variance` (tanda `review`), pakai angka POS bila pelanggan sudah membayar, ± ambang → `held` | `catalog_seq_claimed`, `server_recompute`, `variance_bp` | C-09 |
| U13 | **Duplikat pelanggan** | Kunci `phone_key` unik (sudah ada); merge = `customer_merges` + resolver; poin digabung via `loyalty_ledger` transfer (append-only), bukan edit saldo | `customer_merges`, `loyalty_ledger` | C-17,C-26 |
| U14 | **Voucher/poin dipakai bersamaan di dua outlet offline** | Voucher sekali-pakai: **hanya online** (klaim CAS `available→claimed`, unik `(voucher_id)` pada klaim). Offline: hanya kode kampanye berbatas yang disetujui kebijakan (`offline_ok=true`, batas per perangkat); bila konflik terdeteksi saat unggah: order **tetap diterima**, diskon ditandai `conflict`, kerugian ke `voucher_conflict_loss` (bukan hilangkan struk). Poin: pemakaian offline dibatasi `offline_points_limit` per member; saldo boleh negatif bertanda `overdrawn` | `redemptions.status`, `discounts[].conflict`, `loyalty_ledger.overdrawn` | C-05 |
| U15 | **Menu dihapus setelah order terbentuk** | Baris order memuat snapshot (`sku`, `name`, `price`, `tax_category`, `bucket`, `cogs_idr`); master hanya `archived_at`, tak hapus keras (cek rujukan di penulis master); tombstone di change log | `lines[].*_snapshot` | C-09 |
| U16 | **Outlet tutup permanen** | `closing`: tidak ada shift baru, perangkat tetap boleh mengunggah sampai `final_sync_deadline`; lalu `closed`: semua perangkat `revoked`, shift `force_closed`, rekonsiliasi terakhir, `tax_masa` penutup, arsip tetap 10 tahun; sisa gift/poin → kebijakan (`voucher` outlet lain/kadaluarsa) | `outlets.lifecycle`, `final_sync_deadline` | — |
| U17 | **Migrasi dari daily sales manual/Smart Import** | Per outlet `sales_source_periods[{from, to, source}]` efektif-bertanggal; sebelum `pos_go_live_date` boleh manual/impor; setelah itu hari `source=pos` terkunci untuk penulis lain; masa paralel: dua sumber ada, **hanya satu otoritatif** (`authoritative=true`) + laporan beda; impor delivery (GoFood/Grab) dedup lewat `external_order_refs` unik `(outlet_id, channel, external_ref)` yang dipakai POS dan Smart Import; pencocokan tanpa ref memakai sidik `(outlet, tanggal, total, jam±menit)` → `needs_review` | `sales_source_periods`, `external_order_refs` | C-04 |
| U18 | **Perangkat mengunggah batch besar/berulang (penyalahgunaan)** | Batas: ≤ 50 order & ≤ 1 MB per request; 120 req/menit per perangkat; total ≤ 5.000 order/hari/perangkat tanpa `override`; kedalaman JSON & panjang string dibatasi; field tak dikenal dibuang (tidak disimpan); respons per-item | rate counters per `device_id` | C-18 |
| U19 | **Shift tak pernah ditutup / terminal rusak** | Batas waktu `closing` (mis. 24 jam) lalu antrean manajer `force_close`; hari tak ter-submit otomatis tetapi dapat ditutup manual dengan selisih tercatat | `shift.status`, `forced_by` | C-20 |
| U20 | **Order kembar (klik ganda, restart perangkat)** | Unik `(outlet_id, client_order_id)`; isi sama → 200 replay; isi beda → `409 ORDER_ID_REUSED` (bukan "sukses"); `receipt_no` sama dengan id berbeda → `409 RECEIPT_NO_TAKEN` + dikarantina (bukan dibuang) | `payload_sha256`, indeks unik | C-18 |

---

## 6. Desain keamanan

### 6.1 Prinsipal dan otorisasi

| Prinsipal | Token | Hak |
|---|---|---|
| **Perangkat** | JWT `typ=pos-device`, `sub=device_id`, klaim `out`, `trm`, `tv` (token_version), `exp` 15 menit; **setiap request** memeriksa `devices.status=active` dan `tv` (cache ≤ 30 dtk atau satu `find_one`); permintaan ditandatangani kunci perangkat (kunci publik didaftarkan saat pairing, privat di Keystore/Secure Enclave; **bukan** `device_secret` bersama) | endpoint `/api/pos/v1/*` perangkat saja; **tidak** punya `require_perm`, sehingga tidak masuk katalog agen AI |
| **Sesi staf** | `staff_session` (≤ lama shift, maks 12 jam), diikat `device_id` | aksi sesuai peran POS pada **waktu aksi** |
| **Admin ERP** | login ERP biasa, izin baru `pos.device.manage`, `pos.order.read`, `pos.report.z`, `pos.review` | pairing/revoke di `EXCLUDED_PREFIXES` katalog agen (hanya dapat dijalankan manusia) |

Aturan wajib:
- **BOLA (OWASP API1:2023):** semua akses data lewat satu repositori `PosScope(principal)` yang **memaksa** `outlet_id` dari token pada setiap query dan tulis; `outlet_id`/`terminal_id`/`staff_id`/`shift_id` di body hanya divalidasi silang (harus sama dengan token/sesi/shift terbuka terminal itu), tidak pernah dipercaya. ID di path yang bukan milik outlet → **404** (bukan 403, tidak membocorkan keberadaan). Tes dua outlet wajib.
- **Tanpa field mass-assignment:** model Pydantic `extra="ignore"` + daftar putih penyimpanan; field `*_pin`, `secret`, `token` dilarang di model dan di `payload`.
- **Prinsip minimal per audiens (PII dan nilai):** kasir: nama member + tier + poin; telepon bertopeng (`•••1234`); tanpa HPP, tanpa `expected_cash` sebelum hitung; manajer outlet: struk outlet, telepon bertopeng, boleh buka penuh dengan alasan (log); pusat/finance: agregat + struk tanpa PII; `pos.pii.read` + **`data_access_log`** (append-only: siapa, subjek, tujuan, outlet, waktu, IP; retensi ≥ 2 tahun; dibuat sebelum respons dikirim). HPP/margin tidak pernah di API perangkat.
- **Hitung buta:** `/x-report` tidak memuat `expected_cash`/`variance` sebelum `counted_cash` terkirim (C-21).

### 6.2 PIN dan otorisasi supervisor

- PIN **tidak pernah** dikirim ke server ERP sebagai data bisnis dan tidak pernah disimpan di `pos_orders`/log/`audit_log`. Server menyimpan hash (Argon2id/bcrypt cost ≥ 12, salt per staf); `supervisor` PIN ≥ 6 digit, bukan berurutan/berulang; lockout 5 gagal/15 menit (pola `auth_service`).
- Offline: perangkat memegang **verifikator** (KDF lambat + salt per staf + penghitung percobaan di Keystore, wipe lokal setelah 10 gagal). Hasil otorisasi dikirim sebagai **bukti**: `approval{approver_staff_id, action, subject_hash, approved_at, nonce, method:"pin_local", sig}` dengan `sig` = HMAC/ECDSA kunci perangkat atas `(action, order/shift id, amount, approved_at, nonce)`. Server memeriksa: staf punya peran supervisor pada `approved_at` (efektif-bertanggal), `nonce` belum dipakai (unik), jarak waktu wajar. Bukti disimpan di **`pos_approvals`** (retensi 10 tahun; **bukan** `audit_log` 180 hari).

### 6.3 Kode pairing dan refresh

- Kode: 10 karakter alfabet Crockford base32 dari `secrets` (CSPRNG, ≈50 bit), TTL 10 menit, **hash** (HMAC dengan pepper server) yang disimpan; pemakaian `find_one_and_update({code_hash, used_at:null, expires_at:{$gt:now}, attempts:{$lt:5}}, ...)` → sekali pakai; rate-limit per IP & global; terikat `outlet_id`+`terminal_id` saat dibuat; notifikasi ke admin saat dipakai.
- Refresh token **berputar** (sekali pakai, hash disimpan, `family_id`); pemakaian ulang token lama → seluruh keluarga dicabut + perangkat `suspended` (deteksi pencurian).
- `X-POS-Device-Id` hanya informasi; identitas selalu dari klaim token.

### 6.4 Batas penyalahgunaan
Lihat U18; tambah `Content-Length` maks, kompresi bomb check, batas `lines` per order (200) dan `payments` (10), `quote` dibatasi 30/menit/perangkat, pencarian member rate-limit + jeda untuk mencegah *enumerasi* nomor telepon (maks 10 lookup/menit/staf, hasil kosong tidak berbeda waktu respons).

---

## 7. Akar masalah di proses spek/prototipe dan persyaratan wajib

### 7.1 Akar (terbukti dari artefak POS yang ada)

| Akar | Bukti | Pola yang akan terulang |
|---|---|---|
| **Kontrak "bentuk API", bukan "bentuk data"** | C §0: model order tak punya padanan di `daily_sales` | Fitur dibangun di samping sistem lama (AK5) |
| **Contoh sebagai kebenaran, tetapi salah** | C-03: contoh menolak dirinya (Σ amount 150.000 ≠ total 145.000; respons server 147.800 vs klaim 145.000) | Contoh jadi fixture tes → salah dibakukan |
| **Prototipe/jalur interim jadi fondasi** | kontrak §11 jalur interim `POST /outlet/daily-sales/draft` "hanya pilot" | pilot yang menulis ke tabel produksi |
| **Keputusan tidak dibuat sebelum bangun** | pajak, SC, pembulatan, DP, HPP (K-05..K-09) masih "perlu keputusan" | pengembang memutuskan diam-diam |
| **Penegakan hanya di aplikasi** | tanpa validator; mongomock di tes tidak menegakkan `$jsonSchema` | lolos CI tetapi melanggar di produksi |
| **Kontrak tidak menyebut jalur non-happy** | `DAY_CLOSED` ditolak, void "hari terbuka" tak didefinisikan | klien membuang data |

### 7.2 Syarat wajib masuk spek (Definition of Ready) sebelum satu baris kode

1. **Schema-first:** untuk tiap koleksi: berkas `services/pos/schemas/<koleksi>.py` berisi `$jsonSchema` (tipe, `required`, `enum`, `pattern`, `additionalProperties:false` pada inti uang), `$expr` invarian, daftar index (termasuk unik parsial), **dan** entri `Coll(...)` di `core/collections.py` (domain, kategori, `owners`, `retention`). `ensure_indexes()` + `collMod` validator dipasang pada boot dengan `validationLevel:"strict"`, `validationAction:"error"` untuk koleksi baru (aman karena kosong); kegagalan memasang validator = boot gagal untuk koleksi uang (bukan hanya dicatat seperti `INDEX_FAILURES`).
2. **Tabel penulis tunggal** (§8.3) disetujui; tiap transisi punya fungsi `claim_transition`; larangan `update_one` status tanpa filter status (cek statis CI).
3. **Keputusan pemilik K-xx yang memblokir** (§9) sudah terjawab atau ada nilai bawaan yang aman dan dapat dikonfigurasi.
4. **Kriteria penerimaan terukur** (executable): setiap contoh dalam kontrak/OpenAPI adalah fixture tes (`scripts/audit_pos_contract.py`); contoh yang gagal = kontrak salah.
5. **Semua jalur §5** punya kasus uji.
6. **Peta dependensi** terhadap P0 sistem berjalan (§8.6) sudah hijau.

### 7.3 Jenis uji wajib (CI tanpa jaringan)

| Uji | Isi |
|---|---|
| **Kontrak produsen→konsumen** | buat data lewat fungsi produsen asli (intake → ledger → proyektor → `daily_sales` → `post_for_daily_sales`), lalu baca lewat konsumen (laporan, Anomaly Feed, AI dataset); jangan menyisipkan fixture berbentuk asumsi konsumen (aturan CLAUDE.md "Tes kontrak") |
| **Skema** | karena mongomock tidak menegakkan validator: tes mengimpor `$jsonSchema` yang sama, menjalankannya dengan pustaka `jsonschema` atas setiap dokumen yang dihasilkan tes; `$expr` invarian diuji lewat fungsi Python yang setara + (di job opsional dengan Mongo sungguhan) |
| **Konkurensi & idempotensi** | 10× order sama serentak (`yield_ops=True`) → 1 dokumen; 50 order serentak → agregat = Σ; voucher dari 2 outlet serentak → 1 klaim; transisi CAS ganda → satu menang |
| **Dua outlet (BOLA)** | token outlet A pada setiap path/id/filter outlet B → 404/403; daftar tak pernah memuat outlet lain; body outlet lain → ditolak |
| **Perjalanan waktu** | injeksi jam (`core/clock` diperluas menerima `now`): urutan acak {kirim, Z, submit, validate, kirim lagi, tutup periode, refund}; invarian Σ order = ledger = daily+adjustment = 0 selisih (properti, `hypothesis`) |
| **Tak happy** | tiap baris §5 |
| **Keamanan** | tak ada field `pin` di DB (`grep` koleksi), refresh replay → keluarga dicabut, kode pairing salah×6 → 429 |
| **Registri** | `test_collection_registry` + `test_db_indexes` + `test_retention` diperluas; tes akses lintas domain tidak menambah baseline |

---

## 8. Target konkret MVP

### 8.1 Koleksi (field, tipe, index unik, validator)

Semua: `id` (string UUID, unik otomatis), `created_at` (Date), `version` (int ≥ 1) bila dapat berubah. Uang `int`/`long`. Didaftarkan `Coll(..., "sales", "outlet", owners=("services/pos/",))`.

| Koleksi | Field inti (tipe) | Index unik / parsial | Validator & catatan |
|---|---|---|---|
| `outlets` (+) | `lifecycle` enum{planned,active,closing,closed}, `final_sync_deadline` Date?, `tax_jurisdiction_id`, `npwpd`, `nopd`, `pos_go_live_date` string? | — | `lifecycle` enum |
| `outlet_calendar` | `outlet_id`, `valid_from` (YYYY-MM-DD), `timezone` (IANA), `cutoff` "HH:MM", `receipt_header/footer` | unik `(outlet_id, valid_from)` | pola `cutoff`; tidak boleh tumpang tindih (cek penulis) |
| `tax_jurisdictions` | `code`, `name`, `kind` {kota,kab}, `feed_mode` {none,tapping_box,api_push,file} | unik `code` | — |
| `tax_policy_versions` | `jurisdiction_id`, `valid_from`, `pbjt_rate_bp` int 0–1000, `threshold_monthly_idr` int, `sc_in_base` bool, `inclusive` bool, `rounding{level,mode,unit}`, `source_ref` (pasal/perda) | unik `(jurisdiction_id, valid_from)` | **sumber hukum wajib diisi** (`source_ref` minLength 3) |
| `pos_terminals` | `outlet_id`, `code`, `receipt_prefix`, `receipt_seq_next` (int), `active` | unik `(outlet_id, code)`; unik `receipt_prefix` | prefix tak pernah dipakai ulang; seq hanya naik |
| `pos_devices` | `outlet_id`, `terminal_id`, `status` enum{active,suspended,revoked}, `pubkey`, `token_version` int, `refresh_family`, `paired_at`, `revoked_at`, `revoked_reason`, `last_seen_at`, `app_version` | unik parsial `(terminal_id)` bila `status∈{active,suspended}`; `(outlet_id,status)` | `revoked` terminal (tak keluar) |
| `pos_pairing_codes` | `code_hash`, `outlet_id`, `terminal_id`, `expires_at` Date (TTL), `used_at`, `attempts` int 0–5, `created_by` | unik parsial `code_hash` bila `used_at=null`; TTL `expires_at` | hash saja |
| `pos_staff_credentials` | `employee_id`, `pin_hash`, `failed_count`, `locked_until`, `pin_set_at` | unik `employee_id` | tidak ada field `pin` |
| `pos_staff_roles` | `employee_id`, `outlet_id`, `role` {cashier,supervisor,manager}, `valid_from`, `valid_to`? | `(employee_id, outlet_id, valid_from)` unik | tanpa tumpang tindih peran sama |
| `pos_shifts` | `outlet_id`, `terminal_id`, `device_id`, `status` enum{open,closing,closed,force_closed,abandoned}, `opened_by`, `opened_at`, `opening_float` int ≥0, `first_seq`, `last_seq`, `claimed_count`, `chain_hash`, `counted_cash` int?, `expected_cash` int?, `variance` int?, `closed_at`, `version` | unik parsial `(terminal_id)` bila `status∈{open,closing}` | blind: `expected_cash` terisi **setelah** `counted_cash` |
| `pos_orders` | lihat §8.2 (JSON Schema) | unik `(outlet_id, client_order_id)`; unik `(outlet_id, receipt_no)`; `(outlet_id, business_date, status)`; `(shift_id)`; `(posting_status, outlet_id, business_date)`; `(tax_masa, outlet_id)` | inti uang immutable; `$expr` identitas |
| `pos_adjustments` | `outlet_id`, `order_id`, `type` {void,refund,chargeback}, `status` (§4.4), `lines[]`, `amount`, `tax`, `service_charge`, `rounding`, `tender_refund[]`, `shift_id`, `staff_id`, `approval_id`, `occurred_at`, `original_business_date`, `original_tax_masa`, `restock` bool, `client_id` | unik `(outlet_id, client_id)` | jumlah ≤ sisa order (cek CAS pada `refunded_amount`) |
| `pos_payment_attempts` | `order_client_id`/`order_id`, `outlet_id`, `method_id`, `provider`, `provider_ref`, `amount`, `status` (§4.2), `verified_by`, `expires_at` Date | unik `(outlet_id, client_attempt_id)`; unik parsial `(provider, provider_ref)` | — |
| `pos_provider_events` | `provider`, `provider_event_id`, `body_sha256`, `body` (diredaksi), `sig_ok` bool, `received_at`, `processed` | unik `(provider, provider_event_id)` | append-only |
| `pos_settlement_batches` | `provider`, `batch_ref`, `gross`, `mdr`, `net`, `settled_on`, `lines[{provider_ref, amount, mdr}]`, `matched` | unik `(provider, batch_ref)` | gross − mdr = net |
| `pos_cash_movements` | `shift_id`, `outlet_id`, `type` {opening_float,sale_in,change_out,refund_out,pay_in,pay_out,drop,count_adjust}, `amount` int>0, `client_id`, `approval_id` | unik `(shift_id, client_id)` | append-only |
| `pos_ledger` | `txn_id` (unik), `outlet_id`, `business_date`, `accounting_period`?, `source_type`, `source_id`, `kind`, `lines[{account, debit, credit}]`, `seq` (monoton global per outlet), `reverses_txn_id`? | unik `(source_type, source_id, kind)`; `(outlet_id, business_date)`; unik `(outlet_id, seq)` | **`$expr` Σdebit=Σcredit**; tanpa update/delete (cek statis + peran DB) |
| `pos_daily_projection` | `outlet_id`, `business_date`, `kind`, `adjust_seq`, `dirty`, `watermark{ledger_seq,count,hash}`, `totals{…}`, `daily_sales_id`? | unik `(outlet_id, business_date, kind, adjust_seq)` | satu penulis: proyektor |
| `pos_outbox` | `kind` {post_order, loyalty_earn, stock_consume, tax_feed, project_day}, `ref_id`, `status` {pending,done,failed,dead}, `attempts`, `next_attempt_at`, `error` | unik `(kind, ref_id)` | konsumen idempoten pada kunci unik tujuan |
| `pos_idempotency` | `device_id`, `key`, `body_sha256`, `status_code`, `summary`, `expires_at` Date (TTL ≥ 45 hari) | unik `(device_id, key)` | tanpa PIN |
| `pos_receipt_blocks` | `terminal_id`, `first`, `last`, `status` {issued,exhausted,voided}, `voided_numbers[{n, reason}]`, `issued_at` | unik `(terminal_id, first)` | blok tak tumpang tindih |
| `pos_approvals` | `outlet_id`, `action`, `subject_id`, `approver_id`, `approved_at`, `nonce`, `device_id`, `sig_ok` | unik `(device_id, nonce)` | retensi 10 tahun; arsip |
| `pos_change_log` | `seq` (int monoton), `outlet_id`?, `entity`, `entity_id`, `op`, `version`, `at` Date | unik `seq`; `(outlet_id, seq)` | ditulis **satu fungsi**; TTL 60 hari pada kolom Date `at` |
| `pos_order_quarantine` | alasan (`revoked`, `ownership`, `too_old`, `receipt_taken`), `payload_sha256`, ringkasan field daftar putih, `received_at`, `device_id`, `resolution` | `(device_id, received_at)` | tak pernah dibuang; ditinjau |
| `consent_ledger` | `customer_id`, `purpose`, `notice_version`, `granted` bool, `at`, `channel`, `outlet_id` | `(customer_id, purpose, at)` | append-only |
| `loyalty_ledger` | `customer_id`, `type` {earn,redeem,reversal,expire,adjust,transfer}, `points` int, `alloc_value_idr`, `ref_type`, `ref_id`, `overdrawn` | unik `(ref_type, ref_id, type)` | append-only |
| `data_access_log` | `actor`, `subject_type`, `subject_id`, `purpose`, `outlet_id`, `at`, `ip` | `(subject_id, at)` | append-only |
| `external_order_refs` | `outlet_id`, `channel`, `external_ref`, `order_id`/`sales_tx_id`, `source` | unik `(outlet_id, channel, external_ref)` | dipakai POS dan Impor Cerdas |
| `sales_source_periods` | `outlet_id`, `from_date`, `to_date`?, `source` {manual,import,pos}, `authoritative` | tanpa tumpang tindih (cek) | cutover |
| `payment_methods` (+) | `type` enum bersama, `pos_enabled`, `requires_reference`, `opens_drawer`, `settlement_account_ref`, `mdr_rules[]` | unik `code` (ada) | `resolve_receipt_target` menolak tipe tak dikenal |
| `menu_items` (+) / `menu_prices` | `sku`, `tax_category`, `bucket` eksplisit, `pos_enabled`; `menu_prices(menu_item_id, scope(outlet|brand), price, valid_from)` | unik parsial `(brand_id, sku)`; unik `(menu_item_id, scope_id, valid_from)` | `needs_review=false` syarat tampil |

### 8.2 Contoh validator `pos_orders` (inti; dipasang `strict`/`error`)

```json
{ "$jsonSchema": {
  "bsonType": "object",
  "required": ["id","outlet_id","terminal_id","shift_id","device_id","staff_id","client_order_id","receipt_no",
               "order_type","channel","status","posting_status","device_closed_at","received_at","effective_at",
               "business_date","tax_masa","lines","payments","total","payload_sha256","version"],
  "additionalProperties": false,
  "properties": {
    "client_order_id": {"bsonType":"string","pattern":"^[0-9a-f]{8}-[0-9a-f]{4}-7[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$"},
    "business_date":   {"bsonType":"string","pattern":"^\\d{4}-\\d{2}-\\d{2}$"},
    "tax_masa":        {"bsonType":"string","pattern":"^\\d{4}-(0[1-9]|1[0-2])$"},
    "device_closed_at":{"bsonType":"date"}, "received_at":{"bsonType":"date"}, "effective_at":{"bsonType":"date"},
    "status":          {"enum":["accepted","held","voided","voided_review","partially_refunded","refunded"]},
    "posting_status":  {"enum":["pending","posted","late_pending_adjustment","adjusted"]},
    "clock_flag":      {"enum":["ok","skew","future","ancient"]},
    "order_type":      {"enum":["dine_in","takeaway","delivery"]},
    "channel":         {"enum":["walk_in","gofood","grabfood","shopeefood","reservation","other"]},
    "total":           {"bsonType":["int","long"],"minimum":0},
    "service_charge":  {"bsonType":["int","long"],"minimum":0},
    "rounding":        {"bsonType":["int","long"]},
    "tax_breakdown":   {"bsonType":"array","items":{"bsonType":"object","required":["type","base","amount","rate_bp"],
                        "properties":{"type":{"enum":["pbjt","ppn","exempt"]},"base":{"bsonType":["int","long"]},
                                      "amount":{"bsonType":["int","long"]},"rate_bp":{"bsonType":"int"}}}},
    "lines": {"bsonType":"array","minItems":1,"maxItems":200,"items":{"bsonType":"object",
              "required":["line_id","product_id","sku_snapshot","name_snapshot","qty_milli","unit_price","line_gross","tax_category","bucket"],
              "properties":{"qty_milli":{"bsonType":"int","minimum":1},"unit_price":{"bsonType":["int","long"],"minimum":0},
                            "line_gross":{"bsonType":["int","long"],"minimum":0},"cogs_idr":{"bsonType":["int","long"]}}}},
    "payments": {"bsonType":"array","minItems":1,"maxItems":10,"items":{"bsonType":"object",
              "required":["payment_method_id","type_snapshot","applied"],
              "properties":{"applied":{"bsonType":["int","long"],"minimum":0},"tendered":{"bsonType":["int","long"]},
                            "change":{"bsonType":["int","long"],"minimum":0}}}}
  } },
  "$expr": { "$eq": [ {"$sum":"$payments.applied"}, "$total" ] } }
```
Catatan: `total` = Σ`lines.line_gross` − Σ`discounts.amount` + `service_charge` + Σ`tax_breakdown.amount` + `rounding` adalah invarian kedua yang diperiksa **di kode intake** dan di properti-tes (agregasi array bersarang dalam `$expr` bisa ditulis tetapi sulit dibaca; satu kebenaran: fungsi `pricing.compute`). Tidak ada kolom `pin`, `phone`, `customer_name` — hanya `member_id`.

### 8.3 Invarian dan penegaknya

| # | Invarian | Penegak |
|---|---|---|
| I1 | Σ`payments.applied` = `total` (kembalian bukan tender) | `$expr` validator + `pricing.compute` + tes properti |
| I2 | `total = Σ line_gross − diskon + SC + pajak + rounding`, semua integer | fungsi tunggal (perangkat+server+tes) |
| I3 | Setiap txn ledger seimbang (Σdebit=Σcredit) | `$expr` validator + `post()` helper |
| I4 | `(outlet_id, client_order_id)` unik selamanya; `(outlet_id, receipt_no)` unik | index unik; `409` berbeda (`ORDER_ID_REUSED`/`RECEIPT_NO_TAKEN`) |
| I5 | Satu shift `open|closing` per terminal; satu perangkat aktif per terminal | index unik parsial |
| I6 | `business_date` tak berubah setelah intake | validator pada update (`$expr`/penulis tunggal) + tes "ubah cut-off, order lama tetap" |
| I7 | Order dan `pos_ledger` tak pernah diubah/dihapus; koreksi = dokumen baru | tidak ada fungsi update selain CAS status; cek statis; peran DB aplikasi tanpa `remove` pada koleksi ini bila dipisah |
| I8 | Σ order(D) = Σ ledger(D) = `daily_sales(D)` + Σ adjustment(D) (+ held) | job rekonsiliasi harian + Anomaly Feed; blokir auto-submit bila ≠ 0 |
| I9 | Shift `closed` hanya bila semua nomor `first_seq..last_seq` terunggah atau dinyatakan void bernomor | `claim_transition closing→closed` bersyarat + chain hash |
| I10 | Voucher sekali pakai terklaim ≤ 1 kali | CAS `available→claimed` + unik klaim per voucher |
| I11 | Efek samping order tepat sekali (poin, stok, ledger, agregat, umpan pajak) | `pos_outbox` unik `(kind, ref_id)` + kunci unik tujuan |
| I12 | Refund kumulatif ≤ total order per baris | CAS `$inc refunded_amount` dengan filter `refunded_amount + x ≤ total` |
| I13 | Tidak ada `pin`/`secret` di dokumen tersimpan | validator (properti tak dikenal ditolak) + tes `grep` DB |
| I14 | Nomor struk satu per terminal monoton; tiap nomor `used`/`voided` bernomor | `pos_receipt_blocks` + deteksi celah di Z |
| I15 | Posting GL hanya ke periode terbuka; `daily_sales` terkunci tak diubah | kunci periode (P0-11) + `adjustment` |
| I16 | Order `held` tidak masuk `daily_sales` tetapi tercatat di rekonsiliasi | proyektor memfilter `status≠held` + laporan `held` |

### 8.4 Penulis tunggal per status

| Objek.status | Satu-satunya penulis | Transisi sah (CAS) | Pemicu |
|---|---|---|---|
| `pos_orders.status` ←`accepted/held` | `services/pos/intake` | (none)→accepted/held | request perangkat |
| `pos_orders.status` held→accepted/voided_review | `services/pos/review` | held→accepted, held→voided_review | manajer/finance |
| `pos_orders.status` →voided/refunded* | `services/pos/adjustments` | accepted→voided; accepted→partially_refunded→refunded | adjustment `posted` |
| `pos_orders.posting_status` | `services/pos/posting` | pending→posted; posted→late_pending_adjustment→adjusted | outbox `post_order`, proyektor |
| `pos_adjustments.status` | `services/pos/adjustments` | requested→approved→executed→posted; requested→rejected | supervisor, perangkat, outbox |
| `pos_payment_attempts.status` | `services/pos/payments` | created→pending→paid/expired/failed/cancelled; expired/cancelled→paid_late; paid→settled/refund_pending | callback/poll/manual |
| `pos_shifts.status` | `services/pos/shifts` | open→closing→closed/force_closed; open→abandoned | perangkat, manajer |
| `pos_devices.status` | `services/pos/devices` | active↔suspended→revoked | admin |
| `pos_pairing_codes.used_at` | `services/pos/devices` | null→Date | register |
| `pos_outbox.status` | `services/pos/outbox` | pending→done/failed/dead | job (kunci `scheduler_locks`) |
| `pos_daily_projection` + `daily_sales(source=pos)` | `services/pos/projector` | dirty→clean; `daily_sales` draft→submitted (otomatis bila syarat), `adjustment` dibuat | job |
| `daily_sales.status` validated | `outlet_service` (finance) | submitted→validated (SoD) | finance |
| `redemptions.status` (voucher) | `voucher_service` | available→claimed (klaim per order) | intake |
| `tax_correction_items.status` | `services/pos/tax` | open→reviewed→filed | konsultan/finance |

Larangan: modul lain tidak memanggil `update` pada field di atas; ekstensi lewat fungsi penulis.

### 8.5 Aturan otorisasi API (ringkas)

| Endpoint | Prinsipal | Izin/peran | Aturan lingkup |
|---|---|---|---|
| `POST /devices/register` | anonim + kode pairing | — | rate-limit; kode sekali pakai; outlet/terminal dari kode |
| `POST /auth/token` | perangkat (refresh + tanda tangan) | — | refresh berputar |
| `POST /auth/staff-login` | perangkat | staf terdaftar di outlet | lockout; tidak membocorkan "PIN salah vs staf tak ada" |
| `GET /sync/*` | perangkat | — | hanya entitas outlet token |
| `POST /orders`, `/orders/batch` | perangkat + sesi staf | `pos.order.create` (peran pada waktu klaim) | validasi silang kunci kepemilikan; batas §U18 |
| `GET /orders/{id}` | perangkat | — | `outlet_id` token; 404 selainnya |
| `POST /adjustments` | perangkat + `approval` | `pos.refund.create`/`pos.order.void` | peran supervisor pada `approved_at` |
| `POST /shifts/*` | perangkat | `pos.shift.open/close` | satu shift per terminal; blind |
| `GET /shifts/{id}/x-report` | perangkat | `pos.report.x` | tanpa expected_cash sebelum hitung |
| Admin (`pairing-codes`, `devices/{id}/revoke`, review `held`, force-close) | pengguna ERP | `pos.device.manage`, `pos.review`, `pos.shift.force` | `scoped_outlet_ids`; `EXCLUDED_PREFIXES` agen AI |
| Baca PII | pengguna ERP | `pos.pii.read` | topeng bawaan + `data_access_log` |

### 8.6 Urutan bangun dan dependensi pada sistem berjalan

| Tahap | Isi | Dependensi (harus selesai) |
|---|---|---|
| **0 — Prasyarat** | P0-7 helper `claim_transition`; P0-11 kunci periode tanpa celah; P0-5/E-06 write-off tak relevan tetapi pola sama; **voucher klaim atomik per order** (E-13/C-05); `resolve_receipt_target` menolak tipe tak dikenal + enum tipe bersama (P2-2/E-62); helper stempel minimal (`now_utc()`, `business_date_for()`; bukan seluruh P4 — K-23); registri `core/collections.py` + loader validator | P0-7, P0-11, E-62 |
| **1 — Fondasi data** | `outlet_calendar`, `tax_jurisdictions`/`policy_versions`, `payment_methods` (+), `menu_items`/`menu_prices` (+SKU, pajak, bucket), `pos_change_log` + satu fungsi penulis; ketiganya dipasang di jalur tulis master yang ada | tahap 0 |
| **2 — Perangkat & keamanan** | `pos_terminals/devices/pairing_codes/staff_*`, prinsipal sintetis `current_device()`, `PosScope`, `pos_approvals`, `data_access_log`, izin `pos.*` + `GRANTS` rbac_sync, `EXCLUDED_PREFIXES` | tahap 1 |
| **3 — Intake & ledger** | `pos_orders`, `pos_idempotency`, `pos_receipt_blocks`, `pos_outbox`, `pos_ledger`, `pricing.compute`, `quote`; tes konkurensi/idempotensi/BOLA | tahap 2 |
| **4 — Proyeksi & GL** | `pos_daily_projection`, proyektor → `daily_sales(source=pos)`, adjustment, rekonsiliasi harian, `sales_source_periods`, cutover; akun GL pembulatan/diskon/selisih kas (`gl_mapping`) | tahap 3 + P0-11 |
| **5 — Shift/laci** | `pos_shifts`, `pos_cash_movements`, chain hash, Z/X blind, jurnal selisih kas | tahap 3-4 |
| **6 — Pembayaran non-tunai** | `pos_payment_attempts`, `provider_events`, `settlement_batches`, `unmatched_payments`; QRIS dinamis (callback) | tahap 3-4, KP-R5-B |
| **7 — Refund/void & pajak daerah** | `pos_adjustments`, RFD/credit note, `tax_correction_items`, `tax_feed_outbox` per mode | tahap 4, G3 dikonfirmasi |
| **8 — Loyalty/PDP** | `consent_ledger`, `loyalty_ledger`, liabilitas PSAK 115 | KP-R5-F |

### 8.7 Di luar MVP (P1+)
`promotions` (rule engine), saldo/stored value, SSE (cukup polling 60 dtk; event hanya hint), modifier lanjutan dan harga inklusif pajak, PPN campuran per produk, reservasi `deposit_offset`, rekon payout marketplace per struk, enkripsi kolom, multi-yurisdiksi dalam satu outlet, laporan lintas shift, analitik AI atas ledger.

---

## 9. Keputusan pemilik (perbarui K-11..K-23; tambah KP-R5-A..H)

Format: rekomendasi · alasan · konsultan?

| ID | Pertanyaan | Rekomendasi (R5) | Alasan | Konsultan | Perubahan vs putaran 1 |
|---|---|---|---|---|---|
| **K-11** (C K-01) | Order terlambat ke hari/periode terkunci | **Terima-lalu-tandai**; posting ke periode terbuka via `adjustment`; `business_date` asli tetap; > 7 hari `held` (manajer), > 30 hari persetujuan finance; **tidak pernah ditolak** | Uang sudah diterima; struk pajak daerah tercetak | Pajak (masa terlapor, pembetulan SPTPD) | Diperkuat: ditambah jendela 30 hari & `tax_correction_item` |
| **K-12** (C K-02) | Satu koleksi untuk impor & POS | **Dua koleksi tulis, satu kunci identitas dan satu proyeksi baca**: `pos_orders` (strict) baru; `sales_transactions` untuk impor tetap sampai P2; `external_order_refs` mencegah ganda; migrasi impor ke koleksi strict kelak | Menempelkan validator ketat ke koleksi lama bercampur gagal; menambah penulis ke koleksi longgar mengulang AK5 | Tidak | **Berubah** dari "perluas `sales_transactions`" |
| **K-13** (C K-03) | Pemilik `daily_sales` per sumber | Hari `source=pos` hanya proyektor; cutover per outlet (`sales_source_periods`) | Satu penulis | Tidak | Ditambah cutover & paralel |
| **K-14** (C K-04) | Harga menu | `menu_items` + `menu_prices` efektif-bertanggal; e-menu/website simpan `menu_item_id` | D2 | Tidak | Efektif-bertanggal |
| **K-15** (C K-05) | Kebijakan pajak | **`tax_jurisdictions` + `policy_versions` dengan `source_ref`**; MVP: eksklusif, `sc_in_base` dikonfigurasi (bukan di-hardcode), satu yurisdiksi per outlet; tidak memakai tarif bawaan tanpa konfirmasi | PBJT tarif/ambang ditetapkan perda, bervariasi | **Ya** (pajak/perda) | Diperluas |
| **K-16** (C K-06) | Pembulatan tunai | Hanya tunai, per order setelah pajak, akun `rounding`; **tunda aktif sampai konsultan memastikan pembulatan tak mengubah dasar pajak/bon** | Struk = bukti pungutan pajak | **Ya** | Syarat konfirmasi |
| **K-17** (C K-07) | HPP per resep | Per resep via outbox, `cogs_idr` di baris, opname hanya selisih | PSAK 202 | Akuntan | — |
| **K-18** (C K-08) | Basis poin | Neto setelah diskon sebelum SC/pajak; simpan `alloc_value_idr` (PSAK 115) | | Akuntan | + alokasi liabilitas |
| **K-19** (C K-10) | Persetujuan pelanggan (PDP) | `consent_ledger` per tujuan; tanpa persetujuan: hanya earn poin (dasar kontrak), tanpa WA pemasaran; perangkat tak menyimpan telepon penuh | UU 27/2022 | **Ya** | + penghapusan vs arsip 10 th |
| **K-20** (C K-11) | Penomoran struk | **Tanpa celah tanpa penjelasan**: seq per terminal tanpa tanggal; blok tak terpakai → `voided` bernomor beralasan; reprint bertanda `COPY` | Struk = bukti pungutan pajak; auditor dapat menanyakan | **Ya** (nomor urut wajib? celah?) | Diperketat |
| **K-21** (C K-12) | Perangkat dicabut | Order `closed_at ≤ revoked_at + 5 mnt` → `held`; setelahnya `quarantine` (bukan dibuang) | Uang sungguh dapat sudah diterima | Tidak | Ditambah karantina |
| **K-22** (C K-13) | Selisih kas | Akun `cash_over_short`; ambang di `business_rules`; manajer menyetujui di atas ambang | | Akuntan | — |
| **K-23** (C K-14) | P4 dahulu? | **Cukup helper minimum** (`now_utc`, `business_date_for`, loader validator) sebelum POS; migrasi format koleksi lama tetap P2-1 | Tidak menahan POS bertahun-tahun | Tidak | Dipersempit |
| **KP-R5-A** | Outlet berada di kota/kab mana; apakah wajib tapping box/e-tax | Kumpulkan daftar outlet ↔ kab/kota ↔ NPWPD/NOPD; **konfirmasi kewajiban perekaman per daerah**; sementara `feed_mode=none` + ekspor kanonik struk | G3 tak teridentifikasi nasional | **Ya** | Baru |
| **KP-R5-B** | Model QRIS | MVP: QRIS statis/EDC dengan **nomor referensi wajib** + impor mutasi/settlement; callback dinamis di tahap 6 setelah memilih PJP/acquirer; ERP **tidak menyimpan dana pelanggan** | Hindari kewajiban PJP; MDR berubah (G6) | Tidak (kecuali tahap 6: kontrak PJP) | Baru |
| **KP-R5-C** | Saldo/gift card/deposit pelanggan | **Di luar MVP**; hanya voucher nominal tetap sekali pakai & poin non-tunai | G7 batas saldo & izin penerbit | **Ya** (BI) | Baru |
| **KP-R5-D** | Uang service | Perlakukan **kewajiban** (`service_charge_payable`), pool per periode, pembagian via payroll; cek PP 49/2025 | G5 | **Ya** (ketenagakerjaan/akuntan) | Baru |
| **KP-R5-E** | Batas offline | Lunak 7 hari (`held`), keras tidak ada (karantina), voucher sekali-pakai hanya online, batas poin offline | U7, U14 | Tidak | Baru (mengganti "7 hari = ditolak") |
| **KP-R5-F** | Retensi & penghapusan data pelanggan | Order/struk 10 th arsip, `pos_approvals` 10 th, `data_access_log` ≥ 2 th, idempotensi 45 hari; permintaan hapus = hapus PII `customers` + putus `member_id`; arsip pajak tetap | G9–G10 bertentangan bila tidak dipisah | **Ya** | Baru |
| **KP-R5-G** | Tipe waktu | BSON Date untuk koleksi baru (TTL bekerja), string ISO hanya di API; koleksi lama tidak diubah | TTL hanya untuk Date | Tidak | Mengoreksi skema C §5 |
| **KP-R5-H** | Status PKP / PPN | Konfirmasi: restoran = PBJT; PPN hanya produk non-resto; `tax_category` per produk disiapkan tetapi MVP menolak campuran | G8 | **Ya** | Baru |

---

## 10. Daftar R5-xx (tautan ke C)

| ID | Sev | Judul | Kontrol ideal (bagian) | Verif | C / K |
|---|---|---|---|---|---|
| R5-01 | Kritis | Penjualan yang sudah terjadi tidak boleh ditolak karena alasan bisnis — terima-lalu-tandai, karantina | §2, §5 U7,U10,U12,U20, §4.1 | DG | C-01, C-18, K-11 |
| R5-02 | Kritis | Pisahkan `business_date`/`tax_masa` dari `accounting_period`; penyesuaian di periode terbuka | §2, §3.3, §5 U7-U8 | DG | C-01, C-08, C-11 |
| R5-03 | Tinggi | Buku pembantu append-only seimbang; `daily_sales` turunan; rekonsiliasi harian | §3.3, I3, I8 | DG | C-02, C-04, C-12 |
| R5-04 | Tinggi | Uang integer, qty milli, tarif bp; satu fungsi hitung; tanpa float; contoh kontrak = tes | §2, §7.2 | ST | C-03, C-23 |
| R5-05 | Tinggi | Instan = BSON Date; skema target C §5 (ISO string + TTL) tidak akan pernah menghapus | §2, KP-R5-G | ST (perilaku TTL MongoDB) | C-30, C-22 |
| R5-06 | Tinggi | Idempotensi dua lapis; respons dari dokumen; kode galat dibedakan | §2, §5 U20, I4 | DG | C-18 |
| R5-07 | Tinggi | Penulis tunggal per status + CAS di semua transisi | §4, §8.4 | DG | C-12, P0-7 |
| R5-08 | Tinggi | Schema-first: validator `strict` + `$expr` + index unik di registri; gagal pasang = boot gagal; tes `jsonschema` karena mongomock tak menegakkan | §7.2-7.3, §8.1-8.2 | DG | proses, C-22 |
| R5-09 | Tinggi | Outbox tepat-sekali dengan kunci unik tujuan; tidak ada efek "asinkron tanpa jejak" | §8.1, I11 | DG | C-12, C-13 |
| R5-10 | Tinggi | QRIS: event mentah append-only, mesin status percobaan, `unmatched_payments`, settlement + MDR aktual | §4.2, §5 U1-U5 | DG | C-06 |
| R5-11 | Tinggi | Laci kas sebagai ledger, hitung buta, chain hash kelengkapan, selisih ke akun | §4.3, I9, I14 | DG | C-20, C-21 |
| R5-12 | Tinggi | Void/refund/chargeback sebagai dokumen koreksi; alokasi per baris; tanda masa pajak terlapor | §4.4, §5 U8 | DG | C-11 |
| R5-13 | Tinggi | Voucher/poin offline: online-only untuk sekali-pakai, konflik → rugi tercatat, poin boleh `overdrawn` terbatas | §5 U14, I10 | DG | C-05, C-26 |
| R5-14 | Tinggi | Regulasi PBJT: yurisdiksi pajak, kebijakan efektif-bertanggal bersumber, NPWPD, umpan Pemda | §1 G1-G4, §8.1 | S, konsultan | C-10, K-15, KP-R5-A |
| R5-15 | Tinggi | Uang service = kewajiban dengan pool per periode | §1 G5, KP-R5-D | S, konsultan | C-10 |
| R5-16 | Tinggi | PDP: buku persetujuan, minimisasi, HMAC-hash, log akses, hapus PII tanpa merusak arsip | §1 G9-G10, §6.1 | S, konsultan | C-17, K-19 |
| R5-17 | Tinggi | Prinsipal perangkat; BOLA dipaksa di repositori lingkup; 404 bukan 403; keluar katalog AI | §6.1 | DG | C-16 |
| R5-18 | Sedang | Pairing CSPRNG hash sekali pakai; refresh berputar + deteksi reuse; kunci publik perangkat, bukan secret bersama | §6.3 | DG | C-15 |
| R5-19 | Tinggi | PIN tak pernah disimpan; bukti otorisasi bertanda tangan; peran efektif pada waktu aksi; `pos_approvals` 10 th | §6.2 | DG | C-14 |
| R5-20 | Sedang | Batas penyalahgunaan (batch/ukuran/laju/enumerasi member) | §6.4, U18 | DG | C-18, C-27 |
| R5-21 | Tinggi | Cutover per outlet + `external_order_refs` lintas sumber; hindari hitung ganda | §5 U17, §3.4 | DG | C-04, C-28, K-12 |
| R5-22 | Sedang | Hierarki lingkup + siklus hidup outlet (tutup permanen) + kalender outlet efektif-bertanggal | §3.1, U16 | DG | C-08 |
| R5-23 | Sedang | Sinkron master: change log seq tunggal-penulis, snapshot harga di baris, `catalog_seq` | §4.6, U12, U15 | DG | C-09 |
| R5-24 | Sedang | Penomoran struk per terminal tanpa tanggal; nomor void bernomor; reprint COPY | §1 G2, I14, K-20 | DG, konsultan | C-19 |
| R5-25 | Sedang | Satu kamus enum (validator, OpenAPI, tes); tipe bayar tak dikenal ditolak | §2 | TK (E-62) | C-06, C-07 |
| R5-26 | Tinggi | Retensi 10 th arsip untuk order/persetujuan; idempotensi 45 hari; audit_log 180 hari tidak jadi satu-satunya bukti | §1 G10, KP-R5-F | ST | C-22 |
| R5-27 | Sedang | HPP/stok per resep via outbox + `cogs_idr` snapshot (PSAK 202) | G12 | DG | C-13, K-17 |
| R5-28 | Sedang | Poin sebagai liabilitas PSAK 115 (nilai alokasi, breakage) | G11 | S, akuntan | C-26, K-18 |
| R5-29 | Tinggi | Gerbang proses: Definition of Ready (skema, tabel penulis, keputusan, jalur non-happy, ketergantungan P0) | §7 | DG | proses |
| R5-30 | Sedang | Contoh kontrak/OpenAPI dieksekusi sebagai tes; tidak ada contoh yang bertentangan | §7.2 butir 4 | ST (C-03 DE) | C-03, C-27 |
| R5-31 | Rendah | SSE hanya hint; polling 60 dtk; sumber = change log | §8.7 | ST | C-24 |
| R5-32 | Sedang | `data_access_log` untuk PII dan minimisasi per audiens (kasir/manajer/pusat) | §6.1 | DG | C-17 |

## 11. Yang diperiksa dan tidak bermasalah / catatan kehati-hatian

- Kontrak POS sudah benar memisahkan **event = hint** dan data via sinkron (§10): tidak perlu buffer SSE (R5-31).
- Pemisahan `quote` (server otoritatif saat online) dan intake tetap berguna; yang diubah hanya perlakuan offline: server tidak menolak penjualan nyata.
- Unik `ds_outlet_date_unique` (`core/db.py:342`) cukup dipertahankan dengan parsial `kind=regular`; tidak perlu diganti.
- Ledger seimbang per dokumen tidak membutuhkan transaksi multi-dokumen (satu dokumen = atomik di MongoDB), cocok dengan topologi standalone.
- **Batas desain ini:** (a) tidak ada regulasi primer yang dibaca (§0.2); (b) `$jsonSchema` dan `$expr` tidak diuji pada MongoDB sungguhan di sesi ini (harness mongomock tidak menegakkan validator) — wajib dicoba di instance Mongo 7 nyata sebelum dipakai; (c) angka batas (50 order/batch, 7/30 hari, 45 hari idempotensi, 5 percobaan, TTL 10 menit) adalah usulan, bukan hasil pengukuran.

## 12. Sumber (URL)

Primer (lokasi untuk dibuka konsultan; **teks tidak terbaca di sesi ini**): PP 35/2023 https://peraturan.bpk.go.id/Details/252130/pp-no-35-tahun-2023 · PP 36/2021 https://peraturan.go.id/files3/pp-no-36-tahun-2021_asli.pdf · PP 51/2023 https://peraturan.bpk.go.id/Details/270269/pp-no-51-tahun-2023 · PP 49/2025 https://www.peraturan.go.id/files/pp-no-49-tahun-2025.pdf · PBI 23/6/PBI/2021 https://www.bi.go.id/id/publikasi/peraturan/Pages/PBI_230621.aspx · PBI 20/6/2018 https://www.bi.go.id/id/publikasi/peraturan/Pages/PBI-200618.aspx · siaran pers BI MDR QRIS https://www.bi.go.id/id/publikasi/ruang-media/news-release/Pages/sp_2815926.aspx · UU PDP https://jdih.komdigi.go.id/produk_hukum/view/id/832/t/undangundang%2Bnomor%2B27%2Btahun%2B2022 · Pergub 35/2024 https://peraturan.bpk.go.id/Download/366577/PERGUB%20No.%2035%20Tahun%202024.pdf · Bapenda DKI buku saku PBJT https://bapenda.jakarta.go.id/peraturan-perpajakan/unduh/buku-saku-pbjt-makanan-dan-minuman.

Sekunder: DDTC https://news.ddtc.co.id/apa-itu-pbjt-atas-makanan-dan-minuman-1802052 · https://news.ddtc.co.id/berita/daerah/1799846/threshold-pajak-restoran-di-dki-jakarta-naik-jadi-rp42-juta-per-bulan · https://news.ddtc.co.id/berita/nasional/35108/uu-hkpd-sah-pajak-hotel-restoran-hingga-parkir-digabung-jadi-satu · https://news.ddtc.co.id/ingat-makan-di-restoran-jadi-objek-pajak-daerah-tak-kena-ppn-11-39211 · https://news.ddtc.co.id/literasi/tips-trik/1819975/cara-lapor-sptpd-untuk-pbjt-makananminuman-secara-online-di-jakarta · Tanah Bumbu PEDATI https://kalimantansmart.info/bapenda-tanah-bumbu-tekankan-pentingnya-pemahaman-pajak-daerah-bagi-pelaku-usaha/ · Hukumonline uang servis https://www.hukumonline.com/klinik/a/uang-servis-lt551202697bedb · Hukumonline uang elektronik https://www.hukumonline.com/klinik/a/dasar-hukum-uang-elektronik-lt693236a46bba3/ · PwC PSAK pocket guide https://www.pwc.com/id/en/publications/assurance/psak-pocket-guide-2026.pdf · contoh PSAK 115 loyalitas (KFC Indonesia) https://annual-reports.kfcku.com/2022/files/basic-html/page270.html.

Teknis (dari pengetahuan umum, tidak diambil di sesi ini): MongoDB schema validation https://www.mongodb.com/docs/manual/core/schema-validation/ · TTL index (hanya tipe Date) https://www.mongodb.com/docs/manual/core/index-ttl/ · RFC 9562 (UUID v7) https://www.rfc-editor.org/rfc/rfc9562 · IETF Idempotency-Key https://datatracker.ietf.org/doc/draft-ietf-httpapi-idempotency-key-header/ · OWASP API1:2023 https://owasp.org/API-Security/editions/2023/en/0xa1-broken-object-level-authorization/.
