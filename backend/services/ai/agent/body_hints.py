"""Petunjuk isi body untuk aksi tulis yang menerima `dict` tanpa skema Pydantic.

Kunci: "METHOD /api/path" persis seperti route. Untuk endpoint yang tidak tercantum di sini, katalog membuat
petunjuk otomatis dari field yang dibaca endpoint & service-nya (`catalog._auto_hint`). Tambahkan entri di sini bila
sebuah aksi sering gagal karena isinya kurang jelas.
"""

BODY_HINTS: dict[str, str] = {
    # ---- Procurement ----
    "POST /api/procurement/prs": (
        '{"outlet_id": "<id toko>", "request_date": "YYYY-MM-DD", "needed_by": "YYYY-MM-DD", "notes": "",'
        ' "lines": [{"item_id": "<id item>", "item_name": "", "qty": 1, "unit": "kg", "notes": ""}]}'),
    "POST /api/procurement/pos": (
        '{"vendor_id": "<id vendor>", "outlet_id": "<id toko tujuan>", "order_date": "YYYY-MM-DD",'
        ' "expected_delivery_date": "YYYY-MM-DD", "payment_terms_days": 30, "pr_ids": [], "notes": "",'
        ' "lines": [{"item_id": "", "item_name": "", "qty": 1, "unit": "kg", "unit_cost": 0, "discount": 0,'
        ' "tax_rate": 0}]} — PO tersimpan sebagai draft; ajukan/kirim dengan aksi submit/send.'),
    "POST /api/procurement/grs": (
        '{"po_id": "<id PO atau null>", "vendor_id": "", "outlet_id": "", "receive_date": "YYYY-MM-DD",'
        ' "invoice_no": "", "invoice_date": "YYYY-MM-DD", "tax_rate": 0, "payment_terms_days": 30, "notes": "",'
        ' "lines": [{"po_line_index": 0, "item_id": "", "item_name": "", "qty_ordered": 0, "qty_received": 0,'
        ' "unit": "", "unit_cost": 0, "qty_rejected": 0, "reject_reason": "busuk|rusak|spesifikasi|kedaluwarsa|'
        'suhu|kemasan|salah_item|lainnya", "condition_note": "", "invoice_unit_cost": 0}], "invoice_total": 0}'
        ' — PO yang ditunggu & sisa per baris: GET /api/procurement/receivable-pos dan /receivable-pos/{id_}.'
        ' GR memposting stok, jurnal, dan hutang. Harga invoice (invoice_unit_cost / invoice_total) dibandingkan'
        ' dengan PO (three-way match); selisih di luar toleransi → hutang menunggu persetujuan selisih.'),
    "POST /api/procurement/grs/{id_}/reverse": (
        '{"reason": "<alasan wajib>", "reverse_date": "YYYY-MM-DD (opsional)"} — hanya GR yang hutangnya belum'
        ' dibayar/dipotong; stok, hutang & jurnal dibalik.'),
    "POST /api/procurement/grs/{id_}/approve-match": '{"note": "<catatan persetujuan selisih, wajib>"}',
    "POST /api/procurement/prs/{id_}/close": (
        '{"reason": "<alasan wajib>"} — tutup sisa PR yang sudah dipesan sebagian (barang sisanya tidak jadi dibeli).'),
    "POST /api/procurement/pos/{id_}/close": (
        '{"reason": "<alasan wajib>"} — tutup sisa PO berstatus partial (PO tanpa penerimaan: pakai cancel).'),
    "POST /api/rfq": (
        '{"title": "", "outlet_id": "", "brand_id": "", "deadline": "YYYY-MM-DD", "vendor_ids": ["<id vendor>"],'
        ' "pr_ids": [], "notes": "", "items": [{"item_id": "", "item_name": "", "qty": 1, "uom": "kg"}]}'
        ' — outlet_id (toko tujuan PO) wajib.'),
    "POST /api/rfq/{rfq_id}/quotes/{vendor_id}": (
        '{"lines": [{"line_id": "<line_id barang dari GET RFQ>", "unit_price": 0, "moq": 1, "lead_time_days": 3}], "notes": ""}'
        ' — barang yang tidak ditawar: kosongkan unit_price (bukan 0).'),
    # ---- Sourcing ----
    "POST /api/sourcing/offers": (
        '{"vendor_id": "", "item_id": "", "unit": "kg", "price": 0, "valid_from": "YYYY-MM-DD",'
        ' "valid_to": "YYYY-MM-DD|null", "min_order_qty": 0, "lead_time_days": 0, "region_id": null,'
        ' "source": "manual|rfq|contract|import", "notes": ""}'),
    "POST /api/sourcing/benchmarks": (
        '{"item_id": "", "unit": "kg", "price": 0, "region_id": null, "period_type": "weekly|monthly|quarterly",'
        ' "on": "YYYY-MM-DD", "source": "survey|manual|offers_median|import", "source_note": ""}'),
    # ---- Finance ----
    "POST /api/finance/journals/manual": (
        '{"entry_date": "YYYY-MM-DD", "description": "", "outlet_id": "<toko (dimensi P&L)>", '
        '"lines": [{"coa_id": "<id akun postable>", "dr": 0, "cr": 0, "memo": ""}], '
        '"attachment_ids": ["<bukti foto/PDF>"], "reference": {"vendor": "", "receipt_no": "", "total": 0, "date": "YYYY-MM-DD",'
        ' "image_hash": ""}, "learn": {"pattern": "<nama vendor>", "coa_id": "<akun beban>"}} — total debit = kredit. '
        'Untuk foto struk: pakai body "journal" dari POST /api/ai/finance/receipts/analyze apa adanya. '
        'Pembuat tidak memposting jurnalnya sendiri (SoD): tanpa izin finance.sod.override kirim "submit": true → '
        'pengajuan, diposting pengguna lain lewat POST /api/finance/journals/requests/{rid}/post.'),
    "POST /api/finance/periods/{period}/close": '{"reason": "<opsional>"} — body boleh kosong',
    "POST /api/finance/periods/{period}/lock": '{"reason": "<opsional>"} — body boleh kosong',
    "POST /api/ar/invoices": (
        '{"customer_id": "", "customer_name": "", "outlet_id": "", "invoice_date": "YYYY-MM-DD", "due_date":'
        ' "YYYY-MM-DD", "credit_terms_days": 30, "notes": "", "invoice_no": "<opsional, unik; kosong = otomatis>",'
        ' "lines": [{"description": "", "qty": 1, "unit_price": 0, "discount": 0, "include_ppn": false}],'
        ' "auto_post": false} — qty > 0 (koreksi tagihan lewat credit note); field lain ditolak 422.'),
    "POST /api/ar/invoices/{invoice_id}/send": (
        '{"version": <draft_version dari GET invoice itu; tidak ada = 0>, "total_amount": <total_amount dari GET yang sama>}'
        ' — sebutkan total itu ke pengguna. Draf yang berubah sesudahnya ditolak 409: baca ulang lalu usulkan lagi.'),
    "POST /api/approvals/quick-action": (
        '{"entity_type": "", "entity_id": "", "action": "approve|reject", "note": "", "reason": "<wajib bila reject>"}'
        ' — entity_type & entity_id dari GET /api/approvals/queue. Untuk ar_invoice_send sertakan "version" dan'
        ' "total_amount" (= amount) dari baris antrean yang sama.'),
    "POST /api/finance/payments": (
        '{"payee_type": "vendor|employee|other", "payee_id": "<id vendor/karyawan>", "payee_text": "", "amount": 0,'
        ' "description": "", "gl_debit_id": "<id akun beban/utang postable>", "bank_account_id": "<id rekening>",'
        ' "request_date": "YYYY-MM-DD", "invoice_no": "", "gr_id": null, "ap_ledger_id": null,'
        ' "outlet_id": "<toko penanggung biaya; kosong = Pusat — tanyakan bila tidak jelas; GR/hutang ikut dokumennya>",'
        ' "wh_type": "pph23|pph42|null",'
        ' "wh_subtype": "jasa", "wh_rate": 2, "wh_amount": 0, "wh_coa_id": ""} — wh_rate dalam PERSEN 0–100 (2 = 2%,'
        ' 0.5 = 0,5%); wh_amount 0 = dihitung otomatis; wh_coa_id kosong = akun Utang PPh dari Pemetaan Akun.'
        ' wh_subtype & wh_rate (rate_pct) diambil dari GET /api/tax/types?date=<request_date> (jenis yang berlaku).'),
    # ---- Pajak keluaran (P1-1) ----
    "POST /api/tax/profile": (
        '{"effective_from": "YYYY-MM-DD", "is_pkp": true, "npwp": "<16 digit>", "nitku": "<22 digit|kosong>",'
        ' "pkp_name": "", "pkp_address": "", "ppn_rate": null, "dpp_method": "nilai_lain_11_12|harga_jual|null",'
        ' "efaktur_format": "coretax_xml|efaktur_csv_legacy", "kop_map": {"pph23:jasa": "NN-NNN-NN"}, "note": ""}'
        ' — satu versi Profil Pajak entitas berlaku mulai tanggal; non-PKP: is_pkp false (tanpa PPN/e-Faktur).'
        ' Kosongkan ppn_rate/dpp_method agar memakai tabel bawaan per tanggal.'),
    "POST /api/efaktur/tax-invoices/{tax_invoice_id}/nsfp": (
        '{"nsfp": "<17 digit dari Coretax>", "approved_date": "YYYY-MM-DD"} — hanya faktur berstatus exported.'),
    # ---- Outlet ----
    "POST /api/outlet/daily-sales/draft": (
        '{"outlet_id": "", "sales_date": "YYYY-MM-DD", "transaction_count": 0, "service_charge": 0,'
        ' "tax_amount": 0, "notes": "", "channels": [{"channel": "dine_in|takeaway|gofood|grabfood|shopeefood",'
        ' "gross": 0, "discount": 0, "net": 0}], "payment_breakdown": [{"payment_method_id": "<id dari GET'
        ' /api/master/payment-methods>", "amount": 0}], "revenue_buckets": [{"bucket": "food|beverage|other",'
        ' "amount": 0}]} — draft; submit lalu validasi Finance untuk jurnal.'),
    "POST /api/outlet/daily-sales/{id_}/submit": (
        '{"grand_total": <nominal yang dikonfirmasi pengguna>, "no_sales": false, "no_sales_reason": null} — penjualan Rp 0'
        ' ditolak, kecuali pengguna menyatakan toko tutup/tidak ada penjualan: "no_sales": true + alasannya.'),
    "POST /api/outlet/daily-close/cash-count": (
        '{"outlet_id": "<id>", "date": "YYYY-MM-DD", "cash_counts": [{"counted_cash": 0}], "reason": null} — uang tunai di laci hasil '
        "hitungan orang di toko (di luar uang modal & kas kecil). JANGAN mengisi angka sendiri atau menyalin penjualan tunai: tanyakan. "
        "Selisih ≠ 0 wajib `reason` dari pengguna (kirim ulang angka yang sama + alasannya)."
    ),
    "POST /api/outlet/petty-cash": (
        '{"outlet_id": "", "txn_date": "YYYY-MM-DD", "type": "purchase|replenish|adjustment", "amount": 0,'
        ' "description": "", "category_id": "<wajib untuk purchase: id kategori dari GET /api/outlet/petty-cash/form-info'
        '?outlet_id=…>", "vendor_id": null, "vendor_text": "", "receipt_url": "<foto struk, wajib bila policy.require_receipt>",'
        ' "notes": ""} — akun ditentukan server dari kategori (jangan kirim gl_account_id); di atas batas `policy` = menunggu'
        ' persetujuan keuangan, beri tahu pengguna sebelum mengusulkan.'),
    "PUT /api/finance/gl-mapping/petty-cash-categories": (
        '{"categories": [{"id": "<kosong = kategori baru>", "name": "", "gl_account_id": "<id akun beban>", "active": true}]}'
        ' — kategori kas kecil toko; yang tidak dikirim tidak berubah, tidak bisa dihapus (nonaktifkan).'),
    "POST /api/outlet/urgent-purchases": (
        '{"outlet_id": "", "purchase_date": "YYYY-MM-DD", "vendor_id": null, "vendor_text": "",'
        ' "payment_method_id": null, "paid_by": "", "receipt_url": null, "notes": "",'
        ' "items": [{"item_id": null, "name": "", "qty": 1, "unit": "", "unit_price": 0, "total": 0}]} —'
        ' total pembelian = jumlah items[].total.'),
    "POST /api/outlet/urgent-purchases/{id_}/approve": (
        '{"item_accounts": [{"index": 0, "gl_account_id": "<id akun>"}]} — opsional; hanya untuk barang yang `account`-nya kosong'
        ' di GET /api/outlet/urgent-purchases/{id_} (akun lain diambil dari kategori barang). Pilih dari `account_options` di sana;'
        ' akun kas, bank, dan piutang ditolak.'),
    # ---- Inventory ----
    "POST /api/inventory/adjustments": (
        '{"outlet_id": "", "adjustment_date": "YYYY-MM-DD", "reason": "waste|damage|expired|correction|other", "notes": "",'
        ' "lines": [{"item_id": "", "qty_delta": 0, "unit": "<opsional, default satuan dasar item>"}]} — qty_delta minus ='
        ' mengurangi stok; waste/damage/expired WAJIB minus (barang dibuang 2 → -2). Nilai dihitung'
        ' server dari biaya rata-rata tertimbang toko (harga dari body diabaikan).'),
    "POST /api/inventory/waste": (
        '{"outlet_id": "", "cause": "rusak|tumpah|kedaluwarsa|salah_masak|lainnya", "notes": "<wajib bila lainnya>",'
        ' "lines": [{"item_id": "", "qty": 0, "unit": "<opsional, default satuan dasar item>"}]} — bahan terbuang di toko;'
        ' qty positif, stok berkurang setelah manajer toko (bukan pencatatnya) mengesahkan. Bila ditolak WASTE_OVER_STOCK,'
        ' tanyakan dulu ke pengguna; setelah jumlahnya dipastikan benar, kirim ulang dengan "confirmed_item_ids": ["<item_id>"].'),
    "POST /api/inventory/opname/{id_}/submit": (
        '{"confirmed_item_ids": []} — selisih di atas batas menunggu manajer gudang atau keuangan (awaiting_approval, stok belum berubah). Bila ditolak OPNAME_LARGE_VARIANCE, tanyakan dulu ke pengguna apakah hitungan barang'
        ' yang disebut memang benar; isi item_id-nya hanya setelah pengguna memastikan. Bila ada batch yang belum dihitung (OPNAME_PARTIAL_BATCHES), tanyakan juga hitungannya.'),
    "POST /api/inventory/transfers": (
        '{"from_outlet_id": "", "to_outlet_id": "", "transfer_date": "YYYY-MM-DD", "notes": "",'
        ' "lines": [{"item_id": "", "qty": 0, "unit": "<opsional>"}]} — draft; kirim → in_transit; terima → received.'),
    "POST /api/inventory/transfers/{id_}/receive": (
        '{"lines": [{"line_index": 0, "qty_received": 0}], "notes": "", "shortage_reason": "<wajib bila kurang>"} — kosong ='
        ' diterima penuh; penerima bukan pembuat/pengirimnya; kurang di atas batas menunggu manajer gudang.'),
    "POST /api/inventory/transfers/{id_}/shortage/fix": (
        '{"side": "destination|origin", "lines": [{"line_index": 0, "qty": 0}], "reason": "<wajib bila masih ada yang kurang>"}'
        ' — setelah kekurangan ditolak manajer gudang: qty yang ketemu di toko tujuan, atau masih ada di toko asal.'),
    "POST /api/inventory/transfers/{id_}/cancel": (
        '{"reason": "<wajib>"} — draft: batal tanpa efek; in_transit: barang kembali ke toko asal pada nilai kirim.'),
    # ---- Kas & Bank ----
    "POST /api/finance/cash-bank/vouchers": (
        '{"direction": "in|out", "account_id": "<id rekening Kas & Bank>", "date": "YYYY-MM-DD", "counterparty": "",'
        ' "description": "", "lines": [{"coa_id": "<akun lawan>", "amount": 0, "memo": "", "outlet_id": null}],'
        ' "attachment_ids": [], "source": {"type": "reimbursement", "id": "<opsional>"},'
        ' "outlet_id": "<toko penanggung biaya; null = Pusat — tanyakan bila tidak jelas>"} — kas/kas kecil → BKM/BKK,'
        ' bank/e-wallet → BBM/BBK; nominal > ambang perlu Finance Manager.'),
    "POST /api/finance/cash-bank/transfers": (
        '{"from_account_id": "", "to_account_id": "", "amount": 0, "fee": 0, "date": "YYYY-MM-DD",'
        ' "description": "", "reference": ""}'),
    "POST /api/finance/cash-bank/vouchers/{vid}/approve": '{"note": "<opsional>"}',
    "POST /api/finance/cash-bank/vouchers/{vid}/reject": '{"reason": "<wajib>"}',
    "POST /api/finance/cash-bank/vouchers/{vid}/void": '{"reason": "<wajib>"} — yang sudah terposting dibalik dengan jurnal pembalik',
    "POST /api/finance/cash-bank/transfers/{tid}/approve": '{"note": "<opsional>"}',
    "POST /api/finance/cash-bank/transfers/{tid}/reject": '{"reason": "<wajib>"}',
    "POST /api/finance/cash-bank/transfers/{tid}/void": '{"reason": "<wajib>"} — yang sudah terposting dibalik dengan jurnal pembalik',
    # ---- Aset tetap ----
    "POST /api/assets": (
        '{"name": "", "category": "MACH", "purchase_date": "YYYY-MM-DD", "purchase_cost": 0, "useful_life_years": 5,'
        ' "salvage_value": 0, "outlet_id": "<id toko; kosong = Pusat>", "acquisition_method": "paid|payable|opening|recorded",'
        ' "acquisition_credit_id": "<akun lawan>", "location": "", "invoice_no": "", "notes": ""} — tanyakan toko dan cara'
        ' perolehan ke pengguna; akun lawan dari GET /api/assets/acquisition-accounts. "recorded" atau tanpa cara'
        ' perolehan = TIDAK ada jurnal yang dibuat (katakan ke pengguna).'),
    "POST /api/assets/{asset_id}/acquisition": (
        '{"acquisition_method": "paid|payable|opening|recorded", "acquisition_credit_id": "<akun lawan, kosong bila recorded>",'
        ' "entry_date": "YYYY-MM-DD (opsional)"} — untuk aset yang tersimpan tanpa jurnal perolehan.'),
    "PUT /api/finance/gl-mapping": (
        '{"mapping": {"<kunci mis. cash_on_hand / output_vat>": "<coa_id akun postable>"}} — lihat GET /api/finance/gl-mapping'
        ' untuk daftar kunci & jenis akun yang diterima'),
    # ---- Nota & Refund (F3c) ----
    "POST /api/finance/credit-notes": (
        '{"kind": "ar_credit_note|ap_debit_note|sales_refund", "reason": "<wajib>", "date": "YYYY-MM-DD",'
        ' "settlement": "offset|refund", "amount": 0, "refund_account_id": "<rekening Kas & Bank, wajib bila refund>",'
        ' "invoice_id": "<ar_credit_note>", "ap_id": "<ap_debit_note>", "lines": [{"line_index": 0, "qty": 0}],'
        ' "outlet_id": "<sales_refund>", "daily_sales_id": "<opsional>", "tax_amount": 0, "post_now": false}'
        ' — cari dokumen sumber lewat GET /api/finance/credit-notes/sources?kind=…; debit note dengan lines = retur'
        ' barang (nominal dihitung dari GR), tanpa lines = koreksi harga (isi amount).'),
    "POST /api/finance/credit-notes/{nid}/approve": '{"note": "<opsional>"}',
    "POST /api/finance/credit-notes/{nid}/reject": '{"reason": "<wajib>"}',
    "POST /api/finance/credit-notes/{nid}/void": '{"reason": "<wajib>"} — yang terposting dibalik jurnalnya, saldo & stok dikembalikan',
    # ---- Jurnal berulang & aturan rekonsiliasi (F3d) ----
    "POST /api/finance/recurring-journals": (
        '{"name": "Sewa toko", "description": "", "lines": [{"coa_id": "<beban>", "dr": 0, "cr": 0, "memo": ""},'
        ' {"coa_id": "<kas/hutang/prabayar>", "dr": 0, "cr": 0}], "frequency": "monthly|quarterly|yearly",'
        ' "day": 1, "start_date": "YYYY-MM-DD", "end_date": null, "max_runs": null, "outlet_id": null,'
        ' "auto_reverse": false} — day 0 = akhir bulan; diposting otomatis atas nama pembuat SETELAH disetujui pengguna'
        ' lain berizin finance.journal_entry.post'),
    "POST /api/finance/recurring-journals/{tid}/approve": '{"rev": <content_rev dari GET templat>}',
    "POST /api/finance/recurring-journals/{tid}/reject": '{"rev": <content_rev dari GET templat>, "reason": "<wajib>"}',
    "PATCH /api/finance/recurring-journals/{tid}": '{"name": "", "lines": [...], "day": 1, "end_date": null} — field yang diubah saja',
    "POST /api/finance/bank-recon/rules": (
        '{"name": "Biaya administrasi", "keywords": "biaya adm|adm bank", "direction": "out|in|any",'
        ' "coa_id": "<akun lawan>", "bank_account_id": null, "min_amount": null, "max_amount": null, "memo": "",'
        ' "priority": 100}'),
    "PATCH /api/finance/bank-recon/rules/{rule_id}": '{"active": false} atau field aturan lain yang diubah',
    "POST /api/finance/bank-recon/sessions/{session_id}/commit": (
        '{"reason": null} — wajib alasan dari pengguna bila masih ada mutasi belum cocok tanpa alasan per baris'),
    "POST /api/finance/bank-recon/sessions/{session_id}/apply-rules": '{"dry_run": true} — false = buat jurnal & cocokkan',
    "POST /api/finance/gl-mapping/autofill": '{"apply": true} — false = pratinjau saja',
    "POST /api/finance/cash-bank/accounts": (
        '{"code": "", "name": "", "type": "bank|cash|petty_cash|ewallet", "bank": "", "account_number": "",'
        ' "account_holder": "", "gl_account_id": "<akun aset>", "outlet_id": null, "currency": "IDR"}'),
    # ---- HR ----
    "POST /api/hr/leaves": (
        '{"employee_id": "", "leave_type": "annual|sick|unpaid|…", "start_date": "YYYY-MM-DD", "end_date":'
        ' "YYYY-MM-DD", "days_count": 1, "notes": "", "allow_over_quota": false}'),
    # ---- Reservasi ----
    "POST /api/reservations": (
        '{"outlet_id": "", "brand_id": "", "reservation_date": "YYYY-MM-DD", "reservation_time": "HH:MM",'
        ' "pax": 2, "customer_name": "", "customer_phone": "", "customer_email": "", "area_preference": "",'
        ' "table_preference": "", "special_requests": "", "deposit_amount": 0, "source": "admin", "notes": ""}'),
    # ---- Master data (generik) ----
    "POST /api/master/{entity}": (
        'entity: groups | brands | outlets | items | categories | vendors | employees | chart-of-accounts | '
        'tax-codes | payment-methods | bank-accounts | number-series | regions. Field mengikuti dokumen yang ada: '
        'baca dulu 1–2 contoh lewat GET /api/master/{entity}, lalu tiru field-nya (kode harus unik). '
        'outlets wajib brand_id; akun login karyawan = user_id (daftar: GET /api/hr/employee-accounts).'),
    "POST /api/ai/finance/receipts/analyze": (
        '{"attachment_ids": ["<foto/PDF struk>"], "payment": "cash|petty|bank|ap|<coa_id>", "outlet_id": "<toko>",'
        ' "creditable_vat": null} — hanya membaca; hasilnya: usulan jurnal per lampiran. "petty" (kas kecil, outlet_id wajib) →'
        ' body "petty_cash" untuk POST /api/outlet/petty-cash, bukan jurnal.'),
    "POST /api/ai/finance/recon/{session_id}/choose": (
        '{"analysis_id": "<dari hasil analyze>", "row_id": "<baris berstatus pilihan>", "option_id": "<options[].id>"} — lalu '
        "bukukan lewat /apply dengan analysis_id yang sama. Jangan memilihkan sendiri: tanyakan ke pengguna"),
    "POST /api/ai/finance/recon/{session_id}/apply": (
        '{"row_ids": ["<row_id dengan status usulan>"], "learn": true} — > Rp 100.000 per usulan: jurnalnya diajukan'
        ' (submitted) dan diposting pengguna lain; selain itu langsung (posted)'),
    # ---- Impor Cerdas (file mentah → data) ----
    "POST /api/imports": (
        '{"attachment_id": "<attachment_id lampiran pengguna>", "target": "sales|bank|items|vendors|customers|purchases|opname|'
        'opening_gl|opening_ap|opening_ar|opening_stock|budget (opsional, terdeteksi otomatis)",'
        ' "options": {"outlet_id": "<toko bila file tanpa kolom toko>", "bank_account_id": "<wajib untuk mutasi bank>",'
        ' "channel": "GoFood|GrabFood|ShopeeFood (bila file aplikasi delivery)", "cutoff_hour": 4, "opening_date": "YYYY-MM-DD (saldo awal)",'
        ' "post_gl": true, "purchase_mode": "riwayat|posting", "similar_action": "lewati|baru", "period": "YYYY-MM (budget)"}} — hanya '
        'membuat pratinjau (belum menyimpan data). Baca hasilnya: columns (pemetaan), days (penjualan: verdict per toko/hari) atau '
        'records_preview + unresolved (data lain: status baru/ubah/mirip/siap/duplikat/galat & nilai yang belum dikenali), issues. '
        'Nilai belum dikenali → PATCH value_maps {"vendor"|"item"|"outlet"|"customer"|"account": {"<nilai di file>": "<id>"}}.'),
    "PATCH /api/imports/{batch_id}": (
        '{"mapping": {"<nama kolom>": "<field>|null"}, "value_maps": {"outlet": {"<nilai di file>": "<outlet_id>"},'
        ' "payment": {"<nilai di file>": "<payment_method_id>"}}, "options": {"day_actions": {"<outlet_id>|YYYY-MM-DD":'
        ' "create|replace|merge|skip"}, "default_bucket": "food|beverage|other", "date_order": "DMY|MDY|YMD",'
        ' "decimal": ",|.", "allow_duplicate_file": false}, "sheet": "<nama sheet>", "header_row": <nomor baris>}'
        ' — ubah pemetaan sesuai perintah pengguna; hasil pratinjau baru dikembalikan.'),
    "POST /api/imports/{batch_id}/commit": (
        '{"save_recipe": true} — menyimpan transaksi & rekap Daily Sales DRAF (atau sesi rekonsiliasi bank). '
        'Ringkas dulu ke pengguna: jumlah transaksi, total, hari baru/ganti/gabung/dilewati, masalah.'),
    "POST /api/menu/items": (
        '{"brand_id": "<id brand>", "name": "", "category": "", "bucket": "food|beverage|other", "price": 0,'
        ' "aliases": ["nama di GoFood", "nama di POS"]}'),
    "PATCH /api/menu/items/{item_id}": (
        '{"name": "", "category": "", "bucket": "food|beverage|other", "price": 0, "needs_review": false,'
        ' "add_aliases": [], "remove_aliases": []} — kirim hanya yang diubah.'),
    "POST /api/menu/items/{item_id}/merge": '{"source_ids": ["<id menu duplikat>"]}',
    "PUT /api/menu/items/{item_id}/recipe": (
        '{"yield_qty": 1, "lines": [{"item_id": "<id bahan di master item>", "qty": 150, "unit": "g", "waste_pct": 5,'
        ' "note": ""}], "instructions": "langkah memasak", "price": 45000} — satuan bahan boleh g/kg/ml/l/pcs; '
        'bahan yang belum ada di master item tambahkan dulu (POST /api/master/items).'),
    "POST /api/menu/recipe/simulate": '{"yield_qty": 1, "price": 45000, "lines": [{"item_id": "", "qty": 150, "unit": "g", "waste_pct": 5}]}',
    "PATCH /api/master/{entity}/{id_}": (
        'Kirim HANYA field yang diubah. Baca dokumen saat ini dulu (GET /api/master/{entity}) agar tahu nama field.'),
    "POST /api/ai/automations": (
        'Laporan/instruksi terjadwal: {"name": "Laporan sales mingguan", "kind": "agen", "schedule": {"freq": "weekly", '
        '"weekday": 0, "time": "07:00"}, "channels": ["app", "whatsapp"], "instruction": "Buat ringkasan penjualan minggu lalu '
        'per toko vs minggu sebelumnya + PDF", "monitor": false}. Pemantauan dengan AI (kirim hanya bila ada temuan): '
        'kind agen + "monitor": true. Kondisi tanpa biaya AI: {"name": "Sales kemarin rendah", "kind": "kondisi", '
        '"schedule": {"freq": "daily", "time": "08:00"}, "channels": ["app"], "condition": {"template": "sales_low", '
        '"op": "<", "threshold": 5000000}} — templat: sales_low, anomaly_new, opname_loss, purchases_high, petty_high; atau '
        '"spec": <spesifikasi query_data yang menghasilkan kolom "nilai"> dengan op & threshold. weekday 0 = Senin. '
        'Kanal: app | whatsapp | telegram | email; "fallback": ["telegram", "email"] = kanal cadangan berurutan bila kanal '
        'utama gagal; "priority": "kritis" = tetap dikirim saat jam tenang (bawaan "normal").'),
    "POST /api/ai/steward/deactivate": '{"entity": "items", "id": "<id duplikat>", "keep_id": "<id yang dipertahankan>"}',
}
