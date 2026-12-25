#!/usr/bin/env python3
"""Ukur dampak NYATA temuan audit data di produksi — KUERI AGREGAT BACA-SAJA (Prompt 12, audit 12 Des 2026).

Audit putaran 1 (laporan gabungan E-01..E-75) hanya memakai data demo. Skrip ini menjawab "berapa banyak dokumen dan
berapa rupiah yang benar-benar terdampak di produksi", satu kueri per temuan yang bisa diukur. Gaya, argumen dan
penanganan `maxTimeMS` mengikuti `backend/scripts/schema_diagnose.py`.

JAMINAN PRIVASI & KESELAMATAN
- HANYA agregat: `count_documents` dan `aggregate` ($match/$group/$unwind/$facet/$count/$lookup/$addFields/$project/
  $sort/$limit). Keluaran = nama koleksi/field, angka, kosakata status/satuan, dan maksimal 5 `id` internal (UUID)
  per kueri sebagai contoh — TANPA nama, NIK, telepon, email, nomor rekening, nomor faktur pajak, nomor invoice.
  Matikan contoh dengan `--no-examples`.
- TIDAK ADA operasi tulis. Semua akses DB lewat `ReadOnlyDB` yang hanya punya metode baca (tidak ada insert/update/
  delete/drop/create_index/rename/bulk_write). `$out`/`$merge` dan operator tak dikenal ditolak; akumulator yang
  membawa field pribadi (email/telepon/nama/NIK/NPWP/alamat/rekening) ditolak. Saat start, skrip memindai SUMBER-nya
  sendiri (AST) dan menolak berjalan bila ada pemanggilan metode tulis (`--selftest` hanya menjalankan pemeriksaan ini).
- Satu-satunya dokumen yang dibaca utuh: `system_settings` untuk 5 kunci putih (`gl_mapping`, `STORAGE_BACKEND`,
  `UPLOAD_DIR`, `TAX_PPH21_ENABLED`, `TAX_PPH21_METHOD`), hanya field `value`.
- Setiap kueri dibatasi `maxTimeMS`; seluruh run dibatasi `--time-budget`. Tanpa `allowDiskUse` (MongoDB 7 standalone
  membolehkan disk-use otomatis untuk $sort/$group besar; kueri berat ditandai `heavy`).
- Lampiran: hanya HITUNG berkas & ukuran per folder `UPLOAD_DIR` (tanpa nama berkas).

Pakai — VPS (Docker Compose, dari folder instalasi mis. /opt/fnb-erp), sebaiknya di luar jam sibuk:
    sudo docker compose exec -T backend python scripts/audit_impact.py > audit-impact.json
    sudo docker compose exec -T backend python scripts/audit_impact.py --skip-heavy > audit-impact.json
    sudo docker compose exec -T backend python scripts/audit_impact.py --only E-06,E-02,KTR-JE-SEIMBANG
    sudo docker compose exec -T backend python scripts/audit_impact.py --list      # daftar kueri + perkiraan biaya
Lokal (folder backend, venv aktif; koneksi dari backend/.env):
    python scripts/audit_impact.py --out audit-impact.json

Menambah kueri: tulis fungsi `def q_xxx(c): ...` dengan dekorator `@query("E-99", "judul", asal=[...], koleksi=[...],
biaya="index|scan|scan-berat", heavy=False)`; kembalikan `R(jumlah=..., nominal=..., catatan=..., rincian={...})`.
"""
from __future__ import annotations

import argparse
import ast
import contextlib
import datetime as dt
import json
import os
import re
import sys
import time
from collections import defaultdict
from pathlib import Path
from typing import Any, Callable, Optional

TOOL_VERSION = "1.0.0"
DEFAULT_MAX_TIME_MS = 30_000          # per panggilan DB, kueri biasa
DEFAULT_HEAVY_MAX_TIME_MS = 180_000   # per panggilan DB, kueri heavy
DEFAULT_TIME_BUDGET_S = 1800          # seluruh run
BIG_COLL_DOCS = 200_000               # koleksi "besar": bagian pindai-penuh opsional dilewati di --skip-heavy
MAX_EXAMPLES = 5
GROUP_CAP = 300_000                   # batas kelompok yang dibawa ke Python (bukan dokumen)
FS_MAX_FILES = 2_000_000

# ── pustaka kecil ────────────────────────────────────────────────────────────────────────────────────────────────


def _err(e: BaseException) -> str:
    """Nama kelas + kode saja — pesan galat MongoDB bisa memuat nilai query."""
    code = getattr(e, "code", None)
    return f"{type(e).__name__}{f' code {code}' if code is not None else ''}"


def r2(x: Any) -> Optional[float]:
    try:
        return round(float(x), 2)
    except Exception:  # noqa: BLE001
        return None


# ── akses DB baca-saja ───────────────────────────────────────────────────────────────────────────────────────────
class ReadOnlyError(RuntimeError):
    pass


# Operator agregasi yang BOLEH dipakai (semua ada di dokumentasi resmi MongoDB 7.0 — aggregation pipeline stages,
# query operators, expression operators & accumulators). Operator di luar daftar = salah ketik / berbahaya → ditolak.
ALLOWED_STAGES = frozenset({"$match", "$group", "$project", "$addFields", "$set", "$unwind", "$facet", "$count",
                            "$sort", "$limit", "$skip", "$lookup", "$sample"})
ALLOWED_OPS = frozenset({
    # stage & akumulator
    *ALLOWED_STAGES, "$sum", "$min", "$max", "$first", "$last", "$push", "$addToSet", "$avg",
    # operator kueri (filter $match / count_documents / find)
    "$exists", "$type", "$lt", "$lte", "$gt", "$gte", "$eq", "$ne", "$in", "$nin", "$or", "$and", "$nor", "$not",
    "$regex", "$options", "$expr", "$size", "$elemMatch",
    # operator ekspresi
    "$cond", "$ifNull", "$switch", "$convert", "$toLower", "$replaceAll", "$substrCP", "$regexMatch", "$add",
    "$subtract", "$multiply", "$divide", "$abs", "$setUnion",
})
_FORBIDDEN_STAGES = frozenset({"$out", "$merge", "$function", "$accumulator", "$where", "$unionWith", "$graphLookup",
                               "$collStats", "$indexStats", "$currentOp", "$listSessions"})
_ACC_WITH_VALUES = ("$push", "$addToSet", "$first", "$last", "$min", "$max")
# Field pribadi: tak boleh dibawa keluar server lewat akumulator/projeksi (boleh DIHITUNG lewat $exists/$match).
PII_FIELDS = ("email", "phone", "telepon", "hp", "no_hp", "nik", "ktp", "npwp", "name", "nama", "full_name",
              "address", "alamat", "rekening", "account_number", "bank_account_no", "password", "token", "secret",
              "customer_name", "customer_phone", "customer_email", "payee_text", "payee_name", "counterparty", "description", "notes", "reason")


def _walk(o: Any):
    if isinstance(o, dict):
        for k, v in o.items():
            yield k
            yield from _walk(v)
    elif isinstance(o, (list, tuple)):
        for v in o:
            yield from _walk(v)


def _mentions_pii(o: Any) -> Optional[str]:
    """Nama field pribadi yang dirujuk sebagai `$field` / `$path.field` di dalam struktur (bukan nama kunci hasil)."""
    if isinstance(o, str):
        if o.startswith("$") and not o.startswith("$$"):
            base = o.lstrip("$").split(".")[-1].lower()
            return base if base in PII_FIELDS else None
        return None
    if isinstance(o, dict):
        for v in o.values():
            m = _mentions_pii(v)
            if m:
                return m
    if isinstance(o, (list, tuple)):
        for v in o:
            m = _mentions_pii(v)
            if m:
                return m
    return None


def check_filter(flt: Any) -> Any:
    """Filter count_documents/find: operator harus ada di daftar putih (tanpa $where/$function)."""
    for k in _walk(flt):
        if isinstance(k, str) and k.startswith("$") and not k.startswith("$$") and k not in ALLOWED_OPS:
            raise ReadOnlyError(f"operator filter tidak ada di daftar putih: {k}")
    return flt


def check_pipeline(pipeline: list) -> list:
    """Validasi SETIAP aggregate: tahap & operator harus ada di daftar putih, tanpa tulis, tanpa field pribadi keluar."""
    if not isinstance(pipeline, list) or not pipeline:
        raise ReadOnlyError("pipeline kosong")
    last_group_keyed_pii = False
    for i, stage in enumerate(pipeline):
        if not isinstance(stage, dict) or len(stage) != 1:
            raise ReadOnlyError("tahap pipeline tidak valid")
        (name, body), = stage.items()
        if name in _FORBIDDEN_STAGES:
            raise ReadOnlyError(f"tahap ditolak: {name}")
        if name not in ALLOWED_STAGES:
            raise ReadOnlyError(f"tahap tidak ada di daftar putih: {name}")
        for k in _walk(body):
            if isinstance(k, str) and k.startswith("$") and not k.startswith("$$"):
                if k in _FORBIDDEN_STAGES:
                    raise ReadOnlyError(f"operator ditolak: {k}")
                if k not in ALLOWED_OPS:
                    raise ReadOnlyError(f"operator tidak ada di daftar putih: {k}")
        if name == "$project":
            for fld, v in body.items():
                if v and fld.split(".")[-1].lower() in PII_FIELDS:
                    raise ReadOnlyError(f"proyeksi field pribadi ditolak: {fld}")
        if name == "$group":
            for fld, spec in body.items():
                if fld == "_id":
                    if _mentions_pii(spec):
                        last_group_keyed_pii = True
                    continue
                if isinstance(spec, dict) and set(spec) & set(_ACC_WITH_VALUES):
                    m = _mentions_pii(spec)
                    if m:
                        raise ReadOnlyError(f"akumulator membawa field pribadi ditolak: {m}")
        if name == "$facet":
            for sub in body.values():
                check_pipeline(sub)
    if last_group_keyed_pii:
        # kunci kelompok boleh berisi field pribadi HANYA bila hasil akhirnya agregat tunggal ($count / $group _id null)
        (name, body), = pipeline[-1].items()
        ok_final = name == "$count" or (name == "$group" and body.get("_id") is None)
        if not ok_final:
            raise ReadOnlyError("kunci kelompok berisi field pribadi harus diakhiri $count / $group _id null")
    return pipeline


class ReadOnlyCollection:
    """Pembungkus koleksi yang HANYA punya metode baca. Tidak ada metode tulis; `__getattr__` tidak diteruskan."""

    __slots__ = ("_c", "name")

    def __init__(self, coll: Any):
        self._c = coll
        self.name = coll.name

    def count_documents(self, flt: Optional[dict] = None, *, max_time_ms: int) -> int:
        return int(self._c.count_documents(check_filter(flt or {}), maxTimeMS=max_time_ms))

    def aggregate(self, pipeline: list, *, max_time_ms: int) -> list:
        return list(self._c.aggregate(check_pipeline(pipeline), maxTimeMS=max_time_ms))

    def estimated_document_count(self, *, max_time_ms: int) -> int:
        return int(self._c.estimated_document_count(maxTimeMS=max_time_ms))

    def find_ids(self, flt: dict, *, limit: int, max_time_ms: int) -> list[str]:
        """Contoh: hanya field `id` internal (UUID), maksimal MAX_EXAMPLES."""
        cur = self._c.find(check_filter(flt), {"id": 1, "_id": 0}, limit=min(int(limit), MAX_EXAMPLES), max_time_ms=max_time_ms)
        return [str(d["id"]) for d in cur if isinstance(d.get("id"), str)]

    def list_indexes(self) -> list[dict]:
        return [dict(x) for x in self._c.list_indexes()]


SETTING_KEYS = frozenset({"gl_mapping", "STORAGE_BACKEND", "UPLOAD_DIR", "TAX_PPH21_ENABLED", "TAX_PPH21_METHOD"})


class ReadOnlyDB:
    __slots__ = ("_db", "name")

    def __init__(self, db: Any):
        self._db = db
        self.name = db.name

    def __getitem__(self, name: str) -> ReadOnlyCollection:
        return ReadOnlyCollection(self._db[name])

    def collection_names(self) -> list[str]:
        try:
            names = self._db.list_collection_names(filter={"type": "collection"})
        except Exception:  # noqa: BLE001 — mongomock / server lama: tanpa filter
            names = self._db.list_collection_names()
        return sorted(n for n in names if not n.startswith("system."))

    def setting(self, key: str, *, max_time_ms: int) -> Any:
        """Baca SATU kunci putih dari system_settings (hanya field `value`)."""
        if key not in SETTING_KEYS:
            raise ReadOnlyError(f"kunci setting tidak diizinkan: {key}")
        d = self._db["system_settings"].find_one({"key": key}, {"value": 1, "_id": 0}, max_time_ms=max_time_ms)
        return (d or {}).get("value")

    def server_version(self) -> Optional[str]:
        try:
            return str(self._db.command("buildInfo").get("version"))
        except Exception:  # noqa: BLE001
            return None


# Pemeriksaan mandiri sumber: tolak berjalan bila ada pemanggilan metode tulis (bukti "tidak ada operasi tulis").
WRITE_METHOD_NAMES = ("insert_one", "insert_many", "update_one", "update_many", "replace_one", "delete_one",
                      "delete_many", "drop", "drop_collection", "drop_database", "drop_index", "drop_indexes",
                      "create_index", "create_indexes", "ensure_index", "bulk_write", "find_one_and_update",
                      "find_one_and_delete", "find_one_and_replace", "rename", "create_collection", "map_reduce",
                      "initialize_ordered_bulk_op", "initialize_unordered_bulk_op")
# Nama generik (dict/list/set punya metode sama) hanya dicurigai bila dipanggil pada objek berbau koneksi DB.
GENERIC_WRITE_NAMES = ("insert", "update", "remove", "save")
DB_LIKE_NAMES = ("db", "_db", "coll", "col", "_c", "client", "collection", "database")


def selfcheck_source(path: Optional[str] = None) -> list[str]:
    """Kembalikan daftar pelanggaran (kosong = bersih): atribut bernama metode tulis di sumber ini."""
    p = path or globals().get("__file__")
    if not p or not os.path.isfile(p):
        return []  # dijalankan dari stdin: tidak ada berkas untuk dipindai
    tree = ast.parse(Path(p).read_text(encoding="utf-8"))
    bad = []
    for n in ast.walk(tree):
        if not isinstance(n, ast.Attribute):
            continue
        if n.attr in WRITE_METHOD_NAMES:
            bad.append(f"baris {n.lineno}: .{n.attr}")
        elif n.attr in GENERIC_WRITE_NAMES:
            v = n.value
            owner = v.id if isinstance(v, ast.Name) else (v.attr if isinstance(v, ast.Attribute) else "")
            if owner in DB_LIKE_NAMES:
                bad.append(f"baris {n.lineno}: {owner}.{n.attr}")
    return bad


# ── konteks eksekusi kueri ───────────────────────────────────────────────────────────────────────────────────────
class QueryTimeout(Exception):
    pass


class Ctx:
    def __init__(self, db: ReadOnlyDB, *, max_time_ms: int, heavy_max_time_ms: int, skip_heavy: bool,
                 examples: bool, upload_dir: Optional[str], fs: bool, deadline: float):
        self.db = db
        self.max_time_ms = max_time_ms
        self.heavy_max_time_ms = heavy_max_time_ms
        self.skip_heavy = skip_heavy
        self.examples = examples
        self.upload_dir = upload_dir
        self.fs = fs
        self.deadline = deadline          # monotonic: akhir anggaran total
        self.names: set[str] = set(db.collection_names())
        self._est: dict[str, int] = {}
        self._cache: dict[str, Any] = {}
        self._q_heavy = False
        self._q_deadline = 0.0
        self.calls = 0

    # -- batas waktu
    def begin(self, heavy: bool) -> None:
        self._q_heavy = heavy
        self.calls = 0

    def _ms(self) -> int:
        base = self.heavy_max_time_ms if self._q_heavy else self.max_time_ms
        left = int((self.deadline - time.monotonic()) * 1000)
        if left <= 500:
            raise QueryTimeout("anggaran waktu total habis")
        return max(500, min(base, left))

    def has(self, coll: str) -> bool:
        return coll in self.names

    def est(self, coll: str) -> int:
        if coll not in self._est:
            self._est[coll] = self.db[coll].estimated_document_count(max_time_ms=10_000) if self.has(coll) else 0
        return self._est[coll]

    def big(self, coll: str) -> bool:
        return self.est(coll) > BIG_COLL_DOCS

    def count(self, coll: str, flt: Optional[dict] = None) -> int:
        self.calls += 1
        return self.db[coll].count_documents(flt or {}, max_time_ms=self._ms())

    def agg(self, coll: str, pipeline: list) -> list:
        self.calls += 1
        return self.db[coll].aggregate(pipeline, max_time_ms=self._ms())

    def ids(self, coll: str, flt: dict) -> list[str]:
        if not self.examples:
            return []
        self.calls += 1
        return self.db[coll].find_ids(flt, limit=MAX_EXAMPLES, max_time_ms=self._ms())

    def setting(self, key: str) -> Any:
        k = f"setting:{key}"
        if k not in self._cache:
            try:
                self._cache[k] = self.db.setting(key, max_time_ms=self._ms())
            except Exception:  # noqa: BLE001
                self._cache[k] = None
        return self._cache[k]

    # -- GL: saldo per akun (satu pindaian jurnal, dipakai bersama)
    def gl_balances(self) -> dict[str, dict]:
        if "gl" not in self._cache:
            rows = self.agg("journal_entries", [
                {"$match": {"deleted_at": None, "status": {"$in": ["posted", None]}}},
                {"$unwind": "$lines"},
                {"$group": {"_id": "$lines.coa_id", "dr": {"$sum": NUM("lines.dr")}, "cr": {"$sum": NUM("lines.cr")},
                            "n": {"$sum": 1}}},
            ])
            self._cache["gl"] = {str(r["_id"]): {"dr": float(r["dr"]), "cr": float(r["cr"]), "n": int(r["n"])}
                                 for r in rows if r.get("_id") is not None}
        return self._cache["gl"]

    def gl_mapping(self) -> dict:
        v = self.setting("gl_mapping")
        return v if isinstance(v, dict) else {}

    def gl_net(self, logical: str, *, prefix: bool = False) -> tuple[Optional[float], list[str]]:
        """(saldo Dr−Cr, daftar coa_id) untuk kunci mapping. Nilai mapping bisa `coa_id` atau peta per toko
        {outlet_id|default: coa_id} (seperti `gl_mapping.resolve`); prefix=True menyertakan kunci 'logical.<outlet>'."""
        m = self.gl_mapping()
        ids: set[str] = set()
        for k, v in m.items():
            if k == logical or (prefix and str(k).startswith(logical + ".")):
                if isinstance(v, str):
                    ids.add(v)
                elif isinstance(v, dict):
                    ids.update(x for x in v.values() if isinstance(x, str))
        if not ids:
            return None, []
        gl = self.gl_balances()
        return sum(gl.get(i, {}).get("dr", 0.0) - gl.get(i, {}).get("cr", 0.0) for i in ids), sorted(ids)


class R:
    """Hasil satu kueri."""

    def __init__(self, jumlah: Optional[int] = None, nominal: Optional[float] = None, catatan: str = "",
                 rincian: Optional[dict] = None, contoh: Optional[list[str]] = None, status: str = "ok"):
        self.jumlah = jumlah
        self.nominal = nominal
        self.catatan = catatan
        self.rincian = rincian
        self.contoh = contoh or []
        self.status = status


# ── ekspresi agregasi bersama ────────────────────────────────────────────────────────────────────────────────────
def NUM(path: str) -> dict:
    """Angka dari field apa pun (double/int/long/decimal/string numerik); gagal/null → 0. (`$convert`, MongoDB ≥ 4.0)"""
    return {"$convert": {"input": "$" + path, "to": "double", "onError": 0, "onNull": 0}}


def TYPE(path: str) -> dict:
    return {"$type": "$" + path}


_PUNCT = [" ", "-", ".", "/", "_", "\\", ",", ":", "#", "(", ")", "'", "\"", "\t"]


def _internal_coll(name: str) -> bool:
    """Koleksi internal/arsip (awalan garis bawah atau akhiran arsip) — tidak wajib punya index unik `id`."""
    return name.startswith("_") or name.endswith("_" + "archive")


def NORM(path: str) -> dict:
    """Normalisasi nomor dokumen: huruf kecil, tanpa spasi/tanda baca (sama dengan E-15)."""
    e: Any = {"$toLower": {"$ifNull": ["$" + path, ""]}}
    for ch in _PUNCT:
        e = {"$replaceAll": {"input": e, "find": ch, "replacement": ""}}
    return e


ISO_BODY = r"\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}(:\d{2}(\.\d+)?)?"


def DATE_CLASS(path: str) -> dict:
    f = "$" + path
    t = {"$type": f}
    return {"$switch": {"branches": [
        {"case": {"$in": [t, ["missing", "null"]]}, "then": "kosong"},
        {"case": {"$eq": [t, "date"]}, "then": "bson_datetime"},
        {"case": {"$ne": [t, "string"]}, "then": "tipe_lain"},
        {"case": {"$eq": [f, ""]}, "then": "kosong"},
        {"case": {"$regexMatch": {"input": f, "regex": "^" + ISO_BODY + r"Z$"}}, "then": "iso_Z"},
        {"case": {"$regexMatch": {"input": f, "regex": "^" + ISO_BODY + r"[+-]\d{2}(:?\d{2})?$"}},
         "then": "iso_offset"},
        {"case": {"$regexMatch": {"input": f, "regex": "^" + ISO_BODY + "$"}}, "then": "iso_naive"},
        {"case": {"$regexMatch": {"input": f, "regex": r"^\d{4}-\d{2}-\d{2}$"}}, "then": "date_only"},
        {"case": {"$regexMatch": {"input": f, "regex": r"^\d{4}-\d{2}$"}}, "then": "bulan_saja"},
    ], "default": "non_iso"}}


def parse_ts(s: Any) -> Optional[float]:
    if isinstance(s, dt.datetime):
        return (s if s.tzinfo else s.replace(tzinfo=dt.timezone.utc)).timestamp()
    if not isinstance(s, str) or len(s) < 19:
        return None
    try:
        d = dt.datetime.fromisoformat(s.replace("Z", "+00:00"))
        return (d if d.tzinfo else d.replace(tzinfo=dt.timezone.utc)).timestamp()
    except ValueError:
        return None


# ── registri kueri ───────────────────────────────────────────────────────────────────────────────────────────────
class Query:
    def __init__(self, qid: str, judul: str, fn: Callable, asal: list[str], koleksi: list[str], biaya: str,
                 heavy: bool, fs: bool):
        self.id, self.judul, self.fn, self.asal, self.koleksi, self.biaya, self.heavy, self.fs = \
            qid, judul, fn, asal, koleksi, biaya, heavy, fs


QUERIES: dict[str, Query] = {}


def query(qid: str, judul: str, *, asal: Optional[list[str]] = None, koleksi: Optional[list[str]] = None,
          biaya: str = "scan", heavy: bool = False, fs: bool = False):
    def deco(fn: Callable) -> Callable:
        assert qid not in QUERIES, qid
        QUERIES[qid] = Query(qid, judul, fn, asal or [], koleksi or [], biaya, heavy, fs)
        return fn
    return deco


# Temuan yang TIDAK bisa diukur dari data (alasan ikut ke keluaran JSON & README).
NOT_MEASURABLE: dict[str, str] = {
    "E-03": "SEBAGIAN: yang diukur hanya paparan data (baris payroll ber-PPh 21 = 0, siklus dengan flag mati). "
            "Salahnya metode (bukan TER), BPJS pemberi kerja & ekspor SPT adalah perilaku kode.",
    "E-05": "SEBAGIAN: penghapusan massal lewat Data Management tidak meninggalkan jejak, jadi tidak bisa dihitung. "
            "Hanya indikator tidak langsung (umur audit_log vs jurnal tertua, arsip retensi).",
    "E-16": "Akses lintas outlet adalah perilaku/otorisasi di kode, bukan isi data. (Dokumen tanpa outlet: KTR-OUTLET.)",
    "E-17": "Lembur tak masuk payroll: tidak ada tautan lembur→slip di data; hanya jumlah lembur disetujui yang diukur.",
    "E-27": "Pengambilalihan akun lewat reset password = perilaku kode/RBAC; tidak meninggalkan jejak data khusus.",
    "E-29": "Lost update parsial AR: butuh log urutan operasi; tidak terlihat di data akhir (dugaan).",
    "E-30": "Pemakaian ulang target rekon bank & rekon AI tak idempoten: struktur sesi rekon dinamis; diukur lewat "
            "pemeriksaan manual rekon bank, bukan skrip ini.",
    "E-34": "Settlement pajak tak diulang setelah periode dibuka ulang: butuh riwayat buka-ulang periode (tidak disimpan).",
    "E-38": "Dashboard (UTC, bruto, MTD ikut data terhapus): kesalahan tampilan/kueri aplikasi, bukan data tersimpan.",
    "E-42": "Ekspor PR tanpa lingkup outlet: perilaku kode.",
    "E-48": "Regex nama tak di-escape pada KDO/BDO: perilaku kode (item dibuat otomatis tak bisa dibedakan dari item sah).",
    "E-49": "PII terbaca lintas grup & persetujuan WA: perilaku kode/kebijakan.",
    "E-50": "Batch/kedaluwarsa/halal tak ada di model data: tidak ada data untuk diukur (dugaan).",
    "E-51": "vendor_items dari PO draft: asal baris tidak ditandai, tak bisa dibedakan dari baris sah.",
    "E-53": "Rute HR tanpa lingkup & masking: perilaku kode.",
    "E-56": "mask_pii AI default mati: konfigurasi/kode, bukan isi data.",
    "E-62": "SEBAGIAN: tipe metode bayar tak dikenal diukur (KTR-METODE-BAYAR); dampak ke akun tujuan jurnal butuh pemetaan per transaksi.",
    "E-64": "SEBAGIAN: kosakata status per koleksi diukur (E-64); 'enum basi' butuh daftar resmi dari kode.",
    "E-65": "GET jurnal per id tanpa lingkup: perilaku kode.",
    "E-67": "Field outlets.brand tak ada: kesalahan nama field di pembaca, bukan data rusak.",
    "E-68": "Higiene RBAC (izin tak terpakai): bukan data transaksi.",
    "E-69": "Ketidakcocokan nama field kecil: perilaku kode.",
    "E-70": "is_secret/kunci Fernet/webhook Telegram: konfigurasi & kode.",
    "E-72": "seed_reset yatim: hanya relevan di data demo, tidak di produksi.",
    "E-73": "Seed demo rusak akuntansi: hanya data demo.",
    "E-75": "Kode mati voucher_service: tidak ada data.",
}


# ═════════════════════════════════════════════════ KUERI ═══════════════════════════════════════════════════════════

# ── E-01 lampiran lokal ─────────────────────────────────────────────────────────────────────────────────────────
@query("E-01", "Lampiran privat di storage lokal (dapat diunduh tanpa login lewat /uploads)", asal=["A3-01"],
       koleksi=["attachments", "system_settings"], biaya="scan attachments (+ jalan filesystem UPLOAD_DIR)", fs=True)
