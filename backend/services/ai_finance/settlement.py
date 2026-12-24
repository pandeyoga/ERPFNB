"""Settlement QRIS/kartu/e-wallet di mutasi bank ↔ penjualan non-tunai di Daily Sales (UAT M-489).

Dulu satu baris bank hanya dibandingkan dengan jumlah SEMUA toko dan SEMUA jenis; bank mentransfer per toko/MID dan per
jenis, jadi hampir tidak pernah cocok. Kini satu baris dicoba terhadap setiap kombinasi yang wajar:

- toko: satu toko, atau semua toko;
- jenis: per metode bayar, per jenis (QRIS, kartu, debit, kredit, e-wallet), atau semua non-tunai;
- tanggal: 1–4 hari sebelum uang masuk, satu hari atau gabungan 2–3 hari (akhir pekan/libur);
- potongan MDR 0–3% (QRIS lebih dari 0,7% dianggap kurang wajar — tarif MDR QRIS tertinggi).

Keterangan mutasi (nama toko, "QRIS", "EDC", "kartu debit") dan rekening tujuan metode bayar dipakai untuk menyaring. Tepat
satu kemungkinan → usulan; lebih dari satu → `pilihan` (pengguna memilih lewat `choose`), tidak ditebak. Penjualan yang
sudah dilunasi jurnal rekonsiliasi terdahulu (dibukukan atau masih menunggu diposting orang kedua), atau sudah diusulkan
untuk baris lain, tidak ditawarkan lagi.
Semua hitungan integer sen (ADR-0012); keluaran rupiah 2 desimal tepat.
"""
from __future__ import annotations

import hashlib
import re
from collections import Counter, defaultdict
from datetime import date, timedelta
from typing import Iterable, Optional

from core.db import get_db
from core.enums import PaymentMethodType as PMT, normalize_payment_type
from core.exceptions import ConflictError, NotFoundError, ValidationError
from core.money import HALF_UP, allocate, cents_to_float, read_cents, to_cents
from services import outlet_reads
from services._bank_recon.journal_link import LINK_TYPE, OPEN
from services._bank_recon.session import get_session
from services._finance import journal_requests, reads as finance_reads

Cell = tuple[str, str, str]        # (tanggal penjualan, toko, metode bayar)

MAX_BACK, MAX_LEN, MAX_OPTIONS = 4, 3, 8
TYPE_LABEL = {PMT.QRIS: "QRIS", PMT.CARD: "Kartu (EDC)", PMT.EWALLET: "E-wallet"}
QRIS_BP = (0, 30, 40, 60, 70)      # tarif MDR QRIS (per 10.000): 0 / 0,3 / 0,4 / 0,6 / 0,7%
SALES_STATUS = ("validated", "submitted", "validating", "draft")
_BLN = ("Jan", "Feb", "Mar", "Apr", "Mei", "Jun", "Jul", "Agu", "Sep", "Okt", "Nov", "Des")
_GENERIC = {"toko", "outlet", "cafe", "kafe", "resto", "restaurant", "restoran", "cabang", "kitchen", "coffee", "bank", "bakery",
            "qris", "settlement", "merchant", "kartu", "debit", "kredit", "mall", "house"}


def _rp(sen: int) -> str:
    return f"Rp {(abs(sen) + 50) // 100:,}".replace(",", ".")


def _pct(part: int, whole: int) -> str:
    bp = (part * 10_000 * 2 + whole) // (2 * whole)
    return f"{bp // 100},{bp % 100:02d}%"


def _tgl(days: Iterable[str]) -> str:
    ds = sorted(date.fromisoformat(d) for d in days)
    a, b = ds[0], ds[-1]
    if a == b:
        return f"{a.day} {_BLN[a.month - 1]}"
    return f"{a.day}{'' if a.month == b.month else ' ' + _BLN[a.month - 1]}–{b.day} {_BLN[b.month - 1]}"


def _words(text) -> list[str]:
    return re.findall(r"[a-z0-9]+", str(text or "").lower())


