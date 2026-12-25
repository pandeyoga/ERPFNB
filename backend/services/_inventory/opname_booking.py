"""Opname dibukukan ke bulan yang benar: bulan mana yang boleh, per tanggal berapa, dan barang yang bergerak sesudah dihitung.

- Periode = bulan ini, atau bulan lalu selama bukunya belum ditutup. Bulan ini dibukukan per hari diajukan; bulan lalu per
  hari TERAKHIR bulan itu (`opname_date`), supaya HPP-nya masuk Laba Rugi bulan itu dan tanda "Belum opname" (M-030) hilang.
  Hari menghitung yang sebenarnya disimpan terpisah (`counted_on`).
- Selisih = hitungan − stok sistem SAAT DIHITUNG. Barang yang keluar-masuk sesudah itu (`reads.moved_after`) bukan selisih.
- Kekurangan bulan lalu tidak mungkin melebihi stok yang ada per akhir bulan itu, juga per batch (`reads.lowest_stock_since`,
  `batches.lowest_since`). Lebihnya baru terjadi sesudahnya, jadi dicatat per hari dibukukan; tanpa ini stok per tanggal di
  kartu stok menjadi minus, dan kekurangan batch yang baru diterima masuk bulan yang salah.
"""
from __future__ import annotations

from typing import Optional

from core.clock import date_label, month_bounds, period_label, period_now, shift_period, today_str
from core.exceptions import ValidationError
from services._inventory import batches, reads

EPS = 1e-6
PERIOD_CODE = "OPNAME_PERIOD"


def booking_date(period: str) -> str:
    """Tanggal jurnal & mutasi stok opname bulan `period`."""
    return today_str() if period == period_now() else month_bounds(period)[1]


async def _closed(period: str) -> Optional[tuple[str, str]]:
    from services._period import is_period_locked
    info = await is_period_locked(period)
    if not (info["locked"] or info["closed"]):
        return None
    return (f"Buku {period_label(period)} sudah {'dikunci' if info['locked'] else 'ditutup'}, jadi opname tidak bisa "
            "dibukukan ke bulan itu.", "PERIOD_LOCKED" if info["locked"] else "PERIOD_CLOSED")


async def choices() -> list[dict]:
    """Periode yang bisa dipilih sekarang, bulan ini dulu: `{period, label, book_date, current, closed}`. Bulan yang bukunya
    sudah ditutup tetap disebut (`closed`) supaya layar bisa mengatakan sebabnya."""
    now = period_now()
    return [{"period": p, "label": period_label(p), "book_date": booking_date(p), "current": p == now,
             "closed": bool(await _closed(p))} for p in (now, shift_period(now, -1))]


async def problem(period: str, *, action: str = "", recent: bool = True) -> Optional[tuple[str, str]]:
    """Sebab opname `period` tidak bisa dibukukan → (kalimat, kode), None bila boleh. `action` = yang bisa dilakukan
    pengguna. `recent=False` = bulan yang lebih lama pun boleh selama bukunya terbuka (selisih yang sudah diajukan)."""
    now, last = period_now(), shift_period(period_now(), -1)
    only = f"Opname hanya untuk {period_label(now)} (bulan ini) atau {period_label(last)} (bulan lalu)."
    try:
        why = f"{period_label(period)} belum berjalan." if period > now else \
            f"{period_label(period)} sudah lewat lebih dari satu bulan." if recent and period < last else None
    except ValueError:
        why = "Periode opname tidak terbaca."
    if why:
        return f"{why} {only}" + (f" {action}." if action else ""), PERIOD_CODE
    closed = await _closed(period)
    if not closed:
        return None
    reopen = f"inta manajer keuangan membuka kembali buku {period_label(period)}."
    return f"{closed[0]} " + (f"{action}, atau m{reopen}" if action and period != now else f"M{reopen}"), closed[1]


def _refuse(bad: Optional[tuple[str, str]]) -> None:
    if bad:
        raise ValidationError(bad[0], code=bad[1], field="period")


async def assert_choosable(period: str) -> None:
    _refuse(await problem(period, action=f"Pilih {period_label(period_now())}" if period < period_now() else ""))


async def submit_problem(sess: dict) -> Optional[tuple[str, str]]:
    """Sesi yang sudah berjalan mengikuti periodenya; bila tidak bisa lagi, periodenya diganti dulu di layar opname."""
    return await problem(sess["period"], action=f"Ganti periode opname ini ke {period_label(period_now())} (hitungannya tetap)")


async def approval_problem(sess: dict) -> Optional[tuple[str, str]]:
    return await problem(sess["period"], recent=False, action="Tolak opname ini supaya tim toko memindahkannya ke "
                                                              f"{period_label(period_now())}")


