"""Backup & pemulihan database yang LOSSLESS (Admin › Data Management › Backup & Pulihkan) — akar AK7 audit skema.

Kenapa ada: ekspor JSON (`POST /api/admin/data/export`) mengubah datetime/ObjectId/Decimal128 menjadi teks dan membuang
`_id`. "Restore" dari JSON menulis teks di field yang aplikasi simpan sebagai tanggal → query tanggal diam-diam kosong.
Modul ini menulis BSON asli: tipe data & `_id` utuh, persis seperti `mongodump`.

Format arsip (.tar.gz, tata letak direktori `mongodump`):
    manifest.json                              di luar dump/: app, created_at, db_name, jumlah dokumen per koleksi
    dump/<DB_NAME>/<koleksi>.bson              dokumen BSON berurutan (isi koleksi apa adanya, termasuk `_id`)
    dump/<DB_NAME>/<koleksi>.metadata.json     gaya mongodump: {"options", "indexes", "uuid", "collectionName", "type"}

Kompatibel dengan alat resmi MongoDB (index ikut dibuat dari metadata):
    tar xzf fnb-backup-<db>-<waktu>.tar.gz && mongorestore --drop --dir dump/

Isi backup: semua koleksi terdaftar `core/collections.py` berstatus active (juga yang masih kosong, supaya pemulihan
mengembalikan keadaan saat backup) + koleksi arsip `<koleksi>_archive` yang ada. Koleksi cache & deprecated dilewati.

Pemulihan lewat aplikasi (`restore_backup`):
- arsip divalidasi penuh dulu (nama anggota, tipe anggota, ukuran, framing & decode setiap dokumen BSON) — tidak ada
  yang ditulis ke disk selain file sementara, tidak ada ekstraksi;
- hanya koleksi terdaftar (active / arsipnya) yang dipulihkan; lainnya dilaporkan `skipped`;
- backup otomatis koleksi yang akan diganti dibuat dulu di folder pra-pemulihan (3 terbaru disimpan);
- mode replace: delete_many + insert per batch, `_id` dipertahankan. Index TIDAK dipasang dari metadata — index milik
  `core.db.ensure_indexes` (dibuat saat backend start) dan tetap ada karena koleksi dikosongkan, bukan di-drop.

Folder: env `BACKUP_DIR` (docker-compose: volume `backups` di /data/backups; lokal: backend/backups). Tidak boleh di
dalam folder upload (UPLOAD_DIR disajikan lewat HTTP di /uploads).
"""
from __future__ import annotations

import asyncio
import io
import json
import logging
import os
import re
import tarfile
import time
import uuid
import zlib
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath
from typing import Any, Iterable, Iterator

import bson
from bson import json_util
from bson.binary import UuidRepresentation
from bson.codec_options import CodecOptions, DatetimeConversion
from bson.son import SON

from core import collections as registry
from core.config import settings

logger = logging.getLogger("aurora.backup")

APP_NAME = "FnB Group ERP"
FORMAT = "fnb-erp-backup"
FORMAT_VERSION = 1
CONFIRM_PHRASE = "PULIHKAN"
PRE_RESTORE_PREFIX = "pre-restore-"
PRE_RESTORE_KEEP = 3

BATCH_DOCS = 1000
BATCH_BYTES = 8 * 1024 * 1024
MAX_BSON_DOC = 16 * 1024 * 1024 + 16 * 1024      # batas dokumen MongoDB 16 MiB + ruang header
MAX_JSON_MEMBER = 16 * 1024 * 1024                # manifest/metadata
MAX_MEMBERS = 20_000
TMP_MAX_AGE_SEC = 6 * 3600

# Baca BSON tanpa konversi: UUID tetap Binary (subtipe apa pun), tanggal di luar jangkauan Python → DatetimeMS.
_DECODE_OPTS = CodecOptions(uuid_representation=UuidRepresentation.UNSPECIFIED,
                            datetime_conversion=DatetimeConversion.DATETIME_AUTO)
# Tulis BSON: klien aplikasi memakai uuidRepresentation="standard" (core/db.py) → uuid.UUID = Binary subtipe 4.
_ENCODE_FALLBACK = CodecOptions(uuid_representation=UuidRepresentation.STANDARD)

