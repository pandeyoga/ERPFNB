"""Batch & tanggal kedaluwarsa persediaan — sub-buku QTY per (toko, item, batch) dengan alokasi FEFO (ADR-0013).

Audit data 2026-12-12: L-48 / P2-6 (A2-19, E-50) — item, GR dan mutasi tidak punya nomor batch/kedaluwarsa, sehingga
recall per batch (PP 86/2019) mustahil dan barang kedaluwarsa tidak terlihat. Keputusan pemilik KP-10: batch + tanggal
kedaluwarsa (tanpa halal).

- Pelacakan opsional per item: `items.track_batch` (nomor batch wajib saat GR) / `items.track_expiry` (tanggal
  kedaluwarsa wajib saat GR). Item tidak terlacak → modul ini tidak menyentuh apa pun (alur lama tidak berubah).
- `inventory_batches`: satu dokumen per (toko, item, `batch_key` = NOMOR|YYYY-MM-DD) dengan `qty_remaining` (satuan
  dasar, ≥ 0). TANPA biaya: nilai tetap rata-rata bergerak per (toko, item) di `valuation.py` (ADR-0004).
- Penulis HANYA `valuation.record_movements` (→ `apply_movement`) dan `valuation.reverse_movements`
  (→ `reverse_movement`), di dalam transaksi yang sama dengan mutasi. Alokasi tersimpan di mutasi (`batches`:
  [{batch_id, batch_no, expiry_date, qty bertanda}]) — dasar pembalikan & penelusuran.
- Keluar: FEFO (kedaluwarsa terdekat, lalu tanggal masuk; tanpa tanggal paling akhir) dengan `$inc` bersyarat
  `qty_remaining ≥ ambil` — tidak pernah negatif; kalah balapan → baca ulang. Kurang → 400 `BATCH_STOCK_SHORT`.
  Mutasi yang menunjuk batch (`batch_id`, atau `batch_no` [+ `expiry_date`]) hanya diambil dari batch itu.
- Masuk tanpa batch (saldo awal impor, kelebihan opname/penyesuaian, transfer lama) → batch tanpa nomor/tanggal.
  Transfer: alokasi kirim dibawa ke tujuan (`carry_spec`); susut di jalan dibebankan ke batch terakhir.
- `sync_item` menyelaraskan Σ batch = stok buku (dipanggil saat pelacakan dinyalakan & job harian).
- Job harian `inventory_batch_expiry` (`run_expiry_job`): tandai `expired` (klaim atomik), peringatan hampir
  kedaluwarsa/kedaluwarsa per toko lewat outbox `notification.push`.
"""
from __future__ import annotations

import logging
import uuid
from datetime import date, timedelta
from typing import Iterable, Optional

from pymongo import ReturnDocument
from pymongo.errors import DuplicateKeyError

from core.db import get_db
from core.exceptions import ConflictError, ValidationError
from core.tx import tx_active
from core.clock import now_iso as _now
from utils.rupiah import angka

logger = logging.getLogger("aurora.inventory.batches")

COLL = "inventory_batches"
EPS = 1e-6
NO_EXPIRY = "9999-12-31"          # kunci urut FEFO untuk batch tanpa tanggal kedaluwarsa (diambil paling akhir)
BATCH_NO_MAX = 100
WARN_DAYS_SETTING = "BATCH_EXPIRY_WARN_DAYS"
WARN_DAYS_DEFAULT = 7
SHORT_CODE = "BATCH_STOCK_SHORT"
LINE_FIELDS = ("batch_id", "batch_no", "expiry_date")
_ROUNDS = 25
_FEFO = [("expiry_sort", 1), ("first_in_date", 1), ("created_at", 1)]


def _today() -> str:
    from core.clock import today_str
    return today_str()


def _f(v) -> float:
    try:
        return float(v or 0)
    except (TypeError, ValueError):
        return 0.0


# ───────────────────────────── kosakata & normalisasi ─────────────────────────────

def is_tracked(item: Optional[dict]) -> bool:
    """Item dilacak per batch/kedaluwarsa (salah satu flag menyala)."""
    return bool(item) and bool(item.get("track_batch") or item.get("track_expiry"))


def norm_batch_no(v) -> Optional[str]:
    if v is None or (isinstance(v, str) and not v.strip()):
        return None
    if isinstance(v, bool) or not isinstance(v, (str, int)):
        raise ValidationError("Nomor batch harus teks", field="batch_no")
    s = " ".join(str(v).split())
    if len(s) > BATCH_NO_MAX:
        raise ValidationError(f"Nomor batch maksimal {BATCH_NO_MAX} karakter", field="batch_no")
    return s