def _windows(rdate: date) -> list[tuple[bool, list[str]]]:
    """(jarang?, hari) — jendela lazim dulu: satu hari, hari berurutan sampai kemarin, atau yang memuat akhir pekan."""
    out = []
    for back in range(1, MAX_BACK + 1):
        for length in range(1, MAX_LEN + 1):
            days = [rdate - timedelta(days=back + k) for k in range(length)]
            usual = length == 1 or back == 1 or any(d.weekday() >= 5 for d in days)
            out.append((not usual, [d.isoformat() for d in days]))
    return sorted(out, key=lambda w: w[0])


async def _load(start: str, end: str) -> dict:
    """Metode bayar non-tunai, toko, dan nilai penjualannya per (tanggal, toko, metode) dalam sen."""
    db = get_db()
    methods = {}
    async for m in db.payment_methods.find({"deleted_at": None}, {"_id": 0, "id": 1, "type": 1, "name": 1, "code": 1,
                                                                 "gl_account_id": 1, "bank_account_id": 1}):
        kind = normalize_payment_type(m.get("type"))
        if kind in PMT.SETTLES_LATER:
            methods[m["id"]] = {**m, "kind": kind, "words": " ".join(_words(f"{m.get('name')} {m.get('code')}"))}
    outlets = {o["id"]: o async for o in db.outlets.find({"deleted_at": None}, {"_id": 0, "id": 1, "name": 1, "code": 1})}
    cells: dict[Cell, int] = defaultdict(int)
    pending: set[tuple[str, str]] = set()
    for ds in await outlet_reads.find_sales(date_from=start, date_to=end, status=list(SALES_STATUS), projection={
            "_id": 0, "sales_date": 1, "outlet_id": 1, "status": 1, "payment_breakdown": 1}):
        for p in ds.get("payment_breakdown") or []:
            if p.get("payment_method_id") in methods and read_cents(p, "amount") > 0:
                cells[(ds["sales_date"], ds["outlet_id"], p["payment_method_id"])] += read_cents(p, "amount")
        if ds.get("status") != outlet_reads.SALES_VALIDATED:
            pending.add((ds["sales_date"], ds["outlet_id"]))
    return {"methods": methods, "outlets": outlets, "cells": dict(cells), "pending": pending}


def _method_groups(methods: dict, bank_account_id: Optional[str]) -> list[tuple[str, frozenset]]:
    """Kelompok metode yang bisa dibayar bank dalam satu transfer, label paling jelas lebih dulu."""
    here = {i for i, m in methods.items() if m.get("bank_account_id") in (None, "", bank_account_id)}
    groups: list[tuple[str, set]] = []
    for ids in (here, set(methods)):
        groups += [(TYPE_LABEL[k], {i for i in ids if methods[i]["kind"] == k}) for k in (PMT.QRIS, PMT.CARD, PMT.EWALLET)]
        cards = {i for i in ids if methods[i]["kind"] == PMT.CARD}
        groups += [("Kartu debit", _subset(methods, cards, "debi", "debe")), ("Kartu kredit", _subset(methods, cards, "kredit", "credit"))]
        groups += [(methods[i].get("name") or methods[i].get("code") or i, {i}) for i in sorted(ids)]
        groups.append(("Semua non-tunai", ids))
    seen, out = set(), []
    for label, ids in groups:
        key = frozenset(ids)
        if key and key not in seen:
            seen.add(key)
            out.append((label, key))
    return out


def _subset(methods: dict, ids: set, *words: str) -> set:
    return {i for i in ids if any(w in methods[i]["words"] for w in words)}