_DB_RE = r"[A-Za-z0-9_-]{1,64}"
_COLL_RE = r"[A-Za-z0-9_][A-Za-z0-9_.-]{0,199}"
_BSON_MEMBER = re.compile(rf"^dump/({_DB_RE})/({_COLL_RE})\.bson$")
_META_MEMBER = re.compile(rf"^dump/({_DB_RE})/({_COLL_RE})\.metadata\.json$")
_DIR_MEMBER = re.compile(rf"^dump(?:/({_DB_RE}))?/?$")
_PRE_NAME = re.compile(rf"^{PRE_RESTORE_PREFIX}({_DB_RE})-(\d{{8}}-\d{{6}}-\d{{6}})\.tar\.gz$")
_SAFE_DB = re.compile(rf"^{_DB_RE}$")


class BackupError(Exception):
    """Kegagalan backup/pemulihan di sisi server."""


class BackupFormatError(BackupError, ValueError):
    """Arsip ditolak (rusak, tidak aman, atau bukan backup) → 400."""


class BackupBusyError(BackupError):
    """Pemulihan lain sedang berjalan → 409."""


class BackupConfigError(BackupError):
    """BACKUP_DIR salah konfigurasi."""


_restore_lock = asyncio.Lock()


# ── Folder ──────────────────────────────────────────────────────────────────────────────────────────────────────
def backup_dir() -> Path:
    raw = os.environ.get("BACKUP_DIR") or str(Path(__file__).resolve().parent.parent / "backups")
    path = Path(raw).expanduser().resolve()
    uploads = Path(settings.upload_dir).expanduser().resolve()
    if path == uploads or uploads in path.parents:
        # Folder upload disajikan publik di /uploads — backup di sana bisa diunduh siapa saja.
        raise BackupConfigError(f"BACKUP_DIR ({path}) tidak boleh berada di dalam folder upload ({uploads})")
    path.mkdir(parents=True, exist_ok=True)
    return path


def pre_restore_dir() -> Path:
    d = backup_dir() / "pre-restore"
    d.mkdir(parents=True, exist_ok=True)
    return d


def new_tmp_path(suffix: str = ".tar.gz") -> Path:
    """File sementara di BACKUP_DIR/tmp (volume yang sama, bukan /tmp container); sisa lama dibersihkan."""
    d = backup_dir() / "tmp"
    d.mkdir(parents=True, exist_ok=True)
    cutoff = time.time() - TMP_MAX_AGE_SEC
    for p in d.iterdir():
        try:
            if p.is_file() and p.stat().st_mtime < cutoff:
                p.unlink()
        except OSError:
            pass
    return d / f"{uuid.uuid4().hex}{suffix}"


def _db_name(db) -> str:
    name = getattr(db, "name", None)
    return name if isinstance(name, str) and _SAFE_DB.match(name) else (
        settings.db_name if _SAFE_DB.match(settings.db_name or "") else "fnb_erp")


def _stamp() -> str:
    return datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")


def download_filename(db_name: str) -> str:
    return f"fnb-backup-{db_name}-{_stamp()}.tar.gz"


# ── Koleksi yang dicakup ──────────────────────────────────────────────────────────────────────────────────────────
def _active(name: str) -> bool:
    c = registry.get(name)
    return c is not None and c.status == "active"


def restorable(name: str) -> bool:
    """Koleksi terdaftar berstatus active, atau koleksi arsipnya (`<koleksi>_archive`)."""
    if _active(name):
        return True
    sfx = registry.ARCHIVE_SUFFIX
    return name.endswith(sfx) and _active(name[: -len(sfx)])


def _active_registered() -> list[str]:
    """Koleksi terdaftar berstatus active, urutan registri (tanpa literal di dalam list — lihat tests/collection_scan)."""
    return [c.name for c in registry.COLLECTIONS.values() if _active(c.name)]


async def backup_collection_names(db) -> list[str]:
    existing = set(await db.list_collection_names())
    archives = sorted(n for n in existing if n.endswith(registry.ARCHIVE_SUFFIX) and restorable(n))
    return _active_registered() + archives


# ── Backup ───────────────────────────────────────────────────────────────────────────────────────────────────────
def _encode_opts(coll) -> CodecOptions:
    opts = getattr(coll, "codec_options", None)
    return opts if isinstance(opts, CodecOptions) else _ENCODE_FALLBACK


def _write_docs(fh, docs: list, opts: CodecOptions) -> None:
    for d in docs:
        fh.write(bson.encode(d, codec_options=opts))


