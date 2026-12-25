"""Hitungan uang tunai di laci saat tutup hari (M-228, keputusan pemilik 2026-12-25).

Manajer toko mengetik uang hasil hitungan (di luar uang modal laci dan kas kecil); server membandingkannya dengan uang tunai yang
seharusnya ada hari itu. Selisih sekecil apa pun wajib beralasan dan dikabarkan ke Finance. TIDAK ada jurnal otomatis.

- Pembanding baru dikirim ke layar SESUDAH hitungan pertama tersimpan, supaya angkanya tidak disalin. Menghitung ulang boleh;
  hitungan sebelumnya tetap ada di `cash_count_history`.
- Pembanding dihitung ulang setiap dibaca (penjualan bisa dibuka kembali, DP bisa dikembalikan). Alasan hanya berlaku untuk
  selisih yang dilihat penulisnya.
- Disimpan di laporan penjualan hari itu (satu per toko + tanggal) karena dihitung SEBELUM hari ditutup, lalu dibekukan ke catatan
  tutup hari (`daily_close_service.submit`). `cash_counts` berupa daftar per laci/shift, siap diisi aplikasi kasir.
"""
from typing import Optional

from core import outbox
from core.audit import log as audit_log
from core.clock import date_label, now_iso
from core.db import get_db, serialize
from core.enums import PaymentMethodType, normalize_payment_type
from core.exceptions import ConflictError, ValidationError
from core.money import cents_to_float, dual, read_cents, to_cents
from core.security import outlet_in_scope, users_with_any_perm
from core.tx import run_in_transaction
from services import outlet_reads
from services._reservation.reports import deposits_moved_on
from utils.rupiah import rp

COUNTABLE = ("submitted", "validating", "validated")     # angka penjualannya sudah diajukan toko
_LABELS = {"sales": "Penjualan tunai", "deposit_in": "Uang muka reservasi diterima tunai",
           "deposit_out": "Uang muka reservasi dikembalikan tunai", "urgent": "Urgent Purchase dibayar tunai"}

# Isian yang tersimpan saat menghitung: basi begitu penjualannya diubah. Pembaca memakai `daily_close_service.cash_counts_of`.
STORED_FIELDS = ("cash_counted", "cash_expected", "cash_difference", "cash_difference_reason", "cash_breakdown")


async def _breakdown(outlet_id: str, date_str: str, sales: dict) -> list[tuple[str, int]]:
    """Uang tunai yang seharusnya ada: [(kunci, sen)]. Metode bayar yang sama dengan yang dijurnal ke Kas (tanpa metode = tunai)."""
    pays = sales.get("payment_breakdown") or []
    moves = await deposits_moved_on(outlet_id, date_str)
    urgent = await outlet_reads.find_urgent_purchases(outlet=outlet_id, on=date_str, status=outlet_reads.URGENT_NOT_REJECTED)
    ids = {d.get("payment_method_id") for d in (*pays, *moves, *urgent)} - {None, ""}
    cash = {m["id"] async for m in get_db().payment_methods.find({"id": {"$in": list(ids)}}, {"_id": 0, "id": 1, "type": 1, "code": 1})
            if normalize_payment_type(m.get("type")) == PaymentMethodType.CASH and m.get("code") != "PETTY"}

    def moved(way: str) -> int:
        return sum(m["amount_sen"] for m in moves if m["way"] == way and (
            m["payment_method_id"] in cash if m.get("payment_method_id") else m.get("method") == "cash"))
    return [("sales", sum(read_cents(p, "amount") for p in pays if p.get("payment_method_id") in cash)),
            ("deposit_in", moved("in")), ("deposit_out", -moved("out")),
            ("urgent", -sum(read_cents(u, "total") for u in urgent if not u.get("payment_method_id") or u["payment_method_id"] in cash))]


def view(doc: Optional[dict]) -> Optional[dict]:
    """Hitungan yang tersimpan di laporan penjualan / catatan tutup hari; None bila belum pernah dihitung."""
    if not doc or doc.get("cash_counted") is None:
        return None
    out = {k.removeprefix("cash_"): cents_to_float(read_cents(doc, k)) for k in ("cash_counted", "cash_expected", "cash_difference")}
    return {**out, "reason": doc.get("cash_difference_reason"), "counts": serialize(doc.get("cash_counts") or []),
            "breakdown": [_part(b["key"], cents_to_float(read_cents(b, "amount"))) for b in doc.get("cash_breakdown") or []],
            "counted_at": doc.get("cash_counted_at"), "counted_by_name": doc.get("cash_counted_by_name"),
            "times": doc.get("cash_count_no") or 1, "history": serialize(doc.get("cash_count_history") or [])}


