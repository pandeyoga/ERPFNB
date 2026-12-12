# R4 · Eksperimen jalur tidak bahagia — FnB Group ERP @ `e89753d`

Audit data putaran 2, sudut R4. Dokumen ini membuktikan **secara empiris** apa yang terjadi bila pengguna klik ganda, jaringan
mengulang permintaan, proses mati di tengah alur, job terjadwal berjalan dua kali, nilai batas/aneh dimasukkan, dokumen
dibatalkan/dihapus berantai, atau backup/impor dijalankan saat data bergerak. Setiap mode kegagalan dijelaskan akar masalahnya
(teknis → desain → proses), kontrol ideal beserta rujukan, dan perbaikan konkret.

Pembaca: pemilik & tim engineering. Bahasa angka: Rupiah tanpa desimal kecuali disebut.

---

## 1. Ringkasan untuk pemilik

- **60 kelompok eksperimen, ±130 sub-kasus**, semuanya dijalankan in-process pada salinan data demo (DB `audit_nonhappy`,
  mongomock + `yield_ops=True` = setiap operasi DB menyerahkan kendali seperti round-trip MongoDB sungguhan pada 1 worker uvicorn).
- **38 mode kegagalan terbukti terjadi** (tabel FMEA §3; 3 di antaranya bersyarat/DIPERSEMPIT: R4-02, R4-26, R4-33),
  **25 hipotesis TERBANTAH = kontrol yang bekerja** (§9), 2 sub-eksperimen inkonklusif (K17 batas default, K26 sampel impor).
- **Uang yang bisa ganda/hilang tanpa terdeteksi** (dibuktikan dengan angka):
  - retry/klik ulang `POST` uang membuat transaksi kembar — `Idempotency-Key` dikirim agen AI tetapi **tidak pernah dibaca server**
    (voucher 2×, receipt AR 600.000 untuk 300.000, kas kecil 2×);
  - reimburse dibayar 2× (240.000 untuk 120.000), credit note mengurangi piutang 3× (300.000 untuk CN 100.000), urgent purchase
    memotong kas kecil 5× (250.000 untuk 50.000), voucher diskon 50.000 diredeem 10 kasir sekaligus, kas kecil jadi −945.739;
  - service charge dan payroll dapat **diposting dua kali** (SC 2 × 4.404.000; payroll ALL ∥ outlet: 5 karyawan digaji ganda);
  - gagal di tengah alur **tanpa transaksi DB**: payment run membayar ulang (bank dikredit 1.006.000 untuk 603.000), payroll
    menghasilkan 2 JE gaji 105.013.000 untuk periode yang sama, GR tanpa hutang, receipt tanpa dokumen;
  - galat jurnal **ditelan** (`except Exception → log`): write-off & penyusutan mengubah status/akumulasi tetapi **tanpa JE**.
    Di konfigurasi seed **setiap** write-off tanpa JE (akun beban piutang tak dipetakan) dan 40/41 aset tidak punya akun beban
    penyusutan. Checklist tutup buku mencari `source_type` penyusutan yang **tidak pernah ditulis** → selalu "belum dijalankan".
- **Deteksi lemah (nh8):** dari 20 kerusakan yang sengaja dibuat, pemeriksa bawaan hanya menangkap **3 secara spesifik**
  (invoice vendor kembar oleh AI Auditor; GR tanpa hutang oleh 3-way match; SC ber-`doc_no` kembar oleh `schema_diagnose`) dan
  1 secara tidak langsung (vendor terhapus = target referensi terhapus di `schema_diagnose`). Rekonsiliasi persediaan, kas kecil
  dan 3-way **sudah berstatus "selisih" sebelum kerusakan** (3-way 39/39, persediaan 7/7 toko, kas kecil CFS & RST) sehingga kerusakan baru tenggelam. Selisih
  piutang subledger vs GL bersih hanya 650.000 padahal kesalahan kotor 2.750.000 (saling menutupi).
- **Tes otomatis tidak bisa melihat race:** eksperimen konkurensi yang sama dengan `yield_ops=False` (seperti mock biasa)
  menghasilkan **0 dari 6** race (nh9) — semua tampak aman. Inilah akar proses mengapa pola baca-lalu-tulis lolos review.
- **Top-5 RPN:** R4-17 penyusutan tanpa JE + checklist salah (504) · R4-18 retry `POST` uang ganda (504) · R4-16 write-off tanpa
  JE (432) · R4-06 voucher diskon diredeem berkali-kali (378) · R4-26 PPN tanpa DPP nilai lain 11/12 (378).
- **Yang sudah benar** (perlu dipertahankan): nomor dokumen atomik, klaim CAS di payment mark-paid/payment run/payroll post/SC
  post/daily-sales validate (+ reclaim stale), GR `stock_lock`, dedup webhook WA + index unik, aksi AI via CAS, period lock,
  pembalik di periode berjalan, backup BSON lossless (0 selisih, 17.526 dokumen).

---

## 2. Metode, lingkungan & batasan

| Aspek | Isi |
|---|---|
| Kode | repo `/home/user/ERPFNB` @ `e89753d` (baca-saja; tidak ada file repo yang diubah) |
| Harness | `KERJA/harness/boot.py` — `App(db_name="audit_nonhappy", seed="snapshot", yield_ops=True)`; httpx ASGITransport ke app FastAPI asli; login akun demo (`*@fnbgroup.id`, nama peran saja) |
| Topologi yang ditiru | produksi: MongoDB 7 standalone, 1 proses uvicorn (1 event loop), APScheduler in-process + `scheduler_locks` |
| Konkurensi | `asyncio.gather` N permintaan; `yield_ops=True` menyisipkan `asyncio.sleep(0)` di sekitar tiap operasi DB → interleaving antar-await seperti produksi |
| Injeksi kegagalan | `nhlib.fault(koleksi, metode, mode=raise/after/cancel/delay, nth, pred)` mem-patch `mongomock_motor.AsyncMongoMockCollection`. `cancel` = `asyncio.CancelledError` (meniru proses mati/di-restart: tidak tertangkap `except Exception`) |
| Waktu | `KERJA/r6/hyp` time_machine (B01/B06) — tumpang tindih dengan R6 hanya pada batas tengah malam/bulan |
| Pengaman | `FEATURE_AI_ENABLED=false`; pengiriman WA/Telegram di-stub; rahasia uji WA acak & tidak dicetak; DB dibuang di akhir; DB drill `audit_nonhappy_restore`/`_fuzzy` mongomock & dibuang di `finally` |
| Deteksi | pemeriksa bawaan dijalankan sebelum & sesudah kerusakan (nh8) |

**Batasan (wajib dibaca saat menilai angka):**
1. mongomock ≠ mongod: tidak ada konkurensi sejati di dalam DB, tidak ada lock dokumen/WiredTiger, tidak ada write concern.
   Interleaving terjadi di antara `await`, persis seperti satu worker async terhadap MongoDB sungguhan; race antar-proses (2 replika)
   hanya disimulasikan untuk scheduler (S01) dan jam (B06).
2. Waktu (backup 0,26–0,68 dtk, restore 0,5–62,7 dtk) **bukan** RTO produksi.
3. Injeksi kegagalan artifisial; ia menunjukkan *apa yang tertinggal* bila kegagalan terjadi di titik itu, bukan seberapa sering.
4. Likelihood (O) adalah penilaian, bukan pengukuran produksi; dasar penilaian ditulis per mode.

---

## 3. Tabel FMEA (diurutkan RPN = S × O × D; skala §8.2)

Skala: **S** 9–10 salah saji keuangan/pajak/legal · 7–8 uang ganda yang bisa ditarik / data inti rusak · 4–6 laporan salah yang
bisa dikoreksi · 1–3 kosmetik. **O** 9–10 harian/klik ganda normal · 7–8 mingguan, retry/redelivery · 4–6 bulanan/urutan khusus ·
1–3 hampir mustahil. **D** 9–10 tidak ada pemeriksaan · 7–8 hanya lewat penelusuran manual · 4–6 rekonsiliasi menangkap sebagian ·
1–3 langsung terlihat/alert. Kolom D memakai hasil uji deteksi nh8 (§7). Tabel dihasilkan oleh `nonhappy/fmea_table.py`.