async def _index_specs(coll) -> list:
    try:
        info = await coll.index_information()
    except Exception as e:  # noqa: BLE001 — index hanya informasi untuk mongorestore
        logger.warning("index_information %s gagal: %s", getattr(coll, "name", "?"), e)
        info = {}
    out = []
    for name, spec in info.items():
        doc = SON([("v", spec.get("v", 2)), ("key", SON(spec.get("key") or [])), ("name", name)])
        for k, v in spec.items():
            if k not in ("v", "key", "ns", "name"):
                doc[k] = v
        out.append(doc)
    return out


def _metadata_json(name: str, indexes: list) -> bytes:
    meta = SON([("options", SON()), ("indexes", indexes), ("uuid", ""), ("collectionName", name),
                ("type", "collection")])
    return json_util.dumps(meta, json_options=json_util.CANONICAL_JSON_OPTIONS).encode("utf-8")


def _tarinfo(name: str, size: int = 0, *, is_dir: bool = False) -> tarfile.TarInfo:
    ti = tarfile.TarInfo(name)
    ti.mtime = int(time.time())
    if is_dir:
        ti.type, ti.mode = tarfile.DIRTYPE, 0o755
    else:
        ti.size, ti.mode = size, 0o644
    return ti


def _add_bytes(tar: tarfile.TarFile, name: str, data: bytes) -> None:
    tar.addfile(_tarinfo(name, len(data)), io.BytesIO(data))


def _add_file(tar: tarfile.TarFile, name: str, path: Path) -> None:
    with open(path, "rb") as fh:
        tar.addfile(_tarinfo(name, path.stat().st_size), fh)


async def _dump_collection(db, name: str, path: Path) -> int:
    """Tulis seluruh isi koleksi ke file .bson per batch (cursor — tidak pernah memuat seluruh koleksi)."""
    coll = db[name]
    opts = _encode_opts(coll)
    count, buf = 0, []
    with open(path, "wb") as fh:
        async for doc in coll.find({}).batch_size(BATCH_DOCS):
            buf.append(doc)
            if len(buf) >= BATCH_DOCS:
                await asyncio.to_thread(_write_docs, fh, buf, opts)
                count += len(buf)
                buf = []
        if buf:
            await asyncio.to_thread(_write_docs, fh, buf, opts)
            count += len(buf)
    return count


async def create_backup(db, dest_path, collections: Iterable[str] | None = None) -> dict:
    """Tulis arsip .tar.gz bertata letak mongodump ke `dest_path`. → manifest (dict).

    File ditulis sebagai `<dest>.partial` lalu di-rename, jadi `dest_path` hanya ada bila backup lengkap.
    """
    dest = Path(dest_path)
    dest.parent.mkdir(parents=True, exist_ok=True)
    db_name = _db_name(db)
    names = list(collections) if collections is not None else await backup_collection_names(db)
    partial = dest.with_name(dest.name + ".partial")
    work = dest.parent / f".work-{uuid.uuid4().hex}"
    work.mkdir()
    counts: dict[str, int] = {}
    try:
        tar = await asyncio.to_thread(tarfile.open, partial, "w:gz", compresslevel=6)
        try:
            await asyncio.to_thread(tar.addfile, _tarinfo("dump", is_dir=True))
            await asyncio.to_thread(tar.addfile, _tarinfo(f"dump/{db_name}", is_dir=True))
            for name in names:
                tmp = work / "coll.bson"
                counts[name] = await _dump_collection(db, name, tmp)
                await asyncio.to_thread(_add_file, tar, f"dump/{db_name}/{name}.bson", tmp)
                tmp.unlink()
                meta = _metadata_json(name, await _index_specs(db[name]))
                await asyncio.to_thread(_add_bytes, tar, f"dump/{db_name}/{name}.metadata.json", meta)
            manifest = {
                "app": APP_NAME,
                "format": FORMAT,
                "format_version": FORMAT_VERSION,
                "created_at": datetime.now(timezone.utc).isoformat(),
                "db_name": db_name,
                "layout": "mongodump-directory",
                "collections": counts,
                "collection_count": len(counts),
                "total_documents": sum(counts.values()),
                "restore": {
                    "app": "Admin › Data Management › Backup & Pulihkan",
                    "mongorestore": "tar xzf <file> && mongorestore --drop --dir dump/",
                },
            }
            await asyncio.to_thread(_add_bytes, tar, "manifest.json",
                                    json.dumps(manifest, ensure_ascii=False, indent=2).encode("utf-8"))
        finally:
            await asyncio.to_thread(tar.close)
        os.replace(partial, dest)
        return manifest
    except BaseException:
        partial.unlink(missing_ok=True)
        raise
    finally:
        for p in work.iterdir():
            p.unlink(missing_ok=True)
        work.rmdir()


