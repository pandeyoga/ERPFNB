"""Batas bentuk untuk body / sub-objek yang memang bebas bentuk (P3 / G9).

Dipakai HANYA bila daftar field bergantung pada data — jenis master (`/api/master/{entity}`), kunci preferensi pengguna,
konfigurasi per jenis aturan (`rule_data`) — sehingga tidak bisa ditulis sebagai field model tetap. ISI tetap divalidasi
di tempat lain (daftar putih `_FIELDS` master, validator per `rule_type`, sanitasi preferensi); di sini hanya BENTUK:

- kunci objek: teks 1–`MAX_KEY` karakter, tidak diawali `$` dan tanpa NUL (kunci `$...` = operator MongoDB: ditolak
  MongoDB saat simpan → dulu 500). Kunci tingkat atas yang menjadi path `$set` juga tanpa `.` (`{"a.b": 1}` menulis
  field bersarang `a.b` — melewati daftar putih per field);
- kedalaman ≤ `MAX_DEPTH`, total simpul ≤ `MAX_NODES`, teks ≤ `MAX_STR` karakter (body raksasa ditolak di batas sistem);
- angka harus hingga (NaN/Infinity ditolak — `float('nan')` lolos JSON Python & merusak `$sum`).
"""
from __future__ import annotations

import math
from typing import Annotated, Any

from pydantic import AfterValidator
from pydantic_core import PydanticCustomError

MAX_KEY = 64
MAX_DEPTH = 8
MAX_NODES = 5_000
MAX_STR = 500_000   # data URI lama (logo/gambar) di dokumen tersimpan ikut digemakan form master


def _err(msg: str) -> PydanticCustomError:
    return PydanticCustomError("free_form", msg)


def check_key(k: Any, *, top: bool = False) -> None:
    if not isinstance(k, str) or not k or len(k) > MAX_KEY:
        raise _err(f"Nama field tidak valid (teks 1–{MAX_KEY} karakter)")
    if k.startswith("$") or "\x00" in k or (top and "." in k):
        raise _err(f"Nama field '{k[:40]}' tidak boleh diawali '$' atau memuat '.'")


def check_value(v: Any, *, depth: int = 0, budget: list | None = None) -> None:
    """Periksa bentuk nilai JSON bersarang (lihat docstring modul)."""
    budget = budget if budget is not None else [MAX_NODES]
    budget[0] -= 1
    if budget[0] < 0:
        raise _err(f"Isi terlalu besar (maks. {MAX_NODES} nilai)")
    if depth > MAX_DEPTH:
        raise _err(f"Isi terlalu dalam (maks. {MAX_DEPTH} tingkat)")
    if isinstance(v, dict):
        for k, x in v.items():
            check_key(k)
            check_value(x, depth=depth + 1, budget=budget)
    elif isinstance(v, (list, tuple)):
        for x in v:
            check_value(x, depth=depth + 1, budget=budget)
    elif isinstance(v, str):
        if len(v) > MAX_STR:
            raise _err(f"Teks terlalu panjang (maks. {MAX_STR} karakter)")
    elif isinstance(v, float) and not math.isfinite(v):
        raise _err("Angka harus hingga (bukan NaN/Infinity)")


def check_top_level(data: dict) -> dict:
    """Kunci tingkat atas (path `$set`) + seluruh nilai; dipanggil validator model ber-`extra="allow"`."""
    budget = [MAX_NODES]
    for k, v in data.items():
        check_key(k, top=True)
        check_value(v, depth=1, budget=budget)
    return data


def _bounded(v: dict) -> dict:
    check_value(v)
    return v


# Objek JSON bebas bentuk yang dibatasi (kunci aman, kedalaman/ukuran terbatas). Isi divalidasi service pemiliknya.
FreeDict = Annotated[dict[str, Any], AfterValidator(_bounded)]