def norm_expiry(v) -> Optional[str]:
    if v is None or (isinstance(v, str) and not v.strip()):
        return None
    s = v.strip() if isinstance(v, str) else ""
    try:
        if len(s) != 10:
            raise ValueError
        date.fromisoformat(s)
    except ValueError:
        raise ValidationError("Tanggal kedaluwarsa harus berformat YYYY-MM-DD", field="expiry_date")
    return s


def norm_batch_id(v) -> Optional[str]:
    """Id batch dari baris dokumen/klien: teks pendek (objek/operator Mongo ditolak — S-22)."""
    if v is None or (isinstance(v, str) and not v.strip()):
        return None
    if not isinstance(v, str) or len(v.strip()) > 100:
        raise ValidationError("batch_id harus teks id batch", field="batch_id")
    return v.strip()


def batch_key(batch_no: Optional[str], expiry: Optional[str]) -> str:
    return f"{(batch_no or '').upper()}|{expiry or ''}"


def line_fields(ln: dict) -> dict:
    """Field batch baris dokumen → spesifikasi mutasi `record_movements` (kosong = FEFO / batch tanpa nomor). Nilai
    dinormalisasi & divalidasi tipenya (baris penyesuaian berasal dari body mentah)."""
    out = {"batch_id": norm_batch_id(ln.get("batch_id")), "batch_no": norm_batch_no(ln.get("batch_no")),
           "expiry_date": norm_expiry(ln.get("expiry_date"))}
    return {k: v for k, v in out.items() if v}


def gr_line_fields(ln: dict) -> dict:
    """Field batch baris GR (dinormalisasi; format salah → 400). Disimpan di baris GR & diteruskan ke mutasi terima."""
    out = {}
    bno, exp = norm_batch_no(ln.get("batch_no")), norm_expiry(ln.get("expiry_date"))
    if bno:
        out["batch_no"] = bno
    if exp:
        out["expiry_date"] = exp
    return out


def carry_spec(allocs: Optional[list[dict]], qty: float, *, skip: float = 0) -> dict:
    """Alokasi mutasi keluar (transfer kirim) → spesifikasi masuk `{"batches": [...]}` untuk `qty` (≤ qty kirim, satuan
    dasar). Batch diisi berurutan sesuai urutan FEFO kirim; kekurangan (susut di jalan) dibebankan ke batch terakhir. `skip` = qty di depan yang sudah
    diterima lebih dulu (barang kurang yang belakangan ketemu, M-197)."""
    out, left, past = [], float(qty or 0), float(skip or 0)
    for a in allocs or []:
        have = abs(_f(a.get("qty")))
        used = min(have, past)
        past -= used
        q = round(min(have - used, left), 6)
        if q > EPS:
            out.append({"batch_no": a.get("batch_no"), "expiry_date": a.get("expiry_date"), "qty": q})
            left -= q
    return {"batches": out} if out else {}


async def _items(item_ids: Iterable[str]) -> dict[str, dict]:
    from services._inventory.units import load_items
    return await load_items(item_ids)


async def validate_receipt_lines(lines: list[dict], *, receive_date: Optional[str] = None,
                                 qty_field: str = "qty_received") -> None:
    """GR (sebelum jurnal/transaksi): item terlacak wajib nomor batch (`track_batch`) / tanggal kedaluwarsa
    (`track_expiry`) per baris yang diterima; barang yang sudah lewat tanggal kedaluwarsa ditolak (catat sebagai qty
    ditolak beralasan kedaluwarsa)."""
    items = await _items(ln.get("item_id") for ln in lines)
    for i, ln in enumerate(lines, 1):
        if _f(ln.get(qty_field)) <= 0:
            continue
        it = items.get(ln.get("item_id"))
        name = (it or {}).get("name") or ln.get("item_name") or "item"
        exp = norm_expiry(ln.get("expiry_date"))
        if is_tracked(it):
            if it.get("track_batch") and not norm_batch_no(ln.get("batch_no")):
                raise ValidationError(f"Baris {i}: nomor batch {name} wajib diisi (item dilacak per batch)",
                                      field="batch_no")
            if it.get("track_expiry") and not exp:
                raise ValidationError(f"Baris {i}: tanggal kedaluwarsa {name} wajib diisi (item dilacak kedaluwarsa)",
                                      field="expiry_date")
        if exp and receive_date and exp < str(receive_date)[:10]:
            raise ValidationError(f"Baris {i}: {name} sudah kedaluwarsa ({exp}) — catat sebagai qty ditolak "
                                  "dengan alasan kedaluwarsa", field="expiry_date")