# ── Validasi arsip ──────────────────────────────────────────────────────────────────────────────────────────────
@dataclass
class ArchivePlan:
    db_name: str | None = None
    manifest: dict = field(default_factory=dict)
    collections: dict[str, int] = field(default_factory=dict)   # koleksi yang akan dipulihkan → jumlah dokumen
    skipped: list[str] = field(default_factory=list)
    total_bytes: int = 0


def max_restore_bytes() -> int:
    try:
        gb = float(os.environ.get("BACKUP_MAX_RESTORE_GB", "20"))
    except ValueError:
        gb = 20.0
    return int(gb * 1024 ** 3)


def _member_name(m: tarfile.TarInfo) -> str:
    """Nama anggota yang aman & dinormalisasi; tolak path absolut, '..', backslash, NUL."""
    name = m.name
    if not name or "\x00" in name or "\\" in name:
        raise BackupFormatError(f"Nama anggota arsip tidak valid: {name!r}")
    if name.startswith("/") or PurePosixPath(name).is_absolute():
        raise BackupFormatError(f"Arsip berisi path absolut: {name}")
    if ".." in name.split("/"):
        raise BackupFormatError(f"Arsip berisi path '..': {name}")
    while name.startswith("./"):
        name = name[2:]
    return name


def _check_type(m: tarfile.TarInfo, name: str) -> None:
    if m.isdir():
        return
    if m.issym() or m.islnk():
        raise BackupFormatError(f"Arsip berisi symlink/hardlink (ditolak): {name}")
    if not m.isreg() or m.issparse():
        raise BackupFormatError(f"Arsip berisi anggota bukan file biasa (device/FIFO, ditolak): {name}")


def _iter_raw_docs(fh, coll: str) -> Iterator[bytes]:
    """Baca dokumen BSON berurutan (prefiks ukuran int32 little-endian) dengan batas ukuran per dokumen."""
    while True:
        head = fh.read(4)
        if not head:
            return
        if len(head) < 4:
            raise BackupFormatError(f"{coll}.bson terpotong")
        size = int.from_bytes(head, "little", signed=True)
        if size < 5 or size > MAX_BSON_DOC:
            raise BackupFormatError(f"{coll}.bson: ukuran dokumen BSON tidak valid ({size})")
        body = fh.read(size - 4)
        if len(body) != size - 4:
            raise BackupFormatError(f"{coll}.bson terpotong")
        yield head + body


def _decode(raw: bytes, coll: str, idx: int) -> dict:
    try:
        return bson.decode(raw, codec_options=_DECODE_OPTS)
    except Exception as e:  # noqa: BLE001 — InvalidBSON & turunannya
        raise BackupFormatError(f"{coll}.bson: dokumen ke-{idx + 1} rusak ({e})") from e


def _read_json(tar: tarfile.TarFile, m: tarfile.TarInfo, name: str) -> Any:
    if m.size > MAX_JSON_MEMBER:
        raise BackupFormatError(f"{name} terlalu besar")
    try:
        return json.loads(tar.extractfile(m).read().decode("utf-8"))
    except (ValueError, UnicodeDecodeError) as e:
        raise BackupFormatError(f"{name} bukan JSON yang valid") from e