| # | ID | Mode kegagalan | Sebab | Akibat (angka eksperimen) | S | O | D | RPN | Kontrol sekarang | Kontrol ideal | Eksperimen |
|---|---|---|---|---|---|---|---|---|---|---|---|
| 1 | R4-17 | Penyusutan tanpa JE + checklist tutup buku salah sumber | galat JE ditelan; 40/41 aset seed tanpa coa_dep_exp_id; close.py mencari source_type yang tak pernah ditulis | akumulasi naik tanpa beban di GL; checklist selalu 'belum dijalankan' | 8 | 7 | 9 | **504** | tidak ada | fail-closed + entri penyusutan unik (asset,period) + checklist pakai fixed_asset_dep | S03,D13 |
| 2 | R4-18 | Retry POST uang menggandakan transaksi (Idempotency-Key diabaikan) | server tak membaca Idempotency-Key; tak ada kunci alami | voucher 2x, receipt 2x (600.000 utk 300.000), kas kecil 2x, GR tanpa no. invoice 2x | 8 | 7 | 9 | **504** | dup-check alami di GR (invoice_no) & reservasi | middleware Idempotency-Key (IETF draft) + index unik kunci | W04,D16 |
| 3 | R4-16 | Write-off tanpa JE (mapping kosong / galat ditelan) | except Exception → logger.error; status tetap written_off; akun beban piutang tak dipetakan di seed | piutang subledger 0, GL masih 650.000 | 9 | 6 | 8 | **432** | tidak ada (galat ditelan) | fail-closed: validasi mapping sebelum mengubah status; transaksi | K22,T07,D11 |
| 4 | R4-06 | Voucher diskon diredeem 10x (E-14) | cek status 'issued' lalu update tanpa filter status | 10 kasir menerima 200 utk 1 voucher; audit 10, JE 1 | 7 | 6 | 9 | **378** | tidak ada | update_one({code,status:'issued'}) dan cek modified_count | K10,D17 |
| 5 | R4-26 | PPN tanpa DPP nilai lain 11/12 & pembulatan per baris | PPN = 12% × harga; pembulatan sen per baris | PPN 120.000 vs 110.000 atas 1 jt; 11.999,88 vs 11.999 | 9 | 6 | 7 | **378** | tidak ada | DPP nilai lain (PMK 131/2024) + pembulatan dokumen ke rupiah | B04 |
| 6 | R4-01 | Reimburse dibayar 2x (2 voucher BKK) | cek 'sudah ada voucher' = find_one lalu insert | kas keluar 240.000 utk reimburse 120.000 | 8 | 5 | 9 | **360** | find_one di cash_bank_service.py:204-206 (hanya efektif berurutan) | index unik parsial cash_vouchers(source.type,source.id) status aktif / klaim CAS reimburse approved→paying | K05,D01 |
| 7 | R4-03 | Credit note di-approve berkali-kali (E-10) | cek status di memori; $inc outstanding sebelum status 'posted' ditulis tanpa CAS | piutang berkurang 300.000 utk CN 100.000; JE hanya 1 | 9 | 5 | 8 | **360** | JE idempoten per sumber (menutupi gejala di GL) | find_one_and_update status submitted→posting sebagai klaim pertama | K07,D03 |
| 8 | R4-28 | Satuan PO 'g' untuk item 'kg' diterima apa adanya | tanpa konversi/validasi satuan di PO/GR | stok +2000 kg (harusnya 2 kg); nilai stok CFS turun ~1,9 jt (biaya terakhir 50/kg) | 8 | 5 | 8 | **320** | tidak ada | validasi satuan vs unit_default + konversi (ai_purchasing/units.py) | B05,D15 |
| 9 | R4-34 | Ekspor Data Management terpotong 10.000 tanpa peringatan; impor 'replace' menghapus sisanya | limit keras tanpa paging/penanda | 50 dari 10.050 notifikasi hilang setelah replace | 8 | 4 | 9 | **288** | tidak ada | paging/stream + jumlah total & checksum; tolak replace bila ekspor tak lengkap | I02 |
| 10 | R4-04 | Urgent purchase di-approve 5x (E-11) | cek status & saldo di memori lalu insert baris kas kecil | 5 baris kas kecil (250.000) utk belanja 50.000; JE 1 | 8 | 5 | 7 | **280** | JE idempoten | klaim CAS submitted→approving; baris kas kecil unik per ref_id | K08,D04 |
| 11 | R4-05 | Kas kecil jadi minus (E-45) | cek saldo (agregasi) lalu insert tanpa kunci/klaim saldo | saldo -945.739; rekon kas kecil membaca balance_after basi (+567.445) | 7 | 5 | 8 | **280** | cek saldo non-atomik | dokumen saldo per toko + $inc bersyarat (balance>=amount) / transaksi | K09,D05 |
| 12 | R4-08 | Payroll ALL ∥ per-outlet keduanya posted (E-25) | dup-check find_one; index unik (period,outlet_id) tak bisa melihat ALL vs outlet | 5 karyawan digaji 2x; JE 105.013.000 + 21.002.600 | 10 | 4 | 7 | **280** | dup-check non-atomik; index unik parsial | kunci periode payroll (dok. lock per period) / klaim CAS; validasi karyawan tak di 2 siklus aktif | K13,D06 |
| 13 | R4-09 | Void voucher kalah oleh approve bersamaan | void & approve sama-sama cek status di memori, update tanpa filter status | void dijawab 200 tapi voucher posted, JE 425.000 tanpa pembalik | 8 | 4 | 8 | **256** | tidak ada | update bersyarat status (CAS) di void/approve/reject | K04 |
| 14 | R4-37 | Saldo awal AR tanpa invoice_no diimpor 2x | dedup hanya berdasar invoice_no / sha setelah commit | 2 x 750.000 + 2 JE | 8 | 4 | 8 | **256** | dedup invoice_no; sha file setelah commit | kunci alami (customer,tanggal,nominal) + konfirmasi; sha pada preview | I01 |
| 15 | R4-02 | Receipt AR parsial bersamaan: lost update (E-29) | klaim $inc atomik tetapi menulis ulang paid/outstanding dari snapshot ($set) | sisa tagihan palsu 700.000; ditagih ulang → diterima 1,7 jt atas invoice 1 jt | 9 | 4 | 7 | **252** | klaim $inc + cek idempoten JE | seluruh perubahan saldo via $inc/pipeline update; turunkan status dari nilai pasca-update | K06,D02 |
| 16 | R4-10 | Approve/approve atau approve/reject bersamaan: last-writer-wins | rantai persetujuan dibaca-ubah-tulis tanpa versi | dua 200, jejak audit memuat reject padahal status approved; chain_len 1 audit 2-4 | 6 | 5 | 8 | **240** | SoD pembuat≠penyetuju | optimistic concurrency (field version) pada dokumen persetujuan | K02,K03,K20 |
| 17 | R4-22 | Tanggal default UTC (00:00–07:00 WIB) → hari & periode salah | datetime.now(timezone.utc).date() sbg default | voucher 1 Des 00:30 WIB bertanggal 30 Nov, periode 2026-11 | 6 | 5 | 8 | **240** | period lock (409 bila periode tutup) | default tanggal = tanggal bisnis WIB (utils) di semua jalur | B01 |
| 18 | R4-07 | Service charge dihitung ganda lalu diposting 2x (E-13) | find-then-insert; index unik parsial hanya in_progress/draft; doc_no SC tak unik | 2 JE SC + 2 ledger L&B (8.808.000 utk 4.404.000) | 9 | 5 | 5 | **225** | approve/post CAS per dokumen | index unik (period,outlet_id) utk status aktif + doc_no unik; upsert | K12,K24,D07 |
| 19 | R4-23 | Periode akuntansi yang belum ada otomatis dibuat 'open' (E-18) | auto-create period saat posting | posting ke 2026-07 berhasil, periode baru 'open' | 7 | 4 | 8 | **224** | period lock utk periode yang ada | tolak periode tak terdaftar / buat 'closed' bila < periode tutup terakhir | B01 |
| 20 | R4-24 | AR invoice qty negatif/nol/1e12 diterima | validasi baris hanya tipe | subtotal -100.000 (CN terselubung tanpa approval); 1e17 | 7 | 4 | 8 | **224** | validasi nominal di voucher/kas kecil | validasi qty>0, batas wajar, Decimal | B03 |
| 21 | R4-31 | Karyawan dihapus tetap dibayar di payroll draft | payroll draft tak divalidasi ulang saat approve/post | gaji karyawan terhapus ikut diposting | 7 | 4 | 8 | **224** | tidak ada | revalidasi daftar karyawan saat approve/post | V04 |
| 22 | R4-36 | Rollback impor setelah ada pembayaran | rollback membalik JE pembukaan penuh tapi menyisakan invoice yang sudah dibayar | subledger ≠ GL (sisa 200.000 tanpa JE) | 7 | 4 | 8 | **224** | rollback tersedia | tolak rollback bila ada dokumen turunan / balik parsial | I01 |
| 23 | R4-11 | Payment run gagal di tengah → dibayar ulang | JE batch diposting dulu; loop tandai paid; rollback tidak mem-void JE | kredit bank 1.006.000 utk 603.000 | 9 | 3 | 8 | **216** | klaim run, release klaim | transaksi multi-dokumen (replica set) atau outbox/saga dengan pembalik JE | T02,D09 |
| 24 | R4-15 | Receipt ∥ write-off → piutang dikredit 2x | write-off tidak mengklaim saldo secara atomik | JE receipt 1 jt + JE write-off 1 jt atas invoice 1 jt | 9 | 3 | 8 | **216** | klaim receipt atomik | write-off memakai klaim $inc yang sama (outstanding>=x) | K22,D14 |
| 25 | R4-33 | Backup harian tidak konsisten titik-waktu (fuzzy) | dump per koleksi berurutan tanpa snapshot/oplog | 2/12 GR tidak konsisten di arsip (GR ada, AP/JE/mutasi tidak atau sebaliknya) | 8 | 3 | 9 | **216** | tidak ada | mongodump --oplog (replica set) / snapshot volume; uji pulih + rekonsiliasi pasca-restore | D02 |
| 26 | R4-12 | Payroll post gagal di tengah → JE gaji ganda + cicilan kasbon hilang | JE diposting lalu cicilan ditandai satu per satu; batal tak mem-void JE | 2 JE gaji 105.013.000 periode sama; 1 cicilan lunas tanpa potong | 10 | 3 | 7 | **210** | preflight + klaim post | transaksi / langkah idempoten + pembalik JE saat cancel | T03,D10 |
| 27 | R4-25 | Tarif PPh ambigu: wh_rate 1 = 100% | nilai ≤1 dianggap pecahan, >1 dianggap persen | potongan PPh 1.000.000 atas pembayaran 1.000.000 | 8 | 4 | 6 | **192** | tidak ada | satu satuan (persen) + daftar tarif resmi per jenis PPh | B04 |
| 28 | R4-29 | Void voucher yang sudah direkonsiliasi bank | reverse_journal tidak membaca reconciled_at | pembalik dibuat; JE asli tetap 'reconciled' → rekon bank berikutnya selisih | 6 | 4 | 8 | **192** | pembalik bertanggal periode berjalan (benar) | tolak/minta buka rekon dulu bila reconciled_at terisi | V02,D18 |
| 29 | R4-30 | Master dihapus padahal masih dipakai | DELETE master hanya menjaga COA | rekening dgn voucher pending tetap bisa di-approve; vendor dgn 2 AP; item berstok | 6 | 5 | 6 | **180** | soft delete; schema_diagnose melihat target terhapus | cek ketergantungan (referential guard) sebelum hapus; arsip bukan hapus | V03,D20 |
| 30 | R4-19 | Webhook Telegram diproses ulang (tanpa dedup update_id) | tidak menyimpan update_id; secret opsional | 3 digest utk 3 pengiriman ulang | 4 | 7 | 6 | **168** | tidak ada | simpan update_id unik (TTL) + secret_token wajib | W03 |
| 31 | R4-35 | Impor cerdas gagal sebagian → invoice tanpa JE | insert per baris lalu JE agregat; retry melewati duplikat | 2 invoice (300.000) tanpa JE: subledger > GL | 7 | 3 | 8 | **168** | commit claim CAS; dedup duplikat | transaksi atau JE per dokumen idempoten | I01 |
| 32 | R4-32 | Restore tanpa mode pemeliharaan / gagal di tengah | delete_many lalu insert per koleksi; tulis selama restore dibuang | 40 tulis voucher dijawab 200 lalu hilang; journal_entries kosong saat gagal | 10 | 2 | 8 | **160** | pre-backup otomatis; BackupError | mode pemeliharaan (tolak tulis) + restore ke DB baru lalu swap | T05 |
| 33 | R4-14 | Receipt AR gagal setelah JE → JE tanpa dokumen receipt | insert receipt setelah JE tanpa kompensasi | 500 ke pengguna; JE 200.000 ada, dokumen receipt tidak; laporan rekon AR kurang 200.000 | 6 | 3 | 8 | **144** | klaim dikembalikan bila JE gagal | transaksi / outbox; urutan: dokumen dulu (pending) lalu JE | T07,D12 |
| 34 | R4-38 | Reservasi melebihi kapasitas / duplikat bersamaan | cek kapasitas & duplikat baca-lalu-tulis | 40 pax pada max 20; 5 reservasi nomor sama | 4 | 6 | 6 | **144** | cek berurutan bekerja | slot counter $inc bersyarat / index unik (outlet,phone,waktu) | K17,K25 |
| 35 | R4-20 | Job terjadwal jalan 2x (Run now / kunci gagal / jam geser) | run_job_now tanpa kunci; kunci per menit berdasar jam lokal | dispatch laporan 2x; job tanpa CAS sendiri dobel | 5 | 4 | 6 | **120** | scheduler_locks per job per menit | kunci berbasis lease (TTL, jam DB) utk semua jalur; job idempoten | S01,S04 |
| 36 | R4-27 | Duplikat invoice vendor lolos (huruf besar/kecil, zero-width, '/') | cek dup exact-match | 4 GR atas 1 invoice | 8 | 5 | 3 | **120** | AI Auditor duplicate_invoice (normalisasi) menangkap | normalisasi no. invoice + index unik (vendor_id, invoice_norm) | B05,D19 |
| 37 | R4-13 | GR: proses mati setelah JE → stok & JE tanpa AP | kompensasi hanya utk Exception, tidak utk crash; retry ditolak dup-invoice | AP 80.000 tak pernah terbentuk; GRNI | 7 | 3 | 4 | **84** | kompensasi utk Exception; three_way & GRNI menandai | transaksi atau outbox + job rekonsiliasi GR↔AP | T01,D08 |
| 38 | R4-21 | Jam mundur melewati batas bulan → badai 409 nomor dokumen | reset nomor seri saat reset_key ≠ key (tidak monoton) | 15/15 posting 409; ~917 posting gagal sampai pulih | 7 | 2 | 3 | **42** | index unik doc_no (mencegah kembar) | reset hanya maju (key baru > key lama) / nomor dari jam DB | B06 |

**Dasar O yang berulang:** (a) race "dua permintaan bersamaan" butuh dua klik/dua orang dalam ±puluhan ms; pada 1 worker async
jendela ini = beberapa round-trip DB, dan pada jaringan outlet seluler pengguna lazim menekan ulang tombol saat spinner lama → O 5–6;
(b) retry berurutan setelah timeout tidak butuh kebetulan waktu → O 7; (c) kegagalan di tengah alur butuh restart/deploy/timeout DB
tepat di jendela itu → O 3; (d) cacat deterministik konfigurasi (write-off tanpa akun, aset tanpa akun penyusutan) → O 6–7.

---
## 4. Temuan (templat §10)

Path skrip relatif terhadap `KERJA/nonhappy/` (KERJA = `KERJA`).
Semua baris kode @ `e89753d`. Verifikasi: **TK** = dibaca di kode, **DE** = dibuktikan eksperimen dinamis, **ST** = statistik/data,
**DG** = dugaan.

### 4.1 Akar bersama (dibaca sekali, dirujuk oleh banyak temuan)

| Kode akar | Teknis | Desain | Proses |
|---|---|---|---|
| **A1 · baca-cek-tulis** | Status/saldo dibaca (`find_one`), dicek di memori Python, lalu ditulis dengan `update_one({"id": …})` **tanpa filter status/versi** atau `insert_one` tanpa kunci unik. Di antara `await` baca dan tulis, permintaan lain lolos cek yang sama. | Tidak ada pola baku "klaim dulu" (`find_one_and_update({"id", "status": "submitted"}, {"$set": {"status": "posting"}})`). Sebagian modul sudah memakainya (FIN-08, payroll post, SC post, daily-sales validate) — sisanya belum diseragamkan. | Uji unit memakai mock yang tidak menyerahkan kendali (nh9: 0/6 race terlihat). Review tidak punya checklist "dua permintaan bersamaan". |
| **A2 · alur multi-dokumen tanpa atomisitas** | JE, dokumen, mutasi stok, AP, dan status ditulis berurutan; kompensasi hanya di `except Exception` (tidak berjalan pada `CancelledError`/proses mati) atau tidak ada sama sekali. MongoDB produksi **standalone** → multi-document transaction tidak tersedia. | Tidak ada outbox/saga, tidak ada status "pending" yang bisa dilanjutkan, tidak ada job rekonsiliasi pasca-crash. | Tidak ada uji "gagal di langkah ke-k". |
| **A3 · galat ditelan** | `except Exception: logger.error(...)` lalu status tetap diubah (write-off, penyusutan). | Prinsip fail-open pada posting akuntansi; validasi mapping akun dilakukan setelah efek samping. | Log tidak dipantau; tidak ada metrik "posting tanpa JE". |
| **A4 · tidak ada idempotensi permintaan** | Header `Idempotency-Key` tidak dibaca server (hanya dikirim `services/ai/agent/executor.py:73-74`); kunci alami unik hanya di beberapa tempat (WA message id, `loyalty (reference_type, reference_id)`, invoice vendor exact-match, reservasi). | Tidak ada middleware idempotensi untuk `POST` bernilai uang. | Klien (UI/agen/WA) diasumsikan tidak pernah mengulang. |
| **A5 · deteksi bising** | Rekonsiliasi bawaan sudah "selisih" pada data normal; checklist tutup buku memeriksa `source_type` yang salah. | Tidak ada invarian akuntansi otomatis (subledger = GL per akun kontrol, 1 JE per dokumen, saldo kas ≥ 0). | Tidak ada baseline "nol selisih" yang dijaga. |

### R4-17 · Kritis · Penyusutan diposting tanpa JE (galat ditelan) dan checklist tutup buku tidak pernah bisa "beres"
- **Bukti:** `services/fixed_asset_service.py:231-291` (JE di `try` 251-264, galat dicatat lalu entri & akumulasi tetap ditulis);
  `services/ai_finance/close.py:87-89` mencari `source_type ∈ {"depreciation","asset_depreciation"}` sedangkan satu-satunya penulis
  memakai `"fixed_asset_dep"` (`fixed_asset_service.py:257`; grep seluruh backend). Skrip: `nh4_scheduler.py` S03, `nh8_deteksi.py` D13.
- **Verifikasi:** TK + DE.
- **Hasil:** 40 dari 41 aset seed tanpa `coa_dep_exp_id` → klik "Posting penyusutan" 3× bersamaan: 3 entri penyusutan, **0 JE**,
  akumulasi naik 375.000 sekali. Aset dibuat lewat API lengkap akunnya: periode 2027-02 → JE ditolak ("terlalu jauh di masa depan")
  tetapi 3 entri ditulis, akumulasi 750.000; periode 2026-11 ditutup → **200**, entri dibuat `je_id=None`, akumulasi 1.500.000.
  nh8: setelah JE penyusutan 2026-12 benar-benar ada (1 JE), checklist 2026-12 tetap "Penyusutan aset belum dijalankan".
