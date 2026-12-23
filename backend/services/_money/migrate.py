"""Mesin migrasi uang → integer sen (ADR-0012; docs/money/RENCANA_INTEGER_SEN.md §3), dibangun di F1, dipakai F2–F6.

`migrate_all()` dipanggil `server.lifespan` SEBELUM aplikasi melayani dan TIDAK dibungkus try/except-lanjut: tiap
koleksi di `spec.MONEY_SPEC` dijalankan sebagai `run_migration("money_sen.<koleksi>", mode=ONCE, version=…)`
(buku `schema_migrations`, kunci antar-proses). Galat → dicatat `failed` lalu dilempar → server tidak start.

`backfill(coll, spec)`:
- dokumen dipilih bila `_money_v ≠ versi` (urut `_id`, batch 500); sen = `money.legacy_to_cents(cermin)` (HALF_UP);
  update bersyarat CAS `{_id, _money_v ≠ v, <field/larik lama = nilai yang dibaca>}` → `$set` semua `*_sen` + tanda.
  Dokumen yang berubah di tengah jalan dilewati lalu dicoba ulang (maks. 3 putaran). Cermin rupiah TIDAK diubah.
- nilai tak terbaca (teks bebas, NaN, bool) TIDAK menjadi 0: dihitung + contoh `id` (tanpa nilai), dokumen tidak
  bertanda → migrasi gagal (fail-closed). Kosong → 0 hanya untuk `zero_default`; selain itu field dibiarkan tanpa `_sen`.
- cek akhir sebelum `applied`: per dokumen & per field Σ `legacy_to_cents(cermin)` = Σ `*_sen`; 0 dokumen tanpa tanda;
  `journal_entries`: tiap JE Σ `dr_sen` = Σ `cr_sen` (JE lama tak seimbang yang sudah diperiksa bagian keuangan boleh
  dikecualikan eksplisit lewat env `MONEY_SEN_ACCEPT_UNBALANCED_JE=<id,id>` — tetap dilaporkan).
- `repair=True`: semua dokumen (bertanda atau tidak) yang `*_sen`-nya ≠ cermin dihitung ulang dari cermin, lalu cek
  akhir yang sama (gagal-tertutup). Dipakai setelah rollback lalu maju lagi: kode lama menulis JE/aset tanpa `_sen`
  (dokumen tanpa tanda) atau mengubah cermin tanpa `_sen` (dokumen bertanda, sen basi), sedangkan `money_sen.<koleksi>`
  (ONCE) sudah `applied` sehingga tidak jalan lagi — invarian `money_mirror` gagal dan pembaca `$sum *_sen` salah.
  Jalur operator TANPA ubah kode (`repair_all()`, dicatat di `schema_migrations` sebagai `money_sen.repair.<koleksi>`):
  * env `MONEY_SEN_REPAIR=1` → `migrate_all()` menjalankan repair semua koleksi SEBELUM melayani (sebelum langkah ONCE);
    gagal → server tidak start. Hapus env setelah boot berhasil (tiap boot dengan env = pindai penuh);
  * CLI saat backend berhenti: `python -m services._money.migrate --repair`
    (`docker compose run --rm backend python -m services._money.migrate --repair`) — sama dengan env; exit 1 bila gagal.
  Menaikkan `CollSpec.version` juga menjalankan backfill penuh dengan hasil yang sama (butuh rilis kode).
- `preview()` (`python -m services._money.migrate --check`): uji kering baca-saja sebelum rilis; `mirror_report()`:
  invarian harian `money_mirror` (`services/data_invariants.py`).
"""
from __future__ import annotations

import logging
import os
from functools import partial
from typing import Any, Optional

from pymongo import UpdateOne

from core.db import get_db
from core.money import MoneyError, cents_to_float, legacy_to_cents, sen_field
from core.money_guard import money_guard_bypass
from services._money.spec import MARK, MONEY_SPEC, CollSpec

logger = logging.getLogger("aurora.money_migrate")