def _scan(path: Path, visit) -> ArchivePlan:
    """Satu lintasan stream atas arsip: validasi semua anggota; `visit(tar, member, coll)` untuk file .bson."""
    plan = ArchivePlan()
    limit = max_restore_bytes()
    seen: set[str] = set()
    n = 0
    try:
        with tarfile.open(path, mode="r|gz") as tar:
            for m in tar:
                n += 1
                if n > MAX_MEMBERS:
                    raise BackupFormatError("Arsip berisi terlalu banyak file")
                name = _member_name(m)
                _check_type(m, name)
                if name in ("", ".") and m.isdir():
                    continue
                if name.rstrip("/") in seen:
                    raise BackupFormatError(f"Anggota arsip ganda: {name}")
                seen.add(name.rstrip("/"))
                if m.isdir():
                    dm = _DIR_MEMBER.match(name)
                    if not dm:
                        raise BackupFormatError(f"Folder tidak dikenal di arsip: {name}")
                    _note_db(plan, dm.group(1))
                    continue
                plan.total_bytes += m.size
                if plan.total_bytes > limit:
                    raise BackupFormatError(
                        f"Isi arsip melebihi batas {limit // 1024 ** 3} GB (atur BACKUP_MAX_RESTORE_GB)")
                if name == "manifest.json":
                    data = _read_json(tar, m, name)
                    plan.manifest = data if isinstance(data, dict) else {}
                    continue
                if name == "dump/prelude.json":      # ditulis mongodump versi baru — informasi saja
                    continue
                mm = _META_MEMBER.match(name)
                if mm:
                    _note_db(plan, mm.group(1))
                    if m.size > MAX_JSON_MEMBER:
                        raise BackupFormatError(f"{name} terlalu besar")
                    continue
                bm = _BSON_MEMBER.match(name)
                if not bm:
                    raise BackupFormatError(f"File tidak dikenal di arsip: {name} (yang diterima: manifest.json, "
                                            "dump/<db>/<koleksi>.bson, dump/<db>/<koleksi>.metadata.json)")
                _note_db(plan, bm.group(1))
                coll = bm.group(2)
                if not restorable(coll):
                    plan.skipped.append(coll)
                    continue
                plan.collections[coll] = visit(tar, m, coll)
    except BackupError:
        raise
    except (tarfile.TarError, EOFError, zlib.error, OSError) as e:
        raise BackupFormatError(f"Arsip rusak atau bukan .tar.gz: {e}") from e
    if not plan.collections and not plan.skipped:
        raise BackupFormatError("Bukan arsip backup: tidak ada dump/<db>/<koleksi>.bson di dalamnya")
    return plan


def _note_db(plan: ArchivePlan, db: str | None) -> None:
    if not db:
        return
    if plan.db_name and plan.db_name != db:
        raise BackupFormatError(f"Arsip berisi lebih dari satu database ({plan.db_name}, {db})")
    plan.db_name = db


def inspect_archive(path) -> ArchivePlan:
    """Validasi penuh (tanpa menulis apa pun): struktur, keamanan anggota, framing & decode tiap dokumen BSON."""
    def count(tar, m, coll):
        fh = tar.extractfile(m)
        n = 0
        for raw in _iter_raw_docs(fh, coll):
            _decode(raw, coll, n)
            n += 1
        return n
    return _scan(Path(path), count)


def _iter_batches(fh, coll: str) -> Iterator[list]:
    buf, size, idx = [], 0, 0
    for raw in _iter_raw_docs(fh, coll):
        buf.append(_decode(raw, coll, idx))
        idx += 1
        size += len(raw)
        if len(buf) >= BATCH_DOCS or size >= BATCH_BYTES:
            yield buf
            buf, size = [], 0
    if buf:
        yield buf


# ── Backup pra-pemulihan ─────────────────────────────────────────────────────────────────────────────────────────
def _pre_sort_key(p: Path):
    m = _PRE_NAME.match(p.name)
    try:
        mtime = p.stat().st_mtime_ns
    except OSError:
        mtime = 0
    return (m.group(2) if m else "", mtime, p.name)


def is_pre_restore_name(name: str) -> bool:
    return bool(_PRE_NAME.match(name or ""))


def list_pre_restore_backups(directory=None) -> list[dict]:
    d = Path(directory) if directory else pre_restore_dir()
    if not d.is_dir():
        return []
    files = sorted((p for p in d.iterdir() if p.is_file() and is_pre_restore_name(p.name)),
                   key=_pre_sort_key, reverse=True)
    out = []
    for p in files:
        st = p.stat()
        out.append({"name": p.name, "size": st.st_size,
                    "created_at": datetime.fromtimestamp(st.st_mtime, timezone.utc).isoformat()})
    return out


def prune_pre_restore(directory, keep: int = PRE_RESTORE_KEEP) -> list[str]:
    d = Path(directory)
    files = sorted((p for p in d.iterdir() if p.is_file() and is_pre_restore_name(p.name)),
                   key=_pre_sort_key, reverse=True)
    removed = []
    for p in files[max(0, keep):]:
        p.unlink(missing_ok=True)
        removed.append(p.name)
    return removed


def pre_restore_path(name: str, directory=None) -> Path | None:
    """Path file pra-pemulihan untuk diunduh — nama divalidasi ketat (tanpa path traversal)."""
    if not is_pre_restore_name(name):
        return None
    d = (Path(directory) if directory else pre_restore_dir()).resolve()
    p = (d / name).resolve()
    if p.parent != d or not p.is_file():
        return None
    return p


