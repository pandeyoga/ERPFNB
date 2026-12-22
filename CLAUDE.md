# FnB Group ERP — instruksi untuk agen AI

Stack: React 19 (CRA + craco) + Tailwind + shadcn/Radix di `frontend/`; FastAPI + MongoDB (motor) di `backend/`.
Jalankan lokal: `docs/LOCAL_SETUP.md`. Bahasa UI campur: istilah teknis EN, aksi/kalimat/status persetujuan ID (`DESIGN_SYSTEM.md` §10.5).

## UI — wajib (detail: `docs/DESIGN_SYSTEM.md`, acuan tunggal)

- Pakai primitive yang ada: `components/ui/*` (Button, Input, Select, Tabs, Card, Dialog) dan
  `components/shared/*` (PageHeader, DataTable, StatusPill, CompactStatCard, EmptyState, SegmentedFilter,
  SimpleSelect, InlineHelp, ConfirmDialog, RowActions, HubTabs, KeyFacts, ListToolbar/MoreFilters).
  Jangan membuat ulang tombol/pill/kartu/tabel sendiri.
- `Button`: pilih `size` (`default` 36px, `sm` 32px, `icon`, `icon-sm`) dan `variant`
  (`default`/`outline`/`ghost`/`secondary`/`destructive`/`success`/`link`). **Jangan** override `h-*`,
  `rounded-full`, atau `pill-active` lewat `className`. Chip = `<Button size="sm" variant="outline" aria-pressed>`.
- Teks minimal 12px (`text-xs`). `text-[11px]` hanya untuk label **uppercase** & badge angka.
- Warna netral hanya token (`text-muted-foreground`, `bg-muted`, `border-border`, `bg-background`);
  warna status `-700` (amber/orange `-800`) + `dark:text-*-400`. Jangan `text-gray-*`, `bg-white`, `opacity-*` pada teks.
- Satu `<h1>` per halaman lewat `PageHeader`; judul kartu `CardTitle`/h3 16px.
- Kartu: `.glass-card` / `Card`, padding `p-3` atau `p-4`. Tidak ada kartu di dalam kartu
  (bungkus konten embedded dengan `.nested-cards`). Status → `StatusPill`. KPI → `CompactStatCard`. Daftar data → `DataTable`.
- **Anatomi halaman** (`DESIGN_SYSTEM.md` §10):
  - Posisi tombol = cakupan aksi. Aksi layar di kanan judul (`PageHeader`); aksi kartu di kanan atas kartu;
    aksi baris di kolom terakhir (maks. 1 + "⋯" → `RowActions`).
  - Halaman di dalam hub tetap memakai `PageHeader` biasa — otomatis mengisi subtitle & aksi header hub.
  - Judul blok di dalam kartu (`CardTitle`); judul di luar kartu hanya untuk grup ≥ 2 kartu di dashboard; tanpa judul ganda.
  - Filter tabel di dalam kartu tabel (`ListToolbar`); filter halaman tanpa kartu; daftar sejenis = baris dalam
    1 kartu, bukan kartu per item; maks. 2 lapis bingkai; grid tanpa item yatim.
  - Form yang mengubah data: `FormActionBar` (sticky bawah) + `useUnsavedChanges(dirty)`.
  - Maks. 6 tab per bar → `HubTabs` (kelompok + sub-tab). Baris filter maks. 3–4 kontrol, sisanya `MoreFilters`;
    tombol Ekspor di `PageHeader`, bukan di baris filter. Halaman detail: `KeyFacts` di header, tanpa kartu tipis
    label/nilai (§10.8–10.10).
  - Bahasa: istilah teknis EN (Payment, COA, Posted, Overdue, Partial); aksi, kalimat & status persetujuan ID
    (Simpan, Disetujui, Ditolak); label = kata umum ID + istilah EN ("Tanggal Invoice", "Nominal").
    Buat ‹dokumen› / Tambah ‹data›; uang = Nominal, hitungan = Jumlah.
- **Konteks Brand/Toko** dipilih sekali di TopNav (`DESIGN_SYSTEM.md` §10.7). Jangan buat pemilih outlet/brand sendiri.
  Filter toko lokal pakai `useOutletScope()` + `StoreFilter`/`OutletScopePicker`, field form pakai
  `useOutletScope("", { form: true })`, halaman tingkat Group pakai `GroupLevelBadge`. GET otomatis membawa konteks
  (`lib/api.js`); opt-out `{ scope: false }`.