async def check_lines(outlet_id: str, lines: list[dict], *, qty_field: str = "qty_delta") -> None:
    """Dokumen yang menunjuk batch (penyesuaian, mis. buang batch kedaluwarsa): batch harus milik toko & item baris itu,
    dan pengurangan tidak melebihi sisa batch saat ini (dicek ulang atomik saat posting)."""
    db = get_db()
    for i, ln in enumerate(lines, 1):
        spec = line_fields(ln)   # validasi tipe/format field batch baris
        if not spec.get("batch_id"):
            continue
        b = await db[COLL].find_one({"id": spec["batch_id"], "outlet_id": outlet_id, "item_id": ln.get("item_id"),
                                     "deleted_at": None}, {"_id": 0})
        if not b:
            raise ValidationError(f"Baris {i}: batch tidak ditemukan untuk item & toko ini", field="batch_id")
        q = _f(ln.get(qty_field))
        if q < 0 and -q > _f(b.get("qty_remaining")) + EPS:
            raise ValidationError(f"Baris {i}: batch {b.get('batch_no') or '(tanpa nomor)'} tersisa "
                                  f"{angka(_f(b.get('qty_remaining')), 3)}", field=qty_field, code=SHORT_CODE)


# ───────────────────────────── tulis (dipanggil valuation) ─────────────────────────────

async def _add(db, outlet_id: str, item: dict, batch_no: Optional[str], expiry: Optional[str], qty: float, *,
               on_date: str, ref: dict) -> dict:
    """Tambah qty ke batch (upsert per kunci alami). Upsert bersamaan berkunci sama di luar transaksi → ulang sekali."""
    key = batch_key(batch_no, expiry)
    now = _now()
    q = round(qty, 6)
    flt = {"outlet_id": outlet_id, "item_id": item["id"], "batch_key": key}
    upd = {"$inc": {"qty_remaining": q, "qty_in": q}, "$set": {"updated_at": now},
           "$max": {"last_in_date": on_date}, "$min": {"first_in_date": on_date},
           "$setOnInsert": {"id": str(uuid.uuid4()), "item_name": item.get("name"), "unit": item.get("unit_default"),
                            "batch_no": batch_no, "batch_no_key": (batch_no or "").upper() or None,
                            "expiry_date": expiry, "expiry_sort": expiry or NO_EXPIRY,
                            "status": "expired" if expiry and expiry < _today() else "active",
                            "source_ref_type": ref.get("ref_type"), "source_ref_id": ref.get("ref_id"),
                            "created_at": now, "deleted_at": None}}
    try:
        return await db[COLL].find_one_and_update(flt, upd, upsert=True, return_document=ReturnDocument.AFTER)
    except DuplicateKeyError:
        if tx_active():
            raise  # transaksi diulang utuh oleh run_in_transaction
        return await db[COLL].find_one_and_update(flt, upd, upsert=True, return_document=ReturnDocument.AFTER)


async def _undo(db, allocs: Iterable[dict]) -> None:
    """Kompensasi mode tanpa transaksi: kembalikan alokasi yang sudah diterapkan (masuk dikurangi bersyarat)."""
    for a in allocs:
        q = _f(a.get("qty"))
        cond = {"qty_remaining": {"$gte": q - 1e-9}} if q > 0 else {}
        try:
            res = await db[COLL].update_one({"id": a["batch_id"], **cond},
                                            {"$inc": {"qty_remaining": -q}, "$set": {"updated_at": _now()}})
            if not res.matched_count:
                logger.error("kompensasi batch %s (%s) gagal — jalankan sync_item", a.get("batch_id"), q)
        except Exception:  # noqa: BLE001 — sync_item memulihkan dari buku besar mutasi
            logger.exception("kompensasi batch %s gagal", a.get("batch_id"))


