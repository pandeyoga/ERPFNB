"""Valuasi persediaan — SATU fungsi biaya: rata-rata tertimbang bergerak per (toko, item) (KP-03).

Audit data 2026-12-12: L-15 (E-21, E-22, A2-03, A2-04, B-04), L-16 (E-23, R4-28), L-40 (E-43). Dulu ada ≥ 5 cara menilai
stok (qty × biaya mutasi terakhir di saldo/valuasi/opname, rata-rata semua masuk sepanjang masa di transfer, Σ total_cost
di matrix/Excel, harga ketikan klien di adjustment, rata-rata GR 90 hari di HPP resep) — satu mutasi Rp 0/Rp 1
menjatuhkan nilai item, dan laporan/eksekutif/AI/GL tidak pernah sepakat. Sekarang:

- **Penulis** mutasi stok memanggil `record_movements` (GR, transfer, penyesuaian, opname, retur vendor, saldo awal).
  Fungsi ini mengonversi qty ke satuan dasar item (`_inventory/units.py`), menilai mutasi (jenis `COST_BEARING` = nilai
  dokumen sumber; `AVG_VALUED` = rata-rata berjalan — nilai klien diabaikan), memperbarui saldo biaya
  `inventory_cost_balances` secara atomik (update berversi: `{"id", "version": v}` → `$inc version`, diulang bila kalah
  balapan; di dalam transaksi `core/tx.py` ikut transaksi), lalu menyisipkan mutasi dengan `unit_cost`/`total_cost` server.
- **Pembatalan** mutasi (kompensasi, void retur, rollback impor) lewat `reverse_movements` — saldo dikembalikan tepat
  sebesar nilai yang dulu dicatat.
- **Pembaca** nilai stok: `stock_rows` (Σ qty & Σ total_cost buku besar stok, bisa per tanggal), `unit_cost(s)` (rata-rata
  berjalan untuk menilai keluar), `item_avg_costs` (HPP resep). Karena setiap mutasi keluar dinilai pada rata-rata
  berjalan, Σ total_cost = qty × rata-rata — angka yang sama dengan saldo GL persediaan per transaksi.
- Mutasi `at_past_cost` (selisih opname bulan lalu, M-030) dinilai pada rata-rata per akhir tanggalnya (`_past_value`),
  supaya harga barang yang masuk sesudahnya tidak ikut ke HPP dan nilai stok bulan itu. Akibatnya pada stok sekarang
  dirapikan mutasi `price_fix` (qty 0, hanya nilai; `_price_fix`), bertanggal hari dibukukan.
- `inventory_cost_balances` adalah turunan buku besar mutasi (Σ qty, Σ total_cost) + rata-rata terakhir; `rebuild_balances`
  menghitung ulang dari mutasi (dipanggil migrasi startup `migrate_inventory_ledger`, idempoten) sehingga data yang
  masuk lewat jalur lama/seed tidak membuat saldo biaya menyimpang.
- P3/F4 (ADR-0012): nilai otoritatif = integer sen (`value_sen` saldo, `total_cost_sen`/`total_value_sen` mutasi; cermin
  rupiah ditulis lewat `money.dual`). Keluar dinilai `prorate(value_sen, qty_keluar, qty)`; keluar yang menghabiskan stok
  membawa SELURUH `value_sen` (nilai sisa 0 persis). `avg_cost`/`unit_cost` tetap tarif desimal (ADR-0004; harga per
  gram bisa < 1 sen) — hanya untuk tampilan/estimasi, tidak pernah dijumlahkan. Σ `total_cost_sen` = saldo GL
  persediaan (invarian `inventory_control`, toleransi 0).
"""
from __future__ import annotations

import asyncio
import logging
import random
import uuid
from typing import Iterable, Optional

from decimal import Decimal
from fractions import Fraction

from core.db import get_db
from core.exceptions import ConflictError, ValidationError
from core.money import HALF_UP, MoneyError, cents_to_float, dual, per_unit, prorate, read_cents, \
    require_cents, to_cents
from core.tx import tx_active
from services._money.spec import MARK, MONEY_SPEC, mark
from services._inventory import batches as inv_batches
from services._inventory import movement_types as mt
from services._inventory.units import load_items, to_base
from core.clock import now_iso as _now

logger = logging.getLogger("aurora.inventory.valuation")

BAL = "inventory_cost_balances"
MOV = "inventory_movements"
EPS = 1e-6
_MAX_RETRY = 60
# Nilai mutasi: total_cost_sen (bertanda, integer sen). Data lama tanpa total_cost diisi `migrate_inventory_ledger`
# (qty × unit_cost) lalu di-backfill ke sen SEBELUM saldo dihitung ulang — pembaca hanya menjumlahkan sen.
VALUE_SEN = "$total_cost_sen"