- **Akibat:** nilai buku aset di register ≠ GL; beban penyusutan hilang dari laba rugi; checklist memberi alarm palsu permanen
  sehingga alarm yang benar diabaikan.
- **Akar masalah:** teknis A3 + entri penyusutan find-then-insert (A1) + filter string salah → desain: posting fail-open,
  tidak ada kontrak nama `source_type` (konstanta bersama) → proses: tidak ada tes kontrak produsen→konsumen untuk checklist
  (CLAUDE.md meminta "tes kontrak: buat data lewat fungsi produsen yang asli").
- **Standar:** PSAK 16/IAS 16 ¶48 (beban penyusutan diakui di laba rugi tiap periode) https://www.ifrs.org/issued-standards/list-of-standards/ias-16-property-plant-and-equipment/ ;
  fail-closed posting = prinsip kelengkapan & akurasi pengendalian aplikasi (COSO 2013, Principle 11/13).
- **Kontrol ideal:** validasi akun **sebelum** efek apa pun; entri penyusutan unik `(asset_id, period)` (index unik) dibuat sebagai
  klaim; JE & entri ditulis atomik (transaksi pada replica set) atau entri berstatus `pending_je` yang ditolak checklist.
- **Perbaikan konkret:** (1) `fixed_asset_service.post_depreciation`: `require_fields` COA + periode terbuka di awal; hapus `except`
  yang menelan, kembalikan galat 400/409; (2) index unik `depreciation_entries(asset_id, period)`; (3) `close.py:87` pakai konstanta
  `SOURCE_FIXED_ASSET_DEP = "fixed_asset_dep"` dari modul pemilik (aturan "satu angka, satu fungsi"); (4) migrasi isi
  `coa_dep_exp_id` 40 aset seed/produksi. **Perbaikan data:** daftar `depreciation_entries` dengan `je_id` kosong → posting JE susulan
  bertanggal periode berjalan (bukan periode tertutup) dengan referensi entri asli.
- **Tes yang membuktikan perbaikan:** posting penyusutan aset tanpa COA → 400 & tidak ada entri; 3 panggilan bersamaan → 1 entri, 1 JE;
  checklist periode yang punya JE dari `post_depreciation` → `beres`.
- **Terkait:** R4-16 (pola sama), R4-23.

### R4-18 · Kritis · `POST` bernilai uang yang diulang menggandakan transaksi; `Idempotency-Key` diabaikan server
- **Bukti:** grep `Idempotency-Key|idempotency_key` di backend → hanya `services/ai/agent/executor.py:60-75` (mengirim) dan
  `services/ai/agent/actions.py:84,133` (menyimpan); tidak ada middleware/handler yang membacanya. Skrip `nh2_retry.py` W04,
  `nh8_deteksi.py` D16.
- **Verifikasi:** TK + DE.
- **Hasil (dua permintaan berurutan, header sama):** voucher `post_now` → 2 voucher, 2 JE; receipt AR parsial 300.000 ×2 →
  2 receipt, `paid_amount` 600.000; kas kecil ×2 → 2 baris; GR tanpa `invoice_no` ×2 → 2 GR posted; urgent purchase ×2 → 2 dokumen.
  Yang tertahan: GR dengan `invoice_no` sama (400) dan reservasi (400) — kunci alami. nh8: tak satu pun pemeriksa menandai D16.
- **Akibat:** kas/bank keluar ganda, piutang terlunasi ganda; pada jaringan outlet seluler, timeout + "coba lagi" adalah perilaku
  normal; agen AI juga meng-retry.
- **Akar masalah:** A4. Desain: hanya alur WA dan aksi AI yang punya kunci; endpoint REST lain tidak. Proses: kontrak "klien boleh
  mengulang" tidak didokumentasikan.
- **Standar:** IETF `draft-ietf-httpapi-idempotency-key-header` https://datatracker.ietf.org/doc/draft-ietf-httpapi-idempotency-key-header/ ;
  Stripe Idempotent Requests (kunci disimpan ≥24 jam, respons pertama diputar ulang, parameter beda → galat)
  https://docs.stripe.com/api/idempotent_requests .
- **Kontrol ideal:** middleware: untuk `POST/PATCH` dengan header, sisipkan `idempotency_keys{key, user_id, method, path, body_sha256,
  status, response, created_at}` dengan **index unik (user_id, key)** + `retention` 48 jam di registri; permintaan kedua → putar ulang
  respons tersimpan; sidik jari beda → 422; sedang diproses → 409. Frontend `lib/api.js` membuat kunci per aksi pengguna (bukan per
  percobaan).
- **Perbaikan konkret:** `core/idempotency.py` (dependency FastAPI) dipasang pada router keuangan/outlet/AR/AP; daftar koleksi di
  `core/collections.py` dengan `retention=`; kunci alami tambahan: `cash_vouchers(source.type, source.id)` aktif, `ar_receipts
  (invoice_id, external_ref)`. **Perbaikan data:** cari pasangan dokumen kembar (pembuat, nominal, akun, selisih `created_at` < 60 dtk)
  → void dengan pembalik.
- **Tes:** dua `POST` header sama → 1 dokumen + respons identik; body beda → 422; bersamaan → 1 OK + 1 409.
- **Terkait:** R4-01, R4-37, W01/W02 (kontrol yang bekerja sebagai contoh internal).

### R4-16 · Kritis · Write-off piutang ditandai `written_off` tanpa JE (mapping akun kosong atau galat JE ditelan)
- **Bukti:** `services/_ar/write_off.py:40-95` — JE dilewati bila COA tidak ditemukan (`logger.warning`, ±baris 86) dan
  `except Exception → logger.error` (±87-88), lalu `update_one` status `written_off`, `outstanding 0`. Seed tidak punya COA 6500 dan
  `gl_mapping.bad_debt_expense` tidak ada. Skrip `nh1b_konkurensi_lanjut.py` K22, `nh3_tengah.py` T07, `nh8_deteksi.py` D11.
- **Verifikasi:** TK + DE.
- **Hasil:** konfigurasi seed: write-off 650.000 → 200, `status=written_off`, `outstanding=0`, **0 JE**. Dengan mapping diisi tetapi
  insert JE gagal (T07) → tetap 200, `write_off_je_id=None`. nh8: subledger 0 vs GL 650.000 — hanya terlihat oleh rekonsiliasi
  subledger↔GL buatan auditor; `reconciliation_report` AR bawaan tidak membandingkan dengan GL.
- **Akibat:** piutang di neraca lebih saji; beban piutang tak tertagih tidak diakui; status dokumen dan buku besar bertentangan.
- **Akar:** A3; desain: `gl_mapping.ensure_default_accounts` tidak membuat `bad_debt_expense` (grep: kunci hanya dibaca di
  `write_off.py:61`); proses: tidak ada tes yang memakai seed asli.
- **Standar:** PSAK 71/IFRS 9 §5.4.4 (write-off mengurangi nilai tercatat bruto) https://www.ifrs.org/issued-standards/list-of-standards/ifrs-9-financial-instruments/ .
- **Kontrol ideal:** resolve akun & periode terbuka di awal; klaim saldo atomik; JE wajib sebelum status final (atau satu transaksi).
- **Perbaikan konkret:** `write_off.py`: `await gl_mapping.resolve("bad_debt_expense")` di awal → galat 400 "Petakan akun beban piutang
  tak tertagih"; hapus `except` penelan; tambahkan `bad_debt_expense` ke `ensure_default_accounts`. **Perbaikan data:**
  `ar_invoices{status: written_off, write_off_je_id: null}` → JE susulan.
- **Tes:** seed asli, write-off → 400 sebelum mapping; sesudah mapping → 1 JE dan subledger = GL.
- **Terkait:** R4-15, R4-17.

### R4-06 · Tinggi · Voucher diskon bisa diredeem berkali-kali bersamaan (E-14)
- **Bukti:** `services/_hr/voucher.py:105-136` — cek `status != "issued"` di memori (110-111), lalu `update_one({"id": v["id"]}, …)`
  tanpa filter status (128-136). Skrip `nh1_konkurensi.py` K10, `nh8_deteksi.py` D17, pembanding `nh9_noyield.py`.
- **Verifikasi:** TK + DE.
- **Hasil:** 10 redeem bersamaan dari dua sesi kasir → **10 × 200**, 10 baris audit `redeem`, 1 JE. `yield_ops=False`: 1 × 200, 9 × 400
  (race tersembunyi di mock biasa).
- **Akibat:** satu voucher 50.000 dipakai di 10 transaksi kasir (potongan 500.000); hanya 1 yang dijurnal → diskon tak tercatat.
  Kode voucher yang dibagikan/diforward di grup WA = skenario penyalahgunaan yang realistis.
- **Akar:** A1.
- **Standar:** MongoDB `findOneAndUpdate`/`updateOne` dengan filter kondisi sebagai compare-and-set
  https://www.mongodb.com/docs/manual/reference/method/db.collection.findOneAndUpdate/ .
- **Kontrol ideal & perbaikan:** `res = await db.vouchers.update_one({"code": code, "status": "issued", "deleted_at": None}, {"$set": …})`;
  `if res.modified_count == 0: raise ConflictError("Voucher sudah dipakai")`; JE dibuat setelah klaim sukses. **Perbaikan data:** audit
  `redeem` > 1 per voucher → tagih/koreksi per outlet.
- **Tes:** 10 redeem bersamaan (`yield_ops=True`) → 1 × 200, 9 × 409.
- **Terkait:** A1, R4-01, R4-03.

### R4-26 · Kritis (bersyarat) · PPN dihitung 12% × harga jual tanpa DPP nilai lain 11/12; pembulatan per baris dalam sen
- **Bukti:** `services/_ar/invoice.py:40-58` (PPN per baris = `subtotal × rate`, tanpa DPP nilai lain); grep "dpp" tidak menemukan DPP
  nilai lain. Skrip `nh5_batas.py` B04.
- **Verifikasi:** TK + DE. Dampak legal **DIPERSEMPIT**: bergantung tarif yang dikonfigurasi & jenis barang (mewah vs bukan).
- **Hasil:** invoice 1.000.000 → PPN **120.000** (rate 0,12); dengan DPP 11/12 seharusnya 110.000 untuk BKP/JKP non-mewah.
  3 baris × 33.333 → PPN 3 × 3.999,96 = 11.999,88 (desimal sen), sedangkan faktur dibulatkan rupiah (11.999).
- **Akibat:** pelanggan B2B ditagih PPN lebih 1/12; faktur kode 04 (DPP nilai lain) tidak bisa dibentuk; selisih pembulatan antara
  ERP dan e-Faktur.
- **Akar:** teknis: rumus tunggal `rate × subtotal`; desain: tidak ada konsep DPP & kode transaksi faktur; proses: perubahan regulasi
  1 Jan 2025 tidak masuk backlog.
- **Standar:** PMK 131/2024 (tarif 12% × DPP 11/12 untuk non-mewah, berlaku 1 Jan 2025) https://www.pajak.go.id/id/node/113453 .
- **Kontrol ideal & perbaikan:** field `dpp_basis` (`harga_jual` | `nilai_lain_11_12`) per item/kategori; PPN = `round(DPP × 12%)`
  pada tingkat dokumen dengan `Decimal` dan pembulatan rupiah; ekspor faktur dengan kode transaksi. **Data:** invoice ber-PPN sejak
  2025-01-01 → daftar selisih untuk ditinjau konsultan pajak (tidak dikoreksi otomatis).
- **Tes:** 1.000.000 non-mewah → DPP 916.667, PPN 110.000; 3 × 33.333 → PPN dokumen bulat rupiah.
- **Terkait:** R4-25 (PPh), kemungkinan R1 (kebenaran pajak) — mohon diselaraskan.

### R4-01 · Tinggi · Reimburse dibayar dua kali bila tombol "Bayar" ditekan dua kali
- **Bukti:** `services/cash_bank_service.py:204-206` (find_one "sudah punya voucher" lalu insert). `nh1_konkurensi.py` K05, `nh8` D01, `nh9`.
- **Verifikasi:** TK + DE.
- **Hasil:** 2 voucher dibuat bersamaan (2 × 200), keduanya di-approve → 2 JE kas keluar = **240.000** untuk reimburse 120.000.
  Berurutan: permintaan ke-3 ditolak (kontrol hanya efektif berurutan). `yield_ops=False`: 200 + 409 (race tak terlihat).
- **Akibat:** karyawan menerima uang ganda; status reimburse `paid` sekali → tidak ada pemeriksa yang melihat (nh8).
- **Akar:** A1/A4. **Standar:** MongoDB unique partial index https://www.mongodb.com/docs/manual/core/index-partial/ .
- **Kontrol ideal & perbaikan:** index unik parsial `cash_vouchers(source.type, source.id)` dengan `partialFilterExpression
  {status ∈ [draft, submitted, posted], deleted_at: null}`; atau klaim `reimbursements` `approved → paying` dengan
  `find_one_and_update`. **Data:** voucher aktif > 1 per `source.id` → void + pembalik.
- **Tes:** dua create bersamaan → 1 × 200 + 1 × 409.
- **Terkait:** R4-18.

### R4-03 · Tinggi · Credit note di-approve berkali-kali mengurangi piutang berkali-kali (E-10)
- **Bukti:** `services/credit_note_service.py:405-408` (cek status di memori), `_post` 370-390 (`_claim(+1)` → `$inc outstanding`
  di 284-286 **sebelum** status `posted` ditulis di 389 tanpa filter status). `nh1` K07, `nh8` D03, `nh9`.
- **Verifikasi:** TK + DE.
- **Hasil:** 5 approve bersamaan (admin & exec): 200 ×3 (2 × 403 karena izin) → outstanding 1.000.000 → **700.000**,
  `credited_amount` 300.000, JE **1** (100.000). nh8: outstanding 500.000 untuk seharusnya 900.000 (5 approve). `yield_ops=False`:
  1 OK, 2 × 400, outstanding 900.000.
