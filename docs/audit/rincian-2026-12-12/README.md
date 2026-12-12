# Rincian audit data 2026-12-12

Laporan utama:
- Putaran 1 (gejala): [`../2026-12-12-audit-data.md`](../2026-12-12-audit-data.md)
- Putaran 2 (sebab & standar) + verifikasi + konsolidasi akhir: [`../2026-12-12-audit-data-lanjutan.md`](../2026-12-12-audit-data-lanjutan.md)
- Metodologi & prompt yang diikuti: [`../metodologi/`](../metodologi/)

| Folder | Isi |
|---|---|
| `inventaris/` | Ringkasan inventaris mesin-terbaca (route, koleksi, situs tulis, status, job) + matriks cakupan kosong |
| `putaran1/` | A1 keuangan, A2 operasi, A3 SDM & platform (statis), B profil empiris, C fitur rencana; matriks per domain; matriks cakupan terisi |
| `putaran2/` | R1 akar & standar, R2 relasi & siklus hidup, R3 keamanan data, R4 jalur tidak bahagia (FMEA), R5 desain ideal fitur rencana, R6 pemindai otomatis (tambahan) |
| `verifikasi/` | Dua verifikasi adversarial: V1 uang/operasi, V2 keamanan/platform |
| `produksi/` | Cara menjalankan `backend/scripts/audit_impact.py` (kueri agregat baca-saja untuk mengukur dampak di produksi) |

## Tentang `KERJA/...` di laporan rinci

`KERJA` = folder kerja sementara audit (di luar repo, tidak disimpan). Skrip yang relevan sudah dikemas ke repo; keluaran
mentah (JSON/log) bisa dibuat ulang ke `$AUDIT_WORK_DIR` (lihat [`scripts/audit_data/README.md`](../../../scripts/audit_data/README.md)).

| Di laporan | Di repo |
|---|---|
| `KERJA/harness/boot.py` | `scripts/audit_data/harness/` |
| `KERJA/inventaris/tools/`, `KERJA/inventaris/*.json` | `scripts/audit_data/inventaris/` (`run_all.sh` membuat ulang JSON) |
| `KERJA/r6/authz_*` | `scripts/audit_data/authz/` |
| `KERJA/r6/rules/`, `KERJA/r6/prop/` | `scripts/audit_data/semgrep/`, `scripts/audit_data/properti/` |
| `KERJA/r1/`, `KERJA/r2/`, `KERJA/keamanan/`, `KERJA/nonhappy/` | `scripts/audit_data/probe/r1`, `r2`, `r3`, `r4` |
| `KERJA/verifikasi/v1/`, `KERJA/verifikasi/v2/` | `scripts/audit_data/probe/verifikasi_v1`, `verifikasi_v2` |
| `KERJA/produksi/audit_impact.py`, `uji_kueri.py` | `backend/scripts/audit_impact.py`, `scripts/audit_data/kueri_produksi/uji_kueri.py` |
| `KERJA/putaran1/{A1,B,C}/`, `KERJA/A2/`, `KERJA/A3/` | tidak disimpan (eksperimen putaran 1; temuan yang dipakai diulang verifikator di `probe/verifikasi_v1`/`_v2`) |

Keluaran mentah tidak disimpan karena berukuran besar dan sebagian berisi data uji; hasil yang relevan sudah dikutip di laporan.
