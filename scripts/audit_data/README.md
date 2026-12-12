# Alat audit data (`scripts/audit_data/`)

Kumpulan skrip yang dipakai audit data 2026-12-12 (HEAD `e89753d`): inventaris statis, uji dinamis in-process, matriks otorisasi,
uji properti, dan probe eksperimen pembukti temuan. Laporan terkait: `docs/audit/2026-12-12-audit-data.md`,
`docs/audit/2026-12-12-audit-data-lanjutan.md`, rincian di `docs/audit/rincian-2026-12-12/`.

## Isi folder

| Folder | Isi |
|---|---|
| `harness/` | `boot.py` (boot app in-process di atas mongomock, klien httpx ber-login, snapshot seed), `make_snapshot.py`, `selftest.py`, `auditpaths.py` (path bersama) |
| `inventaris/` | Pemindai AST + boot nyata -> inventaris koleksi, situs tulis, route, status, job, domain (`run_all.sh`), `manual_coll.json` |
| `authz/` | `authz_matrix.py` (matriks otorisasi tiap route, anon/tanpa-izin/lintas-lingkup), `authz_assert.py` (tes regresi dari matriks) |
| `semgrep/` | `custom.yml` (aturan semgrep khusus) dan `gen_rules.py` (pembangkitnya) |
| `properti/` | Hypothesis stateful AR, uji time-travel (`time_machine`), invarian statis atas snapshot |
| `probe/r1` `r2` `r3` `r4` | Probe per putaran: R1 statis (index dekoratif, `except` menelan posting, RMW), R2 integritas referensi/tanggal, R3 keamanan (BOLA/BOPLA, lingkup), R4 jalur tak-bahagia (konkurensi, retry, kegagalan di tengah, scheduler, batas, impor/backup) |
| `probe/verifikasi_v1` `verifikasi_v2` | Eksperimen verifikasi adversarial (ulang & variasi) |
| `kueri_produksi/` | `uji_kueri.py`: menguji `backend/scripts/audit_impact.py` (kueri baca-saja untuk data produksi) pada data buatan + snapshot seed |

Probe = bahan tindak lanjut T1: tiap probe yang membuktikan temuan dijadikan tes regresi `xfail(strict=True)` di `backend/tests/`
(hilang `xfail` saat perbaikan masuk). Probe ini sendiri bukan bagian CI.

## Prasyarat

- Python 3.11+ dan `pip install mongomock mongomock-motor httpx hypothesis time-machine` plus dependensi backend
  (`backend/requirements.txt`: fastapi, motor, dst.). `hypothesis`/`time-machine` hanya untuk `properti/` dan `probe/r4/nh5_batas.py`;
  `pytest` untuk `authz_assert.py`.
- Opsional: `semgrep` (`semgrep --config scripts/audit_data/semgrep/custom.yml backend`), `gitleaks`.
- Tidak perlu MongoDB.

## Env

| Variabel | Fungsi | Default |
|---|---|---|
| `ERP_REPO` | akar repo yang diaudit (baca-saja) | dua tingkat di atas folder ini |
| `AUDIT_WORK_DIR` | semua keluaran (JSON, snapshot, folder kerja) | `<tmp>/erp_audit` (di luar repo) |
| `AUDIT_IMPACT_PATH` | lokasi `audit_impact.py` | `<ERP_REPO>/backend/scripts/audit_impact.py` |
| `AUDIT_WORKDIR` | override folder upload/backup per skrip (sudah diatur tiap skrip) | `<AUDIT_WORK_DIR>/tmp_<nama_db>` |
| `PYTHON` | interpreter untuk `*.sh` | `python3` |

Tetapkan `PYTHONDONTWRITEBYTECODE=1` agar tidak ada `__pycache__` di repo.

## Cara menjalankan (dari akar repo)

```bash
export PYTHONDONTWRITEBYTECODE=1 AUDIT_WORK_DIR=/tmp/erp_audit
python3 scripts/audit_data/harness/selftest.py          # snapshot seed dibuat otomatis pertama kali (±2,5 menit)
bash scripts/audit_data/inventaris/run_all.sh           # -> $AUDIT_WORK_DIR/inventaris/*.json, ringkasan.md
python3 scripts/audit_data/authz/authz_matrix.py        # butuh inventaris/routes.json; -> $AUDIT_WORK_DIR/authz/
python3 -m pytest -q -p no:cacheprovider scripts/audit_data/authz/authz_assert.py --tb=no   # hasil FAIL = temuan
python3 scripts/audit_data/kueri_produksi/uji_kueri.py  # menguji backend/scripts/audit_impact.py
python3 scripts/audit_data/probe/r3/probe_r3.py         # satu probe; keluaran di $AUDIT_WORK_DIR/r3
python3 scripts/audit_data/probe/r4/nh0_probe.py
bash scripts/audit_data/probe/r4/rerun_all.sh           # R4 penuh (lama)
```

Skrip `probe/r1/*` dan `probe/r2/refs_fields.py` membaca `$AUDIT_WORK_DIR/inventaris/*.json`, jadi jalankan `run_all.sh` dulu.

## Keselamatan

- Semua uji dinamis memakai mongomock in-memory (satu DB per proses, nama `audit_<nama>`, di-drop di akhir); tidak menyambung ke MongoDB
  mana pun. `FEATURE_AI_ENABLED=false`, `ANTHROPIC_API_KEY` dihapus, scheduler mati; `authz_matrix.py` memblokir koneksi keluar.
- Satu-satunya skrip yang menyentuh data produksi adalah `backend/scripts/audit_impact.py` (baca-saja, bukan bagian folder ini);
  `uji_kueri.py` hanya mengujinya di mongomock.
- Repo hanya dibaca. Keluaran tidak boleh masuk repo: selalu lewat `AUDIT_WORK_DIR`.
- Kata sandi demo dibaca harness dari kode seed secara internal; jangan dicetak atau disimpan ke berkas/keluaran.
- Batasan mongomock: bukan MongoDB sungguhan (sebagian agregasi/collation/`$expr` berbeda, tanpa transaksi); harness menyisipkan
  `await asyncio.sleep(0)` di tiap operasi DB agar race muncul seperti di produksi (event loop tunggal).
- Id outlet di seed acak per seed; probe memakainya lewat `app.bind_outlets(globals(), "CFS", ...)`, bukan konstanta.