def q_e01(c: Ctx) -> R:
    backend = c.setting("STORAGE_BACKEND") or os.environ.get("STORAGE_BACKEND") or "local"
    base = {"deleted_at": None}
    rows = c.agg("attachments", [
        {"$match": base},
        {"$group": {"_id": {"storage": {"$ifNull": ["$storage", "(kosong)"]},
                            "private": {"$regexMatch": {"input": {"$ifNull": ["$storage_path", ""]},
                                                        "regex": "/private/"}}},
                    "n": {"$sum": 1}, "bytes": {"$sum": NUM("size_bytes")}}},
    ]) if c.has("attachments") else []
    total = sum(int(r["n"]) for r in rows)
    priv = sum(int(r["n"]) for r in rows if r["_id"].get("private"))
    size = sum(float(r["bytes"]) for r in rows)
    rinci: dict[str, Any] = {"storage_backend_terkonfigurasi": str(backend).lower(),
                             "lampiran_aktif": total, "lampiran_di_folder_private": priv,
                             "total_ukuran_mb_menurut_db": round(size / 1048576, 2),
                             "per_storage": {str(r["_id"].get("storage")) + ("|private" if r["_id"].get("private") else ""):
                                             int(r["n"]) for r in rows}}
    cat = c.agg("attachments", [{"$match": base}, {"$group": {"_id": {"$ifNull": ["$category", "(kosong)"]},
                                                                 "n": {"$sum": 1}}}]) if c.has("attachments") else []
    rinci["per_kategori"] = {str(r["_id"]): int(r["n"]) for r in cat}
    note = ""
    if c.fs and c.upload_dir:
        fsr = scan_upload_dir(c.upload_dir, deadline=c.deadline)
        rinci["filesystem"] = fsr
        note = f" Filesystem {c.upload_dir}: {fsr.get('jumlah_berkas', 'n/a')} berkas."
    else:
        rinci["filesystem"] = "dilewati (--no-fs atau UPLOAD_DIR tidak ada)"
    exposed = priv if str(backend).lower() == "local" else 0
    return R(jumlah=exposed, nominal=None,
             catatan=("Jumlah = lampiran privat yang terpapar /uploads bila STORAGE_BACKEND=local (0 bila s3)." + note),
             rincian=rinci)


def scan_upload_dir(root: str, *, deadline: float) -> dict:
    """Hitung berkas & total byte per `<app>/private/<kategori>` (kedalaman maks. 3). TANPA nama berkas."""
    if not os.path.isdir(root):
        return {"ada": False}
    per: dict[str, list[int]] = defaultdict(lambda: [0, 0])
    total_f = total_b = 0
    truncated = False
    stack = [root]
    while stack:
        if time.monotonic() > deadline or total_f > FS_MAX_FILES:
            truncated = True
            break
        d = stack.pop()
        try:
            with os.scandir(d) as it:
                for e in it:
                    if e.is_dir(follow_symlinks=False):
                        stack.append(e.path)
                    elif e.is_file(follow_symlinks=False):
                        try:
                            sz = e.stat(follow_symlinks=False).st_size
                        except OSError:
                            continue
                        rel = os.path.relpath(e.path, root).split(os.sep)
                        key = "/".join(rel[:3]) if len(rel) > 3 else "/".join(rel[:-1]) or "(root)"
                        per[key][0] += 1
                        per[key][1] += sz
                        total_f += 1
                        total_b += sz
        except OSError:
            continue
    top = sorted(per.items(), key=lambda kv: -kv[1][1])[:40]
    return {"ada": True, "jumlah_berkas": total_f, "total_mb": round(total_b / 1048576, 2), "terpotong": truncated,
            "per_folder": {k: {"berkas": v[0], "mb": round(v[1] / 1048576, 2)} for k, v in top}}


# ── E-02 aset tetap / penyusutan tanpa jurnal ───────────────────────────────────────────────────────────────────
@query("E-02", "Aset tetap & penyusutan tanpa jurnal GL", asal=["A1-04"],
       koleksi=["fixed_assets", "depreciation_entries", "journal_entries", "chart_of_accounts"],
       biaya="scan fixed_assets+depreciation_entries (kecil); count JE via index (source_type,source_id)")
def q_e02(c: Ctx) -> R:
    if not c.has("fixed_assets") and not c.has("depreciation_entries"):
        return R(status="tidak_berlaku", catatan="koleksi aset tidak ada")
    cost = {"$cond": [{"$gt": [NUM("purchase_cost"), 0]}, NUM("purchase_cost"), NUM("acquisition_value")]}
    a = c.agg("fixed_assets", [{"$match": {"deleted_at": None}},
                               {"$group": {"_id": None, "n": {"$sum": 1}, "biaya": {"$sum": cost},
                                           "akum": {"$sum": {"$cond": [{"$gt": [NUM("accumulated_dep"), 0]},
                                                                      NUM("accumulated_dep"),
                                                                      NUM("accumulated_depreciation")]}},
                                           "akum_pos": {"$sum": {"$cond": [{"$gt": [{"$cond": [{"$gt": [NUM("accumulated_dep"), 0]}, NUM("accumulated_dep"),
                                                                                    NUM("accumulated_depreciation")]}, 0]}, 1, 0]}},
                                           "tanpa_akun_susut": {"$sum": {"$cond": [
                                               {"$or": [{"$in": [{"$type": "$coa_dep_exp_id"}, ["missing", "null"]]},
                                                        {"$in": [{"$type": "$coa_accum_dep_id"}, ["missing", "null"]]}]},
                                               1, 0]}}}}])
    a = a[0] if a else {"n": 0, "biaya": 0, "akum": 0, "akum_pos": 0, "tanpa_akun_susut": 0}
    e = c.agg("depreciation_entries", [{"$group": {"_id": None, "n": {"$sum": 1},
                                                    "tanpa_je": {"$sum": {"$cond": [{"$in": [{"$type": "$je_id"}, ["missing", "null"]]}, 1, 0]}},
                                                    "nominal_tanpa_je": {"$sum": {"$cond": [
                                                        {"$in": [{"$type": "$je_id"}, ["missing", "null"]]},
                                                        NUM("dep_amount"), 0]}},
                                                    "nominal": {"$sum": NUM("dep_amount")}}}])
    e = e[0] if e else {"n": 0, "tanpa_je": 0, "nominal_tanpa_je": 0, "nominal": 0}
    dup = c.agg("depreciation_entries", [{"$group": {"_id": {"a": "$asset_id", "p": "$period"}, "n": {"$sum": 1}}},
                                         {"$match": {"n": {"$gt": 1}}},
                                         {"$group": {"_id": None, "kelompok": {"$sum": 1}, "lebih": {"$sum": {"$subtract": ["$n", 1]}}}}])
    dup = dup[0] if dup else {"kelompok": 0, "lebih": 0}
    je_dep = c.count("journal_entries", {"source_type": "fixed_asset_dep"}) if c.has("journal_entries") else 0
    je_dis = c.count("journal_entries", {"source_type": {"$in": ["fixed_asset_disposal", "fixed_asset_revaluation"]}}) \
        if c.has("journal_entries") else 0
    # akun COA yang dirujuk aset: ada di COA?
    coa_ids = {str(r["_id"]) for r in c.agg("chart_of_accounts", [{"$group": {"_id": "$id"}}])} if c.has("chart_of_accounts") else set()
    missing_coa = 0
    for fld in ("coa_asset_id", "coa_accum_dep_id", "coa_dep_exp_id"):
        rows = c.agg("fixed_assets", [{"$match": {"deleted_at": None, fld: {"$type": "string"}}},
                                      {"$group": {"_id": "$" + fld, "n": {"$sum": 1}}}])
        missing_coa += sum(int(r["n"]) for r in rows if str(r["_id"]) not in coa_ids)
    nominal = float(e["nominal_tanpa_je"] or 0)
    # bila tak ada entri tetapi ada akumulasi: akumulasi aset tanpa JE sama sekali
    if int(e["n"]) == 0 and je_dep == 0 and float(a["akum"] or 0) > 0:
        nominal = float(a["akum"])
    jumlah = int(e["tanpa_je"]) + (int(a["akum_pos"]) if int(e["n"]) == 0 and je_dep == 0 else 0)
    return R(jumlah=jumlah, nominal=r2(nominal),
             catatan="Jumlah = entri penyusutan tanpa je_id; bila tidak ada entri maupun JE source_type=fixed_asset_dep: "
                     "jumlah aset ber-akumulasi > 0 (bisa saldo awal sah — cek manual). Nominal = penyusutan tanpa jurnal "
                     "(atau akumulasi aset pada kasus kedua).",
             rincian={"aset_aktif": int(a["n"]), "biaya_perolehan_total": r2(a["biaya"]),
                      "akumulasi_penyusutan_di_aset": r2(a["akum"]), "aset_ber_akumulasi_positif": int(a["akum_pos"]), "aset_tanpa_akun_penyusutan": int(a["tanpa_akun_susut"]),
                      "entri_penyusutan": int(e["n"]), "entri_tanpa_je": int(e["tanpa_je"]),
                      "entri_nominal_total": r2(e["nominal"]), "je_penyusutan_ada": je_dep,
                      "je_pelepasan_revaluasi_ada": je_dis,
                      "entri_kembar_aset_periode_kelompok": int(dup["kelompok"]), "entri_kembar_lebih": int(dup["lebih"]),
                      "referensi_akun_coa_tak_ada": missing_coa},
             contoh=c.ids("depreciation_entries", {"je_id": None}))


# ── E-03 PPh 21 / payroll ───────────────────────────────────────────────────────────────────────────────────────
@query("E-03", "Payroll: PPh 21 = 0, flag PPh21 mati, paparan ekspor SPT", asal=["A3-02"],
       koleksi=["payroll_cycles", "system_settings"], biaya="scan payroll_cycles (+$unwind employees)")
def q_e03(c: Ctx) -> R:
    if not c.has("payroll_cycles"):
        return R(status="tidak_berlaku", catatan="payroll_cycles tidak ada")
    act = {"deleted_at": None, "status": {"$in": ["draft", "approved", "posted"]}}
    flag = str(c.setting("TAX_PPH21_ENABLED") or os.environ.get("TAX_PPH21_ENABLED") or "(kosong = aktif)").lower()
    cyc = c.agg("payroll_cycles", [{"$match": act}, {"$group": {
        "_id": {"$ifNull": ["$pph21_enabled", False]}, "n": {"$sum": 1}, "gross": {"$sum": NUM("total_gross")},
        "pph": {"$sum": NUM("total_pph21")}}}])
    # P1-2: siklus mesin TER (`pph21_method: "ter"`) — PPh 21 = 0 SAH bila tarif TER 0 % (bruto di bawah ambang
    # kategori) atau masa pajak terakhir (rekalkulasi Pasal 17, bisa ≤ 0 = lebih bayar). Yang janggal hanya baris
    # non-final bertarif TER > 0 tetapi PPh 21 ≤ 0. Siklus lama tetap memakai heuristik bruto ≥ Rp5 jt.
    pph0 = {"$lte": [NUM("employees.pph21"), 0]}
    ter = {"$eq": [{"$ifNull": ["$pph21_method", ""]}, "ter"]}
    final = {"$eq": [{"$ifNull": ["$employees.is_final_period", False]}, True]}
    suspect = {"$cond": [ter,
                         {"$and": [pph0, {"$ne": [{"$ifNull": ["$employees.is_final_period", False]}, True]},
                                   {"$gt": [NUM("employees.pph21_detail.tarif_persen"), 0]}]},
                         {"$and": [pph0, {"$gte": [NUM("employees.gross"), 5000000]}]}]}
    lines = c.agg("payroll_cycles", [{"$match": act}, {"$unwind": "$employees"}, {"$group": {
        "_id": None, "baris": {"$sum": 1},
        "pph0": {"$sum": {"$cond": [pph0, 1, 0]}},
        "pph0_gross_besar": {"$sum": {"$cond": [suspect, 1, 0]}},
        "gross_besar_pph0_nominal": {"$sum": {"$cond": [suspect, NUM("employees.gross"), 0]}},
        "baris_ter": {"$sum": {"$cond": [ter, 1, 0]}},
        "baris_masa_terakhir": {"$sum": {"$cond": [{"$and": [ter, final]}, 1, 0]}},
        "tanpa_npwp_snapshot": {"$sum": {"$cond": [{"$in": [{"$type": "$employees.npwp"}, ["missing", "null"]]}, 1, 0]}},
    }}])
    l = lines[0] if lines else {"baris": 0, "pph0": 0, "pph0_gross_besar": 0, "gross_besar_pph0_nominal": 0,
                                "baris_ter": 0, "baris_masa_terakhir": 0, "tanpa_npwp_snapshot": 0}
    off = sum(int(r["n"]) for r in cyc if not r["_id"])
    return R(jumlah=int(l["pph0_gross_besar"]), nominal=r2(l["gross_besar_pph0_nominal"]),
             catatan="Jumlah = baris slip PPh 21 = 0 yang janggal: siklus mesin TER → baris non-final bertarif TER > 0; "
                     "siklus lama → bruto ≥ Rp5 jt (heuristik di atas PTKP TK/0 bulanan). BUKAN perhitungan pajak — perlu "
                     "konsultan. Nominal = total bruto baris tersebut.",
             rincian={"flag_TAX_PPH21_ENABLED": flag, "siklus_aktif_flag_mati": off,
                      "siklus_per_flag": {str(r["_id"]): int(r["n"]) for r in cyc},
                      "baris_slip": int(l["baris"]), "baris_pph21_nol": int(l["pph0"]),
                      "baris_mesin_ter": int(l["baris_ter"]), "baris_masa_pajak_terakhir": int(l["baris_masa_terakhir"]),
                      "baris_tanpa_snapshot_npwp": int(l["tanpa_npwp_snapshot"]),
                      "total_pph21_dipotong": r2(sum(float(r["pph"]) for r in cyc))})


# ── E-04 password_hash di audit_log ─────────────────────────────────────────────────────────────────────────────
@query("E-04", "audit_log memuat field password_hash (hanya HITUNG)", asal=["A3-05"], koleksi=["audit_log"],
       biaya="scan audit_log (kondisi pada after/before, tanpa index) — bisa berat bila audit_log besar", heavy=True)
def q_e04(c: Ctx) -> R:
    if not c.has("audit_log"):
        return R(status="tidak_berlaku", catatan="audit_log tidak ada")
    n_after = c.count("audit_log", {"after.password_hash": {"$exists": True}})
    n_before = c.count("audit_log", {"before.password_hash": {"$exists": True}})
    total = c.est("audit_log")
    return R(jumlah=n_after + n_before, nominal=None,
             catatan="Jumlah entri audit_log yang menyimpan hash kata sandi (after + before). Nilainya TIDAK dibaca.",
             rincian={"after_password_hash": n_after, "before_password_hash": n_before, "audit_log_total_perkiraan": total},
             contoh=c.ids("audit_log", {"after.password_hash": {"$exists": True}}))


# ── E-05 indikator jejak audit ──────────────────────────────────────────────────────────────────────────────────
@query("E-05", "Indikator jejak audit hilang (umur audit_log vs jurnal tertua; arsip retensi)", asal=["A1-10", "A3-06"],
       koleksi=["audit_log", "audit_log_archive", "journal_entries"], biaya="index (min via sort) / metadata")
def q_e05(c: Ctx) -> R:
    def oldest(coll: str, fld: str) -> Optional[str]:
        if not c.has(coll):
            return None
        r = c.agg(coll, [{"$match": {fld: {"$type": "string"}}}, {"$sort": {fld: 1}}, {"$limit": 1},
                         {"$project": {"_id": 0, "v": "$" + fld}}])
        return r[0]["v"] if r else None
    a = oldest("audit_log", "timestamp")
    j = oldest("journal_entries", "created_at")
    arc = c.est("audit_log_archive") if c.has("audit_log_archive") else 0
    gap_days = None
    ta, tj = parse_ts(a), parse_ts(j)
    if ta and tj:
        gap_days = round((ta - tj) / 86400, 1)
    return R(jumlah=None, nominal=None,
             catatan="Indikator, bukan bukti: bila audit_log tertua jauh lebih muda daripada jurnal tertua, jejak lama "
                     "mungkin dipindah/dihapus (retensi/Data Management). Tanggal tertua dilaporkan sebagai tanggal saja.",
             rincian={"audit_log_tertua_tanggal": (a or "")[:10] or None, "jurnal_tertua_tanggal": (j or "")[:10] or None,
                      "selisih_hari_audit_vs_jurnal": gap_days, "audit_log_archive_dokumen": arc,
                      "audit_log_dokumen": c.est("audit_log")})


# ── E-06 write-off piutang tanpa jurnal ─────────────────────────────────────────────────────────────────────────
@query("E-06", "Write-off piutang AR tanpa jurnal", asal=["A1-05", "B-01", "A1-18", "R4-16", "R4-15"], koleksi=["ar_invoices"],
       biaya="scan ar_invoices (status; koleksi kecil)")
def q_e06(c: Ctx) -> R:
    if not c.has("ar_invoices"):
        return R(status="tidak_berlaku", catatan="ar_invoices tidak ada")
    base = {"deleted_at": None, "status": "written_off"}
    no_je = {**base, "$or": [{"write_off_je_id": None}, {"write_off_je_id": ""}]}
    # outstanding saat write-off tidak disimpan (di-nol-kan) → perkiraan = total − dibayar − dikreditkan (batas bawah 0)
    est = {"$max": [0, {"$subtract": [NUM("total_amount"), {"$add": [NUM("paid_amount"), NUM("credited_amount")]}]}]}
    r = c.agg("ar_invoices", [{"$match": no_je}, {"$group": {"_id": None, "n": {"$sum": 1}, "nominal": {"$sum": est}}}])
    r = r[0] if r else {"n": 0, "nominal": 0}
    tot = c.count("ar_invoices", base)
    return R(jumlah=int(r["n"]), nominal=r2(r["nominal"]),
             catatan="Nominal PERKIRAAN (total − bayar − kredit) karena outstanding saat write-off tidak disimpan. "
                     "Piutang di GL tetap terbawa sebesar nominal ini (cek bersama E-35).",
             rincian={"write_off_total": tot, "write_off_tanpa_jurnal": int(r["n"])},
             contoh=c.ids("ar_invoices", no_je))


# ── E-07 / E-08 PPh ─────────────────────────────────────────────────────────────────────────────────────────────
@query("E-07", "Pembayaran ber-PPh dengan tarif fraksi salah (0,5 / 1 tersimpan sebagai 50% / 100%)", asal=["A1-03", "R4-25"],
       koleksi=["payment_requests", "payment_run_templates"], biaya="scan payment_requests (kecil-sedang)")
def q_e07(c: Ctx) -> R:
    if not c.has("payment_requests"):
        return R(status="tidak_berlaku", catatan="payment_requests tidak ada")
    wh = {"deleted_at": None, "wh_type": {"$nin": [None, ""]}}
    # tarif tersimpan ≥ 0,2 (20%) untuk PPh 23 / 4(2) hampir pasti salah (mis. 0,5 dan 1 hasil input persen)
    bad = {**wh, "$expr": {"$gte": [NUM("wh_rate"), 0.2]}}
    r = c.agg("payment_requests", [{"$match": bad}, {"$group": {
        "_id": None, "n": {"$sum": 1}, "wh_terpotong": {"$sum": NUM("wh_amount")},
        "wh_seharusnya": {"$sum": {"$multiply": [NUM("amount"), {"$divide": [NUM("wh_rate"), 100]}]}},
        "dibayar": {"$sum": {"$cond": [{"$eq": ["$status", "paid"]}, 1, 0]}}}}])
    r = r[0] if r else {"n": 0, "wh_terpotong": 0, "wh_seharusnya": 0, "dibayar": 0}
    # kasus kedua: wh_amount manual ≥ 20% dari amount
    big = c.agg("payment_requests", [{"$match": {**wh, "$expr": {"$and": [
        {"$gt": [NUM("amount"), 0]}, {"$gte": [{"$divide": [NUM("wh_amount"), NUM("amount")]}, 0.2]}]}}},
        {"$count": "n"}])
    tmpl = 0
    if c.has("payment_run_templates"):
        t = c.agg("payment_run_templates", [{"$match": {"deleted_at": None}}, {"$unwind": "$items"},
                                            {"$match": {"items.wh_type": {"$nin": [None, ""]},
                                                        "items.wh_rate": {"$gte": 0.2, "$lte": 1}}},
                                            {"$count": "n"}])
        tmpl = int(t[0]["n"]) if t else 0
    selisih = float(r["wh_terpotong"]) - float(r["wh_seharusnya"])
    return R(jumlah=int(r["n"]), nominal=r2(selisih),
             catatan="Nominal = PPh terpotong − PPh yang seharusnya bila tarif dibaca persen (kelebihan potong; hanya "
                     "mencakup tarif tersimpan ≥ 0,2). Tarif sah 0,5%/1% yang benar-benar tersimpan sebagai 0,005/0,01 "
                     "tidak terhitung. Template ber-tarif 0,2–1 dilaporkan terpisah (sumber data salah di masa depan).",
             rincian={"payment_requests_tarif_ge_0_2": int(r["n"]), "di_antaranya_status_paid": int(r["dibayar"]),
                      "wh_terpotong": r2(r["wh_terpotong"]), "wh_seharusnya_bila_persen": r2(r["wh_seharusnya"]),
                      "wh_amount_ge_20pct_amount": int(big[0]["n"]) if big else 0,
                      "item_template_tarif_0_2_sampai_1": tmpl},
             contoh=c.ids("payment_requests", bad))


@query("E-08", "Pembayaran ber-PPh tanpa akun PPh (wh_coa_id) / tanpa catatan withholding", asal=["A1-07"],
       koleksi=["payment_requests", "withholding_transactions"], biaya="scan payment_requests + $lookup withholding")
def q_e08(c: Ctx) -> R:
    if not c.has("payment_requests"):
        return R(status="tidak_berlaku", catatan="payment_requests tidak ada")
    wh = {"deleted_at": None, "wh_type": {"$nin": [None, ""]}, "$expr": {"$gt": [NUM("wh_amount"), 0]}}
    no_coa = {**wh, "$or": [{"wh_coa_id": None}, {"wh_coa_id": ""}]}
    r = c.agg("payment_requests", [{"$match": no_coa}, {"$group": {
        "_id": "$status", "n": {"$sum": 1}, "nominal": {"$sum": NUM("wh_amount")}}}])
    by = {str(x["_id"]): {"n": int(x["n"]), "nominal": r2(x["nominal"])} for x in r}
    paid = by.get("paid", {"n": 0, "nominal": 0.0})
    # paid ber-PPh tetapi tanpa dokumen withholding
    no_rec = c.agg("payment_requests", [
        {"$match": {**wh, "status": "paid"}},
        {"$lookup": {"from": "withholding_transactions", "localField": "id", "foreignField": "source_id", "as": "w"}},
        {"$match": {"w.0": {"$exists": False}}},
        {"$group": {"_id": None, "n": {"$sum": 1}, "nominal": {"$sum": NUM("wh_amount")}}}])
    no_rec = no_rec[0] if no_rec else {"n": 0, "nominal": 0}
    return R(jumlah=sum(v["n"] for v in by.values()), nominal=r2(sum(v["nominal"] or 0 for v in by.values())),
             catatan="Jumlah/nominal = semua pembayaran ber-PPh tanpa wh_coa_id (bank dikredit bruto, utang PPh tak "
                     "tercatat bila sudah dibayar). `rincian.paid` = yang sudah terbayar (kerusakan nyata).",
             rincian={"per_status": by, "paid_tanpa_akun_pph": paid,
                      "paid_ber_pph_tanpa_withholding_transactions": {"n": int(no_rec["n"]), "nominal": r2(no_rec["nominal"])}},
             contoh=c.ids("payment_requests", {**no_coa, "status": "paid"}))


# ── E-09 payment run pay_ids ganda ──────────────────────────────────────────────────────────────────────────────
@query("E-09", "Payment run dengan pay_ids ganda / payment di >1 run / jurnal run ganda", asal=["A1-02"],
       koleksi=["payment_runs", "journal_entries"], biaya="scan payment_runs (kecil) + group JE source_type=payment_run")
def q_e09(c: Ctx) -> R:
    if not c.has("payment_runs"):
        return R(status="tidak_berlaku", catatan="payment_runs tidak ada")
    base = {"deleted_at": None, "pay_ids": {"$type": "array"}}
    dup_in_run = c.agg("payment_runs", [
        {"$match": base},
        {"$match": {"$expr": {"$ne": [{"$size": "$pay_ids"}, {"$size": {"$setUnion": ["$pay_ids", []]}}]}}},
        {"$group": {"_id": None, "n": {"$sum": 1},
                    "pay_lebih": {"$sum": {"$subtract": [{"$size": "$pay_ids"}, {"$size": {"$setUnion": ["$pay_ids", []]}}]}},
                    "nominal_run": {"$sum": NUM("total_amount")},
                    "posted": {"$sum": {"$cond": [{"$eq": ["$status", "posted"]}, 1, 0]}}}}])
    dup_in_run = dup_in_run[0] if dup_in_run else {"n": 0, "pay_lebih": 0, "nominal_run": 0, "posted": 0}
    across = c.agg("payment_runs", [
        {"$match": {**base, "status": {"$in": ["confirmed", "posting", "posted"]}}},
        {"$addFields": {"pay_ids": {"$setUnion": ["$pay_ids", []]}}},
        {"$unwind": "$pay_ids"}, {"$group": {"_id": "$pay_ids", "n": {"$sum": 1}}}, {"$match": {"n": {"$gt": 1}}},
        {"$group": {"_id": None, "payment": {"$sum": 1}, "lebih": {"$sum": {"$subtract": ["$n", 1]}}}}])
    across = across[0] if across else {"payment": 0, "lebih": 0}
    je = c.agg("journal_entries", [
        {"$match": {"source_type": "payment_run", "source_id": {"$type": "string"}, "deleted_at": None,
                    "status": {"$in": ["posted", None]}}},
        {"$group": {"_id": "$source_id", "n": {"$sum": 1}, "dr": {"$sum": NUM("total_dr")}}}, {"$match": {"n": {"$gt": 1}}},
        {"$group": {"_id": None, "run": {"$sum": 1}, "nominal_lebih": {"$sum": "$dr"}}}]) if c.has("journal_entries") else []
    je = je[0] if je else {"run": 0, "nominal_lebih": 0}
    # JE batch run dengan Dr total > total_amount run → tanda pay_ids ganda terjurnal dua kali
    return R(jumlah=int(dup_in_run["n"]) + int(across["payment"]) + int(je["run"]), nominal=r2(dup_in_run["nominal_run"]),
             catatan="Jumlah = run ber-pay_ids kembar + payment yang muncul di >1 run aktif + run dengan >1 JE aktif. "
                     "Nominal = total_amount run ber-pay_ids kembar (batas atas; kelebihan jurnal = Σ payment kembar).",
             rincian={"run_pay_ids_kembar": int(dup_in_run["n"]), "run_pay_ids_kembar_posted": int(dup_in_run["posted"]),
                      "entri_pay_id_berlebih": int(dup_in_run["pay_lebih"]),
                      "payment_di_lebih_dari_satu_run": int(across["payment"]),
                      "run_dengan_lebih_dari_satu_JE": int(je["run"])},
             contoh=c.ids("payment_runs", {"pay_ids": {"$type": "array"},
                                           "$expr": {"$ne": [{"$size": "$pay_ids"},
                                                             {"$size": {"$setUnion": ["$pay_ids", []]}}]}}))


# ── E-10 credit note ganda ──────────────────────────────────────────────────────────────────────────────────────
@query("E-10", "Credit/debit note dengan efek ganda (saldo invoice/hutang dikurangi lebih dari nilai nota)", asal=["A1-06", "R4-03"],
       koleksi=["credit_notes", "ar_invoices", "ap_ledgers", "audit_log"],
       biaya="group credit_notes + scan ar_invoices/ap_ledgers; audit_log pakai index (entity_type,entity_id)")