def balance_id(outlet_id: Optional[str], item_id: Optional[str]) -> str:
    return f"{outlet_id}:{item_id}"


def _f(v) -> float:
    try:
        return float(v or 0)
    except (TypeError, ValueError):
        return 0.0


def _frac(v) -> Fraction:
    """Angka (qty / tarif per satuan) → pecahan eksak menurut makna desimalnya (repr float terpendek)."""
    return Fraction(Decimal(repr(_f(v))))


def amount_sen(qty, rate) -> int:
    """Nominal baris = qty × tarif rupiah per satuan (desimal, boleh < 1 sen), dibulatkan SEKALI ke sen (HALF_UP).
    Total dokumen = Σ nominal baris (tidak dibulatkan ulang)."""
    return to_cents(_frac(qty) * _frac(rate), rounding=HALF_UP)


def rate_of(value_sen: int, qty) -> float:
    """Tarif rupiah per satuan (6 desimal) dari nilai sen & qty — tampilan/estimasi, bukan nilai yang dijumlahkan."""
    return float(per_unit(value_sen, _frac(qty))) if abs(_f(qty)) > EPS else 0.0


# ───────────────────────────── saldo biaya (atomik) ─────────────────────────────

async def _ledger_totals(db, outlet_id: str, item_id: str) -> tuple[float, int, float]:
    """(Σ qty, Σ nilai sen, biaya masuk terakhir) dari buku besar mutasi — dasar saldo biaya yang belum ada."""
    rows = await db.inventory_movements.aggregate([
        {"$match": {"deleted_at": None, "outlet_id": outlet_id, "item_id": item_id}},
        {"$group": {"_id": None, "q": {"$sum": "$qty"}, "v": {"$sum": VALUE_SEN}}},
    ]).to_list(1)
    q, v = (_f(rows[0]["q"]), int(rows[0]["v"] or 0)) if rows else (0.0, 0)
    last_in = 0.0
    async for m in db.inventory_movements.find(
            {"deleted_at": None, "outlet_id": outlet_id, "item_id": item_id, "qty": {"$gt": 0}},
            {"_id": 0, "unit_cost": 1}).sort([("movement_date", -1), ("created_at", -1)]).limit(1):
        last_in = _f(m.get("unit_cost"))
    return round(q, 6), v, last_in


async def _ensure_balance(db, outlet_id: str, item_id: str) -> dict:
    key = balance_id(outlet_id, item_id)
    doc = await db[BAL].find_one({"id": key})
    if doc:
        return doc
    q, v, last_in = await _ledger_totals(db, outlet_id, item_id)
    avg = rate_of(v, q) if q > EPS else last_in
    await db[BAL].update_one({"id": key}, {"$setOnInsert": {
        "id": key, "outlet_id": outlet_id, "item_id": item_id, "qty": q, **dual("value", v), "avg_cost": round(avg, 6),
        "version": 0, "created_at": _now(), "updated_at": _now(), "deleted_at": None, **mark(BAL)}}, upsert=True)
    return await db[BAL].find_one({"id": key})


def _value_out(qty: float, q0: float, v0: int, a0: float) -> int:
    """Nilai mutasi yang dinilai rata-rata berjalan (sen, bertanda): sebanding nilai di tangan; keluar yang menghabiskan
    stok membawa seluruh nilai (sisa 0 persis); stok ≤ 0 → qty × rata-rata terakhir."""
    if q0 > EPS:
        if qty < 0 and -qty >= q0 - EPS:
            return -v0
        return prorate(v0, _frac(qty), _frac(q0))
    return amount_sen(qty, a0)