BATCH = 500
ROUNDS = 3
SAMPLE = 10


class MoneyMigrationError(RuntimeError):
    """Backfill/verifikasi sen gagal — startup dihentikan (pesan tanpa nilai uang, hanya jumlah & contoh id)."""


class _Unreadable(Exception):
    def __init__(self, path: str):
        super().__init__(path)
        self.path = path


def _cents(value: Any, path: str, spec: CollSpec) -> Optional[int]:
    if _blank(value):
        return 0 if path in spec.zero_default else None
    try:
        return legacy_to_cents(value)
    except (MoneyError, TypeError, ValueError):
        raise _Unreadable(path) from None


def _heads(spec: CollSpec) -> list[str]:
    """Field larik tingkat atas (`employees` untuk `employees` dan `employees.allowances`) — untuk proyeksi & CAS."""
    return list(dict.fromkeys(a.split(".")[0] for a in spec.arrays))


def _empty(v: Any) -> bool:
    return v is None or (isinstance(v, str) and not v.strip())


def _leaf_rows(rows: list, parts: list[str], arr: str) -> list[dict]:
    """Baris pada larik bersarang `parts` di bawah `rows` (F5: `employees.allowances`). Larik anak disalin (dokumen
    asli tidak diubah) lalu dipasang kembali pada baris induk yang sudah berupa salinan."""
    out = rows
    for part in parts:
        nxt: list = []
        for row in out:
            child = row.get(part)
            if child is None:
                continue
            if not isinstance(child, list) or not all(isinstance(r, dict) for r in child):
                raise _Unreadable(arr)
            row[part] = [dict(r) for r in child]
            nxt.extend(row[part])
        out = nxt
    return out


def converted(doc: dict, spec: CollSpec) -> tuple[dict, dict[str, int]]:
    """(`$set` sen untuk dokumen, {path: sen}) dari cermin rupiah dokumen. `_Unreadable` bila ada nilai tak terbaca."""
    upd: dict = {}
    vals: dict[str, int] = {}
    for f in spec.scalars:
        c = _cents(doc.get(f), f, spec)
        if c is not None:
            upd[sen_field(f)] = vals[f] = c
    for arr in sorted(spec.arrays, key=lambda a: a.count(".")):    # induk dulu, larik bersarang sesudahnya
        fs = spec.arrays[arr]
        head, *rest = arr.split(".")
        if head not in upd:
            rows = doc.get(head)
            if rows is None:
                continue
            if not isinstance(rows, list) or not all(isinstance(r, dict) for r in rows):
                raise _Unreadable(head)
            upd[head] = [dict(r) for r in rows]
        for f in fs:
            vals[f"{arr}.{f}"] = 0
        for row in _leaf_rows(upd[head], rest, arr):
            for f in fs:
                path = f"{arr}.{f}"
                c = _cents(row.get(f), path, spec)
                if c is not None:
                    row[sen_field(f)] = c
                    vals[path] += c
    return upd, vals