def q_e10(c: Ctx) -> R:
    if not c.has("credit_notes"):
        return R(status="tidak_berlaku", catatan="credit_notes tidak ada")
    rows = c.agg("credit_notes", [
        {"$match": {"deleted_at": None, "status": "posted", "settlement": "offset"}},
        {"$group": {"_id": {"k": "$kind", "r": "$ref.id"}, "tot": {"$sum": NUM("total")}, "n": {"$sum": 1}}}])
    sums = {(r["_id"].get("k"), r["_id"].get("r")): float(r["tot"]) for r in rows if r["_id"].get("r")}
    over_ar = over_ap = 0
    nominal = 0.0
    inv = c.agg("ar_invoices", [{"$match": {"deleted_at": None, "credited_offset": {"$exists": True}}},
                                {"$project": {"_id": 0, "id": 1, "co": NUM("credited_offset")}}]) if c.has("ar_invoices") else []
    for d in inv:
        exp = sums.get(("ar_credit_note", d.get("id")), 0.0)
        if float(d["co"]) > exp + 0.01:
            over_ar += 1
            nominal += float(d["co"]) - exp
    apl = c.agg("ap_ledgers", [{"$match": {"deleted_at": None, "debit_note_amount": {"$exists": True}}},
                               {"$project": {"_id": 0, "id": 1, "co": NUM("debit_note_amount")}}]) if c.has("ap_ledgers") else []
    for d in apl:
        exp = sums.get(("ap_debit_note", d.get("id")), 0.0)
        if float(d["co"]) > exp + 0.01:
            over_ap += 1
            nominal += float(d["co"]) - exp
    twice = c.agg("audit_log", [{"$match": {"entity_type": "credit_note", "action": "post"}},
                                {"$group": {"_id": "$entity_id", "n": {"$sum": 1}}}, {"$match": {"n": {"$gt": 1}}},
                                {"$count": "n"}]) if c.has("audit_log") else []
    twice = int(twice[0]["n"]) if twice else 0
    return R(jumlah=over_ar + over_ap + twice, nominal=r2(nominal),
             catatan="Invoice AR / hutang AP yang credited_offset / debit_note_amount-nya LEBIH BESAR daripada total nota "
                     "ber-status posted yang merujuknya (tanda klaim ganda), + nota yang di-'post' >1× di audit_log. "
                     "Nominal = kelebihan pengurangan saldo.",
             rincian={"invoice_AR_kredit_berlebih": over_ar, "hutang_AP_debit_berlebih": over_ap,
                      "nota_diposting_lebih_dari_sekali_di_audit_log": twice})


# ── E-11 urgent purchase ganda ──────────────────────────────────────────────────────────────────────────────────
@query("E-11", "Pembelian mendesak: kas kecil terpotong lebih dari sekali per dokumen", asal=["A2-01", "R4-04"],
       koleksi=["petty_cash_transactions", "audit_log", "urgent_purchases"], biaya="scan petty_cash_transactions (kecil)")
def q_e11(c: Ctx) -> R:
    if not c.has("petty_cash_transactions"):
        return R(status="tidak_berlaku", catatan="petty_cash_transactions tidak ada")
    rows = c.agg("petty_cash_transactions", [
        {"$match": {"deleted_at": None, "ref_type": "urgent_purchase", "ref_id": {"$type": "string"}}},
        {"$group": {"_id": "$ref_id", "n": {"$sum": 1}, "tot": {"$sum": NUM("amount")}, "mx": {"$max": NUM("amount")}}},
        {"$match": {"n": {"$gt": 1}}},
        {"$group": {"_id": None, "dok": {"$sum": 1}, "lebih": {"$sum": {"$subtract": ["$n", 1]}},
                    "nominal": {"$sum": {"$subtract": ["$tot", "$mx"]}}}}])
    r = rows[0] if rows else {"dok": 0, "lebih": 0, "nominal": 0}
    tw = c.agg("audit_log", [{"$match": {"entity_type": "urgent_purchase", "action": "approve"}},
                             {"$group": {"_id": "$entity_id", "n": {"$sum": 1}}}, {"$match": {"n": {"$gt": 1}}},
                             {"$count": "n"}]) if c.has("audit_log") else []
    tw = int(tw[0]["n"]) if tw else 0
    return R(jumlah=int(r["dok"]), nominal=r2(r["nominal"]),
             catatan="Jumlah = urgent purchase yang punya >1 transaksi kas kecil (ref_type=urgent_purchase). Nominal = "
                     "kelebihan potongan (total − satu transaksi). `approve_ganda_di_audit_log` = penanda tambahan.",
             rincian={"transaksi_kas_kecil_berlebih": int(r["lebih"]), "approve_ganda_di_audit_log": tw})


# ── E-12 / E-22 adjustment ──────────────────────────────────────────────────────────────────────────────────────
@query("E-12", "Adjustment/approval: mutasi stok ganda per dokumen", asal=["A2-02", "A3-12"],
       koleksi=["inventory_movements", "adjustments"], biaya="scan inventory_movements bagian ref_type=adjustment (index tidak membantu)",
       heavy=True)
def q_e12(c: Ctx) -> R:
    if not c.has("inventory_movements"):
        return R(status="tidak_berlaku", catatan="inventory_movements tidak ada")
    rows = c.agg("inventory_movements", [
        {"$match": {"deleted_at": None, "ref_type": "adjustment", "ref_id": {"$type": "string"}}},
        {"$group": {"_id": {"r": "$ref_id", "i": "$item_id"}, "n": {"$sum": 1}, "tot": {"$sum": NUM("total_cost")},
                    "mn": {"$min": NUM("total_cost")}, "q": {"$sum": NUM("qty")}}},
        {"$match": {"n": {"$gt": 1}}},
        {"$group": {"_id": None, "baris": {"$sum": 1}, "lebih": {"$sum": {"$subtract": ["$n", 1]}},
                    "nominal": {"$sum": {"$abs": {"$subtract": ["$tot", "$mn"]}}}}}])
    r = rows[0] if rows else {"baris": 0, "lebih": 0, "nominal": 0}
    adj = c.agg("adjustments", [{"$match": {"deleted_at": None, "status": "approved"}},
                                {"$match": {"$expr": {"$gt": [{"$size": {"$ifNull": ["$movement_ids", []]}},
                                                              {"$size": {"$ifNull": ["$lines", []]}}]}}},
                                {"$count": "n"}]) if c.has("adjustments") else []
    adj = int(adj[0]["n"]) if adj else 0
    return R(jumlah=int(r["baris"]) + adj, nominal=r2(r["nominal"]),
             catatan="Jumlah = pasangan (adjustment,item) dengan >1 mutasi + adjustment disetujui yang movement_ids-nya "
                     "lebih banyak dari baris. Nominal = |total_cost lebih| (perkiraan).",
             rincian={"pasangan_adjustment_item_kembar": int(r["baris"]), "mutasi_berlebih": int(r["lebih"]),
                      "adjustment_movement_ids_gt_baris": adj})


@query("E-22", "Adjustment bernilai 0 (harga 0 / netting) padahal ada qty", asal=["A2-04"],
       koleksi=["adjustments"], biaya="scan adjustments (kecil)")
def q_e22(c: Ctx) -> R:
    if not c.has("adjustments"):
        return R(status="tidak_berlaku", catatan="adjustments tidak ada")
    base = {"deleted_at": None, "status": "approved"}
    z = c.agg("adjustments", [{"$match": base}, {"$group": {
        "_id": None, "n": {"$sum": 1},
        "nol": {"$sum": {"$cond": [{"$lt": [{"$abs": NUM("total_value")}, 0.005]}, 1, 0]}},
        "kecil": {"$sum": 1}}}])
    ln = c.agg("adjustments", [{"$match": base}, {"$unwind": "$lines"}, {"$group": {
        "_id": None, "baris": {"$sum": 1},
        "harga_nol": {"$sum": {"$cond": [{"$lte": [NUM("lines.unit_cost"), 0]}, 1, 0]}},
        "qty_harga_nol": {"$sum": {"$cond": [{"$lte": [NUM("lines.unit_cost"), 0]}, {"$abs": NUM("lines.qty_delta")}, 0]}}}}])
    z = z[0] if z else {"n": 0, "nol": 0}
    ln = ln[0] if ln else {"baris": 0, "harga_nol": 0, "qty_harga_nol": 0}
    return R(jumlah=int(z["nol"]), nominal=None,
             catatan="Jumlah = adjustment disetujui ber-total_value 0 (JE bernilai 0). Nominal tak bisa dihitung (harga 0).",
             rincian={"adjustment_disetujui": int(z["n"]), "baris_harga_0": int(ln["harga_nol"]),
                      "qty_terdampak_harga_0": r2(ln["qty_harga_nol"])})


# ── E-13 service charge / insentif ganda ────────────────────────────────────────────────────────────────────────
@query("E-13", "Service charge / insentif: dokumen ganda per periode+toko", asal=["A3-03", "R4-07"],
       koleksi=["service_charge_periods", "incentive_runs"], biaya="scan kecil")
def q_e13(c: Ctx) -> R:
    out: dict[str, Any] = {}
    total_n = 0
    nominal = 0.0
    live = {"deleted_at": None, "status": {"$nin": ["void", "cancelled", "rejected"]}}
    if c.has("service_charge_periods"):
        r = c.agg("service_charge_periods", [{"$match": live}, {"$group": {
            "_id": {"p": "$period", "o": "$outlet_id"}, "n": {"$sum": 1}, "tot": {"$sum": NUM("distributable")},
            "mx": {"$max": NUM("distributable")}}}, {"$match": {"n": {"$gt": 1}}},
            {"$group": {"_id": None, "kel": {"$sum": 1}, "lebih": {"$sum": {"$subtract": ["$n", 1]}},
                        "nom": {"$sum": {"$subtract": ["$tot", "$mx"]}}}}])
        r = r[0] if r else {"kel": 0, "lebih": 0, "nom": 0}
        out["service_charge"] = {"kelompok_kembar": int(r["kel"]), "dokumen_berlebih": int(r["lebih"]), "nominal_lebih": r2(r["nom"])}
        total_n += int(r["kel"])
        nominal += float(r["nom"])
    if c.has("incentive_runs"):
        r = c.agg("incentive_runs", [{"$match": live}, {"$group": {
            "_id": {"p": "$period", "o": "$outlet_id", "s": "$scheme_id"}, "n": {"$sum": 1},
            "tot": {"$sum": NUM("total_amount")}, "mx": {"$max": NUM("total_amount")}}}, {"$match": {"n": {"$gt": 1}}},
            {"$group": {"_id": None, "kel": {"$sum": 1}, "lebih": {"$sum": {"$subtract": ["$n", 1]}},
                        "nom": {"$sum": {"$subtract": ["$tot", "$mx"]}}}}])
        r = r[0] if r else {"kel": 0, "lebih": 0, "nom": 0}
        out["insentif"] = {"kelompok_kembar": int(r["kel"]), "dokumen_berlebih": int(r["lebih"]), "nominal_lebih": r2(r["nom"])}
        total_n += int(r["kel"])
        nominal += float(r["nom"])
    if not out:
        return R(status="tidak_berlaku", catatan="koleksi tidak ada")
    return R(jumlah=total_n, nominal=r2(nominal),
             catatan="Kelompok (periode+toko[+skema]) dengan >1 dokumen aktif (selain void/cancelled/rejected); payroll "
                     "menjumlah semuanya. Nominal = kelebihan (Σ − dokumen terbesar).", rincian=out)


# ── E-14 voucher ────────────────────────────────────────────────────────────────────────────────────────────────
@query("E-14", "Voucher: redeem ganda / redeem tanpa jurnal", asal=["B-02", "R4-06"], koleksi=["vouchers", "audit_log"],
       biaya="scan vouchers (kecil-sedang); audit_log via index entity_type")
def q_e14(c: Ctx) -> R:
    if not c.has("vouchers"):
        return R(status="tidak_berlaku", catatan="vouchers tidak ada")
    nj = c.agg("vouchers", [{"$match": {"deleted_at": None, "status": "redeemed",
                                         "$or": [{"journal_entry_redeem_id": None}, {"journal_entry_redeem_id": ""}]}},
                            {"$group": {"_id": None, "n": {"$sum": 1}, "nom": {"$sum": NUM("redeemed_amount")}}}])
    nj = nj[0] if nj else {"n": 0, "nom": 0}
    tw = c.agg("audit_log", [{"$match": {"entity_type": "voucher", "action": "redeem"}},
                             {"$group": {"_id": "$entity_id", "n": {"$sum": 1}}}, {"$match": {"n": {"$gt": 1}}},
                             {"$group": {"_id": None, "dok": {"$sum": 1}, "lebih": {"$sum": {"$subtract": ["$n", 1]}}}}]) \
        if c.has("audit_log") else []
    tw = tw[0] if tw else {"dok": 0, "lebih": 0}
    return R(jumlah=int(tw["dok"]) + int(nj["n"]), nominal=r2(nj["nom"]),
             catatan="Jumlah = voucher dengan >1 peristiwa 'redeem' di audit_log (penukaran ganda) + voucher redeemed "
                     "tanpa jurnal. Nominal = nilai voucher redeemed tanpa jurnal.",
             rincian={"voucher_redeem_ganda": int(tw["dok"]), "redeem_berlebih": int(tw["lebih"]),
                      "redeemed_tanpa_jurnal": int(nj["n"])})


# ── E-15 invoice supplier kembar ────────────────────────────────────────────────────────────────────────────────
@query("E-15", "Invoice supplier kembar (nomor ternormalisasi) lintas PO/GR", asal=["B-03", "A2-11", "A1-33", "R4-27"],
       koleksi=["ap_ledgers", "goods_receipts"], biaya="scan ap_ledgers+goods_receipts, $group dengan ekspresi normalisasi")
def q_e15(c: Ctx) -> R:
    out: dict[str, Any] = {}
    total_n = 0
    nominal = 0.0
    specs = [("ap_ledgers", {"deleted_at": None, "invoice_no": {"$type": "string", "$ne": ""}}, "amount", "gr_id"),
             ("goods_receipts", {"deleted_at": None, "status": {"$ne": "void"}, "invoice_no": {"$type": "string", "$ne": ""}},
              "grand_total", "po_id")]
    for coll, match, amt, link in specs:
        if not c.has(coll):
            continue
        rows = c.agg(coll, [{"$match": match}, {"$group": {
            "_id": {"v": "$vendor_id", "k": NORM("invoice_no")}, "n": {"$sum": 1}, "tot": {"$sum": NUM(amt)},
            "mx": {"$max": NUM(amt)}, "links": {"$addToSet": "$" + link}, "raw": {"$addToSet": "$invoice_no"}}},
            {"$match": {"n": {"$gt": 1}}},
            {"$group": {"_id": None, "kel": {"$sum": 1}, "lebih": {"$sum": {"$subtract": ["$n", 1]}},
                        "nom": {"$sum": {"$subtract": ["$tot", "$mx"]}},
                        "beda_tulisan": {"$sum": {"$cond": [{"$gt": [{"$size": "$raw"}, 1]}, 1, 0]}},
                        "lintas_link": {"$sum": {"$cond": [{"$gt": [{"$size": "$links"}, 1]}, 1, 0]}}}}])
        r = rows[0] if rows else {"kel": 0, "lebih": 0, "nom": 0, "beda_tulisan": 0, "lintas_link": 0}
        out[coll] = {"kelompok_kembar": int(r["kel"]), "dokumen_berlebih": int(r["lebih"]),
                     "nominal_lebih": r2(r["nom"]), "kelompok_beda_huruf_atau_spasi": int(r["beda_tulisan"]),
                     "kelompok_lintas_" + link: int(r["lintas_link"])}
        total_n += int(r["kel"])
        nominal += float(r["nom"])
    if not out:
        return R(status="tidak_berlaku", catatan="ap_ledgers/goods_receipts tidak ada")
    return R(jumlah=total_n, nominal=r2(nominal),
             catatan="Kelompok (vendor, nomor invoice ternormalisasi: huruf kecil tanpa spasi/tanda baca) dengan >1 dokumen. "
                     "Nominal = Σ − dokumen terbesar (batas bawah kelebihan hutang). Nomor invoice TIDAK ditampilkan. "
                     "Kasus sah (satu invoice → beberapa GR) ikut terhitung; periksa `lintas_*`.", rincian=out)


# ── E-18 jurnal ke periode tertutup / belum dibuat ──────────────────────────────────────────────────────────────
@query("E-18", "Jurnal ke periode tertutup/terkunci (sesudah ditutup) atau periode yang belum punya dokumen periode",
       asal=["A1-01", "R4-23"], koleksi=["journal_entries", "accounting_periods"],
       biaya="group journal_entries per period (index period+posted_at) + count per periode tertutup")
def q_e18(c: Ctx) -> R:
    if not c.has("journal_entries"):
        return R(status="tidak_berlaku", catatan="journal_entries tidak ada")
    periods = c.agg("accounting_periods", [{"$project": {"_id": 0, "period": 1, "status": 1, "closed_at": 1,
                                                          "locked_at": 1}}]) if c.has("accounting_periods") else []
    known = {str(p.get("period")): p for p in periods}
    closed = [p for p in periods if p.get("status") in ("closed", "locked")]
    max_closed = max((str(p["period"]) for p in closed), default=None)
    after_close = 0
    after_close_nom = 0.0
    detail_closed = {}
    for p in closed:
        cut = p.get("locked_at") if p.get("status") == "locked" and p.get("locked_at") else (p.get("closed_at") or p.get("locked_at"))
        if not cut:
            continue
        flt = {"period": p["period"], "deleted_at": None, "status": {"$in": ["posted", None]},
               "posted_at": {"$gt": cut}}
        n = c.count("journal_entries", flt)
        if n:
            nom = c.agg("journal_entries", [{"$match": flt}, {"$group": {"_id": None, "dr": {"$sum": NUM("total_dr")}}}])
            v = float(nom[0]["dr"]) if nom else 0.0
            detail_closed[str(p["period"])] = {"jurnal": n, "total_dr": r2(v)}
            after_close += n
            after_close_nom += v
    per = c.agg("journal_entries", [{"$match": {"deleted_at": None}},
                                    {"$group": {"_id": "$period", "n": {"$sum": 1}, "dr": {"$sum": NUM("total_dr")}}}])
    valid = re.compile(r"^\d{4}-(0[1-9]|1[0-2])$")
    no_doc = [(str(r["_id"]), int(r["n"]), float(r["dr"])) for r in per if r["_id"] is not None and str(r["_id"]) not in known]
    no_doc_n = sum(n for _, n, _ in no_doc)
    no_doc_before_closed = [x for x in no_doc if max_closed and x[0] < max_closed and valid.match(x[0])]
    invalid = [(p, n, d) for p, n, d in no_doc if not valid.match(p)]
    return R(jumlah=after_close + sum(n for _, n, _ in no_doc_before_closed), nominal=r2(after_close_nom + sum(d for _, _, d in no_doc_before_closed)),
             catatan="Jumlah = jurnal posted SESUDAH periodenya ditutup/dikunci (posted_at > closed_at/locked_at) + jurnal di periode "
                     "yang belum punya dokumen periode TETAPI lebih lama dari periode tertutup terbaru (celah kunci). "
                     "Nominal = Σ total_dr jurnal-jurnal itu.",
             rincian={"periode_tertutup_atau_terkunci": len(closed), "jurnal_sesudah_penutupan": after_close,
                      "rincian_per_periode": detail_closed, "periode_tanpa_dokumen_jumlah": len(no_doc),
                      "jurnal_di_periode_tanpa_dokumen": no_doc_n,
                      "di_antaranya_sebelum_periode_tertutup_terbaru": sum(n for _, n, _ in no_doc_before_closed),
                      "jurnal_periode_format_tidak_valid": sum(n for _, n, _ in invalid),
                      "periode_tertutup_tanpa_closed_at": sum(1 for p in closed if not (p.get("closed_at") or p.get("locked_at")))})


# ── E-20 saldo awal AP tak bisa dilunasi ────────────────────────────────────────────────────────────────────────
@query("E-20", "Hutang tanpa GR (saldo awal/impor) yang masih bersaldo", asal=["A1-09"], koleksi=["ap_ledgers", "journal_entries"],
       biaya="scan ap_ledgers (kecil)")
def q_e20(c: Ctx) -> R:
    if not c.has("ap_ledgers"):
        return R(status="tidak_berlaku", catatan="ap_ledgers tidak ada")
    r = c.agg("ap_ledgers", [{"$match": {"deleted_at": None, "gr_id": None, "$expr": {"$gt": [NUM("balance"), 0.01]}}},
                             {"$group": {"_id": None, "n": {"$sum": 1}, "nom": {"$sum": NUM("balance")}}}])
    r = r[0] if r else {"n": 0, "nom": 0}
    ob = c.count("journal_entries", {"source_type": "ap_opening"}) if c.has("journal_entries") else 0
    return R(jumlah=int(r["n"]), nominal=r2(r["nom"]),
             catatan="Hutang tanpa gr_id (saldo awal/impor) yang masih bersaldo; pelunasan lewat GR tidak menyentuhnya "
                     "(perlu cek pelunasan lewat pembayaran langsung).", rincian={"jurnal_ap_opening": ob})


# ── E-21 nilai stok vs GL ───────────────────────────────────────────────────────────────────────────────────────
# Nilai mutasi seperti aplikasi (services/_inventory/valuation.VALUE_EXPR): total_cost bertanda; data lama tanpa
# total_cost → qty × unit_cost.
_MV_VALUE = {"$convert": {"input": {"$ifNull": ["$total_cost", {"$multiply": [NUM("qty"), NUM("unit_cost")]}]},
                          "to": "double", "onError": 0, "onNull": 0}}


@query("E-21", "Nilai stok rata-rata tertimbang bergerak (Σ nilai mutasi, = laporan) vs saldo GL persediaan + saldo biaya",
       asal=["A2-03", "B-04", "L-15"], koleksi=["inventory_movements", "inventory_cost_balances", "journal_entries",
                                                "system_settings"],
       biaya="BERAT: group seluruh inventory_movements dan $unwind seluruh journal_entries", heavy=True)
def q_e21(c: Ctx) -> R:
    """Sesudah P1-3 (L-15) laporan/valuasi/matrix/Excel/eksekutif memakai SATU fungsi: nilai = Σ total_cost per
    (item, toko) = qty × rata-rata tertimbang bergerak; posisi qty ≤ 0 tidak bernilai di laporan. Nominal = nilai laporan −
    saldo GL persediaan. Rincian: nilai cara lama (qty × biaya mutasi terakhir) sebagai pembanding, dan saldo biaya
    `inventory_cost_balances` yang menyimpang dari buku besar mutasi (harus 0; dipulihkan migrasi startup)."""
    if not c.has("inventory_movements"):
        return R(status="tidak_berlaku", catatan="inventory_movements tidak ada")
    pos = c.agg("inventory_movements", [
        {"$match": {"deleted_at": None}},
        {"$sort": {"movement_date": 1, "created_at": 1}},
        {"$group": {"_id": {"i": "$item_id", "o": "$outlet_id"}, "qty": {"$sum": NUM("qty")},
                    "val": {"$sum": _MV_VALUE}, "cost": {"$last": NUM("unit_cost")}}}])
    n = neg = zero = 0
    nilai = nilai_neg = nilai_buku = nilai_lama = 0.0
    ledger: dict[str, tuple[float, float]] = {}
    for p in pos:
        q, v, last = float(p.get("qty") or 0), float(p.get("val") or 0), float(p.get("cost") or 0)
        n += 1
        nilai_buku += v
        ledger[f"{p['_id'].get('o')}:{p['_id'].get('i')}"] = (q, v)
        if q > 1e-9:
            nilai += v
            nilai_lama += q * last
            if v <= 0:
                zero += 1
        elif q < -1e-9:
            neg += 1
            nilai_neg += v
    drift = drift_nom = 0
    if c.has("inventory_cost_balances"):
        for b in c.agg("inventory_cost_balances", [{"$group": {"_id": "$id", "q": {"$sum": NUM("qty")}, "v": {"$sum": NUM("value")}}}]):
            lq, lv = ledger.get(str(b["_id"]), (0.0, 0.0))
            if abs(float(b.get("q") or 0) - lq) > 1e-6 or abs(float(b.get("v") or 0) - lv) > 0.01:
                drift += 1
                drift_nom += abs(float(b.get("v") or 0) - lv)
    rinci = {"posisi_item_outlet": n, "nilai_laporan_aplikasi": r2(nilai), "nilai_buku_besar_stok_semua_posisi": r2(nilai_buku),
             "nilai_cara_lama_biaya_terakhir": r2(nilai_lama), "posisi_qty_negatif": neg, "nilai_posisi_negatif": r2(nilai_neg),
             "posisi_qty_positif_biaya_nol": zero, "saldo_biaya_menyimpang": drift, "nilai_saldo_biaya_menyimpang": r2(drift_nom)}
    gl, ids = c.gl_net("inventory", prefix=True)
    if gl is None:
        return R(jumlah=neg, nominal=None, status="ok",
                 catatan="Pemetaan GL 'inventory' tidak terbaca → tidak ada pembanding GL.", rincian=rinci)
    return R(jumlah=neg + zero + drift, nominal=r2(nilai - gl),
             catatan="Nominal = nilai stok laporan (rata-rata tertimbang bergerak, Σ total_cost posisi qty > 0) − saldo Dr GL "
                     "akun persediaan (positif = laporan > GL). Jumlah = posisi bermasalah (qty negatif, qty positif bernilai "
                     "≤ 0) + saldo biaya yang menyimpang dari buku besar mutasi.",
             rincian={**rinci, "saldo_gl_persediaan": r2(gl), "akun_persediaan_dipetakan": len(ids)})


# ── E-23 / E-43 satuan & kosakata movement ──────────────────────────────────────────────────────────────────────
@query("E-23", "Satuan (UOM) tidak kanonis: item dengan >1 satuan pada mutasi; mutasi bersatuan ≠ satuan dasar item",
       asal=["A2-07", "A2-08", "L-16"], koleksi=["inventory_movements", "items"],
       biaya="scan inventory_movements (group per item & satuan)", heavy=True)
def q_e23(c: Ctx) -> R:
    """Sesudah P1-3 (L-16) mutasi disimpan dalam satuan dasar item (`items.unit_default`); satuan input lain dikonversi
    (`unit_factor`, `unit_input`) atau ditolak. Rincian `mutasi_satuan_beda_master_tanpa_konversi` harus berhenti naik."""
    if not c.has("inventory_movements"):
        return R(status="tidak_berlaku", catatan="inventory_movements tidak ada")
    multi = c.agg("inventory_movements", [
        {"$match": {"deleted_at": None, "unit": {"$type": "string"}}},
        {"$group": {"_id": "$item_id", "u": {"$addToSet": {"$toLower": "$unit"}}}},
        {"$match": {"$expr": {"$gt": [{"$size": "$u"}, 1]}}}, {"$count": "n"}])
    multi = int(multi[0]["n"]) if multi else 0
    vocab = c.agg("inventory_movements", [{"$match": {"deleted_at": None}},
                                          {"$group": {"_id": {"$toLower": {"$ifNull": ["$unit", "(kosong)"]}},
                                                      "n": {"$sum": 1}}}, {"$sort": {"n": -1}}, {"$limit": 40}])
    iv, base = [], {}
    if c.has("items"):
        iv = c.agg("items", [{"$match": {"deleted_at": None}},
                             {"$group": {"_id": {"$toLower": {"$ifNull": ["$unit_default", "(kosong)"]}}, "n": {"$sum": 1}}},
                             {"$sort": {"n": -1}}, {"$limit": 40}])
        base = {str(r["_id"]): str(r.get("u") or "").strip().lower() for r in c.agg(
            "items", [{"$group": {"_id": "$id", "u": {"$first": "$unit_default"}}}])}
    beda = konversi = 0
    for r in c.agg("inventory_movements", [
            {"$match": {"deleted_at": None, "unit": {"$type": "string"}}},
            {"$group": {"_id": {"i": "$item_id", "u": {"$toLower": "$unit"},
                                "f": {"$cond": [{"$ifNull": ["$unit_factor", False]}, 1, 0]}},
                        "n": {"$sum": 1}}}]):
        k = r["_id"]
        if k.get("f"):
            konversi += int(r["n"])
        d = base.get(str(k.get("i")))
        if d and str(k.get("u") or "").strip() != d:
            beda += int(r["n"])
    return R(jumlah=multi, nominal=None,
             catatan="Jumlah = item yang mutasinya memakai >1 satuan (penjumlahan qty lintas satuan salah). Kosakata satuan "
                     "= teks satuan (bukan data pribadi).",
             rincian={"item_dengan_banyak_satuan_di_mutasi": multi,
                      "mutasi_satuan_beda_master_tanpa_konversi": beda,
                      "mutasi_hasil_konversi_satuan": konversi,
                      "kosakata_satuan_mutasi_top40": {str(r["_id"]): int(r["n"]) for r in vocab},
                      "kosakata_satuan_master_item_top40": {str(r["_id"]): int(r["n"]) for r in iv}})