def _hints(desc: str, data: dict) -> tuple[Optional[set], Optional[set]]:
    """(metode, toko) yang disebut keterangan mutasi; None = tidak disebut."""
    low, words, methods = str(desc or "").lower(), set(_words(desc)), data["methods"]
    kinds: set = set()
    named = False

    def of(kind: str) -> set:
        return {i for i, m in methods.items() if m["kind"] == kind}
    if "qris" in low:
        named, kinds = True, kinds | of(PMT.QRIS)
    if words & {"gopay", "linkaja", "shopeepay", "ewallet"}:
        named, kinds = True, kinds | of(PMT.EWALLET)
    card = of(PMT.CARD)
    if "debit" in words or "debet" in words:
        named, kinds = True, kinds | (_subset(methods, card, "debi", "debe") or card)
    if re.search(r"kartu kredit|credit card|\bcc\b", low):
        named, kinds = True, kinds | (_subset(methods, card, "kredit", "credit") or card)
    if not (kinds & card) and words & {"edc", "kartu", "card", "visa", "mastercard", "gpn", "jcb"}:
        named, kinds = True, kinds | card
    return (kinds if named else None), _named_outlets(desc, data["outlets"])


def _named_outlets(desc: str, outlets: dict) -> Optional[set]:
    """Toko yang disebut keterangan mutasi: kode, nama lengkap sebagai frasa ("The Bakery" — juga bila semua katanya umum),
    atau kata khas namanya. Kata yang dipakai beberapa toko ("Kemang") = salah satu dari toko-toko itu. None = tidak disebut."""
    said = _words(desc)
    words, line = set(said), f" {' '.join(said)} "
    names = {i: _words(o.get("name")) for i, o in outlets.items()}
    full = {i: f" {' '.join(w)} " for i, w in names.items() if w and f" {' '.join(w)} " in line}
    full = {i for i, a in full.items() if not any(a != b and a in b for b in full.values())}   # "The Bakery Kemang" ≠ "The Bakery"
    own = {i: {w for w in ws if len(w) >= 4 and w not in _GENERIC and w in words} for i, ws in names.items()}
    count = Counter(w for ws in own.values() for w in ws)
    found = full | {i for i, o in outlets.items() if len(str(o.get("code") or "")) >= 3 and str(o["code"]).lower() in words} \
        | {i for i, ws in own.items() if any(count[w] == 1 for w in ws)}
    shared = {i for i, ws in own.items() if ws}
    return found or (shared if len(shared) < len(outlets) else None) or None


def _combos(rdate: date, data: dict, groups: list) -> list[dict]:
    """Setiap gabungan (hari × toko × jenis) penjualan yang mungkin dibayar bank pada `rdate`, tanpa kembar."""
    by_day: dict = defaultdict(lambda: defaultdict(dict))
    for (d, o, m), v in data["cells"].items():
        by_day[d][o][m] = v
    out: dict[frozenset, dict] = {}
    for odd, days in _windows(rdate):
        present = sorted({o for d in days for o in by_day.get(d, {})})
        for scope in [*([o] for o in present), *([present] if len(present) > 1 else [])]:
            for label, ids in groups:
                part = {(d, o, m): v for d in days for o in scope for m, v in by_day.get(d, {}).get(o, {}).items() if m in ids}
                if part:
                    out.setdefault(frozenset(part), {"part": part, "gross": sum(part.values()), "label": label, "odd": odd})
    return [{"cells": k, **v} for k, v in out.items()]