def with_sen(doc: dict, spec: CollSpec, base: Optional[dict] = None) -> dict:
    """Penulis generik (impor Data Management, F7b): dokumen/isi `$set` siap tulis ke koleksi sen. `*_sen` & tanda
    SELALU dihitung ulang dari cermin rupiah dokumen hasil gabung (`base` = dokumen tersimpan pada mode merge) —
    `*_sen`/tanda bawaan berkas diabaikan (bisa basi atau diubah tangan). Nilai tak terbaca → `MoneyError(path)`
    (fail-closed, tidak menjadi 0); pesan tanpa nilai uang."""
    scalars_sen = {sen_field(f) for f in spec.scalars}
    clean = {k: v for k, v in doc.items() if k != MARK and k not in scalars_sen}
    for arr, fs in spec.arrays.items():
        head, *rest = arr.split(".")
        rows = clean.get(head)
        if not isinstance(rows, list) or not all(isinstance(r, dict) for r in rows):
            continue                                    # bentuk salah → converted() di bawah menolak
        clean[head] = rows = [dict(r) for r in rows]
        try:
            leaves = _leaf_rows(rows, rest, arr)
        except _Unreadable as e:
            raise MoneyError(e.path) from None
        for row in leaves:
            for f in fs:
                row.pop(sen_field(f), None)
    try:
        upd, _vals = converted({**(base or {}), **clean}, spec)
    except _Unreadable as e:
        raise MoneyError(e.path) from None
    # F8 bertahap (ADR-0015): cermin rupiah diturunkan dari sen yang baru dihitung (nilai > 2 desimal di berkas →
    # dibulatkan HALF_UP sekali, sama dengan sen) — lolos penjaga tulis `core.money_guard` tanpa bypass.
    for f in spec.scalars:
        if upd.get(sen_field(f)) is not None:
            upd[f] = cents_to_float(upd[sen_field(f)])
    for arr, fs in spec.arrays.items():
        head, *rest = arr.split(".")
        if isinstance(upd.get(head), list):
            for row in _leaf_rows(upd[head], rest, arr):
                for f in fs:
                    if isinstance(row.get(sen_field(f)), int):
                        row[f] = cents_to_float(row[sen_field(f)])
    # Skalar kosong (None/"") bukan `zero_default`: `_sen` ditulis None berpasangan — pada `$set` parsial cermin tanpa `_sen`
    # ditolak penjaga (impor merge dokumen ber-`approved_amount` null dulu 500), dan sen lama tidak tertinggal basi.
    empty = {sen_field(f): None for f in spec.scalars if f in clean and sen_field(f) not in upd}
    return {**clean, **upd, **empty, MARK: spec.version}


def _stored(doc: dict, spec: CollSpec) -> dict[str, Optional[int]]:
    """{path: Σ *_sen tersimpan} (None = field sen tidak ada). Baris larik yang cerminnya kosong (bukan `zero_default`)
    memang tanpa `_sen` — tidak dihitung (mis. `employees[].pph21_bruto` = None)."""
    out: dict[str, Optional[int]] = {f: doc.get(sen_field(f)) for f in spec.scalars}
    for arr, fs in spec.arrays.items():
        head, *rest = arr.split(".")
        rows = doc.get(head)
        if not isinstance(rows, list):
            for f in fs:
                out[f"{arr}.{f}"] = None
            continue
        try:
            leaf = _leaf_rows([dict(r) for r in rows if isinstance(r, dict)], rest, arr)
        except _Unreadable:
            leaf = None
        for f in fs:
            path = f"{arr}.{f}"
            if leaf is None:
                out[path] = None
                continue
            vs = [r.get(sen_field(f)) for r in leaf if path in spec.zero_default or not _empty(r.get(f))]
            out[path] = None if any(v is None for v in vs) else sum(vs)
    return out


def _blank(value: Any) -> bool:
    return value is None or (isinstance(value, str) and not value.strip())


def _cas_filter(doc: dict, spec: CollSpec, *, repair: bool) -> dict:
    flt: dict = {"_id": doc["_id"], **{f: doc.get(f) for f in spec.scalars}, **{a: doc.get(a) for a in _heads(spec)}}
    if not repair:
        flt[MARK] = {"$ne": spec.version}
    return flt


async def backfill(coll: str, spec: CollSpec, *, repair: bool = False) -> dict:
    """Mesin migrasi membaca cermin lama apa adanya dan menulis `*_sen` saja → akses mentah (ADR-0015)."""
    with money_guard_bypass(f"migrasi money_sen.{coll}{' (repair)' if repair else ''}: baca cermin lama, tulis *_sen"):
        return await _backfill(coll, spec, repair=repair)