- **Menu/tautan = izin route**: item sidebar & tautan antar-halaman hanya tampil bila guard route tujuan lolos
  (`canOpenPath`, `lib/routePerms.generated.js` dari `scripts/gen_route_perms.py` — jalankan ulang setelah mengubah
  guard `g(...)`). Widget tidak memanggil API yang pasti 403 (`DESIGN_SYSTEM.md` §10.7).
- `data-testid` kebab-case untuk elemen interaktif; **jangan ganti testid yang dipakai tour**
  (`frontend/src/contexts/tour`).
- Pengecualian yang sah: tulis komentar `ds-ok: alasan` tepat sebelum elemen.

## Cek sebelum selesai

```bash
python3 scripts/ux_audit.py --strict   # usability + aturan design system (ds.*) — harus 0 ERROR
python3 scripts/audit_tours.py --strict  # 0 missing target
python3 scripts/audit_ui_ia.py         # OK
```

Audit ukuran runtime (opsional, butuh app berjalan): `scripts/ui_metrics/README.md`.
CI (`.github/workflows/ci.yml`) menjalankan audit di atas, tes backend offline (daftar di bagian AI + `test_scheduler_lock.py`)
dan build frontend tiap push/PR, plus uji `deploy/install.sh` ujung-ke-ujung (`.github/scripts/deploy-e2e.sh`).
Tes baru yang tanpa jaringan/DB → tambahkan ke daftar CI; yang butuh stack hidup → `pytestmark = pytest.mark.live`
(`backend/tests/LIVE_TESTS.md`). `python3 scripts/check_ci_tests.py` gagal bila ada berkas tes backend yang tidak di daftar & tidak live.
Frontend (dari `frontend/`): `yarn lint:no-undef` (0 error), `yarn lint` (ambang `--max-warnings` di package.json —
peringatan baru gagal; turunkan angkanya setelah membereskan yang lama), `CI=true yarn test --watchAll=false` (Jest,
tes di folder `__tests__` dekat komponennya, mis. `frontend/src/components/shared/__tests__/`), `yarn build && yarn e2e` (Playwright `frontend/e2e/`: build statis + API dipalsukan
`page.route`, tanpa backend; komponen/alur baru yang penting → tambah skenario).

## AI (Asisten AI — `docs/ai/AGENTIC_AI_PLAN_2026-11-25.md`)

- Semua panggilan Claude lewat `backend/services/ai/client.py` (`ask`/`create`: kebijakan, kill switch, biaya). Jangan
  memanggil SDK Anthropic langsung di modul lain. Model default `claude-opus-5-5`; kunci `ANTHROPIC_API_KEY` (setting).
- Agen bisa menjalankan **semua endpoint** lewat katalog otomatis (`services/ai/agent/catalog.py`): endpoint baru langsung
  tersedia bila dijaga `require_perm`/`require_any_perm`. Body kompleks → tambah petunjuk di `agent/body_hints.py`.
  Pengecualian (auth, pengaturan sistem, peran/pengguna tulis, hapus massal) di `EXCLUDED_PREFIXES`/`READ_ONLY_PREFIXES`.
- Aksi tulis AI selalu lewat usulan → persetujuan pengguna (`agent/actions.py`), dijalankan sebagai pengguna itu.
- Koleksi transaksi baru yang perlu dianalisis → tambah dataset (field whitelist + izin) di `agent/datasets.py`.
- Setelah mengubah tour/navigasi/route guard: `python3 scripts/gen_ai_guide.py` (pengetahuan Pemandu).
- Impor file mentah (POS, delivery, rekap Excel, mutasi bank): `services/smart_import/` — petakan berdasar nama + isi kolom
  (kamus sinonim di `mapping.py`), jangan posisi; tambah contoh format baru ke `tests/smart_import_samples.py`.