- **Akibat:** piutang subledger turun lebih besar dari GL; pelanggan "lunas" padahal masih berutang; selisih tertutup selisih lain
  (nh8: selisih bersih AR hanya 650.000).
- **Akar:** A1 (JE idempoten menutupi gejala di GL saja).
- **Kontrol & perbaikan:** klaim pertama `find_one_and_update({"id", "status": {"$in": ["submitted","draft"]}}, {"$set": {"status":
  "posting"}})` sebelum `_claim`; kembalikan ke `submitted` bila gagal. **Data:** bandingkan `credited_amount` invoice dengan jumlah CN
  `posted` per invoice.
- **Tes:** 5 approve bersamaan → 1 OK, 4 × 409; outstanding −100.000 tepat sekali.
- **Terkait:** R4-02, R4-15.

### R4-28 · Tinggi · Satuan PO "g" untuk item "kg" diterima apa adanya; valuasi stok runtuh
- **Bukti:** GR menyalin `unit` dari baris PO tanpa konversi/validasi terhadap `items.unit_default`
  (`services/procurement_service.py:466-484, 555`); valuasi stok =
  `qty × last_unit_cost` (`services/inventory_service.py:101-133`). `nh5_batas.py` B05, `nh8` D15.
- **Verifikasi:** TK + DE.
- **Hasil:** PO 2.000 g @ 50 untuk "Daging Sapi Has Dalam" (kg) → GR 200, stok **+2.000 kg** (seharusnya +2 kg), mutasi berunit "g",
  `unit_cost` 50. nh8: nilai kartu stok CFS turun dari 10.411.267 ke 8.505.911 (−1,9 jt) karena seluruh stok daging dinilai 50/kg.
- **Akibat:** stok, HPP resep (`menu_recipe_service` membaca biaya GR) dan laporan persediaan salah; opname berikutnya mencatat
  "kehilangan" 1.998 kg.
- **Akar:** teknis: field `unit` bebas; desain: konversi satuan ada (`services/ai_purchasing/units.py`) tetapi tidak dipakai di jalur
  PO/GR; proses: CLAUDE.md sudah menulis "Jangan membandingkan harga beda satuan" tetapi tidak ada validasi.
- **Kontrol & perbaikan:** PO line wajib `unit ∈ {unit_default} ∪ konversi terdaftar`; GR menyimpan `qty_base = convert(qty, unit,
  unit_default)` dan `unit_cost_base`. **Data:** mutasi `unit ≠ items.unit_default` → daftar koreksi.
- **Tes:** PO "g" untuk item "kg" tanpa konversi → 400; dengan konversi → stok +2 kg, biaya 50.000/kg.
- **Terkait:** R4-27.

### R4-08 · Kritis · Payroll "semua outlet" dan per-outlet bisa sama-sama dibuat & diposting (E-25)
- **Bukti:** `services/_hr_payroll/cycle.py:84-95` (dup-check `find_one` lalu insert); index unik `core/db.py:409-414`
  `(period, outlet_id)` tidak menganggap `None` (ALL) bentrok dengan outlet tertentu. `nh1` K13, `nh8` D06.
- **Verifikasi:** TK + DE.
- **Hasil:** ALL ∥ CFS bersamaan → keduanya 200; 25 dan 5 karyawan; **5 karyawan ganda** (take-home 15.990.000). nh8 (2026-09):
  keduanya approve & post 200 → JE 105.013.000 + 21.002.600. Karyawan pindah outlet setelah payroll outlet lama ikut payroll outlet
  baru (take-home 4.800.000 dua kali). Checklist tutup buku 2026-09 berubah dari "belum ada payroll" menjadi **beres**.
- **Akibat:** gaji, BPJS & PPh 21 ganda; transfer bank ganda bila diekspor.
  Kritis (bukan sekadar Tinggi) karena varian pindah outlet **tidak butuh kebetulan waktu**: urutan normal (payroll outlet lama →
  mutasi karyawan → payroll outlet baru) sudah cukup.
- **Akar:** A1 + desain kunci keunikan yang tidak bisa mengekspresikan "ALL tumpang-tindih outlet"; tidak ada invarian
  "satu karyawan maksimal satu siklus aktif per periode".
- **Kontrol & perbaikan:** dokumen kunci `payroll_period_locks{period}` (insert unik) dipegang saat generate; validasi per karyawan
  `payroll_lines(period, employee_id)` unik untuk siklus aktif. **Data:** cari `employee_id` di >1 siklus non-cancelled per periode.
- **Tes:** ALL ∥ outlet bersamaan → 1 OK + 1 409; pindah outlet lalu generate → karyawan dikecualikan.
- **Terkait:** R4-12, R4-31.

### R4-02 · Tinggi · Dua receipt AR parsial bersamaan: sisa tagihan kembali ke nilai lama (E-29)
- **Bukti:** `services/_ar/receipt.py:59-117` — klaim `$inc` atomik (63-66), lalu `$set` `paid_amount`/`outstanding`/`status` dari
  snapshot klaim (104-109). `nh1` K06, `nh8` D02.
- **Verifikasi:** TK + DE (hanya dengan latensi asimetris 50 ms; simetris tidak terjadi → **DIPERSEMPIT** pada urutan selesai terbalik).
- **Hasil:** invoice 1.000.000, receipt 300.000 ∥ 700.000 → keduanya 200, outstanding **700.000**, status `partial`; menagih "sisa"
  700.000 diterima → total diterima **1.700.000** atas invoice 1.000.000.
- **Akibat:** pelanggan ditagih ulang; subledger > GL.
- **Akar:** A1 varian "klaim benar, penulisan turunan dari snapshot".
- **Kontrol & perbaikan:** hapus `$set` angka; turunkan status dengan update pipeline bersyarat (`{$set: {status: {$cond: [{$lte:
  ["$outstanding", 0.01]}, "paid", "partial"]}}}`) atau baca ulang setelah `$inc`. **Data:** `paid_amount ≠ Σ ar_receipts` per invoice.
- **Tes:** receipt parsial bersamaan dengan penundaan pada yang pertama → outstanding 0, status `paid`.
- **Terkait:** R4-03, R4-15.

### R4-04 · Tinggi · Urgent purchase di-approve 5× memotong kas kecil 5× (E-11)
- **Bukti:** `services/outlet_service.py:640-683` (cek status 645-646 di memori; insert baris kas kecil 660; update status 670
  tanpa filter). `nh1` K08, `nh8` D04, `nh9`.
- **Hasil:** 5 approve → 5 × 200, **5 baris kas kecil (250.000)** untuk belanja 50.000, JE 1. Rekon kas kecil CFS sudah "selisih"
  sebelum kerusakan (15 transaksi tanpa jurnal di seed) → kerusakan tak terbedakan. `yield_ops=False`: 1 OK, 4 × 400.
- **Akar/kontrol/perbaikan:** A1 → klaim `submitted → approving`; index unik `petty_cash_transactions(ref_type, ref_id)` parsial.
  **Data:** baris kas kecil > 1 per `ref_id`.
- **Terkait:** R4-05.

### R4-05 · Tinggi · Kas kecil bisa minus; rekonsiliasi membaca saldo basi (E-45)
- **Bukti:** `services/outlet_service.py:454-507` (cek saldo 476 lalu insert 507); `services/ai_finance/reconcile.py:355,361`
  (saldo buku = `balance_after` baris terakhir). `nh1` K09, `nh8` D05, `nh9`.
- **Hasil:** saldo 945.741, 5 pembelian 378.296 bersamaan → semua 200, saldo **−945.739**. Rekon kas kecil menampilkan saldo buku
  **+567.445** (balance_after basi) padahal saldo transaksi negatif. `yield_ops=False`: 2 OK, 3 × 400, saldo 189.149.
- **Kontrol & perbaikan:** dokumen saldo per outlet `petty_cash_balances{outlet_id, balance}` dengan `find_one_and_update({outlet_id,
  balance: {$gte: amount}}, {$inc: {balance: -amount}})`; rekon menghitung dari Σ transaksi, bukan `balance_after`.
- **Terkait:** R4-04.

### R4-07 · Tinggi · Service charge dihitung ganda dan dua dokumen bisa diposting (E-13)
- **Bukti:** `services/_hr/service_charge.py:140-180` (find-then-insert; `doc_no` `SC-{period}-{code}`); index unik parsial hanya
  `status ∈ {in_progress, draft}` (`core/db.py:399-404`) padahal dokumen ditulis `calculated`; `service_charge_periods` tidak ada di
  `_DOC_NO_UNIQUE` (`core/db.py:212-217`). `nh1` K12, `nh1b` K24, `nh8` D07.
- **Hasil:** hitung 5× → 5 dokumen ber-`doc_no` sama `SC-2026-12-CFS`; dua di-approve & diposting → 2 JE (8.808.000 = 2 × 4.404.000),
  2 baris ledger dana L&B. Deteksi: **`schema_diagnose` menangkap** (`duplicate_keys.service_charge_periods.doc_no: 1 grup/3 dok`)
  — tetapi skrip manual, tidak terjadwal. `yield_ops=False`: 1 dokumen.
- **Kontrol & perbaikan:** index unik `(period, outlet_id)` untuk status aktif (`calculated/approved/posted`) + tambahkan ke
  `_DOC_NO_UNIQUE`; `calculate` = upsert. **Data:** dokumen SC kembar non-cancelled → batalkan yang tidak dipakai, balik JE kedua.
- **Terkait:** R4-08.

### R4-09 · Tinggi · Void voucher kalah oleh approve bersamaan; pengguna melihat "berhasil"
- **Bukti:** `services/cash_bank_service.py:279-287` (approve) dan `311-331` (void): keduanya cek status di memori, update tanpa
  filter status. `nh1` K04.
- **Hasil:** void ∥ approve, kedua urutan → **200 + 200**; status akhir `posted`, JE 425.000 posted, **tanpa pembalik**.
- **Akibat:** pembatalan yang dikonfirmasi ke pengguna tidak terjadi; kas keluar tercatat.
- **Kontrol & perbaikan:** update bersyarat status di approve/reject/void (`{"id", "status": <yang dibaca>}`) + `modified_count`.
- **Terkait:** R4-10.

### R4-10 · Sedang · Dua keputusan persetujuan bersamaan: last-writer-wins, jejak audit bertentangan
- **Bukti:** `services/_approval/runtime.py:120-128` (approve) dan `198-204` (reject): `approval_chain` + status ditulis dengan
  `update_one({"id": entity_id}, {"$set": …})` tanpa filter status/versi; `nh1` K02/K03, `nh1b` K20.
- **Hasil:** PR & cuti dua approver → 2 × 200, `chain_len` 1, audit `approve_step` 2. Adjustment approve ∥ reject (kedua urutan) →
  2 × 200, status **approved**, mutasi stok 1 + JE 1, tetapi audit berisi `reject_step`. Klik ganda user sama (dua tab): PO & payment
  2 × 200 (audit 2); adjustment 2 × 200 → status tetap `awaiting_approval`, audit 4. Kontrol yang bekerja: reimburse batal ∥ setuju
  (400), cash voucher/fund transfer approver kedua 403 (izin), payment mark-paid ×5 → 1 OK.
- **Akibat:** bukti SoD tidak dapat dipercaya (penolak tercatat padahal dokumen jalan); stok/JE dibuat atas dokumen yang ditolak.
- **Kontrol & perbaikan:** optimistic concurrency — field `version` di dokumen; approve/reject `find_one_and_update({"id", "version":
  v, "status": s}, {"$set": …, "$inc": {"version": 1}})`; 409 bila gagal. Rujukan: Fowler, Optimistic Offline Lock
  https://martinfowler.com/eaaCatalog/optimisticOfflineLock.html .

### R4-11 · Tinggi · Payment run gagal di tengah → sisa pembayaran dibayar ulang
- **Bukti:** `services/_finance/payment_runs.py:308-353` (JE batch diposting, loop `paid` per payment, rilis klaim tanpa void JE),
  `474-490`. `nh3` T02, `nh8` D09.
- **Hasil:** gagal saat menandai payment ke-2 → status [paid, approved, approved], JE batch 603.000 tetap posted, run kembali
  `confirmed`; retry → 409; jalan keluar wajar (batal + run baru untuk 2 sisa) → bank dikredit **1.006.000** untuk 603.000 (lebih 403.000).
- **Akar:** A2. **Standar:** MongoDB transactions butuh replica set https://www.mongodb.com/docs/manual/core/transactions/ ;
  transactional outbox https://microservices.io/patterns/data/transactional-outbox.html .
- **Kontrol & perbaikan:** jalankan MongoDB sebagai replica set 1 node (`rs0`) dan bungkus posting run dalam transaksi; sebelum itu:
  saat rilis klaim, void JE batch (pembalik) dan kembalikan semua payment `paying → approved`; JE per payment idempoten.
  **Data:** JE run dengan payment `approved` → pembalik.
- **Terkait:** R4-12, R4-13.

### R4-12 · Tinggi · Payroll post gagal di tengah → JE gaji ganda & cicilan kasbon "lunas" tanpa potongan
- **Bukti:** `services/_hr_payroll/cycle.py:218-271` (preflight → JE → `_settle_advances` satu per satu), `cancel_payroll` 274-290 tidak
  mem-void JE. `nh3` T03, `nh8` D10.
- **Hasil:** gagal di settle cicilan ke-2 → status `approved`, JE 105.013.000 posted, 1 cicilan ditandai lunas; retry → 400
  (preflight); batal + generate ulang + post → **2 JE gaji 105.013.000** untuk periode sama; siklus baru hanya 3 baris kasbon.
  nh8: checklist 2026-12 "payroll belum diposting: 1" (siklus batal) — tidak menyebut JE ganda.
- **Kontrol & perbaikan:** transaksi (replica set) atau: `cancel_payroll` wajib membalik JE & membuka kembali cicilan bertanda
  `payroll_id`; settle kasbon idempoten per (advance, payroll_id). **Data:** periode dengan >1 JE `source_type=payroll` aktif.
- **Terkait:** R4-08, R4-11.