def difference_text(sen: int) -> str:
    return "cocok" if not sen else f"{'kurang' if sen < 0 else 'lebih'} {rp(cents_to_float(abs(sen)))}"


def _part(key: str, amount) -> dict:
    return {"key": key, "label": _LABELS.get(key, key), "amount": amount}


async def state(outlet_id: str, date_str: str, sales: Optional[dict]) -> dict:
    """Keadaan hitungan untuk checklist tutup hari & pemeriksa Finance: {ok, required, status, label, count}."""
    s = sales or {}
    pairs = await _breakdown(outlet_id, date_str, s)
    counted = view(s)
    if s.get("status") == "validated" and s.get("no_sales") and not counted and not any(sen for _k, sen in pairs):
        return {"ok": True, "required": False, "status": "not_required", "count": None,
                "label": "Tidak ada penjualan, uang laci tidak perlu dihitung"}
    out = {"required": True, "ok": False, "count": None}
    if not counted:
        if s.get("status") in COUNTABLE:
            return {**out, "status": "not_counted", "label": "Belum dihitung. Isi jumlah uang tunai di laci."}
        return {**out, "status": "not_ready", "label": "Ajukan Daily Sales dulu, lalu hitung uang tunai di laci"}
    expected = sum(sen for _k, sen in pairs)
    diff = to_cents(counted["counted"]) - expected
    reason = counted["reason"] if diff and diff == to_cents(counted["difference"]) else None
    ok = not diff or bool(reason)
    label = f"Terhitung {rp(counted['counted'])}, {difference_text(diff)}" + (
        "" if not diff else f". Alasan: {reason}" if reason else ". Isi alasannya, atau hitung ulang.")
    count = {**counted, "expected": cents_to_float(expected), "difference": cents_to_float(diff), "reason": reason,
             "breakdown": [_part(k, cents_to_float(sen)) for k, sen in pairs if sen or k == "sales"]}
    return {**out, "ok": ok, "status": "counted" if ok else "needs_reason", "label": label, "count": count}


async def _tell_finance(s: dict, *, counted: int, expected: int, reason: str, rev: int, user: dict) -> list[str]:
    """Selisih yang sudah beralasan → notifikasi ke pengesah penjualan yang lingkupnya mencakup toko itu (outbox)."""
    outlet = await get_db().outlets.find_one({"id": s["outlet_id"]}, {"_id": 0, "name": 1}) or {}
    people = await users_with_any_perm(["finance.sales.validate"], projection={"_id": 0, "id": 1, "outlet_ids": 1, "role_ids": 1})
    title = f"Selisih uang laci: {outlet.get('name') or 'toko'} ({date_label(s['sales_date'])})"
    body = (f"Terhitung {rp(cents_to_float(counted))}, seharusnya {rp(cents_to_float(expected))}, {difference_text(counted - expected)}. "
            f"Alasan {user.get('full_name') or user.get('email') or 'toko'}: {reason}")
    tab = "validated" if s["status"] == "validated" else "submitted"
    return [await outbox.enqueue("notification.push", {
        "user_id": u["id"], "type": "warn", "title": title, "body": body, "link": f"/finance/validation?status={tab}&id={s['id']}",
        "source_type": "daily_sales", "source_id": s["id"],
    }, key=f"daily_sales:{s['id']}:cash_count:{rev}:{u['id']}", source_type="daily_sales", source_id=s["id"])
        for u in people if u["id"] != user["id"] and outlet_in_scope(u, s["outlet_id"])]