async def create_pre_restore_backup(db, directory, collections: list[str], keep: int = PRE_RESTORE_KEEP) -> str:
    d = Path(directory)
    d.mkdir(parents=True, exist_ok=True)
    ts = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S-%f")
    name = f"{PRE_RESTORE_PREFIX}{_db_name(db)}-{ts}.tar.gz"
    await create_backup(db, d / name, collections=collections)
    prune_pre_restore(d, keep)
    return name


# ── Pemulihan ────────────────────────────────────────────────────────────────────────────────────────────────────
async def _after_restore() -> None:
    """Cache turunan data lama tidak berlaku lagi (best-effort)."""
    try:
        from services.cache_service import cache_invalidate
        await cache_invalidate(None)
    except Exception as e:  # noqa: BLE001
        logger.warning("cache_invalidate setelah pemulihan gagal: %s", e)
    try:
        from core import runtime_config
        runtime_config.invalidate()
    except Exception:  # noqa: BLE001
        pass
    try:
        from services import gl_mapping
        gl_mapping.invalidate_cache()
    except Exception:  # noqa: BLE001
        pass


async def _restore_collection(db, tar, member, coll: str) -> tuple[int, str | None]:
    from pymongo.errors import BulkWriteError

    target = db[coll]
    fh = tar.extractfile(member)
    batches = _iter_batches(fh, coll)
    await target.delete_many({})   # bukan drop(): index (unik) dari ensure_indexes tetap ada
    inserted, failed, first_err = 0, 0, None
    while True:
        batch = await asyncio.to_thread(next, batches, None)
        if batch is None:
            break
        try:
            res = await target.insert_many(batch, ordered=False)
            inserted += len(res.inserted_ids)
        except BulkWriteError as e:
            det = e.details or {}
            inserted += int(det.get("nInserted", 0))
            errs = det.get("writeErrors") or []
            failed += len(errs) or len(batch)
            if first_err is None and errs:
                first_err = str(errs[0].get("errmsg", ""))[:300]
    err = f"{failed} dokumen gagal ditulis: {first_err or 'BulkWriteError'}" if failed else None
    return inserted, err


async def restore_backup(db, archive_path, *, pre_backup_dir, keep: int = PRE_RESTORE_KEEP) -> dict:
    """Pulihkan arsip (mode replace per koleksi). → {restored, expected, skipped, pre_backup, errors, …}."""
    if _restore_lock.locked():
        raise BackupBusyError("Pemulihan lain sedang berjalan. Tunggu sampai selesai.")
    async with _restore_lock:
        path = Path(archive_path)
        plan = await asyncio.to_thread(inspect_archive, path)
        targets = list(plan.collections)
        if not targets:
            raise BackupFormatError("Tidak ada koleksi terdaftar di arsip ini — tidak ada yang dipulihkan. "
                                    f"Dilewati: {', '.join(sorted(set(plan.skipped))[:20])}")
        pre_name = await create_pre_restore_backup(db, pre_backup_dir, targets, keep)
        logger.warning("restore: backup pra-pemulihan %s (%d koleksi) dibuat", pre_name, len(targets))

        restored: dict[str, int] = {}
        errors: dict[str, str] = {}
        try:
            tar = await asyncio.to_thread(tarfile.open, path, "r|gz")
            try:
                members = iter(tar)
                while True:
                    m = await asyncio.to_thread(next, members, None)
                    if m is None:
                        break
                    bm = _BSON_MEMBER.match(_member_name(m))
                    if not bm or bm.group(2) not in plan.collections or bm.group(2) in restored:
                        continue
                    coll = bm.group(2)
                    try:
                        restored[coll], err = await _restore_collection(db, tar, m, coll)
                    except BackupError as e:
                        restored[coll], err = 0, str(e)
                    if err:
                        errors[coll] = err
            finally:
                await asyncio.to_thread(tar.close)
        except Exception as e:  # noqa: BLE001 — sebagian koleksi mungkin sudah diganti: tunjukkan jalan kembali
            logger.exception("restore gagal di tengah jalan; data sebelum pemulihan: %s", pre_name)
            raise BackupError(f"Pemulihan gagal di tengah jalan ({e}). Data sebelum pemulihan tersimpan di "
                              f"{pre_name} — unduh dari daftar Backup sebelum pemulihan.") from e
        await _after_restore()
        return {
            "restored": restored,
            "expected": plan.collections,
            "collection_count": len(restored),
            "total_documents": sum(restored.values()),
            "skipped": sorted(set(plan.skipped)),
            "errors": errors,
            "pre_backup": pre_name,
            "source": {"db_name": plan.db_name, "created_at": plan.manifest.get("created_at"),
                       "app": plan.manifest.get("app"), "format_version": plan.manifest.get("format_version")},
        }