@query("E-43", "Kosakata movement_type (GR menulis 'receipt'; pembaca mencari nama lain)", asal=["A2-09", "B-05"],
       koleksi=["inventory_movements"], biaya="scan inventory_movements", heavy=True)
def q_e43(c: Ctx) -> R:
    if not c.has("inventory_movements"):
        return R(status="tidak_berlaku", catatan="inventory_movements tidak ada")
    rows = c.agg("inventory_movements", [{"$match": {"deleted_at": None}},
                                         {"$group": {"_id": {"$ifNull": ["$movement_type", "(kosong)"]}, "n": {"$sum": 1}}}])
    voc = {str(r["_id"]): int(r["n"]) for r in rows}
    ghost = sum(voc.get(k, 0) for k in ("purchase_receive", "sale"))
    return R(jumlah=len(voc), nominal=None,
             catatan="Jumlah = banyaknya nilai movement_type berbeda. `pembaca_AI_mencari_tapi_adakah` = mutasi bertipe yang "
                     "dicari pembaca (purchase_receive/sale): 0 berarti pembaca itu buta.",
             rincian={"movement_type": voc, "pembaca_AI_mencari_tapi_adakah": ghost})


# ── E-24 cuti dengan employee_id = users.id ─────────────────────────────────────────────────────────────────────
@query("E-24", "Cuti dengan employee_id yang bukan karyawan (= users.id) / outlet kosong", asal=["A3-07", "B-12"],
       koleksi=["leave_requests", "employees", "users"], biaya="group leave_requests per employee_id (kecil)")
def q_e24(c: Ctx) -> R:
    if not c.has("leave_requests"):
        return R(status="tidak_berlaku", catatan="leave_requests tidak ada")
    emp = {str(r["_id"]) for r in c.agg("employees", [{"$group": {"_id": "$id"}}])} if c.has("employees") else set()
    usr = {str(r["_id"]) for r in c.agg("users", [{"$group": {"_id": "$id"}}])} if c.has("users") else set()
    rows = c.agg("leave_requests", [{"$match": {"deleted_at": None}},
                                    {"$group": {"_id": "$employee_id", "n": {"$sum": 1},
                                                "tanpa_outlet": {"$sum": {"$cond": [{"$in": [{"$type": "$outlet_id"}, ["missing", "null"]]}, 1, 0]}},
                                                "hari": {"$sum": NUM("days_count")}}}])
    total = sum(int(r["n"]) for r in rows)
    as_user = sum(int(r["n"]) for r in rows if str(r["_id"]) in usr and str(r["_id"]) not in emp)
    orphan = sum(int(r["n"]) for r in rows if str(r["_id"]) not in usr and str(r["_id"]) not in emp)
    no_outlet = sum(int(r["tanpa_outlet"]) for r in rows)
    return R(jumlah=as_user + orphan, nominal=None,
             catatan="Jumlah = cuti yang employee_id-nya BUKAN id karyawan: sebagian id pengguna (as_user), sebagian yatim.",
             rincian={"cuti_total": total, "employee_id_adalah_users_id": as_user, "employee_id_yatim": orphan,
                      "cuti_tanpa_outlet": no_outlet})


# ── E-25 karyawan di >1 payroll per periode ─────────────────────────────────────────────────────────────────────
@query("E-25", "Karyawan muncul di >1 siklus payroll aktif pada periode yang sama", asal=["A3-04", "R4-08"],
       koleksi=["payroll_cycles"], biaya="$unwind employees pada payroll_cycles aktif")
def q_e25(c: Ctx) -> R:
    if not c.has("payroll_cycles"):
        return R(status="tidak_berlaku", catatan="payroll_cycles tidak ada")
    rows = c.agg("payroll_cycles", [
        {"$match": {"deleted_at": None, "status": {"$in": ["draft", "approved", "posted"]}}},
        {"$unwind": "$employees"},
        {"$group": {"_id": {"p": "$period", "e": "$employees.employee_id"}, "n": {"$sum": 1},
                    "th": {"$sum": NUM("employees.take_home")}, "mn": {"$min": NUM("employees.take_home")},
                    "siklus": {"$addToSet": "$id"}}},
        {"$match": {"n": {"$gt": 1}}},
        {"$group": {"_id": None, "kel": {"$sum": 1}, "lebih": {"$sum": {"$subtract": ["$n", 1]}},
                    "nominal": {"$sum": {"$subtract": ["$th", "$mn"]}}}}])
    r = rows[0] if rows else {"kel": 0, "lebih": 0, "nominal": 0}
    return R(jumlah=int(r["kel"]), nominal=r2(r["nominal"]),
             catatan="Jumlah = pasangan (periode, karyawan) yang ada di >1 siklus draft/approved/posted. Nominal = take-home "
                     "berlebih (Σ − yang terkecil).", rincian={"baris_slip_berlebih": int(r["lebih"])})


# ── E-26 uang muka reservasi tanpa jurnal ───────────────────────────────────────────────────────────────────────
@query("E-26", "Uang muka reservasi (deposit) yang hanya berupa status tanpa jurnal", asal=["A2-22"],
       koleksi=["reservations", "journal_entries"], biaya="scan reservations (kecil) + count JE source_type")
def q_e26(c: Ctx) -> R:
    if not c.has("reservations"):
        return R(status="tidak_berlaku", catatan="reservations tidak ada")
    rows = c.agg("reservations", [{"$match": {"deleted_at": None, "$expr": {"$gt": [NUM("deposit_amount"), 0]}}},
                                  {"$group": {"_id": {"$ifNull": ["$deposit_status", "(kosong)"]}, "n": {"$sum": 1},
                                              "nom": {"$sum": NUM("deposit_amount")}}}])
    by = {str(r["_id"]): {"n": int(r["n"]), "nominal": r2(r["nom"])} for r in rows}
    je = c.count("journal_entries", {"source_type": {"$regex": "reserv|deposit"}}) if c.has("journal_entries") else 0
    return R(jumlah=sum(v["n"] for v in by.values()), nominal=r2(sum(v["nominal"] or 0 for v in by.values())),
             catatan="Reservasi ber-deposit > 0 menurut status; jurnal ber-source_type reserv*/deposit* dihitung sebagai pembanding.",
             rincian={"per_deposit_status": by, "jurnal_source_type_reservasi_deposit": je})


# ── E-28 / E-54 kasbon ──────────────────────────────────────────────────────────────────────────────────────────
@query("E-28", "Kasbon: field amount kosong sementara principal terisi (tier approval membaca amount)", asal=["A3-09"],
       koleksi=["employee_advances"], biaya="scan employee_advances (kecil)")
def q_e28(c: Ctx) -> R:
    if not c.has("employee_advances"):
        return R(status="tidak_berlaku", catatan="employee_advances tidak ada")
    r = c.agg("employee_advances", [{"$match": {"deleted_at": None, "$expr": {"$gt": [NUM("principal"), 0]}}},
                                    {"$group": {"_id": None, "n": {"$sum": 1},
                                                "tanpa_amount": {"$sum": {"$cond": [{"$lte": [NUM("amount"), 0]}, 1, 0]}},
                                                "nominal": {"$sum": {"$cond": [{"$lte": [NUM("amount"), 0]}, NUM("principal"), 0]}}}}])
    r = r[0] if r else {"n": 0, "tanpa_amount": 0, "nominal": 0}
    return R(jumlah=int(r["tanpa_amount"]), nominal=r2(r["nominal"]),
             catatan="Jumlah = kasbon yang amount-nya 0/kosong padahal principal terisi (tier approval membaca amount → tier "
                     "terendah). Nominal = Σ principal kasbon itu.", rincian={"kasbon_total": int(r["n"])})


@query("E-54", "Cicilan kasbon lewat jatuh tempo tapi belum dipotong", asal=["A3-14"], koleksi=["employee_advances"],
       biaya="$unwind schedule employee_advances (kecil)")
def q_e54(c: Ctx) -> R:
    if not c.has("employee_advances"):
        return R(status="tidak_berlaku", catatan="employee_advances tidak ada")
    cur = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m")
    r = c.agg("employee_advances", [{"$match": {"deleted_at": None, "status": "repaying"}}, {"$unwind": "$schedule"},
                                    {"$match": {"schedule.paid": {"$ne": True}, "schedule.period": {"$lt": cur}}},
                                    {"$group": {"_id": None, "n": {"$sum": 1}, "nom": {"$sum": NUM("schedule.amount")}}}])
    r = r[0] if r else {"n": 0, "nom": 0}
    return R(jumlah=int(r["n"]), nominal=r2(r["nom"]),
             catatan=f"Baris jadwal ber-periode < {cur} (UTC) yang belum paid pada kasbon berstatus repaying.")


# ── E-31 / E-32 / E-36 ──────────────────────────────────────────────────────────────────────────────────────────
@query("E-31", "Transisi tanpa klaim: PR menjadi >1 PO; voucher kas dengan sumber sama >1; transfer status ganda", asal=["A1-14", "A2-10", "A2-18", "A3-19", "R4-01"],
       koleksi=["purchase_orders", "cash_vouchers"], biaya="$unwind pr_ids purchase_orders + group cash_vouchers")
def q_e31(c: Ctx) -> R:
    out: dict[str, Any] = {}
    n = 0
    if c.has("purchase_orders"):
        r = c.agg("purchase_orders", [{"$match": {"deleted_at": None, "status": {"$nin": ["cancelled", "rejected", "void"]},
                                                 "pr_ids": {"$type": "array"}}}, {"$unwind": "$pr_ids"},
                                      {"$group": {"_id": "$pr_ids", "n": {"$sum": 1}}}, {"$match": {"n": {"$gt": 1}}},
                                      {"$group": {"_id": None, "pr": {"$sum": 1}, "lebih": {"$sum": {"$subtract": ["$n", 1]}}}}])
        r = r[0] if r else {"pr": 0, "lebih": 0}
        out["PR_menjadi_lebih_dari_satu_PO"] = {"pr": int(r["pr"]), "po_berlebih": int(r["lebih"])}
        n += int(r["pr"])
    if c.has("cash_vouchers"):
        r = c.agg("cash_vouchers", [{"$match": {"deleted_at": None, "status": {"$nin": ["void", "rejected"]},
                                               "source.id": {"$type": "string"}}},
                                    {"$group": {"_id": {"t": "$source.type", "i": "$source.id"}, "n": {"$sum": 1},
                                                "tot": {"$sum": NUM("total")}, "mx": {"$max": NUM("total")}}},
                                    {"$match": {"n": {"$gt": 1}}},
                                    {"$group": {"_id": None, "sumber": {"$sum": 1}, "nom": {"$sum": {"$subtract": ["$tot", "$mx"]}}}}])
        r = r[0] if r else {"sumber": 0, "nom": 0}
        out["voucher_kas_sumber_sama"] = {"sumber": int(r["sumber"]), "nominal_lebih": r2(r["nom"])}
        n += int(r["sumber"])
    if not out:
        return R(status="tidak_berlaku", catatan="koleksi tidak ada")
    return R(jumlah=n, nominal=out.get("voucher_kas_sumber_sama", {}).get("nominal_lebih"),
             catatan="Hanya dua bentuk yang bisa dilihat di data akhir: PR→>1 PO dan voucher kas ber-sumber sama >1. "
                     "Transisi status ganda lain tidak meninggalkan jejak di data akhir.", rincian=out)


@query("E-32", "Tanpa pemisahan tugas: pembuat = penyetuju pada dokumen keuangan", asal=["A1-15"],
       koleksi=["cash_vouchers", "credit_notes", "fund_transfers", "reimbursements", "payment_requests", "journal_entries"],
       biaya="scan koleksi dokumen (kecil-sedang)")
def q_e32(c: Ctx) -> R:
    out: dict[str, Any] = {}
    n = 0
    nom = 0.0
    for coll, amt, extra in (("cash_vouchers", "total", {}), ("credit_notes", "total", {}), ("fund_transfers", "amount", {}),
                             ("reimbursements", "amount", {}), ("payment_requests", "amount", {}),
                             ("journal_entries", "total_dr", {"source_type": "manual"})):
        if not c.has(coll):
            continue
        appr = "posted_by" if coll == "journal_entries" else "approved_by"
        flt = {"deleted_at": None, "created_by": {"$type": "string"}, appr: {"$type": "string"}, **extra,
               "$expr": {"$eq": ["$created_by", "$" + appr]}}
        r = c.agg(coll, [{"$match": flt}, {"$group": {"_id": None, "n": {"$sum": 1}, "nom": {"$sum": NUM(amt)}}}])
        r = r[0] if r else {"n": 0, "nom": 0}
        out[coll] = {"n": int(r["n"]), "nominal": r2(r["nom"])}
        n += int(r["n"])
        nom += float(r["nom"])
    return R(jumlah=n, nominal=r2(nom),
             catatan="Dokumen yang created_by == approved_by (jurnal manual: posted_by). Menandai SoD gagal, bukan penyalahgunaan; "
                     "pada organisasi kecil sebagian sah. Payment sudah punya SoD di kode (seharusnya 0).", rincian=out)


@query("E-36", "COA: klasifikasi bebas (nilai type/category beragam)", asal=["A1-19"], koleksi=["chart_of_accounts"], biaya="scan COA (kecil)")
def q_e36(c: Ctx) -> R:
    if not c.has("chart_of_accounts"):
        return R(status="tidak_berlaku", catatan="chart_of_accounts tidak ada")
    t = c.agg("chart_of_accounts", [{"$match": {"deleted_at": None}}, {"$group": {"_id": {"$ifNull": ["$type", "(kosong)"]}, "n": {"$sum": 1}}}])
    k = c.agg("chart_of_accounts", [{"$match": {"deleted_at": None}}, {"$group": {"_id": {"$ifNull": ["$category", "(kosong)"]}, "n": {"$sum": 1}}}])
    nb = c.agg("chart_of_accounts", [{"$match": {"deleted_at": None}}, {"$group": {"_id": {"$ifNull": ["$normal_balance", "(kosong)"]}, "n": {"$sum": 1}}}])
    return R(jumlah=len(t) + len(k), nominal=None, catatan="Jumlah = banyaknya nilai berbeda untuk type + category; daftar nilai di rincian.",
             rincian={"type": {str(r["_id"]): int(r["n"]) for r in t}, "category": {str(r["_id"]): int(r["n"]) for r in k},
                      "normal_balance": {str(r["_id"]): int(r["n"]) for r in nb}})


# ── E-35 / E-37 subledger vs GL ─────────────────────────────────────────────────────────────────────────────────
@query("E-35", "Saldo piutang AR (subledger) vs akun kontrol GL", asal=["A1-18", "B-09", "A1-05"],
       koleksi=["ar_invoices", "journal_entries", "system_settings"], biaya="BERAT: $unwind seluruh journal_entries (dipakai bersama E-21/E-37)",
       heavy=True)
def q_e35(c: Ctx) -> R:
    if not c.has("ar_invoices"):
        return R(status="tidak_berlaku", catatan="ar_invoices tidak ada")
    sub = c.agg("ar_invoices", [{"$match": {"deleted_at": None, "status": {"$nin": ["draft", "cancelled", "void"]}}},
                                {"$group": {"_id": None, "n": {"$sum": 1}, "out": {"$sum": NUM("outstanding")},
                                            "wo": {"$sum": {"$cond": [{"$eq": ["$status", "written_off"]}, NUM("total_amount"), 0]}}}}])
    sub = sub[0] if sub else {"n": 0, "out": 0, "wo": 0}
    gl, ids = c.gl_net("ar_receivable")
    if gl is None:
        return R(jumlah=None, nominal=None, catatan="Pemetaan GL 'ar_receivable' tidak terbaca.",
                 rincian={"subledger_outstanding": r2(sub["out"])})
    diff = gl - float(sub["out"])
    return R(jumlah=int(sub["n"]), nominal=r2(diff),
             catatan="Nominal = saldo GL piutang (Dr−Cr) − Σ outstanding invoice (selain draft/cancelled/void). Positif = GL lebih "
                     "besar dari subledger (mis. write-off tanpa jurnal / kredit tak dijurnal).",
             rincian={"subledger_outstanding": r2(sub["out"]), "saldo_gl_piutang": r2(gl), "akun_gl": len(ids),
                      "invoice_dihitung": int(sub["n"])})


@query("E-37", "Saldo hutang AP (subledger ap_ledgers) vs akun kontrol GL", asal=["A1-20", "A1-09"],
       koleksi=["ap_ledgers", "journal_entries", "system_settings"], biaya="BERAT: memakai agregat GL bersama", heavy=True)
def q_e37(c: Ctx) -> R:
    if not c.has("ap_ledgers"):
        return R(status="tidak_berlaku", catatan="ap_ledgers tidak ada")
    sub = c.agg("ap_ledgers", [{"$match": {"deleted_at": None}}, {"$group": {
        "_id": None, "n": {"$sum": 1}, "bal": {"$sum": NUM("balance")},
        "neg": {"$sum": {"$cond": [{"$lt": [NUM("balance"), -0.01]}, 1, 0]}}}}])
    sub = sub[0] if sub else {"n": 0, "bal": 0, "neg": 0}
    gl, ids = c.gl_net("accounts_payable")
    if gl is None:
        return R(jumlah=None, nominal=None, catatan="Pemetaan GL 'accounts_payable' tidak terbaca.",
                 rincian={"subledger_balance": r2(sub["bal"])})
    diff = (-gl) - float(sub["bal"])
    return R(jumlah=int(sub["neg"]), nominal=r2(diff),
             catatan="Nominal = saldo kredit GL hutang (−(Dr−Cr)) − Σ balance ap_ledgers. Jumlah = ledger bersaldo negatif.",
             rincian={"subledger_balance": r2(sub["bal"]), "saldo_kredit_gl_hutang": r2(-gl), "akun_gl": len(ids),
                      "ledger": int(sub["n"])})


# ── E-39 nomor kembar & index unik ──────────────────────────────────────────────────────────────────────────────
DOC_NO_COLLS = ("journal_entries", "purchase_requests", "purchase_orders", "goods_receipts", "foc_entries", "employee_advances",
                "leave_requests", "reimbursements", "overtime_requests", "credit_notes", "payment_runs", "payment_requests",
                "transfers", "adjustments", "opname_sessions", "payroll_cycles", "urgent_purchases", "cash_vouchers",
                "fund_transfers")
EXTRA_NO = (("ar_invoices", "invoice_no"), ("fixed_assets", "asset_code"), ("vouchers", "code"),
            ("petty_cash_transactions", "doc_no"), ("service_charge_periods", "doc_no"), ("kdo_bdo_orders", "doc_no"),
            ("ap_ledgers", "invoice_no"))


@query("E-39", "Nomor dokumen kembar per koleksi (doc_no/invoice_no/asset_code/…), penyusutan (aset,periode) kembar",
       asal=["A1-23", "A1-31", "B-10"], koleksi=list(DOC_NO_COLLS) + [x[0] for x in EXTRA_NO],
       biaya="scan per koleksi ($group nomor). Koleksi ber-index unik doc_no memakai index.", heavy=False)
def q_e39(c: Ctx) -> R:
    out: dict[str, Any] = {}
    kel = 0
    skipped: list[str] = []
    for coll, fld in [(x, "doc_no") for x in DOC_NO_COLLS] + list(EXTRA_NO):
        if not c.has(coll):
            continue
        if c.skip_heavy and c.big(coll) and coll != "journal_entries":
            skipped.append(coll)
            continue
        r = c.agg(coll, [{"$match": {fld: {"$type": "string", "$ne": ""}}},
                         {"$group": {"_id": "$" + fld, "n": {"$sum": 1}}}, {"$match": {"n": {"$gt": 1}}},
                         {"$group": {"_id": None, "kel": {"$sum": 1}, "lebih": {"$sum": {"$subtract": ["$n", 1]}}}}])
        r = r[0] if r else {"kel": 0, "lebih": 0}
        if r["kel"] or fld != "doc_no":
            out[f"{coll}.{fld}"] = {"kelompok": int(r["kel"]), "dokumen_berlebih": int(r["lebih"])}
        kel += int(r["kel"])
    if c.has("depreciation_entries"):
        r = c.agg("depreciation_entries", [{"$group": {"_id": {"a": "$asset_id", "p": "$period"}, "n": {"$sum": 1}}},
                                           {"$match": {"n": {"$gt": 1}}}, {"$count": "n"}])
        out["depreciation_entries.(asset_id,period)"] = {"kelompok": int(r[0]["n"]) if r else 0}
        kel += int(r[0]["n"]) if r else 0
    return R(jumlah=kel, nominal=None,
             catatan="Jumlah = kelompok nomor kembar (nomor TIDAK ditampilkan). `ap_ledgers.invoice_no` kembar lintas vendor "
                     "bisa sah (dibedakan di E-15). Koleksi bernilai nol hanya ditampilkan bila field-nya bukan doc_no.",
             rincian={"per_koleksi_field": out, "dilewati_karena_besar": skipped})


@query("KTR-INDEX", "Index unik yang seharusnya ada (id, doc_no, jurnal per sumber, daily_sales, payroll) — hilang = data lama menghalangi",
       asal=["E-39", "B-10"], koleksi=[], biaya="metadata (listIndexes)")
def q_ktr_index(c: Ctx) -> R:
    def keys(i: dict) -> list[str]:
        k = i.get("key")
        if isinstance(k, dict):
            return list(k.keys())
        return [x[0] for x in (k or [])]

    expected = sorted(c.names)
    exempt: set[str] = {"recipe_versions"}
    try:  # daftar koleksi aktif dari registri aplikasi bila tersedia (di container backend: selalu)
        from core import collections as reg  # type: ignore[attr-defined]
        expected = sorted(set(reg.active_names()) & c.names)
        from core.db import _ID_NOT_UNIQUE  # type: ignore[attr-defined]
        exempt |= set(_ID_NOT_UNIQUE)
    except Exception:  # noqa: BLE001
        expected = [n for n in expected if not _internal_coll(n)]
    missing_id: list[str] = []
    missing_docno: list[str] = []
    for name in expected:
        try:
            idx = c.db[name].list_indexes()
        except Exception:  # noqa: BLE001
            continue
        uniq_on = lambda f: any(i.get("unique") and keys(i) == [f] for i in idx)  # noqa: E731
        if name not in exempt and not uniq_on("id"):
            missing_id.append(name)
        if name in DOC_NO_COLLS and not uniq_on("doc_no"):
            missing_docno.append(name)
    named = {"journal_entries": "je_source_unique_partial", "daily_sales": "ds_outlet_date_unique",
             "payroll_cycles": "payroll_period_outlet_active_unique", "service_charge_periods": "sc_period_outlet_inprogress_unique"}
    missing_named = []
    for coll, nm in named.items():
        if c.has(coll):
            try:
                if not any(i.get("name") == nm for i in c.db[coll].list_indexes()):
                    missing_named.append(f"{coll}:{nm}")
            except Exception:  # noqa: BLE001
                pass
    return R(jumlah=len(missing_id) + len(missing_docno) + len(missing_named), nominal=None,
             catatan="Index unik hilang menandakan boot gagal membuatnya (duplikat lama) atau koleksi belum pernah diakses aplikasi. "
                     "Hanya koleksi aktif di registri yang diperiksa.",
             rincian={"tanpa_index_unik_id": missing_id, "tanpa_index_unik_doc_no": missing_docno,
                      "index_bernama_hilang": missing_named})


# ── E-44..E-47, E-52, E-55, E-57, E-58, E-63, E-66, E-74 ────────────────────────────────────────────────────────
@query("E-44", "Opname: counted_qty negatif diterima", asal=["A2-12"], koleksi=["opname_sessions"], biaya="scan opname_sessions (kecil)")
def q_e44(c: Ctx) -> R:
    if not c.has("opname_sessions"):
        return R(status="tidak_berlaku", catatan="opname_sessions tidak ada")
    r = c.agg("opname_sessions", [{"$match": {"deleted_at": None}}, {"$unwind": "$lines"},
                                  {"$match": {"lines.counted_qty": {"$lt": 0}}},
                                  {"$group": {"_id": None, "baris": {"$sum": 1}, "nilai": {"$sum": {"$abs": {"$multiply": [NUM("lines.counted_qty"), NUM("lines.unit_cost")]}}}}}])
    r = r[0] if r else {"baris": 0, "nilai": 0}
    return R(jumlah=int(r["baris"]), nominal=r2(r["nilai"]), catatan="Baris opname bertanda qty hitung < 0; nominal = |qty × biaya|.")


@query("E-45", "Kas kecil overdraw (balance_after < 0)", asal=["A2-13", "R4-05"], koleksi=["petty_cash_transactions"], biaya="scan petty_cash_transactions")
def q_e45(c: Ctx) -> R:
    if not c.has("petty_cash_transactions"):
        return R(status="tidak_berlaku", catatan="petty_cash_transactions tidak ada")
    r = c.agg("petty_cash_transactions", [{"$match": {"deleted_at": None, "$expr": {"$lt": [NUM("balance_after"), -0.01]}}},
                                          {"$group": {"_id": "$outlet_id", "n": {"$sum": 1}, "min": {"$min": NUM("balance_after")}}}])
    return R(jumlah=sum(int(x["n"]) for x in r), nominal=r2(min((float(x["min"]) for x in r), default=0.0)),
             catatan="Jumlah = transaksi dengan saldo sesudah < 0; nominal = saldo terendah (paling minus).",
             rincian={"toko_terdampak": len(r)}, contoh=c.ids("petty_cash_transactions", {"$expr": {"$lt": [NUM("balance_after"), -0.01]}}))


@query("E-46", "Pembelian mendesak: total ≤ 0 atau tanpa tanggal", asal=["A2-14"], koleksi=["urgent_purchases"], biaya="scan urgent_purchases")
def q_e46(c: Ctx) -> R:
    if not c.has("urgent_purchases"):
        return R(status="tidak_berlaku", catatan="urgent_purchases tidak ada")
    neg = c.count("urgent_purchases", {"deleted_at": None, "$expr": {"$lte": [NUM("total"), 0]}})
    nod = c.count("urgent_purchases", {"deleted_at": None, "$or": [{"purchase_date": None}, {"purchase_date": ""}]})
    return R(jumlah=neg + nod, nominal=None, catatan="total ≤ 0 (negatif/nol) + tanpa purchase_date.", rincian={"total_le_0": neg, "tanpa_tanggal": nod})


@query("E-47", "Master generik: nama vendor/item kembar setelah normalisasi", asal=["A2-15", "B-14"], koleksi=["vendors", "items"], biaya="scan master (kecil)")
def q_e47(c: Ctx) -> R:
    out: dict[str, Any] = {}
    n = 0
    for coll in ("vendors", "items"):
        if not c.has(coll):
            continue
        r = c.agg(coll, [{"$match": {"deleted_at": None, "name": {"$type": "string"}}},
                         {"$group": {"_id": NORM("name"), "n": {"$sum": 1}}}, {"$match": {"n": {"$gt": 1}}},
                         {"$group": {"_id": None, "kel": {"$sum": 1}, "lebih": {"$sum": {"$subtract": ["$n", 1]}}}}])
        r = r[0] if r else {"kel": 0, "lebih": 0}
        out[coll] = {"kelompok_nama_kembar": int(r["kel"]), "dokumen_berlebih": int(r["lebih"])}
        n += int(r["kel"])
    return R(jumlah=n, nominal=None, catatan="Nama ternormalisasi (huruf kecil tanpa spasi/tanda baca) yang dipakai >1 master; nama tak ditampilkan.", rincian=out)


@query("E-52", "Tautan karyawan↔pengguna: email pengguna kembar (case-insensitive) / user_id karyawan tak unik", asal=["A3-11", "B-13"],
       koleksi=["users", "employees"], biaya="scan users/employees (kecil)")