### R4-15 · Tinggi · Receipt ∥ write-off pada invoice yang sama → piutang dikredit dua kali
- **Bukti:** `services/_ar/write_off.py:28-112` tidak memakai klaim `$inc` receipt. `nh1b` K22, `nh8` D14.
- **Hasil (mapping akun diisi):** kedua urutan → 200 + 200; JE `ar_receipt` 1.000.000 + JE `ar_write_off` 1.000.000 atas invoice
  1.000.000; status akhir `paid` atau `written_off`. Write-off ×3 → 3 × 200 (1 JE). Tanpa mapping: salah satu 409 (kebetulan aman
  karena write-off tanpa JE — R4-16). Receipt penuh ×2 → 1 × 409 (kontrol).
- **Kontrol & perbaikan:** write-off = `find_one_and_update({"id", "status": {"$in": open}, "outstanding": x}, {"$set": {"status":
  "writing_off"}})` sebelum JE.

### R4-13 · Tinggi · GR: proses mati setelah JE → stok & JE ada, hutang tidak; retry ditolak
- **Bukti:** `services/procurement_service.py:375-592` (urutan JE → GR → mutasi → AP; kompensasi di `except Exception`); dup-invoice
  365-372. `nh3` T01, `nh8` D08.
- **Hasil:** `raise` saat insert AP → kompensasi penuh (kontrol), retry OK. `CancelledError` (proses mati) → GR 1 + mutasi 1 + JE 80.000
  + stok +10, **AP 0**, PO tetap `approved`; retry dengan invoice sama → 400 "sudah pernah diterima" → AP tak pernah terbentuk.
  Deteksi: 3-way match "GR belum punya hutang/invoice" dan checklist GRNI +80.000 (info) — **tertangkap, tetapi tampak seperti
  "vendor belum menagih"**; AP GL − subledger = 80.000.
- **Kontrol & perbaikan:** transaksi; tanpa transaksi: tulis GR `status=posting` dulu, job pemulih melanjutkan/membatalkan GR
  `posting` > 5 menit (pola daily-sales stale reclaim yang sudah ada).

### R4-14 · Sedang · Receipt AR gagal setelah JE → JE tanpa dokumen receipt, pengguna menerima 500
- **Bukti:** `services/_ar/receipt.py:86-102` (kompensasi hanya bila JE gagal; insert receipt tanpa kompensasi). `nh3` T07, `nh8` D12.
- **Hasil:** 500 "Terjadi kesalahan server", JE receipt 200.000 posted, `ar_receipts` 0, outstanding 300.000 (konsisten dengan GL),
  status masih `sent`. `reconciliation_report` AR (berbasis `ar_receipts`) kurang 200.000; rekon bank tidak punya dokumen pendukung.
- **Perbaikan:** urutan dokumen `pending` → JE → finalisasi; atau transaksi.

### R4-19 · Sedang · Webhook Telegram diproses ulang (tanpa dedup `update_id`), secret opsional
- **Bukti:** `routers/telegram.py:20-75`. `nh2` W03. (Aspek autentikasi → R3.)
- **Hasil:** `/digest` dikirim ulang 3× berurutan → 3 digest; 3× bersamaan → 3 digest; `TELEGRAM_WEBHOOK_SECRET` kosong → tanpa auth.
- **Standar:** Telegram Bot API `setWebhook` (`secret_token` → header `X-Telegram-Bot-Api-Secret-Token`; `update_id` untuk
  mengabaikan update berulang) https://core.telegram.org/bots/api#setwebhook (host tidak dapat diakses dari sesi audit; ringkasan
  dari hasil pencarian). Pembanding internal yang benar: WA (`wa_messages_in` id unik, W01).
- **Perbaikan:** koleksi `telegram_updates{update_id}` unik + `retention=` 7 hari; tolak permintaan tanpa secret di produksi.

### R4-20 · Sedang · Job terjadwal bisa jalan dua kali
- **Bukti:** `services/_scheduler/api.py:63-74` (`run_job_now` tanpa kunci), `_state.py:76-114` (kunci per job per menit berbasis jam
  lokal; galat tulis kunci → job tetap jalan); `services/report_schedule_service.py:443-463` (dispatch tanpa klaim). `nh4` S01/S04.
- **Hasil:** 2 replika tick sama → 1 run (kontrol); manual + terjadwal → 2; tulis kunci gagal → 2; jam replika geser 61 dtk → 2;
  `report_schedules` dispatch ×2 → 2 kiriman; `ai_automations` tick ×2 → 1 (kontrol); recurring journal ×3 → 3 JE tanggal berbeda, tanpa
  duplikat (kontrol CAS).
- **Perbaikan:** kunci lease `{job_id, holder, expires_at}` memakai jam DB (`$$NOW`) untuk semua jalur termasuk manual; galat kunci =
  jangan jalan; klaim `last_dispatched_period` pada report schedule. Rujukan APScheduler `max_instances`/`coalesce`
  https://apscheduler.readthedocs.io/en/3.x/userguide.html .

### R4-21 · Tinggi · Jam mundur melewati pergantian bulan → semua posting gagal 409 sampai nomor menyusul
- **Bukti:** `utils/number_series.py:29-44` (reset ke 1 setiap `reset_key ≠ key`, tidak monoton). `nh5` B06.
- **Hasil:** setelah posting 1 Des 00:30 lalu jam kembali ke 30 Nov 23:30: seri JAE di-reset ke 202611 (nilai 2); kembali ke Desember
  → reset lagi ke 1 → `JAE-2612-00001…` bentrok dengan yang sudah ada (maks 919) → **15/15 posting berikutnya 409**; perkiraan ±917
  posting gagal sebelum pulih. Index unik `doc_no` mencegah nomor kembar (kontrol bekerja), tetapi menghentikan operasi.
- **Realistis bila:** 2 replika dengan jam berbeda di sekitar tengah malam tanggal 1, atau koreksi NTP mundur. Terkait R6 (waktu).
- **Perbaikan:** reset hanya bila `key > reset_key` (perbandingan string YYYYMM) dan saat `DuplicateKeyError` lompat ke `max(nomor)+1`.

### R4-22 · Sedang · Tanggal default memakai tanggal UTC → transaksi 00:00–07:00 WIB jatuh ke hari/periode sebelumnya
- **Bukti:** `services/cash_bank_service.py:196,367`, `services/credit_note_service.py:235` (`datetime.now(timezone.utc).date()`);
  juga `_hr/voucher.py:115` (kedaluwarsa), `outlet_service.py:688`, `_finance/ap.py:22-24`, `_ar/aging.py`. `nh5` B01. Terkait R6.
- **Hasil:** 1 Des 2026 00:30 WIB, voucher tanpa tanggal → tanggal **2026-11-30**, JE periode 2026-11, nomor `BBK-2612-0010`.
  Bila 2026-11 sudah ditutup → 409 PERIOD_LOCKED (kontrol), bila belum → masuk bulan lalu diam-diam.
- **Perbaikan:** satu fungsi `utils.dates.business_today()` (WIB) dipakai semua default tanggal; tes jam 00:30 WIB.

### R4-23 · Tinggi · Periode akuntansi yang tidak ada dibuat otomatis berstatus `open` (E-18)
- **Bukti:** `nh5` B01: posting ke 2026-07 (tidak ada di `accounting_periods`) → 200, periode baru `open`.
- **Perbaikan:** tolak posting ke periode tak terdaftar, atau buat `closed` bila lebih tua dari periode tertutup terakhir.

### R4-24 · Tinggi · AR invoice menerima qty negatif, nol, dan 1e12
- **Bukti:** `services/_ar/invoice.py:40-58`. `nh5` B03.
- **Hasil:** qty −1 → 200, subtotal −100.000 (credit note terselubung tanpa alur persetujuan CN); qty 0 → 200; qty 1e12 → subtotal 1e17.
  Kontrol yang bekerja: voucher kas (0/negatif/NaN/Infinity/1e309/"1.500.000"/0,004/null → 400), kas kecil & payment (400). Celah kecil:
  voucher `amount: true` → 1,0; 1e15 diterima.
- **Perbaikan:** `qty > 0`, `unit_price ≥ 0`, batas atas wajar, tolak boolean; uang dengan `Decimal`.

### R4-25 · Tinggi · Tarif PPh ambigu: `wh_rate` 1 berarti 100%
- **Bukti:** `services/payment_service.py:164-166` (≤ 1 dianggap pecahan, > 1 persen). `nh5` B04.
- **Hasil:** PPh 4(2) `wh_rate=1` atas 1.000.000 → potongan **1.000.000** (seluruh pembayaran); 0,5 → 50%; 10 → 10%; PPh 23 2 → 2%.
- **Perbaikan:** satu satuan (persen) + daftar tarif per jenis PPh (PPh 23 2%, PPh 4(2) sewa 10%, dst.) dan batas 0–30%.

### R4-27 · Sedang · Duplikat invoice vendor lolos lewat huruf besar/kecil, spasi lebar-nol, atau "/"
- **Bukti:** `services/procurement_service.py:365-372` (exact match, hanya `strip`). `nh5` B05, `nh8` D19.
- **Hasil:** "INV-R4-777" 200, "inv-r4-777" 200, " INV-R4-777 " 400, "INV-R4-777​" 200, "INV/R4/777" 200 → **4 GR** atas satu
  invoice. Deteksi: **AI Auditor `duplicate_invoice` menangkap** (normalisasi `[^a-z0-9]`, `services/ai_audit/auditor.py:64-88`) →
  kontrol detektif bekerja, kontrol preventif tidak. Normalisasi yang sama sudah ada di `reconcile._norm_no`.
- **Perbaikan:** pakai normalisasi auditor di cek GR + index unik `(vendor_id, invoice_no_norm)`.

### R4-29 · Sedang · Void voucher yang sudah direkonsiliasi bank tidak dicegah
- **Bukti:** `services/_finance/journals.py:211-229` (`reverse_journal` tidak membaca `reconciled_at`). `nh6` V02, `nh8` D18.
- **Hasil:** void → 200, pembalik dibuat, JE asli tetap `reconciled_at` → rekon bank berikutnya punya mutasi tanpa pasangan.
  Kontrol yang benar: void di periode tertutup → pembalik bertanggal 2026-12-12 (periode berjalan); batal payment `paid` → 409.
- **Perbaikan:** tolak void bila `reconciled_at` terisi kecuali sesi rekon dibuka ulang.

### R4-30 · Sedang · Data master bisa dihapus padahal masih dipakai transaksi terbuka
- **Bukti:** `routers/master.py:261-278` (hanya COA berjurnal dijaga). `nh6` V03, `nh8` D20.
- **Hasil:** rekening bank dengan voucher pending dihapus → voucher tetap bisa di-approve (200), rekening hilang dari daftar akun;
  vendor dengan 2 AP belum lunas dihapus; item berstok 36 dihapus (masih muncul di saldo stok). Deteksi: `schema_diagnose` melihat
  `soft_deleted_target` (ap_ledgers.vendor_id 3, goods_receipts 9, purchase_orders 10) — manual.
- **Perbaikan:** guard ketergantungan per entitas (AP/PO terbuka, stok ≠ 0, voucher pending) → 409; gunakan status `inactive`.

### R4-31 · Tinggi · Karyawan yang dihapus tetap dibayar dalam payroll draft
- **Bukti:** `nh6` V04 — status "resigned" ditolak (nilai sah: active/leave/terminated), hapus karyawan → 200; approve & post payroll
  draft → 200, karyawan masih di siklus.
- **Perbaikan:** revalidasi baris karyawan (status/deleted_at) saat approve dan post.

### R4-32 · Tinggi · Restore menerima tulis lalu membuangnya; gagal di tengah mengosongkan koleksi
- **Bukti:** `services/backup_service.py:548-620` (`_restore_collection` = `delete_many` lalu insert; tanpa mode pemeliharaan).
  `nh3` T05.
- **Hasil:** 40 tulis voucher selama restore → 40 × 200, **0 tersisa**. Gagal pada `journal_entries.insert_many` → `BackupError`,
  `journal_entries` = 0 sementara koleksi lain terpulihkan; pre-backup dibuat (kontrol), restore ulang berhasil (920 JE).
- **Perbaikan:** mode pemeliharaan (middleware tolak tulis 503) selama restore; restore ke DB baru lalu ganti nama/alih koneksi;
  verifikasi jumlah per koleksi sebelum mengizinkan tulis.

### R4-33 · Tinggi · Backup harian tidak konsisten titik-waktu (fuzzy)
- **Bukti:** dump per koleksi berurutan (`services/backup_service.py`), MongoDB standalone tanpa oplog. `nh7_impor_backup.py` D02.
- **Hasil:** backup diperlambat 30 ms/koleksi sementara penulis membuat 12 GR tiap 0,3 dtk → arsip berisi 4 GR konsisten,
  **2 tidak konsisten** (run penuh terakhir: "GR✗·AP✓·JE✓·MV✗" dan "GR✗·AP✓·JE✗·MV✗" = hutang ada tanpa GR/stok), 6 belum ada. Tanpa perlambatan: semua konsisten (inkonklusif) →
  **DIPERSEMPIT**: terjadi bila ada tulis selama jendela backup (02:30 WIB, outlet umumnya tutup → O rendah).
- **RPO saat ini:** ≤ 24 jam (dump harian 02:30, retensi 14 hari, server yang sama = satu titik kegagalan).
- **Standar:** `mongodump --oplog` hanya untuk replica set https://www.mongodb.com/docs/database-tools/mongodump/ .
- **Perbaikan:** replica set 1 node + `mongodump --oplog` atau snapshot volume; salinan off-site; uji pulih bulanan dengan rekonsiliasi
  (pola D01).

### R4-34 · Tinggi · Ekspor Data Management terpotong 10.000 dokumen tanpa peringatan; impor "replace" menghapus sisanya
- **Bukti:** `routers/data_management.py:221` (batas keras), `328-401` (impor). `nh7` I02.
- **Hasil:** koleksi 10.050 notifikasi → ekspor 10.000 → impor `replace` → **50 hilang**. Roundtrip tipe data (journal_entries,
  inventory_movements, ap_ledgers, employees, audit_log) tanpa perubahan tipe (TERBANTAH untuk "drift tipe").
