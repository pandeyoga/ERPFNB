#!/usr/bin/env python3
"""Latihan pulih & pemulihan backup ke database BARU (audit data 2026-12-12 P1-14 / L-21 / R4-32 / R4-33).

Dipanggil `deploy/restore-drill.sh` (di dalam container backend); bisa juga manual. Tidak pernah menulis ke database
aktif: `restore` hanya mengisi database baru yang kosong, `verify` hanya membaca.

    python scripts/restore_drill.py verify --db fnb_erp_drill --compare-db fnb_erp --restore-log mongorestore.log
    python scripts/restore_drill.py restore --archive fnb-backup-fnb_erp-20261212-101500.tar.gz --target fnb_erp_drill

`verify` memeriksa (lihat `services.backup_service.verify_database`):
  1. log mongorestore: 0 dokumen gagal; jumlah dokumen per koleksi di arsip = jumlah di database hasil pulih;
  2. pembanding database aktif (`--compare-db`): koleksi yang berisi di DB aktif tetapi kosong di hasil pulih → peringatan;
  3. jurnal posted seimbang & ≥ 2 baris (`_finance.balances.unbalanced_journals`);  4. ada pengguna aktif;
  5. ringkasan `schema_diagnose` (baca-saja; kunci kembar, referensi yatim, tipe campur) → peringatan.
Laporan hanya berisi nama koleksi & angka (tanpa isi dokumen). Exit: 0 lulus · 1 gagal · 2 galat koneksi/argumen.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import re
import sys
from pathlib import Path
from typing import Optional

_HERE = Path(globals().get("__file__") or "")
_BACKEND_DIR = _HERE.resolve().parent.parent if _HERE.suffix == ".py" and _HERE.is_file() else Path.cwd()
if str(_BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(_BACKEND_DIR))

# mongorestore (database-tools 100.x): "finished restoring db.coll (12 documents, 0 failures)" per koleksi — versi
# baru membungkus namespace dengan backtick: "finished restoring `db.coll` (...)" — dan
# "12 document(s) restored successfully. 0 document(s) failed to restore." di akhir.
_FINISHED = re.compile(r"finished restoring ([^\s()]+) \((\d+) documents?, (\d+) failures?\)")
_TOTAL = re.compile(r"(\d+) document\(s\) restored successfully\. (\d+) document\(s\) failed to restore")


def parse_restore_log(text: str) -> dict:
    """→ {"collections": {koleksi: n}, "failures": n, "restored": n|None, "parsed": bool}. Nama DB dibuang."""
    colls: dict[str, int] = {}
    fails = 0
    for ns, n, f in _FINISHED.findall(text or ""):
        ns = ns.strip("`'\"")
        coll = ns.split(".", 1)[1] if "." in ns else ns
        colls[coll] = colls.get(coll, 0) + int(n)
        fails += int(f)
    total = _TOTAL.findall(text or "")
    restored = None
    if total:
        restored, tf = int(total[-1][0]), int(total[-1][1])
        fails = max(fails, tf)
    return {"collections": colls, "failures": fails, "restored": restored, "parsed": bool(colls or total)}


def schema_summary(sync_db, *, time_budget_s: float = 300) -> dict:
    """Ringkasan `schema_diagnose.collect` (baca-saja, hanya angka) → check `schema` berstatus ok/warn."""
    from scripts import schema_diagnose as sd
    rep = sd.collect(sync_db, sample=200, time_budget_s=time_budget_s, full_scan=True)
    dup = sum(d.get("groups", 0) for f in rep.get("duplicate_keys", {}).values() for d in f.values())
    orphans = sum(int(r.get("orphans") or 0) for r in rep.get("orphans") or [])
    mixed = len((rep.get("flags") or {}).get("mixed_types") or [])
    errors = sum((rep.get("meta") or {}).get("errors", {}).values())
    detail = f"kunci kembar {dup} kelompok, referensi yatim {orphans} (sampel), tipe campur {mixed} field"
    if errors:
        detail += f", {errors} kueri diagnosa gagal"
    return {"id": "schema", "label": "Diagnosa skema (schema_diagnose)", "status": "warn" if dup or errors else "ok",
            "detail": detail, "duplicate_key_groups": dup, "orphans": orphans, "mixed_types": mixed}


def render(report: dict) -> str:
    mark = {"ok": "OK  ", "warn": "WARN", "fail": "GAGAL"}
    lines = [f"# Laporan latihan pulih — database {report['db']}", "",
             f"Hasil: {'LULUS' if report['ok'] else 'GAGAL'}"]
    if report.get("compare_db"):
        lines.append(f"Pembanding: {report['compare_db']}")
    if report.get("archive"):
        lines.append(f"Arsip: {report['archive']}")
    lines.append("")
    for c in report["checks"]:
        lines.append(f"[{mark.get(c['status'], c['status'])}] {c['label']}: {c['detail']}")
    mm = next((c.get("mismatch") for c in report["checks"] if c["id"] == "counts" and c.get("mismatch")), None)
    if mm:
        lines += ["", "Koleksi yang jumlahnya beda dari arsip:"]
        lines += [f"  {k}: arsip {v['arsip']} · hasil {v['hasil']}" for k, v in sorted(mm.items())[:50]]
    lines += ["", "Jumlah dokumen per koleksi (hasil pulih):"]
    lines += [f"  {k}: {v}" for k, v in sorted(report["counts"].items()) if v]
    return "\n".join(lines) + "\n"


async def run_verify(db, *, reference_db=None, restore_log: Optional[str] = None,
                     expected: Optional[dict] = None, sync_db=None) -> dict:
    """Gabungan pemeriksaan untuk satu database hasil pulih (dipakai CLI & tes)."""
    from services import backup_service as bs
    log = parse_restore_log(restore_log) if restore_log is not None else None
    if expected is None and log and log["collections"]:
        expected = log["collections"]
    reference = None
    if reference_db is not None:
        reference = {n: await reference_db[n].count_documents({})
                     for n in await reference_db.list_collection_names() if not n.startswith("system.")}
    res = await bs.verify_database(db, expected=expected, reference=reference)
    checks = res["checks"]
    if log is not None:
        if not log["parsed"]:
            checks.insert(0, {"id": "mongorestore", "label": "Log mongorestore", "status": "warn",
                              "detail": "ringkasan mongorestore tidak terbaca — jumlah per koleksi tidak dicocokkan"})
        else:
            checks.insert(0, {"id": "mongorestore", "label": "Log mongorestore",
                              "status": "fail" if log["failures"] else "ok",
                              "detail": f"{log['restored'] if log['restored'] is not None else sum(log['collections'].values())}"
                                        f" dokumen dipulihkan, {log['failures']} gagal"})
    if sync_db is not None:
        try:
            checks.append(schema_summary(sync_db))
        except Exception as e:  # noqa: BLE001 — diagnosa skema hanya pelengkap
            checks.append({"id": "schema", "label": "Diagnosa skema (schema_diagnose)", "status": "warn",
                           "detail": f"tidak bisa dijalankan: {type(e).__name__}"})
    return {"db": getattr(db, "name", "?"), "compare_db": getattr(reference_db, "name", None),
            "ok": not any(c["status"] == "fail" for c in checks), "checks": checks, "counts": res["counts"],
            "je": res["je"]}


def _connection(db_name: Optional[str]):
    from scripts.schema_diagnose import resolve_connection
    return resolve_connection(None, db_name)


def _clients(url: str):
    from motor.motor_asyncio import AsyncIOMotorClient
    from pymongo import MongoClient
    kw = {"uuidRepresentation": "standard", "serverSelectionTimeoutMS": 10_000}
    return AsyncIOMotorClient(url, **kw), MongoClient(url, appname="restore-drill", **kw)


async def _cmd_verify(args) -> int:
    url, live, _ = _connection(None)
    aclient, sclient = _clients(url)
    try:
        sclient.admin.command("ping")
    except Exception as e:  # noqa: BLE001
        print(f"Gagal terhubung ke MongoDB: {type(e).__name__}", file=sys.stderr)
        return 2
    if args.db not in sclient.list_database_names():
        print(f"Database {args.db} tidak ada", file=sys.stderr)
        return 1
    log = None
    if args.restore_log:
        log = sys.stdin.read() if args.restore_log == "-" else Path(args.restore_log).read_text(errors="replace")
    expected = json.loads(Path(args.expect_json).read_text()) if args.expect_json else None
    report = await run_verify(aclient[args.db], reference_db=aclient[args.compare_db] if args.compare_db else None,
                              restore_log=log, expected=expected,
                              sync_db=None if args.no_schema else sclient[args.db])
    report["archive"] = args.archive_label
    text = render(report)
    sys.stdout.write(text)
    if args.report:
        Path(args.report).write_text(text, encoding="utf-8")
    if args.json:
        Path(args.json).write_text(json.dumps(report, indent=1, ensure_ascii=False, default=str), encoding="utf-8")
    return 0 if report["ok"] else 1


async def _cmd_restore(args) -> int:
    from services import backup_service as bs
    url, live, _ = _connection(None)
    if not bs.is_scratch_db_name(args.target, live):
        print(f"Nama database tujuan {args.target!r} ditolak: harus {bs.drill_db_name(live)} atau "
              f"{bs.base_db_name(live)}_rYYYYmmddHHMM dan bukan database aktif ({live})", file=sys.stderr)
        return 2
    aclient, _ = _clients(url)
    try:
        res = await bs.restore_to_new_database(aclient[args.target], args.archive)
    except bs.BackupError as e:
        print(f"Pemulihan ditolak: {e}", file=sys.stderr)
        return 1
    if args.expect_out:
        Path(args.expect_out).write_text(json.dumps(res["expected"]), encoding="utf-8")
    print(f"{sum(res['restored'].values())} document(s) restored successfully. "
          f"{len(res['errors'])} collection(s) with errors.")
    for c, err in res["errors"].items():
        print(f"  {c}: {err}", file=sys.stderr)
    return 1 if res["errors"] else 0


def main(argv: Optional[list[str]] = None) -> int:
    ap = argparse.ArgumentParser(description="Latihan pulih / pemulihan ke database baru (baca-saja untuk DB aktif)")
    sub = ap.add_subparsers(dest="cmd", required=True)
    v = sub.add_parser("verify", help="verifikasi database hasil pulih")
    v.add_argument("--db", required=True)
    v.add_argument("--compare-db", help="database aktif sebagai pembanding jumlah")
    v.add_argument("--restore-log", help="log mongorestore ('-' = stdin) untuk mencocokkan jumlah per koleksi")
    v.add_argument("--expect-json", help="JSON {koleksi: jumlah} (keluaran `restore --expect-out`)")
    v.add_argument("--archive-label", help="nama arsip untuk laporan")
    v.add_argument("--report", help="tulis laporan teks ke file ini")
    v.add_argument("--json", help="tulis laporan JSON ke file ini")
    v.add_argument("--no-schema", action="store_true", help="lewati diagnosa skema")
    r = sub.add_parser("restore", help="pulihkan arsip aplikasi (.tar.gz) ke database BARU yang kosong")
    r.add_argument("--archive", required=True)
    r.add_argument("--target", required=True)
    r.add_argument("--expect-out", help="tulis jumlah dokumen per koleksi menurut arsip (JSON)")
    args = ap.parse_args(argv)
    return asyncio.run(_cmd_verify(args) if args.cmd == "verify" else _cmd_restore(args))


if __name__ == "__main__":
    sys.exit(main())