def q_e52(c: Ctx) -> R:
    out: dict[str, Any] = {}
    n = 0
    if c.has("users"):
        r = c.agg("users", [{"$match": {"email": {"$type": "string"}}}, {"$group": {"_id": {"$toLower": "$email"}, "n": {"$sum": 1}}},
                            {"$match": {"n": {"$gt": 1}}}, {"$count": "n"}])
        out["email_pengguna_kembar_kelompok"] = int(r[0]["n"]) if r else 0
        n += out["email_pengguna_kembar_kelompok"]
    if c.has("employees"):
        r = c.agg("employees", [{"$match": {"deleted_at": None, "user_id": {"$type": "string"}}},
                                {"$group": {"_id": "$user_id", "n": {"$sum": 1}}}, {"$match": {"n": {"$gt": 1}}}, {"$count": "n"}])
        out["user_id_karyawan_kembar_kelompok"] = int(r[0]["n"]) if r else 0
        n += out["user_id_karyawan_kembar_kelompok"]
        out["karyawan_aktif_tanpa_user_id"] = c.count("employees", {"deleted_at": None, "status": "active", "user_id": None})
    return R(jumlah=n, nominal=None, catatan="Email tidak ditampilkan; hanya jumlah kelompok kembar.", rincian=out)


@query("E-55", "Payroll posted tanpa journal_entry_id (post gagal sebagian)", asal=["A3-15"], koleksi=["payroll_cycles"], biaya="scan payroll_cycles")
def q_e55(c: Ctx) -> R:
    if not c.has("payroll_cycles"):
        return R(status="tidak_berlaku", catatan="payroll_cycles tidak ada")
    r = c.agg("payroll_cycles", [{"$match": {"deleted_at": None, "status": "posted", "$or": [{"journal_entry_id": None}, {"journal_entry_id": ""}]}},
                                 {"$group": {"_id": None, "n": {"$sum": 1}, "nom": {"$sum": NUM("total_take_home")}}}])
    r = r[0] if r else {"n": 0, "nom": 0}
    return R(jumlah=int(r["n"]), nominal=r2(r["nom"]), catatan="Siklus berstatus posted yang journal_entry_id-nya kosong; nominal = total take-home.",
             contoh=c.ids("payroll_cycles", {"deleted_at": None, "status": "posted", "journal_entry_id": None}))


@query("E-57", "system_settings dengan kunci kembar (ekspor→impor tidak lossless)", asal=["A3-17", "B-16"], koleksi=["system_settings"], biaya="scan system_settings (kecil)")
def q_e57(c: Ctx) -> R:
    if not c.has("system_settings"):
        return R(status="tidak_berlaku", catatan="system_settings tidak ada")
    r = c.agg("system_settings", [{"$group": {"_id": "$key", "n": {"$sum": 1}}}, {"$match": {"n": {"$gt": 1}}},
                                  {"$group": {"_id": None, "kel": {"$sum": 1}, "lebih": {"$sum": {"$subtract": ["$n", 1]}}}}])
    r = r[0] if r else {"kel": 0, "lebih": 0}
    return R(jumlah=int(r["kel"]), nominal=None, catatan="Kunci setting yang muncul >1; nama kunci tidak ditampilkan.", rincian={"dokumen_berlebih": int(r["lebih"])})


@query("E-58", "Koleksi *_archive tak terdaftar (jumlah dokumen & ukuran)", asal=["A3-18"], koleksi=[], biaya="metadata (estimatedDocumentCount)")
def q_e58(c: Ctx) -> R:
    arch = {n: c.est(n) for n in sorted(c.names) if n.endswith("_archive")}
    return R(jumlah=sum(arch.values()), nominal=None, catatan="Dokumen di koleksi *_archive (di luar registri, tanpa retensi).",
             rincian={"per_koleksi": arch, "job_applications": c.est("job_applications") if c.has("job_applications") else 0})


@query("E-63", "Nilai negatif tersimpan pada dokumen uang (validasi lemah)", asal=["A1-26"],
       koleksi=["ar_invoices", "goods_receipts", "purchase_orders", "payment_requests", "petty_cash_transactions", "urgent_purchases", "cash_vouchers", "reimbursements", "credit_notes"],
       biaya="scan beberapa koleksi")
def q_e63(c: Ctx) -> R:
    out: dict[str, Any] = {}
    n = 0
    nom = 0.0
    for coll, fld in (("ar_invoices", "total_amount"), ("goods_receipts", "grand_total"), ("purchase_orders", "grand_total"),
                      ("payment_requests", "amount"), ("petty_cash_transactions", "amount"), ("urgent_purchases", "total"),
                      ("cash_vouchers", "total"), ("reimbursements", "amount"), ("credit_notes", "total")):
        if not c.has(coll) or (c.skip_heavy and c.big(coll)):
            continue
        r = c.agg(coll, [{"$match": {"deleted_at": None, "$expr": {"$lt": [NUM(fld), 0]}}},
                         {"$group": {"_id": None, "n": {"$sum": 1}, "nom": {"$sum": NUM(fld)}}}])
        r = r[0] if r else {"n": 0, "nom": 0}
        if r["n"]:
            out[f"{coll}.{fld}"] = {"n": int(r["n"]), "nominal": r2(r["nom"])}
        n += int(r["n"])
        nom += float(r["nom"])
    return R(jumlah=n, nominal=r2(nom), catatan="Dokumen aktif ber-nominal < 0 (hanya koleksi yang punya kasus ditampilkan).", rincian=out)


@query("E-64", "Kosakata status per koleksi utama (enum basi / tak terpusat)", asal=["A1-28"],
       koleksi=["ar_invoices", "ap_ledgers", "purchase_orders", "goods_receipts", "payment_requests", "journal_entries", "payroll_cycles", "credit_notes", "cash_vouchers"],
       biaya="group status (index status ada di sebagian)")
def q_e64(c: Ctx) -> R:
    out: dict[str, Any] = {}
    for coll in ("ar_invoices", "ap_ledgers", "purchase_orders", "goods_receipts", "payment_requests", "journal_entries",
                 "payroll_cycles", "credit_notes", "cash_vouchers", "adjustments", "urgent_purchases", "reimbursements"):
        if not c.has(coll) or (c.skip_heavy and c.big(coll)):
            continue
        rows = c.agg(coll, [{"$group": {"_id": {"$ifNull": ["$status", "(kosong)"]}, "n": {"$sum": 1}}}])
        out[coll] = {str(r["_id"]): int(r["n"]) for r in rows}
    return R(jumlah=sum(len(v) for v in out.values()), nominal=None, catatan="Jumlah = total nilai status berbeda; bandingkan dengan daftar resmi di kode.", rincian=out)


@query("E-66", "Jurnal berstatus void (bukan jurnal pembalik) per source_type", asal=["A1-32"], koleksi=["journal_entries"],
       biaya="scan journal_entries bagian status=void")
def q_e66(c: Ctx) -> R:
    if not c.has("journal_entries"):
        return R(status="tidak_berlaku", catatan="journal_entries tidak ada")
    rows = c.agg("journal_entries", [{"$match": {"status": "void"}},
                                     {"$group": {"_id": {"$ifNull": ["$source_type", "(kosong)"]}, "n": {"$sum": 1}, "dr": {"$sum": NUM("total_dr")}}}])
    return R(jumlah=sum(int(r["n"]) for r in rows), nominal=r2(sum(float(r["dr"]) for r in rows)),
             catatan="Jurnal void (terhapus lunak, bukan dibalik); nominal = Σ total_dr.",
             rincian={str(r["_id"]): {"n": int(r["n"]), "total_dr": r2(r["dr"])} for r in rows})


@query("E-74", "Jurnal otomatis dengan baris coa_code kosong (representasi campur)", asal=["B-19"], koleksi=["journal_entries"],
       biaya="scan journal_entries", heavy=True)
def q_e74(c: Ctx) -> R:
    if not c.has("journal_entries"):
        return R(status="tidak_berlaku", catatan="journal_entries tidak ada")
    n = c.count("journal_entries", {"deleted_at": None, "lines": {"$elemMatch": {"coa_code": None}}})
    return R(jumlah=n, nominal=None, catatan="Jurnal yang punya ≥1 baris dengan coa_code null/hilang (pelaporan per kode harus lewat coa_id).")


@query("E-19", "Invoice AR ber-PPN terbit tanpa dokumen Faktur Pajak (tax_invoices) — e-Faktur/e-Bupot", asal=["A1-08", "A1-22"],
       koleksi=["ar_invoices", "tax_invoices", "efaktur_export_jobs", "ebupot_export_jobs", "withholding_transactions"],
       biaya="scan ar_invoices + $lookup tax_invoices (kecil)")
def q_e19(c: Ctx) -> R:
    """P1-1 (L-14): sejak perbaikan, invoice ber-PPN yang terbit saat entitas PKP SELALU punya satu dokumen tax_invoices
    (identitas pembeli divalidasi sebelum terbit). Yang tidak punya = data lama / sebelum Profil Pajak diatur."""
    if not c.has("ar_invoices"):
        return R(status="tidak_berlaku", catatan="ar_invoices tidak ada")
    base = [{"$match": {"deleted_at": None, "status": {"$nin": ["draft", "cancelled", "void"]},
                        "$expr": {"$gt": [NUM("tax_amount"), 0]}}}]
    no_id = {"$cond": [{"$and": [{"$in": [{"$ifNull": ["$customer_npwp", ""]}, [""]]},
                                 {"$in": [{"$ifNull": ["$customer_nik", ""]}, [""]]},
                                 {"$in": [{"$ifNull": ["$customer_passport", ""]}, [""]]}]}, 1, 0]}
    grp = {"$group": {"_id": None, "n": {"$sum": 1}, "ppn": {"$sum": NUM("tax_amount")}, "tanpa_identitas": {"$sum": no_id}}}
    if c.has("tax_invoices"):
        pipe = base + [{"$lookup": {"from": "tax_invoices", "localField": "id", "foreignField": "source_id", "as": "fk"}},
                       {"$match": {"fk.0": {"$exists": False}}}, grp]
    else:
        pipe = base + [grp]
    r = c.agg("ar_invoices", pipe)
    r = r[0] if r else {"n": 0, "ppn": 0, "tanpa_identitas": 0}
    semua = c.agg("ar_invoices", base + [{"$group": {"_id": None, "n": {"$sum": 1}}}])
    ti = c.agg("tax_invoices", [{"$group": {"_id": {"$ifNull": ["$status", "(kosong)"]}, "n": {"$sum": 1}}}]) \
        if c.has("tax_invoices") else []
    ef = c.est("efaktur_export_jobs") if c.has("efaktur_export_jobs") else 0
    eb = c.est("ebupot_export_jobs") if c.has("ebupot_export_jobs") else 0
    wt = c.agg("withholding_transactions", [{"$match": {"deleted_at": None}}, {"$group": {
        "_id": {"$ifNull": ["$wh_type", "(kosong)"]}, "n": {"$sum": 1}, "nom": {"$sum": NUM("wh_amount")},
        "tanpa_rujukan_bupot": {"$sum": {"$cond": [{"$in": [{"$ifNull": ["$bupot_ref", ""]}, [""]]}, 1, 0]}}}}]) \
        if c.has("withholding_transactions") else []
    return R(jumlah=int(r["n"]), nominal=r2(r["ppn"]),
             catatan="Jumlah/nominal = invoice AR ber-PPN terbit TANPA dokumen Faktur Pajak (tax_invoices) & PPN-nya — tidak "
                     "akan masuk berkas e-Faktur Coretax. Ekspor e-Faktur masa tsb membuatkan dokumennya bila identitas pembeli "
                     "lengkap; invoice lama tanpa ketentuan PPN (E-41) perlu koreksi. Perlu konsultan pajak.",
             rincian={"invoice_ppn_terbit": int(semua[0]["n"]) if semua else 0,
                      "tanpa_faktur_dan_tanpa_identitas_pembeli": int(r["tanpa_identitas"]),
                      "tax_invoices_per_status": {str(x["_id"]): int(x["n"]) for x in ti},
                      "efaktur_export_jobs": ef, "ebupot_export_jobs": eb,
                      "withholding_per_jenis": {str(x["_id"]): {"n": int(x["n"]), "nominal": r2(x["nom"]),
                                                                "tanpa_rujukan_bupot": int(x["tanpa_rujukan_bupot"])}
                                                for x in wt}})


@query("E-40", "payment_requests: dua skema dokumen (tanpa gl_debit_id / payee_type / request_date)", asal=["A1-24"],
       koleksi=["payment_requests"], biaya="scan payment_requests (kecil-sedang)")
def q_e40(c: Ctx) -> R:
    if not c.has("payment_requests"):
        return R(status="tidak_berlaku", catatan="payment_requests tidak ada")
    miss = lambda f: {"$or": [{f: None}, {f: ""}]}  # noqa: E731
    base = {"deleted_at": None}
    out = {f: c.count("payment_requests", {**base, **miss(f)}) for f in ("gl_debit_id", "payee_type", "request_date", "bank_account_id")}
    anyfield = c.agg("payment_requests", [{"$match": {**base, "$or": [miss("gl_debit_id"), miss("payee_type"), miss("request_date")]}},
                                          {"$group": {"_id": None, "n": {"$sum": 1}, "nom": {"$sum": NUM("amount")}}}])
    r = anyfield[0] if anyfield else {"n": 0, "nom": 0}
    return R(jumlah=int(r["n"]), nominal=r2(r["nom"]),
             catatan="Dokumen yang kehilangan salah satu dari gl_debit_id / payee_type / request_date (skema lama) — payment run menolak/gagal "
                     "pada dokumen tanpa gl_debit_id. Nominal = Σ amount dokumen itu.", rincian={"field_kosong": out})


@query("E-41", "PPN 12% × DPP penuh tanpa metode DPP (bukan DPP nilai lain 11/12) pada invoice AR", asal=["A1-25", "R4-26"],
       koleksi=["ar_invoices"], biaya="scan ar_invoices + $unwind lines (kecil)")
def q_e41(c: Ctx) -> R:
    """P1-1 (L-13): baris ber-PPN dari kode yang sudah diperbaiki selalu menyimpan `dpp_method` (nilai_lain_11_12 atau
    harga_jual yang dipilih di Profil Pajak). Tarif 12 % tanpa `dpp_method` = hitungan lama 12 % × harga penuh."""
    if not c.has("ar_invoices"):
        return R(status="tidak_berlaku", catatan="ar_invoices tidak ada")
    base = [{"$match": {"deleted_at": None, "status": {"$nin": ["draft", "cancelled", "void"]}}}, {"$unwind": "$lines"},
            {"$match": {"lines.ppn_rate": {"$gte": 0.119, "$lte": 0.121}}}]
    r = c.agg("ar_invoices", base + [{"$match": {"lines.dpp_method": {"$in": [None, ""]}}},
                                     {"$group": {"_id": None, "baris": {"$sum": 1}, "ppn": {"$sum": NUM("lines.ppn")},
                                                 "dpp": {"$sum": NUM("lines.dpp")}}}])
    r = r[0] if r else {"baris": 0, "ppn": 0, "dpp": 0}
    per_metode = c.agg("ar_invoices", base + [{"$group": {"_id": {"$ifNull": ["$lines.dpp_method", "(tanpa metode)"]},
                                                          "baris": {"$sum": 1}}}])
    return R(jumlah=int(r["baris"]), nominal=r2(float(r["ppn"]) / 12.0),
             catatan="Jumlah = baris invoice ber-tarif PPN 12% yang dihitung TANPA metode DPP (12% × harga penuh, kode lama). "
                     "Nominal = PERKIRAAN kelebihan PPN bila seharusnya DPP nilai lain 11/12 (PPN × 1/12). Baris "
                     "`harga_jual` (barang mewah, pilihan Profil Pajak) tidak dihitung — lihat rincian. PERLU KONSULTAN PAJAK.",
             rincian={"dpp_total": r2(r["dpp"]), "ppn_total": r2(r["ppn"]),
                      "baris_12_per_metode_dpp": {str(x["_id"]): int(x["baris"]) for x in per_metode}})


@query("E-71", "Invoice AR draft yang menggantung (nomor sudah terpakai, jurnal tak pernah terbentuk)", asal=["B-15"], koleksi=["ar_invoices"],
       biaya="scan ar_invoices (kecil)")
def q_e71(c: Ctx) -> R:
    if not c.has("ar_invoices"):
        return R(status="tidak_berlaku", catatan="ar_invoices tidak ada")
    cut = (dt.datetime.now(dt.timezone.utc) - dt.timedelta(days=1)).isoformat()
    r = c.agg("ar_invoices", [{"$match": {"deleted_at": None, "status": "draft", "invoice_no": {"$type": "string", "$ne": ""},
                                          "created_at": {"$lt": cut}, "$or": [{"je_id": None}, {"je_id": ""}]}},
                              {"$group": {"_id": None, "n": {"$sum": 1}, "nom": {"$sum": NUM("total_amount")}}}])
    r = r[0] if r else {"n": 0, "nom": 0}
    return R(jumlah=int(r["n"]), nominal=r2(r["nom"]),
             catatan="Draft bernomor, berumur > 1 hari, tanpa je_id. Sebagian bisa draft sah yang belum diposting; kasus B-15 (auto_post gagal 409) "
                     "tak bisa dibedakan dari draft biasa — periksa manual.")


@query("E-17", "Lembur disetujui (tidak ada tautan ke payroll) / lembur tanpa outlet", asal=["A3-08"], koleksi=["overtime_requests"], biaya="scan overtime_requests")
def q_e17(c: Ctx) -> R:
    if not c.has("overtime_requests"):
        return R(status="tidak_berlaku", catatan="overtime_requests tidak ada")
    r = c.agg("overtime_requests", [{"$match": {"deleted_at": None}}, {"$group": {
        "_id": {"$ifNull": ["$status", "(kosong)"]}, "n": {"$sum": 1}, "jam": {"$sum": NUM("hours")},
        "tanpa_outlet": {"$sum": {"$cond": [{"$in": [{"$type": "$outlet_id"}, ["missing", "null"]]}, 1, 0]}}}}])
    appr = [x for x in r if x["_id"] == "approved"]
    return R(jumlah=int(appr[0]["n"]) if appr else 0, nominal=None,
             catatan="Jumlah = lembur disetujui; jam disetujui di rincian. Rupiah tak bisa dihitung (tarif lembur tak tersimpan).",
             rincian={"per_status": {str(x["_id"]): {"n": int(x["n"]), "jam": r2(x["jam"]), "tanpa_outlet": int(x["tanpa_outlet"])} for x in r}})


@query("KTR-METODE-BAYAR", "Metode bayar bertipe di luar daftar yang dikenal (dijurnal ke Kas)", asal=["C-06", "A1-30"],
       koleksi=["payment_methods"], biaya="scan payment_methods (kecil)")
def q_ktr_metode(c: Ctx) -> R:
    if not c.has("payment_methods"):
        return R(status="tidak_berlaku", catatan="payment_methods tidak ada")
    rows = c.agg("payment_methods", [{"$match": {"deleted_at": None}}, {"$group": {
        "_id": {"t": {"$ifNull": ["$type", "(kosong)"]}, "aktif": {"$ifNull": ["$active", True]}}, "n": {"$sum": 1},
        "tanpa_rekening": {"$sum": {"$cond": [{"$in": [{"$type": "$bank_account_id"}, ["missing", "null"]]}, 1, 0]}}}}])
    known = {"cash", "bank", "transfer", "qris", "card", "ewallet", "marketplace", "voucher", "edc"}
    odd = [r for r in rows if str(r["_id"]["t"]).lower() not in known]
    return R(jumlah=sum(int(r["n"]) for r in odd), nominal=None,
             catatan="Daftar 'dikenal' = tebakan konservatif; periksa nilai tipe di rincian dan cocokkan dengan resolver penerimaan.",
             rincian={"tipe": {f"{r['_id']['t']}|aktif={r['_id']['aktif']}": {"n": int(r["n"]), "tanpa_rekening": int(r["tanpa_rekening"])} for r in rows}})


# ── KONTROL UMUM ────────────────────────────────────────────────────────────────────────────────────────────────
@query("KTR-JE-SEIMBANG", "Jurnal tak seimbang (header / dari baris), kurang dari 2 baris, periode ≠ tanggal", asal=["E-33", "E-74"],
       koleksi=["journal_entries"], biaya="BERAT: scan penuh journal_entries (satu pass)", heavy=True)
def q_ktr_je_seimbang(c: Ctx) -> R:
    if not c.has("journal_entries"):
        return R(status="tidak_berlaku", catatan="journal_entries tidak ada")
    r = c.agg("journal_entries", [
        {"$match": {"deleted_at": None, "status": {"$in": ["posted", None]}}},
        {"$addFields": {"_sd": {"$sum": "$lines.dr"}, "_sc": {"$sum": "$lines.cr"}, "_nl": {"$size": {"$ifNull": ["$lines", []]}}}},
        {"$group": {"_id": None, "n": {"$sum": 1},
                    "tak_seimbang_baris": {"$sum": {"$cond": [{"$gt": [{"$abs": {"$subtract": ["$_sd", "$_sc"]}}, 0.01]}, 1, 0]}},
                    "selisih_baris": {"$sum": {"$abs": {"$subtract": ["$_sd", "$_sc"]}}},
                    "tak_seimbang_header": {"$sum": {"$cond": [{"$gt": [{"$abs": {"$subtract": [NUM("total_dr"), NUM("total_cr")]}}, 0.01]}, 1, 0]}},
                    "tak_seimbang_salah_satu": {"$sum": {"$cond": [{"$or": [
                        {"$gt": [{"$abs": {"$subtract": ["$_sd", "$_sc"]}}, 0.01]},
                        {"$gt": [{"$abs": {"$subtract": [NUM("total_dr"), NUM("total_cr")]}}, 0.01]}]}, 1, 0]}},
                    "header_beda_baris": {"$sum": {"$cond": [{"$gt": [{"$abs": {"$subtract": [NUM("total_dr"), "$_sd"]}}, 0.01]}, 1, 0]}},
                    "kurang_2_baris": {"$sum": {"$cond": [{"$lt": ["$_nl", 2]}, 1, 0]}},
                    "periode_beda_tanggal": {"$sum": {"$cond": [{"$and": [{"$eq": [{"$type": "$entry_date"}, "string"],},
                                                                           {"$ne": [{"$substrCP": ["$entry_date", 0, 7]}, {"$ifNull": ["$period", ""]}]}]}, 1, 0]}}}}])
    r = r[0] if r else {k: 0 for k in ("n", "tak_seimbang_baris", "selisih_baris", "tak_seimbang_header", "tak_seimbang_salah_satu", "header_beda_baris", "kurang_2_baris", "periode_beda_tanggal")}
    return R(jumlah=int(r["tak_seimbang_salah_satu"]), nominal=r2(r["selisih_baris"]),
             catatan="Jumlah = jurnal posted tak seimbang menurut baris ATAU header (tanpa hitung ganda). Nominal = Σ |Dr−Cr| dari baris. "
                     "Baris dr/cr bertipe string diabaikan $sum → muncul sebagai ketidakseimbangan (lihat KTR-UANG).",
             rincian={"jurnal_posted": int(r["n"]), "tak_seimbang_dari_baris": int(r["tak_seimbang_baris"]),
                      "tak_seimbang_header": int(r["tak_seimbang_header"]), "header_beda_dari_baris": int(r["header_beda_baris"]),
                      "kurang_dari_2_baris": int(r["kurang_2_baris"]), "periode_ne_bulan_entry_date": int(r["periode_beda_tanggal"])})


@query("KTR-JE-GANDA", "Jurnal ganda per (source_type, source_id)", asal=["A1-02", "A1-06"], koleksi=["journal_entries"],
       biaya="index je_source_unique_partial (source_type, source_id) — group memakai index")
def q_ktr_je_ganda(c: Ctx) -> R:
    if not c.has("journal_entries"):
        return R(status="tidak_berlaku", catatan="journal_entries tidak ada")
    rows = c.agg("journal_entries", [
        {"$match": {"source_id": {"$type": "string"}, "source_type": {"$type": "string"}}},
        {"$group": {"_id": {"t": "$source_type", "s": "$source_id"}, "n": {"$sum": 1},
                    "aktif": {"$sum": {"$cond": [{"$and": [{"$eq": ["$deleted_at", None]}, {"$ne": ["$status", "void"]}]}, 1, 0]}},
                    "dr": {"$sum": NUM("total_dr")}, "mx": {"$max": NUM("total_dr")}}},
        {"$match": {"$expr": {"$gt": ["$aktif", 1]}}},
        {"$group": {"_id": "$_id.t", "kel": {"$sum": 1}, "lebih": {"$sum": {"$subtract": ["$aktif", 1]}},
                    "nom": {"$sum": {"$subtract": ["$dr", "$mx"]}}}}])
    return R(jumlah=sum(int(r["kel"]) for r in rows), nominal=r2(sum(float(r["nom"]) for r in rows)),
             catatan="Kelompok (source_type, source_id) dengan >1 jurnal AKTIF (belum void/dihapus). Seharusnya 0 bila index unik parsial ada. "
                     "Nominal = Σ total_dr − yang terbesar.",
             rincian={str(r["_id"]): {"kelompok": int(r["kel"]), "jurnal_berlebih": int(r["lebih"]), "nominal": r2(r["nom"])} for r in rows})


# Koleksi → (field outlet, wajib?)
OUTLET_COLLS = (("daily_sales", True), ("petty_cash_transactions", True), ("urgent_purchases", True), ("inventory_movements", True),
                ("goods_receipts", True), ("purchase_requests", True), ("adjustments", True), ("opname_sessions", True),
                ("leave_requests", True), ("overtime_requests", True), ("employees", True), ("kdo_bdo_orders", True),
                ("reservations", True), ("foc_entries", True), ("service_charge_periods", True), ("incentive_runs", True),
                ("purchase_orders", False), ("ap_ledgers", False), ("ar_invoices", False), ("journal_entries", False),
                ("payroll_cycles", False), ("cash_vouchers", False), ("credit_notes", False), ("reimbursements", False))


@query("KTR-OUTLET", "Dokumen tanpa outlet_id atau dengan outlet tak dikenal; tanpa brand_id", asal=["E-16", "E-24", "B-profil"],
       koleksi=[x[0] for x in OUTLET_COLLS], biaya="scan per koleksi ($group outlet_id)")
def q_ktr_outlet(c: Ctx) -> R:
    outs = {str(r["_id"]) for r in c.agg("outlets", [{"$group": {"_id": "$id"}}])} if c.has("outlets") else set()
    brands = {str(r["_id"]) for r in c.agg("brands", [{"$group": {"_id": "$id"}}])} if c.has("brands") else set()
    out: dict[str, Any] = {}
    wajib_bad = 0
    skipped: list[str] = []
    for coll, wajib in OUTLET_COLLS:
        if not c.has(coll):
            continue
        if c.skip_heavy and c.big(coll):
            skipped.append(coll)
            continue
        rows = c.agg(coll, [{"$match": {"deleted_at": None}}, {"$group": {"_id": "$outlet_id", "n": {"$sum": 1}}}])
        total = sum(int(r["n"]) for r in rows)
        missing = sum(int(r["n"]) for r in rows if r["_id"] in (None, ""))
        unknown = sum(int(r["n"]) for r in rows if r["_id"] not in (None, "") and str(r["_id"]) not in outs)
        entry: dict[str, Any] = {"total": total, "tanpa_outlet": missing, "outlet_tak_dikenal": unknown, "wajib_outlet": wajib}
        if coll in ("daily_sales", "journal_entries", "employees", "reservations", "kdo_bdo_orders", "service_charge_periods"):
            br = c.agg(coll, [{"$match": {"deleted_at": None}}, {"$group": {"_id": "$brand_id", "n": {"$sum": 1}}}])
            entry["tanpa_brand"] = sum(int(r["n"]) for r in br if r["_id"] in (None, ""))
            entry["brand_tak_dikenal"] = sum(int(r["n"]) for r in br if r["_id"] not in (None, "") and str(r["_id"]) not in brands)
        if wajib:
            wajib_bad += missing + unknown
        out[coll] = entry
    return R(jumlah=wajib_bad, nominal=None,
             catatan="Jumlah = dokumen pada koleksi yang WAJIB beroutlet yang tanpa/tak-dikenal outlet-nya. Koleksi opsional (tingkat grup) "
                     "dilaporkan tetapi tidak dihitung.", rincian={"per_koleksi": out, "dilewati_karena_besar": skipped})