async def _backfill(coll: str, spec: CollSpec, *, repair: bool = False) -> dict:
    db = get_db()[coll]
    proj = {"_id": 1, "id": 1, MARK: 1, **{f: 1 for f in spec.scalars}, **{a: 1 for a in _heads(spec)},
            **{sen_field(f): 1 for f in spec.scalars}}
    unreadable: dict[Any, str] = {}
    changed = 0
    for _round in range(ROUNDS):
        retry = 0
        last = None
        while True:
            q: dict = {} if repair else {MARK: {"$ne": spec.version}}
            if last is not None:
                q["_id"] = {"$gt": last}
            batch = await db.find(q, proj).sort("_id", 1).limit(BATCH).to_list(BATCH)
            if not batch:
                break
            ops = []
            for doc in batch:
                last = doc["_id"]
                if doc["_id"] in unreadable:
                    continue
                try:
                    upd, vals = converted(doc, spec)
                except _Unreadable as e:
                    unreadable[doc["_id"]] = f"{doc.get('id') or doc['_id']} ({e.path})"
                    continue
                if repair and doc.get(MARK) == spec.version and _stored(doc, spec) == {
                        p: vals.get(p) for p in spec.fields()}:
                    continue
                ops.append(UpdateOne(_cas_filter(doc, spec, repair=repair), {"$set": {**upd, MARK: spec.version}}))
            if ops:                     # satu round-trip per batch; update bersyarat (CAS) per dokumen
                res = await db.bulk_write(ops, ordered=False)
                changed += res.modified_count
                retry += len(ops) - res.matched_count      # dokumen berubah sejak dibaca → putaran berikut
        if not retry:
            break
    report = await _verify(coll, spec)
    report.update({"changed": changed, "repair": repair})
    if unreadable:
        report["unreadable"] = len(unreadable)
        report["unreadable_ids"] = list(unreadable.values())[:SAMPLE]
    problems = [f"{k}={report[k]}" for k in ("unreadable", "unmarked", "mismatch", "unbalanced") if report.get(k)]
    if problems:
        ids = report.get("unreadable_ids") or report.get("mismatch_ids") or report.get("unbalanced_ids") or []
        raise MoneyMigrationError(f"money_sen.{coll}: {', '.join(problems)} — contoh id: {', '.join(map(str, ids))}. "
                                  "Perbaiki data (nilai harus angka rupiah) lalu jalankan ulang; lihat ADR-0012.")
    logger.info("money_sen.%s: %s", coll, report)
    return report


async def verify(coll: str, spec: CollSpec) -> dict:
    """Cek akhir: tanda versi, Σ cermin (sen) = Σ `*_sen` per field & per dokumen, JE seimbang dalam sen. Cermin
    TERSIMPAN dibaca mentah (tanpa hidrasi dari sen — ADR-0015), kalau tidak selisih tak pernah terlihat."""
    with money_guard_bypass(f"verifikasi money_sen.{coll}: banding cermin tersimpan vs *_sen"):
        return await _verify(coll, spec)