async def _take(db, outlet_id: str, item_id: str, need: float, *, item_name: str = "", only: Optional[dict] = None,
                prefer: Optional[str] = None, on_date: Optional[str] = None) -> list[tuple[dict, float]]:
    """Ambil `need` (satuan dasar) dari batch (FEFO; `only` = batasi ke batch tertentu; `prefer` = batch ini dulu).
    `$inc` bersyarat → `qty_remaining` tidak pernah negatif; kalah balapan → baca ulang. Galat → pengambilan parsial
    dikembalikan (tanpa transaksi) dan 400 BATCH_STOCK_SHORT."""
    base = {"outlet_id": outlet_id, "item_id": item_id, "deleted_at": None, **(only or {})}
    taken: list[tuple[dict, float]] = []
    left = round(need, 6)
    avail = 0.0
    try:
        for _ in range(_ROUNDS):
            if left <= EPS:
                break
            cands = await db[COLL].find({**base, "qty_remaining": {"$gt": EPS}}, {"_id": 0}).sort(_FEFO).to_list(None)
            if prefer:
                cands.sort(key=lambda b: b["id"] != prefer)
            avail = sum(_f(b.get("qty_remaining")) for b in cands)
            if avail < left - EPS:
                break
            for b in cands:
                t = round(min(left, _f(b.get("qty_remaining"))), 6)
                if t <= EPS:
                    continue
                upd = {"$inc": {"qty_remaining": -t}, "$set": {"updated_at": _now()}}
                if on_date:
                    upd["$max"] = {"last_out_date": on_date}
                res = await db[COLL].update_one({"id": b["id"], "qty_remaining": {"$gte": t - 1e-9}}, upd)
                if not res.modified_count:
                    continue  # batch berubah sejak dibaca (transaksi lain) → putaran berikutnya membaca ulang
                if _f(b.get("qty_remaining")) - t < EPS:  # sisa pembulatan float → tepat 0
                    await db[COLL].update_one({"id": b["id"], "qty_remaining": {"$lt": EPS}},
                                              {"$set": {"qty_remaining": 0.0}})
                taken.append((b, t))
                left = round(left - t, 6)
                if left <= EPS:
                    break
        if left > EPS:
            if avail >= left - EPS:
                raise ConflictError("Stok batch sedang diubah transaksi lain — coba lagi")
            have = round(need - left + avail, 6)
            raise ValidationError(f"Stok batch {item_name or item_id} tidak mencukupi: butuh {angka(need, 3)}, tersedia "
                                  f"{angka(have, 3)}", field="batch_id" if only else "qty", code=SHORT_CODE)
    except BaseException:
        if taken and not tx_active():
            await _undo(db, [{"batch_id": b["id"], "qty": -t} for b, t in taken])
        raise
    return taken


def _alloc(b: dict, qty: float) -> dict:
    return {"batch_id": b["id"], "batch_no": b.get("batch_no"), "expiry_date": b.get("expiry_date"),
            "qty": round(qty, 6)}


async def _target(m: dict) -> Optional[dict]:
    """Batasan batch yang ditunjuk mutasi (`batch_id`, atau `batch_no` [+ `expiry_date`]) — None = FEFO bebas."""
    bid = norm_batch_id(m.get("batch_id"))
    if bid:
        return {"id": bid}
    bno = norm_batch_no(m.get("batch_no"))
    if not bno:
        return None
    exp = norm_expiry(m.get("expiry_date"))
    return {"batch_key": batch_key(bno, exp)} if exp else {"batch_no_key": bno.upper()}


async def apply_movement(m: dict, item: Optional[dict], qty: float, kind: str) -> list[dict]:
    """Terapkan satu mutasi (qty satuan dasar, bertanda) ke batch item terlacak. Dipanggil HANYA oleh
    `valuation.record_movements` (di dalam transaksi yang sama dengan mutasi). Mengembalikan alokasi (disimpan di mutasi
    sebagai `batches`); item tidak terlacak → [] (batch_no/expiry_date tetap tersimpan sebagai info di mutasi)."""
    from services._inventory import movement_types as mt
    if not is_tracked(item) or abs(qty) <= EPS:
        return []
    db = get_db()
    # opname bulan lalu bertanggal mundur; batch-nya tetap memakai hari menghitung (`counted_on`) supaya tidak tampak masuk
    # sebelum diterima
    outlet_id, on_date = m["outlet_id"], str(m.get("counted_on") or m.get("movement_date") or _today())[:10]
    ref = {"ref_type": m.get("ref_type"), "ref_id": m.get("ref_id")}
    name = item.get("name") or item.get("id")
    if qty < 0:
        takes = await _take(db, outlet_id, item["id"], -qty, item_name=name, only=await _target(m), on_date=on_date)
        return [_alloc(b, -t) for b, t in takes]
    # masuk
    specs: list[tuple[Optional[str], Optional[str], float]] = []
    if m.get("batches"):                       # dibawa dari mutasi keluar (transfer) — sisa → batch tanpa nomor
        for s in m["batches"]:
            if _f(s.get("qty")) > EPS:
                specs.append((norm_batch_no(s.get("batch_no")), norm_expiry(s.get("expiry_date")), _f(s.get("qty"))))
        tot = sum(s[2] for s in specs)
        if tot > qty + EPS:
            raise ValidationError("Qty batch melebihi qty mutasi", field="batches")
        if qty - tot > EPS:
            specs.append((None, None, qty - tot))
    elif norm_batch_id(m.get("batch_id")):     # tambah ke batch tertentu (mis. koreksi penyesuaian)
        b = await db[COLL].find_one({"id": norm_batch_id(m["batch_id"]), "outlet_id": outlet_id, "item_id": item["id"]},
                                    {"_id": 0})
        if not b:
            raise ValidationError("Batch tidak ditemukan untuk item & toko ini", field="batch_id")
        specs.append((b.get("batch_no"), b.get("expiry_date"), qty))
    else:
        bno, exp = norm_batch_no(m.get("batch_no")), norm_expiry(m.get("expiry_date"))
        if kind == mt.RECEIPT:
            if item.get("track_batch") and not bno:
                raise ValidationError(f"Nomor batch {name} wajib diisi (item dilacak per batch)", field="batch_no")
            if item.get("track_expiry") and not exp:
                raise ValidationError(f"Tanggal kedaluwarsa {name} wajib diisi (item dilacak kedaluwarsa)",
                                      field="expiry_date")
        specs.append((bno, exp, qty))
    out: list[dict] = []
    try:
        for bno, exp, q in specs:
            b = await _add(db, outlet_id, item, bno, exp, q, on_date=on_date, ref=ref)
            out.append(_alloc(b, q))
    except BaseException:
        if out and not tx_active():
            await _undo(db, out)
        raise
    return out