async def save(outlet_id: str, date_str: str, counts: list[dict], *, reason: Optional[str], user: dict) -> dict:
    """Simpan hitungan (selalu tersimpan, juga bila selisihnya belum beralasan) → `state` terbaru."""
    from services.daily_close_service import assert_day_open     # siklus impor: daily_close_service memakai modul ini
    db = get_db()
    await assert_day_open(outlet_id, date_str)
    s = await outlet_reads.get_sales(outlet=outlet_id, on=date_str)
    if not s or s.get("status") not in COUNTABLE:
        raise ValidationError("Ajukan Daily Sales tanggal ini dulu, lalu hitung uang tunai di laci.", field="date")
    rows = [{"label": c.get("label"), "shift_id": c.get("shift_id"), "terminal_id": c.get("terminal_id"),
             **dual("counted_cash", to_cents(c["counted_cash"])), **dual("opening_float", to_cents(c.get("opening_float") or 0))}
            for c in counts]
    pairs = await _breakdown(outlet_id, date_str, s)
    counted, expected = sum(r["counted_cash_sen"] - r["opening_float_sen"] for r in rows), sum(sen for _k, sen in pairs)
    diff = counted - expected
    reason = ((reason or "").strip() or None) if diff else None
    before, no, rev = view(s), s.get("cash_count_no"), (s.get("cash_count_rev") or 0) + 1
    old = (s.get("cash_counted_sen"), s.get("cash_expected_sen"), s.get("cash_difference_reason"))
    if before and old == (counted, expected, reason):
        return await state(outlet_id, date_str, s)              # simpan ulang tanpa perubahan
    # Menambah alasan pada hitungan yang sama bukan hitungan baru; selain itu hitungan sebelumnya masuk riwayat
    recount = bool(before) and not (old[:2] == (counted, expected) and not old[2])
    parts = [{"key": k, **dual("amount", sen)} for k, sen in pairs if sen or k == "sales"]
    upd: dict = {"$set": {
        "cash_counts": rows, "cash_breakdown": parts, **dual("cash_counted", counted), **dual("cash_expected", expected),
        **dual("cash_difference", diff), "cash_difference_reason": reason, "cash_counted_at": now_iso(), "cash_counted_by": user["id"],
        "cash_counted_by_name": user.get("full_name") or user.get("email"), "cash_count_rev": rev,
        "cash_count_no": (no or 0) + (1 if recount or not before else 0)}}
    if recount:
        upd["$push"] = {"cash_count_history": {
            "at": s.get("cash_counted_at"), "by": s.get("cash_counted_by"), "by_name": s.get("cash_counted_by_name"),
            "reason": s.get("cash_difference_reason"), **dual("counted", read_cents(s, "cash_counted")),
            **dual("expected", read_cents(s, "cash_expected")), **dual("difference", read_cents(s, "cash_difference"))}}

    async def _write() -> list[str]:
        # Dua orang menghitung bersamaan: yang kedua ditolak, bukan menimpa hitungan yang belum ia lihat
        res = await db.daily_sales.update_one({"id": s["id"], "deleted_at": None, "status": {"$in": list(COUNTABLE)},
                                               "cash_count_rev": s.get("cash_count_rev")}, upd)
        if not res.modified_count:
            raise ConflictError("Hitungan uang laci baru saja disimpan orang lain. Muat ulang halaman, lalu periksa lagi.")
        await audit_log(user_id=user["id"], entity_type="daily_sales", entity_id=s["id"], action="cash_count", reason=reason,
                        before={"counted": before["counted"], "difference": before["difference"]} if before else None,
                        after={"counted": cents_to_float(counted), "difference": cents_to_float(diff)})
        return await _tell_finance(s, counted=counted, expected=expected, reason=reason, rev=rev, user=user) if reason else []
    await outbox.flush(await run_in_transaction(_write))
    return await state(outlet_id, date_str, await outlet_reads.get_sales(sales_id=s["id"]))


def snapshot(count: Optional[dict]) -> dict:
    """Hitungan yang dibekukan ke catatan tutup hari (nama field sama dengan di laporan penjualan)."""
    if not count:
        return {}
    return {"cash_counts": [{**c, **dual("counted_cash", to_cents(c["counted_cash"])), **dual("opening_float", to_cents(c["opening_float"]))}
                            for c in count["counts"]],
            "cash_breakdown": [{"key": b["key"], **dual("amount", to_cents(b["amount"]))} for b in count["breakdown"]],
            **dual("cash_counted", to_cents(count["counted"])), **dual("cash_expected", to_cents(count["expected"])),
            **dual("cash_difference", to_cents(count["difference"])),
            "cash_difference_reason": count["reason"], "cash_counted_at": count["counted_at"],
            "cash_counted_by_name": count["counted_by_name"], "cash_count_no": count["times"]}