async def _verify(coll: str, spec: CollSpec) -> dict:
    db = get_db()[coll]
    accepted = {x.strip() for x in os.environ.get("MONEY_SEN_ACCEPT_UNBALANCED_JE", "").split(",") if x.strip()}
    legacy_sum: dict[str, int] = {p: 0 for p in spec.fields()}
    sen_sum: dict[str, int] = {p: 0 for p in spec.fields()}
    out: dict = {"scanned": 0, "unmarked": 0, "mismatch": 0, "unbalanced": 0}
    mismatch_ids: list = []
    unmarked_ids: list = []
    unbalanced_ids: list = []
    accepted_hit: list = []
    async for doc in db.find({}, {"_id": 1, "id": 1, MARK: 1, **{f: 1 for f in spec.scalars},
                                  **{sen_field(f): 1 for f in spec.scalars}, **{a: 1 for a in _heads(spec)}}):
        out["scanned"] += 1
        if doc.get(MARK) != spec.version:
            out["unmarked"] += 1
            if len(unmarked_ids) < SAMPLE:
                unmarked_ids.append(doc.get("id") or str(doc["_id"]))
            continue
        try:
            _upd, vals = converted(doc, spec)
        except _Unreadable:
            out["mismatch"] += 1
            continue
        stored = _stored(doc, spec)
        bad = False
        for p in spec.fields():
            if vals.get(p) != stored.get(p):
                bad = True
            legacy_sum[p] += vals.get(p) or 0
            sen_sum[p] += stored.get(p) or 0
        if bad:
            out["mismatch"] += 1
            if len(mismatch_ids) < SAMPLE:
                mismatch_ids.append(doc.get("id") or str(doc["_id"]))
        if coll == "journal_entries" and (stored.get("lines.dr") or 0) != (stored.get("lines.cr") or 0):
            if doc.get("id") in accepted:
                accepted_hit.append(doc["id"])
            else:
                out["unbalanced"] += 1
                if len(unbalanced_ids) < SAMPLE:
                    unbalanced_ids.append(doc.get("id") or str(doc["_id"]))
    if legacy_sum != sen_sum:
        out["mismatch"] = out["mismatch"] or 1
    out["sum_sen"] = sen_sum
    if mismatch_ids:
        out["mismatch_ids"] = mismatch_ids
    if unmarked_ids:
        out["unmarked_ids"] = unmarked_ids
    if unbalanced_ids:
        out["unbalanced_ids"] = unbalanced_ids
    if accepted_hit:
        out["unbalanced_accepted"] = accepted_hit[:SAMPLE]
    return out


async def mirror_report() -> dict[str, dict]:
    """Invarian harian `money_mirror` (`services/data_invariants.py`): per koleksi `MONEY_SPEC` jumlah dokumen tanpa tanda
    (penulis yang tidak menulis sen), `*_sen` ≠ cermin, JE tak seimbang dalam sen (toleransi 0) + contoh id. {} per
    koleksi = cocok."""
    out: dict[str, dict] = {}
    with money_guard_bypass("invarian money_mirror: banding cermin tersimpan vs *_sen semua koleksi MONEY_SPEC"):
        for coll, spec in MONEY_SPEC.items():
            out[coll] = await _verify(coll, spec)
    for coll, r in list(out.items()):
        bad = {k: r[k] for k in ("unmarked", "mismatch", "unbalanced") if r.get(k)}
        if bad:
            bad["ids"] = (r.get("unmarked_ids") or r.get("mismatch_ids") or r.get("unbalanced_ids") or [])[:5]
        out[coll] = bad
    return out


async def preview() -> dict[str, dict]:
    """Uji kering SEBELUM rilis (tanpa menulis): dokumen yang akan membuat migrasi gagal — nilai tak terbaca, JE tak
    seimbang dalam sen (di luar `MONEY_SEN_ACCEPT_UNBALANCED_JE`). `python -m services._money.migrate --check`."""
    with money_guard_bypass("uji kering money_sen --check: baca cermin lama apa adanya"):
        return await _preview()


async def _preview() -> dict[str, dict]:
    accepted = {x.strip() for x in os.environ.get("MONEY_SEN_ACCEPT_UNBALANCED_JE", "").split(",") if x.strip()}
    out: dict[str, dict] = {}
    for coll, spec in MONEY_SPEC.items():
        r: dict = {"scanned": 0, "unreadable": 0, "unbalanced": 0, "ids": []}
        async for doc in get_db()[coll].find({}, {"_id": 1, "id": 1, **{f: 1 for f in spec.scalars},
                                                  **{a: 1 for a in _heads(spec)}}):
            r["scanned"] += 1
            try:
                _upd, vals = converted(doc, spec)
            except _Unreadable as e:
                r["unreadable"] += 1
                r["ids"].append(f"{doc.get('id') or doc['_id']} ({e.path})")
                continue
            if coll == "journal_entries" and vals.get("lines.dr", 0) != vals.get("lines.cr", 0) and \
                    doc.get("id") not in accepted:
                r["unbalanced"] += 1
                r["ids"].append(str(doc.get("id") or doc["_id"]))
        r["ids"] = r["ids"][:SAMPLE]
        out[coll] = r
    return out