async def undo_allocations(allocs: Iterable[dict]) -> None:
    """Kompensasi `record_movements` (mode tanpa transaksi) untuk alokasi yang sudah diterapkan."""
    await _undo(get_db(), list(allocs))


async def reverse_movement(d: dict) -> list[dict]:
    """Batalkan alokasi batch mutasi `d` (dipanggil `valuation.reverse_movements`): keluar → qty kembali ke batch yang
    SAMA; masuk → diambil dari batch yang sama, bila sudah terpakai sisanya FEFO dari batch lain item itu (stok buku
    tetap = Σ batch). Mengembalikan alokasi pembalikan (dicatat di mutasi sebagai `batches_reversed`)."""
    allocs = [a for a in d.get("batches") or [] if isinstance(a, dict) and a.get("batch_id")]
    if not allocs:
        return []
    db = get_db()
    out: list[dict] = []
    for a in allocs:
        q = _f(a.get("qty"))
        if q < 0:
            res = await db[COLL].update_one({"id": a["batch_id"]},
                                            {"$inc": {"qty_remaining": -q}, "$set": {"updated_at": _now()}})
            if not res.matched_count:
                raise ConflictError(f"Batch {a.get('batch_no') or a.get('batch_id')} tidak ditemukan untuk pembalikan")
            out.append({**a, "qty": round(-q, 6)})
        elif q > EPS:
            takes = await _take(db, d["outlet_id"], d.get("item_id"), q, item_name=d.get("item_name") or "",
                                prefer=a["batch_id"])
            out.extend(_alloc(b, -t) for b, t in takes)
    return out


# ───────────────────────────── penyelarasan (stok buku = Σ batch) ─────────────────────────────

async def sync_item(item_id: str, *, outlet_ids: Optional[list[str]] = None) -> dict:
    """Selaraskan Σ `qty_remaining` = stok buku per toko untuk item terlacak (idempoten). Stok lebih → batch tanpa
    nomor (stok sebelum pelacakan dinyalakan); batch lebih → dikurangi FEFO. Dipanggil saat flag pelacakan dinyalakan
    dan oleh job harian. Item tidak terlacak → tidak ada yang berubah."""
    from services._inventory.valuation import stock_rows
    items = await _items([item_id])
    item = items.get(item_id)
    if not is_tracked(item):
        return {"item_id": item_id, "tracked": False, "added": 0.0, "removed": 0.0}
    db = get_db()
    book = {r["outlet_id"]: r["qty"] for r in await stock_rows(item_id=item_id, outlet_ids=outlet_ids) if r["outlet_id"]}
    q: dict = {"item_id": item_id, "deleted_at": None}
    if outlet_ids is not None:
        q["outlet_id"] = {"$in": list(outlet_ids)}
    have: dict[str, float] = {}
    async for b in db[COLL].find(q, {"_id": 0, "outlet_id": 1, "qty_remaining": 1}):
        have[b["outlet_id"]] = have.get(b["outlet_id"], 0.0) + _f(b.get("qty_remaining"))
    added = removed = 0.0
    for oid in sorted(set(book) | set(have)):
        diff = round(max(_f(book.get(oid)), 0.0) - have.get(oid, 0.0), 6)
        if diff > EPS:
            await _add(db, oid, item, None, None, diff, on_date=_today(), ref={"ref_type": "batch_sync"})
            added += diff
        elif diff < -EPS:
            await _take(db, oid, item_id, -diff, item_name=item.get("name") or item_id)
            removed += -diff
    if added or removed:
        logger.info("sync batch %s: +%s / -%s", item_id, added, removed)
    return {"item_id": item_id, "tracked": True, "added": round(added, 6), "removed": round(removed, 6)}