- **Perbaikan:** paging/stream + metadata `total`, `exported`, checksum; `replace` ditolak bila `exported < total`.

### R4-35 · Sedang · Impor cerdas gagal sebagian → invoice tanpa JE
- **Bukti:** `services/smart_import/records.py:264-285, 501-539`. `nh7` I01(c).
- **Hasil:** gagal di insert ke-3 dari 5 → 2 invoice tertulis, batch kembali `draft`, tanpa JE; retry → 3 dibuat + 2 dilewati (duplikat);
  JE pembukaan hanya 1.200.000 → **300.000 tanpa JE** (subledger > GL).
- **Perbaikan:** JE per dokumen idempoten, atau JE agregat dari seluruh dokumen batch (termasuk yang dilewati karena sudah ada dari batch sama).

### R4-36 · Sedang · Rollback impor setelah ada pembayaran merusak keselarasan subledger–GL
- **Bukti:** `services/smart_import/records.py:587-620`. `nh7` I01(d).
- **Hasil:** receipt 100.000 pada R4-RB-2 lalu rollback → JE pembukaan 500.000 dibalik penuh, R4-RB-1 dihapus, R4-RB-2 tetap
  (outstanding 200.000) tanpa JE → subledger ≠ GL.
- **Perbaikan:** tolak rollback bila ada dokumen turunan (receipt/CN), atau balik parsial per dokumen.

### R4-37 · Tinggi · Saldo awal AR tanpa `invoice_no` bisa diimpor dua kali
- **Bukti:** `services/smart_import/service.py:139-163` (sha hanya dibandingkan dengan batch `committed`). `nh7` I01(b).
- **Hasil:** dengan `invoice_no` → unggah ulang dipratinjau "duplikat" (kontrol). Tanpa `invoice_no` ×2 → **2 invoice 750.000 + 2 JE**.
- **Perbaikan:** kunci alami (pelanggan, tanggal, nominal) → peringatan + konfirmasi; sha dicek pada pratinjau batch mana pun.

### R4-38 · Rendah · Reservasi melebihi kapasitas / duplikat bila bersamaan
- **Bukti:** `services/_reservation/crud.py:30-88`. `nh1` K17, `nh1b` K25.
- **Hasil:** `max_pax=20`: 5 × 8 pax bersamaan → 5 × 200 (40 pax); berurutan → 200, 200, 400, 400 (kontrol bekerja berurutan);
  5 klik ganda nomor sama → 5 reservasi (berurutan ditolak).
- **Perbaikan:** penghitung slot `$inc` bersyarat; index unik `(outlet_id, phone, tanggal, jam)` untuk status aktif.

---
## 5. Detail eksperimen (hipotesis → setup → aksi → hasil → vonis)

Semua eksperimen memakai snapshot seed yang sama (outlet CFS = The Coffeeshop, RST = The Restaurant, tanggal uji 2026-12-11),
akun demo per peran dan sesi kedua akun yang sama (`admin2`, `finance2`, … = tab/perangkat kedua). "N×" = `asyncio.gather` N
permintaan. Output mentah: `nonhappy/out/<skrip>.json` (+ `.full.txt` untuk run penuh terakhir).

### 5.1 Konkurensi & klik ganda — `nh1_konkurensi.py` (K01–K19), `nh1b_konkurensi_lanjut.py` (K20–K27)

| ID | Hipotesis | Setup → aksi | Hasil teramati | Vonis |
|---|---|---|---|---|
| K01 | Nomor dokumen unik di bawah paralel & rollover bulan | 100 × `next_doc_no("JAE")`; seri ADJ dipaksa `reset_key` bulan lalu lalu 100 paralel; 20 voucher API paralel | 100/100 unik; rollover 1..100 tanpa celah/ganda; 20/20 `doc_no` unik | TERBANTAH (kontrol bekerja) |
| K02 | Dua approver berbeda menyetujui bersamaan → dobel langkah | PR & cuti: 2 approver eligible gather | 2 × 200, `chain_len` 1, audit `approve_step` 2; PO/payment/kasbon/adjustment dilewati (approver eligible < 2); voucher & fund transfer: approver kedua 403 | TERBUKTI (audit ganda) → R4-10 |
| K03 | Approve ∥ reject | adjustment stok, dua urutan; reimburse batal ∥ setuju | adjustment: 2 × 200, status `approved`, mutasi 1, JE 1, audit memuat `reject_step`; reimburse: 200 + 400 | TERBUKTI (adjustment) · kontrol bekerja (reimburse) → R4-10 |
| K04 | Void ∥ approve voucher → void hilang | voucher submitted 425.000; void (finance2) ∥ approve (admin), dua urutan | 2 × 200 kedua urutan; status `posted`, JE 425.000, pembalik 0 | TERBUKTI → R4-09 |
| K05 | Reimburse "Bayar" 2× → 2 voucher | reimburse 120.000 approved; 2 create voucher bersamaan; approve keduanya | 2 voucher, 2 JE, kas keluar 240.000; create ke-3 berurutan ditolak | TERBUKTI → R4-01 |
| K06 | E-29 lost update receipt parsial | invoice 1.000.000; 300.000 ∥ 700.000; varian simetris & latensi asimetris 50 ms | simetris: benar (outstanding 0). Asimetris: outstanding 700.000 `partial`; tagih sisa → total diterima 1.700.000 | TERBUKTI (bersyarat urutan) → R4-02 |
| K07 | E-10 CN approve N=5 | CN 100.000 atas invoice 1.000.000; 5 approve (admin/exec) | 200 ×3, 403 ×2; outstanding 700.000, credited 300.000, JE 1 | TERBUKTI → R4-03 |
| K08 | E-11 urgent purchase N=5 | UP 50.000 via kas kecil CFS; 5 approve (finance/finance2) | 5 × 200; 5 baris kas kecil; JE 1; saldo turun 250.000 | TERBUKTI → R4-04 |
| K09 | E-45 kas kecil overdraw | saldo RST 945.741; 5 × pembelian 378.296 | 5 × 200; saldo −945.739 | TERBUKTI → R4-05 |
| K10 | E-14 redeem voucher N=10 | 1 voucher 50.000; 10 redeem dua sesi admin | 10 × 200; audit 10; JE 1 | TERBUKTI → R4-06 |
| K11 | Tukar poin reward N=5 | pelanggan 336 poin, reward 300 | 1 sukses, 4 "Insufficient points"; poin akhir 36 | TERBANTAH (kontrol) |
| K12 | E-13 SC hitung N=5 | SC RST 2026-07 dihapus; 5 × calculate | 5 dokumen, `doc_no` sama | TERBUKTI → R4-07 |
| K13 | E-25 payroll ALL ∥ CFS; pindah outlet | 2026-12 dihapus; gather ALL & CFS; 2026-08: payroll CFS → pindah karyawan ke RST → payroll RST | 2 siklus (25 & 5 karyawan), 5 ganda, take-home 15.990.000; karyawan pindah ada di 2 siklus (4.800.000) | TERBUKTI → R4-08 |
| K14 | GR parsial dua user → over-receipt | PO 10; GR 6 ∥ GR 6 | 200 + 400 "Over-receipt … sisa 4"; AP 1 | TERBANTAH (`stock_lock`) |
| K15 | Opname submit ×3 | sesi opname 3 baris | 1 × 200, 2 × 400; mutasi 3, JE 1 | TERBANTAH |
| K16 | Transfer send/receive ×3 | transfer CFS→RST | send 1 OK/2 × 400; receive 1 OK/2 × 400 | TERBANTAH |
| K17 | Reservasi kapasitas & klik ganda | default `max_pax` 100: 10 × 8 pax; nomor sama 5× | 10 × 200 (80 pax, inkonklusif karena batas 100); 5 reservasi nomor sama | DIPERSEMPIT (lihat K25) → R4-38 |
| K18 | Commit impor ×3 | batch impor siap commit | 1 × 200, 2 × 400 "Batch sedang/sudah diproses" | TERBANTAH |
| K19 | Validasi daily sales ×5 | draft daily sales | 1 × 200, 4 × 409; JE 1 | TERBANTAH |
| K20 | Klik ganda user sama (dua tab) | PO, payment, mark-paid ×5, adjustment, kasbon | PO 2 × 200 (audit 2); payment 2 × 200 (audit 2); mark-paid 1 OK + 4 × 409, JE 1; adjustment 2 × 200 → `awaiting_approval`, audit 4; kasbon 2 × 200, JE 1 | TERBUKTI (audit/rantai) + kontrol mark-paid → R4-10 |
| K21 | Payment run post ×3 | run 2 payment confirmed | 1 × 200, 2 × 409; JE 1 | TERBANTAH |
| K22 | Receipt ∥ write-off | tanpa mapping lalu dengan `bad_debt_expense` dipetakan; dua urutan; latensi; write-off ×3; receipt penuh ×2 | tanpa mapping: write-off tanpa JE (0 JE). Dengan mapping: 2 × 200, JE receipt 1.000.000 + write-off 1.000.000 atas 1.000.000; write-off ×3 → 3 × 200 (JE 1); receipt penuh ×2 → 200 + 409 | TERBUKTI → R4-15, R4-16 |
| K23 | Tambah poin struk sama ×5 | `order_ref` sama | 1 × 200, 4 × 409 | TERBANTAH |
| K24 | SC ganda → posting ganda | SC CFS 2026-12 dihapus; 5 × calculate; approve+post 2 dokumen | 5 dokumen `SC-2026-12-CFS`; 2 JE (8.808.000), 2 ledger L&B | TERBUKTI → R4-07 |
| K25 | Kapasitas reservasi | `max_pax` 20; 5 × 8 pax bersamaan; 4 × 8 berurutan | bersamaan 5 × 200 = 40 pax; berurutan 200, 200, 400, 400 | TERBUKTI → R4-38 |
| K26 | File impor sama 2× | sampel Moka; outlet "The Lounge" tak terpetakan | 2 commit 200 tetapi 0 transaksi (inkonklusif); unggah ke-3 setelah commit → 400 "File yang sama sudah diimpor" | DIPERSEMPIT (dedup sha bekerja setelah commit) |
| K27 | Payroll approve/post ×3 | pembuat approve; admin approve ×3; post ×3 | pembuat → 400 SoD; approve 1 OK + 2 × 409; post 1 OK + 2 × 409; JE 1 | TERBANTAH |

### 5.2 Retry & redelivery — `nh2_retry.py`

| ID | Hipotesis | Setup → aksi | Hasil | Vonis |
|---|---|---|---|---|
| W01 | Pesan WA yang dikirim ulang provider diproses sekali | webhook WA (secret uji acak), payload sama 3× berurutan & 5× bersamaan; token salah | berurutan: `handled` 1,0,0, `_process` 1, 1 balasan; bersamaan 1 × 200 + 4 × 409 (DuplicateKeyError index unik); token salah 403 | TERBANTAH (kontrol) |
| W02 | "SETUJUI 1" ganda + redelivery | usulan aksi AI voucher; 2 balasan + 1 kiriman ulang | aksi `done`, 1 voucher; 200, 200, 409 | TERBANTAH (CAS `agent/actions.py:116`) |
| W03 | Telegram `/digest` dikirim ulang | 3 berurutan, 3 bersamaan; secret env kosong | 3 digest + 3 digest | TERBUKTI → R4-19 |
| W04 | `Idempotency-Key` melindungi retry | header sama, 2 permintaan berurutan per endpoint | voucher 2/2 JE; receipt 2 (600.000); kas kecil 2; GR + invoice_no → 400; GR tanpa invoice_no 2; UP 2; reservasi → 400 | TERBUKTI → R4-18 |

### 5.3 Gagal di tengah alur — `nh3_tengah.py`

| ID | Hipotesis | Setup → aksi | Hasil | Vonis |
|---|---|---|---|---|
| T01 | GR crash meninggalkan sebagian | `fault(ap_ledgers.insert_one)` mode raise lalu cancel | raise: kompensasi penuh, retry OK. cancel: GR + mutasi + JE 80.000, AP 0, PO `approved`, stok +10; retry 400 dup invoice; `stock_locks` dilepas | TERBUKTI (crash) / TERBANTAH (exception) → R4-13 |
| T02 | Payment run gagal tengah | 3 payment; gagal update `paid` ke-2 | [paid, approved, approved], JE 603.000; retry 409; batal + run baru → bank 1.006.000 | TERBUKTI → R4-11 |
| T03 | Payroll post gagal tengah | 2026-12 ALL, 4 baris kasbon; gagal settle ke-2 | status `approved`, JE 105.013.000, 1 cicilan lunas; retry 400; batal + ulang → 2 JE 105.013.000 | TERBUKTI → R4-12 |
| T04 | Validasi daily sales mati setelah JE | cancel di `daily_sales.update_one` | `validating`; retry segera 409; setelah stale 6 menit 200; JE 1 | TERBANTAH (reclaim stale) |
| T05 | Restore gagal tengah & tulis selama restore | arsip 734.128 B/145 koleksi/7.808 dok; gagal `journal_entries.insert_many`; 40 tulis voucher selama restore | `BackupError`, JE 0 sementara lainnya pulih, pre-backup dibuat; restore ulang OK (920 JE, 62,7 dtk mongomock); 40 × 200 → 0 tersisa | TERBUKTI → R4-32 |
| T06 | Retensi gagal saat hapus | 250 kandidat audit_log; gagal `delete_many` | arsip 100/sumber 250 → rerun 0/250; 2 run bersamaan aman | TERBANTAH (kontrol) |
| T07 | Write-off/receipt gagal di JE/dokumen | fault JE write-off; fault insert receipt | write-off 200, `written_off`, JE 0; receipt 500, JE 1, receipt 0, outstanding 300.000 | TERBUKTI → R4-16, R4-14 |

### 5.4 Scheduler & job — `nh4_scheduler.py`

