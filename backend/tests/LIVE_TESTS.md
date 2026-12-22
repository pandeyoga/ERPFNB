# Tes `live` — terhadap stack hidup

Berkas bermarker `pytestmark = pytest.mark.live` memanggil backend yang **sedang berjalan** (HTTP) dengan
**data demo** (`seed/seed_demo.py`) dan sebagian juga MongoDB langsung. Tes ini tidak ikut CI; CI hanya menjalankan
daftar tes offline di `.github/workflows/ci.yml` (job "Backend (tes offline)"). Tanpa permintaan eksplisit,
`pytest` melewati (skip) semua tes `live` — jadi `python -m pytest tests/` aman dijalankan tanpa server.

`scripts/check_ci_tests.py` (job CI "Audit") gagal bila ada `backend/tests/**/test_*.py` yang tidak ada di daftar
CI **dan** tidak bermarker `live`. Tes baru sebaiknya offline (mongomock + `tests/inprocess_api.py`) lalu masuk
daftar CI; `live` hanya untuk yang memang butuh stack nyata.

## Menjalankan

1. Jalankan stack lokal (`docs/LOCAL_SETUP.md`): MongoDB replica set + `uvicorn server:app --port 8001`.
2. Isi data demo **di database uji/sekali pakai** (bukan produksi): `python -m seed.seed_demo` (akun: `docs/LOCAL_SETUP.md` §8).
3. Dari `backend/`:

```bash
RUN_LIVE_TESTS=1 TEST_BACKEND_URL=http://localhost:8001 python -m pytest -q -m live tests/
# atau satu berkas:
python -m pytest -q --run-live tests/test_journal.py
```

- URL backend: `TEST_BACKEND_URL` › `REACT_APP_BACKEND_URL` › `frontend/.env` › `http://localhost:8001`
  (`tests/live_env.py`; `conftest.py` memakai `TEST_BACKEND_URL`).
- Sebagian tes menulis data. `conftest._preserve_demo_db` memotret DB sebelum sesi dan memulihkannya sesudahnya bila
  `mongodump`/`mongorestore` tersedia dan `MONGO_URL`/`DB_NAME` (env atau `backend/.env`) terisi; tanpa itu data uji
  tertinggal — pakai DB sekali pakai.
- Rate limit login bisa memicu 429 bila banyak berkas dijalankan sekaligus; jalankan per berkas bila perlu.

## Triase 2026-12 (35 berkas lama di luar CI)

| Berkas | Keputusan |
|---|---|
| `test_api_structure.py`, `test_auth.py`, `test_payment_list_status_multi.py`, `test_reservation_deposits_report.py`, `unit/test_audit_2026_10_ledger.py` | diubah ke offline → masuk CI |
| `test_smoke_iteration10.py` | dihapus — health + login (termasuk akun demo) diuji `.github/scripts/deploy-e2e.sh`, isi seed demo `test_p2_seed_demo.py`, halaman modul E2E `frontend/e2e/portals.spec.mjs` |
| 29 berkas lainnya | `live` (alur bisnis lintas peran, laporan & ekspor atas data demo, regresi audit lama) |