# Koleksi → daftar field tanggal
DATE_SPEC = {
    "journal_entries": ["entry_date", "posted_at", "created_at"], "ar_invoices": ["invoice_date", "due_date", "created_at"],
    "ar_receipts": ["receipt_date", "created_at"], "ap_ledgers": ["invoice_date", "due_date", "created_at"],
    "goods_receipts": ["receive_date", "invoice_date", "created_at"], "purchase_orders": ["order_date", "created_at"],
    "payment_requests": ["request_date", "payment_date", "created_at"], "daily_sales": ["sales_date", "created_at", "submitted_at"],
    "petty_cash_transactions": ["txn_date", "created_at"], "urgent_purchases": ["purchase_date", "created_at"],
    "inventory_movements": ["movement_date", "created_at"], "adjustments": ["adjustment_date", "created_at"],
    "leave_requests": ["start_date", "end_date", "created_at"], "payroll_cycles": ["payroll_date", "created_at"],
    "employees": ["join_date", "created_at"], "credit_notes": ["date", "created_at"], "cash_vouchers": ["date", "created_at"],
    "reimbursements": ["date", "created_at"], "overtime_requests": ["date", "created_at"], "vouchers": ["issue_date", "created_at"],
    "fixed_assets": ["purchase_date", "created_at"], "audit_log": ["timestamp"],
}


@query("KTR-TANGGAL", "Distribusi format tanggal per koleksi utama (ISO+offset/Z/naive/date-only/non-ISO/BSON datetime) + period tak valid",
       asal=["E-59", "E-60", "B-07", "B-08"], koleksi=list(DATE_SPEC), biaya="BERAT: satu scan $facet per koleksi (koleksi besar dilewati di --skip-heavy)",
       heavy=True)
def q_ktr_tanggal(c: Ctx) -> R:
    out: dict[str, Any] = {}
    skipped: list[str] = []
    nonstd = 0
    for coll, fields in DATE_SPEC.items():
        if not c.has(coll):
            continue
        if c.skip_heavy and c.big(coll):
            skipped.append(coll)
            continue
        facet = {f: [{"$group": {"_id": DATE_CLASS(f), "n": {"$sum": 1}}}] for f in fields}
        res = c.agg(coll, [{"$facet": facet}])
        res = res[0] if res else {}
        per: dict[str, Any] = {}
        for f in fields:
            dist = {str(x["_id"]): int(x["n"]) for x in res.get(f, [])}
            per[f] = dist
            nonstd += sum(n for k, n in dist.items() if k in ("non_iso", "bulan_saja", "iso_naive", "tipe_lain", "bson_datetime"))
        out[coll] = per
    # period tidak valid
    bad_period: dict[str, int] = {}
    for coll in ("journal_entries", "ap_ledgers", "ar_invoices", "payroll_cycles", "service_charge_periods", "leave_requests", "incentive_runs"):
        if not c.has(coll) or (c.skip_heavy and c.big(coll)):
            continue
        n = c.count(coll, {"period": {"$type": "string", "$not": {"$regex": r"^\d{4}-(0[1-9]|1[0-2])$"}}})
        if n:
            bad_period[coll] = n
    return R(jumlah=nonstd + sum(bad_period.values()), nominal=None,
             catatan="Jumlah = nilai tanggal yang BUKAN ISO+offset/Z/date-only baku (naive, non-ISO, bulan-saja, bukan string, BSON datetime) "
                     "+ period berformat tidak valid. Date-only pada kolom *_date dan Z pada created_at adalah bentuk normal. "
                     "Kategori: iso_Z, iso_offset, iso_naive, date_only, bulan_saja, non_iso, bson_datetime, tipe_lain, kosong.",
             rincian={"distribusi": out, "period_tidak_valid": bad_period, "dilewati_karena_besar": skipped})


@query("E-60", "Paparan tanggal UTC vs WIB: jurnal otomatis dibuat 17:00–23:59 UTC dengan entry_date = tanggal UTC", asal=["B-08", "A1-27", "A2-20"],
       koleksi=["journal_entries"], biaya="scan journal_entries", heavy=True)
def q_e60(c: Ctx) -> R:
    if not c.has("journal_entries"):
        return R(status="tidak_berlaku", catatan="journal_entries tidak ada")
    base = {"deleted_at": None, "source_type": {"$nin": ["manual", None]}, "created_at": {"$type": "string"}, "entry_date": {"$type": "string"}}
    expo = {**base, "$expr": {"$and": [
        {"$gte": [{"$substrCP": ["$created_at", 11, 2]}, "17"]},
        {"$eq": [{"$substrCP": ["$created_at", 0, 10]}, "$entry_date"]},
        {"$eq": [{"$regexMatch": {"input": "$created_at", "regex": r"\+07:00$"}}, False]}]}}
    r = c.agg("journal_entries", [{"$match": expo}, {"$group": {"_id": None, "n": {"$sum": 1}, "nom": {"$sum": NUM("total_dr")}}}])
    r = r[0] if r else {"n": 0, "nom": 0}
    return R(jumlah=int(r["n"]), nominal=r2(r["nom"]),
             catatan="BATAS ATAS: jurnal otomatis yang waktu buatnya 17:00–23:59 UTC (= 00:00–06:59 WIB hari berikutnya) dan entry_date sama dengan "
                     "tanggal UTC itu. Hanya sebagian yang benar-benar salah tanggal (tergantung jam transaksi sebenarnya).")


@query("KTR-UANG", "Tipe data uang per field (double/int/long/decimal/string/null) — string diabaikan $sum", asal=["E-61", "B-11"],
       koleksi=[], biaya="BERAT: satu scan $facet per koleksi (+ $unwind lines jurnal); koleksi besar dilewati di --skip-heavy", heavy=True)
def q_ktr_uang(c: Ctx) -> R:
    spec = {"journal_entries": ["total_dr", "total_cr"], "ar_invoices": ["total_amount", "outstanding", "paid_amount"],
            "ar_receipts": ["amount"], "ap_ledgers": ["amount", "balance"], "goods_receipts": ["grand_total", "subtotal"],
            "purchase_orders": ["grand_total"], "payment_requests": ["amount", "wh_amount"],
            "daily_sales": ["grand_total", "service_charge", "tax_amount"], "petty_cash_transactions": ["amount", "balance_after"],
            "urgent_purchases": ["total"], "inventory_movements": ["qty", "unit_cost", "total_cost"],
            "payroll_cycles": ["total_gross", "total_take_home"], "credit_notes": ["total"], "cash_vouchers": ["total"],
            "fund_transfers": ["amount"], "reimbursements": ["amount"], "employee_advances": ["principal"],
            "service_charge_periods": ["distributable", "gross_service"], "incentive_runs": ["total_amount"],
            "fixed_assets": ["purchase_cost"], "vouchers": ["value"], "adjustments": ["total_value"]}
    out: dict[str, Any] = {}
    skipped: list[str] = []
    str_docs = 0
    str_nom = 0.0
    for coll, fields in spec.items():
        if not c.has(coll):
            continue
        if c.skip_heavy and c.big(coll):
            skipped.append(coll)
            continue
        facet = {f: [{"$group": {"_id": TYPE(f), "n": {"$sum": 1}}}] for f in fields}
        facet.update({f + "__nominal_string": [{"$match": {f: {"$type": "string"}}}, {"$group": {"_id": None, "nom": {"$sum": NUM(f)}}}]
                      for f in fields})
        res = c.agg(coll, [{"$facet": facet}])
        res = res[0] if res else {}
        per = {}
        for f in fields:
            dist = {str(x["_id"]): int(x["n"]) for x in res.get(f, [])}
            per[f] = dist
            sn = dist.get("string", 0)
            str_docs += sn
            nm = res.get(f + "__nominal_string") or []
            if nm:
                str_nom += float(nm[0]["nom"])
        out[coll] = per
    lines: dict[str, Any] = {}
    if c.has("journal_entries") and not (c.skip_heavy and c.big("journal_entries")):
        rows = c.agg("journal_entries", [{"$unwind": "$lines"}, {"$group": {"_id": {"dr": TYPE("lines.dr"), "cr": TYPE("lines.cr")}, "n": {"$sum": 1}}}])
        lines = {f"dr={r['_id']['dr']}|cr={r['_id']['cr']}": int(r["n"]) for r in rows}
        str_docs += sum(n for k, n in lines.items() if "string" in k)
    return R(jumlah=str_docs, nominal=r2(str_nom),
             catatan="Jumlah = nilai uang/qty bertipe string (diabaikan $sum). Nominal = nilai numerik dari string itu pada field dokumen "
                     "(tidak termasuk baris jurnal). Tipe selain double/int dilaporkan di rincian.",
             rincian={"distribusi_tipe": out, "baris_jurnal_tipe_dr_cr": lines, "dilewati_karena_besar": skipped})


@query("KTR-GANDA-5S", "Transaksi ganda: nominal & pihak sama, dibuat dalam selang < 5 detik (per koleksi uang)", asal=["E-10", "E-11", "E-12", "E-14"],
       koleksi=["payment_requests", "ar_receipts", "petty_cash_transactions", "urgent_purchases", "cash_vouchers", "fund_transfers", "credit_notes", "reimbursements", "ap_ledgers", "employee_advances"],
       biaya="$group per (pihak, nominal) dengan n>1 — scan per koleksi; hanya created_at/id yang dibawa ke Python", heavy=False)
def q_ktr_ganda5(c: Ctx) -> R:
    spec = [("payment_requests", {"p": "$payee_id", "a": NUM("amount")}, "amount", {"payee_id": {"$type": "string"}}),
            ("ar_receipts", {"p": "$invoice_id", "a": NUM("amount")}, "amount", {}),
            ("petty_cash_transactions", {"p": "$outlet_id", "t": "$type", "a": NUM("amount")}, "amount", {}),
            ("urgent_purchases", {"p": "$outlet_id", "v": "$vendor_id", "a": NUM("total")}, "total", {}),
            ("cash_vouchers", {"p": "$account_id", "a": NUM("total")}, "total", {}),
            ("fund_transfers", {"p": "$from_account_id", "q": "$to_account_id", "a": NUM("amount")}, "amount", {}),
            ("credit_notes", {"p": "$ref.id", "a": NUM("total")}, "total", {}),
            ("reimbursements", {"p": "$employee_id", "a": NUM("amount")}, "amount", {}),
            ("ap_ledgers", {"p": "$vendor_id", "a": NUM("amount")}, "amount", {}),
            ("employee_advances", {"p": "$employee_id", "a": NUM("principal")}, "principal", {})]
    out: dict[str, Any] = {}
    total_pairs = 0
    total_nom = 0.0
    ex: list[str] = []
    for coll, key, amt, extra in spec:
        if not c.has(coll):
            continue
        if c.skip_heavy and c.big(coll):
            out[coll] = "dilewati (besar)"
            continue
        rows = c.agg(coll, [{"$match": {"deleted_at": None, "created_at": {"$type": "string"}, **extra}},
                            {"$group": {"_id": key, "n": {"$sum": 1}, "t": {"$push": "$created_at"}, "ids": {"$push": "$id"}}},
                            {"$match": {"n": {"$gt": 1, "$lt": 50}}}, {"$limit": GROUP_CAP}])
        pairs = 0
        nom = 0.0
        for g in rows:
            ts = sorted((parse_ts(t), i) for t, i in zip(g["t"], g["ids"]) if parse_ts(t) is not None)
            amount = float(g["_id"].get("a") or 0)
            if amount <= 0:
                continue
            hit = set()
            for (t1, i1), (t2, i2) in zip(ts, ts[1:]):
                if t2 - t1 < 5.0:
                    hit.update((i1, i2))
            if hit:
                pairs += 1
                nom += amount * (len(hit) - 1)
                if len(ex) < MAX_EXAMPLES and c.examples:
                    ex.extend([str(i) for i in sorted(hit, key=str)[:1] if isinstance(i, str)])
        out[coll] = {"kelompok_ganda_dalam_5_detik": pairs, "nominal_lebih": r2(nom)}
        total_pairs += pairs
        total_nom += nom
    return R(jumlah=total_pairs, nominal=r2(total_nom),
             catatan="Kelompok (pihak, nominal) yang punya ≥2 dokumen dibuat < 5 detik berselang. Bisa klik ganda sungguhan atau impor massal "
                     "sah — nominal = (dokumen−1) × nominal. Hanya kelompok dengan 2–49 dokumen yang dicek.",
             rincian=out, contoh=ex[:MAX_EXAMPLES])


# ═════════════════════════════════════════════════ PENJALAN ════════════════════════════════════════════════════════

# ═══════════════════════════════════ PUTARAN 2 (R1–R6) ═════════════════════════════════════════════════════════════
# Semua kueri di bawah memakai pembungkus baca-saja yang sama. ID = ID temuan putaran 2 (R2-xx, R3-xx, R4-xx, R6-xx).
def _now_utc() -> dt.datetime:
    """Satu-satunya pembaca jam (uji dapat menggantinya)."""
    return dt.datetime.now(dt.timezone.utc)


def _chunks(seq: list, n: int = 500):
    for i in range(0, len(seq), n):
        yield seq[i:i + n]


_ID_CAP = 20000          # batas id internal yang dibawa ke Python untuk gabungan (join) sisi klien


def _missing(path: str) -> dict:
    return {"$in": [{"$type": "$" + path}, ["missing", "null"]]}


def _id_states(c: Ctx, coll: str) -> tuple[set, set]:
    """(id hidup, id yang sudah dihapus-lunak) sebuah koleksi master. Hanya `id` internal, di sisi server dikelompokkan."""
    key = "ids:" + coll
    if key not in c._cache:
        alive: set = set()
        dead: set = set()
        if c.has(coll):
            for r in c.agg(coll, [{"$group": {"_id": "$id", "alive": {"$max": {"$cond": [_missing("deleted_at"), 1, 0]}}}}]):
                if r.get("_id") is None:
                    continue
                (alive if r.get("alive") else dead).add(str(r["_id"]))
        c._cache[key] = (alive, dead)
    return c._cache[key]


def _je_by_source(c: Ctx, source_type: str, ids: list[str]) -> tuple[int, float]:
    """(jumlah sumber berjurnal posted, total debit) untuk daftar source_id (dipecah per 500)."""
    n, nom = 0, 0.0
    for ch in _chunks(ids):
        r = c.agg("journal_entries", [
            {"$match": {"source_type": source_type, "source_id": {"$in": ch}, "deleted_at": None,
                        "status": {"$in": ["posted", None]}}},
            {"$group": {"_id": "$source_id", "nom": {"$sum": NUM("total_dr")}}},
            {"$group": {"_id": None, "n": {"$sum": 1}, "nom": {"$sum": "$nom"}}}])
        if r:
            n += int(r[0]["n"])
            nom += float(r[0]["nom"])
    return n, nom


# ── R2-01 pembayaran dibatalkan tetapi berjurnal (balapan cancel vs mark_paid) ─────────────────────────────────────
@query("R2-01", "Payment dibatalkan yang punya jurnal bank / payment 'paid' dengan penanda batal (balapan cancel vs mark_paid)",
       asal=["R2-01", "E-09"], koleksi=["payment_requests", "journal_entries"], biaya="scan payment_requests (status) + count JE per chunk id")
def q_r2_01(c: Ctx) -> R:
    if not c.has("payment_requests"):
        return R(status="tidak_berlaku", catatan="payment_requests tidak ada")
    canc = [str(r["_id"]) for r in c.agg("payment_requests", [{"$match": {"status": "cancelled", "deleted_at": None}},
                                                              {"$group": {"_id": "$id"}}, {"$limit": _ID_CAP}]) if r.get("_id")]
    je_n, je_nom = (_je_by_source(c, "payment_request", canc) if canc and c.has("journal_entries") else (0, 0.0))
    pm = {"status": "paid", "deleted_at": None, "cancelled_by": {"$type": "string"}}
    pc = c.agg("payment_requests", [{"$match": pm}, {"$group": {"_id": None, "n": {"$sum": 1}, "nom": {"$sum": NUM("amount")}}}])
    pc = pc[0] if pc else {"n": 0, "nom": 0}
    return R(jumlah=je_n + int(pc["n"]), nominal=r2(je_nom + float(pc["nom"])),
             catatan="Jumlah = payment berstatus cancelled yang masih punya JE posted (source_type=payment_request) + payment berstatus paid "
                     "yang tercatat dibatalkan (cancelled_by terisi). Nominal = debit JE + nominal payment itu.",
             rincian={"cancelled_berjurnal": je_n, "cancelled_total": len(canc), "paid_dengan_penanda_batal": int(pc["n"])},
             contoh=c.ids("payment_requests", pm))


# ── R2-02 / R2-05 impor cerdas ───────────────────────────────────────────────────────────────────────────────────
@query("R2-02", "Impor Cerdas: transaksi penjualan ganda (fingerprint kembar; outlet+tanggal+nomor struk kembar)",
       asal=["R2-02", "R4-18", "R4-37"], koleksi=["sales_transactions"], biaya="scan sales_transactions (index mungkin tidak ada) — dapat besar", heavy=True)
def q_r2_02(c: Ctx) -> R:
    if not c.has("sales_transactions"):
        return R(status="tidak_berlaku", catatan="sales_transactions tidak ada")
    base = {"deleted_at": None, "void": {"$ne": True}}
    fp = c.agg("sales_transactions", [
        {"$match": {**base, "fingerprint": {"$type": "string"}}},
        {"$group": {"_id": {"o": "$outlet_id", "f": "$fingerprint"}, "n": {"$sum": 1}, "tot": {"$sum": NUM("total")}, "mx": {"$max": NUM("total")}}},
        {"$match": {"n": {"$gt": 1}}},
        {"$group": {"_id": None, "kel": {"$sum": 1}, "lebih": {"$sum": {"$subtract": ["$n", 1]}},
                    "nom": {"$sum": {"$subtract": ["$tot", "$mx"]}}}}])
    fp = fp[0] if fp else {"kel": 0, "lebih": 0, "nom": 0}
    rc = c.agg("sales_transactions", [
        {"$match": {**base, "receipt_no": {"$type": "string", "$ne": ""}, "business_date": {"$type": "string"}}},
        {"$group": {"_id": {"o": "$outlet_id", "d": "$business_date", "r": "$receipt_no"}, "n": {"$sum": 1}}},
        {"$match": {"n": {"$gt": 1}}},
        {"$group": {"_id": None, "kel": {"$sum": 1}, "lebih": {"$sum": {"$subtract": ["$n", 1]}}}}])
    rc = rc[0] if rc else {"kel": 0, "lebih": 0}
    return R(jumlah=int(fp["lebih"]), nominal=r2(fp["nom"]),
             catatan="Jumlah = transaksi aktif berlebih dengan (outlet, fingerprint) sama. Nominal = Σ total yang digandakan. "
                     "`nomor_struk_kembar_*` = kandidat tambahan (outlet+tanggal+nomor struk sama, boleh sah bila nomor struk didaur ulang kasir).",
             rincian={"kelompok_fingerprint_kembar": int(fp["kel"]), "kelompok_nomor_struk_kembar": int(rc["kel"]),
                      "nomor_struk_kembar_lebih": int(rc["lebih"])})


@query("R2-05", "Impor Cerdas: batch committed berisi hari 'gagal'; daily_sales terkunci hasil impor tanpa transaksi pendukung",
       asal=["R2-05", "R4-35"], koleksi=["import_batches", "daily_sales", "sales_transactions"], biaya="scan import_batches (kecil) + group sales_transactions per (outlet,hari)")
def q_r2_05(c: Ctx) -> R:
    if not c.has("import_batches") and not c.has("daily_sales"):
        return R(status="tidak_berlaku", catatan="koleksi impor tidak ada")
    gagal = 0
    if c.has("import_batches"):
        r = c.agg("import_batches", [{"$match": {"status": "committed", "deleted_at": None}}, {"$unwind": "$result.days"},
                                     {"$match": {"result.days.status": "gagal"}}, {"$group": {"_id": "$id", "n": {"$sum": 1}}},
                                     {"$group": {"_id": None, "batch": {"$sum": 1}, "hari": {"$sum": "$n"}}}])
        gagal_b, gagal_h = (int(r[0]["batch"]), int(r[0]["hari"])) if r else (0, 0)
    else:
        gagal_b = gagal_h = 0
    tanpa_tx, nom = 0, 0.0
    tx_tanpa_ds = 0
    if c.has("daily_sales"):
        tx = set()
        if c.has("sales_transactions"):
            for r in c.agg("sales_transactions", [{"$match": {"deleted_at": None, "void": {"$ne": True}}},
                                                  {"$group": {"_id": {"o": "$outlet_id", "d": "$business_date"}}}]):
                k = r["_id"]
                tx.add((str(k.get("o")), str(k.get("d"))))
        ds_keys = set()
        for r in c.agg("daily_sales", [{"$match": {"deleted_at": None}},
                                       {"$group": {"_id": {"o": "$outlet_id", "d": "$sales_date", "s": "$status", "im": "$import_managed"},
                                                   "n": {"$sum": 1}, "gt": {"$sum": NUM("grand_total")}}}]):
            k = r["_id"]
            ds_keys.add((str(k.get("o")), str(k.get("d"))))
            if k.get("im") is True and k.get("s") in ("submitted", "validating", "validated", "posted") and \
                    (str(k.get("o")), str(k.get("d"))) not in tx:
                tanpa_tx += int(r["n"])
                nom += float(r["gt"])
        tx_tanpa_ds = len(tx - ds_keys) if c.has("sales_transactions") else 0
    return R(jumlah=gagal_b + tanpa_tx, nominal=r2(nom),
             catatan="Jumlah = batch committed dengan ≥1 hari 'gagal' + daily_sales hasil impor (import_managed) berstatus terkunci tanpa satu pun "
                     "transaksi aktif pada (outlet, hari) itu. Nominal = grand_total daily_sales tanpa dukungan transaksi.",
             rincian={"batch_committed_hari_gagal": gagal_b, "hari_gagal_total": gagal_h,
                      "daily_sales_terkunci_tanpa_transaksi": tanpa_tx,
                      "outlet_hari_transaksi_tanpa_daily_sales": tx_tanpa_ds})


# ── R2-03 persetujuan selesai, efek gagal ────────────────────────────────────────────────────────────────────────
@query("R2-03", "Adjustment / kasbon berstatus approved tanpa jurnal (atau tanpa mutasi stok)",
       asal=["R2-03", "E-12"], koleksi=["adjustments", "employee_advances"], biaya="scan adjustments + employee_advances (kecil)")
def q_r2_03(c: Ctx) -> R:
    if not c.has("adjustments") and not c.has("employee_advances"):
        return R(status="tidak_berlaku", catatan="koleksi tidak ada")
    out: dict[str, Any] = {}
    n, nom = 0, 0.0
    if c.has("adjustments"):
        a = c.agg("adjustments", [{"$match": {"deleted_at": None, "status": "approved"}},
                                  {"$group": {"_id": None, "n": {"$sum": 1},
                                              "tanpa_je": {"$sum": {"$cond": [_missing("journal_entry_id"), 1, 0]}},
                                              "tanpa_mutasi": {"$sum": {"$cond": [{"$eq": [{"$ifNull": ["$movement_ids", []]}, []]}, 1, 0]}}}}])
        a = a[0] if a else {"n": 0, "tanpa_je": 0, "tanpa_mutasi": 0}
        out["adjustment_approved"] = {"total": int(a["n"]), "tanpa_je": int(a["tanpa_je"]), "tanpa_mutasi": int(a["tanpa_mutasi"])}
        n += int(a["tanpa_je"])
    if c.has("employee_advances"):
        k = c.agg("employee_advances", [{"$match": {"deleted_at": None, "status": "approved"}},
                                        {"$group": {"_id": None, "n": {"$sum": 1},
                                                    "tanpa_je": {"$sum": {"$cond": [_missing("journal_entry_id"), 1, 0]}},
                                                    "nom": {"$sum": {"$cond": [_missing("journal_entry_id"),
                                                            {"$cond": [{"$gt": [NUM("principal"), 0]}, NUM("principal"), NUM("amount")]}, 0]}}}}])
        k = k[0] if k else {"n": 0, "tanpa_je": 0, "nom": 0}
        out["kasbon_approved"] = {"total": int(k["n"]), "tanpa_je": int(k["tanpa_je"]), "nominal_tanpa_je": r2(k["nom"])}
        n += int(k["tanpa_je"])
        nom += float(k["nom"])
    ex = c.ids("adjustments", {"deleted_at": None, "status": "approved", "journal_entry_id": None}) if c.has("adjustments") else []
    return R(jumlah=n, nominal=r2(nom),
             catatan="Dokumen yang tampak 'approved' tetapi efeknya (JE) tidak terbentuk; approve ulang ditolak sehingga terjebak. "
                     "Nominal hanya untuk kasbon (adjustment tidak punya satu field nilai).", rincian=out, contoh=ex)


# ── R2-04 referensi yatim ────────────────────────────────────────────────────────────────────────────────────────
@query("R2-04", "Rujukan yatim: vendor / rekening bank / karyawan / item yang dirujuk dokumen tetapi sudah dihapus atau tidak ada",
       asal=["R2-04", "R4-30"], koleksi=["vendors", "bank_accounts", "employees", "items", "ap_ledgers", "purchase_orders", "payment_requests",
                                         "employee_advances", "inventory_movements"],
       biaya="group per FK (index tidak membantu) — inventory_movements dilewati bila > 200k dokumen")
def q_r2_04(c: Ctx) -> R:
    rel = [("ap_ledgers", "vendor_id", "vendors", {"status": {"$nin": ["paid", "cancelled", "void"]}}, "balance"),
           ("purchase_orders", "vendor_id", "vendors", {"status": {"$nin": ["cancelled", "rejected", "void"]}}, None),
           ("payment_requests", "payee_id", "vendors", {"payee_type": "vendor", "status": {"$nin": ["cancelled", "rejected", "void"]}}, "amount"),
           ("payment_requests", "bank_account_id", "bank_accounts", {"status": {"$nin": ["cancelled", "rejected", "void"]}}, "amount"),
           ("employee_advances", "employee_id", "employees", {"status": {"$nin": ["cancelled", "rejected", "void", "completed"]}}, "principal"),
           ("inventory_movements", "item_id", "items", {}, None)]
    out: dict[str, Any] = {}
    total = 0
    nominal = 0.0
    for child, fk, tgt, extra, nomf in rel:
        key = f"{child}.{fk}->{tgt}"
        if not c.has(child) or not c.has(tgt):
            out[key] = "dilewati (koleksi tidak ada)"
            continue
        if child == "inventory_movements" and c.big(child):
            out[key] = "dilewati (inventory_movements besar; jalankan --only R2-04 di luar jam sibuk bila perlu)"
            continue
        alive, dead = _id_states(c, tgt)
        rows = c.agg(child, [{"$match": {"deleted_at": None, fk: {"$type": "string"}, **extra}},
                             {"$group": {"_id": "$" + fk, "n": {"$sum": 1}, "nom": {"$sum": NUM(nomf or "x_tidak_ada")}}}])
        dn = sum(int(r["n"]) for r in rows if str(r["_id"]) in dead)
        mn = sum(int(r["n"]) for r in rows if str(r["_id"]) not in alive and str(r["_id"]) not in dead)
        nm = sum(float(r["nom"]) for r in rows if str(r["_id"]) not in alive)
        out[key] = {"dokumen_target_dihapus": dn, "dokumen_target_tidak_ada": mn, "nominal": r2(nm) if nomf else None}
        total += dn + mn
        if nomf in ("balance", "amount", "principal"):
            nominal += nm
    return R(jumlah=total, nominal=r2(nominal),
             catatan="Jumlah = dokumen anak aktif yang merujuk master yang sudah dihapus-lunak atau tidak ada. Nominal = saldo AP + nominal payment + pokok "
                     "kasbon yang terdampak (penjumlahan lintas relasi; satu payment bisa terhitung dua kali bila vendor DAN bank yatim).",
             rincian=out)