async def assert_submittable(sess: dict) -> None:
    _refuse(await submit_problem(sess))


async def assert_approvable(sess: dict) -> None:
    _refuse(await approval_problem(sess))


def approval_date(sess: dict) -> str:
    """Selisih yang menunggu disahkan tetap masuk bulan opnamenya, per tanggal yang disebut saat diajukan. Pengajuan sebelum
    aturan ini bisa bertanggal bulan lain: diikutkan ke akhir periodenya."""
    day = str(sess["opname_date"])[:10]
    return day if day[:7] == sess["period"] else booking_date(sess["period"])


async def state(sess: dict) -> dict:
    """Untuk layar sesi yang belum dibukukan: tanggal pembukuan, masalahnya bila ada, dan periode yang bisa dipilih."""
    counting = sess["status"] == "in_progress"
    bad = await (submit_problem if counting else approval_problem)(sess)
    try:
        day = booking_date(sess["period"]) if counting else approval_date(sess)
    except ValueError:
        day = None
    return {"date": day, "problem": bad[0] if bad else None, **({"choices": await choices()} if counting else {})}


# ───────────────────────────── barang yang bergerak sesudah dihitung ─────────────────────────────

async def moved_since_count(sess: dict) -> dict[str, dict]:
    """{item_id: {"qty": Σ, "batches": {batch_id: Σ}}} keluar-masuk sesudah barangnya dihitung (per batch sejak batch itu
    dihitung)."""
    since: dict[str, dict[Optional[str], str]] = {}
    for ln in sess["lines"]:
        if ln.get("counted_qty") is None or not ln.get("counted_at"):
            continue
        since[ln["item_id"]] = {None: ln["counted_at"], **{
            b["batch_id"]: b.get("counted_at") or ln["counted_at"] for b in ln.get("batches") or []
            if b.get("batch_id") and b.get("counted_qty") is not None}}
    return await reads.moved_after(sess["outlet_id"], since) if since else {}


# ───────────────────────────── selisih bertanggal mundur ─────────────────────────────

async def place(outlet_id: str, specs: list[tuple[str, dict]]) -> list[tuple[str, dict]]:
    """Tanggal tiap mutasi selisih. Kekurangan yang melebihi stok terendah sejak tanggal pembukuan (barang itu, dan batch itu)
    dipecah: sisanya bertanggal hari ini (barangnya belum ada per tanggal itu, jadi pasti habis sesudahnya). Kelebihan di batch
    lain barang yang sama menutup kekurangan batch dulu: itu label batch yang tertukar, bukan barang hilang.
    Tiap barang yang dicatat mundur diikuti koreksi harga (`price_fix`; tidak tercatat bila nol)."""
    today = today_str()
    if not specs or specs[0][1]["movement_date"] >= today:
        return specs
    day = specs[0][1]["movement_date"]
    room = await reads.lowest_stock_since(outlet_id, {iid for iid, _ in specs}, day)
    batch_room = await batches.lowest_since(outlet_id, [sp["batch_id"] for _, sp in specs if sp.get("batch_id")], day)
    swap: dict[str, float] = {}
    for iid, sp in specs:
        swap[iid] = swap.get(iid, 0.0) + max(float(sp["qty"]), 0.0)
    room = {iid: max(room.get(iid, 0.0), 0.0) + extra for iid, extra in swap.items()}
    out, fixes, after = [], {}, []
    for iid, sp in specs:
        qty = float(sp["qty"])
        own = batch_room.get(sp.get("batch_id"), room[iid])
        late = round(max(-qty - min(room[iid], own + swap[iid]), 0.0), 6)
        if late < 0.001:
            late = 0.0
        if qty < 0:
            room[iid] = max(room[iid] + qty + late, 0.0)
            swap[iid] = max(swap[iid] - max(-qty - late - own, 0.0), 0.0)
        if abs(qty + late) > EPS:
            out.append((iid, {**sp, "qty": round(qty + late, 6), "at_past_cost": True}))
            fixes[iid] = (iid, {k: v for k, v in sp.items() if not k.startswith("batch")} | {
                "qty": 0.0, "movement_date": today, "price_fix": day, "remarks": f"Koreksi harga opname per {date_label(day)}"})
        if late:
            after.append((iid, {**sp, "qty": -late, "movement_date": today}))
    out.sort(key=lambda x: x[1]["qty"] < 0)      # kelebihan dulu, supaya habis atau tidaknya dinilai dari jumlah akhir
    return out + list(fixes.values()) + after