async def _past_positions(db, movs: Iterable[dict]) -> dict[tuple, dict]:
    """{(toko, item, tanggal): {"q", "v", "rates"}} per akhir tanggal mutasi `at_past_cost`; `rates` = harga barang yang
    masuk sesudahnya."""
    want: dict[tuple, set] = {}
    for m in movs:
        if m.get("at_past_cost"):
            want.setdefault((m["outlet_id"], m["movement_date"]), set()).add(m.get("item_id"))
    out: dict[tuple, dict] = {}
    for (outlet_id, day), items in want.items():
        base = {"deleted_at": None, "outlet_id": outlet_id, "item_id": {"$in": sorted(items)}}
        async for r in db[MOV].aggregate([
                {"$match": {**base, "movement_date": {"$lte": day + "\uffff"}}},
                {"$group": {"_id": "$item_id", "q": {"$sum": "$qty"}, "v": {"$sum": VALUE_SEN}}}]):
            out[(outlet_id, r["_id"], day)] = {"q": round(_f(r["q"]), 6), "v": int(r["v"] or 0), "rates": []}
        async for r in db[MOV].aggregate([
                {"$match": {**base, "movement_date": {"$gt": day + "\uffff"}, "qty": {"$gt": 0}}},
                {"$group": {"_id": "$item_id", "lo": {"$min": "$unit_cost"}, "hi": {"$max": "$unit_cost"}}}]):
            if (outlet_id, r["_id"], day) in out:
                out[(outlet_id, r["_id"], day)]["rates"] = [_f(r["lo"]), _f(r["hi"])]
    return out


def _past_value(past: Optional[dict], qty: float) -> Optional[int]:
    """Nilai mutasi pada rata-rata per akhir tanggalnya; stok per tanggal itu habis → seluruh nilainya. None = pakai rata-rata
    berjalan: waktu itu belum ada stok, atau stoknya belum berharga."""
    if not past or past["q"] <= EPS or (past["v"] <= 0 and past["q"] + qty > EPS):
        return None
    return _value_out(qty, past["q"], past["v"], 0.0)


def _price_fix(q0: float, v0: int, past: Optional[dict]) -> int:
    """Koreksi nilai (sen) stok sekarang sesudah mutasi `at_past_cost`: 0 bila harganya masih di antara harga per tanggal itu
    dan harga barang yang masuk sesudahnya. Di luar itu ada barang yang telanjur keluar dengan harga campuran, jadi nilainya
    dikembalikan ke rentang itu (stok sekarang habis → seluruh nilai sisa)."""
    if not past:
        return 0
    if q0 <= EPS:
        return -v0
    rates = [*([rate_of(past["v"], past["q"])] if past["q"] > EPS and past["v"] > 0 else []), *past["rates"]]
    if not rates or min(rates) * 0.999 <= rate_of(v0, q0) <= max(rates) * 1.001:
        return 0
    return amount_sen(q0, min(max(rate_of(v0, q0), min(rates)), max(rates))) - v0


def _price(qty: float, q0: float, v0: int, a0: float, past: Optional[dict]) -> tuple[float, int]:
    """(tarif per satuan, nilai sen bertanda) mutasi yang dinilai server, dari saldo (q0, v0, a0) saat ini."""
    dv = _past_value(past, qty)
    if dv is not None:
        return rate_of(abs(dv), abs(qty)), dv
    return (rate_of(v0, q0) if q0 > EPS else a0), _value_out(qty, q0, v0, a0)


def _advance(past: Optional[dict], qty: float, dv: int) -> None:
    """Mutasi berikutnya di panggilan yang sama melihat posisi sesudah mutasi ini."""
    if past:
        past.update({"q": round(past["q"] + qty, 6), "v": past["v"] + dv})


async def quote(movs: Iterable[dict]) -> list[int]:
    """Nilai (sen, bertanda) yang akan dicatat `record_movements` untuk mutasi yang dinilai server, berurutan, dalam satuan
    dasar. Tidak mencatat mutasi; dasar pratinjau dan batas pengesahan opname."""
    db = get_db()
    movs = list(movs)
    past = await _past_positions(db, movs)
    bal: dict[tuple, list] = {}
    out = []
    for m in movs:
        key, qty = (m["outlet_id"], m["item_id"]), _f(m["qty"])
        if key not in bal:
            doc = await _ensure_balance(db, *key)
            bal[key] = [_f(doc.get("qty")), read_cents(doc, "value"), _f(doc.get("avg_cost"))]
        q0, v0, a0 = bal[key]
        pos = past.get((*key, m.get("price_fix") or m["movement_date"])) if m.get("at_past_cost") or m.get("price_fix") else None
        dv = _price_fix(q0, v0, pos) if m.get("price_fix") else _price(qty, q0, v0, a0, pos)[1]
        if m.get("at_past_cost"):
            _advance(pos, qty, dv)
        q1 = round(q0 + qty, 6)
        bal[key] = [q1, v0 + dv, rate_of(v0 + dv, q1) if q1 > EPS else a0]
        out.append(dv)
    return out