# ── R2-06 / R2-07 PR dan PO ──────────────────────────────────────────────────────────────────────────────────────
@query("R2-06", "PR berstatus converted padahal tidak ada PO aktif yang merujuknya (PR terkunci selamanya)",
       asal=["R2-06"], koleksi=["purchase_requests", "purchase_orders"], biaya="scan purchase_requests+purchase_orders (kecil-sedang)")
def q_r2_06(c: Ctx) -> R:
    if not c.has("purchase_requests"):
        return R(status="tidak_berlaku", catatan="purchase_requests tidak ada")
    prs = [str(r["_id"]) for r in c.agg("purchase_requests", [{"$match": {"deleted_at": None, "status": "converted"}},
                                                              {"$group": {"_id": "$id"}}, {"$limit": _ID_CAP}]) if r.get("_id")]
    live: set = set()
    if c.has("purchase_orders"):
        for r in c.agg("purchase_orders", [{"$match": {"deleted_at": None, "status": {"$nin": ["cancelled", "rejected", "void"]},
                                                      "pr_ids": {"$type": "array"}}}, {"$unwind": "$pr_ids"}, {"$group": {"_id": "$pr_ids"}}]):
            live.add(str(r["_id"]))
    orphan = [p for p in prs if p not in live]
    return R(jumlah=len(orphan), nominal=None,
             catatan="PR converted tanpa PO aktif (semua PO-nya dibatalkan/ditolak) tidak pernah dilepas: tidak bisa dikonversi ulang dan anggaran outlet "
                     "tetap terhitung.", rincian={"pr_converted_total": len(prs)}, contoh=orphan[:MAX_EXAMPLES] if c.examples else [])


@query("R2-07", "PO dibatalkan tetapi masih punya GR posted dan hutang (AP) terbuka",
       asal=["R2-07"], koleksi=["purchase_orders", "goods_receipts", "ap_ledgers"], biaya="scan purchase_orders (status) + goods_receipts per chunk PO")
def q_r2_07(c: Ctx) -> R:
    if not (c.has("purchase_orders") and c.has("goods_receipts")):
        return R(status="tidak_berlaku", catatan="purchase_orders/goods_receipts tidak ada")
    pos = [str(r["_id"]) for r in c.agg("purchase_orders", [{"$match": {"deleted_at": None, "status": "cancelled"}},
                                                           {"$group": {"_id": "$id"}}, {"$limit": _ID_CAP}]) if r.get("_id")]
    grs: list[str] = []
    for ch in _chunks(pos):
        for r in c.agg("goods_receipts", [{"$match": {"deleted_at": None, "status": "posted", "po_id": {"$in": ch}}},
                                          {"$group": {"_id": "$id"}}]):
            grs.append(str(r["_id"]))
    n_ap, nom = 0, 0.0
    if c.has("ap_ledgers"):
        for ch in _chunks(grs):
            r = c.agg("ap_ledgers", [{"$match": {"deleted_at": None, "gr_id": {"$in": ch}, "status": {"$nin": ["paid", "cancelled", "void"]}}},
                                     {"$group": {"_id": None, "n": {"$sum": 1}, "nom": {"$sum": NUM("balance")}}}])
            if r:
                n_ap += int(r[0]["n"])
                nom += float(r[0]["nom"])
    return R(jumlah=len(grs), nominal=r2(nom),
             catatan="Jumlah = GR posted di bawah PO yang dibatalkan. Nominal = saldo AP terbuka dari GR itu.",
             rincian={"po_dibatalkan": len(pos), "ap_terbuka": n_ap})


# ── R2-08 claim-state macet ──────────────────────────────────────────────────────────────────────────────────────
_TRANSIENT = [("payment_requests", ["paying"]), ("payment_runs", ["posting", "paying"]), ("transfers", ["sending", "receiving"]),
              ("payroll_cycles", ["posting"]), ("service_charge_periods", ["posting", "reversing"]), ("incentive_runs", ["posting", "reversing"]),
              ("import_batches", ["committing"]), ("employee_advances", ["posting"]), ("adjustments", ["posting", "approving"])]


@query("R2-08", "Dokumen macet di status transien (paying/posting/sending/receiving/committing) lebih dari 1 jam",
       asal=["R2-08", "R2-01", "R2-15"], koleksi=[k for k, _ in _TRANSIENT], biaya="count per koleksi (status, updated_at)")
def q_r2_08(c: Ctx) -> R:
    cutoff = (_now_utc() - dt.timedelta(hours=1)).isoformat()
    out: dict[str, Any] = {}
    macet_total = 0
    for coll, st in _TRANSIENT:
        if not c.has(coll):
            continue
        base = {"deleted_at": None, "status": {"$in": st}}
        tot = c.count(coll, base)
        macet = c.count(coll, {**base, "$or": [{"updated_at": {"$exists": False}}, {"updated_at": None}, {"updated_at": {"$lt": cutoff}}]})
        if tot:
            out[coll] = {"transien": tot, "macet_lebih_1_jam": macet}
        macet_total += macet
    return R(jumlah=macet_total, nominal=None,
             catatan="Dokumen yang tertahan di status 'sedang diproses' (klaim) — proses mati di tengah, tanpa penyapu. Perbandingan updated_at berupa "
                     "string ISO (selisih zona waktu ±7 jam dapat mempengaruhi batas).", rincian=out)


# ── R2-14 FOC tanpa jurnal ───────────────────────────────────────────────────────────────────────────────────────
@query("R2-14", "FOC berstatus posted tanpa journal_entry_id (jurnal gagal tanpa kompensasi)",
       asal=["R2-14"], koleksi=["foc_entries"], biaya="scan foc_entries (kecil)")
def q_r2_14(c: Ctx) -> R:
    if not c.has("foc_entries"):
        return R(status="tidak_berlaku", catatan="foc_entries tidak ada")
    f = {"deleted_at": None, "status": "posted", "journal_entry_id": None}
    r = c.agg("foc_entries", [{"$match": f}, {"$group": {"_id": None, "n": {"$sum": 1}, "nom": {"$sum": NUM("amount")}}}])
    r = r[0] if r else {"n": 0, "nom": 0}
    return R(jumlah=int(r["n"]), nominal=r2(r["nom"]), catatan="FOC tercatat 'posted' tetapi tidak punya jurnal.", contoh=c.ids("foc_entries", f))


# ── R2-16 / R4-12 payroll ────────────────────────────────────────────────────────────────────────────────────────
@query("R2-16", "Payroll: siklus 'approved' padahal sudah berjurnal; >1 JE gaji untuk (periode, outlet) yang sama",
       asal=["R2-16", "R4-12", "R4-08"], koleksi=["payroll_cycles", "journal_entries"], biaya="scan payroll_cycles (kecil) + group JE source_type=payroll")
def q_r2_16(c: Ctx) -> R:
    if not c.has("payroll_cycles") and not c.has("journal_entries"):
        return R(status="tidak_berlaku", catatan="koleksi tidak ada")
    ap_je = 0
    if c.has("payroll_cycles"):
        ap_je = c.count("payroll_cycles", {"deleted_at": None, "status": "approved", "journal_entry_id": {"$type": "string"}})
    dup, lebih, nom = 0, 0, 0.0
    if c.has("journal_entries"):
        r = c.agg("journal_entries", [
            {"$match": {"deleted_at": None, "source_type": "payroll", "status": {"$in": ["posted", None]}}},
            {"$group": {"_id": {"p": "$period", "o": {"$ifNull": ["$outlet_id", "(ALL)"]}}, "n": {"$sum": 1},
                        "tot": {"$sum": NUM("total_dr")}, "mx": {"$max": NUM("total_dr")}}},
            {"$match": {"n": {"$gt": 1}}},
            {"$group": {"_id": None, "kel": {"$sum": 1}, "lebih": {"$sum": {"$subtract": ["$n", 1]}},
                        "nom": {"$sum": {"$subtract": ["$tot", "$mx"]}}}}])
        if r:
            dup, lebih, nom = int(r[0]["kel"]), int(r[0]["lebih"]), float(r[0]["nom"])
    return R(jumlah=ap_je + lebih, nominal=r2(nom),
             catatan="Jumlah = siklus approved yang sudah punya JE (post gagal di tengah, status tidak maju) + JE gaji berlebih per (periode, outlet; "
                     "outlet kosong = ALL). Nominal = Σ debit JE berlebih. Dua JE untuk periode sama tetapi outlet berbeda tidak dihitung.",
             rincian={"siklus_approved_berjurnal": ap_je, "kelompok_je_gaji_kembar": dup, "je_gaji_berlebih": lebih})


# ── R2-18 voucher kedaluwarsa ────────────────────────────────────────────────────────────────────────────────────
@query("R2-18", "Voucher berstatus issued yang sudah lewat expire_date (belum pernah ditandai expired; breakage tak diakui)",
       asal=["R2-18"], koleksi=["vouchers"], biaya="scan vouchers (kecil-sedang)")
def q_r2_18(c: Ctx) -> R:
    if not c.has("vouchers"):
        return R(status="tidak_berlaku", catatan="vouchers tidak ada")
    today = (_now_utc() + dt.timedelta(hours=7)).strftime("%Y-%m-%d")
    f = {"deleted_at": None, "status": "issued", "expire_date": {"$type": "string", "$lt": today, "$ne": ""}}
    r = c.agg("vouchers", [{"$match": f}, {"$group": {"_id": None, "n": {"$sum": 1}, "nom": {"$sum": NUM("value")}}}])
    r = r[0] if r else {"n": 0, "nom": 0}
    return R(jumlah=int(r["n"]), nominal=r2(r["nom"]),
             catatan=f"Voucher issued dengan expire_date < {today} (tanggal WIB). Status expired hanya ditulis malas saat redeem.", contoh=c.ids("vouchers", f))


# ── R2-20 / R4-21 number_series ──────────────────────────────────────────────────────────────────────────────────
@query("R2-20", "number_series: format tanpa token {0000} (nomor kembar), token lain tidak diganti, reset_key lebih maju dari sekarang (jam mundur)",
       asal=["R2-20", "R4-21"], koleksi=["number_series"], biaya="scan number_series (kecil)")
def q_r2_20(c: Ctx) -> R:
    if not c.has("number_series"):
        return R(status="tidak_berlaku", catatan="number_series tidak ada")
    rows = c.agg("number_series", [{"$match": {"deleted_at": None}},
                                   {"$project": {"_id": 0, "code": 1, "format": 1, "reset": 1, "reset_key": 1, "current_value": 1}}])
    wib = _now_utc() + dt.timedelta(hours=7)
    tanpa, lain, maju = [], [], []
    for r in rows:
        fmt = str(r.get("format") or "")
        toks = re.findall(r"\{0+\}", fmt)
        code = str(r.get("code"))
        if "{0000}" not in fmt:
            tanpa.append(code)
        if any(t != "{0000}" for t in toks):
            lain.append(code)
        has_year = "{YY}" in fmt or "{YYYY}" in fmt
        reset = r.get("reset") or "never"
        key = None
        if reset == "monthly" and has_year and "{MM}" in fmt:
            key = wib.strftime("%Y%m")
        elif reset in ("monthly", "yearly") and has_year:
            key = wib.strftime("%Y")
        rk = r.get("reset_key")
        if key and isinstance(rk, str) and rk > key:
            maju.append(code)
    bad = set(tanpa) | set(lain) | set(maju)
    return R(jumlah=len(bad), nominal=None,
             catatan="Jumlah = seri bermasalah. `tanpa_token` → semua nomor sama; `token_tak_diganti` ({00000} dst.) ; `reset_key_lebih_maju` → jam server pernah "
                     "mundur melewati batas periode (posting memicu 409 sampai nomor menyusul). Kode seri bukan data pribadi.",
             rincian={"seri_total": len(rows), "tanpa_token_0000": sorted(tanpa)[:20], "token_tak_diganti": sorted(lain)[:20],
                      "reset_key_lebih_maju": sorted(maju)[:20]})


# ── R3-02 pengguna nonaktif masih punya saluran ──────────────────────────────────────────────────────────────────
@query("R3-02", "Pengguna dinonaktifkan (status ≠ active) yang masih punya tautan WA aktif / otomasi AI aktif / langganan digest aktif",
       asal=["R3-02"], koleksi=["users", "wa_links", "ai_automations", "digest_subscriptions"], biaya="scan users (id nonaktif) + count per chunk id")
def q_r3_02(c: Ctx) -> R:
    if not c.has("users"):
        return R(status="tidak_berlaku", catatan="users tidak ada")
    dis = [str(r["_id"]) for r in c.agg("users", [{"$match": {"deleted_at": None, "$or": [{"status": {"$type": "string", "$ne": "active"}},
                                                                                          {"is_active": False}]}},
                                                 {"$group": {"_id": "$id"}}, {"$limit": _ID_CAP}]) if r.get("_id")]
    chan = {"wa_links": ("wa_links", {"status": "active"}), "otomasi_ai": ("ai_automations", {"enabled": True, "deleted_at": None}),
            "digest": ("digest_subscriptions", {"enabled": True, "deleted_at": None})}
    per: dict[str, set] = {}
    for nm, (coll, flt) in chan.items():
        s: set = set()
        if c.has(coll):
            for ch in _chunks(dis):
                for r in c.agg(coll, [{"$match": {**flt, "user_id": {"$in": ch}}}, {"$group": {"_id": "$user_id"}}]):
                    s.add(str(r["_id"]))
        per[nm] = s
    union = set().union(*per.values()) if per else set()
    return R(jumlah=len(union), nominal=None,
             catatan="Jumlah = pengguna nonaktif yang masih punya ≥1 saluran aktif (bot WA, otomasi, digest) — web menolak mereka, saluran lain tidak. "
                     "Hanya hitungan; tidak ada nama/email/nomor di keluaran.",
             rincian={"pengguna_nonaktif": len(dis), **{k: len(v) for k, v in per.items()}}, contoh=sorted(union)[:MAX_EXAMPLES] if c.examples else [])


# ── R3-04 reservasi publik mass-assignment ───────────────────────────────────────────────────────────────────────
_NOT_STR = {"$expr": {"$eq": [{"$in": [{"$type": "$outlet_id"}, ["string", "missing", "null"]]}, False]}}


@query("R3-04", "Reservasi publik: deposit 'paid/refunded/forfeited' tanpa bukti, member/source disuntik, outlet_id bukan string",
       asal=["R3-04", "E-26"], koleksi=["reservations"], biaya="scan reservations (kecil)")
def q_r3_04(c: Ctx) -> R:
    if not c.has("reservations"):
        return R(status="tidak_berlaku", catatan="reservations tidak ada")
    pub = _missing("created_by")
    dep = {"$in": ["$deposit_status", ["paid", "refunded", "forfeited"]]}
    nodep_ref = {"$or": [_missing("dp_reference"), {"$eq": [{"$ifNull": ["$dp_reference", ""]}, ""]}]}
    pub_dep = {"$and": [pub, dep]}
    pub_member = {"$and": [pub, {"$eq": [_missing("member_id"), False]}]}
    pub_src = {"$and": [pub, {"$eq": [{"$in": [{"$ifNull": ["$source", "website"]}, ["website", "web", "online"]]}, False]}]}
    non_str = {"$eq": [{"$in": [{"$type": "$outlet_id"}, ["string", "missing", "null"]]}, False]}
    anyc = {"$or": [pub_dep, pub_member, pub_src, non_str]}
    r = c.agg("reservations", [{"$match": {"deleted_at": None}},
                               {"$group": {"_id": None,
                                           "n": {"$sum": {"$cond": [anyc, 1, 0]}},
                                           "dep": {"$sum": {"$cond": [pub_dep, 1, 0]}},
                                           "dep_tanpa_bukti": {"$sum": {"$cond": [{"$and": [pub_dep, nodep_ref]}, 1, 0]}},
                                           "dep_nom": {"$sum": {"$cond": [pub_dep, NUM("deposit_amount"), 0]}},
                                           "member": {"$sum": {"$cond": [pub_member, 1, 0]}},
                                           "src": {"$sum": {"$cond": [pub_src, 1, 0]}},
                                           "outlet_bukan_string": {"$sum": {"$cond": [non_str, 1, 0]}}}}])
    r = r[0] if r else {"n": 0, "dep": 0, "dep_tanpa_bukti": 0, "dep_nom": 0, "member": 0, "src": 0, "outlet_bukan_string": 0}
    return R(jumlah=int(r["n"]), nominal=r2(r["dep_nom"]),
             catatan="Reservasi tanpa created_by dianggap dibuat lewat form publik. Jumlah = gabungan (distinct) keempat gejala; nominal = deposit pada "
                     "reservasi publik berstatus paid/refunded/forfeited (belum tentu salah: staf bisa membuat dari form publik juga).",
             rincian={"deposit_status_dibayar_publik": int(r["dep"]), "tanpa_dp_reference": int(r["dep_tanpa_bukti"]),
                      "member_id_terisi_publik": int(r["member"]), "source_bukan_website_publik": int(r["src"]),
                      "outlet_id_bukan_string": int(r["outlet_bukan_string"])})


@query("R4-38", "Reservasi kembar (outlet + telepon + tanggal + jam sama, belum dibatalkan) — hanya hitungan",
       asal=["R4-38"], koleksi=["reservations"], biaya="scan reservations (kecil)")
def q_r4_38(c: Ctx) -> R:
    if not c.has("reservations"):
        return R(status="tidak_berlaku", catatan="reservations tidak ada")
    r = c.agg("reservations", [
        {"$match": {"deleted_at": None, "status": {"$nin": ["cancelled", "no_show", "rejected"]}, "customer_phone": {"$type": "string", "$ne": ""}}},
        {"$group": {"_id": {"o": "$outlet_id", "p": "$customer_phone", "d": "$reservation_date", "t": "$reservation_time"}, "n": {"$sum": 1}}},
        {"$match": {"n": {"$gt": 1}}},
        {"$group": {"_id": None, "kel": {"$sum": 1}, "lebih": {"$sum": {"$subtract": ["$n", 1]}}}}])
    r = r[0] if r else {"kel": 0, "lebih": 0}
    return R(jumlah=int(r["lebih"]), nominal=None,
             catatan="Reservasi berlebih pada kunci (outlet, nomor telepon, tanggal, jam) sama. Nomor telepon hanya dipakai sebagai kunci kelompok di server; "
                     "tidak keluar.", rincian={"kelompok_kembar": int(r["kel"])})


# ── R3-05 lampiran terhapus tetapi berkas masih ada ──────────────────────────────────────────────────────────────
@query("R3-05", "Lampiran yang sudah dihapus (deleted_at) tetapi berkas fisiknya masih ada di storage lokal (hitung saja, tanpa nama)",
       asal=["R3-05", "E-01"], koleksi=["attachments"], biaya="scan attachments + stat berkas (maks 50k)", fs=True)
def q_r3_05(c: Ctx) -> R:
    if not c.has("attachments"):
        return R(status="tidak_berlaku", catatan="attachments tidak ada")
    d = c.agg("attachments", [{"$match": {"deleted_at": {"$type": "string"}}},
                              {"$group": {"_id": None, "n": {"$sum": 1}, "bytes": {"$sum": NUM("size_bytes")},
                                          "priv": {"$sum": {"$cond": [{"$regexMatch": {"input": {"$ifNull": ["$storage_path", ""]}, "regex": "/private/"}}, 1, 0]}}}}])
    d = d[0] if d else {"n": 0, "bytes": 0, "priv": 0}
    rinci: dict[str, Any] = {"lampiran_terhapus_di_db": int(d["n"]), "terhapus_di_folder_private": int(d["priv"]),
                             "ukuran_menurut_db_mb": round(float(d["bytes"]) / 1048576, 2)}
    if not (c.fs and c.upload_dir and os.path.isdir(c.upload_dir)):
        rinci["filesystem"] = "dilewati (--no-fs atau UPLOAD_DIR tidak ada)"
        return R(jumlah=int(d["n"]), nominal=None,
                 catatan="Hanya sisi DB: lampiran terhapus-lunak. Jalankan dengan --upload-dir untuk mengecek apakah berkasnya masih ada.", rincian=rinci)
    root = os.path.realpath(c.upload_dir)
    paths = [str(r["_id"]) for r in c.agg("attachments", [{"$match": {"deleted_at": {"$type": "string"}, "storage_path": {"$type": "string"}}},
                                                          {"$group": {"_id": "$storage_path"}}, {"$limit": 50000}])]
    ada, byte = 0, 0
    for sp in paths:
        if time.monotonic() > c.deadline:
            rinci["terpotong"] = True
            break
        p = os.path.realpath(os.path.join(root, sp.lstrip("/")))
        if not p.startswith(root + os.sep):
            continue
        try:
            st = os.stat(p)
        except OSError:
            continue
        if os.path.isfile(p):
            ada += 1
            byte += st.st_size
    rinci.update({"berkas_masih_ada": ada, "ukuran_berkas_masih_ada_mb": round(byte / 1048576, 2), "path_diperiksa": len(paths)})
    return R(jumlah=ada, nominal=None,
             catatan="Jumlah = berkas fisik yang masih ada padahal lampirannya sudah dihapus (di storage lokal masih tersaji lewat /uploads). "
                     "Nama/path tidak ditulis ke keluaran.", rincian=rinci)


# ── R4-11 payment run: kredit bank > total ───────────────────────────────────────────────────────────────────────
@query("R4-11", "Payment run: total kredit JE > total_amount run (batch gagal di tengah lalu dibayar ulang)",
       asal=["R4-11", "E-09"], koleksi=["payment_runs", "journal_entries"], biaya="group JE source_type=payment_run + scan payment_runs (kecil)")
def q_r4_11(c: Ctx) -> R:
    if not (c.has("payment_runs") and c.has("journal_entries")):
        return R(status="tidak_berlaku", catatan="payment_runs/journal_entries tidak ada")
    je = {str(r["_id"]): float(r["cr"]) for r in c.agg("journal_entries", [
        {"$match": {"deleted_at": None, "source_type": "payment_run", "status": {"$in": ["posted", None]}, "source_id": {"$type": "string"}}},
        {"$group": {"_id": "$source_id", "cr": {"$sum": NUM("total_cr")}}}])}
    runs = {str(r["_id"]): float(r["tot"]) for r in c.agg("payment_runs", [{"$match": {"deleted_at": None}},
                                                                          {"$group": {"_id": "$id", "tot": {"$sum": NUM("total_amount")}}}])}
    n, nom = 0, 0.0
    for rid, cr in je.items():
        tot = runs.get(rid)
        if tot is not None and cr > tot + 1.0:
            n += 1
            nom += cr - tot
    return R(jumlah=n, nominal=r2(nom), catatan="Run yang JE bank-nya (kredit) melebihi total_amount run; selisih = pembayaran yang mungkin dibayar dua kali.",
             rincian={"run_berjurnal": len(je), "run_total": len(runs)})


# ── R4-13 GR tanpa AP / tanpa JE ─────────────────────────────────────────────────────────────────────────────────
@query("R4-13", "GR posted tanpa hutang (ap_ledgers.gr_id) atau tanpa journal_entry_id (proses mati setelah JE)",
       asal=["R4-13", "R4-35"], koleksi=["goods_receipts", "ap_ledgers"], biaya="group goods_receipts + ap_ledgers per id (sedang)")
def q_r4_13(c: Ctx) -> R:
    if not c.has("goods_receipts"):
        return R(status="tidak_berlaku", catatan="goods_receipts tidak ada")
    if c.big("goods_receipts"):
        return R(status="tidak_berlaku", catatan="goods_receipts > 200k dokumen: jalankan terpisah di luar jam sibuk")
    grs = {str(r["_id"]) for r in c.agg("goods_receipts", [{"$match": {"deleted_at": None, "status": "posted"}}, {"$group": {"_id": "$id"}}]) if r.get("_id")}
    ap = {str(r["_id"]) for r in c.agg("ap_ledgers", [{"$match": {"deleted_at": None, "gr_id": {"$type": "string"}}}, {"$group": {"_id": "$gr_id"}}])} \
        if c.has("ap_ledgers") else set()
    tanpa_ap = sorted(grs - ap)
    tanpa_je = c.count("goods_receipts", {"deleted_at": None, "status": "posted", "journal_entry_id": None})
    return R(jumlah=len(tanpa_ap), nominal=None,
             catatan="GR posted tanpa AP: bisa pembelian tunai/impor saldo awal (sah) atau kegagalan di tengah (GRNI). Periksa daftar contoh manual.",
             rincian={"gr_posted": len(grs), "gr_tanpa_je": tanpa_je}, contoh=tanpa_ap[:MAX_EXAMPLES] if c.examples else [])


# ── R4-17 penyusutan ─────────────────────────────────────────────────────────────────────────────────────────────
@query("R4-17", "Penyusutan: aset aktif tanpa akun beban penyusutan, entri penyusutan tanpa JE, JE fixed_asset_dep",
       asal=["R4-17", "E-02"], koleksi=["fixed_assets", "depreciation_entries", "journal_entries"], biaya="scan fixed_assets+depreciation_entries (kecil)")
def q_r4_17(c: Ctx) -> R:
    if not c.has("fixed_assets") and not c.has("depreciation_entries"):
        return R(status="tidak_berlaku", catatan="koleksi aset tidak ada")
    a = c.agg("fixed_assets", [{"$match": {"deleted_at": None, "status": {"$nin": ["disposed", "sold", "retired"]}}},
                               {"$group": {"_id": None, "n": {"$sum": 1},
                                           "tanpa": {"$sum": {"$cond": [_missing("coa_dep_exp_id"), 1, 0]}}}}]) if c.has("fixed_assets") else []
    a = a[0] if a else {"n": 0, "tanpa": 0}
    e = c.agg("depreciation_entries", [{"$group": {"_id": None, "n": {"$sum": 1},
                                                    "tanpa_je": {"$sum": {"$cond": [_missing("je_id"), 1, 0]}},
                                                    "nom": {"$sum": {"$cond": [_missing("je_id"), NUM("dep_amount"), 0]}}}}]) if c.has("depreciation_entries") else []
    e = e[0] if e else {"n": 0, "tanpa_je": 0, "nom": 0}
    je = c.count("journal_entries", {"source_type": "fixed_asset_dep"}) if c.has("journal_entries") else 0
    return R(jumlah=int(e["tanpa_je"]) + int(a["tanpa"]), nominal=r2(e["nom"]),
             catatan="Jumlah = entri penyusutan tanpa JE + aset aktif tanpa akun beban penyusutan (coa_dep_exp_id). Nominal = penyusutan tanpa JE. "
                     "Checklist tutup buku mencari source_type yang tak pernah ditulis (lihat laporan R4-17); `je_fixed_asset_dep` memberi pembanding.",
             rincian={"aset_aktif": int(a["n"]), "aset_tanpa_akun_beban": int(a["tanpa"]), "entri_penyusutan": int(e["n"]),
                      "entri_tanpa_je": int(e["tanpa_je"]), "je_fixed_asset_dep": je})


# ── R4-22 tanggal UTC vs WIB pada dokumen kas/kredit ─────────────────────────────────────────────────────────────
@query("R4-22", "Dokumen kas & credit note yang dibuat 17:00–23:59 UTC (00:00–06:59 WIB) dengan tanggal dokumen = tanggal UTC (jatuh ke hari sebelumnya)",
       asal=["R4-22", "E-60", "B-08"], koleksi=["cash_vouchers", "credit_notes"], biaya="scan cash_vouchers + credit_notes")
def q_r4_22(c: Ctx) -> R:
    out: dict[str, Any] = {}
    n, nom = 0, 0.0
    ada = False
    for coll, dfield in (("cash_vouchers", "date"), ("credit_notes", "date")):
        if not c.has(coll):
            continue
        ada = True
        expo = {"deleted_at": None, "created_at": {"$type": "string"}, dfield: {"$type": "string"}, "$expr": {"$and": [
            {"$gte": [{"$substrCP": ["$created_at", 11, 2]}, "17"]},
            {"$eq": [{"$substrCP": ["$created_at", 0, 10]}, "$" + dfield]},
            {"$eq": [{"$regexMatch": {"input": "$created_at", "regex": r"\+07:00$"}}, False]}]}}
        r = c.agg(coll, [{"$match": expo}, {"$group": {"_id": None, "n": {"$sum": 1}, "nom": {"$sum": NUM("total")}}}])
        r = r[0] if r else {"n": 0, "nom": 0}
        out[coll] = {"n": int(r["n"]), "nominal": r2(r["nom"])}
        n += int(r["n"])
        nom += float(r["nom"])
    if not ada:
        return R(status="tidak_berlaku", catatan="koleksi tidak ada")
    return R(jumlah=n, nominal=r2(nom),
             catatan="BATAS ATAS (pasangan created_at UTC + tanggal dokumen): dokumen yang dibuat 17:00–23:59 UTC dan tanggalnya sama dengan tanggal UTC itu. "
                     "Hanya sebagian yang benar-benar salah hari (tergantung apakah tanggal diisi manual).", rincian=out)