- AI Finance `services/ai_finance/` (struk → jurnal, rekonsiliasi bank AI, checklist tutup buku); AI Purchasing
  `services/ai_purchasing/` (price list, restock); AI Auditor `services/ai_audit/` → Anomaly Feed. Penerimaan penjualan
  per metode bayar → akun lewat `_journal/_common.resolve_receipt_target` (QRIS/kartu ≠ kas, marketplace → piutang marketplace).
- Menu & Resep: `services/menu_recipe_service.py` (HPP dari GR/penawaran, konversi satuan `ai_purchasing/units.py`).
- Memori & pengetahuan `services/ai/knowledge.py` (alat remember/forget/search_knowledge/save_research_note); Monitor &
  Otomasi `services/ai/automations.py` (job `ai_automations` tiap menit, jalan dengan izin pembuat); privasi
  `services/ai/privacy.py` (mask_pii, retensi, data saya); Data Steward `services/ai_steward/`. Kasus uji agen baru →
  `backend/tests/ai_evals` (jalankan `scripts/ai_eval.py`, berbiaya).
- Rekonsiliasi lanjutan `services/ai_finance/reconcile.py`; agen domain `services/ai_domain/` + persona chat
  `agent/personas.py`; Impor Cerdas target data lain `services/smart_import/records.py` (tambah target: kamus di `mapping.py`
  TARGETS/REQUIRED/RECORD_TARGETS + preview/commit/rollback di records.py).
- Endpoint baru wajib lolos `tests/test_ai_action_coverage.py` (tidak boleh 500 lewat agen dengan body kosong/id tak dikenal —
  validasi field wajib pakai `core.exceptions.require_fields`).
- Suara Asisten AI (Claude hanya teks): `services/ai/voice.py` (`/api/ai/agent/voice/*`; STT `stt.py`, TTS `tts.py`, audio tidak
  disimpan), UI `components/ai/voice/` (dikte + Mode suara; mesin server bila URL diisi, selain itu browser). Usulan aksi tidak
  pernah disetujui lewat suara.
- Jawaban mengalir: agen memanggil `client.stream_create` (gerbang/biaya sama dengan `create` — gerbang baru wajib dipanggil
  di keduanya, dijaga `tests/test_ai_stream.py`); draf run & SSE `GET /api/ai/agent/runs/{id}/stream` di `agent/live.py`
  (proxy tanpa buffering/kompresi untuk path itu); UI `useAgentChat` jatuh ke polling bila aliran gagal.
- WhatsApp: kirim lewat `services/whatsapp_service.py` (provider evolution/fonnte/twilio/meta); bot dua arah di
  `services/wa_bot/` (aksi tetap lewat usulan + PIN).