async def _apply(db, outlet_id: str, item_id: str, qty: float, *, total_sen: Optional[int] = None,
                 past: Optional[dict] = None, price_fix: bool = False) -> tuple[float, int]:
    """Terapkan satu mutasi ke saldo biaya; kembalikan (biaya per satuan, nilai bertanda dalam sen) yang dicatat.

    `total_sen` diisi = nilai dari dokumen sumber (jenis COST_BEARING atau pembalikan tepat). Kosong = dinilai pada
    rata-rata berjalan (`_value_out`; keluar habis → seluruh nilai sisa ikut keluar, tanpa sisa pembulatan), atau rata-rata
    per akhir tanggalnya bila `past` diisi (`_past_value`). `price_fix` = qty 0, hanya nilainya yang berubah (`_price_fix`).
    Update berversi: kalah balapan → baca ulang & hitung ulang (bukan menimpa hasil transaksi lain)."""
    key = balance_id(outlet_id, item_id)
    for attempt in range(_MAX_RETRY):
        doc = await _ensure_balance(db, outlet_id, item_id)
        q0, a0, ver = _f(doc.get("qty")), _f(doc.get("avg_cost")), int(doc.get("version") or 0)
        v0 = read_cents(doc, "value")
        if total_sen is not None:
            dv = require_cents(total_sen, "total_cost_sen")
            uc = rate_of(abs(dv), abs(qty))
        elif price_fix:
            uc, dv = 0.0, _price_fix(q0, v0, past)
        else:
            uc, dv = _price(qty, q0, v0, a0, past)
        q1, v1 = round(q0 + qty, 6), v0 + dv
        if q1 > EPS:
            a1 = rate_of(v1, q1)
        elif total_sen is not None and qty > 0:
            a1 = uc
        else:
            a1 = a0
        res = await db[BAL].update_one(
            {"id": key, "version": ver},
            {"$set": {"qty": q1, **dual("value", v1), "avg_cost": round(a1, 6), "updated_at": _now(), **mark(BAL)},
             "$inc": {"version": 1}})
        if res.modified_count:
            return round(uc, 6), dv
        if not tx_active():
            await asyncio.sleep(random.uniform(0, 0.002 * (attempt + 1)))
    raise ConflictError("Saldo stok sedang diubah transaksi lain — coba lagi")


# ───────────────────────────── penulis mutasi ─────────────────────────────