async def tracked_item_ids() -> list[str]:
    return [d["id"] async for d in get_db().items.find(
        {"deleted_at": None, "$or": [{"track_batch": True}, {"track_expiry": True}]}, {"_id": 0, "id": 1})]


# ───────────────────────────── opname per batch (baca-saja) ─────────────────────────────

async def opname_snapshot(outlet_id: str, item_ids: Iterable[str]) -> dict[str, list[dict]]:
    """Baris hitung per batch untuk item TERLACAK di toko (urut FEFO): `{item_id: [{batch_id, batch_no, expiry_date,
    system_qty, counted_qty: None, variance: 0}]}`. Item tidak terlacak tidak muncul (opname per item seperti dulu)."""
    items = await _items(item_ids)
    tracked = [i for i, it in items.items() if is_tracked(it)]
    out: dict[str, list[dict]] = {i: [] for i in tracked}
    if not tracked:
        return out
    async for b in get_db()[COLL].find({"outlet_id": outlet_id, "item_id": {"$in": tracked}, "deleted_at": None,
                                        "qty_remaining": {"$gt": EPS}}, {"_id": 0}).sort(_FEFO):
        out[b["item_id"]].append({"batch_id": b["id"], "batch_no": b.get("batch_no"),
                                  "expiry_date": b.get("expiry_date"), "system_qty": round(_f(b["qty_remaining"]), 6),
                                  "counted_qty": None, "variance": 0})
    return out


async def opname_current(outlet_id: str, item_id: str, row: dict) -> tuple[Optional[str], float]:
    """(batch_id, qty_remaining SAAT INI) untuk baris hitung opname: menurut `batch_id`, atau kunci nomor+kedaluwarsa
    untuk batch yang baru ditemukan saat hitung (belum ada → (None, 0))."""
    flt = {"outlet_id": outlet_id, "item_id": item_id, "deleted_at": None}
    flt.update({"id": row["batch_id"]} if row.get("batch_id") else
               {"batch_key": batch_key(row.get("batch_no"), row.get("expiry_date"))})
    b = await get_db()[COLL].find_one(flt, {"_id": 0, "id": 1, "qty_remaining": 1})
    return (b["id"], _f(b.get("qty_remaining"))) if b else (None, 0.0)


async def lowest_since(outlet_id: str, batch_ids: Iterable[str], day: str) -> dict[str, float]:
    """{batch_id: sisa terendah} dari akhir `day` sampai sekarang, menurut tanggal mutasi. Dihitung mundur dari sisa SEKARANG,
    karena batch dari sebelum pelacakan dinyalakan (`sync_item`) tidak punya mutasi masuk."""
    ids = set(batch_ids)
    if not ids:
        return {}
    db = get_db()
    left = {b["id"]: _f(b.get("qty_remaining")) async for b in db[COLL].find({"id": {"$in": list(ids)}}, {"_id": 0, "id": 1, "qty_remaining": 1})}
    days: dict[str, dict[str, float]] = {}
    async for m in db.inventory_movements.find(
            {"deleted_at": None, "outlet_id": outlet_id, "movement_date": {"$gt": day + "\uffff"}, "batches.batch_id": {"$in": list(ids)}},
            {"_id": 0, "movement_date": 1, "batches": 1}):
        by = days.setdefault(m["movement_date"][:10], {})
        for a in m["batches"]:
            by[a["batch_id"]] = by.get(a["batch_id"], 0.0) + _f(a.get("qty"))
    low = dict(left)
    for d in sorted(days, reverse=True):
        for b in left:
            left[b] = round(left[b] - days[d].get(b, 0.0), 6)
            low[b] = min(low[b], left[b])
    return {b: max(q, 0.0) for b, q in low.items()}


# ───────────────────────────── baca ─────────────────────────────

async def warn_days() -> int:
    from core.runtime_config import get_int_setting
    d = await get_int_setting(WARN_DAYS_SETTING, WARN_DAYS_DEFAULT)
    return d if 0 < d <= 365 else WARN_DAYS_DEFAULT