def _candidates(row: dict, combos: list[dict], data: dict, bank_account_id: Optional[str]) -> tuple[list[dict], Optional[dict]]:
    """Kombinasi yang nominalnya masuk akal untuk satu baris (paling sesuai dulu) + yang terdekat (untuk pesan)."""
    amt = to_cents(row["amount"], rounding=HALF_UP)
    want_m, want_o = _hints(row.get("description"), data)
    methods, found = data["methods"], []
    for c in combos:
        gross, mdr = c["gross"], c["gross"] - amt
        if mdr < 0 or mdr * 100 > gross * 3:
            continue
        used_m, used_o = {x[2] for x in c["cells"]}, {x[1] for x in c["cells"]}
        foreign = any(methods[m].get("bank_account_id") not in (None, "", bank_account_id) for m in used_m)
        qris = all(methods[m]["kind"] == PMT.QRIS for m in used_m)
        tol = max(10_000, gross // 10_000)     # pembulatan MDR per transaksi
        found.append({**c, "mdr": mdr, "loose": want_m is not None and not used_m <= want_m,
                      "miss": bool(foreign or (want_o is not None and not used_o <= want_o)
                                   or (want_m is not None and not used_m & want_m)),
                      "hinted": want_m is not None or want_o is not None,
                      "steep": qris and mdr > gross * max(QRIS_BP) // 10_000 + tol,
                      "common": qris and any(abs(mdr - gross * bp // 10_000) <= tol for bp in QRIS_BP)})
    near = min(combos, key=lambda c: abs(c["gross"] - amt), default=None)
    return (sorted(found, key=lambda c: (_rank(c), not c["common"], c["mdr"], sorted(c["cells"]))),
            {**near, "mdr": near["gross"] - amt} if near else None)


def _rank(c: dict) -> tuple:
    return c["miss"], c["steep"], c["odd"], c["loose"]


def _sure(cands: list[dict]) -> Optional[dict]:
    """Kemungkinan yang boleh diusulkan tanpa bertanya: satu-satunya, atau satu-satunya yang sesuai keterangan mutasi."""
    if not cands or cands[0]["miss"]:
        return None
    first = cands[0]
    if len(cands) == 1:
        return first
    fits = [c for c in cands if _rank(c) == _rank(first)]
    return first if first["hinted"] and not any(_rank(first)) and len(fits) == 1 else None


def _where(outs, data: dict) -> str:
    outs = list(outs)
    return ((data["outlets"].get(outs[0]) or {}).get("name") or outs[0]) if len(outs) == 1 else f"{len(outs)} toko"


def _option(row: dict, c: dict, data: dict, ctx: dict) -> dict:
    """Kemungkinan → usulan jurnal: Dr Bank neto, Dr MDR per toko, Cr piutang per toko & akun metode bayarnya."""
    amt = to_cents(row["amount"], rounding=HALF_UP)
    days, outs = sorted({x[0] for x in c["cells"]}, reverse=True), sorted({x[1] for x in c["cells"]})
    one = outs[0] if len(outs) == 1 else None
    label = f"{c['label']} {_where(outs, data)}"
    credit: dict[tuple, int] = defaultdict(int)
    for (_, o, m), v in c["part"].items():
        credit[(o, data["methods"][m].get("gl_account_id") or ctx["gl"]["cards_receivable"])] += v
    per_outlet = [sum(v for (o, _), v in credit.items() if o == x) for x in outs]
    rp = cents_to_float
    lines = [{"coa_id": ctx["bank_coa"], "dr": rp(amt), "cr": 0, "memo": f"Settlement {label}", "dim_outlet": one}]
    lines += [{"coa_id": ctx["gl"]["card_processing_fee"], "dr": rp(fee), "cr": 0, "memo": f"MDR {_pct(c['mdr'], c['gross'])}",
               "dim_outlet": o} for o, fee in zip(outs, allocate(c["mdr"], per_outlet)) if fee]
    lines += [{"coa_id": coa, "dr": 0, "cr": rp(v), "memo": f"Pelunasan {c['label']} {_tgl(days)}", "dim_outlet": o}
              for (o, coa), v in sorted(credit.items(), key=lambda x: str(x[0]))]
    waiting = any((d, o) in data["pending"] for d, o, _ in c["cells"])
    why = (f"{label}, penjualan {_tgl(days)} {_rp(c['gross'])} − MDR {_rp(c['mdr'])} ({_pct(c['mdr'], c['gross'])})"
           + (" — tarif MDR QRIS di atas 0,7%, periksa" if c["steep"] else "")
           + (" — tidak sesuai keterangan mutasi" if c["miss"] else "")
           + (" — Daily Sales-nya belum divalidasi" if waiting else ""))
    return {"id": hashlib.sha256(repr(sorted(c["cells"])).encode()).hexdigest()[:12], "label": label, "explanation": why,
            "window": days, "outlet_id": one, "lines": lines, "unvalidated": waiting,
            "settles": [{"d": d, "outlet_id": o, "pm": m} for d, o, m in sorted(c["cells"])]}


def _cells(settles) -> set[Cell]:
    return {(s["d"], s["outlet_id"], s["pm"]) for s in settles or []}


async def _settled(days: list[str]) -> set[Cell]:
    """Penjualan yang sudah dilunasi usulan terdahulu: jurnalnya hidup, atau diajukan dan menunggu orang kedua (SEC-2)."""
    rows = [r async for a in get_db().recon_analyses.find({"settles_days": {"$in": days}}, {"_id": 0, "rows": 1})
            for r in a.get("rows") or [] if r.get("settles")]
    if not rows:
        return set()
    live = {((j.get("reference") or {}).get("receipt_no"), j.get("description")) for j in await finance_reads.find_posted_journals(
        ref_source="bank_recon", date_from=min(days),
        projection={"_id": 0, "reference": 1, "description": 1, "reversed": 1}) if not j.get("reversed")}
    live |= await journal_requests.open_linked(LINK_TYPE)
    return {c for r in rows if (r["row_id"], f"Rekonsiliasi bank: {r.get('explanation')}"[:200]) in live for c in _cells(r["settles"])}


async def propose(rows: list[dict], ctx: dict, *, bank_account_id: Optional[str]) -> dict[str, dict]:
    """{id baris: usulan | pilihan | alasan tidak cocok} untuk semua baris settlement satu sesi sekaligus — satu penjualan
    hanya melunasi satu baris."""
    if not rows:
        return {}
    if not ctx["gl"].get("cards_receivable") or not ctx["gl"].get("card_processing_fee"):
        return {r["id"]: {"explanation": "Akun Piutang kartu/QRIS atau Biaya MDR belum diisi di Pemetaan Akun — isi dulu, lalu "
                                         "analisis ulang.", "lines": None} for r in rows}
    dates = [date.fromisoformat(str(r["date"])[:10]) for r in rows]
    start, end = min(dates) - timedelta(days=MAX_BACK + MAX_LEN - 1), max(dates) - timedelta(days=1)
    data = await _load(start.isoformat(), end.isoformat())
    groups = _method_groups(data["methods"], bank_account_id)
    used = await _settled([(start + timedelta(days=i)).isoformat() for i in range((end - start).days + 1)])
    combos = {d: _combos(d, data, groups) for d in set(dates)}
    tried = {r["id"]: _candidates(r, combos[d], data, bank_account_id) for r, d in zip(rows, dates)}
    byid, open_ = {r["id"]: r for r in rows}, set(tried)
    out: dict[str, dict] = {}
    while True:
        sure = {}
        for rid in open_:
            pick = _sure([c for c in tried[rid][0] if not c["cells"] & used])
            if pick:
                sure[rid] = pick
        clash = Counter(x for c in sure.values() for x in c["cells"])
        won = {rid: c for rid, c in sure.items() if all(clash[x] == 1 for x in c["cells"])}
        if not won:
            break
        for rid, c in won.items():
            free = [x for x in tried[rid][0] if not x["cells"] & used]
            opt = _option(byid[rid], c, data, ctx)
            alone = len(tried[rid][0]) == 1
            out[rid] = {"status": "usulan", **{k: v for k, v in opt.items() if k not in ("id", "label")}, "chosen": opt["id"],
                        "confidence": 0.85 if alone and len(opt["window"]) == 1 and not c["steep"] else 0.7 if not c["steep"] else 0.65,
                        **({"options": [_option(byid[rid], x, data, ctx) for x in free[:MAX_OPTIONS]]} if len(free) > 1 else {})}
        used |= {x for c in won.values() for x in c["cells"]}
        open_ -= set(won)
    for rid in open_:
        cands, near = tried[rid]
        free = [c for c in cands if not c["cells"] & used]
        out[rid] = _choices(byid[rid], free, data, ctx) if free else {
            "lines": None, "explanation": _why_not(byid[rid], cands, near, data)}
    return out


def _choices(row: dict, free: list[dict], data: dict, ctx: dict) -> dict:
    more = len(free) - MAX_OPTIONS
    why = ("Satu kemungkinan, tetapi tidak sesuai keterangan mutasi — periksa sebelum memilih." if len(free) == 1
           and free[0]["miss"] else "Penjualan ini juga cocok untuk mutasi lain di sesi ini — pilih untuk mutasi yang benar."
           if len(free) == 1 else f"Ada {len(free)} kemungkinan penjualan yang cocok — pilih yang benar.")
    return {"status": "pilihan", "lines": None, "options": [_option(row, c, data, ctx) for c in free[:MAX_OPTIONS]],
            "explanation": why + (f" {more} kemungkinan lain yang kurang sesuai tidak ditampilkan." if more > 0 else "")}


def _why_not(row: dict, cands: list[dict], near: Optional[dict], data: dict) -> str:
    """Alasan yang jujur: penjualannya tidak ada, sudah dipakai, atau ada tetapi nominalnya tidak cocok."""
    rdate = date.fromisoformat(str(row["date"])[:10])
    span = _tgl([(rdate - timedelta(days=MAX_BACK + MAX_LEN - 1)).isoformat(), (rdate - timedelta(days=1)).isoformat()])
    if near is None:
        return (f"Belum ada penjualan QRIS/kartu/e-wallet di Daily Sales tanggal {span}. Lengkapi Daily Sales atau cek metode "
                "bayarnya, lalu analisis ulang.")

    def text(c: dict) -> str:
        return f"{c['label']} {_where({x[1] for x in c['cells']}, data)} {_tgl({x[0] for x in c['cells']})} {_rp(c['gross'])}"
    if cands:
        return f"Penjualan yang cocok ({text(cands[0])}) sudah dipakai mutasi bank lain. Cek apakah mutasi ini tercatat ganda."
    diff = near["mdr"]
    return (f"Ada penjualan QRIS/kartu/e-wallet tanggal {span}, tetapi tidak ada yang cocok dengan {_rp(near['gross'] - diff)}: sudah "
            "dicoba per toko, per jenis, dan gabungan 1–3 hari dengan potongan MDR 0–3%. "
            f"Paling dekat: {text(near)}, mutasi ini {'kurang' if diff > 0 else 'lebih'} {_rp(diff)}.")


async def choose(session_id: str, *, analysis_id: str, row_id: str, option_id: str) -> dict:
    """Pengguna memilih satu kemungkinan → baris menjadi `usulan` di analisis itu (belum dibukukan; `recon.apply`)."""
    db = get_db()
    an = await db.recon_analyses.find_one({"id": analysis_id, "session_id": session_id}, {"_id": 0})
    if not an:
        raise NotFoundError("Analisis rekonsiliasi")
    row = next((r for r in an["rows"] if r["row_id"] == row_id), None)
    opt = next((o for o in (row or {}).get("options") or [] if o["id"] == option_id), None)
    if not opt:
        raise ValidationError("Pilihan tidak ditemukan — jalankan analisis ulang", field="option_id")
    bank_row = next((r for r in (await get_session(session_id)).get("rows") or [] if r["id"] == row_id), {})
    if bank_row.get("matched"):
        raise ConflictError("Mutasi ini sudah dicocokkan — muat ulang sesi", code="ROW_MATCHED")   # `_settled` membaca pilihan yang dibukukan
    req = bank_row.get("journal_request_id")
    if req and ((await journal_requests.request_states([req])).get(req) or {}).get("status") in OPEN:
        raise ConflictError("Jurnal mutasi ini sudah diajukan dan menunggu diposting orang lain", code="ROW_SUBMITTED")
    taken = {c for r in an["rows"] if r["row_id"] != row_id and r.get("status") == "usulan" for c in _cells(r.get("settles"))}
    if taken & _cells(opt["settles"]):
        raise ConflictError(f"{opt['label']} {_tgl(opt['window'])} sudah diusulkan untuk mutasi lain di sesi ini — pilih yang lain",
                            code="SETTLEMENT_USED")
    fields = {"status": "usulan", "chosen": option_id, "confidence": None, **{k: v for k, v in opt.items() if k not in ("id", "label")}}
    await db.recon_analyses.update_one({"id": analysis_id, "rows.row_id": row_id}, {"$set": {f"rows.$.{k}": v for k, v in fields.items()}})
    return {**row, **fields}