async def record_movements(movs: Iterable[dict]) -> list[dict]:
    """Nilai, konversi ke satuan dasar, perbarui saldo biaya, lalu sisipkan mutasi stok. Satu-satunya jalur tulis.

    Tiap mutasi minimal: `item_id`, `outlet_id`, `movement_date`, `movement_type` (konstanta `movement_types`), `qty`
    (bertanda, dalam `unit` — kosong = satuan dasar). Jenis COST_BEARING wajib membawa nilai: `total_cost_sen` (integer
    sen, diutamakan), `total_cost` (rupiah, dibulatkan HALF_UP ke sen) atau `unit_cost` per `unit` (× qty, dibulatkan
    sekali). Jenis lain: `unit_cost`/`total_cost`/`total_cost_sen` dari pemanggil DIABAIKAN (dinilai rata-rata berjalan).
    Mengembalikan dokumen mutasi yang tersimpan (tanpa `_id`). Qty 0 dilewati.
    Item terlacak batch/kedaluwarsa (ADR-0013, L-48): `batches.apply_movement` menambah/mengambil (FEFO) qty batch di
    transaksi yang sama; spesifikasi opsional `batch_no`/`expiry_date`/`batch_id`/`batches` (dibawa transfer); alokasi
    tersimpan di mutasi (`batches`).
    Galat di tengah (mode tanpa transaksi) → saldo biaya & batch yang sudah diubah dikembalikan; di dalam transaksi →
    abort."""
    db = get_db()
    movs = [dict(m) for m in movs]
    items = await load_items(m.get("item_id") for m in movs)
    past = await _past_positions(db, movs)
    out: list[dict] = []
    applied: list[tuple[str, str, float, int]] = []
    applied_batches: list[dict] = []
    try:
        for m in movs:
            try:
                kind = mt.normalize(m.get("movement_type"))
            except ValueError as e:
                raise ValidationError(str(e), field="movement_type") from e
            qty_in = _f(m.get("qty"))
            fix = m.pop("price_fix", None)      # tanggal lampau yang stoknya habis: mutasi tanpa qty, hanya koreksi nilai
            if abs(qty_in) <= EPS and not fix:
                continue
            if (kind in mt.INBOUND and qty_in < 0) or (kind in mt.OUTBOUND and qty_in > 0):
                raise ValidationError(f"Arah qty tidak sesuai jenis mutasi {kind}", field="qty")
            if not m.get("outlet_id"):
                raise ValidationError("Toko mutasi stok wajib diisi", field="outlet_id")
            item = items.get(m.get("item_id"))
            unit_in = m.get("unit") or None
            qty, factor, base = to_base(item, qty_in, unit_in)
            if unit_in and base and (abs(factor - 1) > 1e-12 or unit_in != base):
                m.update({"qty_input": qty_in, "unit_input": unit_in, "unit_factor": factor})
            if kind in mt.COST_BEARING:
                tc = _source_sen(m, qty_in)
                uc, dv = await _apply(db, m["outlet_id"], m.get("item_id"), qty,
                                      total_sen=abs(tc) * (1 if qty > 0 else -1))
            else:
                for k in ("unit_cost", "total_cost", "total_cost_sen"):
                    m.pop(k, None)
                pos = past.get((m["outlet_id"], m.get("item_id"), fix or m.get("movement_date"))) \
                    if m.pop("at_past_cost", None) or fix else None
                uc, dv = await _apply(db, m["outlet_id"], m.get("item_id"), qty, past=pos, price_fix=bool(fix))
                if fix and not dv:
                    continue
                _advance(None if fix else pos, qty, dv)
            applied.append((m["outlet_id"], m.get("item_id"), qty, dv))
            allocs = await inv_batches.apply_movement(m, item, qty, kind)
            if allocs:
                m["batches"] = allocs
                applied_batches.extend(allocs)
            else:
                m.pop("batches", None)
            now = _now()
            # nilai resmi = total_cost_sen bertanda; total_value (nilai absolut, dibaca pembaca lama) diturunkan darinya,
            # bukan dari klien
            m.update({"movement_type": kind, "qty": qty, "unit": base or unit_in, "unit_cost": round(uc, 4),
                      **dual("total_cost", dv), **dual("total_value", abs(dv)), **mark(MOV)})
            m.setdefault("id", str(uuid.uuid4()))
            m.setdefault("created_at", now)
            m.setdefault("updated_at", now)
            m.setdefault("deleted_at", None)
            out.append(m)
        if out:
            await db.inventory_movements.insert_many([dict(m) for m in out])
    except BaseException:
        if not tx_active():
            if applied_batches:
                await inv_batches.undo_allocations(reversed(applied_batches))
            for outlet_id, item_id, q, dv in reversed(applied):
                try:
                    await _apply(db, outlet_id, item_id, -q, total_sen=-dv)
                except Exception:  # noqa: BLE001 — rebuild_balances memulihkan dari buku besar mutasi
                    logger.exception("kompensasi saldo biaya gagal %s:%s", outlet_id, item_id)
        raise
    for m in out:
        m.pop("_id", None)
    return out


def _source_sen(m: dict, qty_in: float) -> int:
    """Nilai dokumen sumber mutasi COST_BEARING dalam sen (besaran; tanda mengikuti qty)."""
    if m.get("total_cost_sen") is not None:
        return require_cents(m["total_cost_sen"], "total_cost_sen")
    if m.get("total_cost") is not None:
        return to_cents(_frac(m["total_cost"]), rounding=HALF_UP)
    return amount_sen(abs(qty_in), m.get("unit_cost"))


async def reverse_movements(*, ids: Optional[list[str]] = None, ref_type: Optional[str] = None,
                            ref_id: Optional[str] = None, hard: bool = False) -> int:
    """Batalkan mutasi (soft-delete; `hard=True` untuk kompensasi tulisan yang gagal) dan kembalikan saldo biaya tepat
    sebesar nilai yang dulu dicatat. Mengembalikan jumlah mutasi yang dibatalkan."""
    if not ids and not (ref_type and ref_id):
        return 0
    db = get_db()
    q: dict = {"deleted_at": None}
    if ids:
        q["id"] = {"$in": list(ids)}
    if ref_type and ref_id:
        q.update({"ref_type": ref_type, "ref_id": ref_id})
    docs = await db.inventory_movements.find(q, {"_id": 0}).to_list(None)
    reversed_batches: dict[str, list[dict]] = {}
    for d in docs:
        if d.get("outlet_id") and (abs(_f(d.get("qty"))) > EPS or read_cents(d, "total_cost", default=0)):
            dv = read_cents(d, "total_cost", default=None)
            if dv is None:
                dv = amount_sen(d.get("qty"), d.get("unit_cost"))
            await _apply(db, d["outlet_id"], d.get("item_id"), -_f(d.get("qty")), total_sen=-dv)
        if d.get("batches"):  # ADR-0013: batch yang sama dikembalikan
            reversed_batches[d["id"]] = await inv_batches.reverse_movement(d)
    got = [d["id"] for d in docs]
    if got:
        if hard:
            await db.inventory_movements.delete_many({"id": {"$in": got}})
        else:
            await db.inventory_movements.update_many({"id": {"$in": got}, "deleted_at": None},
                                                     {"$set": {"deleted_at": _now(), "updated_at": _now()}})
            for mid, rb in reversed_batches.items():
                await db.inventory_movements.update_one({"id": mid}, {"$set": {"batches_reversed": rb}})
    return len(got)