| ID | Hipotesis | Setup → aksi | Hasil | Vonis |
|---|---|---|---|---|
| S01 | Kunci tick mencegah run ganda | (a) 2 "replika" tick sama; (b) manual + terjadwal; (c) tulis kunci gagal; (d) jam replika +61 dtk | 1 · 2 · 2 · 2; `add_job` tanpa `max_instances` (default 1/proses) | DIPERSEMPIT: (a) kontrol, (b–d) TERBUKTI → R4-20 |
| S02 | Recurring journal ×3 bersamaan | 1 jadwal bulanan tertinggal 3 bulan | 3 JE (1 Okt, 1 Nov, 1 Des), tanpa duplikat; `next_run_date` 2027-01-01 | TERBANTAH (CAS) |
| S03 | Penyusutan idempoten & fail-closed | aset seed tanpa COA ×3; aset lengkap ×3 periode 2027-02; periode tertutup | 3 entri, 0 JE (×2 varian); tertutup → 200, `je_id` None, akumulasi bertambah | TERBUKTI → R4-17 |
| S04 | Laporan terjadwal & otomasi AI ×2 | dispatch ×2; tick otomasi ×2 | laporan 2 kiriman; otomasi 1 | TERBUKTI (laporan) / TERBANTAH (otomasi) → R4-20 |
| S05 | Publikasi CMS ×2 | publish terjadwal 2× | 1 terbit, run ke-2 0 | TERBANTAH |

### 5.5 Batas nilai, waktu & identitas — `nh5_batas.py`

| ID | Hipotesis | Setup → aksi | Hasil | Vonis |
|---|---|---|---|---|
| B01 | Tanggal default & batas periode WIB | time_machine 1 Des 00:30 WIB & 30 Nov 23:30 WIB; periode 2026-11 ditutup; periode 2026-07 tak ada; tanggal tak valid | 00:30 WIB → voucher 2026-11-30, JE periode 2026-11, `BBK-2612-0010`; tutup → 409; 2026-07 dibuat `open`; "2026-02-29"/"2026-13-01"/"30/11/2026" → 400; 2028-02-29 → 400 "terlalu jauh"; kas kecil tanpa tanggal → 400 | TERBUKTI → R4-22, R4-23 |
| B02 | Kalender (akhir bulan, kabisat) | `next_after`, `derive_period` | 31 Jan 2028 → 29 Feb 2028; 29 Feb (tahunan) → 28 Feb 2029; 30 Nov (kuartalan) → 28 Feb 2027; `derive_period("2026-11-30T17:30:00Z")` → 2026-11 (prefix string) | TERBANTAH (kalender benar); catatan: periode dari prefix UTC (R6) |
| B03 | Angka ekstrem | 0/negatif/NaN/Infinity/1e309/1e15/"1.500.000"/"abc"/0,004/null/true pada voucher, qty invoice, kas kecil, payment | voucher: semua 400 kecuali 1e15 (diterima), "150000" (150.000), true (1,0); invoice qty −1 (−100.000), 0, 1e12 (1e17) diterima; kas kecil & payment 400; tidak ada 500 | TERBUKTI (qty AR) → R4-24 |
| B04 | Pajak & pembulatan | PPN 1 jt; 3 × 33.333; PPh 23/4(2) berbagai `wh_rate`; alokasi SC | PPN 120.000 (11/12 → 110.000); 11.999,88; `wh_rate` 1 → 100%; alokasi SC = distributable (selisih 0) | TERBUKTI → R4-25, R4-26 |
| B05 | Lebih bayar, identitas, satuan | receipt 300.001 atas 300.000; CN 999.999; 4 format telepon; 5 varian no. invoice vendor; PO "g" untuk item "kg" | 400; 400; 1 pelanggan (+6281234567001); 4 GR atas 1 invoice; stok +2000 kg, biaya 50 | TERBUKTI (invoice, satuan) / kontrol (lebih bayar, telepon) → R4-27, R4-28 |
| B06 | Jam mundur melewati bulan | setelah B01: JAE `reset_key` 202611 nilai 2; posting di Desember | 15/15 → 409; nomor Desember terpakai s/d 919 → ±917 posting gagal | TERBUKTI → R4-21 |

### 5.6 Pembalikan & penghapusan berantai — `nh6_balik.py`

| ID | Hipotesis | Setup → aksi | Hasil | Vonis |
|---|---|---|---|---|
| V01 | CN setelah write-off | receipt 400.000, write-off sisa, buat CN | CN → 400 "written_off tidak bisa dibuatkan credit note"; JE write-off 600.000 | TERBANTAH (kontrol) |
| V02 | Void setelah rekonsiliasi; void periode tutup; batal payment paid | `reconciled_at` diisi seperti `_bank_recon/session.py:203` | void 200, pembalik dibuat, JE asli tetap reconciled; periode tutup → pembalik 2026-12-12; batal paid → 409 | TERBUKTI (rekon) / kontrol (2 lainnya) → R4-29 |
| V03 | Hapus master beranak | rekening + voucher pending; vendor + 2 AP; item stok 36; karyawan | semua 200; voucher di rekening terhapus masih bisa di-approve; item masih di saldo stok | TERBUKTI → R4-30 |
| V04 | Karyawan dihapus saat payroll draft | draft 2026-12 RST; status "resigned" → 400; hapus | approve & post 200; karyawan tetap di payroll | TERBUKTI → R4-31 |
| V05 | Otomasi milik user terhapus | hapus user pembuat otomasi; jalankan | run `error`, otomasi dinonaktifkan | TERBANTAH (`automations.py:290-296`) |

### 5.7 Impor & backup — `nh7_impor_backup.py`

| ID | Hipotesis | Setup → aksi | Hasil | Vonis |
|---|---|---|---|---|
| I01 | Impor cerdas saldo awal AR aman diulang/gagal/rollback | (a) dengan `invoice_no` ×2; (b) tanpa `invoice_no` ×2; (c) gagal insert ke-3/5 lalu retry; (d) rollback setelah receipt 100.000; (e) nilai salah tipe | (a) pratinjau "duplikat"; (b) 2 invoice 750.000, masing-masing commit membuat JE saldo awal; (c) 2 tertulis tanpa JE, retry 3 + 2 dilewati, JE 1.200.000 (300.000 tanpa JE); (d) JE 500.000 dibalik penuh, sisa 200.000 tanpa JE; (e) semua "galat" (pesan "sisa ≤ 0" menyesatkan) | TERBUKTI (b,c,d) / kontrol (a,e) → R4-35..37 |
| I02 | Ekspor/impor Data Management lossless | roundtrip 5 koleksi; koleksi 10.050 dokumen + `replace` | 0 field berubah tipe; ekspor 10.000, 50 hilang setelah replace | TERBANTAH (tipe) / TERBUKTI (pemotongan) → R4-34 |
| D01 | Backup BSON lossless + drill rekonsiliasi | 144 koleksi, 17.526 dok, arsip 814.985 B (backup 0,65 dtk, restore 0,48 dtk) → restore ke `audit_nonhappy_restore` | 0 selisih jumlah; 916 JE, 0 tak seimbang; AP GL = subledger = 124.220.874; nilai mutasi stok 169.300.920 identik; rekon AR 2026-12 closing 186.518.000 | TERBANTAH (kontrol) |
| D02 | Backup saat ada tulis = fuzzy | dump diperlambat 30 ms/koleksi; 12 GR tiap 0,3 dtk | 4 konsisten, 2 tidak konsisten (GR✗·AP✓·JE✓·MV✗; GR✗·AP✓·JE✗·MV✗), 6 belum ada; tanpa perlambatan: semua konsisten | TERBUKTI bersyarat → R4-33 |

---

## 6. Pembanding `yield_ops=False` — `nh9_noyield.py`

Fungsi eksperimen yang **sama persis** (diambil dari `nh1_konkurensi.py`), DB mock tanpa penyerahan kendali:

| Kasus | `yield_ops=True` (seperti produksi) | `yield_ops=False` (seperti mock biasa) |
|---|---|---|
| K05 reimburse bayar 2× | 2 voucher, kas keluar 240.000 | 200 + 409, 1 voucher, 120.000 |
| K07 CN approve ×5 | outstanding 700.000 (3 × potong) | 1 OK, 2 × 403, 2 × 400; outstanding 900.000 |
| K08 urgent purchase ×5 | 5 baris kas kecil | 1 OK, 4 × 400; 1 baris |
| K09 kas kecil 5 × 40% | saldo −945.739 | 2 OK, 3 × 400; saldo 189.149 |
| K10 redeem voucher ×10 | 10 × 200 | 1 × 200, 9 × 400 |
| K12 hitung SC ×5 | 5 dokumen | 5 × 200, 1 dokumen |

**Vonis:** 6/6 race hilang tanpa yield. Tes yang memakai `mongomock` biasa (mis. `backend/tests/*` — hanya 3 berkas memakai
`asyncio.gather`) **tidak mungkin** menemukan kelas cacat A1. Rekomendasi proses: fixture tes `yield_ops` + pola "N permintaan
bersamaan harus menghasilkan tepat 1 efek" untuk setiap endpoint yang mengubah uang/stok/status.

---

## 7. Deteksi — apakah pemeriksa bawaan menangkap kerusakan? (`nh8_deteksi.py`)

Setup: satu DB, pemeriksa dijalankan **sebelum** kerusakan (baseline), lalu 20 kerusakan dibuat lewat jalur asli (API/fungsi produsen,
injeksi kegagalan seperti di atas), lalu pemeriksa dijalankan lagi. Pemeriksa: `_anomaly.batch.scan_all` (30 hari), AI Auditor
non-LLM `ai_audit.auditor.run(days=400)`, `reconcile.inventory_vs_gl/petty_cash/transfers/three_way`, `_ar.reconciliation_report`,
checklist tutup buku `close.checklist` (2026-09 & 2026-12, `use_ai=False`), `backend/scripts/schema_diagnose.py` (`collect`), dan
pembanding auditor: subledger AR/AP vs GL.

**Baseline (sebelum kerusakan) sudah bising:** 3-way match 39/39 "selisih"; persediaan vs GL 7/7 "selisih" (CFS kartu stok
10.411.267 vs GL −158.769.000); kas kecil CFS & RST "selisih" (15 transaksi tanpa jurnal, GL 0); checklist 2026-12 belum siap tutup;
AI Auditor 31 temuan; anomaly scan 50 event.

| Kerusakan (nilai) | Pemeriksa yang berubah | Tertangkap? |
|---|---|---|
| D01 reimburse 2× (240.000 vs 120.000) | — | Tidak |
| D02 AR lost update (sisa palsu 700.000) | subledger−GL AR (buatan auditor) | Tidak oleh bawaan |
| D03 CN 5× (outstanding 500.000 vs 900.000) | subledger−GL AR | Tidak oleh bawaan |
| D04 urgent 5× (5 baris, 1 JE) | rekon kas kecil CFS: buku 1.913.866→1.472.524, GL 0→−50.000 — **sudah "selisih" sebelumnya** | Tidak terbedakan |
| D05 kas kecil −945.739 | rekon kas kecil RST: buku **+567.445** (balance_after basi), GL −1.891.480 — sudah "selisih" | Tidak (angka menyesatkan) |
| D06 payroll ALL+CFS 2026-09 (JE 105.013.000 + 21.002.600) | checklist 2026-09: payroll `warning → beres`; fluktuasi "5410 Salary Expense +114.000.000" (periode lalu 0) | Tidak (malah tampak beres) |
| D07 SC ganda (3 dok, 2 JE 4.404.000) | `schema_diagnose.duplicate_keys.service_charge_periods.doc_no` 1 grup/3 dok | **Ya** (skrip manual) |
| D08 GR tanpa AP (80.000) | 3-way "GR belum punya hutang/invoice"; checklist GRNI 12→13 (+80.000, info); AP GL−subledger 80.000 | **Ya** (sebagai GRNI biasa) |
| D09 payment run ganda (1.006.000 vs 603.000) | — | Tidak |
| D10 payroll JE ganda 2026-12 (2 × 105.013.000) | checklist 2026-12 payroll 7→1 "belum diposting" (siklus batal) | Tidak |
| D11 write-off tanpa JE (650.000) | subledger−GL AR | Tidak oleh bawaan |
| D12 receipt tanpa dokumen (200.000) | rekon AR bawaan: receipts 2026-12 = 2.000.000 (kurang 200.000) — tanpa pembanding | Tidak |
| D13 penyusutan periode tertutup tanpa JE | checklist "penyusutan belum dijalankan" — **selalu**, juga sebelum kerusakan | Tidak (alarm palsu permanen) |
| D14 receipt + write-off (2 × 1.000.000) | subledger−GL AR | Tidak oleh bawaan |
| D15 GR 2000 "g" untuk kg | persediaan CFS 10.411.267→8.505.911 — sudah "selisih" | Tidak terbedakan |
| D16 voucher retry 2× | — | Tidak |
| D17 voucher redeem 10× | — | Tidak |
| D18 void voucher terekonsiliasi | — (reversal_near_close hanya 3 hari terakhir bulan) | Tidak |
| D19 invoice vendor "INV-R4-D19"/"inv-r4-d19" | AI Auditor `duplicate_invoice` (severe) — 1 event baru | **Ya** |
| D20 vendor dengan 2 AP dihapus | `schema_diagnose` orphans: `ap_ledgers.vendor_id` 3, `goods_receipts.vendor_id` 9, `purchase_orders.vendor_id` 10 (target terhapus) | **Ya** (tidak langsung, manual) |

**Ringkas:** 3 tertangkap spesifik + 1 tidak langsung dari 20; `scan_all` 0 event baru; AI Auditor +1 (D19). Selisih bersih AR
subledger vs GL = **+650.000** padahal kesalahan kotor = +700.000 (D02) − 400.000 (D03) − 650.000 (D11) + 1.000.000 (D14) = 2.750.000
nilai absolut — **saling meniadakan**. AP subledger vs GL = −80.000 (D08). Tidak ada pemeriksaan bawaan yang membandingkan subledger
dengan akun kontrol GL.

