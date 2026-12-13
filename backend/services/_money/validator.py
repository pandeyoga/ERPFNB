"""Validator MongoDB `$jsonSchema` untuk field `*_sen` koleksi `MONEY_SPEC` (ADR-0015; RENCANA_INTEGER_SEN §2 butir 8).

Lapis pertahanan di server MongoDB di belakang penjaga tulis aplikasi (`core/money_guard.py`): setiap `<f>_sen` (skalar,
sub-dokumen bertitik, `items.properties` larik & larik bersarang) wajib `bsonType` int/long — atau null: konvensi
"kosong" yang sudah ada (`approved_amount_sen: None` bersama cermin None, `_outlet_budget/increase.py`,
`outlet_service.py`, seed) — sehingga float/teks di field sen ditolak server walau ada penulis di luar aplikasi
(mongosh, skrip, impor).

- `ensure_validators()` dipanggil `server.lifespan` SETELAH `_money.migrate.migrate_all()` (backfill selesai → dokumen
  lama sudah ber-sen int). `validationLevel: "moderate"`: dokumen lama yang belum valid tetap bisa diubah (aturan hanya
  ditegakkan untuk insert & update dokumen yang sudah valid).
- `validationAction` dari env `MONEY_SEN_VALIDATOR` = `error` (bawaan) | `warn` (server hanya mencatat log) | `off`
  (validator milik kita DICABUT — darurat/rollback). Nilai lain = `error`.
- Koleksi belum ada → `create_collection` dengan validator (berlaku sejak dokumen pertama; dua proses bersamaan →
  "already exists" → lanjut `collMod`). Validator lain yang sudah ada di koleksi (bukan milik kita) TIDAK dibuang:
  digabung `{"$and": [validator_lama, {"$jsonSchema": milik_kita}]}`; milik kita dikenali dari `title`.
- Idempoten: opsi yang sudah sama tidak di-`collMod` ulang. mongomock (tes offline) tidak mendukung
  `list_collections`/`collMod` → dilewati dengan log; pembangun skema diuji unit, pemasangan nyata di
  `.github/scripts/deploy-e2e.sh` (mongod asli).
- Galat per koleksi (mis. hak akses) dicatat error dan dilanjutkan: startup tidak dihentikan — penjaga aplikasi tetap
  aktif dan invarian harian `money_mirror` mengalarmkan selisih.
"""
from __future__ import annotations

import logging
import os
from typing import Any, Optional

from core.money import sen_field
from services._money.spec import MONEY_SPEC, CollSpec

logger = logging.getLogger("aurora.money_validator")

ENV = "MONEY_SEN_VALIDATOR"
ACTIONS = ("error", "warn", "off")
TITLE = "money_sen (ADR-0015): *_sen = integer sen"
SEN_TYPE = {"bsonType": ["int", "long", "null"]}
LEVEL = "moderate"


def action() -> str:
    a = (os.environ.get(ENV) or "error").strip().lower()
    return a if a in ACTIONS else "error"


def sen_schema(spec: CollSpec) -> dict:
    """`CollSpec` → `$jsonSchema`: `properties` per `<f>_sen`; larik lewat `items.properties` (bersarang mengikuti
    titik).
    Hanya membatasi TIPE field sen yang ada — dokumen tanpa sen (lama) tetap sah."""
    props: dict = {}
    for f in spec.scalars:
        *parents, leaf = f.split(".")
        cur = props
        for p in parents:
            cur = cur.setdefault(p, {}).setdefault("properties", {})
        cur[sen_field(leaf)] = dict(SEN_TYPE)
    for arr, fs in spec.arrays.items():
        cur = props
        for p in arr.split("."):
            cur = cur.setdefault(p, {}).setdefault("items", {}).setdefault("properties", {})
        for f in fs:
            cur[sen_field(f)] = dict(SEN_TYPE)
    return {"bsonType": "object", "title": TITLE, "properties": props}


def _ours(v: Any) -> bool:
    return isinstance(v, dict) and set(v) == {"$jsonSchema"} and (v["$jsonSchema"] or {}).get("title") == TITLE


def _others(existing: Optional[dict]) -> list:
    """Bagian validator yang bukan milik kita (validator lain yang sudah ada di koleksi)."""
    if not existing:
        return []
    parts = existing["$and"] if set(existing) == {"$and"} and isinstance(existing["$and"], list) else [existing]
    return [p for p in parts if not _ours(p)]


def merged_validator(existing: Optional[dict], schema: Optional[dict]) -> dict:
    """Validator hasil gabung: milik kita (`schema`, None = dicabut) + validator lain yang sudah ada (dipertahankan)."""
    others = _others(existing)
    mine = [{"$jsonSchema": schema}] if schema is not None else []
    parts = others + mine
    if not parts:
        return {}
    return parts[0] if len(parts) == 1 else {"$and": parts}


async def ensure_validators(db=None) -> dict:
    """Pasang/perbarui/cabut validator `*_sen` di semua koleksi `MONEY_SPEC`. → {koleksi: status} atau
    {"skipped": alasan}."""
    from core.db import get_db
    db = db if db is not None else get_db()
    act = action()
    try:
        cur = await db.list_collections(filter={"name": {"$in": list(MONEY_SPEC)}})
        infos = {i["name"]: i for i in await cur.to_list(None)}
    except (NotImplementedError, TypeError, AttributeError) as e:     # mongomock (tes offline)
        logger.info("validator money_sen dilewati: database tidak mendukung list_collections/collMod (%s)",
                    type(e).__name__)
        return {"skipped": "unsupported"}
    except Exception as e:  # noqa: BLE001 — lihat docstring: startup tidak dihentikan, penjaga aplikasi tetap aktif
        logger.error("validator money_sen tidak dipasang: list_collections gagal: %s", e)
        return {"skipped": f"error: {type(e).__name__}"}
    out: dict = {}
    for coll, spec in MONEY_SPEC.items():
        schema = None if act == "off" else sen_schema(spec)
        try:
            info = infos.get(coll)
            if info is None:
                if schema is None:
                    out[coll] = "absent"
                    continue
                try:
                    await db.create_collection(coll, validator={"$jsonSchema": schema}, validationLevel=LEVEL,
                                               validationAction=act)
                    out[coll] = "created"
                    continue
                except Exception as e:  # noqa: BLE001 — dibuat proses lain bersamaan → collMod di bawah
                    if "already exists" not in str(e) and getattr(e, "code", None) != 48:
                        raise
                    info = {"options": {}}
            opts = info.get("options") or {}
            existing = opts.get("validator") or {}
            want = merged_validator(existing, schema)
            same_opts = opts.get("validationLevel") == LEVEL and opts.get("validationAction") == act
            if want == existing and (schema is None or same_opts):
                out[coll] = "unchanged"
                continue
            if _others(existing):
                logger.warning("validator %s: validator lain dipertahankan & digabung; validationAction koleksi = %s",
                               coll, act if schema is not None else opts.get("validationAction"))
            cmd: dict = {"validator": want}
            if schema is not None:
                cmd.update(validationLevel=LEVEL, validationAction=act)
            await db.command("collMod", coll, **cmd)
            out[coll] = "removed" if schema is None else "updated"
        except Exception as e:  # noqa: BLE001 — satu koleksi gagal tidak menghentikan startup (lihat docstring)
            logger.error("validator money_sen %s gagal dipasang: %s", coll, e)
            out[coll] = f"error: {type(e).__name__}"
    changed = {c: s for c, s in out.items() if s not in ("unchanged", "absent")}
    logger.info("validator money_sen (%s): %d koleksi, berubah: %s", act, len(out), changed or "-")
    return out