async def link_journal(movement_ids: Iterable[str], journal_entry_id: Optional[str]) -> None:
    """Tandai mutasi dengan jurnal yang membukukannya (rekonsiliasi stok vs GL menghitung mutasi tanpa jurnal).
    Dipanggil di dalam `_write` yang sama dengan posting jurnal."""
    ids = [i for i in movement_ids if i]
    if not (ids and journal_entry_id):
        return
    try:
        await get_db().inventory_movements.update_many({"id": {"$in": ids}},
                                                       {"$set": {"journal_entry_id": journal_entry_id}})
    except Exception:  # noqa: BLE001 — penanda informatif; di dalam transaksi galat tetap membatalkan semuanya
        if tx_active():
            raise
        logger.exception("gagal menandai jurnal %s pada mutasi stok", journal_entry_id)


# ───────────────────────────── pembaca nilai ─────────────────────────────

async def unit_cost(outlet_id: str, item_id: str) -> float:
    """Biaya rata-rata tertimbang berjalan per satuan dasar (dipakai menilai keluar & estimasi dokumen)."""
    doc = await _ensure_balance(get_db(), outlet_id, item_id)
    q = _f(doc.get("qty"))
    return rate_of(read_cents(doc, "value"), q) if q > EPS else round(_f(doc.get("avg_cost")), 6)


async def stock_rows(*, outlet_id: Optional[str] = None, outlet_ids: Optional[list[str]] = None,
                     item_id: Optional[str] = None, item_ids: Optional[list[str]] = None,
                     as_of: Optional[str] = None) -> list[dict]:
    """Posisi stok per (item, toko): qty (satuan dasar), nilai (Σ total_cost_sen → `value_sen`; `value` = cermin
    rupiah), biaya rata-rata, tanggal mutasi terakhir. `as_of` (YYYY-MM-DD) = posisi per akhir tanggal itu. SATU sumber
    nilai persediaan untuk saldo, valuasi, matrix, Excel, eksekutif, rekonsiliasi stok vs GL."""
    db = get_db()
    match: dict = {"deleted_at": None}
    if outlet_id:
        match["outlet_id"] = outlet_id
    elif outlet_ids is not None:
        match["outlet_id"] = {"$in": list(outlet_ids)}
    if item_id:
        match["item_id"] = item_id
    elif item_ids is not None:
        match["item_id"] = {"$in": list(item_ids)}
    if as_of:
        match["movement_date"] = {"$lte": as_of if len(as_of) > 10 else as_of + "￿"}
    rows = []
    async for r in db.inventory_movements.aggregate([
        {"$match": match},
        {"$group": {"_id": {"item_id": "$item_id", "outlet_id": "$outlet_id"}, "qty": {"$sum": "$qty"},
                    "value": {"$sum": VALUE_SEN}, "last_movement_at": {"$max": "$movement_date"}}},
    ]):
        q, v = round(_f(r.get("qty")), 6), int(r.get("value") or 0)
        rows.append({"item_id": r["_id"].get("item_id"), "outlet_id": r["_id"].get("outlet_id"), "qty": q,
                     "value": cents_to_float(v), "value_sen": v,
                     "avg_cost": round(rate_of(v, q), 4) if q > EPS else None,
                     "last_movement_at": r.get("last_movement_at")})
    need = [balance_id(r["outlet_id"], r["item_id"]) for r in rows if r["avg_cost"] is None]
    if need:
        last = {b["id"]: _f(b.get("avg_cost")) async for b in db[BAL].find({"id": {"$in": need}}, {"_id": 0, "id": 1, "avg_cost": 1})}
        for r in rows:
            if r["avg_cost"] is None:
                r["avg_cost"] = round(last.get(balance_id(r["outlet_id"], r["item_id"]), 0.0), 4)
    rows.sort(key=lambda r: (str(r["item_id"]), str(r["outlet_id"])))
    return rows