**Kontrol deteksi ideal (invarian harian, murah):** (1) Σ outstanding AR = saldo GL `ar_receivable`, Σ balance AP = GL
`accounts_payable`, per outlet; (2) tepat 1 JE aktif per dokumen final (voucher, receipt, write-off, payroll, SC, penyusutan) dan
0 JE untuk dokumen batal; (3) saldo kas kecil ≥ 0 dari Σ transaksi; (4) `credited_amount` = Σ CN posted; (5) audit `redeem` ≤ 1 per
voucher; (6) kunci kembar `schema_diagnose.duplicate_keys` dijadwalkan; (7) baseline "0 selisih" — bersihkan data lama agar alarm baru
terlihat. Jalankan sebagai job `data_invariants` dengan hasil ke Anomaly Feed (`services/_anomaly/`).

---

## 8. RPO/RTO & pemulihan

- **RPO saat ini ≤ 24 jam** (mongodump harian 02:30 WIB, retensi 14 hari, di server yang sama → kebakaran/rusak disk = kehilangan
  semua salinan). Dump per koleksi tanpa `--oplog` → **tidak konsisten titik-waktu** bila ada tulis (D02).
- **Restore** tidak memblokir tulis (T05: 40 tulis "berhasil" lalu hilang) dan gagal di tengah meninggalkan koleksi kosong sampai
  restore diulang (pre-backup tersedia = kontrol baik).
- **Drill pulih bekerja** (D01: lossless, rekonsiliasi identik) — jadikan rutinitas bulanan dengan skrip D01 sebagai acuan.
- **Ideal:** MongoDB replica set (bahkan 1 node) → transaksi multi-dokumen (menyelesaikan akar A2), `mongodump --oplog`/snapshot
  konsisten, retryable writes https://www.mongodb.com/docs/manual/core/retryable-writes/ ; salinan off-site terenkripsi; target RPO ≤ 15
  menit (oplog/PITR) dan RTO terukur di perangkat produksi (angka mongomock bukan RTO).

---

## 9. Kontrol yang bekerja (hipotesis TERBANTAH — pertahankan & jadikan pola)

| Kontrol | Bukti eksperimen | Lokasi |
|---|---|---|
| Nomor dokumen atomik (`$inc`, rollover) + index unik `doc_no` | K01, B06 (mencegah kembar) | `utils/number_series.py:20-48`, `core/db.py:212-217` |
| GR `stock_lock` + cek over-receipt | K14 | `services/procurement_service.py` |
| Kompensasi GR saat exception | T01 raise | `procurement_service.py:375-592` |
| Opname, transfer, commit impor, validasi daily sales (+ reclaim stale 300 dtk) | K15, K16, K18, K19, T04 | `outlet_service.py:265-318`, `smart_import/service.py:471-500` |
| Payment mark-paid (FIN-08 klaim) | K20 | `payment_service.py:325-350` |
| Payment run post, payroll approve/post, SC approve/post (CAS) | K21, K27, K24 | `_finance/payment_runs.py`, `_hr_payroll/cycle.py:251-271`, `_hr/service_charge.py:195-251` |
| Reward redeem & tambah poin (unik referensi) | K11, K23 | `reward_service`, loyalty |
| Receipt AR penuh ×2 (klaim `$inc` bersyarat) | K22 | `_ar/receipt.py:63-66` |
| Dedup webhook WA + index unik; aksi AI CAS | W01, W02 | `wa_bot/service.py:147-155`, `agent/actions.py:116` |
| Recurring journal CAS; otomasi AI klaim; CMS publish | S02, S04, S05 | `recurring_journal_service.py:181-212`, `ai/automations.py:330-345` |
| Tick scheduler 2 replika jam sama | S01(a) | `_scheduler/_state.py:76-114` |
| Retensi crash-safe (arsip dulu, idempoten) | T06 | `archival_service.py:109-155` |
| Period lock 409; pembalik di periode berjalan | B01, V02 | `_finance/journals.py` |
| CN setelah write-off ditolak; batal payment paid ditolak; otomasi user terhapus dinonaktifkan | V01, V02, V05 | `credit_note_service`, `payment_service`, `automations.py:290-296` |
| Lebih bayar AR & CN melebihi sisa ditolak; telepon dinormalisasi | B05 | `_ar/receipt.py`, `credit_note_service` |
| Validasi angka voucher/kas kecil/payment (tanpa 500) | B03 | `cash_bank_service.py`, `outlet_service.py` |
| Dedup impor (invoice_no, sha setelah commit) | I01(a), K26 | `smart_import/service.py:139-163` |
| Backup BSON lossless; roundtrip tipe DM | D01, I02 | `backup_service.py` |

Total hipotesis TERBANTAH: **25** (K01, K11, K14, K15, K16, K18, K19, K21, K23, K27, W01, W02, T04, T06, S02, S05, B02, V01, V05, D01,
serta sub-kasus I02-tipe, S01(a), S04-otomasi, T01-raise, B05-lebih bayar/telepon).

---

## 10. Status hipotesis E-xx

| E | Hipotesis | Status | Eksperimen | R4 |
|---|---|---|---|---|
| E-10 | CN approve ganda mengurangi piutang berkali-kali | **TERBUKTI** (N=5: 3 × potong; nh9: tersembunyi tanpa yield) | K07, D03 | R4-03 |
| E-11 | Urgent purchase approve ganda → kas kecil ganda | **TERBUKTI** (5 baris) | K08, D04 | R4-04 |
| E-13 | SC dihitung ganda | **TERBUKTI** + diperluas: dua dokumen bisa **diposting** (2 JE, 2 ledger L&B) | K12, K24, D07 | R4-07 |
| E-14 | Voucher diskon redeem ganda | **TERBUKTI** (N=10: 10 × 200) | K10, D17 | R4-06 |
| E-18 | Periode tak terdaftar dibuat `open` otomatis | **TERBUKTI** | B01 | R4-23 |
| E-25 | Payroll ALL ∥ outlet / pindah outlet → gaji ganda | **TERBUKTI** + diperluas: keduanya bisa approve & post | K13, D06 | R4-08 |
| E-29 | Lost update receipt AR parsial | **TERBUKTI bersyarat** (perlu latensi asimetris; simetris aman) → DIPERSEMPIT | K06, D02 | R4-02 |
| E-45 | Kas kecil overdraw | **TERBUKTI** (−945.739) + rekon membaca saldo basi | K09, D05 | R4-05 |

---

## 11. Rencana perbaikan berurutan (dampak terbesar per usaha)

1. **Minggu ini (fail-closed & data):** R4-16/R4-17 hapus `except` penelan pada write-off & penyusutan; validasi akun di awal; perbaiki
   `close.py:87`; isi akun 40 aset; job invarian subledger=GL & 1-JE-per-dokumen (§7) ke Anomaly Feed.
2. **Pola klaim (A1) — satu helper:** `core/claims.py: claim(coll, id, from_status, to_status)` → pakai di CN approve, voucher
   approve/void/reject, urgent purchase approve, redeem voucher, reimburse pay, write-off, rantai persetujuan (`_approval/runtime.py`)
   + field `version`. Tes `yield_ops=True` N=5 per endpoint.
3. **Kunci unik yang hilang:** `cash_vouchers(source.type, source.id)` aktif; `petty_cash_transactions(ref_type, ref_id)`;
   `service_charge_periods(period, outlet_id)` aktif + `doc_no`; `depreciation_entries(asset_id, period)`; `(vendor_id,
   invoice_no_norm)`; kunci periode payroll; `telegram_updates.update_id`.
4. **Idempotency-Key** middleware (R4-18) + frontend mengirim kunci per aksi.
5. **Atomisitas (A2):** pindahkan MongoDB ke replica set 1 node → transaksi untuk GR, payment run, payroll post, receipt; sementara
   itu `cancel` wajib membalik JE dan job pemulih untuk status `posting` basi.
6. **Waktu & nilai:** `business_today()` WIB untuk semua default; reset nomor seri monoton; validasi qty/satuan/`wh_rate`; DPP nilai lain.
7. **Backup/restore/impor:** mode pemeliharaan saat restore; `--oplog`/snapshot + off-site; ekspor DM berhalaman; guard rollback impor.
8. **Proses:** checklist review "dua permintaan bersamaan / proses mati di baris ini / retry"; tes kontrak produsen→konsumen untuk
   checklist & rekonsiliasi; masukkan skenario nh1/nh3/nh8 sebagai tes regresi berlabel (tanpa jaringan → bisa masuk CI).

---

## 12. Cara mengulang

Prasyarat: venv audit di `KERJA/../venv` (Python + `mongomock_motor`, `time_machine` di `KERJA/r6/hyp`), harness `KERJA/harness/boot.py`,
repo di `e89753d`. Tidak butuh MongoDB/jaringan. Setiap skrip membuat DB in-memory `audit_nonhappy` dan membuangnya di akhir.

```bash
KERJA=KERJA
cd $KERJA/nonhappy
git -C /home/user/ERPFNB rev-parse --short HEAD          # harus e89753d
PY=../../venv/bin/python

# satu kelompok (stdout = log JSON aplikasi; baris hasil berawalan [nama_skrip])
AUDIT_WORKDIR=$PWD/work_k  timeout 1500 $PY nh1_konkurensi.py        2> out/nh1.err  | grep '^\[nh1'
AUDIT_WORKDIR=$PWD/work_k2 timeout 1500 $PY nh1b_konkurensi_lanjut.py 2> out/nh1b.err | grep '^\[nh1b'
AUDIT_WORKDIR=$PWD/work_r  timeout 1500 $PY nh2_retry.py             2> out/nh2.err  | grep '^\[nh2'
AUDIT_WORKDIR=$PWD/work_t  timeout 1500 $PY nh3_tengah.py            2> out/nh3.err  | grep '^\[nh3'
AUDIT_WORKDIR=$PWD/work_s  timeout 1500 $PY nh4_scheduler.py         2> out/nh4.err  | grep '^\[nh4'
AUDIT_WORKDIR=$PWD/work_b  timeout 1500 $PY nh5_batas.py             2> out/nh5.err  | grep '^\[nh5'
AUDIT_WORKDIR=$PWD/work_v  timeout 1500 $PY nh6_balik.py             2> out/nh6.err  | grep '^\[nh6'
AUDIT_WORKDIR=$PWD/work_i  timeout 1500 $PY nh7_impor_backup.py      2> out/nh7.err  | grep '^\[nh7'   # ±8 menit, jalankan sendirian
AUDIT_WORKDIR=$PWD/work_d  timeout 1500 $PY nh8_deteksi.py           2> out/nh8.err  | grep '^\[nh8'
AUDIT_WORKDIR=$PWD/work_ny timeout 1500 $PY nh9_noyield.py           2> out/nh9.err  | grep '^\[nh9'

# hanya sebagian eksperimen (PERINGATAN: Rec.dump menimpa out/<skrip>.json → JSON jadi parsial)
ONLY=K05,K07 AUDIT_WORKDIR=$PWD/work_k $PY nh1_konkurensi.py 2>/dev/null | grep '^\[nh1'
ONLY=D01,D19 AUDIT_WORKDIR=$PWD/work_d $PY nh8_deteksi.py   2>/dev/null | grep '^\[nh8'

# ulang penuh skrip yang JSON-nya pernah parsial (nh1b, nh2, nh4, nh5 paralel; nh7 sendirian)
./rerun_all.sh && cat out/rerun_status.txt

# tabel FMEA (RPN dihitung dari S/O/D)
python3 fmea_table.py > out/fmea_table.md
```

Hasil per skrip: `out/nh*.json` (hipotesis + angka per eksperimen), `out/nh8_schema_diagnose_{sebelum,sesudah}.md`. Catatan
determinisme: race bergantung urutan penjadwalan asyncio dan sudah stabil pada beberapa run; D02 (fuzzy backup) dan K06 (latensi)
memakai injeksi penundaan supaya dapat diulang; jalankan nh7 tanpa beban CPU lain.

---

## 13. Rujukan

- MongoDB `findOneAndUpdate` (compare-and-set): https://www.mongodb.com/docs/manual/reference/method/db.collection.findOneAndUpdate/
- MongoDB unique & partial index: https://www.mongodb.com/docs/manual/core/index-unique/ · https://www.mongodb.com/docs/manual/core/index-partial/
- MongoDB transactions (butuh replica set/sharded): https://www.mongodb.com/docs/manual/core/transactions/
- MongoDB retryable writes: https://www.mongodb.com/docs/manual/core/retryable-writes/
- `mongodump --oplog` (titik-waktu, replica set): https://www.mongodb.com/docs/database-tools/mongodump/
- IETF Idempotency-Key header (Internet-Draft, httpapi WG): https://datatracker.ietf.org/doc/draft-ietf-httpapi-idempotency-key-header/
- Stripe Idempotent requests: https://docs.stripe.com/api/idempotent_requests
- Transactional outbox: https://microservices.io/patterns/data/transactional-outbox.html
- Optimistic Offline Lock (Fowler): https://martinfowler.com/eaaCatalog/optimisticOfflineLock.html
- Meta WhatsApp Cloud API webhooks (retry dapat menghasilkan notifikasi duplikat): https://developers.facebook.com/docs/whatsapp/cloud-api/webhooks
- Telegram Bot API `setWebhook`/`secret_token`/`update_id`: https://core.telegram.org/bots/api#setwebhook (tidak dapat diambil dari
  sesi ini karena pembatasan jaringan; isi dikutip dari ringkasan pencarian → DG untuk detail jadwal retry)
- APScheduler user guide (`max_instances`, `coalesce`): https://apscheduler.readthedocs.io/en/3.x/userguide.html
- PMK 131/2024 (PPN 12% × DPP 11/12): https://www.pajak.go.id/id/node/113453
- IAS 16 / PSAK 16 (penyusutan): https://www.ifrs.org/issued-standards/list-of-standards/ias-16-property-plant-and-equipment/
- IFRS 9 / PSAK 71 (write-off): https://www.ifrs.org/issued-standards/list-of-standards/ifrs-9-financial-instruments/
- Praktik pembalikan: koreksi lewat jurnal balik bertanggal periode berjalan, dokumen asli tidak dihapus (sudah diterapkan, V02).