# ── Pulihkan ke database BARU + verifikasi (P1-14 / L-21 / R4-32) ─────────────────────────────────────────────────
# Pemulihan "ganti isi" (`restore_backup`) mengosongkan koleksi database aktif lalu mengisinya: tulisan selama proses
# dibuang dan gagal di tengah meninggalkan koleksi kosong (R4-32). Jalur aman: pulihkan ke database BARU, verifikasi,
# lalu alihkan `DB_NAME` (+ restart backend) dengan jalan kembali = database lama yang tidak disentuh
# (`deploy/restore-drill.sh --swap`). Latihan triwulanan memakai jalur yang sama ke database sementara lalu menghapusnya.
DRILL_SUFFIX = "_drill"
_RESTORED_SUFFIX = re.compile(r"_r\d{12}$")
JE_TOLERANCE = 0.01


def base_db_name(name: str) -> str:
    """Nama dasar tanpa akhiran hasil swap (`fnb_erp_r202612121530` → `fnb_erp`)."""
    return _RESTORED_SUFFIX.sub("", name)


def drill_db_name(live: str) -> str:
    return base_db_name(live) + DRILL_SUFFIX


def is_scratch_db_name(name: str, live: str) -> bool:
    """Database yang BOLEH dibuat/dihapus alat pemulihan: `<dasar>_drill` atau `<dasar>_rYYYYmmddHHMM`, ≠ DB aktif."""
    if not name or name == live or not _SAFE_DB.match(name):
        return False
    base = base_db_name(live)
    return name == base + DRILL_SUFFIX or bool(re.fullmatch(re.escape(base) + r"_r\d{12}", name))


async def restore_to_new_database(target_db, archive_path) -> dict:
    """Pulihkan arsip aplikasi (.tar.gz) ke database `target_db` yang masih KOSONG (bukan database aktif).

    → {"restored": {koleksi: n}, "expected": {koleksi: n dari arsip}, "skipped": [...], "errors": {...}, "source": ...}.
    Tidak ada yang dihapus: bila target sudah berisi koleksi, ditolak (BackupError).
    """
    path = Path(archive_path)
    plan = await asyncio.to_thread(inspect_archive, path)
    if not plan.collections:
        raise BackupFormatError("Tidak ada koleksi terdaftar di arsip ini — tidak ada yang dipulihkan")
    existing = await target_db.list_collection_names()
    if existing:
        raise BackupError(f"Database tujuan {getattr(target_db, 'name', '?')} sudah berisi {len(existing)} koleksi — "
                          "pemulihan ke database baru hanya ke database kosong")
    restored: dict[str, int] = {}
    errors: dict[str, str] = {}
    tar = await asyncio.to_thread(tarfile.open, path, "r|gz")
    try:
        members = iter(tar)
        while True:
            m = await asyncio.to_thread(next, members, None)
            if m is None:
                break
            bm = _BSON_MEMBER.match(_member_name(m))
            if not bm or bm.group(2) not in plan.collections or bm.group(2) in restored:
                continue
            coll = bm.group(2)
            restored[coll], err = await _restore_collection(target_db, tar, m, coll)
            if err:
                errors[coll] = err
    finally:
        await asyncio.to_thread(tar.close)
    return {"restored": restored, "expected": plan.collections, "skipped": sorted(set(plan.skipped)),
            "errors": errors, "source": {"db_name": plan.db_name, "created_at": plan.manifest.get("created_at")}}


def _num(v) -> float:
    try:
        return float(v or 0)
    except (TypeError, ValueError):
        return float("nan")


async def _je_balance(db) -> dict:
    """Setiap jurnal posted seimbang (Σdr = Σcr baris, toleransi 0,01 seperti `_journal`) + total Dr/Cr seluruh jurnal."""
    n = unbalanced = 0
    tot_dr = tot_cr = 0.0
    examples: list[str] = []
    flt = {"deleted_at": None, "status": {"$in": ["posted", None]}}
    async for je in db.journal_entries.find(flt, {"_id": 0, "doc_no": 1, "lines.dr": 1, "lines.cr": 1}):
        n += 1
        dr = sum(_num(x.get("dr")) for x in je.get("lines") or [])
        cr = sum(_num(x.get("cr")) for x in je.get("lines") or [])
        tot_dr, tot_cr = tot_dr + dr, tot_cr + cr
        if not abs(dr - cr) <= JE_TOLERANCE:              # NaN (nominal teks) juga dihitung tidak seimbang
            unbalanced += 1
            if len(examples) < 5:
                examples.append(str(je.get("doc_no") or "?"))
    diff = round(tot_dr - tot_cr, 2)
    return {"journals": n, "unbalanced": unbalanced, "examples": examples, "total_dr": round(tot_dr, 2),
            "total_cr": round(tot_cr, 2), "difference": diff}