async def item_avg_costs(item_ids: Iterable[str], *, outlet_ids: Optional[list[str]] = None) -> dict[str, dict]:
    """Biaya rata-rata tertimbang per item (lintas toko yang diminta) per satuan dasar — untuk HPP resep.
    {item_id: {"cost", "qty", "unit"}}; item tanpa riwayat stok tidak dikembalikan."""
    ids = sorted({i for i in item_ids if i})
    if not ids:
        return {}
    db = get_db()
    q: dict = {"item_id": {"$in": ids}}
    if outlet_ids is not None:
        q["outlet_id"] = {"$in": list(outlet_ids)}
    acc: dict[str, dict] = {}
    async for b in db[BAL].find(q, {"_id": 0}):
        a = acc.setdefault(b["item_id"], {"qty": 0.0, "value": 0, "last": 0.0, "at": ""})
        qty = _f(b.get("qty"))
        if qty > EPS:
            a["qty"] += qty
            a["value"] += read_cents(b, "value")
        if _f(b.get("avg_cost")) > 0 and str(b.get("updated_at") or "") >= a["at"]:
            a["last"], a["at"] = _f(b.get("avg_cost")), str(b.get("updated_at") or "")
    units = await load_items(acc)
    out = {}
    for iid, a in acc.items():
        cost = rate_of(a["value"], a["qty"]) if a["qty"] > EPS else a["last"]
        if cost > 0:
            out[iid] = {"cost": round(cost, 4), "qty": round(a["qty"], 6),
                        "unit": (units.get(iid) or {}).get("unit_default")}
    return out


async def has_stock_activity(item_id: str) -> bool:
    """Item pernah bermutasi (mutasi aktif) — dasar RESTRICT hapus item & kunci satuan dasar (L-34 / A2-15)."""
    return bool(await get_db().inventory_movements.find_one({"item_id": item_id, "deleted_at": None}, {"_id": 1}))


async def value_by_outlet_type(*, until: str) -> dict[str, dict[str, float]]:
    """{outlet_id: {movement_type: Σ nilai rupiah}} sampai tanggal — rincian rekonsiliasi stok vs GL."""
    out: dict[str, dict[str, float]] = {}
    async for m in get_db().inventory_movements.aggregate([
            {"$match": {"deleted_at": None, "movement_date": {"$lte": until + "￿"}}},
            {"$group": {"_id": {"o": "$outlet_id", "t": "$movement_type"}, "v": {"$sum": VALUE_SEN}}}]):
        out.setdefault(m["_id"].get("o"), {})[m["_id"].get("t")] = cents_to_float(int(m.get("v") or 0))
    return out


async def total_value_sen() -> int:
    """Σ nilai seluruh mutasi aktif (integer sen) = nilai buku persediaan semua toko — sisi subledger invarian
    `inventory_control` (GL persediaan harus sama persis)."""
    rows = await get_db().inventory_movements.aggregate([
        {"$match": {"deleted_at": None}}, {"$group": {"_id": None, "v": {"$sum": VALUE_SEN}}}]).to_list(1)
    return int(rows[0]["v"] or 0) if rows else 0


# ───────────────────────────── migrasi & pemulihan ─────────────────────────────

async def rebuild_balances(*, outlet_ids: Optional[list[str]] = None, item_ids: Optional[list[str]] = None) -> dict:
    """Hitung ulang saldo biaya dari buku besar mutasi (idempoten). Rata-rata saat qty ≤ 0 = rata-rata tersimpan,
    atau biaya masuk terakhir."""
    db = get_db()
    match: dict = {"deleted_at": None}
    if outlet_ids is not None:
        match["outlet_id"] = {"$in": list(outlet_ids)}
    if item_ids is not None:
        match["item_id"] = {"$in": list(item_ids)}
    created = updated = 0
    seen: set[str] = set()
    async for r in db.inventory_movements.aggregate([
            {"$match": match},
            {"$group": {"_id": {"o": "$outlet_id", "i": "$item_id"}, "q": {"$sum": "$qty"}, "v": {"$sum": VALUE_SEN}}}]):
        o, i = r["_id"].get("o"), r["_id"].get("i")
        if not o:
            continue
        key = balance_id(o, i)
        seen.add(key)
        q, v = round(_f(r.get("q")), 6), int(r.get("v") or 0)
        cur = await db[BAL].find_one({"id": key})
        if cur is None:
            await _ensure_balance(db, o, i)
            created += 1
            continue
        if abs(_f(cur.get("qty")) - q) <= EPS and cur.get("value_sen") == v:
            continue
        avg = rate_of(v, q) if q > EPS else _f(cur.get("avg_cost"))
        await db[BAL].update_one({"id": key}, {"$set": {"qty": q, **dual("value", v), "avg_cost": round(avg, 6),
                                                         "updated_at": _now(), **mark(BAL)}, "$inc": {"version": 1}})
        updated += 1
    # saldo biaya tanpa mutasi aktif (mis. semua mutasi dibatalkan di luar modul ini) → nol
    stale_q: dict = {"id": {"$nin": list(seen)}, "$or": [{"qty": {"$ne": 0}}, {"value_sen": {"$ne": 0}}]}
    if outlet_ids is not None:
        stale_q["outlet_id"] = {"$in": list(outlet_ids)}
    if item_ids is not None:
        stale_q["item_id"] = {"$in": list(item_ids)}
    zeroed = (await db[BAL].update_many(stale_q, {"$set": {"qty": 0.0, **dual("value", 0), "updated_at": _now(),
                                                           **mark(BAL)}, "$inc": {"version": 1}})).modified_count
    return {"created": created, "updated": updated, "zeroed": zeroed}