# ── R4-24 AR invoice qty tak wajar ───────────────────────────────────────────────────────────────────────────────
@query("R4-24", "Invoice AR dengan baris qty ≤ 0 atau > 1.000.000.000 (tanpa validasi)",
       asal=["R4-24"], koleksi=["ar_invoices"], biaya="$unwind lines ar_invoices (sedang)")
def q_r4_24(c: Ctx) -> R:
    if not c.has("ar_invoices"):
        return R(status="tidak_berlaku", catatan="ar_invoices tidak ada")
    bad = {"$or": [{"$lte": [NUM("lines.qty"), 0]}, {"$gt": [NUM("lines.qty"), 1e9]}]}
    r = c.agg("ar_invoices", [{"$match": {"deleted_at": None, "lines": {"$type": "array"}}}, {"$unwind": "$lines"},
                              {"$match": {"$expr": bad}},
                              {"$group": {"_id": "$id", "baris": {"$sum": 1}, "nom": {"$sum": NUM("lines.dpp")}}},
                              {"$group": {"_id": None, "inv": {"$sum": 1}, "baris": {"$sum": "$baris"}, "nom": {"$sum": "$nom"}}}])
    r = r[0] if r else {"inv": 0, "baris": 0, "nom": 0}
    return R(jumlah=int(r["inv"]), nominal=r2(r["nom"]), catatan="Invoice yang punya baris qty nol/negatif (credit note terselubung) atau absurd. Nominal = Σ DPP baris itu.",
             rincian={"baris_bermasalah": int(r["baris"])})


# ── R4-28 satuan GR vs master item ───────────────────────────────────────────────────────────────────────────────
_SCALE_PAIRS = {("g", "kg"), ("gr", "kg"), ("gram", "kg"), ("mg", "kg"), ("kg", "g"), ("kg", "gr"), ("ml", "l"), ("ml", "liter"),
                ("l", "ml"), ("liter", "ml")}


@query("R4-28", "GR: satuan baris berbeda dari satuan default item (mis. g untuk item kg) tanpa konversi — dugaan salah skala",
       asal=["R4-28", "E-23", "L-16"], koleksi=["goods_receipts", "items", "inventory_movements"], biaya="$unwind lines goods_receipts + group (sedang-berat)", heavy=True)
def q_r4_28(c: Ctx) -> R:
    if not (c.has("goods_receipts") and c.has("items")):
        return R(status="tidak_berlaku", catatan="goods_receipts/items tidak ada")
    dflt = {str(r["_id"]): str(r.get("u") or "").strip().lower() for r in c.agg("items", [{"$match": {"deleted_at": None}},
                                                                                        {"$group": {"_id": "$id", "u": {"$first": "$unit_default"}}}])}
    rows = c.agg("goods_receipts", [{"$match": {"deleted_at": None, "status": "posted", "lines": {"$type": "array"}}}, {"$unwind": "$lines"},
                                    {"$group": {"_id": {"g": "$id", "i": "$lines.item_id", "u": {"$toLower": {"$ifNull": ["$lines.unit", ""]}}},
                                                "n": {"$sum": 1}, "nom": {"$sum": NUM("lines.total_cost")}}}])
    # P1-3 (L-16): mutasi GR yang sudah dikonversi ke satuan dasar membawa `unit_factor` → baris itu tidak salah skala
    conv: set[tuple[str, str]] = set()
    if c.has("inventory_movements"):
        for m in c.agg("inventory_movements", [
                {"$match": {"deleted_at": None, "ref_type": "goods_receipt", "unit_factor": {"$exists": True}}},
                {"$group": {"_id": {"g": "$ref_id", "i": "$item_id"}}}]):
            conv.add((str(m["_id"].get("g")), str(m["_id"].get("i"))))
    beda = skala = sudah = 0
    nom = 0.0
    pairs: dict[str, int] = {}
    for r in rows:
        k = r["_id"]
        d = dflt.get(str(k.get("i")))
        u = str(k.get("u") or "").strip()
        if not d or not u or d == u:
            continue
        beda += int(r["n"])
        if (str(k.get("g")), str(k.get("i"))) in conv:
            sudah += int(r["n"])
            continue
        pr = (u, d)
        pairs[f"{u}->{d}"] = pairs.get(f"{u}->{d}", 0) + int(r["n"])
        if pr in _SCALE_PAIRS:
            skala += int(r["n"])
            nom += float(r["nom"])
    top = dict(sorted(pairs.items(), key=lambda kv: -kv[1])[:15])
    return R(jumlah=skala, nominal=r2(nom),
             catatan="Jumlah = baris GR bersatuan g/ml (dst.) pada item yang satuan default-nya kg/l (atau sebaliknya) yang mutasi "
                     "stoknya TIDAK dikonversi ke satuan dasar: dugaan salah skala stok. Nominal = total_cost baris itu. "
                     "`baris_satuan_beda_total` termasuk perbedaan yang sah (mis. karung vs kg) dan baris yang sudah dikonversi.",
             rincian={"baris_satuan_beda_total": beda, "baris_satuan_beda_sudah_dikonversi": sudah, "pasangan_teratas": top})


# ── R4-31 karyawan terhapus masih di payroll ─────────────────────────────────────────────────────────────────────
@query("R4-31", "Siklus payroll (draft/approved/posted) memuat karyawan yang sudah dihapus / tidak ada di master",
       asal=["R4-31"], koleksi=["payroll_cycles", "employees"], biaya="$unwind employees payroll_cycles + group")
def q_r4_31(c: Ctx) -> R:
    if not (c.has("payroll_cycles") and c.has("employees")):
        return R(status="tidak_berlaku", catatan="payroll_cycles/employees tidak ada")
    alive, dead = _id_states(c, "employees")
    rows = c.agg("payroll_cycles", [{"$match": {"deleted_at": None, "status": {"$in": ["draft", "approved", "posted"]}, "employees": {"$type": "array"}}},
                                    {"$unwind": "$employees"},
                                    {"$group": {"_id": {"e": "$employees.employee_id", "s": "$status"}, "n": {"$sum": 1},
                                                "th": {"$sum": NUM("employees.take_home")}}}])
    n, nom = 0, 0.0
    per: dict[str, int] = {}
    for r in rows:
        e = str(r["_id"].get("e"))
        if e not in alive:
            n += int(r["n"])
            nom += float(r["th"])
            per[str(r["_id"].get("s"))] = per.get(str(r["_id"].get("s")), 0) + int(r["n"])
    return R(jumlah=n, nominal=r2(nom), catatan="Baris gaji untuk karyawan yang sudah dihapus-lunak / tak ada di master (nominal = take_home). Draft yang belum diposting masih bisa dikoreksi.",
             rincian={"per_status_siklus": per, "karyawan_dihapus_di_master": len(dead)})


# ── R4-37 / R4-35 AR duplikat & tanpa jurnal ─────────────────────────────────────────────────────────────────────
@query("R4-37", "Invoice AR kembar (pelanggan + tanggal + total sama; saldo awal diimpor dua kali) dan invoice non-draft tanpa jurnal",
       asal=["R4-37", "R4-35", "E-06"], koleksi=["ar_invoices", "journal_entries"], biaya="scan ar_invoices (sedang) + group JE source_type=ar_invoice")
def q_r4_37(c: Ctx) -> R:
    if not c.has("ar_invoices"):
        return R(status="tidak_berlaku", catatan="ar_invoices tidak ada")
    live = {"deleted_at": None, "status": {"$nin": ["draft", "cancelled", "void"]}}
    d = c.agg("ar_invoices", [{"$match": {**live, "customer_id": {"$type": "string"}, "invoice_date": {"$type": "string"}}},
                              {"$group": {"_id": {"c": "$customer_id", "d": "$invoice_date", "t": NUM("total_amount")}, "n": {"$sum": 1},
                                          "tanpa_no": {"$sum": {"$cond": [{"$or": [_missing("invoice_no"), {"$eq": [{"$ifNull": ["$invoice_no", ""]}, ""]}]}, 1, 0]}}}},
                              {"$match": {"n": {"$gt": 1}, "_id.t": {"$gt": 0}}},
                              {"$group": {"_id": None, "kel": {"$sum": 1}, "lebih": {"$sum": {"$subtract": ["$n", 1]}},
                                          "nom": {"$sum": {"$multiply": [{"$subtract": ["$n", 1]}, "$_id.t"]}},
                                          "kel_tanpa_no": {"$sum": {"$cond": [{"$gt": ["$tanpa_no", 0]}, 1, 0]}}}}])
    d = d[0] if d else {"kel": 0, "lebih": 0, "nom": 0, "kel_tanpa_no": 0}
    tanpa_je = None
    if c.has("journal_entries") and not c.big("ar_invoices") and not c.big("journal_entries"):
        inv = {str(r["_id"]) for r in c.agg("ar_invoices", [{"$match": live}, {"$group": {"_id": "$id"}}]) if r.get("_id")}
        je = {str(r["_id"]) for r in c.agg("journal_entries", [{"$match": {"deleted_at": None, "source_type": "ar_invoice", "source_id": {"$type": "string"}}},
                                                               {"$group": {"_id": "$source_id"}}])}
        tanpa_je = len(inv - je)
    return R(jumlah=int(d["lebih"]), nominal=r2(d["nom"]),
             catatan="Jumlah = invoice berlebih pada kunci (pelanggan, tanggal, total) sama — kandidat impor ganda (bisa sah bila dua tagihan identik). "
                     "Nominal = Σ total berlebih. `invoice_aktif_tanpa_je` = invoice non-draft tanpa JE ar_invoice (impor gagal sebagian).",
             rincian={"kelompok_kembar": int(d["kel"]), "kelompok_kembar_ada_tanpa_nomor": int(d["kel_tanpa_no"]), "invoice_aktif_tanpa_je": tanpa_je})


# ── R6-05 nomor invoice AR vs tahun tanggal ──────────────────────────────────────────────────────────────────────
@query("R6-05", "Invoice AR yang tahun pada nomornya (INV-YYYY-…) ≠ tahun invoice_date (nomor memakai tahun UTC)",
       asal=["R6-05", "R2-20"], koleksi=["ar_invoices"], biaya="scan ar_invoices (sedang)")
def q_r6_05(c: Ctx) -> R:
    if not c.has("ar_invoices"):
        return R(status="tidak_berlaku", catatan="ar_invoices tidak ada")
    f = {"deleted_at": None, "invoice_no": {"$regex": r"^INV-\d{4}-"}, "invoice_date": {"$type": "string"},
         "$expr": {"$ne": [{"$substrCP": ["$invoice_no", 4, 4]}, {"$substrCP": ["$invoice_date", 0, 4]}]}}
    r = c.agg("ar_invoices", [{"$match": f}, {"$group": {"_id": None, "n": {"$sum": 1}, "nom": {"$sum": NUM("total_amount")},
                                                         "jan1": {"$sum": {"$cond": [{"$eq": [{"$substrCP": ["$invoice_date", 5, 5]}, "01-01"]}, 1, 0]}}}}])
    r = r[0] if r else {"n": 0, "nom": 0, "jan1": 0}
    return R(jumlah=int(r["n"]), nominal=r2(r["nom"]),
             catatan="Nomor invoice memakai tahun UTC; dokumen bertanggal 1 Januari WIB (00:00–06:59) bernomor tahun lama. Jumlah semua ketidakcocokan tahun; "
                     "`tanggal_1_januari` = yang jatuh tepat pada pola itu.", rincian={"tanggal_1_januari": int(r["jan1"])}, contoh=c.ids("ar_invoices", f))


# ── tabel "tidak bisa diukur" putaran 2 ──────────────────────────────────────────────────────────────────────────
NOT_MEASURABLE.update({
    "R1-xx": "Akar masalah & proses (R1-01..R1-19): CI, ADR, topologi MongoDB, backup, kode akun literal, float, helper waktu — kualitas kode/proses, bukan isi "
             "data. Dampak datanya sudah diukur lewat E-xx / R2-R4 terkait (mis. R1-08 galat posting ditelan → E-02, E-06, R4-17, R2-14; R1-14 float → KTR-UANG).",
    "R2-09": "Tidak ada three-way match/entitas faktur vendor: kekurangan fitur; `invoice_unit_cost` tersimpan tidak dipakai — tak ada pembanding di data.",
    "R2-10": "Tidak ada jalur pembalikan dokumen terposting: kekurangan fitur, bukan data rusak.",
    "R2-11": "Kuota cuti mengabaikan awaiting_approval: efek terjadi saat pengajuan; tak ada jejak 'kelebihan kuota' di data akhir yang pasti (perlu hitung per karyawan, tanpa saldo kuota tersimpan).",
    "R2-12": "Status AR overdue tersimpan & jalur persetujuan mati: perilaku kode (kosakata status diukur di E-64).",
    "R2-13": "Data Management merge menghidupkan dokumen batal / backup tak konsisten: tidak meninggalkan penanda di data (lihat E-05).",
    "R2-15": "Transfer stok tanpa cancel/selisih/in-transit: yang terukur hanya transfer macet (R2-08).",
    "R2-17": "update_payment_run tidak menghitung ulang net_amount: tak ada nilai pembanding resmi di data (net = total − PPh per payment dapat dihitung, tetapi tidak dilakukan agar tidak membaca withholding per baris).",
    "R2-19": "Batas pembatalan reservasi memakai jam lokal server: perilaku kode.",
    "R2-21": "Desain inventori berkala (tidak ada movement konsumsi penjualan): desain, bukan data rusak.",
    "R3-01": "Filter outlet_id pada dataset AI menimpa lingkup toko: perilaku kode.",
    "R3-03": "Stored XSS lewat unggahan .html/.svg: perilaku kode; jumlah berkas bertipe html/svg dapat diinventarisasi lewat E-01 (folder) tetapi bukan indikator eksploitasi.",
    "R3-06": "Rekonsiliasi AI kas kecil/transfer tanpa lingkup toko: perilaku kode.",
    "R3-07": "Lockout login tembus paralel & rate limit XFF: perilaku kode/jaringan.",
    "R3-08": "bcrypt sinkron di event loop: performa/arsitektur.",
    "R3-09": "Access token 24 jam tidak dicabut: perilaku kode (tidak ada daftar token tersimpan untuk dihitung).",
    "R3-10": "Formula injection di ekspor XLSX/CSV: perilaku kode. (Menghitung nilai berawalan = + - @ di nama tamu memerlukan membaca field PII, ditolak oleh aturan privasi skrip.)",
    "R3-11": "Endpoint publik tanpa kuota/retensi: perilaku kode; ukuran koleksi publik terlihat di meta.dokumen_per_koleksi.",
    "R3-12": "Webhook Telegram tanpa rahasia: konfigurasi/kode.",
    "R3-13": "Jejak audit tidak mencakup ekspor/impor massal/login gagal: ketiadaan jejak tidak bisa dihitung.",
    "R3-14": "Siklus hidup PII (retensi, hak subjek): kebijakan/kode; mengukur umur PII = membaca tanggal pada koleksi PII (hanya hitungan umur, tidak dilakukan di versi ini).",
    "R3-15": "CORS * + kredensial: konfigurasi.", "R3-16": "Enumerasi akun login: perilaku kode.", "R3-17": "XFF/limiter: konfigurasi/kode.",
    "R3-18": "Kode tautan WA tidak terikat nomor: perilaku kode.", "R3-19": "OWNER dapat memindah penyimpanan lewat pengaturan: perilaku/konfigurasi (nilai STORAGE_BACKEND dilaporkan E-01).",
    "R3-20": "Mode demo installer (satu sandi untuk semua akun): konfigurasi; mengukur memerlukan membaca hash sandi, ditolak oleh aturan privasi.",
    "R4-02": "Receipt AR paralel (lost update): tak terlihat di data akhir (lihat E-29).",
    "R4-09": "Void voucher kalah oleh approve bersamaan: butuh struktur pembalik JE voucher yang tidak distandarkan; sebagian terlihat di E-14.",
    "R4-10": "Persetujuan bersamaan, last-writer-wins: jejak audit bertentangan perlu pembacaan urutan log, tidak agregat.",
    "R4-14": "Receipt AR gagal setelah JE (JE tanpa dokumen receipt): butuh pencocokan JE source_type receipt ke dokumen receipt; struktur sumber receipt belum dipetakan (lihat E-35 untuk selisih saldo).",
    "R4-19": "Webhook Telegram diproses ulang: tak ada update_id tersimpan.", "R4-20": "Job terjadwal jalan dua kali: lihat scheduler_locks, bukan data transaksi.",
    "R4-26": "PPN tanpa DPP nilai lain 11/12: terukur sebagai paparan lewat E-41; kebenaran pajaknya perlu konsultan.",
    "R4-29": "Void voucher yang sudah direkonsiliasi bank: butuh pencocokan JE pembalik ↔ reconciled_at; struktur rekon bank dinamis (lihat E-30).",
    "R4-32": "Restore menerima tulis lalu membuangnya: peristiwa sekali (tak ada jejak data).", "R4-33": "Backup tidak konsisten titik-waktu: butuh membandingkan arsip backup, bukan data hidup.",
    "R4-34": "Ekspor Data Management terpotong 10.000: butuh riwayat ekspor/impor (tidak disimpan).",
    "R4-36": "Rollback impor setelah ada pembayaran: tidak ada penanda; sebagian terlihat dari selisih subledger-GL (E-35/E-37).",
    "R6-xx": "R6-01..R6-04, R6-06..R6-12: otorisasi, kode, dependensi, rahasia di git — bukan isi data (R6-05 terukur; R6-06 toleransi 1 sen pada receipt dapat dilihat dari nominal terbayar > total invoice, tidak diukur karena field terbayar per invoice bervariasi).",
})


def resolve_connection(mongo_url: Optional[str], db_name: Optional[str]) -> tuple[str, str, str]:
    """(url, db, sumber). Utamakan pengaturan backend (`core.config.settings`), lalu env MONGO_URL/DB_NAME."""
    if mongo_url and db_name:
        return mongo_url, db_name, "cli"
    try:
        from core.config import settings  # memuat backend/.env juga
        return mongo_url or settings.mongo_url, db_name or settings.db_name, "core.config"
    except Exception:  # noqa: BLE001
        return (mongo_url or os.environ.get("MONGO_URL", "mongodb://localhost:27017"),
                db_name or os.environ.get("DB_NAME", "aurora_fnb"), "env")


def _connect(url: str, db_name: str) -> Any:
    from pymongo import MongoClient
    client = MongoClient(url, appname="audit-impact", serverSelectionTimeoutMS=10_000, connectTimeoutMS=10_000,
                         socketTimeoutMS=600_000)
    client.admin.command("ping")
    return client[db_name]


def _is_timeout(e: BaseException) -> bool:
    if isinstance(e, QueryTimeout):
        return True
    name = type(e).__name__
    return name in ("ExecutionTimeout", "NetworkTimeout") or getattr(e, "code", None) in (50, 262)


def collect(db: Any, *, only: Optional[list[str]] = None, skip_heavy: bool = False, max_time_ms: int = DEFAULT_MAX_TIME_MS,
            heavy_max_time_ms: int = DEFAULT_HEAVY_MAX_TIME_MS, time_budget_s: float = DEFAULT_TIME_BUDGET_S,
            examples: bool = True, upload_dir: Optional[str] = None, fs: bool = True,
            log: Optional[Callable[[str], None]] = None) -> dict:
    """Jalankan kueri terpilih; `db` = objek database pymongo (atau mongomock). Mengembalikan laporan JSON-able."""
    t_start = time.monotonic()
    started = dt.datetime.now(dt.timezone.utc)
    ro = ReadOnlyDB(db)
    ctx = Ctx(ro, max_time_ms=max_time_ms, heavy_max_time_ms=heavy_max_time_ms, skip_heavy=skip_heavy, examples=examples,
              upload_dir=upload_dir, fs=fs, deadline=t_start + max(10.0, float(time_budget_s)))
    ids = list(QUERIES) if not only else [q for q in QUERIES if q in set(only) or any(a in set(only) for a in QUERIES[q].asal)]
    unknown = [x for x in (only or []) if x not in QUERIES and not any(x in q.asal for q in QUERIES.values())]
    results: dict[str, dict] = {}
    for qid in ids:
        q = QUERIES[qid]
        meta = {"judul": q.judul, "asal": q.asal, "biaya": q.biaya, "heavy": q.heavy}
        if q.heavy and skip_heavy:
            results[qid] = {"jumlah": None, "nominal_rupiah": None, "status": "dilewati",
                            "catatan": "kueri berat dilewati (--skip-heavy)", **meta, "durasi_s": 0.0}
            continue
        if q.koleksi and not any(ctx.has(k) for k in q.koleksi):
            results[qid] = {"jumlah": None, "nominal_rupiah": None, "status": "tidak_berlaku",
                            "catatan": "koleksi sumber tidak ada di database ini", **meta, "durasi_s": 0.0}
            continue
        t0 = time.monotonic()
        ctx.begin(q.heavy)
        try:
            res = q.fn(ctx)
            entry = {"jumlah": res.jumlah, "nominal_rupiah": res.nominal, "catatan": res.catatan, "status": res.status}
            if res.rincian is not None:
                entry["rincian"] = res.rincian
            if res.contoh:
                entry["contoh_id"] = res.contoh[:MAX_EXAMPLES]
        except Exception as e:  # noqa: BLE001
            st = "timeout" if _is_timeout(e) else "error"
            entry = {"jumlah": None, "nominal_rupiah": None, "status": st,
                     "catatan": "melebihi maxTimeMS / anggaran waktu" if st == "timeout" else f"galat: {_err(e)}"}
        entry.update(meta)
        entry["durasi_s"] = round(time.monotonic() - t0, 2)
        entry["panggilan_db"] = ctx.calls
        results[qid] = entry
        if log:
            log(f"[{qid}] {entry['status']} jumlah={entry.get('jumlah')} nominal={entry.get('nominal_rupiah')} ({entry['durasi_s']}s)")
    docs = {}
    for n in sorted(ctx.names):
        try:
            docs[n] = ctx.est(n)
        except Exception:  # noqa: BLE001
            docs[n] = None
    return {
        "meta": {"alat": "audit_impact.py", "versi_skrip": TOOL_VERSION, "dimulai_utc": started.isoformat(),
                 "durasi_total_s": round(time.monotonic() - t_start, 2), "mongodb_versi": ro.server_version(),
                 "database": ro.name, "opsi": {"skip_heavy": skip_heavy, "only": only, "max_time_ms": max_time_ms,
                                               "heavy_max_time_ms": heavy_max_time_ms, "contoh_id": examples, "filesystem": fs},
                 "jumlah_kueri": len(results), "status_ringkas": {s: sum(1 for r in results.values() if r["status"] == s)
                                                                    for s in sorted({r["status"] for r in results.values()})},
                 "id_tak_dikenal": unknown,
                 "dokumen_per_koleksi": docs,
                 "status_arti": {"ok": "kueri selesai", "timeout": "melebihi maxTimeMS/anggaran — jalankan ulang --only dengan --max-time-ms lebih besar",
                                 "error": "galat (hanya nama kelas + kode)", "tidak_berlaku": "koleksi tidak ada",
                                 "dilewati": "kueri berat dilewati karena --skip-heavy"},
                 "privasi": "hanya agregat; contoh_id = id internal UUID (maks. 5); tanpa nama/NIK/telepon/email/rekening/nomor dokumen"},
        "hasil": results,
        "tidak_bisa_diukur": NOT_MEASURABLE,
    }


def main(argv: Optional[list[str]] = None) -> int:
    ap = argparse.ArgumentParser(description="Ukur dampak temuan audit data di produksi — agregat baca-saja (hanya angka).")
    ap.add_argument("--only", help="daftar ID dipisah koma (mis. E-06,E-02,KTR-JE-SEIMBANG; ID asal A1-05 juga diterima)")
    ap.add_argument("--skip-heavy", action="store_true", help="lewati kueri berat dan bagian pindai-penuh koleksi besar")
    ap.add_argument("--list", action="store_true", help="tampilkan daftar kueri + perkiraan biaya lalu keluar")
    ap.add_argument("--selftest", action="store_true", help="hanya periksa sumber skrip (tidak ada metode tulis) lalu keluar")
    ap.add_argument("--out", help="tulis JSON ke path ini (default: stdout)")
    ap.add_argument("--max-time-ms", type=int, default=DEFAULT_MAX_TIME_MS, help="batas waktu per panggilan DB (kueri biasa)")
    ap.add_argument("--heavy-max-time-ms", type=int, default=DEFAULT_HEAVY_MAX_TIME_MS, help="batas waktu per panggilan DB (kueri berat)")
    ap.add_argument("--time-budget", type=float, default=DEFAULT_TIME_BUDGET_S, help="batas waktu total (detik)")
    ap.add_argument("--no-examples", action="store_true", help="jangan sertakan contoh id internal")
    ap.add_argument("--no-fs", action="store_true", help="jangan baca filesystem UPLOAD_DIR (E-01)")
    ap.add_argument("--upload-dir", help="override UPLOAD_DIR (default: pengaturan DB/env/core.config)")
    ap.add_argument("--mongo-url", help="override MONGO_URL (default: pengaturan backend)")
    ap.add_argument("--db", help="override DB_NAME (default: pengaturan backend)")
    args = ap.parse_args(argv)

    bad = selfcheck_source()
    if bad:
        print("DITOLAK: sumber skrip memuat metode tulis -> " + "; ".join(bad), file=sys.stderr)
        return 3
    if args.selftest:
        print("selfcheck OK: tidak ada metode tulis di sumber skrip", file=sys.stderr)
        return 0
    if args.list:
        for q in QUERIES.values():
            print(f"{q.id:18s} {'BERAT ' if q.heavy else '      '} {q.biaya}\n{'':18s} {q.judul}  (asal: {', '.join(q.asal) or '-'})")
        print(f"\n{len(QUERIES)} kueri. Tidak bisa diukur: {', '.join(sorted(NOT_MEASURABLE))}", file=sys.stderr)
        return 0

    url, db_name, source = resolve_connection(args.mongo_url, args.db)
    try:
        db = _connect(url, db_name)
    except Exception as e:  # noqa: BLE001
        print(f"Gagal terhubung ke MongoDB (db '{db_name}', sumber pengaturan: {source}): {_err(e)}", file=sys.stderr)
        return 2
    upload_dir = args.upload_dir or os.environ.get("UPLOAD_DIR")
    if not upload_dir:
        try:
            from core.config import settings
            upload_dir = settings.upload_dir
        except Exception:  # noqa: BLE001
            upload_dir = None
    only = [x.strip() for x in args.only.split(",") if x.strip()] if args.only else None
    with contextlib.redirect_stdout(sys.stderr):  # cetakan liar (mis. dari impor modul backend) tak boleh merusak JSON di stdout
        rep = collect(db, only=only, skip_heavy=args.skip_heavy, max_time_ms=args.max_time_ms,
                      heavy_max_time_ms=args.heavy_max_time_ms, time_budget_s=args.time_budget, examples=not args.no_examples,
                      upload_dir=upload_dir, fs=not args.no_fs, log=lambda s: print(s, file=sys.stderr))
    rep["meta"]["pengaturan_sumber"] = source
    js = json.dumps(rep, indent=1, ensure_ascii=False, default=str)
    if args.out:
        Path(args.out).write_text(js + "\n", encoding="utf-8")
        print(f"JSON ditulis ke {args.out}", file=sys.stderr)
    else:
        sys.stdout.write(js + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