async def verify_database(db, *, expected: dict | None = None, reference: dict | None = None) -> dict:
    """Pemeriksaan integritas database hasil pulih (baca-saja). → {"ok", "checks": [...], "counts", "je"}.

    - `expected`: jumlah dokumen per koleksi menurut arsip/log mongorestore → harus sama persis (gagal bila beda);
    - `reference`: jumlah per koleksi database aktif → hanya pembanding (koleksi yang di DB aktif berisi tetapi di hasil
      pulih kosong/tidak ada = peringatan; selisih wajar karena data bertambah sejak backup);
    - jurnal: setiap jurnal posted seimbang dan total Dr = Cr (gagal bila tidak);
    - pengguna aktif ≥ 1 (gagal bila 0 — tidak ada yang bisa login).
    Pemeriksaan skema (`scripts/schema_diagnose.py`) dijalankan terpisah oleh `scripts/restore_drill.py`.
    """
    names = sorted(await db.list_collection_names())
    counts = {n: await db[n].count_documents({}) for n in names if not n.startswith("system.")}
    checks: list[dict] = []

    def add(cid: str, label: str, status: str, detail: str, **extra) -> None:
        checks.append({"id": cid, "label": label, "status": status, "detail": detail, **extra})

    add("collections", "Koleksi terpulihkan", "ok" if counts else "fail",
        f"{len(counts)} koleksi, {sum(counts.values())} dokumen")
    if expected is not None:
        diff = {c: {"arsip": n, "hasil": counts.get(c, 0)} for c, n in expected.items() if counts.get(c, 0) != n}
        add("counts", "Jumlah dokumen per koleksi = isi arsip", "fail" if diff else "ok",
            f"{len(diff)} koleksi berbeda dari {len(expected)}" if diff else f"{len(expected)} koleksi cocok",
            mismatch=diff)
    if reference is not None:
        missing = sorted(c for c, n in reference.items() if n and not counts.get(c) and restorable(c))
        add("reference", "Dibanding database aktif", "warn" if missing else "ok",
            (f"{len(missing)} koleksi berisi di DB aktif tetapi kosong di hasil pulih: {', '.join(missing[:15])}"
             if missing else "semua koleksi berisi di DB aktif juga berisi di hasil pulih"),
            delta={c: counts.get(c, 0) - reference.get(c, 0) for c in sorted(set(reference) | set(counts))
                   if counts.get(c, 0) != reference.get(c, 0)})
    je = await _je_balance(db)
    # Gagal = ada jurnal yang tidak seimbang. Selisih total hanya dilaporkan: bila tiap jurnal seimbang (≤ 0,01), selisih
    # total paling banyak jumlah sisa pembulatan jurnal lama — bukan tanda arsip rusak.
    je_bad = je["unbalanced"] > 0
    add("journal_balance", "Jurnal seimbang (Dr = Cr)", "fail" if je_bad else "ok",
        f"{je['journals']} jurnal, {je['unbalanced']} tidak seimbang, selisih total {je['difference']:,.2f}"
        + (f" (contoh: {', '.join(je['examples'])})" if je["examples"] else ""))
    users = await db.users.count_documents({"deleted_at": None, "status": "active"}) if "users" in counts else 0
    add("users", "Pengguna aktif (bisa login)", "ok" if users else "fail", f"{users} pengguna")
    return {"ok": not any(c["status"] == "fail" for c in checks), "checks": checks, "counts": counts, "je": je}


async def save_upload(upload, dest, limit: int | None = None) -> int:
    """Salin UploadFile ke `dest` per potongan 1 MiB (tidak memuat seluruh file ke memori)."""
    limit = limit or max_restore_bytes()
    total = 0
    with open(dest, "wb") as out:
        while True:
            chunk = await upload.read(1024 * 1024)
            if not chunk:
                break
            total += len(chunk)
            if total > limit:
                raise BackupFormatError(f"File melebihi batas {limit // 1024 ** 3} GB (atur BACKUP_MAX_RESTORE_GB)")
            await asyncio.to_thread(out.write, chunk)
    return total