async def migrate_inventory_ledger() -> dict:
    """Migrasi startup idempoten (L-40 / L-15 / L-35): kosakata movement_type lama → kanonis (nilai lama disimpan di
    `movement_type_legacy`, `wastage` → adjustment beralasan waste), `total_cost` bertanda untuk mutasi lama yang hanya
    punya `total_value`/`unit_cost`, transfer `sent` → `in_transit`, lalu saldo biaya dihitung ulang dari mutasi.
    Nilai historis TIDAK dinilai ulang (sudah dijurnal) — selisih lama diukur `scripts/audit_impact.py` E-21."""
    db = get_db()
    types = 0
    for legacy, (canon, reason) in mt.LEGACY_MAP.items():
        res = await db.inventory_movements.update_many(
            {"movement_type": legacy}, {"$set": {"movement_type": canon, "movement_type_legacy": legacy}})
        types += res.modified_count
        if reason:
            await db.inventory_movements.update_many(
                {"movement_type": canon, "movement_type_legacy": legacy, "reason": {"$exists": False}},
                {"$set": {"reason": reason}})
    filled = 0
    # money-ok: migrasi boot SEBELUM backfill `money_sen.*` (server.lifespan) — mendeteksi mutasi lama yang sama sekali
    # tanpa field `total_cost` (pra-P1-3); filter `total_cost_sen` akan ikut menimpa total_cost lama yang belum di-backfill
    async for m in db.inventory_movements.find({"total_cost": {"$exists": False}},
                                               {"_id": 0, "id": 1, "qty": 1, "unit_cost": 1, "total_value": 1,
                                                "total_value_sen": 1}):
        q = _f(m.get("qty"))
        tc = _legacy_value_sen(m)
        # tanpa tanda versi: backfill sen di bawah memverifikasi & menandai dokumen lama
        await db.inventory_movements.update_one(  # money-ok: CAS idempoten pasangan filter di atas (dokumen pra-P1-3)
            {"id": m["id"], "total_cost": {"$exists": False}},
            {"$set": dual("total_cost", abs(tc) * (1 if q >= 0 else -1))})
        filled += 1
    transit = (await db.transfers.update_many({"status": "sent"}, {"$set": {"status": "in_transit"}})).modified_count
    await _backfill_sen(db)
    bal = await rebuild_balances()
    res = {"movement_type_normalized": types, "total_cost_filled": filled, "transfers_in_transit": transit, **bal}
    if types or filled or transit or bal["updated"] or bal["zeroed"]:
        logger.info("inventory ledger migration: %s", res)
    return res


def _legacy_value_sen(m: dict) -> int:
    """Nilai mutasi lama tanpa total_cost: |total_value| bila terbaca, selain itu qty × unit_cost. P4 / G19 (ADR-0015):
    `total_value_sen` bila ada (cermin tersimpan bisa basi), selain itu cermin lama (`read_cents`)."""
    try:
        tv = read_cents(m, "total_value", default=None)
    except MoneyError:
        tv = None
    return tv if tv is not None else amount_sen(m.get("qty"), m.get("unit_cost"))


async def _backfill_sen(db) -> None:
    """ADR-0012: mutasi & saldo biaya lama → `*_sen` SEBELUM `rebuild_balances` menjumlahkan sen (migrasi ini berjalan
    sebelum `money_sen.*` di `server.lifespan`). Dilewati bila semua dokumen sudah bertanda; galat data → startup
    berhenti di `money_sen.*` dengan pesan yang sama."""
    from services._money.migrate import backfill
    for coll in (MOV, BAL):
        spec = MONEY_SPEC[coll]
        if await db[coll].find_one({MARK: {"$ne": spec.version}}, {"_id": 1}):
            await backfill(coll, spec)