REPAIR_ENV = "MONEY_SEN_REPAIR"


def repair_requested() -> bool:
    """Env `MONEY_SEN_REPAIR` = 1/true/yes/on → boot menjalankan mode repair (jalur operator setelah rollback)."""
    return os.environ.get(REPAIR_ENV, "").strip().lower() in ("1", "true", "yes", "on")


async def repair_all() -> dict:
    """Mode repair untuk semua koleksi `MONEY_SPEC` (`backfill(repair=True)` + cek akhir yang sama; gagal → dilempar).
    Tiap koleksi dicatat di `schema_migrations` sebagai `money_sen.repair.<koleksi>` (mode every_boot: jalan tiap kali
    diminta; `history` memuat run yang mengubah data atau gagal)."""
    from core.migrations import EVERY_BOOT, run_migration
    out = {}
    for coll, spec in MONEY_SPEC.items():
        out[coll] = await run_migration(f"money_sen.repair.{coll}", partial(backfill, coll, spec, repair=True),
                                        mode=EVERY_BOOT, version=spec.version,
                                        title=f"ADR-0012: repair {coll} (*_sen = cermin rupiah)")
    logger.warning("money_sen repair selesai: %s",
                   {c: (r or {}).get("changed") for c, r in out.items()})
    return out


async def migrate_all(*, repair: Optional[bool] = None) -> dict:
    """Semua koleksi `MONEY_SPEC`, berurutan — dipanggil `server.lifespan` sebelum melayani (tanpa try/except).

    `repair` (bawaan: env `MONEY_SEN_REPAIR`) → `repair_all()` DULU (hasil di kunci `"repair"`), baru langkah ONCE: dokumen
    bertanda dengan sen basi akan menggagalkan cek akhir backfill biasa bila versi baru belum diterapkan."""
    from core.migrations import ONCE, run_migration
    out: dict = {}
    if repair_requested() if repair is None else repair:
        logger.warning("%s aktif: mode repair `*_sen` dari cermin rupiah untuk %s — hapus env setelah boot berhasil",
                       REPAIR_ENV, ", ".join(MONEY_SPEC))
        out["repair"] = await repair_all()
    for coll, spec in MONEY_SPEC.items():
        out[coll] = await run_migration(f"money_sen.{coll}", partial(backfill, coll, spec), mode=ONCE,
                                        version=spec.version, title=f"ADR-0012: {coll} → integer sen")
    return out


USAGE = ("pemakaian: python -m services._money.migrate --check   (uji kering baca-saja sebelum rilis)\n"
         "           python -m services._money.migrate --repair  (backend berhenti: *_sen = cermin rupiah, setelah rollback)")


def cli(argv: list[str]) -> int:
    """`--check` → `preview()` (exit 1 bila ada yang akan menggagalkan migrasi); `--repair` → `migrate_all(repair=True)`
    (sama dengan boot ber-env `MONEY_SEN_REPAIR=1`; exit 1 + pesan bila cek akhir gagal). Laporan JSON ke stdout."""
    import asyncio
    import json
    import sys

    if argv not in (["--check"], ["--repair"]):
        print(USAGE, file=sys.stderr)
        return 2

    async def _main() -> int:
        from core.db import close_db, init_db
        await init_db()
        try:
            if argv == ["--check"]:
                rep = await preview()
                code = 1 if any(r["unreadable"] or r["unbalanced"] for r in rep.values()) else 0
            else:
                try:
                    rep, code = await migrate_all(repair=True), 0
                except MoneyMigrationError as e:
                    print(f"repair gagal: {e}", file=sys.stderr)
                    return 1
        finally:
            await close_db()
        print(json.dumps(rep, indent=1, default=str))
        return code

    return asyncio.run(_main())


if __name__ == "__main__":
    import sys
    sys.exit(cli(sys.argv[1:]))