def _days_left(expiry: Optional[str], today: str) -> Optional[int]:
    if not expiry:
        return None
    return (date.fromisoformat(expiry) - date.fromisoformat(today)).days


async def _enrich(rows: list[dict], today: str) -> list[dict]:
    db = get_db()
    oids = sorted({r["outlet_id"] for r in rows if r.get("outlet_id")})
    names = {o["id"]: o.get("name") async for o in db.outlets.find({"id": {"$in": oids}}, {"_id": 0, "id": 1, "name": 1})}
    for r in rows:
        r["outlet_name"] = names.get(r.get("outlet_id"))
        r["days_left"] = _days_left(r.get("expiry_date"), today)
        r["qty_remaining"] = round(_f(r.get("qty_remaining")), 6)
        r.pop("batch_key", None)
        r.pop("batch_no_key", None)
        r.pop("expiry_sort", None)
    return rows


async def list_batches(*, outlet_ids: Optional[list[str]] = None, item_id: Optional[str] = None,
                       batch_no: Optional[str] = None, include_empty: bool = False,
                       page: int = 1, per_page: int = 50) -> tuple[list[dict], dict]:
    """Daftar batch (recall: cari `batch_no` lintas toko dalam lingkup). Urut FEFO."""
    q: dict = {"deleted_at": None}
    if outlet_ids is not None:
        q["outlet_id"] = {"$in": list(outlet_ids)}
    if item_id:
        q["item_id"] = item_id
    if batch_no:
        q["batch_no_key"] = norm_batch_no(batch_no).upper() if norm_batch_no(batch_no) else "__none__"
    if not include_empty:
        q["qty_remaining"] = {"$gt": EPS}
    db = get_db()
    total = await db[COLL].count_documents(q)
    rows = await db[COLL].find(q, {"_id": 0}).sort(_FEFO).skip((page - 1) * per_page).limit(per_page).to_list(per_page)
    return await _enrich(rows, _today()), {"page": page, "per_page": per_page, "total": total}


async def expiring(*, outlet_ids: Optional[list[str]] = None, days: Optional[int] = None,
                   include_expired: bool = True, item_id: Optional[str] = None, limit: int = 200) -> dict:
    """Batch bersisa yang kedaluwarsa dalam `days` hari (bawaan setelan BATCH_EXPIRY_WARN_DAYS) + yang sudah lewat.
    Ringkasan per status dihitung atas seluruh hasil, baris dibatasi `limit` (urut kedaluwarsa terdekat)."""
    today = _today()
    d = days if days is not None else await warn_days()
    until = (date.fromisoformat(today) + timedelta(days=d)).isoformat()
    exp_q: dict = {"$ne": None, "$lte": until}
    if not include_expired:
        exp_q["$gte"] = today
    q: dict = {"deleted_at": None, "qty_remaining": {"$gt": EPS}, "expiry_date": exp_q}
    if outlet_ids is not None:
        q["outlet_id"] = {"$in": list(outlet_ids)}
    if item_id:
        q["item_id"] = item_id
    db = get_db()
    expired_n = await db[COLL].count_documents({**q, "expiry_date": {"$ne": None, "$lt": today}})
    total = await db[COLL].count_documents(q)
    rows = await db[COLL].find(q, {"_id": 0}).sort(_FEFO).limit(limit).to_list(limit)
    return {"as_of": today, "days": d, "until": until, "total": total, "expired": expired_n,
            "expiring": total - expired_n, "rows": await _enrich(rows, today)}


async def trace(batch_id: str) -> list[dict]:
    """Penelusuran satu batch: mutasi aktif yang menyentuh batch itu (GR sumber, transfer, pemakaian, retur)."""
    rows = await get_db().inventory_movements.find(
        {"batches.batch_id": batch_id, "deleted_at": None},
        {"_id": 0, "id": 1, "movement_date": 1, "movement_type": 1, "qty": 1, "unit": 1, "ref_type": 1, "ref_id": 1,
         "ref_doc": 1, "outlet_id": 1, "item_id": 1, "batches": 1, "created_at": 1}).sort(
        [("movement_date", 1), ("created_at", 1)]).to_list(1000)
    for r in rows:
        r["batch_qty"] = round(sum(_f(a.get("qty")) for a in r.pop("batches", []) if a.get("batch_id") == batch_id), 6)
    return rows


async def get_batch(batch_id: str) -> Optional[dict]:
    return await get_db()[COLL].find_one({"id": batch_id, "deleted_at": None}, {"_id": 0})


# ───────────────────────────── job harian ─────────────────────────────