- Tes: `cd backend && python -m pytest -q tests/test_ai_agent.py tests/test_ai_client.py tests/test_smart_import.py tests/test_wa_bot.py
  tests/test_ai_finance.py tests/test_ai_purchasing_audit.py tests/test_menu_recipe.py tests/test_ai_steward.py
  tests/test_ai_knowledge.py tests/test_ai_automations.py tests/test_ai_quality.py tests/test_ai_action_coverage.py
  tests/test_ai_reconcile.py tests/test_ai_auditor_more.py tests/test_ai_domain.py tests/test_smart_import_records.py
  tests/test_scheduler_lock.py tests/test_seed_production.py tests/test_home.py tests/test_self_service.py
  tests/test_cash_bank.py tests/test_gl_mapping_admin.py tests/test_credit_notes.py tests/test_recurring_recon_rules.py
  tests/test_collection_registry.py tests/test_contract_approvals_anomaly.py tests/test_contract_domain_reads.py
  tests/test_contract_vendor_pricing.py tests/test_contract_cms_schedule.py tests/test_schema_diagnose.py
  tests/test_db_indexes.py tests/test_retention.py tests/test_backup_restore.py tests/test_audit_impact.py tests/test_claims.py
  tests/test_audit_gates.py tests/audit_regression tests/test_vendor_invoice_unique.py tests/test_data_management_hold.py tests/test_file_serving_security.py tests/test_audit_redaction.py tests/test_public_forms_and_bot_channels.py
  tests/test_money_claims.py tests/test_money_idempotency.py tests/test_p0_coa_mapping.py tests/test_p0_fixed_asset_gl.py tests/test_p0_ar_write_off.py tests/test_p0_tax_withholding.py tests/test_tx.py tests/test_tx_goods_receipt.py tests/test_scope_authz.py
  tests/test_tx_money_flows.py tests/test_p1_auth_hardening.py tests/test_p1_claim_sweeper.py tests/test_p1_data_invariants.py tests/test_p1_identity.py tests/test_p1_import_idempotent.py tests/test_p1_index_health.py tests/test_p1_input_codes.py tests/test_p1_inventory_valuation.py
  tests/test_p1_outbox.py tests/test_p1_output_tax.py tests/test_p1_period_lock.py tests/test_p1_pii_export.py tests/test_p1_procurement_lifecycle.py tests/test_p1_payroll_overtime_kasbon.py tests/test_p1_pph21_ter.py tests/test_p1_reservation_deposit.py tests/test_p1_restore_drill.py tests/test_p1_time_wib.py tests/test_p1_idempotency_middleware.py tests/test_p1_gates_g5_g15.py tests/test_p1_boundary_validation.py tests/test_p1_status_claims.py tests/test_p1_status_claims_ops.py tests/test_p1_dependencies.py tests/test_p1_scope_data_layer.py tests/test_p1_tax_verified.py tests/test_p1_consent_ledger.py tests/test_p2_enums.py tests/test_p2_payment_request_schema.py tests/test_p2_payment_method_accounts.py tests/test_p2_time_migrations.py tests/test_p2_inventory_batches.py tests/test_p2_master_refs_coa.py tests/test_p2_money_core.py tests/test_p2_security_hygiene.py tests/test_p2_scope_leftovers.py tests/unit/test_ar_service.py tests/unit/test_period_service.py tests/unit/test_reservation_service.py tests/test_p2_finance_controls.py tests/test_p2_domain_hygiene.py tests/test_p2_seed_demo.py tests/test_p3_hr_races.py tests/test_p3_hr_outlet_boundaries.py tests/test_p3_ai_routers.py tests/test_p3_u7_race.py tests/test_p3_admin_master_routers.py tests/test_p3_cms_public_content.py tests/test_p3_gate_debt.py tests/test_p3_gates_money.py tests/test_p3_journal_asset_controls.py tests/test_p3_money_f1.py tests/test_p3_money_f6.py tests/test_p3_f3_cash_races.py tests/test_p3_money_f3.py tests/test_p3_money_f5.py tests/test_p3_tax_bodies.py tests/test_p3_receipt_ppn.py tests/test_p3_f2_routers.py tests/test_p3_money_f2.py tests/test_p3_money_f4.py tests/test_p3_money_f7b.py tests/test_p3_money_f7a.py tests/test_p4_dp_partial_refund.py tests/test_p4_f8_read_from_sen.py tests/test_p4_g19_sen_reads.py tests/test_ai_voice.py tests/test_tax_withholding_rules.py tests/test_ai_stream.py tests/test_mfa_totp.py tests/test_sec_perm_codes.py tests/test_ops_alerts.py tests/test_client_errors.py tests/test_deploy_config.py
  tests/test_api_structure.py tests/test_auth.py tests/test_payment_list_status_multi.py tests/test_reservation_deposits_report.py tests/unit/test_audit_2026_10_ledger.py tests/test_check_ci_tests.py` (tanpa jaringan).
  tests/test_p1_outbox.py tests/test_p1_output_tax.py tests/test_p1_period_lock.py tests/test_p1_pii_export.py tests/test_p1_procurement_lifecycle.py tests/test_p1_payroll_overtime_kasbon.py tests/test_p1_pph21_ter.py tests/test_p1_reservation_deposit.py tests/test_p1_restore_drill.py tests/test_p1_time_wib.py tests/test_p1_idempotency_middleware.py tests/test_p1_gates_g5_g15.py tests/test_p1_boundary_validation.py tests/test_p1_status_claims.py tests/test_p1_status_claims_ops.py tests/test_p1_dependencies.py tests/test_p1_scope_data_layer.py tests/test_p1_tax_verified.py tests/test_p1_consent_ledger.py tests/test_p2_enums.py tests/test_p2_payment_request_schema.py tests/test_p2_payment_method_accounts.py tests/test_p2_time_migrations.py tests/test_p2_inventory_batches.py tests/test_p2_master_refs_coa.py tests/test_p2_money_core.py tests/test_p2_security_hygiene.py tests/test_p2_scope_leftovers.py tests/unit/test_ar_service.py tests/unit/test_period_service.py tests/unit/test_reservation_service.py tests/test_p2_finance_controls.py tests/test_p2_domain_hygiene.py tests/test_p2_seed_demo.py tests/test_p3_hr_races.py tests/test_p3_hr_outlet_boundaries.py tests/test_p3_ai_routers.py tests/test_p3_u7_race.py tests/test_p3_admin_master_routers.py tests/test_p3_cms_public_content.py tests/test_p3_gate_debt.py tests/test_p3_gates_money.py tests/test_p3_journal_asset_controls.py tests/test_p3_money_f1.py tests/test_p3_money_f6.py tests/test_p3_f3_cash_races.py tests/test_p3_money_f3.py tests/test_p3_money_f5.py tests/test_p3_tax_bodies.py tests/test_p3_receipt_ppn.py tests/test_p3_f2_routers.py tests/test_p3_money_f2.py tests/test_p3_money_f4.py tests/test_p3_money_f7b.py tests/test_p3_money_f7a.py tests/test_p4_dp_partial_refund.py tests/test_p4_f8_read_from_sen.py tests/test_p4_g19_sen_reads.py tests/test_ai_voice.py tests/test_ai_governance.py tests/test_wa_meta_webhook.py` (tanpa jaringan).

## Backend

- Konfigurasi dari `backend/.env` (template lokal: `backend/env.local.example`). Jangan commit secret.
- Dependensi: ubah `backend/requirements.txt` → `pip-compile` (perintah di kepala berkas) → commit `requirements.lock`
  (CI & image memasang `--require-hashes`); frontend → commit `yarn.lock` (`--frozen-lockfile`). Pengecualian audit
  dependensi beralasan di `scripts/deps_audit.py` (job CI `deps`).
- Tes: `cd backend && python -m pytest -q tests/<file>`.
- **Data (audit skema `docs/audit/AUDIT_DATA_SCHEMA_2026-12-11.md`)** — MongoDB tidak error untuk koleksi/field yang
  salah (hasilnya kosong), jadi:
  - Koleksi baru wajib didaftarkan di `core/collections.py` (domain, kategori Data Management, `owners`). Di tes,
    `get_db()` menolak nama tak terdaftar; `tests/test_collection_registry.py` memeriksa seluruh kode.
  - Satu angka, satu fungsi: baca data domain lain lewat fungsi modul pemiliknya (mis. antrean persetujuan
    `services/_approval/`, anomali `services/_anomaly/queries.py`, order KDO/BDO `kdo_bdo_service`), bukan query sendiri.
    Akses lintas domain lama tercatat di `tests/collection_access_baseline.json` — hanya boleh berkurang.
  - Tes kontrak: buat data lewat fungsi produsen yang asli, lalu pastikan konsumen menampilkannya. Jangan menyisipkan
    dokumen fixture berbentuk sesuai asumsi konsumen, dan jangan cukup mengecek "status 200".
  - Diagnosa data produksi (baca-saja, tanpa isi data): `backend/scripts/schema_diagnose.py`.
  - Audit data 2026-12-12: `docs/audit/2026-12-12-audit-data-lanjutan.md` (temuan L/S/H, peta jalan P0–P2). Ukur dampak di
    produksi (agregat baca-saja): `backend/scripts/audit_impact.py`; alat & probe audit: `scripts/audit_data/`.
  - Transisi status (setujui/posting/bayar/batal/redeem) wajib atomik lewat `core/claims.py` (`claim_transition`, atau
    `claimed` bila efek samping bisa gagal) — jangan pola `find_one` → cek status → `update_one({"id"})`. Saldo pakai `$inc`
    bersyarat. Uji konkurensi offline: `tests/race.py` (`yield_db_ops` + `race`).
  - Alur uang multi-dokumen (JE + AP/AR + status): tulisan dalam `async def _write()` + `await run_in_transaction(_write)`
    (`core/tx.py`; MongoDB replica set `rs0`). Klaim/validasi sebelum transaksi, notifikasi/hook sesudah commit, kompensasi
    lama hanya `if not tx_active()`. Di dalam transaksi jangan tangkap `DuplicateKeyError` lalu `find_one` (`_post_journal`
    dalam transaksi → 409 `JOURNAL_ALREADY_POSTED`); catatan idempotensi tetap di luar transaksi.
  - Tombol simpan uang: kirim `Idempotency-Key` (`frontend lib/idempotency.js`, `AsyncButton`; server `core/idempotency.py`).
  - Lingkup outlet fail-closed (`core/security.py`): route per-id pakai `load_scoped(coll, id, user)` (404 di luar lingkup);
    `enforce_outlet_scope` hanya bila nilai diberikan; dataset AI menambah lingkup terakhir (`$and`). Grup = `'*'` atau
    `outlet_ids` mencakup semua outlet aktif. Pengguna dimuat lewat `load_active_user` (nonaktif/terhapus ditolak).
    Daftar/ekspor/agregat per toko → `scoped_query(user, base)` (lingkup digabung terakhir); modul tingkat Group →
    `group_scope_dep`/`require_group_scope`; setujui/tolak dokumen → `require_approver` (`services/_approval/permissions.py`); pembuat tidak boleh
    menyetujui/memposting dokumen keuangannya sendiri → `enforce_sod` (pengecualian hanya izin `finance.sod.override`, `*` tidak dihitung).
  - Koleksi uang/pajak/audit baru → `LEGAL_HOLD` di `core/collections.py` (Data Management tidak bisa hapus/impor).
    Nomor invoice vendor → `utils/invoice_no.normalize_invoice_no` (unik per vendor). Index unik baru → `_unique_or_warn`
    (data lama kembar dilaporkan di `INDEX_FAILURES`, tidak menggagalkan startup).
  - Berkas: privat lewat `GET /api/uploads/{id}` (cek izin); publik hanya gambar/PDF via `core/file_safety.validate_public_file`.
  - Efek samping (notifikasi, WA, AI hook) alur transaksi → `core/outbox.enqueue` di dalam `_write`, `flush` sesudah commit.
    Status klaim macet dibereskan job `claim_sweeper`; kontrol buku besar harian `services/data_invariants.py`.
  - Persediaan: satu valuasi rata-rata bergerak `services/_inventory/valuation.py` (`record_movements`/`reverse_movements`;
    jangan tulis `inventory_movements` langsung), kosakata `_inventory/movement_types.py`, satuan `_inventory/units.py`.
    Batch/kedaluwarsa (FEFO, qty saja) `_inventory/batches.py` (ADR-0013): `inventory_batches` hanya lewat `record_movements`/`reverse_movements`.
  - Pajak keluaran: profil PKP/non-PKP `services/tax_profile_service.py`; PPN/DPP hanya lewat
    `tax_rules_id.compute_ppn_document` (tarif & format berlaku-tanggal, bersumber). Field master baru → `_FIELDS`
    di `routers/master.py` (whitelist).
  - Waktu bisnis WIB lewat `core/clock.py` (tahun nomor dokumen, periode); stempel `now_iso()` (UTC ber-offset), koleksi baru
    `now_utc()` (BSON Date), datetime naif lama → `as_utc`. Migrasi data saat boot lewat `core/migrations.run_migration` (ledger
    `schema_migrations`, kunci antar-proses; `mode=ONCE` + `version` untuk migrasi sekali jalan) — ADR-0014. Periode lebih lama dari periode tertutup terakhir
    dianggap tertutup; tutup/buka ulang berurutan. Regex dari input → `utils/mongo_regex` (`prefix_match`/`exact_ci`);
    kode voucher/referral → `utils/codes`. Ekspor CSV/XLSX → `core/export_safe.py` (anti formula injection).
  - Gerbang audit G1–G15 + G16–G19 uang sen (`scripts/audit_data/gates.py --list Gn`, baseline `tests/audit_gates_baseline.json`;
    pengecualian `# money-ok: alasan`; penulis status lintas modul → `STATUS_DELEGATES` di `core/collections.py`) hanya boleh turun —
    setelah memperbaiki, `python3 scripts/audit_data/gates.py --update-baseline`. Bug P1/P2 yang belum diperbaiki dicatat
    sebagai `xfail(strict=True)` di `tests/audit_regression/`; setelah diperbaiki hapus tanda xfail-nya.
  - Keputusan arsitektur → ADR di `docs/adr/` (templat & indeks `docs/adr/README.md`, ≤ 1 halaman); modul inti uang
    (`MODUL_INTI_UANG` di gates.py, G13) wajib tercakup ADR dan disebut di deskripsi PR. PPh 21 TER: `services/_pph21/` (ADR-0006).
  - PR jalur uang ≤ 50 berkas / 2.000 baris (`scripts/audit_data/pr_size.py`, CI pull_request, G14); lebih besar → pecah PR
    atau label `ukuran-pr-disetujui` + alasan. Detektor gerbang diuji di `tests/test_p1_gates_g5_g15.py`.
  - Rujukan master di dokumen/master → `services/master_refs.py` (`require_refs`: ada & aktif; hapus master terpakai → 409
    `MASTER_IN_USE`). Akun COA wajib jenis + saldo normal (`services/coa_classification.py`); JE manual ke akun kontrol butuh
    `finance.journal_entry.control_account`; JE manual diajukan (`manual_journal_requests`) lalu diposting pengguna lain
    (langsung hanya dengan `finance.sod.override`); jurnal berulang unik per (template, bulan) lewat `source_id`.
  - Status dokumen & tipe metode bayar → `core/enums.py` (`STATUS_VOCAB`; `tests/test_p2_enums.py` memindai literal). Dokumen
    `payment_requests` ditulis hanya lewat `payment_service.new_payment_doc`; metode bayar tanpa akun GL → 409 `PAYMENT_METHOD_UNMAPPED`.
  - Uang: aritmetika lewat `core/money.py`; ledger/buku pembantu menuju `<field>_sen` int (cermin rupiah via `money.dual`/
    `inc_pipeline`), API tetap rupiah — ADR-0012, `docs/money/RENCANA_INTEGER_SEN.md`, inventaris `scripts/audit_data/money_fields.py`.
    Koleksi sen terdaftar di `services/_money/spec.py` (`MONEY_SPEC`; backfill boot `money_sen.<koleksi>`, cek `python -m
    services._money.migrate --check`); penulis koleksi itu wajib `dual`, pembaca `$sum` field `_sen` → `cents_to_float`.
    F8 bertahap (ADR-0015): baca koleksi sen dihidrasi dari `_sen` (`core/money_guard.py`; filter/sort/proyeksi/aggregate
    pakai `_sen`, G19); tulis yang memecah pasangan → 500 `MONEY_MIRROR_VIOLATION`; penulis khusus `money_guard_bypass("alasan")`.
  - Body route uang = model di `models/money_in.py` (`BodyIn`, tipe `Money`/`Qty`/`IsoDate`, field asing ditolak), bukan `dict`.
    Route non-uang juga bermodel (`models/<domain>_in.py`); body bebas bentuk → `models/free_form.py` (dict terbatas + alasan).
    Router tanpa akses DB langsung (G8): query di service domain (mis. CMS `services/cms/`, admin `user_admin_service`).
  - Route uang (mutasi) terdaftar di `core/money_routes.py` → `python3 scripts/gen_money_routes.py`; middleware
    `Idempotency-Key` (`core/idempotency.py`) memutar ulang respons, agen AI wajib mengirim kunci.
  - `id` unik otomatis untuk semua koleksi aktif & `doc_no` untuk dokumen bernomor (`core/db.py`); koleksi yang sengaja
    menyalin `id` (arsip versi) → `_ID_NOT_UNIQUE` beralasan. Umur data → `retention=` di registri (job `data_retention`),
    bukan TTL/job sendiri. Backup/pulihkan lossless lewat `services/backup_service.py` (BSON), bukan ekspor JSON.
- Izin baru: kode di `core/perms_catalog.py` → otomatis masuk layar Peran (`core/perms_registry.py`: label portal/modul,
  `LABEL_OVERRIDES`); default untuk peran bawaan lewat `GRANTS` di `services/rbac_sync.py` (`DESIGN_SYSTEM.md` §10.11).
- Harga sourcing (acuan per wilayah & periode, penawaran supplier, skor): `services/sourcing_service.py`.
  Jangan membandingkan harga beda satuan.