async def _recipients(outlet_id: str) -> list[str]:
    """Penerima peringatan: pengguna aktif berizin baca stok yang lingkup tokonya mencakup toko batch."""
    from core.security import outlet_in_scope, users_with_any_perm
    users = await users_with_any_perm(["inventory.balance.read"],
                                      projection={"_id": 0, "id": 1, "outlet_ids": 1, "permissions": 1})
    return sorted({u["id"] for u in users if outlet_in_scope(u, outlet_id)})


def _summary(rows: list[dict], n: int = 5) -> str:
    parts = [f"{r.get('item_name') or r.get('item_id')} {r.get('batch_no') or '(tanpa nomor)'} "
             f"exp {r.get('expiry_date')} sisa {angka(_f(r.get('qty_remaining')), 3)} {r.get('unit') or ''}".strip()
             for r in rows[:n]]
    more = len(rows) - n
    return "; ".join(parts) + (f"; +{more} batch lain" if more > 0 else "")


async def run_expiry_job(*, today: Optional[str] = None) -> dict:
    """Job harian: (1) selaraskan Σ batch = stok buku untuk item terlacak, (2) tandai batch lewat tanggal `expired`
    (klaim atomik active→expired), (3) peringatan per toko lewat outbox (`notification.push`, kunci per toko+tanggal+
    jenis+penerima → idempoten bila job diulang): batch yang baru kedaluwarsa dan yang hampir kedaluwarsa (≤ ambang
    hari, sekali per batch)."""
    from core import outbox
    from core.claims import claim_transition
    from core.tx import run_in_transaction
    db = get_db()
    today = today or _today()
    synced = 0
    for iid in await tracked_item_ids():
        try:
            r = await sync_item(iid)
            synced += 1 if (r["added"] or r["removed"]) else 0
        except Exception:  # noqa: BLE001 — satu item gagal tidak menghentikan peringatan
            logger.exception("sync batch %s gagal", iid)
    newly_expired: dict[str, list[dict]] = {}
    async for b in db[COLL].find({"status": "active", "deleted_at": None, "expiry_date": {"$ne": None, "$lt": today}},
                                 {"_id": 0}):
        try:
            await claim_transition(COLL, b["id"], "active", "expired", set_fields={"expired_at": _now()},
                                   extra_filter={"expiry_date": {"$lt": today}})
        except ConflictError:
            continue  # worker lain sudah menandai
        if _f(b.get("qty_remaining")) > EPS:
            newly_expired.setdefault(b["outlet_id"], []).append(b)
    until = (date.fromisoformat(today) + timedelta(days=await warn_days())).isoformat()
    near: dict[str, list[dict]] = {}
    async for b in db[COLL].find({"status": "active", "deleted_at": None, "near_notified_at": None,
                                  "qty_remaining": {"$gt": EPS}, "expiry_date": {"$gte": today, "$lte": until}},
                                 {"_id": 0}).sort(_FEFO):
        near.setdefault(b["outlet_id"], []).append(b)
    keys: list[str] = []
    sent = 0
    for kind, groups in (("expired", newly_expired), ("near", near)):
        for oid, rows in groups.items():
            outlet = await db.outlets.find_one({"id": oid}, {"_id": 0, "name": 1}) or {}
            title = (f"{len(rows)} batch kedaluwarsa di {outlet.get('name') or oid}" if kind == "expired" else
                     f"{len(rows)} batch hampir kedaluwarsa di {outlet.get('name') or oid}")
            body = _summary(rows) + (" — buang lewat Penyesuaian alasan Expired" if kind == "expired" else "")
            users = await _recipients(oid)
            ids = [r["id"] for r in rows]

            async def _write(kind=kind, oid=oid, ids=ids, users=users, title=title, body=body) -> list[str]:
                if kind == "near":
                    await db[COLL].update_many({"id": {"$in": ids}, "near_notified_at": None},
                                               {"$set": {"near_notified_at": _now(), "updated_at": _now()}})
                out = []
                for uid in users:
                    out.append(await outbox.enqueue(
                        "notification.push", {"user_id": uid, "type": "warn", "title": title, "body": body,
                                              "link": "/inventory/batches", "source_type": "inventory_batch",
                                              "source_id": oid},
                        key=f"batch-expiry:{today}:{oid}:{kind}:{uid}", source_type="inventory_batch", source_id=oid))
                return out
            keys.extend(await run_in_transaction(_write))
            sent += len(users)
    if keys:
        await outbox.flush(keys)
    return {"date": today, "synced_items": synced, "expired": sum(len(v) for v in newly_expired.values()),
            "near": sum(len(v) for v in near.values()), "notifications": sent}
